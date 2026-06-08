"""Replace AMOS@ABE-5 forecast with user-supplied B2B outbound + inbound units,
then re-derive the glidepath and re-run the 3 Northeast scenarios.

Forecast methodology (since 2026 H2 is empty in user data):
  - Jul-Dec 2026 forecast = SAME MONTH 2025 ACTUALS (prior-year-same-month)
  - Jan-Feb 2027 forecast = 2026 ACTUALS (most recent)
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
PE = 60.0
ACU = 0.124   # cu ft/unit at AMOS@ABE-5 (from deep-dive; consistent with current 475,599 cu ft / 3,847,922 units)

# ─── User-supplied data ──────────────────────────────────────────────────────
# B2B Outbound units shipped from ABE-5 for AMOS
OUTBOUND = {
    2024: {11: 25_800, 12: 723_828},
    2025: {1: 1_217_496, 2: 1_402_758, 3: 2_356_326, 4: 2_141_424, 5: 852_252,
           6: 477_516, 7: 4_073_214, 8: 747_120, 9: 784_673, 10: 1_942_043,
           11: 787_020, 12: 981_882},
    2026: {1: 1_468_418, 2: 875_867, 3: 2_201_471, 4: 1_071_733, 5: 1_381_722, 6: 94_752},
}

# Inbound units received at ABE-5 for AMOS
INBOUND = {
    2024: {10: 1_895_991, 11: 639_872, 12: 1_050_476},
    2025: {1: 1_749_492, 2: 2_459_541, 3: 1_557_078, 4: 972_198, 5: 1_072_710,
           6: 249_624, 7: 2_999_348, 8: 4_861_655, 9: 3_103_847, 10: 2_625_528,
           11: 1_674_000, 12: 1_554_720},
    2026: {1: 312_570, 2: 162_624, 3: 903_324, 4: 294_952, 5: 174_772},
}

# Build forward projection (Jul 2026 - Feb 2027)
MONTHS_FWD = [(2026, m) for m in [7, 8, 9, 10, 11, 12]] + [(2027, 1), (2027, 2)]

def _forecast_units(table, year, month, label):
    """Pick the forecast: 2026 actual if present, else 2025 same-month, else 2024."""
    if year == 2027 and table.get(2026, {}).get(month) is not None:
        return table[2026][month], f"2026 actual ({table[2026][month]:,})"
    if table.get(2026, {}).get(month) is not None:
        return table[2026][month], f"2026 actual ({table[2026][month]:,})"
    if table.get(2025, {}).get(month) is not None:
        return table[2025][month], f"2025 prior-year ({table[2025][month]:,})"
    if table.get(2024, {}).get(month) is not None:
        return table[2024][month], f"2024 prior-year ({table[2024][month]:,})"
    return 0, "no data"

print("=" * 90)
print("AMOS SWEETS INC. (UserId 370145) @ ABE-5 Wind Gap 2 (PA) — REVISED FORECAST")
print("=" * 90)
print(f"ACU used: {ACU:.3f} cu ft/unit")
print(f"Starting cube: 475,599 cu ft  ({475599/PE:,.0f} PE)  — from user_breakdown 2026-06-02")
print()
print(f"{'Month':<10s} {'Inbound src':<25s} {'In units':>12s} {'Outbound src':<25s} {'Out units':>12s} {'Net cube':>10s} {'End cube':>12s} {'End PE':>8s}")
print("-" * 130)

start_cube = 475_599  # current AMOS@ABE-5 cube (latest snapshot)
running = start_cube
amos_glide = {}     # (year, month) -> end_cube
for (y, m) in MONTHS_FWD:
    in_units, in_src   = _forecast_units(INBOUND,  y, m, "in")
    out_units, out_src = _forecast_units(OUTBOUND, y, m, "out")
    net_units = in_units - out_units
    net_cube  = net_units * ACU
    running   = max(running + net_cube, 0)
    amos_glide[(y, m)] = running
    label = f"{y}-{m:02d}"
    print(f"{label:<10s} {in_src:<25s} {in_units:>12,} {out_src:<25s} {out_units:>12,} {net_cube:>+10,.0f} {running:>12,.0f} {running/PE:>8,.0f}")

print()
print(f"AMOS@ABE-5 peak: {max(amos_glide.values()):,.0f} cu ft = {max(amos_glide.values())/PE:,.0f} PE in {max(amos_glide, key=amos_glide.get)}")
print(f"AMOS@ABE-5 end (Feb 2027): {amos_glide[(2027,2)]:,.0f} cu ft = {amos_glide[(2027,2)]/PE:,.0f} PE")

# ─── Now blend with non-AMOS portion of ABE-5 to get total ABE-5 ────────────
# Need today's gastank merchant_mom for AMOS@ABE-5 to compute non-AMOS = site_total - amos
print()
print("=" * 90)
print("ABE-5 SITE TOTAL = revised AMOS + non-AMOS (from gastank V2)")
print("=" * 90)

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp") / p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

gt = _open(DATA / f"gastank_v2_{date.today().isoformat()}.xlsx")
ss = pd.read_excel(gt, sheet_name="site_summary")
mm = pd.read_excel(gt, sheet_name="merchant_mom")
month_cols = [c for c in ss.columns if "Vol Cuft" in str(c)]
site_abe5 = ss[ss["SiteName"]=="ABE-5 Wind Gap 2 (PA)"].iloc[0]
amos_abe5_mm = mm[(mm["SiteName"]=="ABE-5 Wind Gap 2 (PA)") & (mm["UserId"]==370145)].copy()

# Map gastank month label (e.g. "Jul 2026") to (year, month)
import re
def _parse(month_str):
    m = re.match(r"(\w+) (\d+)", month_str)
    if not m: return None
    mname, year = m.group(1), int(m.group(2))
    mnum = {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,"Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}[mname]
    return (year, mnum)

ABE3 = "ABE-3 Bethlehem 3 (PA)"
site_abe3 = ss[ss["SiteName"]==ABE3].iloc[0]

print(f"{'Period':<10s} {'AMOS old':>10s} {'AMOS new':>10s} {'NonAMOS':>10s} {'ABE-5 new':>10s} {'ABE-3':>10s} {'ABE-5 cap=8167':>10s}")
print("-" * 90)

abe5_new = {}
for vc_col in month_cols:
    label = vc_col.replace("Vol Cuft ", "")
    ym = _parse(label)
    site_total = float(site_abe5[vc_col]) / PE        # gastank ABE-5 total (PE)
    amos_old   = float(amos_abe5_mm[amos_abe5_mm["Month"]==label]["Vol Cuft"].iloc[0]) / PE if len(amos_abe5_mm[amos_abe5_mm["Month"]==label]) else 0
    non_amos   = site_total - amos_old
    amos_new   = amos_glide[ym] / PE if ym in amos_glide else 0
    abe5_new_total = amos_new + non_amos
    abe3_total = float(site_abe3[vc_col]) / PE
    abe5_new[ym] = abe5_new_total
    print(f"{label:<10s} {amos_old:>10,.0f} {amos_new:>10,.0f} {non_amos:>10,.0f} {abe5_new_total:>10,.0f} {abe3_total:>10,.0f} {site_total:>10,.0f}")

# ─── Re-run the three scenarios with revised ABE-5 ──────────────────────────
ABE3_CAP = 4_645
ABE5_CAP = 8_167
RDG1_CAP = 10_000

# Current (Now)
abe3_now = 3_869
abe5_now = 3_597   # use original anchor; AMOS swap doesn't change today's location cube
amos_now = 7_927   # AMOS portion of ABE-5 stored product cube

print()
print("=" * 90)
print("SCENARIO 1 (revised): Merge ABE-3 INTO ABE-5  (cap = 8,167 PE)")
print("=" * 90)
print(f"{'Period':<10s} {'ABE-3':>10s} {'ABE-5 new':>10s} {'Combined':>10s} {'Util %':>8s} {'Over':>10s}")
combined_now = abe3_now + abe5_now
util = 100*combined_now/ABE5_CAP; over = max(combined_now - ABE5_CAP, 0)
print(f"{'Now':<10s} {abe3_now:>10,.0f} {abe5_now:>10,.0f} {combined_now:>10,.0f} {util:>7.1f}% {over:>10,.0f}")
for ym in MONTHS_FWD:
    label = f"{ym[0]}-{ym[1]:02d}"
    a3 = float(site_abe3[f"Vol Cuft {pd.Timestamp(year=ym[0], month=ym[1], day=1).strftime('%b %Y')}"]) / PE
    a5 = abe5_new[ym]
    combined = a3 + a5
    util = 100*combined/ABE5_CAP; over = max(combined-ABE5_CAP, 0)
    status = "AT RISK" if util>=85 else "WATCH" if util>=75 else "OK"
    print(f"{label:<10s} {a3:>10,.0f} {a5:>10,.0f} {combined:>10,.0f} {util:>7.1f}% {over:>10,.0f}  {status}")

print()
print("=" * 90)
print("SCENARIO 2 (revised): ABE-3 + ABE-5 INTO RDG-1 (cap = 10,000 PE)")
print("=" * 90)
print(f"{'Period':<10s} {'ABE-3':>10s} {'ABE-5 new':>10s} {'Combined':>10s} {'Util %':>8s} {'Over':>10s}")
combined_now = abe3_now + abe5_now
util = 100*combined_now/RDG1_CAP; over = max(combined_now - RDG1_CAP, 0)
print(f"{'Now':<10s} {abe3_now:>10,.0f} {abe5_now:>10,.0f} {combined_now:>10,.0f} {util:>7.1f}% {over:>10,.0f}")
for ym in MONTHS_FWD:
    label = f"{ym[0]}-{ym[1]:02d}"
    a3 = float(site_abe3[f"Vol Cuft {pd.Timestamp(year=ym[0], month=ym[1], day=1).strftime('%b %Y')}"]) / PE
    a5 = abe5_new[ym]
    combined = a3 + a5
    util = 100*combined/RDG1_CAP; over = max(combined-RDG1_CAP, 0)
    status = "AT RISK" if util>=85 else "WATCH" if util>=75 else "OK"
    print(f"{label:<10s} {a3:>10,.0f} {a5:>10,.0f} {combined:>10,.0f} {util:>7.1f}% {over:>10,.0f}  {status}")

print()
print("=" * 90)
print("SCENARIO 3 (revised): ABE-5 INTO ABE-3 (expansion needed at ABE-3 cap=4,645 PE)")
print("=" * 90)
print(f"{'Period':<10s} {'ABE-3':>10s} {'ABE-5 new':>10s} {'Combined':>10s} {'Util %':>8s} {'Expansion need':>16s}")
max_need = max(abe3_now + abe5_now - ABE3_CAP, 0)
combined_now = abe3_now + abe5_now
util = 100*combined_now/ABE3_CAP
need = max(combined_now - ABE3_CAP, 0)
print(f"{'Now':<10s} {abe3_now:>10,.0f} {abe5_now:>10,.0f} {combined_now:>10,.0f} {util:>7.1f}% {need:>16,.0f} PE")
for ym in MONTHS_FWD:
    label = f"{ym[0]}-{ym[1]:02d}"
    a3 = float(site_abe3[f"Vol Cuft {pd.Timestamp(year=ym[0], month=ym[1], day=1).strftime('%b %Y')}"]) / PE
    a5 = abe5_new[ym]
    combined = a3 + a5
    util = 100*combined/ABE3_CAP
    need = max(combined - ABE3_CAP, 0)
    if need > max_need: max_need = need
    print(f"{label:<10s} {a3:>10,.0f} {a5:>10,.0f} {combined:>10,.0f} {util:>7.1f}% {need:>16,.0f} PE")

print()
print(f">> PEAK EXPANSION NEEDED at ABE-3: {max_need:,.0f} PE  ({max_need*PE:,.0f} cu ft)")
print(f"   ABE-3 would need to grow from {ABE3_CAP:,.0f} PE -> {ABE3_CAP + max_need:,.0f} PE")

# ─── YoY observation: H1 2026 inbound has collapsed vs H1 2025 ──────────────
print()
print("=" * 90)
print("YoY OBSERVATION (data quality concern)")
print("=" * 90)
print(f"{'Month':<8s} {'2025 Inbound':>15s} {'2026 Inbound':>15s} {'YoY ratio':>10s} {'2025 Outbound':>15s} {'2026 Outbound':>15s} {'YoY ratio':>10s}")
for m in range(1, 7):
    i25 = INBOUND[2025].get(m, 0)
    i26 = INBOUND[2026].get(m, 0)
    o25 = OUTBOUND[2025].get(m, 0)
    o26 = OUTBOUND[2026].get(m, 0)
    in_yoy  = (i26/i25) if i25 else None
    out_yoy = (o26/o25) if o25 else None
    in_yoy_s  = f"{in_yoy:.2f}x"  if in_yoy  is not None else "n/a"
    out_yoy_s = f"{out_yoy:.2f}x" if out_yoy is not None else "n/a"
    print(f"{m:<8d} {i25:>15,} {i26:>15,} {in_yoy_s:>10s} {o25:>15,} {o26:>15,} {out_yoy_s:>10s}")

print()
print("NOTE: H1 2026 inbound is ~75-95% LOWER than H1 2025 — using 2025 H2 inbound numbers")
print("for the Jul-Dec 2026 forecast may OVERSTATE storage. Consider a recency-weighted")
print("alternative: trailing-3-mo 2026 H1 avg = {:,.0f} in/mo, {:,.0f} out/mo".format(
    sum(INBOUND[2026].get(m, 0) for m in [3,4,5])/3,
    sum(OUTBOUND[2026].get(m, 0) for m in [3,4,5])/3,
))
