"""Absolute layered projection — no organic forecast.

  current_cube  +  cumsum(WRO_in_month)  +  cumsum(pipeline_in_month)

then divide by 60 cuft/pallet for the headline number. No seasonality,
no trend regression, no inbound/outbound ratio. Just observable, committed
inflows.

Output: data/absolute_layered_<today>.xlsx with sheets
  - merchant_layered  (per Site × UserId × Month, cumulative cube + pallets)
  - site_layered      (per Site × Month)
  - region_layered    (per Region × Month)
  - comparison        (per Site, this view vs gastank_v2 model vs user Sheet1)
"""

from __future__ import annotations
import pickle
from datetime import date, datetime
from pathlib import Path

import pandas as pd

ROOT       = Path(__file__).resolve().parent.parent
FB_PATH    = ROOT / "data" / "fallback.xlsx"
GV2_PATH   = ROOT / "data" / "gastank_v2.xlsx"
DIM_USER_PKL = ROOT / "data" / ".gastank_v2_cache" / "dim_user_names.pkl"
OUT_PATH   = ROOT / "data" / f"absolute_layered_{date.today().isoformat()}.xlsx"

CUBE_PER_PALLET = 60.0
HORIZON_MONTHS  = 8


def load_dim_user_names() -> pd.DataFrame:
    """Cached UserId → CompanyName lookup (~11,700 rows). Falls back to gastank
    v2 query if the pickle isn't present."""
    if DIM_USER_PKL.exists():
        with open(DIM_USER_PKL, "rb") as f:
            return pickle.load(f)
    from backend.build_gastank_v2 import load_dim_user_names as _load
    return _load()


def _to_period(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce").dt.to_period("M")


def main() -> int:
    today = pd.Timestamp(datetime.today().date())
    today_period = pd.Period(today, freq="M")
    future_months = [today_period + i for i in range(1, HORIZON_MONTHS + 1)]
    month_labels  = [p.strftime("%b %Y") for p in future_months]

    # ── 1. Current storage per (Site, UserId) — latest weekstart ────────
    ub = pd.read_excel(FB_PATH, sheet_name="user_breakdown")
    ub["weekstart"] = pd.to_datetime(ub["weekstart"], errors="coerce")
    latest_w = ub.groupby(["SiteName", "UserId"], as_index=False)["weekstart"].max() \
                 .rename(columns={"weekstart": "_latest_w"})
    ub = ub.merge(latest_w, on=["SiteName", "UserId"], how="left")
    ub = ub[ub["weekstart"] == ub["_latest_w"]]
    cur = ub.groupby(["SiteName", "regionname", "UserId"], as_index=False) \
            .agg(current_cube=("Product_cube_stored", "sum"))
    cur["current_pal"] = cur["current_cube"] / CUBE_PER_PALLET

    # ── 2. WRO future arrivals per (Site, UserId, MonthStart) ───────────
    # This view's whole claim is "observable, committed inflows only", so it takes the
    # same Power BI pallet-pack book the chain projects on rather than dims-derived cube.
    from backend.wro_book import load_wro_book, log_wro_book
    wro, _wro_meta = load_wro_book()
    log_wro_book(_wro_meta, prefix="absolute-layered WRO book")
    wro["Date"] = pd.to_datetime(wro["Date"], errors="coerce")
    cutoff = today + pd.Timedelta(days=400)  # ignore 9999-12-31 placeholders
    wro = wro[(wro["Date"] >= today) & (wro["Date"] <= cutoff)].copy()
    wro["MonthStart"] = wro["Date"].dt.to_period("M")
    wro = wro[wro["MonthStart"].isin(future_months)]
    wro_g = wro.groupby(["SiteName", "UserId", "MonthStart"], as_index=False) \
               .agg(wro_cube=("Inbound_Cube", "sum"))

    # ── 3. Pipeline future arrivals per (Site, UserId, MonthStart) ──────
    pl = pd.read_excel(FB_PATH, sheet_name="merchant_pipeline")
    pl["expected_arrival"] = pd.to_datetime(pl["expected_arrival"], errors="coerce")
    pl = pl[(pl["expected_arrival"] >= today) & (pl["EstimatedCube"] > 0)].copy()
    pl["MonthStart"] = pl["expected_arrival"].dt.to_period("M")
    pl = pl[pl["MonthStart"].isin(future_months)]
    pl_g = pl.groupby(["SiteName", "UserId", "MonthStart"], as_index=False) \
             .agg(pipeline_cube=("EstimatedCube", "sum"))

    # CompanyName lookup: pipeline first (richer/recent SF data), fall back
    # to the cached dim_user_names for hub-only / churned / pipeline-only
    # merchants who don't appear in pipeline rows.
    primary = pl[["UserId", "CompanyName"]].dropna().drop_duplicates("UserId")
    fallback = load_dim_user_names()[["UserId", "CompanyName"]].drop_duplicates("UserId")
    name_lookup = (
        primary
        .merge(fallback.rename(columns={"CompanyName": "_fallback_name"}),
               on="UserId", how="outer")
    )
    name_lookup["CompanyName"] = name_lookup["CompanyName"].fillna(
        name_lookup["_fallback_name"])
    name_lookup = name_lookup[["UserId", "CompanyName"]]
    n_filled = name_lookup["CompanyName"].notna().sum()
    print(f"  CompanyName lookup: {n_filled:,} of {len(name_lookup):,} UserIds resolved "
          f"(pipeline + dim_user_names fallback)")

    # ── 4. Build cumulative per (Site, UserId, Month) ───────────────────
    universe = (
        cur[["SiteName", "regionname", "UserId"]]
        .merge(pl_g[["SiteName", "UserId"]], how="outer")
        .merge(wro_g[["SiteName", "UserId"]], how="outer")
        .drop_duplicates()
    )
    universe = universe.merge(name_lookup, on="UserId", how="left")
    universe = universe.merge(cur[["SiteName","UserId","regionname"]], on=["SiteName","UserId"],
                              how="left", suffixes=("","_dup"))
    universe["regionname"] = universe["regionname"].fillna(universe.get("regionname_dup"))
    universe = universe.drop(columns=[c for c in universe.columns if c.endswith("_dup")])

    rows = []
    for _, r in universe.iterrows():
        site, uid = r["SiteName"], r["UserId"]
        cur_cube = float(cur[(cur["SiteName"]==site) & (cur["UserId"]==uid)]["current_cube"].sum())
        rec = {
            "Region":      r.get("regionname"),
            "SiteName":    site,
            "UserId":      uid,
            "CompanyName": r.get("CompanyName"),
            "Now_pal":     round(cur_cube / CUBE_PER_PALLET, 1),
            "Now_cube":    round(cur_cube, 0),
        }
        running_cube = cur_cube
        for fm, lbl in zip(future_months, month_labels):
            wro_v = float(wro_g[(wro_g["SiteName"]==site) & (wro_g["UserId"]==uid) & (wro_g["MonthStart"]==fm)]["wro_cube"].sum())
            pl_v  = float(pl_g[(pl_g["SiteName"]==site) & (pl_g["UserId"]==uid) & (pl_g["MonthStart"]==fm)]["pipeline_cube"].sum())
            running_cube += wro_v + pl_v
            rec[f"WRO_cube_{lbl}"]      = round(wro_v, 0)
            rec[f"Pipeline_cube_{lbl}"] = round(pl_v, 0)
            rec[f"Total_cube_{lbl}"]    = round(running_cube, 0)
            rec[f"Total_pal_{lbl}"]     = round(running_cube / CUBE_PER_PALLET, 1)
        rows.append(rec)

    merchant_layered = pd.DataFrame(rows)

    # ── 5. Site rollup ──────────────────────────────────────────────────
    pal_cols = ["Now_pal"] + [f"Total_pal_{lbl}" for lbl in month_labels]
    cube_cols = ["Now_cube"] + [f"Total_cube_{lbl}" for lbl in month_labels]
    wro_lbl_cols = [f"WRO_cube_{lbl}"      for lbl in month_labels]
    pl_lbl_cols  = [f"Pipeline_cube_{lbl}" for lbl in month_labels]

    site_layered = merchant_layered.groupby(["Region", "SiteName"], as_index=False) \
                                   [pal_cols + cube_cols + wro_lbl_cols + pl_lbl_cols] \
                                   .sum().round(1)
    last_pal = f"Total_pal_{month_labels[-1]}"
    site_layered["Δ_pal_Now_to_Jan"] = (site_layered[last_pal] - site_layered["Now_pal"]).round(1)

    region_layered = merchant_layered.groupby("Region", as_index=False)[pal_cols + cube_cols].sum().round(1)
    region_layered["Δ_pal_Now_to_Jan"] = (region_layered[last_pal] - region_layered["Now_pal"]).round(1)

    # ── 6. Compare vs gastank_v2 site_mom (current model) and user Sheet1 ─
    comparison = site_layered[["Region","SiteName","Now_pal", last_pal, "Δ_pal_Now_to_Jan"]].copy()
    comparison.columns = ["Region","SiteName","Now_pal","Layered_Jan_pal","Layered_Δ"]

    try:
        gv2 = pd.read_excel(GV2_PATH, sheet_name="site_mom")
        s_now = gv2[gv2["Month"]=="Now"][["SiteName","Pallette"]].rename(columns={"Pallette":"Model_Now_pal"})
        s_jan = gv2[gv2["Month"]=="Jan 2027"][["SiteName","Pallette"]].rename(columns={"Pallette":"Model_Jan_pal"})
        m = s_now.merge(s_jan, on="SiteName")
        m["Model_Δ"] = m["Model_Jan_pal"] - m["Model_Now_pal"]
        comparison = comparison.merge(m, on="SiteName", how="left")
    except Exception as e:
        print(f"  (gv2 comparison skipped: {e})")

    try:
        s1 = pd.read_excel(GV2_PATH, sheet_name="Sheet1", header=None)
        u = s1.iloc[3:, [1, 3, 11]].copy()
        u.columns = ["SiteName", "User_Now_pal", "User_Jan_pal"]
        for c in ["User_Now_pal", "User_Jan_pal"]:
            u[c] = pd.to_numeric(u[c], errors="coerce")
        u["User_Δ"] = u["User_Jan_pal"] - u["User_Now_pal"]
        comparison = comparison.merge(u, on="SiteName", how="left")
    except Exception as e:
        print(f"  (user Sheet1 comparison skipped: {e})")

    comparison = comparison.sort_values("Layered_Δ", ascending=False)

    # ── 7. Write ────────────────────────────────────────────────────────
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(OUT_PATH, engine="openpyxl") as xw:
        merchant_layered.to_excel(xw, sheet_name="merchant_layered", index=False)
        site_layered.to_excel(xw, sheet_name="site_layered",         index=False)
        region_layered.to_excel(xw, sheet_name="region_layered",     index=False)
        comparison.to_excel(xw, sheet_name="comparison",             index=False)

    print(f"Wrote {OUT_PATH}")
    print(f"  merchant rows: {len(merchant_layered):,}")
    print(f"  site rows:     {len(site_layered):,}")
    print(f"  region rows:   {len(region_layered):,}")
    print()
    print("=== Top 15 sites by absolute committed pallet growth (Now → Jan) ===")
    print(comparison.head(15).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
