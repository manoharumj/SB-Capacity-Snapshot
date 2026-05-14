"""
Generate data/Capacity_Dashboard_Flowchart.pdf — a visual map of the
dashboard's data flow, caching strategy, lazy-load architecture, and the
planning / slotting / accuracy algorithms.

Run with:  python -m backend.build_flowchart
"""
from __future__ import annotations

from pathlib import Path
from datetime import datetime

from reportlab.lib.pagesizes import landscape, A4
from reportlab.pdfgen import canvas
from reportlab.lib import colors

OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "Capacity_Dashboard_Flowchart.pdf"

PAGE_W, PAGE_H = landscape(A4)   # 842 x 595 pt

# ── palette ──────────────────────────────────────────────────────────
C_BG       = colors.HexColor("#fdfdf9")
C_INK      = colors.HexColor("#1a1a18")
C_MUTED    = colors.HexColor("#5a5953")
C_BORDER   = colors.HexColor("#3a3a36")
C_BOX      = colors.HexColor("#fef9ee")
C_BOX_LIVE = colors.HexColor("#dcfce7")  # green-ish for live/critical path
C_BOX_DECL = colors.HexColor("#fef3c7")  # amber for decisions
C_BOX_DB   = colors.HexColor("#dbeafe")  # blue for data sources
C_BOX_OUT  = colors.HexColor("#fae8ff")  # purple for outputs
C_RED      = colors.HexColor("#fee2e2")  # red for risks / dropped
C_ARROW    = colors.HexColor("#1a1a18")
C_ACCENT   = colors.HexColor("#1a7a4a")


# ── primitives ───────────────────────────────────────────────────────
def page_header(c: canvas.Canvas, title: str, subtitle: str = "") -> None:
    c.setFillColor(C_BG)
    c.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)

    c.setFillColor(C_INK)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(36, PAGE_H - 38, title)
    if subtitle:
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 9.5)
        c.drawString(36, PAGE_H - 54, subtitle)

    # divider
    c.setStrokeColor(C_BORDER)
    c.setLineWidth(0.6)
    c.line(36, PAGE_H - 64, PAGE_W - 36, PAGE_H - 64)

    # footer
    c.setFillColor(C_MUTED)
    c.setFont("Helvetica", 7.5)
    c.drawString(36, 22, "Capacity Dashboard · architecture & algorithms")
    c.drawRightString(PAGE_W - 36, 22, datetime.now().strftime("%Y-%m-%d"))


def box(c: canvas.Canvas, x: float, y: float, w: float, h: float, text: str,
        fill=C_BOX, stroke=C_BORDER, font="Helvetica", size=9.5, bold=False,
        align="center") -> None:
    """Draw a rectangle with multi-line wrapped text."""
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(0.7)
    c.roundRect(x, y, w, h, 4, fill=1, stroke=1)

    c.setFillColor(C_INK)
    fname = "Helvetica-Bold" if bold else font
    c.setFont(fname, size)

    lines = text.split("\n")
    line_h = size * 1.25
    total_h = line_h * len(lines)
    cy = y + h / 2 + total_h / 2 - line_h * 0.85

    for line in lines:
        if align == "center":
            c.drawCentredString(x + w / 2, cy, line)
        elif align == "left":
            c.drawString(x + 8, cy, line)
        cy -= line_h


def diamond(c: canvas.Canvas, cx: float, cy: float, w: float, h: float, text: str,
            fill=C_BOX_DECL) -> None:
    """Diamond decision shape, centered on (cx, cy)."""
    p = c.beginPath()
    p.moveTo(cx, cy + h / 2)
    p.lineTo(cx + w / 2, cy)
    p.lineTo(cx, cy - h / 2)
    p.lineTo(cx - w / 2, cy)
    p.close()
    c.setFillColor(fill)
    c.setStrokeColor(C_BORDER)
    c.setLineWidth(0.7)
    c.drawPath(p, fill=1, stroke=1)
    c.setFillColor(C_INK)
    c.setFont("Helvetica", 8.5)
    lines = text.split("\n")
    line_h = 10
    total_h = line_h * len(lines)
    ly = cy + total_h / 2 - line_h * 0.85
    for line in lines:
        c.drawCentredString(cx, ly, line)
        ly -= line_h


def arrow(c: canvas.Canvas, x1: float, y1: float, x2: float, y2: float,
          label: str = "", color=C_ARROW, dashed: bool = False) -> None:
    c.setStrokeColor(color)
    c.setLineWidth(0.9)
    if dashed:
        c.setDash(3, 2)
    c.line(x1, y1, x2, y2)
    c.setDash()

    # arrowhead
    import math
    angle = math.atan2(y2 - y1, x2 - x1)
    ah = 6
    aw = 3.2
    p = c.beginPath()
    p.moveTo(x2, y2)
    p.lineTo(x2 - ah * math.cos(angle) + aw * math.sin(angle),
             y2 - ah * math.sin(angle) - aw * math.cos(angle))
    p.lineTo(x2 - ah * math.cos(angle) - aw * math.sin(angle),
             y2 - ah * math.sin(angle) + aw * math.cos(angle))
    p.close()
    c.setFillColor(color)
    c.drawPath(p, fill=1, stroke=0)

    if label:
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 7.5)
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        c.drawString(mx + 4, my + 3, label)


def text_block(c: canvas.Canvas, x: float, y: float, lines: list[str],
               size: float = 8.5, leading: float = 11, color=C_INK,
               bold_first: bool = False) -> None:
    c.setFillColor(color)
    for i, line in enumerate(lines):
        c.setFont("Helvetica-Bold" if (bold_first and i == 0) else "Helvetica", size)
        c.drawString(x, y - i * leading, line)


# ── pages ────────────────────────────────────────────────────────────
def page_cover(c: canvas.Canvas) -> None:
    page_header(c, "Capacity Dashboard — Architecture & Algorithms",
                "Visual map of data sources, transforms, caching, and decision logic")

    # title block
    c.setFillColor(C_INK)
    c.setFont("Helvetica-Bold", 26)
    c.drawCentredString(PAGE_W / 2, 380, "Capacity Intelligence Dashboard")
    c.setFont("Helvetica", 14)
    c.setFillColor(C_MUTED)
    c.drawCentredString(PAGE_W / 2, 350, "ShipBob fulfillment-network capacity analytics")

    # contents
    c.setFillColor(C_INK)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(180, 280, "Contents")
    items = [
        ("1.  System data flow",                "DBs → ODBC → pandas → cache → API → browser"),
        ("2.  Caching & fallback strategy",     "Excel-first cache, per-sheet TTLs, partial-live promotion"),
        ("3.  Lazy-load architecture",          "/api/all + /api/user-history split, gzip pipeline"),
        ("4.  Planning engine",                 "26-week projection, status thresholds, alert lists"),
        ("5.  Slotting engine",                 "Knock-outs, weighted scoring, merchant placement"),
        ("6.  Forecast accuracy job",           "Daily snapshot, reconciliation, MAE/RMSE/bias"),
        ("7.  Filters & decision summary",      "All boundary conditions in one place"),
    ]
    y = 255
    for title, sub in items:
        c.setFont("Helvetica-Bold", 10)
        c.setFillColor(C_INK)
        c.drawString(180, y, title)
        c.setFont("Helvetica", 9)
        c.setFillColor(C_MUTED)
        c.drawString(360, y, sub)
        y -= 18


def page_data_flow(c: canvas.Canvas) -> None:
    page_header(c, "1. System data flow",
                "Top: SQL sources · Bottom: browser. Caches sit between transform and API.")

    # Layout: 5 vertical layers, left-to-right legend
    cx = PAGE_W / 2

    # Layer 1: data sources
    box(c, cx - 250, 460, 240, 50,
        "Azure Synapse  (synapse_sql_datawarehouse)\nuniverse · historical · merchant_pipeline · WRO\nuser_breakdown · merchant_dim · hazmat_inventory",
        fill=C_BOX_DB, size=8.5)
    box(c, cx + 10, 460, 240, 50,
        "shipbobanalytics.database.windows.net\nunit_forecast (26-wk B2B+D2C demand)",
        fill=C_BOX_DB, size=8.5)

    # Layer 2: db.py
    box(c, cx - 200, 380, 400, 40,
        "backend/db.py — ODBC + retry (TCP errors 10053/4/60, 258)\nrun_query: multi-resultset, Decimal → float at boundary",
        fill=C_BOX_LIVE, size=9, bold=False)
    arrow(c, cx - 130, 460, cx - 80, 420, "ActiveDirectoryInteractive")
    arrow(c, cx + 130, 460, cx + 80, 420, "ODBC")

    # Layer 3: transform.py
    box(c, cx - 200, 300, 400, 40,
        "backend/transform.py — pandas aggregation\nclean_universe · enrich_historical · aggregate_site_week · build_trend",
        size=9)
    arrow(c, cx, 380, cx, 340)

    # Layer 4: cache + Excel
    box(c, cx - 280, 220, 260, 40,
        "backend/cache.py + backend/.cache.json\nin-memory + disk · 60-min TTL",
        fill=C_BOX, size=9)
    box(c, cx + 20, 220, 260, 40,
        "data/fallback.xlsx (Excel-first cache)\nper-sheet locks · atomic temp→rename writes",
        fill=C_BOX, size=9)
    arrow(c, cx - 100, 300, cx - 150, 260)
    arrow(c, cx + 100, 300, cx + 150, 260)

    # Layer 5: FastAPI
    box(c, cx - 280, 140, 560, 40,
        "backend/main.py — FastAPI routes (GZipMiddleware enabled)\n/api/all · /api/user-history · /api/forecast-ts · /api/planning · /api/slot-merchant · /api/chat",
        fill=C_BOX_OUT, size=9, bold=False)
    arrow(c, cx - 150, 220, cx - 150, 180)
    arrow(c, cx + 150, 220, cx + 150, 180)

    # Layer 6: frontend
    box(c, cx - 280, 60, 560, 40,
        "frontend/  (vanilla JS + Chart.js)\nindex.html → api.js → setData() → charts.js / table.js / planning.js / slotting.js / mbr.js",
        fill=C_BOX_LIVE, size=9)
    arrow(c, cx, 140, cx, 100, "JSON over HTTP")


def page_caching(c: canvas.Canvas) -> None:
    page_header(c, "2. Caching & fallback strategy",
                "Excel-first cache pattern · per-sheet staleness · partial-live promotion")

    # Top: request flow
    box(c, 60, 460, 180, 36, "Request /api/all\n(or any cached endpoint)", fill=C_BOX_OUT, size=9)

    diamond(c, 380, 478, 200, 60,
            "CACHE_KEY_JSON in mem?\n(pre-serialized bytes)")
    arrow(c, 240, 478, 280, 478)

    box(c, 540, 460, 200, 36, "Return cached bytes\n<100ms typical warm hit",
        fill=C_BOX_LIVE, size=8.5)
    arrow(c, 480, 478, 540, 478, "yes")

    arrow(c, 380, 448, 380, 410, "no")

    diamond(c, 380, 380, 200, 60,
            "CACHE_KEY in mem?\n(payload dict)")

    box(c, 540, 362, 200, 36, "json.dumps(payload)\n→ cache bytes · serve",
        fill=C_BOX, size=8.5)
    arrow(c, 480, 380, 540, 380, "yes")

    arrow(c, 380, 350, 380, 320, "no")

    box(c, 280, 282, 200, 38,
        "build_payload() — Excel\nload_excel_fallback()", fill=C_BOX, size=9)
    arrow(c, 380, 282, 380, 248, "")

    # Per-sheet staleness check
    box(c, 200, 200, 360, 50,
        "Per-sheet staleness check (_sheet_last_refreshed)\n"
        "unit_forecast > 12h · inbound_wro > 4h\n"
        "merchant_dim > 4h · user_breakdown > 2h",
        fill=C_BOX_DECL, size=9)
    arrow(c, 380, 200, 380, 168)

    box(c, 240, 130, 280, 38,
        "If stale → re-query DB, upsert to fallback.xlsx,\nmark _sheet_last_refreshed[sheet] = now()",
        fill=C_BOX, size=9)

    # Right column: data_source state machine
    box(c, 580, 282, 220, 100,
        "data_source states\n\n"
        '"excel"        — DB unavailable / not loaded\n'
        '"partial_live" — universe live, historical loading\n'
        '"live"         — full DB load complete',
        fill=C_BOX, size=8.5, align="left")
    box(c, 580, 200, 220, 70,
        "Background thread\nstartup → fetch universe + fast queries\n→ partial_live · then historical → live\nFrontend polls /api/health every 15s",
        fill=C_BOX_OUT, size=8.5, align="left")

    # Bottom note
    text_block(c, 60, 110, [
        "Sq ft priority chain (per-site usable area):",
        "Site_Forecast_Ramp_view.xlsx (_Data sheet, \"Sqft\")  →  live DB SB_Sq_ft  →  fallback.xlsx SB_Sq_ft  →  0",
        "",
        "DO NOT use Total_Sq_ft (entire building floor area, not ShipBob's portion).",
    ], bold_first=True)


def page_lazy_load(c: canvas.Canvas) -> None:
    page_header(c, "3. Lazy-load architecture (after this session's perf work)",
                "/api/all serves the dashboard skeleton fast · /api/user-history fills heavy data after paint")

    cx = PAGE_W / 2

    # Browser
    box(c, cx - 100, 470, 200, 36, "Browser opens dashboard", fill=C_BOX_OUT, size=10)

    # Two parallel arrows
    arrow(c, cx - 30, 470, cx - 200, 420)
    arrow(c, cx + 30, 470, cx + 200, 420)

    # Left: /api/all
    box(c, cx - 320, 360, 240, 60,
        "GET /api/all\n~1 MB gzip · ~0.3s warm cache\nslim payload (no user_site_history)",
        fill=C_BOX_LIVE, size=9, bold=True)

    box(c, cx - 320, 280, 240, 70,
        "setData(payload) → window.*\nALL_SITES · ALL_REGIONS · SITE_HISTORY\nALL_TREND · MERCHANT_DIM\nUSER_SITE_HISTORY = []  (placeholder)",
        size=9, align="left")
    arrow(c, cx - 200, 360, cx - 200, 350)

    box(c, cx - 320, 200, 240, 60,
        "Render skeleton + most charts\nbuildTrendChart · buildRegionChart\nbuildHistChart · buildPipelinePanel\nbuildAlertPanel (initially empty consol)",
        fill=C_BOX, size=9, align="left")
    arrow(c, cx - 200, 280, cx - 200, 260)

    # Right: /api/user-history
    box(c, cx + 80, 360, 240, 60,
        "GET /api/user-history\n~17 MB gzip · ~1s warm cache\n791K rows × 11 cols (14d window)",
        fill=C_BOX_LIVE, size=9, bold=True)

    box(c, cx + 80, 280, 240, 70,
        "Pre-compressed cache:\ngzipped bytes stored once, reused\nFallback raw bytes if no Accept-Encoding\n(GZipMiddleware sees Content-Encoding gzip,\n skips re-compress)",
        size=8.5, align="left")
    arrow(c, cx + 200, 360, cx + 200, 350)

    box(c, cx + 80, 200, 240, 60,
        "window.USER_SITE_HISTORY = rows\n→ buildAlertPanel()  re-runs (consol filled)\n→ buildMerchantLeaderboard()  re-runs",
        fill=C_BOX, size=9, align="left")
    arrow(c, cx + 200, 280, cx + 200, 260)

    # Convergence
    box(c, cx - 160, 110, 320, 40,
        "Dashboard fully populated\nAll consumers see same data once user-history lands",
        fill=C_BOX_LIVE, size=10, bold=True)
    arrow(c, cx - 200, 200, cx - 100, 150)
    arrow(c, cx + 200, 200, cx + 100, 150)

    # before/after table at bottom
    text_block(c, 60, 70, [
        "Measured (warm cache):",
        "Before all changes:  /api/all = 204 MB · 117 s   (single payload, no gzip)",
        "After gzip + lazy:   /api/all = 1.08 MB · 0.27 s   +   /api/user-history = 17 MB · 1.0 s   (parallel)",
    ], bold_first=True, size=8.5, leading=11)


def page_planning(c: canvas.Canvas) -> None:
    page_header(c, "4. Planning engine — backend/planning.py",
                "26-week capacity projection · status classification · per-region rollup")

    # Input
    box(c, 60, 470, 220, 38,
        "Input: get_forecast_ts()\n26 weeks · per-site deltas",
        fill=C_BOX_DB, size=9.5)

    arrow(c, 280, 489, 320, 489)

    # Compute projected pct
    box(c, 320, 460, 380, 60,
        "Projected cube at week W (per site, cumulative):\n"
        "  occupied_now  +  Σ pipeline_arrivals[0..W]  +  Σ wro_arrivals[0..W]\n"
        "(outbound intentionally excluded — already in regression baseline)",
        size=9, align="left")

    arrow(c, 510, 460, 510, 410)

    box(c, 320, 372, 380, 38,
        "projected_pct = projected_cube ÷ total_capacity × 100",
        size=10, bold=True, fill=C_BOX_OUT)

    arrow(c, 510, 372, 510, 322)

    # Status thresholds
    box(c, 220, 260, 580, 60,
        "Status thresholds (Loc Cube Util %):\n"
        "At Risk ≥ 85%       Watch ≥ 75%       On Track ≥ 60%       Needs Fill < 60%",
        fill=C_BOX_DECL, size=10, bold=True)

    arrow(c, 510, 260, 510, 220)

    # Horizons
    box(c, 60, 150, 360, 60,
        "Horizons\n"
        "Short-term — wk 4 / wk 8 / wk 13 (snapshots)\n"
        "Mid-term   — wk 26 cumulative",
        size=9.5, align="left")

    box(c, 440, 150, 360, 60,
        "Regional rollup (capacity-weighted)\n"
        "Σ projected_cube ÷ Σ total_capacity\n"
        "(NOT a simple average of site percentages)",
        size=9.5, align="left")

    # Alert lists
    box(c, 220, 60, 580, 50,
        "Alert lists (scoped to selected horizon)\n"
        "at_risk    — sorted DESC by projected pct\n"
        "needs_fill — sorted ASC  by projected pct",
        fill=C_BOX_LIVE, size=9.5, align="left")
    arrow(c, 510, 150, 510, 110)


def page_slotting(c: canvas.Canvas) -> None:
    page_header(c, "5. Slotting engine — backend/slotting.py",
                "POST /api/slot-merchant · ranks sites for new merchant placement")

    # Input
    box(c, 60, 470, 280, 60,
        "Input (request body)\n"
        "requested_cube  OR  requested_pes (×60)\n"
        "sku_count · golive_date · capability flags",
        fill=C_BOX_OUT, size=9, align="left")

    arrow(c, 340, 500, 380, 500)

    # Knockouts
    box(c, 380, 470, 420, 60,
        "HARD KNOCK-OUTS  (any → site dropped)\n"
        "missing capability flag (hazmat / temp / GMP / DG / B2B)\n"
        "site closing within 12 months of go-live",
        fill=C_RED, size=9, align="left")

    arrow(c, 590, 470, 590, 420)

    # Cube headroom
    box(c, 200, 350, 600, 70,
        "Cube headroom calculation (per qualifying site)\n"
        "headroom = total_capacity\n"
        "         − occupied_now\n"
        "         − pipeline_committed (EstimatedCube within ±120 days)\n"
        "         − awaiting_WRO (Inbound_Cube where Date ≥ today, year < 9999)\n"
        "         − merchant_ask",
        size=9, align="left")

    arrow(c, 500, 350, 500, 310)

    # Score
    box(c, 200, 240, 600, 60,
        "WEIGHTED SCORE\n"
        "    cube_headroom    × 40%\n"
        "    reachable_fill   × 40%\n"
        "    trajectory_slope × 20%",
        fill=C_BOX_DECL, size=10, bold=True, align="left")

    arrow(c, 500, 240, 500, 200)

    # Edge cases
    box(c, 60, 130, 360, 60,
        "Edge cases\n"
        "Low-SKU (<5 loc)  →  pass-through warning, NOT knock-out\n"
        "No occupancy data  →  default 3.0 SKUs/loc fallback",
        fill=C_BOX, size=9, align="left")

    box(c, 440, 130, 360, 60,
        "Output: ranked site list\n"
        "Sorted DESC by score\n"
        "preferred_region: client-side reorder (slotting.js)",
        fill=C_BOX_LIVE, size=9, align="left")
    arrow(c, 500, 130, 500, 90)

    # Footer constants
    box(c, 60, 30, 740, 50,
        "TypeId → cu ft conversion (drives PE input where 1 PE = 60 cu ft = TypeId 2 / Pallet)\n"
        "1 Bin: 0.91 · 2 Pallet: 60.0 · 3 Shelf: 6.71 · 4 Half-pallet: 30.0 · 5 Double-pallet: 120.0 · 6 Tote: 0.11 · 7 Cart: 2.0",
        fill=C_BOX, size=8.5, align="left")


def page_accuracy(c: canvas.Canvas) -> None:
    page_header(c, "6. Forecast accuracy job — backend/forecast_accuracy.py",
                "Daily scheduler thread · per-site MAE / RMSE / bias")

    # Top: scheduler
    box(c, 280, 470, 280, 38,
        "Daily scheduler (background thread)\nfires at 06:00 local",
        fill=C_BOX_OUT, size=10)

    arrow(c, 420, 470, 420, 430)

    # Snapshot
    box(c, 60, 360, 360, 60,
        "1. snapshot_forecasts()\n"
        "  per-site regression slopes\n"
        "  D+7, D+14, D+30 projections",
        fill=C_BOX_LIVE, size=9.5, align="left")

    box(c, 440, 360, 360, 60,
        "Tracked metrics\n"
        "loc_cube_util_pct\n"
        "loc_fill_pct\n"
        "product_cube_pct",
        size=9.5, align="left")

    arrow(c, 240, 360, 240, 290)

    # Reconcile
    box(c, 60, 230, 740, 60,
        "2. reconcile_actuals()\n"
        "Compare prior snapshots vs current SITE_HISTORY actuals\n"
        "Compute per-site MAE / RMSE / bias at horizons 7d, 14d, 30d  →  data/accuracy.xlsx",
        fill=C_BOX, size=9.5, align="left")

    arrow(c, 420, 230, 420, 180)

    # Backfill
    box(c, 60, 110, 740, 60,
        "Backfill (manual, retroactive)\n"
        "GET /api/accuracy/backfill?weeks_back=N  →  backfill_accuracy()\n"
        "Uses existing SITE_HISTORY without lookahead · idempotent · cap 104 weeks",
        fill=C_BOX_DECL, size=9.5, align="left")

    text_block(c, 60, 60, [
        "UI surfacing:",
        "Per-site accuracy is shown in the site detail modal under an \"Accuracy\" tab",
        "(rendered by frontend/js/charts.js).",
    ], bold_first=True, size=8.5)


def page_filters(c: canvas.Canvas) -> None:
    page_header(c, "7. Filters & decision summary",
                "All boundary conditions applied across the pipeline — single reference page")

    # Two-column layout
    text_block(c, 50, 500, [
        "DATA EXCLUSIONS (applied before any metric)",
        "",
        "FC types dropped (clean_universe in transform.py):",
        "    \"Hub\"   ·   \"Long Term Storage\"",
        "",
        "Test FCs dropped at SQL level:",
        "    DIM_FulfillmentCenter.IsTestFulfillmentCenter = 0",
        "",
        "Bin types restricted to:",
        "    BinTypeId IN (1, 2)        (excludes packaging / tooling)",
        "",
        "Inactive shelves dropped:",
        "    DIM_Shelf.Deleted = 0",
    ], bold_first=True, size=9, leading=12)

    text_block(c, 50, 290, [
        "PIPELINE FILTERS (merchant_pipeline.sql + slotting + planning)",
        "",
        "Date window:  ±120 days from today",
        "    older  → pipeline_freshness = \"Stale\"   (excluded)",
        "    newer  → kept as future-week arrival",
        "",
        "Overdue arrivals (date < this Sunday):",
        "    pinned to current week for drill-down display only,",
        "    DO NOT add cube to projection (already in occupied_now).",
        "",
        "Dedup vs WRO:",
        "    pipeline rows where (SiteName, UserId) has a confirmed",
        "    future WRO are dropped (avoids double-counting).",
    ], bold_first=True, size=9, leading=12)

    # Right column
    text_block(c, 440, 500, [
        "WRO FILTERS (load_inbound_wro_from_excel)",
        "",
        "Future-only:",
        "    Date ≥ today   AND   Date.year < 9999",
        "(year=9999 = no-ETA placeholder; not actionable)",
        "",
        "Cube guard:",
        "    Inbound_Cube > 0",
        "",
        "Dedup pre-scan loaded ONCE per request",
        "(was: loaded twice — fixed in this session)",
    ], bold_first=True, size=9, leading=12)

    text_block(c, 440, 350, [
        "SQ FT PRIORITY CHAIN (used everywhere)",
        "",
        "1.  Site_Forecast_Ramp_view.xlsx → _Data → \"Sqft\"",
        "2.  Live DB SB_Sq_ft  (DIM_FCBuildingInformationSnapshot",
        "                       .SuqareFootageShipbobArea)",
        "3.  fallback.xlsx SB_Sq_ft",
        "4.  0 (default — flagged in UI)",
        "",
        "Total_Sq_ft is the entire building, NEVER use for utilization.",
    ], bold_first=True, size=9, leading=12)

    text_block(c, 50, 100, [
        "USER_BREAKDOWN WINDOW",
        "Last 14 days (changed from 30 in this session)  ·  per-(date, site, UserId, TypeId)  ·  populates user_site_history.",
        "Always use true_dist_SKUs (cross-TypeId correct) — NOT dist_SKUs (per-TypeId, can double-count).",
    ], bold_first=True, size=9, leading=12)


# ── main ─────────────────────────────────────────────────────────────
def build_pdf(out_path: Path = OUT_PATH) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(out_path), pagesize=landscape(A4))
    c.setTitle("Capacity Dashboard — Architecture & Algorithms")
    c.setAuthor("ShipBob Capacity Intelligence")

    pages = [
        page_cover,
        page_data_flow,
        page_caching,
        page_lazy_load,
        page_planning,
        page_slotting,
        page_accuracy,
        page_filters,
    ]
    for p in pages:
        p(c)
        c.showPage()

    c.save()
    return out_path


if __name__ == "__main__":
    p = build_pdf()
    size_kb = p.stat().st_size / 1024
    print(f"Wrote {p}  ({size_kb:.1f} KB)")
