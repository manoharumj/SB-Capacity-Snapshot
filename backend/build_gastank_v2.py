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
    depletion (out > in): scale every type proportionally with vol[m] / vol[m-1]
    growth    (in > out): excess cube → Pallette (delta_cube / pallette_cuft_per_loc)
    new SKUs  → 1 bin or shelf each, split by merchant's current bin:shelf ratio
                (pipeline_only uses Exp_Bin/Shelf/Pallet_Locs from the pipeline row)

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

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "data" / "gastank_v2.xlsx"

# Query cache — saves SQL results to disk so iterating on model logic doesn't
# require an MFA roundtrip every time. Set REFRESH_QUERIES=True (or pass
# --refresh-queries on the CLI) to force a fresh pull. TTL defaults to 12h:
# stale cache is auto-refreshed.
CACHE_DIR        = Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache"
CACHE_TTL_HOURS  = 12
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
STEADY_STATE_FOR_ALL_ESTABLISHED = True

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

# New_lite partial-arrival pipeline ramp (2026-07). A merchant who has STARTED
# receiving (in current_state, so bucketed new_lite) but whose committed pipeline
# arrival is RECENT — within [today − RAMP_LOOKBACK_DAYS, today + RAMP_WINDOW_
# FUTURE_DAYS] — is genuinely arriving, yet the standard future-month pipeline
# layer drops the commitment when the arrival month is the current/just-past
# period (or EstimatedCube is unpopulated). Result: a merchant committed to e.g.
# 200 PE who has only received 10 sits stuck at 10. When on, we raise that
# merchant's inventory floor (and volume-cap basis) to the committed cube so the
# projection reflects what's inbound. The recency window is the phantom filter —
# stale rows (arrival months old, nothing landed) are excluded, matching the
# ~98%-phantom finding in the pipeline audit. Committed cube = max(EstimatedCube,
# PEs × 60); commitments above RAMP_MAX_PE are treated as implausible and skipped
# (they'd need a manual look — e.g. a 6,001-PE row on a merchant who received 117).
# This reuses INVENTORY_FLOOR_AT_CURRENT's LEVEL clamp, so it never double-counts
# the existing pipeline-inbound layer (that layer is additive; this is max()).
# Stale SF destinations are corrected up front by resolve_pipeline_sites() —
# applied once in main() over the raw pipeline frame, so every consumer
# (pipeline_only extraction, committed-inbound aggregation, ramp targets) sees
# the same corrected FC — and the ramp itself is a plain exact (uid, fc) match.
NEW_LITE_PIPELINE_RAMP    = True
RAMP_LOOKBACK_DAYS        = 60     # arrival up to 60d past still counts as "arriving now"
RAMP_WINDOW_FUTURE_DAYS   = 60     # ...and up to 60d ahead
RAMP_MAX_PE               = 550    # skip implausibly large commitments (matches pipeline SQL cap)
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
MAX_SLOPE_FRACTION_OF_LEVEL = 0.05

# Cube footprint per location (cu ft / loc). Authoritative source: the CASE
# WHEN block in backend/queries/historical.sql, NOT DIM_PackageType.PEConversionFactor.
# PEConversionFactor is in PEs (1 PE = 60 cu ft), and many secondary loc types
# default to PE=1 even when their physical cube is much smaller — using it
# directly inflates pallet projections ~60×. Lookup is by DIM_PackageType.TypeName
# (so "Pallette" misspelling stays). Default for unknown types: 60 cu ft.
CUBE_PER_LOC_BY_TYPE: dict[str, float] = {
    "Bin":          0.91,
    "Pallette":    60.00,
    "Shelf":        6.71,
    "HalfPallet":  30.00,
    "DoublePallet":120.00,
    "Tote":         0.11,
    "Cart":         2.00,
    # Variants — treat similarly to their parent type
    "RingBin":      0.91,
    "ShoeShelf":    6.71,
    "TallPallet":  60.00,
    "BulkPallet":  60.00,
    "DrawerBinS":   0.91,
    "DrawerBinL":   0.91,
    "N/A":          0.00,
}
DEFAULT_CUBE_PER_LOC = 60.0  # fallback for unknown types
PALLETTE_CUBE_PER_LOC = CUBE_PER_LOC_BY_TYPE["Pallette"]


# ─── Loaders ────────────────────────────────────────────────────────────────

def _cache_path(name: str) -> Path:
    return CACHE_DIR / f"{name}.pkl"


def _is_cache_fresh(path: Path) -> bool:
    if not path.exists():
        return False
    age = datetime.now().timestamp() - path.stat().st_mtime
    return age < CACHE_TTL_HOURS * 3600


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
                    name, len(df), age_min, CACHE_TTL_HOURS)
        return df
    logger.info("Running %s ...", sql_filename)
    df = run_query(load_sql(sql_filename))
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
                    name, len(df), age_min, CACHE_TTL_HOURS)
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
        sp = pd.read_excel(plan_path, engine="openpyxl", header=1)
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
    """Read all needed sheets from data/fallback.xlsx in one pass."""
    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Need {EXCEL_FILE}. Run `python -m backend.build_fallback` first."
        )
    logger.info("Loading current state from %s", EXCEL_FILE)
    sheets = {}
    # Small sheets still live in fallback.xlsx
    for name in ["universe", "merchant_dim", "merchant_pipeline", "inbound_wro"]:
        try:
            sheets[name] = pd.read_excel(EXCEL_FILE, sheet_name=name, engine="openpyxl")
        except Exception as e:
            logger.warning("  could not read sheet %s: %s", name, e)
            sheets[name] = pd.DataFrame()
    # user_breakdown moved to a pickle sidecar (data/cache/user_breakdown.pkl);
    # read_big_sheet falls back to the legacy xlsx sheet if the sidecar is absent.
    try:
        from backend.db import read_big_sheet
        sheets["user_breakdown"] = read_big_sheet("user_breakdown")
    except Exception as e:
        logger.warning("  could not read user_breakdown sidecar: %s", e)
        sheets["user_breakdown"] = pd.DataFrame()

    if "FulfillmentCenterTypeDesc" in sheets["universe"].columns:
        sheets["universe"] = sheets["universe"][~sheets["universe"][
            "FulfillmentCenterTypeDesc"].isin({"Hub", "Long Term Storage"})].copy()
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
      - committed cube = max(EstimatedCube, PEs × RAMP_CUFT_PER_PE) in
        (0, RAMP_MAX_PE × RAMP_CUFT_PER_PE] — implausibly large commitments
        need a manual look, don't relocate them onto a real site,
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
                & (commit > 0) & (commit <= RAMP_MAX_PE * RAMP_CUFT_PER_PE)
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


def load_reach_capacity() -> dict[str, float]:
    """Per-site reachable-locations capacity: Total_reachable_locs at the latest
    weekstart in fallback.xlsx's historical sheet, summed over TypeId — the same
    denominator the dashboard's Loc Fill Rate % uses. Sites absent from the
    sheet (new launches) are simply missing from the dict. Uses read_sheet_cached
    so an Excel/OneDrive lock on the workbook falls back to a byte-buffer copy
    instead of failing the read."""
    try:
        h = read_sheet_cached(EXCEL_FILE, "historical",
                              usecols=["weekstart", "SiteName", "Total_reachable_locs"])
        h["weekstart"] = pd.to_datetime(h["weekstart"], errors="coerce")
        h = h.dropna(subset=["weekstart"])
        mask = h.groupby("SiteName")["weekstart"].transform("max") == h["weekstart"]
        cap = h[mask].groupby("SiteName")["Total_reachable_locs"].sum()
        return {k: float(v) for k, v in cap.items() if pd.notna(v) and v > 0}
    except Exception as e:
        logger.warning("reachable-capacity load failed (Reach Fill %% omitted): %s", e)
        return {}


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
    return float(max(level_at_last, 0)), float(slope)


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
        if prior in history_pivot_row.index:
            v = history_pivot_row[prior]
            if pd.notna(v) and v > 0:
                out[fm] = _clip_seasonality_idx(float(v) / float(avg))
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


def aggregate_wro_by_month(
    wro: pd.DataFrame, future_months: list[pd.Period]
) -> pd.DataFrame:
    """Future-scheduled WRO units, per (UserId, FCId, MonthStart)."""
    if wro.empty:
        return pd.DataFrame(columns=["UserId", "FulfillmentCenterId",
                                      "MonthStart", "wro_units"])
    df = wro.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    today = pd.Timestamp(datetime.today().date())
    cutoff = today + pd.Timedelta(days=400)  # ignore 9999-12-31 default
    df = df[(df["Date"] >= today) & (df["Date"] <= cutoff)]
    if df.empty:
        return pd.DataFrame(columns=["UserId", "FulfillmentCenterId",
                                      "MonthStart", "wro_units"])
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    df["FulfillmentCenterId"] = pd.to_numeric(
        df["FulfillmentCenterId"], errors="coerce"
    ).astype("Int64")
    df["Inbound_Units"] = pd.to_numeric(df["Inbound_Units"], errors="coerce").fillna(0.0)
    df["MonthStart"] = df["Date"].dt.to_period("M")
    df = df[df["MonthStart"].isin(future_months)]
    g = df.groupby(["UserId", "FulfillmentCenterId", "MonthStart"], as_index=False)[
        "Inbound_Units"
    ].sum().rename(columns={"Inbound_Units": "wro_units"})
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

    # New_lite partial-arrival ramp target (see NEW_LITE_PIPELINE_RAMP): committed
    # cube per (UserId, FC) for pipeline rows arriving in the recent window. Robust
    # committed = max(EstimatedCube, PEs × RAMP_CUFT_PER_PE); implausibly large
    # commitments (> RAMP_MAX_PE) are dropped. Applied later as a level FLOOR, so
    # it's disjoint-safe with the additive pipeline_lookup above. Stale SF FCs
    # were already corrected by resolve_pipeline_sites() in main() (rows carry a
    # `rerouted` flag), so a plain exact (uid, fc) match lands the target at the
    # site actually receiving.
    ramp_target_lookup: dict[tuple, float] = {}   # (uid, fc) -> committed cube at that fc
    ramp_rerouted_pairs: set[tuple] = set()       # (uid, fc) pairs fed by re-routed rows
    if NEW_LITE_PIPELINE_RAMP and pipeline_full is not None and not pipeline_full.empty:
        pf = pipeline_full.copy()
        pf["UserId"] = pd.to_numeric(pf["UserId"], errors="coerce").astype("Int64")
        pf["FulfillmentCenterId"] = pd.to_numeric(
            pf["FulfillmentCenterId"], errors="coerce").astype("Int64")
        pf["EstimatedCube"] = pd.to_numeric(pf["EstimatedCube"], errors="coerce").fillna(0.0)
        pf["_pes"] = (pd.to_numeric(pf["PEs"], errors="coerce").fillna(0.0)
                      if "PEs" in pf.columns else 0.0)
        pf["expected_arrival"] = pd.to_datetime(pf["expected_arrival"], errors="coerce")
        _lo = pd.Timestamp(datetime.today().date()) - pd.Timedelta(days=RAMP_LOOKBACK_DAYS)
        _hi = pd.Timestamp(datetime.today().date()) + pd.Timedelta(days=RAMP_WINDOW_FUTURE_DAYS)
        pf["_commit_cube"] = np.maximum(pf["EstimatedCube"], pf["_pes"] * RAMP_CUFT_PER_PE)
        pf = pf[pf["expected_arrival"].notna()
                & (pf["expected_arrival"] >= _lo) & (pf["expected_arrival"] <= _hi)
                & (pf["_commit_cube"] > 0)
                & (pf["_commit_cube"] <= RAMP_MAX_PE * RAMP_CUFT_PER_PE)
                & pf["UserId"].notna() & (pf["UserId"] > 0)
                & pf["FulfillmentCenterId"].notna()]
        for (u, f), grp in pf.groupby(["UserId", "FulfillmentCenterId"]):
            ui, fi = int(u), int(f)
            ramp_target_lookup[(ui, fi)] = float(grp["_commit_cube"].sum())
            if "rerouted" in grp.columns and bool(grp["rerouted"].fillna(False).any()):
                ramp_rerouted_pairs.add((ui, fi))
        logger.info("new_lite ramp: %d (uid,fc) targets, %d fed by re-routed pipeline rows",
                    len(ramp_target_lookup), len(ramp_rerouted_pairs))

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

    for _, row in all_merchants.iterrows():
        uid = row.get("UserId")
        fc = row.get("FulfillmentCenterId")
        if pd.isna(uid) or pd.isna(fc):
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
        in_units, out_units, out_source = {}, {}, {}
        for fm in future_months:
            if bucket == "deadwood":
                in_units[fm]   = 0.0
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
            elif bucket == "pipeline_only":
                # Pipeline_only's organic IS already from EstimatedCube; WRO can stack
                in_units[fm] = max(organic_in[fm], wro_v)
            else:
                in_units[fm] = organic_in[fm]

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
                in_units[fm] = organic_out[fm]
            elif apply_floor:
                in_units[fm] = max(in_units[fm], organic_out[fm])

            # Demand-anchored per-month cap. Inbound at any month can't exceed
            # MONTHLY_IN_OUT_RATIO × that month's projected outbound. Replaces
            # the older `cap_outlier_baseline` here because that one's
            # max(StoredUnits, ...) floor was letting hub-residual merchants
            # (e.g. SpaceGoods @ BHX-1: SU=1.45M, out=125K) project 1.4M
            # inbound for months — vol then flat-tops at the volume cap and
            # the chart looks like a hard ceiling rather than a forecast.
            # Pipeline_only is exempt — bounded by EstimatedCube already.
            if bucket in {"established", "new_lite"} and organic_out[fm] > 0:
                in_units[fm] = min(
                    in_units[fm],
                    MONTHLY_IN_OUT_RATIO * organic_out[fm],
                )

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
                    in_cap = max(baseline_12mo, organic_out[fm])
                    if in_units[fm] > in_cap:
                        in_units[fm] = in_cap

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
        inv_floor_vol = (start_vol if (INVENTORY_FLOOR_AT_CURRENT
                                       and bucket != "pipeline_only"
                                       and start_vol > 0) else 0.0)
        if ramp_cube > inv_floor_vol:  # hold new_lite up to its committed pipeline cube
            inv_floor_vol = ramp_cube
        # Floor-binding audit trackers: how often / how hard the floor propped
        # this merchant up above what the organic model projected. Surfaced as
        # export-sheet flag columns so we can see who is being held flat (and by
        # how much) despite the trend — especially high-outbound fast-shippers.
        floor_bound_months = 0
        floor_lift_max = 0.0
        floor_lift_end = 0.0
        vol_series: dict[pd.Period, float] = {}
        for fm in future_months:
            # Inbound first (so today's arrival is shippable next month)
            running_units += in_units[fm]
            # Cap outbound at available units — can't ship what's not there
            requested = out_units[fm]
            shipped = min(requested, max(running_units, 0))
            if requested > shipped + 0.5:  # got materially capped
                out_source[fm] = "capped"
            out_units[fm] = shipped
            running_units -= shipped
            running_vol = max(running_units * cube_per_unit, 0.0)
            # Apply volume-growth cap. If we hit the cap, also clip running_units
            # back so loc projections stay consistent with capped volume.
            if running_vol > vol_cap:
                running_vol = vol_cap
                if cube_per_unit > 0:
                    running_units = running_vol / cube_per_unit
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
            if running_vol < inv_floor_vol:
                lift = inv_floor_vol - running_vol   # cube the floor holds up
                floor_bound_months += 1
                floor_lift_max = max(floor_lift_max, lift)
                floor_lift_end = lift                # prop at the last bound month
                running_vol = inv_floor_vol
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
        running_locs = dict(cur_locs)
        # Snapshot of the merchant's CURRENT cube-by-type mix — used as a
        # template when re-seeding after a drain-to-zero (see fix below).
        # Without this, a B2B merchant on DoublePallet (e.g. AMOS at ABE-5,
        # 688 doubles today) who drains in Jul then refills in Sep would have
        # all the new cube dumped into "Pallette" by the seeding path, giving
        # impossible numbers (e.g. AMOS Dec '26 = 11,808 single pallets at a
        # site that has only 247 single-pallet positions physically).
        snapshot_cube_per_type = {
            t: cur_locs.get(t, 0.0) * CUBE_PER_LOC_BY_TYPE.get(t, DEFAULT_CUBE_PER_LOC)
            for t in type_names
        }
        snapshot_total_cube = sum(snapshot_cube_per_type.values())

        prev_vol = start_vol if start_vol > 0 else None
        loc_series: dict[pd.Period, dict[str, float]] = {}
        for fm in future_months:
            v = vol_series[fm]

            if prev_vol is None or prev_vol <= 0:
                # Seeding: convert starting volume into locations.
                # FIX (2026-06): preserve merchant's snapshot location-type mix
                # rather than defaulting everything to Pallette. Only fall back
                # to all-Pallette when the merchant has no historical mix
                # (truly new / pipeline_only merchant with empty cur_locs).
                if v > 0:
                    if snapshot_total_cube > 0:
                        for t in type_names:
                            cuft_per_loc = CUBE_PER_LOC_BY_TYPE.get(t, DEFAULT_CUBE_PER_LOC)
                            if cuft_per_loc <= 0:
                                continue
                            share = snapshot_cube_per_type[t] / snapshot_total_cube
                            running_locs[t] = (
                                running_locs.get(t, 0.0) + (v * share) / cuft_per_loc
                            )
                    elif pallette_typename and pallette_cuft > 0:
                        # No historical mix — default to Pallette
                        running_locs[pallette_typename] = (
                            running_locs.get(pallette_typename, 0.0) + v / pallette_cuft
                        )
            elif v < prev_vol:
                # Depletion: scale every type proportionally with volume
                scale = v / prev_vol
                running_locs = {t: running_locs[t] * scale for t in type_names}
            elif v > prev_vol:
                # Growth: distribute new cube across types proportionally to
                # the merchant's current loc-cube mix. A shelf-heavy merchant
                # (Vuori at ARR-1: 9,605 shelves vs 4,975 pallets) adds mostly
                # shelves; a pallet-heavy merchant adds mostly pallets. The
                # old behavior (everything → Pallette) ignored merchant type
                # preference and produced unrealistic projections where Bin /
                # Shelf counts stayed flat while Pallette ballooned.
                delta_cube = v - prev_vol
                cube_per_type = {
                    t: running_locs.get(t, 0.0)
                       * CUBE_PER_LOC_BY_TYPE.get(t, DEFAULT_CUBE_PER_LOC)
                    for t in type_names
                }
                total_cur_cube = sum(cube_per_type.values())
                if total_cur_cube > 0:
                    for t in type_names:
                        cuft_per_loc = CUBE_PER_LOC_BY_TYPE.get(t, DEFAULT_CUBE_PER_LOC)
                        if cuft_per_loc <= 0:
                            continue
                        share = cube_per_type[t] / total_cur_cube
                        running_locs[t] = (running_locs.get(t, 0.0)
                                            + (delta_cube * share) / cuft_per_loc)
                elif pallette_typename and pallette_cuft > 0:
                    # Fallback: merchant has no current locs (e.g. seeding a
                    # pipeline_only merchant) — drop new cube into Pallette
                    # since it's the highest-density storage type.
                    running_locs[pallette_typename] = (
                        running_locs.get(pallette_typename, 0.0)
                        + delta_cube / pallette_cuft
                    )
            # else v == prev_vol: no change

            loc_series[fm] = dict(running_locs)
            prev_vol = v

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
            rec[f"Out Units {label}"]  = round(out_units[fm], 0)
            rec[f"Out Source {label}"] = out_source.get(fm, "organic")
            rec[f"Vol Cuft {label}"]   = round(vol_series[fm], 1)
            for t in type_names:
                rec[f"{t} {label}"] = round(loc_series[fm].get(t, 0.0), 1)
            rec[f"Reach Locs {label}"] = round(
                sum(loc_series[fm].values()) * reach_ratio, 1)
        rows_out.append(rec)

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
    reach_cap: dict[str, float] | None = None,
) -> None:
    reach_cap = reach_cap or {}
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
    if reach_cap and "Reach Locs" in site_mom.columns:
        _capser = site_mom["SiteName"].map(reach_cap)
        site_mom["Reach Fill %"] = (100.0 * site_mom["Reach Locs"] / _capser).round(1)

    # Preserve any user-added sheets (e.g. a hand-built pivot on "Sheet1") by
    # opening in append mode when the workbook already exists. `if_sheet_exists
    # ="replace"` swaps just our generated sheets, leaving foreign sheets
    # untouched. Pivot tables survive openpyxl's round-trip in 3.0+, but you
    # may need "Refresh All" in Excel after the rebuild.
    # Tiny reference sheet so downstream consumers (normalize/overlay scripts,
    # Network Planner) can RECOMPUTE Reach Fill % after rescaling merchant_mom
    # instead of trusting the build-time site_mom column.
    reach_cap_df = pd.DataFrame(sorted(reach_cap.items()),
                                columns=["SiteName", "Total_reachable_locs"])

    GENERATED_SHEETS = [
        "readme", "bucket_counts", "acu_per_site",
        "region_summary", "site_summary",
        "site_mom", "merchant_mom", "export", "reach_capacity",
    ]
    writer_kwargs: dict[str, Any] = (
        {"mode": "a", "if_sheet_exists": "replace"}
        if OUTPUT_PATH.exists() else {"mode": "w"}
    )
    with pd.ExcelWriter(OUTPUT_PATH, engine="openpyxl", **writer_kwargs) as xw:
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

def main() -> int:
    # CLI flag handling — `--refresh-queries` forces a fresh DB pull.
    global REFRESH_QUERIES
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
    )
    logger.info("Projection rows: %d", len(proj))
    if not proj.empty:
        bsum = proj["bucket"].value_counts().reset_index()
        bsum.columns = ["bucket", "merchant_count"]
        logger.info("Bucket distribution:\n%s", bsum.to_string(index=False))
    else:
        bsum = pd.DataFrame(columns=["bucket", "merchant_count"])

    # 4. Rollups
    type_names = list(dim_pkg["TypeName"])
    site_df   = site_rollup(proj, type_names, future_months)
    region_df = region_rollup(site_df, type_names, future_months)
    logger.info("Rollups: %d sites, %d regions", len(site_df), len(region_df))

    # 5. Write
    write_xlsx(proj, site_df, region_df, bsum, type_names, future_months,
               snapshot_date, reach_cap=load_reach_capacity())
    logger.info("Wrote %s", OUTPUT_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
