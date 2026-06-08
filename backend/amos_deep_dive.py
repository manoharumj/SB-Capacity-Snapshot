"""Everything we know about AMOS SWEETS INC. — single comprehensive xlsx
plus a console summary. Pulls from every layer of the fallback + gastank V2."""
import sys, shutil
# Force UTF-8 stdout so column names with Δ etc. don't crash on Windows
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
from datetime import date

import pandas as pd
import numpy as np

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
PE   = 60.0

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp") / p.name
        tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

# ── 1) Hardcode AMOS UserId (370145 = "AMOS SWEETS INC.", the real one with ~25K PE) ──
# There are 3 AMOS-named UserIds in merchant_dim; only 370145 has the actual
# ONT-11 + ABE-5 footprint. 391236 ("AMOS SWEETS INC" no period) is a stub
# with 15 PE; 379992 ("AMOS") is essentially empty.
print("=" * 70)
print("STEP 1: Confirm AMOS UserId in merchant_dim")
print("=" * 70)
UID  = 370145
xl   = _open(DATA / "fallback.xlsx")
md   = pd.read_excel(xl, sheet_name="merchant_dim")
amos = md[md["UserId"] == UID]
print(amos.to_string(index=False))
if len(amos) == 0:
    print(f"ERROR: UserId {UID} not in merchant_dim")
    sys.exit(1)
NAME = amos.iloc[0]["CompanyName"]
print(f"\n>> Using UserId={UID}  CompanyName={NAME!r}\n")

# ── 2) Current state from user_breakdown ──
print("=" * 70)
print(f"STEP 2: Current inventory (user_breakdown, latest week)")
print("=" * 70)
ub = pd.read_excel(xl, sheet_name="user_breakdown")
ub["weekstart"] = pd.to_datetime(ub["weekstart"])
ub_a = ub[ub["UserId"] == UID].copy()
print(f"rows: {len(ub_a)}, weeks: {ub_a['weekstart'].nunique()} ({ub_a['weekstart'].min().date()} -> {ub_a['weekstart'].max().date()})")
latest_w = ub_a["weekstart"].max()
cur = ub_a[ub_a["weekstart"] == latest_w].copy()
# By site (sum across TypeIds)
cur_by_site = (cur.groupby("SiteName").agg(
    cube=("Product_cube_stored","sum"),
    units=("units_stored","sum"),
    locs=("loc_count","sum"),
    types=("TypeId","nunique"),
).reset_index())
cur_by_site["PE"] = cur_by_site["cube"] / PE
cur_by_site["ACU"] = cur_by_site["cube"] / cur_by_site["units"].replace(0, np.nan)
cur_by_site = cur_by_site.sort_values("cube", ascending=False)
print(f"\nCurrent occupancy at {latest_w.date()} per site:")
print(cur_by_site.to_string(index=False, formatters={
    "cube": "{:,.0f}".format, "units": "{:,.0f}".format,
    "PE": "{:,.0f}".format, "ACU": "{:.2f}".format,
}))
total_PE = cur_by_site["PE"].sum()
total_cube = cur_by_site["cube"].sum()
total_units = cur_by_site["units"].sum()
print(f"\nTotal current: {total_cube:,.0f} cu ft = {total_PE:,.0f} PE across {len(cur_by_site)} sites")
print(f"Blended ACU:   {total_cube/max(total_units,1):.2f} cu ft/unit")

# Per-(site, TypeId) breakdown
cur_by_site_type = cur.groupby(["SiteName","TypeId"]).agg(
    cube=("Product_cube_stored","sum"),
    units=("units_stored","sum"),
    locs=("loc_count","sum"),
).reset_index().sort_values(["SiteName","TypeId"])

# ── 3) Historical inventory trajectory (user_breakdown 14d daily) ──
print("\n" + "=" * 70)
print("STEP 3: Recent inventory trajectory (last 14 days, daily)")
print("=" * 70)
ub_a["snapshot"] = ub_a["weekstart"]
traj = ub_a.groupby(["snapshot","SiteName"])["Product_cube_stored"].sum().reset_index()
traj["PE"] = traj["Product_cube_stored"] / PE
pivot = traj.pivot_table(index="snapshot", columns="SiteName", values="PE", fill_value=0).round(0)
print(f"\nDaily PE per site (last 14 days):")
print(pivot.to_string())

# ── 4) Inbound WRO actuals ──
print("\n" + "=" * 70)
print("STEP 4: Inbound WRO actuals (open + last 90 days)")
print("=" * 70)
wro = pd.read_excel(xl, sheet_name="inbound_wro")
wro["Date"] = pd.to_datetime(wro["Date"])
wro_a = wro[wro["UserId"] == UID].copy()
wro_a = wro_a.sort_values("Date")
print(f"rows: {len(wro_a)}, dates: {wro_a['Date'].min().date() if len(wro_a) else 'n/a'} -> {wro_a['Date'].max().date() if len(wro_a) else 'n/a'}")
if len(wro_a):
    print(f"\nWRO per (site, month):")
    wro_a["month"] = wro_a["Date"].dt.to_period("M").dt.to_timestamp()
    wro_pvt = wro_a.groupby(["month","SiteName"]).agg(
        cube=("Inbound_Cube","sum"),
        units=("Inbound_Units","sum"),
        wro_count=("Date","count"),
    ).reset_index()
    wro_pvt["PE"] = wro_pvt["cube"] / PE
    print(wro_pvt.to_string(index=False, formatters={
        "cube":"{:,.0f}".format, "units":"{:,.0f}".format, "PE":"{:,.0f}".format,
    }))

# ── 5) Historical inbound (12 months) ──
print("\n" + "=" * 70)
print("STEP 5: Historical inbound (last 12 months, hist_inbound sheet)")
print("=" * 70)
hi = pd.read_excel(xl, sheet_name="hist_inbound")
hi["MonthStart"] = pd.to_datetime(hi["MonthStart"])
hi_a = hi[hi["UserId"] == UID].copy().sort_values(["SiteName","MonthStart"])
print(f"rows: {len(hi_a)}")
if len(hi_a):
    hi_pvt = hi_a.pivot_table(index="MonthStart", columns="SiteName",
                              values="Inbound_Units", fill_value=0).round(0)
    print("\nMonthly Inbound_Units per site:")
    print(hi_pvt.to_string())

# ── 6) Historical outbound (12 months) ──
print("\n" + "=" * 70)
print("STEP 6: Historical outbound (last 12 months, hist_outbound sheet)")
print("=" * 70)
ho = pd.read_excel(xl, sheet_name="hist_outbound")
ho["MonthStart"] = pd.to_datetime(ho["MonthStart"])
ho_a = ho[ho["UserId"] == UID].copy().sort_values(["SiteName","MonthStart"])
print(f"rows: {len(ho_a)}")
if len(ho_a):
    ho_pvt = ho_a.pivot_table(index="MonthStart", columns="SiteName",
                              values="Outbound_Units", fill_value=0).round(0)
    print("\nMonthly Outbound_Units per site:")
    print(ho_pvt.to_string())
    # Trailing 3-mo average
    latest_3 = sorted(ho_a["MonthStart"].unique())[-3:]
    ho_3 = ho_a[ho_a["MonthStart"].isin(latest_3)]
    ho_3_avg = ho_3.groupby("SiteName")["Outbound_Units"].sum() / 3
    print(f"\nTrailing 3-month avg outbound units (used as forecast fallback):")
    for s, v in ho_3_avg.sort_values(ascending=False).items():
        print(f"  {s:<35s} {v:>10,.0f} units/mo")

# ── 7) Outbound Forecast (unit_forecast_merchant) ──
print("\n" + "=" * 70)
print("STEP 7: Outbound Forecast (Analytics DB, unit_forecast_merchant)")
print("=" * 70)
uf = pd.read_excel(xl, sheet_name="unit_forecast_merchant")
uf["Date"] = pd.to_datetime(uf["Date"])
uf_a = uf[uf["UserID"] == UID].copy()
print(f"rows: {len(uf_a)}")
if len(uf_a):
    uf_a["Month"] = uf_a["Date"].dt.to_period("M").dt.to_timestamp()
    # Map FC_Id -> SiteName via WRO
    fc_to_site = wro[["FulfillmentCenterId","SiteName"]].drop_duplicates()
    uf_a = uf_a.merge(fc_to_site, left_on="FC_Id", right_on="FulfillmentCenterId", how="left")
    uf_m = uf_a.groupby(["FC_Id","SiteName","Month"]).agg(
        actual_b2b=("Actual_B2B_Units","sum"),
        actual_d2c=("Actual_D2C_Units","sum"),
        fcast_b2b=("Forecasted_B2B_Units","sum"),
        fcast_d2c=("Forecasted_D2C_Units","sum"),
        total_actual=("Total_Actual_Units","sum"),
        total_fcast=("Total_Forecasted_Units","sum"),
    ).reset_index()
    print("\nPer (site, month):")
    print(uf_m.to_string(index=False, formatters={
        c:"{:,.0f}".format for c in ["actual_b2b","actual_d2c","fcast_b2b","fcast_d2c","total_actual","total_fcast"]
    }))

# ── 8) Pipeline (merchant_pipeline) ──
print("\n" + "=" * 70)
print("STEP 8: Merchant Pipeline (SF + JIRA)")
print("=" * 70)
mp = pd.read_excel(xl, sheet_name="merchant_pipeline")
mp_a = mp[mp["UserId"] == UID].copy()
print(f"rows: {len(mp_a)}")
if len(mp_a):
    mp_a["expected_arrival"] = pd.to_datetime(mp_a["expected_arrival"], errors="coerce")
    mp_a["accessdate"]       = pd.to_datetime(mp_a["accessdate"], errors="coerce")
    cols = ["SiteName","expected_arrival","accessdate","stage","sf_record_type",
            "EstimatedCube","PEs","SKUs","Exp_Pallet_Locs","is_B2B","needs_kitting",
            "pipeline_freshness","access_age_bucket","merchant_type","IMName","AEName"]
    keep = [c for c in cols if c in mp_a.columns]
    print(mp_a[keep].sort_values("expected_arrival").to_string(index=False))

# ── 9) Gastank V2 projection ──
print("\n" + "=" * 70)
print("STEP 9: Gastank V2 projection (just-built snapshot)")
print("=" * 70)
gt_path = DATA / f"gastank_v2_{date.today().isoformat()}.xlsx"
if not gt_path.exists():
    # fall back to canonical
    gt_path = DATA / "gastank_v2.xlsx"
gt_xl = _open(gt_path)
print(f"Reading: {gt_path.name}")
print(f"sheets: {gt_xl.sheet_names}")
# merchant_mom has per (site, UserId, month) projection
if "merchant_mom" in gt_xl.sheet_names:
    mm = pd.read_excel(gt_xl, sheet_name="merchant_mom")
    mm_a = mm[mm["UserId"] == UID].copy()
    print(f"\nmerchant_mom rows for AMOS: {len(mm_a)}")
    if len(mm_a):
        print(mm_a.to_string(index=False))
# export sheet has the full bucket assignment + bridge
if "export" in gt_xl.sheet_names:
    ex = pd.read_excel(gt_xl, sheet_name="export")
    ex_a = ex[ex["UserId"] == UID].copy()
    print(f"\n--- export sheet rows for AMOS: {len(ex_a)} ---")
    if len(ex_a):
        keep = [c for c in ex_a.columns if any(k in str(c).lower() for k in [
            "site","userid","companyname","bucket","acu","stored","pipeline","tenure"
        ]) or any(m in str(c) for m in ["2026","2027","Jul","Aug","Sep","Oct","Nov","Dec","Jan","Feb"])]
        print(ex_a[keep].to_string(index=False))

# ── 10) Save everything to one xlsx ──
print("\n" + "=" * 70)
print("STEP 10: Writing comprehensive xlsx")
print("=" * 70)
out_path = DATA / f"amos_deep_dive_{date.today().isoformat()}.xlsx"
sheets_to_write = {}
sheets_to_write["amos_summary"] = pd.DataFrame([
    {"key":"UserId","value":UID},
    {"key":"CompanyName","value":NAME},
    {"key":"current_PE","value":round(total_PE,0)},
    {"key":"current_cube_cuft","value":round(total_cube,0)},
    {"key":"current_units","value":int(total_units)},
    {"key":"blended_ACU_cuft_per_unit","value":round(total_cube/max(total_units,1),2)},
    {"key":"num_sites","value":len(cur_by_site)},
    {"key":"snapshot_date","value":str(latest_w.date())},
])
sheets_to_write["current_per_site"]      = cur_by_site
sheets_to_write["current_per_site_type"] = cur_by_site_type
sheets_to_write["inventory_trajectory_14d"] = traj
sheets_to_write["wro_inbound"]           = wro_a if len(wro_a) else pd.DataFrame()
sheets_to_write["hist_inbound_12mo"]     = hi_a
sheets_to_write["hist_outbound_12mo"]    = ho_a
sheets_to_write["forecast_outbound"]     = uf_m if len(uf_a) else pd.DataFrame()
sheets_to_write["pipeline"]              = mp_a if len(mp_a) else pd.DataFrame()
if "merchant_mom" in gt_xl.sheet_names and len(mm_a):
    sheets_to_write["gastank_merchant_mom"]  = mm_a
if "export" in gt_xl.sheet_names and len(ex_a):
    sheets_to_write["gastank_export"]    = ex_a

# Write
with pd.ExcelWriter(out_path, engine="openpyxl") as xw:
    for sn, df in sheets_to_write.items():
        if df is None or df.empty:
            pd.DataFrame([{"note": f"no rows for {sn}"}]).to_excel(xw, sheet_name=sn, index=False)
        else:
            df.to_excel(xw, sheet_name=sn[:31], index=False)
print(f"\nWritten: {out_path}")
print(f"Sheets: {list(sheets_to_write.keys())}")
print(f"Size: {out_path.stat().st_size/1024:,.0f} KB")
