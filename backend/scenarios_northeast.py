"""Northeast scenarios:
   1) ABE-3 → ABE-5 (merge ABE-3 into ABE-5)
   2) ABE-3 + ABE-5 → RDG-1 (both into new RDG-1, user-supplied 10K PE cap)
   3) ABE-5 → ABE-3 (reverse merge; show expansion needed)

   Each scenario shows: now (anchor on Loc Cube Util), Jul-Feb projection.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
import numpy as np
from datetime import date

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
PE = 60.0

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp") / p.name
        tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

# Sites of interest
ABE3 = "ABE-3 Bethlehem 3 (PA)"
ABE5 = "ABE-5 Wind Gap 2 (PA)"
RDG1 = "RDG-1 Bethlehem 4 (PA)"
RDG1_CAP_PE = 10_000       # user input
RDG1_CAP_CUFT = RDG1_CAP_PE * PE

# ── 1) NOW: historical (Loc Cube Util anchor) ──────────────────────────────
print("=" * 80)
print("CURRENT STATE — Loc Cube Util anchor (from historical sheet)")
print("=" * 80)
xl = _open(DATA / "fallback.xlsx")
h = pd.read_excel(xl, sheet_name="historical")
h["weekstart"] = pd.to_datetime(h["weekstart"])
latest_by_site = h.groupby("SiteName")["weekstart"].max().to_dict()
def _now_site(site):
    latest = latest_by_site.get(site)
    if not latest: return None
    hs = h[(h["SiteName"]==site) & (h["weekstart"]==latest)]
    cap_cube = float(hs["Total_cube_capacity"].sum())
    occ_cube = float(hs["Total_cube_capacity_occupied"].sum())
    return {
        "site": site, "snap": latest.date(),
        "cap_cube": cap_cube, "occ_cube": occ_cube,
        "cap_PE": cap_cube/PE, "occ_PE": occ_cube/PE,
        "util_pct": 100*occ_cube/cap_cube if cap_cube else 0.0,
    }

abe3 = _now_site(ABE3)
abe5 = _now_site(ABE5)
rdg1 = _now_site(RDG1)
for s in [abe3, abe5, rdg1]:
    if s is None: continue
    print(f"  {s['site']:<28s}  snap={s['snap']}  cap={s['cap_PE']:>7,.0f} PE  occ={s['occ_PE']:>7,.0f} PE  util={s['util_pct']:>5.1f}%")
if rdg1 is None:
    print(f"  {RDG1:<28s}  NOT IN HISTORICAL — using user input cap=10,000 PE, occ=0")
    rdg1 = {"site": RDG1, "snap": None, "cap_cube": RDG1_CAP_CUFT, "occ_cube": 0.0,
            "cap_PE": RDG1_CAP_PE, "occ_PE": 0.0, "util_pct": 0.0}

# ── 2) FORWARD: gastank V2 site_summary projection ──────────────────────────
print()
print("=" * 80)
print("FORWARD PROJECTION (gastank_v2_2026-06-08.xlsx, site_summary)")
print("=" * 80)
gt_path = DATA / f"gastank_v2_{date.today().isoformat()}.xlsx"
if not gt_path.exists():
    gt_path = DATA / "gastank_v2.xlsx"
print(f"reading: {gt_path.name}")
gt = _open(gt_path)
ss = pd.read_excel(gt, sheet_name="site_summary")
print(f"site_summary cols (first 12): {list(ss.columns)[:12]}")

# Find the Vol Cuft columns for each forward month
month_cols = [c for c in ss.columns if "Vol Cuft" in str(c)]
print(f"Vol Cuft columns: {month_cols}")

def _gt_site(site):
    sub = ss[ss["SiteName"] == site]
    if not len(sub):
        return None
    return {m: float(sub.iloc[0][m]) for m in month_cols}

abe3_proj = _gt_site(ABE3)
abe5_proj = _gt_site(ABE5)
rdg1_proj = _gt_site(RDG1)

print()
print(f"ABE-3 monthly cube projection (cu ft, /60 = PE):")
if abe3_proj:
    for m, v in abe3_proj.items():
        print(f"  {m:<20s}  {v:>12,.0f} cu ft  ({v/PE:>6,.0f} PE)")
print()
print(f"ABE-5 monthly cube projection:")
if abe5_proj:
    for m, v in abe5_proj.items():
        print(f"  {m:<20s}  {v:>12,.0f} cu ft  ({v/PE:>6,.0f} PE)")

# ── 3) Scenarios ────────────────────────────────────────────────────────────
def _scenario_row(label, occ_PE, target_cap_PE):
    util = 100*occ_PE/target_cap_PE if target_cap_PE else 0.0
    headroom = target_cap_PE - occ_PE
    status = "AT RISK" if util >= 85 else "WATCH" if util >= 75 else "OK"
    over = max(occ_PE - target_cap_PE, 0)
    return label, occ_PE, target_cap_PE, util, headroom, over, status

def _scenario_table(title, target_cap_PE, target_site_label, abe3_part, abe5_part, rdg1_part=0):
    print()
    print("=" * 80)
    print(title)
    print(f"  Destination site cap: {target_cap_PE:,.0f} PE  ({target_cap_PE*PE:,.0f} cu ft)")
    print("=" * 80)
    print(f"  {'Period':<12s} {'ABE-3':>10s} {'ABE-5':>10s} {'RDG-1':>10s} {'Combined':>10s} {'Util %':>8s} {'Headroom':>10s} {'Over':>10s} {'Status':>10s}")
    # Now row
    abe3_now = abe3["occ_PE"]
    abe5_now = abe5["occ_PE"]
    rdg1_now = rdg1["occ_PE"]
    combined_now = abe3_part(abe3_now) + abe5_part(abe5_now) + rdg1_part * rdg1_now
    util = 100*combined_now/target_cap_PE if target_cap_PE else 0
    hr = target_cap_PE - combined_now
    over = max(combined_now - target_cap_PE, 0)
    status = "AT RISK" if util >= 85 else "WATCH" if util >= 75 else "OK"
    print(f"  {'Now':<12s} {abe3_now:>10,.0f} {abe5_now:>10,.0f} {rdg1_now:>10,.0f} {combined_now:>10,.0f} {util:>7.1f}% {hr:>10,.0f} {over:>10,.0f} {status:>10s}")
    # Forward months
    if abe3_proj and abe5_proj:
        for m in month_cols:
            label = m.replace("Vol Cuft ", "")
            a3 = abe3_proj.get(m, 0) / PE
            a5 = abe5_proj.get(m, 0) / PE
            r1 = (rdg1_proj.get(m, 0) / PE) if rdg1_proj else 0
            combined = abe3_part(a3) + abe5_part(a5) + rdg1_part * r1
            util = 100*combined/target_cap_PE if target_cap_PE else 0
            hr = target_cap_PE - combined
            over = max(combined - target_cap_PE, 0)
            status = "AT RISK" if util >= 85 else "WATCH" if util >= 75 else "OK"
            print(f"  {label:<12s} {a3:>10,.0f} {a5:>10,.0f} {r1:>10,.0f} {combined:>10,.0f} {util:>7.1f}% {hr:>10,.0f} {over:>10,.0f} {status:>10s}")
    return combined_now

# Scenario 1: ABE-3 INTO ABE-5 (close ABE-3)
_scenario_table(
    "SCENARIO 1:  Merge ABE-3 INTO ABE-5",
    target_cap_PE=abe5["cap_PE"],
    target_site_label="ABE-5",
    abe3_part=lambda x: x,      # all of ABE-3 contributes
    abe5_part=lambda x: x,      # all of ABE-5 stays
)

# Scenario 2: ABE-3 + ABE-5 INTO RDG-1 (close both, new RDG-1)
_scenario_table(
    "SCENARIO 2:  ABE-3 + ABE-5 INTO RDG-1 (new 10K PE site)",
    target_cap_PE=RDG1_CAP_PE,
    target_site_label="RDG-1",
    abe3_part=lambda x: x,
    abe5_part=lambda x: x,
    rdg1_part=0,                # ignore RDG-1 current (empty)
)

# Scenario 3: ABE-5 INTO ABE-3 (close ABE-5)
print()
print("=" * 80)
print("SCENARIO 3:  ABE-5 INTO ABE-3  (what expansion would ABE-3 need?)")
print(f"  Current ABE-3 cap: {abe3['cap_PE']:,.0f} PE")
print("=" * 80)
print(f"  {'Period':<12s} {'ABE-3':>10s} {'ABE-5':>10s} {'Combined':>10s} {'ABE-3 cap':>10s} {'Util %':>8s} {'Expansion needed':>18s}")
# Now
combined_now = abe3["occ_PE"] + abe5["occ_PE"]
util = 100*combined_now/abe3["cap_PE"]
needed = max(combined_now - abe3["cap_PE"], 0)
print(f"  {'Now':<12s} {abe3['occ_PE']:>10,.0f} {abe5['occ_PE']:>10,.0f} {combined_now:>10,.0f} {abe3['cap_PE']:>10,.0f} {util:>7.1f}% {needed:>18,.0f} PE")
# Forward
max_needed = needed
if abe3_proj and abe5_proj:
    for m in month_cols:
        label = m.replace("Vol Cuft ", "")
        a3 = abe3_proj[m] / PE
        a5 = abe5_proj[m] / PE
        combined = a3 + a5
        util = 100*combined/abe3["cap_PE"]
        needed = max(combined - abe3["cap_PE"], 0)
        if needed > max_needed: max_needed = needed
        print(f"  {label:<12s} {a3:>10,.0f} {a5:>10,.0f} {combined:>10,.0f} {abe3['cap_PE']:>10,.0f} {util:>7.1f}% {needed:>18,.0f} PE")

print()
print(f"  >> PEAK EXPANSION NEEDED: {max_needed:,.0f} PE  ({max_needed*PE:,.0f} cu ft)")
print(f"     = ABE-3 would need to grow from {abe3['cap_PE']:,.0f} PE → {abe3['cap_PE']+max_needed:,.0f} PE ({100*(1+max_needed/abe3['cap_PE']):,.0f}% of today)")

# ── Top merchant contributors at ABE-3 and ABE-5 (latest user_breakdown) ───
print()
print("=" * 80)
print("TOP MERCHANTS to migrate (latest user_breakdown week)")
print("=" * 80)
ub = pd.read_excel(xl, sheet_name="user_breakdown")
ub["weekstart"] = pd.to_datetime(ub["weekstart"])
md = pd.read_excel(xl, sheet_name="merchant_dim")[["UserId","CompanyName"]]
latest_ub = ub["weekstart"].max()
for s in [ABE3, ABE5]:
    sub = ub[(ub["SiteName"]==s) & (ub["weekstart"]==latest_ub)]
    by_user = sub.groupby("UserId").agg(
        cube=("Product_cube_stored","sum"),
        units=("units_stored","sum"),
        locs=("loc_count","sum"),
    ).reset_index()
    by_user["PE"] = by_user["cube"] / PE
    by_user = by_user.merge(md, on="UserId", how="left").sort_values("cube", ascending=False)
    print(f"\n  {s}  ({len(by_user)} merchants, total PE = {by_user['PE'].sum():,.0f})")
    print(f"  Top 10 by product cube:")
    for _, r in by_user.head(10).iterrows():
        name = r["CompanyName"] or f"UID {r['UserId']}"
        print(f"    {name[:35]:<35s}  {r['cube']:>10,.0f} cu ft  ({r['PE']:>6,.0f} PE,  {int(r['locs']):>5} locs)")
