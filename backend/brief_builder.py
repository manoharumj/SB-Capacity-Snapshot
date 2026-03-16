"""
brief_builder.py
────────────────
Builds a capacity brief .docx from dashboard payload data.
Called by the /api/generate-brief endpoint in main.py.
Uses python-docx (already a project dependency).
"""

import io
import logging
from datetime import datetime, timezone
from typing import Any

from docx import Document
from docx.shared import Pt, RGBColor, Inches, Twips
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

logger = logging.getLogger(__name__)

# ── Colour palette ────────────────────────────────────────────────────────────
def rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

RED    = "C0392B"; AMBER  = "854F0B"; GREEN  = "3B6D11"; BLUE   = "185FA5"
LRED   = "FCEBEB"; LAMBER = "FAEEDA"; LGREEN = "EAF3DE"; LBLUE  = "E6F1FB"
NAVY   = "1B2B4B"; GRAY   = "5F5E5A"; LGRAY  = "F1EFE8"; RULE   = "CCCCCC"
WHITE  = "FFFFFF"; BLACK  = "000000"


# ── XML helpers ───────────────────────────────────────────────────────────────

def set_cell_bg(cell, hex_color: str):
    tc   = cell._tc
    tcPr = tc.get_or_add_tcPr()
    shd  = OxmlElement("w:shd")
    shd.set(qn("w:val"),   "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"),  hex_color.lstrip("#"))
    tcPr.append(shd)


def set_cell_borders(cell, color: str = RULE):
    c = color.lstrip("#")
    tc   = cell._tc
    tcPr = tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        b = OxmlElement(f"w:{side}")
        b.set(qn("w:val"),   "single")
        b.set(qn("w:sz"),    "4")
        b.set(qn("w:space"), "0")
        b.set(qn("w:color"), c)
        borders.append(b)
    tcPr.append(borders)


def set_no_borders(cell):
    tc   = cell._tc
    tcPr = tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        b = OxmlElement(f"w:{side}")
        b.set(qn("w:val"),   "none")
        b.set(qn("w:sz"),    "0")
        b.set(qn("w:space"), "0")
        b.set(qn("w:color"), "auto")
        borders.append(b)
    tcPr.append(borders)


def set_col_width(cell, width_inches: float):
    tc   = cell._tc
    tcPr = tc.get_or_add_tcPr()
    tcW  = OxmlElement("w:tcW")
    tcW.set(qn("w:w"),    str(int(width_inches * 1440)))
    tcW.set(qn("w:type"), "dxa")
    tcPr.append(tcW)


def set_cell_margins(cell, top=80, bottom=80, left=120, right=120):
    tc   = cell._tc
    tcPr = tc.get_or_add_tcPr()
    mar  = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        m = OxmlElement(f"w:{side}")
        m.set(qn("w:w"),    str(val))
        m.set(qn("w:type"), "dxa")
        mar.append(m)
    tcPr.append(mar)


def set_table_width(table, width_inches: float):
    tbl  = table._tbl
    tblPr = tbl.find(qn("w:tblPr"))
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl.insert(0, tblPr)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"),    str(int(width_inches * 1440)))
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)


# ── Text helpers ──────────────────────────────────────────────────────────────

def add_run(para, text: str, bold=False, size_pt=11, color=BLACK, italic=False):
    run = para.add_run(text)
    run.bold   = bold
    run.italic = italic
    run.font.size  = Pt(size_pt)
    run.font.color.rgb = rgb(color)
    run.font.name  = "Arial"
    return run


def add_para(doc_or_cell, text: str, bold=False, size_pt=11, color=BLACK,
             align=None, space_before=6, space_after=6, italic=False):
    if hasattr(doc_or_cell, "add_paragraph"):
        para = doc_or_cell.add_paragraph()
    else:
        para = doc_or_cell.paragraphs[0] if doc_or_cell.paragraphs else doc_or_cell.add_paragraph()
    if align:
        para.alignment = align
    para.paragraph_format.space_before = Pt(space_before)
    para.paragraph_format.space_after  = Pt(space_after)
    add_run(para, text, bold=bold, size_pt=size_pt, color=color, italic=italic)
    return para


def cell_para(cell, text: str, bold=False, size_pt=10, color=BLACK,
              align=None, space_before=3, space_after=3, italic=False):
    """Write into a table cell — clears the default empty paragraph first."""
    para = cell.paragraphs[0]
    para.clear()
    if align:
        para.alignment = align
    para.paragraph_format.space_before = Pt(space_before)
    para.paragraph_format.space_after  = Pt(space_after)
    add_run(para, text, bold=bold, size_pt=size_pt, color=color, italic=italic)
    # Extra paragraphs → remove
    for p in cell.paragraphs[1:]:
        p._element.getparent().remove(p._element)
    return para


def add_cell_para(cell, text: str, bold=False, size_pt=10, color=BLACK,
                  align=None, space_before=2, space_after=2):
    """Add an additional paragraph to a cell (for multi-line cells)."""
    para = cell.add_paragraph()
    para.clear()
    if align:
        para.alignment = align
    para.paragraph_format.space_before = Pt(space_before)
    para.paragraph_format.space_after  = Pt(space_after)
    add_run(para, text, bold=bold, size_pt=size_pt, color=color)
    return para


# ── Formatting helpers ────────────────────────────────────────────────────────

def fmt_pct(v):
    try:
        return f"{round(float(v), 1):.1f}%"
    except (TypeError, ValueError):
        return "—"

def fmt_cube(v):
    try:
        v = float(v)
        if v >= 1_000_000: return f"{v/1_000_000:.1f}M cu ft"
        if v >= 1_000:     return f"{v/1_000:.0f}K cu ft"
        return f"{v:,.0f} cu ft"
    except (TypeError, ValueError):
        return "—"

def fmt_sign(v):
    try:
        v = float(v)
        return f"+{v:.2f}%/wk" if v >= 0 else f"{v:.2f}%/wk"
    except (TypeError, ValueError):
        return "—"

def status_of(util):
    if util >= 85: return ("At threshold", RED,   LRED)
    if util >= 80: return ("Approaching",  AMBER, LAMBER)
    if util >= 70: return ("Watch",        AMBER, LAMBER)
    if util >= 55: return ("Stable",       GREEN, LGREEN)
    return               ("Headroom",      GREEN, LGREEN)

def util_color(u):
    if u >= 85: return RED
    if u >= 80: return AMBER
    if u >= 70: return AMBER
    return GREEN


# ── Header / footer ───────────────────────────────────────────────────────────

def add_header(doc, title_text: str, date_text: str):
    section  = doc.sections[0]
    header   = section.header
    # Clear default content
    for p in header.paragraphs:
        p._element.getparent().remove(p._element)

    tbl = header.add_table(rows=1, cols=2, width=Inches(6.5))
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"

    left, right = tbl.rows[0].cells
    set_col_width(left,  4.5)
    set_col_width(right, 2.0)
    set_cell_bg(left,  NAVY)
    set_cell_bg(right, NAVY)
    set_no_borders(left)
    set_no_borders(right)
    set_cell_margins(left,  top=100, bottom=100, left=160, right=120)
    set_cell_margins(right, top=100, bottom=100, left=120, right=160)

    cell_para(left,  title_text, bold=True, size_pt=10, color=WHITE)
    cell_para(right, date_text,  bold=False, size_pt=9, color="9FAFCF",
              align=WD_ALIGN_PARAGRAPH.RIGHT)


def add_footer(doc):
    section = doc.sections[0]
    footer  = section.footer
    for p in footer.paragraphs:
        p._element.getparent().remove(p._element)
    para = footer.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.space_before = Pt(4)
    add_run(para, "Internal use only  —  Capacity Intelligence Dashboard",
            size_pt=8, color=GRAY)


# ── Section building blocks ───────────────────────────────────────────────────

def add_rule(doc):
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(0)
    para.paragraph_format.space_after  = Pt(0)
    pPr  = para._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bot  = OxmlElement("w:bottom")
    bot.set(qn("w:val"),   "single")
    bot.set(qn("w:sz"),    "4")
    bot.set(qn("w:space"), "1")
    bot.set(qn("w:color"), RULE)
    pBdr.append(bot)
    pPr.append(pBdr)


def add_section_label(doc, text: str):
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(16)
    para.paragraph_format.space_after  = Pt(4)
    add_run(para, text.upper(), bold=True, size_pt=9, color=GRAY)


def add_h2(doc, text: str):
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(10)
    para.paragraph_format.space_after  = Pt(4)
    add_run(para, text, bold=True, size_pt=13, color=NAVY)


def add_sub(doc, text: str):
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(0)
    para.paragraph_format.space_after  = Pt(8)
    add_run(para, text, size_pt=10, color=GRAY)


def add_body(doc, text: str, space_before=0, space_after=6):
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(space_before)
    para.paragraph_format.space_after  = Pt(space_after)
    add_run(para, text, size_pt=10, color="222222")


def add_spacer(doc, pt=8):
    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(pt)
    para.paragraph_format.space_after  = Pt(0)


# ── KPI tile table ────────────────────────────────────────────────────────────

def add_kpi_table(doc, items: list[dict]):
    """items: [{label, value, sub='', color=BLACK, subColor=GRAY}]"""
    n    = len(items)
    w    = 6.5 / n
    tbl  = doc.add_table(rows=1, cols=n)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"
    row = tbl.rows[0]
    for i, item in enumerate(items):
        cell = row.cells[i]
        set_col_width(cell, w)
        set_cell_bg(cell, LGRAY)
        set_cell_borders(cell, RULE)
        set_cell_margins(cell, top=110, bottom=110, left=140, right=140)
        cell_para(cell, item["label"],
                  size_pt=9, color=GRAY, space_before=2, space_after=3)
        add_cell_para(cell, item["value"],
                      bold=True, size_pt=14, color=item.get("color", BLACK),
                      space_before=0, space_after=3)
        add_cell_para(cell, item.get("sub", ""),
                      size_pt=8, color=item.get("subColor", GRAY),
                      space_before=0, space_after=2)
    doc.add_paragraph().paragraph_format.space_after = Pt(4)


# ── Site summary table ────────────────────────────────────────────────────────

def add_site_table(doc, sites: list[dict]):
    col_w = [1.9, 0.7, 0.7, 1.0, 1.1, 1.1]
    headers = ["Site", "Util %", "Fill %", "Headroom to 85%", "Capacity Status", "Closes"]

    tbl = doc.add_table(rows=1 + len(sites), cols=6)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"

    # Header row
    hrow = tbl.rows[0]
    for i, (h, w) in enumerate(zip(headers, col_w)):
        cell = hrow.cells[i]
        set_col_width(cell, w)
        set_cell_bg(cell, NAVY)
        set_cell_borders(cell, NAVY)
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    # Data rows
    for r_idx, s in enumerate(sites):
        drow = tbl.rows[r_idx + 1]
        rbg  = WHITE if r_idx % 2 == 0 else "F8F8F6"
        u    = s.get("util", 0)
        f    = s.get("fill", 0)
        hr   = s.get("headroomCuft", 0)
        st_text, st_color, st_bg = status_of(u)

        dir_status = s.get("dir_status", "")
        close_date = s.get("dir_close_date", "") or ""
        # Capacity status column
        if dir_status == "To be Closed":
            cap_text, cap_color, cap_bg = "Exiting", RED, LRED
        elif dir_status == "New Launch":
            cap_text, cap_color, cap_bg = "New Launch", GREEN, LGREEN
        elif dir_status == "Debate":
            cap_text, cap_color, cap_bg = "Under Review", AMBER, LAMBER
        else:
            cap_text, cap_color, cap_bg = "Active", GRAY, rbg

        # Close date display
        close_display = close_date[:7] if close_date else "—"
        close_color   = RED if dir_status == "To be Closed" else GRAY

        vals = [
            (s.get("SiteName", ""), BLACK,        rbg,     True),
            (fmt_pct(u),            util_color(u), rbg,    True),
            (fmt_pct(f),            BLACK,         rbg,    False),
            ("0 cu ft" if u >= 85 else f"+{fmt_cube(hr)}", RED if u >= 85 else GRAY, rbg, False),
            (cap_text,              cap_color,     cap_bg, True),
            (close_display,         close_color,   rbg,    False),
        ]
        for i, (txt, col, bg, bold) in enumerate(vals):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i])
            set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE)
            set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, txt, bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)


# ── Callout box ───────────────────────────────────────────────────────────────

def add_callout(doc, label_text: str, body_text: str, bg: str, text_color: str, accent: str):
    tbl = doc.add_table(rows=1, cols=2)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"

    accent_cell, body_cell = tbl.rows[0].cells
    set_col_width(accent_cell, 0.12)
    set_col_width(body_cell,   6.38)
    set_cell_bg(accent_cell, accent)
    set_cell_bg(body_cell,   bg)
    set_no_borders(accent_cell)
    set_no_borders(body_cell)
    set_cell_margins(accent_cell, top=80, bottom=80, left=0, right=0)
    set_cell_margins(body_cell,   top=90, bottom=90, left=130, right=130)

    cell_para(accent_cell, "", size_pt=9)
    cell_para(body_cell, label_text, bold=True, size_pt=9, color=text_color,
              space_before=2, space_after=3)
    add_cell_para(body_cell, body_text, size_pt=9, color=text_color,
                  space_before=0, space_after=2)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)


# ── Actions table ─────────────────────────────────────────────────────────────

def add_actions_table(doc, items: list[dict]):
    col_w   = [0.35, 3.4, 2.75]
    headers = ["#", "Action", "Owner / Due"]

    tbl = doc.add_table(rows=1 + len(items), cols=3)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"

    hrow = tbl.rows[0]
    for i, (h, w) in enumerate(zip(headers, col_w)):
        cell = hrow.cells[i]
        set_col_width(cell, w)
        set_cell_bg(cell, NAVY)
        set_cell_borders(cell, NAVY)
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    for r_idx, item in enumerate(items):
        drow = tbl.rows[r_idx + 1]
        rbg  = WHITE if r_idx % 2 == 0 else "F8F8F6"

        num_cell   = drow.cells[0]
        body_cell  = drow.cells[1]
        owner_cell = drow.cells[2]

        set_col_width(num_cell,   col_w[0])
        set_col_width(body_cell,  col_w[1])
        set_col_width(owner_cell, col_w[2])

        set_cell_bg(num_cell,   LBLUE)
        set_cell_bg(body_cell,  rbg)
        set_cell_bg(owner_cell, rbg)
        set_cell_borders(num_cell,   RULE)
        set_cell_borders(body_cell,  RULE)
        set_cell_borders(owner_cell, RULE)
        set_cell_margins(num_cell,   top=80, bottom=80, left=60, right=60)
        set_cell_margins(body_cell,  top=90, bottom=90, left=100, right=100)
        set_cell_margins(owner_cell, top=90, bottom=90, left=100, right=100)

        cell_para(num_cell, str(r_idx + 1), bold=True, size_pt=10, color=BLUE,
                  align=WD_ALIGN_PARAGRAPH.CENTER)
        cell_para(body_cell, item["title"], bold=True, size_pt=9, color=BLACK,
                  space_before=2, space_after=3)
        add_cell_para(body_cell, item["body"], size_pt=9, color=GRAY,
                      space_before=0, space_after=2)
        cell_para(owner_cell, item["owner"], bold=True, size_pt=9, color=BLACK,
                  space_before=2, space_after=3)
        add_cell_para(owner_cell, item["due"], bold=True, size_pt=9, color=RED,
                      space_before=0, space_after=2)


# ── Main entry point ──────────────────────────────────────────────────────────

def build_brief(payload: dict, selected_regions: list[str]) -> bytes:
    """
    Build a capacity brief .docx and return it as bytes.
    payload: the dashboard payload dict (sites, site_history, inbound_wro data etc.)
    selected_regions: list of region names to include
    """
    all_sites    = [s for s in (payload.get("sites") or [])
                    if s.get("regionname") in selected_regions]
    site_history = [r for r in (payload.get("site_history") or [])
                    if r.get("regionname") in selected_regions]
    wro_data     = payload.get("inbound_wro") or []
    uf_data      = payload.get("unit_forecast") or []

    # Load site directory (closures, launches, status flags)
    import re
    try:
        from backend.db import load_site_directory
        raw_dir = load_site_directory()
    except Exception:
        raw_dir = []

    def _extract_code(name: str) -> str:
        m = re.search(r'\b([A-Z]{2,4}-\d+[A-Z]?)\b', str(name))
        return m.group(1).upper() if m else ""

    dir_by_code: dict[str, dict] = {}
    for entry in raw_dir:
        code = _extract_code(entry.get("site_name", ""))
        if code:
            dir_by_code[code] = entry

    def get_dir_entry(site_name: str) -> dict:
        return dir_by_code.get(_extract_code(site_name), {})

    # Latest snapshot per site
    latest_by_site: dict[str, dict] = {}
    for r in site_history:
        sn = r.get("SiteName")
        if sn and (sn not in latest_by_site or r["weekstart"] > latest_by_site[sn]["weekstart"]):
            latest_by_site[sn] = r

    latest_date = max((r["weekstart"] for r in latest_by_site.values()), default="—")

    # Enrich site list with latest metrics + directory status
    site_metrics = []
    for s in all_sites:
        h    = latest_by_site.get(s["SiteName"], {})
        util = float(h.get("loc_cube_util_pct") or 0)
        fill = float(h.get("loc_fill_pct") or 0)
        cap  = float(h.get("Total_cube_capacity") or 0)
        occ  = float(h.get("Occ_loc_cube") or 0)
        headroom = max(0.0, cap * 0.85 - occ)
        de   = get_dir_entry(s["SiteName"])
        site_metrics.append({**s, "util": util, "fill": fill,
                              "cap": cap, "occ": occ, "headroomCuft": headroom,
                              "dir_status":     de.get("status", ""),
                              "dir_close_date": de.get("close_date") or "",
                              "dir_notes":      de.get("notes", "")})
    site_metrics.sort(key=lambda s: s["util"], reverse=True)

    # WRO by site
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    wro_by_site: dict[str, dict] = {}
    for r in wro_data:
        sn = r.get("SiteName")
        if not sn or sn not in {s["SiteName"] for s in site_metrics}:
            continue
        if sn not in wro_by_site:
            wro_by_site[sn] = {"rows": 0, "future": 0.0, "back": 0.0}
        d    = (r.get("Date") or "")[:10]
        cube = float(r.get("Inbound_Cube") or 0)
        wro_by_site[sn]["rows"] += 1
        if d >= today_str and d[:4] != "9999":
            wro_by_site[sn]["future"] += cube
        elif d < today_str:
            wro_by_site[sn]["back"] += cube

    # Region roll-ups
    region_data: dict[str, dict] = {}
    for rname in selected_regions:
        rsites = [s for s in site_metrics if s.get("regionname") == rname]
        tot_cap = sum(s["cap"] for s in rsites)
        tot_occ = sum(s["occ"] for s in rsites)
        util    = (tot_occ / tot_cap * 100) if tot_cap > 0 else 0.0

        # Velocity over last 10 weeks
        from collections import defaultdict
        week_agg: dict[str, dict] = defaultdict(lambda: {"occ": 0.0, "cap": 0.0})
        for r in site_history:
            if r.get("regionname") != rname:
                continue
            ws = r.get("weekstart", "")
            week_agg[ws]["occ"] += float(r.get("Occ_loc_cube") or 0)
            week_agg[ws]["cap"] += float(r.get("Total_cube_capacity") or 0)
        weeks = sorted(week_agg.keys())[-11:]
        velocity = None
        if len(weeks) >= 2:
            f = week_agg[weeks[0]];  l = week_agg[weeks[-1]]
            uf = (f["occ"] / f["cap"] * 100) if f["cap"] > 0 else 0
            ul = (l["occ"] / l["cap"] * 100) if l["cap"] > 0 else 0
            velocity = (ul - uf) / (len(weeks) - 1)

        region_data[rname] = {
            "sites":      rsites,
            "tot_cap":    tot_cap,
            "util":       util,
            "at_thresh":  sum(1 for s in rsites if s["util"] >= 85),
            "approaching":sum(1 for s in rsites if 80 <= s["util"] < 85),
            "velocity":   velocity,
        }

    # ── Build document ────────────────────────────────────────────────────────
    doc = Document()

    # Page margins — 0.75" all round
    for section in doc.sections:
        section.page_width  = Inches(8.5)
        section.page_height = Inches(11)
        for attr in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
            setattr(section, attr, Inches(0.75))

    # Default font
    doc.styles["Normal"].font.name = "Arial"
    doc.styles["Normal"].font.size = Pt(11)

    region_label = "  ·  ".join(r.upper() for r in selected_regions)
    now      = datetime.now(timezone.utc)
    date_str = f"{now.strftime('%B')} {now.day}, {now.year}"

    add_header(doc, f"{region_label}  —  Capacity Brief", f"{date_str}  |  Confidential")
    add_footer(doc)

    # ── Cover ─────────────────────────────────────────────────────────────────
    add_spacer(doc, 12)
    lbl = doc.add_paragraph()
    lbl.paragraph_format.space_before = Pt(0)
    lbl.paragraph_format.space_after  = Pt(4)
    add_run(lbl, region_label, bold=True, size_pt=10, color=GRAY)

    total_at_thresh  = sum(rd["at_thresh"]   for rd in region_data.values())
    total_approaching = sum(rd["approaching"] for rd in region_data.values())

    if total_at_thresh > 0:
        headline = (f"{total_at_thresh} site{'s' if total_at_thresh > 1 else ''} at threshold. "
                    + (f"{total_approaching} more approaching. " if total_approaching > 0 else "")
                    + "Action needed this week.")
    elif total_approaching > 0:
        headline = f"{total_approaching} site{'s' if total_approaching > 1 else ''} approaching 85%. Monitor closely."
    else:
        headline = "Region is within comfortable operating range. No immediate action required."

    hl = doc.add_paragraph()
    hl.paragraph_format.space_before = Pt(0)
    hl.paragraph_format.space_after  = Pt(8)
    add_run(hl, headline, bold=True, size_pt=18, color=BLACK)

    meta = doc.add_paragraph()
    meta.paragraph_format.space_before = Pt(0)
    meta.paragraph_format.space_after  = Pt(8)
    add_run(meta,
            f"{len(site_metrics)} sites  ·  "
            f"{fmt_cube(sum(s['cap'] for s in site_metrics))} total capacity  ·  "
            f"Data as of {latest_date}",
            size_pt=10, color=GRAY)

    add_rule(doc)

    # ── One section per region ────────────────────────────────────────────────
    for rname in selected_regions:
        rd = region_data.get(rname)
        if not rd:
            continue

        util     = rd["util"]
        velocity = rd["velocity"]
        sites    = rd["sites"]
        at_thresh    = rd["at_thresh"]
        approaching  = rd["approaching"]

        weeks_to_80 = round((80 - util) / velocity) if velocity and velocity > 0 and util < 80 else None
        weeks_to_75 = round((75 - util) / velocity) if velocity and velocity > 0 and util < 75 else None

        # 1 — where we are
        add_section_label(doc, f"{rname}  —  1. where we are")
        add_h2(doc, f"{rname}: {fmt_pct(util)} weighted utilisation")
        add_sub(doc, f"{len(sites)} sites  ·  {fmt_cube(rd['tot_cap'])} total capacity")

        add_kpi_table(doc, [
            {"label": "Region util",   "value": fmt_pct(util),
             "color": RED if util >= 85 else AMBER if util >= 75 else BLACK,
             "sub":   f"+{round(util - (util - (velocity or 0) * 10), 1):.1f} ppt (10 wks)" if velocity else ""},
            {"label": "Sites ≥ 85%",   "value": str(at_thresh),
             "color": RED if at_thresh > 0 else GREEN,
             "sub":   "at threshold" if at_thresh > 0 else "none at threshold"},
            {"label": "Sites 80–85%",  "value": str(approaching),
             "color": AMBER if approaching > 0 else GREEN,
             "sub":   "approaching" if approaching > 0 else "none approaching"},
            {"label": "Fill velocity", "value": fmt_sign(velocity) if velocity is not None else "—",
             "color": AMBER if velocity and velocity > 0.5 else BLACK,
             "sub":   f"~{weeks_to_80} wks to 80%" if weeks_to_80 else (f"~{weeks_to_75} wks to 75%" if weeks_to_75 else "")},
        ])

        # 2 — site by site
        add_section_label(doc, f"{rname}  —  2. site by site")
        add_h2(doc, "Utilisation by site — latest snapshot")
        add_sub(doc, f"As of {latest_date}")
        add_site_table(doc, sites)

        # Exiting site callout
        exiting_sites = [s for s in sites if s.get("dir_status") == "To be Closed"]
        if exiting_sites:
            exit_list = "  ·  ".join(
                f"{s['SiteName']} (exit {s['dir_close_date'][:7] if s['dir_close_date'] else 'TBD'})"
                for s in exiting_sites
            )
            add_callout(
                doc,
                f"{len(exiting_sites)} site{'s' if len(exiting_sites) > 1 else ''} scheduled for exit",
                f"{exit_list}. Do not redirect new inbound WROs to these sites. Ensure merchant migration plans are in place before close dates.",
                LRED, "501313", RED,
            )

        # WRO callouts for hot non-exiting sites
        for s in [s for s in sites if s["util"] >= 80 and s.get("dir_status") != "To be Closed"]:
            wro = wro_by_site.get(s["SiteName"], {})
            total_wro = wro.get("future", 0) + wro.get("back", 0)
            if total_wro > 0:
                pct_back = round(wro["back"] / total_wro * 100)
                body = (f"{wro['rows']} open WRO rows  ·  Total inbound: {fmt_cube(total_wro)}  ·  "
                        f"Future (dated): {fmt_cube(wro['future'])}  ·  "
                        f"Backdated / overdue: {fmt_cube(wro['back'])} ({pct_back}%)"
                        + (" — high backdated share, inbound may land without warning." if pct_back > 40 else "."))
                add_callout(
                    doc,
                    f"{s['SiteName']} — inbound WRO pressure",
                    body,
                    LRED   if pct_back > 40 else LAMBER,
                    "501313" if pct_back > 40 else "412402",
                    RED    if pct_back > 40 else AMBER,
                )

        # Relief capacity callout — exclude exiting sites
        relief_sites = [s for s in sites if s["util"] < 60 and s.get("dir_status") != "To be Closed"]
        if relief_sites and at_thresh > 0:
            total_relief = sum(s["headroomCuft"] for s in relief_sites)
            add_callout(
                doc,
                "Relief capacity available",
                f"{', '.join(s['SiteName'] + ' (' + fmt_pct(s['util']) + ')' for s in relief_sites)} "
                f"— combined {fmt_cube(total_relief)} headroom to 85%. "
                "Inbound WRO redirection to these sites can relieve pressure on constrained buildings.",
                LGREEN, "173404", GREEN,
            )

    # ── Actions ───────────────────────────────────────────────────────────────
    action_items = []

    # Exiting sites — flag separately from capacity alerts
    exiting = [s for s in site_metrics if s.get("dir_status") == "To be Closed"]
    for s in exiting:
        close_date = s.get("dir_close_date", "") or "TBD"
        notes      = s.get("dir_notes", "")
        action_items.append({
            "title": f"{s['SiteName']} — scheduled exit by {close_date[:7] if close_date != 'TBD' else 'TBD'}",
            "body":  (f"This site is planned for closure. Do not redirect new inbound WROs here. "
                      + (f"Notes: {notes}" if notes else "Confirm merchant migration plan and exit timeline with network planning.")),
            "owner": "Network Planning",
            "due":   close_date[:7] if close_date and close_date != "TBD" else "See plan",
        })

    # High-util non-exiting sites with backdated WRO pressure
    for s in site_metrics:
        if s["util"] >= 85 and s.get("dir_status") != "To be Closed":
            wro = wro_by_site.get(s["SiteName"], {})
            total_wro = wro.get("future", 0) + wro.get("back", 0)
            pct_back  = round(wro["back"] / total_wro * 100) if total_wro > 0 else 0
            if pct_back > 30:
                action_items.append({
                    "title": f"Redirect backdated WROs away from {s['SiteName']}",
                    "body":  (f"{fmt_cube(wro['back'])} ({pct_back}%) of open inbound cube is overdue with no ETA. "
                              "Identify alternative receive sites and contact inbound teams this week."),
                    "owner": "Regional Ops",
                    "due":   "EOW",
                })

    # Approaching sites (80-85%) that are not exiting
    for s in site_metrics:
        if 80 <= s["util"] < 85 and s.get("dir_status") != "To be Closed":
            action_items.append({
                "title": f"Monitor {s['SiteName']} — {fmt_pct(s['util'])} and filling",
                "body":  (f"{fmt_cube(s['headroomCuft'])} headroom remaining to 85%. "
                          "Confirm overflow routing is pre-approved before threshold is reached."),
                "owner": "Network Planning",
                "due":   "Next biweekly",
            })

    if not action_items:
        action_items.append({
            "title": "No immediate actions required",
            "body":  "Region is within comfortable operating range. Continue monitoring fill velocity.",
            "owner": "—",
            "due":   "—",
        })

    add_section_label(doc, "actions")
    add_h2(doc, f"{len(action_items)} item{'s' if len(action_items) != 1 else ''} for this cycle")
    add_spacer(doc, 6)
    add_actions_table(doc, action_items)

    add_spacer(doc, 12)
    add_rule(doc)
    add_spacer(doc, 6)
    add_body(doc, "Internal use only. Generated from Capacity Intelligence Dashboard.", space_after=0)

    # ── Serialise to bytes ────────────────────────────────────────────────────
    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.read()