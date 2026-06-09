"""Six PE-storage drill-down views, one Excel file.

Tabs:
  1_Bucket            — bucket × Month PE  (established, new_lite, pipeline_only, deadwood)
  2_NE_Sites          — Northeast sites × Month PE
  3_Pipeline_Network  — pipeline_only bucket, network total × Month PE
  4_Pipeline_BySite   — pipeline_only × site × Month PE
  5_Top_Merchants     — top-30 merchants by Feb '27 PE × Month
  6_Site_x_Merchant   — top-30 (site, merchant) pairs by Feb '27 PE × Month

Each tab: wide pivot (rows = drill dimension, cols = Now/Jul..Feb), plus a
"Δ Now→Feb" column, plus a LineChart (PE trajectory) and BarChart (MoM delta).
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import LineChart, BarChart, Reference
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils.dataframe import dataframe_to_rows

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
SRC  = DATA / "gastank_v2_2026-06-08_v3_pe_fixed.xlsx"
DST  = DATA / f"pe_drilldowns_{pd.Timestamp.today().date()}.xlsx"

MONTHS = ["Now","Jul 2026","Aug 2026","Sep 2026","Oct 2026","Nov 2026","Dec 2026","Jan 2027","Feb 2027"]
MOM_DELTA_COLS = [f"Δ {m}" for m in MONTHS[1:]]

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"Loading {SRC.name}...", flush=True)
xl = _open(SRC)
mm = pd.read_excel(xl, sheet_name="merchant_mom")
print(f"merchant_mom: {len(mm):,} rows", flush=True)

def _pivot_pe(df, group_cols):
    """Pivot wide, group by group_cols + Month, sum PE, ordered months."""
    g = df.groupby(group_cols + ["Month"])["PE"].sum().reset_index()
    p = g.pivot_table(index=group_cols, columns="Month", values="PE", fill_value=0)
    p = p.reindex(columns=[m for m in MONTHS if m in p.columns], fill_value=0)
    p = p.round(0)
    # MoM deltas
    for i, m in enumerate(MONTHS[1:], start=1):
        prev = MONTHS[i-1]
        if m in p.columns and prev in p.columns:
            p[f"Δ {m}"] = (p[m] - p[prev]).round(0)
    # Total growth Now → Feb 2027
    if "Now" in p.columns and "Feb 2027" in p.columns:
        p["Total Δ"] = (p["Feb 2027"] - p["Now"]).round(0)
        # Pct growth
        p["% growth"] = (p["Total Δ"] / p["Now"].replace(0, pd.NA) * 100).round(1)
    return p.reset_index()

# ── Build the 6 drills ──
print("Building drills...", flush=True)

# 1. Bucket-wise
d1 = _pivot_pe(mm, ["bucket"])
# Order buckets logically
d1["_o"] = d1["bucket"].map({"established":0,"new_lite":1,"pipeline_only":2,"deadwood":3})
d1 = d1.sort_values("_o").drop(columns="_o")

# 2. NE region — sites
ne = mm[mm["Region"] == "Northeast"]
d2 = _pivot_pe(ne, ["SiteName"])
d2 = d2.sort_values("Feb 2027" if "Feb 2027" in d2.columns else "Now", ascending=False)

# 3. Pipeline network level
pipe = mm[mm["bucket"] == "pipeline_only"]
d3 = _pivot_pe(pipe.assign(_one="Pipeline Network"), ["_one"])
d3 = d3.rename(columns={"_one":"Network"})

# 4. Pipeline by site + region
d4 = _pivot_pe(pipe, ["Region","SiteName"])
d4 = d4.sort_values("Feb 2027" if "Feb 2027" in d4.columns else "Now", ascending=False)

# 5. Top 30 merchants by Feb '27 PE
m_pe = mm.groupby("UserId").agg(
    name=("CompanyName","first"),
    feb_pe=("PE", lambda s: s[mm.loc[s.index, "Month"]=="Feb 2027"].sum() if (mm.loc[s.index, "Month"]=="Feb 2027").any() else 0),
).reset_index()
top30_uids = m_pe.sort_values("feb_pe", ascending=False).head(30)["UserId"].tolist()
top_mm = mm[mm["UserId"].isin(top30_uids)].copy()
d5 = _pivot_pe(top_mm, ["UserId","CompanyName"])
d5 = d5.sort_values("Feb 2027" if "Feb 2027" in d5.columns else "Now", ascending=False)

# 6. Top 30 (Site × Merchant) pairs by Feb '27 PE
sm_pe = mm[mm["Month"]=="Feb 2027"].groupby(["SiteName","UserId","CompanyName"])["PE"].sum().reset_index()
top30_sm = sm_pe.sort_values("PE", ascending=False).head(30)[["SiteName","UserId"]]
top_sm_keys = set(map(tuple, top30_sm.values.tolist()))
sm_mm = mm[mm.apply(lambda r: (r["SiteName"], r["UserId"]) in top_sm_keys, axis=1)].copy()
d6 = _pivot_pe(sm_mm, ["SiteName","CompanyName"])
d6 = d6.sort_values("Feb 2027" if "Feb 2027" in d6.columns else "Now", ascending=False)

# ── Write to Excel with charts ──
print(f"Writing {DST.name}...", flush=True)
wb = Workbook()
wb.remove(wb.active)  # remove default sheet

HEADER_FILL = PatternFill("solid", fgColor="1d1d1f")
HEADER_FONT = Font(color="FFFFFF", bold=True)

def _add_sheet(name, df, label_cols, title):
    ws = wb.create_sheet(title=name)
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Source: {SRC.name}  · PE per row · Δ columns = MoM change · Total Δ + % growth on right"
    ws["A2"].font = Font(italic=True, color="6e6e73", size=10)
    start_row = 4
    # Write header
    for col_idx, col_name in enumerate(df.columns, start=1):
        c = ws.cell(row=start_row, column=col_idx, value=col_name)
        c.font = HEADER_FONT; c.fill = HEADER_FILL; c.alignment = Alignment(horizontal="center")
    # Write data
    for row_idx, row in enumerate(df.itertuples(index=False), start=start_row+1):
        for col_idx, val in enumerate(row, start=1):
            ws.cell(row=row_idx, column=col_idx, value=val)
    # Adjust col widths
    for col_idx, col_name in enumerate(df.columns, start=1):
        letter = ws.cell(row=start_row, column=col_idx).column_letter
        ws.column_dimensions[letter].width = max(12, min(28, len(str(col_name)) + 2))

    # Line chart: PE trajectory (MONTHS columns only)
    n_rows = len(df)
    if n_rows > 0 and n_rows <= 50:  # too many lines is unreadable
        chart_row = start_row + n_rows + 4
        month_cols_present = [m for m in MONTHS if m in df.columns]
        if month_cols_present:
            first_m = df.columns.get_loc(month_cols_present[0]) + 1
            last_m  = df.columns.get_loc(month_cols_present[-1]) + 1
            lc = LineChart()
            lc.title = f"{title} — PE trajectory"
            lc.y_axis.title = "PE"
            lc.x_axis.title = "Month"
            lc.height = 12; lc.width = 22
            data = Reference(ws, min_col=first_m, max_col=last_m,
                             min_row=start_row, max_row=start_row + n_rows)
            cats = Reference(ws, min_col=1, max_col=len(label_cols),
                             min_row=start_row+1, max_row=start_row + n_rows)
            lc.add_data(data, titles_from_data=True, from_rows=True)
            lc.set_categories(Reference(ws, min_col=first_m, max_col=last_m,
                                        min_row=start_row, max_row=start_row))
            ws.add_chart(lc, f"A{chart_row}")
    return ws

_add_sheet("1_Bucket",            d1, ["bucket"],                  "1. Bucket-wise PE — MoM (network)")
_add_sheet("2_NE_Sites",          d2, ["SiteName"],                "2. Northeast Sites — Site-wise PE — MoM")
_add_sheet("3_Pipeline_Network",  d3, ["Network"],                 "3. Pipeline (network total) — MoM")
_add_sheet("4_Pipeline_BySite",   d4, ["Region","SiteName"],       "4. Pipeline by Site/Region — MoM")
_add_sheet("5_Top_Merchants",     d5, ["UserId","CompanyName"],    "5. Top 30 Merchants (by Feb '27 PE) — MoM")
_add_sheet("6_Site_x_Merchant",   d6, ["SiteName","CompanyName"],  "6. Top 30 (Site × Merchant) Pairs (by Feb '27 PE) — MoM")

wb.save(DST)
print(f"\nDone: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)

# Console headline summary
print(f"\n=== Tab 1 (Bucket) headline ===")
print(d1.to_string(index=False))
print(f"\n=== Tab 3 (Pipeline Network) headline ===")
print(d3.to_string(index=False))
