"""Post-process merchant_mom: add a PE column (sum of loc_count × PE_factor
per location type), and audit Now-row mismatch vs user_breakdown reality.

PE_factor table (from dim_packagetype.PEConversionFactor — the DIVISOR; PE per
location = 1 / factor):
  Bin           = 1/36     = 0.028
  Pallette      = 1.0
  Shelf         = 1/10.5   = 0.095
  HalfPallet    = 0.5
  DoublePallet  = 2.0
  RingBin       = 0.028
  ShoeShelf     = 0.095
  TallPallet    = 2.0  (estimated — dim has 0)
  BulkPallet    = 4.0  (estimated — dim has 0)
  DrawerBinS    = 0.028 (estimated)
  DrawerBinL    = 0.028 (estimated)

Writes data/gastank_v2_2026-06-08_v3_pe.xlsx (with PE col) and prints the
top-10 sites where Now-row PE != user_breakdown PE so we can chase the gap.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
SRC  = DATA / "gastank_v2_2026-06-08_v3.xlsx"
DST  = DATA / "gastank_v2_2026-06-08_v3_pe.xlsx"

PE_FACTOR = {
    "N/A":          0.0,
    "Bin":          1/36.0,
    "Pallette":     1.0,
    "Shelf":        1/10.5,
    "HalfPallet":   0.5,
    "DoublePallet": 2.0,
    "RingBin":      1/36.0,
    "ShoeShelf":    1/10.5,
    "TallPallet":   2.0,
    "BulkPallet":   4.0,
    "DrawerBinS":   1/36.0,
    "DrawerBinL":   1/36.0,
}

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"Loading {SRC.name} (this takes ~30-60s)...", flush=True)
xl_src = _open(SRC)
sheets = {sn: pd.read_excel(xl_src, sheet_name=sn) for sn in xl_src.sheet_names}

mm = sheets["merchant_mom"]
print(f"merchant_mom: {len(mm):,} rows, cols: {list(mm.columns)[:25]}", flush=True)

# Compute PE column
loc_cols = [c for c in PE_FACTOR if c in mm.columns]
print(f"\nLocation-type columns in sheet: {loc_cols}", flush=True)
pe_series = pd.Series(0.0, index=mm.index)
for c in loc_cols:
    factor = PE_FACTOR[c]
    pe_series = pe_series + mm[c].fillna(0).astype(float) * factor
mm.insert(mm.columns.get_loc("Vol Cuft") + 1, "PE", pe_series.round(1))
sheets["merchant_mom"] = mm
print(f"Added PE column. Sample values:", flush=True)
print(mm[["SiteName","UserId","CompanyName","Month","Vol Cuft","PE"] + [c for c in loc_cols if c != "N/A"]].head(15).to_string(index=False), flush=True)

# Also add PE to the `export` sheet's current_<Type> columns
if "export" in sheets:
    ex = sheets["export"]
    cur_cols = [f"current_{t}" for t in PE_FACTOR if f"current_{t}" in ex.columns]
    print(f"\nExport sheet current_* cols: {cur_cols}", flush=True)
    cur_pe = pd.Series(0.0, index=ex.index)
    for c in cur_cols:
        type_name = c.replace("current_", "")
        factor = PE_FACTOR.get(type_name, 1.0)
        cur_pe = cur_pe + ex[c].fillna(0).astype(float) * factor
    ex.insert(ex.columns.get_loc("VolumeStored") + 1, "Current_PE", cur_pe.round(1))
    sheets["export"] = ex

# Audit: compare merchant_mom "Now" row PE to actual user_breakdown reality
print(f"\n{'='*100}")
print(f"Auditing Now-row PE vs user_breakdown reality (top mismatches)")
print(f"{'='*100}")
fb_xl = _open(DATA / "fallback.xlsx")
ub = pd.read_excel(fb_xl, sheet_name="user_breakdown")
ub["weekstart"] = pd.to_datetime(ub["weekstart"])
latest = ub.groupby("SiteName")["weekstart"].max().reset_index()
latest.columns = ["SiteName","_latest_w"]
ub = ub.merge(latest, on="SiteName")
ub = ub[ub["weekstart"] == ub["_latest_w"]]

# user_breakdown TypeId → TypeName mapping
TYPEID_TO_NAME = {1:"Bin", 2:"Pallette", 3:"Shelf", 4:"HalfPallet", 5:"DoublePallet",
                  6:"RingBin", 7:"ShoeShelf", 8:"TallPallet", 9:"BulkPallet"}
ub["TypeName"] = ub["TypeId"].map(TYPEID_TO_NAME).fillna("N/A")
ub["pe_factor"] = ub["TypeName"].map(PE_FACTOR).fillna(0)
ub["pe_loc"] = ub["loc_count"] * ub["pe_factor"]

# Per (site, user) PE per user_breakdown reality
ub_pe = ub.groupby(["SiteName","UserId"]).agg(
    real_PE=("pe_loc", "sum"),
    real_locs=("loc_count", "sum"),
).reset_index()

# Per (site, user) PE per merchant_mom "Now"
mm_now = mm[mm["Month"] == "Now"][["SiteName","UserId","PE","Vol Cuft"]].copy()
mm_now.columns = ["SiteName","UserId","mm_PE","mm_Vol_Cuft"]

# Site-level rollup
site_real = ub_pe.groupby("SiteName")["real_PE"].sum().reset_index()
site_real.columns = ["SiteName","real_PE_site"]
site_mm = mm_now.groupby("SiteName")["mm_PE"].sum().reset_index()
site_mm.columns = ["SiteName","mm_PE_site"]

site_audit = site_real.merge(site_mm, on="SiteName", how="outer").fillna(0)
site_audit["delta_PE"] = site_audit["mm_PE_site"] - site_audit["real_PE_site"]
site_audit["ratio"] = site_audit["mm_PE_site"] / site_audit["real_PE_site"].replace(0, pd.NA)

print(f"\nTop 15 sites by ABS delta (merchant_mom Now PE vs user_breakdown reality):")
top = site_audit.reindex(site_audit["delta_PE"].abs().sort_values(ascending=False).index).head(15)
print(top.to_string(index=False, formatters={
    "real_PE_site": "{:,.0f}".format,
    "mm_PE_site":   "{:,.0f}".format,
    "delta_PE":     "{:+,.0f}".format,
    "ratio":        "{:.2f}x".format,
}))

# Write the new xlsx
print(f"\nWriting {DST.name}...", flush=True)
with pd.ExcelWriter(DST, engine="openpyxl") as xw:
    for sn, df in sheets.items():
        df.to_excel(xw, sheet_name=sn[:31], index=False)
print(f"Done: {DST}  ({DST.stat().st_size/1024/1024:.1f} MB)", flush=True)
