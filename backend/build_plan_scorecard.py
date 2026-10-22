"""Merchant plan-vs-model-vs-actual scorecard.

For every merchant-supplied plan (data/merchant_supplied_forecast.xlsx), track
per (Group, Month): the merchant's planned on-hand, our model's projection,
and — once the month arrives — the ACTUAL floor position. Builds the trust
record that decides whose forecast to weight per merchant ("AMOS base runs
~45% under actuals" is exactly the kind of finding this accumulates).

PE space throughout (type-locs x PE factor) — cube columns are dims-poisoned
for exactly the merchants big enough to send plans (see data_quality.py).

Sources:
  plan    — merchant_supplied_forecast.xlsx (all scenarios kept side-by-side)
  model   — latest gastank_v2_<date>_fully_normalized.xlsx, PRE-pin trajectory
            unavailable there (the pin overwrites it), so model = the pinned
            file's values for plan months (== plan) — instead we snapshot the
            RAW canonical's PE for the covered pairs (pre-normalization view)
  actual  — user_breakdown.pkl latest census week: per-type occupied locs x
            PE factor for the covered (site, uid) pairs

Idempotent append: data/merchant_plan_scorecard.xlsx keyed on
(merchant, Group, Month, snapshot_date) — one row per run day, so re-runs on
the same day overwrite and monthly runs accumulate history.

Run:  python -m backend.build_plan_scorecard   (offline — no DB access needed)
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import re
from datetime import date
from pathlib import Path

import pandas as pd

from backend.merchant_forecast import load_plan, PE_FACTOR, PE_CUFT
from backend.pe_factors import pe_factor_series, pe_from_loc_counts

DATA = Path(__file__).resolve().parent.parent / "data"
OUT = DATA / "merchant_plan_scorecard.xlsx"


def _pe_from_types(df: pd.DataFrame, type_col: str, count_col: str) -> float:
    # site-aware — ABE-5 BulkPallet is 2 PE/loc, not the network 4
    fac = pe_factor_series(df.get("SiteName"), df[type_col])
    return float((pd.to_numeric(df[count_col], errors="coerce").fillna(0.0)
                  * fac).sum())


def main() -> int:
    loaded = load_plan()
    if loaded is None:
        print("no merchant_supplied_forecast.xlsx — nothing to score")
        return 1
    meta, groups, plan = loaded
    merchant = str(meta.get("merchant", "?"))
    rx = re.compile(str(meta["match_regex"]), re.IGNORECASE)

    # actual: latest census, per-type occupied locs for covered merchants
    ub = pd.read_pickle(DATA / "cache" / "user_breakdown.pkl")
    ub = ub[ub["weekstart"] == ub["weekstart"].max()].copy()
    pkg = pd.read_pickle(DATA / ".gastank_v2_cache" / "dim_packagetype.pkl")
    tname = pkg.set_index("TypeId")["TypeName"]
    ub["TypeName"] = ub["TypeId"].map(tname)
    census_date = str(pd.to_datetime(ub["weekstart"].iloc[0]).date())

    # model: raw canonical PE trajectory for covered pairs (pre-normalization)
    mm = pd.read_excel(DATA / "gastank_v2.xlsx", sheet_name="merchant_mom")
    pe_cols = [t for t in PE_FACTOR if t in mm.columns]
    mm["_pe"] = pe_from_loc_counts(mm, site_col="SiteName", types=pe_cols)
    name_hit_mm = mm["CompanyName"].astype(str).str.contains(rx, na=False)

    cur_p = pd.Period(pd.Timestamp.today(), freq="M")
    rows = []
    for _, g in groups.iterrows():
        srx = re.compile(str(g["SiteRegex"]))
        gname = g["Group"]

        gmm = mm[name_hit_mm & mm["SiteName"].astype(str).str.contains(srx, na=False)]
        model_by_mo = gmm.groupby("Month")["_pe"].sum()

        # merchant-name match in the census needs company names — user_breakdown
        # has none, so resolve covered uids from the canonical instead
        cov_uids = set(pd.to_numeric(gmm["UserId"], errors="coerce").dropna().astype(int))
        ub_g = ub[ub["UserId"].isin(cov_uids)
                  & ub["SiteName"].astype(str).str.contains(srx, na=False)]
        actual_pe = _pe_from_types(ub_g, "TypeName", "loc_count") if len(ub_g) else 0.0

        oh = plan[(plan["Group"] == gname) & (plan["Flow"] == "onhand")]
        for scen in oh["Scenario"].unique():
            for _, pr in oh[oh["Scenario"] == scen].iterrows():
                mo = pr["Month"]
                mo_p = pd.Period(pd.to_datetime("01 " + mo), freq="M")
                plan_pe = float(pr["Cuft"]) / PE_CUFT
                rows.append({
                    "merchant": merchant, "Group": gname, "Scenario": scen,
                    "Month": mo, "snapshot_date": date.today().isoformat(),
                    "plan_onhand_pe": round(plan_pe, 0),
                    "model_raw_pe": round(float(model_by_mo.get(mo, float("nan"))), 0),
                    # actual only meaningful for the current month's census
                    "actual_pe": round(actual_pe, 0) if mo_p == cur_p else None,
                    "actual_census_date": census_date if mo_p == cur_p else None,
                    "plan_vs_actual_pct": (round(plan_pe / actual_pe * 100, 1)
                                           if mo_p == cur_p and actual_pe > 0 else None),
                })

    df = pd.DataFrame(rows)
    key = ["merchant", "Group", "Scenario", "Month", "snapshot_date"]
    if OUT.exists():
        old = pd.read_excel(OUT, sheet_name="scorecard")
        df = (pd.concat([old, df], ignore_index=True)
                .drop_duplicates(subset=key, keep="last"))
    with pd.ExcelWriter(OUT, engine="openpyxl", mode="w") as xw:
        df.to_excel(xw, sheet_name="scorecard", index=False)
    print(f"wrote {OUT.name}: {len(df)} rows total")

    cur = df[(df["snapshot_date"] == date.today().isoformat())
             & df["actual_pe"].notna() & (df["Scenario"] == "BASE")]
    if len(cur):
        print(f"\ncurrent-month reconciliation (BASE, census {census_date}):")
        for _, r in cur.iterrows():
            print(f"  {r['merchant']} {r['Group']}: plan {r['plan_onhand_pe']:>8,.0f} PE "
                  f"vs actual {r['actual_pe']:>8,.0f} PE  ({r['plan_vs_actual_pct']:.0f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
