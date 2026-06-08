"""Consolidated final PDF — Northeast scenarios.
   - View A only (mixed units: AMOS physical pallets, everyone else + site caps WMS-PE)
   - Dossier churn applied at ABE-3
   - Merchant drivers shown in WMS-PE only (no per-merchant physical pallet column)
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date, datetime

from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
PE_WMS = 60.0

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

# AMOS glidepath (physical pallets, UPP=1600)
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

# Dossier UID (Mid-Market with ABE-3 inventory)
DOSSIER_UID = 219650
dossier_abe3_mm = mm[(mm["SiteName"]=="ABE-3 Bethlehem 3 (PA)") & (mm["UserId"]==DOSSIER_UID)].copy()

# Build mvc with Dossier churn applied
mvc = {}
for vc in month_cols:
    label = vc.replace("Vol Cuft ", "")
    ym = _parse(label)
    site5 = float(abe5_row[vc]) / PE_WMS
    amos5 = float(amos_abe5_mm[amos_abe5_mm["Month"]==label]["Vol Cuft"].iloc[0]) / PE_WMS if len(amos_abe5_mm[amos_abe5_mm["Month"]==label]) else 0
    non5  = site5 - amos5
    site3 = float(abe3_row[vc]) / PE_WMS
    dossier3 = float(dossier_abe3_mm[dossier_abe3_mm["Month"]==label]["Vol Cuft"].iloc[0]) / PE_WMS if len(dossier_abe3_mm[dossier_abe3_mm["Month"]==label]) else 0
    mvc[ym] = {
        "label": label,
        "amos_phys": amos_units_glide[ym]/1600,
        "non_amos_wms": non5,
        "abe3_orig": site3,
        "dossier_PE": dossier3,
        "abe3_adj": site3 - dossier3,
    }

# Now anchors
abe3_now_wms = 3_869
abe5_now_wms = 3_597
amos_now_pp = start_amos_units / 1600
amos_share = 7_927 / 10_301
amos_now_loc = abe5_now_wms * amos_share
non_amos_now_wms = abe5_now_wms - amos_now_loc

DOSSIER_NOW_PRODUCT = float(dossier_abe3_mm[dossier_abe3_mm["Month"]=="Now"]["Vol Cuft"].iloc[0]) / PE_WMS if len(dossier_abe3_mm[dossier_abe3_mm["Month"]=="Now"]) else 2553
ABE3_TOTAL_PRODUCT = 4_242
dossier_now_loc = DOSSIER_NOW_PRODUCT / ABE3_TOTAL_PRODUCT * abe3_now_wms
abe3_now_adj = abe3_now_wms - dossier_now_loc

# Top merchant drivers (WMS-PE only)
def _top_drivers(site, top_n=10):
    sub = mm[mm["SiteName"] == site].copy()
    pivot = sub.pivot_table(index=["UserId","CompanyName"], columns="Month", values="Vol Cuft", aggfunc="sum", fill_value=0)
    if "Now" not in pivot.columns or "Dec 2026" not in pivot.columns: return pd.DataFrame()
    pivot["now_PE"]   = pivot["Now"] / PE_WMS
    pivot["dec_PE"]   = pivot["Dec 2026"] / PE_WMS
    pivot["delta_PE"] = (pivot["Dec 2026"] - pivot["Now"]) / PE_WMS
    return pivot.sort_values("delta_PE", ascending=False).head(top_n).reset_index()

abe3_drivers = _top_drivers("ABE-3 Bethlehem 3 (PA)")
abe5_drivers = _top_drivers("ABE-5 Wind Gap 2 (PA)")

# ── PDF ────
OUT = DATA / f"northeast_scenarios_FINAL_{date.today().isoformat()}.pdf"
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

# ── Header ──
el.append(Paragraph("Northeast Capacity Scenarios — ABE-3 / ABE-5 / RDG-1", h1))
el.append(Paragraph(f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  View A only (AMOS in physical pallets; everyone else + site caps in WMS-PE)  ·  Dossier churn applied at ABE-3", small))
el.append(Spacer(1, 0.1*inch))

# ── Churn callout ──
el.append(Paragraph(
    f"<b>Dossier churn (UserId 219650)</b>: gastank model has Dossier @ ABE-3 = {DOSSIER_NOW_PRODUCT:,.0f} WMS-PE today. "
    f"Customer-reported physical footprint ≈ 600 pallets (Dossier UPP differs from AMOS — densities vary per merchant; "
    f"a single physical-pallet conversion ratio cannot be applied network-wide). "
    f"Adjustment: subtract Dossier's monthly Vol Cuft from ABE-3 in every period. "
    f"ABE-3 'Now' Loc Cube anchor drops {abe3_now_wms:.0f} → {abe3_now_adj:.0f} PE.",
    churnbox))
el.append(Spacer(1, 0.15*inch))

# ── Top merchant drivers ABE-5 ──
el.append(Paragraph("Top Merchant Drivers — Growth to Dec '26 (WMS-PE, gastank model)", h2))
el.append(Paragraph("<b>ABE-5 Wind Gap 2 (PA) — top growth drivers</b>", h3))
data = [["Rank","Merchant (UserId)","Now (WMS-PE)","Dec '26 (WMS-PE)","Δ PE"]]
for i, r in abe5_drivers.iterrows():
    name = (r["CompanyName"] or f"UID {r['UserId']}")[:40]
    marker = " *USER OVERLAY for AMOS — see physical glide below*" if int(r["UserId"])==370145 else ""
    data.append([str(i+1), f"{name}{marker} ({int(r['UserId'])})",
                 f"{r['now_PE']:,.0f}", f"{r['dec_PE']:,.0f}", f"{r['delta_PE']:+,.0f}"])
t = Table(data, colWidths=[0.4*inch, 4.0*inch, 1.3*inch, 1.4*inch, 1.0*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(0,0),(0,-1),"CENTER"),
    ("ALIGN",(2,0),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
]))
el.append(t)
el.append(Spacer(1, 0.1*inch))

# ── Top merchant drivers ABE-3 ──
el.append(Paragraph("<b>ABE-3 Bethlehem 3 (PA) — top growth drivers</b>", h3))
data = [["Rank","Merchant (UserId)","Now (WMS-PE)","Dec '26 (WMS-PE)","Δ PE"]]
for i, r in abe3_drivers.iterrows():
    name = (r["CompanyName"] or f"UID {r['UserId']}")[:40]
    marker = " *CHURNING OUT — see callout above*" if int(r["UserId"])==DOSSIER_UID else ""
    data.append([str(i+1), f"{name}{marker} ({int(r['UserId'])})",
                 f"{r['now_PE']:,.0f}", f"{r['dec_PE']:,.0f}", f"{r['delta_PE']:+,.0f}"])
t = Table(data, colWidths=[0.4*inch, 4.0*inch, 1.3*inch, 1.4*inch, 1.0*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(0,0),(0,-1),"CENTER"),
    ("ALIGN",(2,0),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
]))
el.append(t)
el.append(PageBreak())

# ── AMOS Glidepath ──
el.append(Paragraph("AMOS @ ABE-5 — Physical Pallet Glidepath (UPP=1,600)", h2))
el.append(Paragraph(
    "Customer-supplied B2B units (2024-Nov to 2026-Jun). Forward forecast: 2025 same-month for Jul-Dec '26; "
    "2026 actuals for Jan-Feb '27. Only AMOS has empirical UPP — physical-pallet view is reliable only for AMOS.",
    small))
glide = [["Month","In units","Out units","Net units","End units","Physical pallets"]]
glide.append(["Now","-","-","-",f"{start_amos_units:,}",f"{start_amos_units/1600:,.0f}"])
for (y,m) in MONTHS_FWD:
    in_u = _fc(INBOUND,y,m); out_u = _fc(OUTBOUND,y,m); net = in_u-out_u
    end_u = amos_units_glide[(y,m)]
    glide.append([f"{y}-{m:02d}", f"{in_u:,}", f"{out_u:,}", f"{net:+,}", f"{end_u:,}", f"{end_u/1600:,.0f}"])
t = Table(glide, colWidths=[0.7*inch, 1.2*inch, 1.2*inch, 1.4*inch, 1.4*inch, 1.6*inch])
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
    "<b>Peak</b>: 7,094 physical pallets in Dec '26 (≈ 2.9× current 2,405 pp footprint).",
    body))
el.append(PageBreak())

# ── View A scenarios ──
el.append(Paragraph("View A — Scenarios with Dossier churn", h2))
el.append(Paragraph(
    "AMOS @ ABE-5 in physical pallets (UPP=1,600). ABE-5 non-AMOS, ABE-3 (Dossier-adjusted), site caps in WMS-PE. "
    "View B (universal correction) intentionally dropped — per-merchant UPP varies; a single ratio is not defensible network-wide.",
    small))
el.append(Spacer(1, 0.08*inch))

def _scenario_table(title, cap, expansion=False):
    el.append(Paragraph(title, h3))
    cols = ["Period","AMOS phys","ABE-5 nonAMOS","ABE-3 adj","Combined","Util %",
            "Expansion" if expansion else "Status"]
    data = [cols]
    rows = []
    c = amos_now_pp + non_amos_now_wms + abe3_now_adj
    u = 100*c/cap
    rows.append({"period":"Now","amos":amos_now_pp,"non5":non_amos_now_wms,
                 "abe3":abe3_now_adj,"c":c,"u":u,"need":max(c-cap,0)})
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
    el.append(Spacer(1, 0.1*inch))

_scenario_table("Scenario 1: Merge ABE-3 → ABE-5  (cap 8,167 WMS-PE)", ABE5_CAP)
_scenario_table("Scenario 2: ABE-3 + ABE-5 → RDG-1  (cap 10,000 WMS-PE)", RDG1_CAP)
_scenario_table("Scenario 3: ABE-5 → ABE-3  (cap 4,645 WMS-PE — expansion view)", ABE3_CAP, expansion=True)
el.append(PageBreak())

# ── Methodology ──
el.append(Paragraph("Methodology & Caveats", h2))
notes = [
    "<b>ACU & physical pallets — only validated for AMOS</b>: AMOS @ ABE-5 has empirical UPP ≈ 1,600 (customer-reported) → ACU 0.0375 cu ft/unit. WMS-derived ACU is 0.124 (≈484 UPP) — a 3.31× inflation. AMOS's glidepath is shown in physical pallets. For all other merchants, no validated per-merchant UPP exists, so values remain in WMS-PE. <b>Do NOT apply AMOS's 3.31× ratio to other merchants</b> — Dossier's implied ratio from customer-reported 600 pallets is ~4.25×; other merchants likely differ further.",

    "<b>AMOS forward forecast</b>: Customer-supplied B2B outbound + inbound units, 2024-Nov to 2026-Jun. Jul-Dec '26 uses 2025-same-month seasonality. Jan-Feb '27 uses 2026 actuals.",

    "<b>Critical data-quality flag</b>: H1 2026 AMOS inbound at ABE-5 collapsed ~75-95% YoY vs H1 2025. Outbound roughly flat. Dec '26 peak of 7,094 physical pallets assumes AMOS resumes 2025-scale stockpiling (Aug '25 = 4.86M inbound). A recency-weighted forecast (trailing 3-mo 2026 H1 avg = 458K in/mo, 1,552K out/mo) would project AMOS DRAINING to zero. Truth probably between bounds.",

    "<b>Dossier churn at ABE-3</b>: gastank model carries Dossier @ ABE-3 = 2,553 WMS-PE today (UserId 219650). Subtracted from ABE-3 in every period using gastank's modeled monthly Vol Cuft. ABE-3 Now anchor drops 3,869 → 1,540 WMS-PE.",

    "<b>Non-AMOS portion of ABE-5</b>: From gastank V2 model (today's build). Still in WMS-cube convention. Inflation likely present but unvalidated per-merchant.",

    "<b>RDG-1 (Bethlehem 4)</b>: Not yet in historical sheet (Innovation Center, scheduled live 2026-04-01). Customer supplied 10K WMS-PE assumption since no map exists yet.",
]
for n in notes:
    el.append(Paragraph(n, body))
    el.append(Spacer(1, 0.06*inch))

doc.build(el)
print(f"PDF: {OUT}")
print(f"Size: {OUT.stat().st_size/1024:,.0f} KB")
