"""MOMENTUM OVERLAY (report-only) — growth mirror of the inventory floor.

The engine floor stops decliners melting below today's cube, but established
merchants who are actually BUILDING often ride that same floor flat: the
organic math wants to shrink them (derived inbound < forecast outbound), the
floor rescues them to flat, and their +50-130%/26wk real growth never enters
the plan (top-100 deep-dive: 26 merchants / 52K PE "model too bearish").

This overlay re-projects those merchants from their OWN observed build rate:

  eligibility  : bucket == established, no manual_flat, >= 26 wks history,
                 both 13wk and 26wk OLS on-hand-cube trends positive,
                 current cube >= MIN_CUFT
  momentum path: vol[m] = model_now_vol + sum_k( slope_wk x 4.33 x DAMP^k )
                 (26wk OLS slope, geometrically damped - growth fades)
  guardrails   : MoM growth <= +12% (same MAX_MOM_GROWTH as the normalizer),
                 total <= 2.5x Now (same RATIO_THRESH), and the overlay only
                 LIFTS: final[m] = max(model[m], momentum[m]). Never lowers,
                 so decliner-floor and bullish-side behavior are unchanged.
  PE conversion: merchant's own current cuft/PE ratio; per-type detail is out
                 of scope (engine convention would put growth into Pallette).

In : data/gastank_v3_<date>_fully_normalized.xlsx  (model, capped+floored)
     data/.gastank_v2_cache/merchant_fc_week.pkl   (actual weekly on-hand)
Out: data/momentum_overlay_<date>.xlsx  (merchant grain, site rollup, summary)

Engine untouched. Run after each full refresh to regenerate.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import warnings; warnings.filterwarnings("ignore")
from pathlib import Path

import numpy as np
import pandas as pd

from backend.manual_overrides import MANUAL_FLAT_UIDS

DATA = Path(__file__).resolve().parent.parent / "data"

# Auto-target the newest dated fully_normalized build (override: --date YYYY-MM-DD)
import re as _re
_arg = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--date=")), None)
if _arg:
    BUILD_DATE = _arg
else:
    _builds = sorted(m.group(1) for p in DATA.glob("gastank_v3_*_fully_normalized.xlsx")
                     if (m := _re.search(r"gastank_v3_(\d{4}-\d{2}-\d{2})_fully_normalized", p.name)))
    if not _builds:
        raise SystemExit("no gastank_v3_<date>_fully_normalized.xlsx found in data/")
    BUILD_DATE = _builds[-1]
FN = DATA / f"gastank_v3_{BUILD_DATE}_fully_normalized.xlsx"
MFW = DATA / ".gastank_v2_cache" / "merchant_fc_week.pkl"
OUT = DATA / f"momentum_overlay_{BUILD_DATE}.xlsx"
print(f"targeting build: {BUILD_DATE}")

from backend.gastank_window import month_labels, describe
# Derived from GASTANK_TODAY, not hardcoded — see backend/gastank_window.py.
# NOTE: the `*_feb_pe` column names below are historical; they always mean
# HORIZON-END (MONTHS[-1]), which is Mar 2027 under the 2026-07-15 pin.
MONTHS = month_labels()
FWD = MONTHS[1:]
print(describe(), flush=True)
WKS_PER_MONTH = 4.33
DAMP = 0.85           # monthly momentum decay
MAX_MOM_GROWTH = 0.12  # same ceiling as normalize_over_projected
RATIO_CAP = 2.5        # same ratio guard as normalize_over_projected
MIN_WKS = 26
MIN_CUFT = 600.0       # ~10 PE — skip noise/tiny ramps


def trend_slope(series: pd.Series, weeks: int):
    s = series.tail(weeks)
    if len(s) < max(8, weeks // 2):
        return np.nan
    x = np.arange(len(s))
    return np.polyfit(x, s.values, 1)[0]


# ── model side ───────────────────────────────────────────────────────────────
mm = pd.read_excel(FN, sheet_name="merchant_mom")
mm["UserId"] = pd.to_numeric(mm["UserId"], errors="coerce")
mm = mm[mm["UserId"].notna()]
mm["PE"] = pd.to_numeric(mm["PE"], errors="coerce").fillna(0.0)
mm["Vol Cuft"] = pd.to_numeric(mm["Vol Cuft"], errors="coerce").fillna(0.0)
key = ["UserId", "SiteName"]
g = mm.groupby(key + ["Month"]).agg(pe=("PE", "sum"), vol=("Vol Cuft", "sum")).reset_index()
pe_p = g.pivot_table(index=key, columns="Month", values="pe", fill_value=0.0).reindex(columns=MONTHS, fill_value=0.0)
vol_p = g.pivot_table(index=key, columns="Month", values="vol", fill_value=0.0).reindex(columns=MONTHS, fill_value=0.0)
meta = mm.groupby(key).agg(CompanyName=("CompanyName", "first"), bucket=("bucket", "first"),
                           manual_flat=("manual_flat", "max") if "manual_flat" in mm.columns else ("bucket", "size"))

# ── PHYSICAL cu-ft per PE, from the merchant's location-type MIX ────────────
# (2026-10-19, user directive, Luggical LLC @ ONT-7.)
#
# Both lift loops below converted volume to PE with `now_vol / now_pe` — the
# merchant's OBSERVED density. That is invalid whenever their locations are
# part-empty, because it treats "how full their pallets happen to be today" as
# the rate at which future cube consumes locations. Luggical occupies 8 pallet
# positions holding 22.68 cu ft between them (~95% empty), giving 2.835 cu ft
# per PE; dividing a 4,800 cu ft projection by that produced 1,693 PE against
# the model's 87.6 — a 19.3x inflation of a merchant whose entire booked
# inbound is 2,281 cu ft (38 PE).
#
# The physical figure is what a location can HOLD, not what is in it: sum the
# merchant's occupied locations at each type's nominal cu-ft capacity, divide
# by the same locations' PE. For Luggical's 8 Pallette positions that is
# 8x60 / 8x1.0 = 60.0 cu ft/PE, so 4,800 -> 80 PE and the model's 87.6 stands.
#
# Falls back to CUFT_PER_PE (60) when the mix is unknown, and NEVER returns
# less than MIN_PHYS_CUFT_PER_PE — a conversion rate below that is the
# part-empty artefact this exists to stop.
from backend.pe_factors import PE_FACTOR as _PEF, CUFT_PER_PE as _CUFT_PE
from backend.build_gastank_v2 import cube_per_loc_for as _cube_per_loc
from backend.xl_writer import excel_writer  # xlsxwriter fast path (2026-11-16)

MIN_PHYS_CUFT_PER_PE = 10.0

_now_rows = mm[mm["Month"] == "Now"]
_phys = {}
for _k, _r in _now_rows.groupby(key):
    _site = _k[1]
    _cap = _pe = 0.0
    for _t in _PEF:
        if _t not in _r.columns:
            continue
        _n = float(pd.to_numeric(_r[_t], errors="coerce").fillna(0.0).sum())
        if _n <= 0:
            continue
        _cap += _n * _cube_per_loc(_site, _t)
        _pe  += _n * _PEF[_t]
    _phys[_k] = max(_cap / _pe, MIN_PHYS_CUFT_PER_PE) if _pe > 0 else _CUFT_PE


def phys_cuft_per_pe(k) -> float:
    """Nominal cu ft per PE for this merchant-site's location mix."""
    return float(_phys.get(k, _CUFT_PE))
# Plan-pinned merchants (Out Source = "MerchForecast") are excluded from both
# lift bases — the merchant's own plan supersedes model-derived momentum.
meta["merch_forecast"] = (mm.groupby(key)["merch_forecast"].max()
                          if "merch_forecast" in mm.columns else False)

# ── actual side ──────────────────────────────────────────────────────────────
w = pd.read_pickle(MFW)
w = w[w["IsPackagingMat"] == "No"].copy()
w["WeekStart"] = pd.to_datetime(w["WeekStart"])
wk = (w.groupby(["UserId", "SiteName", "WeekStart"])
        .agg(OnHand_Cube=("OnHand_Cube", "sum"),
             Outbound_Cube_Total=("Outbound_Cube_Total", "sum"))
        .reset_index().sort_values("WeekStart"))

rows = []
for (uid, site), grp in wk.groupby(["UserId", "SiteName"]):
    k = (float(uid), site)
    if k not in pe_p.index:
        continue
    m = meta.loc[k]
    # NOTE: np.bool_(True) is not `is True`; compare by value (manual-flat leak)
    if (m["bucket"] != "established" or bool(m.get("manual_flat", False))
            or bool(m.get("merch_forecast", False)) or int(uid) in MANUAL_FLAT_UIDS):
        continue
    cube = grp.set_index("WeekStart")["OnHand_Cube"]
    if len(cube) < MIN_WKS or cube.iloc[-1] < MIN_CUFT:
        continue
    s26, s13 = trend_slope(cube, 26), trend_slope(cube, 13)
    if not (pd.notna(s26) and pd.notna(s13) and s26 > 0 and s13 > 0):
        continue

    now_vol, now_pe = vol_p.loc[k, "Now"], pe_p.loc[k, "Now"]
    if now_vol <= 0 or now_pe <= 0:
        continue
    # PHYSICAL conversion, not observed density — see phys_cuft_per_pe().
    cuft_per_pe = phys_cuft_per_pe(k)

    mom_vol, prev = [], now_vol
    added = 0.0
    for j, mo in enumerate(FWD, start=1):
        added += s26 * WKS_PER_MONTH * (DAMP ** j)
        v = min(now_vol + added, prev * (1 + MAX_MOM_GROWTH), now_vol * RATIO_CAP)
        mom_vol.append(v)
        prev = v

    model_pe = [pe_p.loc[k, mo] for mo in FWD]
    model_vol = [vol_p.loc[k, mo] for mo in FWD]
    final_vol = [max(a, b) for a, b in zip(model_vol, mom_vol)]
    # Convert only the volume ADDED above the model. final_vol == model_vol
    # whenever momentum does not exceed the model, and re-converting the
    # model's own volume through any density double-counts it.
    final_pe = [mp if fv <= mv + 1e-6 else mp + (fv - mv) / cuft_per_pe
                for mp, mv, fv in zip(model_pe, model_vol, final_vol)]
    lift_feb = final_pe[-1] - model_pe[-1]
    if lift_feb < 1.0:
        continue
    rows.append({
        "UserId": int(uid), "SiteName": site, "CompanyName": m["CompanyName"],
        "now_pe": round(now_pe, 1),
        "slope_cuft_wk": round(s26, 0),
        "trend_26wk_pct": round(s26 * 26 / cube.iloc[-1] * 100, 0),
        **{f"model_{mo}": round(p, 1) for mo, p in zip(FWD, model_pe)},
        **{f"mom_{mo}": round(fp, 1) for mo, fp in zip(FWD, final_pe)},
        "model_feb_pe": round(model_pe[-1], 1),
        "momentum_feb_pe": round(final_pe[-1], 1),
        "lift_feb_pe": round(lift_feb, 1),
        "months_lifted": int(sum(1 for a, b in zip(final_pe, model_pe) if a > b + 0.5)),
    })

# ── new_lite WRO-wave lift ───────────────────────────────────────────────────
# new_lite merchants are outside the trend rule (thin history), but BOOKED WROs
# are observed commitments, not inference — e.g. Love in Faith @ FTW-1 with
# 102K cuft of active WROs while the (broken, ~10x-actual) unit forecast drains
# the engine path to the floor. Path: Now cube + WRO cube by arrival month −
# ACTUAL trailing-13wk outbound run-rate (never the forecast), 2.5x ratio guard,
# lift-only like everything else in this overlay. No MoM cap: physical booked
# inbound may legitimately exceed 12%/mo (same treatment as pipeline lumps).
# Same book the gastank projected on — Power BI Est Pallets where available, so the
# lift is sized from booked pallet positions rather than dims-derived cube. Past-due
# rows land in the first forward month below either way (see wro_book overdue policy).
from backend.wro_book import load_wro_book as _load_wro_book, log_wro_book as _log_wro_book
_wro, _wro_meta = _load_wro_book()
_log_wro_book(_wro_meta, prefix="momentum WRO book")
_wro["UserId"] = pd.to_numeric(_wro["UserId"], errors="coerce")
_wro["mo"] = pd.to_datetime(_wro["Date"], errors="coerce").dt.to_period("M")
_mo_of = {m: pd.Period(pd.to_datetime("01 " + m), freq="M") for m in FWD}
_first_mo = min(_mo_of.values())
_wro.loc[_wro["mo"] < _first_mo, "mo"] = _first_mo  # past-due open WROs land first month
wro_cube = _wro.groupby(["UserId", "SiteName", "mo"])["Inbound_Cube"].sum()

MIN_WRO_CUFT = 600.0   # ~10 PE of booked inbound to bother
trend_keys = {(r["UserId"], r["SiteName"]) for r in rows}
for (uid, site), grp in wk.groupby(["UserId", "SiteName"]):
    k = (float(uid), site)
    if k not in pe_p.index or (int(uid), site) in trend_keys:
        continue
    m = meta.loc[k]
    if (m["bucket"] != "new_lite" or bool(m.get("manual_flat", False))
            or bool(m.get("merch_forecast", False)) or int(uid) in MANUAL_FLAT_UIDS):
        continue
    fut_wro = sum(wro_cube.get((uid, site, _mo_of[mo]), 0.0) for mo in FWD)
    if fut_wro < MIN_WRO_CUFT:
        continue
    cube = grp.set_index("WeekStart")["OnHand_Cube"]
    if len(cube) < 8:
        continue
    now_vol, now_pe = vol_p.loc[k, "Now"], pe_p.loc[k, "Now"]
    if now_vol <= 0 or now_pe <= 0:
        continue
    out_rate = grp.sort_values("WeekStart").tail(13)["Outbound_Cube_Total"].sum() / 3.0
    # WRO cube is MEASURED (inbound_wro is cube-native), so convert it at
    # physical location capacity rather than back-deriving through how full
    # this merchant's locations happen to be today.
    cuft_per_pe = phys_cuft_per_pe(k)

    mom_vol, run = [], now_vol
    for mo in FWD:
        run = min(max(run + wro_cube.get((uid, site, _mo_of[mo]), 0.0) - out_rate, 0.0),
                  now_vol * RATIO_CAP)
        mom_vol.append(run)
    model_pe = [pe_p.loc[k, mo] for mo in FWD]
    model_vol = [vol_p.loc[k, mo] for mo in FWD]
    final_vol = [max(a, b) for a, b in zip(model_vol, mom_vol)]
    # Convert only the volume ADDED above the model. final_vol == model_vol
    # whenever momentum does not exceed the model, and re-converting the
    # model's own volume through any density double-counts it.
    final_pe = [mp if fv <= mv + 1e-6 else mp + (fv - mv) / cuft_per_pe
                for mp, mv, fv in zip(model_pe, model_vol, final_vol)]
    lift_feb = final_pe[-1] - model_pe[-1]
    lift_peak = max(f - m_ for f, m_ in zip(final_pe, model_pe))
    if lift_peak < 1.0:
        continue
    rows.append({
        "UserId": int(uid), "SiteName": site, "CompanyName": m["CompanyName"],
        "now_pe": round(now_pe, 1),
        "slope_cuft_wk": 0.0,
        "trend_26wk_pct": np.nan,
        **{f"model_{mo}": round(p, 1) for mo, p in zip(FWD, model_pe)},
        **{f"mom_{mo}": round(fp, 1) for mo, fp in zip(FWD, final_pe)},
        "model_feb_pe": round(model_pe[-1], 1),
        "momentum_feb_pe": round(final_pe[-1], 1),
        "lift_feb_pe": round(lift_feb, 1),
        "months_lifted": int(sum(1 for a, b in zip(final_pe, model_pe) if a > b + 0.5)),
        "basis": "wro_wave",
    })

res = pd.DataFrame(rows).sort_values("lift_feb_pe", ascending=False)
if "basis" in res.columns:
    res["basis"] = res["basis"].fillna("trend")
else:
    res["basis"] = "trend"

# sanity asserts: lift-only, no manual flats
assert (res["momentum_feb_pe"] >= res["model_feb_pe"] - 0.01).all()
assert not set(res["UserId"]) & MANUAL_FLAT_UIDS.keys(), "manual-flat merchant leaked into momentum"

site_roll = res.groupby("SiteName").agg(
    merchants=("UserId", "nunique"),
    model_feb_pe=("model_feb_pe", "sum"),
    momentum_feb_pe=("momentum_feb_pe", "sum"),
    lift_feb_pe=("lift_feb_pe", "sum")).round(0).sort_values("lift_feb_pe", ascending=False)

net_model_feb = pe_p[MONTHS[-1]].sum()   # horizon-end, whatever the pin says
summary = pd.DataFrame([
    ("build", FN.name),
    ("eligible+lifted merchant-sites", len(res)),
    ("network model Feb PE", round(net_model_feb)),
    ("network momentum Feb PE", round(net_model_feb + res["lift_feb_pe"].sum())),
    ("total lift Feb PE", round(res["lift_feb_pe"].sum())),
    ("damp / MoM cap / ratio cap", f"{DAMP} / {MAX_MOM_GROWTH:.0%} / {RATIO_CAP}x"),
], columns=["metric", "value"])

with excel_writer(OUT) as xw:
    summary.to_excel(xw, sheet_name="summary", index=False)
    res.to_excel(xw, sheet_name="merchant_grain", index=False)
    site_roll.to_excel(xw, sheet_name="site_rollup")
print(f"wrote {OUT.name}")

# ═════════════════════════════════════════════════════════════════════════════
# Phase 2 — momentum TWIN of the fully_normalized workbook (same schema), so
# it can be loaded side-by-side with gastank_v3_<date>_fully_normalized.xlsx.
# merchant_mom + site_mom fully adjusted; site/region summary stock columns
# recomputed; export sheet passed through unchanged (flows stay model-valued).
# ═════════════════════════════════════════════════════════════════════════════
TWIN = DATA / f"gastank_v3_{BUILD_DATE}_momentum_normalized.xlsx"
xl = pd.ExcelFile(FN)
sheets = {sn: pd.read_excel(xl, sheet_name=sn) for sn in xl.sheet_names}
xl.close()

mm2 = sheets["merchant_mom"].copy()
mm2["UserId"] = pd.to_numeric(mm2["UserId"], errors="coerce")

# long (uid, site, month) -> (model_pe, momentum_pe) from res
long_rows = []
for _, r in res.iterrows():
    for mo in FWD:
        long_rows.append((r["UserId"], r["SiteName"], mo, r[f"model_{mo}"], r[f"mom_{mo}"]))
lift_long = pd.DataFrame(long_rows, columns=["UserId", "SiteName", "Month", "_model_pe", "_mom_pe"])
lift_long = lift_long[lift_long["_mom_pe"] > lift_long["_model_pe"] + 0.05]

mm2 = mm2.merge(lift_long, on=["UserId", "SiteName", "Month"], how="left")
f = (mm2["_mom_pe"] / mm2["_model_pe"].replace(0, np.nan)).fillna(1.0).clip(lower=1.0)

ALL_TYPES = ["N/A", "Bin", "Pallette", "Shelf", "HalfPallet", "DoublePallet",
             "RingBin", "ShoeShelf", "TallPallet", "BulkPallet", "DrawerBinS", "DrawerBinL"]
STOCK = [c for c in ["Vol Cuft", "PE", "Reach Locs"] + ALL_TYPES if c in mm2.columns]
for c in STOCK:
    mm2[c] = pd.to_numeric(mm2[c], errors="coerce").fillna(0.0) * f
snap = mm2["_mom_pe"].notna()
mm2.loc[snap, "PE"] = mm2.loc[snap, "_mom_pe"]  # snap exactly to the overlay path
mm2["momentum_lifted"] = snap
mm2["momentum_lift_pe"] = (mm2["_mom_pe"] - mm2["_model_pe"]).fillna(0.0).round(1)
mm2 = mm2.drop(columns=["_model_pe", "_mom_pe"])

# recompute Δ columns group-wise on the month order
order = {m: i for i, m in enumerate(MONTHS)}
mm2["_o"] = mm2["Month"].map(order)
mm2 = mm2.sort_values(["UserId", "SiteName", "_o"])
grp = mm2.groupby(["UserId", "SiteName"], dropna=False, sort=False)
for c in STOCK:
    dc = f"Δ {c}"
    if dc in mm2.columns:
        mm2[dc] = grp[c].diff().fillna(0).round(1)
mm2 = mm2.drop(columns="_o")

# ── Reachable-PE + SKU month-wise view (for the Replit glide-path toggle) ────
# Reach share differs sharply by type (bins/shelves ~100% reachable-occupied,
# pallets often <50% — depth/stack positions), so reachable PE is computed per
# type from the latest ACTUAL reach shares (user_breakdown), applied to each
# month's projected type locs. Capacity PE assumes today's reachable type mix.
from backend.build_normalized_canonical import PE_FACTOR  # PE-per-loc reciprocals

model_mm = sheets["merchant_mom"]  # still the untouched model frame here

_ub = pd.read_pickle(DATA / "cache" / "user_breakdown.pkl")
_pkg = pd.read_pickle(DATA / ".gastank_v2_cache" / "dim_packagetype.pkl").set_index("TypeId")["TypeName"]
_ub = _ub[_ub["weekstart"] == _ub["weekstart"].max()].copy()
_ub["TypeName"] = _ub["TypeId"].map(_pkg)
_sh = (_ub.groupby(["SiteName", "TypeName"])
          .agg(locs=("loc_count", "sum"), reach=("reach_occ_loc_count", "sum")))
_sh["share"] = (_sh["reach"] / _sh["locs"].replace(0, np.nan)).clip(0, 1).fillna(1.0)
share = _sh["share"].unstack(fill_value=1.0)           # SiteName x TypeName
# per-site PE per reachable-occupied loc (today's reachable type mix)
_sh = _sh.reset_index()
# Site-aware PE (2026-10-12): these ratios feed BOTH Fullness sheets, so they
# must use the same per-site factors as the Occ tab or the workbook contradicts
# itself — ABE-5's BulkPallet is 2 PE/loc, not the network 4. Capacity and
# occupancy both scale down there, so the fullness % is barely affected while
# the absolute PE figures halve.
from backend.pe_factors import pe_factor_for
_sh["_pef"] = [pe_factor_for(s, t) for s, t in zip(_sh["SiteName"], _sh["TypeName"])]
_sh["reach_pe"] = _sh["reach"] * _sh["_pef"].fillna(0.0)
_ratio = (_sh.groupby("SiteName")["reach_pe"].sum()
          / _sh.groupby("SiteName")["reach"].sum().replace(0, np.nan))
# Same ratio, over ALL occupied locations (not just reachable) — feeds
# Total_PE_Capacity below (2026-09-01, live capacity cross-validation).
_sh["total_pe"] = _sh["locs"] * _sh["_pef"].fillna(0.0)
_ratio_total = (_sh.groupby("SiteName")["total_pe"].sum()
                / _sh.groupby("SiteName")["locs"].sum().replace(0, np.nan))

REACH_TYPES = [t for t in PE_FACTOR if t != "N/A" and t in mm2.columns]

def _reach_pe_frame(frame):
    """Per-row reachable PE and reachable-occupied loc count.

    PE per location is resolved PER SITE (pe_factor_for) so a site whose
    location type means something different physically — ABE-5's BulkPallet
    being double-pallet rather than true bulk — is converted on its own terms.
    """
    sh = share.reindex(frame["SiteName"]).fillna(1.0).reset_index(drop=True)
    sites = frame["SiteName"].astype(str)
    pe = pd.Series(0.0, index=frame.index)
    locs = pd.Series(0.0, index=frame.index)
    for t in REACH_TYPES:
        s = sh[t].values if t in sh.columns else 1.0
        v = pd.to_numeric(frame[t], errors="coerce").fillna(0.0).values * s
        locs += v
        fac = sites.map(lambda x, _t=t: pe_factor_for(x, _t)).values
        pe += v * fac
    return pe, locs

mm2["Reach PE"], _ = _reach_pe_frame(mm2)
mm2["Reach PE"] = mm2["Reach PE"].round(1)

def _site_series(frame, val_col_name):
    pe, locs = _reach_pe_frame(frame)
    tmp = frame[["SiteName", "Month"]].copy()
    tmp[val_col_name] = pe
    tmp["_reach_locs"] = locs
    return tmp.groupby(["SiteName", "Month"]).sum(numeric_only=True)

occ_model = _site_series(model_mm, "Reach_PE_Occupied_Model")
occ_mom = _site_series(mm2, "Reach_PE_Occupied_Momentum")

# live SKUs: count a merchant's SKUs only in months where they have presence
_live = mm2[(pd.to_numeric(mm2["PE"], errors="coerce").fillna(0) > 0)
            | (pd.to_numeric(mm2["Vol Cuft"], errors="coerce").fillna(0) > 0)]
skus = (_live.groupby(["SiteName", "Month"])["SKUs"]
             .apply(lambda s: pd.to_numeric(s, errors="coerce").fillna(0).sum()))

# Pipeline SKU pick-face claim (2026-07-28): incoming pipeline merchants land
# roughly one SKU per reachable pick face — demand the cube-derived reach math
# can't see (a 5,000-SKU / 24-PE merchant books just 24 pallet locs). Claim =
# SKUs of pipeline_only rows with presence that month, netted against the
# site's reachable OPEN locs. Per-type (bin+shelf) availability isn't in local
# data — user_breakdown is occupied-only and historical.sql aggregates
# ReachableLocations across types — so the net is against TOTAL reachable open
# (an upper bound for "bins+shelves open"); a location-master by-type query
# can tighten this once DB access allows.
_pl = _live[_live["bucket"] == "pipeline_only"].copy()
_pl["SKUs"] = pd.to_numeric(_pl["SKUs"], errors="coerce").fillna(0)
_pl["_vol"] = pd.to_numeric(_pl["Vol Cuft"], errors="coerce").fillna(0)
# Pick-face pool routing (user, 2026-07-28): small reachable locations are
# Bin / Shelf / RingBin / ShoeShelf / DrawerBin; reachable PALLET locations
# serve high-velocity / bulky profiles. Route each pipeline merchant by
# density — peak projected cube per SKU >= 20 (slotting's pallet-dominant
# band) claims reachable pallet faces, below claims small-loc faces.
_peak = _pl.groupby(["UserId", "SiteName"])["_vol"].transform("max")
_pl["_pallet_face"] = (_peak / _pl["SKUs"].replace(0, np.nan)) >= 20.0
pl_skus = _pl.groupby(["SiteName", "Month"])["SKUs"].sum()
pl_small = _pl[~_pl["_pallet_face"]].groupby(["SiteName", "Month"])["SKUs"].sum()
pl_pallet = _pl[_pl["_pallet_face"]].groupby(["SiteName", "Month"])["SKUs"].sum()

rc = sheets["reach_capacity"].set_index("SiteName")["Total_reachable_locs"]
tc = sheets["reach_capacity"].set_index("SiteName")["CreatedLocations"]
srm = occ_mom.join(occ_model["Reach_PE_Occupied_Model"]).reset_index()

# ── EMPTY SITES KEEP THEIR CAPACITY (2026-12-14) ───────────────────────────
# `srm` is indexed by the (SiteName, Month) pairs that MERCHANT rows produce.
# A live site with zero merchants produces no rows, so it falls out of the
# join entirely and takes its capacity with it — the site simply ceases to
# exist downstream. That is backwards: a newly-launched empty building is
# pure headroom, which is the single most useful thing on a capacity plan,
# and it is invisible precisely when it is most worth steering inventory to.
# Caught on MKE-3 Kenosha 2 (WI): 22,800 reachable locations / 3,133 PE of
# reachable capacity present in BOTH the location master and `historical`,
# absent from every sheet of the 12.01 and 12.14 exports.
#
# Re-add any capacity-master site that produced no merchant rows, with an
# explicit zero occupancy across the whole month axis. The capacity columns
# below then populate from the master as they do for every other site, and
# Reach_Fill_Pct comes out a true 0.0 rather than a missing row. This cannot
# change an existing site's numbers: it only adds (SiteName, Month) pairs
# that were absent, and only for sites the master knows about.
try:
    from backend.fc_locations import capacity_by_site as _cbs_all
    _master_sites = set(_cbs_all()["SiteName"].astype(str))
except Exception as _e:
    _master_sites = set()
    print(f"empty-site backfill: location master unavailable ({_e})", flush=True)
_missing = sorted(_master_sites - set(srm["SiteName"].astype(str)))
if _missing:
    _pad = pd.DataFrame([{"SiteName": s_, "Month": m_,
                          "Reach_PE_Occupied_Momentum": 0.0,
                          "Reach_PE_Occupied_Model": 0.0,
                          "_reach_locs": 0.0}
                         for s_ in _missing for m_ in MONTHS])
    srm = pd.concat([srm, _pad], ignore_index=True)
    print(f"empty-site backfill: re-added {len(_missing)} site(s) with capacity "
          f"but no merchant rows -> {', '.join(_missing)}", flush=True)
srm["SKUs_Live"] = srm.set_index(["SiteName", "Month"]).index.map(skus).fillna(0).astype(int)
srm["Pipeline_SKUs_Live"] = (srm.set_index(["SiteName", "Month"]).index.map(pl_skus)
                                .fillna(0).astype(int))
_srm_key = srm.set_index(["SiteName", "Month"]).index
srm["Pipeline_SKUs_SmallLoc"] = _srm_key.map(pl_small).fillna(0).astype(int)
srm["Pipeline_SKUs_PalletFace"] = _srm_key.map(pl_pallet).fillna(0).astype(int)
# ── CAPACITY FROM THE LOCATION MASTER (2026-11-03) ──────────────────────────
# Capacity used to be `locations x (occupied PE / occupied locations today)` —
# today's OCCUPIED type mix extrapolated across the whole building. Measured
# against per-type truth over 71 sites: 50,739 PE of absolute error on Total
# and 22,831 PE on Reach, net only +1.0% / +7.3% because the per-site errors
# cancel in aggregate and not per site (MDW-12 -5,410, YYZ-1 +3,103,
# MDW-10 +2,873, DFW-15 -2,785). The error is uncorrelated with how full a site
# looks (corr -0.03), so no dashboard screen can catch it.
# `fc_locations.sql` counts every built location by type and reachability
# straight from DIM_Shelf, so the extrapolation is simply unnecessary — and it
# is dims-free and has no snapshot lag. Sites absent from the master (should be
# none) fall back to the old ratio so this can never blank a site.
try:
    from backend.fc_locations import capacity_by_site
    _capm = capacity_by_site().set_index("SiteName")
    print(f"capacity: location master, {len(_capm)} sites "
          f"({_capm['Total_PE_Capacity'].sum():,.0f} PE total / "
          f"{_capm['Reach_PE_Capacity'].sum():,.0f} PE reachable)", flush=True)
except Exception as _e:
    _capm = None
    print(f"capacity: location master unavailable ({_e}) — falling back to the "
          f"occupied-mix extrapolation", flush=True)

_cap_fallback_logged: set = set()


def _cap(col, fallback):
    """Master value where we have one, old extrapolation where we do not.

    LOUD about the fallback (2026-12-14). The extrapolation fills in a
    plausible-looking capacity for any site missing from the master, and it
    did so silently -- DFW-16 got 883 PE reach / 1,562 PE total that way while
    the master cache was six weeks stale. A site on this path has a MODELLED
    capacity, not a counted one, so name it in the build log every time.
    """
    if _capm is None or col not in _capm.columns:
        if col not in _cap_fallback_logged:
            _cap_fallback_logged.add(col)
            print(f"WARNING capacity {col}: location master unavailable -- ALL sites "
                  f"use the occupied-mix extrapolation (modelled, not counted)",
                  flush=True)
        return fallback
    v = srm["SiteName"].map(_capm[col])
    miss = v.isna() & pd.Series(fallback).reindex(v.index).notna()
    if miss.any() and col not in _cap_fallback_logged:
        _cap_fallback_logged.add(col)
        sites = sorted(srm.loc[miss, "SiteName"].astype(str).unique())
        print(f"WARNING capacity {col}: {len(sites)} site(s) absent from the location "
              f"master -- using the occupied-mix extrapolation (modelled, not "
              f"counted): {', '.join(sites)}", flush=True)
    return v.fillna(fallback)

srm["Total_Reachable_Locs"] = _cap("Total_Reachable_Locs", srm["SiteName"].map(rc))
srm["Reach_PE_Capacity"] = _cap(
    "Reach_PE_Capacity",
    (srm["SiteName"].map(rc) * srm["SiteName"].map(_ratio))).round(0)
# Total (all-locations) live capacity — same extrapolate-today's-mix method as
# Reach_PE_Capacity above, just over CreatedLocations instead of reachable-only.
# Feeds build_glidepath_export.py's Total Fullness sheet (2026-09-01) so BOTH
# Fullness sheets are live-computed; data/site_pe_capacity.csv is retired as a
# capacity source (it was found stale — understated at several sites, causing
# false >100%-fullness readings that live capacity resolves).
srm["Total_Created_Locs"] = _cap("Total_Created_Locs", srm["SiteName"].map(tc))
srm["Total_PE_Capacity"] = _cap(
    "Total_PE_Capacity",
    (srm["SiteName"].map(tc) * srm["SiteName"].map(_ratio_total))).round(0)
srm["Reach_PE_Available"] = (srm["Reach_PE_Capacity"] - srm["Reach_PE_Occupied_Momentum"]).clip(lower=0).round(0)
srm["Reach_Fill_Pct"] = (srm["Reach_PE_Occupied_Momentum"] / srm["Reach_PE_Capacity"].replace(0, np.nan) * 100).round(1)
region_map = model_mm.groupby("SiteName")["Region"].first() if "Region" in model_mm.columns else None
if region_map is not None:
    srm.insert(0, "Region", srm["SiteName"].map(region_map))
srm["_o"] = srm["Month"].map(order)
srm = (srm.sort_values(["SiteName", "_o"]).drop(columns="_o")
          .rename(columns={"_reach_locs": "Reach_Locs_Occupied"}))
srm["Reach_Locs_Occupied"] = srm["Reach_Locs_Occupied"].round(0)
# SKU-claim view: open reachable locs minus the pipeline SKU pick-face claim.
# Deliberately NOT floored at 0 — negative = the incoming SKU count alone
# overflows the site's reachable open space (same overflow-signal convention
# as Reach_Fill_Pct > 100).
srm["Reach_Locs_Open"] = (srm["Total_Reachable_Locs"] - srm["Reach_Locs_Occupied"]).round(0)
srm["Reach_Open_Net_of_Pipeline_SKUs"] = (
    srm["Reach_Locs_Open"] - srm["Pipeline_SKUs_Live"]).round(0)
srm["SKU_Claim_Fill_Pct"] = (
    (srm["Reach_Locs_Occupied"] + srm["Pipeline_SKUs_Live"])
    / srm["Total_Reachable_Locs"].replace(0, np.nan) * 100).round(1)
srm[["Reach_PE_Occupied_Model", "Reach_PE_Occupied_Momentum"]] = (
    srm[["Reach_PE_Occupied_Model", "Reach_PE_Occupied_Momentum"]].round(0))
sheets["site_reach_month"] = srm

# ── dock_load: receiving-throughput view (AMOS lesson — flow != stock) ──────
# Storage fill answers "how full is the floor"; this answers "how much is
# hitting the docks". Committed inbound cube per (site, month) from the three
# cube-native sources: booked WROs (fallback inbound_wro), pipeline
# EstimatedCube by expected_arrival, and merchant-plan inbound flows (their
# gross receiving, e.g. AMOS PA Dec = 13.4K plt — a dock/labor question even
# though storage only reaches ~2.7K PE). Model In/Out Units are per-merchant
# units and can't be cube-summed, so they are deliberately absent. Plan-covered
# merchants' own WROs are excluded from WRO_In_Cuft (their committed inbound is
# already in MerchFC_In_Cuft) — no double count. Past-due arrivals clamp into
# the first forward month.
from collections import defaultdict as _dd
from os import environ as _environ
_fwd = [m for m in order if m != "Now"]
_mo_p = {m: pd.Period(pd.to_datetime("01 " + m), freq="M") for m in _fwd}
_first_p = min(_mo_p.values())
_lbl_of = {v: k for k, v in _mo_p.items()}
_dock = _dd(lambda: {"wro": 0.0, "pipe": 0.0, "mf_in": 0.0, "mf_out": 0.0})

def _pair_key(sites, uids):
    """(SiteName, int uid) pairs robust to float/int dtype drift across sheets."""
    u = pd.to_numeric(uids, errors="coerce")
    return {(s, int(x)) for s, x in zip(sites, u) if pd.notna(x)}

_cov_pairs = (_pair_key(mm2.loc[mm2["merch_forecast"] == True, "SiteName"],
                        mm2.loc[mm2["merch_forecast"] == True, "UserId"])
              if "merch_forecast" in mm2.columns else set())
try:
    _wro, _ = _load_wro_book()
    _wro["Date"] = pd.to_datetime(_wro["Date"], errors="coerce")
    _wro = _wro.dropna(subset=["Date"])
    _wro_u = pd.to_numeric(_wro["UserId"], errors="coerce")
    _wro_covered = [(s, int(x)) in _cov_pairs if pd.notna(x) else False
                    for s, x in zip(_wro["SiteName"], _wro_u)]
    _wro = _wro[~pd.Series(_wro_covered, index=_wro.index)]
    _wro["_p"] = _wro["Date"].dt.to_period("M").map(lambda p: p if p >= _first_p else _first_p)
    for (site, p), v in _wro.groupby(["SiteName", "_p"])["Inbound_Cube"].sum().items():
        if p in _lbl_of:
            _dock[(site, _lbl_of[p])]["wro"] += float(v)
    _pipe = pd.read_excel(DATA / "fallback.xlsx", sheet_name="merchant_pipeline")
    _pipe["expected_arrival"] = pd.to_datetime(_pipe["expected_arrival"], errors="coerce")
    _pipe = _pipe.dropna(subset=["expected_arrival"])
    _pipe = _pipe[pd.to_numeric(_pipe["EstimatedCube"], errors="coerce").fillna(0) > 0]
    _pipe["_p"] = _pipe["expected_arrival"].dt.to_period("M").map(lambda p: p if p >= _first_p else _first_p)
    for (site, p), v in _pipe.groupby(["SiteName", "_p"])["EstimatedCube"].sum().items():
        if p in _lbl_of:
            _dock[(site, _lbl_of[p])]["pipe"] += float(v)
except Exception as _e:
    print(f"dock_load: WRO/pipeline sources unavailable ({_e}) — partial sheet")

from backend.merchant_forecast import load_plan as _load_plan
_loaded = _load_plan()
if _loaded and _cov_pairs:
    _meta, _groups, _plan = _loaded
    _scen = _environ.get("MERCH_FC_SCENARIO", str(_meta.get("scenario_default", "BASE"))).upper()
    _plan = _plan[_plan["Scenario"] == _scen]
    _cur_p = pd.Period(pd.Timestamp.today(), freq="M")
    _cov_mm = mm2[(mm2["merch_forecast"] == True) & (mm2["Month"] == "Now")]
    for _, g in _groups.iterrows():
        _srx = g["SiteRegex"]
        _gnow = _cov_mm[_cov_mm["SiteName"].astype(str).str.contains(_srx, na=False, regex=True)]
        _pe_site = _gnow.groupby("SiteName")["PE"].sum()
        _pe_site = _pe_site[_pe_site > 0]
        if _pe_site.empty:
            continue
        _shares = _pe_site / _pe_site.sum()
        _gp = _plan[_plan["Group"] == g["Group"]]
        for flow, key in (("inbound", "mf_in"), ("outbound", "mf_out")):
            for mo, cuft in _gp[_gp["Flow"] == flow].set_index("Month")["Cuft"].items():
                if mo in _mo_p and _mo_p[mo] > _cur_p:
                    for site, sh in _shares.items():
                        _dock[(site, mo)][key] += float(cuft) * sh

_dl = pd.DataFrame([{"SiteName": s, "Month": m, "WRO_In_Cuft": round(d["wro"], 0),
                     "Pipeline_In_Cuft": round(d["pipe"], 0),
                     "MerchFC_In_Cuft": round(d["mf_in"], 0),
                     "Total_In_Cuft": round(d["wro"] + d["pipe"] + d["mf_in"], 0),
                     "Total_In_PltEq": round((d["wro"] + d["pipe"] + d["mf_in"]) / 60.0, 0),
                     "MerchFC_Out_Cuft": round(d["mf_out"], 0)}
                    for (s, m), d in _dock.items()])
if not _dl.empty:
    _dl["_o"] = _dl["Month"].map(order)
    _dl = _dl.sort_values(["SiteName", "_o"]).drop(columns="_o")
    if region_map is not None:
        _dl.insert(0, "Region", _dl["SiteName"].map(region_map))
    sheets["dock_load"] = _dl
    print(f"dock_load: {_dl.SiteName.nunique()} sites x {_dl.Month.nunique()} months")

# Merchant-grain reach view (the Replit tool consumes merchant_mom directly):
# per-row occupied Reach PE + MoM delta, and the site's reachable ceiling /
# available repeated on every row of that (site, month) so fill can be
# recomputed after move-layering.
mm2["_o"] = mm2["Month"].map(order)
mm2 = mm2.sort_values(["UserId", "SiteName", "_o"])
mm2["Δ Reach PE"] = (mm2.groupby(["UserId", "SiteName"], dropna=False, sort=False)["Reach PE"]
                        .diff().fillna(0).round(1))
mm2 = mm2.drop(columns="_o")
_cap = srm.set_index(["SiteName", "Month"])
_k = pd.MultiIndex.from_frame(mm2[["SiteName", "Month"]])
mm2["Site_Reach_PE_Capacity"] = _k.map(_cap["Reach_PE_Capacity"])
mm2["Site_Reach_PE_Available"] = _k.map(_cap["Reach_PE_Available"])

sheets["merchant_mom"] = mm2

# site_mom: re-aggregate value columns from the adjusted merchant grain
if "site_mom" in sheets:
    sm = sheets["site_mom"].copy()
    agg_cols = [c for c in STOCK if c in sm.columns]
    sums = mm2.groupby(["SiteName", "Month"], dropna=False)[agg_cols].sum().round(1)
    sm = sm.set_index(["SiteName", "Month"])
    for c in agg_cols:
        sm[c] = sums[c].reindex(sm.index).fillna(sm[c])
    sm = sm.reset_index()
    sm["_o"] = sm["Month"].map(order)
    sm = sm.sort_values(["SiteName", "_o"])
    sgrp = sm.groupby("SiteName", dropna=False, sort=False)
    for c in agg_cols:
        dc = f"Δ {c}"
        if dc in sm.columns:
            sm[dc] = sgrp[c].diff().fillna(0).round(1)
    sheets["site_mom"] = sm.drop(columns="_o")

# site/region summary: recompute wide stock columns ("<metric> <month>")
region_of = None
if "site_summary" in sheets and {"SiteName", "Region"} <= set(sheets["site_summary"].columns):
    region_of = sheets["site_summary"].set_index("SiteName")["Region"]
for sn, keycol in [("site_summary", "SiteName"), ("region_summary", "Region")]:
    if sn not in sheets:
        continue
    ws = sheets[sn].copy()
    src = mm2.copy()
    if keycol == "Region":
        if region_of is None:
            continue
        src["Region"] = src["SiteName"].map(region_of)
    piv = src.pivot_table(index=keycol, columns="Month",
                          values=[c for c in STOCK if c in src.columns],
                          aggfunc="sum", fill_value=0.0)
    for metric, mo in piv.columns:
        col = f"{metric} {mo}" if mo != "Now" else f"{metric} Now"
        for cand in (col, f"{metric} {mo}"):
            if cand in ws.columns:
                ws[cand] = ws[keycol].map(piv[(metric, mo)]).fillna(ws[cand])
                break
    sheets[sn] = ws

readme = pd.DataFrame([
    ["file", TWIN.name],
    ["compare against", FN.name],
    ["overlay", "MOMENTUM — established merchants with positive 13wk AND 26wk actual "
                "on-hand trends get their observed build rate extended (damped 15%/mo), "
                "capped at +12% MoM and 2.5x Now. Lift-only: max(model, momentum)."],
    ["lifted merchant-sites", len(res)],
    ["network Feb PE", f"{net_model_feb:,.0f} model -> {net_model_feb + res['lift_feb_pe'].sum():,.0f} momentum"],
    ["adjusted sheets", "merchant_mom (+momentum_lifted, momentum_lift_pe, Reach PE, Δ Reach PE, "
                        "Site_Reach_PE_Capacity, Site_Reach_PE_Available cols — reach view at "
                        "merchant grain; SKUs already per row), site_mom, site_summary + "
                        "region_summary stock columns"],
    ["NOT adjusted", "In/Out Units flows and the export sheet stay at model values — momentum "
                     "adjusts stock levels only; manual flats (CSE/EHPLabs) untouched; "
                     "plan-pinned merchants (Out Source = MerchForecast, e.g. AMOS H2 plan) "
                     "excluded from both lift bases — the merchant's plan supersedes"],
    ["site_reach_month", "per (Site, Month): SKUs_Live (merchants with presence that month), "
                         "Reach_Locs_Occupied, Total_Reachable_Locs, Reach_PE_Occupied_Model / "
                         "_Momentum, Reach_PE_Capacity, Reach_PE_Available, Reach_Fill_Pct. "
                         "Reachable PE = per-type projected locs x latest ACTUAL per-type reach "
                         "share (user_breakdown) x PE-per-loc; capacity PE assumes today's "
                         "reachable type mix. Fill % can exceed 100 (overflow signal). "
                         "Total_Created_Locs / Total_PE_Capacity (added 2026-09-01): same method "
                         "over ALL occupied locations (not just reachable) x CreatedLocations — "
                         "live replacement for data/site_pe_capacity.csv, which was found stale."],
    ["dock_load", "per (Site, Month) committed RECEIVING cube (flow, not stock): "
                  "WRO_In_Cuft (booked WROs, plan-covered merchants excluded), "
                  "Pipeline_In_Cuft (EstimatedCube @ expected_arrival), MerchFC_In_Cuft / "
                  "_Out_Cuft (merchant-plan gross flows), Total_In_PltEq (=cuft/60). "
                  "Past-due arrivals clamp into the first forward month. Use for dock/"
                  "labor planning — a cross-dock merchant can hit receiving hard while "
                  "storage barely moves (AMOS PA Dec: ~13.4K plt in, ~2.7K PE held)."],
    ["SKU-claim view", "Pipeline_SKUs_Live = SKUs of pipeline_only merchants live that month "
                       "(one SKU ~ one reachable pick face — demand the cube math can't see). "
                       "Split by density (peak cuft/SKU >= 20 = pallet-dominant): "
                       "Pipeline_SKUs_SmallLoc claims Bin/Shelf/RingBin/ShoeShelf/DrawerBin "
                       "faces; Pipeline_SKUs_PalletFace claims reachable PALLET faces "
                       "(high-velocity / bulky). Reach_Locs_Open = Total_Reachable_Locs - "
                       "Reach_Locs_Occupied; Reach_Open_Net_of_Pipeline_SKUs = Open - "
                       "Pipeline_SKUs_Live (negative = overflow); SKU_Claim_Fill_Pct = "
                       "(Occupied + Pipeline SKUs) / Total. Nets are vs TOTAL reachable open "
                       "until reachable_locs_by_type.sql lands per-pool open capacity."],
], columns=["field", "value"])
sheets = {"readme_momentum": readme, **sheets}

def _safe_write(target: Path, write_fn):
    """Write, falling back to a timestamped name if the target is open in Excel."""
    try:
        write_fn(target)
        print(f"wrote {target.name} ({target.stat().st_size/1e6:.1f} MB)")
    except PermissionError:
        alt = target.with_name(f"{target.stem}_{pd.Timestamp.now():%H%M%S}{target.suffix}")
        print(f"  ! {target.name} is locked (open in Excel?) — writing {alt.name}")
        write_fn(alt)
        print(f"wrote {alt.name} ({alt.stat().st_size/1e6:.1f} MB)")


def _write_twin(path: Path):
    with excel_writer(path) as xw:
        for sn, df_ in sheets.items():
            df_.to_excel(xw, sheet_name=sn[:31], index=False)


_safe_write(TWIN, _write_twin)

print(f"\nlifted merchant-sites: {len(res)} | total Feb lift: +{res['lift_feb_pe'].sum():,.0f} PE "
      f"({net_model_feb:,.0f} -> {net_model_feb + res['lift_feb_pe'].sum():,.0f})")
print("\n=== top 20 lifts (Feb PE: model -> momentum) ===")
print(res.head(20)[["CompanyName", "SiteName", "now_pe", "trend_26wk_pct",
                    "model_feb_pe", "momentum_feb_pe", "lift_feb_pe", "months_lifted"]].to_string(index=False))
print("\n=== site rollup (top 15 by lift) ===")
print(site_roll.head(15).to_string())
