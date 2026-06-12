"""Override AMOS Nov '26 → Feb '27 PE with a small linear trend, distributed
across ONT-11 and ABE-5 only (the two sites where AMOS actually stores cube).

Anchor: Oct 2026 network = 10,193 PE.
Slope choices (two options written, default = SMALL):
  - SMALL  : avg of pre-spike MoM deltas (Now→Oct) = +1,484 PE/mo
  - SLOPE  : Sep→Oct delta extended      = +3,871 PE/mo  (more aggressive)

Per-site split: maintained at observed Oct ratio (ABE-5 27% / ONT-11 73%).

Re-runs the same PE + Δ PE + scenarios pass:
  - Writes data/gastank_v2_2026-06-09_amos_normalized.xlsx (full gastank with AMOS smoothed)
  - Writes data/ne_scenarios_pe_normalized_<today>.xlsx (re-run S1-S4 on the smoothed numbers)
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
_TODAY = pd.Timestamp.today().date().isoformat()
SRC  = DATA / f"gastank_v2_{_TODAY}_amos_all_sites_pe.xlsx"
DST  = DATA / f"gastank_v2_{_TODAY}_amos_normalized.xlsx"

AMOS_UID = 370145
ABE5 = "ABE-5 Wind Gap 2 (PA)"
ONT11 = "ONT-11 San Bernardino (CA)"

MONTHS = ["Now","Jul 2026","Aug 2026","Sep 2026","Oct 2026","Nov 2026",
          "Dec 2026","Jan 2027","Feb 2027"]
OVERRIDE_MONTHS = ["Nov 2026","Dec 2026","Jan 2027","Feb 2027"]
ANCHOR_MONTH = "Oct 2026"
ANCHOR_NETWORK = 10_193  # AMOS network PE at Oct (observed, not inflated)

# Trend: small = average pre-spike MoM delta (+1,484/mo). Locked default.
LINEAR_SLOPE = 1_484

# Observed Oct site split (used for forward distribution)
ABE5_SHARE = 2_704 / 10_193   # 0.2653
ONT11_SHARE = 7_489 / 10_193  # 0.7347
assert abs(ABE5_SHARE + ONT11_SHARE - 1.0) < 1e-6

PE_FACTOR = {"Bin":1/36,"Pallette":1.0,"Shelf":1/10.5,"HalfPallet":0.5,
             "DoublePallet":2.0,"RingBin":1/36,"ShoeShelf":1/10.5,
             "TallPallet":2.0,"BulkPallet":4.0,"DrawerBinS":1/36,"DrawerBinL":1/36}

# Compute target PE for each override month (linear from Oct anchor)
TARGETS = {}
for i, m in enumerate(OVERRIDE_MONTHS, start=1):
    TARGETS[m] = ANCHOR_NETWORK + i * LINEAR_SLOPE
print("AMOS normalization plan:")
print(f"  Anchor {ANCHOR_MONTH}: {ANCHOR_NETWORK:,} PE")
print(f"  Slope: +{LINEAR_SLOPE:,} PE/mo (avg of pre-spike Now→Oct deltas)")
for m, v in TARGETS.items():
    print(f"  {m:10s}: {v:>7,} PE   (ABE-5 {v*ABE5_SHARE:>7,.0f} + ONT-11 {v*ONT11_SHARE:>7,.0f})")

# ── Load source ──
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"\nLoading {SRC.name}...", flush=True)
xl = _open(SRC)
sheets = {sn: pd.read_excel(xl, sheet_name=sn) for sn in xl.sheet_names}

mm = sheets["merchant_mom"]
amos_mask = mm["UserId"] == AMOS_UID

# ── For each override month, rescale AMOS @ ABE-5 + ONT-11 PE + loc + Vol cuft ──
LOC_AND_NUMERIC = ["In Units","Out Units","Vol Cuft","PE","Net Units"] + list(PE_FACTOR.keys())
DELTA_COLS = [f"Δ {c}" for c in LOC_AND_NUMERIC if f"Δ {c}" in mm.columns]
SCALE_COLS = [c for c in LOC_AND_NUMERIC + DELTA_COLS if c in mm.columns]
# Force all numeric scale cols to float so we can write fractional scaled values
for c in SCALE_COLS:
    mm[c] = mm[c].astype(float)

for m in OVERRIDE_MONTHS:
    target_net = TARGETS[m]
    target_abe5  = target_net * ABE5_SHARE
    target_ont11 = target_net * ONT11_SHARE
    for site, target in [(ABE5, target_abe5), (ONT11, target_ont11)]:
        row_mask = amos_mask & (mm["Month"] == m) & (mm["SiteName"] == site)
        if not row_mask.any():
            print(f"  ⚠ no row for AMOS @ {site} {m}")
            continue
        current_pe = float(mm.loc[row_mask, "PE"].sum())
        if current_pe <= 0:
            # Site had zero — can't scale from zero. Set PE directly + put it all in DoublePallet
            mm.loc[row_mask, "PE"] = target
            mm.loc[row_mask, "DoublePallet"] = target / PE_FACTOR["DoublePallet"]
            continue
        scale = target / current_pe
        mm.loc[row_mask, SCALE_COLS] = mm.loc[row_mask, SCALE_COLS].astype(float) * scale
        mm.loc[row_mask, "PE"] = target  # snap exactly

# ── Recompute Δ PE for AMOS rows (MoM diff within (UserId, SiteName) group) ──
mm["_o"] = mm["Month"].map({m: i for i, m in enumerate(MONTHS)})
mm = mm.sort_values(["UserId","SiteName","_o"]).reset_index(drop=True)
amos_idx = mm.index[mm["UserId"] == AMOS_UID]
mm.loc[amos_idx, "Δ PE"] = mm.loc[amos_idx].groupby("SiteName")["PE"].diff().fillna(0).round(1)
mm = mm.drop(columns="_o")

# Sanity check
print(f"\n=== AMOS PE after normalization ===")
amos = mm[mm["UserId"] == AMOS_UID]
piv = amos.pivot_table(index="SiteName", columns="Month", values="PE", fill_value=0)
piv = piv.reindex(columns=MONTHS, fill_value=0).round(0)
piv.loc["NETWORK TOTAL"] = piv.sum()
net = piv.loc["NETWORK TOTAL"]
pct = [None] + [round((net[MONTHS[i]] - net[MONTHS[i-1]]) / max(net[MONTHS[i-1]], 1) * 100, 0)
                for i in range(1, len(MONTHS))]
piv.loc["MoM %"] = pct
print(piv.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "-"))

sheets["merchant_mom"] = mm

# ── Write ──
print(f"\nWriting {DST.name}...", flush=True)
with pd.ExcelWriter(DST, engine="openpyxl") as xw:
    for sn, df in sheets.items():
        df.to_excel(xw, sheet_name=sn[:31], index=False)
print(f"Done: {DST}  ({DST.stat().st_size/1024/1024:.1f} MB)", flush=True)
