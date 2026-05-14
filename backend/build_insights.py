"""
backend/build_insights.py

Builds data/network_insights.xlsx — an executive-curated workbook on top of
the same joined dataset that build_full_view.py produces. Where full_view is
the raw 79-column dump, this file is the narrative: headline, at-risk callouts,
clean region tables, FC capability matrix, and a focused per-site drill-down.

Sheets:
  • 01_headline           — top-line counts + at-risk callouts
  • 02_region_summary     — region rollup (current state, status mix, plan vs DB)
  • 03_util_trajectory    — region × month util% (heat-band styled)
  • 04_site_drilldown     — every site, executive columns, sorted by region & util
  • 05_sites_at_risk      — sites projected to breach 90% during the horizon
  • 06_fc_capabilities    — region-by-region capability matrix
  • 07_diagnostics        — flagged sites split by flag category
  • 08_readme             — provenance, methodology, column glossary

Run from project root:  python -m backend.build_insights
"""
from __future__ import annotations
import datetime as _dt
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter

from backend.build_full_view import main as build_full_main, MONTHS, DEFAULT_DATA

# At-risk thresholds
WATCH_PCT    = 75.0
AT_RISK_PCT  = 90.0
CRITICAL_PCT = 100.0


# ────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────

def _safe_pct(num, denom) -> float | None:
    try:
        n, d = float(num), float(denom)
        if d == 0 or pd.isna(n) or pd.isna(d):
            return None
        return round(n / d * 100, 1)
    except (TypeError, ValueError):
        return None


def _heat_color(v: float | None) -> str | None:
    """Return a hex fill color for a util percentage (None → no color)."""
    if v is None or pd.isna(v):
        return None
    if v >= 110: return "C0392B"   # deep red
    if v >= 100: return "E74C3C"   # red
    if v >=  90: return "E67E22"   # orange
    if v >=  75: return "F1C40F"   # yellow
    if v >=  60: return "27AE60"   # green
    return "3498DB"                # blue (lots of headroom)


def _format_pct(v: float | None) -> str:
    return "" if v is None or pd.isna(v) else f"{v:.1f}%"


# ────────────────────────────────────────────────────────────────────────
# Build curated frames from the full_view source data
# ────────────────────────────────────────────────────────────────────────

def _build_frames(data_dir: Path, site_plan_xlsx: Path | None):
    """Re-run the same join logic but keep the in-memory frames so we can
    re-shape them without re-reading from disk twice."""
    # The cleanest way to reuse build_full_main's data: have it write the
    # workbook, then read its sheets back. The workbook already does the
    # heavy lifting (joins + dedup + flag computation).
    full_path = build_full_main(site_plan_xlsx=site_plan_xlsx, data_dir=data_dir,
                                out_path=data_dir / "network_full_view.xlsx")
    sf  = pd.read_excel(full_path, sheet_name="site_full")
    rs  = pd.read_excel(full_path, sheet_name="region_summary")
    tj  = pd.read_excel(full_path, sheet_name="trajectory")
    dg  = pd.read_excel(full_path, sheet_name="diagnostics")
    return sf, rs, tj, dg, full_path


# ────────────────────────────────────────────────────────────────────────
# Sheet 01 — headline
# ────────────────────────────────────────────────────────────────────────

def _sheet_headline(rs: pd.DataFrame, sf: pd.DataFrame) -> pd.DataFrame:
    rows = []
    rows.append(("Generated",         _dt.datetime.now().isoformat(timespec="seconds")))
    rows.append(("As of",             str(_dt.date.today())))
    rows.append(("Gastank snapshot",  "2026-05-07"))
    rows.append(("Horizon",           f"{MONTHS[0]} → {MONTHS[-1]}"))
    rows.append(("", ""))
    rows.append(("─── NETWORK ───", ""))
    rows.append(("Active sites (Existing + To‑Close)",
                 int((sf["status"].isin(["Existing","To be Closed"])).sum())))
    rows.append(("New Launches (open > today)",  int((sf["status"]=="New Launch").sum())))
    rows.append(("Closed",  int((sf["status"]=="Closed").sum())))
    rows.append(("Total merchants in network",   int(rs["merchants"].sum())))
    rows.append(("Total stored cuft",            int(rs["stored_cuft"].sum())))
    rows.append(("Total active cuft (Site Plan)",int(rs["active_cuft"].sum())))
    net_util = _safe_pct(rs["stored_cuft"].sum(), rs["active_cuft"].sum())
    rows.append(("Network utilization today",    _format_pct(net_util)))

    # Peak util per region across horizon
    rows.append(("", ""))
    rows.append(("─── AT-RISK REGIONS (peak util Jun 2026 → Jan 2027) ───", ""))
    util_cols = [f"util_{m}" for m in MONTHS]
    rs2 = rs.copy()
    rs2["peak_util"]  = rs2[util_cols].max(axis=1)
    rs2["peak_month"] = rs2[util_cols].idxmax(axis=1).str.replace("util_", "", regex=False)
    rs2["jan27_util"] = rs2["util_Jan 2027"]
    for _, r in rs2.sort_values("peak_util", ascending=False).iterrows():
        flag = "🚨" if r["peak_util"] >= CRITICAL_PCT else ("⚠️" if r["peak_util"] >= AT_RISK_PCT else "✓")
        rows.append((f"  {flag} {r['Region']}",
                     f"peak {_format_pct(r['peak_util'])} ({r['peak_month']}); Jan 2027 {_format_pct(r['jan27_util'])}"))

    rows.append(("", ""))
    rows.append(("─── HEADROOM REGIONS (lowest Jan 2027 util) ───", ""))
    for _, r in rs2.sort_values("jan27_util").head(3).iterrows():
        rows.append((f"  {r['Region']}", f"Jan 2027 {_format_pct(r['jan27_util'])}"))

    return pd.DataFrame(rows, columns=["metric", "value"])


# ────────────────────────────────────────────────────────────────────────
# Sheet 02 — region summary (curated columns)
# ────────────────────────────────────────────────────────────────────────

def _sheet_region_summary(rs: pd.DataFrame) -> pd.DataFrame:
    cols = ["Region", "sites_in_db", "sites_in_plan", "sites_in_gt",
            "sites_existing", "sites_new_launch", "sites_to_close", "sites_closed",
            "merchants", "stored_cuft", "active_cuft", "util_now_%",
            "total_locs", "reach_locs"]
    out = rs[cols].copy()
    out.columns = ["Region", "Sites_DB", "Sites_Plan", "Sites_Gastank",
                   "Status_Existing", "Status_NewLaunch", "Status_ToClose", "Status_Closed",
                   "Merchants", "Stored_cuft", "Active_cuft_Plan", "Util_Today_%",
                   "Total_Locs", "Reach_Locs"]
    return out.sort_values("Stored_cuft", ascending=False)


# ────────────────────────────────────────────────────────────────────────
# Sheet 03 — util trajectory (region × month)
# ────────────────────────────────────────────────────────────────────────

def _sheet_util_trajectory(rs: pd.DataFrame) -> pd.DataFrame:
    df = pd.DataFrame({"Region": rs["Region"], "Today_%": rs["util_now_%"]})
    for m in MONTHS:
        df[m] = rs[f"util_{m}"]
    # Peak / Jan
    util_cols = MONTHS
    df["Peak_%"]     = df[util_cols].max(axis=1)
    df["Peak_Month"] = df[util_cols].idxmax(axis=1)
    return df.sort_values("Peak_%", ascending=False)


# ────────────────────────────────────────────────────────────────────────
# Sheet 04 — site drilldown
# ────────────────────────────────────────────────────────────────────────

def _sheet_site_drilldown(sf: pd.DataFrame) -> pd.DataFrame:
    util_cols  = [f"util_{m}" for m in MONTHS]
    sf2 = sf.copy()
    sf2["peak_util"] = sf2[util_cols].max(axis=1, skipna=True)
    # idxmax errors on all-NaN rows; compute row-by-row instead
    def _peak_month(row):
        vals = row[util_cols]
        if vals.isna().all():
            return None
        col = vals.idxmax()
        return col.replace("util_", "")
    sf2["peak_month"] = sf2.apply(_peak_month, axis=1)
    sf2["jan27_util"] = sf2["util_Jan 2027"]

    # Risk label
    def _risk(v):
        if pd.isna(v): return ""
        if v >= CRITICAL_PCT: return "CRITICAL"
        if v >= AT_RISK_PCT:  return "AT RISK"
        if v >= WATCH_PCT:    return "WATCH"
        return ""
    sf2["risk_label"] = sf2["peak_util"].map(_risk)

    keep = [
        "Region", "airport_norm", "Site", "site_type", "status",
        "FulfillmentCenterId", "SC_status", "BI_status",
        "open_date", "close_date", "FMS_LiveDate", "Hub",
        "sqft", "sp_cuft", "sp_pe", "SB_Sq_ft",
        "WC_DG_flag", "WC_Haz_flag", "WC_TempControl_flag",
        "WC_B2B_flag", "GMP_GFSI_flag",
        "gt_merchants", "gt_stored_units", "gt_stored_cuft", "gt_acu",
        "TotalLocations", "ReachableLocations",
        "util_now_%", *util_cols,
        "peak_util", "peak_month", "jan27_util", "risk_label",
        "notes", "flag",
    ]
    keep = [c for c in keep if c in sf2.columns]
    out = sf2[keep].copy()
    # Friendlier column names for monthly util
    rename = {f"util_{m}": f"util_{m[:3]}" for m in MONTHS}
    rename.update({
        "airport_norm":     "Airport",
        "site_type":        "SiteType",
        "FulfillmentCenterId": "FC_ID",
        "open_date":        "Open",
        "close_date":       "Close",
        "FMS_LiveDate":     "FMS_Live",
        "sqft":             "Plan_sqft",
        "sp_cuft":          "Plan_cuft",
        "sp_pe":            "Plan_PE",
        "SB_Sq_ft":         "DB_sqft",
        "WC_DG_flag":       "Cap_DG",
        "WC_Haz_flag":      "Cap_Haz",
        "WC_TempControl_flag": "Cap_TempCtrl",
        "WC_B2B_flag":      "Cap_B2B",
        "GMP_GFSI_flag":    "Cap_GFSI",
        "gt_merchants":     "Merchants",
        "gt_stored_units":  "Stored_Units",
        "gt_stored_cuft":   "Stored_cuft",
        "gt_acu":           "ACU",
        "TotalLocations":   "Total_Locs",
        "ReachableLocations":"Reach_Locs",
        "util_now_%":       "Util_Today_%",
        "peak_util":        "Peak_Util_%",
        "peak_month":       "Peak_Month",
        "jan27_util":       "Jan27_Util_%",
        "risk_label":       "Risk",
        "flag":             "Diag_Flag",
    })
    out = out.rename(columns=rename)
    return out.sort_values(["Region", "Peak_Util_%"], ascending=[True, False],
                           na_position="last")


# ────────────────────────────────────────────────────────────────────────
# Sheet 05 — at-risk sites
# ────────────────────────────────────────────────────────────────────────

def _sheet_sites_at_risk(drill: pd.DataFrame) -> pd.DataFrame:
    at_risk = drill[drill["Peak_Util_%"].fillna(0) >= AT_RISK_PCT].copy()
    cols = ["Region", "Airport", "Site", "SiteType", "status",
            "Merchants", "Stored_cuft", "Plan_cuft", "Util_Today_%",
            "Peak_Util_%", "Peak_Month", "Jan27_Util_%", "Risk", "notes"]
    cols = [c for c in cols if c in at_risk.columns]
    return at_risk[cols].sort_values("Peak_Util_%", ascending=False)


# ────────────────────────────────────────────────────────────────────────
# Sheet 06 — FC capability matrix
# ────────────────────────────────────────────────────────────────────────

def _sheet_fc_capabilities(rs: pd.DataFrame) -> pd.DataFrame:
    out = rs[["Region", "sites_in_db", "fc_DG", "fc_Haz",
              "fc_TempCtrl", "fc_GFSI", "fc_B2B"]].copy()
    out.columns = ["Region", "FCs", "DG", "Hazmat", "TempCtrl", "GMP/GFSI", "B2B"]
    return out.sort_values("FCs", ascending=False)


# ────────────────────────────────────────────────────────────────────────
# Sheet 07 — diagnostics (split + sorted)
# ────────────────────────────────────────────────────────────────────────

def _sheet_diagnostics(dg: pd.DataFrame) -> pd.DataFrame:
    out = dg.copy()
    out["_order"] = out["flag"].map({
        "GHOST(planClosed,gtLive)":   0,
        "WIND_DOWN(planExit,gtLive)": 1,
        "PHANTOM(planLive,gtEmpty)":  2,
        "MISSING_DB(planLive,noDB)":  3,
        "MISSING_PLAN(dbLive,noPlan)":4,
    }).fillna(5)
    return out.sort_values(["_order", "Region", "Site"]).drop(columns=["_order"])


# ────────────────────────────────────────────────────────────────────────
# Sheet 08 — readme
# ────────────────────────────────────────────────────────────────────────

def _sheet_readme() -> pd.DataFrame:
    rows = [
        ("Workbook",             "network_insights.xlsx"),
        ("Generated",            _dt.datetime.now().isoformat(timespec="seconds")),
        ("Companion file",       "network_full_view.xlsx — same data, every column"),
        ("Source 1",             "fallback.xlsx universe (DB: WMS + Weekly Scorecard + FC Building Info)"),
        ("Source 2",             "Site Plan.xlsx (open/close dates, capacity, capability needs)"),
        ("Source 3",             "gastank_v2.xlsx (current occupancy + 8-month MoM projection)"),
        ("Site Plan rule",       "Red font = Closed (authoritative); past close_date alone = deferred = still active"),
        ("Active capacity",      "sp_cuft summed over sites with status in {Existing, To be Closed}"),
        ("Util formula",         "stored_cuft (or vol_cuft for projection) / active sp_cuft per region"),
        ("Risk thresholds",      f"WATCH ≥{WATCH_PCT:.0f}%, AT RISK ≥{AT_RISK_PCT:.0f}%, CRITICAL ≥{CRITICAL_PCT:.0f}%"),
        ("", ""),
        ("─── Sheet 01_headline ───",     "Top-line counts + at-risk regions"),
        ("─── Sheet 02_region_summary ───","Per-region: presence across sources, status mix, current capacity"),
        ("─── Sheet 03_util_trajectory ───","Region × month util% with heat-band colouring"),
        ("─── Sheet 04_site_drilldown ───","Every site, executive columns, sorted by region & peak util"),
        ("─── Sheet 05_sites_at_risk ───", f"Sites with peak util ≥{AT_RISK_PCT:.0f}% in the horizon"),
        ("─── Sheet 06_fc_capabilities ───","Per-region FC capability counts (DG / Haz / TempCtrl / GFSI / B2B)"),
        ("─── Sheet 07_diagnostics ───",  "Flagged sites by category (GHOST / WIND_DOWN / PHANTOM / MISSING_*)"),
        ("", ""),
        ("Flag meanings", ""),
        ("  GHOST(planClosed,gtLive)",    "Site Plan marks as Closed but gastank shows live inventory — fix Site Plan font or close the loop"),
        ("  WIND_DOWN(planExit,gtLive)",  "Site is To-Close in Site Plan and still holds inventory — normal migration backlog"),
        ("  PHANTOM(planLive,gtEmpty)",   "Site is open per Site Plan but holds no inventory — typically a brand-new launch in ramp"),
        ("  MISSING_DB(planLive,noDB)",   "Site Plan lists as live but DB doesn't know it — future-dated launch not seeded yet"),
        ("  MISSING_PLAN(dbLive,noPlan)", "DB has the site but Site Plan doesn't — Site Plan needs to add the row"),
    ]
    return pd.DataFrame(rows, columns=["item", "detail"])


# ────────────────────────────────────────────────────────────────────────
# Style helpers
# ────────────────────────────────────────────────────────────────────────

THIN_GREY = Side(style="thin", color="D5D8DC")
HEADER_FILL = PatternFill("solid", fgColor="2C3E50")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
CRITICAL_FONT_WHITE = Font(name="Calibri", size=10, bold=True, color="FFFFFF")


def _style_header(ws, row: int = 1):
    for cell in ws[row]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _autosize(ws, min_width: int = 8, max_width: int = 35):
    for col in ws.columns:
        max_len = 0
        letter = get_column_letter(col[0].column)
        for cell in col:
            val = "" if cell.value is None else str(cell.value)
            max_len = max(max_len, len(val))
        ws.column_dimensions[letter].width = min(max(min_width, max_len + 2), max_width)


def _color_util_columns(ws, util_col_letters: list[str], data_start_row: int = 2):
    """Apply heat colors to a list of column letters."""
    for col_letter in util_col_letters:
        for cell in ws[col_letter][data_start_row - 1:]:
            v = cell.value
            color = _heat_color(v)
            if color:
                cell.fill = PatternFill("solid", fgColor=color)
                if v >= CRITICAL_PCT:
                    cell.font = CRITICAL_FONT_WHITE
                cell.number_format = "0.0\\%"


# ────────────────────────────────────────────────────────────────────────
# Main
# ────────────────────────────────────────────────────────────────────────

def main(site_plan_xlsx: Path | None = None,
         data_dir: Path | None = None,
         out_path: Path | None = None) -> Path:
    data_dir = data_dir or DEFAULT_DATA
    out_path = out_path or (data_dir / "network_insights.xlsx")

    sf, rs, tj, dg, full_path = _build_frames(data_dir, site_plan_xlsx)

    headline = _sheet_headline(rs, sf)
    region   = _sheet_region_summary(rs)
    util_tr  = _sheet_util_trajectory(rs)
    drill    = _sheet_site_drilldown(sf)
    at_risk  = _sheet_sites_at_risk(drill)
    fcs      = _sheet_fc_capabilities(rs)
    diag     = _sheet_diagnostics(dg)
    readme   = _sheet_readme()

    with pd.ExcelWriter(out_path, engine="openpyxl") as xw:
        headline.to_excel(xw, sheet_name="01_headline",         index=False)
        region  .to_excel(xw, sheet_name="02_region_summary",   index=False)
        util_tr .to_excel(xw, sheet_name="03_util_trajectory",  index=False)
        drill   .to_excel(xw, sheet_name="04_site_drilldown",   index=False)
        at_risk .to_excel(xw, sheet_name="05_sites_at_risk",    index=False)
        fcs     .to_excel(xw, sheet_name="06_fc_capabilities",  index=False)
        diag    .to_excel(xw, sheet_name="07_diagnostics",      index=False)
        readme  .to_excel(xw, sheet_name="08_readme",           index=False)

    # ── Re-open for styling ─────────────────────────────────────────────
    from openpyxl import load_workbook
    wb = load_workbook(out_path)

    for name in wb.sheetnames:
        ws = wb[name]
        _style_header(ws)
        ws.freeze_panes = "A2"
        _autosize(ws)

    # Heat-color util columns on trajectory sheet
    ws_tj = wb["03_util_trajectory"]
    # cols: A=Region, B=Today_%, C..(C+len(MONTHS)-1)=monthly, then Peak_%, Peak_Month
    util_letters = ["B"] + [get_column_letter(3 + i) for i in range(len(MONTHS))] + [get_column_letter(3 + len(MONTHS))]
    _color_util_columns(ws_tj, util_letters)
    ws_tj.column_dimensions["A"].width = 16

    # Heat-color util_* and Peak/Jan columns on site_drilldown
    ws_d = wb["04_site_drilldown"]
    # Find util_* columns by header
    util_headers = ["Util_Today_%"] + [f"util_{m[:3]}" for m in MONTHS] + ["Peak_Util_%", "Jan27_Util_%"]
    util_letters = []
    for idx, cell in enumerate(ws_d[1], start=1):
        if cell.value in util_headers:
            util_letters.append(get_column_letter(idx))
    _color_util_columns(ws_d, util_letters)

    # Color the Risk column too
    risk_col = None
    for idx, cell in enumerate(ws_d[1], start=1):
        if cell.value == "Risk":
            risk_col = get_column_letter(idx); break
    if risk_col:
        risk_palette = {"WATCH": "F1C40F", "AT RISK": "E67E22", "CRITICAL": "C0392B"}
        for cell in ws_d[risk_col][1:]:
            if cell.value in risk_palette:
                cell.fill = PatternFill("solid", fgColor=risk_palette[cell.value])
                if cell.value == "CRITICAL":
                    cell.font = CRITICAL_FONT_WHITE
                cell.alignment = Alignment(horizontal="center")

    # At-risk sheet: same heat colors
    ws_r = wb["05_sites_at_risk"]
    risk_util_headers = ["Util_Today_%", "Peak_Util_%", "Jan27_Util_%"]
    util_letters = []
    for idx, cell in enumerate(ws_r[1], start=1):
        if cell.value in risk_util_headers:
            util_letters.append(get_column_letter(idx))
    _color_util_columns(ws_r, util_letters)

    # Format Util_Today_% on region_summary
    ws_rs = wb["02_region_summary"]
    util_letters = []
    for idx, cell in enumerate(ws_rs[1], start=1):
        if cell.value == "Util_Today_%":
            util_letters.append(get_column_letter(idx))
    _color_util_columns(ws_rs, util_letters)

    # Wider columns on headline sheet
    ws_h = wb["01_headline"]
    ws_h.column_dimensions["A"].width = 55
    ws_h.column_dimensions["B"].width = 45

    # Readme columns wider
    ws_rm = wb["08_readme"]
    ws_rm.column_dimensions["A"].width = 42
    ws_rm.column_dimensions["B"].width = 80

    wb.save(out_path)
    return out_path


if __name__ == "__main__":
    p = main()
    print(f"Wrote {p}")
