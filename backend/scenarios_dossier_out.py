"""Re-run View A scenarios with Dossier churning OUT of ABE-3 (~600 pp).

Adjustments:
  * ABE-3 'Now' anchor: subtract Dossier's pro-rata share of Loc Cube Util.
  * ABE-3 forward months: subtract Dossier's gastank Vol Cuft contribution.
  * Also export PDF + console summary.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date, datetime

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
PE_WMS = 60.0
CORRECTION = 0.124 / 0.0375     # 3.31x WMS-to-physical (AMOS-derived)

# Site caps
ABE3_CAP, ABE5_CAP, RDG1_CAP = 4_645, 8_167, 10_000

# AMOS user data
OUTBOUND = {
    2024: {11:25800,12:723828},
    2025: {1:1217496,2:1402758,3:2356326,4:2141424,5:852252,6:477516,
           7:4073214,8:747120,9:784673,10:1942043,11:787020,12:981882},
    2026: {1:1468418,2:875867,3:2201471,4:1071733,5:1381722,6:94752},
}
INBOUND = {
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

# Build AMOS glidepath
start_amos_units = 3_847_922
amos_units_glide = {}
r = start_amos_units
for (y,m) in MONTHS_FWD:
    r = max(r + _fc(INBOUND,y,m) - _fc(OUTBOUND,y,m), 0)
    amos_units_glide[(y,m)] = r

# Load gastank
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)
gt = _open(DATA / f"gastank_v2_{date.today().isoformat()}.xlsx")
ss = pd.read_excel(gt, sheet_name="site_summary")
mm = pd.read_excel(gt, sheet_name="merchant_mom")

import re
def _parse(s):
    m = re.match(r"(\w+) (\d+)", s); mname, yr = m.group(1), int(m.group(2))
    return (yr, {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,"Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}[mname])

month_cols = [c for c in ss.columns if "Vol Cuft" in str(c)]
abe5_row = ss[ss["SiteName"]=="ABE-5 Wind Gap 2 (PA)"].iloc[0]
abe3_row = ss[ss["SiteName"]=="ABE-3 Bethlehem 3 (PA)"].iloc[0]
amos_abe5_mm = mm[(mm["SiteName"]=="ABE-5 Wind Gap 2 (PA)") & (mm["UserId"]==370145)].copy()

# ── Find Dossier @ ABE-3 ──
md = pd.read_excel(_open(DATA/"fallback.xlsx"), sheet_name="merchant_dim")
dossier = md[md["CompanyName"].astype(str).str.contains("dossier", case=False, na=False)]
print("Dossier candidates in merchant_dim:")
print(dossier[["UserId","CompanyName","Merchant_Tenure","Fin_segment"]].to_string(index=False))
# Find the one with inventory at ABE-3
for uid in dossier["UserId"]:
    sub = mm[(mm["SiteName"]=="ABE-3 Bethlehem 3 (PA)") & (mm["UserId"]==uid)]
    if len(sub):
        print(f"  → ABE-3 hit: UserId {uid} has {len(sub)} merchant_mom rows")
DOSSIER_UID = dossier[dossier["UserId"].isin(
    mm[mm["SiteName"]=="ABE-3 Bethlehem 3 (PA)"]["UserId"].unique()
)]["UserId"].iloc[0]
print(f"Using Dossier UserId = {DOSSIER_UID}")

dossier_abe3_mm = mm[(mm["SiteName"]=="ABE-3 Bethlehem 3 (PA)") & (mm["UserId"]==DOSSIER_UID)].copy()
print(f"Dossier @ ABE-3 monthly Vol Cuft (gastank model):")
for _, r in dossier_abe3_mm.iterrows():
    print(f"  {r['Month']:<10s}  {r['Vol Cuft']:>10,.0f} cu ft  ({r['Vol Cuft']/PE_WMS:>6,.0f} WMS-PE)")

# Build per-month adjustments
mvc = {}
for vc in month_cols:
    label = vc.replace("Vol Cuft ", "")
    ym = _parse(label)
    site5 = float(abe5_row[vc]) / PE_WMS
    amos5 = float(amos_abe5_mm[amos_abe5_mm["Month"]==label]["Vol Cuft"].iloc[0]) / PE_WMS if len(amos_abe5_mm[amos_abe5_mm["Month"]==label]) else 0
    non5  = site5 - amos5
    site3 = float(abe3_row[vc]) / PE_WMS
    # Dossier subtraction
    dossier3_PE = float(dossier_abe3_mm[dossier_abe3_mm["Month"]==label]["Vol Cuft"].iloc[0]) / PE_WMS if len(dossier_abe3_mm[dossier_abe3_mm["Month"]==label]) else 0
    site3_adj = site3 - dossier3_PE
    mvc[ym] = {
        "label": label,
        "amos_phys":   amos_units_glide[ym]/1600,
        "non_amos_wms": non5,
        "abe3_orig":   site3,
        "dossier_PE":  dossier3_PE,
        "abe3_adj":    site3_adj,
    }

# Anchors
abe3_now_wms = 3_869
abe5_now_wms = 3_597
amos_now_pp = start_amos_units / 1600
abe5_amos_share = 7_927 / 10_301
amos_now_loc = abe5_now_wms * abe5_amos_share
non_amos_now_wms = abe5_now_wms - amos_now_loc

# Dossier 'Now' anchor: gastank says 2,553 WMS-PE (product cube).
# ABE-3 total product cube = ~4,242 PE; ABE-3 Loc Cube = 3,869 PE.
# Loc Cube share for Dossier = 2,553/4,242 × 3,869 = 2,329 PE
DOSSIER_ABE3_NOW_PRODUCT = float(dossier_abe3_mm[dossier_abe3_mm["Month"]=="Now"]["Vol Cuft"].iloc[0]) / PE_WMS if len(dossier_abe3_mm[dossier_abe3_mm["Month"]=="Now"]) else 2553
ABE3_TOTAL_PRODUCT = 4_242
dossier_now_loc = DOSSIER_ABE3_NOW_PRODUCT / ABE3_TOTAL_PRODUCT * abe3_now_wms
abe3_now_adj = abe3_now_wms - dossier_now_loc

print()
print("="*100)
print("DOSSIER CHURN ADJUSTMENT")
print("="*100)
print(f"Dossier 'Now' product cube share: {DOSSIER_ABE3_NOW_PRODUCT:,.0f} WMS-PE (≈ {DOSSIER_ABE3_NOW_PRODUCT/CORRECTION:,.0f} physical pallets per AMOS ratio)")
print(f"Dossier 'Now' Loc Cube share:     {dossier_now_loc:,.0f} PE  (= {DOSSIER_ABE3_NOW_PRODUCT:.0f}/{ABE3_TOTAL_PRODUCT} × {abe3_now_wms} ABE-3 anchor)")
print(f"User-supplied physical pallets:   ~600 pp")
print(f"Implied Dossier-specific WMS:phys ratio: {DOSSIER_ABE3_NOW_PRODUCT/600:.2f}x  (vs AMOS 3.31x)")
print()
print(f"ABE-3 anchor before Dossier churn: {abe3_now_wms:,.0f} PE")
print(f"ABE-3 anchor after Dossier churn:  {abe3_now_adj:,.0f} PE  (−{dossier_now_loc:,.0f} PE)")
print()
print(f"ABE-3 forward (gastank): orig → adj (Δ Dossier)")
for ym in MONTHS_FWD:
    r = mvc[ym]
    print(f"  {r['label']:<10s}  orig {r['abe3_orig']:>7,.0f} PE  -  Dossier {r['dossier_PE']:>7,.0f} PE  =  adj {r['abe3_adj']:>7,.0f} PE")

# ── View A redo: AMOS physical, others + caps in WMS-PE ──────────────────────
print()
print("="*100)
print("VIEW A (REDO) — AMOS physical pallets, ABE-3 adjusted for Dossier churn, others WMS-PE")
print("="*100)

def _print_scenario(title, cap):
    print(f"\n>> {title}  (cap {cap:,.0f} WMS-PE)")
    print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 adj':>10s} {'Combined':>10s} {'Util %':>8s} {'Status':>8s}")
    combined_now = amos_now_pp + non_amos_now_wms + abe3_now_adj
    util = 100*combined_now/cap
    status = "AT RISK" if util>=85 else "WATCH" if util>=75 else "OK"
    print(f"{'Now':<10s} {amos_now_pp:>10,.0f} {non_amos_now_wms:>14,.0f} {abe3_now_adj:>10,.0f} {combined_now:>10,.0f} {util:>7.1f}% {status:>8s}")
    for ym in MONTHS_FWD:
        r = mvc[ym]
        c = r["amos_phys"] + r["non_amos_wms"] + r["abe3_adj"]
        u = 100*c/cap
        status = "AT RISK" if u>=85 else "WATCH" if u>=75 else "OK"
        print(f"{r['label']:<10s} {r['amos_phys']:>10,.0f} {r['non_amos_wms']:>14,.0f} {r['abe3_adj']:>10,.0f} {c:>10,.0f} {u:>7.1f}% {status:>8s}")

_print_scenario("Scenario 1: ABE-3 -> ABE-5", ABE5_CAP)
_print_scenario("Scenario 2: ABE-3 + ABE-5 -> RDG-1", RDG1_CAP)
print(f"\n>> Scenario 3: ABE-5 -> ABE-3  (cap {ABE3_CAP:,.0f} WMS-PE, expansion view)")
print(f"{'Period':<10s} {'AMOS phys':>10s} {'ABE-5 nonAMOS':>14s} {'ABE-3 adj':>10s} {'Combined':>10s} {'Util %':>8s} {'Expansion':>10s}")
combined_now = amos_now_pp + non_amos_now_wms + abe3_now_adj
util = 100*combined_now/ABE3_CAP
need = max(combined_now - ABE3_CAP, 0)
peak_need = need
print(f"{'Now':<10s} {amos_now_pp:>10,.0f} {non_amos_now_wms:>14,.0f} {abe3_now_adj:>10,.0f} {combined_now:>10,.0f} {util:>7.1f}% {need:>10,.0f}")
for ym in MONTHS_FWD:
    r = mvc[ym]
    c = r["amos_phys"] + r["non_amos_wms"] + r["abe3_adj"]
    u = 100*c/ABE3_CAP
    n = max(c - ABE3_CAP, 0)
    if n > peak_need: peak_need = n
    print(f"{r['label']:<10s} {r['amos_phys']:>10,.0f} {r['non_amos_wms']:>14,.0f} {r['abe3_adj']:>10,.0f} {c:>10,.0f} {u:>7.1f}% {n:>10,.0f}")
print(f"\nPeak expansion need (post-Dossier churn): {peak_need:,.0f}  (mixed units)")

# ── PDF ────────────────────────────────────────────────────────────────────
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak

OUT = DATA / f"northeast_scenarios_dossier_out_{date.today().isoformat()}.pdf"
doc = SimpleDocTemplate(str(OUT), pagesize=landscape(letter),
                        leftMargin=0.4*inch, rightMargin=0.4*inch,
                        topMargin=0.4*inch, bottomMargin=0.4*inch)
styles = getSampleStyleSheet()
h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=16, spaceAfter=8)
h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=13, spaceAfter=6)
h3 = ParagraphStyle("h3", parent=styles["Heading3"], fontSize=11, spaceAfter=4)
body = ParagraphStyle("body", parent=styles["Normal"], fontSize=9, leading=11)
small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10, textColor=colors.HexColor("#6e6e73"))
caveat = ParagraphStyle("caveat", parent=styles["Normal"], fontSize=9, leading=11,
                        textColor=colors.HexColor("#8a5400"), backColor=colors.HexColor("#fff5d6"),
                        borderPadding=6, leftIndent=4, rightIndent=4)
churnbox = ParagraphStyle("churn", parent=styles["Normal"], fontSize=9, leading=11,
                        textColor=colors.HexColor("#003e8f"), backColor=colors.HexColor("#d0e7ff"),
                        borderPadding=6, leftIndent=4, rightIndent=4)

el = []
el.append(Paragraph("Northeast Scenarios — REVISED for Dossier Churn at ABE-3", h1))
el.append(Paragraph(f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  View A only (AMOS physical pallets, others + site caps in WMS-PE)", small))
el.append(Spacer(1, 0.1*inch))

# Churn callout
el.append(Paragraph(
    f"<b>Dossier churn assumption</b>: ~600 physical pallets leaving ABE-3. "
    f"In gastank model, Dossier @ ABE-3 = {DOSSIER_ABE3_NOW_PRODUCT:,.0f} WMS-PE today "
    f"(implied {DOSSIER_ABE3_NOW_PRODUCT/600:.1f}× WMS-to-physical ratio for Dossier — vs 3.31× for AMOS). "
    f"Adjustment: subtract Dossier's full monthly Vol Cuft from ABE-3 in every period. "
    f"ABE-3 'Now' Loc Cube anchor drops {abe3_now_wms:.0f} → {abe3_now_adj:.0f} PE (−{dossier_now_loc:.0f} PE).",
    churnbox))
el.append(Spacer(1, 0.1*inch))

# Dossier subtraction table
el.append(Paragraph("Dossier @ ABE-3 — monthly subtraction (from gastank merchant_mom)", h3))
ds_data = [["Period", "ABE-3 orig (WMS-PE)", "Dossier (WMS-PE)", "ABE-3 adj (WMS-PE)"]]
ds_data.append(["Now", f"{abe3_now_wms:,.0f}", f"{dossier_now_loc:,.0f}", f"{abe3_now_adj:,.0f}"])
for ym in MONTHS_FWD:
    r = mvc[ym]
    ds_data.append([r["label"], f"{r['abe3_orig']:,.0f}", f"{r['dossier_PE']:,.0f}", f"{r['abe3_adj']:,.0f}"])
t = Table(ds_data, colWidths=[0.9*inch, 1.6*inch, 1.6*inch, 1.6*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),9),
    ("ALIGN",(0,0),(0,-1),"LEFT"),
    ("ALIGN",(1,0),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
]))
el.append(t)
el.append(PageBreak())

# View A scenarios
def _table(title, cap, expansion=False):
    el.append(Paragraph(title, h3))
    cols = ["Period","AMOS phys","ABE-5 nonAMOS","ABE-3 adj","Combined","Util %",
            "Expansion" if expansion else "Status"]
    data = [cols]
    rows = []
    # Now
    c = amos_now_pp + non_amos_now_wms + abe3_now_adj
    u = 100*c/cap
    rows.append({"period":"Now","amos":amos_now_pp,"non5":non_amos_now_wms,"abe3":abe3_now_adj,
                 "c":c,"u":u,"need":max(c-cap,0)})
    for ym in MONTHS_FWD:
        r = mvc[ym]
        cc = r["amos_phys"] + r["non_amos_wms"] + r["abe3_adj"]
        uu = 100*cc/cap
        rows.append({"period":r["label"],"amos":r["amos_phys"],"non5":r["non_amos_wms"],
                     "abe3":r["abe3_adj"],"c":cc,"u":uu,"need":max(cc-cap,0)})
    for r in rows:
        status_txt = f"+{r['need']:,.0f}" if expansion else ("AT RISK" if r["u"]>=85 else "WATCH" if r["u"]>=75 else "OK")
        data.append([r["period"], f"{r['amos']:,.0f}", f"{r['non5']:,.0f}", f"{r['abe3']:,.0f}",
                     f"{r['c']:,.0f}", f"{r['u']:.1f}%", status_txt])
    t = Table(data, colWidths=[0.7*inch,0.9*inch,1.3*inch,0.9*inch,1.0*inch,0.8*inch,1.0*inch])
    style = [
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
        ("TEXTCOLOR",(0,0),(-1,0),colors.white),
        ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
        ("FONTSIZE",(0,0),(-1,-1),8.5),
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
    el.append(Spacer(1, 0.12*inch))

el.append(Paragraph("View A (REDO) — with Dossier churning OUT of ABE-3", h2))
_table("Scenario 1: Merge ABE-3 → ABE-5  (cap 8,167 WMS-PE)", ABE5_CAP)
_table("Scenario 2: ABE-3 + ABE-5 → RDG-1  (cap 10,000 WMS-PE)", RDG1_CAP)
_table("Scenario 3: ABE-5 → ABE-3  (cap 4,645 WMS-PE — expansion view)", ABE3_CAP, expansion=True)
el.append(Spacer(1, 0.1*inch))
el.append(Paragraph(
    "<b>Compare to pre-churn (prior PDF):</b> Scenario 2 'Now' goes from 71% → 47% (with Dossier out). "
    "Forward months still over capacity due to AMOS ABE-5 projection — but ABE-3 contribution drops 2,329 PE today "
    "and ~2,000-3,200 PE forward.",
    caveat))

doc.build(el)
print(f"\nPDF: {OUT}")
print(f"Size: {OUT.stat().st_size/1024:,.0f} KB")
