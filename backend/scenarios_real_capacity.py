"""Northeast scenarios using REAL physical capacity from customer dashboard.

Everything in LOCATION COUNT (matches dashboard 70.9% / 38.4% util numbers).
   - ABE-3 cap: 10,838 locations (3,886 pallet + 686 half + 70 bulk + 3,330 shelf + 2,866 bin)
   - ABE-5 cap:  8,684 locations (247 pallet + 7,335 double + 424 tall + 630 shelf + 48 bin)
   - RDG-1 cap: 10,000 locations (assumption)
   - Dossier @ ABE-3: 1,977 locations (queried)
   - AMOS @ ABE-5: queried from user_breakdown, scaled forward by units forecast
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date, datetime

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"

# ── Real physical capacity (from customer dashboard snapshots) ──
ABE3_CAP_LOC  = 10_838     # total pickable+overflow locations
ABE3_NOW_OCC  =  7_687     # currently occupied
ABE5_CAP_LOC  =  8_684
ABE5_NOW_OCC  =  3_332
RDG1_CAP_LOC  = 10_000     # customer estimate (Innovation Center coming live Apr '26)

# ── AMOS forecast data (customer-supplied) ──
OUTBOUND = {
    2024: {11:25800,12:723828},
    2025: {1:1217496,2:1402758,3:2356326,4:2141424,5:852252,6:477516,
           7:4073214,8:747120,9:784673,10:1942043,11:787020,12:981882},
    2026: {1:1468418,2:875867,3:2201471,4:1071733,5:1381722,6:94752},
}
# ABE-5 site-level inbound ACTUALS (customer-supplied — may include all merchants)
INBOUND_ACTUALS_SITE = {
    2025: {1:182118,2:1923693,3:2274246,4:850830,5:1012758,6:436152,
           7:2404784,8:3959555,9:481270,10:2185932,11:2374488,12:946080},
    2026: {1:275190,2:158784,3:956604,4:241672,5:174772},
}
# AMOS IB forecast (kept for comparison)
INBOUND_AMOS_FCAST = {
    2024: {10:1895991,11:639872,12:1050476},
    2025: {1:1749492,2:2459541,3:1557078,4:972198,5:1072710,6:249624,
           7:2999348,8:4861655,9:3103847,10:2625528,11:1674000,12:1554720},
    2026: {1:312570,2:162624,3:903324,4:294952,5:174772},
}
MONTHS_FWD = [(2026, m) for m in [7,8,9,10,11,12]] + [(2027,1),(2027,2)]
def _fc(t, y, m):
    if y == 2027 and t.get(2026,{}).get(m) is not None: return t[2026][m]
    if t.get(2026,{}).get(m) is not None: return t[2026][m]
    if t.get(2025,{}).get(m) is not None: return t[2025][m]
    return t.get(2024,{}).get(m, 0)

# ── Query AMOS @ ABE-5 and Dossier @ ABE-3 current state ──
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)
xl = _open(DATA / "fallback.xlsx")
ub = pd.read_excel(xl, sheet_name="user_breakdown")
ub["weekstart"] = pd.to_datetime(ub["weekstart"])

amos_abe5 = ub[(ub["UserId"]==370145) & (ub["SiteName"]=="ABE-5 Wind Gap 2 (PA)")].copy()
latest_w = amos_abe5["weekstart"].max()
amos_latest = amos_abe5[amos_abe5["weekstart"]==latest_w]
AMOS_NOW_UNITS = float(amos_latest["units_stored"].sum())
AMOS_NOW_LOCS  = float(amos_latest["loc_count"].sum())
AMOS_UNITS_PER_LOC = AMOS_NOW_UNITS / max(AMOS_NOW_LOCS, 1)
print(f"AMOS @ ABE-5 current (week {latest_w.date()}):")
print(f"  Units stored:       {AMOS_NOW_UNITS:>12,.0f}")
print(f"  Locations occupied: {AMOS_NOW_LOCS:>12,.0f}")
print(f"  Units per location: {AMOS_UNITS_PER_LOC:>12,.0f}")
print(f"  Loc breakdown:")
for _, r in amos_latest.iterrows():
    print(f"    TypeId {int(r['TypeId'])}:  {int(r['loc_count']):>5} locs   {int(r['units_stored']):>10,} units")

dossier_abe3 = ub[(ub["UserId"]==219650) & (ub["SiteName"]=="ABE-3 Bethlehem 3 (PA)")].copy()
dossier_latest = dossier_abe3[dossier_abe3["weekstart"]==dossier_abe3["weekstart"].max()]
DOSSIER_NOW_LOCS = float(dossier_latest["loc_count"].sum())
DOSSIER_PALLET_LOCS = float(dossier_latest[dossier_latest["TypeId"]==2]["loc_count"].sum())
print(f"\nDossier @ ABE-3 current:")
print(f"  Total locations:    {DOSSIER_NOW_LOCS:>12,.0f}")
print(f"  Pallet (TypeId 2):  {DOSSIER_PALLET_LOCS:>12,.0f}  ← user said ~600 but actual is {DOSSIER_PALLET_LOCS:.0f}")

# ── Build AMOS @ ABE-5 forward LOCATION projection ──
# Approach: project units forward via forecast, scale linearly by units/loc ratio.
print()
print("=" * 100)
print(f"AMOS @ ABE-5 — LOCATION COUNT projection (linear units→locs at {AMOS_UNITS_PER_LOC:,.0f} u/loc)")
print("=" * 100)
print(f"{'Month':<10s} {'In units':>12s} {'Out units':>12s} {'Net units':>14s} {'End units':>14s} {'Locations':>10s}")
running = AMOS_NOW_UNITS
amos_locs_glide = {("Now", "Now"): AMOS_NOW_LOCS}
print(f"{'Now':<10s} {'-':>12s} {'-':>12s} {'-':>14s} {int(AMOS_NOW_UNITS):>14,} {AMOS_NOW_LOCS:>10,.0f}")
for (y,m) in MONTHS_FWD:
    in_u  = _fc(INBOUND_AMOS_FCAST, y, m)
    out_u = _fc(OUTBOUND, y, m)
    running = max(running + in_u - out_u, 0)
    locs = running / AMOS_UNITS_PER_LOC
    amos_locs_glide[(y,m)] = locs
    print(f"{y}-{m:02d}     {in_u:>12,} {out_u:>12,} {in_u-out_u:>+14,} {int(running):>14,} {locs:>10,.0f}")

amos_peak_loc = max(amos_locs_glide.values())
amos_peak_when = max(amos_locs_glide, key=amos_locs_glide.get)
print(f"\nAMOS @ ABE-5 peak locations: {amos_peak_loc:,.0f} in {amos_peak_when}")

# Non-AMOS @ ABE-5 stays at current (no growth assumption — conservative)
NON_AMOS_ABE5_LOCS = ABE5_NOW_OCC - AMOS_NOW_LOCS
print(f"\nNon-AMOS @ ABE-5 occupied locations:  {NON_AMOS_ABE5_LOCS:,.0f}  (assumed flat through scenario horizon)")

# ABE-3 with Dossier churn
ABE3_AFTER_DOSSIER = ABE3_NOW_OCC - DOSSIER_NOW_LOCS
print(f"ABE-3 after Dossier churn:            {ABE3_AFTER_DOSSIER:,.0f}  ({100*ABE3_AFTER_DOSSIER/ABE3_CAP_LOC:.1f}% of {ABE3_CAP_LOC:,} cap)")

# ── Scenarios in LOCATION COUNT ──
def _print(title, cap, get_combined, expansion=False):
    print(f"\n>> {title}  (cap = {cap:,} locations)")
    cols = ["Period","AMOS locs","ABE-5 nonAMOS","ABE-3 (adj)","Combined","Util %"]
    cols.append("Expansion" if expansion else "Status")
    print(f"{cols[0]:<10s} {cols[1]:>10s} {cols[2]:>14s} {cols[3]:>12s} {cols[4]:>10s} {cols[5]:>8s} {cols[6]:>10s}")
    # Now
    amos = AMOS_NOW_LOCS
    non5 = NON_AMOS_ABE5_LOCS
    abe3 = ABE3_AFTER_DOSSIER
    c, u, n = get_combined(amos, non5, abe3, cap)
    s = f"+{n:,.0f}" if expansion else ("AT RISK" if u>=85 else "WATCH" if u>=75 else "OK")
    print(f"{'Now':<10s} {amos:>10,.0f} {non5:>14,.0f} {abe3:>12,.0f} {c:>10,.0f} {u:>7.1f}% {s:>10s}")
    # Forward
    for ym in MONTHS_FWD:
        amos_fwd = amos_locs_glide[ym]
        c, u, n = get_combined(amos_fwd, non5, abe3, cap)
        s = f"+{n:,.0f}" if expansion else ("AT RISK" if u>=85 else "WATCH" if u>=75 else "OK")
        print(f"{ym[0]}-{ym[1]:02d}     {amos_fwd:>10,.0f} {non5:>14,.0f} {abe3:>12,.0f} {c:>10,.0f} {u:>7.1f}% {s:>10s}")

def _scn1(amos, non5, abe3, cap):
    combined = amos + non5 + abe3
    return combined, 100*combined/cap, max(combined-cap,0)
def _scn2(amos, non5, abe3, cap):
    combined = amos + non5 + abe3
    return combined, 100*combined/cap, max(combined-cap,0)
def _scn3(amos, non5, abe3, cap):
    combined = amos + non5 + abe3
    return combined, 100*combined/cap, max(combined-cap,0)

print("\n" + "=" * 100)
print("SCENARIOS — LOCATION COUNT (matches dashboard convention)")
print("=" * 100)
_print("Scenario 1: ABE-3 → ABE-5 (cap 8,684 locs)", ABE5_CAP_LOC, _scn1)
_print("Scenario 2: ABE-3 + ABE-5 → RDG-1 (cap 10,000 locs)", RDG1_CAP_LOC, _scn2)
_print("Scenario 3: ABE-5 → ABE-3 (cap 10,838 locs — expansion view)", ABE3_CAP_LOC, _scn3, expansion=True)

# ── PDF ──
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak

OUT = DATA / f"northeast_scenarios_LOCATIONS_{date.today().isoformat()}.pdf"
doc = SimpleDocTemplate(str(OUT), pagesize=landscape(letter),
                        leftMargin=0.4*inch, rightMargin=0.4*inch,
                        topMargin=0.4*inch, bottomMargin=0.4*inch)
styles = getSampleStyleSheet()
h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=16, spaceAfter=8)
h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=13, spaceAfter=6)
h3 = ParagraphStyle("h3", parent=styles["Heading3"], fontSize=11, spaceAfter=4)
body = ParagraphStyle("body", parent=styles["Normal"], fontSize=9, leading=11)
small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10, textColor=colors.HexColor("#6e6e73"))
churnbox = ParagraphStyle("churn", parent=styles["Normal"], fontSize=9, leading=11,
                        textColor=colors.HexColor("#003e8f"), backColor=colors.HexColor("#d0e7ff"),
                        borderPadding=6, leftIndent=4, rightIndent=4)
caveat = ParagraphStyle("caveat", parent=styles["Normal"], fontSize=9, leading=11,
                        textColor=colors.HexColor("#8a5400"), backColor=colors.HexColor("#fff5d6"),
                        borderPadding=6, leftIndent=4, rightIndent=4)

el = []
el.append(Paragraph("Northeast Capacity Scenarios — LOCATION COUNT basis", h1))
el.append(Paragraph(
    f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  All numbers in physical location count (matches customer dashboard 70.9% / 38.4% util).",
    small))
el.append(Spacer(1, 0.1*inch))

# Site capacity table
el.append(Paragraph("Site Physical Capacity (from customer dashboard)", h2))
sc_data = [
    ["Site","Type","Capacity (locs)","Occupied","Util %","Notes"],
    ["ABE-3 Bethlehem 3", "Bin", "2,866", "1,192", "41.6%", ""],
    ["", "Shelf", "3,330", "2,675", "80.3%", ""],
    ["", "Pallet", "3,886", "3,195", "82.2%", ""],
    ["", "Half pallet", "686", "586", "85.4%", ""],
    ["", "Bulk pallet", "70", "39", "55.7%", ""],
    ["", "TOTAL", "10,838", "7,687", "70.9%", "site overall"],
    ["ABE-5 Wind Gap 2", "Bin", "48", "46", "95.8%", ""],
    ["", "Shelf", "630", "0", "0.0%", "empty — opportunity"],
    ["", "Pallet", "247", "2", "0.8%", "essentially empty"],
    ["", "Double pallet", "7,335", "2,954", "40.3%", "dominant capacity"],
    ["", "Tall pallet", "424", "330", "77.8%", ""],
    ["", "TOTAL", "8,684", "3,332", "38.4%", "site overall"],
    ["RDG-1 Bethlehem 4", "Customer estimate", "10,000", "0", "0%", "live Apr '26"],
]
t = Table(sc_data, colWidths=[1.6*inch, 1.2*inch, 1.0*inch, 1.0*inch, 0.8*inch, 1.7*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(2,1),(4,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("BACKGROUND",(0,6),(-1,6),colors.HexColor("#e8f0fe")),
    ("BACKGROUND",(0,12),(-1,12),colors.HexColor("#e8f0fe")),
    ("FONTNAME",(0,6),(-1,6),"Helvetica-Bold"),
    ("FONTNAME",(0,12),(-1,12),"Helvetica-Bold"),
]))
el.append(t)
el.append(Spacer(1, 0.15*inch))

# Dossier churn box
el.append(Paragraph(
    f"<b>Dossier churn (UserId 219650)</b>: actual footprint = {DOSSIER_NOW_LOCS:,.0f} locations at ABE-3 "
    f"(of which {DOSSIER_PALLET_LOCS:,.0f} are full pallet positions — actual count, not the ~600 estimate). "
    f"On churn, ABE-3 occupied drops {ABE3_NOW_OCC:,} → {ABE3_AFTER_DOSSIER:,.0f} ({100*ABE3_AFTER_DOSSIER/ABE3_CAP_LOC:.1f}% util).",
    churnbox))
el.append(PageBreak())

# AMOS Glidepath in locations
el.append(Paragraph(f"AMOS @ ABE-5 — Location-Count Projection", h2))
el.append(Paragraph(
    f"Current AMOS @ ABE-5: {AMOS_NOW_UNITS:,.0f} units in {AMOS_NOW_LOCS:,.0f} locations = "
    f"{AMOS_UNITS_PER_LOC:,.0f} units/location. Forward: units forecast (2025 same-month for Jul-Dec '26, "
    f"2026 actuals for Jan-Feb '27) scaled by current units/loc ratio.",
    small))
glide = [["Month","In units","Out units","Net units","End units","Locations","Util ABE-5"]]
glide.append(["Now","-","-","-",f"{int(AMOS_NOW_UNITS):,}",f"{AMOS_NOW_LOCS:,.0f}",
              f"{100*(AMOS_NOW_LOCS+NON_AMOS_ABE5_LOCS)/ABE5_CAP_LOC:.1f}%"])
for (y,m) in MONTHS_FWD:
    in_u = _fc(INBOUND_AMOS_FCAST,y,m); out_u = _fc(OUTBOUND,y,m); net = in_u-out_u
    locs = amos_locs_glide[(y,m)]
    util = 100*(locs+NON_AMOS_ABE5_LOCS)/ABE5_CAP_LOC
    glide.append([f"{y}-{m:02d}", f"{in_u:,}", f"{out_u:,}", f"{net:+,}",
                  f"{int(amos_locs_glide[(y,m)]*AMOS_UNITS_PER_LOC):,}",
                  f"{locs:,.0f}", f"{util:.1f}%"])
t = Table(glide, colWidths=[0.7*inch, 1.1*inch, 1.1*inch, 1.2*inch, 1.3*inch, 1.0*inch, 1.0*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),9),
    ("ALIGN",(1,0),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
    ("BACKGROUND",(0,7),(-1,7),colors.HexColor("#ffd6d3")),
]))
el.append(t)
el.append(Spacer(1, 0.1*inch))
el.append(Paragraph(
    f"<b>AMOS @ ABE-5 peak</b>: {amos_peak_loc:,.0f} locations in {amos_peak_when[0]}-{amos_peak_when[1]:02d}. "
    f"That's {100*amos_peak_loc/ABE5_CAP_LOC:.1f}% of ABE-5's 8,684 total locations by AMOS alone.",
    body))
el.append(PageBreak())

# Scenarios
el.append(Paragraph("Scenarios — All in Location Count", h2))
el.append(Paragraph(
    "AMOS @ ABE-5 forward = units forecast scaled by units/location ratio. "
    "Non-AMOS @ ABE-5 assumed flat at current occupancy. ABE-3 has Dossier removed.",
    small))
el.append(Spacer(1, 0.05*inch))

def _scn_table(title, cap, expansion=False):
    el.append(Paragraph(title, h3))
    cols = ["Period","AMOS locs","ABE-5 nonAMOS","ABE-3 (-Dossier)","Combined","Util %",
            "Expansion" if expansion else "Status"]
    rows = []
    # Now
    c = AMOS_NOW_LOCS + NON_AMOS_ABE5_LOCS + ABE3_AFTER_DOSSIER
    u = 100*c/cap; n = max(c-cap, 0)
    rows.append({"period":"Now","amos":AMOS_NOW_LOCS,"non5":NON_AMOS_ABE5_LOCS,
                 "abe3":ABE3_AFTER_DOSSIER,"c":c,"u":u,"n":n})
    for ym in MONTHS_FWD:
        amos = amos_locs_glide[ym]
        c = amos + NON_AMOS_ABE5_LOCS + ABE3_AFTER_DOSSIER
        u = 100*c/cap; n = max(c-cap, 0)
        rows.append({"period":f"{ym[0]}-{ym[1]:02d}","amos":amos,"non5":NON_AMOS_ABE5_LOCS,
                     "abe3":ABE3_AFTER_DOSSIER,"c":c,"u":u,"n":n})
    data = [cols]
    for r in rows:
        status_txt = f"+{r['n']:,.0f}" if expansion else ("AT RISK" if r["u"]>=85 else "WATCH" if r["u"]>=75 else "OK")
        data.append([r["period"], f"{r['amos']:,.0f}", f"{r['non5']:,.0f}", f"{r['abe3']:,.0f}",
                     f"{r['c']:,.0f}", f"{r['u']:.1f}%", status_txt])
    t = Table(data, colWidths=[0.7*inch,0.9*inch,1.2*inch,1.2*inch,1.0*inch,0.8*inch,1.0*inch])
    style = [
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
        ("TEXTCOLOR",(0,0),(-1,0),colors.white),
        ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
        ("FONTSIZE",(0,0),(-1,-1),9),
        ("ALIGN",(1,0),(-1,-1),"RIGHT"),
        ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ]
    for i, rr in enumerate(rows, start=1):
        if rr["u"] >= 85:
            style.append(("BACKGROUND",(0,i),(-1,i), colors.HexColor("#ffd6d3")))
        elif rr["u"] >= 75:
            style.append(("BACKGROUND",(0,i),(-1,i), colors.HexColor("#fde7c4")))
        else:
            style.append(("BACKGROUND",(0,i),(-1,i), colors.HexColor("#d4f4dd")))
    t.setStyle(TableStyle(style))
    el.append(t)
    el.append(Spacer(1, 0.1*inch))

_scn_table("Scenario 1: ABE-3 → ABE-5  (cap 8,684 locations)", ABE5_CAP_LOC)
_scn_table("Scenario 2: ABE-3 + ABE-5 → RDG-1  (cap 10,000 locations)", RDG1_CAP_LOC)
_scn_table("Scenario 3: ABE-5 → ABE-3  (cap 10,838 locations — expansion view)", ABE3_CAP_LOC, expansion=True)
el.append(PageBreak())

# Methodology
el.append(Paragraph("Methodology & Caveats", h2))
notes = [
    f"<b>Location-count basis</b>: Matches your dashboard convention (ABE-3 70.9% / ABE-5 38.4%). All capacities and occupancies in TOTAL physical location count, not WMS-cube PE.",
    f"<b>AMOS @ ABE-5 location projection</b>: Linear scaling. Current = {AMOS_NOW_UNITS:,.0f} units in {AMOS_NOW_LOCS:,.0f} locs ({AMOS_UNITS_PER_LOC:,.0f} u/loc). Future units → divide by same ratio. Assumes AMOS keeps same location-type mix (double-pallet dominant at ABE-5).",
    f"<b>Dossier @ ABE-3 churn</b>: {DOSSIER_NOW_LOCS:,.0f} actual locations across 5 location types ({DOSSIER_PALLET_LOCS:,.0f} are full pallet positions). All freed on churn.",
    f"<b>Non-AMOS @ ABE-5</b>: {NON_AMOS_ABE5_LOCS:,.0f} locations (= site total {ABE5_NOW_OCC:,} − AMOS {AMOS_NOW_LOCS:,.0f}). Assumed flat through 8-month horizon (conservative — no growth or churn modeled for others).",
    f"<b>AMOS H1 2026 YoY trend</b>: H1 2026 inbound collapsed ~75-95% vs H1 2025. Forward forecast still uses 2025 H2 same-month (conservative for capacity planning). Recency-weighted alt would show AMOS draining at ABE-5.",
    f"<b>RDG-1</b>: 10,000 location estimate (customer-supplied) — site live Apr '26, no real map yet.",
]
for n in notes:
    el.append(Paragraph(n, body))
    el.append(Spacer(1, 0.06*inch))

doc.build(el)
print(f"\nPDF: {OUT}")
print(f"Size: {OUT.stat().st_size/1024:,.0f} KB")
