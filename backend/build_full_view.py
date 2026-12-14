"""
backend/build_full_view.py

Builds data/network_full_view.xlsx — one consolidated workbook joining:
  1. fallback.xlsx universe sheet  (DB: WMS + Weekly Scorecard + FC Building Info)
  2. data/site_forecast.json + Site Plan.xlsx  (capacity plan + status)
  3. data/gastank_v2.xlsx  (current occupancy + 8-month MoM trajectory)

Produces 5 sheets:
  • site_full       — one row per airport code, every column from every source
  • region_summary  — per-region rollup with FC capability counts + monthly util%
  • trajectory      — long form (Region × Site × Month) with In/Out/Vol/util
  • diagnostics     — flagged sites (ghost inventory, phantom capacity, missing-in-source)
  • readme          — provenance + column glossary

Run from project root:  python -m backend.build_full_view
"""
from __future__ import annotations
import json
import datetime as _dt
from pathlib import Path

import pandas as pd

ROOT     = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data"

TODAY  = pd.Timestamp(_dt.date.today())
MONTHS = ["Jun 2026","Jul 2026","Aug 2026","Sep 2026",
          "Oct 2026","Nov 2026","Dec 2026","Jan 2027"]


def _yes(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.lower().eq("yes")


def main(site_plan_xlsx: Path | None = None,
         data_dir: Path | None = None,
         out_path: Path | None = None) -> Path:
    DATA     = data_dir or DEFAULT_DATA
    OUT_PATH = out_path or (DATA / "network_full_view.xlsx")

    # ── 1) DB universe (already locally cached in fallback.xlsx) ──
    uv = pd.read_excel(DATA / "fallback.xlsx", sheet_name="universe")
    uv["airport_norm"] = uv["SiteCodeKey"].astype(str).str.upper().str.strip()
    uv = (uv.sort_values(["airport_norm", "FulfillmentCenterId"], na_position="last")
            .drop_duplicates("airport_norm", keep="first"))

    # ── 2) Site Plan (from site_forecast.json + raw xlsx for extra cols) ──
    with open(DATA / "site_forecast.json", encoding="utf-8") as f:  # noqa: PTH123
        sf = json.load(f)
    sp_df = pd.DataFrame(sf["sites"])
    sp_df["airport_norm"] = sp_df["airport"].astype(str).str.upper().str.strip()

    sp_xlsx = site_plan_xlsx or (DATA / "Site Plan.xlsx")
    # Sheet name and header row are located, not assumed (2026-12-14: the
    # SITE PLAN tab carries headers on row 3 -- see db.site_plan_sheet).
    import openpyxl as _ox
    from backend.db import site_plan_sheet as _sps
    _ws, _hdr = _sps(_ox.load_workbook(sp_xlsx, read_only=False, data_only=True))
    sp_raw  = pd.read_excel(sp_xlsx, sheet_name=_ws.title, header=_hdr - 1)
    sp_raw.columns = [str(c).strip() for c in sp_raw.columns]
    sp_raw.columns      = [str(c).strip() for c in sp_raw.columns]
    sp_raw["airport_norm"] = sp_raw["Airport Code"].astype(str).str.upper().str.strip()
    extra_cols = ["airport_norm","Est. CuFt SB Storage Avail.","Est. Pallet Eqvl. Storage",
                  "Virtual Site?","FTZ Site?","Merchant Specific?","Site Minimums?",
                  "Contractual End Date","New Launch Contract Need By Date"]
    # Site Plan can have multiple physical sites sharing an airport code
    # (e.g. "US West Hub 1" + "US West Hub 2" both NA-5). Sum sqft/cuft/pe;
    # keep first for status/flags so the join is 1:1 on airport_norm.
    sp_extra = sp_raw[extra_cols].groupby("airport_norm", as_index=False).agg({
        "Est. CuFt SB Storage Avail.":      "sum",
        "Est. Pallet Eqvl. Storage":        "sum",
        "Virtual Site?":                    "first",
        "FTZ Site?":                        "first",
        "Merchant Specific?":               "first",
        "Site Minimums?":                   "first",
        "Contractual End Date":             "first",
        "New Launch Contract Need By Date": "first",
    })
    if sp_df["airport_norm"].duplicated().any():
        agg = sp_df.groupby("airport_norm", as_index=False).agg({
            "sqft": "sum",
            "site_name": lambda s: " + ".join(sorted(set(s.dropna().astype(str)))),
            "region":    "first", "subregion": "first", "site_type": "first",
            "status":    "first", "open_date": "first", "close_date": "first",
            "airport":   "first", "fc_id":     "first", "notes":     "first",
        })
        sp_df = agg
    sp_full = sp_df.merge(sp_extra, on="airport_norm", how="left").rename(columns={
        "Est. CuFt SB Storage Avail.":      "sp_cuft",
        "Est. Pallet Eqvl. Storage":        "sp_pe",
        "Virtual Site?":                    "sp_virtual",
        "FTZ Site?":                        "sp_ftz",
        "Merchant Specific?":               "sp_merchant_specific",
        "Site Minimums?":                   "sp_minimums",
        "Contractual End Date":             "sp_contract_end",
        "New Launch Contract Need By Date": "sp_contract_need_by",
    })

    # ── 3) Gastank current state ──
    # Note: gastank's "Code" column collapses sub-numbered airports (e.g.
    # ONT-17 Redlands shows Code=ONT-1). Re-extract from SiteName instead so
    # the join key matches DB + Site Plan.
    import re as _re
    _CODE_RE = _re.compile(r"\b([A-Z]{2,4}-\d+[A-Z]?)\b")
    def _norm_from_sitename(name) -> str:
        if not isinstance(name, str):
            return ""
        m = _CODE_RE.search(name.upper())
        return m.group(1) if m else ""

    acu = pd.read_excel(DATA / "gastank_v2.xlsx", sheet_name="acu_per_site")
    acu["airport_norm"] = acu["SiteName"].map(_norm_from_sitename)
    gt_now = (acu[["airport_norm","SiteName","merchant_count","StoredUnits","VolumeStored","ACU"]]
              .rename(columns={"SiteName":      "gt_SiteName",
                               "merchant_count":"gt_merchants",
                               "StoredUnits":   "gt_stored_units",
                               "VolumeStored":  "gt_stored_cuft",
                               "ACU":           "gt_acu"}))
    ss  = pd.read_excel(DATA / "gastank_v2.xlsx", sheet_name="site_summary")
    ss["airport_norm"] = ss["SiteName"].map(_norm_from_sitename)
    gt_now = gt_now.merge(
        ss[["airport_norm","TotalLocations","ReachableLocations"]].drop_duplicates("airport_norm"),
        on="airport_norm", how="left")

    # ── 4) Gastank trajectory (site_mom, pivoted wide) ──
    sm = pd.read_excel(DATA / "gastank_v2.xlsx", sheet_name="site_mom")
    sm["airport_norm"] = sm["SiteName"].map(_norm_from_sitename)
    pivots = []
    for m in MONTHS:
        sub = (sm[sm["Month"] == m][["airport_norm","In Units","Out Units","Vol Cuft"]]
               .rename(columns={"In Units":f"in_{m}", "Out Units":f"out_{m}", "Vol Cuft":f"vol_{m}"}))
        pivots.append(sub.set_index("airport_norm"))
    traj = pd.concat(pivots, axis=1).reset_index()

    # ── 5) Master outer join on airport code ──
    all_codes = pd.Index(set(uv["airport_norm"]) | set(sp_full["airport_norm"]) | set(gt_now["airport_norm"]))
    master = pd.DataFrame({"airport_norm": all_codes})
    master = (master
        .merge(uv[["airport_norm","SiteCodeKey","SiteName","RegionName","FulfillmentCenterId",
                   "FulfillmentCenterTypeDesc","SC_status","BI_status","IsActive","FMS_LiveDate",
                   "FCI_LiveDate","SB_Sq_ft","Total_Sq_ft","Hub","Address","Country",
                   "WC_DG_flag","WC_Haz_flag","WC_TempControl_flag","WC_B2B_flag","GMP_GFSI_flag",
                   "CloseOrContractEndDate"]], on="airport_norm", how="left")
        .merge(sp_full[["airport_norm","site_name","region","subregion","site_type","status",
                        "sqft","sp_cuft","sp_pe","open_date","close_date",
                        "sp_virtual","sp_ftz","sp_merchant_specific","sp_minimums",
                        "sp_contract_end","sp_contract_need_by","notes"]],
               on="airport_norm", how="left")
        .merge(gt_now, on="airport_norm", how="left")
        .merge(traj,   on="airport_norm", how="left"))

    master["Region"] = master["RegionName"].fillna(master["region"])
    master["Site"]   = master["SiteName"].fillna(master["site_name"]).fillna(master["gt_SiteName"]).fillna(master["airport_norm"])

    # Current util & monthly util — coerce to float so .round() works on NaN
    sp_float = pd.to_numeric(master["sp_cuft"], errors="coerce")
    sp_float = sp_float.where(sp_float > 0)  # 0/blank → NaN to avoid divide-by-zero
    master["util_now_%"] = (pd.to_numeric(master["gt_stored_cuft"], errors="coerce")
                            / sp_float * 100).round(1)
    for m in MONTHS:
        master[f"util_{m}"] = (pd.to_numeric(master[f"vol_{m}"], errors="coerce")
                               / sp_float * 100).round(1)

    # Diagnostic flags
    master["_in_db"]    = master["SiteCodeKey"].notna()
    master["_in_plan"]  = master["site_name"].notna()
    master["_in_gt"]    = master["gt_SiteName"].notna()

    def _flag(r) -> str:
        live_gt = pd.notna(r["gt_stored_cuft"]) and r["gt_stored_cuft"] > 1000
        if r["status"] == "Closed" and live_gt:
            return "GHOST(planClosed,gtLive)"
        if r["status"] == "To be Closed" and live_gt and r["_in_plan"]:
            return "WIND_DOWN(planExit,gtLive)"
        if r["status"] in ("Existing","To be Closed") and r["_in_plan"] and (pd.isna(r["gt_stored_cuft"]) or r["gt_stored_cuft"] == 0):
            return "PHANTOM(planLive,gtEmpty)"
        if r["_in_plan"] and r["status"] != "Closed" and not r["_in_db"]:
            return "MISSING_DB(planLive,noDB)"
        if r["_in_db"] and not r["_in_plan"]:
            return "MISSING_PLAN(dbLive,noPlan)"
        return ""
    master["flag"] = master.apply(_flag, axis=1)

    # ── 6) Per-region rollup ──
    rs_rows = []
    for region, g in master.groupby("Region", dropna=False):
        if pd.isna(region):
            continue
        active = g[g["status"].isin(["Existing","To be Closed"])]
        active_cuft = int(active["sp_cuft"].fillna(0).sum())
        stored = int(g["gt_stored_cuft"].fillna(0).sum())
        rec = {
            "Region": region,
            "sites_in_db":   int(g["_in_db"].sum()),
            "sites_in_plan": int(g["_in_plan"].sum()),
            "sites_in_gt":   int(g["_in_gt"].sum()),
            "sites_existing":   int((g["status"] == "Existing").sum()),
            "sites_new_launch": int((g["status"] == "New Launch").sum()),
            "sites_to_close":   int((g["status"] == "To be Closed").sum()),
            "sites_closed":     int((g["status"] == "Closed").sum()),
            "merchants":     int(g["gt_merchants"].fillna(0).sum()),
            "stored_units":  int(g["gt_stored_units"].fillna(0).sum()),
            "stored_cuft":   stored,
            "total_locs":    int(g["TotalLocations"].fillna(0).sum()),
            "reach_locs":    int(g["ReachableLocations"].fillna(0).sum()),
            "sqft_plan":     int(g["sqft"].fillna(0).sum()),
            "cuft_plan":     int(g["sp_cuft"].fillna(0).sum()),
            "sqft_db":       int(g["SB_Sq_ft"].fillna(0).sum()),
            "active_cuft":   active_cuft,
            "util_now_%":    round(stored / active_cuft * 100, 1) if active_cuft else None,
            "fc_DG":         int(_yes(g["WC_DG_flag"]).sum()),
            "fc_Haz":        int(_yes(g["WC_Haz_flag"]).sum()),
            "fc_TempCtrl":   int(_yes(g["WC_TempControl_flag"]).sum()),
            "fc_GFSI":       int(_yes(g["GMP_GFSI_flag"]).sum()),
            "fc_B2B":        int(_yes(g["WC_B2B_flag"]).sum()),
        }
        for m in MONTHS:
            vol_m = g[f"vol_{m}"].fillna(0).sum()
            rec[f"in_{m}"]   = int(g[f"in_{m}"].fillna(0).sum())
            rec[f"out_{m}"]  = int(g[f"out_{m}"].fillna(0).sum())
            rec[f"vol_{m}"]  = int(vol_m)
            rec[f"util_{m}"] = round(vol_m / active_cuft * 100, 1) if active_cuft else None
        rs_rows.append(rec)
    rs_df = pd.DataFrame(rs_rows).sort_values("stored_cuft", ascending=False)

    # ── 7) Long-form trajectory ──
    long_rows = []
    for _, r in master.iterrows():
        for m in ["Now"] + MONTHS:
            if m == "Now":
                vol, _in, _out = r.get("gt_stored_cuft"), 0, 0
            else:
                vol, _in, _out = r.get(f"vol_{m}"), r.get(f"in_{m}"), r.get(f"out_{m}")
            if pd.isna(vol) and (pd.isna(_in) or _in == 0) and (pd.isna(_out) or _out == 0):
                continue
            sp = r.get("sp_cuft")
            long_rows.append({
                "Region":   r["Region"], "Site": r["Site"], "airport": r["airport_norm"],
                "site_type":r.get("site_type"), "status": r.get("status"),
                "Month":    m,
                "in_units":  _in  if pd.notna(_in)  else 0,
                "out_units": _out if pd.notna(_out) else 0,
                "vol_cuft":  vol  if pd.notna(vol)  else 0,
                "sp_cuft":   sp,
                "util_%":    round(vol / sp * 100, 1) if (pd.notna(vol) and pd.notna(sp) and sp > 0) else None,
            })
    long_df = pd.DataFrame(long_rows)

    # ── 8) Write workbook ──
    cols_order = [
        "airport_norm","Site","Region","subregion","FulfillmentCenterId","FulfillmentCenterTypeDesc",
        "IsActive","SC_status","BI_status","FMS_LiveDate","FCI_LiveDate","SB_Sq_ft","Total_Sq_ft",
        "Hub","Address","Country",
        "WC_DG_flag","WC_Haz_flag","WC_TempControl_flag","WC_B2B_flag","GMP_GFSI_flag",
        "CloseOrContractEndDate",
        "site_type","status","sqft","sp_cuft","sp_pe","open_date","close_date",
        "sp_virtual","sp_ftz","sp_merchant_specific","sp_minimums","sp_contract_end","sp_contract_need_by","notes",
        "gt_merchants","gt_stored_units","gt_stored_cuft","gt_acu","TotalLocations","ReachableLocations",
        "util_now_%",
        *(f"{p}_{m}" for m in MONTHS for p in ("in","out","vol","util")),
        "_in_db","_in_plan","_in_gt","flag",
    ]
    cols_order = [c for c in cols_order if c in master.columns]
    site_full  = master[cols_order].sort_values(["Region","Site"])

    diag = (master[master["flag"] != ""]
            [["airport_norm","Site","Region","status","sp_cuft","gt_stored_cuft","gt_merchants","flag","notes"]]
            .sort_values(["flag","Region","Site"]))

    readme = pd.DataFrame([
        ("Generated",        _dt.datetime.now().isoformat(timespec="seconds")),
        ("Today",            str(TODAY.date())),
        ("Sources",          "fallback.xlsx universe + Site Plan.xlsx + gastank_v2.xlsx"),
        ("Universe SQL",     "backend/queries/universe.sql (executed at last DB refresh)"),
        ("Site Plan rule",   "Red font = Closed; past close_date alone = deferred = still active"),
        ("Gastank",          "snapshot 2026-05-07, 8-month horizon Jun 2026 → Jan 2027"),
        ("Sheet site_full",  "one row per airport code; joined columns + computed util%"),
        ("Sheet region_summary", "per-region rollup with FC capability counts + monthly trajectory + util%"),
        ("Sheet trajectory", "long form: Region × Site × Month with In/Out units, Vol cuft, util%"),
        ("Sheet diagnostics","flagged sites: ghost inventory, phantom capacity, missing-in-source"),
        ("Util denominator", "sp_cuft summed over status in {Existing, To be Closed} per region"),
    ], columns=["field","value"])

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(OUT_PATH, engine="openpyxl") as xw:
        site_full.to_excel(xw, sheet_name="site_full",      index=False)
        rs_df    .to_excel(xw, sheet_name="region_summary", index=False)
        long_df  .to_excel(xw, sheet_name="trajectory",     index=False)
        diag     .to_excel(xw, sheet_name="diagnostics",    index=False)
        readme   .to_excel(xw, sheet_name="readme",         index=False)

    return OUT_PATH


if __name__ == "__main__":
    p = main()
    print(f"Wrote {p}")
