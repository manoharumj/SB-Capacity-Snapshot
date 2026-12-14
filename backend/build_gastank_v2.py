"""
build_gastank_v2.py
───────────────────
Per-(Site, UserId) capacity gas-tank projection 8 months forward.

Hybrid forecast routes each merchant into one of four buckets:

    Established  — tenure > 6mo, ≥6mo history. Linear trend (last 6mo slope)
                   modulated by per-merchant prior-year-same-month seasonality.
    New_lite     — tenure ≤ 6mo or thin history. Weighted blend of:
                   own short history × parent seasonality, parent_account avg,
                   planning_category avg, with network as final fallback.
    Pipeline_only— in merchant_pipeline.xlsx with EstimatedCube > 0 but no
                   current storage. EstimatedCube lump-sum at expected_arrival;
                   outbound ramps 0 / 30% / 60% / 100% of SPM × UPO over 4 months.
    Deadwood     — tenure > 6mo AND zero outbound in last 90 days. Flat volume.

Inbound layering (per future month):
    committed_in[m] = max(pipeline_arrivals[m], wro_scheduled[m])
    if committed_in > 0: in[m] = committed_in
    else: in[m] = organic_baseline[m]

Volume:
    vol[m] = max(vol[m-1] + (in[m] - out[m]) × ACU, 0)
    ACU    = cube_per_unit = current VolumeStored / current StoredUnits

Locations (per type, from dbo.DIM_PackageType — names preserved incl. "Pallette"):
    vol[m] >= start_vol: locs[t] = cur_locs[t] + (vol[m]-start_vol)*share[t]/cuft[t]
    vol[m] <  start_vol: locs[t] = cur_locs[t] * (vol[m] / start_vol)
        Additive above today's cube, proportional below it, both anchored to the
        SNAPSHOT — so locs(vol) is single-valued and an oscillating merchant
        cannot ratchet up. Backtested against 4 months of actuals; see the block
        comment at the allocation site for why proportional-at-observed-density
        was rejected despite a better median.
    new merchant (no observed footprint): size against theoretical capacity —
        snapshot type mix if any locs exist, else all → Pallette

Run:
    python -m backend.build_gastank_v2
"""
from __future__ import annotations

import logging
import re
import sys
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# Horizon anchor (calendar-roll workaround). Setting GASTANK_TODAY=YYYY-MM-DD
# pins the forecast horizon by overriding datetime.today() ONLY — datetime.now()
# stays real, so cache-freshness and incremental-prune logic are untouched. This
# lets the whole pipeline hold a fixed forward window (e.g. Jul 2026->Feb 2027)
# across month boundaries so the chain scripts + downstream comparisons stay
# aligned. Unset = normal rolling behaviour (horizon = next 8 months from today).
if os.environ.get("GASTANK_TODAY"):
    _GT = os.environ["GASTANK_TODAY"]
    class _AnchoredDate(datetime):
        @classmethod
        def today(cls):
            _y, _m, _d = map(int, _GT.split("-"))
            return cls(_y, _m, _d, 12, 0, 0)
    datetime = _AnchoredDate

import numpy as np
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from backend.db import EXCEL_FILE, load_sql, run_query, read_sheet_cached
from backend.xl_writer import excel_writer  # xlsxwriter fast path (2026-11-16)

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "data" / "gastank_v3.xlsx"

# Query cache — saves SQL results to disk so iterating on model logic doesn't
# require an MFA roundtrip every time. Set REFRESH_QUERIES=True (or pass
# --refresh-queries on the CLI) to force a fresh pull. TTL defaults to 12h:
# stale cache is auto-refreshed.
CACHE_DIR        = Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache"
CACHE_TTL_HOURS  = 12
# Per-query TTL overrides in hours — see _ttl_hours() for why each is safe.
# Keyed on the cache NAME (the pickle stem), not the .sql filename: the
# hist_inbound cache is written by hist_inbound_v2.sql.
CACHE_TTL_HOURS_BY_NAME: dict[str, int] = {
    "hist_inbound":    168,   # 7d — monthly aggregate, current month excluded downstream
    "hist_outbound":   168,   # 7d — same
    "dim_user_names":  168,   # 7d — UserId → CompanyName lookup
    "dim_packagetype": 168,   # 7d — TypeId → TypeName lookup
}

# Caches whose rows are keyed by calendar MONTH, so a cache written in a
# previous month is stale no matter how young it is — see _is_cache_fresh().
# The dim lookups above are NOT here: they carry no month axis.
_MONTH_BOUNDARY_CACHES: frozenset[str] = frozenset({"hist_inbound", "hist_outbound"})
REFRESH_QUERIES  = False

# ─── Tunables ───────────────────────────────────────────────────────────────

HORIZON_MONTHS              = 12  # 12-mo horizon for the Network Planner (was 8);
                                   # takes effect on the next gastank_v2 rebuild
BASELINE_MONTHS             = 3   # recent run-rate window for established merchants
TREND_MONTHS                = 6   # window over which to fit linear slope
ESTABLISHED_MIN_HISTORY     = 6   # months of own data to qualify as established
NEW_LITE_FULL_BLEND_MONTHS  = 6   # months of own data for full-weight blend
DEADWOOD_VELOCITY_DAYS      = 90
DEADWOOD_TENURE_LABEL       = "More than 6 Months Ago"
EXCLUDED_USERIDS            = {323936}

# Pipeline_only outbound ramp: M0 = arrival (no shipping yet), then 30/60/100%
PIPELINE_OUT_RAMP = [0.0, 0.30, 0.60, 1.0]

# How to combine pipeline-arrival and WRO-scheduled signals when both exist
# for the same (Site, UserId, Month). "max" avoids double-counting (WRO is
# typically the realized portion of pipeline). "sum" treats them as additive.
INBOUND_LAYERING_MODE = "max"

# Steady-state default for established merchants: floor inbound at outbound
# every month. Rationale: established merchants (>6mo tenure, ≥6mo of regular
# outbound) typically replenish what they ship; the model shouldn't project
# them into drawdown unless data strongly indicates exit. Network reality is
# ~58% YoY growth (108k → 171k PE Jan-Dec 2025), so flat or modestly growing
# established merchants is closer to truth than floor-less projections.
#
# TURNED OFF 2026-12-14 (user decision, "receive what you ship off"). Scored
# against actuals the floor biased every forecast UP: hist_inbound shows 71-77%
# of merchant-sites ship more than they receive in a typical month, and the
# floor forbade that for every established merchant in every month while
# keeping lumpy inbound months. The 3 Nov upload projected Dec 2026 at 311,601
# PE vs 275,061 actual (11.7% too high); established merchants were projected
# +9.9K and actually shed 16.5K through peak. A/B at the 2026-11-15 anchor:
# Dec 309,494 -> 301,989, Jan 321,065 -> 305,703; no merchant >=50 PE fell
# below 50% of Now by Jul 2027 (SEASONAL_FLOOR_MIN_RATIO still guards the
# melting case this floor was originally added for).
STEADY_STATE_FOR_ALL_ESTABLISHED = False

# Per-merchant overrides on top of the default. Use to apply the same floor
# to new_lite merchants you've confirmed are steady (or to leave a comment
# trail of merchants explicitly flagged). Match by integer UserId OR by
# Parent_Account name.
STEADY_STATE_MERCHANT_OVERRIDES: set = {
    228447,    # RYZE — confirmed steady-state (user, 2026-04-30)
}

# Recent-baseline inventory floor (2026-07, leadership review). An EXISTING
# merchant's projected on-hand cube must never be modelled BELOW its CURRENT
# stored cube. The steady-state floor above operates on FLOWS (inbound ≥
# organic outbound) but a merchant still drains whenever the unit-forecast
# outbound (capped at 1.5× trailing actual) runs above the organic baseline —
# so large, non-exiting merchants were visibly melting toward 0 over the 12-mo
# horizon purely from a mildly-negative trend slope. This is an inventory-LEVEL
# backstop: it holds a declining projection flat at today's cube instead of
# letting it bleed out. Applied to every bucket that has current inventory
# EXCEPT pipeline_only (which legitimately starts at 0 and ramps up via WRO).
# NOTE: there is no explicit merchant-exit signal in this data, so a genuine
# wind-down is also held flat here — real exits belong in the planning exit
# overlays / admin notes, not the organic trend. See project_gastank_refresh_chain.
INVENTORY_FLOOR_AT_CURRENT = True

# SEASONAL FLOOR (2026-08-19, promoted from the v3 experiment). For established
# merchants only, INVENTORY_FLOOR_AT_CURRENT's level is multiplied by
# clip(seas_in[month], SEASONAL_FLOOR_MIN_RATIO, 1.0) instead of staying flat
# at 1.0 — lets the floor decay toward the merchant's own historical trough
# during a real seasonal dip (e.g. post-holiday-peak sell-through), instead of
# blocking ALL post-peak drawdown, while still protecting against the
# melting-merchant failure mode INVENTORY_FLOOR_AT_CURRENT was built to fix.
# Set to 1.0 to fully recover the old flat-floor behaviour for established
# merchants (equivalent to disabling this). See
# docs/gastank_v3_investigation_log.md for the validation and known limitation.
SEASONAL_FLOOR_MIN_RATIO = 0.5

# New_lite partial-arrival pipeline ramp (2026-07, overhauled 2026-08-31). A
# merchant who has STARTED receiving (in current_state, so bucketed new_lite)
# but whose committed pipeline arrival is RECENT is genuinely arriving, yet the
# standard future-month pipeline layer drops the commitment when the arrival
# month is the current/just-past period. Result: a merchant committed to e.g.
# 1,500 PE who has only received 10 pallets sits stuck at 10. When on, we raise
# that merchant's inventory floor (and volume-cap basis) to the committed cube
# so the projection reflects what's inbound.
#
# 2026-08-31 FIX: the ramp used to read ONLY merchant_pipeline (via
# pipeline_full), but merchant_pipeline.sql's #liveAtSite exclusion drops a
# merchant from that table the instant they have ANY inventory — no minimum
# quantity — which is exactly when this ramp is supposed to kick in. Found via
# Baerskin/DIV Brand (UserId 421758): committed 1,500-3,500 PE, went live at
# EWR-9 with ~10 pallets, and the commitment had ALREADY vanished from
# merchant_pipeline by the next refresh, so the ramp never saw it and the
# merchant projected at ~5 PE instead. Fix: load_pipeline_recent_commitments()
# (queries/pipeline_recent_commitments.sql) reproduces the same SF/JIRA figures
# WITHOUT that exclusion, feeding the ramp specifically — see build_projections'
# combined per-UserId ramp construction. The old pipeline_full-sourced path
# (for commitments not yet excluded, e.g. region-level rows) is kept as an
# additional candidate source, merged via max().
#
# RAMP_MAX_PE (a flat 550-PE cutoff) is RETIRED (2026-08-31, user decision) —
# it blocked legitimate large onboards (DIV Brand's 1,500 PE) exactly as hard
# as genuine data-entry garbage. Replaced with a self-correcting mechanism:
# RAMP_MATERIALIZED_PCT — once actual on-hand reaches this share of the
# committed cube, the merchant has effectively arrived and the ramp steps
# aside (graduated) rather than continuing to force the full committed number.
# If RAMP_LOOKBACK_DAYS pass without reaching that share, the ramp ALSO steps
# aside (an size-uncapped floor held open forever would be its own hazard) —
# but the merchant is flagged `ramp_expired_unmaterialized` on the export
# sheet and logged at build time, so ops can see "committed 6,001 PE, still at
# 2% after 120 days" instead of it silently disappearing. This correctly
# resolves the exact tension a flat cap couldn't: a 6,001-PE commitment stuck
# at 117 actual (the case RAMP_MAX_PE was originally built to catch) still
# gets caught — just by outcome (never materializes) rather than by size alone.
#
# This reuses INVENTORY_FLOOR_AT_CURRENT's LEVEL clamp, so it never double-counts
# the existing pipeline-inbound layer (that layer is additive; this is max()).
# Stale SF destinations are corrected up front by resolve_pipeline_sites() —
# applied once in main() over the raw pipeline frame, so every consumer
# (pipeline_only extraction, committed-inbound aggregation, ramp targets) sees
# the same corrected FC.
NEW_LITE_PIPELINE_RAMP    = True
RAMP_LOOKBACK_DAYS        = 120    # deadline to materialize before the ramp gives up and flags it

# Minimum share of a calendar month that must be present in
# unit_forecast_merchant before that month's forecast is usable as a monthly
# outbound total. The Analytics horizon ends on a DAY, so the boundary month is
# partial and summing it understates outbound — see load_unit_forecast_merchant.
MIN_FORECAST_MONTH_COVERAGE = 0.90

# Merchants whose SF/JIRA commitment the capacity team has judged not credible,
# so the ramp must not floor them at it. The row still projects normally from
# its own observed history — this drops ONLY the commitment floor, it does not
# pin or zero the merchant.
#
# Truvani (2026-10-12, user directive): the business runs under two UserIds —
# 397632 (tenure >6mo) and 421152 (onboarded 2026-06-23) — and the engine has
# no link between them, so their commitments stack. 421152 carried a 2,001-PE
# Midwest JIRA ticket that was 8.9% materialised 114 days in (10,674 of 120,060
# cu ft) yet was still being honoured at 100% AND exempted from the 12% MoM cap,
# producing a +2,750 PE step at MDW-14 in Oct 2026 against roughly 147 est
# pallets of actual booked WRO network-wide. 397632's own commitments (1,500 PE
# Midwest, 1,200 PE SF) had already expired at 0% materialisation.
#
# Reviewed against data/commitment_audit_<date>.xlsx, which lists every active
# commitment with its JIRA ticket and how much of it has actually arrived. The
# entries below were dropped on the user's instruction after that review; each
# carries the ticket so it can be corrected at source in JIRA and then removed
# from this list. Materialisation figures are as at the 2026-10-12 build.
RAMP_COMMITMENT_EXCLUDE_UIDS: dict[int, str] = {
    421152: "Truvani — 2,001-PE JIRA ticket 8.9% materialised at 114d (user directive 2026-10-12)",
    397632: "Truvani — same business as 421152; commitments stack across the two UserIds",
    # --- 2026-10-13 review of commitment_audit_2026-10-12.xlsx ---
    421758: "Baerskin — SCO-41947 + SCO-39871, 3,500 PE vs 228 actual (6.5%)",
    419667: "Bartesian US — SCO-39737/36116/37715, 1,660 PE claimed at FOUR sites (5.3%)",
    417299: "HRBeauty LLC — SCO-41436/41435/41434, 2,000 PE at 2 sites vs 121 actual (6.0%)",
    424173: "Lichen House (Buffy) — SCO-39873, 2,300 PE vs 95 actual (4.1%)",
    395014: "Pinter USA Group — SCO-40045 + SCO-34826, 2,020 PE vs 563 actual (27.9%)",
    414234: "Doxie Warehouse — SCO-34794, 250 PE vs 32 actual (12.9%)",
    416016: "RMH Enterprises — Salesforce-sourced, 500 PE vs 65 actual (13.1%)",
    415494: "Aura Luxe Canada — SCO-34741, 300 PE vs 4 actual (1.2%)",
    420745: "310 Nutrition — Salesforce-sourced, 500 PE vs 170 actual (34.1%)",
    394653: "Jones Road Beauty UK — SCO-35122, 700 PE vs 184 actual (26.2%)",
    421562: "DPL Trading — SCO-38857 + SCO-38149, 765 PE vs 126 actual (16.4%)",
    417313: "Ecofiltro USA — SCO-35295, 69 PE vs 9 actual (13.6%)",
}
RAMP_WINDOW_FUTURE_DAYS   = 60     # future-dated commitments still count as "arriving now" up to this far out
RAMP_MATERIALIZED_PCT     = 0.80   # actual/committed ratio at which the ramp graduates early
RAMP_CUFT_PER_PE          = 60.0   # PEs → cube when EstimatedCube is unpopulated

# Outlier guard on the LEVEL fit (raw historical mean): caps baseline_in at
# max(StoredUnits, OUTLIER_INBOUND_OUTBOUND_RATIO * baseline_out). Protects
# the linear trend from a single oversized WRO that would otherwise lift
# `level_in` into the millions. Set to 0 to disable.
OUTLIER_INBOUND_OUTBOUND_RATIO = 1.2

# Per-MONTH cap on projected inbound, applied AFTER seasonality and the
# steady-state floor. Bounds in_units at MONTHLY_IN_OUT_RATIO × organic_out
# — i.e. you can't ship in more than 2× of what you project to ship out
# in any given month. This catches "hub-residual" merchants (SpaceGoods @
# BHX-1: 1.4M historical inbound vs 125K outbound — much of the inbound
# is product that transferred to UK spokes, but the model can't always
# distinguish stockpile from genuine demand). Keeps StoredUnits OUT of
# the per-month cap on purpose: the level cap already lets the trend fit
# see real history; the per-month cap should reflect demand, not stockpile.
MONTHLY_IN_OUT_RATIO = 2.0

# WRO actuals get full priority over the demand-modelling clamps (2026-10-08,
# user directive: "Let's give WRO actuals full priority ... that's the
# reality"). The steady-state lock, MONTHLY_IN_OUT_RATIO and the wind-down
# dampener all reason FROM OUTBOUND to decide how much inbound is plausible,
# which is right for inferred (organic) inbound and wrong for a booked WRO —
# that is not an estimate, it is physical inventory with a date already
# scheduled into the building. With this on, those clamps still govern the
# inferred portion but may not cut inbound BELOW what is actually booked, and
# a booked WRO also overrules the `deadwood` zero-inbound lock (deadwood is
# inferred from ABSENCE of activity; an open WRO is direct evidence against
# it). Set False to restore the pre-2026-10-08 behaviour. Measured when
# introduced: 634 of 1,912 WRO-sourced merchant-months had been trimmed below
# their booking, plus 3,635 PE of booked WRO sitting on deadwood rows — 3,489
# of it AMOS SWEETS at ONT-19, a brand-new relocation target with no outbound
# history. Affects only months that HAVE a booked WRO; everything else is
# unchanged.
WRO_ACTUALS_PRIORITY = True

# Outbound-forecast sanity clamp (2026-06). The Analytics-DB unit_forecast_merchant
# is a DEMAND/sales forecast and runs systematically hot vs fulfilled reality — a
# fresh pull projected YYZ-1 outbound at ~390K units/mo against a ~204K/mo actual
# run-rate (merchant_fc_week), i.e. ~2x. The gastank trusted it at face value and
# over-drained merchants to zero, making the whole network read as DECLINING. Cap
# the forecast at this multiple of the merchant's own trailing-actual outbound so
# genuine seasonal peaks still pass but a 2x phantom drain doesn't. Set <=0 to
# disable (trust the forecast verbatim). trailing-actual = mean of last 3 complete
# months of hist_outbound (excludes the partial current month).
OUTBOUND_FORECAST_MAX_MULT = 1.5

# Upper bound for per-month seasonality multipliers (HIGH clip only).
# Caps prior-year-same-month idx at SEASONALITY_IDX_MAX × avg, so a single
# outlier peak month (e.g. AMOS @ ABE-5 Nov 2025 = 3.21× avg outbound)
# can't fully propagate into the projection and double cube in one month.
# We intentionally do NOT clip the LOW side — quiet months should stay
# quiet (lifting them artificially raises the inbound cap and inflates
# diverse-mix sites where the user expects no summer activity). Single
# anomalous low months are still handled: if prior-year value is 0,
# merchant_seasonality skips the month and the caller falls back to
# network/category idx (which defaults to 1.0).
SEASONALITY_IDX_MAX = 2.0

# Volume-growth cap: monthly volume can't exceed (start_vol × MULTIPLE) over
# the horizon. Prevents trend-fit + seasonality from compounding into 100×
# growth on bursty-inbound merchants. Network ground truth is ~58% YoY
# growth (108k → 171k PE Jan 2025 → Jan 2026), but individual merchants
# (especially fast-growing Enterprise like Vuori, AMOS SWEETS) routinely
# 2-3× their starting volume in a peak season — 1.5× was clipping every
# legit grower at the same flat-top, which is what the user flagged as
# "growth not visible". Bumped to 3.0× to let genuine growth show; the
# slope cap + per-month outlier guard still protect against runaway.
# For pipeline_only, basis is EstimatedCube instead of start_vol.
MAX_VOLUME_GROWTH_MULTIPLE = 3.0
VOLUME_CAP_FLOOR_CUFT      = 1000.0

# Use trend slope in established forecasts? True = level + slope × k (captures
# growth trajectory), False = level only (no growth). Bursty monthly data can
# produce noisy slopes — MAX_SLOPE_FRACTION_OF_LEVEL caps the slope at ±X% of
# level per month so a single big WRO can't extrapolate into runaway growth.
# 5%/mo compounded over 8 months ≈ 47% growth, matching the ~58% YoY network
# reality (108k → 171k PE Jan-Dec 2025).
USE_TREND_SLOPE = True

# ── PROJECTION BOB V3 (2026-10-19) ────────────────────────────────────────
# Damped, decline-only inbound trend for `established` merchants.
#
# WHY. The 6-month linear slope over-projects, badly and always in the same
# direction. Backtested on merchant_fc_week month-end on-hand across three
# anchors, fitting 6 months and comparing the projection to what ACTUALLY
# happened (so only the rule is scored, never the inputs):
#
#   window            actual     full slope   flat     x0.5 decline-only
#   Apr -> Oct 2026   -12.7%      +57.4%     +14.6%        +7.2%
#   Mar -> Sep 2026    -7.2%      +49.4%      +7.8%        +2.1%
#   May -> Oct 2026    -8.0%      +40.1%      +8.7%        +3.4%
#                                 (aggregate error vs actual)
#
# Three things that implies, each verified rather than assumed:
#   1. The established cohort SHRINKS (-7% to -13% per 6 months) in every
#      window. The slope predicts growth. It has the sign wrong on average.
#   2. Holding every merchant FLAT beats the model outright (+8-15% vs
#      +40-57%), and roughly halves per-merchant MAE (32% vs 59%). The
#      forecast is worse than no forecast.
#   3. Network growth does NOT come from established merchants growing — it
#      comes from new business. Separately measured: 45.9% of merchant-sites
#      decline in any given month, while the network still grows +3.04%/mo.
#      So suppressing extrapolated growth here does NOT make the network
#      decline; pipeline / new_lite still supply the real growth.
#
# WHAT IT DOES. A positive inbound slope is dropped (merchant holds at level);
# a negative one is kept at DECLINE_FACTOR of its measured rate. Half-rate
# rather than full is the deliberate conservative choice: `negative slope only`
# at full rate scored marginally better on aggregate (+1.5/-1.6/-0.8%) but
# applies the entire measured decline, which is exactly the "melting merchant"
# failure INVENTORY_FLOOR_AT_CURRENT exists to prevent — 208 of 1,993
# merchant-sites (10%, holding 7.1% of PE) extrapolate to <=0 within 8 months
# at full rate.
#
# WHAT IT DOES NOT CHANGE. Output format is identical — same sheets, same
# columns, same "Gastank GlidePath <date> Floored Reach V3 build.xlsx". This
# is a projection change, not an export change. Nothing is scaled or anchored
# to an aggregate, so per-merchant signal is preserved and over-projecting
# merchants stay individually visible.
#
# OPEN, and the reason this ships behind a flag rather than as the default:
#   - All three backtest windows sit inside the same Q4-2025->2026 period and
#     overlap. A genuinely independent test needs another year, which
#     merchant_fc_week's 12-month span cannot provide.
#   - Seasonality still multiplies the (now damped) slope downstream. Whether
#     that reintroduces the same growth is untested.
#   - The backtest scored month-end ON-HAND; this damps the inbound trend,
#     which drives on-hand but is not identical to it.
PROJECTION_BOB_V3 = False          # set True (or env PROJECTION_BOB_V3=1) to enable
PROJECTION_BOB_V3_DECLINE_FACTOR = 0.5
if os.environ.get("PROJECTION_BOB_V3") == "1":
    PROJECTION_BOB_V3 = True
elif os.environ.get("PROJECTION_BOB_V3") == "0":
    PROJECTION_BOB_V3 = False
MAX_SLOPE_FRACTION_OF_LEVEL = 0.05

# Cube footprint per location (cu ft / loc). Authoritative source: the CASE
# WHEN block in backend/queries/historical.sql, NOT DIM_PackageType.PEConversionFactor.
# PEConversionFactor is in PEs (1 PE = 60 cu ft), and many secondary loc types
# default to PE=1 even when their physical cube is much smaller — using it
# directly inflates pallet projections ~60×. Lookup is by DIM_PackageType.TypeName
# (so "Pallette" misspelling stays). Default for unknown types: 60 cu ft.
CUBE_PER_LOC_BY_TYPE: dict[str, float] = {
    "Bin":          0.94,   # chart: 21x7x11 = 0.936; was 0.91
    "Pallette":    60.00,
    "Shelf":        6.71,
    "HalfPallet":  30.00,
    "DoublePallet":120.00,
    "Tote":         0.11,
    "Cart":         2.00,
    # MEASURED, not inferred from the parent type (2026-11-06). These five were
    # "treat similarly to their parent type" — a ring bin sized as a bin, a shoe
    # shelf as a shelf — which the capacity team's storage chart contradicts on
    # all but TallPallet: ShoeShelf is 2.00 not 6.71, RingBin 0.11 not 0.91,
    # DrawerBinL 2.19 and DrawerBinS 1.12, not 0.91 apiece. The chart is
    # self-verifying (L x W x H / 1728 == its Cube column) and its Bin / Pallet /
    # Shelf rows already matched this table, which is how the guessed ones stood
    # out. See pe_factors.py for the full table and the PE side.
    # This divisor governs how many locations an incremental cubic foot mints, so
    # an over-stated cu ft minted too FEW: a merchant growing into shoe shelves
    # was credited 6.71 cu ft per location against a real 2.00.
    "RingBin":      0.11,
    "ShoeShelf":    2.00,
    "TallPallet":  60.00,   # NOT on the chart; still unreconciled (60/75/80)
    "BulkPallet": 240.00,
    "DrawerBinS":   1.12,
    "DrawerBinL":   2.19,
    "N/A":          0.00,
}
# BulkPallet was 60.00 until 2026-10-12 — i.e. the allocator believed a bulk
# pallet location holds the same cube as ONE pallet, while PE_FACTOR credits it
# with 4 PE and TYPE_CUFT_CAP ceilings it at 240 cu ft. CLAUDE.md recorded the
# three tables as disagreeing on BulkPallet and marked it unresolved; the user
# confirmed 1 bulk pallet = 4 normal pallets, so 240 is the physical figure and
# the other two already agree with it.
#
# The consequence of 60 was severe and in the WORST direction: this table is
# the divisor that turns incremental CUBE into incremental LOCATIONS
# (`running_locs[t] += delta * share[t] / cuft_per_loc`), so every cubic foot
# of growth at a bulk-pallet merchant minted FOUR TIMES the locations it should
# — and PE follows locations. AMOS at ABE-5 showed the signature plainly:
# cube +8% from Now to May 2027 while BulkPallet locations went 1,511 -> 5,240
# (+247%), i.e. storage density silently falling from 302 to 94 cu ft/loc. In
# October it was outright unphysical: cube DOWN 455,924 -> 400,702 while
# locations went UP 1,511 -> 2,370.
#
# TallPallet is still unreconciled (60 here, 80 in TYPE_CUFT_CAP, 75 implied by
# PE_FACTOR 1.25) and was deliberately NOT touched — no confirmation for it.


def cube_per_loc_for(site_name, type_name: str) -> float:
    """Physical cu ft per location, honouring per-site type overrides.

    Same exception list as pe_factors.PE_FACTOR_SITE_OVERRIDES, converted to
    cu ft, so the allocator, the PE columns and the dims ratio all size an
    ABE-5 BulkPallet identically (2 PE = 120 cu ft, not the network 4 / 240).
    Without this the allocator would keep minting ABE-5 locations at the
    network rate while PE counted them at half value.
    """
    from backend.pe_factors import (PE_FACTOR_SITE_OVERRIDES, CUFT_PER_PE,
                                    site_key)
    if site_name:
        ov = PE_FACTOR_SITE_OVERRIDES.get(site_key(site_name))
        if ov and type_name in ov:
            return ov[type_name] * CUFT_PER_PE
    return CUBE_PER_LOC_BY_TYPE.get(type_name, DEFAULT_CUBE_PER_LOC)
DEFAULT_CUBE_PER_LOC = 60.0  # fallback for unknown types
PALLETTE_CUBE_PER_LOC = CUBE_PER_LOC_BY_TYPE["Pallette"]


# ─── Loaders ────────────────────────────────────────────────────────────────

def _cache_path(name: str) -> Path:
    return CACHE_DIR / f"{name}.pkl"


def _ttl_hours(name: str) -> int:
    """Per-query cache TTL, defaulting to CACHE_TTL_HOURS.

    WHY per-query (2026-09-28): the flat 12h TTL meant a once-daily refresh
    ALWAYS missed, so every slow query re-ran on every run. Measured on the
    2026-09-24 build, the engine spent 10m14s of its 12m36s in SQL:
    merchant_fc_week 4m36s, hist_inbound 2m48s, dim_user_names 1m20s,
    hist_outbound 1m19s. Only ~45s was actual projection math.

    The four below are SAFE to hold for a week:
      hist_inbound / hist_outbound — 12-month MONTHLY aggregates driving the
          seasonality multipliers. Crucially, the consumer (fit_trend /
          merchant_seasonality) explicitly EXCLUDES the current partial month,
          so intra-month staleness cannot move the numbers it reads. Prior
          complete months do not change.
      dim_user_names / dim_packagetype — dimension lookups (UserId→CompanyName,
          TypeId→TypeName). Effectively static; a new merchant name appearing a
          few days late only affects a display label, not any projection.

    NOT extended, deliberately:
      merchant_fc_week — already incremental (pulls from last cached week minus
          a 2-week buffer), and it carries the ACTUAL weekly on-hand the
          momentum overlay compares against. Weekly staleness would blunt the
          momentum lift, which is the whole point of that overlay. Its 4m36s is
          Synapse scan cost, not transfer, so a wider TTL is the wrong fix.
      universe / merchant_dim / merchant_pipeline / inbound_wro — cheap, and
          pipeline/WRO are exactly the fast-moving commitment data.

    `--refresh-queries` still bypasses all of this.
    """
    return CACHE_TTL_HOURS_BY_NAME.get(name, CACHE_TTL_HOURS)


def _is_cache_fresh(path: Path) -> bool:
    if not path.exists():
        return False

    # AN EMPTY PICKLE IS NEVER FRESH (2026-12-01).
    #
    # Both write paths already refuse to CACHE a 0-row pull, but nothing
    # protected the READ path -- so an empty pickle that got onto disk some
    # other way was served as a valid cache until its TTL expired. On the
    # 2026-12-01 build merchant_fc_week.pkl was empty before the chain even
    # started; the chain logged "cached merchant_fc_week: 0 rows (age 96min,
    # TTL 12h) -> skip query", never re-pulled it, and build_momentum_overlay
    # -- whose entire actuals side is that pickle -- died with
    # `KeyError: 'lift_feb_pe'`, an empty-DataFrame symptom three modules from
    # the cause. Treating empty as stale makes the chain self-heal: the next
    # run re-queries instead of inheriting the hole.
    try:
        if path.stat().st_size == 0 or len(pd.read_pickle(path)) == 0:
            logger.warning("  cache %s is EMPTY - treating as stale, will re-query", path.name)
            return False
    except Exception as e:                    # unreadable == unusable
        logger.warning("  cache %s unreadable (%s) - treating as stale", path.name, e)
        return False

    mtime = path.stat().st_mtime
    age = datetime.now().timestamp() - mtime
    # _cache_path() names every pickle "<name>.pkl", so the stem IS the cache
    # name — lets the per-query TTL apply without touching any call site.
    if age >= _ttl_hours(path.stem) * 3600:
        return False

    # A MONTH BOUNDARY INVALIDATES THE MONTHLY CACHES regardless of TTL.
    # The extended 168h TTLs rest on "prior complete months don't change" —
    # true, but a month BECOMES complete at the roll, and the cached copy of
    # that month is whatever partial data existed when it was pulled. The
    # seasonality/trend helpers key off pd.Period(datetime.today()) (real
    # calendar, not the GASTANK_TODAY pin) and exclude only the current month,
    # so the instant the calendar rolls they start treating last month as
    # complete and read it out of a cache that stopped mid-month.
    #
    # Found live on the 2026-10-05 build, 7 days after 2026-09-28: both
    # pickles sat at 165h, just under the 168h wire. hist_inbound topped out
    # at 2026-08 (no September AT ALL) while hist_outbound carried a September
    # truncated at the 28th — so inbound and outbound seasonality would have
    # been computed over DIFFERENT 12-month windows, which the in/out ratio
    # caps then compare against each other.
    #
    # Only applies to the monthly-aggregate caches (the ones with an extended
    # TTL whose rationale is month completeness). The 12h caches re-pull well
    # inside a month anyway, and the dim lookups carry no month axis.
    if path.stem in _MONTH_BOUNDARY_CACHES:
        if datetime.fromtimestamp(mtime).strftime("%Y-%m") != datetime.now().strftime("%Y-%m"):
            return False

    return True


def _load_or_query(name: str, sql_filename: str, post_load=None) -> pd.DataFrame:
    """Load DataFrame from cache if fresh; else run the SQL and cache the result.
    post_load: optional callable that normalizes the freshly-loaded DataFrame
               (called only on a fresh DB pull, since cache stores the
               post-normalization DataFrame already)."""
    path = _cache_path(name)
    if not REFRESH_QUERIES and _is_cache_fresh(path):
        age_min = (datetime.now().timestamp() - path.stat().st_mtime) / 60
        df = pd.read_pickle(path)
        logger.info("  cached %s: %d rows (age %.0fmin, TTL %dh)",
                    name, len(df), age_min, _ttl_hours(name))
        return df
    logger.info("Running %s ...", sql_filename)
    try:
        df = run_query(load_sql(sql_filename))
    except Exception as e:
        # STALE-CACHE FALLBACK (2026-09-14). Synapse rejects connects often
        # (rotating egress IP, error 40615 — see _resilient_connect.py). Before
        # this, a connect that exhausted the retry budget raised and killed the
        # whole build even when a perfectly usable cached pickle sat on disk.
        # Now the build degrades instead of dying, and the staleness is LOUD in
        # the log — deliberately unlike the silent fallback.xlsx staleness that
        # hid the universe bug (ATL-14/LTN-2/RTM-2) for weeks.
        # Applies to the queries routed through here: hist_inbound,
        # hist_outbound, dim_packagetype, dim_user_names,
        # pipeline_recent_commitments, merchant_fc_week.
        if path.exists():
            age_h = (datetime.now().timestamp() - path.stat().st_mtime) / 3600
            df = pd.read_pickle(path)
            logger.warning(
                "  !! %s QUERY FAILED (%s) — falling back to STALE cache: "
                "%d rows, %.1fh old (TTL %dh). Build continues on stale %s.",
                sql_filename, type(e).__name__, len(df), age_h, _ttl_hours(name), name)
            return df
        raise
    if post_load:
        df = post_load(df)
    # Empty-result guard: a 0-row pull (e.g. hist_outbound's inventory-snapshot
    # cohort coming back empty) must NEVER be cached — caching it collapses every
    # merchant to 'deadwood' and silently ruins the build. Fail loud and leave any
    # existing good pickle intact so a retry (once the source recovers) is clean.
    if df is None or len(df) == 0:
        raise ValueError(
            f"{sql_filename} returned 0 rows — refusing to cache an empty result. "
            f"Existing cache at {path} left untouched. Investigate the source "
            f"(for hist_outbound, the daily inventory snapshot may be unloaded) and retry."
        )
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df.to_pickle(path)
    logger.info("  fetched %s: %d rows (cached → %s)", name, len(df), path)
    return df


def _load_or_query_incremental(
    name: str,
    sql_filename: str,
    key_cols: list[str],
    date_col: str,
    safety_weeks: int = 2,
    max_age_months: int = 12,
    post_load=None,
) -> pd.DataFrame:
    """Incremental loader for time-series queries with __FROM_DATE__ placeholder.

    On cold start (no pickle, or REFRESH_QUERIES): pulls a full max_age_months
    window via __FROM_DATE__ = today − max_age_months.

    On warm start: loads existing pickle, computes
    from_date = pickle[date_col].max() − safety_weeks (so late WMS corrections
    in recent weeks get re-pulled), runs the SQL with that lower bound, then
    concats + de-duplicates (newer rows win) + prunes rows older than
    max_age_months. Cuts the merchant_fc_week query from ~20+min full pull to
    ~1-2min for typical weekly refreshes.

    The SQL file MUST have an `'__FROM_DATE__'` literal that Python replaces
    with `'YYYY-MM-DD'` (quoted in the SQL). See merchant_fc_week.sql for the
    template.
    """
    from dateutil.relativedelta import relativedelta

    path = _cache_path(name)
    today = datetime.now().date()

    # TTL short-circuit: pickle younger than CACHE_TTL_HOURS skips the query
    # entirely (same as non-incremental _load_or_query). --refresh-queries
    # bypasses this and falls through to the incremental pull.
    if not REFRESH_QUERIES and _is_cache_fresh(path):
        age_min = (datetime.now().timestamp() - path.stat().st_mtime) / 60
        df = pd.read_pickle(path)
        logger.info("  cached %s: %d rows (age %.0fmin, TTL %dh) — skip query",
                    name, len(df), age_min, _ttl_hours(name))
        return df

    have_pickle = path.exists() and not REFRESH_QUERIES

    if have_pickle:
        existing = pd.read_pickle(path)
        if date_col in existing.columns and len(existing) > 0:
            last_date = pd.to_datetime(existing[date_col]).max().date()
            from_date = last_date - timedelta(weeks=safety_weeks)
            logger.info("  incremental %s: existing pickle has %d rows through %s; "
                        "pulling from %s (−%d week safety buffer)",
                        name, len(existing), last_date, from_date, safety_weeks)
        else:
            existing = None
            from_date = today - relativedelta(months=max_age_months)
            logger.info("  incremental %s: pickle exists but empty/missing date — cold pull from %s",
                        name, from_date)
    else:
        existing = None
        from_date = today - relativedelta(months=max_age_months)
        logger.info("  incremental %s: no pickle (or --refresh-queries) — cold pull from %s",
                    name, from_date)

    sql = load_sql(sql_filename).replace("'__FROM_DATE__'", f"'{from_date.isoformat()}'")
    fresh = run_query(sql)
    if post_load:
        fresh = post_load(fresh)
    logger.info("  fetched %s: %d new rows (from %s)", name, len(fresh), from_date)

    if existing is not None and len(existing) > 0:
        combined = pd.concat([existing, fresh], ignore_index=True)
        # Drop dupes — keep last (fresh data wins for overlapping rows)
        combined = combined.drop_duplicates(subset=key_cols, keep="last").reset_index(drop=True)
        # Prune rows older than max_age_months
        cutoff = pd.Timestamp(today - relativedelta(months=max_age_months))
        combined = combined[pd.to_datetime(combined[date_col]) >= cutoff].copy()
        logger.info("  merged %s: %d existing + %d fresh → %d after dedup+prune",
                    name, len(existing), len(fresh), len(combined))
    else:
        combined = fresh

    # Empty-result guard (same rationale as _load_or_query): never cache/return an
    # empty time series — fail loud, preserve any existing good pickle.
    if combined is None or len(combined) == 0:
        raise ValueError(
            f"{sql_filename} produced 0 rows (no existing pickle and an empty fresh "
            f"pull) — refusing to cache empty. Existing cache at {path} left untouched."
        )
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    combined.to_pickle(path)
    logger.info("  cached %s: %d rows → %s", name, len(combined), path)
    return combined


def _normalize_history(df: pd.DataFrame, units_col: str) -> pd.DataFrame:
    df = df.copy()
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    df["FulfillmentCenterId"] = pd.to_numeric(
        df["FulfillmentCenterId"], errors="coerce"
    ).astype("Int64")
    df["MonthStart"] = pd.to_datetime(df["MonthStart"]).dt.to_period("M")
    df[units_col] = pd.to_numeric(df[units_col], errors="coerce").fillna(0.0)
    return df


def load_history() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Last 12 months of per-(UserId, FCId, MonthStart) inbound + outbound.
    Cached to disk for CACHE_TTL_HOURS so re-runs don't need MFA."""
    inbound = _load_or_query(
        "hist_inbound", "hist_inbound_v2.sql",
        post_load=lambda d: _normalize_history(d, "Inbound_Units"),
    )
    outbound = _load_or_query(
        "hist_outbound", "hist_outbound_units.sql",
        post_load=lambda d: _normalize_history(d, "Outbound_Units"),
    )
    return inbound, outbound


def load_dim_packagetype() -> pd.DataFrame:
    """TypeId → TypeName + PEConversionFactor (cu ft per location).

    Preserves spelling from dbo.DIM_PackageType (e.g. 'Pallette' is not
    normalized to 'Pallet'). Used to build per-type loc projection columns.
    Cached for re-use without MFA."""
    def _norm(df):
        df = df.copy()
        df["TypeId"] = pd.to_numeric(df["TypeId"], errors="coerce").astype("Int64")
        df["PEConversionFactor"] = pd.to_numeric(
            df["PEConversionFactor"], errors="coerce"
        ).fillna(0.0)
        df["TypeName"] = df["TypeName"].astype(str).str.strip()
        return df
    df = _load_or_query("dim_packagetype", "dim_packagetype.sql", post_load=_norm)
    logger.info("  dim_packagetype types: %s", list(df["TypeName"]))
    return df


def load_merchant_fc_week() -> pd.DataFrame:
    """52 weeks of (UserId × FCId × WeekStart × IsPackagingMat) inbound +
    outbound + on-hand. Replaces a SKU-level Power BI query — see
    backend/queries/merchant_fc_week.sql for the optimization notes.

    Cached at the gastank-v2 cache path so the Site Occupancy view can read
    it without re-querying Synapse on every dashboard request.
    """
    def _norm(df):
        df = df.copy()
        df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
        df["FulfillmentCenterId"] = pd.to_numeric(
            df["FulfillmentCenterId"], errors="coerce"
        ).astype("Int64")
        df["WeekStart"] = pd.to_datetime(df["WeekStart"]).dt.date
        df["SiteName"] = df["SiteName"].astype(str).str.strip()
        df["IsPackagingMat"] = df["IsPackagingMat"].astype(str).str.strip()
        # Coerce all numeric metric cols, leave NaN→0 so downstream sums are safe
        for c in ["Inbound_Units", "Inbound_Cube",
                   "Outbound_Units_B2B", "Outbound_Units_B2C",
                   "Outbound_Units_Kitting", "Outbound_Units_Total",
                   "Outbound_Cube_B2B", "Outbound_Cube_B2C",
                   "Outbound_Cube_Kitting", "Outbound_Cube_Total",
                   "OnHand_Units", "OnHand_Cube", "OnHand_PalletEqs"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
        return df
    # Incremental backfill: pulls only weeks since last cached pickle (minus a
    # 2-week safety buffer for late WMS corrections), merges + dedups + prunes
    # rows older than 12 months. Cold-start (no pickle) falls back to full 12-mo
    # pull.  ~25 min → ~1-2 min on typical refreshes.
    df = _load_or_query_incremental(
        name="merchant_fc_week",
        sql_filename="merchant_fc_week.sql",
        key_cols=["UserId", "FulfillmentCenterId", "WeekStart", "IsPackagingMat"],
        date_col="WeekStart",
        safety_weeks=2,
        max_age_months=12,
        post_load=_norm,
    )
    logger.info("  merchant_fc_week: %d rows × %d cols", len(df), len(df.columns))
    return df


def load_dim_user_names() -> pd.DataFrame:
    """Broad UserId → CompanyName lookup from DIM_User.

    merchant_dim.sql filters to users with active inventory at SFN/IC FCs, so
    pipeline-only and hub-only merchants come back nameless. This query has
    no FC filter — it returns names for any user who's ever had a non-deleted
    inventory record. Used as the primary CompanyName source in
    attach_merchant_attrs(); merchant_dim names are kept as a final fallback.
    """
    def _norm(df):
        df = df.copy()
        df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
        df["CompanyName"] = df["CompanyName"].astype(str).str.strip()
        df = df[df["CompanyName"] != ""].drop_duplicates(subset=["UserId"], keep="first")
        return df
    df = _load_or_query("dim_user_names", "dim_user_names.sql", post_load=_norm)
    logger.info("  dim_user_names: %d rows", len(df))
    return df


def load_pipeline_recent_commitments() -> pd.DataFrame:
    """Per-UserId SF/JIRA pipeline commitment, WITHOUT the live-inventory
    exclusion merchant_pipeline.sql applies (see
    queries/pipeline_recent_commitments.sql for why). Feeds
    NEW_LITE_PIPELINE_RAMP only — every other consumer of pipeline data
    correctly keeps using the live-filtered merchant_pipeline sheet.
    """
    def _norm(df):
        df = df.copy()
        df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
        df["committed_PEs"] = pd.to_numeric(df["committed_PEs"], errors="coerce").fillna(0.0)
        df["committed_arrival_date"] = pd.to_datetime(df["committed_arrival_date"], errors="coerce")
        df = df[df["UserId"].notna() & (df["committed_PEs"] > 0)]
        if RAMP_COMMITMENT_EXCLUDE_UIDS:
            drop = df["UserId"].isin(RAMP_COMMITMENT_EXCLUDE_UIDS)
            if drop.any():
                for uid, grp in df[drop].groupby("UserId"):
                    logger.info("  ramp commitment DROPPED for UserId %s: %.0f PE across %d region(s) — %s",
                                uid, grp["committed_PEs"].sum(), len(grp),
                                RAMP_COMMITMENT_EXCLUDE_UIDS.get(int(uid), ""))
                df = df[~drop]
        return df
    df = _load_or_query("pipeline_recent_commitments", "pipeline_recent_commitments.sql", post_load=_norm)
    logger.info("  pipeline_recent_commitments: %d rows", len(df))
    return df


def load_unit_forecast_merchant() -> dict[tuple, dict[pd.Period, float]]:
    """Per-(UserId, FC_Id, Month) outbound forecast lookup.

    Reads the `unit_forecast_merchant` sheet from fallback.xlsx — populated
    by `/api/unit-forecast-merchant` from the Analytics DB (Date × FC ×
    UserID grain, 26-week horizon). Aggregates daily → monthly using the
    Total_Forecasted_Units column (= sum of B2B + D2C forecast).

    Returns:
        dict[(uid, fc_id, pd.Period('M'))] -> forecasted outbound units

    Falls back to an empty dict if the sheet is missing or empty — the
    projection loop then uses pure organic + seasonality (the prior behavior).
    """
    # unit_forecast_merchant now lives in a pickle sidecar
    # (data/cache/unit_forecast_merchant.pkl); read_big_sheet falls back to the
    # legacy xlsx sheet if the sidecar is absent.
    try:
        from backend.db import read_big_sheet
        df = read_big_sheet("unit_forecast_merchant")
    except Exception as e:
        logger.warning("unit_forecast_merchant unreadable (%s) "
                       "— outbound will use organic only", e)
        return {}
    if df.empty:
        logger.warning("unit_forecast_merchant sheet is empty — outbound will use organic only")
        return {}

    df = df.copy()
    df["UserID"] = pd.to_numeric(df["UserID"], errors="coerce")
    df["FC_Id"]  = pd.to_numeric(df["FC_Id"],  errors="coerce")
    # IMPORTANT: the upstream SQL leaves Total_Forecasted_Units at NULL/0 for
    # future months because the D2C side (u.B_units_est + u.NB_units_est) is
    # NULL there, and `positive_B2B + NULL = NULL` in SQL. The B2B component
    # IS populated. Recompute Total from the components after filling
    # missing-values with 0 — matches main.py's _coerce() workaround in the
    # /api/unit-forecast-merchant endpoint.
    for col in ("Forecasted_B2B_Units", "Forecasted_D2C_Units",
                "Total_Forecasted_Units"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    if "Forecasted_B2B_Units" in df.columns and "Forecasted_D2C_Units" in df.columns:
        df["Total_Forecasted_Units"] = (
            df["Forecasted_B2B_Units"] + df["Forecasted_D2C_Units"]
        )
    df = df.dropna(subset=["UserID", "FC_Id"])
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"])
    df["Month"] = df["Date"].dt.to_period("M")

    # DROP THE PARTIAL FINAL MONTH (2026-10-12). The Analytics forecast ends on
    # a specific DAY, not a month boundary, and this groupby sums whatever days
    # exist as if they were a whole month. On the 2026-10-12 build the horizon
    # ended 2027-04-06, so April 2027 carried SIX days — 6.47M units against a
    # 35-47M monthly norm, an ~82% understatement of outbound for that month.
    #
    # Because the engine floors inbound at outbound for established merchants
    # (`apply_floor`), understating outbound does not merely dent one month: it
    # drops the floor, so the month builds inventory and every later month
    # compounds from the higher base. Network in/out ran 3.52x in April against
    # 1.1-1.6x everywhere else — a +29.3M-unit phantom build, the single
    # largest contributor to a 1.54x eight-month network projection.
    #
    # A month is kept only if it has essentially all its calendar days. The
    # dropped month then falls through to the organic path, which is exactly
    # how May 2027 (entirely past the horizon) already behaved — so this makes
    # the boundary month consistent with the months after it instead of
    # inventing a near-zero-outbound cliff between them.
    _days = df.groupby("Month")["Date"].nunique()
    _expected = pd.Series(
        {m: m.days_in_month for m in _days.index}, dtype="float64"
    )
    _coverage = _days / _expected
    _partial = list(_coverage[_coverage < MIN_FORECAST_MONTH_COVERAGE].index)
    if _partial:
        for m in _partial:
            logger.warning(
                "  unit_forecast_merchant: DROPPING %s — only %d of %d days "
                "(%.0f%% coverage); summing it would understate outbound and "
                "inflate the inventory build. Falling back to organic.",
                m, int(_days[m]), int(_expected[m]), 100 * _coverage[m])
        df = df[~df["Month"].isin(_partial)]

    grp = (
        df.groupby(["UserID", "FC_Id", "Month"], as_index=False)
          ["Total_Forecasted_Units"].sum()
    )
    lookup: dict[tuple, float] = {}
    for _, r in grp.iterrows():
        uid   = int(r["UserID"])
        fc    = int(r["FC_Id"])
        month = r["Month"]
        v     = float(r["Total_Forecasted_Units"])
        lookup[(uid, fc, month)] = v

    n_keys = len(lookup)
    n_months = grp["Month"].nunique()
    logger.info("  unit_forecast_merchant: %d rows -> %d (uid,fc,month) keys "
                "across %d months", len(df), n_keys, n_months)
    return lookup


SITE_PREFIX_RE = re.compile(r"^([A-Z]{3})-(\d+)")


def _site_prefix(site_name: str) -> str | None:
    """Extract the airport-code prefix from a SiteName (e.g. 'ONT-17 Redlands (CA)' → 'ONT')."""
    if not isinstance(site_name, str):
        return None
    m = SITE_PREFIX_RE.match(site_name.strip())
    return m.group(1) if m else None


def _build_prefix_region_map(universe: pd.DataFrame) -> dict[str, str]:
    """Derive a {airport_prefix: dominant_region} map from universe.

    Used to fill Region for SiteNames that aren't in universe (new launches
    like ONT-17 that exist in merchant_pipeline.xlsx but haven't appeared in
    DIM_FulfillmentCenter yet). The mode of Region per prefix is the dominant
    answer — ONT → West Coast, BHX → UK, etc.
    """
    if universe is None or universe.empty or "SiteName" not in universe.columns:
        return {}
    region_col = next((c for c in ["RegionName", "Region"] if c in universe.columns), None)
    if not region_col:
        return {}
    df = universe[["SiteName", region_col]].copy()
    df["prefix"] = df["SiteName"].apply(_site_prefix)
    df = df.dropna(subset=["prefix", region_col])
    df = df[df[region_col].astype(str).str.strip() != ""]
    if df.empty:
        return {}
    # Mode per prefix (most common region for the prefix)
    out = (df.groupby("prefix")[region_col]
            .agg(lambda s: s.value_counts().index[0])
            .to_dict())
    logger.info("  prefix→region map: %d prefixes (e.g. %s)",
                len(out), ", ".join(f"{k}={v}" for k, v in list(out.items())[:5]))
    return out


def _site_plan_lookup() -> pd.DataFrame:
    """Build a SiteName → (Region, Code, FCId) map from data/Site Plan.xlsx.

    Site Plan has a header row at index 1 (row 0 is a banner). The 'Airport
    Code' column is the per-site identifier ('ONT-17', 'LAX-1', etc.) and
    matches the prefix of universe.SiteName ('ONT-17 Redlands (CA)') — we
    join on prefix, not full SiteName, since Site Plan's 'Location: Name'
    column is descriptive and doesn't match the universe format.
    """
    plan_path = Path(__file__).resolve().parent.parent / "data" / "Site Plan.xlsx"
    if not plan_path.exists():
        logger.info("  Site Plan.xlsx not present — skipping new-launch fallback")
        return pd.DataFrame(columns=["prefix", "Region_plan", "Code_plan", "FCId_plan"])
    try:
        # Header row is located, not assumed: the SITE PLAN tab carries it on
        # row 3, the old Sheet1 file on row 2 (see db.site_plan_sheet).
        from backend.db import site_plan_header_index, SITE_PLAN_SHEETS
        import openpyxl as _ox
        _names = _ox.load_workbook(plan_path, read_only=True).sheetnames
        _sheet = next((n for n in SITE_PLAN_SHEETS if n in _names), 0)
        sp = pd.read_excel(plan_path, engine="openpyxl", sheet_name=_sheet,
                           header=site_plan_header_index())
        sp.columns = [str(c).strip() for c in sp.columns]
    except Exception as e:
        logger.warning("  Site Plan.xlsx read failed: %s", e)
        return pd.DataFrame(columns=["prefix", "Region_plan", "Code_plan", "FCId_plan"])
    if "Airport Code" not in sp.columns:
        logger.warning("  Site Plan.xlsx missing 'Airport Code' column; skipping fallback")
        return pd.DataFrame(columns=["prefix", "Region_plan", "Code_plan", "FCId_plan"])
    out = pd.DataFrame({
        "Code_plan":   sp["Airport Code"].astype(str).str.strip(),
        "Region_plan": sp["Dom Region"].astype(str).str.strip() if "Dom Region" in sp.columns else "",
        "FCId_plan":   pd.to_numeric(sp.get("FC ID"), errors="coerce").astype("Int64")
                       if "FC ID" in sp.columns else pd.Series([pd.NA]*len(sp), dtype="Int64"),
    })
    out = out[out["Code_plan"].str.len() > 0]
    # Match the universe-prefix format (3-letter airport + dash + number, e.g.
    # 'ONT-17'). Site Plan rows like 'NA-5' are upstream/hub-only and won't
    # match anything in the gastank universe, so we drop them defensively.
    out["prefix"] = out["Code_plan"].apply(_site_prefix)
    out = out.dropna(subset=["prefix"]).drop_duplicates(subset=["prefix"], keep="first")
    logger.info("  Site Plan fallback: %d prefix entries", len(out))
    return out[["prefix", "Region_plan", "Code_plan", "FCId_plan"]]






def load_excel_state() -> dict[str, pd.DataFrame]:
    """Load the gastank's input state. LIVE QUERIES, not fallback.xlsx.

    NAME KEPT for its ~handful of callers; it no longer touches Excel.

    WHY (2026-09-14, user directive "get away from the UI, rely on live
    queries"). These five datasets used to be read from data/fallback.xlsx,
    which only got written by the FastAPI server's /api/refresh background
    load or by the one-off build_fallback.py. Nothing in the gastank's own
    operational path refreshed them, so they drifted silently:

      - `universe` was stale enough that ATL-14 / LTN-2 / RTM-2 were invisible
        to the build despite holding live inventory — 1,121 PE of current
        position plus ~3,100 PE of unseen ramp commitments.
      - `historical` (the capacity denominator behind Total_PE_Capacity /
        Reach_PE_Capacity) is documented in CLAUDE.md as lagging "by weeks",
        which is why brand-new sites showed occupancy with a blank fill %.

    Now every one goes through _load_or_query: live SQL, 12h pickle cache,
    empty-result guard, and a loud stale-cache fallback if Synapse rejects the
    connect. Staleness is logged rather than silent — the whole point.

    user_breakdown stays on its pickle sidecar: the query only returns 14 days,
    but the sidecar accumulates months of history that the accuracy tooling
    (score_forecast_accuracy.py, the 4-week reliability work) depends on. It is
    topped up by backend/_refresh_gastank_inputs.py, not by this function.
    """
    # ── MIGRATION PARKED 2026-09-14 — do not re-enable without re-running the
    # A/B check. Swapping these five to live queries was attempted and REVERTED
    # the same day because an A/B against the Excel path found three material
    # mismatches, any one of which would have silently changed the build:
    #
    #   historical         ROOT CAUSE FOUND 2026-09-23 — it was NOT a SQL
    #                      problem. historical.sql is a format template with a
    #                      '{start_date}' placeholder; the failing caller
    #                      (db.load_data) passed it unsubstituted, so Synapse
    #                      received the literal string '{start_date}' and threw
    #                      ODBC 241 ("conversion failed when converting date
    #                      and/or time from character string"), returning 0
    #                      rows vs 41,288 from Excel. The original triage
    #                      searched for a '__FROM_DATE__' placeholder, didn't
    #                      find one, and wrongly concluded substitution wasn't
    #                      involved — the placeholder is just named differently.
    #                      main.py and refresh_historical_direct.py always
    #                      substituted it and always worked. Both broken callers
    #                      (db.load_data, dump_historical) now substitute
    #                      db.HISTORY_START_DATE. With that fixed the live query
    #                      returns fine (5,258 rows for a 10-week incremental,
    #                      ~59 min — it is SLOW, which is the real reason not to
    #                      put it in the hot path).
    #                      Consequence of the stale sheet, for scale: capacity
    #                      had drifted 57 days (max weekstart 2026-07-28) and
    #                      was understating network capacity by ~62,000 PE —
    #                      ONT-16 read 424% of reach capacity (real: 35.7%) and
    #                      ARR-1 133.7% (real: 56.6%). Refresh the sheet with
    #                      `python -m backend.refresh_historical_direct`; this
    #                      is the capacity denominator and it only feeds
    #                      Reach Fill % + the reach_capacity sheet, so a refresh
    #                      moves no PE projection.
    #   universe           live 110 rows vs Excel 72. A partial reimplementation
    #                      of the Hub/LTS filter was used instead of
    #                      transform.clean_universe, which ALSO drops null/blank
    #                      SiteName ('Not in FMS' rows from the scorecard union)
    #                      and de-dupes on SiteName. Fix is to call
    #                      clean_universe verbatim — cheap, but unvalidated.
    #   merchant_dim       live 3,719 vs Excel 4,429. The Excel sheet is an
    #                      accumulating key-merge, so it retains ~710 merchants
    #                      that have since left the query's active cohort. Going
    #                      live-only drops their name/tenure/category. Needs a
    #                      decision, not just a code change.
    #   merchant_pipeline  live 9,605 (post-dedup) vs Excel 8,286. Unexplained —
    #                      may just be live SF/JIRA churn between snapshots, but
    #                      +1,319 rows of pipeline demand is too big to assume.
    #
    # The stale-cache fallback added to _load_or_query the same day IS kept and
    # is a net win for the six queries that were already live.
    #
    # The universe staleness that motivated all of this (ATL-14/LTN-2/RTM-2
    # invisible, 1,121 PE + ~3,100 PE of unseen ramp commitments) is ALREADY
    # FIXED by a different, validated route: refresh_universe_sheet.refresh_universe()
    # now runs as step 1/6 of _refresh_gastank_inputs and writes a fresh
    # universe INTO fallback.xlsx. So the Excel read below gets current data.
    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Need {EXCEL_FILE}. Run `python -m backend.build_fallback` first."
        )
    logger.info("Loading current state from %s", EXCEL_FILE)
    sheets: dict[str, pd.DataFrame] = {}
    for name in ["universe", "merchant_dim", "merchant_pipeline", "inbound_wro"]:
        try:
            sheets[name] = pd.read_excel(EXCEL_FILE, sheet_name=name, engine="openpyxl")
        except Exception as e:
            logger.warning("  could not read sheet %s: %s", name, e)
            sheets[name] = pd.DataFrame()

    if "FulfillmentCenterTypeDesc" in sheets["universe"].columns:
        sheets["universe"] = sheets["universe"][~sheets["universe"][
            "FulfillmentCenterTypeDesc"].isin({"Hub", "Long Term Storage"})].copy()

    # The WRO book prefers the Power BI "Est Pallets" basis over the sheet's dims-derived
    # cube — same WROs (units agree to 0.1%), sound PE. See backend/wro_book.py for the
    # reconciliation and for the overdue-dating policy. Falls back to the sheet just read.
    try:
        from backend.wro_book import load_wro_book, log_wro_book
        _wro_df, _wro_meta = load_wro_book(universe=sheets["universe"])
        sheets["inbound_wro"] = _wro_df
        log_wro_book(_wro_meta)
    except Exception as e:
        logger.warning("WRO book: %s — keeping the inbound_wro sheet as read", e)

    # Accumulating sidecar — see docstring.
    try:
        from backend.db import read_big_sheet
        sheets["user_breakdown"] = read_big_sheet("user_breakdown")
    except Exception as e:
        logger.warning("  could not read user_breakdown sidecar: %s", e)
        sheets["user_breakdown"] = pd.DataFrame()

    return sheets


# ─── Current state aggregation ──────────────────────────────────────────────

def aggregate_current_state(
    user_brkd: pd.DataFrame, dim_pkg: pd.DataFrame
) -> pd.DataFrame:
    """Latest snapshot per (Site, UserId), with one column per DIM_PackageType.Type
    holding loc count (e.g. 'Bin slot', 'Pallette', 'Shelf', ...)."""
    df = user_brkd.copy()
    df["UserId"]    = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    df["TypeId"]    = pd.to_numeric(df["TypeId"], errors="coerce").fillna(-1).astype(int)
    df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce")
    for c in ["Product_cube_stored", "units_stored", "loc_count",
              "reach_occ_loc_count", "true_dist_SKUs"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    df = df[df["UserId"].notna() & ~df["UserId"].isin(EXCLUDED_USERIDS)]

    latest_date = df["weekstart"].max()
    df = df[df["weekstart"] == latest_date].copy()

    type_id_to_name = dict(zip(dim_pkg["TypeId"], dim_pkg["TypeName"]))
    df["TypeName"] = df["TypeId"].map(type_id_to_name)
    # Rows with TypeIds not in DIM_PackageType become 'Unknown_<id>'
    df["TypeName"] = df["TypeName"].fillna(df["TypeId"].apply(lambda x: f"Unknown_{x}"))

    keys = ["SiteName", "regionname", "UserId"]
    base = df.groupby(keys, dropna=False, as_index=False).agg(
        StoredUnits=("units_stored", "sum"),
        VolumeStored=("Product_cube_stored", "sum"),
        TotalLocations=("loc_count", "sum"),
        ReachableLocations=("reach_occ_loc_count", "sum"),
        SKUs=("true_dist_SKUs", "max"),
    )

    # Per-type loc count, one column per TypeName from DIM_PackageType
    locs_pivot = (
        df.groupby(keys + ["TypeName"], dropna=False, as_index=False)["loc_count"]
        .sum()
        .pivot_table(index=keys, columns="TypeName",
                     values="loc_count", fill_value=0.0)
        .reset_index()
    )

    cur = base.merge(locs_pivot, on=keys, how="left")
    cur["ACU"] = np.where(cur["StoredUnits"] > 0,
                          cur["VolumeStored"] / cur["StoredUnits"], 0.0)
    cur["UnitsPerLoc"] = np.where(cur["TotalLocations"] > 0,
                                  cur["StoredUnits"] / cur["TotalLocations"], 0.0)
    cur["snapshot_date"] = pd.Timestamp(latest_date).date().isoformat()
    return cur


def attach_merchant_attrs(
    cur: pd.DataFrame, merch_dim: pd.DataFrame, universe: pd.DataFrame,
    dim_user_names: pd.DataFrame | None = None,
    site_plan: pd.DataFrame | None = None,
    prefix_region_map: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Join merchant attributes + site code/region/FCId.

    CompanyName resolution order (first non-empty wins):
      1. dim_user_names (broad DIM_User lookup — preferred)
      2. merch_dim       (existing-only, narrower)
      3. cur's existing CompanyName (e.g. pipeline rows carry their own)

    Region/Code resolution order:
      1. universe (active SFN/IC FCs from DIM_FulfillmentCenter)
      2. site_plan (data/Site Plan.xlsx, joined by airport-code prefix —
         covers new launches like ONT-17 that have an entry in Site Plan
         but no row yet in DIM_FC)
      3. prefix_region_map (derived from universe — fallback when even Site
         Plan doesn't have the prefix; e.g. ONT-17 → 'West Coast' from the
         dominant region of other ONT-* sites)
    """
    out = cur.copy()
    if not merch_dim.empty:
        keep = [c for c in [
            "UserId", "CompanyName", "Parent_Account", "Merchant_Tenure",
            "Fin_segment", "Ipp_flag", "Hazmat_flag", "GMP_GFSI_flag",
            "PlanningCategory", "SupportManagerName",
        ] if c in merch_dim.columns]
        m = merch_dim[keep].copy()
        m["UserId"] = pd.to_numeric(m["UserId"], errors="coerce").astype("Int64")
        m = m.drop_duplicates(subset=["UserId"], keep="first")
        out = out.merge(m, on="UserId", how="left", suffixes=("", "_md"))
    for col in ["CompanyName", "Parent_Account", "Merchant_Tenure",
                "Fin_segment", "PlanningCategory", "Ipp_flag",
                "Hazmat_flag", "GMP_GFSI_flag"]:
        if col not in out.columns:
            out[col] = ""

    # DIM_User name override — primary source for CompanyName. Fills any blank
    # left by merch_dim (which excludes pipeline-only / hub-only / inactive
    # users) and overrides any non-DIM_User name to keep naming consistent
    # network-wide.
    if dim_user_names is not None and not dim_user_names.empty:
        d = dim_user_names[["UserId", "CompanyName"]].rename(
            columns={"CompanyName": "CompanyName_du"}
        ).copy()
        d["UserId"] = pd.to_numeric(d["UserId"], errors="coerce").astype("Int64")
        out = out.merge(d, on="UserId", how="left")
        out["CompanyName"] = (out["CompanyName_du"]
                              .fillna(out["CompanyName"])
                              .replace({"": None})
                              .fillna(out["CompanyName"]))
        out = out.drop(columns=["CompanyName_du"])

    keep_u = [c for c in ["SiteName", "SC_SiteCode", "FulfillmentCenterId",
                          "RegionName"] if c in universe.columns]
    u = universe[keep_u].drop_duplicates(subset=["SiteName"]).copy()
    u = u.rename(columns={"SC_SiteCode": "Code", "RegionName": "Region_universe",
                           "FulfillmentCenterId": "FulfillmentCenterId_u"})
    u["FulfillmentCenterId_u"] = pd.to_numeric(
        u["FulfillmentCenterId_u"], errors="coerce"
    ).astype("Int64")
    out = out.merge(u, on="SiteName", how="left")
    # Coalesce: prefer existing FulfillmentCenterId (e.g. pipeline_only rows already have it),
    # fall back to universe's value
    if "FulfillmentCenterId" in out.columns:
        out["FulfillmentCenterId"] = pd.to_numeric(
            out["FulfillmentCenterId"], errors="coerce"
        ).astype("Int64")
        out["FulfillmentCenterId"] = out["FulfillmentCenterId"].fillna(
            out["FulfillmentCenterId_u"]
        )
    else:
        out["FulfillmentCenterId"] = out["FulfillmentCenterId_u"]
    out["Region"] = out["Region_universe"].fillna(out.get("regionname"))

    out["_prefix"] = out["SiteName"].apply(_site_prefix)

    # Region fallback chain for sites not in universe:
    # 1. prefix_region_map (universe-derived) — wins because universe is the
    #    canonical source for the dashboard's region nomenclature
    #    ("West Coast", not Site Plan's "SoCal")
    # 2. Site Plan's "Dom Region" — last resort if even prefix_map misses
    if prefix_region_map:
        prefix_region = out["_prefix"].map(prefix_region_map)
        out["Region"] = out["Region"].fillna(prefix_region)

    # Site Plan fallback — joined by airport-code prefix. Used for Code/FCId
    # only (not Region — see above) so naming stays consistent with universe.
    if site_plan is not None and not site_plan.empty:
        out = out.merge(site_plan, left_on="_prefix", right_on="prefix", how="left",
                         suffixes=("", "_sp"))
        out["Region"] = out["Region"].fillna(out.get("Region_plan"))
        if "Code" in out.columns:
            out["Code"] = out["Code"].fillna(out.get("Code_plan"))
        else:
            out["Code"] = out.get("Code_plan")
        out["FulfillmentCenterId"] = out["FulfillmentCenterId"].fillna(
            out.get("FCId_plan")
        )
        out = out.drop(columns=[c for c in ["Region_plan", "Code_plan", "FCId_plan",
                                              "prefix"]
                                if c in out.columns])

    out = out.drop(columns=[c for c in ["Region_universe", "regionname",
                                         "FulfillmentCenterId_u", "_prefix"]
                            if c in out.columns])
    return out


# ─── Pipeline site resolution (stale-SF-FC correction) ──────────────────────

def resolve_pipeline_sites(pipeline: pd.DataFrame, cur: pd.DataFrame) -> pd.DataFrame:
    """Rewrite stale Salesforce FCs on pipeline rows to the actually-receiving site.

    SITE RE-ROUTING (2026-07-06, validated; hoisted to source-frame level
    2026-07-13): for partially-arrived merchants the SF pipeline row's FC is
    almost always the STALE pre-pivot site (e.g. uid 411549 stores at DFW-12,
    pipeline says LAS-1). A row is re-routed when ALL of:
      - expected_arrival within [today − RAMP_LOOKBACK_DAYS, today +
        RAMP_WINDOW_FUTURE_DAYS] — the "arriving now" window; stale rows
        outside it stay put (they're phantom-filtered downstream),
      - committed cube = max(EstimatedCube, PEs × RAMP_CUFT_PER_PE) > 0
        (no upper bound — RAMP_MAX_PE was retired 2026-08-31; a flat size cap
        blocked legitimate large onboards as hard as bad data, see
        NEW_LITE_PIPELINE_RAMP for the self-correcting replacement),
      - the merchant stores (VolumeStored > 0) at EXACTLY ONE site, and
      - NONE of the merchant's in-window pipeline FCs match that site
        (multi-site merchants / any exact match = ambiguous, could be a
        genuine expansion — leave untouched).
    Rewrites FulfillmentCenterId + SiteName and sets `rerouted=True` on those
    rows (all other rows get `rerouted=False`).

    Called ONCE in main(), before ANY consumer reads the frame, so the
    correction propagates everywhere without special-casing: the stale-FC
    pipeline_only twin dies in extract_pipeline_only's current-state filter
    (the corrected (uid, SiteName) now matches current_state), committed
    inbound (aggregate_pipeline_arrivals_by_month) books at the receiving
    site, the new_lite ramp target keys exactly on (uid, fc), and the uid's
    OTHER rows — e.g. a genuine far-future commitment at a third FC — keep
    their stated destination and their EstimatedCube.
    """
    out = pipeline.copy()
    out["rerouted"] = False
    if not NEW_LITE_PIPELINE_RAMP or out.empty or cur is None or cur.empty:
        return out

    uid_n = pd.to_numeric(out["UserId"], errors="coerce")
    fc_n = pd.to_numeric(out["FulfillmentCenterId"], errors="coerce")
    est = pd.to_numeric(out["EstimatedCube"], errors="coerce").fillna(0.0)
    pes = (pd.to_numeric(out["PEs"], errors="coerce").fillna(0.0)
           if "PEs" in out.columns else pd.Series(0.0, index=out.index))
    arrival = pd.to_datetime(out["expected_arrival"], errors="coerce")
    lo = pd.Timestamp(datetime.today().date()) - pd.Timedelta(days=RAMP_LOOKBACK_DAYS)
    hi = pd.Timestamp(datetime.today().date()) + pd.Timedelta(days=RAMP_WINDOW_FUTURE_DAYS)
    commit = np.maximum(est, pes * RAMP_CUFT_PER_PE)
    eligible = (arrival.notna() & (arrival >= lo) & (arrival <= hi)
                & (commit > 0)
                & uid_n.notna() & (uid_n > 0) & fc_n.notna())
    if not eligible.any():
        return out

    # Storage topology for the in-window uids: which sites do they already
    # store at? cur's UserId/FulfillmentCenterId are Int64 and VolumeStored is
    # numeric by construction (aggregate_current_state / attach_merchant_attrs).
    elig_uids = {int(u) for u in uid_n[eligible]}
    cs = cur[(cur["VolumeStored"] > 0)
             & cur["UserId"].isin(elig_uids)
             & cur["FulfillmentCenterId"].notna()
             & cur["SiteName"].notna()]
    single_site: dict[int, tuple[int, str]] = {}   # uid -> (fc, site) when exactly one
    for u, g in cs.groupby("UserId"):
        fcs = set(g["FulfillmentCenterId"].astype(int))
        if len(fcs) == 1:
            fc_i = next(iter(fcs))
            single_site[int(u)] = (fc_i, str(g["SiteName"].iloc[0]))

    # uid -> set of in-window pipeline FCs (the re-route decision set)
    uid_fcs: dict[int, set[int]] = {}
    for u, f in zip(uid_n[eligible], fc_n[eligible]):
        uid_fcs.setdefault(int(u), set()).add(int(f))
    reroute_to = {u: dest for u, dest in single_site.items()
                  if dest[0] not in uid_fcs.get(u, set())}
    if not reroute_to:
        return out

    n_rows, hit_uids = 0, set()
    for idx in out.index[eligible]:
        u = int(uid_n.at[idx])
        dest = reroute_to.get(u)
        if dest is None:
            continue
        fc_new, site_new = dest
        logger.info("pipeline site-resolve: uid=%d %s (FC %s) -> %s (FC %d), "
                    "arrival=%s, commit=%.0f cuft",
                    u, out.at[idx, "SiteName"], out.at[idx, "FulfillmentCenterId"],
                    site_new, fc_new, arrival.at[idx].date(), commit.at[idx])
        out.at[idx, "FulfillmentCenterId"] = fc_new
        out.at[idx, "SiteName"] = site_new
        out.at[idx, "rerouted"] = True
        n_rows += 1
        hit_uids.add(u)
    logger.info("pipeline site-resolve: %d row(s) across %d uid(s) re-routed "
                "to their receiving site", n_rows, len(hit_uids))
    return out


# ─── Pipeline-only universe (merchants not in current_state) ────────────────

def extract_pipeline_only(
    pipeline: pd.DataFrame, current_state: pd.DataFrame, dim_pkg: pd.DataFrame
) -> pd.DataFrame:
    """Pipeline merchants with EstimatedCube > 0 not yet in current_state.

    Returns rows shaped like current_state (zeros for current cube/locs)
    plus pipeline forecast fields used by forecast_pipeline_only().
    """
    if pipeline.empty:
        return pd.DataFrame()
    df = pipeline.copy()
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    df["FulfillmentCenterId"] = pd.to_numeric(
        df["FulfillmentCenterId"], errors="coerce"
    ).astype("Int64")
    for c in ["EstimatedCube", "SKUs", "SPM", "UPO", "PEs",
              "Exp_Pallet_Locs", "Exp_Shelf_Locs", "Exp_Bin_Locs"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    df["expected_arrival"] = pd.to_datetime(df["expected_arrival"], errors="coerce")
    today = pd.Timestamp(datetime.today().date())
    cutoff = today - pd.Timedelta(days=60)  # drop stuck/abandoned overdue pipeline
    df = df[
        df["UserId"].notna()
        & (~df["UserId"].isin(EXCLUDED_USERIDS))
        & (df["EstimatedCube"] > 0)
        & df["FulfillmentCenterId"].notna()
        & df["expected_arrival"].notna()
        & (df["expected_arrival"] >= cutoff)
    ]
    # Snap past-dated arrivals (within 60d window) to today so the projection
    # reflects "they're arriving now, not when SF said"
    df.loc[df["expected_arrival"] < today, "expected_arrival"] = today

    have = set(zip(current_state["UserId"].astype("Int64"),
                   current_state["SiteName"]))
    df = df[~df.apply(
        lambda r: (r["UserId"], r.get("SiteName")) in have, axis=1
    )].copy()

    # Initialise zeroed loc-type columns matching current_state schema
    for tname in dim_pkg["TypeName"]:
        if tname not in df.columns:
            df[tname] = 0.0

    df["StoredUnits"]        = 0.0
    df["VolumeStored"]       = 0.0
    df["TotalLocations"]     = 0.0
    df["ReachableLocations"] = 0.0
    df["ACU"]                = 0.0  # filled in via category default later
    df["UnitsPerLoc"]        = 0.0
    df["snapshot_date"]      = "(pipeline_only)"
    df["Region"]             = df.get("Region", "")
    df = df.rename(columns={"SiteName": "SiteName"})

    # Pipeline arrival fields stay on the row for forecast_pipeline_only()
    return df


# ─── Bucket classification ──────────────────────────────────────────────────

def classify_bucket(
    row: pd.Series,
    today_period: pd.Period,
    out_pivot: pd.DataFrame,
    in_pivot: pd.DataFrame,
) -> str:
    """Return one of {"established", "new_lite", "pipeline_only", "deadwood"}.

    out_pivot / in_pivot are (UserId, FCId) × MonthStart pivots used to read
    history depth without re-grouping per row.
    """
    if row.get("snapshot_date") == "(pipeline_only)":
        return "pipeline_only"

    tenure = row.get("Merchant_Tenure", "")
    uid = row["UserId"]
    fc = row.get("FulfillmentCenterId")

    if tenure == DEADWOOD_TENURE_LABEL:
        # Deadwood test: zero outbound across last 90 days. Includes current
        # partial month (today_period) so a merchant who shipped this month
        # isn't misclassified.
        recent_months = [today_period - i for i in range(0, 3)]
        if (uid, fc) in out_pivot.index:
            recent = sum(out_pivot.loc[(uid, fc)].get(m, 0) for m in recent_months)
        else:
            recent = 0
        if recent == 0:
            return "deadwood"

        # Established gates on OUTBOUND month-count, not inbound. Outbound is
        # daily-grain so a regular-shipping merchant has full 12 months of
        # signal even if their inbound only fires every 4–8 weeks.
        if (uid, fc) in out_pivot.index:
            non_zero = (out_pivot.loc[(uid, fc)] > 0).sum()
        else:
            non_zero = 0
        if non_zero >= ESTABLISHED_MIN_HISTORY:
            return "established"
        return "new_lite"

    return "new_lite"


# ─── Per-bucket forecast paths ──────────────────────────────────────────────

def cap_outlier_baseline(
    baseline_in: float, baseline_out: float, current_units: float
) -> float:
    """Sanity-cap a merchant's projected monthly inbound at
    max(StoredUnits, RATIO × baseline_out). Returns input unchanged when the
    cap is disabled (RATIO=0) or both bounds are zero (truly new merchant —
    can't compute a sane cap)."""
    if OUTLIER_INBOUND_OUTBOUND_RATIO <= 0:
        return baseline_in
    cap = max(current_units, OUTLIER_INBOUND_OUTBOUND_RATIO * baseline_out)
    if cap > 0:
        return min(baseline_in, cap)
    return baseline_in


def load_reach_capacity(historical: pd.DataFrame | None = None) -> pd.DataFrame:
    """Per-site location capacity — BOTH reachable-only (`Total_reachable_locs`)
    and all-created (`CreatedLocations`) — at each site's latest weekstart,
    summed over TypeId. `Total_reachable_locs` is the same denominator the
    dashboard's Loc Fill Rate % uses; `CreatedLocations` feeds the live
    Total_PE_Capacity cross-validation added 2026-09-01 (see
    build_momentum_overlay.py) so the GlidePath export no longer depends on the
    static, hand-maintained data/site_pe_capacity.csv — confirmed that file was
    understating capacity at several sites (5 already over 100% at "Now" using
    the static figure, 0 using this live one).

    SOURCE CHANGED 2026-09-14: pass the LIVE `historical` frame (from
    load_excel_state) instead of letting this read fallback.xlsx. The cached
    sheet is documented in CLAUDE.md as lagging "by weeks", which is exactly
    why brand-new sites (ATL-14 / LTN-2 / RTM-2) reported real occupancy with
    a blank fill % — occupancy known, denominator missing. Falls back to the
    Excel sheet only if no frame is passed, so older callers still work.

    Returns a DataFrame with columns [SiteName, Total_reachable_locs,
    CreatedLocations]. Sites genuinely absent from historical (a launch with no
    snapshot yet) are simply missing."""
    cols = ["SiteName", "Total_reachable_locs", "CreatedLocations"]
    try:
        if historical is not None and not historical.empty:
            need = ["weekstart", "SiteName", "Total_reachable_locs", "CreatedLocations"]
            missing = [c for c in need if c not in historical.columns]
            if missing:
                raise KeyError(f"historical frame missing {missing}")
            h = historical[need].copy()
        else:
            logger.warning("load_reach_capacity: no live historical frame passed — "
                           "falling back to the (possibly weeks-stale) Excel sheet")
            h = read_sheet_cached(EXCEL_FILE, "historical",
                                  usecols=["weekstart", "SiteName",
                                           "Total_reachable_locs", "CreatedLocations"])
        h["weekstart"] = pd.to_datetime(h["weekstart"], errors="coerce")
        h = h.dropna(subset=["weekstart"])
        mask = h.groupby("SiteName")["weekstart"].transform("max") == h["weekstart"]
        cap = (h[mask].groupby("SiteName")[["Total_reachable_locs", "CreatedLocations"]]
                      .sum(min_count=1))
        cap = cap[(cap["Total_reachable_locs"] > 0) | (cap["CreatedLocations"] > 0)]
        return cap.reset_index()[cols]
    except Exception as e:
        logger.warning("reachable-capacity load failed (Reach Fill %% omitted): %s", e)
        return pd.DataFrame(columns=cols)


def _loc_val(v) -> float:
    """NaN-safe float coercion. `float(x) or 0.0` does NOT work here — NaN is
    truthy in Python's `or`, so it leaks through and poisons downstream sums
    (see the proportional-growth allocator in build_projections)."""
    if v is None:
        return 0.0
    try:
        f = float(v)
        return f if f == f else 0.0  # NaN guard
    except (TypeError, ValueError):
        return 0.0


def fit_trend(values: pd.Series, n: int = TREND_MONTHS) -> tuple[float, float]:
    """Linear slope+intercept of last n entries. Returns (level_at_last, slope_per_month).

    `values` is indexed by pd.Period (sorted ascending). Empty / all-zero series
    returns (0, 0).
    """
    if values.empty:
        return 0.0, 0.0
    tail = values.iloc[-n:] if len(values) >= n else values
    if tail.sum() == 0 or len(tail) < 2:
        return float(tail.mean() if not tail.empty else 0.0), 0.0
    x = np.arange(len(tail))
    slope, intercept = np.polyfit(x, tail.values.astype(float), 1)
    level_at_last = intercept + slope * (len(tail) - 1)
    # A linear fit that extrapolates BELOW ZERO has left its valid range; it has
    # not forecast zero. Clamping it to 0 asserted "this merchant receives
    # nothing for the next eight months" for 638 established merchant-sites
    # holding 10,896 PE — every one of which has non-zero receipts inside the
    # very window being fitted (the all-zero case returns earlier, above). Those
    # rows then showed as perfectly flat lines held up only by
    # INVENTORY_FLOOR_AT_CURRENT: the model had no opinion while presenting one.
    # Fall back to an OBSERVED statistic instead of an asserted zero — the mean
    # of the window's non-zero months, which is what the merchant actually
    # received when they received anything. Still well below the fitted level
    # for a declining merchant, so it does not undo the decline.
    if level_at_last <= 0:
        _nz = tail[tail > 0]
        return float(_nz.mean()) if len(_nz) else 0.0, float(slope)
    return float(level_at_last), float(slope)


def _clip_seasonality_idx(idx: float) -> float:
    return min(float(idx), SEASONALITY_IDX_MAX)


def merchant_seasonality(
    history_pivot_row: pd.Series, future_months: list[pd.Period]
) -> dict[pd.Period, float]:
    """Per-merchant seasonality idx: prior_year_value / mean(non-zero months).

    history_pivot_row is one merchant's row from a (UserId, FCId) × MonthStart
    pivot. Months where prior_year value is 0 are treated as missing data
    (omitted from result), so the caller falls back to region/network idx
    rather than zeroing the forecast on a single data gap. Result is clipped
    to [SEASONALITY_IDX_MIN, SEASONALITY_IDX_MAX] so a single outlier month
    can't drag the projection to zero or to runaway growth.
    """
    today_p = pd.Period(datetime.today(), freq="M")
    non_zero = history_pivot_row[
        (history_pivot_row.index != today_p) & (history_pivot_row > 0)
    ]
    if non_zero.empty:
        return {}
    avg = non_zero.mean()
    if not np.isfinite(avg) or avg <= 0:
        return {}
    out: dict[pd.Period, float] = {}
    for fm in future_months:
        prior = fm - 12
        if prior not in history_pivot_row.index:
            continue            # genuinely no observation — caller uses network idx
        v = history_pivot_row[prior]
        if pd.isna(v):
            continue            # ditto
        if v > 0:
            out[fm] = _clip_seasonality_idx(float(v) / float(avg))
        else:
            # OBSERVED ZERO (2026-11-03). A zero prior-year month used to be
            # skipped like a missing one, so the caller fell back to the network
            # index of ~1.0 and projected an AVERAGE month of receipts into a
            # month this merchant historically received nothing. Measured on the
            # 2026-11-02 build: 32% of all projected organic inbound —
            # 143,956 PE — landed in months with zero prior-year receipts, while
            # the months they genuinely do receive were projected at 0.808x of
            # what actually happened. The total roughly survived and the PHASING
            # did not, which is the only thing a seasonal index is for.
            # Zero is the MODAL observation for inbound (median 10 of 12 months
            # across all merchant-sites), because it is the weeks between
            # trucks — not a data gap. An intermittent merchant should project
            # intermittently.
            out[fm] = 0.0
    return out


def aggregate_baseline(
    history: pd.DataFrame, units_col: str, group_keys: list[str]
) -> pd.DataFrame:
    """Helper for parent / category baselines.

    Returns one row per group_keys with:
        monthly_avg          — typical *per-merchant* monthly value (baseline)
        _group_seas_avg      — group total avg, used as denominator for idx
        <Period>             — group total for that month (numerator for idx)

    Splitting these matters: when a new_lite merchant falls back to its parent
    or planning category, we want the typical merchant-month value as the
    baseline (not the group's summed total). Seasonality stays a unitless
    ratio computed from group totals.
    """
    if history.empty:
        return pd.DataFrame()

    today_period = pd.Period(datetime.today(), freq="M")
    df = history[history["MonthStart"] != today_period]
    if df.empty:
        return pd.DataFrame()

    # Per-merchant monthly value, then average across merchants in the group
    per_merch_monthly = (
        df.groupby(["UserId", "FulfillmentCenterId", "MonthStart"] + group_keys,
                   as_index=False)[units_col].sum()
    )
    per_merch_avg = (
        per_merch_monthly
        .groupby(["UserId", "FulfillmentCenterId"] + group_keys, as_index=False)
        [units_col].mean()
    )
    avg_per_merchant = (
        per_merch_avg.groupby(group_keys, as_index=False)[units_col].mean()
        .rename(columns={units_col: "monthly_avg"})
    )

    # Group totals — for seasonality denominator
    group_totals = df.groupby(group_keys + ["MonthStart"], as_index=False)[units_col].sum()
    group_total_avg = (
        group_totals.groupby(group_keys, as_index=False)[units_col].mean()
        .rename(columns={units_col: "_group_seas_avg"})
    )

    pivot = group_totals.pivot_table(
        index=group_keys, columns="MonthStart", values=units_col, aggfunc="sum",
        fill_value=0.0,
    )

    out = avg_per_merchant.merge(group_total_avg, on=group_keys, how="left")
    out = out.merge(pivot.reset_index(), on=group_keys, how="left")
    return out


def lookup_seasonality(
    avg_row: pd.Series, future_months: list[pd.Period]
) -> dict[pd.Period, float]:
    """Per-month seasonality from a parent/category row built by
    aggregate_baseline. Uses _group_seas_avg as denominator (group totals)
    so the idx is unitless."""
    seas_avg = avg_row.get("_group_seas_avg", 0)
    if not seas_avg or not np.isfinite(seas_avg) or seas_avg <= 0:
        return {}
    out: dict[pd.Period, float] = {}
    for fm in future_months:
        prior = fm - 12
        if prior in avg_row.index:
            v = avg_row[prior]
            if pd.notna(v) and v > 0:
                out[fm] = _clip_seasonality_idx(float(v) / float(seas_avg))
    return out


def network_seasonality(
    history: pd.DataFrame, units_col: str, future_months: list[pd.Period]
) -> dict[pd.Period, float]:
    """Network-wide seasonality. Defaults missing or zero priors to 1.0 so a
    sparse history doesn't zero out the entire forecast."""
    today_period = pd.Period(datetime.today(), freq="M")
    df = history[history["MonthStart"] != today_period]
    if df.empty:
        return {fm: 1.0 for fm in future_months}
    monthly = df.groupby("MonthStart")[units_col].sum()
    non_zero = monthly[monthly > 0]
    avg = non_zero.mean() if not non_zero.empty else 0.0
    if avg <= 0:
        return {fm: 1.0 for fm in future_months}
    out = {}
    for fm in future_months:
        prior = fm - 12
        if prior in monthly.index and monthly[prior] > 0:
            out[fm] = _clip_seasonality_idx(float(monthly[prior]) / float(avg))
        else:
            out[fm] = 1.0  # missing or zero prior → flat seasonality
    return out


# ─── Pipeline / WRO scheduled inbound ───────────────────────────────────────

def aggregate_pipeline_arrivals_by_month(
    pipeline: pd.DataFrame, future_months: list[pd.Period],
    cube_per_unit_default: float,
) -> pd.DataFrame:
    """Per (UserId, FCId, MonthStart) sum of EstimatedCube → units."""
    if pipeline.empty:
        return pd.DataFrame(columns=["UserId", "FulfillmentCenterId",
                                      "MonthStart", "pipeline_units"])
    df = pipeline.copy()
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    df["FulfillmentCenterId"] = pd.to_numeric(
        df["FulfillmentCenterId"], errors="coerce"
    ).astype("Int64")
    df["EstimatedCube"] = pd.to_numeric(df["EstimatedCube"], errors="coerce").fillna(0.0)
    df["expected_arrival"] = pd.to_datetime(df["expected_arrival"], errors="coerce")
    df = df[df["expected_arrival"].notna() & (df["EstimatedCube"] > 0)]
    df["MonthStart"] = df["expected_arrival"].dt.to_period("M")
    df = df[df["MonthStart"].isin(future_months)]
    if df.empty:
        return pd.DataFrame(columns=["UserId", "FulfillmentCenterId",
                                      "MonthStart", "pipeline_units"])
    g = df.groupby(["UserId", "FulfillmentCenterId", "MonthStart"], as_index=False)[
        "EstimatedCube"
    ].sum()
    cpu = max(cube_per_unit_default, 1e-6)
    g["pipeline_units"] = g["EstimatedCube"] / cpu
    return g


def apply_pipeline_probability_weight(pipeline: pd.DataFrame) -> pd.DataFrame:
    """Scale EstimatedCube / PEs by the SF win probability.

    WHY (2026-09-28): the engine previously ingested EVERY pipeline row at 100%
    of its EstimatedCube regardless of funnel stage — it never referenced
    `stage`, `Probability` or `forecast_category` at all. Most of the book is
    closed business (Closed Won + Done ≈ 192K of ~232K PE), but ~28K PE sat in
    PRE-commitment stages at full value: Validating Solution 11,202 PE (Lulus
    alone 7,000, with no UserId, no site and no region), Evaluating Business
    Case 7,614, Confirming Problem 5,163 — about as early as the funnel gets.

    `Probability` is 0-100 and fully populated (0 nulls in 6,130 rows), and is
    already 100 on Closed Won, so this is a NO-OP for committed business and
    only discounts the speculative tail.

    CRITICAL — ticket-backed rows are EXEMPT. JIRA rows carry Probability = 0
    because SF never populates the field, so a naive weight would ZERO OUT the
    19,108 PE of `Ticket / Done` access requests. A SCOPS ticket means ops has
    committed space irrespective of SF's opinion, so any row whose input_source
    involves a Ticket ("Ticket", "Both") keeps full value. A missing/unparseable
    Probability also falls back to full value — never silently delete demand.

    PEs is weighted alongside EstimatedCube because extract_pipeline_only takes
    `max(EstimatedCube, PEs × RAMP_CUFT_PER_PE)`; weighting only the cube would
    let the unweighted PEs side win the max() and defeat the whole thing.

    Applied ONCE at the single entry point so every consumer agrees — the
    monthly pipeline lookup, the pipeline_only bucket test, and that bucket's
    volume-cap basis. Deliberately NOT pushed into merchant_pipeline.sql: the
    stored sheet stays raw so slotting / planning / the dashboard are unchanged,
    and this stays reversible. `pipeline_weight` is kept as a column for audit.

    The new_lite ramp is unaffected in practice — it sources from
    pipeline_recent_commitments.sql (a separate frame), and a merchant already
    receiving stock is Closed Won at Probability 100 anyway.
    """
    if pipeline is None or pipeline.empty:
        return pipeline
    df = pipeline.copy()
    if "Probability" not in df.columns:
        logger.warning("  pipeline probability weighting SKIPPED "
                       "— no Probability column on merchant_pipeline")
        df["pipeline_weight"] = 1.0
        return df

    src = (df["input_source"].astype(str).str.lower()
           if "input_source" in df.columns
           else pd.Series("", index=df.index))
    has_ticket = src.str.contains("ticket") | src.str.contains("both")

    w = (pd.to_numeric(df["Probability"], errors="coerce") / 100.0).clip(0.0, 1.0)
    w = w.where(~has_ticket, 1.0).fillna(1.0)
    df["pipeline_weight"] = w

    before = {}
    for col in ("EstimatedCube", "PEs"):
        if col in df.columns:
            raw = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
            before[col] = float(raw.sum())
            df[col] = raw * w
    if "EstimatedCube" in before:
        after = float(df["EstimatedCube"].sum())
        logger.info("  pipeline probability-weighted: %.0f → %.0f cuft "
                    "(%.0f → %.0f PE, -%.1f%%); %d ticket-backed rows held at 100%%",
                    before["EstimatedCube"], after,
                    before["EstimatedCube"] / 60.0, after / 60.0,
                    (1 - after / before["EstimatedCube"]) * 100
                    if before["EstimatedCube"] else 0.0,
                    int(has_ticket.sum()))
    return df


def aggregate_wro_by_month(
    wro: pd.DataFrame, future_months: list[pd.Period]
) -> pd.DataFrame:
    """Future-scheduled WRO units, per (UserId, FCId, MonthStart)."""
    if wro.empty:
        return pd.DataFrame(columns=["UserId", "FulfillmentCenterId",
                                      "MonthStart", "wro_units", "wro_cube"])
    df = wro.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    today = pd.Timestamp(datetime.today().date())
    cutoff = today + pd.Timedelta(days=400)  # ignore 9999-12-31 default
    df = df[(df["Date"] >= today) & (df["Date"] <= cutoff)]
    if df.empty:
        return pd.DataFrame(columns=["UserId", "FulfillmentCenterId",
                                      "MonthStart", "wro_units", "wro_cube"])
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    df["FulfillmentCenterId"] = pd.to_numeric(
        df["FulfillmentCenterId"], errors="coerce"
    ).astype("Int64")
    df["Inbound_Units"] = pd.to_numeric(df["Inbound_Units"], errors="coerce").fillna(0.0)
    # Cube is carried alongside units because the two are INDEPENDENT observations
    # of the same booking and must not be derived from one another — see the
    # WRO_BOOKED_CUBE note at the volume loop.
    df["Inbound_Cube"] = (pd.to_numeric(df.get("Inbound_Cube"), errors="coerce")
                          .fillna(0.0) if "Inbound_Cube" in df.columns else 0.0)
    df["MonthStart"] = df["Date"].dt.to_period("M")
    df = df[df["MonthStart"].isin(future_months)]
    g = df.groupby(["UserId", "FulfillmentCenterId", "MonthStart"], as_index=False)[
        ["Inbound_Units", "Inbound_Cube"]
    ].sum().rename(columns={"Inbound_Units": "wro_units", "Inbound_Cube": "wro_cube"})
    return g


# ─── Main projection loop ───────────────────────────────────────────────────

def build_projections(
    cur: pd.DataFrame,
    pipeline_only: pd.DataFrame,
    inbound: pd.DataFrame,
    outbound: pd.DataFrame,
    pipeline_full: pd.DataFrame,
    wro: pd.DataFrame,
    dim_pkg: pd.DataFrame,
    future_months: list[pd.Period],
    unit_forecast_lookup: dict[tuple, float] | None = None,
    recent_commitments: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Per-merchant projection. One row per (Site, UserId), columns include:
        - bucket
        - per future month: in_units, out_units, out_source, vol, ACU,
          and one column per DIM_PackageType.Type

    out_source per month is one of:
      - "forecast" — Analytics-DB unit_forecast_merchant was the source
      - "organic"  — fell back to historical × seasonality (forecast empty/missing)
      - "deadwood" — bucket=deadwood (locked to 0)
      - "capped"   — outbound got capped at available stock (no inventory to ship)
    """
    if unit_forecast_lookup is None:
        unit_forecast_lookup = {}
    today_period = pd.Period(datetime.today(), freq="M")

    # Pivot history once for fast merchant lookups
    in_pivot  = inbound.pivot_table(
        index=["UserId", "FulfillmentCenterId"], columns="MonthStart",
        values="Inbound_Units", aggfunc="sum", fill_value=0.0,
    )
    out_pivot = outbound.pivot_table(
        index=["UserId", "FulfillmentCenterId"], columns="MonthStart",
        values="Outbound_Units", aggfunc="sum", fill_value=0.0,
    )

    # Fallback baselines
    parent_in_avg  = aggregate_baseline(
        inbound.merge(cur[["UserId", "Parent_Account"]].drop_duplicates(),
                      on="UserId", how="left"),
        "Inbound_Units", ["Parent_Account"],
    )
    parent_out_avg = aggregate_baseline(
        outbound.merge(cur[["UserId", "Parent_Account"]].drop_duplicates(),
                       on="UserId", how="left"),
        "Outbound_Units", ["Parent_Account"],
    )
    cat_in_avg  = aggregate_baseline(
        inbound.merge(cur[["UserId", "PlanningCategory"]].drop_duplicates(),
                      on="UserId", how="left"),
        "Inbound_Units", ["PlanningCategory"],
    )
    cat_out_avg = aggregate_baseline(
        outbound.merge(cur[["UserId", "PlanningCategory"]].drop_duplicates(),
                       on="UserId", how="left"),
        "Outbound_Units", ["PlanningCategory"],
    )

    net_in_idx  = network_seasonality(inbound,  "Inbound_Units",  future_months)
    net_out_idx = network_seasonality(outbound, "Outbound_Units", future_months)

    # Network-level cube_per_unit (used to seed pipeline_only merchants)
    if cur["StoredUnits"].sum() > 0:
        net_cube_per_unit = cur["VolumeStored"].sum() / cur["StoredUnits"].sum()
    else:
        net_cube_per_unit = 0.05  # safe default — typical merchant ACU

    # Aggregate committed inbound signals
    pipeline_by_month = aggregate_pipeline_arrivals_by_month(
        pipeline_full, future_months, net_cube_per_unit
    )
    wro_by_month = aggregate_wro_by_month(wro, future_months)

    pipeline_lookup: dict[tuple[int, int, pd.Period], float] = {
        (r["UserId"], r["FulfillmentCenterId"], r["MonthStart"]): r["pipeline_units"]
        for _, r in pipeline_by_month.iterrows()
    }
    wro_lookup: dict[tuple[int, int, pd.Period], float] = {
        (r["UserId"], r["FulfillmentCenterId"], r["MonthStart"]): r["wro_units"]
        for _, r in wro_by_month.iterrows()
    }
    # Booked CUBE for the same key. The WRO book's cube is Est Pallets x 60 from
    # the Power BI model (see backend/wro_book.py) — a counted pallet position,
    # not a dims-derived figure.
    wro_cube_lookup: dict[tuple[int, int, pd.Period], float] = {
        (r["UserId"], r["FulfillmentCenterId"], r["MonthStart"]): r.get("wro_cube", 0.0)
        for _, r in wro_by_month.iterrows()
    } if "wro_cube" in wro_by_month.columns else {}

    # New_lite partial-arrival ramp target (see NEW_LITE_PIPELINE_RAMP for the
    # full history). Two candidate sources, merged per (UserId, Region) — max
    # cube wins:
    #   1. pipeline_full (still-live-filtered merchant_pipeline) — catches
    #      commitments that haven't been excluded yet, e.g. region-level rows.
    #   2. recent_commitments (queries/pipeline_recent_commitments.sql) — the
    #      SAME SF/JIRA figures WITHOUT the live-exclusion, so a commitment
    #      doesn't vanish the instant the merchant receives their first pallet.
    # Then, per (UserId, Region): compare actual on-hand — summed only across
    # the merchant's sites IN THAT REGION, from `cur` — against the region's
    # committed cube, and apply the floor only to that region's FC(s).
    #   - actual/committed >= RAMP_MATERIALIZED_PCT  -> graduated, no floor
    #   - still short after RAMP_LOOKBACK_DAYS        -> expired, no floor,
    #                                                    flagged (see below)
    #   - otherwise                                   -> floor applied to the
    #                                                    merchant's current-
    #                                                    state FC(s) in THAT
    #                                                    region only
    #
    # REGION GRAIN (fixed 2026-09-04, see pipeline_recent_commitments.sql):
    # this used to collapse straight to a single per-UserId number (both
    # sources), then apply it to EVERY FC the merchant has stock at — which
    # let one region's commitment leak onto an unrelated site. Baerskin/DIV
    # Brand (UserId 421758) has two real, independent tickets — a Midwest
    # one (1,500 pallets) and the actual Northeast/EWR-9 one (2,000 pallets,
    # SCO-41947) — and the old uid-collapse summed them to 3,500 and floored
    # the whole amount onto EWR-9 alone. Region-scoping fixes it at the root:
    # the Midwest commitment has no FC to apply to (Baerskin has no Midwest
    # inventory) and is correctly ignored; only the Northeast 2,000 lands on
    # EWR-9.
    ramp_target_lookup: dict[tuple, float] = {}   # (uid, fc) -> committed cube at that fc
    ramp_rerouted_pairs: set[tuple] = set()       # (uid, fc) pairs fed by re-routed rows
    ramp_expired_by_uid: dict[int, float] = {}    # uid -> pct materialized at expiry (0-1)
    if NEW_LITE_PIPELINE_RAMP:
        _today_ts = pd.Timestamp(datetime.today().date())
        _lo = _today_ts - pd.Timedelta(days=RAMP_LOOKBACK_DAYS)
        _hi = _today_ts + pd.Timedelta(days=RAMP_WINDOW_FUTURE_DAYS)

        # Source 1: pipeline_full, per (uid, Region) — also tracks (uid, fc)
        # pairs fed by re-routed rows for ramp_rerouted_pairs (FC-exact, since
        # resolve_pipeline_sites() already corrected stale FCs up front).
        pf_by_region: dict[tuple, tuple[float, pd.Timestamp | None]] = {}
        if pipeline_full is not None and not pipeline_full.empty:
            pf = pipeline_full.copy()
            pf["UserId"] = pd.to_numeric(pf["UserId"], errors="coerce").astype("Int64")
            pf["FulfillmentCenterId"] = pd.to_numeric(
                pf["FulfillmentCenterId"], errors="coerce").astype("Int64")
            pf["EstimatedCube"] = pd.to_numeric(pf["EstimatedCube"], errors="coerce").fillna(0.0)
            pf["_pes"] = (pd.to_numeric(pf["PEs"], errors="coerce").fillna(0.0)
                          if "PEs" in pf.columns else 0.0)
            pf["expected_arrival"] = pd.to_datetime(pf["expected_arrival"], errors="coerce")
            pf["_commit_cube"] = np.maximum(pf["EstimatedCube"], pf["_pes"] * RAMP_CUFT_PER_PE)
            pf = pf[pf["expected_arrival"].notna()
                    & (pf["expected_arrival"] >= _lo) & (pf["expected_arrival"] <= _hi)
                    & (pf["_commit_cube"] > 0)
                    & pf["UserId"].notna() & (pf["UserId"] > 0)
                    & pf["FulfillmentCenterId"].notna()]
            if "Region" not in pf.columns:
                pf["Region"] = None
            for (u, fc_group_key), grp in pf.groupby(["UserId", "Region"]):
                ui = int(u)
                cube = float(grp["_commit_cube"].sum())
                arrival = grp["expected_arrival"].max()
                key = (ui, fc_group_key)
                if cube > pf_by_region.get(key, (0.0, None))[0]:
                    pf_by_region[key] = (cube, arrival)
            for (u, f), grp in pf.groupby(["UserId", "FulfillmentCenterId"]):
                if "rerouted" in grp.columns and bool(grp["rerouted"].fillna(False).any()):
                    ramp_rerouted_pairs.add((int(u), int(f)))

        # Source 2: recent_commitments, per (uid, Region) since the fix above.
        rc_by_region: dict[tuple, tuple[float, pd.Timestamp | None]] = {}
        if recent_commitments is not None and not recent_commitments.empty:
            rc = recent_commitments.copy()
            rc["UserId"] = pd.to_numeric(rc["UserId"], errors="coerce").astype("Int64")
            rc["committed_PEs"] = pd.to_numeric(rc["committed_PEs"], errors="coerce").fillna(0.0)
            rc["_commit_cube"] = rc["committed_PEs"] * RAMP_CUFT_PER_PE
            rc["committed_arrival_date"] = pd.to_datetime(rc["committed_arrival_date"], errors="coerce")
            if "Region" not in rc.columns:
                rc["Region"] = None
            rc = rc[rc["UserId"].notna() & (rc["_commit_cube"] > 0)
                    & (rc["committed_arrival_date"].isna() | (rc["committed_arrival_date"] <= _hi))]
            for _, r in rc.iterrows():
                rc_by_region[(int(r["UserId"]), r["Region"])] = (
                    float(r["_commit_cube"]), r["committed_arrival_date"])

        # Merge: max cube wins, keep that source's date.
        combined_by_region: dict[tuple, tuple[float, pd.Timestamp | None]] = dict(pf_by_region)
        for key, (cube, date) in rc_by_region.items():
            if cube > combined_by_region.get(key, (0.0, None))[0]:
                combined_by_region[key] = (cube, date)

        # ALREADY-PLACED COMMITMENTS ARE SPOKEN FOR (2026-11-11, SIRAATSKITCHEN
        # /LAS-1 vs ONT-21). A commitment that carries only a Region reaches
        # this engine twice: extract_pipeline_only() resolves it to a specific
        # site and projects it there, and this ramp — which keys on
        # (UserId, Region) — ALSO floors the merchant's stocked FCs in that
        # region with the same cube. The region-grain fix (2026-09-04,
        # Baerskin) stopped one region's commitment leaking into another, and
        # the proportional split (2026-09-07, Truvani) stopped it being floored
        # at full value on several stocked FCs at once; neither covers a
        # commitment resolved to an UNSTOCKED site in the same region, because
        # that site is invisible to the split below by construction — having no
        # inventory yet is exactly what makes it the pipeline_only destination.
        # SIRAATSKITCHEN's SCO-47031 (1,000 PE, West Coast, no site on the
        # ticket) landed correctly at ONT-21 and was ALSO pinned onto LAS-1,
        # a site holding 278.9 cuft / 3 locations whose own open WRO is 6
        # units — projecting it flat at 1,000 PE for the whole horizon.
        # The pipeline_only row wins: it carries a resolved destination, this
        # lookup carries only a region. Network effect on the 2026-11-11 build:
        # 2 (uid, region) pairs, 1,020 PE (1,000 of it this merchant).
        if pipeline_only is not None and not pipeline_only.empty \
                and "Region" in pipeline_only.columns:
            _po = pipeline_only.copy()
            _po["UserId"] = pd.to_numeric(_po["UserId"], errors="coerce").astype("Int64")
            _placed = {(int(u), r) for u, r in
                       _po.loc[_po["UserId"].notna(), ["UserId", "Region"]].itertuples(
                           index=False, name=None)}
            _dropped = {k: combined_by_region[k][0]
                        for k in list(combined_by_region) if k in _placed}
            for k in _dropped:
                del combined_by_region[k]
            if _dropped:
                logger.info("new_lite ramp: skipped %d (uid,region) commitment(s) already "
                            "placed as pipeline_only rows (%.0f PE)",
                            len(_dropped), sum(_dropped.values()) / RAMP_CUFT_PER_PE)

        if combined_by_region:
            if "Region" in cur.columns:
                actual_by_region = cur.groupby(["UserId", "Region"])["VolumeStored"].sum()
                actual_by_region_fc = (
                    cur.dropna(subset=["UserId", "FulfillmentCenterId"])
                       .groupby(["UserId", "Region", "FulfillmentCenterId"])["VolumeStored"].sum()
                )
                uid_region_to_fcs: dict[tuple, list[int]] = (
                    cur.dropna(subset=["UserId", "FulfillmentCenterId"])
                       .groupby(["UserId", "Region"])["FulfillmentCenterId"].apply(list).to_dict()
                )
            else:
                actual_by_region = pd.Series(dtype=float)
                actual_by_region_fc = pd.Series(dtype=float)
                uid_region_to_fcs = {}
            for (ui, region), (cube, date) in combined_by_region.items():
                actual = float(actual_by_region.get((ui, region), 0.0))
                pct = actual / cube if cube > 0 else 1.0
                days_since = (_today_ts - date).days if pd.notna(date) else None
                if pct >= RAMP_MATERIALIZED_PCT:
                    continue   # graduated — actual has essentially caught up, no floor needed
                if days_since is not None and days_since > RAMP_LOOKBACK_DAYS:
                    # A UserId can have more than one expired region; keep the
                    # WORST (lowest) pct so the flag surfaces the least-
                    # materialized commitment, not the least-bad one.
                    prior = ramp_expired_by_uid.get(ui)
                    ramp_expired_by_uid[ui] = pct if prior is None else min(pct, prior)
                    continue   # deadline passed, still short — flag, no floor
                # Split the region's committed cube across its FC(s) by each
                # FC's share of the merchant's CURRENT actual within the
                # region, instead of flooring every FC at the full commitment
                # independently. A region with only one FC (the common case,
                # e.g. Baerskin @ EWR-9) gets 100% of the cube there, same as
                # before. A region with more than one — found 2026-09-04 via
                # Truvani, who has a trace 99 cuft at MDW-10 alongside their
                # real 11,567 cuft at MDW-14 — used to floor EACH FC at the
                # FULL committed cube, projecting the merchant toward roughly
                # 2x their actual total commitment (6,001 PE at MDW-10 AND
                # 6,001 PE at MDW-14, vs a real 6,001-PE commitment, period).
                fcs = uid_region_to_fcs.get((ui, region), [])
                fc_actuals = {int(fi): float(actual_by_region_fc.get((ui, region, int(fi)), 0.0))
                              for fi in fcs}
                total_fc_actual = sum(fc_actuals.values())
                for fi, fc_actual in fc_actuals.items():
                    share = (fc_actual / total_fc_actual if total_fc_actual > 0
                             else (1.0 / len(fc_actuals) if fc_actuals else 0.0))
                    fc_cube = cube * share
                    if fc_cube > ramp_target_lookup.get((ui, fi), 0.0):
                        ramp_target_lookup[(ui, fi)] = fc_cube
        logger.info("new_lite ramp: %d (uid,fc) targets, %d fed by re-routed pipeline rows, "
                    "%d expired unmaterialized",
                    len(ramp_target_lookup), len(ramp_rerouted_pairs), len(ramp_expired_by_uid))

    type_names = list(dim_pkg["TypeName"])
    pallette_typename = next(
        (t for t in type_names if t.lower() in ("pallette", "pallet")), None
    )
    # cube_per_loc — used to convert volume deltas into number-of-locations.
    # NOT PEConversionFactor (PEs ≠ cu ft). See CUBE_PER_LOC_BY_TYPE definition.
    pallette_cuft = (
        CUBE_PER_LOC_BY_TYPE.get(pallette_typename, PALLETTE_CUBE_PER_LOC)
        if pallette_typename else PALLETTE_CUBE_PER_LOC
    )

    # Combine current_state + pipeline_only into the merchant universe
    all_merchants = pd.concat([cur, pipeline_only], ignore_index=True, sort=False)

    # Pre-compute parent-account per-site averages by aggregating cur rows
    parent_in_lookup = (
        parent_in_avg.set_index("Parent_Account")
        if not parent_in_avg.empty and "Parent_Account" in parent_in_avg.columns
        else pd.DataFrame()
    )
    parent_out_lookup = (
        parent_out_avg.set_index("Parent_Account")
        if not parent_out_avg.empty and "Parent_Account" in parent_out_avg.columns
        else pd.DataFrame()
    )
    cat_in_lookup = (
        cat_in_avg.set_index("PlanningCategory")
        if not cat_in_avg.empty and "PlanningCategory" in cat_in_avg.columns
        else pd.DataFrame()
    )
    cat_out_lookup = (
        cat_out_avg.set_index("PlanningCategory")
        if not cat_out_avg.empty and "PlanningCategory" in cat_out_avg.columns
        else pd.DataFrame()
    )

    rows_out: list[dict[str, Any]] = []
    # A row with no resolvable FulfillmentCenterId cannot be projected — the
    # month lookups are keyed on (uid, fc). It used to be dropped in silence,
    # which is the same failure CLAUDE.md records for the universe sheet, just
    # from the other side: a merchant-site holding REAL inventory leaves the
    # build and nothing says so. Caught 2026-11-02 — AMOS SWEETS at ONT-11 San
    # Bernardino, 349,066 units / 37,224 cu ft, vanished from one build to the
    # next because ONT-11 had dropped out of `universe` (it is still in
    # `historical` with 746 rows). The FC id resolves from universe, then Site
    # Plan by airport prefix; when a live site leaves universe and Site Plan is
    # absent, both miss. Still dropped — projecting a site the universe has
    # retired is a bigger decision than this loop should make — but never
    # quietly, and the stored position is reported so the size is visible.
    unresolved: list[tuple[str, Any, float]] = []

    for _, row in all_merchants.iterrows():
        uid = row.get("UserId")
        fc = row.get("FulfillmentCenterId")
        if pd.isna(uid) or pd.isna(fc):
            vol = float(row.get("VolumeStored") or 0.0)
            if vol > 0 or float(row.get("StoredUnits") or 0.0) > 0:
                unresolved.append((str(row.get("SiteName")), uid, vol))
            continue

        bucket = classify_bucket(row, today_period, out_pivot, in_pivot)
        cube_per_unit = row.get("ACU") or 0.0
        if (cube_per_unit or 0) <= 0:
            cube_per_unit = net_cube_per_unit

        in_series  = in_pivot.loc[(uid, fc)]  if (uid, fc) in in_pivot.index  else None
        out_series = out_pivot.loc[(uid, fc)] if (uid, fc) in out_pivot.index else None

        # Trailing-actual outbound run-rate (mean of last 3 complete months,
        # excluding the partial current month). Used to clamp the Analytics
        # demand forecast so it can't over-drain — see OUTBOUND_FORECAST_MAX_MULT.
        #
        # Launch-aware (2026-07): out_pivot pads fill_value=0 for every month in
        # the network window, and a mid-month go-live posts a sliver of a month.
        # Both drag tail(3) for ramping merchants and understate the fcap
        # ceiling — Reformed @ LTN-1 launched Mar '26 with 1,214 units vs
        # 236-369K in the months after, so the cap landed ~33% under their real
        # run-rate. Trim pre-launch zeros, then iteratively drop leading ramp
        # months that are < 50% of the mean of what follows (keeping >= 1).
        # Established merchants are untouched: tail(3) only reads the last 3
        # months, so trimming the front changes nothing once history is deep.
        trailing_out_actual = 0.0
        if out_series is not None and len(out_series) > 0:
            _os_c = out_series[out_series.index < today_period].sort_index()
            _os_c = _os_c[_os_c.cumsum() > 0]   # trim pre-launch zero padding
            while (len(_os_c) >= 2
                   and float(_os_c.iloc[0]) < 0.5 * float(_os_c.iloc[1:].mean())):
                _os_c = _os_c.iloc[1:]
            if len(_os_c) > 0:
                trailing_out_actual = float(_os_c.tail(3).mean())
                if not np.isfinite(trailing_out_actual):
                    trailing_out_actual = 0.0

        # Per-bucket organic baseline
        if bucket == "deadwood":
            organic_in  = {fm: 0.0 for fm in future_months}
            organic_out = {fm: 0.0 for fm in future_months}

        elif bucket == "established":
            # Exclude the current (partial) month from the trend regression —
            # the SQL window includes today's data, so the "today" row is e.g.
            # 5 days of May vs full prior months. For high-volume merchants
            # (Vuori at ARR-1, Free Soul at BHX-1) that incomplete row pulls
            # the regression slope strongly negative and zeroes out their
            # projection from month 1. Seasonality already excludes today
            # via merchant_seasonality(); fit_trend must too.
            in_complete  = (in_series[in_series.index   < today_period].sort_index()
                            if in_series  is not None else None)
            out_complete = (out_series[out_series.index < today_period].sort_index()
                            if out_series is not None else None)
            level_in,  slope_in  = fit_trend(in_complete)  if in_complete  is not None else (0.0, 0.0)
            level_out, slope_out = fit_trend(out_complete) if out_complete is not None else (0.0, 0.0)
            # Drop the slope when USE_TREND_SLOPE=False — bursty monthly data
            # produces noisy slopes that compound across the 8-month horizon
            # into runaway projections (one big WRO last month → +30% slope
            # → 1.3^8 = 8× by Dec). Level-only is closer to network reality.
            if not USE_TREND_SLOPE:
                slope_in, slope_out = 0.0, 0.0

            # PROJECTION BOB V3 (2026-10-19) — damped, decline-only inbound
            # trend. See PROJECTION_BOB_V3 for the backtest that motivates it.
            # A POSITIVE inbound slope is dropped entirely (the merchant holds
            # at its level instead of extrapolating growth that historically
            # does not arrive); a NEGATIVE one is kept at half rate, so a
            # genuinely shrinking merchant shrinks but cannot melt to zero.
            #
            # slope_out is deliberately UNTOUCHED. Damping outbound would
            # reduce projected drawdown and push the position UP — the opposite
            # of the correction — and understating outbound in a capacity model
            # is the dangerous direction. Only the inbound side, which is what
            # turns into accumulation, is damped.
            if PROJECTION_BOB_V3:
                slope_in = (slope_in * PROJECTION_BOB_V3_DECLINE_FACTOR
                            if slope_in < 0 else 0.0)
            # Outlier guard on the level — applied BEFORE the slope cap so the
            # slope-cap fraction is computed against the level that actually
            # gets used. Otherwise a high raw level (e.g. Vuori's 16M historical
            # mean) lets through a slope larger than the post-cap level (2.4M),
            # and `level + slope × k` zeros out by month 3.
            level_in = cap_outlier_baseline(
                level_in, level_out, float(row.get("StoredUnits") or 0.0)
            )
            # Slope cap (matches the MAX_SLOPE_FRACTION_OF_LEVEL docstring that
            # previously wasn't enforced). Bound at ±X% of the post-cap level
            # per month — so an 8-month horizon can drift at most ±8X total
            # before seasonality and other multipliers kick in.
            if USE_TREND_SLOPE and MAX_SLOPE_FRACTION_OF_LEVEL > 0:
                if level_in > 0:
                    cap_in = MAX_SLOPE_FRACTION_OF_LEVEL * level_in
                    slope_in = max(-cap_in, min(slope_in, cap_in))
                if level_out > 0:
                    cap_out = MAX_SLOPE_FRACTION_OF_LEVEL * level_out
                    slope_out = max(-cap_out, min(slope_out, cap_out))
            seas_in  = (merchant_seasonality(in_series,  future_months)
                        if in_series  is not None else {})
            seas_out = (merchant_seasonality(out_series, future_months)
                        if out_series is not None else {})

            organic_in, organic_out = {}, {}
            for k, fm in enumerate(future_months, start=1):
                base_in  = max(level_in  + slope_in  * k, 0)
                base_out = max(level_out + slope_out * k, 0)
                organic_in[fm]  = base_in  * seas_in.get(fm,  net_in_idx.get(fm,  1.0))
                organic_out[fm] = base_out * seas_out.get(fm, net_out_idx.get(fm, 1.0))

        elif bucket == "pipeline_only":
            arrival = pd.Period(row.get("expected_arrival"), freq="M")
            # If arrival ≤ today_period (overdue or current month), force it to
            # the first forecast month so the EstimatedCube lump-sum lands somewhere
            if arrival <= today_period:
                arrival = future_months[0]
            est_cube = float(row.get("EstimatedCube") or 0.0)
            spm = float(row.get("SPM") or 0.0)
            upo = float(row.get("UPO") or 0.0)
            steady_out = max(spm * upo, 0)

            organic_in, organic_out = {}, {}
            for fm in future_months:
                if fm == arrival:
                    organic_in[fm] = est_cube / max(cube_per_unit, 1e-6)
                else:
                    organic_in[fm] = 0.0
                offset = (fm.year - arrival.year) * 12 + (fm.month - arrival.month)
                if offset < 0:
                    organic_out[fm] = 0.0
                elif offset < len(PIPELINE_OUT_RAMP):
                    organic_out[fm] = steady_out * PIPELINE_OUT_RAMP[offset]
                else:
                    organic_out[fm] = steady_out

        else:  # new_lite
            parent = row.get("Parent_Account")
            cat    = row.get("PlanningCategory")

            own_months = int((in_series > 0).sum()) if in_series is not None else 0
            w_own = min(own_months / NEW_LITE_FULL_BLEND_MONTHS, 1.0)

            own_avg_in  = float(in_series.replace(0, np.nan).mean())  if in_series  is not None else 0.0
            own_avg_out = float(out_series.replace(0, np.nan).mean()) if out_series is not None else 0.0
            if not np.isfinite(own_avg_in):  own_avg_in  = 0.0
            if not np.isfinite(own_avg_out): own_avg_out = 0.0

            fb_in_avg, fb_in_seas = 0.0, {}
            fb_out_avg, fb_out_seas = 0.0, {}
            if parent and not parent_in_lookup.empty and parent in parent_in_lookup.index:
                fb_in_avg  = float(parent_in_lookup.loc[parent].get("monthly_avg", 0))
                fb_in_seas = lookup_seasonality(parent_in_lookup.loc[parent], future_months)
            if parent and not parent_out_lookup.empty and parent in parent_out_lookup.index:
                fb_out_avg  = float(parent_out_lookup.loc[parent].get("monthly_avg", 0))
                fb_out_seas = lookup_seasonality(parent_out_lookup.loc[parent], future_months)

            if fb_in_avg <= 0 and cat and not cat_in_lookup.empty and cat in cat_in_lookup.index:
                fb_in_avg  = float(cat_in_lookup.loc[cat].get("monthly_avg", 0))
                fb_in_seas = lookup_seasonality(cat_in_lookup.loc[cat], future_months)
            if fb_out_avg <= 0 and cat and not cat_out_lookup.empty and cat in cat_out_lookup.index:
                fb_out_avg  = float(cat_out_lookup.loc[cat].get("monthly_avg", 0))
                fb_out_seas = lookup_seasonality(cat_out_lookup.loc[cat], future_months)

            blended_in  = w_own * own_avg_in  + (1 - w_own) * fb_in_avg
            blended_out = w_own * own_avg_out + (1 - w_own) * fb_out_avg
            # Outlier guard — protects against single-WRO anomalies polluting
            # a thin-history merchant's baseline
            blended_in = cap_outlier_baseline(
                blended_in, blended_out, float(row.get("StoredUnits") or 0.0)
            )

            organic_in, organic_out = {}, {}
            for fm in future_months:
                idx_in  = fb_in_seas.get(fm,  net_in_idx.get(fm,  1.0))
                idx_out = fb_out_seas.get(fm, net_out_idx.get(fm, 1.0))
                organic_in[fm]  = blended_in  * idx_in
                organic_out[fm] = blended_out * idx_out

        # Layer pipeline + WRO over organic (skip for deadwood — they're locked)
        #
        # in_source mirrors out_source and answers the question the export could
        # not previously answer: is this month's inbound OBSERVED (a booked WRO
        # or a signed SF/JIRA commitment) or INFERRED (a seasonal/historical
        # projection)? Committed months are plannable; organic months are a
        # model opinion. Values:
        #   "wro"           — booked WRO, cube-native from inbound_wro.sql
        #   "pipeline"      — SF/JIRA committed cube (merchant_pipeline)
        #   "wro+pipeline"  — both, when INBOUND_LAYERING_MODE == "sum"
        #   "organic"       — seasonal × historical baseline; NOT committed
        #   "deadwood"      — locked at zero
        # A modifier is appended only when a downstream clamp actually MOVED the
        # number, so the label always reflects what produced the figure shown:
        #   "+steady"   — steady-state lock forced in = out
        #   "+floor"    — in ≥ out floor raised it
        #   "+capped"   — demand-anchored cap (MONTHLY_IN_OUT_RATIO × out) bound it
        #   "+winddown" — wind-down dampener bound it
        #   "+wroactual"— a clamp above tried to cut inbound BELOW the booked
        #                 WRO and was overruled (see WRO_ACTUALS_PRIORITY)
        in_units, out_units, out_source, in_source = {}, {}, {}, {}
        wro_booked_cube: dict[pd.Period, float] = {}
        for fm in future_months:
            if bucket == "deadwood":
                # A booked WRO overrules the deadwood lock. Deadwood means
                # ">6mo tenure + zero outbound 90d", which is an inference from
                # ABSENCE of activity — but an open WRO is physical inventory
                # with a date on it, which is direct evidence the site is not
                # dead. Honouring it costs nothing where there is no WRO (the
                # lock still applies) and matters enormously where there is:
                # AMOS SWEETS at ONT-19 is bucketed deadwood while carrying
                # 3,489 PE of booked WRO — 96% of all deadwood WRO on the
                # network — because it is a brand-new relocation target with no
                # outbound history yet. Outbound stays 0: the model has no
                # outbound signal for a site like that, and holding received
                # inventory is the conservative read for a site being stood up.
                _dw_wro = wro_lookup.get((uid, fc, fm), 0.0)
                if WRO_ACTUALS_PRIORITY and _dw_wro > 0:
                    in_units[fm]   = _dw_wro
                    in_source[fm]  = "wro"
                else:
                    in_units[fm]   = 0.0
                    in_source[fm]  = "deadwood"
                out_units[fm]  = 0.0
                out_source[fm] = "deadwood"
                continue

            pipe = pipeline_lookup.get((uid, fc, fm), 0.0)
            wro_v = wro_lookup.get((uid, fc, fm), 0.0)
            if INBOUND_LAYERING_MODE == "sum":
                committed = pipe + wro_v
            else:
                committed = max(pipe, wro_v)

            if committed > 0 and bucket != "pipeline_only":
                in_units[fm] = committed
                if INBOUND_LAYERING_MODE == "sum" and pipe > 0 and wro_v > 0:
                    in_source[fm] = "wro+pipeline"
                else:
                    # max() mode: whichever side actually won is the source
                    in_source[fm] = "wro" if wro_v >= pipe else "pipeline"
            elif bucket == "pipeline_only":
                # Pipeline_only's organic IS already from EstimatedCube; WRO can stack
                in_units[fm] = max(organic_in[fm], wro_v)
                in_source[fm] = "wro" if wro_v > organic_in[fm] else "pipeline"
            else:
                in_units[fm] = organic_in[fm]
                in_source[fm] = "organic"

            # ── Outbound: prefer the Analytics-DB unit forecast where it
            # exists (per-(UserId, FC_Id, Month)). Falls back to organic
            # for months past the forecast horizon, or merchants with no
            # forecast row (e.g. pipeline_only — they don't have a UserId
            # in unit_forecast_merchant yet).
            uid_int = int(uid) if pd.notna(uid) else None
            fc_int  = int(fc)  if pd.notna(fc)  else None
            forecasted = None
            if uid_int is not None and fc_int is not None:
                forecasted = unit_forecast_lookup.get((uid_int, fc_int, fm))
            if forecasted is not None and forecasted > 0:
                val = float(forecasted)
                # Clamp the demand forecast to a sane multiple of the merchant's
                # own trailing-actual outbound — the forecast runs ~2x hot vs
                # fulfilled reality and was over-draining merchants to zero.
                if (OUTBOUND_FORECAST_MAX_MULT > 0 and trailing_out_actual > 0
                        and val > OUTBOUND_FORECAST_MAX_MULT * trailing_out_actual):
                    out_units[fm]  = OUTBOUND_FORECAST_MAX_MULT * trailing_out_actual
                    out_source[fm] = "fcap"   # forecast capped to trailing-actual
                else:
                    out_units[fm]  = val
                    out_source[fm] = "forecast"
            else:
                out_units[fm]  = organic_out[fm]
                out_source[fm] = "organic"

            # OUTBOUND IS RESOLVED FIRST (moved above the inbound clamps,
            # 2026-11-03). Every clamp below reasons FROM outbound to decide how
            # much inbound is plausible, and until this move they all read
            # `organic_out` while the row actually shipped `out_units` — which
            # prefers the Analytics forecast whenever one exists. 20,668 of
            # 88,296 future merchant-months ship a forecast figure, so on all of
            # them the clamps bound against a number the row never uses.
            # Measured on the 2026-11-02 canonical before this change:
            #   * 4,420 rows labelled `organic+floor` had In Units < Out Units —
            #     15.9% of all +floor rows, 10.8M units of drawdown on rows whose
            #     provenance says the in>=out floor RAISED them. Their Out Source
            #     was forecast/fcap on every one and `organic` on none.
            #   * 6,782 rows sat above the demand cap's own 2x line carrying no
            #     +capped label at all; of the rows that WERE +capped, only 51.9%
            #     landed within 1% of 2x the outbound actually shown.
            # The flow floor was inert and INVENTORY_FLOOR_AT_CURRENT (a level
            # clamp, unlabelled) was silently doing its job instead.
            # `organic_out` is still the right basis for pipeline_only and for
            # months past the forecast horizon — in both cases out_units falls
            # back to it, so the clamps below now simply read the figure the row
            # ships, whatever produced it.
            # Steady-state semantics:
            #   apply_lock  — explicitly listed merchants (RYZE et al.) where
            #                 the user has confirmed steady-state. Force in =
            #                 out exactly so seasonality can't drive growth.
            #   apply_floor — default established treatment (in ≥ out). Lets
            #                 seasonality lift inbound above outbound to model
            #                 organic growth, while preventing drawdown.
            uid_int = int(uid) if pd.notna(uid) else None
            parent_str = row.get("Parent_Account")
            apply_floor = False
            apply_lock  = False
            in_overrides = (uid_int in STEADY_STATE_MERCHANT_OVERRIDES
                             or parent_str in STEADY_STATE_MERCHANT_OVERRIDES)
            if bucket == "established" and STEADY_STATE_FOR_ALL_ESTABLISHED:
                apply_floor = True
            if bucket in {"established", "new_lite"} and in_overrides:
                apply_lock = True
            if apply_lock:
                in_units[fm] = out_units[fm]
                in_source[fm] = in_source.get(fm, "organic") + "+steady"
            elif apply_floor:
                if out_units[fm] > in_units[fm]:
                    in_units[fm] = out_units[fm]
                    in_source[fm] = in_source.get(fm, "organic") + "+floor"

            # Demand-anchored per-month cap. Inbound at any month can't exceed
            # MONTHLY_IN_OUT_RATIO × that month's projected outbound. Replaces
            # the older `cap_outlier_baseline` here because that one's
            # max(StoredUnits, ...) floor was letting hub-residual merchants
            # (e.g. SpaceGoods @ BHX-1: SU=1.45M, out=125K) project 1.4M
            # inbound for months — vol then flat-tops at the volume cap and
            # the chart looks like a hard ceiling rather than a forecast.
            # Pipeline_only is exempt — bounded by EstimatedCube already.
            if bucket in {"established", "new_lite"} and out_units[fm] > 0:
                _demand_cap = MONTHLY_IN_OUT_RATIO * out_units[fm]
                if _demand_cap < in_units[fm]:
                    in_units[fm] = _demand_cap
                    in_source[fm] = in_source.get(fm, "organic") + "+capped"

            # ── Wind-down dampener (2026-06): cap inbound when recent trend is
            # CLEARLY declining vs prior-year seasonal peaks (gate at 30% of
            # baseline). Without this, Aroma360 @ EWR-2 (peaked Sep '25 at
            # 788 PE, now 408 PE / -48% YoY, trailing 3mo inbound = 17% of
            # 12mo avg) was projected to grow +500 PE in Jul '26 because
            # Jul '25 happened to be a 365K-unit spike and seas_in[Jul] = 2.85.
            #
            # The 30% threshold avoids over-correcting high-velocity steady-
            # state merchants (AMOS @ ABE-5 trailing/baseline = 39% — volatile
            # but not winding down). For those, the seasonal peaks ARE real.
            #
            #   if trailing_3mo / baseline_12mo < 0.30:
            #     cap = max(baseline_12mo, organic_out[fm])
            #     in_units[fm] = min(in_units[fm], cap)
            #
            # organic_out is in the max() so even a winding-down merchant
            # doesn't get capped below their own outbound (which would create
            # artificial drain — the steady-state floor still applies).
            #
            # Applied AFTER apply_floor and the demand-anchored cap so it
            # actually constrains the final in_units. Pipeline_only is exempt
            # (their inbound is the EstimatedCube lump-sum, not seasonal).
            WIND_DOWN_TRAILING_RATIO = 0.30
            if bucket in {"established", "new_lite"} and in_series is not None and len(in_series) >= 3:
                # Sort by MonthStart first — pivot_table column order is not
                # guaranteed to be chronological, and we need the LAST 3 calendar
                # months for trailing_3mo. Also exclude the current (partial)
                # month — matches the same exclusion in_complete uses on line ~1118.
                _is = in_series[in_series.index < today_period].sort_index()
                trailing_3mo = float(_is.tail(3).mean()) if len(_is) >= 3 else 0.0
                baseline_12mo = float(_is.mean()) if len(_is) > 0 else 0.0
                if (pd.notna(trailing_3mo) and pd.notna(baseline_12mo)
                        and baseline_12mo > 0
                        and (trailing_3mo / baseline_12mo) < WIND_DOWN_TRAILING_RATIO):
                    in_cap = max(baseline_12mo, out_units[fm])
                    if in_units[fm] > in_cap:
                        in_units[fm] = in_cap
                        in_source[fm] = in_source.get(fm, "organic") + "+winddown"

            # ── WRO actuals get full priority (2026-10-08, user directive:
            # "Let's give WRO actuals full priority ... that's the reality").
            #
            # Everything above this point is demand MODELLING — the steady-state
            # lock, the MONTHLY_IN_OUT_RATIO demand cap and the wind-down
            # dampener all reason from a merchant's OUTBOUND to decide how much
            # inbound is plausible. That is the right default for inferred
            # (organic) inbound. It is the wrong answer for a booked WRO, which
            # is not a plausibility estimate at all: it is physical inventory
            # with a date, already scheduled into the building. If the trucks
            # are coming, the cube arrives whether or not the merchant's
            # outbound makes it look likely.
            #
            # So the clamps keep governing the INFERRED portion, but may not cut
            # inbound below what is actually booked. Measured on the 2026-10-07
            # build before this change: 634 of 1,912 WRO-sourced merchant-months
            # (33%) had been trimmed below their booking — 609 by the demand
            # cap, 72 by wind-down, 6 by the steady lock.
            #
            # This is a FLOOR, not a bypass: a month whose model value already
            # exceeds the booking is untouched, and the clamps still bound the
            # excess above it. Only OPEN WROs are in wro_lookup (inbound_wro is
            # a full-replace open-orders snapshot), so nothing here double-counts
            # inventory that has already landed.
            #
            # The label is rewritten rather than appended to: a suppressing
            # modifier that got overruled would otherwise misreport the figure
            # shown, and the whole point of In Source is that it explains the
            # number next to it.
            if WRO_ACTUALS_PRIORITY and wro_v > in_units[fm]:
                in_units[fm] = wro_v
                _base = in_source.get(fm, "organic").split("+")[0]
                _kept = [m for m in ("floor",)      # "+floor" only ever RAISES
                         if f"+{m}" in in_source.get(fm, "")]
                in_source[fm] = "+".join([_base] + _kept + ["wroactual"])

            # ── WRO_BOOKED_CUBE (2026-11-03). A booked WRO is TWO observations:
            # how many units are coming, and how many pallet positions they will
            # occupy (Est Pallets from the Power BI model). The loop carries state
            # in units and converts with the merchant's own ACU
            # (VolumeStored / StoredUnits), so until now a booking's cube came out
            # as `booked_units x standing ACU` — the dims-derived quantity
            # backend/wro_book.py exists to stop using, and a quantity that is in
            # any case the wrong converter: a truckload's pallet density is not the
            # merchant's standing on-hand density.
            # Measured on the 2026-11-02 build, 1,678 pairs with WRO-sourced
            # months: booked 48,677 PE, engine booked 95,569 PE — 1.96x,
            # +46,892 PE. Median pair 1.08x, so the typical merchant was fine and
            # 462 pairs above 2x carried 44,574 PE of the excess. Only 24 of those
            # were formally dims_suspect, i.e. this was never confined to the known
            # dims-poisoned merchants. Worst: Vuori @ ARR-1 3,778 -> 7,999 PE,
            # AMOS @ ABE-5 341 -> 3,193, Truvani @ MDW-14 114 -> 215.
            # Recorded ONLY where the booking is what the month ships (In Source
            # base == "wro"). Where organic inbound exceeds the booking the month
            # is a mix and the merchant's ACU remains the right converter for the
            # excess, so those are deliberately left alone.
            if wro_cube_lookup and in_source.get(fm, "").split("+")[0] == "wro":
                _bc = float(wro_cube_lookup.get((uid, fc, fm), 0.0) or 0.0)
                if _bc > 0:
                    wro_booked_cube[fm] = _bc

        # ── PARTIAL FIRST MONTH (2026-11-09, user directive) ────────────────
        # Every forward column is END-of-month state, and the pin convention
        # puts the CURRENT month first (GASTANK_TODAY = the 15th of last month).
        # But `Now` is the latest user_breakdown snapshot, which is mid-month —
        # so the engine was adding a FULL month of flows on top of a position
        # that already contained part of that month. The days elapsed between
        # the snapshot and month end were counted twice.
        #
        # Proof it was not pro-rated: the Now -> first-month step held at
        # ~25,000 PE across builds with 29, 28 and 25 days remaining
        # (2026-11-02 +33,057 / 11-03 +24,648 / 11-06 +25,314). Pro-rated, the
        # 11-06 build should have stepped ~21,800. The error grows through the
        # month — a refresh on the 28th would add a whole November to a position
        # already holding almost all of it — and every later month inherits the
        # inflated base.
        #
        # INFERRED flows are monthly RATES, so they pro-rate. COMMITTED inbound
        # does not: `inbound_wro` is an open-orders snapshot, so nothing in it
        # has landed yet and all of it is still to come regardless of today's
        # date. Hence booked units/cube pass through whole and only the organic
        # excess above the booking is scaled. Outbound always pro-rates — the
        # days already shipped are in `Now`.
        if future_months:
            _fm0 = future_months[0]
            _snap = row.get("snapshot_date")
            _frac = 1.0
            try:
                _sd = pd.Timestamp(_snap) if _snap and _snap != "(pipeline_only)" else None
            except Exception:
                _sd = None
            if _sd is not None and _sd.to_period("M") == _fm0:
                _dim = _fm0.days_in_month
                _frac = max(0.0, min(1.0, (_dim - _sd.day) / float(_dim)))
            if _frac < 1.0:
                _booked_u = float(wro_lookup.get((uid, fc, _fm0), 0.0) or 0.0)
                _inf = max(in_units.get(_fm0, 0.0) - _booked_u, 0.0)
                if _inf > 0:
                    in_units[_fm0] = _booked_u + _inf * _frac
                    in_source[_fm0] = (in_source.get(_fm0) or "organic") + "+partial"
                if out_units.get(_fm0, 0.0) > 0:
                    out_units[_fm0] = out_units[_fm0] * _frac
                    out_source[_fm0] = (out_source.get(_fm0) or "organic") + "+partial"

        # Volume projection — outbound capped at available stock,
        # total volume capped at MAX_VOLUME_GROWTH_MULTIPLE × start_vol
        start_vol = float(row.get("VolumeStored") or 0.0)
        # New_lite partial-arrival ramp target (see NEW_LITE_PIPELINE_RAMP): the
        # committed pipeline cube for a barely-arrived new_lite merchant. Stays 0
        # unless the commitment materially exceeds what they've already received.
        # Plain exact (uid, fc) match — stale SF FCs were corrected up front by
        # resolve_pipeline_sites(), so re-routed commitments already key here.
        ramp_cube = 0.0
        ramp_rerouted = False
        if bucket == "new_lite" and start_vol > 0 and pd.notna(uid) and pd.notna(fc):
            _ui, _fi = int(uid), int(fc)
            _rc = ramp_target_lookup.get((_ui, _fi), 0.0)
            if _rc > start_vol:                             # only flag when the ramp actually applies
                ramp_cube = _rc
                ramp_rerouted = (_ui, _fi) in ramp_rerouted_pairs
                logger.info("  ramp: uid=%s %s committed=%.0f cuft (%.0f PE) vs stored=%.0f cuft%s",
                            _ui, row.get("SiteName"), ramp_cube, ramp_cube / RAMP_CUFT_PER_PE,
                            start_vol, " [re-routed]" if ramp_rerouted else "")
        # Pick the basis for the volume cap: stored cube for active merchants,
        # EstimatedCube for pipeline_only (who start at 0 and ramp up via WRO).
        if bucket == "pipeline_only":
            cap_basis = float(row.get("EstimatedCube") or 0.0)
        else:
            cap_basis = start_vol
        if ramp_cube > cap_basis:   # let the vol-cap accommodate the ramp target
            cap_basis = ramp_cube
        if MAX_VOLUME_GROWTH_MULTIPLE > 0:
            vol_cap = max(cap_basis * MAX_VOLUME_GROWTH_MULTIPLE,
                          VOLUME_CAP_FLOOR_CUFT)
        else:
            vol_cap = float("inf")

        running_vol = start_vol
        running_units = float(row.get("StoredUnits") or 0.0)
        # Recent-baseline inventory floor (see INVENTORY_FLOOR_AT_CURRENT):
        # an existing merchant's projected cube never drops below today's stored
        # cube. pipeline_only is exempt (start_vol == 0, ramps up via arrival).
        #
        # SEASONAL FLOOR (2026-08-19, promoted from the v3 experiment — see
        # SEASONAL_FLOOR_MIN_RATIO + docs/gastank_v3_investigation_log.md):
        # for established merchants, the floor level itself decays per-month
        # toward the merchant's own seas_in index instead of staying pinned at
        # 1.0x Now for the whole horizon. Clipped at BOTH ends: never above
        # 1.0x Now (a floor must stay a lower bound — upward movement still
        # comes from the natural trajectory exceeding it, unchanged) and never
        # below SEASONAL_FLOOR_MIN_RATIO (protects against a bad seasonal read
        # reintroducing the melting-merchant failure mode this floor exists
        # to prevent). All other buckets keep the flat scalar floor.
        base_floor_vol = (start_vol if (INVENTORY_FLOOR_AT_CURRENT
                                       and bucket != "pipeline_only"
                                       and start_vol > 0) else 0.0)
        if bucket == "established" and base_floor_vol > 0:
            inv_floor_vol_by_month = {
                fm: base_floor_vol * min(max(seas_in.get(fm, 1.0), SEASONAL_FLOOR_MIN_RATIO), 1.0)
                for fm in future_months
            }
        else:
            inv_floor_vol_by_month = {fm: base_floor_vol for fm in future_months}
        inv_floor_vol = base_floor_vol
        if ramp_cube > inv_floor_vol:  # hold new_lite up to its committed pipeline cube
            inv_floor_vol = ramp_cube
            inv_floor_vol_by_month = {fm: inv_floor_vol for fm in future_months}
        # Floor-binding audit trackers: how often / how hard the floor propped
        # this merchant up above what the organic model projected. Surfaced as
        # export-sheet flag columns so we can see who is being held flat (and by
        # how much) despite the trend — especially high-outbound fast-shippers.
        floor_bound_months = 0
        floor_lift_max = 0.0
        floor_lift_end = 0.0
        vol_series: dict[pd.Period, float] = {}
        for fm in future_months:
            # Inbound first (so today's arrival is shippable next month).
            # On a month the booking drives, advance the position by the BOOKED
            # cube rather than units x standing ACU (see WRO_BOOKED_CUBE above).
            # The loop is unit-denominated, so the booked cube is expressed as the
            # units-equivalent that reproduces it exactly at this merchant's ACU:
            # `running_units` then carries the right cube, and the per-type
            # location allocation downstream (which reads vol_series) stays
            # consistent with it. `in_units[fm]` is NOT overwritten — the booked
            # units are a real observation and remain what the Occ tab reports;
            # the difference between the two is the truck's density, and it is
            # surfaced on the export sheet as Booked_WRO_Cuft.
            # SPLIT THE MONTH (corrected 2026-11-03, same day): the booked
            # portion converts at the booking's own density, the inferred
            # remainder at the merchant's ACU. The first cut of this block
            # replaced in_units[fm] outright whenever the In Source BASE was
            # "wro" — but "wro+floor" has base "wro", and on those months the
            # steady-state floor has already raised inbound ABOVE the booking
            # because organic replenishment exceeds the truck. Replacing the
            # whole figure silently discarded that lift: 690 months on the
            # 2026-11-02 labels, where floored inbound ran 2.55x the booked
            # units (27.16M vs 10.66M), worth -31,617 PE — 79% of the block's
            # total effect, and in the wrong direction. The comment above
            # already said those months were "deliberately left alone"; now the
            # code does it. "+wroactual" months need no special case: the
            # restore sets in_units == the booking, so _excess is 0.
            _add_units = in_units[fm]
            _bc = wro_booked_cube.get(fm, 0.0)
            if _bc > 0 and cube_per_unit > 0:
                _booked_u = float(wro_lookup.get((uid, fc, fm), 0.0) or 0.0)
                _excess = max(in_units[fm] - _booked_u, 0.0)
                _add_units = _bc / cube_per_unit + _excess
            running_units += _add_units
            # Cap outbound at available units — can't ship what's not there
            requested = out_units[fm]
            shipped = min(requested, max(running_units, 0))
            if requested > shipped + 0.5:  # got materially capped
                # Append rather than overwrite (2026-11-03): assigning "capped"
                # destroyed whether the underlying outbound was `forecast`,
                # `fcap` or `organic` on 2,431 rows — the same provenance loss
                # `In Source` exists to prevent.
                out_source[fm] = (out_source.get(fm) or "organic") + "+stockout"
            out_units[fm] = shipped
            running_units -= shipped
            running_vol = max(running_units * cube_per_unit, 0.0)
            # Apply volume-growth cap. If we hit the cap, also clip running_units
            # back so loc projections stay consistent with capped volume.
            if running_vol > vol_cap:
                # LEVEL CLAMPS ARE NOW LABELLED AND In Units IS REDUCED TO WHAT
                # ACTUALLY ENTERED (2026-11-03). The volume cap is the most
                # binding clamp in the engine — 13,840 future merchant-months
                # across 1,512 merchant-sites (22% of the book) sit exactly on
                # it — and it was invisible twice over: it clipped
                # `running_units` without touching the `In Units` the Occ tab
                # reports, and `In Source` had no token for it (nor for the
                # inventory floor), so a row could read `organic+floor,
                # In Units 2.1M` while the position never received those units.
                # 511,501 PE-months were cut this way with no trace on the row.
                _before_u = running_units
                running_vol = vol_cap
                if cube_per_unit > 0:
                    running_units = running_vol / cube_per_unit
                _cut = min(max(_before_u - running_units, 0.0), in_units[fm])
                if _cut > 0.5:
                    in_units[fm] = in_units[fm] - _cut
                    in_source[fm] = (in_source.get(fm) or "organic") + "+volcap"
            # Recent-baseline floor LAST, after the growth cap so it can't be
            # clipped away. This is a LEVEL clamp on the displayed series
            # (vol_series, which the loc-type allocation reads) and deliberately
            # does NOT top running_units back up: the natural trajectory keeps
            # running underneath, so vol_series[m] = max(natural_vol[m], floor).
            # A genuinely growing merchant still grows (max(rising, floor) =
            # rising); a declining one is held FLAT at today's cube
            # (max(falling, floor) = floor). Feeding the floored units forward
            # instead would let re-injected units compound through later
            # high-inbound months and turn a declining merchant into a growing
            # one (e.g. AMOS 2.25M → 3.45M) — inflation, not a floor.
            # inv_floor_vol ≤ vol_cap by construction (cap = max(start_vol × 3,
            # 1000) ≥ start_vol), so the floor never fights the cap.
            _floor_this_month = inv_floor_vol_by_month[fm]   # per-month seasonal floor
            if running_vol < _floor_this_month:
                lift = _floor_this_month - running_vol   # cube the floor holds up
                floor_bound_months += 1
                floor_lift_max = max(floor_lift_max, lift)
                floor_lift_end = lift                # prop at the last bound month
                running_vol = _floor_this_month
                # Labelled from 2026-11-03. This is the clamp most people mean
                # by "the floor", and it was the only major one with no token:
                # 10,923 merchant-months were propped by it (324,563 PE-months)
                # with nothing on the row to say so, while the `+floor` token
                # refers to the entirely different FLOW floor (in >= out). A
                # reader could not tell a merchant genuinely holding its level
                # from one being held there. `In Units` is deliberately NOT
                # raised to match — see the note above on why re-injecting
                # floored units compounds into false growth.
                in_source[fm] = (in_source.get(fm) or "organic") + "+invfloor"
            else:
                floor_lift_end = 0.0                 # natural caught up this month
            vol_series[fm] = running_vol

        # Loc-type projection (per DIM_PackageType.Type)
        # Coerce NaN → 0.0. Some merchants don't have rows for every type
        # (e.g. RingBin / BulkPallet may be NaN for Vuori), and `float(NaN)
        # or 0.0` returns NaN because NaN is truthy in Python's `or`. Left
        # untreated, this breaks the proportional-growth allocator below
        # (sum-with-NaN = NaN → falls into the all-Pallette fallback).
        cur_locs = {t: _loc_val(row.get(t)) for t in type_names}
        # Pipeline-only seed (2026-06): pipeline merchants only have SPM, SKUs,
        # and ONE pallet count (Exp_Pallet_Locs) in the merchant_pipeline sheet
        # — Exp_Bin_Locs and Exp_Shelf_Locs are unreliable for these rows.
        #
        # The old loop matched "pallet" in EVERY pallet-class type name
        # (Pallette, HalfPallet, DoublePallet, TallPallet, BulkPallet), so a
        # merchant with Exp_Pallet_Locs=1,000 ended up with 1,000 of EACH type
        # → 9,500 PE total (vs the intended 1,000). Same problem for Bin
        # (replicated to RingBin/DrawerBinS/DrawerBinL) and Shelf (replicated
        # to ShoeShelf). Manifested as e.g. Lulus showing 58K PE for ~6K
        # expected pallets.
        #
        # Fix: only seed the canonical type ("Pallette" — standard pallet),
        # zero everything else. SPM/SKUs are consumed elsewhere for the
        # outbound forecast; this block only sizes the location footprint.
        # Pipeline-only (2026-06 fix): do NOT seed cur_locs with Exp_Pallet_Locs.
        # That seed is REDUNDANT with the EstimatedCube arrival (both are the
        # same expected footprint — Exp_Pallet_Locs ≈ PEs and EstimatedCube =
        # PEs × 60). Seeding cur_locs put the footprint into the "Now" column
        # AND the arrival lump-sum added it again at the arrival month, so the
        # row roughly DOUBLED at arrival (e.g. Truvani @ MDW-14: Now 5,276 →
        # Jul 11,276 = 5,276 seed + 6,000 arrival). Leaving cur_locs at 0 makes
        # "Now" correctly 0 (pipeline_only = not yet stored) and lets the
        # EstimatedCube arrival build the footprint ONCE, at expected_arrival,
        # routed to Pallette by the loc-seeding fallback below. Merchants whose
        # arrival is beyond the 8-month horizon correctly show 0 in-window.
        # (No type template needed — snapshot_total_cube==0 → Pallette fallback.)
        pass

        # Bin:shelf ratio for new SKUs (default to bin if no shelves yet)
        bin_keys   = [t for t in type_names if "bin" in t.lower()]
        shelf_keys = [t for t in type_names if "shelf" in t.lower() or "shelves" in t.lower()]
        bin_count   = sum(cur_locs[t] for t in bin_keys)
        shelf_count = sum(cur_locs[t] for t in shelf_keys)

        # Loc projection runs off the *capped* volume series so it stays
        # consistent with vol_series (rather than recomputing from raw flow,
        # which would double-count what the volume cap already trimmed).
        # Snapshot of the merchant's CURRENT cube-by-type mix — used as a
        # template when re-seeding after a drain-to-zero (see fix below).
        # Without this, a B2B merchant on DoublePallet (e.g. AMOS at ABE-5,
        # 688 doubles today) who drains in Jul then refills in Sep would have
        # all the new cube dumped into "Pallette" by the seeding path, giving
        # impossible numbers (e.g. AMOS Dec '26 = 11,808 single pallets at a
        # site that has only 247 single-pallet positions physically).
        _site_nm = row.get("SiteName")
        snapshot_cube_per_type = {
            t: cur_locs.get(t, 0.0) * cube_per_loc_for(_site_nm, t)
            for t in type_names
        }
        snapshot_total_cube = sum(snapshot_cube_per_type.values())

        # DENSITY-PRESERVING ALLOCATION (2026-09-22). Locations track the
        # merchant's own volume curve at their observed cube-per-location
        # density, holding their current type mix:
        #     locs[t](month) = cur_locs[t] × (vol(month) / start_vol)
        #
        # This replaces a split rule where depletion scaled proportionally but
        # growth divided a RECORDED-cube delta by the THEORETICAL
        # CUBE_PER_LOC_BY_TYPE capacity. Three reasons that was wrong:
        #
        #   1. UNIT MISMATCH. delta_cube is recorded cube; CUBE_PER_LOC_BY_TYPE
        #      is a location's physical capacity. Dividing one by the other is
        #      only valid at 100% theoretical fill. Measured on the 2026-09-22
        #      build: only 6.8% of (site, merchant) pairs sit within ±20% of
        #      that assumption, the median is 0.32 (ordinary partial fill) and
        #      2.8% exceed 2x. So the divisor was wrong for ~93% of the book —
        #      understating footprint growth for the partial-fill majority,
        #      overstating it for the dense tail. Net ~61,390 PE understated
        #      network-wide at Apr 2027, with far larger per-site errors
        #      cancelling inside that total.
        #
        #   2. GROWTH/DEPLETION ASYMMETRY (a ratchet). Because only growth used
        #      the theoretical divisor, an oscillating merchant gained locations
        #      on every up-move and gave back only proportionally on every
        #      down-move. AMOS at ABE-5 returned to its exact starting volume
        #      (647,005 cuft) in Jan 2027 carrying 8,118 PE against 5,588 PE at
        #      that same volume today. Allocation is now a pure function of
        #      vol(month) rather than of the path taken, so no ratchet can form.
        #
        #   3. ROBUSTNESS TO UPSTREAM CUBE ERRORS. Scaling by the merchant's own
        #      density cancels any scale error in recorded cube: inflate
        #      VolumeStored k-fold and both start_vol and vol(month) carry k.
        #      This is what made AMOS at ONT-11 project 44,253 PE off 4,004 PE
        #      today — a ~6x dims overstatement (case dimensions recorded
        #      against each-level quantities) met a divisor carrying no such 6x,
        #      so every incremental cubic foot minted ~6x too many pallets.
        #
        # CUBE_PER_LOC_BY_TYPE survives below only for a merchant with no
        # observed footprint to inherit a density from.
        # PATH-INDEPENDENT ALLOCATION (2026-09-23). Locations are a pure
        # function of that month's volume, never of the path taken to reach it:
        #
        #   v >= start_vol :  locs[t] = cur_locs[t] + (v - start_vol)*share[t]/cuft[t]
        #   v <  start_vol :  locs[t] = cur_locs[t] * (v / start_vol)
        #
        # share[t] is the merchant's cube-by-type mix FIXED AT THE SNAPSHOT,
        # not recomputed from a running total.
        #
        # WHY THIS SHAPE, AND NOT PROPORTIONAL SCALING. A backtest over 5,541
        # merchant-sites (2026-05-04 -> 2026-09-01, both rules fed ACTUAL
        # observed volumes so only the allocation is scored) rejected the
        # obvious-looking alternative of scaling locations proportionally with
        # volume at the merchant's own observed density. Proportional won on
        # the median -- 9.3% vs 10.7% median abs error, better in every density
        # band below 1.0, and near-zero median bias -- but it is MULTIPLICATIVE,
        # so it has unbounded sensitivity to a small starting cube. In aggregate
        # it predicted 2,599,805 locations against 518,060 actual (5x overshoot,
        # 148.8% mean abs error). The additive form below came within 6.6% in
        # aggregate (483,962 vs 518,060, 31.7% mean abs error). For capacity
        # planning the AGGREGATE is the deliverable, so additive wins despite a
        # -3.9% median bias (-10.4% on merchants that grew). Do not "fix" that
        # bias by switching to proportional without re-running the backtest.
        #
        # WHAT CHANGED vs the long-standing original: only the path dependence.
        # The original accumulated locations month-over-month from prev_vol, so
        # growth (minting locations at the theoretical rate) and depletion
        # (scaling proportionally) were asymmetric -- an oscillating merchant
        # ratcheted upward permanently. AMOS at ABE-5 returned to its exact
        # starting volume (647,005 cuft) in Jan 2027 carrying 8,118 PE against
        # 5,588 PE at that same volume today. Anchoring both branches to the
        # snapshot makes locs(v) single-valued, so no ratchet can form.
        #
        # NOTE: the divisor is THEORETICAL capacity, so a merchant whose
        # recorded cube is corrupted still distorts this projection (AMOS at
        # ONT-11 being the worst case). That is corrected at source by the
        # derived dims rules in queries/user_breakdown.sql and
        # queries/inbound_wro.sql -- deliberately not compensated for here.
        cur_locs_total = sum(cur_locs.get(t, 0.0) for t in type_names)
        have_observed_footprint = start_vol > 0 and cur_locs_total > 0

        # ── DIMS-AWARE DIVISOR (2026-10-20, user directive) ────────────────
        # The allocator turns incremental CUBE into LOCATIONS by dividing by a
        # type's physical capacity. That assumes recorded cube is physically
        # sane. Where it is not, the inflation converts straight into phantom
        # locations, and the worse the dims the worse the explosion:
        #
        #   DPL Trading @ PHX-3 records 18,090 cu ft across 13 pallet
        #   positions -- 1,392 cu ft each against a 60 cu ft ceiling, 23x
        #   physically impossible. Its cube tripling to 53,947 therefore minted
        #   (53,947-18,090)/60 = 598 extra pallet positions and took the site
        #   13 -> 611 PE, with NO booked WRO and NO commitment behind it; the
        #   whole trajectory was `organic`. Same mechanism as AMOS @ ONT-11.
        #
        # Fix: scale the divisor by the merchant-site's own dims ratio when
        # that ratio exceeds 1. Dividing by what they demonstrably pack per
        # location cancels the inflation, because the same corrupted quantity
        # then appears in numerator and denominator. A merchant cannot be
        # assumed to need MORE locations per cubic foot than they already
        # demonstrate, so this can only ever REDUCE invented locations.
        #
        # This is NOT the proportional-at-observed-density variant that was
        # built, shipped and rejected in Sept (5x aggregate overshoot) -- that
        # one was multiplicative. The additive form is untouched; only the
        # divisor moves. BACKTESTED over 2,805 merchant-sites /
        # 2026-04-29..2026-10-18 feeding both rules the ACTUAL observed
        # volumes: touches 272 of 7,167 merchant-site-types (3.8%), MAE
        # 22.4% -> 22.0%, and +16,801 locations of accuracy on the rows it
        # touches (396939 @ ONT-1 predicted 2,865 -> 848 against 576 actual;
        # 410054 @ DFW-11 1,899 -> 128 against 30). Aggregate moves +0.3% ->
        # -3.6%: the old +0.3% was offsetting errors, not accuracy -- it
        # over-predicted the dims-broken rows while under-predicting the
        # typical one (median -4.8%). Removing the over-prediction exposes a
        # pre-existing median bias it had been masking.
        # Uses the allocator's OWN capacity table (site-aware via
        # cube_per_loc_for) rather than data_quality.TYPE_CUFT_CAP, so the
        # ratio and the divisor it scales are expressed in the same units.
        # The two tables agree on BulkPallet since 2026-10-12 but still differ
        # on TallPallet (60 vs 80), and mixing them would silently bias the
        # multiplier for TallPallet-heavy merchants.
        _phys_cap = sum(cur_locs.get(t, 0.0) * cube_per_loc_for(_site_nm, t)
                        for t in type_names)
        _dims_mult = 1.0
        if _phys_cap >= 500.0 and start_vol > 0:
            _dims_mult = max(1.0, start_vol / _phys_cap)
        growth_share = (
            {t: snapshot_cube_per_type[t] / snapshot_total_cube for t in type_names}
            if snapshot_total_cube > 0 else {}
        )

        loc_series: dict[pd.Period, dict[str, float]] = {}
        for fm in future_months:
            v = vol_series[fm]

            if have_observed_footprint and v < start_vol:
                # Depletion: scale the whole footprint down with volume.
                scale = v / start_vol
                running_locs = {
                    t: cur_locs.get(t, 0.0) * scale for t in type_names
                }
            elif have_observed_footprint:
                # At or above today's cube: hold the current footprint and add
                # locations for the incremental cube, spread across the
                # merchant's existing type mix.
                running_locs = {t: cur_locs.get(t, 0.0) for t in type_names}
                delta = v - start_vol
                if delta > 0 and growth_share:
                    for t in type_names:
                        cuft_per_loc = cube_per_loc_for(_site_nm, t) * _dims_mult
                        if cuft_per_loc <= 0:
                            continue
                        running_locs[t] += (delta * growth_share[t]) / cuft_per_loc
                elif delta > 0 and pallette_typename and pallette_cuft > 0:
                    running_locs[pallette_typename] = (
                        running_locs.get(pallette_typename, 0.0) + delta / pallette_cuft
                    )
            else:
                # Brand-new / pipeline_only merchant: no observed footprint to
                # anchor on, so size the whole volume against theoretical
                # capacity. Preserve the snapshot type mix when the merchant
                # holds locations but no cube, else route to Pallette.
                running_locs = {t: 0.0 for t in type_names}
                if v > 0:
                    if snapshot_total_cube > 0:
                        for t in type_names:
                            cuft_per_loc = cube_per_loc_for(_site_nm, t) * _dims_mult
                            if cuft_per_loc <= 0:
                                continue
                            running_locs[t] = (v * growth_share[t]) / cuft_per_loc
                    elif pallette_typename and pallette_cuft > 0:
                        running_locs[pallette_typename] = v / pallette_cuft

            loc_series[fm] = dict(running_locs)

        # Persist row
        rec: dict[str, Any] = {
            "Region":             row.get("Region"),
            "Code":               row.get("Code"),
            "SiteName":           row.get("SiteName"),
            "UserId":             int(uid) if pd.notna(uid) else None,
            "CompanyName":        row.get("CompanyName"),
            "Parent_Account":     row.get("Parent_Account"),
            "Merchant_Tenure":    row.get("Merchant_Tenure"),
            "PlanningCategory":   row.get("PlanningCategory"),
            "Fin_segment":        row.get("Fin_segment"),
            "bucket":             bucket,
            "ACU":                round(cube_per_unit, 6),
            "SKUs":               row.get("SKUs"),
            "TotalLocations":     row.get("TotalLocations"),
            "ReachableLocations": row.get("ReachableLocations"),
            "StoredUnits":        row.get("StoredUnits"),
            "VolumeStored":       row.get("VolumeStored"),
            "snapshot_date":      row.get("snapshot_date"),
            # Floor-binding audit (see INVENTORY_FLOOR_AT_CURRENT). floor_applied
            # = the organic model wanted to draw this merchant BELOW today's cube
            # and the recent-baseline floor held them flat. Cross-ref
            # trailing_out_cuft_mo to isolate high-outbound fast-shippers we've
            # put a ceiling on (the ones most worth a manual sanity check).
            # Booked cube that drove the position instead of units x ACU, and
            # what the old units x ACU route would have produced — so the change
            # is auditable per row rather than silent (see WRO_BOOKED_CUBE).
            "Booked_WRO_Cuft":      round(sum(wro_booked_cube.values()), 1),
            "Booked_WRO_Months":    int(len(wro_booked_cube)),
            "WRO_ACU_Cuft_Was":     round(sum(min(in_units[m],
                                                  float(wro_lookup.get((uid, fc, m), 0.0) or 0.0))
                                              * cube_per_unit
                                              for m in wro_booked_cube), 1),
            "floor_applied":        bool(floor_bound_months > 0),
            "floor_months":         int(floor_bound_months),
            "floor_lift_max_cuft":  round(floor_lift_max, 1),
            "floor_lift_end_cuft":  round(floor_lift_end, 1),
            "trailing_out_cuft_mo": round(trailing_out_actual * cube_per_unit, 1),
            # New_lite partial-arrival ramp (see NEW_LITE_PIPELINE_RAMP): held up to
            # a recent committed pipeline arrival rather than their thin receipt.
            "pipeline_ramped":      bool(ramp_cube > 0),
            "ramp_committed_cuft":  round(ramp_cube, 1),
            "ramp_rerouted":        bool(ramp_rerouted),
            # Ramp deadline passed without reaching RAMP_MATERIALIZED_PCT (see
            # NEW_LITE_PIPELINE_RAMP) — the commitment likely won't materialize
            # as stated; worth a manual look rather than trusting it further.
            "ramp_expired_unmaterialized": bool(uid in ramp_expired_by_uid) if pd.notna(uid) else False,
            "ramp_pct_at_expiry":   round(ramp_expired_by_uid.get(int(uid), 0.0) * 100, 1)
                                    if pd.notna(uid) and int(uid) in ramp_expired_by_uid else None,
        }
        for t in type_names:
            rec[f"current_{t}"] = round(cur_locs.get(t, 0.0), 1)

        # Reachable-locs projection (2026-07, user ask): merchant's current
        # reachable share scaled by projected total locations. New footprints
        # (pipeline_only / zero-loc merchants) default to fully reachable until
        # data says otherwise. Site-level Reach Fill % divides the rollup of
        # this by the site's Total_reachable_locs from the historical sheet.
        _tl = _loc_val(row.get("TotalLocations"))
        _rl = _loc_val(row.get("ReachableLocations"))
        reach_ratio = (_rl / _tl) if _tl > 0 else 1.0

        for fm in future_months:
            label = fm.strftime("%b %Y")
            rec[f"In Units {label}"]   = round(in_units[fm], 0)
            rec[f"In Source {label}"]  = in_source.get(fm, "organic")
            rec[f"Out Units {label}"]  = round(out_units[fm], 0)
            rec[f"Out Source {label}"] = out_source.get(fm, "organic")
            rec[f"Vol Cuft {label}"]   = round(vol_series[fm], 1)
            for t in type_names:
                rec[f"{t} {label}"] = round(loc_series[fm].get(t, 0.0), 1)
            rec[f"Reach Locs {label}"] = round(
                sum(loc_series[fm].values()) * reach_ratio, 1)
        rows_out.append(rec)

    if unresolved:
        unresolved.sort(key=lambda t: -t[2])
        tot = sum(v for _, _, v in unresolved)
        logger.warning(
            "DROPPED %d merchant-site row(s) holding real inventory: no FulfillmentCenterId "
            "(site absent from `universe` and from Site Plan). %.0f cu ft (~%.0f PE) is NOT in "
            "this projection. Add the site back to universe, or restore data/Site Plan.xlsx.",
            len(unresolved), tot, tot / RAMP_CUFT_PER_PE)
        for site, uid, vol in unresolved[:10]:
            logger.warning("    %-32s uid=%-9s %12s cu ft", site[:32], uid, f"{vol:,.0f}")
    return pd.DataFrame(rows_out)


# ─── Rollups ────────────────────────────────────────────────────────────────

# Per-month metric columns beyond the loc types. site_rollup and _melt_to_long
# both iterate THIS dict, so a new projected metric is registered here once
# instead of hand-enumerating it in every consumer (a missed spot fails
# silently — the column just vanishes from site_mom). Value = the wide-frame
# column holding the metric's "Now" snapshot, or None for flows that are 0 at
# Now. (region_rollup needs nothing: it sums all non-key columns dynamically.)
MONTH_METRICS: dict[str, str | None] = {
    "In Units":   None,
    "Out Units":  None,
    "Vol Cuft":   "VolumeStored",
    "Reach Locs": "ReachableLocations",
}
DELTA_METRICS = ["Vol Cuft", "Reach Locs"]  # emit a Δ column (plus every loc type)


def site_rollup(merchant_proj: pd.DataFrame, type_names: list[str],
                future_months: list[pd.Period]) -> pd.DataFrame:
    keys = ["Region", "Code", "SiteName"]
    sum_cols = ["TotalLocations", "ReachableLocations", "StoredUnits", "VolumeStored"]
    sum_cols += [f"current_{t}" for t in type_names]
    for fm in future_months:
        label = fm.strftime("%b %Y")
        sum_cols += [f"{m} {label}" for m in MONTH_METRICS]
        sum_cols += [f"{t} {label}" for t in type_names]
    agg = {c: "sum" for c in sum_cols if c in merchant_proj.columns}
    out = merchant_proj.groupby(keys, dropna=False, as_index=False).agg(agg)
    out["merchant_count"] = (
        merchant_proj.groupby(keys, dropna=False)["UserId"].nunique().values
    )
    # Site-level ACU (capacity-weighted): VolumeStored / StoredUnits
    out["ACU"] = np.where(out["StoredUnits"] > 0,
                          out["VolumeStored"] / out["StoredUnits"], 0.0)
    return out


def region_rollup(site_df: pd.DataFrame, type_names: list[str],
                  future_months: list[pd.Period]) -> pd.DataFrame:
    sum_cols = [c for c in site_df.columns
                if c not in ("Region", "Code", "SiteName", "merchant_count", "ACU")]
    agg = {c: "sum" for c in sum_cols}
    agg["merchant_count"] = "sum"
    out = site_df.groupby("Region", dropna=False, as_index=False).agg(agg)
    out["site_count"] = site_df.groupby("Region", dropna=False)["SiteName"].nunique().values
    out["ACU"] = np.where(out["StoredUnits"] > 0,
                          out["VolumeStored"] / out["StoredUnits"], 0.0)
    return out


def _melt_to_long(
    wide_df: pd.DataFrame,
    id_cols: list[str],
    type_names: list[str],
    future_months: list[pd.Period],
    snapshot_label: str = "Now",
) -> pd.DataFrame:
    """Reshape wide projection into long format: one row per (id_cols × Month).
    Adds period-over-period deltas for Vol Cuft and each loc type so you can
    read changes without spreading across 140 columns."""
    rows: list[dict[str, Any]] = []
    for _, r in wide_df.iterrows():
        # Snapshot row (current month) — MONTH_METRICS maps each metric to its
        # current-state source column (None → 0 flow at Now); loc types come
        # from current_*.
        snap = {c: r.get(c) for c in id_cols}
        snap["Month"] = snapshot_label
        snap["Out Source"] = ""   # "Now" is current state — no projection source applicable
        snap["In Source"]  = ""   # same — Now carries no inbound-source label
        for m, src in MONTH_METRICS.items():
            snap[m] = _loc_val(r.get(src)) if src else 0
        for t in type_names:
            snap[t] = _loc_val(r.get(f"current_{t}", 0))
        rows.append(snap)
        # Future month rows
        for fm in future_months:
            label = fm.strftime("%b %Y")
            rec = {c: r.get(c) for c in id_cols}
            rec["Month"]      = label
            rec["Out Source"] = str(r.get(f"Out Source {label}", "") or "")
            rec["In Source"]  = str(r.get(f"In Source {label}", "") or "")
            for m in MONTH_METRICS:
                rec[m] = _loc_val(r.get(f"{m} {label}", 0))
            for t in type_names:
                rec[t] = _loc_val(r.get(f"{t} {label}", 0))
            rows.append(rec)

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    # Sort so MoM diffs are computed in the right order
    df["_order"] = df["Month"].map(
        {snapshot_label: 0,
         **{fm.strftime("%b %Y"): i + 1 for i, fm in enumerate(future_months)}}
    )
    df = df.sort_values(id_cols + ["_order"]).reset_index(drop=True)

    # MoM deltas (Δ vs prior month for the same id-group)
    grp = df.groupby(id_cols, dropna=False, sort=False)
    for col in DELTA_METRICS + type_names:
        df[f"Δ {col}"] = grp[col].diff().fillna(0).round(1)
    df["Net Units"] = (df["In Units"] - df["Out Units"]).round(0)
    df = df.drop(columns="_order")
    return df


# ─── Excel output ───────────────────────────────────────────────────────────

def _autosize(ws, df: pd.DataFrame, min_w: int = 10, max_w: int = 32) -> None:
    for i, col in enumerate(df.columns, 1):
        try:
            sample = df[col].astype(str).head(200)
            w = max(len(str(col)), int(sample.str.len().max() or 0)) + 2
        except Exception:
            w = len(str(col)) + 2
        ws.column_dimensions[get_column_letter(i)].width = min(max(w, min_w), max_w)


def write_xlsx(
    merchant_proj: pd.DataFrame,
    site_df: pd.DataFrame,
    region_df: pd.DataFrame,
    bucket_summary: pd.DataFrame,
    type_names: list[str],
    future_months: list[pd.Period],
    snapshot_date: str,
    reach_cap: pd.DataFrame | None = None,
) -> None:
    reach_cap = (reach_cap if reach_cap is not None
                 else pd.DataFrame(columns=["SiteName", "Total_reachable_locs", "CreatedLocations"]))
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    meta = pd.DataFrame([
        ["Generated", datetime.now().isoformat(timespec="seconds")],
        ["Snapshot date (current state)", snapshot_date],
        ["Horizon (months)", HORIZON_MONTHS],
        ["Months projected", ", ".join(fm.strftime("%b %Y") for fm in future_months)],
        ["Buckets", "established / new_lite / pipeline_only / deadwood"],
        ["Established formula",
         "trend(last 6mo slope, intercepted at recent_level) × per-merchant prior-year-same-month idx"],
        ["New_lite formula",
         "weight = own_months/6 (capped at 1); blended_baseline = w*own + (1-w)*fallback;"
         " fallback = parent_account → planning_category → network. Seasonality from same fallback chain."],
        ["Pipeline_only formula",
         "EstimatedCube → units (via merchant ACU or network avg) lump-sum at expected_arrival;"
         " outbound = SPM × UPO ramped 0/30/60/100% over 4 months."],
        ["Deadwood definition",
         f"Tenure='{DEADWOOD_TENURE_LABEL}' AND zero outbound in last {DEADWOOD_VELOCITY_DAYS}d. Volume held flat."],
        ["Inbound layering",
         f"For non-pipeline_only buckets: committed = {INBOUND_LAYERING_MODE}(pipeline_arrivals, wro_scheduled);"
         " if committed > 0 it overrides organic; else organic. Pipeline_only stacks WRO on top of EstimatedCube."],
        ["Outlier guard",
         f"baseline_in capped at max(StoredUnits, {OUTLIER_INBOUND_OUTBOUND_RATIO}× baseline_out)"
         " for established + new_lite. Protects against rare single-WRO data anomalies."
         " Set OUTLIER_INBOUND_OUTBOUND_RATIO=0 to disable."],
        ["Volume growth cap",
         f"vol[m] ≤ max(start_vol × {MAX_VOLUME_GROWTH_MULTIPLE}, "
         f"{VOLUME_CAP_FLOOR_CUFT:.0f} cuft floor). Prevents trend × seasonality"
         " compounding into runaway projections on bursty-inbound merchants."
         " For pipeline_only, basis is EstimatedCube instead of current vol."],
        ["Steady-state floor (established)",
         f"STEADY_STATE_FOR_ALL_ESTABLISHED={STEADY_STATE_FOR_ALL_ESTABLISHED}. "
         "When True, every established merchant has inbound floored at outbound"
         " (no drawdown). Aligns with network reality of ~58% YoY growth, not decline."],
        ["Steady-state overrides (new_lite)",
         f"For merchants in STEADY_STATE_MERCHANT_OVERRIDES (currently: "
         f"{sorted(STEADY_STATE_MERCHANT_OVERRIDES)}), inbound is floored at outbound."
         " Use to extend the floor to specific new_lite merchants."],
        ["Volume formula",
         "vol[m] = max(vol[m-1] + (in_units[m] - out_units[m]) × ACU, 0)"],
        ["ACU", "VolumeStored / StoredUnits per merchant; site-level = sum(Vol) / sum(Units)"],
        ["Loc-type evolution",
         "Depletion: every type scales proportionally with vol change."
         " Growth: excess cube goes to Pallette at 60 cu ft per location"
         " (cube footprints from historical.sql, NOT DIM_PackageType.PEConversionFactor"
         " which is in PEs, not cu ft)."
         " New SKUs: 1 bin or shelf each at merchant's current ratio (default bin)."],
        ["Reach Locs / Reach Fill %",
         "Reach Locs = projected occupied reachable locations (merchant's current"
         " reachable share × projected total locs; new footprints assumed fully"
         " reachable). Site Reach Fill % = Reach Locs ÷ Total_reachable_locs at"
         " the latest weekstart in the historical sheet (dashboard Loc Fill Rate"
         " % denominator). Sites missing from historical show blank."],
        ["SKUs (merchant_mom)",
         "Current true_dist_SKUs carried FLAT across months — not projected;"
         " no honest forward SKU signal without merchant forecasts."],
        ["DIM_PackageType columns", ", ".join(type_names)],
        ["Excluded UserIds", str(sorted(EXCLUDED_USERIDS))],
    ], columns=["field", "value"])

    bucket_pretty = bucket_summary if not bucket_summary.empty else pd.DataFrame(
        [["(no merchants)", 0]], columns=["bucket", "merchant_count"]
    )

    # ACU per site headline sheet
    acu_summary = site_df[["Region", "Code", "SiteName", "merchant_count",
                            "StoredUnits", "VolumeStored", "ACU"]].copy()
    acu_summary = acu_summary.sort_values(["Region", "Code"]).reset_index(drop=True)

    # Long-format MoM views — one row per (id × Month) with Δ vs prior month.
    # Easier to read than the wide 140-col export.
    snapshot_label = "Now"
    site_mom = _melt_to_long(
        site_df, ["Region", "Code", "SiteName"], type_names, future_months, snapshot_label
    )
    merchant_mom = _melt_to_long(
        merchant_proj,
        # SKUs rides along as an id col: current snapshot carried flat across
        # months (deliberately NOT projected — no honest forward SKU signal
        # without merchant forecasts; committed-WRO SKU counts mix restocks
        # with new SKUs and would overstate).
        ["Region", "Code", "SiteName", "UserId", "CompanyName", "bucket", "SKUs"],
        type_names, future_months, snapshot_label,
    )

    # Reach Fill % (site_mom): reachable-locs rollup ÷ the site's reachable
    # capacity (see load_reach_capacity). Sites absent from historical (new
    # launches) get NaN → blank in Excel. NOTE: this is a build-time value; the
    # normalize step rescales merchant_mom without touching site_mom, so on the
    # post-chain workbook recompute it as Σ merchant_mom["Reach Locs"] ÷ the
    # reach_capacity sheet (same rule as the GlidePath-Pivot staleness lesson).
    if not reach_cap.empty and "Reach Locs" in site_mom.columns:
        _cap_lookup = reach_cap.set_index("SiteName")["Total_reachable_locs"]
        _capser = site_mom["SiteName"].map(_cap_lookup)
        site_mom["Reach Fill %"] = (100.0 * site_mom["Reach Locs"] / _capser).round(1)

    # Preserve any user-added sheets (e.g. a hand-built pivot on "Sheet1") by
    # opening in append mode when the workbook already exists. `if_sheet_exists
    # ="replace"` swaps just our generated sheets, leaving foreign sheets
    # untouched. Pivot tables survive openpyxl's round-trip in 3.0+, but you
    # may need "Refresh All" in Excel after the rebuild.
    # Tiny reference sheet so downstream consumers (normalize/overlay scripts,
    # Network Planner) can RECOMPUTE Reach Fill % after rescaling merchant_mom
    # instead of trusting the build-time site_mom column.
    reach_cap_df = reach_cap.sort_values("SiteName").reset_index(drop=True)

    GENERATED_SHEETS = [
        "readme", "bucket_counts", "acu_per_site",
        "region_summary", "site_summary",
        "site_mom", "merchant_mom", "export", "reach_capacity",
    ]
    writer_kwargs: dict[str, Any] = (
        {"mode": "a", "if_sheet_exists": "replace"}
        if OUTPUT_PATH.exists() else {"mode": "w"}
    )
    # ENGINE PINNED TO openpyxl — DO NOT "optimise" THIS TO xlsxwriter.
    #
    # The block at the end of this `with` reaches into `xw.book` and uses the
    # openpyxl object model: wb[sheet_name], PatternFill/Font/Alignment on ws[1],
    # ws.freeze_panes, and _autosize() writing ws.column_dimensions. xlsxwriter's
    # Workbook is NOT subscriptable and has none of those, so the engine swap on
    # 2026-11-16 made this raise
    #     TypeError: 'Workbook' object is not subscriptable
    # partway through the AMOS overlay — after the projection work was done.
    # Every other writer in the chain has no post-write formatting and is on the
    # fast path; this one pays ~14s more to keep the header styling and frozen
    # panes people actually read this workbook with. Port the formatting to the
    # xlsxwriter API first if you want the speed, and check the result visually.
    with excel_writer(OUTPUT_PATH, engine="openpyxl", **writer_kwargs) as xw:
        meta.to_excel(xw,           sheet_name="readme",         index=False)
        bucket_pretty.to_excel(xw,  sheet_name="bucket_counts",  index=False)
        acu_summary.to_excel(xw,    sheet_name="acu_per_site",   index=False)
        region_df.to_excel(xw,      sheet_name="region_summary", index=False)
        site_df.to_excel(xw,        sheet_name="site_summary",   index=False)
        site_mom.to_excel(xw,       sheet_name="site_mom",       index=False)
        merchant_mom.to_excel(xw,   sheet_name="merchant_mom",   index=False)
        merchant_proj.to_excel(xw,  sheet_name="export",         index=False)
        reach_cap_df.to_excel(xw,   sheet_name="reach_capacity", index=False)

        wb = xw.book
        header_fill = PatternFill("solid", fgColor="1F2937")
        header_font = Font(bold=True, color="FFFFFF")
        for sheet_name in GENERATED_SHEETS:
            ws = wb[sheet_name]
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="left", vertical="center")
            ws.freeze_panes = "A2"

        for sn, dfp in [("readme", meta), ("bucket_counts", bucket_pretty),
                        ("acu_per_site", acu_summary),
                        ("region_summary", region_df), ("site_summary", site_df),
                        ("site_mom", site_mom), ("merchant_mom", merchant_mom),
                        ("export", merchant_proj), ("reach_capacity", reach_cap_df)]:
            _autosize(wb[sn], dfp)


# ─── Main ───────────────────────────────────────────────────────────────────

def detect_relocations(weeks: int = 8, min_pe: float = 50.0,
                        net_balance_max: float = 0.35,
                        out: str | None = None) -> int:
    """Detect merchants MOVING between sites, before the model mis-allocates
    them (folded in from the former standalone detect_merchant_relocation.py,
    2026-08-19 — same script, alternate mode: `--detect-relocations`).

    WHY THIS EXISTS (2026-08-18). Scoring the July drops against August
    actuals surfaced a mechanism none of the existing guardrails address:
    RYZE was projected 609 PE at ARR-1 (actual 1) while simultaneously
    projected 0 PE at MKE-2 (actual 557) — in every drop. The merchant had
    relocated ARR-1 -> MKE-2. RYZE's TOTAL was fine (3,229 projected vs 2,892
    actual, +11.7%); the engine simply had them in the wrong place. That
    pattern accounted for ~24% of the gross over-projection across 10
    merchants (True Classic Tees ONT-12/YYZ-5 -> YYZ-7/DFW-14 offset 1,008 PE
    with a net miss of only +62; Bondi Boost SYD-2 -> SYD-3 offset 422 PE
    with a net of +11).

    Two reasons it is invisible to everything else:
      * It nets out at merchant level, so no network or region total moves.
      * `resolve_pipeline_sites()` re-routes stale *pipeline* rows to the
        receiving site, but there is no equivalent for an ESTABLISHED
        merchant physically moving between two live sites. The steady-state
        floor then faithfully holds the old site flat — exactly wrong for a
        departure.

    DETECTION. Uses merchant_fc_week.pkl (weekly on-hand at UserId x FC x
    week) — actual observed inventory, not projections. For each merchant
    with activity at 2+ sites, compare a recent window against a prior
    window and look for cube LEAVING one site while ARRIVING at another in
    the same merchant. Emits a confidence-ranked list so a reviewer can
    confirm before anything is re-pointed.

    Deliberately report-only. It writes a spreadsheet; it does not touch the
    engine. A relocation is a business fact that wants confirming (a
    merchant can legitimately run two sites, or be mid-split), so this is a
    queue for review, not an auto-fix.

    Rows are CLASSIFIED, not all called relocations — growth and reduction
    are real patterns worth seeing, but they are not moves:
        relocation  — origin empties, destination gains, same region, net ~ 0
        growth      — destination gained materially more than origin lost
        reduction   — origin lost materially more than destination gained
        cross-region— origin/destination share no region; implausible as a
                       move (catches e.g. SBLY "moving" Sydney -> California,
                       which was really unrelated growth at each site)

    Gates that prevent false positives (learned from a real user-caught
    false positive, 2026-08-18): origin and destination must share a REGION,
    and |net change| must be small relative to the offsetting movement (a
    genuine move roughly CANCELS — what leaves one site shows up at the
    other, so the merchant's own total barely changes). Confidence weights
    net-balance most heavily (0.40) because it is the single most diagnostic
    signal, ahead of origin-emptied (0.30), footprint-share (0.20), and
    absolute size (0.10).
    """
    mfw = pd.read_pickle(CACHE_DIR / "merchant_fc_week.pkl")
    if "OnHand_PalletEqs" in mfw.columns:
        vol, divisor = "OnHand_PalletEqs", 1.0
    else:
        cand = [c for c in mfw.columns if "hand" in c.lower() and "cube" in c.lower()]
        if not cand:
            raise SystemExit(f"no on-hand column in merchant_fc_week; have {list(mfw.columns)}")
        vol, divisor = cand[0], 60.0

    wk = "WeekStart" if "WeekStart" in mfw.columns else "weekstart"
    mfw[wk] = pd.to_datetime(mfw[wk], errors="coerce")
    mfw = mfw.dropna(subset=[wk])
    if "IsPackagingMat" in mfw.columns:
        mfw = mfw[mfw["IsPackagingMat"].astype(str).str.strip().str.lower() != "yes"]

    latest = mfw[wk].max()
    recent_lo = latest - pd.Timedelta(weeks=weeks)
    prior_lo = recent_lo - pd.Timedelta(weeks=weeks)
    logger.info("relocation detect: on-hand=%s latest=%s recent=%s..%s prior=%s..%s",
                vol, latest.date(), recent_lo.date(), latest.date(), prior_lo.date(), recent_lo.date())

    site_col = "SiteName" if "SiteName" in mfw.columns else "FulfillmentCenterId"

    def win(lo, hi):
        s = mfw[(mfw[wk] > lo) & (mfw[wk] <= hi)]
        return (s.groupby(["UserId", site_col])[vol].mean() / divisor).rename("pe")

    rec = win(recent_lo, latest).reset_index().rename(columns={"pe": "recent_pe"})
    pri = win(prior_lo, recent_lo).reset_index().rename(columns={"pe": "prior_pe"})
    j = rec.merge(pri, on=["UserId", site_col], how="outer").fillna({"recent_pe": 0.0, "prior_pe": 0.0})
    j["delta_pe"] = j["recent_pe"] - j["prior_pe"]

    reg_col = "RegionName" if "RegionName" in mfw.columns else None
    site_region = (mfw.drop_duplicates(site_col).set_index(site_col)[reg_col]
                   if reg_col else pd.Series(dtype=object))

    rows = []
    for uid, g in j.groupby("UserId"):
        if g[site_col].nunique() < 2:
            continue
        out_ = g[g["delta_pe"] <= -min_pe]
        inn = g[g["delta_pe"] >= min_pe]
        if out_.empty or inn.empty:
            continue
        left = float(-out_["delta_pe"].sum())
        gained = float(inn["delta_pe"].sum())
        offset = min(left, gained)
        if offset < min_pe:
            continue
        origin_resid = float(out_["recent_pe"].sum())
        origin_prior = float(out_["prior_pe"].sum())
        emptied = 1 - (origin_resid / origin_prior) if origin_prior > 0 else 0.0

        net = float(g["delta_pe"].sum())
        balance = abs(net) / offset if offset > 0 else np.inf

        left_regs = {site_region.get(s) for s in out_[site_col]} - {None}
        arr_regs = {site_region.get(s) for s in inn[site_col]} - {None}
        same_region = bool(left_regs & arr_regs) if (left_regs and arr_regs) else False

        footprint = float(g["prior_pe"].sum())
        share = offset / footprint if footprint > 0 else 0.0

        if not same_region:
            cls = "cross-region"
        elif balance <= net_balance_max:
            cls = "relocation"
        elif net > 0:
            cls = "growth"
        else:
            cls = "reduction"

        rows.append({
            "UserId": uid,
            "classification": cls,
            "left_sites": ", ".join(f"{r[site_col]} ({r['prior_pe']:.0f}->{r['recent_pe']:.0f})"
                                    for _, r in out_.sort_values("delta_pe").iterrows()),
            "arrived_sites": ", ".join(f"{r[site_col]} ({r['prior_pe']:.0f}->{r['recent_pe']:.0f})"
                                       for _, r in inn.sort_values("delta_pe", ascending=False).iterrows()),
            "left_regions": ", ".join(sorted(str(x) for x in left_regs)),
            "arrived_regions": ", ".join(sorted(str(x) for x in arr_regs)),
            "same_region": same_region,
            "pe_left": round(left, 1),
            "pe_arrived": round(gained, 1),
            "offsetting_pe": round(offset, 1),
            "origin_pct_emptied": round(emptied * 100, 1),
            "net_change_pe": round(net, 1),
            "net_balance_ratio": round(balance, 2) if np.isfinite(balance) else None,
            "pct_of_footprint": round(share * 100, 1),
            "sites_active": int(g[site_col].nunique()),
        })

    if not rows:
        logger.info("relocation detect: no candidates found at these thresholds")
        return 0

    res = pd.DataFrame(rows)
    bal_term = 1 - np.clip(res["net_change_pe"].abs() / res["offsetting_pe"].clip(lower=1), 0, 1)
    res["move_confidence"] = (
        bal_term * 0.40
        + np.clip(res["origin_pct_emptied"] / 100, 0, 1) * 0.30
        + np.clip(res["pct_of_footprint"] / 100, 0, 1) * 0.20
        + np.clip(res["offsetting_pe"] / max(res["offsetting_pe"].max(), 1), 0, 1) * 0.10
    ).round(3)
    res.loc[res["classification"] != "relocation", "move_confidence"] = np.nan

    names = None
    try:
        dn = pd.read_pickle(CACHE_DIR / "dim_user_names.pkl")
        ncol = next((c for c in dn.columns if "name" in c.lower()), None)
        if ncol:
            names = dn.set_index("UserId")[ncol]
    except Exception:
        pass
    if names is not None:
        res.insert(1, "merchant", res["UserId"].map(names))

    _order = {"relocation": 0, "reduction": 1, "growth": 2, "cross-region": 3}
    res["_k"] = res["classification"].map(_order).fillna(9)
    res = (res.sort_values(["_k", "move_confidence", "offsetting_pe"],
                           ascending=[True, False, False])
              .drop(columns="_k").reset_index(drop=True))
    dst = Path(out) if out else OUTPUT_PATH.parent / f"merchant_relocation_candidates_{datetime.today().date().isoformat()}.xlsx"
    with excel_writer(dst, mode="w") as xw:
        res.to_excel(xw, sheet_name="candidates", index=False)
        pd.DataFrame([
            ["Generated", pd.Timestamp.now().isoformat(timespec="seconds")],
            ["On-hand column", vol],
            ["Latest week", str(latest.date())],
            ["Window (weeks each half)", weeks],
            ["Min movement (PE)", min_pe],
            ["Net-balance max (relocation gate)", net_balance_max],
            ["Rows total", len(res)],
            ["...of which relocation", int((res["classification"] == "relocation").sum())],
            ["...growth (NOT a move)", int((res["classification"] == "growth").sum())],
            ["...reduction (NOT a move)", int((res["classification"] == "reduction").sum())],
            ["...cross-region (implausible)", int((res["classification"] == "cross-region").sum())],
            ["What this is", "Merchants whose ACTUAL on-hand PE is leaving one site and "
                             "arriving at another. The engine has no relocation signal for "
                             "established merchants, so it holds the origin flat and carries "
                             "~0 at the destination."],
            ["ONLY act on classification=relocation",
             "growth = destination gained more than origin lost (merchant expanding, nothing "
             "moved). reduction = origin lost more than destination gained (churn/destock). "
             "cross-region = origin and destination share no region, so a physical move is "
             "implausible."],
            ["Deliberate limitation", "Report-only. A merchant can legitimately run two sites or "
                                       "be mid-split, so confirm before re-pointing anything."],
        ], columns=["field", "value"]).to_excel(xw, sheet_name="readme", index=False)

    counts = res["classification"].value_counts().to_dict()
    logger.info("relocation detect: %d row(s) -> %s | %s", len(res), dst.name, counts)
    return 0


def main() -> int:
    # CLI flag handling — `--refresh-queries` forces a fresh DB pull.
    # `--detect-relocations` runs the relocation-candidate report instead of
    # the full build (folded in from detect_merchant_relocation.py, see
    # detect_relocations() above; --reloc-weeks/--reloc-min-pe/
    # --reloc-net-balance-max/--reloc-out mirror its old CLI flags).
    global REFRESH_QUERIES
    if "--detect-relocations" in sys.argv:
        def _opt(flag, cast, default):
            v = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith(flag + "=")), None)
            return cast(v) if v is not None else default
        return detect_relocations(
            weeks=_opt("--reloc-weeks", int, 8),
            min_pe=_opt("--reloc-min-pe", float, 50.0),
            net_balance_max=_opt("--reloc-net-balance-max", float, 0.35),
            out=_opt("--reloc-out", str, None),
        )
    if "--refresh-queries" in sys.argv:
        REFRESH_QUERIES = True
        logger.info("--refresh-queries: invalidating query cache, will hit DB")

    today = datetime.today()
    today_period = pd.Period(today, freq="M")
    future_months = [today_period + i for i in range(1, HORIZON_MONTHS + 1)]
    logger.info("Projecting %s through %s",
                future_months[0].strftime("%b %Y"),
                future_months[-1].strftime("%b %Y"))

    try:
        inbound, outbound = load_history()
        dim_pkg = load_dim_packagetype()
        dim_user_names = load_dim_user_names()
        # Authoritative per-merchant outbound forecast (Analytics DB,
        # 26-week horizon). Used by build_projections to override organic
        # outbound estimates where a real forecast exists; months past the
        # forecast horizon fall back to organic.
        unit_forecast_lookup = load_unit_forecast_merchant()
        # New_lite partial-arrival ramp source (see NEW_LITE_PIPELINE_RAMP) —
        # SF/JIRA commitments WITHOUT merchant_pipeline.sql's live-inventory
        # exclusion, so a commitment doesn't vanish the instant the merchant
        # receives their first pallet. Non-fatal: the ramp just falls back to
        # its older (live-filtered) source if this can't be loaded.
        try:
            recent_commitments = load_pipeline_recent_commitments()
        except Exception as e:
            logger.warning("pipeline_recent_commitments load failed (non-fatal): %s", e)
            recent_commitments = None
        # Pre-warm the merchant×FC×week cache for the Site Occupancy view —
        # not used by the projection itself, just cached for the dashboard.
        try:
            load_merchant_fc_week()
        except Exception as e:
            logger.warning("merchant_fc_week load failed (non-fatal): %s", e)
    except Exception as e:
        logger.error("DB load failed: %s", e)
        return 1

    sheets = load_excel_state()
    universe = sheets["universe"]
    site_plan = _site_plan_lookup()
    prefix_region_map = _build_prefix_region_map(universe)

    # 1. Current state
    cur = aggregate_current_state(sheets["user_breakdown"], dim_pkg)
    cur = attach_merchant_attrs(cur, sheets["merchant_dim"], universe,
                                  dim_user_names=dim_user_names, site_plan=site_plan,
                                  prefix_region_map=prefix_region_map)
    snapshot_date = cur["snapshot_date"].iloc[0] if len(cur) else "n/a"
    logger.info("Current state: %d (Site, UserId) rows; snapshot=%s",
                len(cur), snapshot_date)

    # 1.5 Resolve pipeline destinations ONCE, before any consumer reads the
    #     frame (extract_pipeline_only, aggregate_pipeline_arrivals_by_month,
    #     the new_lite ramp targets). Stale SF FCs on arriving-now rows get
    #     rewritten to the site actually receiving — see the docstring.
    pipeline = resolve_pipeline_sites(sheets["merchant_pipeline"], cur)
    pipeline = apply_pipeline_probability_weight(pipeline)

    # 2. Pipeline-only merchants
    pipeline_only = extract_pipeline_only(pipeline, cur, dim_pkg)
    pipeline_only = attach_merchant_attrs(pipeline_only, sheets["merchant_dim"], universe,
                                            dim_user_names=dim_user_names, site_plan=site_plan,
                                            prefix_region_map=prefix_region_map)
    logger.info("Pipeline-only merchants (not yet stored): %d", len(pipeline_only))

    # 3. Project
    proj = build_projections(
        cur, pipeline_only,
        inbound, outbound,
        pipeline, sheets["inbound_wro"],
        dim_pkg, future_months,
        unit_forecast_lookup=unit_forecast_lookup,
        recent_commitments=recent_commitments,
    )
    logger.info("Projection rows: %d", len(proj))
    if not proj.empty:
        bsum = proj["bucket"].value_counts().reset_index()
        bsum.columns = ["bucket", "merchant_count"]
        logger.info("Bucket distribution:\n%s", bsum.to_string(index=False))
        # Ramp expiries (see NEW_LITE_PIPELINE_RAMP): merchants whose SF/JIRA
        # commitment passed its RAMP_LOOKBACK_DAYS deadline without reaching
        # RAMP_MATERIALIZED_PCT of actual on-hand — flagged for ops review
        # rather than silently dropped or held forever.
        expired = (proj[proj["ramp_expired_unmaterialized"]]
                   [["UserId", "CompanyName", "SiteName", "ramp_pct_at_expiry"]]
                   .drop_duplicates(subset=["UserId"]))
        if len(expired):
            logger.info("Ramp expired unmaterialized (%d merchant(s)):\n%s",
                        len(expired), expired.to_string(index=False))
    else:
        bsum = pd.DataFrame(columns=["bucket", "merchant_count"])

    # 4. Rollups
    type_names = list(dim_pkg["TypeName"])
    site_df   = site_rollup(proj, type_names, future_months)
    region_df = region_rollup(site_df, type_names, future_months)
    logger.info("Rollups: %d sites, %d regions", len(site_df), len(region_df))

    # 4.5 Relocation awareness (2026-08-19). The engine has no re-routing
    # mechanism for an established merchant physically moving between two
    # live sites (see detect_relocations() above) — it holds the origin flat
    # and carries ~0 at the destination. We don't reroute cube here (that's a
    # bigger, riskier change), but we DO tag the export sheet with any
    # already-confirmed relocation candidates so a reader can see a merchant
    # is known to be mid-move instead of mistaking it for two unrelated
    # anomalies. Picks up the newest merchant_relocation_candidates_*.xlsx in
    # data/, if any — silently skips if none exists yet.
    proj["known_relocation"] = False
    proj["relocation_note"] = ""
    try:
        cands = sorted(OUTPUT_PATH.parent.glob("merchant_relocation_candidates_*.xlsx"))
        if cands:
            reloc = pd.read_excel(cands[-1], sheet_name="candidates")
            reloc = reloc[reloc["classification"] == "relocation"]
            if len(reloc):
                note_by_uid = {
                    int(r["UserId"]): f"relocating {r['left_sites']} -> {r['arrived_sites']}"
                    for _, r in reloc.iterrows()
                }
                mask = proj["UserId"].isin(note_by_uid)
                proj.loc[mask, "known_relocation"] = True
                proj.loc[mask, "relocation_note"] = proj.loc[mask, "UserId"].map(note_by_uid)
                logger.info("Relocation awareness: tagged %d row(s) from %s (%d known relocation(s))",
                            int(mask.sum()), cands[-1].name, len(note_by_uid))
    except Exception as e:
        logger.warning("Relocation awareness tagging skipped: %s", e)

    # 5. Write
    write_xlsx(proj, site_df, region_df, bsum, type_names, future_months,
               snapshot_date,
               reach_cap=load_reach_capacity())
    logger.info("Wrote %s", OUTPUT_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
