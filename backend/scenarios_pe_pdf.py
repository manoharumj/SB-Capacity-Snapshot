"""Northeast scenarios in TRUE PALLET EQUIVALENTS (PE = cube / 60).
   - Uses dim_packagetype.PEConversionFactor for each location TypeId.
   - Adds top merchant drivers in PE at ABE-3 and ABE-5.
   - Single consolidated PDF.
"""
import sys, shutil, pickle
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from datetime import date, datetime

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"

# ── PE conversion (PEConversionFactor is the DIVISOR; PE per loc = 1/factor) ──
# Estimates for types with factor=0 (TallPallet, BulkPallet) in dim_packagetype
PE_PER_LOC = {
    0: 0.0,         # N/A
    1: 1/36.0,      # Bin (36 bins = 1 pallet)
    2: 1.0,         # Pallette
    3: 1/10.5,      # Shelf
    4: 0.5,         # HalfPallet
    5: 2.0,         # DoublePallet
    6: 1/36.0,      # RingBin
    7: 1/10.5,      # ShoeShelf
    8: 2.0,         # TallPallet (estimate — gastank has 0)
    9: 4.0,         # BulkPallet (estimate)
    10: 1/36.0,     # DrawerBinS (estimate)
    11: 1/36.0,     # DrawerBinL (estimate)
}

# ── Site capacities from customer dashboard ──
# ABE-3 (Northeast)
ABE3_CAPS = {  # TypeId : (cap_locs, occ_locs)
    1: (2_866, 1_192),   # Bins
    3: (3_330, 2_675),   # Shelf
    2: (3_886, 3_195),   # Pallets
    4: (686, 586),       # Half pallets
    9: (70, 39),         # Bulk pallets
}
ABE3_TOTAL_LOC_CAP = 10_838
ABE3_TOTAL_LOC_OCC = 7_687

# ABE-5 (Northeast)
ABE5_CAPS = {
    1: (48, 46),         # Bins
    3: (630, 0),         # Shelf
    2: (247, 2),         # Pallets
    5: (7_335, 2_954),   # Double pallets
    8: (424, 330),       # Tall pallets
}
ABE5_TOTAL_LOC_CAP = 8_684
ABE5_TOTAL_LOC_OCC = 3_332

# RDG-1 — customer estimate
RDG1_CAP_PE = 10_000   # 10K pallet positions

def _to_pe(caps_dict, occ_idx=1, cap_idx=0):
    cap_pe, occ_pe = 0.0, 0.0
    for tid, (c, o) in caps_dict.items():
        cap_pe += c * PE_PER_LOC.get(tid, 1.0)
        occ_pe += o * PE_PER_LOC.get(tid, 1.0)
    return cap_pe, occ_pe

ABE3_CAP_PE, ABE3_OCC_PE = _to_pe(ABE3_CAPS)
ABE5_CAP_PE, ABE5_OCC_PE = _to_pe(ABE5_CAPS)

print(f"ABE-3 cap = {ABE3_CAP_PE:,.0f} PE   (of which Pallets = 3,886)")
print(f"ABE-3 occ = {ABE3_OCC_PE:,.0f} PE   util = {100*ABE3_OCC_PE/ABE3_CAP_PE:.1f}%")
print(f"ABE-5 cap = {ABE5_CAP_PE:,.0f} PE   (almost all double-pallet = 14,670)")
print(f"ABE-5 occ = {ABE5_OCC_PE:,.0f} PE   util = {100*ABE5_OCC_PE/ABE5_CAP_PE:.1f}%")

# ── AMOS data ──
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

# ── Query user_breakdown for merchant-level PE breakdown ──
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)
xl = _open(DATA / "fallback.xlsx")
ub = pd.read_excel(xl, sheet_name="user_breakdown")
md = pd.read_excel(xl, sheet_name="merchant_dim")[["UserId","CompanyName"]]
ub["weekstart"] = pd.to_datetime(ub["weekstart"])
ub["PE_per_loc"] = ub["TypeId"].map(PE_PER_LOC).fillna(1.0)
ub["pe_used"] = ub["loc_count"] * ub["PE_per_loc"]

def _merchant_pe(site):
    sub = ub[ub["SiteName"]==site].copy()
    latest = sub[sub["weekstart"]==sub["weekstart"].max()]
    grouped = latest.groupby("UserId").agg(
        pe=("pe_used","sum"),
        locs=("loc_count","sum"),
        units=("units_stored","sum"),
        cube=("Product_cube_stored","sum"),
    ).reset_index().merge(md, on="UserId", how="left")
    return grouped.sort_values("pe", ascending=False)

abe5_merchants = _merchant_pe("ABE-5 Wind Gap 2 (PA)")
abe3_merchants = _merchant_pe("ABE-3 Bethlehem 3 (PA)")
amos_now_pe = float(abe5_merchants[abe5_merchants["UserId"]==370145]["pe"].iloc[0])
amos_now_units = float(abe5_merchants[abe5_merchants["UserId"]==370145]["units"].iloc[0])
dossier_now_pe = float(abe3_merchants[abe3_merchants["UserId"]==219650]["pe"].iloc[0])
dossier_now_locs = float(abe3_merchants[abe3_merchants["UserId"]==219650]["locs"].iloc[0])

# ── Project each merchant forward to Dec '26 using gastank growth ratios ──
# AMOS uses customer-overlay glidepath; Dossier → 0 (churning); others scale by gastank Vol Cuft ratio
gt = _open(DATA / f"gastank_v2_{date.today().isoformat()}.xlsx")
mm = pd.read_excel(gt, sheet_name="merchant_mom")

def _gt_growth(site, uid):
    sub = mm[(mm["SiteName"]==site) & (mm["UserId"]==uid)]
    if not len(sub): return 1.0
    now_v = sub[sub["Month"]=="Now"]["Vol Cuft"].sum()
    dec_v = sub[sub["Month"]=="Dec 2026"]["Vol Cuft"].sum()
    if now_v <= 0: return 1.0
    return dec_v / now_v

def _project_merchants(df, site, churn_uids=None, override_dec=None):
    """Add 'dec_pe' column: each merchant's projected Dec '26 PE."""
    churn_uids = churn_uids or set()
    override_dec = override_dec or {}
    out = df.copy()
    dec_vals = []
    for _, r in out.iterrows():
        uid = int(r["UserId"])
        if uid in churn_uids:
            dec_vals.append(0.0)
        elif uid in override_dec:
            dec_vals.append(override_dec[uid])
        else:
            ratio = _gt_growth(site, uid)
            dec_vals.append(r["pe"] * ratio)
    out["dec_pe"] = dec_vals
    out["delta_pe"] = out["dec_pe"] - out["pe"]
    return out

# AMOS Dec PE — compute inline from user overlay
_r = amos_now_units
for (y, m) in [(2026, mo) for mo in [7,8,9,10,11,12]]:
    _r = max(_r + _fc(INBOUND, y, m) - _fc(OUTBOUND, y, m), 0)
amos_dec_pe = amos_now_pe * (_r / amos_now_units)

abe5_merchants_p = _project_merchants(
    abe5_merchants, "ABE-5 Wind Gap 2 (PA)",
    override_dec={370145: amos_dec_pe},
)
abe3_merchants_p = _project_merchants(
    abe3_merchants, "ABE-3 Bethlehem 3 (PA)",
    churn_uids={219650},  # Dossier
)

print(f"\nAMOS @ ABE-5: {amos_now_pe:,.0f} PE  ({amos_now_units:,.0f} units)")
print(f"Dossier @ ABE-3: {dossier_now_pe:,.0f} PE  ({dossier_now_locs:,.0f} locations)")

# AMOS forward in PE (scale linearly by units)
amos_pe_glide = {}
r = amos_now_units
for (y,m) in MONTHS_FWD:
    r = max(r + _fc(INBOUND,y,m) - _fc(OUTBOUND,y,m), 0)
    pe = amos_now_pe * (r / amos_now_units)
    amos_pe_glide[(y,m)] = pe

# Non-AMOS ABE-5 in PE
non_amos_abe5_pe = ABE5_OCC_PE - amos_now_pe
# ABE-3 after Dossier
abe3_adj_pe = ABE3_OCC_PE - dossier_now_pe
print(f"\nNon-AMOS ABE-5: {non_amos_abe5_pe:,.0f} PE  (assumed flat)")
print(f"ABE-3 after Dossier churn: {abe3_adj_pe:,.0f} PE")

# ── Print scenarios ──
def _scn_table(title, cap_pe, expansion=False):
    print(f"\n>> {title}  (cap = {cap_pe:,.0f} PE)")
    print(f"{'Period':<10s} {'AMOS':>8s} {'ABE-5 non':>10s} {'ABE-3 adj':>10s} {'Combined':>10s} {'Util %':>8s} {'Need':>10s}")
    rows = [{"period":"Now","amos":amos_now_pe,"non5":non_amos_abe5_pe,"abe3":abe3_adj_pe}]
    for ym in MONTHS_FWD:
        rows.append({"period":f"{ym[0]}-{ym[1]:02d}","amos":amos_pe_glide[ym],
                     "non5":non_amos_abe5_pe,"abe3":abe3_adj_pe})
    for r in rows:
        c = r["amos"] + r["non5"] + r["abe3"]
        u = 100*c/cap_pe
        n = max(c-cap_pe, 0)
        s = f"+{n:,.0f}" if expansion else ("AT RISK" if u>=85 else "WATCH" if u>=75 else "OK")
        print(f"{r['period']:<10s} {r['amos']:>8,.0f} {r['non5']:>10,.0f} {r['abe3']:>10,.0f} {c:>10,.0f} {u:>7.1f}% {s:>10s}")

print()
print("=" * 100)
print("SCENARIOS — IN PALLET EQUIVALENTS")
print("=" * 100)
_scn_table(f"Scenario 1: ABE-3 → ABE-5 (cap {ABE5_CAP_PE:,.0f} PE)", ABE5_CAP_PE)
_scn_table(f"Scenario 2: ABE-3 + ABE-5 → RDG-1 (cap {RDG1_CAP_PE:,.0f} PE)", RDG1_CAP_PE)
_scn_table(f"Scenario 3: ABE-5 → ABE-3 (cap {ABE3_CAP_PE:,.0f} PE)", ABE3_CAP_PE, expansion=True)

# ── Build PDF ──
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak

OUT = DATA / f"northeast_scenarios_PE_{date.today().isoformat()}.pdf"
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
recobox = ParagraphStyle("reco", parent=styles["Normal"], fontSize=10, leading=12, fontName="Helvetica-Bold",
                        textColor=colors.HexColor("#1b6e35"), backColor=colors.HexColor("#d4f4dd"),
                        borderPadding=8, leftIndent=4, rightIndent=4)

el = []
el.append(Paragraph("Northeast Capacity Scenarios — TRUE PALLET EQUIVALENTS", h1))
el.append(Paragraph(
    f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  PE = cube/60, accounting for double/tall/half/bulk pallet types. "
    f"Customer dashboard physical snapshots used as anchor.",
    small))
el.append(Spacer(1, 0.1*inch))

# Site capacity in PE
el.append(Paragraph("Site Capacity in PE (using PEConversionFactor)", h2))
cap_data = [["Site", "Type", "Locs cap", "PE per loc", "PE cap", "PE occ", "Util %"]]
for site_label, caps, total_pe_cap, total_pe_occ in [
    ("ABE-3", ABE3_CAPS, ABE3_CAP_PE, ABE3_OCC_PE),
    ("ABE-5", ABE5_CAPS, ABE5_CAP_PE, ABE5_OCC_PE),
]:
    type_names = {1:"Bin", 2:"Pallet", 3:"Shelf", 4:"HalfPallet", 5:"DoublePallet", 8:"TallPallet", 9:"BulkPallet"}
    first = True
    for tid, (c, o) in caps.items():
        ppl = PE_PER_LOC.get(tid, 1.0)
        cap_data.append([
            site_label if first else "",
            type_names.get(tid, f"Type{tid}"),
            f"{c:,}",
            f"{ppl:.3f}",
            f"{c*ppl:,.0f}",
            f"{o*ppl:,.0f}",
            f"{100*o/c:.1f}%" if c else "n/a",
        ])
        first = False
    cap_data.append([
        "", "TOTAL",
        f"{sum(c for c,_ in caps.values()):,}",
        "—",
        f"{total_pe_cap:,.0f}",
        f"{total_pe_occ:,.0f}",
        f"{100*total_pe_occ/total_pe_cap:.1f}%",
    ])
cap_data.append(["RDG-1", "All pallet-equiv (customer est.)", "10,000", "1.0", "10,000", "0", "0%"])
t = Table(cap_data, colWidths=[0.8*inch, 1.5*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.7*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(2,1),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("BACKGROUND",(0,6),(-1,6),colors.HexColor("#e8f0fe")),
    ("BACKGROUND",(0,12),(-1,12),colors.HexColor("#e8f0fe")),
    ("FONTNAME",(0,6),(-1,6),"Helvetica-Bold"),
    ("FONTNAME",(0,12),(-1,12),"Helvetica-Bold"),
]))
el.append(t)
el.append(Spacer(1, 0.1*inch))
el.append(Paragraph(
    f"<b>Critical correction</b>: ABE-5 cap is <b>{ABE5_CAP_PE:,.0f} PE</b>, not the 8,167 PE gastank reports — "
    f"because 7,335 double-pallet locations contribute 14,670 PE (each holds 2 pallets worth of cube). "
    f"This flips the scenario verdicts: ABE-5 has 3.2× the pallet capacity of ABE-3.",
    churnbox))
el.append(PageBreak())

# Top merchant drivers
el.append(Paragraph("Top Merchant Drivers — in PE (current snapshot)", h2))

el.append(Paragraph(f"<b>ABE-5 Wind Gap 2 (PA)</b>  ·  total occupied {ABE5_OCC_PE:,.0f} PE  ·  {len(abe5_merchants)} merchants", h3))
data = [["Rank","Merchant (UserId)","Locations","Now PE","Dec '26 PE","Δ PE","ACU","% site"]]
abe5_top = abe5_merchants_p.sort_values("pe", ascending=False).head(10)
for i, r in abe5_top.iterrows():
    name = (r["CompanyName"] or f"UID {r['UserId']}")[:35]
    marker = " ★" if int(r["UserId"])==370145 else ""
    acu = r["cube"] / max(r["units"],1)
    pct = 100 * r["pe"] / ABE5_OCC_PE
    data.append([str(len(data)), f"{name}{marker} ({int(r['UserId'])})",
                 f"{int(r['locs']):,}", f"{r['pe']:,.0f}", f"{r['dec_pe']:,.0f}",
                 f"{r['delta_pe']:+,.0f}", f"{acu:.3f}", f"{pct:.1f}%"])
t = Table(data, colWidths=[0.3*inch, 2.7*inch, 0.85*inch, 0.7*inch, 0.85*inch, 0.7*inch, 0.7*inch, 0.6*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(2,1),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
]))
el.append(t)
el.append(Spacer(1, 0.05*inch))
el.append(Paragraph(f"★ AMOS SWEETS INC. — dominant tenant ({100*amos_now_pe/ABE5_OCC_PE:.0f}% of ABE-5 occupied PE)", small))
el.append(Spacer(1, 0.15*inch))

el.append(Paragraph(f"<b>ABE-3 Bethlehem 3 (PA)</b>  ·  total occupied {ABE3_OCC_PE:,.0f} PE  ·  {len(abe3_merchants)} merchants", h3))
data = [["Rank","Merchant (UserId)","Locations","Now PE","Dec '26 PE","Δ PE","ACU","% site"]]
abe3_top = abe3_merchants_p.sort_values("pe", ascending=False).head(10)
for i, r in abe3_top.iterrows():
    name = (r["CompanyName"] or f"UID {r['UserId']}")[:35]
    marker = " ★ CHURNING" if int(r["UserId"])==219650 else ""
    acu = r["cube"] / max(r["units"],1)
    pct = 100 * r["pe"] / ABE3_OCC_PE
    dec_disp = "0 (out)" if int(r["UserId"])==219650 else f"{r['dec_pe']:,.0f}"
    data.append([str(len(data)), f"{name}{marker} ({int(r['UserId'])})",
                 f"{int(r['locs']):,}", f"{r['pe']:,.0f}", dec_disp,
                 f"{r['delta_pe']:+,.0f}", f"{acu:.3f}", f"{pct:.1f}%"])
t = Table(data, colWidths=[0.3*inch, 2.7*inch, 0.85*inch, 0.7*inch, 0.85*inch, 0.7*inch, 0.7*inch, 0.6*inch])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1d1d1f")),
    ("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),
    ("FONTSIZE",(0,0),(-1,-1),8.5),
    ("ALIGN",(2,1),(-1,-1),"RIGHT"),
    ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#d2d2d7")),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#fafafa")]),
]))
el.append(t)
el.append(Spacer(1, 0.05*inch))
el.append(Paragraph(f"★ Dossier — assumed churning out ({100*dossier_now_pe/ABE3_OCC_PE:.0f}% of ABE-3 occupied PE)", small))
el.append(PageBreak())

# AMOS Glidepath in PE
el.append(Paragraph("AMOS @ ABE-5 — PE Glidepath", h2))
el.append(Paragraph(
    f"Current AMOS PE: {amos_now_pe:,.0f}. Forward: units forecast (2025 same-month for Jul-Dec '26, 2026 actuals for Jan-Feb '27) "
    f"scaled linearly by current units/PE ratio.",
    small))
glide = [["Month","In units","Out units","End units","AMOS PE","ABE-5 util %"]]
util_now = 100*(amos_now_pe + non_amos_abe5_pe)/ABE5_CAP_PE
glide.append(["Now","-","-",f"{int(amos_now_units):,}",f"{amos_now_pe:,.0f}",f"{util_now:.1f}%"])
r = amos_now_units
for (y,m) in MONTHS_FWD:
    in_u = _fc(INBOUND,y,m); out_u = _fc(OUTBOUND,y,m)
    r = max(r + in_u - out_u, 0)
    pe = amos_pe_glide[(y,m)]
    util = 100*(pe + non_amos_abe5_pe)/ABE5_CAP_PE
    glide.append([f"{y}-{m:02d}", f"{in_u:,}", f"{out_u:,}", f"{int(r):,}", f"{pe:,.0f}", f"{util:.1f}%"])
t = Table(glide, colWidths=[0.8*inch, 1.2*inch, 1.2*inch, 1.4*inch, 1.1*inch, 1.2*inch])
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
el.append(PageBreak())

# Scenarios
el.append(Paragraph("Scenarios — Pallet Equivalents", h2))
el.append(Paragraph(
    "Dossier removed from ABE-3 in every period. Non-AMOS @ ABE-5 assumed flat at current occupancy.",
    small))
el.append(Spacer(1, 0.08*inch))

def _scn_pdf(title, cap_pe, expansion=False):
    el.append(Paragraph(title, h3))
    cols = ["Period","AMOS PE","ABE-5 nonAMOS","ABE-3 (-Dossier)","Combined","Util %",
            "Expansion" if expansion else "Status"]
    rows = []
    for ym in [("Now","Now")] + MONTHS_FWD:
        if ym == ("Now","Now"):
            amos = amos_now_pe
            period = "Now"
        else:
            amos = amos_pe_glide[ym]
            period = f"{ym[0]}-{ym[1]:02d}"
        c = amos + non_amos_abe5_pe + abe3_adj_pe
        u = 100*c/cap_pe
        n = max(c-cap_pe, 0)
        rows.append({"period":period,"amos":amos,"non5":non_amos_abe5_pe,
                     "abe3":abe3_adj_pe,"c":c,"u":u,"n":n})
    data = [cols]
    for r in rows:
        s = f"+{r['n']:,.0f}" if expansion else ("AT RISK" if r["u"]>=85 else "WATCH" if r["u"]>=75 else "OK")
        data.append([r["period"], f"{r['amos']:,.0f}", f"{r['non5']:,.0f}", f"{r['abe3']:,.0f}",
                     f"{r['c']:,.0f}", f"{r['u']:.1f}%", s])
    t = Table(data, colWidths=[0.7*inch, 0.9*inch, 1.3*inch, 1.3*inch, 1.0*inch, 0.8*inch, 1.0*inch])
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

_scn_pdf(f"Scenario 1: ABE-3 → ABE-5  (cap {ABE5_CAP_PE:,.0f} PE)", ABE5_CAP_PE)
_scn_pdf(f"Scenario 2: ABE-3 + ABE-5 → RDG-1  (cap {RDG1_CAP_PE:,.0f} PE)", RDG1_CAP_PE)
_scn_pdf(f"Scenario 3: ABE-5 → ABE-3  (cap {ABE3_CAP_PE:,.0f} PE — expansion view)", ABE3_CAP_PE, expansion=True)
el.append(Spacer(1, 0.1*inch))
el.append(Paragraph(
    "<b>RECOMMENDATION</b>: Scenario 1 (consolidate ABE-3 into ABE-5) is the clear winner. ABE-5's 7,335 double-pallet positions give it 3× the pallet capacity of ABE-3. "
    "Even at AMOS's peak in Dec '26, combined demand fits comfortably under ABE-5's 15,826 PE capacity. "
    "No new build (RDG-1) needed for this consolidation. Scenario 3 (reverse) is infeasible — ABE-3 too small.",
    recobox))
el.append(PageBreak())

# Methodology
el.append(Paragraph("Methodology & Caveats", h2))
notes = [
    "<b>PE conversion</b>: <code>PEConversionFactor</code> from <code>dim_packagetype</code> is the DIVISOR (how many of this location type equal 1 pallet). PE per location = 1 / factor. Bin=0.028, Shelf=0.095, Pallet=1.0, HalfPallet=0.5, DoublePallet=2.0. TallPallet and BulkPallet have factor=0 in the dim (unknown to gastank); estimated as 2.0 and 4.0 PE respectively based on physical inspection logic.",
    "<b>Site capacity in PE</b>: Built from customer dashboard snapshots (location count by type) × PE-per-location factor. ABE-5 total = 15,826 PE (97% from double/tall pallets). ABE-3 total = 4,906 PE (mostly singles). RDG-1 = 10,000 PE customer estimate.",
    "<b>Discrepancy with gastank</b>: Gastank reports ABE-5 cap = 8,167 PE (Total_cube_capacity / 60 from historical sheet). The historical SQL does not appear to weight double/tall pallets at their full PE value, so it understates ABE-5 by ~50%. ABE-3 gastank cap (4,645 PE) is closer to true (4,906 PE).",
    "<b>AMOS forward PE projection</b>: Linear scaling. Current units → current PE. Future units (forecast) → scaled PE at same ratio. Assumes AMOS keeps double-pallet-dominant mix at ABE-5.",
    "<b>Dossier @ ABE-3 churn</b>: Actual location count is 1,977 (1,461 pallets + 86 bins + 330 shelves + 76 half + 24 other). In PE terms: 1,533 PE. All subtracted on churn.",
    "<b>Non-AMOS @ ABE-5</b>: 6,571 occ PE − 1,786 AMOS PE = 4,785 PE. Assumed flat through horizon (conservative).",
    "<b>2026 H1 YoY trend</b>: AMOS inbound has collapsed ~75-95% YoY. Using 2025 same-month for Jul-Dec '26 may overstate growth. Recency-weighted alt would show AMOS draining.",
]
for n in notes:
    el.append(Paragraph(n, body))
    el.append(Spacer(1, 0.06*inch))

doc.build(el)
print(f"\nPDF: {OUT}")
print(f"Size: {OUT.stat().st_size/1024:,.0f} KB")
