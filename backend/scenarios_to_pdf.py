"""Northeast scenarios PDF with merchant-driver callouts for Dec '26."""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date, datetime

from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer,
                                Table, TableStyle, PageBreak)
from reportlab.lib.enums import TA_LEFT, TA_CENTER

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
OUT  = DATA / f"northeast_scenarios_{date.today().isoformat()}.pdf"
PE_WMS = 60.0
ACU_PHYS = 0.0375
ACU_WMS  = 0.124
CORRECTION = ACU_WMS / ACU_PHYS

# ── User-supplied AMOS@ABE-5 ──
OUTBOUND = {
    2024: {11: 25_800, 12: 723_828},
    2025: {1:1_217_496,2:1_402_758,3:2_356_326,4:2_141_424,5:852_252,6:477_516,
           7:4_073_214,8:747_120,9:784_673,10:1_942_043,11:787_020,12:981_882},
    2026: {1:1_468_418,2:875_867,3:2_201_471,4:1_071_733,5:1_381_722,6:94_752},
}
INBOUND = {
    2024: {10:1_895_991,11:639_872,12:1_050_476},
    2025: {1:1_749_492,2:2_459_541,3:1_557_078,4:972_198,5:1_072_710,6:249_624,
           7:2_999_348,8:4_861_655,9:3_103_847,10:2_625_528,11:1_674_000,12:1_554_720},
    2026: {1:312_570,2:162_624,3:903_324,4:294_952,5:174_772},
}
MONTHS_FWD = [(2026, m) for m in [7,8,9,10,11,12]] + [(2027,1),(2027,2)]
LABELS = [f"{y}-{m:02d}" for (y,m) in MONTHS_FWD]
def _fc(t, y, m):
    if y == 2027 and t.get(2026,{}).get(m) is not None: return t[2026][m]
    if t.get(2026,{}).get(m) is not None: return t[2026][m]
    if t.get(2025,{}).get(m) is not None: return t[2025][m]
    return t.get(2024,{}).get(m, 0)

# Build AMOS glidepath
start_units = 3_847_922
running = start_units
amos_units_glide = {}
for (y,m) in MONTHS_FWD:
    in_u  = _fc(INBOUND,  y, m)
    out_u = _fc(OUTBOUND, y, m)
    running = max(running + in_u - out_u, 0)
    amos_units_glide[(y,m)] = running

# ── Load gastank for non-AMOS + ABE-3 ──
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

gt = _open(DATA / f"gastank_v2_{date.today().isoformat()}.xlsx")
ss = pd.read_excel(gt, sheet_name="site_summary")
mm = pd.read_excel(gt, sheet_name="merchant_mom")
ex = pd.read_excel(gt, sheet_name="export")

import re
def _parse(s):
    m = re.match(r"(\w+) (\d+)", s); mname, yr = m.group(1), int(m.group(2))
    return (yr, {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,"Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}[mname])

month_cols = [c for c in ss.columns if "Vol Cuft" in str(c)]
abe5_row = ss[ss["SiteName"]=="ABE-5 Wind Gap 2 (PA)"].iloc[0]
abe3_row = ss[ss["SiteName"]=="ABE-3 Bethlehem 3 (PA)"].iloc[0]
amos_abe5_mm = mm[(mm["SiteName"]=="ABE-5 Wind Gap 2 (PA)") & (mm["UserId"]==370145)].copy()

mvc = {}
for vc in month_cols:
    label = vc.replace("Vol Cuft ","")
    ym = _parse(label)
    site5 = float(abe5_row[vc])/PE_WMS
    amos5 = float(amos_abe5_mm[amos_abe5_mm["Month"]==label]["Vol Cuft"].iloc[0])/PE_WMS if len(amos_abe5_mm[amos_abe5_mm["Month"]==label]) else 0
    non5  = site5 - amos5
    site3 = float(abe3_row[vc])/PE_WMS
    mvc[ym] = {"label": label, "amos_phys": amos_units_glide[ym]/1600,
               "non_amos_wms": non5, "abe3_wms": site3,
               "non_amos_phys": non5/CORRECTION, "abe3_phys": site3/CORRECTION}

# Now anchors
abe3_now_wms = 3_869
abe5_now_wms = 3_597
amos_now_pp = start_units / 1600
amos_share = 7_927 / 10_301
amos_now_loc = abe5_now_wms * amos_share
non_amos_now_wms = abe5_now_wms - amos_now_loc
abe3_now_phys = abe3_now_wms / CORRECTION
non_amos_now_phys = non_amos_now_wms / CORRECTION

# Top merchant drivers for Dec '26 (per gastank merchant_mom)
def _top_drivers(site, top_n=10):
    """Top merchant by Δ cube (Dec 2026 - Now) at given site."""
    sub = mm[mm["SiteName"] == site].copy()
    pivot = sub.pivot_table(index=["UserId","CompanyName"], columns="Month", values="Vol Cuft", aggfunc="sum", fill_value=0)
    if "Now" not in pivot.columns or "Dec 2026" not in pivot.columns:
        return pd.DataFrame()
    pivot["delta"] = pivot["Dec 2026"] - pivot["Now"]
    pivot["now_PE"] = pivot["Now"] / PE_WMS
    pivot["dec_PE"] = pivot["Dec 2026"] / PE_WMS
    pivot["delta_PE"] = pivot["delta"] / PE_WMS
    pivot["delta_pallets"] = pivot["delta"] / (60 * 3.31)  # Δ in physical pallets (using same correction)
    return pivot.sort_values("delta", ascending=False).head(top_n).reset_index()

abe3_drivers = _top_drivers("ABE-3 Bethlehem 3 (PA)")
abe5_drivers = _top_drivers("ABE-5 Wind Gap 2 (PA)")

# ── PDF assembly ──────────────────────────────────────────────────────────────
doc = SimpleDocTemplate(
    str(OUT), pagesize=landscape(letter),
    leftMargin=0.4*inch, rightMargin=0.4*inch,
    topMargin=0.4*inch, bottomMargin=0.4*inch,
)
styles = getSampleStyleSheet()
h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=16, spaceAfter=8, textColor=colors.HexColor("#1d1d1f"))
h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=13, spaceAfter=6, textColor=colors.HexColor("#1d1d1f"))
h3 = ParagraphStyle("h3", parent=styles["Heading3"], fontSize=11, spaceAfter=4, textColor=colors.HexColor("#424245"))
body = ParagraphStyle("body", parent=styles["Normal"], fontSize=9, leading=11)
small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10, textColor=colors.HexColor("#6e6e73"))
caveat = ParagraphStyle("caveat", parent=styles["Normal"], fontSize=9, leading=11, textColor=colors.HexColor("#8a5400"),
                        backColor=colors.HexColor("#fff5d6"), borderPadding=6, leftIndent=4, rightIndent=4)

elements = []

# ── Header ──
elements.append(Paragraph(f"Northeast Capacity Scenarios — ABE-3 / ABE-5 / RDG-1", h1))
elements.append(Paragraph(f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  AMOS@ABE-5 forecast overlay using customer-supplied B2B units (Jan 2024 – Jun 2026); forward months use 2025 prior-year-same-month for Jul-Dec '26 and 2026 actuals for Jan-Feb '27.", small))
elements.append(Spacer(1, 0.15*inch))

# ── Top driver callout (boxed yellow) ──
elements.append(Paragraph("⚠️ Top Merchant Drivers — Growth to Dec '26", h2))
elements.append(Paragraph(
    "Source: gastank V2 merchant_mom sheet (today's build). "
    "Δ cube = (Dec 2026 projected − Now). "
    "AMOS@ABE-5 shows BOTH the original gastank number AND the customer-supplied overlay below.",
    small))
elements.append(Spacer(1, 0.05*inch))

# ABE-5 drivers table
abe5_data = [["Rank","Merchant (UserId)","Now (PE)","Dec '26 (PE)","Δ (PE)","Δ (phys pallets)"]]
for i, r in abe5_drivers.iterrows():
    name = (r["CompanyName"] or f"UID {r['UserId']}")[:35]
    marker = " *USER OVERLAY*" if int(r["UserId"]) == 370145 else ""
    abe5_data.append([
        str(i+1), f"{name}{marker} ({int(r['UserId'])})",
        f"{r['now_PE']:,.0f}", f"{r['dec_PE']:,.0f}",
        f"{r['delta_PE']:+,.0f}", f"{r['delta_pallets']:+,.0f}",
    ])
elements.append(Paragraph("<b>ABE-5 Wind Gap 2 (PA) — Top growth drivers (gastank model)</b>", h3))
t = Table(abe5_data, colWidths=[0.4*inch, 3.2*inch, 0.9*inch, 1.0*inch, 0.9*inch, 1.2*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(0,0),(0,-1),"CENTER"),
    ("ALIGN",(2,0),(-1,-1),"RIGHT"),
    ("ALIGN",(1,0),(1,-1),"LEFT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
    ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
]))
elements.append(t)
elements.append(Paragraph(
    f"<b>Customer overlay for AMOS@ABE-5</b>: starting 2,405 physical pallets → "
    f"<b>Dec '26 peak: 7,094 physical pallets</b> (+4,689 pp). "
    f"Uses 2025 prior-year-same-month seasonality for Jul-Dec '26.",
    caveat))
elements.append(Spacer(1, 0.15*inch))

# ABE-3 drivers
abe3_data = [["Rank","Merchant (UserId)","Now (PE)","Dec '26 (PE)","Δ (PE)","Δ (phys pallets)"]]
for i, r in abe3_drivers.iterrows():
    name = (r["CompanyName"] or f"UID {r['UserId']}")[:35]
    abe3_data.append([
        str(i+1), f"{name} ({int(r['UserId'])})",
        f"{r['now_PE']:,.0f}", f"{r['dec_PE']:,.0f}",
        f"{r['delta_PE']:+,.0f}", f"{r['delta_pallets']:+,.0f}",
    ])
elements.append(Paragraph("<b>ABE-3 Bethlehem 3 (PA) — Top growth drivers (gastank model)</b>", h3))
t = Table(abe3_data, colWidths=[0.4*inch, 3.2*inch, 0.9*inch, 1.0*inch, 0.9*inch, 1.2*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(0,0),(0,-1),"CENTER"),
    ("ALIGN",(2,0),(-1,-1),"RIGHT"),
    ("ALIGN",(1,0),(1,-1),"LEFT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
    ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
]))
elements.append(t)

elements.append(PageBreak())

# ── AMOS Glidepath table ──
elements.append(Paragraph("AMOS@ABE-5 — Physical Pallet Glidepath (UPP=1,600)", h2))
elements.append(Paragraph("Customer-supplied B2B outbound + inbound units. Forward forecast uses 2025 same-month for Jul-Dec '26.", small))
elements.append(Spacer(1, 0.05*inch))
glide_data = [["Month","In units","Out units","Net units","End units","Physical pallets"]]
glide_data.append(["Now","-","-","-",f"{start_units:,}",f"{start_units/1600:,.0f}"])
for (y,m) in MONTHS_FWD:
    in_u = _fc(INBOUND, y, m); out_u = _fc(OUTBOUND, y, m); net = in_u - out_u
    end_u = amos_units_glide[(y,m)]
    glide_data.append([f"{y}-{m:02d}", f"{in_u:,}", f"{out_u:,}", f"{net:+,}", f"{end_u:,}", f"{end_u/1600:,.0f}"])
t = Table(glide_data, colWidths=[0.7*inch, 1.2*inch, 1.2*inch, 1.4*inch, 1.4*inch, 1.6*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),9),
    ("ALIGN",(0,0),(0,-1),"LEFT"),
    ("ALIGN",(1,0),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
    ("BACKGROUND",(0,7),(-1,7),colors.HexColor("#ffd6d3")),   # Dec row highlight
]))
elements.append(t)
elements.append(Spacer(1, 0.1*inch))
elements.append(Paragraph(
    "<b>Peak</b>: 7,094 physical pallets in Dec '26 (≈ 2.9× current 2,405 pp footprint).",
    body))
elements.append(PageBreak())

# ── View A scenarios ──
def _scenario_table(title, target_cap_label, target_cap, rows, expansion=False):
    elements.append(Paragraph(title, h3))
    cols = ["Period","AMOS","ABE-5 nonAMOS","ABE-3","Combined","Util %",
            "Expansion" if expansion else "Status"]
    data = [cols]
    for r in rows:
        data.append([
            r["period"],
            f"{r['amos']:,.0f}", f"{r['non_amos']:,.0f}", f"{r['abe3']:,.0f}",
            f"{r['combined']:,.0f}", f"{r['util']:.1f}%",
            f"+{r['expansion']:,.0f}" if expansion else r['status'],
        ])
    t = Table(data, colWidths=[0.7*inch, 0.8*inch, 1.2*inch, 0.7*inch, 0.9*inch, 0.7*inch, 1.0*inch])
    style = [
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
        ("TEXTCOLOR",(0,0),(-1,0),colors.white),
        ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
        ("FONTSIZE",(0,0),(-1,-1),8.5),
        ("ALIGN",(0,0),(0,-1),"LEFT"),
        ("ALIGN",(1,0),(-1,-1),"RIGHT"),
        ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ]
    # color rows by status
    for i, r in enumerate(rows, start=1):
        if r["util"] >= 85:
            style.append(("BACKGROUND",(0,i),(-1,i), colors.HexColor("#ffd6d3")))
        elif r["util"] >= 75:
            style.append(("BACKGROUND",(0,i),(-1,i), colors.HexColor("#fde7c4")))
        else:
            style.append(("BACKGROUND",(0,i),(-1,i), colors.HexColor("#d4f4dd")))
    t.setStyle(TableStyle(style))
    elements.append(t)
    elements.append(Spacer(1, 0.12*inch))

elements.append(Paragraph("View A — AMOS physical pallets, others & site caps in WMS-PE (mixed units)", h2))
elements.append(Paragraph(
    "Strictly accurate for AMOS (using customer's 1,600 UPP). Non-AMOS rows still in WMS-cube PE "
    "(could also be inflated 2-4× vs physical pallets — to be validated per merchant).",
    small))
elements.append(Spacer(1, 0.05*inch))

def build_rows_a(cap, rdg1=False):
    rows = []
    combined_now = amos_now_pp + non_amos_now_wms + abe3_now_wms
    rows.append({"period":"Now", "amos":amos_now_pp, "non_amos":non_amos_now_wms,
                 "abe3":abe3_now_wms, "combined":combined_now,
                 "util":100*combined_now/cap, "status":"AT RISK" if 100*combined_now/cap>=85 else "WATCH" if 100*combined_now/cap>=75 else "OK",
                 "expansion":max(combined_now-cap,0)})
    for ym in MONTHS_FWD:
        r = mvc[ym]
        c = r["amos_phys"] + r["non_amos_wms"] + r["abe3_wms"]
        u = 100*c/cap
        rows.append({"period":r["label"], "amos":r["amos_phys"], "non_amos":r["non_amos_wms"],
                     "abe3":r["abe3_wms"], "combined":c, "util":u,
                     "status":"AT RISK" if u>=85 else "WATCH" if u>=75 else "OK",
                     "expansion":max(c-cap,0)})
    return rows

_scenario_table("Scenario 1: Merge ABE-3 → ABE-5  (cap 8,167 WMS-PE)", "8,167 PE", 8167, build_rows_a(8167))
_scenario_table("Scenario 2: ABE-3 + ABE-5 → RDG-1  (cap 10,000 WMS-PE)", "10,000 PE", 10000, build_rows_a(10000))
_scenario_table("Scenario 3: ABE-5 → ABE-3  (cap 4,645 WMS-PE — expansion view)", "4,645 PE", 4645, build_rows_a(4645), expansion=True)

elements.append(PageBreak())

# ── View B scenarios (all physical) ──
ABE5_CAP_PHYS = 8167 / CORRECTION
ABE3_CAP_PHYS = 4645 / CORRECTION
RDG1_CAP_PHYS = 10000 / CORRECTION

elements.append(Paragraph("View B — Universal conversion (everything in physical pallets)", h2))
elements.append(Paragraph(
    f"Applies 3.31× WMS-to-physical correction (AMOS-derived ratio) to non-AMOS merchants AND site caps. "
    f"Assumes systemic WMS inflation. Site caps under this view: ABE-3 = {ABE3_CAP_PHYS:,.0f} pp, "
    f"ABE-5 = {ABE5_CAP_PHYS:,.0f} pp, RDG-1 = {RDG1_CAP_PHYS:,.0f} pp.",
    small))
elements.append(Spacer(1, 0.05*inch))

def build_rows_b(cap):
    rows = []
    combined_now = amos_now_pp + non_amos_now_phys + abe3_now_phys
    rows.append({"period":"Now", "amos":amos_now_pp, "non_amos":non_amos_now_phys,
                 "abe3":abe3_now_phys, "combined":combined_now,
                 "util":100*combined_now/cap, "status":"AT RISK" if 100*combined_now/cap>=85 else "WATCH" if 100*combined_now/cap>=75 else "OK",
                 "expansion":max(combined_now-cap,0)})
    for ym in MONTHS_FWD:
        r = mvc[ym]
        c = r["amos_phys"] + r["non_amos_phys"] + r["abe3_phys"]
        u = 100*c/cap
        rows.append({"period":r["label"], "amos":r["amos_phys"], "non_amos":r["non_amos_phys"],
                     "abe3":r["abe3_phys"], "combined":c, "util":u,
                     "status":"AT RISK" if u>=85 else "WATCH" if u>=75 else "OK",
                     "expansion":max(c-cap,0)})
    return rows

_scenario_table(f"Scenario 1: ABE-3 → ABE-5  (cap {ABE5_CAP_PHYS:,.0f} physical pallets)", "physical", ABE5_CAP_PHYS, build_rows_b(ABE5_CAP_PHYS))
_scenario_table(f"Scenario 2: ABE-3 + ABE-5 → RDG-1  (cap {RDG1_CAP_PHYS:,.0f} physical pallets)", "physical", RDG1_CAP_PHYS, build_rows_b(RDG1_CAP_PHYS))
_scenario_table(f"Scenario 3: ABE-5 → ABE-3  (cap {ABE3_CAP_PHYS:,.0f} pp — expansion view)", "physical", ABE3_CAP_PHYS, build_rows_b(ABE3_CAP_PHYS), expansion=True)

# ── Methodology / caveats page ──
elements.append(PageBreak())
elements.append(Paragraph("Methodology & Caveats", h2))
notes = [
    "<b>ACU conversion</b>: Customer empirical UPP is 1,600 units/pallet → ACU = 0.0375 cu ft/unit. "
    "WMS-derived ACU from <code>user_breakdown</code> SQL is 0.124 cu ft/unit (≈484 UPP) — a 3.31× inflation. "
    "Likely cause: <code>fact_item.LengthDec/WidthDec/HeightDec</code> records case-level or inner-pack dimensions rather than each-level for AMOS-style small CPG.",

    "<b>AMOS forward forecast</b>: Customer supplied actual B2B outbound + inbound for 2024-Nov to 2026-Jun. "
    "For Jul-Dec '26 the model uses 2025-same-month as the projection (prior-year-same-month seasonality). "
    "For Jan-Feb '27 it uses 2026 actuals (most recent).",

    "<b>Critical data-quality flag</b>: H1 2026 AMOS inbound at ABE-5 has collapsed ~75-95% YoY vs H1 2025. "
    "Outbound is roughly flat. The model's Dec '26 peak of 7,094 physical pallets assumes AMOS resumes 2025-scale "
    "stockpiling (Aug '25 = 4.86M units inbound). A recency-weighted forecast (trailing 3-mo 2026 H1 avg = 458K in/mo, "
    "1,552K out/mo) would project AMOS DRAINING to zero. Truth probably between these bounds.",

    "<b>Non-AMOS portion of ABE-5</b>: Pulled from gastank V2 model (today's build). Still uses WMS-cube convention. "
    "In View B, divided by 3.31 to convert to physical-pallet equivalents — assumes systemic inflation, which "
    "should be validated per-merchant before relying on absolute numbers.",

    "<b>Site capacities</b>: <code>Total_cube_capacity</code> from <code>historical</code> sheet, divided by 60 = WMS-PE. "
    "View A compares all merchant data (mixed) against this. View B divides cap by 3.31 to put everything in physical-pallet terms.",

    "<b>RDG-1 (Bethlehem 4)</b>: Not yet in <code>historical</code> sheet (Innovation Center, scheduled live 2026-04-01). "
    "Customer supplied 10K WMS-PE assumption since no map exists yet. In View B that becomes ≈3,024 physical pallets.",
]
for n in notes:
    elements.append(Paragraph(n, body))
    elements.append(Spacer(1, 0.06*inch))

# Build the PDF
doc.build(elements)
print(f"PDF written: {OUT}")
print(f"Size: {OUT.stat().st_size/1024:,.0f} KB")
