"""
main.py
───────
FastAPI application entry point.
Run locally with:
    uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
"""

import logging
import traceback
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.cache import cache
from backend.forecast_accuracy import snapshot_forecasts, reconcile_actuals
from backend.db import (
    upsert_inbound_wro_to_excel, load_inbound_wro_from_excel
)

# Resolve paths relative to this file so uvicorn can be run from any directory
BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

# ── Per-endpoint Excel-first cache controls ───────────────────────
# These endpoints serve Excel immediately on page load and only
# re-query the DB if the Excel data is older than STALE_HOURS.
_UNIT_FORECAST_STALE_HOURS  = 12   # re-query analytics DB at most twice daily
_INBOUND_WRO_STALE_HOURS    = 4    # re-query Synapse at most 6x daily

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
    build_user_site_history,
    clean_universe,
    enrich_historical,
    latest_snapshot,
    merge_universe,
    to_records,
)

@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Start background services on startup (replaces deprecated @app.on_event)."""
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

    global _accuracy_scheduler_started
    if not _accuracy_scheduler_started:
        _accuracy_scheduler_started = True
        import threading
        t = threading.Thread(target=_run_accuracy_snapshot, daemon=True, name="accuracy-scheduler")
        t.start()
        logger.info("forecast_accuracy scheduler thread started")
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

# Serve the frontend folder as static files at /static
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


# ─────────────────────────────────────────────────────────────────────────────
# INTERNAL HELPERS
# ─────────────────────────────────────────────────────────────────────────────

import threading as _threading

CACHE_KEY = "dashboard_payload"
_bg_thread_lock = _threading.Lock()  # guards against multiple background threads
_unit_forecast_refresh_lock = _threading.Lock()   # one BG refresh at a time for unit-forecast
_inbound_wro_refresh_lock   = _threading.Lock()   # one BG refresh at a time for inbound-wro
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
            _xl = Path(__file__).parent.parent / "data" / "fallback.xlsx"
            _df_xl = _pd_uf.read_excel(_xl, sheet_name="unit_forecast")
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
    sf_sqft_lookup = {}  # site_code → sqft
    if SITE_FORECAST_EXCEL.exists():
        try:
            df_sf = _pd.read_excel(SITE_FORECAST_EXCEL, sheet_name="_Data")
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
    # Read safely — handles Windows file locking (e.g. file open in Excel)
    import io as _io, shutil as _shutil
    try:
        excel_u = _pd.read_excel(EXCEL_FILE, sheet_name="universe", engine="openpyxl")
    except PermissionError:
        _buf = _io.BytesIO()
        with open(EXCEL_FILE, "rb") as _fh:
            _shutil.copyfileobj(_fh, _buf)
        _buf.seek(0)
        excel_u = _pd.read_excel(_buf, sheet_name="universe", engine="openpyxl")
    sqft_lookup = excel_u[["SiteName", "SB_Sq_ft"]].drop_duplicates("SiteName").copy()
    sqft_lookup["SB_Sq_ft"] = _pd.to_numeric(
        sqft_lookup["SB_Sq_ft"].astype(str).str.replace(",", "", regex=False), errors="coerce"
    ).fillna(0)
    sqft_lookup["_key"] = sqft_lookup["SiteName"].str.split().str[0].str.upper().str.strip()
    sqft_lookup = sqft_lookup.drop_duplicates("_key", keep="first")
    xl_sb_map = dict(zip(sqft_lookup["_key"], sqft_lookup["SB_Sq_ft"]))

    # ── Apply priority chain per site ─────────────────────────────────────
    universe["_key"] = universe["SiteName"].str.split().str[0].str.upper().str.strip()

    def _resolve_sqft(row):
        code = row["_key"]
        # 1. Site Forecast Ramp view (authoritative)
        sf_val = sf_sqft_lookup.get(code, 0)
        if sf_val > 0:
            return sf_val
        # 2. Live DB SB_Sq_ft
        if row["SB_Sq_ft"] > 0:
            return row["SB_Sq_ft"]
        # 3. Excel fallback SB_Sq_ft
        xl_val = xl_sb_map.get(code, 0)
        if xl_val > 0:
            return xl_val
        return 0

    universe["Total_Sq_ft"] = universe.apply(_resolve_sqft, axis=1)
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
            df_dir = _pd.read_excel(SITE_FORECAST_EXCEL, sheet_name="Site Directory", header=2)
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
            # Apply to merged: prefer Site Forecast close date
            merged["_key"] = merged["SiteName"].str.split().str[0].str.upper().str.strip()
            def _resolve_close(row):
                sf_close = close_lookup.get(row["_key"])
                if _pd.notna(sf_close):
                    return sf_close.strftime("%Y-%m-%d")
                existing = row.get("CloseOrContractEndDate")
                if existing and str(existing) not in ("None", "NaT", "nan", ""):
                    return str(existing).split("T")[0]
                return None
            merged["CloseOrContractEndDate"] = merged.apply(_resolve_close, axis=1)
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


def _background_live_load():
    """Run in a thread: try live DB, update cache if successful."""
    import pandas as pd
    try:
        logger.info("Background: attempting live DB load...")
        from backend.db import run_query, load_sql, normalise_columns
        df_universe   = run_query(load_sql("universe.sql"))
        logger.info("BG universe cols: %s", list(df_universe.columns[:5]))
        df_historical = run_query(load_sql("historical.sql"))
        logger.info("BG historical cols: %s", list(df_historical.columns[:5]))
        df_universe, df_historical = normalise_columns(df_universe, df_historical)
        # Write live data back to Excel so fallback stays current
        try:
            from backend.db import upsert_historical_to_excel, upsert_user_breakdown_to_excel
            upsert_historical_to_excel(df_historical.copy())
            logger.info("BG Excel upsert complete.")
        except Exception as xe:
            logger.error("BG Excel upsert failed (non-fatal): %s", xe)
        payload = build_payload_from_source(df_universe, df_historical, "live")
        # Run lightweight user breakdown query (last 14 days) — retried automatically by run_query
        try:
            df_user = run_query(load_sql("user_breakdown.sql"))
            logger.info("BG user breakdown: %d rows", len(df_user))
            df_user["weekstart"] = pd.to_datetime(df_user["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")
            payload["user_site_history"] = to_records(df_user)
            try:
                upsert_user_breakdown_to_excel(df_user.copy())
                logger.info("BG user_breakdown Excel upsert complete.")
            except Exception as ue2:
                logger.warning("BG user_breakdown Excel upsert failed (non-fatal): %s", ue2)
        except Exception as ue:
            logger.warning("BG user breakdown failed after retries — falling back to Excel: %s", ue)
            # Serve stale Excel data rather than an empty array
            try:
                from backend.db import load_excel_fallback
                _, _, df_user_xl, _ = load_excel_fallback()
                payload["user_site_history"] = to_records(df_user_xl) if df_user_xl is not None and not df_user_xl.empty else []
                logger.info("user_breakdown Excel fallback loaded: %d rows", len(payload["user_site_history"]))
            except Exception as xle:
                logger.warning("user_breakdown Excel fallback also failed: %s", xle)
                payload["user_site_history"] = []
        # Run merchant dimension query — retried automatically by run_query
        try:
            df_merch = run_query(load_sql("merchant_dim.sql"))
            logger.info("BG merchant dim: %d rows, %d unique merchants",
                        len(df_merch), df_merch["UserId"].nunique())
            df_merch["UserId"] = pd.to_numeric(df_merch["UserId"], errors="coerce").astype("Int64")
            df_merch["Min_snapdate"] = pd.to_datetime(df_merch["Min_snapdate"], errors="coerce").dt.strftime("%Y-%m-%d")
            payload["merchant_dim"] = to_records(df_merch)
            try:
                from backend.db import upsert_merchant_dim_to_excel
                upsert_merchant_dim_to_excel(df_merch.copy())
                logger.info("BG merchant_dim Excel upsert complete.")
            except Exception as mxe:
                logger.warning("BG merchant_dim Excel upsert failed (non-fatal): %s", mxe)
        except Exception as me:
            logger.warning("BG merchant dim failed after retries (non-fatal): %s", me)
            payload["merchant_dim"] = []
        # Load unit forecast once in background and attach to payload before caching
        # This is the ONLY place unit_forecast is fetched from the Analytics DB
        try:
            payload["unit_forecast"] = _load_unit_forecast_records("live")
        except Exception as ufe:
            logger.warning("BG unit-forecast attach failed (non-fatal): %s", ufe)
            # Try Excel fallback
            try:
                _xl2 = Path(__file__).parent.parent / "data" / "fallback.xlsx"
                _df_xl2 = pd.read_excel(_xl2, sheet_name="unit_forecast")
                payload["unit_forecast"] = to_records(_df_xl2)
                logger.info("unit-forecast BG Excel fallback: %d rows", len(_df_xl2))
            except Exception:
                payload["unit_forecast"] = []
        cache.set(CACHE_KEY, payload)
        # Pre-warm inbound WRO cache — skip if the per-endpoint refresh already has the lock
        # (avoids triple-fetch when the endpoint and the BG loader both fire at startup)
        if _inbound_wro_refresh_lock.acquire(blocking=False):
            try:
                from backend.db import run_query, load_sql
                sql_wro = load_sql("inbound_wro.sql")
                df_wro  = run_query(sql_wro)
                df_wro["Date"] = pd.to_datetime(df_wro["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
                upsert_inbound_wro_to_excel(df_wro)
                logger.info("BG inbound-wro: %d rows cached to Excel", len(df_wro))
            except Exception as wro_e:
                logger.warning("BG inbound-wro fetch failed (non-fatal): %s", wro_e)
            finally:
                _inbound_wro_refresh_lock.release()
        else:
            logger.info("BG inbound-wro pre-warm skipped — per-endpoint refresh already running")

        logger.info("Background: live DB load successful — cache updated to LIVE.")
    except Exception as e:
        logger.warning("Background: live DB load failed — keeping Excel cache. (%s)", e)
    finally:
        _bg_thread_lock.release()


def build_payload() -> dict:
    """
    Load data (live DB or Excel fallback), apply all transformations, and return
    the complete dashboard payload as a JSON-serialisable dict.
    """
    # Load raw data — tries Excel only (fast startup)
    from backend.db import load_excel_fallback, normalise_columns
    df_universe, df_historical, df_user_excel, df_merch_excel = load_excel_fallback()
    df_universe, df_historical = normalise_columns(df_universe, df_historical)
    payload = build_payload_from_source(df_universe, df_historical, "excel")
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
    _xl3  = Path(__file__).parent.parent / "data" / "fallback.xlsx"
    _df_uf3 = _pd_uf3.DataFrame()
    try:
        _df_uf3 = _pd_uf3.read_excel(_xl3, sheet_name="unit_forecast")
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


def get_site_forecast() -> dict:
    """Load the site forecast JSON (pre-processed from Excel)."""
    import json
    from pathlib import Path
    forecast_path = Path(__file__).parent.parent / "data" / "site_forecast.json"
    if forecast_path.exists():
        with open(forecast_path) as f:
            return json.load(f)
    return {"sqft_timeline": [], "launches": []}


def _start_bg_load_if_needed(data_source: str):
    """Kick off the background live-DB thread if data is still from Excel."""
    if data_source != "excel":
        return
    if not _bg_thread_lock.acquire(blocking=False):
        return  # another thread is already running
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
        if cached.get("data_source") == "live" and cache._mem_get(CACHE_KEY) is None:
            cached = {**cached, "data_source": "excel"}
        _start_bg_load_if_needed(cached.get("data_source", ""))
        return cached
    payload = build_payload()
    cache.set(CACHE_KEY, payload)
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
    Single endpoint that returns all dashboard data in one call.
    Used by the frontend on initial load to minimise round trips.
    """
    try:
        payload = get_payload()
        age = cache.age_seconds(CACHE_KEY)
        # Include Excel freshness diagnostics so the frontend can show
        # whether upserts are working without a separate fetch
        try:
            from backend.db import get_excel_diagnostics
            xl_diag = get_excel_diagnostics()
        except Exception:
            xl_diag = None
        return {**payload, "cache_age_seconds": age, "excel_diagnostics": xl_diag}
    except Exception as e:
        logger.error("ERROR in /api/all:\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/refresh")
def refresh():
    """
    Force a cache bust and re-run both SQL queries.
    Call this after an upstream data update.
    """
    try:
        cache.invalidate(CACHE_KEY)
        payload = build_payload()
        cache.set(CACHE_KEY, payload)
        return {
            "status": "refreshed",
            "sites":   len(payload["sites"]),
            "refreshed_at": payload["refreshed_at"],
            "data_source": payload.get("data_source"),
        }
    except Exception as e:
        logger.error("ERROR in /api/refresh:\n%s", traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/site-forecast")
async def api_site_forecast():
    """Return pre-processed site forecast data (sq ft timeline + launch list)."""
    return get_site_forecast()


@app.get("/api/site-directory")
async def api_site_directory():
    """
    Return the full site directory from Site_Forecast_Ramp_view.xlsx.
    Includes status (Existing / New Launch / To be Closed / Debate),
    open/close dates, and notes. Frontend uses this to flag sites.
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
            for col in ["SKUs", "SPM", "PEs", "EstimatedCube", "FulfillmentCenterId",
                         "needs_hazmat", "needs_tempControl", "needs_gfsi", "needs_DG",
                         "is_B2B", "ticket_count", "sf_opp_count"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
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
        for col in ["accessdate", "expected_arrival"]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
        for col in ["SKUs", "SPM", "PEs", "EstimatedCube", "FulfillmentCenterId",
                     "needs_hazmat", "needs_tempControl", "needs_gfsi", "needs_DG",
                     "is_B2B", "ticket_count", "sf_opp_count"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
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
    from backend.config import settings
    return settings.alert_recipients_list

class BriefRequest(BaseModel):
    regions: list[str]

@app.post("/api/generate-brief")
def generate_brief(req: BriefRequest):
    """
    Generate a capacity brief .docx for the requested regions.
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

        doc_bytes = build_brief(payload, req.regions)
        from datetime import date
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
    from backend.config import settings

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