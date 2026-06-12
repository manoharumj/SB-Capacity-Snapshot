"""Re-run the 4 NE scenarios against the AMOS-normalized gastank.

Source: data/gastank_v2_2026-06-09_amos_normalized.xlsx
Output: data/ne_scenarios_pe_normalized_<today>.xlsx
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
SRC  = DATA / "gastank_v2_2026-06-09_fully_normalized.xlsx"
DST  = DATA / f"ne_scenarios_pe_fully_normalized_{pd.Timestamp.today().date()}.xlsx"

MONTHS = ["Now","Jul 2026","Aug 2026","Sep 2026","Oct 2026","Nov 2026",
          "Dec 2026","Jan 2027","Feb 2027"]
NE_SITES = ["ABE-1 Bethlehem (PA)","ABE-3 Bethlehem 3 (PA)","ABE-4 Wind Gap (PA)",
            "ABE-5 Wind Gap 2 (PA)","EWR-2 Budd Lake (NJ)","EWR-4 Dayton (NJ)",
            "EWR-9 Jackson (NJ)","PHL-1 Levittown (PA)","PHL-2 Trenton (NJ)"]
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

def _ceiling(row):
    occupied_pe  = sum(float(row.get(f"current_{t}", 0) or 0) * PE_FACTOR.get(t, 0) for t in PE_FACTOR)
    occupied_loc = sum(float(row.get(f"current_{t}", 0) or 0) for t in PE_FACTOR)
    if occupied_loc <= 0: return 0.0
    return float(row["TotalLocations"]) * (occupied_pe / occupied_loc)

ne_ss = ss[ss["SiteName"].isin(NE_SITES)].copy()
ne_ss["PE_Ceiling"] = ne_ss.apply(_ceiling, axis=1).round(0)
CEILING = dict(zip(ne_ss["SiteName"], ne_ss["PE_Ceiling"]))
CEILING[RDG1] = float("nan")

def pe_by_site_month(df):
    p = df.groupby(["SiteName","Month"])["PE"].sum().reset_index()
    p = p.pivot(index="SiteName", columns="Month", values="PE").fillna(0)
    return p.reindex(columns=[m for m in MONTHS if m in p.columns], fill_value=0).round(0)

def _attach(p, ceiling_map):
    p = p.copy()
    p.insert(0, "PE_Ceiling", [ceiling_map.get(s, float("nan")) for s in p.index])
    peak = p[MONTHS].max(axis=1)
    p["Peak Month"] = p[MONTHS].apply(lambda r: r.idxmax() if r.max() > 0 else "—", axis=1)
    p["Peak PE"] = peak.round(0)
    p["Peak Util %"] = (peak / p["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
    return p

# S1
baseline = pe_by_site_month(ne)
baseline.loc[RDG1] = 0
sc1 = _attach(baseline, CEILING)
print(f"\n=== S1 — Current State (NORMALIZED) ===")
print(sc1.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# S2: ABE-5 exits, AMOS → ABE-4 (along with other ABE-5 merchants)
sc2_df = ne.copy()
sc2_df.loc[sc2_df["SiteName"] == "ABE-5 Wind Gap 2 (PA)", "SiteName"] = "ABE-4 Wind Gap (PA)"
sc2 = pe_by_site_month(sc2_df)
sc2.loc["ABE-5 Wind Gap 2 (PA) [CLOSED]"] = 0
sc2.loc[RDG1] = 0
C2 = dict(CEILING); C2["ABE-5 Wind Gap 2 (PA) [CLOSED]"] = 0
sc2 = _attach(sc2, C2)
print(f"\n=== S2 — ABE-5 exits, AMOS → ABE-4 ===")
print(sc2.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# S3: ABE-3 exits → Dossier→ABE-5, others 50/50 EWR-9 + RDG-1
def _half(df, a, b):
    cols = ["In Units","Out Units","Vol Cuft","PE","Net Units"] + list(PE_FACTOR.keys())
    cols = [c for c in cols if c in df.columns]
    x = df.copy(); y = df.copy()
    x[cols] = x[cols].astype(float) * 0.5
    y[cols] = y[cols].astype(float) * 0.5
    x["SiteName"] = a; y["SiteName"] = b
    return pd.concat([x, y], ignore_index=True)

abe3 = ne[ne["SiteName"] == "ABE-3 Bethlehem 3 (PA)"]
dossier_abe3 = abe3[abe3["UserId"] == DOSSIER_UID].copy()
dossier_abe3["SiteName"] = "ABE-5 Wind Gap 2 (PA)"
others_abe3 = abe3[abe3["UserId"] != DOSSIER_UID]
sc3_df = pd.concat([ne[ne["SiteName"] != "ABE-3 Bethlehem 3 (PA)"], dossier_abe3,
                    _half(others_abe3, "EWR-9 Jackson (NJ)", RDG1)], ignore_index=True)
sc3 = pe_by_site_month(sc3_df)
sc3.loc["ABE-3 Bethlehem 3 (PA) [CLOSED]"] = 0
if RDG1 not in sc3.index: sc3.loc[RDG1] = 0
C3 = dict(CEILING); C3["ABE-3 Bethlehem 3 (PA) [CLOSED]"] = 0
sc3 = _attach(sc3, C3)
print(f"\n=== S3 — ABE-3 exits → Dossier→ABE-5, rest 50/50 EWR-9 + RDG-1 ===")
print(sc3.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# S4: PHL-1+EWR-2+PHL-2 exit → 1/3 each to ABE-1, RDG-1, ABE-5
def _third(df, dests):
    n = len(dests); cols = ["In Units","Out Units","Vol Cuft","PE","Net Units"] + list(PE_FACTOR.keys())
    cols = [c for c in cols if c in df.columns]
    out = []
    for d in dests:
        c = df.copy(); c[cols] = c[cols].astype(float) / n; c["SiteName"] = d
        out.append(c)
    return pd.concat(out, ignore_index=True)

exit4 = ["PHL-1 Levittown (PA)", "EWR-2 Budd Lake (NJ)", "PHL-2 Trenton (NJ)"]
dest4 = ["ABE-1 Bethlehem (PA)", RDG1, "ABE-5 Wind Gap 2 (PA)"]
exiting4 = ne[ne["SiteName"].isin(exit4)]
sc4_df = pd.concat([ne[~ne["SiteName"].isin(exit4)], _third(exiting4, dest4)], ignore_index=True)
sc4 = pe_by_site_month(sc4_df)
for s in exit4: sc4.loc[f"{s} [CLOSED]"] = 0
if RDG1 not in sc4.index: sc4.loc[RDG1] = 0
C4 = dict(CEILING)
for s in exit4: C4[f"{s} [CLOSED]"] = 0
sc4 = _attach(sc4, C4)
print(f"\n=== S4 — PHL-1+EWR-2+PHL-2 exit → 1/3 each ABE-1+RDG-1+ABE-5 ===")
print(sc4.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

# Side-by-side
def peak(p): return p[MONTHS].max(axis=1)
combined = pd.DataFrame({
    "PE_Ceiling": pd.Series(CEILING),
    "S1_Peak": peak(baseline),
    "S2_Peak": peak(sc2.drop(columns=["PE_Ceiling","Peak Month","Peak PE","Peak Util %"])),
    "S3_Peak": peak(sc3.drop(columns=["PE_Ceiling","Peak Month","Peak PE","Peak Util %"])),
    "S4_Peak": peak(sc4.drop(columns=["PE_Ceiling","Peak Month","Peak PE","Peak Util %"])),
})
for s in ["S1","S2","S3","S4"]:
    combined[f"{s}_Util%"] = (combined[f"{s}_Peak"] / combined["PE_Ceiling"].replace(0, float("nan")) * 100).round(0)
combined = combined.round(0)
print(f"\n=== Side-by-Side Peak PE (NORMALIZED) ===")
print(combined.to_string(float_format=lambda x: f"{x:,.0f}" if pd.notna(x) else "—"))

print(f"\nWriting {DST.name}...", flush=True)
with pd.ExcelWriter(DST, engine="openpyxl") as xw:
    sc1.to_excel(xw, sheet_name="S1_Current_State")
    sc2.to_excel(xw, sheet_name="S2_ABE5_Exit")
    sc3.to_excel(xw, sheet_name="S3_ABE3_Exit")
    sc4.to_excel(xw, sheet_name="S4_PHL_EWR_Exit")
    combined.to_excel(xw, sheet_name="SideBySide_Peak")
print(f"Done: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)
