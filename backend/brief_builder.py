"""
brief_builder.py
────────────────
Builds a capacity brief .docx from dashboard payload data.
Called by the /api/generate-brief endpoint in main.py.
Uses python-docx (already a project dependency).
"""

import io
import logging
from collections import defaultdict
from datetime import datetime, timezone, timedelta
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


# ── Capacity outlook (26-week planning projections) ──────────────────────────

def add_capacity_outlook_section(doc, planning: dict, selected_regions: list):
    """
    Section 1b: 26-week exit-adjusted outlook.
    Shows network projection tiles, regional trajectory table,
    displaced-volume callouts, and a stress scenario note.
    Pulled entirely from build_planning_data() output.
    """
    if not planning:
        return

    net          = planning.get("network", {})
    cap          = net.get("capacity_changes", {})
    plan_regions = planning.get("regions", {})

    cur        = net.get("current_pct", 0.0)
    adj_w13    = cap.get("adjusted_w13",  net.get("w13_pct", 0.0))
    adj_w26    = cap.get("adjusted_w26",  net.get("w26_pct", 0.0))
    unadj_w13  = cap.get("unadjusted_w13", 0.0)
    unadj_w26  = cap.get("unadjusted_w26", 0.0)
    stress_w13 = cap.get("stress_w13", 0.0)
    stress_w26 = cap.get("stress_w26", 0.0)
    snap_w13   = (planning.get("short_term", {}).get("snap_w13") or "")[:7]
    snap_w26   = (planning.get("mid_term",   {}).get("snap_w26") or "")[:7]

    def _plan_color(p):
        if p >= 85: return RED
        if p >= 75: return AMBER
        if p >= 60: return BLACK
        return BLUE   # Needs Fill

    add_section_label(doc, "1b. 26-week capacity outlook")
    add_h2(doc, "Forward projections — exit & launch adjusted")
    closing_mt  = cap.get("closing_count_mt", 0)
    opening_mt  = cap.get("opening_count_mt", 0)
    cap_rem_mt  = cap.get("cap_removed_mt",  0)
    new_cap_mt  = cap.get("new_capacity_mt", 0)
    dis_mt      = cap.get("displaced_cube_mt", 0)
    add_sub(doc,
            f"{closing_mt} exits retire {fmt_cube(cap_rem_mt)} · "
            f"{opening_mt} launches add {fmt_cube(new_cap_mt)} · "
            f"{fmt_cube(dis_mt)} displaced cube re-routes to remaining network")

    # Network outlook KPI tiles
    add_kpi_table(doc, [
        {"label": "Current util",
         "value": fmt_pct(cur),
         "color": _plan_color(cur),
         "sub":   net.get("st_status", "")},
        {"label": f"W13 ({snap_w13})",
         "value": fmt_pct(adj_w13),
         "color": _plan_color(adj_w13),
         "sub":   f"naive {fmt_pct(unadj_w13)} before displacement"},
        {"label": f"W26 ({snap_w26})",
         "value": fmt_pct(adj_w26),
         "color": _plan_color(adj_w26),
         "sub":   net.get("mt_status", "")},
        {"label": f"W26 stress (launches slip)",
         "value": fmt_pct(stress_w26),
         "color": _plan_color(stress_w26),
         "sub":   f"W13 stress: {fmt_pct(stress_w13)}"},
    ])

    # Regional outlook table: Region | Now | W4 | W8 | W13 | W26 | Exits | ST | MT
    # Filter to selected_regions; fall back to all planning regions for network brief
    reg_rows = [(r, plan_regions[r]) for r in selected_regions if r in plan_regions]
    if not reg_rows:
        reg_rows = sorted(plan_regions.items(), key=lambda x: -x[1].get("w13_pct", 0.0))

    add_section_label(doc, "regional 26-week trajectory")
    add_h2(doc, "Utilisation at planning horizons by region")

    col_w = [1.35, 0.58, 0.58, 0.58, 0.70, 0.70, 0.57, 0.70, 0.74]
    hdrs  = ["Region", "Now", "W4", "W8", "W13", "W26", "Exits", "ST", "MT"]
    tbl   = doc.add_table(rows=1 + len(reg_rows), cols=9)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"
    for i, (h, w) in enumerate(zip(hdrs, col_w)):
        cell = tbl.rows[0].cells[i]
        set_col_width(cell, w)
        set_cell_bg(cell, NAVY); set_cell_borders(cell, NAVY)
        set_cell_margins(cell, top=70, bottom=70, left=80, right=80)
        cell_para(cell, h, bold=True, size_pt=8, color=WHITE)

    for ri, (rname, rv) in enumerate(sorted(reg_rows, key=lambda x: -x[1].get("w13_pct", 0.0))):
        drow   = tbl.rows[ri + 1]
        w13_p  = rv.get("w13_pct", 0.0)
        w26_p  = rv.get("w26_pct", 0.0)
        rbg    = LRED if w13_p >= 85 else (LAMBER if w13_p >= 75 else (WHITE if ri % 2 == 0 else "F8F8F6"))
        exits_mt = rv.get("closing_count_mt", 0)
        exits_str = str(exits_mt) if exits_mt else "—"

        def _sc(label):
            if label == "At Risk":   return RED
            if label == "Watch":     return AMBER
            if label == "On Track":  return GREEN
            return BLUE

        for i, (txt, col, bg, bold) in enumerate([
            (rname,                                  NAVY,                   rbg,  True),
            (fmt_pct(rv.get("current_pct", 0.0)),    _plan_color(rv.get("current_pct", 0.0)), rbg, False),
            (fmt_pct(rv.get("w4_pct",  0.0)),        _plan_color(rv.get("w4_pct",  0.0)), rbg, False),
            (fmt_pct(rv.get("w8_pct",  0.0)),        _plan_color(rv.get("w8_pct",  0.0)), rbg, False),
            (fmt_pct(w13_p),                         _plan_color(w13_p),     rbg,  True),
            (fmt_pct(w26_p),                         _plan_color(w26_p),     rbg,  True),
            (exits_str,                               RED if exits_mt else GRAY, rbg, False),
            (rv.get("st_status", "—"),               _sc(rv.get("st_status","")), rbg, True),
            (rv.get("mt_status", "—"),               _sc(rv.get("mt_status","")), rbg, True),
        ]):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i])
            set_cell_bg(cell, bg); set_cell_borders(cell, RULE)
            set_cell_margins(cell, top=60, bottom=60, left=80, right=80)
            cell_para(cell, str(txt), bold=bold, size_pt=8, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    # Critical callouts — regions ≥85% at any horizon
    for rname, rv in sorted(reg_rows, key=lambda x: -x[1].get("w13_pct", 0.0)):
        w13_p = rv.get("w13_pct", 0.0)
        w26_p = rv.get("w26_pct", 0.0)
        if w13_p < 85 and w26_p < 85:
            continue
        exits  = rv.get("closing_count_mt", 0)
        disp   = rv.get("displaced_cube_mt", 0)
        eff_st = rv.get("eff_cap_st", 0)
        horizon = "W13" if w13_p >= 85 else "W26"
        proj    = w13_p if w13_p >= 85 else w26_p
        body    = f"Projected {fmt_pct(proj)} by {horizon}."
        if disp > 0:
            body += (f" {exits} exit{'s' if exits != 1 else ''} displace "
                     f"{fmt_cube(disp)} of inventory into {fmt_cube(eff_st)} of remaining capacity.")
        body += " Review re-routing and halt discretionary inbound intake."
        add_callout(doc,
                    f"{rname} — {rv.get('st_status','?')} through W13, {rv.get('mt_status','?')} at W26",
                    body,
                    LRED if w13_p >= 85 else LAMBER,
                    "501313" if w13_p >= 85 else "412402",
                    RED  if w13_p >= 85 else AMBER)

    # Regions with no relief capacity (exits but no new opens in same region)
    opening_sites_mt = cap.get("opening_sites_st", [])  # ST openings by region
    open_regions_st  = {s.get("region", "") for s in opening_sites_mt}
    for rname, rv in reg_rows:
        if rv.get("closing_count_st", 0) > 0 and rname not in open_regions_st:
            exits_st = rv.get("closing_count_st", 0)
            disp_st  = rv.get("displaced_cube_st", 0)
            if disp_st > 0:
                add_callout(
                    doc,
                    f"{rname} — {exits_st} exit{'s' if exits_st != 1 else ''} with no replacement capacity opening in ST",
                    f"{fmt_cube(disp_st)} displaced into {fmt_cube(rv.get('eff_cap_st',0))} remaining. "
                    f"No new {rname} sites open before W13. "
                    f"Cross-region re-routing or launch acceleration required.",
                    LRED, "501313", RED,
                )

    # Stress scenario note
    if stress_w26 >= 75:
        add_callout(
            doc,
            f"Stress scenario: {fmt_pct(stress_w26)} at W26 if new sites are delayed",
            f"The exit-adjusted outlook ({fmt_pct(adj_w26)} at W26) depends on "
            f"{opening_mt} planned launches adding {fmt_cube(new_cap_mt)} to the denominator. "
            f"If those openings slip, the network reaches {fmt_pct(stress_w26)} — "
            f"{'At Risk' if stress_w26 >= 85 else 'Watch'}. Launch readiness is load-bearing.",
            LAMBER, "412402", AMBER,
        )

    # Horizon boundary note (sites closing just after the 26-week window)
    if snap_w26:
        add_spacer(doc, 2)
        np = doc.add_paragraph()
        np.paragraph_format.space_before = Pt(0)
        np.paragraph_format.space_after  = Pt(6)
        add_run(np,
                f"Planning horizon ends {snap_w26}. Sites with close dates in the 30 days after this "
                f"date are not modeled as exits — identify and flag them manually.",
                size_pt=8, color=GRAY, italic=True)


# ── New intelligence sections ─────────────────────────────────────────────────

def _merchant_wow_movers(user_hist_rows: list, merch_dim_map: dict, site_filter: set):
    """Return list of (name, site, delta, curr, uid) sorted by delta desc, scoped to site_filter."""
    from collections import defaultdict as _dd
    week_cube: dict = _dd(lambda: _dd(float))
    for r in user_hist_rows:
        if r.get("SiteName") not in site_filter:
            continue
        uid  = str(r.get("UserId", ""))
        site = r.get("SiteName", "")
        week = str(r.get("weekstart", "") or "")[:10]
        if week:
            week_cube[(uid, site)][week] += float(r.get("Product_cube_stored") or 0)
    all_weeks = sorted({w for kvs in week_cube.values() for w in kvs})
    if len(all_weeks) < 2:
        return [], all_weeks
    latest, prior = all_weeks[-1], all_weeks[-2]
    movers = []
    for (uid, site), wk_data in week_cube.items():
        delta = wk_data.get(latest, 0.0) - wk_data.get(prior, 0.0)
        if abs(delta) > 0.5:
            m = merch_dim_map.get(uid, {})
            movers.append((m.get("CompanyName") or f"User {uid}", site, delta,
                           wk_data.get(latest, 0.0), uid, m.get("Fin_segment") or "—"))
    movers.sort(key=lambda x: -x[2])
    return movers, all_weeks


def add_merchant_risk_section(doc, rname: str, sites: list, user_hist_all: list,
                               merch_dim_map: dict, pipeline_rows: list):
    """
    Section 3 (per region): Merchant Risk Drivers
    - WoW cube gainers at hot sites (≥75% util)
    - Merchants stored at exiting sites who need relocation
    - Confirmed pipeline arrivals next 90 days
    """
    from datetime import timedelta
    hot_sites    = {s["SiteName"] for s in sites if s.get("util", 0) >= 75}
    exit_sites   = {s["SiteName"] for s in sites if s.get("dir_status") == "To be Closed"}
    all_site_set = {s["SiteName"] for s in sites}

    added_label = False
    def _ensure_label():
        nonlocal added_label
        if not added_label:
            add_section_label(doc, f"{rname}  —  3. merchant risk drivers")
            added_label = True

    # ── WoW gainers at hot sites ──────────────────────────────────────────────
    movers, all_weeks = _merchant_wow_movers(user_hist_all, merch_dim_map, hot_sites)
    gainers = [(n, s, d, c, u, sg) for n, s, d, c, u, sg in movers if d > 0][:6]

    if gainers and len(all_weeks) >= 2:
        prior, latest = all_weeks[-2], all_weeks[-1]
        _ensure_label()
        add_h2(doc, f"Cube growth at constrained sites  ({prior} → {latest})")
        add_sub(doc, f"Top gainers at sites ≥75% util in {rname}")

        col_w = [2.0, 1.5, 0.85, 0.95, 1.2]
        hdrs  = ["Merchant", "Site", "Segment", "WoW +Δ", "Current cube"]
        tbl   = doc.add_table(rows=1 + len(gainers), cols=5)
        set_table_width(tbl, 6.5)
        tbl.style = "Table Grid"
        for i, (h, w) in enumerate(zip(hdrs, col_w)):
            cell = tbl.rows[0].cells[i]
            set_col_width(cell, w); set_cell_bg(cell, NAVY); set_cell_borders(cell, NAVY)
            set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
            cell_para(cell, h, bold=True, size_pt=9, color=WHITE)
        for ri, (name, site, delta, curr, uid, seg) in enumerate(gainers):
            drow = tbl.rows[ri + 1]
            rbg  = LRED if delta > 1000 else WHITE if ri % 2 == 0 else "F8F8F6"
            for i, (txt, col, bg, bold) in enumerate([
                (name[:28],             BLACK, rbg,  True),
                (site,                  GRAY,  rbg,  False),
                (seg,                   GRAY,  rbg,  False),
                (f"+{fmt_cube(delta)}", RED,   rbg,  True),
                (fmt_cube(curr),        BLACK, rbg,  False),
            ]):
                cell = drow.cells[i]
                set_col_width(cell, col_w[i]); set_cell_bg(cell, bg)
                set_cell_borders(cell, RULE); set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
                cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)
        doc.add_paragraph().paragraph_format.space_after = Pt(4)

    # ── Merchants at exiting sites ────────────────────────────────────────────
    if exit_sites:
        from collections import defaultdict as _dd2
        exit_alloc: dict = _dd2(lambda: _dd2(float))
        # Use latest week only
        all_wks_exit = sorted({str(r.get("weekstart","") or "")[:10]
                                for r in user_hist_all if r.get("SiteName") in exit_sites})
        if all_wks_exit:
            latest_ex = all_wks_exit[-1]
            for r in user_hist_all:
                if r.get("SiteName") in exit_sites and str(r.get("weekstart","") or "")[:10] == latest_ex:
                    uid  = str(r.get("UserId", ""))
                    site = r.get("SiteName", "")
                    exit_alloc[site][uid] += float(r.get("Product_cube_stored") or 0)

        reloc_lines = []
        for site in sorted(exit_sites):
            for uid, cube in sorted(exit_alloc[site].items(), key=lambda x: -x[1])[:3]:
                m    = merch_dim_map.get(uid, {})
                name = m.get("CompanyName") or f"User {uid}"
                reloc_lines.append(f"{name} @ {site}: {fmt_cube(cube)}")

        if reloc_lines:
            _ensure_label()
            add_callout(
                doc,
                f"Merchants stored at exiting site{'s' if len(exit_sites) > 1 else ''} — relocation required before close",
                "  ·  ".join(reloc_lines[:6])
                + ".  Confirm migration destination and timeline with network planning.",
                LRED, "501313", RED,
            )

    # ── Pipeline arrivals next 90 days ───────────────────────────────────────
    if pipeline_rows:
        today_str  = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cutoff_str = (datetime.now(timezone.utc) + timedelta(days=90)).strftime("%Y-%m-%d")
        arriving     = []
        rname_lower  = rname.strip().lower()
        for r in pipeline_rows:
            row_region = str(r.get("Region") or r.get("regionname") or "").strip().lower()
            if row_region != rname_lower:
                continue
            arr = str(r.get("EstimatedArrivalDate") or "")[:10]
            if not (today_str <= arr <= cutoff_str):
                continue
            if str(r.get("pipeline_freshness") or "") == "Stale":
                continue
            cube = float(r.get("EstimatedCube") or 0)
            if cube > 0:
                arriving.append(r)
        arriving.sort(key=lambda x: -(float(x.get("EstimatedCube") or 0)))

        if arriving:
            total_cube = sum(float(r.get("EstimatedCube") or 0) for r in arriving)
            lines_txt  = "  ·  ".join(
                f"{r.get('CompanyName','?')} → {r.get('SiteName') or r.get('Region','?')}"
                f" ({fmt_cube(float(r.get('EstimatedCube',0) or 0))},"
                f" arrives {str(r.get('EstimatedArrivalDate','?'))[:10]})"
                for r in arriving[:5]
            )
            if len(arriving) > 5:
                lines_txt += f" + {len(arriving)-5} more"
            _ensure_label()
            add_callout(
                doc,
                f"{len(arriving)} pipeline merchants arriving next 90 days — {fmt_cube(total_cube)} inbound to {rname}",
                lines_txt + ".",
                LAMBER, "412402", AMBER,
            )


def add_inbound_pressure_section(doc, rname: str, sites: list, wro_by_site: dict):
    """
    Section 4 (per region): Inbound vs Available Capacity Mismatch
    - Sites where future WRO cube exceeds remaining headroom to 85%
    - Auto-flag any site ≥85% with >20k cu ft future inbound
    """
    mismatch = []
    flagged  = []

    for s in sites:
        sn          = s["SiteName"]
        util        = s.get("util", 0)
        headroom    = s.get("headroomCuft", 0)
        wro         = wro_by_site.get(sn, {})
        future_wro  = wro.get("future", 0)

        if future_wro <= 0:
            continue

        if util >= 85 and future_wro > 20_000:
            flagged.append((sn, util, future_wro, headroom))

        if future_wro > headroom and headroom >= 0:
            overflow = future_wro - headroom
            mismatch.append((sn, util, future_wro, headroom, overflow))

    if not mismatch and not flagged:
        return

    add_section_label(doc, f"{rname}  —  4. inbound pressure")
    add_h2(doc, "Inbound WRO vs available capacity")
    add_sub(doc, "Sites where confirmed future inbound exceeds remaining headroom to 85%")

    rows = sorted(set(mismatch + [(sn, u, f, h, max(0, f-h)) for sn, u, f, h in flagged]),
                  key=lambda x: -x[2])[:8]

    col_w = [1.9, 0.65, 1.1, 1.1, 1.0, 0.75]
    hdrs  = ["Site", "Util %", "Future WRO", "Headroom to 85%", "Overflow", "Risk"]
    tbl   = doc.add_table(rows=1 + len(rows), cols=6)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"
    for i, (h, w) in enumerate(zip(hdrs, col_w)):
        cell = tbl.rows[0].cells[i]
        set_col_width(cell, w); set_cell_bg(cell, NAVY); set_cell_borders(cell, NAVY)
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    for ri, (sn, util, future_wro, headroom, overflow) in enumerate(rows):
        drow  = tbl.rows[ri + 1]
        rbg   = LRED if overflow > 0 else "FFF5F5" if util >= 85 else (WHITE if ri % 2 == 0 else "F8F8F6")
        risk  = "CRITICAL" if util >= 85 and overflow > 0 else ("Overflow" if overflow > 0 else "Watch")
        rcol  = RED if "CRITICAL" in risk else AMBER if "Overflow" in risk else GRAY
        for i, (txt, col, bg, bold) in enumerate([
            (sn,                    BLACK,         rbg, True),
            (fmt_pct(util),         util_color(util), rbg, True),
            (fmt_cube(future_wro),  AMBER,         rbg, False),
            (fmt_cube(headroom) if headroom > 0 else "FULL", RED if headroom <= 0 else GRAY, rbg, False),
            (f"+{fmt_cube(overflow)}" if overflow > 0 else "—", RED if overflow > 0 else GREEN, rbg, True),
            (risk,                  rcol,          rbg, True),
        ]):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i]); set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE); set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    critical = [(sn, u, f, h, ov) for sn, u, f, h, ov in rows if u >= 85 and ov > 0]
    if critical:
        add_callout(
            doc,
            f"{len(critical)} site{'s' if len(critical)>1 else ''} at threshold with inbound WRO exceeding available space",
            "  ·  ".join(
                f"{sn} ({fmt_pct(u)} util, {fmt_cube(f)} inbound, overflow {fmt_cube(ov)})"
                for sn, u, f, h, ov in critical
            ) + ".  Halt new inbound receipts and reroute to relief sites immediately.",
            LRED, "501313", RED,
        )


def add_exit_dependency_section(doc, exiting_sites: list, launches_all: list,
                                 user_hist_all: list, merch_dim_map: dict):
    """
    Network section: Exit Dependency Timeline
    - Each exiting site paired with nearest regional launch
    - Gap analysis (< 30 days = critical)
    - Merchants who need relocation mapped to candidate destinations
    """
    if not exiting_sites:
        return

    add_section_label(doc, "exit dependency timeline")
    add_h2(doc, "Site exits paired with replacement capacity")
    add_sub(doc, "Gap < 30 days flagged critical — merchants at exiting sites need confirmed relocation destination")

    today_dt = datetime.now(timezone.utc).date()

    # Index launches by region for quick lookup
    # Normalise region keys to lowercase-stripped for fuzzy matching
    from collections import defaultdict as _dd3
    launches_by_region: dict = _dd3(list)
    for lc in launches_all:
        if lc.get("open_date"):
            launches_by_region[str(lc.get("region") or "").strip().lower()].append(lc)

    col_w = [1.7, 0.8, 0.75, 1.7, 0.75, 0.75]
    hdrs  = ["Exiting Site", "Region", "Close Date", "Nearest Launch", "Launch Date", "Gap"]
    tbl   = doc.add_table(rows=1 + len(exiting_sites), cols=6)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"
    for i, (h, w) in enumerate(zip(hdrs, col_w)):
        cell = tbl.rows[0].cells[i]
        set_col_width(cell, w); set_cell_bg(cell, RED); set_cell_borders(cell, RED)
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    critical_gaps = []
    for ri, s in enumerate(sorted(exiting_sites, key=lambda x: x.get("dir_close_date") or "9999")):
        drow    = tbl.rows[ri + 1]
        rbg     = "FFF5F5" if ri % 2 == 0 else WHITE
        region  = s.get("regionname", "")
        close_d = (s.get("dir_close_date") or "")[:10]

        # Find the nearest launch in the same region (before or after close date)
        # Negative gap = launch already open before site closes (good)
        # Positive gap = launch opens after site closes (potential displacement window)
        nearest_launch = None
        gap_days       = None
        try:
            close_dt    = datetime.strptime(close_d, "%Y-%m-%d").date() if close_d else None
            region_key  = region.strip().lower()
            # Try exact match first, then prefix match (e.g. "southwest" in key)
            region_launches = launches_by_region.get(region_key, [])
            if not region_launches:
                region_launches = [
                    lc for key, lcs in launches_by_region.items()
                    if region_key in key or key in region_key
                    for lc in lcs
                ]
            if region_launches and close_dt:
                # Pick launch whose open_date is closest to close_date (abs difference)
                def _gap(lc):
                    try:
                        return abs((datetime.strptime(lc["open_date"][:10], "%Y-%m-%d").date() - close_dt).days)
                    except Exception:
                        return 99999
                nearest_launch = min(region_launches, key=_gap)
                launch_dt = datetime.strptime(nearest_launch["open_date"][:10], "%Y-%m-%d").date()
                gap_days  = (launch_dt - close_dt).days   # negative = opens before close
        except Exception:
            pass

        launch_name = nearest_launch.get("name", "—") if nearest_launch else "No launch planned"
        launch_date = (nearest_launch.get("open_date") or "")[:7] if nearest_launch else "—"
        if gap_days is None:
            gap_str = "—"
            gap_col = GRAY
        elif gap_days < 0:
            gap_str = f"{abs(gap_days)}d early"   # launch opens before site closes
            gap_col = GREEN
        elif gap_days == 0:
            gap_str = "Same day"
            gap_col = AMBER
        elif gap_days < 30:
            gap_str = f"{gap_days}d gap"
            gap_col = RED
        elif gap_days < 90:
            gap_str = f"{gap_days}d gap"
            gap_col = AMBER
        else:
            gap_str = f"{gap_days}d gap"
            gap_col = GRAY

        if gap_days is not None and 0 < gap_days < 30:
            critical_gaps.append((s.get("SiteName",""), close_d[:7], launch_name, gap_days))

        for i, (txt, col, bg, bold) in enumerate([
            (s.get("SiteName", ""), RED,        rbg, True),
            (region,               GRAY,        rbg, False),
            (close_d[:7] if close_d else "TBD", RED, rbg, True),
            (launch_name[:28],     NAVY,        rbg, False),
            (launch_date,          GREEN if nearest_launch else GRAY, rbg, False),
            (gap_str,              gap_col,     rbg, True),
        ]):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i]); set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE); set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    if critical_gaps:
        gap_txt = "  ·  ".join(
            f"{sn} closes {cd}, {ln} opens {gap}d later"
            for sn, cd, ln, gap in critical_gaps
        )
        add_callout(
            doc,
            f"{len(critical_gaps)} exit{'s' if len(critical_gaps)>1 else ''} with <30-day gap to replacement capacity — CRITICAL",
            gap_txt + ".  Merchant migrations must begin immediately to avoid displacement.",
            LRED, "501313", RED,
        )

    # Merchant relocation map — who needs to move from exiting sites
    exit_site_names = {s["SiteName"] for s in exiting_sites}
    reloc_by_site: dict = {}
    latest_wks = sorted({str(r.get("weekstart","") or "")[:10]
                          for r in user_hist_all if r.get("SiteName") in exit_site_names})
    if latest_wks:
        latest_w = latest_wks[-1]
        from collections import defaultdict as _dd4
        uid_cube_at: dict = _dd4(lambda: _dd4(float))
        for r in user_hist_all:
            if r.get("SiteName") in exit_site_names and str(r.get("weekstart","") or "")[:10] == latest_w:
                uid_cube_at[r.get("SiteName","")][str(r.get("UserId",""))] += float(r.get("Product_cube_stored") or 0)
        for site in exit_site_names:
            top = sorted(uid_cube_at[site].items(), key=lambda x: -x[1])[:4]
            if top:
                reloc_by_site[site] = [(merch_dim_map.get(uid, {}).get("CompanyName") or f"User {uid}", cube)
                                        for uid, cube in top]

    if reloc_by_site:
        add_h2(doc, "Merchants requiring relocation")
        add_sub(doc, "Allocated at closing sites — migration plan needed before close date")
        for site, merch_list in sorted(reloc_by_site.items()):
            body = "  ·  ".join(f"{name} ({fmt_cube(cube)})" for name, cube in merch_list)
            add_callout(doc, f"{site} — {len(merch_list)} merchant{'s' if len(merch_list)>1 else ''} to relocate",
                        body, LRED, "501313", RED)


def add_launch_critical_path_section(doc, launches_all: list, site_metrics: list,
                                      region_data: dict):
    """
    Network section: Launch Critical Path
    - Sites opening in next 30 / 60 / 90 days
    - Which at-risk sites in the same region they relieve
    - Note on delay impact
    """
    if not launches_all:
        return

    today_dt  = datetime.now(timezone.utc).date()
    horizons  = [(30, "Next 30 days"), (60, "Next 60 days"), (90, "Next 90 days")]
    buckets   = {30: [], 60: [], 90: []}

    for lc in launches_all:
        od = lc.get("open_date")
        if not od:
            continue
        try:
            open_dt = datetime.strptime(od[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        days_out = (open_dt - today_dt).days
        if days_out < 0:
            continue  # already open
        for h in (30, 60, 90):
            if days_out <= h:
                buckets[h].append({**lc, "_days_out": days_out})
                break

    if not any(buckets.values()):
        return

    add_section_label(doc, "launch critical path")
    add_h2(doc, "New sites opening in the next 90 days")
    add_sub(doc, "Readiness and regional relief potential")

    # Build hot-sites-by-region index
    hot_by_region: dict = {}
    for s in site_metrics:
        r = s.get("regionname", "")
        if s.get("util", 0) >= 80 and s.get("dir_status") != "To be Closed":
            hot_by_region.setdefault(r, []).append(s["SiteName"])

    col_w = [1.8, 0.85, 0.75, 0.7, 0.85, 1.55]
    hdrs  = ["Site", "Region", "Open Date", "Sq Ft", "Horizon", "Relieves"]
    all_rows = []
    for h in (30, 60, 90):
        all_rows.extend(buckets[h])

    if not all_rows:
        return

    tbl = doc.add_table(rows=1 + len(all_rows), cols=6)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"
    for i, (h, w) in enumerate(zip(hdrs, col_w)):
        cell = tbl.rows[0].cells[i]
        set_col_width(cell, w); set_cell_bg(cell, "173404"); set_cell_borders(cell, "173404")
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    for ri, lc in enumerate(all_rows):
        drow    = tbl.rows[ri + 1]
        rbg     = "EAFBEA" if lc["_days_out"] <= 30 else (WHITE if ri % 2 == 0 else "F8F8F6")
        region   = lc.get("region", "")
        sqft     = lc.get("sqft") or 0
        # Fuzzy match region key
        rlower   = region.strip().lower()
        hot      = hot_by_region.get(region, hot_by_region.get(
            next((k for k in hot_by_region if rlower in k.lower() or k.lower() in rlower), ""), []
        ))
        relieves = ", ".join(hot[:3]) if hot else "—"
        horizon_lbl = "≤30d" if lc["_days_out"] <= 30 else ("≤60d" if lc["_days_out"] <= 60 else "≤90d")

        for i, (txt, col, bg, bold) in enumerate([
            (lc.get("name","?"),            NAVY,  rbg, True),
            (region,                         GRAY,  rbg, False),
            ((lc.get("open_date") or "")[:7], GREEN, rbg, True),
            (f"{int(sqft):,}" if sqft else "TBD", BLACK, rbg, False),
            (horizon_lbl,                    GREEN if lc["_days_out"] <= 30 else AMBER, rbg, True),
            (relieves,                       RED if hot else GRAY, rbg, False),
        ]):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i]); set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE); set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)

    imminent = buckets[30]
    if imminent:
        add_callout(
            doc,
            f"{len(imminent)} site{'s' if len(imminent)>1 else ''} opening within 30 days — confirm readiness now",
            "  ·  ".join(
                f"{lc.get('name','?')} ({lc.get('region','')}, opens {(lc.get('open_date') or '')[:7]})"
                for lc in imminent
            ) + ".  Verify WMS config, first WRO routing, and merchant onboarding assignments.",
            LGREEN, "173404", GREEN,
        )


def add_escalation_summary_section(doc, planning: dict, region_data: dict,
                                    selected_regions: list):
    """
    Pre-actions section: Regional Escalation Summary
    - Any region projected ≥85% by W13 gets an automatic risk callout
    - Specific site drivers listed
    """
    if not planning:
        return

    plan_regions = planning.get("regions", {})
    escalations  = []
    for rname in selected_regions:
        rv = plan_regions.get(rname, {})
        w13 = rv.get("w13_pct")
        if w13 is not None and float(w13) >= 85:
            escalations.append((rname, float(w13), rv.get("st_status", "At Risk")))

    if not escalations:
        return

    add_section_label(doc, "regional escalation summary")
    add_h2(doc, f"{len(escalations)} region{'s' if len(escalations)>1 else ''} projected to exceed 85% by week 13")

    for rname, w13_pct, status in sorted(escalations, key=lambda x: -x[1]):
        rd    = region_data.get(rname, {})
        sites = rd.get("sites", [])

        # Sites already at/near threshold in this region
        drivers = sorted([s for s in sites if s.get("util", 0) >= 75],
                         key=lambda s: -s.get("util", 0))[:5]
        driver_txt = "  ·  ".join(
            f"{s['SiteName']} ({fmt_pct(s.get('util',0))} now)"
            for s in drivers
        ) if drivers else "No single-site driver identified"

        add_callout(
            doc,
            f"{rname} — projected {fmt_pct(w13_pct)} by W13  [{status}]",
            f"Current drivers: {driver_txt}. "
            f"Immediate review of inbound routing and pipeline intake required. "
            f"Consider slotting moratorium for this region until trajectory reverses.",
            LRED, "501313", RED,
        )


# ── Region summary table (used in network brief) ──────────────────────────────

def add_region_summary_table(doc, region_data: dict):
    """One row per region: Region | Sites | Util % | ≥85% | 80-85% | Velocity | Status"""
    col_w   = [1.6, 0.55, 0.75, 0.65, 0.65, 0.85, 1.4]
    headers = ["Region", "Sites", "Util %", "≥85%", "80–85%", "Velocity", "Status"]

    rows = sorted(region_data.items(), key=lambda kv: -kv[1]["util"])
    tbl = doc.add_table(rows=1 + len(rows), cols=7)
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

    for r_idx, (rname, rd) in enumerate(rows):
        drow = tbl.rows[r_idx + 1]
        rbg  = WHITE if r_idx % 2 == 0 else "F8F8F6"
        u    = rd["util"]
        v    = rd["velocity"]
        st_text, st_fg, st_bg = status_of(u)

        vals = [
            (rname,                          NAVY,             rbg,   True),
            (str(len(rd["sites"])),          GRAY,             rbg,   False),
            (fmt_pct(u),                     util_color(u),    rbg,   True),
            (str(rd["at_thresh"]),           RED  if rd["at_thresh"]  > 0 else GREEN, rbg, True),
            (str(rd["approaching"]),         AMBER if rd["approaching"] > 0 else GREEN, rbg, False),
            (fmt_sign(v) if v is not None else "—", AMBER if v and v > 0.5 else BLACK, rbg, False),
            (st_text,                        st_fg,            st_bg, True),
        ]
        for i, (txt, col, bg, bold) in enumerate(vals):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i])
            set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE)
            set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, txt, bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)


def add_launches_table(doc, launches: list[dict]):
    """Site | Region | Open Date | Sq Ft | Notes"""
    col_w   = [2.0, 1.1, 0.9, 0.9, 1.6]
    headers = ["Site", "Region", "Open Date", "Sq Ft", "Notes"]

    tbl = doc.add_table(rows=1 + len(launches), cols=5)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"

    hrow = tbl.rows[0]
    for i, (h, w) in enumerate(zip(headers, col_w)):
        cell = hrow.cells[i]
        set_col_width(cell, w)
        set_cell_bg(cell, "173404")
        set_cell_borders(cell, "173404")
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    for r_idx, s in enumerate(launches):
        drow = tbl.rows[r_idx + 1]
        rbg  = WHITE if r_idx % 2 == 0 else "F8F8F6"
        od   = (s.get("open_date") or "")[:7] or "TBD"
        sqft = s.get("sqft") or s.get("Total_Sq_ft") or "—"
        sqft_str = f"{int(sqft):,}" if sqft and sqft != "—" else "—"
        notes = (s.get("dir_notes") or s.get("notes") or "")[:60]

        vals = [
            (s.get("site_name") or s.get("SiteName", ""), NAVY, rbg, True),
            (s.get("region") or s.get("regionname", ""),  GRAY, rbg, False),
            (od,                                           GREEN, rbg, True),
            (sqft_str,                                     BLACK, rbg, False),
            (notes,                                        GRAY,  rbg, False),
        ]
        for i, (txt, col, bg, bold) in enumerate(vals):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i])
            set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE)
            set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)


def add_exits_table(doc, exits: list[dict]):
    """Site | Region | Util % | Close Date | Capacity Retiring | Displacement"""
    col_w   = [1.8, 1.0, 0.65, 0.85, 1.1, 1.1]
    headers = ["Site", "Region", "Util %", "Close Date", "Cap Retiring", "Displacement"]

    tbl = doc.add_table(rows=1 + len(exits), cols=6)
    set_table_width(tbl, 6.5)
    tbl.style = "Table Grid"

    hrow = tbl.rows[0]
    for i, (h, w) in enumerate(zip(headers, col_w)):
        cell = hrow.cells[i]
        set_col_width(cell, w)
        set_cell_bg(cell, RED)
        set_cell_borders(cell, RED)
        set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
        cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

    for r_idx, s in enumerate(exits):
        drow = tbl.rows[r_idx + 1]
        rbg  = "FFF5F5" if r_idx % 2 == 0 else WHITE
        u    = s.get("util", 0)
        cd   = (s.get("dir_close_date") or "")[:7] or "TBD"
        cap  = s.get("cap", 0)
        disp = s.get("_displacement", "")

        vals = [
            (s.get("SiteName", ""),   RED,          rbg,  True),
            (s.get("regionname", ""), GRAY,          rbg,  False),
            (fmt_pct(u),              util_color(u), rbg,  True),
            (cd,                      RED,           rbg,  True),
            (fmt_cube(cap),           BLACK,         rbg,  False),
            (disp,                    RED if "shortfall" in disp.lower() else GREEN, rbg, False),
        ]
        for i, (txt, col, bg, bold) in enumerate(vals):
            cell = drow.cells[i]
            set_col_width(cell, col_w[i])
            set_cell_bg(cell, bg)
            set_cell_borders(cell, RULE)
            set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
            cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)

    doc.add_paragraph().paragraph_format.space_after = Pt(4)


def _build_network_brief(doc, payload: dict, selected_regions: list[str],
                         site_metrics: list[dict], region_data: dict,
                         wro_by_site: dict, latest_date: str,
                         raw_dir: list[dict], planning: dict = None) -> None:
    """
    Populate doc with a network-level S-team brief:
      1. Network KPI tiles
      2. Region summary table
      3. Launches
      4. Exits
      5. Watch list (≥85%)
      6. Actions
    """
    import re
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # ── Compute network totals ────────────────────────────────────────────────
    total_sites   = len(site_metrics)
    total_cap     = sum(s["cap"] for s in site_metrics)
    total_occ     = sum(s["occ"] for s in site_metrics)
    network_util  = (total_occ / total_cap * 100) if total_cap > 0 else 0.0
    at_thresh     = sum(1 for s in site_metrics if s["util"] >= 85)
    approaching   = sum(1 for s in site_metrics if 80 <= s["util"] < 85)

    # Network velocity — capacity-weighted average
    from collections import defaultdict
    site_history_all = payload.get("site_history") or []
    week_agg: dict[str, dict] = defaultdict(lambda: {"occ": 0.0, "cap": 0.0})
    for r in site_history_all:
        if r.get("regionname") not in selected_regions:
            continue
        ws = r.get("weekstart", "")
        week_agg[ws]["occ"] += float(r.get("Occ_loc_cube") or 0)
        week_agg[ws]["cap"] += float(r.get("Total_cube_capacity") or 0)
    weeks = sorted(week_agg.keys())[-11:]
    network_velocity = None
    if len(weeks) >= 2:
        f = week_agg[weeks[0]]; l = week_agg[weeks[-1]]
        uf = (f["occ"] / f["cap"] * 100) if f["cap"] > 0 else 0
        ul = (l["occ"] / l["cap"] * 100) if l["cap"] > 0 else 0
        network_velocity = (ul - uf) / (len(weeks) - 1)

    # ── Launches and exits from site directory ────────────────────────────────
    def _extract_code(name: str) -> str:
        m = re.search(r'\b([A-Z]{2,4}-\d+[A-Z]?)\b', str(name))
        return m.group(1).upper() if m else ""

    # Map site_metrics by code for quick lookup
    metrics_by_code = {}
    for s in site_metrics:
        code = _extract_code(s.get("SiteName", ""))
        if code:
            metrics_by_code[code] = s

    upcoming_launches = []
    scheduled_exits   = []

    for entry in raw_dir:
        status  = entry.get("status", "")
        sname   = entry.get("site_name", "")
        region  = entry.get("region", "")
        if region and region not in selected_regions:
            continue

        if status == "New Launch":
            upcoming_launches.append({
                "site_name":  sname,
                "region":     region,
                "open_date":  entry.get("open_date", ""),
                "sqft":       entry.get("sqft", ""),
                "dir_notes":  entry.get("notes", ""),
            })

        elif status == "To be Closed":
            code   = _extract_code(sname)
            sm     = metrics_by_code.get(code, {})
            cap    = sm.get("cap", 0)
            util   = sm.get("util", 0)

            # Find relief headroom in same region
            region_sites = region_data.get(region, {}).get("sites", [])
            relief_cube  = sum(
                s["cap"] * (0.85 - s["util"] / 100)
                for s in region_sites
                if s.get("dir_status") != "To be Closed" and s.get("util", 0) < 85
            )
            if cap > 0:
                disp = "Covered" if relief_cube >= cap else f"Shortfall ~{fmt_cube(cap - relief_cube)}"
            else:
                disp = "No data"

            scheduled_exits.append({
                "SiteName":      sname,
                "regionname":    region,
                "util":          util,
                "cap":           cap,
                "dir_close_date": entry.get("close_date", ""),
                "dir_notes":     entry.get("notes", ""),
                "_displacement": disp,
            })

    # Sort launches by open date, exits by close date
    upcoming_launches.sort(key=lambda x: x.get("open_date") or "9999")
    scheduled_exits.sort(key=lambda x: x.get("dir_close_date") or "9999")

    # Also pull exits from site_metrics (dir_status == "To be Closed") for sites in selected regions
    # in case site directory didn't return them (e.g. status derived from scorecard)
    existing_exit_names = {e["SiteName"] for e in scheduled_exits}
    for s in site_metrics:
        if s.get("dir_status") == "To be Closed" and s["SiteName"] not in existing_exit_names:
            region      = s.get("regionname", "")
            region_sites = region_data.get(region, {}).get("sites", [])
            relief_cube  = sum(
                rs["cap"] * (0.85 - rs["util"] / 100)
                for rs in region_sites
                if rs.get("dir_status") != "To be Closed" and rs.get("util", 0) < 85
            )
            cap  = s.get("cap", 0)
            disp = "Covered" if relief_cube >= cap else f"Shortfall ~{fmt_cube(cap - relief_cube)}"
            scheduled_exits.append({**s, "_displacement": disp})
    scheduled_exits.sort(key=lambda x: x.get("dir_close_date") or "9999")

    # ── Cover headline ────────────────────────────────────────────────────────
    now      = datetime.now(timezone.utc)
    date_str = f"{now.strftime('%B')} {now.day}, {now.year}"

    add_header(doc, "Network Capacity Brief  —  S Team", f"{date_str}  |  Confidential")
    add_footer(doc)

    add_spacer(doc, 12)
    lbl = doc.add_paragraph()
    lbl.paragraph_format.space_before = Pt(0)
    lbl.paragraph_format.space_after  = Pt(4)
    add_run(lbl, "NETWORK  ·  " + "  ·  ".join(r.upper() for r in sorted(selected_regions)),
            bold=True, size_pt=10, color=GRAY)

    if at_thresh > 0:
        headline = (f"{at_thresh} site{'s' if at_thresh > 1 else ''} at threshold. "
                    + (f"{approaching} more approaching. " if approaching > 0 else "")
                    + "Immediate action required.")
    elif approaching > 0:
        headline = f"{approaching} site{'s' if approaching > 1 else ''} approaching 85% — monitor closely."
    elif scheduled_exits:
        headline = f"{len(scheduled_exits)} site{'s' if len(scheduled_exits) > 1 else ''} scheduled for exit. Network in healthy range."
    else:
        headline = "Network operating within comfortable range. No immediate capacity pressure."

    hl = doc.add_paragraph()
    hl.paragraph_format.space_before = Pt(0)
    hl.paragraph_format.space_after  = Pt(8)
    add_run(hl, headline, bold=True, size_pt=18, color=BLACK)

    meta = doc.add_paragraph()
    meta.paragraph_format.space_before = Pt(0)
    meta.paragraph_format.space_after  = Pt(8)
    add_run(meta,
            f"{total_sites} active sites  ·  {fmt_cube(total_cap)} total capacity  ·  "
            f"{len(upcoming_launches)} launching  ·  {len(scheduled_exits)} exiting  ·  "
            f"Data as of {latest_date}",
            size_pt=10, color=GRAY)

    add_rule(doc)

    # ── 1. Network KPIs ───────────────────────────────────────────────────────
    add_section_label(doc, "1. network snapshot")
    add_h2(doc, f"Network utilisation: {fmt_pct(network_util)}")

    weeks_to_80 = round((80 - network_util) / network_velocity) if network_velocity and network_velocity > 0 and network_util < 80 else None
    add_kpi_table(doc, [
        {"label": "Network util",  "value": fmt_pct(network_util),
         "color": RED if network_util >= 85 else AMBER if network_util >= 75 else BLACK,
         "sub":   f"+{round(network_util - (network_util - (network_velocity or 0)*10), 1):.1f} ppt (10 wks)" if network_velocity else ""},
        {"label": "Sites ≥ 85%",   "value": str(at_thresh),
         "color": RED if at_thresh > 0 else GREEN,
         "sub":   "at threshold" if at_thresh > 0 else "none at threshold"},
        {"label": "Sites 80–85%",  "value": str(approaching),
         "color": AMBER if approaching > 0 else GREEN,
         "sub":   "approaching" if approaching > 0 else "none approaching"},
        {"label": "Fill velocity", "value": fmt_sign(network_velocity) if network_velocity is not None else "—",
         "color": AMBER if network_velocity and network_velocity > 0.5 else BLACK,
         "sub":   f"~{weeks_to_80} wks to 80%" if weeks_to_80 else ""},
    ])
    add_kpi_table(doc, [
        {"label": "Active sites",   "value": str(total_sites),      "color": BLACK, "sub": f"{len(selected_regions)} regions"},
        {"label": "Total capacity", "value": fmt_cube(total_cap),   "color": BLACK, "sub": ""},
        {"label": "Upcoming launches", "value": str(len(upcoming_launches)), "color": GREEN if upcoming_launches else BLACK,
         "sub":   f"{sum(int(l.get('sqft') or 0) for l in upcoming_launches):,} sq ft incoming" if upcoming_launches else "none scheduled"},
        {"label": "Scheduled exits",   "value": str(len(scheduled_exits)),   "color": RED if scheduled_exits else BLACK,
         "sub":   f"{fmt_cube(sum(e.get('cap', 0) for e in scheduled_exits))} retiring" if scheduled_exits else "none scheduled"},
    ])

    # ── 1b. 26-week outlook ───────────────────────────────────────────────────
    add_capacity_outlook_section(doc, planning, selected_regions)

    # ── 2. Region summary ─────────────────────────────────────────────────────
    add_section_label(doc, "2. region snapshot (current)")
    add_h2(doc, "Utilisation by region — current state")
    add_sub(doc, f"Capacity-weighted · as of {latest_date}")
    add_region_summary_table(doc, region_data)

    # ── 3. Launches ───────────────────────────────────────────────────────────
    add_section_label(doc, "3. upcoming launches")
    if upcoming_launches:
        add_h2(doc, f"{len(upcoming_launches)} site{'s' if len(upcoming_launches) > 1 else ''} coming online")
        total_launch_sqft = sum(int(l.get("sqft") or 0) for l in upcoming_launches)
        add_sub(doc, f"{total_launch_sqft:,} sq ft of new capacity entering the network" if total_launch_sqft else "")
        add_launches_table(doc, upcoming_launches)
    else:
        add_h2(doc, "No new launches scheduled")
        add_sub(doc, "No sites with 'New Launch' status in the selected regions.")

    # ── 4. Exits ──────────────────────────────────────────────────────────────
    add_section_label(doc, "4. scheduled exits")
    if scheduled_exits:
        add_h2(doc, f"{len(scheduled_exits)} site{'s' if len(scheduled_exits) > 1 else ''} scheduled to exit")
        retiring_cube = sum(e.get("cap", 0) for e in scheduled_exits)
        shortfall_sites = [e for e in scheduled_exits if "shortfall" in (e.get("_displacement") or "").lower()]
        add_sub(doc, f"{fmt_cube(retiring_cube)} of capacity retiring"
                     + (f"  ·  {len(shortfall_sites)} region{'s' if len(shortfall_sites)!=1 else ''} with displacement shortfall" if shortfall_sites else ""))
        add_exits_table(doc, scheduled_exits)
        if shortfall_sites:
            add_callout(
                doc,
                f"{len(shortfall_sites)} exit{'s' if len(shortfall_sites)!=1 else ''} with insufficient regional relief",
                "  ·  ".join(
                    f"{e['SiteName']} ({e['_displacement']})"
                    for e in shortfall_sites
                ) + ".  Cross-region rebalancing or new launch acceleration required.",
                LRED, "501313", RED,
            )
    else:
        add_h2(doc, "No exits scheduled")
        add_sub(doc, "No sites with 'To be Closed' status in the selected regions.")

    # ── 5. Watch list ─────────────────────────────────────────────────────────
    hot_sites = [s for s in site_metrics if s["util"] >= 80 and s.get("dir_status") != "To be Closed"]
    hot_sites.sort(key=lambda s: -s["util"])

    add_section_label(doc, "5. capacity watch list (≥ 80%)")
    if hot_sites:
        add_h2(doc, f"{len(hot_sites)} site{'s' if len(hot_sites) > 1 else ''} at or approaching threshold")

        col_w_h   = [1.9, 1.0, 0.65, 0.75, 1.1, 1.1]
        headers_h = ["Site", "Region", "Util %", "Fill %", "Headroom to 85%", "WRO Inbound"]
        tbl_h = doc.add_table(rows=1 + len(hot_sites), cols=6)
        set_table_width(tbl_h, 6.5)
        tbl_h.style = "Table Grid"

        hrow_h = tbl_h.rows[0]
        for i, (h, w) in enumerate(zip(headers_h, col_w_h)):
            cell = hrow_h.cells[i]
            set_col_width(cell, w)
            set_cell_bg(cell, NAVY)
            set_cell_borders(cell, NAVY)
            set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
            cell_para(cell, h, bold=True, size_pt=9, color=WHITE)

        for r_idx, s in enumerate(hot_sites):
            drow_h = tbl_h.rows[r_idx + 1]
            rbg_h  = "FFF5F5" if s["util"] >= 85 else (WHITE if r_idx % 2 == 0 else "F8F8F6")
            wro    = wro_by_site.get(s["SiteName"], {})
            wro_total = wro.get("future", 0) + wro.get("back", 0)
            wro_str   = fmt_cube(wro_total) if wro_total > 0 else "—"

            vals_h = [
                (s.get("SiteName", ""),      BLACK,          rbg_h, True),
                (s.get("regionname", ""),    GRAY,           rbg_h, False),
                (fmt_pct(s["util"]),         util_color(s["util"]), rbg_h, True),
                (fmt_pct(s.get("fill", 0)), BLACK,          rbg_h, False),
                ("FULL" if s["util"] >= 85 else f"+{fmt_cube(s['headroomCuft'])}",
                 RED if s["util"] >= 85 else GRAY,           rbg_h, False),
                (wro_str,                    AMBER if wro_total > 0 else GRAY, rbg_h, False),
            ]
            for i, (txt, col, bg, bold) in enumerate(vals_h):
                cell = drow_h.cells[i]
                set_col_width(cell, col_w_h[i])
                set_cell_bg(cell, bg)
                set_cell_borders(cell, RULE)
                set_cell_margins(cell, top=60, bottom=60, left=100, right=100)
                cell_para(cell, str(txt), bold=bold, size_pt=9, color=col)

        doc.add_paragraph().paragraph_format.space_after = Pt(4)
    else:
        add_h2(doc, "No sites at or approaching threshold")
        add_sub(doc, "All active sites below 80% utilisation.")

    # ── 6. Actions ────────────────────────────────────────────────────────────
    action_items = []

    for e in scheduled_exits:
        cd = e.get("dir_close_date", "") or "TBD"
        disp = e.get("_displacement", "")
        action_items.append({
            "title": f"{e['SiteName']} — exit by {cd[:7] if cd != 'TBD' else 'TBD'}",
            "body":  (f"Capacity retiring: {fmt_cube(e.get('cap', 0))}. "
                      f"Displacement: {disp}. "
                      + (e.get("dir_notes") or "Confirm merchant migration plan and exit timeline.")),
            "owner": "Network Planning",
            "due":   cd[:7] if cd and cd != "TBD" else "See plan",
        })

    for s in hot_sites:
        if s["util"] >= 85:
            wro = wro_by_site.get(s["SiteName"], {})
            total_wro = wro.get("future", 0) + wro.get("back", 0)
            action_items.append({
                "title": f"{s['SiteName']} ({s.get('regionname','')}) — at {fmt_pct(s['util'])}, action required",
                "body":  (f"{fmt_cube(s['headroomCuft'])} remaining to 85%."
                          + (f" {fmt_cube(total_wro)} inbound WRO." if total_wro else "")
                          + " Halt new merchant intake. Review inbound routing."),
                "owner": "Regional Ops",
                "due":   "This week",
            })

    for l in upcoming_launches[:3]:  # Top 3 imminent launches
        od = (l.get("open_date") or "")[:7]
        if od and od <= (datetime.now(timezone.utc).strftime("%Y-%m")[:7]):
            action_items.append({
                "title": f"{l['site_name']} ({l.get('region','')}) — launch imminent",
                "body":  f"Scheduled open {od}. Confirm ramp plan, WMS config, and first WRO routing.",
                "owner": "Launch Team",
                "due":   od or "See plan",
            })

    if not action_items:
        action_items.append({
            "title": "No immediate actions required",
            "body":  "Network is within comfortable operating range. Continue monitoring fill velocity.",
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


# ── Main entry point ──────────────────────────────────────────────────────────

def build_brief(payload: dict, selected_regions: list[str], mode: str = "regional",
                planning: dict = None, pipeline_rows: list = None) -> bytes:
    """
    Build a capacity brief .docx and return it as bytes.
    payload:       the dashboard payload dict (sites, site_history, inbound_wro data etc.)
    selected_regions: list of region names to include
    planning:      from build_planning_data() — W13/W26 projections per region/site
    pipeline_rows: deduplicated merchant pipeline rows (for arrival callouts)
    """
    all_sites    = [s for s in (payload.get("sites") or [])
                    if s.get("regionname") in selected_regions]
    site_history = [r for r in (payload.get("site_history") or [])
                    if r.get("regionname") in selected_regions]
    wro_data     = payload.get("inbound_wro") or []
    uf_data      = payload.get("unit_forecast") or []

    # Load site directory (closures, launches, status flags)
    import re, json as _json
    try:
        from backend.db import load_site_directory
        raw_dir = load_site_directory()
    except Exception:
        raw_dir = []

    # Load site forecast JSON (launches + closures built from Site Plan.xlsx)
    try:
        _sf_path = Path(__file__).resolve().parent.parent / "data" / "site_forecast.json"
        site_forecast = _json.loads(_sf_path.read_text(encoding="utf-8")) if _sf_path.exists() else {}
    except Exception:
        site_forecast = {}
    launches_all = site_forecast.get("launches", [])
    closing_all  = site_forecast.get("closing_2026", []) + site_forecast.get("closing_2027", [])

    # If planning was not provided or was built without launches (opening_count_mt=0
    # but we have launches), rebuild it using forecast_ts injected into the payload.
    # payload["forecast_ts"] is set by the generate-brief endpoint to avoid circular imports.
    _fts = payload.get("forecast_ts")
    if _fts and launches_all and (not planning or
            planning.get("network", {}).get("capacity_changes", {}).get("opening_count_mt", 0) == 0):
        try:
            from backend.planning import build_planning_data
            from datetime import date as _date
            _today = _date.today()
            _show_2027 = (_date(2027, 1, 1) - _today).days <= 120
            _brief_launches = [
                lc for lc in launches_all
                if not (str(lc.get("open_date") or "")[:10] >= "2027-01-01" and not _show_2027)
            ]
            planning = build_planning_data(_fts, launches=_brief_launches)
            logger.info("build_brief: rebuilt planning with %d launches → opening_count_mt=%d",
                        len(_brief_launches),
                        planning.get("network", {}).get("capacity_changes", {}).get("opening_count_mt", 0))
        except Exception as _pe:
            logger.warning("build_brief: could not rebuild planning with launches: %s", _pe)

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

    # ── Network (S-team) mode — delegate to dedicated builder ─────────────────
    if mode == "network":
        _build_network_brief(doc, payload, selected_regions,
                             site_metrics, region_data, wro_by_site,
                             latest_date, raw_dir, planning=planning)
        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)
        return buf.read()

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

        # ── Compact regional snapshot ─────────────────────────────────────────────
        add_section_label(doc, rname)
        add_h2(doc, f"{rname}: {fmt_pct(util)} weighted utilisation")
        add_sub(doc, f"{len(sites)} sites  ·  {fmt_cube(rd['tot_cap'])} total capacity  ·  Data as of {latest_date}")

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

        # -- Combined pressure callout --
        user_hist_all = payload.get("user_site_history") or []
        merch_dim_map = {str(m.get("UserId", "")): m for m in (payload.get("merchant_dim") or [])}
        hot_sites     = [s for s in sites if s.get("util", 0) >= 80 and s.get("dir_status") != "To be Closed"]
        exiting_now   = sorted(
            [s for s in sites if s.get("dir_status") == "To be Closed" and s.get("dir_close_date")],
            key=lambda s: s["dir_close_date"]
        )
        relief_sites  = [s for s in sites if s.get("util", 0) < 60 and s.get("dir_status") != "To be Closed"]

        pressure_lines: list[str] = []

        # Hot sites with WRO note
        for hs in hot_sites:
            wro = wro_by_site.get(hs["SiteName"], {})
            total_wro = wro.get("future", 0) + wro.get("back", 0)
            pct_back  = round(wro["back"] / total_wro * 100) if total_wro > 0 else 0
            wro_str   = (f" + {fmt_cube(total_wro)} WRO inbound"
                         + (f" ({pct_back}% backdated ⚠)" if pct_back > 40 else "")
                         ) if total_wro > 0 else ""
            pressure_lines.append(f"  • {hs['SiteName']}: {fmt_pct(hs['util'])} util{wro_str}")

        # Top WoW cube gainer across region hot sites
        site_name_set = {s["SiteName"] for s in sites}
        reg_hist = [r for r in user_hist_all if r.get("SiteName") in {s["SiteName"] for s in hot_sites}]
        if reg_hist:
            uid_by_day: dict = defaultdict(lambda: defaultdict(float))
            for r in reg_hist:
                day = str(r.get("weekstart", ""))[:10]
                uid_by_day[str(r.get("UserId", ""))][day] += float(r.get("Product_cube_stored") or 0)
            top_gainer = None
            top_delta  = 0.0
            for uid, day_map in uid_by_day.items():
                days = sorted(day_map.keys())
                if len(days) >= 2:
                    delta = day_map[days[-1]] - day_map[days[-2]]
                    if delta > top_delta:
                        top_delta  = delta
                        top_gainer = uid
            if top_gainer and top_delta > 0:
                m    = merch_dim_map.get(top_gainer, {})
                name = (m.get("CompanyName") or f"User {top_gainer}")[:30]
                pressure_lines.append(f"  • Top WoW gainer: {name} +{fmt_cube(top_delta)} last week")

        # Exits + relief balance
        if exiting_now:
            retired_cube = sum(s.get("cap", 0) for s in exiting_now)
            relief_cube  = sum(s.get("cap", 0) * (0.85 - s.get("util", 0) / 100) for s in relief_sites)
            for s in exiting_now:
                pressure_lines.append(f"  • EXIT {s['SiteName']}: closes {s['dir_close_date'][:7]}  ·  {fmt_cube(s.get('cap',0))} retiring")
            net_str = (f"Relief covers ({fmt_cube(relief_cube)} available)"
                       if relief_cube >= retired_cube
                       else f"Shortfall {fmt_cube(retired_cube - relief_cube)} — relief does NOT cover retirement")
            pressure_lines.append(f"    {net_str}")
        elif relief_sites and at_thresh > 0:
            total_relief = sum(s.get("headroomCuft", 0) for s in relief_sites)
            relief_names = ", ".join(s["SiteName"] + f" ({fmt_pct(s['util'])})" for s in relief_sites[:4])
            pressure_lines.append(f"  • Relief available: {relief_names}  ·  {fmt_cube(total_relief)} combined headroom to 85%")

        if pressure_lines:
            p_title = (f"{len(hot_sites)} site{'s' if len(hot_sites) != 1 else ''} ≥80%"
                       + (f"  ·  {len(exiting_now)} exiting" if exiting_now else "")
                       + ("  ·  WRO pressure on hot sites" if any("WRO" in l for l in pressure_lines) else ""))
            p_bg, p_bc, p_fc = (LRED, "501313", RED) if at_thresh > 0 else (LAMBER, "412402", AMBER)
            add_callout(doc, p_title, "\n".join(pressure_lines), p_bg, p_bc, p_fc)

        # -- Site table: only ≥75% util + exiting sites --
        problem_sites = [s for s in sites if s.get("util", 0) >= 75 or s.get("dir_status") == "To be Closed"]
        if problem_sites:
            add_sub(doc, f"Sites at or approaching threshold  ·  as of {latest_date}")
            add_site_table(doc, problem_sites)
        else:
            add_sub(doc, f"No sites above 75% utilisation  ·  as of {latest_date}")

        # ── Merchant risk: WoW cube gainers + relocation needs + pipeline arrivals ──
        add_merchant_risk_section(doc, rname, sites, user_hist_all, merch_dim_map, pipeline_rows or [])

        # ── Inbound WRO pressure: sites where future WRO exceeds headroom to 85% ──
        add_inbound_pressure_section(doc, rname, sites, wro_by_site)

    # ── Exit dependency + launch critical path (network, after all regions) ───
    exiting_all = [s for s in site_metrics if s.get("dir_status") == "To be Closed"]
    _uh_all     = payload.get("user_site_history") or []
    _md_map     = {str(m.get("UserId", "")): m for m in (payload.get("merchant_dim") or [])}
    add_exit_dependency_section(doc, exiting_all, launches_all, _uh_all, _md_map)
    add_launch_critical_path_section(doc, launches_all, site_metrics, region_data)

    # ── Regional escalation summary ───────────────────────────────────────────
    add_escalation_summary_section(doc, planning, region_data, selected_regions)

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