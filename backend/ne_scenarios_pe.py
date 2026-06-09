"""Northeast PE scenarios — 4 what-if reallocations.

Source: data/gastank_v2_2026-06-09_amos_all_sites_pe.xlsx (merchant_mom)
Output: data/ne_scenarios_pe_<today>.xlsx (one tab per scenario + summary)

Scenarios
---------
1. Current state — no change. Baseline PE per site Now → Feb '27.
2. ABE-5 exits. All AMOS (UID 370145) PE @ ABE-5 needs a home.
   - Default routing: AMOS → ABE-4 (largest remaining PA pallet-capable site)
3. ABE-3 exits.
   - Dossier (UID 219650) PE @ ABE-3 → ABE-5 (already has 1k PE Dossier there)
   - All other ABE-3 merchants → 50/50 split between EWR-9 and RDG-1 (greenfield)
4. PHL-1, EWR-2, PHL-2 all exit.
   - All merchants from these 3 sites → split 1/3 each between ABE-1, RDG-1, ABE-5

Capacity ceiling per site = ReachableLocations × (currentPE / currentLocs occupied).
RDG-1 is treated as a greenfield destination with PE = 0 currently and no ceiling
(flagged as a planning assumption — the user will set the real ceiling).
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
SRC  = DATA / "gastank_v2_2026-06-09_amos_all_sites_pe.xlsx"
DST  = DATA / f"ne_scenarios_pe_{pd.Timestamp.today().date()}.xlsx"

MONTHS = ["Now","Jul 2026","Aug 2026","Sep 2026","Oct 2026","Nov 2026",
          "Dec 2026","Jan 2027","Feb 2027"]

NE_SITES = ["ABE-1 Bethlehem (PA)", "ABE-3 Bethlehem 3 (PA)", "ABE-4 Wind Gap (PA)",
            "ABE-5 Wind Gap 2 (PA)", "EWR-2 Budd Lake (NJ)", "EWR-4 Dayton (NJ)",
            "EWR-9 Jackson (NJ)", "PHL-1 Levittown (PA)", "PHL-2 Trenton (NJ)"]
RDG1 = "RDG-1 Reading (PA) [greenfield]"

AMOS_UID = 370145
DOSSIER_UID = 219650

PE_FACTOR = {"Bin":1/36,"Pallette":1.0,"Shelf":1/10.5,"HalfPallet":0.5,
             "DoublePallet":2.0,"RingBin":1/36,"ShoeShelf":1/10.5,
             "TallPallet":2.0,"BulkPallet":4.0,"DrawerBinS":1/36,"DrawerBinL":1/36}

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"Loading {SRC.name}...", flush=True)
xl = _open(SRC)
mm = pd.read_excel(xl, sheet_name="merchant_mom")
ss = pd.read_excel(xl, sheet_name="site_summary")

ne = mm[mm["SiteName"].isin(NE_SITES)].copy()
print(f"NE merchant_mom rows: {len(ne):,}", flush=True)

# ── Derive per-site PE ceilings ──────────────────────────────────────────────
# Use TotalLocations (not ReachableLocations — that's a pick-density filter, not
# storage capacity). PE_per_loc derived from current type mix. This gives a
# floor estimate; pallet-dense sites like ABE-5 may have additional vertical /
# overflow capacity not reflected.
def _ceiling(row):
    occupied_pe = sum(float(row.get(f"current_{t}", 0) or 0) * PE_FACTOR.get(t, 0)
                      for t in PE_FACTOR)
    occupied_locs = sum(float(row.get(f"current_{t}", 0) or 0) for t in PE_FACTOR)
    if occupied_locs <= 0: return 0.0
    pe_per_loc = occupied_pe / occupied_locs
    return float(row["TotalLocations"]) * pe_per_loc

ne_ss = ss[ss["SiteName"].isin(NE_SITES)].copy()
ne_ss["PE_Ceiling"] = ne_ss.apply(_ceiling, axis=1).round(0)
CEILING = dict(zip(ne_ss["SiteName"], ne_ss["PE_Ceiling"]))
CEILING[RDG1] = float("nan")  # greenfield — user to set
print("\nDerived PE ceilings (ReachableLocs × current PE/Loc):")
for site in NE_SITES:
    print(f"  {site:30s} {CEILING.get(site, 0):>8,.0f} PE")

# ── Baseline: PE per (site, month) ───────────────────────────────────────────
def pe_by_site_month(df):
    p = df.groupby(["SiteName","Month"])["PE"].sum().reset_index()
    p = p.pivot(index="SiteName", columns="Month", values="PE").fillna(0)
    p = p.reindex(columns=[m for m in MONTHS if m in p.columns], fill_value=0)
    return p.round(0)

baseline = pe_by_site_month(ne)
# Add RDG-1 baseline row (zero)
baseline.loc[RDG1] = 0
# Add ceiling + util columns
def _attach_ceiling(p):
    p = p.copy()
    p.insert(0, "PE_Ceiling", [CEILING.get(s, float("nan")) for s in p.index])
    # Peak util %
    peak_pe = p[MONTHS].max(axis=1)
    p["Peak Month"] = p[MONTHS].apply(lambda r: r.idxmax() if r.max() > 0 else "—", axis=1)
    p["Peak PE"] = peak_pe.round(0)
    p["Peak Util %"] = (peak_pe / p["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
    return p

print(f"\n=== Scenario 1 — Current State (no change) ===")
sc1 = _attach_ceiling(baseline)
print(sc1.to_string(float_format=lambda x: f"{x:,.0f}"))

# ── Helper: build a scenario by REASSIGNING merchant rows site→site ──────────
def reassign(df, rules):
    """rules: list of (filter_fn, new_site) tuples applied in order.
    Each merchant_mom row that matches filter_fn gets SiteName remapped to new_site.
    """
    df2 = df.copy()
    for filt, new_site in rules:
        mask = filt(df2)
        df2.loc[mask, "SiteName"] = new_site
    return df2

# ── Scenario 2: ABE-5 exits, AMOS → ABE-4 ────────────────────────────────────
print(f"\n=== Scenario 2 — ABE-5 exits, AMOS → ABE-4 ===")
# 2a: AMOS @ ABE-5 → ABE-4
# All OTHER merchants @ ABE-5 → also routed somewhere — let's split:
#   - established/new_lite (non-AMOS): proportional to remaining NE sites by ceiling
#   - simpler: dump them all into ABE-4 too (AMOS dominates ABE-5 anyway)
abe5 = ne[ne["SiteName"] == "ABE-5 Wind Gap 2 (PA)"]
print(f"  ABE-5 merchants to relocate: {abe5['UserId'].nunique()} ({len(abe5):,} rows)")
amos_share = abe5[abe5["UserId"] == AMOS_UID]["PE"].sum()
other_share = abe5[abe5["UserId"] != AMOS_UID]["PE"].sum()
print(f"    AMOS total PE across all months: {amos_share:>10,.0f}")
print(f"    Other merchants total PE:        {other_share:>10,.0f}")

sc2_df = reassign(ne, [
    (lambda d: (d["SiteName"]=="ABE-5 Wind Gap 2 (PA)") & (d["UserId"]==AMOS_UID), "ABE-4 Wind Gap (PA)"),
    (lambda d: d["SiteName"]=="ABE-5 Wind Gap 2 (PA)", "ABE-4 Wind Gap (PA)"),
])
sc2 = pe_by_site_month(sc2_df)
sc2.loc["ABE-5 Wind Gap 2 (PA)"] = 0  # explicitly mark closed
sc2.loc[RDG1] = 0
sc2 = sc2.reindex([s if s != "ABE-5 Wind Gap 2 (PA)" else "ABE-5 Wind Gap 2 (PA) [CLOSED]" for s in sc2.index])
# Rename properly
sc2.index = [s if s != "ABE-5 Wind Gap 2 (PA)" else "ABE-5 Wind Gap 2 (PA) [CLOSED]" for s in sc2.index]
# Add ceiling
CEILING2 = dict(CEILING); CEILING2["ABE-5 Wind Gap 2 (PA) [CLOSED]"] = 0
sc2.insert(0, "PE_Ceiling", [CEILING2.get(s, float("nan")) for s in sc2.index])
peak_pe2 = sc2[MONTHS].max(axis=1)
sc2["Peak Month"] = sc2[MONTHS].apply(lambda r: r.idxmax() if r.max() > 0 else "—", axis=1)
sc2["Peak PE"] = peak_pe2.round(0)
sc2["Peak Util %"] = (peak_pe2 / sc2["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
print(sc2.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# ── Scenario 3: ABE-3 exits → Dossier to ABE-5, rest 50/50 to EWR-9 + RDG-1 ──
print(f"\n=== Scenario 3 — ABE-3 exits, Dossier→ABE-5, rest 50/50 EWR-9 + RDG-1 ===")
abe3 = ne[ne["SiteName"] == "ABE-3 Bethlehem 3 (PA)"]
print(f"  ABE-3 merchants: {abe3['UserId'].nunique()} ({len(abe3):,} rows)")
print(f"    Dossier PE total across months: {abe3[abe3['UserId']==DOSSIER_UID]['PE'].sum():,.0f}")
print(f"    Other ABE-3 PE total:           {abe3[abe3['UserId']!=DOSSIER_UID]['PE'].sum():,.0f}")

# 50/50 split: duplicate other-merchant rows, halve PE+locs in each copy, send to EWR-9 / RDG-1
def _half_split(df_subset, dest_a, dest_b):
    """Split each row 50/50 between dest_a and dest_b, halving all numeric loc + PE columns."""
    half_cols = ["In Units","Out Units","Vol Cuft","PE","Net Units"] + list(PE_FACTOR.keys())
    delta_cols = [f"Δ {c}" for c in half_cols if f"Δ {c}" in df_subset.columns]
    cols_to_half = [c for c in half_cols + delta_cols if c in df_subset.columns]
    a = df_subset.copy(); b = df_subset.copy()
    a[cols_to_half] = a[cols_to_half].astype(float) * 0.5
    b[cols_to_half] = b[cols_to_half].astype(float) * 0.5
    a["SiteName"] = dest_a
    b["SiteName"] = dest_b
    return pd.concat([a, b], ignore_index=True)

# Build sc3 by combining: (ne minus ABE-3) + reassigned Dossier + 50/50-split others
ne_no_abe3 = ne[ne["SiteName"] != "ABE-3 Bethlehem 3 (PA)"].copy()
dossier_abe3 = abe3[abe3["UserId"] == DOSSIER_UID].copy()
dossier_abe3["SiteName"] = "ABE-5 Wind Gap 2 (PA)"
others_abe3 = abe3[abe3["UserId"] != DOSSIER_UID].copy()
others_split = _half_split(others_abe3, "EWR-9 Jackson (NJ)", RDG1)
sc3_df = pd.concat([ne_no_abe3, dossier_abe3, others_split], ignore_index=True)
sc3 = pe_by_site_month(sc3_df)
sc3.index = [s if s != "ABE-3 Bethlehem 3 (PA)" else "ABE-3 Bethlehem 3 (PA) [CLOSED]" for s in sc3.index]
# Ensure all sites present
for s in NE_SITES + [RDG1]:
    label = s if s != "ABE-3 Bethlehem 3 (PA)" else "ABE-3 Bethlehem 3 (PA) [CLOSED]"
    if label not in sc3.index: sc3.loc[label] = 0
# Insert closed-site row explicitly at 0
sc3.loc["ABE-3 Bethlehem 3 (PA) [CLOSED]"] = 0
CEILING3 = dict(CEILING); CEILING3["ABE-3 Bethlehem 3 (PA) [CLOSED]"] = 0
sc3.insert(0, "PE_Ceiling", [CEILING3.get(s, float("nan")) for s in sc3.index])
sc3["Peak Month"] = sc3[MONTHS].idxmax(axis=1)
sc3["Peak PE"] = sc3[MONTHS].max(axis=1).round(0)
sc3["Peak Util %"] = (sc3["Peak PE"] / sc3["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
print(sc3.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# ── Scenario 4: PHL-1, EWR-2, PHL-2 exit → split 1/3 each ABE-1, RDG-1, ABE-5 ─
print(f"\n=== Scenario 4 — PHL-1+EWR-2+PHL-2 exit → 1/3 each ABE-1+RDG-1+ABE-5 ===")
exit_sites_4 = ["PHL-1 Levittown (PA)", "EWR-2 Budd Lake (NJ)", "PHL-2 Trenton (NJ)"]
dest_sites_4 = ["ABE-1 Bethlehem (PA)", RDG1, "ABE-5 Wind Gap 2 (PA)"]
exit_pe = ne[ne["SiteName"].isin(exit_sites_4)]["PE"].sum()
print(f"  Total PE to absorb (Now+future): {exit_pe:,.0f}")
for site in exit_sites_4:
    p = ne[ne["SiteName"]==site]["PE"].sum()
    print(f"    {site:32s} {p:>10,.0f} PE")

def _third_split(df_subset, dests):
    """Split each row evenly across N destinations (N copies, 1/N PE)."""
    n = len(dests)
    half_cols = ["In Units","Out Units","Vol Cuft","PE","Net Units"] + list(PE_FACTOR.keys())
    delta_cols = [f"Δ {c}" for c in half_cols if f"Δ {c}" in df_subset.columns]
    cols_to_scale = [c for c in half_cols + delta_cols if c in df_subset.columns]
    out = []
    for dest in dests:
        c = df_subset.copy()
        c[cols_to_scale] = c[cols_to_scale].astype(float) / n
        c["SiteName"] = dest
        out.append(c)
    return pd.concat(out, ignore_index=True)

ne_no_exit4 = ne[~ne["SiteName"].isin(exit_sites_4)].copy()
exiting = ne[ne["SiteName"].isin(exit_sites_4)].copy()
sc4_df = pd.concat([ne_no_exit4, _third_split(exiting, dest_sites_4)], ignore_index=True)
sc4 = pe_by_site_month(sc4_df)
# Mark closed sites
rename_map = {s: f"{s} [CLOSED]" for s in exit_sites_4}
sc4.index = [rename_map.get(s, s) for s in sc4.index]
for s in NE_SITES:
    label = rename_map.get(s, s)
    if label not in sc4.index: sc4.loc[label] = 0
if RDG1 not in sc4.index: sc4.loc[RDG1] = 0
for closed in rename_map.values():
    sc4.loc[closed] = 0
CEILING4 = dict(CEILING)
for s in exit_sites_4:
    CEILING4[f"{s} [CLOSED]"] = 0
sc4.insert(0, "PE_Ceiling", [CEILING4.get(s, float("nan")) for s in sc4.index])
sc4["Peak Month"] = sc4[MONTHS].idxmax(axis=1)
sc4["Peak PE"] = sc4[MONTHS].max(axis=1).round(0)
sc4["Peak Util %"] = (sc4["Peak PE"] / sc4["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
print(sc4.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# ── Side-by-side delta summary (peak PE per scenario) ────────────────────────
print(f"\n=== Side-by-Side: Peak PE per Site by Scenario ===")
def _peak(p): return p[MONTHS].max(axis=1)
combined = pd.DataFrame({
    "PE_Ceiling": pd.Series(CEILING),
    "S1_Peak":    _peak(baseline),
    "S2_Peak":    _peak(sc2.drop(columns=["PE_Ceiling","Peak Month","Peak PE","Peak Util %"])),
    "S3_Peak":    _peak(sc3.drop(columns=["PE_Ceiling","Peak Month","Peak PE","Peak Util %"])),
    "S4_Peak":    _peak(sc4.drop(columns=["PE_Ceiling","Peak Month","Peak PE","Peak Util %"])),
})
combined["S1_Util%"] = (combined["S1_Peak"] / combined["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
combined["S2_Util%"] = (combined["S2_Peak"] / combined["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
combined["S3_Util%"] = (combined["S3_Peak"] / combined["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
combined["S4_Util%"] = (combined["S4_Peak"] / combined["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
combined = combined.round(0)
print(combined.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# ── Write Excel ──────────────────────────────────────────────────────────────
print(f"\nWriting {DST.name}...", flush=True)
with pd.ExcelWriter(DST, engine="openpyxl") as xw:
    sc1.to_excel(xw, sheet_name="S1_Current_State")
    sc2.to_excel(xw, sheet_name="S2_ABE5_Exit")
    sc3.to_excel(xw, sheet_name="S3_ABE3_Exit")
    sc4.to_excel(xw, sheet_name="S4_PHL_EWR_Exit")
    combined.to_excel(xw, sheet_name="SideBySide_Peak")
print(f"Done: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)
