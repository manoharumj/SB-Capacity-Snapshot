"""Top-100 merchant deep-dive: historical behavior vs gastank projection.

For the 100 largest merchants by current network PE (post-normalization build):
  History  (merchant_fc_week.pkl, ~12mo weekly, product only):
    on-hand cube level/trend, buildup/burndown volatility, inbound lumpiness,
    annualized turns, units.
  Type mix (user_breakdown sidecar, weekly per TypeId): Bin/Shelf/Pallet/... loc
    counts now + mix shift over the available window.
  Forward  (gastank_v2_<date>_fully_normalized.xlsx): Now/peak/Feb PE + per-type
    locs; canonical export sheet for floor flags; over_projected_audit for caps.
  Verdict  per merchant: aligned / diverging up|down / floor-masked decliner /
    cap-suppressed grower, + volatility tier.

Output: data/top100_deepdive_<date>.xlsx + console digest.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import warnings; warnings.filterwarnings("ignore")
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
BUILD_DATE = "2026-07-20"
FN = DATA / f"gastank_v2_{BUILD_DATE}_fully_normalized.xlsx"
CANON = DATA / "gastank_v2.xlsx"
AUDIT = DATA / f"over_projected_audit_{BUILD_DATE}.xlsx"
MFW = DATA / ".gastank_v2_cache" / "merchant_fc_week.pkl"
UB = DATA / "cache" / "user_breakdown.pkl"
DIMPKG = DATA / ".gastank_v2_cache" / "dim_packagetype.pkl"
NAMES = DATA / ".gastank_v2_cache" / "dim_user_names.pkl"

TOP_N = 100
MONTHS = ["Now", "Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026", "Nov 2026",
          "Dec 2026", "Jan 2027", "Feb 2027"]
TYPE_COLS = ["Bin", "Pallette", "Shelf", "HalfPallet", "DoublePallet"]

# ── projection side ──────────────────────────────────────────────────────────
mm = pd.read_excel(FN, sheet_name="merchant_mom")
mm["UserId"] = pd.to_numeric(mm["UserId"], errors="coerce")
mm = mm[mm["UserId"].notna()]
for c in ["PE", "Vol Cuft"] + [t for t in TYPE_COLS if t in mm.columns]:
    mm[c] = pd.to_numeric(mm[c], errors="coerce").fillna(0.0)

net = mm.groupby(["UserId", "Month"]).agg(
    PE=("PE", "sum"), Vol=("Vol Cuft", "sum"),
    **{t: (t, "sum") for t in TYPE_COLS if t in mm.columns}).reset_index()
pe_piv = net.pivot_table(index="UserId", columns="Month", values="PE", fill_value=0.0)
pe_piv = pe_piv.reindex(columns=MONTHS, fill_value=0.0)
top = pe_piv["Now"].nlargest(TOP_N)
uids = list(top.index.astype(int))

meta = mm.groupby("UserId").agg(
    CompanyName=("CompanyName", "first"), bucket=("bucket", "first"),
    n_sites=("SiteName", "nunique"),
    manual_flat=("manual_flat", "max") if "manual_flat" in mm.columns else ("bucket", "size"))
names = pd.read_pickle(NAMES).set_index("UserId")["CompanyName"]

proj = pd.DataFrame(index=top.index)
proj["now_pe"] = pe_piv["Now"]
proj["peak_pe"] = pe_piv[MONTHS[1:]].max(axis=1)
proj["feb_pe"] = pe_piv["Feb 2027"]
proj["proj_pct"] = ((proj["feb_pe"] - proj["now_pe"]) / proj["now_pe"].replace(0, np.nan) * 100).round(0)
for t in TYPE_COLS:
    if t in net.columns:
        tp = net.pivot_table(index="UserId", columns="Month", values=t, fill_value=0.0)
        proj[f"{t.lower()}_now"] = tp.get("Now", 0.0).reindex(proj.index).fillna(0)
        proj[f"{t.lower()}_feb"] = tp.get("Feb 2027", 0.0).reindex(proj.index).fillna(0)
vol_piv = net.pivot_table(index="UserId", columns="Month", values="Vol", fill_value=0.0)
proj["now_cuft"] = vol_piv.get("Now", 0.0).reindex(proj.index).fillna(0)
proj["feb_cuft"] = vol_piv.get("Feb 2027", 0.0).reindex(proj.index).fillna(0)

# floor flags from canonical export sheet (per uid: any site floored, max months)
exp = pd.read_excel(CANON, sheet_name="export")
exp["UserId"] = pd.to_numeric(exp["UserId"], errors="coerce")
fl = exp.groupby("UserId").agg(
    floor_applied=("floor_applied", "max"),
    floor_months=("floor_months", "max"),
    floor_lift_end_cuft=("floor_lift_end_cuft", "sum"),
    trailing_out_cuft_mo=("trailing_out_cuft_mo", "sum"))
proj = proj.join(fl, how="left")

try:
    aud = pd.read_excel(AUDIT, sheet_name="merchant_audit")
    capped_uids = set(pd.to_numeric(aud["UserId"], errors="coerce").dropna().astype(int))
except Exception:
    capped_uids = set()
proj["capped"] = [int(u) in capped_uids for u in proj.index]

# ── history side (merchant_fc_week) ──────────────────────────────────────────
w = pd.read_pickle(MFW)
w = w[(w["IsPackagingMat"] == "No") & w["UserId"].isin(uids)]
w["WeekStart"] = pd.to_datetime(w["WeekStart"])
wk = (w.groupby(["UserId", "WeekStart"])
        .agg(cube=("OnHand_Cube", "sum"), units=("OnHand_Units", "sum"),
             in_cube=("Inbound_Cube", "sum"), out_cube=("Outbound_Cube_Total", "sum"))
        .reset_index().sort_values(["UserId", "WeekStart"]))

hist_rows = {}
for uid, g in wk.groupby("UserId"):
    g = g.set_index("WeekStart").sort_index()
    cube = g["cube"]
    if len(cube) < 8 or cube.mean() <= 0:
        continue
    lvl = cube.mean()
    d = cube.diff().dropna()
    # trends: OLS slope over trailing windows, as % of current level over the window
    def trend_pct(series, weeks):
        s = series.tail(weeks)
        if len(s) < max(4, weeks // 3) or s.iloc[-1] <= 0:
            return np.nan
        x = np.arange(len(s))
        slope = np.polyfit(x, s.values, 1)[0]
        return slope * len(s) / s.iloc[-1] * 100
    roll8 = cube.rolling(8).apply(lambda s: s.iloc[-1] - s.iloc[0], raw=False)
    in_tot = g["in_cube"].sum()
    hist_rows[uid] = {
        "wks_history": len(cube),
        "hist_latest_cuft": cube.iloc[-1],
        "hist_min_cuft": cube.min(), "hist_max_cuft": cube.max(),
        "latest_units": g["units"].iloc[-1],
        "trend_13wk_pct": trend_pct(cube, 13),
        "trend_26wk_pct": trend_pct(cube, 26),
        "flow_churn_pct": (d.std() / lvl * 100) if lvl else np.nan,   # wkly Δ vol vs level
        "max_build_8wk_pct": (roll8.max() / lvl * 100) if lvl else np.nan,
        "max_burn_8wk_pct": (roll8.min() / lvl * 100) if lvl else np.nan,
        "inbound_top4_share": (g["in_cube"].nlargest(4).sum() / in_tot * 100) if in_tot > 0 else np.nan,
        "turns_annual": (g["out_cube"].sum() / lvl * (52 / len(cube))) if lvl else np.nan,
    }
hist = pd.DataFrame.from_dict(hist_rows, orient="index")
df = proj.join(hist, how="left")

# ── type-mix history (user_breakdown) ────────────────────────────────────────
try:
    ub = pd.read_pickle(UB)
    ub = ub[pd.to_numeric(ub["UserId"], errors="coerce").isin(uids)].copy()
    ub["weekstart"] = pd.to_datetime(ub["weekstart"])
    pkg = pd.read_pickle(DIMPKG).set_index("TypeId")["TypeName"]
    ub["TypeName"] = ub["TypeId"].map(pkg)
    weeks_avail = sorted(ub["weekstart"].unique())
    first_w, last_w = weeks_avail[0], weeks_avail[-1]
    def mix(at):
        m = (ub[ub["weekstart"] == at]
             .groupby(["UserId", "TypeName"])["loc_count"].sum().unstack(fill_value=0))
        return m
    m_now, m_then = mix(last_w), mix(first_w)
    pal_cols = [c for c in ["Pallette", "HalfPallet", "DoublePallet", "TallPallet", "BulkPallet"] if c in m_now.columns]
    tot_now = m_now.sum(axis=1).replace(0, np.nan)
    df["pallet_loc_share_pct"] = (m_now[pal_cols].sum(axis=1) / tot_now * 100).reindex(df.index)
    if len(weeks_avail) > 1:
        tot_then = m_then.sum(axis=1).replace(0, np.nan)
        then_share = (m_then[[c for c in pal_cols if c in m_then.columns]].sum(axis=1) / tot_then * 100)
        df["pallet_share_shift_pp"] = (df["pallet_loc_share_pct"] - then_share.reindex(df.index)).round(1)
    ub_note = f"type-mix window: {first_w.date()} → {last_w.date()} ({len(weeks_avail)} wks)"
except Exception as e:
    ub_note = f"user_breakdown mix skipped: {e}"

# ── verdict per merchant ─────────────────────────────────────────────────────
df["CompanyName"] = meta["CompanyName"].reindex(df.index)
df["CompanyName"] = df["CompanyName"].fillna(pd.Series(df.index, index=df.index).map(names))
df["bucket"] = meta["bucket"].reindex(df.index)
df["n_sites"] = meta["n_sites"].reindex(df.index)
df["manual_flat"] = meta["manual_flat"].reindex(df.index).fillna(False) if "manual_flat" in meta.columns else False
df["divergence_pp"] = (df["proj_pct"] - df["trend_26wk_pct"]).round(0)

def verdict(r):
    if r.get("manual_flat") is True:
        return "manual flat (by directive)"
    t26 = r.get("trend_26wk_pct")
    if bool(r.get("floor_applied")) and (r.get("floor_months") or 0) >= 6 and pd.notna(t26) and t26 <= -15:
        return "floor-masked decliner"
    if bool(r.get("capped")) and pd.notna(t26) and t26 >= 30:
        return "cap-suppressed grower"
    d = r.get("divergence_pp")
    if pd.isna(d):
        return "insufficient history"
    if d >= 40:
        return "model too bullish?"
    if d <= -40:
        return "model too bearish?"
    return "aligned"

df["verdict"] = df.apply(verdict, axis=1)
q = df["flow_churn_pct"].quantile([0.25, 0.5, 0.75])
df["volatility_tier"] = pd.cut(df["flow_churn_pct"], [-1, q[0.25], q[0.5], q[0.75], np.inf],
                               labels=["Low", "Medium", "High", "Extreme"])

# ── write ────────────────────────────────────────────────────────────────────
order = ["CompanyName", "bucket", "n_sites", "verdict", "volatility_tier",
         "now_pe", "peak_pe", "feb_pe", "proj_pct",
         "trend_13wk_pct", "trend_26wk_pct", "divergence_pp",
         "flow_churn_pct", "max_build_8wk_pct", "max_burn_8wk_pct",
         "inbound_top4_share", "turns_annual",
         "now_cuft", "feb_cuft", "hist_latest_cuft", "hist_min_cuft", "hist_max_cuft",
         "latest_units", "wks_history",
         "bin_now", "bin_feb", "shelf_now", "shelf_feb", "pallette_now", "pallette_feb",
         "halfpallet_now", "halfpallet_feb", "doublepallet_now", "doublepallet_feb",
         "pallet_loc_share_pct", "pallet_share_shift_pp",
         "floor_applied", "floor_months", "floor_lift_end_cuft", "capped", "manual_flat"]
out = df[[c for c in order if c in df.columns]].sort_values("now_pe", ascending=False)
xlsx = DATA / f"top100_deepdive_{BUILD_DATE}.xlsx"
with pd.ExcelWriter(xlsx, engine="openpyxl") as xw:
    out.to_excel(xw, sheet_name="scorecard")
    out.groupby("verdict").agg(n=("now_pe", "size"), now_pe=("now_pe", "sum"),
                               feb_pe=("feb_pe", "sum")).to_excel(xw, sheet_name="verdict_rollup")
print(f"wrote {xlsx.name} | {ub_note}\n")

# ── console digest ───────────────────────────────────────────────────────────
tot = out["now_pe"].sum()
print(f"top {TOP_N} = {tot:,.0f} PE now ({tot/pe_piv['Now'].sum()*100:.0f}% of network) -> {out['feb_pe'].sum():,.0f} Feb")
print("\n=== verdict rollup ===")
print(out.groupby("verdict").agg(n=("now_pe", "size"), now_pe=("now_pe", "sum"),
                                 feb_pe=("feb_pe", "sum")).round(0).to_string())
print("\n=== volatility tiers (flow churn = wkly Δ std vs level) ===")
print(out.groupby("volatility_tier", observed=True).agg(
    n=("now_pe", "size"), now_pe=("now_pe", "sum"),
    median_churn=("flow_churn_pct", "median")).round(1).to_string())

for v in ["floor-masked decliner", "cap-suppressed grower", "model too bullish?", "model too bearish?"]:
    sub = out[out["verdict"] == v]
    if len(sub):
        print(f"\n=== {v} ({len(sub)}) ===")
        print(sub.head(10)[["CompanyName", "now_pe", "feb_pe", "proj_pct",
                            "trend_26wk_pct", "flow_churn_pct", "floor_months"]].round(1).to_string())

print("\n=== most volatile (Extreme tier, by now_pe) ===")
ext = out[out["volatility_tier"] == "Extreme"].head(12)
print(ext[["CompanyName", "now_pe", "flow_churn_pct", "max_build_8wk_pct",
           "max_burn_8wk_pct", "inbound_top4_share", "verdict"]].round(1).to_string())

print("\n=== biggest projected type-mix moves (pallet locs, Now->Feb) ===")
out["_dpal"] = out.get("pallette_feb", 0) - out.get("pallette_now", 0)
print(out.reindex(out["_dpal"].abs().sort_values(ascending=False).index).head(10)[
    ["CompanyName", "pallette_now", "pallette_feb", "bin_now", "bin_feb", "verdict"]].round(0).to_string())
