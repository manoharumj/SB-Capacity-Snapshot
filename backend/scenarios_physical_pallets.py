"""Scenarios re-run with physical pallets (UPP=1600 -> ACU=0.0375 cu ft/unit).

Two views:
  A) AMOS-corrected only — AMOS@ABE-5 in physical pallets, everyone else
     (incl. site caps) stays in WMS-cube units. Mixed-units but accurate for AMOS.
  B) Universal 3.3x correction — divide WMS-cube projections AND site caps by 3.3
     to put everything in equivalent physical pallets. Assumes systemic inflation.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
PE_WMS = 60.0          # cu ft per PE in WMS-cube terms (gastank uses this)
ACU_PHYS = 0.0375      # 1600 units / 60 cu ft per pallet
ACU_WMS  = 0.124       # AMOS@ABE-5 from user_breakdown SQL
CORRECTION = ACU_WMS / ACU_PHYS   # 3.31x — how much WMS-cube inflates over physical pallet count

# User-supplied AMOS @ ABE-5 outbound/inbound (units)
OUTBOUND = {
    2024: {11: 25_800, 12: 723_828},
    2025: {1: 1_217_496, 2: 1_402_758, 3: 2_356_326, 4: 2_141_424, 5: 852_252,
           6: 477_516, 7: 4_073_214, 8: 747_120, 9: 784_673, 10: 1_942_043,
           11: 787_020, 12: 981_882},
    2026: {1: 1_468_418, 2: 875_867, 3: 2_201_471, 4: 1_071_733, 5: 1_381_722, 6: 94_752},
}
INBOUND = {
    2024: {10: 1_895_991, 11: 639_872, 12: 1_050_476},
    2025: {1: 1_749_492, 2: 2_459_541, 3: 1_557_078, 4: 972_198, 5: 1_072_710,
           6: 249_624, 7: 2_999_348, 8: 4_861_655, 9: 3_103_847, 10: 2_625_528,
           11: 1_674_000, 12: 1_554_720},
    2026: {1: 312_570, 2: 162_624, 3: 903_324, 4: 294_952, 5: 174_772},
}
MONTHS_FWD = [(2026, m) for m in [7, 8, 9, 10, 11, 12]] + [(2027, 1), (2027, 2)]

def _forecast(table, year, month):
    if year == 2027 and table.get(2026, {}).get(month) is not None: return table[2026][month]
    if table.get(2026, {}).get(month) is not None: return table[2026][month]
    if table.get(2025, {}).get(month) is not None: return table[2025][month]
    return table.get(2024, {}).get(month, 0)

# ── AMOS @ ABE-5 in PHYSICAL PALLETS (using UPP=1600) ─────────────────────────
start_units = 3_847_922   # current AMOS@ABE-5 stored units
amos_units_glide = {}     # (y, m) -> end units
running_units = start_units
print("=" * 90)
print("AMOS @ ABE-5  — physical pallet glidepath (UPP = 1,600)")
print("=" * 90)
print(f"{'Month':<10s} {'In units':>12s} {'Out units':>12s} {'Net units':>14s} {'End units':>14s} {'Pallets':>10s}")
print(f"{'Now':<10s} {'-':>12s} {'-':>12s} {'-':>14s} {start_units:>14,} {start_units/1600:>10,.0f}")
for (y, m) in MONTHS_FWD:
    in_u  = _forecast(INBOUND,  y, m)
    out_u = _forecast(OUTBOUND, y, m)
    net   = in_u - out_u
    running_units = max(running_units + net, 0)
    amos_units_glide[(y, m)] = running_units
    label = f"{y}-{m:02d}"
    print(f"{label:<10s} {in_u:>12,} {out_u:>12,} {net:>+14,} {running_units:>14,} {running_units/1600:>10,.0f}")

amos_peak_pallets = max(amos_units_glide.values()) / 1600
amos_peak_when = max(amos_units_glide, key=amos_units_glide.get)
print()
print(f"AMOS@ABE-5 peak: {amos_peak_pallets:,.0f} physical pallets in {amos_peak_when}")

# ── Pull non-AMOS @ ABE-5 + ABE-3 from gastank (still in WMS-PE) ──────────────
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

gt = _open(DATA / f"gastank_v2_{date.today().isoformat()}.xlsx")
ss = pd.read_excel(gt, sheet_name="site_summary")
mm = pd.read_excel(gt, sheet_name="merchant_mom")
month_cols = [c for c in ss.columns if "Vol Cuft" in str(c)]
abe5_row = ss[ss["SiteName"]=="ABE-5 Wind Gap 2 (PA)"].iloc[0]
abe3_row = ss[ss["SiteName"]=="ABE-3 Bethlehem 3 (PA)"].iloc[0]
amos_abe5_mm = mm[(mm["SiteName"]=="ABE-5 Wind Gap 2 (PA)") & (mm["UserId"]==370145)].copy()

import re
def _parse(s):
    m = re.match(r"(\w+) (\d+)", s); mname, year = m.group(1), int(m.group(2))
    return (year, {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,"Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}[mname])

# Per-month components
mvc = {}   # (y, m) -> dict
for vc in month_cols:
    label = vc.replace("Vol Cuft ", "")
    ym = _parse(label)
    site_abe5_wms_PE = float(abe5_row[vc]) / PE_WMS
    amos_abe5_wms_PE = float(amos_abe5_mm[amos_abe5_mm["Month"]==label]["Vol Cuft"].iloc[0]) / PE_WMS if len(amos_abe5_mm[amos_abe5_mm["Month"]==label]) else 0
    non_amos_wms_PE  = site_abe5_wms_PE - amos_abe5_wms_PE
    site_abe3_wms_PE = float(abe3_row[vc]) / PE_WMS
    amos_pallets = amos_units_glide[ym] / 1600
    mvc[ym] = {
        "label": label,
        "amos_phys_pallets": amos_pallets,
        "non_amos_wms_PE":   non_amos_wms_PE,
        "abe3_wms_PE":       site_abe3_wms_PE,
        # Convert WMS-PE -> approx physical pallets by dividing by CORRECTION
        "non_amos_phys":     non_amos_wms_PE / CORRECTION,
        "abe3_phys":         site_abe3_wms_PE / CORRECTION,
    }

# Current/Now anchors
abe3_now_wms_PE = 3_869
abe5_now_wms_PE = 3_597
amos_now_pallets = start_units / 1600           # 2,406
abe5_now_non_amos_wms_PE = abe5_now_wms_PE - (7_927)  # non-AMOS portion using WMS-PE
# Wait — Loc Cube Util anchor (3,597 PE) is location footprint, not product cube.
# The dashboard's 3,597 = Total_cube_capacity_occupied / 60. AMOS's location share is unknown.
# For "Now" I'll use approximation: AMOS share = his merchant product cube ratio
amos_now_product_PE = 7_927     # AMOS product cube in WMS PE
abe5_now_total_product_PE = 10_301  # site total product cube
amos_share = amos_now_product_PE / abe5_now_total_product_PE   # ~77%
amos_now_loc_PE = abe5_now_wms_PE * amos_share                  # ~2,772 PE
non_amos_now_loc_PE = abe5_now_wms_PE - amos_now_loc_PE         # ~825 PE

# Site caps
ABE5_CAP_WMS = 8_167
ABE3_CAP_WMS = 4_645
RDG1_CAP_WMS = 10_000
ABE5_CAP_PHYS = ABE5_CAP_WMS / CORRECTION   # ~2,469
ABE3_CAP_PHYS = ABE3_CAP_WMS / CORRECTION   # ~1,404
RDG1_CAP_PHYS = RDG1_CAP_WMS / CORRECTION   # ~3,022

# ──────────────────────────────────────────────────────────────────────────────
# VIEW A: AMOS in physical pallets, everyone else (and caps) in WMS-PE
# ──────────────────────────────────────────────────────────────────────────────
print()
print("=" * 105)
print("VIEW A — AMOS in PHYSICAL pallets, everyone else + site caps in WMS-PE (mixed units)")
print(f"        AMOS row: physical pallets (UPP=1600).  Other rows + caps: WMS-PE.")
print("=" * 105)

def view_a(target_cap, target_name, period, amos_phys, non_amos_wms, abe3_wms):
    """Show a mixed-units row for a scenario period."""
    combined = amos_phys + non_amos_wms + abe3_wms
    util = 100*combined/target_cap
    over = max(combined - target_cap, 0)
    status = "AT RISK" if util >= 85 else "WATCH" if util >= 75 else "OK"
    return combined, util, over, status

print("\n>> Scenario 1: ABE-3 -> ABE-5 (cap 8,167 WMS-PE)")
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS WMS':>20s} {'ABE-3 WMS':>12s} {'Combined':>10s} {'Util %':>8s} {'Status':>8s}")
combined, util, over, status = view_a(ABE5_CAP_WMS, "ABE-5", "Now", amos_now_pallets, non_amos_now_loc_PE, abe3_now_wms_PE)
print(f"{'Now':<10s} {amos_now_pallets:>10,.0f} {non_amos_now_loc_PE:>20,.0f} {abe3_now_wms_PE:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")
for ym in MONTHS_FWD:
    row = mvc[ym]
    combined, util, over, status = view_a(ABE5_CAP_WMS, "ABE-5", row["label"], row["amos_phys_pallets"], row["non_amos_wms_PE"], row["abe3_wms_PE"])
    print(f"{row['label']:<10s} {row['amos_phys_pallets']:>10,.0f} {row['non_amos_wms_PE']:>20,.0f} {row['abe3_wms_PE']:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")

print("\n>> Scenario 2: ABE-3 + ABE-5 -> RDG-1 (cap 10,000 WMS-PE)")
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 WMS':>12s} {'Combined':>10s} {'Util %':>8s} {'Status':>8s}")
combined, util, over, status = view_a(RDG1_CAP_WMS, "RDG-1", "Now", amos_now_pallets, non_amos_now_loc_PE, abe3_now_wms_PE)
print(f"{'Now':<10s} {amos_now_pallets:>10,.0f} {non_amos_now_loc_PE:>14,.0f} {abe3_now_wms_PE:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")
for ym in MONTHS_FWD:
    row = mvc[ym]
    combined, util, over, status = view_a(RDG1_CAP_WMS, "RDG-1", row["label"], row["amos_phys_pallets"], row["non_amos_wms_PE"], row["abe3_wms_PE"])
    print(f"{row['label']:<10s} {row['amos_phys_pallets']:>10,.0f} {row['non_amos_wms_PE']:>14,.0f} {row['abe3_wms_PE']:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")

print("\n>> Scenario 3: ABE-5 -> ABE-3 (expansion vs ABE-3 cap 4,645 WMS-PE)")
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 WMS':>12s} {'Combined':>10s} {'Util %':>8s} {'Expansion':>10s}")
combined, util, over, status = view_a(ABE3_CAP_WMS, "ABE-3", "Now", amos_now_pallets, non_amos_now_loc_PE, abe3_now_wms_PE)
peak_need_a = max(combined - ABE3_CAP_WMS, 0)
print(f"{'Now':<10s} {amos_now_pallets:>10,.0f} {non_amos_now_loc_PE:>14,.0f} {abe3_now_wms_PE:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {peak_need_a:>10,.0f}")
for ym in MONTHS_FWD:
    row = mvc[ym]
    combined, util, over, status = view_a(ABE3_CAP_WMS, "ABE-3", row["label"], row["amos_phys_pallets"], row["non_amos_wms_PE"], row["abe3_wms_PE"])
    need = max(combined - ABE3_CAP_WMS, 0)
    if need > peak_need_a: peak_need_a = need
    print(f"{row['label']:<10s} {row['amos_phys_pallets']:>10,.0f} {row['non_amos_wms_PE']:>14,.0f} {row['abe3_wms_PE']:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {need:>10,.0f}")
print(f"\n  Peak expansion need (View A): {peak_need_a:,.0f}  (units mixed)")

# ──────────────────────────────────────────────────────────────────────────────
# VIEW B: Universal 3.3x correction (all physical-pallet equivalents)
# ──────────────────────────────────────────────────────────────────────────────
print()
print("=" * 105)
print(f"VIEW B — UNIVERSAL CONVERSION (divide WMS-PE by {CORRECTION:.2f} for non-AMOS + caps; AMOS already physical)")
print(f"        Site caps: ABE-3={ABE3_CAP_PHYS:,.0f} pp, ABE-5={ABE5_CAP_PHYS:,.0f} pp, RDG-1={RDG1_CAP_PHYS:,.0f} pp")
print("=" * 105)

def view_b(target_cap, period, amos_phys, non_amos_phys, abe3_phys):
    combined = amos_phys + non_amos_phys + abe3_phys
    util = 100*combined/target_cap
    over = max(combined - target_cap, 0)
    status = "AT RISK" if util >= 85 else "WATCH" if util >= 75 else "OK"
    return combined, util, over, status

# Now-anchor: use Loc Cube Util / CORRECTION
non_amos_now_phys = non_amos_now_loc_PE / CORRECTION
abe3_now_phys = abe3_now_wms_PE / CORRECTION

print("\n>> Scenario 1: ABE-3 -> ABE-5 (cap {:.0f} physical pallets)".format(ABE5_CAP_PHYS))
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 phys':>12s} {'Combined':>10s} {'Util %':>8s} {'Status':>8s}")
combined, util, over, status = view_b(ABE5_CAP_PHYS, "Now", amos_now_pallets, non_amos_now_phys, abe3_now_phys)
print(f"{'Now':<10s} {amos_now_pallets:>10,.0f} {non_amos_now_phys:>14,.0f} {abe3_now_phys:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")
for ym in MONTHS_FWD:
    row = mvc[ym]
    combined, util, over, status = view_b(ABE5_CAP_PHYS, row["label"], row["amos_phys_pallets"], row["non_amos_phys"], row["abe3_phys"])
    print(f"{row['label']:<10s} {row['amos_phys_pallets']:>10,.0f} {row['non_amos_phys']:>14,.0f} {row['abe3_phys']:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")

print("\n>> Scenario 2: ABE-3 + ABE-5 -> RDG-1 (cap {:.0f} physical pallets)".format(RDG1_CAP_PHYS))
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 phys':>12s} {'Combined':>10s} {'Util %':>8s} {'Status':>8s}")
combined, util, over, status = view_b(RDG1_CAP_PHYS, "Now", amos_now_pallets, non_amos_now_phys, abe3_now_phys)
print(f"{'Now':<10s} {amos_now_pallets:>10,.0f} {non_amos_now_phys:>14,.0f} {abe3_now_phys:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")
for ym in MONTHS_FWD:
    row = mvc[ym]
    combined, util, over, status = view_b(RDG1_CAP_PHYS, row["label"], row["amos_phys_pallets"], row["non_amos_phys"], row["abe3_phys"])
    print(f"{row['label']:<10s} {row['amos_phys_pallets']:>10,.0f} {row['non_amos_phys']:>14,.0f} {row['abe3_phys']:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {status:>8s}")

print("\n>> Scenario 3: ABE-5 -> ABE-3 (cap {:.0f} physical pallets)".format(ABE3_CAP_PHYS))
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 phys':>12s} {'Combined':>10s} {'Util %':>8s} {'Expansion':>10s}")
combined, util, over, status = view_b(ABE3_CAP_PHYS, "Now", amos_now_pallets, non_amos_now_phys, abe3_now_phys)
peak_need_b = max(combined - ABE3_CAP_PHYS, 0)
print(f"{'Now':<10s} {amos_now_pallets:>10,.0f} {non_amos_now_phys:>14,.0f} {abe3_now_phys:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {peak_need_b:>10,.0f}")
for ym in MONTHS_FWD:
    row = mvc[ym]
    combined, util, over, status = view_b(ABE3_CAP_PHYS, row["label"], row["amos_phys_pallets"], row["non_amos_phys"], row["abe3_phys"])
    need = max(combined - ABE3_CAP_PHYS, 0)
    if need > peak_need_b: peak_need_b = need
    print(f"{row['label']:<10s} {row['amos_phys_pallets']:>10,.0f} {row['non_amos_phys']:>14,.0f} {row['abe3_phys']:>12,.0f} {combined:>10,.0f} {util:>7.1f}% {need:>10,.0f}")
print(f"\n  Peak expansion need (View B - all physical): {peak_need_b:,.0f} physical pallets")
