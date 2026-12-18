"""
main.py
───────
FastAPI application entry point.
Run locally with:
    uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
"""

import logging
import os
import traceback
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, StreamingResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.cache import cache
from backend.config import settings
from backend.forecast_accuracy import snapshot_forecasts, reconcile_actuals, backfill_accuracy
from backend.db import (
    upsert_inbound_wro_to_excel, load_inbound_wro_from_excel
)

# Resolve paths relative to this file so uvicorn can be run from any directory
BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

# ── Per-endpoint Excel-first cache controls ───────────────────────
# These endpoints serve Excel immediately on page load and only
# re-query the DB if the Excel data is older than STALE_HOURS.
_UNIT_FORECAST_STALE_HOURS   = 12   # re-query analytics DB at most twice daily
_INBOUND_WRO_STALE_HOURS     = 4    # re-query Synapse at most 6x daily
_USER_BREAKDOWN_STALE_HOURS  = 2    # re-query Synapse at most 12x daily
_MERCHANT_DIM_STALE_HOURS    = 4    # re-query Synapse at most 6x daily
_HIST_SEASONALITY_STALE_HOURS = 24  # monthly aggregates — daily refresh is plenty

# Per-sheet staleness tracking — avoids using file mtime which is shared
# across all sheets in fallback.xlsx
_sheet_last_refreshed: dict[str, datetime] = {}

def _is_sheet_stale(sheet_name: str, hours: float) -> bool:
    """Check if a specific sheet is stale based on its last refresh time."""
    last = _sheet_last_refreshed.get(sheet_name)
    if last is None:
        return True
    age = datetime.now(timezone.utc) - last
    return age > timedelta(hours=hours)

def _mark_sheet_refreshed(sheet_name: str):
    """Record that a sheet was just refreshed."""
    _sheet_last_refreshed[sheet_name] = datetime.now(timezone.utc)

from backend.transform import (
    aggregate_site_week,
    build_region_summary,
    build_trend,
    clean_universe,
    enrich_historical,
    latest_snapshot,
    merge_universe,
    to_records,
)

@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Start background services on startup (replaces deprecated @app.on_event)."""
    import time as _t_startup
    _t0_startup = _t_startup.perf_counter()
    # Clean up any stale temp files left by interrupted atomic Excel writes
    import glob
    data_dir = BASE_DIR / "data"
    cleaned = 0
    for pattern in ["tmp*.xlsx", "tmp*.json"]:
        for tmp in glob.glob(str(data_dir / pattern)):
            try:
                Path(tmp).unlink()
                cleaned += 1
            except OSError:
                pass
    if cleaned:
        logger.info("Startup: cleaned %d stale temp file(s) from data/", cleaned)

    # Rebuild site_forecast.json from Site Plan.xlsx on every startup
    try:
        from backend.db import build_site_forecast_from_plan, SITE_PLAN_EXCEL
        if SITE_PLAN_EXCEL.exists():
            build_site_forecast_from_plan()
    except Exception as _spe:
        logger.warning("Could not rebuild site_forecast.json from Site Plan.xlsx: %s", _spe)

    global _accuracy_scheduler_started
    if not _accuracy_scheduler_started:
        _accuracy_scheduler_started = True
        import threading
        t = threading.Thread(target=_run_accuracy_snapshot, daemon=True, name="accuracy-scheduler")
        t.start()
        logger.info("forecast_accuracy scheduler thread started")

    # Pre-warm the unit_forecast_merchant DataFrame cache off the request
    # critical path. The Excel sheet is ~200 MB and takes ~25s to parse —
    # doing it eagerly on startup means the first user merchant-drill click
    # gets a sub-second sliced response instead of a 25s wait.
    import threading
    def _prewarm_ufm():
        try:
            t0 = _t_startup.perf_counter()
            df = _load_ufm_dataframe()
            elapsed = _t_startup.perf_counter() - t0
            if df is not None:
                logger.info("Startup: unit_forecast_merchant prewarmed (%d rows, %.1fs)", len(df), elapsed)
            else:
                logger.info("Startup: unit_forecast_merchant prewarm skipped (no Excel sheet)")
        except Exception as e:
            logger.warning("Startup: unit_forecast_merchant prewarm failed (non-fatal): %s", e)
    threading.Thread(target=_prewarm_ufm, daemon=True, name="ufm-prewarm").start()

    logger.info("Startup: lifespan done in %.2fs (background warmups still running)",
                _t_startup.perf_counter() - _t0_startup)
    yield  # application runs here


app = FastAPI(
    title="Capacity Intelligence API",
    description="Fulfillment Network Capacity Dashboard — internal tool",
    version="1.0.0",
    lifespan=_lifespan,
)

# Allow the frontend (served separately during dev) to call the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5500", "http://127.0.0.1:5500", "http://localhost:8000"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# Gzip large responses. /api/all is ~200 MB of JSON dominated by user_site_history
# rows with repeating column names — compresses ~10x. Browsers transparently
# decode. minimum_size avoids the small-payload overhead.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)

# Serve the frontend folder as static files at /static
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

# Serve extracted 3D-warehouse assets (model JSON + floor/minimap textures)
# consumed by /static/warehouse3d.html
_W3D_DIR = BASE_DIR / "data" / "warehouse3d"
if _W3D_DIR.exists():
    app.mount("/w3d-data", StaticFiles(directory=str(_W3D_DIR)), name="w3d-data")

# ── Smoketree 3D model: self-contained single-file viewer + view log ─────────
# Exported bundle (Three.js + model JSON + textures inlined) lives in
# data/reports/. Served via an explicit route (not the static mount) so every
# open is appended to views.jsonl — who/when tracking the artifact host can't do.
_SMOKETREE_3D_FILE = BASE_DIR / "data" / "reports" / "smoketree_3d.html"
_SMOKETREE_3D_LOG = BASE_DIR / "data" / "reports" / "smoketree_3d_views.jsonl"


@app.get("/smoketree-3d", include_in_schema=False)
def serve_smoketree_3d(request: Request):
    import json as _json
    if not _SMOKETREE_3D_FILE.exists():
        raise HTTPException(404, "smoketree_3d.html not found in data/reports/")
    try:
        with open(_SMOKETREE_3D_LOG, "a", encoding="utf-8") as f:
            f.write(_json.dumps({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "ip": request.client.host if request.client else None,
                "ua": request.headers.get("user-agent", "")[:200],
            }) + "\n")
    except OSError as e:
        logger.warning("smoketree-3d view log write failed: %s", e)
    return FileResponse(_SMOKETREE_3D_FILE, media_type="text/html")


# ── Smoketree 3D layout overrides: aisle numbers + per-bay/level configs ─────
# Written by the viewer's Edit mode; consumed at load. This is the addressing
# layer the WMS location dump will be tagged against (aisle-bay-level-position).
_W3D_OVERRIDES = BASE_DIR / "data" / "warehouse3d" / "layout_overrides.json"


class W3DOverrides(BaseModel):
    aisles: dict = {}   # row_id -> aisle label (e.g. "A03")
    bays: dict = {}     # "<row_id>:<bay>" | "<row_id>:*" | "area:<key>" -> {levels: {1: {type, count}}}
    meta: dict = {}


@app.get("/api/w3d/overrides")
def get_w3d_overrides():
    import json as _json
    if _W3D_OVERRIDES.exists():
        with open(_W3D_OVERRIDES, encoding="utf-8") as f:
            return _json.load(f)
    return {"aisles": {}, "bays": {}, "meta": {}}


@app.post("/api/w3d/overrides")
def save_w3d_overrides(doc: W3DOverrides):
    import json as _json
    import os as _os
    import tempfile as _tempfile
    _W3D_OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
    payload = {"aisles": doc.aisles, "bays": doc.bays,
               "meta": dict(doc.meta, saved=datetime.now().isoformat(timespec="seconds"))}
    fd, tmp = _tempfile.mkstemp(suffix=".json", dir=str(_W3D_OVERRIDES.parent))
    with _os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(payload, f, indent=1)
    _os.replace(tmp, _W3D_OVERRIDES)
    return {"ok": True, "aisles": len(doc.aisles), "bays": len(doc.bays)}


@app.get("/api/smoketree-3d/views")
def smoketree_3d_views():
    """View log for the served 3D model: total hits + per-IP counts + recent opens."""
    import json as _json
    if not _SMOKETREE_3D_LOG.exists():
        return {"total": 0, "by_ip": {}, "recent": []}
    hits = []
    with open(_SMOKETREE_3D_LOG, encoding="utf-8") as f:
        for line in f:
            try:
                hits.append(_json.loads(line))
            except ValueError:
                continue
    by_ip: dict[str, int] = {}
    for h in hits:
        ip = h.get("ip") or "unknown"
        by_ip[ip] = by_ip.get(ip, 0) + 1
    return {"total": len(hits), "by_ip": by_ip, "recent": hits[-20:]}


# ── MRO 3D model: fully parallel to the Smoketree block above ────────────────
# Independent site (net-new prospect concept, not related to Smoketree) —
# separate data dir, routes, and overrides file so neither pipeline can
# affect the other. Served bundle at /mro-3d; edit-mode overrides at
# /api/mro/overrides; view log at /api/mro-3d/views.
_MRO_DIR = BASE_DIR / "data" / "mro"
if _MRO_DIR.exists():
    app.mount("/mro-data", StaticFiles(directory=str(_MRO_DIR)), name="mro-data")

_MRO_3D_FILE = BASE_DIR / "data" / "reports" / "mro_3d.html"
_MRO_3D_LOG = BASE_DIR / "data" / "reports" / "mro_3d_views.jsonl"


@app.get("/mro-3d", include_in_schema=False)
def serve_mro_3d(request: Request):
    import json as _json
    if not _MRO_3D_FILE.exists():
        raise HTTPException(404, "mro_3d.html not found in data/reports/")
    try:
        with open(_MRO_3D_LOG, "a", encoding="utf-8") as f:
            f.write(_json.dumps({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "ip": request.client.host if request.client else None,
                "ua": request.headers.get("user-agent", "")[:200],
            }) + "\n")
    except OSError as e:
        logger.warning("mro-3d view log write failed: %s", e)
    return FileResponse(_MRO_3D_FILE, media_type="text/html")


_MRO_OVERRIDES = BASE_DIR / "data" / "mro" / "layout_overrides.json"


class MROOverrides(BaseModel):
    aisles: dict = {}
    bays: dict = {}
    meta: dict = {}


@app.get("/api/mro/overrides")
def get_mro_overrides():
    import json as _json
    if _MRO_OVERRIDES.exists():
        with open(_MRO_OVERRIDES, encoding="utf-8") as f:
            return _json.load(f)
    return {"aisles": {}, "bays": {}, "meta": {}}


@app.post("/api/mro/overrides")
def save_mro_overrides(doc: MROOverrides):
    import json as _json
    import os as _os
    import tempfile as _tempfile
    _MRO_OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
    payload = {"aisles": doc.aisles, "bays": doc.bays,
               "meta": dict(doc.meta, saved=datetime.now().isoformat(timespec="seconds"))}
    fd, tmp = _tempfile.mkstemp(suffix=".json", dir=str(_MRO_OVERRIDES.parent))
    with _os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(payload, f, indent=1)
    _os.replace(tmp, _MRO_OVERRIDES)
    return {"ok": True, "aisles": len(doc.aisles), "bays": len(doc.bays)}


@app.get("/api/mro-3d/views")
def mro_3d_views():
    """View log for the served MRO 3D model: total hits + per-IP counts + recent opens."""
    import json as _json
    if not _MRO_3D_LOG.exists():
        return {"total": 0, "by_ip": {}, "recent": []}
    hits = []
    with open(_MRO_3D_LOG, encoding="utf-8") as f:
        for line in f:
            try:
                hits.append(_json.loads(line))
            except ValueError:
                continue
    by_ip: dict[str, int] = {}
    for h in hits:
        ip = h.get("ip") or "unknown"
        by_ip[ip] = by_ip.get(ip, 0) + 1
    return {"total": len(hits), "by_ip": by_ip, "recent": hits[-20:]}


# ─────────────────────────────────────────────────────────────────────────────
# INTERNAL HELPERS
# ─────────────────────────────────────────────────────────────────────────────

import threading as _threading

CACHE_KEY              = "dashboard_payload"
CACHE_KEY_JSON         = "dashboard_payload_json"   # pre-serialized bytes for /api/all (sans user_site_history)
CACHE_KEY_USER_HIST    = "user_history_json"        # pre-serialized bytes for /api/user-history
_bg_thread_lock = _threading.Lock()  # guards against multiple background threads
_bg_load_started_at: datetime | None = None       # when the current BG thread acquired the lock
_bg_load_failed_at:  datetime | None = None       # when the last BG load failed (for cooldown)
_BG_LOAD_STALE_MINUTES  = 10   # consider BG thread hung after this many minutes
_BG_LOAD_COOLDOWN_MINUTES = 5  # don't retry after a failure for this many minutes
_unit_forecast_refresh_lock = _threading.Lock()   # one BG refresh at a time for unit-forecast
_inbound_wro_refresh_lock   = _threading.Lock()   # one BG refresh at a time for inbound-wro
_hist_seasonality_refresh_lock = _threading.Lock()  # one BG refresh at a time for hist_inbound + hist_outbound
_accuracy_scheduler_started = False  # guard against duplicate scheduler threads


def _load_unit_forecast_records(data_source: str) -> list:
    """
    Load unit forecast rows for bundling into /api/all payload.
    Tries Analytics DB first; falls back to Excel sheet.
    Called from build_payload_from_source so the result is cached with the payload.
    """
    import pandas as _pd_uf
    try:
        from backend.db import run_analytics_query, load_sql as _ls
        _df = run_analytics_query(_ls("unit_forecast.sql"))
        _df["Date"] = _pd_uf.to_datetime(_df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        for _c in ["Actual_B2B_Units","Forecasted_B2B_Units","Actual_D2C_Units","Forecasted_D2C_Units"]:
            if _c in _df.columns:
                _df[_c] = _pd_uf.to_numeric(_df[_c], errors="coerce").fillna(0)
        _df["Total_Actual_Units"]     = _df["Actual_B2B_Units"]     + _df["Actual_D2C_Units"]
        _df["Total_Forecasted_Units"] = _df["Forecasted_B2B_Units"] + _df["Forecasted_D2C_Units"]
        logger.info("unit-forecast bundled: %d rows from Analytics DB", len(_df))
        # Keep Excel fallback current (non-fatal)
        try:
            from backend.db import upsert_unit_forecast_to_excel
            upsert_unit_forecast_to_excel(_df.copy())
        except Exception as _ue:
            logger.warning("unit-forecast Excel upsert failed (non-fatal): %s", _ue)
        return to_records(_df)
    except Exception as _e:
        logger.warning("unit-forecast live fetch failed — trying Excel: %s", _e)
        try:
            from backend.db import read_sheet_cached as _read_sheet, EXCEL_FILE as _xl
            _df_xl = _read_sheet(_xl, "unit_forecast")
            logger.info("unit-forecast from Excel fallback: %d rows", len(_df_xl))
            return to_records(_df_xl)
        except Exception as _xe:
            logger.warning("unit-forecast Excel fallback failed: %s", _xe)
            return []


def build_payload_from_source(df_universe, df_historical, data_source: str) -> dict:
    """Apply all transformations and return JSON-serialisable payload dict."""
    universe  = clean_universe(df_universe)

    # Sq Ft strategy — CORRECTED:
    #   The DB field Total_Sq_ft (DIM_FCBuildingInformationSnapshot.SuqareFootageTotalBuilding)
    #   is the ENTIRE BUILDING floor area — not ShipBob's portion. For multi-tenant
    #   buildings this is 2–3× larger than ShipBob's actual space.
    #
    #   The authoritative source for ShipBob's usable sq ft is Site_Forecast_Ramp_view.xlsx
    #   (_Data sheet, "Sqft" column). This matches SB_Sq_ft (ShipbobArea) for 80% of sites
    #   and includes sites the DB has zero for (new launches, B2B-only).
    #
    #   Priority chain:
    #     1. Site_Forecast_Ramp_view.xlsx → _Data sheet → "Sqft" column (best source)
    #     2. SB_Sq_ft from live DB (DIM_FCBuildingInformationSnapshot.SuqareFootageShipbobArea)
    #     3. SB_Sq_ft from fallback.xlsx universe sheet
    #     4. Zero (site has no sq ft data anywhere)
    import pandas as _pd
    import re as _re
    from backend.db import EXCEL_FILE

    # Preserve live DB sq ft before any overwrite
    for col in ["Total_Sq_ft", "SB_Sq_ft"]:
        if col in universe.columns:
            universe[col] = _pd.to_numeric(
                universe[col].astype(str).str.replace(",", "", regex=False), errors="coerce"
            ).fillna(0)
        else:
            universe[col] = 0

    # ── Load authoritative sq ft from Site_Forecast_Ramp_view.xlsx ────────
    SITE_FORECAST_EXCEL = Path(__file__).resolve().parent.parent / "data" / "Site_Forecast_Ramp_view.xlsx"
    sf_sqft_lookup: dict[str, float] = {}  # site_code → sqft
    if SITE_FORECAST_EXCEL.exists():
        try:
            from backend.db import read_sheet_cached as _read_sheet
            df_sf = _read_sheet(SITE_FORECAST_EXCEL, "_Data")
            def _extract_code(name):
                m = _re.search(r'\(.*?:\s*([A-Z0-9-]+)\)', str(name))
                return m.group(1).upper().strip() if m else str(name).split()[0].upper().strip()
            df_sf["_code"] = df_sf["Site"].apply(_extract_code)
            df_sf = df_sf.drop_duplicates("_code", keep="first")
            sf_sqft_lookup = dict(zip(df_sf["_code"], _pd.to_numeric(df_sf["Sqft"], errors="coerce").fillna(0)))
            logger.info("Site Forecast sqft loaded: %d sites, total=%.0f",
                        len(sf_sqft_lookup), sum(sf_sqft_lookup.values()))
        except Exception as _sfe:
            logger.warning("Could not load Site_Forecast_Ramp_view sqft: %s", _sfe)

    # ── Build Excel fallback lookup (keyed on first token e.g. "ABE-1") ───
    # Cached — same workbook open as load_excel_fallback (no second xlsx parse).
    from backend.db import read_sheet_cached as _read_sheet
    excel_u = _read_sheet(EXCEL_FILE, "universe")
    sqft_lookup = excel_u[["SiteName", "SB_Sq_ft"]].drop_duplicates("SiteName").copy()
    sqft_lookup["SB_Sq_ft"] = _pd.to_numeric(
        sqft_lookup["SB_Sq_ft"].astype(str).str.replace(",", "", regex=False), errors="coerce"
    ).fillna(0)
    sqft_lookup["_key"] = sqft_lookup["SiteName"].str.split().str[0].str.upper().str.strip()
    sqft_lookup = sqft_lookup.drop_duplicates("_key", keep="first")
    xl_sb_map = dict(zip(sqft_lookup["_key"], sqft_lookup["SB_Sq_ft"]))

    # ── Apply priority chain per site (vectorized — was .apply(axis=1)) ───
    universe["_key"] = universe["SiteName"].str.split().str[0].str.upper().str.strip()
    sf_series = universe["_key"].map(sf_sqft_lookup).fillna(0)
    xl_series = universe["_key"].map(xl_sb_map).fillna(0)
    db_series = _pd.to_numeric(universe["SB_Sq_ft"], errors="coerce").fillna(0)
    # Priority: Site Forecast (>0) → Live DB (>0) → Excel fallback (>0) → 0
    universe["Total_Sq_ft"] = sf_series.where(
        sf_series > 0, db_series.where(db_series > 0, xl_series)
    )
    universe = universe.drop(columns=["_key"])

    live_nonzero = (universe["Total_Sq_ft"] > 0).sum()
    logger.info("Sq Ft final: %d/%d non-zero, sum=%.0f (Site Forecast → SB_Sq_ft → Excel fallback)",
                live_nonzero, len(universe), universe["Total_Sq_ft"].sum())
    enriched  = enrich_historical(df_historical)
    site_week = aggregate_site_week(enriched)

    logger.info("site_week shape: %s, weekstart range: %s to %s",
        site_week.shape,
        site_week["weekstart"].min(),
        site_week["weekstart"].max()
    )
    logger.info("Sample loc_cube_util_pct: %s", site_week["loc_cube_util_pct"].describe().to_dict())
    # Sq Ft diagnostic
    non_zero = (universe["Total_Sq_ft"] > 0).sum() if "Total_Sq_ft" in universe.columns else 0
    total_sqft_sum = universe["Total_Sq_ft"].sum() if "Total_Sq_ft" in universe.columns else 0
    logger.info("Universe Total_Sq_ft after merge: %d/%d non-zero, sum=%.0f", non_zero, len(universe), total_sqft_sum)

    latest  = latest_snapshot(site_week)
    # Delta KPIs: compare latest date to same day 7 days ago
    # e.g. if latest = 2026-03-04 (Tue), compare to 2026-02-25 (Tue)
    all_dates_dt = _pd.to_datetime(sorted(site_week["weekstart"].unique()))
    latest_date  = all_dates_dt.max()
    target_prev  = latest_date - _pd.Timedelta(days=7)
    # Find closest available date to 7 days ago (within ±1 day tolerance)
    available    = _pd.Series(all_dates_dt)
    diffs        = (available - target_prev).abs()
    closest_prev = available[diffs <= _pd.Timedelta(days=1)]
    prev_snap    = []
    if len(closest_prev) > 0:
        prev_date = closest_prev.iloc[diffs[diffs <= _pd.Timedelta(days=1)].argmin()].strftime("%Y-%m-%d")
        logger.info("Delta: latest=%s, prev (same day -7d)=%s", latest_date.strftime("%Y-%m-%d"), prev_date)
        prev_agg  = site_week[site_week["weekstart"] == prev_date]
        prev_cols = [c for c in ["SiteName","weekstart","loc_cube_util_pct","loc_fill_pct","Occ_loc_cube","Total_cube_capacity","Occupied_reachable_locs","Total_reachable_locs"] if c in prev_agg.columns]
        prev_snap = to_records(prev_agg[prev_cols].dropna(subset=["SiteName"]))
    # Compute min_weekstart per site for launch_date fallback
    min_ws = site_week.groupby("SiteName")["weekstart"].min().reset_index()
    min_ws.columns = ["SiteName", "min_weekstart"]
    latest_with_min = latest.merge(min_ws, on="SiteName", how="left")
    merged  = merge_universe(latest_with_min, universe)
    trend   = build_trend(site_week)
    regions = build_region_summary(merged)

    # ── Enrich close dates from Site Forecast Ramp view ───────────────────
    # The DB CloseOrContractEndDate is often missing or stale.
    # Site_Forecast_Ramp_view.xlsx Site Directory has manually maintained close dates.
    # Priority: Site Forecast close date > DB close date
    if SITE_FORECAST_EXCEL.exists():
        try:
            df_dir = _read_sheet(SITE_FORECAST_EXCEL, "Site Directory", header=2)
            df_dir.columns = [str(c).strip() for c in df_dir.columns]
            df_dir = df_dir.dropna(subset=[df_dir.columns[0]]).copy()
            df_dir["_code"] = df_dir.iloc[:, 0].astype(str).str.split("(").str[-1].str.extract(r'([A-Z0-9-]+)')[0].str.upper().str.strip()
            # Fallback: first token of site name
            df_dir["_code"] = df_dir["_code"].fillna(df_dir.iloc[:, 0].astype(str).str.split().str[0].str.upper().str.strip())
            df_dir["_close"] = _pd.to_datetime(df_dir["Close Date"], errors="coerce")
            close_lookup = dict(zip(
                df_dir["_code"].dropna(),
                df_dir.loc[df_dir["_code"].notna(), "_close"]
            ))
            # Vectorized close-date resolution (was .apply(axis=1)):
            # priority: Site Forecast close date > existing CloseOrContractEndDate > None.
            merged["_key"] = merged["SiteName"].str.split().str[0].str.upper().str.strip()
            sf_close_series = _pd.to_datetime(merged["_key"].map(close_lookup), errors="coerce")
            sf_close_str = sf_close_series.dt.strftime("%Y-%m-%d")
            existing = merged.get("CloseOrContractEndDate", _pd.Series([None]*len(merged), index=merged.index))
            existing_str = existing.astype(str).str.split("T").str[0]
            # Treat sentinel strings as missing
            existing_str = existing_str.where(~existing_str.isin(["None", "NaT", "nan", ""]), other=None)
            merged["CloseOrContractEndDate"] = sf_close_str.fillna(existing_str)
            merged = merged.drop(columns=["_key"])
            enriched_count = merged["CloseOrContractEndDate"].notna().sum()
            logger.info("Close dates enriched from Site Forecast: %d/%d sites have close dates",
                        enriched_count, len(merged))
        except Exception as _cde:
            logger.warning("Could not enrich close dates from Site Forecast: %s", _cde)

    return {
        "sites":        to_records(merged),
        "user_site_history": [],  # populated separately by BG user_breakdown query
        "merchant_dim":      [],  # populated separately by BG merchant_dim query
        "prev_sites":   prev_snap,
        "trend":        to_records(trend),
        "regions":      to_records(regions),
        "site_history": to_records(site_week[[
            "weekstart","SiteName","regionname",
            "loc_cube_util_pct","loc_fill_pct","product_cube_pct",
            "Occ_loc_cube","Total_cube_capacity",
            "Occupied_reachable_locs","Total_reachable_locs",
            "dist_SKUs_sum","Outside_map_cube",
            "Occupied_locs_total","Created_locs",
            "reachable_cube_per_unit","nonreachable_cube_per_unit",
            "Reachable_units_stored",
            *( ["units_stored"] if "units_stored" in site_week.columns else [] ),
        ]]),
        "unit_forecast": [],          # populated by background loader; seeded from Excel on startup
        "refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "data_source":  data_source,
    }


def _get_incremental_start_date() -> str:
    """
    Determine the start date for the historical SQL query.
    - If the in-memory cache has a loaded payload: derive max(weekstart) from site_history.
    - Otherwise fall back to 2023-01-01 (full reload — only on cold start).
    The 14-day lookback covers the full daily-resolution window plus a small buffer for late-arriving corrections.
    """
    import pandas as pd
    try:
        cached = cache.get_mem_only(CACHE_KEY)
        if cached:
            hist = cached.get("site_history") or []
            if hist:
                dates = pd.to_datetime(
                    [r["weekstart"] for r in hist if r.get("weekstart")], errors="coerce"
                )
                latest = dates.max()
                if pd.notna(latest):
                    cutoff = max(latest - pd.Timedelta(days=14), pd.Timestamp("2023-01-01"))
                    start = cutoff.strftime("%Y-%m-%d")
                    logger.info("Incremental historical load: start_date=%s (latest cached weekstart=%s)",
                                start, latest.strftime("%Y-%m-%d"))
                    return start
    except Exception as e:
        logger.warning("Could not derive incremental start date from cache (%s) — using 2023-01-01", e)
    return "2023-01-01"


def _background_live_load():
    """Two-stage background load.

    Stage 1 (~30s): universe + user_breakdown + merchant_dim + unit_forecast.
    Builds a payload using Excel historical + fresh live data for everything else
    and immediately flips the badge to LIVE.

    Stage 2 (~2-8 min): slow incremental historical query.
    Upserts fresh rows into Excel, rebuilds payload, updates historical charts.
    Runs while the badge is already green — users see live data during the wait.
    """
    import pandas as pd
    import time as _time
    _sentinel = Path(__file__).parent.parent / "data" / ".last_live_fetch"
    _timing: dict[str, tuple[float, int]] = {}   # query → (seconds, rows)

    def _timed_query(label: str, sql: str) -> "pd.DataFrame":
        t0 = _time.perf_counter()
        df = run_query(sql)
        elapsed = _time.perf_counter() - t0
        _timing[label] = (elapsed, len(df))
        logger.info("TIMING %-30s %6.1fs  %7d rows", label, elapsed, len(df))
        return df

    try:
        logger.info("Background: attempting live DB load (stage 1)...")
        from backend.db import (
            run_query, load_sql, normalise_columns, load_excel_fallback,
            upsert_historical_to_excel, upsert_user_breakdown_to_excel,
            upsert_merchant_dim_to_excel, upsert_inbound_wro_to_excel,
        )

        # ── Stage 1: fast queries ────────────────────────────────────────────────
        df_universe = _timed_query("universe.sql", load_sql("universe.sql"))

        # Load Excel historical for the stage-1 payload (historical chart data)
        _, df_hist_xl, df_user_xl, df_merch_excel = load_excel_fallback()
        df_uni_s1, df_hist_s1 = normalise_columns(df_universe.copy(), df_hist_xl)
        payload = build_payload_from_source(df_uni_s1, df_hist_s1, "live")
        logger.info("BG stage-1 base payload built (historical from Excel, %d rows)", len(df_hist_s1))

        # User breakdown (last 14 days) — skip if refreshed within stale window
        if _is_sheet_stale("user_breakdown", _USER_BREAKDOWN_STALE_HOURS):
            try:
                df_user = _timed_query("user_breakdown.sql", load_sql("user_breakdown.sql"))
                df_user["weekstart"] = pd.to_datetime(df_user["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")
                payload["user_site_history"] = to_records(df_user)
                upsert_user_breakdown_to_excel(df_user.copy())
                _mark_sheet_refreshed("user_breakdown")
            except Exception as ue:
                logger.warning("BG user breakdown failed — using Excel: %s", ue)
                payload["user_site_history"] = (
                    to_records(df_user_xl) if df_user_xl is not None and not df_user_xl.empty else []
                )
        else:
            logger.info("BG user_breakdown: still fresh — using Excel cache (skip Synapse)")
            payload["user_site_history"] = (
                to_records(df_user_xl) if df_user_xl is not None and not df_user_xl.empty else []
            )

        # Merchant dim — skip if refreshed within stale window
        if _is_sheet_stale("merchant_dim", _MERCHANT_DIM_STALE_HOURS):
            try:
                df_merch = _timed_query("merchant_dim.sql", load_sql("merchant_dim.sql"))
                df_merch["UserId"] = pd.to_numeric(df_merch["UserId"], errors="coerce").astype("Int64")
                df_merch["Min_snapdate"] = pd.to_datetime(df_merch["Min_snapdate"], errors="coerce").dt.strftime("%Y-%m-%d")
                payload["merchant_dim"] = to_records(df_merch)
                upsert_merchant_dim_to_excel(df_merch.copy())
                _mark_sheet_refreshed("merchant_dim")
            except Exception as me:
                logger.warning("BG merchant dim failed (non-fatal): %s", me)
                payload["merchant_dim"] = []
        else:
            logger.info("BG merchant_dim: still fresh — using Excel cache (skip Synapse)")
            payload["merchant_dim"] = (
                to_records(df_merch_excel) if df_merch_excel is not None and not df_merch_excel.empty else []
            )

        # Unit forecast (Analytics DB)
        try:
            t0 = _time.perf_counter()
            payload["unit_forecast"] = _load_unit_forecast_records("live")
            elapsed = _time.perf_counter() - t0
            _timing["unit_forecast.sql (Analytics DB)"] = (elapsed, len(payload["unit_forecast"]))
            logger.info("TIMING %-30s %6.1fs  %7d rows", "unit_forecast.sql (Analytics DB)", elapsed, len(payload["unit_forecast"]))
        except Exception as ufe:
            logger.warning("BG unit-forecast failed (non-fatal): %s", ufe)
            try:
                _df_xl2 = pd.read_excel(
                    Path(__file__).parent.parent / "data" / "fallback.xlsx",
                    sheet_name="unit_forecast",
                )
                payload["unit_forecast"] = to_records(_df_xl2)
            except Exception:
                payload["unit_forecast"] = []

        # ── Stage 1 done: universe + fast queries live, historical still Excel ──
        # Use "partial_live" so the badge shows LOADING until historical arrives.
        payload["data_source"] = "partial_live"
        cache.set(CACHE_KEY, payload)
        cache.invalidate(CACHE_KEY_JSON)
        cache.invalidate(CACHE_KEY_USER_HIST)
        cache.invalidate(CACHE_KEY_USER_HIST + "_gz")
        logger.info("Background: stage 1 complete — universe/forecasts live, fetching historical...")

        # ── Stage 2: slow incremental historical query ────────────────────────────
        start_date = _get_incremental_start_date()
        hist_sql = load_sql("historical.sql").replace("{start_date}", start_date)
        logger.info("BG stage-2: fetching historical from %s…", start_date)
        df_historical = _timed_query(f"historical.sql (from {start_date})", hist_sql)

        upsert_historical_to_excel(df_historical.copy())
        cache.invalidate(CACHE_KEY_JSON)
        cache.invalidate(CACHE_KEY_USER_HIST)
        cache.invalidate(CACHE_KEY_USER_HIST + "_gz")

        # Reload full history from Excel and rebuild — carry fast-query results forward
        _, df_hist_full, _, _ = load_excel_fallback()
        df_uni_s2, df_hist_full = normalise_columns(df_universe.copy(), df_hist_full)
        payload2 = build_payload_from_source(df_uni_s2, df_hist_full, "live")
        payload2["user_site_history"] = payload.get("user_site_history", [])
        payload2["merchant_dim"]      = payload.get("merchant_dim", [])
        payload2["unit_forecast"]     = payload.get("unit_forecast", [])
        cache.set(CACHE_KEY, payload2)
        cache.invalidate(CACHE_KEY_JSON)
        cache.invalidate(CACHE_KEY_USER_HIST)
        cache.invalidate(CACHE_KEY_USER_HIST + "_gz")
        # Only write sentinel after historical is confirmed live
        _sentinel.write_text(datetime.now(timezone.utc).isoformat())
        logger.info("Background: stage 2 complete — historical live, badge now LIVE.")

        # ── Inbound WRO (after historical so Synapse isn't double-loaded) ─────────
        # Respect the same 4h stale window used by the per-endpoint refresh.
        if _inbound_wro_refresh_lock.acquire(blocking=False):
            try:
                if _is_sheet_stale("inbound_wro", _INBOUND_WRO_STALE_HOURS):
                    df_wro = _timed_query("inbound_wro.sql", load_sql("inbound_wro.sql"))
                    df_wro["Date"] = pd.to_datetime(df_wro["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
                    upsert_inbound_wro_to_excel(df_wro)
                    _mark_sheet_refreshed("inbound_wro")
                else:
                    logger.info("BG inbound-wro: still fresh — skipping Synapse query")
            except Exception as wro_e:
                logger.warning("BG inbound-wro failed (non-fatal): %s", wro_e)
            finally:
                _inbound_wro_refresh_lock.release()
        else:
            logger.info("BG inbound-wro skipped — per-endpoint refresh already running")

        # ── Print summary timing table ────────────────────────────────────────────
        if _timing:
            logger.info("=" * 65)
            logger.info("REFRESH TIMING SUMMARY")
            logger.info("%-38s %8s %10s", "Query", "Seconds", "Rows")
            logger.info("-" * 65)
            for label, (secs, rows) in _timing.items():
                logger.info("%-38s %8.1f %10d", label, secs, rows)
            total = sum(s for s, _ in _timing.values())
            logger.info("-" * 65)
            logger.info("%-38s %8.1f", "TOTAL", total)
            logger.info("=" * 65)

        logger.info("Background: live DB load fully complete.")
    except Exception as e:
        global _bg_load_failed_at
        _bg_load_failed_at = datetime.now(timezone.utc)
        logger.warning("Background: live DB load failed — keeping Excel cache. (%s)", e)
    finally:
        _bg_thread_lock.release()


def _recent_live_fetch_minutes() -> float | None:
    """Return minutes since the last successful live fetch, or None if unknown."""
    sentinel = Path(__file__).parent.parent / "data" / ".last_live_fetch"
    try:
        if sentinel.exists():
            ts = datetime.fromisoformat(sentinel.read_text().strip())
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - ts).total_seconds() / 60
    except Exception:
        pass
    return None


def build_payload() -> dict:
    """
    Load data (live DB or Excel fallback), apply all transformations, and return
    the complete dashboard payload as a JSON-serialisable dict.
    """
    # Load raw data — tries Excel only (fast startup)
    from backend.db import load_excel_fallback, normalise_columns
    df_universe, df_historical, df_user_excel, df_merch_excel = load_excel_fallback()
    df_universe, df_historical = normalise_columns(df_universe, df_historical)
    # If the Excel was populated by a live fetch within the cache TTL, mark it as
    # "live" so the badge doesn't flash red on every server restart.
    _live_age = _recent_live_fetch_minutes()
    _startup_source = (
        "live"
        if (_live_age is not None and _live_age < settings.cache_ttl_minutes)
        else "excel"
    )
    if _startup_source == "live":
        logger.info("Startup: Excel data is %.1f min old (last live fetch) — marking as live", _live_age)
    payload = build_payload_from_source(df_universe, df_historical, _startup_source)
    if df_user_excel is not None and not df_user_excel.empty:
        payload["user_site_history"] = to_records(df_user_excel)
        logger.info("Loaded user_breakdown from Excel: %d rows", len(df_user_excel))
    if df_merch_excel is not None and not df_merch_excel.empty:
        payload["merchant_dim"] = to_records(df_merch_excel)
        logger.info("Loaded merchant_dim from Excel: %d rows", len(df_merch_excel))
    # Seed unit_forecast on startup:
    # 1. Try Excel sheet first (fast — no DB hit on subsequent restarts)
    # 2. If sheet missing or empty, fetch from Analytics DB and write to Excel
    #    so every future restart uses the cached sheet
    import pandas as _pd_uf3
    from backend.db import read_sheet_cached as _read_sheet_uf, EXCEL_FILE as _xl3
    _df_uf3 = _pd_uf3.DataFrame()
    try:
        _df_uf3 = _read_sheet_uf(_xl3, "unit_forecast")
        # Validate that the sheet has FUTURE rows — stale Excel has only past dates
        if not _df_uf3.empty and "Date" in _df_uf3.columns:
            _df_uf3["Date"] = _pd_uf3.to_datetime(_df_uf3["Date"], errors="coerce")
            _future_uf3 = _df_uf3[_df_uf3["Date"] >= _pd_uf3.Timestamp.now().normalize()]
            if len(_future_uf3) < 10:
                logger.info("unit-forecast Excel has only %d future rows — treating as stale, re-fetching", len(_future_uf3))
                raise ValueError(f"only {len(_future_uf3)} future rows — stale")
            _df_uf3["Date"] = _df_uf3["Date"].dt.strftime("%Y-%m-%d")
            payload["unit_forecast"] = to_records(_df_uf3)
            logger.info("unit-forecast seeded from Excel on startup: %d rows (%d future)", len(_df_uf3), len(_future_uf3))
        else:
            raise ValueError("empty or no Date column")
    except Exception as _ufe3:
        logger.info("unit-forecast Excel sheet missing/empty — fetching from Analytics DB: %s", _ufe3)
        try:
            from backend.db import run_analytics_query, load_sql as _ls3, upsert_unit_forecast_to_excel
            _df_uf3 = run_analytics_query(_ls3("unit_forecast.sql"))
            _df_uf3["Date"] = _pd_uf3.to_datetime(_df_uf3["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
            for _c3 in ["Actual_B2B_Units","Forecasted_B2B_Units","Actual_D2C_Units","Forecasted_D2C_Units"]:
                if _c3 in _df_uf3.columns:
                    _df_uf3[_c3] = _pd_uf3.to_numeric(_df_uf3[_c3], errors="coerce").fillna(0)
            _df_uf3["Total_Actual_Units"]     = _df_uf3.get("Actual_B2B_Units", 0)     + _df_uf3.get("Actual_D2C_Units", 0)
            _df_uf3["Total_Forecasted_Units"] = _df_uf3.get("Forecasted_B2B_Units", 0) + _df_uf3.get("Forecasted_D2C_Units", 0)
            payload["unit_forecast"] = to_records(_df_uf3)
            logger.info("unit-forecast: %d rows from Analytics DB (first-run seed)", len(_df_uf3))
            # Write to Excel so next startup uses cache
            try:
                upsert_unit_forecast_to_excel(_df_uf3.copy())
                logger.info("unit-forecast Excel seeded.")
            except Exception as _uxe3:
                logger.warning("unit-forecast Excel seed write failed (non-fatal): %s", _uxe3)
        except Exception as _dbe3:
            logger.warning("unit-forecast Analytics DB fetch failed: %s", _dbe3)
            payload["unit_forecast"] = []
    return payload


def _filter_launches(launches: list) -> list:
    """
    Suppress 2027+ launches unless we are within 4 months (≈120 days) of 2027-01-01.
    This keeps the FTS table and planning projections focused on near-term openings.
    """
    from datetime import date as _d
    today = _d.today()
    show_2027 = (_d(2027, 1, 1) - today).days <= 120
    out = []
    for lc in launches:
        od = str(lc.get("open_date") or "")[:10]
        if od >= "2027-01-01" and not show_2027:
            continue
        out.append(lc)
    return out


def get_site_forecast() -> dict:
    """Load the site forecast JSON (pre-processed from Excel)."""
    import json
    from pathlib import Path
    forecast_path = Path(__file__).parent.parent / "data" / "site_forecast.json"
    if forecast_path.exists():
        with open(forecast_path) as f:
            return json.load(f)
    return {"sqft_timeline": [], "launches": []}


def _start_bg_load_if_needed(data_source: str, force: bool = False):
    """Kick off the background live-DB thread if data is still from Excel.

    If force=True (called from /api/refresh) and the existing lock has been
    held longer than _BG_LOAD_STALE_MINUTES, treat the thread as hung, release
    the lock, and start a fresh one.
    """
    global _bg_load_started_at, _bg_load_failed_at
    if data_source != "excel" and not force:
        return
    if force:
        _bg_load_failed_at = None  # manual refresh clears the cooldown
    # Cooldown: don't hammer the DB (and trigger repeated auth popups) after a failure
    if not force and _bg_load_failed_at is not None:
        cooldown_remaining = _BG_LOAD_COOLDOWN_MINUTES * 60 - (
            datetime.now(timezone.utc) - _bg_load_failed_at).total_seconds()
        if cooldown_remaining > 0:
            return  # still in cooldown — wait before retrying
    # Stale-thread detection: if the lock is held and it's been too long, force-release.
    if _bg_thread_lock.locked():
        if force and _bg_load_started_at is not None:
            age_min = (datetime.now(timezone.utc) - _bg_load_started_at).total_seconds() / 60
            if age_min >= _BG_LOAD_STALE_MINUTES:
                logger.warning(
                    "BG load thread appears hung (%.1f min). Force-releasing lock and restarting.",
                    age_min,
                )
                try:
                    _bg_thread_lock.release()
                except RuntimeError:
                    pass  # already released by the thread somehow
            else:
                logger.info("BG load already running (%.1f min elapsed) — skipping restart.", age_min)
                return
        else:
            return  # another thread is running and not stale yet
    if not _bg_thread_lock.acquire(blocking=False):
        return
    _bg_load_started_at = datetime.now(timezone.utc)
    t = _threading.Thread(target=_background_live_load, daemon=True)
    t.start()
    logger.info("Background live DB load thread started.")


def get_payload() -> dict:
    """Return cached payload or build a fresh one. Kicks off background live load if on Excel."""
    cached = cache.get(CACHE_KEY)
    if cached:
        # If the payload came from disk cache (previous session) but isn't yet in
        # memory, it may still carry data_source='live' from last run. Reset to
        # 'excel' so the frontend badge shows NOT LIVE until the BG load confirms it.
        if cached.get("data_source") == "live" and cache.get_mem_only(CACHE_KEY) is None:
            cached = {**cached, "data_source": "excel"}
        _start_bg_load_if_needed(cached.get("data_source", ""))
        return cached
    payload = build_payload()
    cache.set(CACHE_KEY, payload)
    cache.invalidate(CACHE_KEY_JSON)
    _start_bg_load_if_needed(payload.get("data_source", ""))
    return payload


# ─────────────────────────────────────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# FORECAST ACCURACY SCHEDULER
# ─────────────────────────────────────────────────────────────────────────────

def _run_accuracy_snapshot():
    """
    Daily accuracy job — runs at 06:00 local time.
    Waits for live DB payload to be available, then snapshots and reconciles.
    Uses simple threading.Timer loop — no external scheduler dependency.
    """
    import time
    from datetime import datetime, time as dtime, timedelta as _td

    logger.info("forecast_accuracy scheduler: started")
    while True:
        try:
            now = datetime.now()
            # Target: 06:00 today (or tomorrow if already past)
            target = datetime.combine(now.date(), dtime(6, 0))
            if now >= target:
                target = datetime.combine(
                    now.date() + _td(days=1), dtime(6, 0)
                )
            sleep_secs = (target - now).total_seconds()
            logger.info("forecast_accuracy: next snapshot at %s (%.0fs away)", target.strftime("%Y-%m-%d %H:%M"), sleep_secs)
            time.sleep(sleep_secs)

            # Wait for a live payload to be available (max 30 min after wake)
            payload = None
            for _ in range(360):  # 360 × 5s = 30 min
                try:
                    payload = get_payload()
                except Exception:
                    pass
                if payload and payload.get("data_source") == "live":
                    break
                time.sleep(5)

            if not payload:
                logger.warning("forecast_accuracy: no payload available — skipping today")
                continue

            snap_count = snapshot_forecasts(payload)
            rec_count  = reconcile_actuals(payload)
            logger.info(
                "forecast_accuracy: daily job complete — %d snapshots, %d reconciled",
                snap_count, rec_count
            )
        except Exception as e:
            logger.error("forecast_accuracy scheduler error: %s", e, exc_info=True)
            time.sleep(300)  # back off 5 min on error



@app.get("/api/accuracy/snapshot", tags=["accuracy"])
async def trigger_accuracy_snapshot():
    """Manually trigger a forecast accuracy snapshot (for testing)."""
    try:
        payload = get_payload()
        snap_count = snapshot_forecasts(payload)
        rec_count  = reconcile_actuals(payload)
        return {"status": "ok", "snapshots": snap_count, "reconciled": rec_count}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/accuracy/backfill", tags=["accuracy"])
async def trigger_accuracy_backfill(weeks_back: int = 16):
    """
    Retroactively compute forecast accuracy from existing SITE_HISTORY.
    Runs regression for each past weekly snapshot date (no lookahead),
    projects D+7/D+14/D+30, reconciles against known actuals, and writes
    to accuracy.xlsx immediately. Safe to call multiple times (idempotent).
    weeks_back: how many weeks of history to process (default 16 ≈ 4 months).
    """
    try:
        payload = get_payload()
        result  = backfill_accuracy(payload, weeks_back=min(weeks_back, 104))
        return {"status": "ok", **result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/accuracy/data", tags=["accuracy"])
async def get_accuracy_data():
    """Return accuracy actuals + summary for the frontend."""
    import pandas as pd
    from backend.forecast_accuracy import ACCURACY_FILE
    if not ACCURACY_FILE.exists():
        return {"actuals": [], "summary": []}
    try:
        actuals = pd.read_excel(ACCURACY_FILE, sheet_name="actuals").fillna("").to_dict("records")
        summary = pd.read_excel(ACCURACY_FILE, sheet_name="summary").fillna("").to_dict("records")
        return {"actuals": actuals, "summary": summary}
    except Exception as e:
        logger.warning("accuracy data read error: %s", e)
        return {"actuals": [], "summary": []}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Serve the favicon to suppress 404s."""
    return FileResponse(str(FRONTEND_DIR / "favicon.ico"))


@app.get("/")
def serve_dashboard():
    """Serve the dashboard HTML."""
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/api/sites")
def get_sites():
    """
    Latest snapshot per site, merged with Universe of Capacity.
    Includes all utilisation metrics and site metadata.
    """
    try:
        payload = get_payload()
        return {"data": payload["sites"], "refreshed_at": payload["refreshed_at"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/trend")
def get_trend():
    """
    Weekly median utilisation metrics per region.
    Used for the trend line chart (Jan 2023 – present).
    """
    try:
        payload = get_payload()
        return {"data": payload["trend"], "refreshed_at": payload["refreshed_at"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/regions")
def get_regions():
    """
    Region-level summary: median cube util, loc fill, sq ft, site count.
    """
    try:
        payload = get_payload()
        return {"data": payload["regions"], "refreshed_at": payload["refreshed_at"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/all")
def get_all():
    """
    Main dashboard payload. Excludes user_site_history (the heavy per-merchant
    grain) — the frontend lazy-fetches it from /api/user-history after the
    dashboard renders, so initial paint is fast.
    """
    import time as _time
    try:
        t0 = _time.perf_counter()
        payload = get_payload()
        t1 = _time.perf_counter()

        age = cache.age_seconds(CACHE_KEY)

        # Re-use pre-serialized JSON bytes if the payload hasn't changed.
        # Without this cache, repeated /api/all calls re-dump the full payload
        # (~30s on the cold path); with it, repeats are <100ms.
        cached_json: bytes | None = cache.get_mem_only(CACHE_KEY_JSON)
        t2 = _time.perf_counter()
        if cached_json is None:
            try:
                from backend.db import get_excel_diagnostics
                xl_diag = get_excel_diagnostics()
            except Exception:
                xl_diag = None
            import json as _json
            # Strip user_site_history — served separately by /api/user-history.
            slim = {k: v for k, v in payload.items() if k != "user_site_history"}
            body = _json.dumps(
                {**slim, "user_site_history": [], "cache_age_seconds": age, "excel_diagnostics": xl_diag},
                default=str,
            ).encode()
            t3 = _time.perf_counter()
            cache.set_mem_only(CACHE_KEY_JSON, body)
            cached_json = body
            logger.info("/api/all TIMING get_payload=%.2fs mem_get=%.2fs json_dump=%.2fs (CACHE MISS, %d bytes)",
                        t1-t0, t2-t1, t3-t2, len(body))
        else:
            logger.info("/api/all TIMING get_payload=%.2fs mem_get=%.2fs (CACHE HIT, %d bytes)",
                        t1-t0, t2-t1, len(cached_json))

        return Response(content=cached_json, media_type="application/json")
    except Exception as e:
        logger.error("ERROR in /api/all:\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/user-history")
def get_user_history(request: Request):
    """
    Per-merchant inventory grain (UserId × Site × Date × TypeId), last 14 days.
    Split out of /api/all because it dominates the payload size — the frontend
    lazy-fetches this after the main dashboard hydrates so initial paint stays
    fast even on slow networks.

    Pre-compresses the response body once and caches the gzipped bytes.
    GZipMiddleware would otherwise re-compress 200+ MB on every request
    (~5s warm). With pre-compression, warm hits drop to ~0.5s. Falls back
    to raw bytes if the client's Accept-Encoding doesn't include gzip.
    """
    try:
        accept_enc = request.headers.get("accept-encoding", "")
        wants_gzip = "gzip" in accept_enc.lower()

        cached_gz: bytes | None  = cache.get_mem_only(CACHE_KEY_USER_HIST + "_gz")
        cached_raw: bytes | None = cache.get_mem_only(CACHE_KEY_USER_HIST)

        if cached_gz is None and (cached_raw is None or wants_gzip):
            # Either no cache at all, or no gzip cache and the client wants gzip → build both.
            if cached_raw is None:
                payload = get_payload()
                import json as _json
                cached_raw = _json.dumps(
                    {"user_site_history": payload.get("user_site_history", [])},
                    default=str,
                ).encode()
                cache.set_mem_only(CACHE_KEY_USER_HIST, cached_raw)
            if wants_gzip:
                import gzip as _gzip
                cached_gz = _gzip.compress(cached_raw, compresslevel=6)
                cache.set_mem_only(CACHE_KEY_USER_HIST + "_gz", cached_gz)
            logger.info("/api/user-history CACHE MISS (raw=%d gz=%s bytes)",
                        len(cached_raw), len(cached_gz) if cached_gz else "—")

        if wants_gzip and cached_gz is not None:
            return Response(
                content=cached_gz,
                media_type="application/json",
                headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
            )
        return Response(content=cached_raw or b'{"user_site_history": []}', media_type="application/json")
    except Exception as e:
        logger.error("ERROR in /api/user-history:\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/refresh")
def refresh():
    """
    Force a cache bust and kick off a live DB reload.
    Invalidates the Excel-backed cache and immediately starts the background
    live-DB thread so fresh SQL results replace the Excel fallback.
    """
    try:
        cache.invalidate(CACHE_KEY)
        cache.invalidate(CACHE_KEY_JSON)
        cache.invalidate(CACHE_KEY_USER_HIST)
        cache.invalidate(CACHE_KEY_USER_HIST + "_gz")
        payload = build_payload()
        cache.set(CACHE_KEY, payload)
        # Kick off the background live-DB thread (force=True so a hung thread
        # older than _BG_LOAD_STALE_MINUTES is restarted rather than silently skipped).
        was_loading = _bg_thread_lock.locked()
        _start_bg_load_if_needed("excel", force=True)
        still_loading = _bg_thread_lock.locked()
        if was_loading and still_loading:
            age_min = (
                (datetime.now(timezone.utc) - _bg_load_started_at).total_seconds() / 60
                if _bg_load_started_at else 0
            )
            note = f"BG load already running ({age_min:.1f} min elapsed) — not stale yet, wait or try again later"
        else:
            note = "Live DB load triggered in background — poll /api/health for data_source=live"
        return {
            "status": "refreshing",
            "sites":   len(payload["sites"]),
            "refreshed_at": payload["refreshed_at"],
            "data_source": payload.get("data_source"),
            "bg_loading": still_loading,
            "note": note,
        }
    except Exception as e:
        logger.error("ERROR in /api/refresh:\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/site-forecast")
async def api_site_forecast():
    """Return pre-processed site forecast data (sq ft timeline + launch list)."""
    return get_site_forecast()


@app.get("/api/admin/site-plan")
async def admin_list_site_plan():
    """Return all rows from Site Plan.xlsx as JSON for the admin editor."""
    try:
        from backend.db import _parse_site_plan
        rows = _parse_site_plan()
        return {"sites": rows, "count": len(rows)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class _SitePlanPatch(BaseModel):
    site_name:             str
    sqft:                  int | None = None
    cuft:                  int | None = None
    open_date:             str | None = None
    close_date:            str | None = None
    contractual_end_date:  str | None = None
    launch_contract_date:  str | None = None
    notes:                 str | None = None
    location_type:         str | None = None
    region:                str | None = None
    airport_code:          str | None = None
    fc_id:                 int | None = None
    is_virtual:            bool | None = None
    is_ftz:                bool | None = None
    is_merchant_specific:  bool | None = None
    is_closed:             bool | None = None


@app.post("/api/admin/site-plan/update")
async def admin_update_site_plan(body: _SitePlanPatch):
    """
    Update one site row in Site Plan.xlsx and rebuild site_forecast.json.
    Only fields explicitly set (non-null) are written.
    """
    try:
        from backend.db import update_site_plan_row, build_site_forecast_from_plan
        patch = body.model_dump()
        site  = patch.pop("site_name")
        # Only pass fields that were explicitly provided (not None default).
        # Empty string "" is valid: it means "clear this field" (e.g. clear a date).
        # False is valid: it means "uncheck" (e.g. is_closed=False).
        fields = {k: v for k, v in patch.items() if v is not None}
        # is_closed=False is a valid explicit value — re-include it
        if body.is_closed is not None:
            fields["is_closed"] = body.is_closed
        # Date fields: "" means "clear the date in Excel" — pass through
        for df in ("open_date", "close_date", "contractual_end_date", "launch_contract_date"):
            val = patch.get(df)
            if val == "":
                fields[df] = ""

        ok = update_site_plan_row(site, fields)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Site '{site}' not found in Site Plan.xlsx")

        summary = build_site_forecast_from_plan()
        return {
            "status":   "ok",
            "site":     site,
            "fields":   list(fields.keys()),
            "rebuilt":  {
                "launches":      len(summary.get("launches", [])),
                "closing_2026":  len(summary.get("closing_2026", [])),
                "closing_2027":  len(summary.get("closing_2027", [])),
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("admin/site-plan/update error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/rebuild-site-forecast")
async def api_rebuild_site_forecast():
    """Rebuild site_forecast.json from Site Plan.xlsx and return the new data."""
    try:
        from backend.db import build_site_forecast_from_plan
        data = build_site_forecast_from_plan()
        return {"status": "ok", "launches": len(data.get("launches", [])),
                "closing_2026": len(data.get("closing_2026", [])),
                "closing_2027": len(data.get("closing_2027", []))}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/site-directory")
async def api_site_directory():
    """
    Return the full site directory from Site Plan.xlsx.
    Includes status (Existing / New Launch / To be Closed / Closed),
    open/close dates, airport codes, and notes.
    """
    try:
        from backend.db import load_site_directory
        return {"sites": load_site_directory()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/health")
def health():
    """Quick liveness check — confirms API is up, cache status, and data source."""
    age = cache.age_seconds(CACHE_KEY)
    cached = cache.get(CACHE_KEY)
    return {
        "status":            "ok",
        "cache_loaded":      age is not None,
        "cache_age_seconds": age,
        "data_source":       cached.get("data_source") if cached else None,
        "bg_loading":        _bg_thread_lock.locked(),
        "bg_load_age_min":   round(
            (datetime.now(timezone.utc) - _bg_load_started_at).total_seconds() / 60, 1
        ) if (_bg_thread_lock.locked() and _bg_load_started_at) else None,
    }


@app.get("/api/excel-diagnostics")
def excel_diagnostics():
    """
    Returns per-sheet freshness diagnostics for fallback.xlsx.
    Shows latest date, row count, and staleness status for every sheet.
    Used by the frontend Data Freshness panel to verify upserts are working.
    """
    try:
        from backend.db import get_excel_diagnostics
        return get_excel_diagnostics()
    except Exception as e:
        logger.error("excel-diagnostics error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/unit-forecast")
def get_unit_forecast():
    """
    B2B + D2C actual vs forecasted units per merchant per FC per date.
    Excel-first: serves cached Excel immediately on every page load.
    Re-queries Analytics DB in background only when Excel is older than
    _UNIT_FORECAST_STALE_HOURS (default 12h) — avoids hitting DB on every refresh.
    """
    import threading
    import pandas as pd
    from backend.db import load_sql, upsert_unit_forecast_to_excel

    xl = Path(__file__).parent.parent / "data" / "fallback.xlsx"

    def _bg_refresh():
        try:
            from backend.db import run_analytics_query
            sql = load_sql("unit_forecast.sql")
            df  = run_analytics_query(sql)
            df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
            for col in ["Actual_B2B_Units", "Forecasted_B2B_Units",
                        "Actual_D2C_Units",  "Forecasted_D2C_Units"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
            df["Total_Actual_Units"]     = df["Actual_B2B_Units"]     + df["Actual_D2C_Units"]
            df["Total_Forecasted_Units"] = df["Forecasted_B2B_Units"] + df["Forecasted_D2C_Units"]
            upsert_unit_forecast_to_excel(df.copy())
            _mark_sheet_refreshed("unit_forecast")
            logger.info("unit-forecast BG refresh: %d rows written to Excel", len(df))
        except Exception as bg_e:
            logger.warning("unit-forecast BG refresh failed (non-fatal): %s", bg_e)
        finally:
            _unit_forecast_refresh_lock.release()

    # Always try Excel first — fast, no DB cost
    try:
        df_xl = pd.read_excel(xl, sheet_name="unit_forecast")
        if not df_xl.empty:
            # If stale, kick off a background refresh but still return Excel now.
            # Lock prevents duplicate refreshes when multiple requests arrive simultaneously.
            if _is_sheet_stale("unit_forecast", _UNIT_FORECAST_STALE_HOURS):
                if _unit_forecast_refresh_lock.acquire(blocking=False):
                    logger.info("unit-forecast: Excel is stale — background refresh triggered")
                    threading.Thread(target=_bg_refresh, daemon=True).start()
                else:
                    logger.debug("unit-forecast: BG refresh already running, skipping duplicate")
            else:
                logger.info("unit-forecast: %d rows from Excel cache (fresh)", len(df_xl))
            return {
                "data":         to_records(df_xl),
                "rows":         len(df_xl),
                "refreshed_at": datetime.fromtimestamp(xl.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "source":       "excel_cache",
            }
    except Exception:
        pass  # Excel missing or unreadable — fall through to live query

    # No Excel yet — query live and write it (first-run only)
    try:
        from backend.db import run_analytics_query
        sql = load_sql("unit_forecast.sql")
        df  = run_analytics_query(sql)
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ["Actual_B2B_Units", "Forecasted_B2B_Units",
                    "Actual_D2C_Units",  "Forecasted_D2C_Units"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        df["Total_Actual_Units"]     = df["Actual_B2B_Units"]     + df["Actual_D2C_Units"]
        df["Total_Forecasted_Units"] = df["Forecasted_B2B_Units"] + df["Forecasted_D2C_Units"]
        logger.info("unit-forecast: %d rows from Analytics DB (first-run seed)", len(df))
        try:
            upsert_unit_forecast_to_excel(df.copy())
            logger.info("unit-forecast Excel seeded.")
        except Exception as uxe:
            logger.warning("unit-forecast Excel seed failed: %s", uxe)
        return {
            "data":         to_records(df),
            "rows":         len(df),
            "refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source":       "live_db_seed",
        }
    except Exception as e:
        logger.error("ERROR in /api/unit-forecast:\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────────────────────────────────────
# INBOUND WRO FORECAST ENDPOINT
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/inbound-wro")
def get_inbound_wro():
    """
    Open WRO inbound forecast — expected arrivals with cube per unit.
    Excel-first: serves cached Excel immediately on every page load.
    Re-queries Synapse DB in background only when Excel is older than
    _INBOUND_WRO_STALE_HOURS (default 4h) — WROs change more frequently.
    """
    import threading
    import pandas as pd
    from backend.db import load_sql, upsert_inbound_wro_to_excel, load_inbound_wro_from_excel

    xl = Path(__file__).parent.parent / "data" / "fallback.xlsx"

    def _bg_refresh():
        try:
            from backend.db import run_query
            sql = load_sql("inbound_wro.sql")
            df  = run_query(sql)
            df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
            for col in ["Inbound_SKUs", "Inbound_Units", "Inbound_Cube"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
            upsert_inbound_wro_to_excel(df.copy())
            _mark_sheet_refreshed("inbound_wro")
            logger.info("inbound-wro BG refresh: %d rows written to Excel", len(df))
        except Exception as bg_e:
            logger.warning("inbound-wro BG refresh failed (non-fatal): %s", bg_e)
        finally:
            _inbound_wro_refresh_lock.release()

    # Always try Excel first
    try:
        df_xl = load_inbound_wro_from_excel()
        if not df_xl.empty:
            # Lock prevents duplicate refreshes when multiple requests arrive simultaneously.
            if _is_sheet_stale("inbound_wro", _INBOUND_WRO_STALE_HOURS):
                if _inbound_wro_refresh_lock.acquire(blocking=False):
                    logger.info("inbound-wro: Excel is stale — background refresh triggered")
                    threading.Thread(target=_bg_refresh, daemon=True).start()
                else:
                    logger.debug("inbound-wro: BG refresh already running, skipping duplicate")
            else:
                logger.info("inbound-wro: %d rows from Excel cache (fresh)", len(df_xl))
            return {
                "data":         to_records(df_xl),
                "rows":         len(df_xl),
                "refreshed_at": datetime.fromtimestamp(xl.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "source":       "excel_cache",
            }
    except Exception:
        pass

    # No Excel yet — query live and seed it
    try:
        from backend.db import run_query
        sql = load_sql("inbound_wro.sql")
        df  = run_query(sql)
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ["Inbound_SKUs", "Inbound_Units", "Inbound_Cube"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        logger.info("inbound-wro: %d rows from main DB (first-run seed)", len(df))
        try:
            upsert_inbound_wro_to_excel(df.copy())
            logger.info("inbound-wro Excel seeded.")
        except Exception as uxe:
            logger.warning("inbound-wro Excel seed failed: %s", uxe)
        return {
            "data":         to_records(df),
            "rows":         len(df),
            "refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source":       "live_db_seed",
        }
    except Exception as e:
        logger.warning("inbound-wro live DB failed (%s) — trying Excel fallback", e)
        try:
            df = load_inbound_wro_from_excel()
            if df.empty:
                return {"data": [], "rows": 0, "source": "no_data"}
            logger.info("inbound-wro: %d rows from Excel fallback", len(df))
            return {
                "data":         to_records(df),
                "rows":         len(df),
                "refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "source":       "excel_fallback",
            }
        except Exception as fe:
            logger.error("inbound-wro fallback also failed: %s", fe)
            raise HTTPException(status_code=500, detail=str(fe))


# ─────────────────────────────────────────────────────────────────────────────
# HISTORICAL SEASONALITY (12-month inbound + outbound by FC × month)
# ─────────────────────────────────────────────────────────────────────────────
# Source for the gas-tank seasonal multipliers (BF/CM outbound peak, Sep-Nov
# inbound ramp). Both queries are active-merchant-cohort filtered in SQL so
# churned merchants don't pollute the historical signal. Excel-first cache
# with 24h staleness — monthly aggregates change slowly.

@app.get("/api/hist-seasonality")
def get_hist_seasonality():
    """
    Returns:
      {
        "outbound": [{UserId, FulfillmentCenterId, SiteName, MonthStart, Outbound_Units, Shipment_Count}, ...],
        "inbound":  [{UserId, FulfillmentCenterId, SiteName, MonthStart, Inbound_Units, WRO_Count}, ...],
        "source":   "excel_cache" | "live_db_seed" | "excel_fallback" | "no_data",
      }
    """
    import threading
    from backend.db import (
        load_sql, run_query,
        load_hist_outbound_from_excel, load_hist_inbound_from_excel,
        upsert_hist_outbound_to_excel, upsert_hist_inbound_to_excel,
    )

    def _bg_refresh():
        try:
            try:
                df_out = run_query(load_sql("hist_outbound.sql"))
                upsert_hist_outbound_to_excel(df_out.copy())
                _mark_sheet_refreshed("hist_outbound")
                logger.info("hist-seasonality BG: outbound %d rows", len(df_out))
            except Exception as oe:
                logger.warning("hist_outbound BG refresh failed: %s", oe)
            try:
                df_in = run_query(load_sql("hist_inbound.sql"))
                upsert_hist_inbound_to_excel(df_in.copy())
                _mark_sheet_refreshed("hist_inbound")
                logger.info("hist-seasonality BG: inbound %d rows", len(df_in))
            except Exception as ie:
                logger.warning("hist_inbound BG refresh failed: %s", ie)
        finally:
            _hist_seasonality_refresh_lock.release()

    df_out_xl = load_hist_outbound_from_excel()
    df_in_xl = load_hist_inbound_from_excel()
    have_excel = (not df_out_xl.empty) and (not df_in_xl.empty)

    if have_excel:
        out_stale = _is_sheet_stale("hist_outbound", _HIST_SEASONALITY_STALE_HOURS)
        in_stale = _is_sheet_stale("hist_inbound", _HIST_SEASONALITY_STALE_HOURS)
        if (out_stale or in_stale) and _hist_seasonality_refresh_lock.acquire(blocking=False):
            logger.info("hist-seasonality: stale, BG refresh triggered")
            threading.Thread(target=_bg_refresh, daemon=True).start()
        return {
            "outbound": to_records(df_out_xl),
            "inbound":  to_records(df_in_xl),
            "rows":     {"outbound": len(df_out_xl), "inbound": len(df_in_xl)},
            "source":   "excel_cache",
        }

    # First-run seed: query DB synchronously
    out_rows: list = []
    in_rows: list = []
    seeded = False
    try:
        df_out = run_query(load_sql("hist_outbound.sql"))
        upsert_hist_outbound_to_excel(df_out.copy())
        _mark_sheet_refreshed("hist_outbound")
        out_rows = to_records(df_out)
        seeded = True
    except Exception as oe:
        logger.warning("hist_outbound seed failed: %s", oe)
        out_rows = to_records(df_out_xl) if not df_out_xl.empty else []
    try:
        df_in = run_query(load_sql("hist_inbound.sql"))
        upsert_hist_inbound_to_excel(df_in.copy())
        _mark_sheet_refreshed("hist_inbound")
        in_rows = to_records(df_in)
        seeded = True
    except Exception as ie:
        logger.warning("hist_inbound seed failed: %s", ie)
        in_rows = to_records(df_in_xl) if not df_in_xl.empty else []

    if not out_rows and not in_rows:
        return {"outbound": [], "inbound": [], "rows": {"outbound": 0, "inbound": 0}, "source": "no_data"}
    return {
        "outbound": out_rows,
        "inbound":  in_rows,
        "rows":     {"outbound": len(out_rows), "inbound": len(in_rows)},
        "source":   "live_db_seed" if seeded else "excel_fallback",
    }


# ─────────────────────────────────────────────────────────────────────────────
# UNIT FORECAST — PER-MERCHANT (Analytics DB)
# ─────────────────────────────────────────────────────────────────────────────
_UNIT_FORECAST_MERCHANT_STALE_HOURS = 12   # mirrors unit_forecast — Analytics DB updates daily
_ufm_refresh_lock = _threading.Lock()

# Process-local DataFrame cache for unit_forecast_merchant — keyed on file mtime
# so a single Excel parse serves all slice requests until the file changes.
# Without this every request re-reads the ~200MB sheet (multi-second hit).
_ufm_df_cache: dict = {"mtime": None, "df": None}
_ufm_df_cache_lock = _threading.Lock()


_UFM_PKL_CACHE = Path(__file__).resolve().parent / ".cache_ufm.pkl"


def _load_ufm_dataframe():
    """Return the cached unit_forecast_merchant DataFrame.

    Three-tier cache:
      1. In-memory (this process) — instant on hits, keyed on xlsx mtime
      2. On-disk pandas pickle — milliseconds, survives server restarts
      3. xlsx parse — minutes, only on first run / after upserts
    """
    import pandas as pd
    from backend.db import EXCEL_FILE, read_sheet_cached
    if not EXCEL_FILE.exists():
        return None
    try:
        xlsx_mtime = EXCEL_FILE.stat().st_mtime
    except OSError:
        return None

    # Tier 1: in-process cache
    with _ufm_df_cache_lock:
        if _ufm_df_cache["mtime"] == xlsx_mtime and _ufm_df_cache["df"] is not None:
            return _ufm_df_cache["df"]

    # Tier 2: on-disk pickle (much faster than xlsx parse — ~5s vs ~250s
    # for ~1M rows). Only honored if it was written from a NEWER xlsx
    # than what's currently on disk; staler pickles are ignored.
    # Tagged with `_co_version` so we can invalidate when the coercion
    # logic changes (e.g. fixing Total_Forecasted_Units recomputation).
    _CO_VERSION = 2  # bumped when _coerce logic changes
    try:
        if _UFM_PKL_CACHE.exists() and _UFM_PKL_CACHE.stat().st_mtime >= xlsx_mtime:
            t0 = _t_sys_perf()
            df = pd.read_pickle(_UFM_PKL_CACHE)
            elapsed = _t_sys_perf() - t0
            cached_version = getattr(df, "attrs", {}).get("_co_version") if hasattr(df, "attrs") else None
            if cached_version != _CO_VERSION:
                logger.info("unit-forecast-merchant: pickle cache version mismatch (%s != %s) — will reparse",
                            cached_version, _CO_VERSION)
            else:
                logger.info("unit-forecast-merchant: loaded from pickle cache (%d rows, %.2fs)",
                            len(df), elapsed)
                with _ufm_df_cache_lock:
                    _ufm_df_cache["mtime"] = xlsx_mtime
                    _ufm_df_cache["df"] = df
                return df
    except Exception as e:
        logger.warning("unit-forecast-merchant pickle read failed (will reparse xlsx): %s", e)

    # Tier 3: read the pickle sidecar (data/cache/unit_forecast_merchant.pkl);
    # read_big_sheet falls back to the legacy xlsx sheet if the sidecar is absent.
    try:
        from backend.db import read_big_sheet
        df = read_big_sheet("unit_forecast_merchant")
    except Exception as e:
        logger.warning("unit-forecast-merchant read failed: %s", e)
        return None
    if df is None or df.empty:
        return None
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
    for col in ["Actual_B2B_Units", "Forecasted_B2B_Units",
                "Actual_D2C_Units", "Forecasted_D2C_Units",
                "Total_Forecasted_Units", "Total_Actual_Units"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    # Recompute Totals from B2B + D2C components — the upstream SQL leaves
    # Total_Forecasted_Units / Total_Actual_Units at zero even when the
    # component columns are populated, which silently zeroed out outbound
    # in the merchant drill. Fix at this boundary so all consumers see
    # consistent numbers.
    if "Forecasted_B2B_Units" in df.columns and "Forecasted_D2C_Units" in df.columns:
        df["Total_Forecasted_Units"] = df["Forecasted_B2B_Units"] + df["Forecasted_D2C_Units"]
    if "Actual_B2B_Units" in df.columns and "Actual_D2C_Units" in df.columns:
        df["Total_Actual_Units"]     = df["Actual_B2B_Units"]     + df["Actual_D2C_Units"]
    # Pre-cast key columns once so per-request filters don't re-coerce per row.
    if "FC_Id"  in df.columns: df["FC_Id"]  = pd.to_numeric(df["FC_Id"],  errors="coerce").astype("Int64")
    if "UserID" in df.columns: df["UserID"] = pd.to_numeric(df["UserID"], errors="coerce").astype("Int64")
    try:
        df.attrs["_co_version"] = _CO_VERSION
    except Exception:
        pass
    with _ufm_df_cache_lock:
        _ufm_df_cache["mtime"] = xlsx_mtime
        _ufm_df_cache["df"] = df
    # Write pickle off the critical path so we don't block this caller.
    import threading as _wt
    def _write_pickle():
        try:
            t0 = _t_sys_perf()
            df.to_pickle(_UFM_PKL_CACHE)
            logger.info("unit-forecast-merchant: pickle cache written (%.2fs)", _t_sys_perf() - t0)
        except Exception as we:
            logger.warning("unit-forecast-merchant pickle write failed (non-fatal): %s", we)
    _wt.Thread(target=_write_pickle, daemon=True, name="ufm-pickle-write").start()
    return df


def _t_sys_perf():
    import time as _t
    return _t.perf_counter()


@app.get("/api/unit-forecast-merchant")
def get_unit_forecast_merchant(fc_id: int | None = None, user_id: int | None = None):
    """
    Per-merchant unit forecast (B2B + D2C) at Date × FC × UserID grain.
    Sourced from Analytics DB via backend/queries/unit_forecast_merchant.sql.
    Excel-first: serves cached sheet immediately, refreshes in background when stale.

    Query params (recommended for hot-path callers like the merchant drill):
        fc_id    — slice to a single Fulfillment Center
        user_id  — slice to a single merchant
    Without slicing, the response can exceed 200 MB. A site-modal drill that
    only needs (fc_id, user_id) gets back ~52 rows (~5 KB).
    """
    import threading
    import pandas as pd
    from backend.db import (
        load_sql, run_analytics_query,
        upsert_unit_forecast_merchant_to_excel,
    )

    SHEET = "unit_forecast_merchant"

    def _coerce(df: pd.DataFrame) -> pd.DataFrame:
        if "Date" in df.columns:
            df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ["Actual_B2B_Units", "Forecasted_B2B_Units",
                    "Actual_D2C_Units", "Forecasted_D2C_Units",
                    "Total_Forecasted_Units", "Total_Actual_Units"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        # Recompute totals from B2B + D2C — upstream SQL leaves them at zero
        # even when the components are populated. Without this fix the
        # merchant drill shows zero outbound forecast in every cell.
        if "Forecasted_B2B_Units" in df.columns and "Forecasted_D2C_Units" in df.columns:
            df["Total_Forecasted_Units"] = df["Forecasted_B2B_Units"] + df["Forecasted_D2C_Units"]
        if "Actual_B2B_Units" in df.columns and "Actual_D2C_Units" in df.columns:
            df["Total_Actual_Units"]     = df["Actual_B2B_Units"]     + df["Actual_D2C_Units"]
        return df

    def _bg_refresh():
        try:
            df = run_analytics_query(load_sql("unit_forecast_merchant.sql"))
            df = _coerce(df)
            upsert_unit_forecast_merchant_to_excel(df.copy())
            _mark_sheet_refreshed(SHEET)
            # Drop in-memory df cache so next request re-reads the fresh xlsx
            with _ufm_df_cache_lock:
                _ufm_df_cache["mtime"] = None
                _ufm_df_cache["df"] = None
            logger.info("unit-forecast-merchant BG refresh: %d rows written to Excel", len(df))
        except Exception as bg_e:
            logger.warning("unit-forecast-merchant BG refresh failed (non-fatal): %s", bg_e)
        finally:
            _ufm_refresh_lock.release()

    df_xl = _load_ufm_dataframe()

    if df_xl is not None and not df_xl.empty:
        if _is_sheet_stale(SHEET, _UNIT_FORECAST_MERCHANT_STALE_HOURS):
            if _ufm_refresh_lock.acquire(blocking=False):
                logger.info("unit-forecast-merchant: Excel stale — background refresh triggered")
                threading.Thread(target=_bg_refresh, daemon=True).start()

        # ── Sliced response (recommended hot path) ─────────────────────
        if fc_id is not None or user_id is not None:
            mask = pd.Series(True, index=df_xl.index)
            if fc_id is not None and "FC_Id" in df_xl.columns:
                mask &= (df_xl["FC_Id"] == fc_id)
            if user_id is not None and "UserID" in df_xl.columns:
                mask &= (df_xl["UserID"] == user_id)
            sliced = df_xl[mask]
            return {
                "data":         to_records(sliced),
                "rows":         int(len(sliced)),
                "filters":      {"fc_id": fc_id, "user_id": user_id},
                "source":       "excel_cache",
            }

        # ── Unsliced (legacy / batch jobs) — kept for backward compat ──
        from backend.db import EXCEL_FILE
        return {
            "data":         to_records(df_xl),
            "rows":         len(df_xl),
            "refreshed_at": datetime.fromtimestamp(EXCEL_FILE.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source":       "excel_cache",
        }

    # No Excel sheet yet — synchronous seed from Analytics DB
    try:
        df = run_analytics_query(load_sql("unit_forecast_merchant.sql"))
        df = _coerce(df)
        logger.info("unit-forecast-merchant: %d rows from Analytics DB (first-run seed)", len(df))
        try:
            upsert_unit_forecast_merchant_to_excel(df.copy())
            _mark_sheet_refreshed(SHEET)
        except Exception as uxe:
            logger.warning("unit-forecast-merchant Excel seed failed: %s", uxe)
        # Apply same slicing on first-run seed so the drill stays small.
        if fc_id is not None or user_id is not None:
            mask = pd.Series(True, index=df.index)
            if fc_id is not None and "FC_Id" in df.columns:
                mask &= (pd.to_numeric(df["FC_Id"], errors="coerce") == fc_id)
            if user_id is not None and "UserID" in df.columns:
                mask &= (pd.to_numeric(df["UserID"], errors="coerce") == user_id)
            df = df[mask]
        return {
            "data":         to_records(df),
            "rows":         len(df),
            "refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source":       "analytics_db_seed",
        }
    except Exception as e:
        logger.warning("unit-forecast-merchant live fetch failed: %s", e)
        return {
            "data": [], "rows": 0, "source": "unavailable",
            "note": "Analytics DB unreachable and no Excel cache yet. "
                    "Will retry on next request.",
        }


# ─────────────────────────────────────────────────────────────────────────────
# MERCHANT PIPELINE ENDPOINT
# ─────────────────────────────────────────────────────────────────────────────
_PIPELINE_STALE_HOURS = 6   # re-query Synapse at most 4× daily
_pipeline_refresh_lock = _threading.Lock()

@app.get("/api/merchant-pipeline")
def get_merchant_pipeline():
    """
    Merchant sales pipeline — JIRA tickets + Salesforce opportunities joined
    against site access data, excluding merchants who already have inventory.
    Excel-first: serves cached Excel immediately, background-refreshes from DB.
    """
    import threading
    import pandas as pd
    from backend.db import load_sql

    xl = Path(__file__).parent.parent / "data" / "fallback.xlsx"

    def _bg_refresh():
        try:
            from backend.db import run_query
            sql = load_sql("merchant_pipeline.sql")
            df  = run_query(sql)
            # Normalise dates
            for col in ["accessdate", "expected_arrival"]:
                if col in df.columns:
                    df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
            # Normalise numerics
            for col in ["SKUs", "SPM", "PEs", "EstimatedCube",
                         "Exp_Pallet_Locs", "Exp_Shelf_Locs", "Exp_Bin_Locs",
                         "FulfillmentCenterId",
                         "D2C_SPM", "B2B_SPM", "UPO",
                         "needs_hazmat", "needs_tempControl", "needs_gfsi", "needs_DG",
                         "is_B2B", "needs_kitting", "needs_extra_storage",
                         "ticket_count", "sf_opp_count",
                         "PeakVolume", "Probability",
                         "isHeroSite", "site_active_merchant_count"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
            # Normalise dates
            for col in ["TicketCreatedDate"]:
                if col in df.columns:
                    df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
            # pipeline_freshness is a string column — fill blanks with 'Unknown'
            if "pipeline_freshness" in df.columns:
                df["pipeline_freshness"] = df["pipeline_freshness"].fillna("Unknown")
            df = _dedup_pipeline(df)
            _upsert_pipeline_to_excel(df.copy())
            _mark_sheet_refreshed("merchant_pipeline")
            logger.info("merchant-pipeline BG refresh: %d rows written to Excel", len(df))
        except Exception as bg_e:
            logger.warning("merchant-pipeline BG refresh failed (non-fatal): %s", bg_e)
        finally:
            _pipeline_refresh_lock.release()

    # Always try Excel first
    try:
        df_xl = pd.read_excel(xl, sheet_name="merchant_pipeline")
        if not df_xl.empty:
            if _is_sheet_stale("merchant_pipeline", _PIPELINE_STALE_HOURS):
                if _pipeline_refresh_lock.acquire(blocking=False):
                    logger.info("merchant-pipeline: Excel is stale — background refresh triggered")
                    threading.Thread(target=_bg_refresh, daemon=True).start()
                else:
                    logger.debug("merchant-pipeline: BG refresh already running")
            else:
                logger.info("merchant-pipeline: %d rows from Excel cache (fresh)", len(df_xl))
            df_xl = _dedup_pipeline(df_xl)
            return {
                "data":         to_records(df_xl),
                "rows":         len(df_xl),
                "refreshed_at": datetime.fromtimestamp(xl.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "source":       "excel_cache",
            }
    except Exception:
        pass

    # No Excel yet — query live and seed it
    try:
        from backend.db import run_query
        sql = load_sql("merchant_pipeline.sql")
        df  = run_query(sql)
        for col in ["accessdate", "expected_arrival", "TicketCreatedDate"]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ["SKUs", "SPM", "PEs", "EstimatedCube", "FulfillmentCenterId",
                     "D2C_SPM", "B2B_SPM", "UPO",
                     "needs_hazmat", "needs_tempControl", "needs_gfsi", "needs_DG",
                     "is_B2B", "needs_kitting", "needs_extra_storage",
                     "ticket_count", "sf_opp_count",
                     "PeakVolume", "Probability",
                     "isHeroSite", "site_active_merchant_count"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        if "pipeline_freshness" in df.columns:
            df["pipeline_freshness"] = df["pipeline_freshness"].fillna("Unknown")
        df = _dedup_pipeline(df)
        logger.info("merchant-pipeline: %d rows from main DB (first-run seed)", len(df))
        try:
            _upsert_pipeline_to_excel(df.copy())
            logger.info("merchant-pipeline Excel seeded.")
        except Exception as uxe:
            logger.warning("merchant-pipeline Excel seed failed: %s", uxe)
        return {
            "data":         to_records(df),
            "rows":         len(df),
            "refreshed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source":       "live_db_seed",
        }
    except Exception as e:
        logger.error("merchant-pipeline live DB failed: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────────────────────────────────────
# MERCHANT SLOTTING ENDPOINT
# ─────────────────────────────────────────────────────────────────────────────

class SlottingRequest(BaseModel):
    requested_cube:     float = 0      # cu ft — primary input
    requested_pes:      float = 0      # PEs — converted to cube (× 60) if cube not given
    sku_count:          int   = 0
    needs_hazmat:       bool  = False
    needs_temp_control: bool  = False
    needs_gfsi:         bool  = False
    needs_dg:           bool  = False
    is_b2b:             bool  = False
    golive_date:        str   = ""     # ISO date YYYY-MM-DD

@app.get("/api/hazmat-inventory", tags=["mbr"])
def get_hazmat_inventory():
    """
    Per-site hazmat inventory weight (lbs) for the latest snapshot date.
    Used by the MBR scorecard: '# Non-Haz Sites >10k lbs Flammable On-Hand'.

    Returns:
        { "data": [ { "SiteName", "hazmat_lbs", "hazmat_units", "hazmat_skus" }, ... ],
          "snapshot_date": "YYYY-MM-DD",
          "data_source": "live" | "unavailable" }
    """
    try:
        sql = load_sql("hazmat_inventory.sql")
        df  = run_query(sql)
        for col in ["hazmat_lbs", "hazmat_units", "hazmat_skus"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        from datetime import date
        return {
            "data":          to_records(df),
            "snapshot_date": str(date.today() - __import__('datetime').timedelta(days=1)),
            "data_source":   "live",
        }
    except Exception as e:
        logger.warning("/api/hazmat-inventory failed: %s", e)
        raise HTTPException(status_code=503, detail=f"Hazmat inventory query failed: {e}")


@app.get("/api/orders-per-pallet", tags=["mbr"])
def get_orders_per_pallet():
    """
    Per-site monthly OtPP (Orders per Total Pallet Available, annualized).
    MBR target: > 650 OtPP/yr for SIC sites.

    ⚠️  Requires the orders table placeholder in orders_per_pallet.sql to be resolved.
    Until resolved, returns {"data": [], "status": "sql_needs_orders_table"}.

    Returns:
        { "data": [{"SiteName", "MonthStart", "OrderCount", "TotalPE_capacity", "OtPP_annualized"}],
          "status": "live" | "sql_needs_orders_table" | "unavailable" }
    """
    try:
        sql = load_sql("orders_per_pallet.sql")
        # Detect if the orders table placeholder is still unresolved
        if "<<ORDERS_TABLE>>" in sql:
            logger.info("/api/orders-per-pallet: SQL has unresolved <<ORDERS_TABLE>> placeholder — returning empty")
            return {"data": [], "status": "sql_needs_orders_table",
                    "message": "Update backend/queries/orders_per_pallet.sql: replace <<ORDERS_TABLE>> with the correct table name (e.g. Hist_ShipbobLive.dbo_Shipment)."}
        df = run_query(sql)
        for col in ["OrderCount", "TotalPE_capacity", "OtPP_annualized"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        if "MonthStart" in df.columns:
            df["MonthStart"] = pd.to_datetime(df["MonthStart"], errors="coerce").dt.strftime("%Y-%m-%d")
        return {"data": to_records(df), "status": "live"}
    except Exception as e:
        logger.warning("/api/orders-per-pallet failed: %s", e)
        raise HTTPException(status_code=503, detail=f"Orders per pallet query failed: {e}")


@app.post("/api/slot-merchant", tags=["slotting"])
async def slot_merchant(req: SlottingRequest):
    """
    Rank all active sites for a merchant slotting request.

    Applies three layers in order:
      1. Hard filters  — capability flags + close-date check
      2. Dual constraints — cube headroom AND reachable location headroom
         (both must be positive after accounting for pipeline + inbound WRO)
      3. Scoring — weighted combination of cube headroom %, reachable fill %,
         and trajectory (regression slope → projected util at go-live)

    Pipeline pressure comes from /api/merchant-pipeline (EstimatedCube + SKUs by FC).
    WRO pressure comes from /api/inbound-wro (Inbound_Cube by site, future dates only).
    Both use data already cached in the dashboard payload.
    """
    from backend.slotting import score_sites
    import pandas as pd

    # Cube demand: prefer explicit cube, fall back to PEs × 60
    requested_cube = req.requested_cube if req.requested_cube > 0 else req.requested_pes * 60
    if requested_cube <= 0:
        raise HTTPException(status_code=400, detail="Provide requested_cube (cu ft) or requested_pes")

    payload = get_payload()
    sites        = payload.get("sites", [])
    site_history = payload.get("site_history", [])

    # Load pipeline from Excel (same source as /api/merchant-pipeline)
    pipeline = []
    try:
        xl = Path(__file__).parent.parent / "data" / "fallback.xlsx"
        df_p = pd.read_excel(xl, sheet_name="merchant_pipeline")
        for col in ["SKUs", "PEs", "EstimatedCube", "FulfillmentCenterId"]:
            if col in df_p.columns:
                df_p[col] = pd.to_numeric(df_p[col], errors="coerce").fillna(0)
        df_p = _dedup_pipeline(df_p)
        pipeline = df_p.to_dict("records")
    except Exception as pe:
        logger.warning("slot-merchant: could not load pipeline from Excel: %s", pe)

    # Load inbound WRO from Excel (same source as /api/inbound-wro)
    inbound_wro = []
    try:
        from backend.db import load_inbound_wro_from_excel
        df_wro = load_inbound_wro_from_excel()
        inbound_wro = df_wro.to_dict("records") if not df_wro.empty else []
    except Exception as we:
        logger.warning("slot-merchant: could not load inbound WRO: %s", we)

    # Load site-scoped admin notes; match by site name prefix (e.g. "EWR-9")
    site_notes_map: dict[str, list[str]] = {}
    try:
        from backend.admin_notes import list_notes as _list_notes
        for note in _list_notes():
            if note.get("scope") == "site":
                target = str(note.get("target") or "").strip()
                text   = str(note.get("text") or "").strip()
                if target and text:
                    site_notes_map.setdefault(target, []).append(text)
        # Also index by full site name so short targets like "EWR-9" match "EWR-9 Newark"
        original_targets = list(site_notes_map.items())
        for site in sites:
            sname = str(site.get("SiteName") or "").strip()
            for target, notes_list in original_targets:
                if sname != target and (sname.startswith(target) or target.startswith(sname)):
                    site_notes_map.setdefault(sname, []).extend(notes_list)
    except Exception as ne:
        logger.warning("slot-merchant: could not load admin notes: %s", ne)

    results = score_sites(
        requested_cube    = requested_cube,
        sku_count         = req.sku_count,
        needs_hazmat      = req.needs_hazmat,
        needs_temp_control= req.needs_temp_control,
        needs_gfsi        = req.needs_gfsi,
        needs_dg          = req.needs_dg,
        is_b2b            = req.is_b2b,
        golive_date       = req.golive_date,
        sites             = sites,
        site_history      = site_history,
        pipeline          = pipeline,
        inbound_wro       = inbound_wro,
        site_notes        = site_notes_map,
    )

    qualified   = [r for r in results if not r["disqualified"]]
    disqualified = [r for r in results if r["disqualified"]]
    logger.info("slot-merchant: %d qualified, %d disqualified (cube=%.0f, skus=%d)",
                len(qualified), len(disqualified), requested_cube, req.sku_count)

    return {
        "results":        results,
        "qualified":      len(qualified),
        "disqualified":   len(disqualified),
        "requested_cube": requested_cube,
        "sku_count":      req.sku_count,
        "golive_date":    req.golive_date,
        "data_source":    payload.get("data_source"),
    }


@app.get("/api/planning", tags=["planning"])
def get_planning():
    """
    Short-term (0–3 months) and mid-term (3–6 months) capacity planning projections.
    Derived from the 26-week forecast-ts computation — no additional DB queries.
    Returns per-site and per-region projected utilisation at planning horizon
    snapshots (weeks 4, 8, 13, 26) plus status classification and alert lists.
    New site launches within the horizon expand the effective capacity denominator.
    """
    from backend.planning import build_planning_data
    ts = get_forecast_ts()
    launches = []
    try:
        sf = get_site_forecast()
        launches = _filter_launches(sf.get("launches", []))
    except Exception:
        pass
    return build_planning_data(ts, launches=launches)


@app.get("/api/planning-sandbox", tags=["planning"])
def get_planning_sandbox():
    """
    Sandbox: standard /api/planning output overlaid with two new analyses —

      1. Per-site overdue pipeline reconciliation (LIVE / WAS LIVE, ZEROED /
         PENDING / STUCK / NO USER ID), built by joining merchant_pipeline rows
         whose expected_arrival is in the past against user_site_history.

      2. Per-site pipeline concentration: top-2 share of incoming cube — flags
         single-merchant fragility risk.

    Outputs the same shape as /api/planning plus:
      sites[name].reconciliation = {...}
      sites[name].concentration  = {...}
      sandbox.network            — rollup of stuck/pending volumes
      sandbox.fragile_sites      — sites where top-2 ≥ 75% of incoming
      sandbox.stuck_sites        — sites with overdue pipeline rows
    """
    from backend.planning import build_planning_data
    from backend.planning_v2 import build_planning_sandbox

    ts = get_forecast_ts()
    launches = []
    try:
        sf = get_site_forecast()
        launches = _filter_launches(sf.get("launches", []))
    except Exception:
        pass
    planning = build_planning_data(ts, launches=launches)
    payload  = get_payload()
    pipeline = get_merchant_pipeline().get("data") or []
    return build_planning_sandbox(
        ts, planning,
        pipeline,
        payload.get("user_site_history", []) or [],
    )


@app.get("/api/site-occupancy", tags=["planning"])
def get_site_occupancy():
    """
    Per-site weekly/monthly occupancy trend with type tabs and merchant drill-in.

    Sourced from data/gastank_v3.xlsx (built by build_gastank_v2.py — module
    name kept, output now branded "v3"). Reuses /api/planning's per-site
    `total_cube` for the utilization-% denominator so badges and thresholds
    stay consistent across views.

    Shape:
      {
        missing, mtime, type_tabs,
        sites: { <SiteName>: {
            region, code, total_cube, current_pct, current_status,
            trend:     [{month, vol_cuft, util_pct, by_type:{Bin,Pallette,...}}],
            growers:   [{user_id, company, bucket, now_cube, max_cube, delta_cube}],
            decliners: [...],
            detail:    { <UserId>: {company, bucket, rows:[{month, In Units, Out Units, Vol Cuft, ...}]} }
        }}
      }
    """
    from backend.planning import build_planning_data
    from backend.site_occupancy import build_site_occupancy

    # Defer planning_data build to a callable — site_occupancy.build_site_occupancy
    # only invokes it on cache miss. For warm requests this saves a full
    # build_planning_data() pass (forecast-ts + organic-cap region rollups,
    # the heavy log-spammy step in the server log).
    def _planning_provider():
        ts = get_forecast_ts()
        launches = []
        try:
            sf = get_site_forecast()
            launches = _filter_launches(sf.get("launches", []))
        except Exception:
            pass
        return build_planning_data(ts, launches=launches)

    return build_site_occupancy(planning_provider=_planning_provider)


@app.get("/api/gastank-pivot", tags=["planning"])
def get_gastank_pivot():
    """
    Hierarchical Region → Site → Top-15-Merchants occupancy pivot.

    Sourced from data/gastank_v3.xlsx. Occupancy % is computed consistently
    with the dashboard's Loc Cube Util %:
        pct = Total_cube_capacity_occupied / Total_cube_capacity
    'Now' is anchored to the live universe value (matches the headline tile);
    future months layer gastank's per-site cube growth on top.

    Shape:
      {
        horizon: [str, ...],
        thresholds: {at_risk, watch, on_track},
        network: {capacity_cuft, occ_now_cuft, util_now_pct, months: [...]},
        regions: [{
            name, site_count, capacity_cuft, occ_now_cuft, util_now_pct,
            months: [{month, vol_cuft, occupancy_pct, in_units, out_units, delta_pallette, band}],
            sites: [SiteName, ...]   # ordered by current util desc
        }],
        sites: { <SiteName>: {
            name, code, region, capacity_cuft, occ_now_cuft, util_now_pct,
            months: [...same shape as region months...],
            top_merchants: { <month>: [
                {userid, company, bucket, vol_cuft, share_pct, delta_pallette, ...}
            ] }
        }}
      }
    """
    try:
        from backend.gastank_pivot import build_gastank_pivot
        # Pull sites from the in-memory dashboard payload — that's the same
        # source the headline tiles read from, so the "Now" cell of the pivot
        # will exactly equal Loc Cube Util % on the homepage.
        payload = cache.get_mem_only(CACHE_KEY) or {}
        sites   = payload.get("sites") or []
        return build_gastank_pivot(sites_payload=sites)
    except FileNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        logger.exception("gastank-pivot error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


# ── Unified projection endpoint (Phase 1 of the merger plan) ─────────────
# Bundles /api/planning + /api/planning-sandbox + /api/site-occupancy
# under one fetch with a SINGLE projection model (forecast_ts is canonical).
# Heavy per-merchant `detail` is stripped by default — the frontend should
# lazy-fetch /api/site-occupancy on row expand for that.
import threading as _co_threading
import time as _co_time

_capacity_outlook_lock     = _co_threading.Lock()
_capacity_outlook_cache: dict[str, object | None] = {
    "key": None, "payload": None, "expires_at": 0.0,
}
_CAPACITY_OUTLOOK_TTL_SEC  = 300   # 5 min — matches site_occupancy's window


def _capacity_outlook_cache_key() -> tuple:
    """Cache key combines the upstream signals that invalidate the bundle.
    forecast_ts is in-memory (uses the planning cache) so we use payload
    refresh-time as its proxy. Gastank is file-backed."""
    from backend.site_occupancy import _resolve_v2_path, _MFW_PATH
    payload = cache.get_mem_only(CACHE_KEY) or {}
    forecast_proxy = payload.get("refreshed_at")
    # Resolved source (normalized-preferred, 2026-07-13) so a fresh
    # gastank_v3_normalized.xlsx invalidates the bundle like a canonical rebuild.
    _, gv2_mtime = _resolve_v2_path()
    mfw_mtime = _MFW_PATH.stat().st_mtime if _MFW_PATH.exists() else 0
    return (forecast_proxy, gv2_mtime or 0, mfw_mtime)


@app.get("/api/capacity-outlook", tags=["planning"])
def get_capacity_outlook(detail: bool = False):
    """Unified capacity outlook — Plan + Sandbox + Site Occupancy in one fetch.

    forecast_ts is the canonical projection. Per-merchant detail comes from
    gastank_v3.xlsx (Site Occupancy) and is suppressed by default to keep
    the response small. Pass `?detail=true` to include it (large payload).

    Response shape:
      {
        generated_at, weeks, site_count,
        network:  {...planning network..., sandbox_ops, sandbox_sales},
        regions:  [...],
        sites:    { <SiteName>: {plan, sandbox, occupancy} },
        short_term, mid_term,
        action_queue: { rows, ops_count, sales_count },
        type_tabs, thresholds,
        data_status:  { projection_source, horizon_weeks, ... }
      }
    """
    from backend.capacity_outlook import get_capacity_outlook as _co
    from backend.planning      import build_planning_data
    from backend.planning_v2   import build_planning_sandbox
    from backend.site_occupancy import build_site_occupancy

    # Cache fast-path — only when detail=False (the common case).
    cache_key = _capacity_outlook_cache_key() if not detail else None
    now_ts    = _co_time.time()
    if cache_key is not None:
        with _capacity_outlook_lock:
            if (_capacity_outlook_cache["key"] == cache_key
                    and _capacity_outlook_cache["payload"] is not None
                    and _capacity_outlook_cache["expires_at"] > now_ts):
                return _capacity_outlook_cache["payload"]

    # Provider closures wire in the same data sources used by the legacy endpoints.
    def _ts_provider():
        return get_forecast_ts()

    def _plan_provider():
        ts = get_forecast_ts()
        launches = []
        try:
            sf = get_site_forecast()
            launches = _filter_launches(sf.get("launches", []))
        except Exception:
            pass
        return build_planning_data(ts, launches=launches)

    def _sbx_provider(planning_data):
        ts       = get_forecast_ts()
        payload  = get_payload()
        pipeline = (get_merchant_pipeline().get("data") or [])
        return build_planning_sandbox(
            ts, planning_data, pipeline,
            payload.get("user_site_history", []) or [],
        )

    def _occ_provider(planning_provider_callable):
        return build_site_occupancy(planning_provider=planning_provider_callable)

    out = _co(
        forecast_ts_provider=_ts_provider,
        planning_provider=_plan_provider,
        sandbox_provider=_sbx_provider,
        occupancy_provider=_occ_provider,
        include_occupancy_detail=detail,
    )

    if cache_key is not None:
        with _capacity_outlook_lock:
            _capacity_outlook_cache["key"] = cache_key
            _capacity_outlook_cache["payload"] = out
            _capacity_outlook_cache["expires_at"] = now_ts + _CAPACITY_OUTLOOK_TTL_SEC
    return out


# ── Network Planner (Phase 1 baseline + Phase 2 scenarios) ──────────────────
# Reuses the capacity-outlook invalidation signals (forecast proxy + gastank
# + merchant_fc_week mtimes) so the planner baseline stays in lock-step with
# the Capacity panel. Auto-rebalance + action queue land in Phase 3.
_network_planner_lock = _co_threading.Lock()
_network_planner_cache: dict[str, object | None] = {
    "key": None, "payload": None, "expires_at": 0.0,
}
_NETWORK_PLANNER_TTL_SEC = 300   # 5 min — same window as capacity-outlook


def _planner_plan_provider():
    """Canonical planning_data for the planner (forecast_ts + launches)."""
    from backend.planning import build_planning_data
    ts = get_forecast_ts()
    launches = []
    try:
        sf = get_site_forecast()
        launches = _filter_launches(sf.get("launches", []))
    except Exception:
        pass
    return build_planning_data(ts, launches=launches)


def _planner_occ_payload():
    """build_site_occupancy payload (anchored monthly trend + per-merchant
    detail) — the substrate for both the baseline and scenario simulation.
    Internally cached by site_occupancy (5-min TTL keyed on data mtimes)."""
    from backend.site_occupancy import build_site_occupancy
    return build_site_occupancy(planning_provider=_planner_plan_provider)


@app.get("/api/planner/baseline", tags=["planning"])
def get_planner_baseline():
    """Network Planner baseline — month-over-month Loc Cube Util % trajectory
    for every site plus capacity-weighted region and network rollups.

    Pure reshape of the canonical stack (build_planning_data + build_site_occupancy)
    so the numbers reconcile with the Capacity panel. The month axis is whatever
    gastank produced ("Now" + N future months).
    """
    from backend.network_planner import build_baseline

    cache_key = _capacity_outlook_cache_key()
    now_ts    = _co_time.time()
    with _network_planner_lock:
        if (_network_planner_cache["key"] == cache_key
                and _network_planner_cache["payload"] is not None
                and _network_planner_cache["expires_at"] > now_ts):
            return _network_planner_cache["payload"]

    out = build_baseline(_planner_occ_payload)

    with _network_planner_lock:
        _network_planner_cache["key"] = cache_key
        _network_planner_cache["payload"] = out
        _network_planner_cache["expires_at"] = now_ts + _NETWORK_PLANNER_TTL_SEC
    return out


class PlannerSimulateRequest(BaseModel):
    interventions: list[dict] = []


@app.post("/api/planner/simulate", tags=["planning"])
def post_planner_simulate(req: PlannerSimulateRequest):
    """Run a scenario: apply interventions (launch/exit/move/resize) to the
    baseline substrate and return {baseline, scenario, diff, notes}. Not cached
    (varies by body); the underlying occ/planning data is cached, so warm runs
    are fast."""
    from backend.network_planner import simulate
    return simulate(_planner_occ_payload, req.interventions)


@app.get("/api/planner/site-merchants", tags=["planning"])
def get_planner_site_merchants(site: str):
    """Merchants at a site (for the move-intervention picker), with current
    loc-cube footprint, largest first."""
    occ = _planner_occ_payload()
    s = (occ.get("sites") or {}).get(site) or {}
    oh = float(s.get("overhead_ratio") or 1.0)
    out = []
    for uid, d in (s.get("detail") or {}).items():
        rows = d.get("rows") or []
        now_row = next((r for r in rows if r.get("month") == "Now"), None)
        vol = 0.0
        if now_row:
            try:
                vol = float(now_row.get("Vol Cuft") or 0.0)
            except (TypeError, ValueError):
                vol = 0.0
        out.append({"user_id": uid, "company": d.get("company") or f"User {uid}",
                    "current_loc_cube": round(vol * oh, 1)})
    out.sort(key=lambda x: x["current_loc_cube"], reverse=True)
    return {"site": site, "merchant_count": len(out), "merchants": out}


class PlannerScenarioRequest(BaseModel):
    name: str = "Untitled scenario"
    interventions: list[dict] = []
    notes: str = ""
    author: str = "Admin"


@app.get("/api/planner/scenarios", tags=["planning"])
def list_planner_scenarios():
    from backend.planner_store import list_scenarios
    return {"scenarios": list_scenarios()}


@app.post("/api/planner/scenarios", tags=["planning"])
def create_planner_scenario(req: PlannerScenarioRequest):
    from backend.planner_store import create_scenario
    return create_scenario(req.name, req.interventions, req.notes, req.author)


@app.put("/api/planner/scenarios/{scenario_id}", tags=["planning"])
def update_planner_scenario(scenario_id: str, req: PlannerScenarioRequest):
    from backend.planner_store import update_scenario
    s = update_scenario(scenario_id, name=req.name,
                        interventions=req.interventions, notes=req.notes)
    if s is None:
        raise HTTPException(status_code=404, detail="scenario not found")
    return s


@app.delete("/api/planner/scenarios/{scenario_id}", tags=["planning"])
def delete_planner_scenario(scenario_id: str):
    from backend.planner_store import delete_scenario
    if not delete_scenario(scenario_id):
        raise HTTPException(status_code=404, detail="scenario not found")
    return {"deleted": True, "id": scenario_id}


# ── Glide path (PE view) ────────────────────────────────────────────────────
_glidepath_lock = _co_threading.Lock()
_glidepath_cache: dict[str, object | None] = {"key": None, "payload": None, "expires_at": 0.0}


@app.get("/api/planner/glidepath", tags=["planning"])
def get_planner_glidepath():
    """Per-site PE glide-path table (Total PE, Free Space, Contract, monthly
    loc-util% + pe-util%). Reconciles with the team's trusted PE view; loc-cube
    metric is carried alongside so the frontend can toggle."""
    from backend.network_planner import build_glidepath
    from backend.site_occupancy import build_site_occupancy, load_live_pe_capacity

    cache_key = _capacity_outlook_cache_key()
    now_ts = _co_time.time()
    with _glidepath_lock:
        if (_glidepath_cache["key"] == cache_key
                and _glidepath_cache["payload"] is not None
                and _glidepath_cache["expires_at"] > now_ts):
            return _glidepath_cache["payload"]

    plan = _planner_plan_provider()
    occ = build_site_occupancy(planning_data=plan)
    out = build_glidepath(occ, planning_data=plan, live_pe_capacity=load_live_pe_capacity())

    with _glidepath_lock:
        _glidepath_cache["key"] = cache_key
        _glidepath_cache["payload"] = out
        _glidepath_cache["expires_at"] = now_ts + _NETWORK_PLANNER_TTL_SEC
    return out


@app.get("/api/planner/glidepath/merchants", tags=["planning"])
def get_planner_glidepath_merchants(site: str):
    """Per-merchant month-over-month PE at a site, grouped Pipeline / Existing
    (lazy-loaded when a glide-path row is expanded)."""
    from backend.network_planner import glidepath_merchants
    occ = _planner_occ_payload()
    return glidepath_merchants(occ, site)


class ReliefRequest(BaseModel):
    # None → build_relief_plan's own default (backend.status.AT_RISK_PCT, the
    # single source of truth for capacity-status thresholds). Not hardcoded
    # here so this can't silently drift from status.py — see CLAUDE.md.
    target_pct: float | None = None


@app.post("/api/planner/auto-rebalance", tags=["planning"])
def post_planner_auto_rebalance(req: ReliefRequest):
    """Expansion-first auto-rebalance over the PE glide-path. Returns a relief
    plan (scenario-ready proposals + dated action queue + unrelievable list)."""
    from backend.network_planner import build_glidepath, build_relief_plan
    from backend.site_occupancy import build_site_occupancy, load_live_pe_capacity
    plan = _planner_plan_provider()
    occ = build_site_occupancy(planning_data=plan)
    live_cap = load_live_pe_capacity()
    gp = build_glidepath(occ, planning_data=plan, live_pe_capacity=live_cap)
    kwargs = {"target_pct": req.target_pct} if req.target_pct is not None else {}
    return build_relief_plan(gp, occ, **kwargs)


import re as _re

_MON_MAP = {'jan':'01','feb':'02','mar':'03','apr':'04','may':'05','jun':'06',
            'jul':'07','aug':'08','sep':'09','oct':'10','nov':'11','dec':'12'}

def _normalize_close_date(val) -> str:
    """Return ISO YYYY-MM-DD string for any close-date value, or '' if unparseable."""
    if not val or str(val) in ("None", "NaT", "nan", ""):
        return ""
    s = str(val).strip()
    # Already ISO-ish: 2026-09-01 or 2026-09-01T00:00:00
    if _re.match(r'^\d{4}-\d{2}-\d{2}', s):
        return s[:10]
    # D-mon-YY format: 1-sep-26, 26-apr-26, 28-feb-26
    m = _re.match(r'^(\d{1,2})-([a-z]{3})-(\d{2})$', s, _re.I)
    if m:
        mon = _MON_MAP.get(m.group(2).lower())
        if mon:
            return f"20{m.group(3)}-{mon}-{m.group(1).zfill(2)}"
    # Last resort: let pandas parse it
    try:
        import pandas as _pd2
        return str(_pd2.to_datetime(s, dayfirst=True).date())
    except Exception:
        return ""


@app.get("/api/forecast-ts", tags=["forecast"])
def get_forecast_ts():
    """
    26-week stepped capacity forecast: occupied_now + pipeline arrivals + WRO inbound.
    Outbound depletion is included as a separate delta so the frontend can toggle it.

    Returns raw weekly deltas per site — the frontend computes cumulative projections
    and rollups, allowing it to toggle outbound on/off without re-fetching.

    Pipeline matching: prefers SiteName from the pipeline row (already resolved by SQL),
    falls back to FulfillmentCenterId lookup. Outbound rate = (units × cube_per_unit) / 7
    capped at the WRO coverage period so a stale WRO dataset doesn't skew later weeks.
    """
    import pandas as pd
    from datetime import date, timedelta

    payload       = get_payload()
    sites         = payload.get("sites", [])
    site_history  = payload.get("site_history", [])
    unit_forecast = payload.get("unit_forecast", [])

    # ── Week buckets: this Sunday → +26 weeks ─────────────────────────────────
    today = date.today()
    days_since_sunday = (today.weekday() + 1) % 7   # Mon→1 … Sun→0
    this_sunday = today - timedelta(days=days_since_sunday)
    weeks     = [this_sunday + timedelta(weeks=i) for i in range(26)]
    weeks_str = [w.isoformat() for w in weeks]
    week_set  = set(weeks_str)

    def _snap(dt_date: date) -> str | None:
        """Snap a date to its containing Sunday ISO string, or None if outside horizon."""
        dsun    = (dt_date.weekday() + 1) % 7
        snapped = (dt_date - timedelta(days=dsun)).isoformat()
        return snapped if snapped in week_set else None

    # ── Lookup tables ─────────────────────────────────────────────────────────
    site_map: dict = {}
    for s in sites:
        sn = (s.get("SiteName") or "").strip()
        if sn:
            site_map[sn] = s

    fc_to_site: dict = {}
    for s in sites:
        fc_id = s.get("FulfillmentCenterId")
        sn    = (s.get("SiteName") or "").strip()
        if fc_id and sn:
            try:
                fc_to_site[str(int(float(fc_id)))] = sn
            except (ValueError, TypeError):
                pass

    # Latest occupied cube, cube-per-unit, and fill rate stats per site from site_history
    occ_by_site:           dict = {}
    cpu_by_site:           dict = {}
    tot_reachable_by_site: dict = {}   # Total_reachable_locs (capacity denominator for fill rate)
    occ_reachable_by_site: dict = {}   # Occupied_reachable_locs (current fill numerator)
    skus_by_site:          dict = {}   # dist_SKUs_sum (current SKU count, for density calc)
    if site_history:
        df_h = pd.DataFrame(site_history)
        df_h["weekstart"]               = pd.to_datetime(df_h.get("weekstart",               pd.Series(dtype="object")), errors="coerce")
        df_h["Occ_loc_cube"]            = pd.to_numeric(df_h.get("Occ_loc_cube",            0), errors="coerce").fillna(0)
        df_h["reachable_cube_per_unit"] = pd.to_numeric(df_h.get("reachable_cube_per_unit", 0), errors="coerce").fillna(0)
        df_h["Total_reachable_locs"]    = pd.to_numeric(df_h.get("Total_reachable_locs",    0), errors="coerce").fillna(0)
        df_h["Occupied_reachable_locs"] = pd.to_numeric(df_h.get("Occupied_reachable_locs", 0), errors="coerce").fillna(0)
        df_h["dist_SKUs_sum"]           = pd.to_numeric(df_h.get("dist_SKUs_sum",           0), errors="coerce").fillna(0)
        idx = df_h.dropna(subset=["weekstart"]).groupby("SiteName")["weekstart"].idxmax()
        for _, row in df_h.loc[idx].iterrows():
            sn = str(row.get("SiteName") or "")
            occ_by_site[sn]           = float(row["Occ_loc_cube"])
            cpu_by_site[sn]           = float(row["reachable_cube_per_unit"])
            tot_reachable_by_site[sn] = float(row["Total_reachable_locs"])
            occ_reachable_by_site[sn] = float(row["Occupied_reachable_locs"])
            skus_by_site[sn]          = float(row["dist_SKUs_sum"])

    # ── Organic growth slopes: EW regression over last 90 days ──────────────────
    # Converts loc_cube_util_pct slope (pct/day) → cu ft of organic change per week.
    # Positive = existing inventory growing; negative = declining. Used as a flat
    # weekly delta so the planning model can attribute pp change to organic trend
    # separately from WRO and pipeline inflow.
    organic_slope_by_site: dict = {}   # site_name → slope_pct_per_day
    if site_history:
        import numpy as _np_org
        _df_org = pd.DataFrame(site_history)
        _df_org["weekstart"]        = pd.to_datetime(_df_org.get("weekstart", pd.Series(dtype="object")), errors="coerce")
        _df_org["loc_cube_util_pct"]= pd.to_numeric(_df_org.get("loc_cube_util_pct", 0), errors="coerce").fillna(0)
        _cutoff = pd.Timestamp.now() - pd.Timedelta(days=90)
        _df_org = _df_org[_df_org["weekstart"] >= _cutoff].dropna(subset=["weekstart"])
        for _sn_org, _grp in _df_org.groupby("SiteName"):
            _grp = _grp.sort_values("weekstart")
            if len(_grp) < 3:
                organic_slope_by_site[str(_sn_org)] = 0.0
                continue
            _xs  = (_grp["weekstart"] - _grp["weekstart"].iloc[0]).dt.days.values.astype(float)
            _ys  = _grp["loc_cube_util_pct"].values.astype(float)
            _n   = len(_xs)
            _ws  = _np_org.array([0.5 ** ((_n - 1 - i) / 30.0) for i in range(_n)])
            _wt  = _ws.sum()
            if _wt == 0:
                organic_slope_by_site[str(_sn_org)] = 0.0
                continue
            _mx  = (_ws * _xs).sum() / _wt
            _my  = (_ws * _ys).sum() / _wt
            _var = (_ws * (_xs - _mx) ** 2).sum()
            organic_slope_by_site[str(_sn_org)] = (
                float((_ws * (_xs - _mx) * (_ys - _my)).sum() / _var) if _var > 0 else 0.0
            )

    # ── Regional organic isolation: cap intra-region transfer inflation ────────
    # When a closing site's merchants move to another site in the same region,
    # the absorbing site's regression slope becomes artificially steep because
    # the EW regression treats a one-time absorption as ongoing growth. Fix:
    # compute each region's NET organic change (sum of all site slopes). If the
    # positive slopes exceed the regional net, scale them down proportionally so
    # the region's total projected organic equals the actual net organic change.
    # This preserves negative slopes (exits) unchanged and redistributes the
    # organic budget among growing sites proportionally.
    _region_for_site: dict = {}   # site_name → region
    for _sn_r, _s_r in site_map.items():
        _total_r = float(_s_r.get("Total_cube_capacity") or 0)
        if _total_r <= 0:
            continue
        if (_s_r.get("FulfillmentCenterTypeDesc") or "").strip() == "Hub":
            continue
        _region_for_site[_sn_r] = (_s_r.get("regionname") or "Unknown").strip()

    # Group organic cu ft/week by region
    _org_cuft_by_site: dict = {}   # site → raw organic cu ft/week (before cap)
    _region_sites: dict = {}       # region → [site_names]
    for _sn_o, _slope_o in organic_slope_by_site.items():
        _cap_o = float(site_map.get(_sn_o, {}).get("Total_cube_capacity") or 0)
        _cuft_o = _slope_o * 7.0 * _cap_o / 100.0 if _cap_o > 0 else 0.0
        _org_cuft_by_site[_sn_o] = _cuft_o
        _rgn = _region_for_site.get(_sn_o)
        if _rgn:
            _region_sites.setdefault(_rgn, []).append(_sn_o)

    # Per-region: compute net organic and scale down positive slopes if needed
    organic_cuft_capped: dict = {}   # site → capped organic cu ft/week
    for _rgn, _r_sites in _region_sites.items():
        _pos_total = 0.0   # sum of positive organic cu ft/week
        _neg_total = 0.0   # sum of negative organic cu ft/week (will be ≤ 0)
        for _sn_c in _r_sites:
            _v = _org_cuft_by_site.get(_sn_c, 0.0)
            if _v > 0:
                _pos_total += _v
            else:
                _neg_total += _v
        _net = _pos_total + _neg_total   # region's true net organic change
        # If net is negative or zero, all growth is explained by transfers → zero out
        # If net is positive but less than pos_total, scale positive sites down
        if _pos_total > 0 and _net < _pos_total:
            # Scale factor: how much of the positive growth is truly organic
            # (not explained by decline elsewhere in the region)
            _scale = max(_net, 0.0) / _pos_total
            for _sn_c in _r_sites:
                _v = _org_cuft_by_site.get(_sn_c, 0.0)
                if _v > 0:
                    organic_cuft_capped[_sn_c] = _v * _scale
                else:
                    organic_cuft_capped[_sn_c] = _v   # keep negative slopes as-is
            if _scale < 1.0:
                logger.info(
                    "organic-cap region=%s: pos=%.0f neg=%.0f net=%.0f scale=%.2f sites=%s",
                    _rgn, _pos_total, _neg_total, _net, _scale,
                    [(s, round(_org_cuft_by_site.get(s, 0), 1)) for s in _r_sites if _org_cuft_by_site.get(s, 0) > 0],
                )
        else:
            # No capping needed — net ≥ pos_total (no declining sites in region)
            for _sn_c in _r_sites:
                organic_cuft_capped[_sn_c] = _org_cuft_by_site.get(_sn_c, 0.0)

    # ── Load WRO once: used for dedup pre-scan AND main bucketing loop ─────────
    # WRO and pipeline can double-count the same merchant: a new merchant in
    # pipeline who has already submitted their first WRO appears in both.
    # Solution: build (site, user_id) pairs with future WRO data; the full WRO
    # bucketing loop runs after pipeline, but we need the set here for filtering.
    wro_site_users_prescan: set = set()
    df_wro: pd.DataFrame = pd.DataFrame()
    try:
        from backend.db import load_inbound_wro_from_excel
        df_wro = load_inbound_wro_from_excel()
        if not df_wro.empty:
            df_wro["Date"]         = pd.to_datetime(df_wro.get("Date", pd.Series(dtype="object")), errors="coerce")
            df_wro["Inbound_Cube"] = pd.to_numeric(df_wro.get("Inbound_Cube", 0), errors="coerce").fillna(0)
            for _, _r in df_wro.iterrows():
                _sn = (_r.get("SiteName") or "").strip()
                _dt = _r["Date"].date() if not pd.isna(_r.get("Date")) else None
                _uid = _r.get("UserId")
                if not _sn or _dt is None or _dt < today or _dt.year >= 9999:
                    continue
                if _uid is not None and str(_uid) not in ("", "0", "nan"):
                    wro_site_users_prescan.add((_sn, str(int(float(_uid)))))
    except Exception:
        pass  # dedup is best-effort; failure just means some pipeline rows aren't filtered

    # ── Pipeline: EstimatedCube + merchant detail bucketed by site → week ─────
    # Match on SiteName first (already resolved in SQL), FC_Id as fallback.
    pipe_sw:      dict = {}   # site → week → total cube
    pipe_skus_sw: dict = {}   # site → week → total SKUs arriving (for fill-rate projection)
    merch_sw:     dict = {}   # site → week → [{ company, cube, arrival, stage }]
    try:
        xl   = BASE_DIR / "data" / "fallback.xlsx"
        df_p = pd.read_excel(xl, sheet_name="merchant_pipeline")
        df_p["EstimatedCube"]       = pd.to_numeric(df_p.get("EstimatedCube",       0), errors="coerce").fillna(0)
        df_p["SKUs"]                = pd.to_numeric(df_p.get("SKUs",                0), errors="coerce").fillna(0)
        df_p["FulfillmentCenterId"] = pd.to_numeric(df_p.get("FulfillmentCenterId", 0), errors="coerce").fillna(0)
        df_p["expected_arrival"]    = pd.to_datetime(df_p.get("expected_arrival",    pd.Series(dtype="object")), errors="coerce")
        df_p = _dedup_pipeline(df_p)
        # Use pipeline_freshness from SQL to gate rows.
        # Stale = >120 days past (likely already live — would double-count occupancy).
        # Future = >120 days out (keep in forecast as a later-week arrival).
        # Active / Unknown = include normally.
        for _, row in df_p.iterrows():
            if pd.isna(row.get("expected_arrival")) and str(row.get("pipeline_freshness","")) != "Future":
                continue
            freshness = str(row.get("pipeline_freshness") or "Unknown")
            if freshness == "Stale":
                continue   # likely already live — would double-count
            # Prefer SiteName from the pipeline row itself
            sn = (str(row.get("SiteName") or "")).strip()
            if not sn or sn not in site_map:
                fc_key = str(int(row["FulfillmentCenterId"])) if row["FulfillmentCenterId"] > 0 else None
                sn     = fc_to_site.get(fc_key, "") if fc_key else ""
            if not sn or sn not in site_map:
                continue
            # Dedup: skip pipeline rows for merchants who already have a confirmed future
            # WRO at this site — those are counted in the WRO deltas, so adding pipeline
            # on top would double-count the same inbound inventory.
            uid_raw = row.get("UserId")
            if uid_raw is not None and str(uid_raw) not in ("", "0", "nan"):
                try:
                    uid_str = str(int(float(uid_raw)))
                    if (sn, uid_str) in wro_site_users_prescan:
                        continue
                except (ValueError, TypeError):
                    pass
            # Determine week bucket.
            # Stale merchants (>120 days past) are already excluded above.
            # Active merchants with a past arrival date: keep in the drill-down (visibility)
            # but DO NOT add their cube to the projection. Past arrivals are likely already
            # receiving inventory counted in occupied_now — projecting them again at week 0
            # causes a ~10pp artificial spike followed by flat lines for the rest of the horizon.
            arr_date = row["expected_arrival"].date() if not pd.isna(row.get("expected_arrival")) else None
            if arr_date is None:
                continue
            is_overdue = arr_date < this_sunday
            if is_overdue:
                arr_date = this_sunday   # pin to current week for drill-down display only
            wk = _snap(arr_date)
            if not wk:
                continue
            # Cube projection: only for FUTURE arrivals (not overdue).
            # Use EstimatedCube; fall back to PEs × 60 when cube is missing.
            # Overdue merchants appear in the drill-down but don't inflate projection.
            raw_cube = float(row["EstimatedCube"]) if row["EstimatedCube"] > 0 else 0.0
            raw_pes  = float(row.get("PEs") or 0)
            est_cube = raw_cube if raw_cube > 0 else raw_pes * 60.0
            if est_cube > 0 and not is_overdue:
                pipe_sw.setdefault(sn, {})
                pipe_sw[sn][wk] = pipe_sw[sn].get(wk, 0) + est_cube
            # Always add to merchant list so overdue arrivals appear in drill-down
            merch_sw.setdefault(sn, {}).setdefault(wk, []).append({
                "company":  str(row.get("CompanyName") or ""),
                "cube":     round(est_cube, 1) if not is_overdue else 0,
                "cube_est": raw_cube == 0 and raw_pes > 0,   # flag: cube derived from PE
                "arrival":  row["expected_arrival"].strftime("%Y-%m-%d"),
                "stage":    str(row.get("stage") or "") + (" [overdue]" if is_overdue else ""),
                "pes":      round(raw_pes, 1),
                "skus":     int(row.get("SKUs") or 0),
                "overdue":  is_overdue,
            })
            # Fill-rate projection: only for future arrivals
            sku_count = int(row.get("SKUs") or 0)
            if sku_count > 0 and not is_overdue:
                pipe_skus_sw.setdefault(sn, {})
                pipe_skus_sw[sn][wk] = pipe_skus_sw[sn].get(wk, 0) + sku_count
    except Exception as e:
        logger.warning("forecast-ts: pipeline load failed: %s", e)

    # ── WRO inbound: Inbound_Cube bucketed by site → week ────────────────────
    # Only include FUTURE-dated WROs (>= today). Past-dated rows are either already
    # received (already counted in occupied_now) or stale — projecting them into
    # week 0 caused an artificial spike followed by flat lines for the rest of the
    # horizon. No-ETA rows (year=9999) are dropped for the same reason: an unknown
    # arrival date is not actionable in a week-by-week forecast.
    wro_sw: dict = {}
    wro_last_week: str = ""   # last week with ANY WRO data across all sites
    # Track (site, user_id) pairs that have confirmed future WROs so we can
    # deduplicate against pipeline (same merchant counted in both → double-count).
    wro_site_users: set = set()   # {(site_name, user_id_str)}
    try:
        # df_wro was loaded above for the dedup pre-scan; reuse it instead of
        # re-reading the Excel sheet. Date / Inbound_Cube were already coerced.
        if not df_wro.empty:
            skipped_past, kept_future = 0, 0
            for _, row in df_wro.iterrows():
                sn = (row.get("SiteName") or "").strip()
                if not sn or pd.isna(row["Date"]) or row["Inbound_Cube"] <= 0:
                    continue
                dt = row["Date"].date()
                # Skip past-dated and no-ETA rows — only future arrivals are meaningful
                if dt < today or dt.year >= 9999:
                    skipped_past += 1
                    continue
                kept_future += 1
                wk = _snap(dt)
                if not wk:
                    continue
                wro_sw.setdefault(sn, {})
                wro_sw[sn][wk] = wro_sw[sn].get(wk, 0) + row["Inbound_Cube"]
                if not wro_last_week or wk > wro_last_week:
                    wro_last_week = wk
                # Record merchant for dedup — UserId may be int or float from Excel
                uid = row.get("UserId")
                if uid is not None and str(uid) not in ("", "0", "nan"):
                    wro_site_users.add((sn, str(int(float(uid)))))
            logger.info("forecast-ts WRO filter: today=%s skipped_past=%d kept_future=%d wro_site_users=%d",
                        today, skipped_past, kept_future, len(wro_site_users))
    except Exception as e:
        logger.warning("forecast-ts: WRO load failed: %s", e)

    # ── Outbound depletion: daily units × cube_per_unit, bucketed by site/week ─
    # Important: WRO data typically covers only ~6–8 weeks. Subtracting 26 weeks
    # of outbound against only 6–8 weeks of WRO makes sites appear to drain to 0.
    # We return raw outbound deltas so the frontend can toggle them — but the
    # cumulative shown by default (outbound OFF) is more meaningful for planning.
    out_sw: dict = {}
    if unit_forecast:
        df_uf = pd.DataFrame(unit_forecast)
        df_uf["Date"]                   = pd.to_datetime(df_uf.get("Date",                   pd.Series(dtype="object")), errors="coerce")
        df_uf["Total_Forecasted_Units"] = pd.to_numeric(df_uf.get("Total_Forecasted_Units",  0), errors="coerce").fillna(0)
        df_uf = df_uf[df_uf["Date"] >= pd.Timestamp(today)]
        for _, row in df_uf.iterrows():
            if pd.isna(row["Date"]) or row["Total_Forecasted_Units"] <= 0:
                continue
            try:
                fc_key = str(int(float(row["FC_Id"]))) if row.get("FC_Id") is not None else None
            except (ValueError, TypeError):
                fc_key = None
            sn  = fc_to_site.get(fc_key) if fc_key else None
            cpu = cpu_by_site.get(sn, 0) if sn else 0
            if not sn or cpu <= 0:
                continue
            wk = _snap(row["Date"].date())
            if not wk:
                continue
            out_sw.setdefault(sn, {})
            out_sw[sn][wk] = out_sw[sn].get(wk, 0) + row["Total_Forecasted_Units"] * cpu

    # ── Per-site output: raw deltas (no pre-computed cumulative) ──────────────
    # The frontend computes cumulative so it can toggle outbound on/off.
    # Fill rate projection uses SKU density = current_SKUs / occupied_reachable_locs
    # to estimate how many new reachable locations new pipeline SKUs will require.
    DEFAULT_SKU_DENSITY = 3.0  # SKUs per location when no occupancy data (matches slotting engine)
    site_out: dict = {}
    for sn, s in site_map.items():
        total_cap = float(s.get("Total_cube_capacity") or 0)
        if total_cap <= 0:
            continue
        if (s.get("FulfillmentCenterTypeDesc") or "").strip() == "Hub":
            continue   # Hubs are cross-dock / transit nodes — no stored inventory
        occ_now   = occ_by_site.get(sn, float(s.get("Occ_loc_cube") or 0))
        region    = (s.get("regionname") or "Unknown").strip()
        tot_reach = tot_reachable_by_site.get(sn, 0.0)
        occ_reach = occ_reachable_by_site.get(sn, 0.0)
        cur_skus  = skus_by_site.get(sn, 0.0)

        # SKU density: how many SKUs fit per occupied reachable location
        sku_density = (cur_skus / occ_reach) if occ_reach > 0 else DEFAULT_SKU_DENSITY

        p_wk  = pipe_sw.get(sn, {})
        ps_wk = pipe_skus_sw.get(sn, {})
        w_wk  = wro_sw.get(sn, {})
        o_wk  = out_sw.get(sn, {})
        m_wk  = merch_sw.get(sn, {})

        # Organic cu ft added per week — uses region-capped value to isolate
        # intra-region transfers from true organic growth (see regional isolation block above)
        organic_cuft_wk = round(organic_cuft_capped.get(sn, 0.0), 1)

        deltas = []
        for wk in weeks_str:
            pipe_skus = ps_wk.get(wk, 0)
            deltas.append({
                "w":             wk,
                "pipeline":      round(p_wk.get(wk, 0), 1),
                "wro":           round(w_wk.get(wk, 0), 1),
                "organic":       organic_cuft_wk,
                "outbound":      round(o_wk.get(wk, 0), 1),
                # Estimated reachable locs consumed by new pipeline SKUs arriving this week
                "pipeline_locs": round(pipe_skus / sku_density, 1) if pipe_skus > 0 else 0,
                "merchants":     m_wk.get(wk, []),
            })

        _cd = s.get("CloseOrContractEndDate")
        _close_date = _normalize_close_date(_cd)
        site_out[sn] = {
            "region":             region,
            "fc_id":              s.get("FulfillmentCenterId"),
            "total_cube":         round(total_cap),
            "occupied_now":       round(occ_now, 1),
            "occupied_now_pct":   round(occ_now / total_cap * 100, 2),
            # Fill rate baseline (can exceed 100%)
            "total_reachable_locs":    round(tot_reach),
            "occupied_reachable_locs": round(occ_reach),
            "fill_rate_now_pct":       round(occ_reach / tot_reach * 100, 2) if tot_reach > 0 else 0,
            "sku_density":             round(sku_density, 2),
            "deltas":             deltas,
            # Exit date — used by planning engine to adjust capacity denominator
            "close_date":         _close_date,
        }

    # ── Inject new site launches as synthetic zero-start sites ────────────────
    # Sites opening in the future have no occupancy yet — they appear in the FTS
    # table starting at their open week at 0% util, giving a full capacity view.
    # Cube estimate comes from "Est. CuFt SB Storage Avail." in Site Plan.xlsx.
    try:
        sf_data = get_site_forecast()
        for lc in _filter_launches(sf_data.get("launches", [])):
            open_date = str(lc.get("open_date") or "")[:10]
            cuft      = float(lc.get("cuft") or 0)
            region    = lc.get("region") or "Unknown"
            name      = str(lc.get("name") or "").strip()
            if not open_date or cuft <= 0 or not name:
                continue
            if (lc.get("location_type") or "").strip() == "Hub":
                continue   # Hubs don't store inventory
            if open_date <= today.isoformat():
                continue   # already open — should be in site_out already
            if name in site_out:
                continue   # already tracked (shouldn't happen for future launches)
            # Build all-zero deltas; util starts at 0% on open week
            site_out[name] = {
                "region":              region,
                "fc_id":               None,
                "total_cube":          round(cuft),
                "occupied_now":        0,
                "occupied_now_pct":    0,
                "total_reachable_locs":    0,
                "occupied_reachable_locs": 0,
                "fill_rate_now_pct":       0,
                "sku_density":             0,
                "deltas":              [{"w": wk, "pipeline": 0, "wro": 0, "outbound": 0, "pipeline_locs": 0, "merchants": []} for wk in weeks_str],
                "close_date":          "",
                "open_date":           open_date,   # FTS uses this to suppress weeks before launch
                "is_launch":           True,
            }
    except Exception as _le:
        logger.warning("forecast-ts: could not inject launch sites: %s", _le)

    # ── Apply Site Plan close dates + enrich with contract/virtual flags ─────
    # DB CloseOrContractEndDate often contains contract renewal dates (not exits),
    # e.g. LAX-1/LAS-1 show 2026-05-31 which are lease renewals, not exits.
    # Site Plan.xlsx closing lists are manually curated by the ops team — treat
    # them as the definitive exit list. All DB close dates are cleared and replaced
    # with Site Plan data only. Sites absent from the Site Plan get close_date="".
    try:
        _sf2 = get_site_forecast()
        _close_map = {}   # airport_upper → close_date_str
        for _entry in (_sf2.get("closing_2026", []) + _sf2.get("closing_2027", [])):
            _ap = str(_entry.get("airport") or "").strip().upper()
            _cd = str(_entry.get("close_date") or "")[:10]
            if _ap and _cd:
                _close_map[_ap] = _cd

        # Build enrichment map: airport_code → contract/virtual flags from site directory
        from backend.db import load_site_directory
        _dir_map = {}   # airport_upper → {contractual_end_date, is_virtual, is_merchant_specific}
        for _entry in load_site_directory():
            _ap = str(_entry.get("airport_code") or "").strip().upper()
            if _ap:
                _dir_map[_ap] = {
                    "contractual_end_date": str(_entry.get("contractual_end_date") or "")[:10] or "",
                    "is_virtual":           bool(_entry.get("is_virtual", False)),
                    "is_merchant_specific": bool(_entry.get("is_merchant_specific", False)),
                }

        for _sn, _sd in site_out.items():
            if _sd.get("is_launch"):
                continue
            _token = _sn.split()[0].upper()
            # Always override: Site Plan entry if found, else clear the DB date
            _sd["close_date"] = _close_map.get(_token, "")
            # Enrich with contract/virtual data
            _info = _dir_map.get(_token, {})
            _sd["contractual_end_date"] = _info.get("contractual_end_date", "")
            _sd["is_virtual"]           = _info.get("is_virtual", False)
            _sd["is_merchant_specific"] = _info.get("is_merchant_specific", False)

        logger.info("forecast-ts: set Site Plan close dates (%d exits mapped, %d dir entries)",
                    len(_close_map), len(_dir_map))
    except Exception as _cde:
        logger.warning("forecast-ts: could not apply Site Plan close dates: %s", _cde)

    return {
        "weeks":         weeks_str,
        "wro_last_week": wro_last_week,   # frontend uses this to warn when WRO data runs out
        "sites":         site_out,
        "site_count":    len(site_out),
    }


def _dedup_pipeline(df: "pd.DataFrame") -> "pd.DataFrame":
    """
    Enforce exactly 1 row per merchant × FC (FC-assigned) or merchant × Region (region-only).

    merchant_pipeline.sql Part B expands region-only JIRA tickets to every active-receiving
    site in the requested region — producing N rows with N different SiteNames all carrying
    the same PE/cube demand.  That inflates totals N× in the pipeline panel and forecast-ts.

    Rules:
      FC-assigned  ('FC Assigned', 'SF FC Assigned') — pass through untouched; SQL already
                   deduplicates to 1 row per (UserId, FulfillmentCenterId).
      Region-only  (everything else) — collapse to 1 row per (UserId, Region), keep the
                   highest-PEs row, and clear the artificially expanded SiteName /
                   FulfillmentCenterId so downstream code treats them as unresolved.
    """
    import pandas as _pd
    FC_TYPES = {"FC Assigned", "SF FC Assigned"}
    if "assignment_type" not in df.columns:
        return df
    fc_rows     = df[df["assignment_type"].isin(FC_TYPES)].copy()
    region_rows = df[~df["assignment_type"].isin(FC_TYPES)].copy()
    if not region_rows.empty:
        region_rows = (
            region_rows
            .sort_values("PEs", ascending=False)
            .drop_duplicates(subset=["UserId", "Region"], keep="first")
        )
        region_rows["SiteName"]            = None
        region_rows["FulfillmentCenterId"] = 0
    return _pd.concat([fc_rows, region_rows], ignore_index=True)


def _upsert_pipeline_to_excel(df_live):
    """Replace the merchant_pipeline sheet in fallback.xlsx with latest data."""
    import shutil, tempfile
    import pandas as pd
    from backend.db import EXCEL_FILE, _excel_write_lock

    if not EXCEL_FILE.exists() or df_live is None or df_live.empty:
        return
    try:
        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)
            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_live.to_excel(writer, sheet_name="merchant_pipeline", index=False)
            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel merchant_pipeline sheet updated: %d rows", len(df_live))
    except Exception as e:
        logger.error("merchant_pipeline Excel upsert failed (non-fatal): %s", e)


# ─────────────────────────────────────────────────────────────────────────────
# EMAIL ALERT ENDPOINT
# ─────────────────────────────────────────────────────────────────────────────

# Recipients are loaded from ALERT_RECIPIENTS in .env (comma-separated).
# Example: ALERT_RECIPIENTS=alice@example.com,bob@example.com
# Falls back to empty list if not configured — endpoint will return 0 sent.
def _get_alert_recipients() -> list[str]:
    return settings.alert_recipients_list

class BriefRequest(BaseModel):
    regions: list[str]
    mode: str = "regional"   # "regional" or "network"

@app.post("/api/generate-brief")
def generate_brief(req: BriefRequest):
    """
    Generate a capacity brief .docx for the requested regions.
    mode="regional" (default): one detailed section per region.
    mode="network": single-page network summary for S-team (launches + exits + watch list).
    Reads from the cached payload so no extra DB queries are needed.
    Returns the file as an octet-stream download.
    """
    if not req.regions:
        raise HTTPException(status_code=400, detail="At least one region required")
    try:
        from backend.brief_builder import build_brief
        payload = get_payload()
        # Attach inbound WRO data (not in main payload cache — loaded separately)
        try:
            from backend.db import load_inbound_wro_from_excel
            payload = {**payload, "inbound_wro": to_records(load_inbound_wro_from_excel())}
        except Exception as we:
            logger.warning("generate-brief: could not load inbound WRO data: %s", we)
            payload = {**payload, "inbound_wro": []}

        # Load planning projections (W13/W26 per region) for escalation section
        brief_planning: dict = {}
        try:
            from backend.planning import build_planning_data
            _brief_sf = get_site_forecast()
            _brief_launches = _filter_launches(_brief_sf.get("launches", []))
            brief_planning = build_planning_data(get_forecast_ts(), launches=_brief_launches)
        except Exception as pe:
            logger.warning("generate-brief: could not load planning data: %s", pe)

        # Load pipeline rows for merchant arrival callouts
        brief_pipeline: list = []
        try:
            import pandas as _pd
            _xl = Path(__file__).parent.parent / "data" / "fallback.xlsx"
            _df_p = _pd.read_excel(_xl, sheet_name="merchant_pipeline")
            for col in ["SKUs", "PEs", "EstimatedCube", "FulfillmentCenterId"]:
                if col in _df_p.columns:
                    _df_p[col] = _pd.to_numeric(_df_p[col], errors="coerce").fillna(0)
            brief_pipeline = _dedup_pipeline(_df_p).to_dict("records")
        except Exception as pe:
            logger.warning("generate-brief: could not load pipeline: %s", pe)

        # Inject forecast_ts into payload so brief_builder can access it without
        # importing from main (avoids circular import issues during hot-reload).
        try:
            payload = {**payload, "forecast_ts": get_forecast_ts()}
        except Exception:
            pass
        doc_bytes = build_brief(payload, req.regions, mode=req.mode,
                                planning=brief_planning, pipeline_rows=brief_pipeline)
        from datetime import date
        if req.mode == "network":
            filename = f"network_capacity_brief_{date.today()}.docx"
        else:
            region_slug = req.regions[0].replace(" ", "_") if len(req.regions) == 1 else f"{len(req.regions)}_regions"
            filename = f"capacity_brief_{region_slug}_{date.today()}.docx"
        return StreamingResponse(
            iter([doc_bytes]),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        logger.error("generate-brief error: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


class AlertEmailRequest(BaseModel):
    subject: str
    html_body: str

@app.post("/api/send-alert-email")
async def send_alert_email(req: AlertEmailRequest):
    """
    Send the capacity alert digest email to the configured recipients.
    Uses Python smtplib — configure SMTP host via env vars or falls back to localhost.
    """
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    smtp_host = settings.smtp_host
    smtp_port = settings.smtp_port
    smtp_user = settings.smtp_user
    smtp_pass = settings.smtp_pass
    from_addr = settings.smtp_from

    errors = []
    sent   = []
    recipients = _get_alert_recipients()

    for recipient in recipients:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = req.subject
            msg["From"]    = from_addr
            msg["To"]      = recipient
            msg.attach(MIMEText(req.html_body, "html"))

            if smtp_user and smtp_pass:
                # Port 465 → SMTP_SSL; port 587 (Office365/Gmail) → STARTTLS
                if smtp_port == 465:
                    with smtplib.SMTP_SSL(smtp_host, smtp_port) as server:
                        server.login(smtp_user, smtp_pass)
                        server.sendmail(from_addr, [recipient], msg.as_string())
                else:
                    with smtplib.SMTP(smtp_host, smtp_port) as server:
                        server.ehlo()
                        server.starttls()
                        server.login(smtp_user, smtp_pass)
                        server.sendmail(from_addr, [recipient], msg.as_string())
            else:
                with smtplib.SMTP(smtp_host, smtp_port) as server:
                    server.sendmail(from_addr, [recipient], msg.as_string())

            sent.append(recipient)
            logger.info("Alert email sent to %s", recipient)
        except Exception as e:
            errors.append({"recipient": recipient, "error": str(e)})
            logger.error("Failed to send alert email to %s: %s", recipient, e)

    if errors and not sent:
        raise HTTPException(status_code=500, detail={"errors": errors})

    return {
        "status":  "ok" if not errors else "partial",
        "sent":    sent,
        "errors":  errors,
        "recipients": recipients,
    }


# ─────────────────────────────────────────────────────────────────────────────
# ADMIN NOTES
# ─────────────────────────────────────────────────────────────────────────────

from backend.admin_notes import (
    list_notes, create_note, update_note, delete_note
)


class NoteCreate(BaseModel):
    scope:  str = "site"   # site | region | network
    target: str = ""       # site name, region name, or "network"
    type:   str = "info"   # action | info | warning | exit
    text:   str
    author: str = "Admin"


class NoteUpdate(BaseModel):
    text:   str | None = None
    type:   str | None = None
    scope:  str | None = None
    target: str | None = None
    author: str | None = None


@app.get("/api/admin/notes", tags=["admin"])
def get_notes():
    return {"notes": list_notes()}


@app.post("/api/admin/notes", tags=["admin"])
def post_note(req: NoteCreate):
    note = create_note(
        scope=req.scope,
        target=req.target,
        note_type=req.type,
        text=req.text,
        author=req.author,
    )
    return {"note": note}


@app.put("/api/admin/notes/{note_id}", tags=["admin"])
def put_note(note_id: str, req: NoteUpdate):
    updates = {k: v for k, v in req.dict().items() if v is not None}
    updated = update_note(note_id, **updates)
    if updated is None:
        raise HTTPException(status_code=404, detail="Note not found")
    return {"note": updated}


@app.delete("/api/admin/notes/{note_id}", tags=["admin"])
def del_note(note_id: str):
    if not delete_note(note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"status": "deleted"}


# ─────────────────────────────────────────────────────────────────────────────
# CHAT AGENT
# ─────────────────────────────────────────────────────────────────────────────

def _build_chat_system_prompt(payload: dict, pipeline_rows: list = None, planning: dict = None,
                              site_forecast: dict = None, inbound_wro_rows: list = None) -> str:
    """Build a context-rich system prompt from the live dashboard payload.

    payload:          /api/all response (sites=list, regions=list)
    pipeline_rows:    from get_merchant_pipeline() — list of dicts
    planning:         from build_planning_data() — dict with network/regions/sites/alerts
    site_forecast:    from get_site_forecast() — launches, closures, sq ft timeline
    inbound_wro_rows: from load_inbound_wro_from_excel() — future cube arriving per site
    """
    lines = [
        "You are a capacity intelligence assistant for ShipBob's fulfillment network.",
        "Answer questions using ONLY the live dashboard data provided below.",
        "Be concise and direct. Use specific numbers. Do not speculate beyond the data.",
        "ADMIN NOTES RULE: Admin notes are supplementary context — they do NOT replace or filter data.",
        "Always answer from the full dataset first, then annotate relevant sites with their admin note inline.",
        "Example: '- **ABE-1** 93.8% [EXIT: decommission in progress]'.",
        "NEVER limit a response to only sites that have admin notes.",
        "When asked about 'site exits', 'decommissions', or 'which sites should exit':",
        "  1. Show ALL needs-fill sites (<60% util) AND all at-risk sites from the data — these are all candidates.",
        "  2. For any site that has an EXIT or WARNING admin note, append that note inline.",
        "  3. Summarise how many are formally flagged via admin notes vs how many are data-driven candidates.",
        "FORMATTING RULES — strictly follow these:",
        "  - Never use markdown tables. Never use | pipe characters for tables.",
        "  - Never use markdown headers (##, ###).",
        "  - Use plain bullet points (•) or dashes (-) for lists.",
        "  - Bold key terms or site names with **text** sparingly.",
        "  - Keep responses short — 3–8 sentences or a short bullet list.",
        "  - Write conversationally, like a colleague answering a quick question.",
        "Today's date: " + datetime.now().strftime("%Y-%m-%d"),
    ]

    # ── Regional summary ────────────────────────────────────────────────────
    regions_list = payload.get("regions", [])
    if regions_list:
        lines.append("\n=== REGIONAL UTILISATION (median Loc Cube Util %) ===")
        for rd in sorted(regions_list, key=lambda x: x.get("regionname", "")):
            lines.append(
                f"  {rd.get('regionname','?')}: "
                f"util={rd.get('med_loc_cube_util','?')}% "
                f"fill={rd.get('med_loc_fill','?')}% "
                f"sites={rd.get('sites','?')}"
            )

    # ── Per-site utilisation ────────────────────────────────────────────────
    # `sites` in payload is the full history; get the latest row per site
    sites_list = payload.get("sites", [])
    if sites_list:
        # Dedupe to latest week per site
        seen: dict[str, dict] = {}
        for row in sites_list:
            sn = row.get("SiteName", "")
            if sn not in seen or str(row.get("weekstart","")) > str(seen[sn].get("weekstart","")):
                seen[sn] = row

        site_rows = sorted(seen.values(), key=lambda x: -(float(x.get("loc_cube_util_pct") or 0)))

        at_risk   = [s for s in site_rows if (s.get("loc_cube_util_pct") or 0) >= 85]
        watch     = [s for s in site_rows if 75 <= (s.get("loc_cube_util_pct") or 0) < 85]
        needs_fill= [s for s in site_rows if (s.get("loc_cube_util_pct") or 0) < 60]

        if at_risk:
            lines.append(f"\n=== AT-RISK SITES (≥85% Loc Cube Util) — {len(at_risk)} sites ===")
            for s in at_risk:
                lines.append(
                    f"  {s['SiteName']} ({s.get('regionname','?')}): "
                    f"util={s.get('loc_cube_util_pct','?')}% fill={s.get('loc_fill_pct','?')}%"
                )

        if watch:
            lines.append(f"\n=== WATCH SITES (75–85%) — {len(watch)} sites ===")
            for s in watch:
                lines.append(
                    f"  {s['SiteName']} ({s.get('regionname','?')}): "
                    f"util={s.get('loc_cube_util_pct','?')}% fill={s.get('loc_fill_pct','?')}%"
                )

        if needs_fill:
            lines.append(f"\n=== NEEDS-FILL SITES (<60%) — {len(needs_fill)} sites ===")
            for s in needs_fill[:10]:
                lines.append(
                    f"  {s['SiteName']} ({s.get('regionname','?')}): "
                    f"util={s.get('loc_cube_util_pct','?')}% fill={s.get('loc_fill_pct','?')}%"
                )

        lines.append(f"\n=== ALL SITES ({len(site_rows)} total, sorted by util desc) ===")
        for s in site_rows:
            lines.append(
                f"  {s['SiteName']} ({s.get('regionname','?')}): "
                f"util={s.get('loc_cube_util_pct','?')}% "
                f"fill={s.get('loc_fill_pct','?')}% "
                f"product={s.get('product_cube_pct','?')}%"
            )

        # ── Site capability flags ────────────────────────────────────────────
        def _truthy(v):
            return str(v).strip() not in ("", "0", "0.0", "False", "None", "NaN", "nan", "No", "NO")

        cap_lines = []
        for s in site_rows:
            sn = s.get("SiteName", "?")
            tags = []
            if _truthy(s.get("GMP_GFSI_flag")):       tags.append("GMP/GFSI")
            if _truthy(s.get("WC_Haz_flag")):          tags.append("Hazmat")
            if _truthy(s.get("WC_DG_flag")):           tags.append("DG")
            if _truthy(s.get("WC_Class2_flag")):       tags.append("DG-Class2")
            if _truthy(s.get("WC_Class3_flag")):       tags.append("DG-Class3")
            if _truthy(s.get("WC_Class4_9_flag")):     tags.append("DG-Class4-9")
            if _truthy(s.get("WC_TempControl_flag")):  tags.append("TempControl")
            if _truthy(s.get("WC_B2B_flag")):          tags.append("B2B")
            if tags:
                cap_lines.append(f"  {sn}: {', '.join(tags)}")
        if cap_lines:
            lines.append(f"\n=== SITE CAPABILITY FLAGS (only sites with at least one flag) ===")
            lines.extend(cap_lines)
        else:
            lines.append("\n=== SITE CAPABILITY FLAGS === (none returned — universe data may be missing)")

    # ── Merchant pipeline ───────────────────────────────────────────────────
    if pipeline_rows:
        from datetime import date as _date
        today = _date.today()
        active = []
        for r in pipeline_rows:
            freshness = str(r.get("pipeline_freshness", "Active") or "Active").strip()
            if freshness == "Active":
                active.append(r)
        active.sort(key=lambda x: -(float(x.get("EstimatedCube", 0) or 0)))
        if active:
            lines.append(f"\n=== ACTIVE MERCHANT PIPELINE (top 20 by cube, {len(active)} total) ===")
            for r in active[:20]:
                lines.append(
                    f"  {r.get('CompanyName','?')} → {r.get('SiteName','?')}: "
                    f"{r.get('EstimatedCube','?')} cuft, "
                    f"arrive {r.get('EstimatedArrivalDate', r.get('expected_arrival','?'))}, "
                    f"stage={r.get('Stage', r.get('stage','?'))}"
                )

    # ── Week-over-week merchant movers ───────────────────────────────────────
    user_history = payload.get("user_site_history", [])
    if user_history:
        from collections import defaultdict as _dd
        # Build UserId → CompanyName lookup from merchant_dim
        name_map = {str(m.get("UserId", "")): m.get("CompanyName", "")
                    for m in payload.get("merchant_dim", []) if m.get("CompanyName")}
        # Aggregate cube by (UserId, SiteName, week) — sum across TypeId rows
        week_cube: dict = _dd(lambda: _dd(float))
        for r in user_history:
            uid  = str(r.get("UserId", ""))
            site = r.get("SiteName", "?")
            week = str(r.get("weekstart", "") or "")[:10]
            if week:
                week_cube[(uid, site)][week] += float(r.get("Product_cube_stored") or 0)
        all_weeks = sorted({str(r.get("weekstart", "") or "")[:10]
                            for r in user_history if r.get("weekstart")})
        if len(all_weeks) >= 2:
            latest_wk, prior_wk = all_weeks[-1], all_weeks[-2]
            deltas = []
            for (uid, site), wk_data in week_cube.items():
                curr  = wk_data.get(latest_wk, 0.0)
                prev  = wk_data.get(prior_wk,  0.0)
                delta = curr - prev
                if abs(delta) > 1.0:
                    name = name_map.get(uid) or ("User " + uid)
                    deltas.append((name, site, delta, curr))
            deltas.sort(key=lambda x: -abs(x[2]))
            gainers = [(n, s, d, c) for n, s, d, c in deltas if d > 0][:10]
            losers  = [(n, s, d, c) for n, s, d, c in deltas if d < 0][:10]
            if gainers or losers:
                lines.append(f"\n=== TOP WoW MERCHANT MOVERS ({prior_wk} → {latest_wk}) ===")
                if gainers:
                    lines.append("  GAINING (cube added):")
                    for name, site, delta, curr in gainers:
                        lines.append(f"    {name} @ {site}: +{round(delta,1)} cu ft (now {round(curr,1)} cu ft)")
                if losers:
                    lines.append("  LOSING (cube reduced):")
                    for name, site, delta, curr in losers:
                        lines.append(f"    {name} @ {site}: {round(delta,1)} cu ft (now {round(curr,1)} cu ft)")

            # ── Significant step changes across the full 30-day window ─────────
            # Scans every consecutive date pair so the agent can answer
            # "which merchant caused the spike on [specific date]?"
            step_changes = []
            for i in range(1, len(all_weeks)):
                d1, d2 = all_weeks[i - 1], all_weeks[i]
                for (uid, site), wk_data in week_cube.items():
                    v1 = wk_data.get(d1, 0.0)
                    v2 = wk_data.get(d2, 0.0)
                    delta = v2 - v1
                    # Only surface large single-day moves (≥200 cu ft)
                    if abs(delta) >= 200:
                        name = name_map.get(uid) or ("User " + uid)
                        step_changes.append((name, site, d1, d2, delta, v2))
            step_changes.sort(key=lambda x: -abs(x[4]))
            if step_changes:
                lines.append(f"\n=== SIGNIFICANT MERCHANT STEP CHANGES (last 30 days, ≥200 cu ft) ===")
                for name, site, d1, d2, delta, curr in step_changes[:25]:
                    sign = "+" if delta > 0 else ""
                    lines.append(f"  {d1}→{d2} | {name} @ {site}: {sign}{round(delta,1)} cu ft (→ {round(curr,1)} cu ft)")

    # ── Planning projections ────────────────────────────────────────────────
    if planning:
        net = planning.get("network", {})
        lines.append("\n=== PLANNING PROJECTIONS ===")
        if net:
            lines.append(
                f"  Network now={net.get('current_pct','?')}% "
                f"→ W13={net.get('w13_pct','?')}% ({net.get('st_status','?')}) "
                f"→ W26={net.get('w26_pct','?')}% ({net.get('mt_status','?')})"
            )
        plan_regions = planning.get("regions", {})
        for rn, rv in plan_regions.items():
            lines.append(
                f"  {rn}: now={rv.get('current_pct','?')}% "
                f"→ W13={rv.get('w13_pct','?')}% ({rv.get('st_status','?')}) "
                f"→ W26={rv.get('w26_pct','?')}% ({rv.get('mt_status','?')})"
            )
        st = planning.get("short_term", {})
        mt = planning.get("mid_term", {})
        if st.get("at_risk"):
            lines.append("  ST at-risk: " + ", ".join(
                f"{s['site']} ({s.get('proj_pct','?')}%)" for s in st["at_risk"][:10]
            ))
        if mt.get("at_risk"):
            lines.append("  MT at-risk: " + ", ".join(
                f"{s['site']} ({s.get('proj_pct','?')}%)" for s in mt["at_risk"][:10]
            ))
        if st.get("needs_fill"):
            lines.append("  ST needs-fill: " + ", ".join(
                f"{s['site']} ({s.get('proj_pct','?')}%)" for s in st["needs_fill"][:8]
            ))

    # ── Inbound WRO: future cube arriving per site ──────────────────────────
    if inbound_wro_rows:
        today_str = datetime.now().strftime("%Y-%m-%d")
        wro_by_site: dict[str, float] = {}
        for r in inbound_wro_rows:
            d = str(r.get("Date") or "")[:10]
            if d >= today_str and d[:4] != "9999":
                sn = r.get("SiteName") or ""
                if sn:
                    wro_by_site[sn] = wro_by_site.get(sn, 0.0) + float(r.get("Inbound_Cube") or 0)
        if wro_by_site:
            top_wro = sorted(wro_by_site.items(), key=lambda x: -x[1])[:20]
            lines.append(f"\n=== INBOUND WRO — FUTURE CUBE BY SITE (top {len(top_wro)} by volume) ===")
            lines.append("  This is confirmed inbound inventory not yet arrived — adds to site pressure.")
            for sn, cube in top_wro:
                lines.append(f"  {sn}: {cube:,.0f} cu ft inbound")

    # ── Site forecast: upcoming launches and closures ────────────────────────
    if site_forecast:
        launches  = site_forecast.get("launches", [])
        closing26 = site_forecast.get("closing_2026", [])
        closing27 = site_forecast.get("closing_2027", [])

        if launches:
            lines.append(f"\n=== UPCOMING NEW SITE LAUNCHES ({len(launches)} sites) ===")
            lines.append("  These sites are NOT yet active. Use them as future slotting options when a merchant's")
            lines.append("  go-live aligns with or follows the open date. Do NOT slot merchants into sites before they open.")
            for lc in launches:
                od   = lc.get("open_date") or "TBD"
                sqft = lc.get("sqft")
                cuft = lc.get("cuft")
                cap_str = f"{int(sqft):,} sq ft / {int(cuft):,} cu ft" if sqft and cuft else (f"{int(sqft):,} sq ft" if sqft else "capacity TBD")
                notes = lc.get("notes") or ""
                lines.append(
                    f"  {lc.get('name','?')} ({lc.get('region','?')}): opens {od}, {cap_str}"
                    + (f", notes: {notes}" if notes else "")
                )

        closing_all = [(e, 2026) for e in closing26] + [(e, 2027) for e in closing27]
        if closing_all:
            lines.append(f"\n=== SCHEDULED SITE EXITS ({len(closing_all)} sites) ===")
            lines.append("  Do NOT recommend slotting new merchants into these sites.")
            for entry, yr in closing_all:
                cd   = entry.get("close_date") or f"{yr}-??"
                sqft = entry.get("sqft")
                cap_str = f"{int(sqft):,} sq ft" if sqft else "sq ft TBD"
                notes = entry.get("notes") or ""
                lines.append(
                    f"  {entry.get('name','?')} ({entry.get('region','?')}): closes {cd}, {cap_str}"
                    + (f", notes: {notes}" if notes else "")
                )

        # Network sq ft trajectory (current vs peak future) — give AI a headline
        timeline = site_forecast.get("sqft_timeline", [])
        if timeline:
            def _t_total(t): return t.get("existing", 0) + t.get("to_close", 0)
            today_str = datetime.now().strftime("%Y-%m")
            current   = next((t for t in timeline if t["month"] >= today_str), None)
            peak      = max(timeline, key=_t_total) if timeline else None
            if current and peak:
                cur_sqft  = _t_total(current)
                peak_sqft = _t_total(peak)
                lines.append(
                    f"\n=== NETWORK CAPACITY TRAJECTORY ===\n"
                    f"  Current active sq ft: {cur_sqft:,}  "
                    f"| Peak planned (incl. new launches): {peak_sqft + sum(t.get('new_launch',0) for t in timeline if t['month'] <= peak['month']):,} ({peak.get('month','?')})"
                )

    lines.append("\n=== END OF DATA ===")
    return "\n".join(lines)


class ChatRequest(BaseModel):
    messages: list  # [{role: "user"|"assistant", content: str}]


# ── System prompt cache (rebuilt at most every 5 minutes) ───────────────────
_chat_prompt_cache: dict = {"prompt": None, "built_at": 0.0}
_CHAT_PROMPT_TTL = 300  # seconds


def _get_cached_system_prompt() -> str:
    import time
    now = time.monotonic()
    if _chat_prompt_cache["prompt"] and (now - _chat_prompt_cache["built_at"]) < _CHAT_PROMPT_TTL:
        return _chat_prompt_cache["prompt"]

    payload = get_payload()

    pipeline_rows: list = []
    try:
        pipeline_rows = get_merchant_pipeline().get("data", [])
    except Exception as _e:
        logger.warning("chat: could not load pipeline: %s", _e)

    site_forecast_data: dict = {}
    try:
        site_forecast_data = get_site_forecast()
    except Exception as _e:
        logger.warning("chat: could not load site forecast: %s", _e)

    planning_data: dict = {}
    try:
        from backend.planning import build_planning_data
        _chat_launches = _filter_launches(site_forecast_data.get("launches", []))
        planning_data = build_planning_data(get_forecast_ts(), launches=_chat_launches)
    except Exception as _e:
        logger.warning("chat: could not load planning: %s", _e)

    inbound_wro_rows: list = []
    try:
        from backend.db import load_inbound_wro_from_excel
        _df_wro = load_inbound_wro_from_excel()
        inbound_wro_rows = _df_wro.to_dict("records") if not _df_wro.empty else []
    except Exception as _e:
        logger.warning("chat: could not load inbound WRO: %s", _e)

    from backend.admin_notes import notes_for_context as _notes_ctx
    prompt = _build_chat_system_prompt(
        payload, pipeline_rows, planning_data, site_forecast_data, inbound_wro_rows
    ) + _notes_ctx()

    _chat_prompt_cache["prompt"] = prompt
    _chat_prompt_cache["built_at"] = now
    return prompt


@app.get("/api/chat/refresh-context", tags=["chat"])
def chat_refresh_context():
    """Force-invalidate the chat system prompt cache so the next message rebuilds it."""
    _chat_prompt_cache["prompt"] = None
    _chat_prompt_cache["built_at"] = 0.0
    from backend.chat_agent.context import clear_live_cache
    clear_live_cache()
    return {"status": "ok", "message": "Chat context cache cleared — will rebuild on next message."}


@app.get("/api/chat/eval-snapshot", tags=["chat"])
def chat_eval_snapshot():
    """Freeze the chat agent's current data to data/chat_eval/snapshot_<date>.json.

    Evals run against a frozen snapshot so their gold answers do not move when
    the data refreshes. Run this once from the live server, then point
    `python -m evals.run_chat_eval --snapshot` at the file.
    """
    from backend.chat_agent.context import ChatContext, clear_live_cache
    clear_live_cache()
    ctx = ChatContext.from_live()
    out = Path(__file__).parent.parent / "data" / "chat_eval" / f"snapshot_{datetime.now():%Y-%m-%d}.json"
    ctx.save(out)
    return {"status": "ok", "path": str(out), "sites": len(ctx.sites), "pipeline_rows": len(ctx.pipeline),
            "wro_rows": len(ctx.inbound_wro), "has_planning": bool(ctx.planning.get("sites"))}


@app.post("/api/chat", tags=["chat"])
def chat_endpoint(req: ChatRequest):
    """
    Stream a Claude-powered response grounded in the live dashboard data.
    Returns plain-text chunks via StreamingResponse.
    ANTHROPIC_API_KEY must be set in the environment.
    """
    try:
        import anthropic as _anthropic
    except ImportError:
        raise HTTPException(status_code=501, detail="anthropic package not installed. Run: pip install anthropic>=0.40.0")

    # CHAT_ENGINE=legacy restores the old single prompt with the whole dashboard in it.
    if os.getenv("CHAT_ENGINE", "agent").lower() != "legacy":
        from backend.chat_agent.agent import CapacityAgent
        from backend.chat_agent.context import ChatContext
        agent = CapacityAgent(ChatContext.from_live)
        return StreamingResponse(agent.stream(req.messages), media_type="text/plain; charset=utf-8")

    system_prompt = _get_cached_system_prompt()

    def _stream():
        client = _anthropic.Anthropic()
        try:
            with client.messages.stream(
                model="claude-haiku-4-5-20251001",
                max_tokens=1024,
                system=system_prompt,
                messages=req.messages,
            ) as stream:
                for text in stream.text_stream:
                    yield text
        except _anthropic.AuthenticationError:
            yield "\n\n[Error: ANTHROPIC_API_KEY is missing or invalid. Set it in your .env file.]"
        except Exception as exc:
            logger.error("chat stream error: %s", exc)
            yield f"\n\n[Error: {exc}]"

    return StreamingResponse(_stream(), media_type="text/plain; charset=utf-8")