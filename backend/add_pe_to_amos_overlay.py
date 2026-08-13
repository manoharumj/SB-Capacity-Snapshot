"""Post-process the AMOS overlay xlsx: add PE + Δ PE columns to merchant_mom
(and Current_PE on the export sheet). Also fix the pipeline_only inflation
(zero non-Pallette types for pipeline_only rows) in one pass.

In:  data/gastank_v2_2026-06-09_amos_all_sites.xlsx
Out: data/gastank_v2_2026-06-09_amos_all_sites_pe.xlsx
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
_TODAY = pd.Timestamp.today().date().isoformat()
SRC  = DATA / f"gastank_v2_{_TODAY}_amos_all_sites.xlsx"
DST  = DATA / f"gastank_v2_{_TODAY}_amos_all_sites_pe.xlsx"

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
PIPELINE_ZERO_TYPES = [t for t in PE_FACTOR if t != "Pallette"]
LOC_TYPES = list(PE_FACTOR.keys())

from backend.gastank_window import month_labels, describe
# Derived from GASTANK_TODAY, not hardcoded — a literal list silently reindexes
# to all-zero columns the moment the pin rolls. See backend/gastank_window.py.
MONTH_ORDER = month_labels()
print(describe(), flush=True)

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"Loading {SRC.name}...", flush=True)
xl = _open(SRC)
sheets = {sn: pd.read_excel(xl, sheet_name=sn) for sn in xl.sheet_names}

# ── merchant_mom ──
mm = sheets["merchant_mom"]
print(f"merchant_mom: {len(mm):,} rows", flush=True)

# Fix pipeline_only inflation first
pipe_mask = mm["bucket"] == "pipeline_only"
print(f"Fixing {pipe_mask.sum():,} pipeline_only rows (zeroing non-Pallette types)...", flush=True)
for t in PIPELINE_ZERO_TYPES:
    if t in mm.columns:
        mm.loc[pipe_mask, t] = 0.0
    delta_col = f"Δ {t}"
    if delta_col in mm.columns:
        mm.loc[pipe_mask, delta_col] = 0.0

# Compute PE column
loc_cols_present = [c for c in PE_FACTOR if c in mm.columns]
print(f"Loc-type cols present: {loc_cols_present}", flush=True)
pe_series = pd.Series(0.0, index=mm.index)
for c in loc_cols_present:
    pe_series = pe_series + mm[c].fillna(0).astype(float) * PE_FACTOR[c]
# Insert PE just after Vol Cuft
insert_at = mm.columns.get_loc("Vol Cuft") + 1 if "Vol Cuft" in mm.columns else len(mm.columns)
mm.insert(insert_at, "PE", pe_series.round(1))

# Compute Δ PE (MoM delta within each (UserId, SiteName) group, ordered by MONTH_ORDER)
print("Computing Δ PE (MoM)...", flush=True)
mm["_month_order"] = mm["Month"].map({m: i for i, m in enumerate(MONTH_ORDER)})
mm = mm.sort_values(["UserId", "SiteName", "_month_order"]).reset_index(drop=True)
mm["Δ PE"] = mm.groupby(["UserId", "SiteName"])["PE"].diff().fillna(0).round(1)
mm = mm.drop(columns="_month_order")
# Move Δ PE next to PE
cols = list(mm.columns)
cols.remove("Δ PE")
cols.insert(cols.index("PE") + 1, "Δ PE")
mm = mm[cols]

sheets["merchant_mom"] = mm

# Show AMOS summary as a sanity check
print(f"\n=== AMOS (370145) PE summary per site ===")
amos = mm[mm["UserId"] == 370145].copy()
piv = amos.pivot_table(index="SiteName", columns="Month", values="PE", fill_value=0)
piv = piv.reindex(columns=[m for m in MONTH_ORDER if m in piv.columns])
print(piv.to_string(float_format=lambda x: f"{x:,.0f}"))

print(f"\n=== AMOS Δ PE (MoM growth) ===")
piv_d = amos.pivot_table(index="SiteName", columns="Month", values="Δ PE", fill_value=0)
piv_d = piv_d.reindex(columns=[m for m in MONTH_ORDER if m in piv_d.columns])
print(piv_d.to_string(float_format=lambda x: f"{x:+,.0f}"))

# ── export sheet ──
if "export" in sheets:
    ex = sheets["export"]
    if "bucket" in ex.columns:
        ex_pipe = ex["bucket"] == "pipeline_only"
        for t in PIPELINE_ZERO_TYPES:
            col = f"current_{t}"
            if col in ex.columns:
                ex.loc[ex_pipe, col] = 0.0
    # Recompute Current_PE
    cur_cols = [c for c in ex.columns if c.startswith("current_")]
    if cur_cols:
        cur_pe = pd.Series(0.0, index=ex.index)
        for c in cur_cols:
            type_name = c.replace("current_", "")
            cur_pe = cur_pe + ex[c].fillna(0).astype(float) * PE_FACTOR.get(type_name, 1.0)
        if "Current_PE" in ex.columns:
            ex["Current_PE"] = cur_pe.round(1)
        else:
            insert_at = ex.columns.get_loc("VolumeStored") + 1 if "VolumeStored" in ex.columns else len(ex.columns)
            ex.insert(insert_at, "Current_PE", cur_pe.round(1))
        sheets["export"] = ex

# Write
print(f"\nWriting {DST.name}...", flush=True)
with pd.ExcelWriter(DST, engine="openpyxl") as xw:
    for sn, df in sheets.items():
        df.to_excel(xw, sheet_name=sn[:31], index=False)
print(f"Done: {DST}  ({DST.stat().st_size/1024/1024:.1f} MB)", flush=True)
