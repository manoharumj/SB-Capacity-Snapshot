# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Internal fulfillment network capacity dashboard for ShipBob. Tracks warehouse utilization metrics (cube capacity, location fill rates, product storage) across 40+ fulfillment centers. Data flows from Azure Synapse SQL → pandas → FastAPI → vanilla JS frontend.

## Development Commands

```bash
# Setup (Windows)
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Run server (use 8001 — port 8000 may have stale processes that are hard to kill)
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8001

# Dashboard URL
http://127.0.0.1:8001

# API docs (auto-generated)
http://127.0.0.1:8001/docs

# Force cache refresh
GET http://127.0.0.1:8001/api/refresh
```

No test suite or linter is configured.

## Architecture

**Stack**: FastAPI + pandas (backend) | Vanilla JS + Chart.js (frontend) | Azure Synapse SQL + Excel (data)

**Data flow**:
1. `backend/queries/*.sql` → `backend/db.py` (ODBC to Azure Synapse) → pandas DataFrames
2. `backend/transform.py` aggregates raw frames into metrics (per site, per region, per week)
3. `backend/cache.py` holds results in memory + `data/.cache.json` (60-min TTL)
4. `backend/main.py` FastAPI routes serve JSON to frontend
5. `frontend/js/api.js` fetches `/api/all` on load → hydrates JS state → `charts.js` renders

**Caching strategy** (important): Most endpoints use an Excel-first cache pattern. On startup (and on DB failure), the app reads from `data/fallback.xlsx`. Background jobs upsert fresh DB results back into that file. Unit forecast refreshes if >12h stale; inbound WRO if >4h stale. All Excel writes are atomic (tempfile → rename) and protected by per-sheet threading locks.

**Two databases**:
- `synapse_sql_datawarehouse` on Azure Synapse: universe, historical capacity, merchant pipeline, inbound WRO
- `Analytics` on `shipbobanalytics.database.windows.net`: unit forecasts

**Connection quirks**: ODBC connections use TCP explicitly (`Server=tcp:...`) to avoid Azure firewall errors (40615/53). Auth is `ActiveDirectoryInteractive`. Retry logic handles transient TCP errors (10053, 10054, 10060, 258).

## Key Files

| File | Purpose |
|------|---------|
| `backend/main.py` | All FastAPI routes (~1200 lines); payload builders for `/api/all` |
| `backend/db.py` | ODBC queries, Excel I/O, atomic writes, retry logic |
| `backend/transform.py` | Pandas aggregation; all metric definitions (Loc Cube Util %, Product Cube %, Loc Fill Rate %) |
| `backend/cache.py` | TTL cache with disk persistence to `.cache.json` |
| `backend/forecast_accuracy.py` | Daily snapshots of forecast projections; reconciles actuals vs projected; writes `data/accuracy.xlsx` |
| `backend/brief_builder.py` | Generates `.docx` capacity briefs from API payload |
| `backend/config.py` | Pydantic settings loaded from `.env` |
| `frontend/js/charts.js` | All Chart.js visualizations (~8 chart types) |
| `frontend/index.html` | Single-page app shell |
| `data/fallback.xlsx` | 19MB Excel fallback cache (sheets: universe, historical, unit_forecast, merchant_dim, user_breakdown, inbound_wro) |
| `data/Site_Forecast_Ramp_view.xlsx` | Authoritative source for site sq ft (overrides DB values) |

## Metric Definitions

Defined in `transform.py` and documented in the dashboard methodology strip:
- **Loc Cube Util %**: `Total_cube_capacity_occupied / Total_cube_capacity` (≤100%)
- **Product Cube %**: `Product_cube_stored / Total_cube_capacity` (can exceed 100%)
- **Loc Fill Rate %**: `Occupied_reachable_locs / Total_reachable_locs` (≤100%)
- **Sellable Cube**: `Product_cube_stored − Packaging_mat_cube`
- **Outside Map**: Product stored outside WMS-mapped locations

## Environment Variables (`.env`)

Required: `SYNAPSE_SERVER`, `SYNAPSE_DB`, `ANALYTICS_SERVER`, `ANALYTICS_DB`, `SMTP_HOST`, `SMTP_PORT`, `ALERT_FROM`, `ALERT_TO`, `CACHE_TTL_MINUTES`

## Background Jobs

`backend/forecast_accuracy.py` runs a daily scheduler thread (started in FastAPI lifespan). It:
1. Takes a snapshot of current regression slopes and D+7/D+14/D+30 projections
2. Reconciles prior snapshots against actuals from `SITE_HISTORY`
3. Computes per-site MAE/RMSE/bias, writes to `data/accuracy.xlsx`

On startup, the lifespan handler also cleans up any stale `tmp*.xlsx` / `tmp*.json` files left from interrupted writes.
