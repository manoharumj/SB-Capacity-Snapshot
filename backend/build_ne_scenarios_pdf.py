"""Build updated NE scenarios PDF — uses normalized AMOS numbers + 4 scenarios.

Source files:
  - data/gastank_v2_2026-06-09_amos_normalized.xlsx
  - data/ne_scenarios_pe_normalized_2026-06-09.xlsx

Output: data/Northeast_scenarios_PE_<today>.pdf

Matches the visual style of the prior Northeast_scenarios_PE_2026-06-08.pdf.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
from datetime import datetime
import pandas as pd

from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
                                 PageBreak, KeepTogether)
from reportlab.lib.enums import TA_LEFT

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
SRC_GAS = DATA / "gastank_v2_2026-06-09_fully_normalized.xlsx"
SRC_SCN = DATA / "ne_scenarios_pe_fully_normalized_2026-06-09.xlsx"
SRC_AUDIT = DATA / "over_projected_audit_2026-06-09.xlsx"
DST = DATA / f"Northeast_scenarios_PE_fully_normalized_{datetime.now().date()}.pdf"

MONTHS = ["Now","Jul 2026","Aug 2026","Sep 2026","Oct 2026","Nov 2026",
          "Dec 2026","Jan 2027","Feb 2027"]
NE_SITES = ["ABE-1 Bethlehem (PA)","ABE-3 Bethlehem 3 (PA)","ABE-4 Wind Gap (PA)",
            "ABE-5 Wind Gap 2 (PA)","EWR-2 Budd Lake (NJ)","EWR-4 Dayton (NJ)",
            "EWR-9 Jackson (NJ)","PHL-1 Levittown (PA)","PHL-2 Trenton (NJ)"]
AMOS_UID = 370145
DOSSIER_UID = 219650
PE_FACTOR = {"Bin":1/36,"Pallette":1.0,"Shelf":1/10.5,"HalfPallet":0.5,
             "DoublePallet":2.0,"RingBin":1/36,"ShoeShelf":1/10.5,
             "TallPallet":2.0,"BulkPallet":4.0,"DrawerBinS":1/36,"DrawerBinL":1/36}

# ── Load data ──
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"Loading {SRC_GAS.name}...", flush=True)
gas = _open(SRC_GAS)
mm = pd.read_excel(gas, sheet_name="merchant_mom")
ss = pd.read_excel(gas, sheet_name="site_summary")

print(f"Loading {SRC_SCN.name}...", flush=True)
scn = _open(SRC_SCN)
sc1 = pd.read_excel(scn, sheet_name="S1_Current_State", index_col=0)
sc2 = pd.read_excel(scn, sheet_name="S2_ABE5_Exit", index_col=0)
sc3 = pd.read_excel(scn, sheet_name="S3_ABE3_Exit", index_col=0)
sc4 = pd.read_excel(scn, sheet_name="S4_PHL_EWR_Exit", index_col=0)
sbs = pd.read_excel(scn, sheet_name="SideBySide_Peak", index_col=0)

# ── Visual style ──
PALETTE = {
    "header_bg":   colors.HexColor("#1d1d1f"),
    "header_text": colors.HexColor("#ffffff"),
    "subhead_bg":  colors.HexColor("#e8e8ee"),
    "row_alt":     colors.HexColor("#f6f6f8"),
    "good":        colors.HexColor("#d4f4dd"),
    "watch":       colors.HexColor("#fff1c2"),
    "risk":        colors.HexColor("#ffd0d0"),
    "info":        colors.HexColor("#e3f0ff"),
    "callout":     colors.HexColor("#e3f0ff"),
    "rec":         colors.HexColor("#c8eccc"),
    "muted":       colors.HexColor("#6e6e73"),
}

def _status_cell(util_pct):
    """Return color for util % cell."""
    if util_pct is None or pd.isna(util_pct): return colors.white
    if util_pct >= 100: return PALETTE["risk"]
    if util_pct >= 85:  return PALETTE["watch"]
    return PALETTE["good"]

def _fmt(x, suffix=""):
    if x is None or pd.isna(x): return "—"
    if isinstance(x, str): return x
    return f"{x:,.0f}{suffix}"

styles = getSampleStyleSheet()
H1 = ParagraphStyle("H1", parent=styles["Heading1"], fontName="Helvetica-Bold",
                    fontSize=16, spaceAfter=4, textColor=colors.HexColor("#1d1d1f"))
H2 = ParagraphStyle("H2", parent=styles["Heading2"], fontName="Helvetica-Bold",
                    fontSize=12, spaceBefore=10, spaceAfter=4, textColor=colors.HexColor("#1d1d1f"))
H3 = ParagraphStyle("H3", parent=styles["Heading3"], fontName="Helvetica-BoldOblique",
                    fontSize=10, spaceBefore=8, spaceAfter=2, textColor=colors.HexColor("#1d1d1f"))
META = ParagraphStyle("META", parent=styles["Normal"], fontName="Helvetica",
                      fontSize=8, textColor=PALETTE["muted"], spaceAfter=8)
NORMAL = ParagraphStyle("N", parent=styles["Normal"], fontName="Helvetica",
                        fontSize=9, leading=12)
CALLOUT = ParagraphStyle("C", parent=styles["Normal"], fontName="Helvetica",
                         fontSize=9, leading=12, backColor=PALETTE["callout"],
                         borderColor=PALETTE["callout"], borderPadding=8, borderWidth=0,
                         spaceBefore=6, spaceAfter=6)
REC = ParagraphStyle("R", parent=CALLOUT, backColor=PALETTE["rec"],
                     borderColor=PALETTE["rec"], fontName="Helvetica-Bold")

# ── Build flowables ──
story = []

# Title
story.append(Paragraph("Northeast Capacity Scenarios — UPDATED (fully normalized)", H1))
story.append(Paragraph(
    f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} · "
    f"PE = sum(loc × PEConversionFactor) per dim_packagetype. "
    f"Two passes applied: (1) AMOS Nov '26 +241% spike → linear ramp +1,484 PE/mo; "
    f"(2) 64 other over-projected merchants capped at 12% MoM growth.",
    META))

# ── Page 1: Site capacity per NE site ──
story.append(Paragraph("Northeast Site Capacity (PE)", H2))

ne_ss = ss[ss["SiteName"].isin(NE_SITES)].copy()
def _site_ceiling(row):
    occ_pe  = sum(float(row.get(f"current_{t}", 0) or 0) * PE_FACTOR.get(t, 0) for t in PE_FACTOR)
    occ_loc = sum(float(row.get(f"current_{t}", 0) or 0) for t in PE_FACTOR)
    if occ_loc <= 0: return 0.0, 0.0
    return float(row["TotalLocations"]) * (occ_pe / occ_loc), occ_pe

cap_rows = [["Site", "Total Locs", "Reachable", "PE Cap (derived)", "PE Occupied", "Util %", "Merchants"]]
for site in NE_SITES:
    r = ne_ss[ne_ss["SiteName"] == site].iloc[0]
    cap, occ = _site_ceiling(r)
    util = (occ / cap * 100) if cap > 0 else 0
    cap_rows.append([
        site, _fmt(r["TotalLocations"]), _fmt(r["ReachableLocations"]),
        _fmt(cap), _fmt(occ), f"{util:.0f}%", _fmt(r["merchant_count"]),
    ])
# RDG-1 row
cap_rows.append(["RDG-1 Reading (PA) [greenfield]", "—", "—", "TBD by user", "0", "—", "—"])

cap_tbl = Table(cap_rows, colWidths=[2.4*inch, 0.9*inch, 0.9*inch, 1.2*inch, 1.0*inch, 0.7*inch, 0.9*inch])
ts = TableStyle([
    ("BACKGROUND", (0,0), (-1,0), PALETTE["header_bg"]),
    ("TEXTCOLOR",  (0,0), (-1,0), PALETTE["header_text"]),
    ("FONTNAME",   (0,0), (-1,0), "Helvetica-Bold"),
    ("FONTSIZE",   (0,0), (-1,-1), 8.5),
    ("ALIGN",      (1,1), (-1,-1), "RIGHT"),
    ("ALIGN",      (0,0), (-1,0),  "CENTER"),
    ("GRID",       (0,0), (-1,-1), 0.25, colors.grey),
    ("VALIGN",     (0,0), (-1,-1), "MIDDLE"),
    ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, PALETTE["row_alt"]]),
    ("BOTTOMPADDING", (0,0), (-1,-1), 4),
    ("TOPPADDING",    (0,0), (-1,-1), 4),
])
# Color util cells
for i, row in enumerate(cap_rows[1:], start=1):
    if row[5] == "—": continue
    util = float(row[5].rstrip("%"))
    ts.add("BACKGROUND", (5,i), (5,i), _status_cell(util))
cap_tbl.setStyle(ts)
story.append(cap_tbl)
story.append(Spacer(1, 0.1*inch))

story.append(Paragraph(
    "<b>Method:</b> PE ceiling = TotalLocations × current PE-per-loc (derived from observed type mix). "
    "Conservative floor — pallet-dense sites (ABE-5, EWR-9) may have additional vertical/overflow capacity not reflected. "
    "RDG-1 is a greenfield destination — set its real ceiling before final sign-off.",
    CALLOUT))

# ── AMOS Normalization Section ──
story.append(Paragraph("AMOS Normalization — applied before scenarios", H2))

amos = mm[mm["UserId"] == AMOS_UID]
amos_piv = amos.pivot_table(index="SiteName", columns="Month", values="PE", fill_value=0)
amos_piv = amos_piv.reindex(columns=MONTHS, fill_value=0).round(0)
amos_piv = amos_piv.loc[(amos_piv.sum(axis=1) > 0)]  # drop zero sites
amos_piv.loc["NETWORK TOTAL"] = amos_piv.sum()

# Build before/after compare
BEFORE = {"Now":4257,"Jul 2026":2594,"Aug 2026":2471,"Sep 2026":6322,"Oct 2026":10193,
          "Nov 2026":34803,"Dec 2026":45599,"Jan 2027":45870,"Feb 2027":62998}
amos_rows = [["Month", "Before (raw gastank)", "After (normalized)", "Δ PE", "MoM % (after)"]]
prev = None
for m in MONTHS:
    after = amos_piv.loc["NETWORK TOTAL", m]
    before = BEFORE[m]
    delta = after - before
    mom = "—" if prev is None else f"{(after-prev)/max(prev,1)*100:+.0f}%"
    amos_rows.append([m, f"{before:,.0f}", f"{after:,.0f}",
                      f"{delta:+,.0f}" if delta != 0 else "—", mom])
    prev = after

amos_tbl = Table(amos_rows, colWidths=[1.2*inch, 1.6*inch, 1.6*inch, 1.2*inch, 1.4*inch])
amos_tbl.setStyle(TableStyle([
    ("BACKGROUND", (0,0), (-1,0), PALETTE["header_bg"]),
    ("TEXTCOLOR",  (0,0), (-1,0), PALETTE["header_text"]),
    ("FONTNAME",   (0,0), (-1,0), "Helvetica-Bold"),
    ("FONTSIZE",   (0,0), (-1,-1), 8.5),
    ("ALIGN",      (1,1), (-1,-1), "RIGHT"),
    ("GRID",       (0,0), (-1,-1), 0.25, colors.grey),
    ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, PALETTE["row_alt"]]),
    ("BACKGROUND", (1,6), (3,9), PALETTE["good"]),  # highlight override rows Nov-Feb (col 1-3 / row 6-9)
]))
story.append(amos_tbl)
story.append(Paragraph(
    "<b>Anchor:</b> Oct 2026 = 10,193 PE (last clean observation). "
    "<b>Slope:</b> +1,484 PE/mo = average of pre-spike Now→Oct deltas. "
    "<b>Site split:</b> ABE-5 27% / ONT-11 73% (frozen at Oct ratio). "
    "Highlighted rows = months overridden. AMOS Feb '27 went from 62,998 PE → 16,129 PE (−74%).",
    CALLOUT))

# ── Over-projected merchant cap section ──
story.append(Paragraph("Over-Projected Merchant Cap (64 merchants, network-wide)", H2))

# Load audit
audit_xl = _open(SRC_AUDIT)
audit = pd.read_excel(audit_xl, sheet_name="merchant_audit")
ne_audit = audit[audit["SiteName"].isin(NE_SITES)].copy()

# Show top 12 NE merchants by inflation removed
ne_audit_top = ne_audit.sort_values("Inflation_PE_Removed", ascending=False).head(12)
audit_rows_pdf = [["Site", "Merchant", "Now PE", "Peak Before", "Peak After", "Feb '27 Before", "Feb '27 After", "PE Removed"]]
for _, r in ne_audit_top.iterrows():
    audit_rows_pdf.append([
        r["SiteName"].split(" ")[0], r["CompanyName"][:28],
        f"{r['Now']:,.0f}", f"{r['Peak_Before']:,.0f}", f"{r['Peak_After']:,.0f}",
        f"{r['Feb27_Before']:,.0f}", f"{r['Feb27_After']:,.0f}", f"{r['Inflation_PE_Removed']:,.0f}",
    ])
audit_tbl = Table(audit_rows_pdf, colWidths=[0.7*inch, 2.0*inch, 0.8*inch, 1.0*inch, 1.0*inch, 1.0*inch, 1.0*inch, 1.0*inch])
audit_tbl.setStyle(TableStyle([
    ("BACKGROUND", (0,0), (-1,0), PALETTE["header_bg"]),
    ("TEXTCOLOR",  (0,0), (-1,0), PALETTE["header_text"]),
    ("FONTNAME",   (0,0), (-1,0), "Helvetica-Bold"),
    ("FONTSIZE",   (0,0), (-1,-1), 8),
    ("ALIGN",      (2,1), (-1,-1), "RIGHT"),
    ("ALIGN",      (0,0), (-1,0),  "CENTER"),
    ("GRID",       (0,0), (-1,-1), 0.25, colors.grey),
    ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, PALETTE["row_alt"]]),
]))
story.append(audit_tbl)
story.append(Paragraph(
    f"<b>Rule:</b> any forward month projected > 12% MoM above the prior month gets capped at that ceiling. "
    f"12% MoM = ~2.5× growth over 8 months — at the upper edge of plausible. "
    f"NE-only inflation removed: <b>{ne_audit['Inflation_PE_Removed'].sum():,.0f} PE-months</b> "
    f"across {len(ne_audit)} merchants. Network total: 132,777 PE-months removed (34% reduction across all 64 flagged).",
    CALLOUT))

story.append(PageBreak())

# ── Page 2: Scenario tables ──
def _scenario_table(df, title):
    """Render a scenario DataFrame as a styled Table flowable."""
    cols = ["PE_Ceiling"] + MONTHS + ["Peak Util %"]
    cols = [c for c in cols if c in df.columns]
    hdr = ["Site"] + ["Ceiling" if c=="PE_Ceiling" else ("Util %" if c=="Peak Util %" else c) for c in cols]
    rows = [hdr]
    util_col_idx = len(cols)  # last col is util%
    for site in df.index:
        ceil = df.at[site, "PE_Ceiling"] if "PE_Ceiling" in df.columns else None
        util = df.at[site, "Peak Util %"] if "Peak Util %" in df.columns else None
        row = [site]
        for c in cols:
            v = df.at[site, c]
            if c == "Peak Util %":
                row.append(f"{v:.0f}%" if pd.notna(v) else "—")
            else:
                row.append(_fmt(v))
        rows.append(row)
    # Width: site col wider, all data cols equal
    col_widths = [2.0*inch] + [0.65*inch] * len(cols)
    tbl = Table(rows, colWidths=col_widths)
    ts = TableStyle([
        ("BACKGROUND", (0,0), (-1,0), PALETTE["header_bg"]),
        ("TEXTCOLOR",  (0,0), (-1,0), PALETTE["header_text"]),
        ("FONTNAME",   (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE",   (0,0), (-1,-1), 7.5),
        ("ALIGN",      (1,1), (-1,-1), "RIGHT"),
        ("ALIGN",      (0,0), (-1,0),  "CENTER"),
        ("GRID",       (0,0), (-1,-1), 0.25, colors.grey),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, PALETTE["row_alt"]]),
        ("LEFTPADDING",   (0,0), (-1,-1), 3),
        ("RIGHTPADDING",  (0,0), (-1,-1), 3),
        ("BOTTOMPADDING", (0,0), (-1,-1), 3),
        ("TOPPADDING",    (0,0), (-1,-1), 3),
    ])
    # Color util % cell
    for ri, site in enumerate(df.index, start=1):
        util = df.at[site, "Peak Util %"] if "Peak Util %" in df.columns else None
        if util is not None and not pd.isna(util):
            ts.add("BACKGROUND", (util_col_idx, ri), (util_col_idx, ri), _status_cell(util))
        # Closed sites: italicize + grey
        if "[CLOSED]" in str(site):
            ts.add("TEXTCOLOR", (0, ri), (-1, ri), PALETTE["muted"])
            ts.add("FONTNAME", (0, ri), (0, ri), "Helvetica-Oblique")
    tbl.setStyle(ts)
    return tbl

story.append(Paragraph("Scenario 1 — Current State (no change)", H2))
story.append(_scenario_table(sc1, "S1"))
story.append(Paragraph(
    "Baseline view post-normalization. ABE-5 peak drops from 25,743 → <b>9,440 PE</b> (Sep '26). "
    "All sites except ABE-3 are above 100% of derived ceiling — but ABE-5 is now ~145% Util vs the 396% before. "
    "EWR-2 (211%) and ABE-1 (193%) are the binding sites if RDG-1 isn't online by H2.",
    CALLOUT))

story.append(PageBreak())

story.append(Paragraph("Scenario 2 — ABE-5 exits, AMOS → ABE-4", H2))
story.append(_scenario_table(sc2, "S2"))
story.append(Paragraph(
    "AMOS + all other ABE-5 merchants routed to ABE-4. Peak: <b>19,167 PE @ ABE-4 (307% Util)</b> vs 35,725 PE pre-normalization. "
    "Still over ceiling but no longer the wild outlier it was. Alt: split AMOS across ABE-4 + ABE-1 to bring under 200%.",
    CALLOUT))

story.append(Paragraph("Scenario 3 — ABE-3 exits → Dossier→ABE-5, others 50/50 EWR-9 + RDG-1", H2))
story.append(_scenario_table(sc3, "S3"))
story.append(Paragraph(
    "Dossier's 1,629 PE relocates to ABE-5 (already host 1,080 PE Dossier). "
    "ABE-5 peak: <b>10,804 PE (166% Util)</b>. EWR-9 climbs from 126% → 165%. "
    "RDG-1 absorbs only 1,593 PE peak — easy fit. <b>Most feasible scenario</b> assuming RDG-1 is online.",
    REC))

story.append(PageBreak())

story.append(Paragraph("Scenario 4 — PHL-1 + EWR-2 + PHL-2 exit → 1/3 each to ABE-1, RDG-1, ABE-5", H2))
story.append(_scenario_table(sc4, "S4"))
story.append(Paragraph(
    "Triple closure displaces 71,372 PE-months. <b>ABE-1 = 14,521 PE (243%)</b> becomes the binding site. "
    "ABE-5 hits 12,188 PE (187%). RDG-1 takes 3,002 PE — moderate. "
    "Practical only if RDG-1 ceiling ≥ 4,000 PE and ABE-1 can absorb 2.4× current ceiling (overflow racks or expansion).",
    CALLOUT))

story.append(PageBreak())

# ── Page: side-by-side ──
story.append(Paragraph("Side-by-Side Peak PE by Scenario", H2))

sbs_rows = [["Site", "Ceiling", "S1 Peak", "S1 Util%", "S2 Peak", "S2 Util%",
             "S3 Peak", "S3 Util%", "S4 Peak", "S4 Util%"]]
# Order: real NE sites first, then RDG-1, then closed
display_order = NE_SITES + ["RDG-1 Reading (PA) [greenfield]"]
display_order += [s for s in sbs.index if s not in display_order]
for site in display_order:
    if site not in sbs.index: continue
    r = sbs.loc[site]
    sbs_rows.append([
        site,
        _fmt(r.get("PE_Ceiling")),
        _fmt(r.get("S1_Peak")),
        f"{r.get('S1_Util%'):.0f}%" if pd.notna(r.get("S1_Util%")) else "—",
        _fmt(r.get("S2_Peak")),
        f"{r.get('S2_Util%'):.0f}%" if pd.notna(r.get("S2_Util%")) else "—",
        _fmt(r.get("S3_Peak")),
        f"{r.get('S3_Util%'):.0f}%" if pd.notna(r.get("S3_Util%")) else "—",
        _fmt(r.get("S4_Peak")),
        f"{r.get('S4_Util%'):.0f}%" if pd.notna(r.get("S4_Util%")) else "—",
    ])
sbs_tbl = Table(sbs_rows, colWidths=[2.1*inch, 0.7*inch, 0.65*inch, 0.6*inch,
                                      0.65*inch, 0.6*inch, 0.65*inch, 0.6*inch,
                                      0.65*inch, 0.6*inch])
ts = TableStyle([
    ("BACKGROUND", (0,0), (-1,0), PALETTE["header_bg"]),
    ("TEXTCOLOR",  (0,0), (-1,0), PALETTE["header_text"]),
    ("FONTNAME",   (0,0), (-1,0), "Helvetica-Bold"),
    ("FONTSIZE",   (0,0), (-1,-1), 7.5),
    ("ALIGN",      (1,1), (-1,-1), "RIGHT"),
    ("ALIGN",      (0,0), (-1,0),  "CENTER"),
    ("GRID",       (0,0), (-1,-1), 0.25, colors.grey),
    ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, PALETTE["row_alt"]]),
    ("LEFTPADDING",   (0,0), (-1,-1), 3),
    ("RIGHTPADDING",  (0,0), (-1,-1), 3),
])
# Color util cells per scenario (cols 3, 5, 7, 9)
util_cols = [3, 5, 7, 9]
for ri, site in enumerate(display_order, start=1):
    if site not in sbs.index: continue
    r = sbs.loc[site]
    for ci, util_key in zip(util_cols, ["S1_Util%","S2_Util%","S3_Util%","S4_Util%"]):
        v = r.get(util_key)
        if pd.notna(v):
            ts.add("BACKGROUND", (ci, ri), (ci, ri), _status_cell(v))
    if "[CLOSED]" in str(site):
        ts.add("TEXTCOLOR", (0, ri), (-1, ri), PALETTE["muted"])
        ts.add("FONTNAME", (0, ri), (0, ri), "Helvetica-Oblique")
sbs_tbl.setStyle(ts)
story.append(sbs_tbl)
story.append(Spacer(1, 0.15*inch))

story.append(Paragraph("RECOMMENDATION", H2))
story.append(Paragraph(
    "<b>S3 (ABE-3 exit, Dossier→ABE-5, rest to EWR-9+RDG-1) is the cleanest path.</b> "
    "It removes the smallest underutilized site (ABE-3, only 116% peak), preserves Dossier's existing relationship at ABE-5, "
    "and uses RDG-1 as a relief valve for only ~1,600 PE — well within any reasonable greenfield ceiling. "
    "S2 (close ABE-5) forces AMOS into ABE-4 at 307% Util — workable only with expansion. "
    "S4 (close 3 sites) overloads ABE-1 to 243%, which requires a parallel expansion at ABE-1 or moving more volume to RDG-1.",
    REC))

story.append(PageBreak())

# ── Methodology ──
story.append(Paragraph("Methodology & Caveats", H2))
notes = [
    ("AMOS normalization (pass 1)",
     "The raw gastank projected AMOS network PE jumping from 10,193 (Oct '26) → 34,803 (Nov '26) = +241% MoM, "
     "then to 62,998 by Feb '27. Root cause: inbound seasonality from 2025-Nov was applied uncapped against a "
     "Feb '27 outbound forecast that fell short. We replaced Nov-Feb with a linear trend at +1,484 PE/mo "
     "(= average of pre-spike Now→Oct MoM deltas), keeping the Oct site split (ABE-5 27% / ONT-11 73%). "
     "Final Feb '27: 16,129 PE network — close to a flat continuation of observed H2 ramp."),
    ("Over-projected merchant cap (pass 2)",
     "Same root cause as AMOS — prior-year seasonality multipliers compounding against an outbound forecast "
     "that doesn't keep pace. Detection: any merchant with Now PE ≥ 50 AND peak/now ≥ 2.5× was flagged "
     "(64 merchants network-wide, AMOS excluded since already hand-normalized). "
     "Cap: each forward month bound at 12% MoM above the prior month (= 2.46× max over the 8-month horizon). "
     "Months projected at or below the cap are left alone. Loc-type, Vol Cuft, In/Out Units columns scaled "
     "proportionally to preserve type mix. Top NE-impacted sites: FTW-1 (-27.5K PE-mo), ONT-1 (-11.6K), "
     "ABE-1 (-11.5K), MDW-10 (-11.4K), EWR-2 (-7.8K)."),
    ("Scenario reassignment logic",
     "S2 = all ABE-5 merchant rows remapped to ABE-4 (SiteName replace). "
     "S3 = ABE-3 split: Dossier (UID 219650) → ABE-5; all other ABE-3 merchants halved and duplicated to (EWR-9, RDG-1). "
     "S4 = each of (PHL-1, EWR-2, PHL-2) split in thirds across (ABE-1, RDG-1, ABE-5). "
     "Loc-type columns and PE column scaled by the same factor — preserves merchant type mix."),
    ("PE conversion factors (from dim_packagetype)",
     "Bin=0.028, Pallette=1.0, Shelf=0.095, HalfPallet=0.5, DoublePallet=2.0, TallPallet=2.0, BulkPallet=4.0, "
     "RingBin=0.028, ShoeShelf=0.095, DrawerBinS/L=0.028. "
     "PE per row = Σ(loc_count × factor). Δ PE = MoM diff within (UserId, SiteName)."),
    ("Capacity ceiling — read with caution",
     "Ceiling = TotalLocations × current PE-per-loc (occupied-type weighted). "
     "This is a FLOOR estimate. Pallet-dense sites with vertical / overflow racks (ABE-5, EWR-9) "
     "likely have 15-30% more usable PE not reflected here. Util %s above 100% should be read as 'at or near max with current type mix'."),
    ("RDG-1 (Reading PA)",
     "Treated as greenfield destination — current PE = 0, ceiling = unset. "
     "User must input the actual contracted PE for sign-off."),
    ("What this view does NOT cover",
     "(1) Service-level impact of consolidation (geographic shift in outbound flow). "
     "(2) Labor / shift staffing changes at receiving sites. "
     "(3) Merchant churn risk if relocated. "
     "(4) Operational lift cost / pallet-move transition timing. "
     "These belong in the qualitative scenario brief, not the PE math."),
]
for title, body in notes:
    story.append(Paragraph(f"<b>{title}.</b> {body}", NORMAL))
    story.append(Spacer(1, 0.06*inch))

# ── Footer / generation info ──
story.append(Spacer(1, 0.2*inch))
story.append(Paragraph(
    f"<i>Source files: gastank_v2_2026-06-09_fully_normalized.xlsx · "
    f"ne_scenarios_pe_fully_normalized_2026-06-09.xlsx · "
    f"over_projected_audit_2026-06-09.xlsx</i>", META))

# ── Build ──
print(f"Writing {DST.name}...", flush=True)
doc = SimpleDocTemplate(str(DST), pagesize=landscape(letter),
                        leftMargin=0.4*inch, rightMargin=0.4*inch,
                        topMargin=0.4*inch, bottomMargin=0.4*inch,
                        title="Northeast Capacity Scenarios — Updated",
                        author="Capacity Ops")
doc.build(story)
print(f"Done: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)
