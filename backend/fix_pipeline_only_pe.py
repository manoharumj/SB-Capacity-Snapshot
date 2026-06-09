"""Quick fix for the gastank V3 pipeline_only PE inflation bug.

For every row in merchant_mom and export where bucket == 'pipeline_only',
- Keep Pallette as-is (the canonical pallet count from Exp_Pallet_Locs)
- Zero out HalfPallet, DoublePallet, TallPallet, BulkPallet (these were
  duplicated copies of Exp_Pallet_Locs in the buggy seeding loop)
- Zero out RingBin, DrawerBinS, DrawerBinL (duplicates of Exp_Bin_Locs)
- Zero out ShoeShelf (duplicate of Exp_Shelf_Locs)
- Also zero Bin and Shelf (Exp_Bin_Locs/Exp_Shelf_Locs are unreliable for
  pipeline merchants — they only commit to Pallet count + SPM/SKU)
- Recompute PE column

Outputs data/gastank_v2_2026-06-08_v3_pe_fixed.xlsx
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
SRC  = DATA / "gastank_v2_2026-06-08_v3_pe.xlsx"
DST  = DATA / "gastank_v2_2026-06-08_v3_pe_fixed.xlsx"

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
# Types to ZERO for pipeline_only rows (everything except Pallette)
PIPELINE_ZERO_TYPES = [t for t in PE_FACTOR if t != "Pallette"]
LOC_TYPES = list(PE_FACTOR.keys())

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"Loading {SRC.name}...", flush=True)
xl_src = _open(SRC)
sheets = {sn: pd.read_excel(xl_src, sheet_name=sn) for sn in xl_src.sheet_names}

# ── merchant_mom ──
mm = sheets["merchant_mom"]
pipe_mask = mm["bucket"] == "pipeline_only"
n_pipe_rows = pipe_mask.sum()
n_pipe_merchants = mm[pipe_mask]["UserId"].nunique()
print(f"merchant_mom: {len(mm):,} rows total, {n_pipe_rows:,} pipeline_only rows ({n_pipe_merchants} merchants)", flush=True)

# Show worst offenders BEFORE fix (Now row, sorted by PE)
print(f"\nBEFORE fix — top 10 pipeline_only by Now PE:")
before = mm[pipe_mask & (mm["Month"] == "Now")][["CompanyName","SiteName","Pallette","PE"] + [c for c in ["HalfPallet","DoublePallet","TallPallet","BulkPallet"] if c in mm.columns]]
print(before.sort_values("PE", ascending=False).head(10).to_string(index=False))

# Zero non-Pallette types for pipeline_only rows
for t in PIPELINE_ZERO_TYPES:
    if t in mm.columns:
        mm.loc[pipe_mask, t] = 0.0
    delta_col = f"Δ {t}"
    if delta_col in mm.columns:
        mm.loc[pipe_mask, delta_col] = 0.0

# Recompute PE for pipeline_only rows (sum of loc * factor across all types)
def _recompute_pe(row):
    return sum(float(row.get(t, 0) or 0) * PE_FACTOR.get(t, 0) for t in LOC_TYPES)
mm.loc[pipe_mask, "PE"] = mm[pipe_mask].apply(_recompute_pe, axis=1).round(1)
sheets["merchant_mom"] = mm

print(f"\nAFTER fix — top 10 pipeline_only by Now PE:")
after = mm[pipe_mask & (mm["Month"] == "Now")][["CompanyName","SiteName","Pallette","PE"]]
print(after.sort_values("PE", ascending=False).head(10).to_string(index=False))

# Total impact
before_total = before["PE"].sum()
after_total = after["PE"].sum()
print(f"\nTotal pipeline_only Now PE: {before_total:,.0f} → {after_total:,.0f}  (Δ {after_total - before_total:+,.0f})")

# ── export sheet (also has current_<Type> columns) ──
if "export" in sheets:
    ex = sheets["export"]
    if "bucket" in ex.columns:
        ex_pipe = ex["bucket"] == "pipeline_only"
        for t in PIPELINE_ZERO_TYPES:
            col = f"current_{t}"
            if col in ex.columns:
                ex.loc[ex_pipe, col] = 0.0
        # Also fix In Units / Out Units columns where they exist? They're computed
        # downstream, so leave those alone — only fix the current_<Type> seed.
        # Recompute Current_PE
        cur_cols = [c for c in ex.columns if c.startswith("current_")]
        cur_pe = pd.Series(0.0, index=ex.index)
        for c in cur_cols:
            type_name = c.replace("current_", "")
            cur_pe = cur_pe + ex[c].fillna(0).astype(float) * PE_FACTOR.get(type_name, 1.0)
        ex["Current_PE"] = cur_pe.round(1)
        sheets["export"] = ex

# Write
print(f"\nWriting {DST.name}...", flush=True)
with pd.ExcelWriter(DST, engine="openpyxl") as xw:
    for sn, df in sheets.items():
        df.to_excel(xw, sheet_name=sn[:31], index=False)
print(f"Done: {DST}  ({DST.stat().st_size/1024/1024:.1f} MB)", flush=True)
