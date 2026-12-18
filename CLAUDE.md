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

# Run server
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

# Dashboard URL
http://127.0.0.1:8000

# API docs (auto-generated)
http://127.0.0.1:8000/docs

# Force cache refresh
GET http://127.0.0.1:8000/api/refresh
```

Regression tests live in `tests/` (no DB or `data/` needed): `pip install -r requirements-dev.txt`, then `python -m pytest`. Each test pins a bug that already reached a build; see `tests/README.md`. No linter is configured.

**Note**: `data/` is gitignored. The app will start without it but will return errors until `data/fallback.xlsx` exists. Run `python -m backend.build_fallback` (requires DB access) to populate it, or copy from a colleague's machine.

**First-time setup on a new machine**:
- `git config --local user.name "<your name>"; git config --local user.email "<your shipbob email>"` — the repo's `.git/config` is intentionally empty so each contributor sets their own identity. Use `--local` (not `--global`) to avoid leaking the identity to non-work repos.
- `python -m backend.build_fallback` requires Synapse access (or copy `data/fallback.xlsx` from a colleague's machine).
- CRLF warnings on commit (`LF will be replaced by CRLF...`) are git's autocrlf doing its job on Windows; safe to ignore.

## Common Pitfalls

**Don't run the server from `.claude/worktrees/<name>/`** — git worktrees branch off older commits and won't have any of the recent frontend modules (planning.js, slotting.js, chat.js, etc.) if the worktree predates the snapshot. The dashboard will load with most tabs missing. Always `cd` into the main repo path before `uvicorn backend.main:app`.

**Close `Site Plan.xlsx` in Excel before restarting** — the startup hook `build_site_forecast_from_plan()` opens the file for read; Excel holds an exclusive lock and the rebuild silently fails with `PermissionError`. Symptom: dashboard's chart numbers look stale despite a server restart, and the startup log shows the file-not-rebuilt warning.

**If `bg_loading: true` stays stuck** — Synapse firewall is blocking your IP (errors 40615 / 10054 in the log). Check `/api/health` for `bg_load_age_min`; if it climbs past a few minutes without flipping `data_source` to `"live"`, your IP isn't on the allowlist. Open Azure Portal → Synapse → Networking → add IP.

**A site with real inventory is missing from the gastank → the cached `universe` sheet is stale.** `build_gastank_v2.load_excel_state()` reads `universe` from `data/fallback.xlsx`, and for a long time *nothing* in the operational path wrote that sheet (`/api/refresh` pulls it live but never persists it; `build_fallback.py` is a dead bootstrap). Sites then silently vanish from the build despite holding inventory — ATL-14/LTN-2/RTM-2 were dropping 1,121 PE of position plus ~3,100 PE of unseen ramp commitments, and the same bug had already hit MDW-13/MDW-14/MKE-2/ONT-17/ONT-18 a generation earlier. FIXED 2026-09-14: `backend/refresh_universe_sheet.refresh_universe()` now runs as **step 1/6 of `_refresh_gastank_inputs`**. **`historical` still has the identical gap** (CLAUDE.md-documented as lagging weeks) — which is why brand-new sites report real occupancy with a blank fill %: occupancy known, capacity denominator missing. See `docs/gastank_v3_investigation_log.md` Investigation 9.

**MerchForecast pin silently no-ops when `data/merchant_supplied_forecast.xlsx` is absent** — `normalize_over_projected.py` calls `apply_merchant_forecast()` unconditionally, but `data/` is gitignored, so on a machine where that file was never generated the pin quietly pins zero rows and every build looks normal. Symptom: no `Out Source = MerchForecast` rows anywhere in `merchant_mom`. Regenerate with `python -m backend.import_merchant_forecast` from the raw plan in `data/merchant_forecasts/`. **Currently INTENTIONALLY OFF (2026-09-22, user directive)** — outbound relies on the Analytics `unit_forecast_merchant` read (`Out Source = "forecast"`) instead; the AMOS H2-2026 plan is stale (dated 2026-07-29, covers only through Dec 2026). Do not re-import without asking.

**Stale tmp files accumulate in `backend/`** — `cache.py` writes via `tempfile.mkstemp(... dir=backend/)`. The lifespan sweep only scans `data/`. On a crashed write, `backend/tmp*.json` linger forever. `rm backend/tmp*.json` manually after a hard kill.

**OneDrive is the project root** — files live in `OneDrive - ShipBob Inc/Desktop/Capacity`. Heavy IO during OneDrive sync can briefly lock files (especially `*.xlsx`). If you hit a transient `PermissionError`, pause OneDrive or wait for sync to settle.

**Live load dies silently mid-refresh (OS kill, no traceback)** — historically the BG live load vanished with no "live DB load failed" log line, leaving an abandoned `data/tmp*.xlsx` (== fallback.xlsx size). Root cause: every `upsert_*_to_excel` opens `fallback.xlsx` with openpyxl `mode="a"`, which deserializes the WHOLE workbook into Cell objects to replace one sheet. With the two giant sheets in the workbook that was a 5-7 GB transient spike per upsert → OS-killed under memory pressure (often coinciding with a Modern-Standby working-set trim — `powercfg /change standby-timeout-ac 0` to disable). FIXED (2026-06): `user_breakdown` and `unit_forecast_merchant` now live in pickle **sidecars** at `data/cache/<name>.pkl` (not in `fallback.xlsx`), so the workbook is ~12 MB and every upsert is cheap. If you see this symptom return, check that the sidecars exist and that no giant sheet crept back into `fallback.xlsx` (`migrate_giants_to_parquet.py` re-splits them via openpyxl read_only/write_only streaming).

## Architecture

**Stack**: FastAPI + pandas (backend) | Vanilla JS + Chart.js (frontend) | Azure Synapse SQL + Excel (data)

**Data flow**:
1. `backend/queries/*.sql` → `backend/db.py` (ODBC to Azure Synapse) → pandas DataFrames
2. `backend/transform.py` aggregates raw frames into metrics (per site, per region, per week)
3. `backend/cache.py` holds results in memory + `backend/.cache.json` (60-min TTL)
4. `backend/main.py` FastAPI routes serve JSON to frontend
5. `frontend/js/api.js` fetches `/api/all` on load → hydrates JS state → `charts.js` renders

**Caching strategy** (important): Most endpoints use an Excel-first cache pattern. On startup (and on DB failure), the app reads from `data/fallback.xlsx`. Background jobs upsert fresh DB results back into that file. Per-sheet staleness TTLs: unit_forecast >12h, inbound_wro >4h, merchant_dim >4h, user_breakdown >2h. Staleness is tracked per-sheet in `_sheet_last_refreshed` (not by file mtime, which is shared across all sheets). All Excel writes are atomic (tempfile → rename) and protected by a single global `_excel_write_lock` (not per-sheet, despite the historical claim).

**Large-sheet pickle sidecars** (important): the two giant sheets — `user_breakdown` (~681K rows) and `unit_forecast_merchant` (~989K rows) — do NOT live in `fallback.xlsx`. They are pickle sidecars at `data/cache/<name>.pkl`, read via `db.read_big_sheet(name)` (sidecar-first, falls back to the legacy xlsx sheet if absent) and written via `db.write_big_sheet_merge(...)` (key-merge into the pickle, no xlsx rewrite). `upsert_user_breakdown_to_excel` / `upsert_unit_forecast_merchant_to_excel` keep their names but now delegate to the sidecar writer. This keeps `fallback.xlsx` ~12 MB so openpyxl `mode="a"` upserts of the small sheets don't OOM (see Common Pitfalls). `inbound_wro` is a FULL-REPLACE (not key-merge) — it's an open-orders snapshot; the old merge retained closed/re-snapped WROs forever and inflated inbound cube.

**`data_source` states**: The payload and `/api/health` carry a `data_source` field that drives the frontend status badge and auto-reload poller:
- `"live"` — full DB load succeeded (universe + historical both from Synapse)
- `"excel"` — payload came from `fallback.xlsx` (DB unavailable, or the background live-load hasn't finished yet)

When `data_source == "excel"` and no live load is in flight, `get_payload()` kicks off a background thread that attempts the live DB load; the frontend polls `/api/health` every 15 seconds and automatically reloads when `data_source` transitions to `"live"`.

- `"partial_live"` — universe (and the fast queries) came back from Synapse but `historical` is still loading. Emitted by `main.py` (~line 677) so the badge reads LOADING rather than claiming a full live load; `api.js` maps it in four places (171, 221, 226, 241), and the poller reloads when it advances to `"live"`. **This doc previously said the state was unused and that `api.js` would need updating if it were reintroduced — both halves were wrong (corrected 2026-12-12, observed live on a refresh).**

**Frontend global state**: `setData(payload)` in `filters.js` populates module-level vars (`ALL_SITES`, `ALL_REGIONS`, `SITE_HISTORY`, etc.) and also mirrors them onto `window.*` so that `alerts.js`, `charts.js`, and other modules can access the same data without imports. Pre-seeded lazy caches (`window._unitForecastData`, `window._lastExcelDiag`) prevent redundant fetches on first panel open.

**Sq ft priority chain** (important for correct site area): `Site_Forecast_Ramp_view.xlsx` (_Data sheet, "Sqft" col) → `SB_Sq_ft` from live DB (`DIM_FCBuildingInformationSnapshot.SuqareFootageShipbobArea`) → `SB_Sq_ft` from fallback.xlsx → 0. The `Total_Sq_ft` DB field is the entire building floor area (not ShipBob's portion) and must not be used for utilization math.

**Two databases**:
- `synapse_sql_datawarehouse` on Azure Synapse: universe, historical capacity, merchant pipeline, inbound WRO
- `Analytics` on `shipbobanalytics.database.windows.net`: unit forecasts

**Connection quirks**: ODBC connections use TCP explicitly (`Server=tcp:...`) to avoid Azure firewall errors (40615/53). Auth is `ActiveDirectoryInteractive`. Retry logic handles transient TCP errors (10053, 10054, 10060, 258).

**`run_query` internals**: Handles multi-statement SQL (temp tables via `DROP/CREATE` + final `SELECT`) by advancing through resultsets with `cursor.nextset()` until one has columns. Also casts all pyodbc `Decimal` columns to `float` at the DB boundary — downstream pandas arithmetic should never need to handle `Decimal` objects.

**FC type exclusions**: `clean_universe()` in `transform.py` drops rows where `FulfillmentCenterTypeDesc` is `"Hub"` or `"Long Term Storage"` before any metrics are computed. These site types never appear in the dashboard even if present in the DB.

## Key Files

| File | Purpose |
|------|---------|
| `backend/main.py` | All FastAPI routes; payload builders for `/api/all` |
| `backend/db.py` | ODBC queries, Excel I/O, atomic writes, retry logic |
| `backend/transform.py` | Pandas aggregation; all metric definitions (Loc Cube Util %, Product Cube %, Loc Fill Rate %) |
| `backend/cache.py` | TTL cache with disk persistence to `backend/.cache.json` |
| `backend/forecast_accuracy.py` | Daily snapshots of forecast projections; reconciles actuals vs projected; writes `data/accuracy.xlsx` |
| `backend/brief_builder.py` | Generates `.docx` capacity briefs from API payload |
| `backend/slotting.py` | Merchant slotting decision engine: scores/ranks sites for a new merchant based on cube headroom, reachable fill, and trajectory; called by `POST /api/slot-merchant` |
| `backend/planning.py` | Capacity planning engine: converts 26-week forecast-ts deltas into short-term (0–13 wk) and mid-term (13–26 wk) projections; status classification (At Risk/Watch/On Track/Needs Fill); per-site/region rollups and alert lists; called by `GET /api/planning` |
| `backend/planning_v2.py` | Planning sandbox overlay: takes the standard planning payload and adds (1) per-site overdue pipeline reconciliation (LIVE / WAS LIVE, ZEROED / PENDING / STUCK / NO USER ID) by joining `merchant_pipeline` against `user_site_history`, (2) per-site top-2 concentration share, and (3) "clean" projections that subtract phantom (stuck+pending) cube from worst-case. Splits headline lists into `genuine_at_risk` (real ops problem) vs `phantom_only_at_risk` (pipeline-hygiene fix). Called by `GET /api/planning-sandbox` |
| `backend/site_occupancy.py` | Site Occupancy view payload: per-site weekly history (from `merchant_fc_week.pkl`) + per-site current snapshot + per-merchant 8-month projection (from `gastank_v3.xlsx` `merchant_mom` sheet) + type tabs (`Bin` / `Pallette` / `Shelf` / `HalfPallet` / `DoublePallet`). Layered caches: `_history_cache` (per-site groupby, keyed on pickle mtime), `_response_cache` (full payload, 5-min TTL keyed on (gastank mtime, mfw mtime, planning fingerprint)). Reuses `build_planning_data()` for capacity ceilings and status thresholds (sourced from `status.py`). Called by `GET /api/site-occupancy`. Also exports `load_live_pe_capacity()` (added 2026-09-02, see `docs/gastank_v3_investigation_log.md` Investigation 7) — per-site `Total_PE_Capacity` read from the newest momentum-normalized workbook's `site_reach_month` sheet, mtime-cached; consumed by `network_planner.py`, not by this module's own payload |
| `backend/capacity_outlook.py` | Pure orchestrator behind `GET /api/capacity-outlook`. Composes `build_planning_data` + `build_planning_sandbox` + `build_site_occupancy` into a single payload (`network`, `regions`, `sites[name].{plan,sandbox,occupancy}`, `action_queue`, `type_tabs`). **Does not introduce new projection math** — `forecast_ts` (planning) is the canonical site-level projection; site_occupancy contributes per-merchant detail only. `?detail=true` includes the per-merchant payload (large); default suppresses it. Backed by a 5-min TTL cache in `main.py` keyed on (gastank mtime, mfw mtime, planning fingerprint) — same key as site_occupancy |
| `backend/network_planner.py` | Network Planner: month-over-month + scenario views and a Glide-path PE view, behind `GET /api/planner/glidepath` and `POST /api/planner/auto-rebalance`. `build_glidepath()` sizes each site's PE capacity from live `Total_PE_Capacity` (via `site_occupancy.load_live_pe_capacity()`) when available, falling back to the `total_cube / CUFT_PER_PE` (60 cu ft/PE) approximation only for sites missing from the live source (brand-new launches not yet in `historical`) — fixed 2026-09-02, see `docs/gastank_v3_investigation_log.md` Investigation 7. `build_relief_plan()`'s `target_pct` defaults to `status.AT_RISK_PCT` (no longer a separately hardcoded `85.0`) |
| `backend/status.py` | Single source of truth for capacity-status thresholds (`AT_RISK_PCT=85`, `WATCH_PCT=75`, `ON_TRACK_PCT=60`). Imported by `planning.py`, `planning_v2.py`, `site_occupancy.py`, and `capacity_outlook.py`. Also exports `THRESHOLDS` dict that is mirrored back in API responses so the frontend doesn't hard-code the numbers. Update here, not in the consumers |
| `backend/pe_factors.py` | **Single source of truth for PE-per-location factors** (`PE_FACTOR`, alias `PE_FACTORS`, `CUFT_PER_PE`, `LOC_TYPES`). Update here, not in consumers — same convention as `status.py`. **`DIM_PackageType.PEConversionFactor` is locations-per-PE (a reciprocal), so `PE = loc_count / raw_factor`** — `dim_packagetype.sql`'s own "cu-ft per location, e.g. 60 for a Pallette" comment is stale and wrong (stored Pallette value is 1.0). Four types store 0 and carry overrides: BulkPallet 4.0, TallPallet 1.25, DrawerBinS/L 1/10.5 (corrected 2026-09-14 — TallPallet was 2.0 and DrawerBin* were 1/36 in ~15 duplicated copies). NOT the same quantity as `build_gastank_v2.CUBE_PER_LOC_BY_TYPE` / `data_quality.TYPE_CUFT_CAP`, which are physical cu-ft/loc. See `docs/gastank_v3_investigation_log.md` Investigation 9. **PER-SITE OVERRIDES (`PE_FACTOR_SITE_OVERRIDES`): a type NAME is not always the same physical thing at every FC.** ABE-5's BulkPallet locations are double-pallet (2 PE / 120 cu ft), not the network's 4 / 240, and ABE-5 holds 4,704 occupied ones — so the flat factor exactly DOUBLES that site. **Never index `PE_FACTOR` directly when a site is in hand**; call `pe_factor_for(site, type)`, or the vectorised `pe_from_loc_counts(df)` (wide: one column per type) / `pe_factor_series(sites, type_names)` (long: a TypeName column). Overrides are keyed on the SITE CODE and resolved through `site_key()`, which accepts the code, the full `"ABE-5 Wind Gap 2 (PA)"`, or any case — because a key miss is indistinguishable from "no override at this site", which is how ABE-5 kept reading 18,874 PE in `build_growth_split_dashboard` and `network_planner`'s glide-path for ten days after the export was fixed (2026-10-22 sweep) |
| `backend/gastank_window.py` | Single source of truth for the gastank export chain's month window. Derives `["Now", "<Mon YYYY>", ...]` (8 forward months, `FORWARD_MONTHS`) from the **same `GASTANK_TODAY` env var the canonical build pins its horizon with**, so no consumer can drift out of step. Imported by `add_pe_to_amos_overlay`, `build_momentum_overlay`, `build_growth_split_dashboard`, `gastank_amos_all_sites_overlay`, `trim_overlay_window`. **Export `GASTANK_TODAY` for every step of the chain, not just the build.** Anchor semantics: the window starts the month AFTER the anchor month, so pin the 15th of the *previous* month to make the first forward column the current month. Before this existed every consumer hardcoded `Jul 2026…Feb 2027`; on the 2026-08 calendar roll the chain projected a month that had already ended, and bumping the pin alone would have silently produced all-zero reindexed columns |
| `backend/admin_notes.py` | Persistent site/region/network annotations stored in `data/admin_notes.json`; thread-safe CRUD with atomic writes; `notes_for_context()` formats notes as plain-text block injected into the chat system prompt; supports four note types: `action`, `info`, `warning`, `exit` |
| `backend/merchant_forecast.py` | Merchant-supplied forecast pinning ("MerchForecast"): when a merchant hands us their own demand plan (e.g. AMOS H2-2026), their ON-HAND trajectory supersedes the model at covered sites. Applied by `build_normalized_canonical.py` + `normalize_over_projected.py` after `flatten_flagged`; pins stock cols in PE space by Now-share allocation, tags `Out Source = MerchForecast` (plan months, current month skipped — actuals win) / `MerchFC-hold` (flat past horizon); rows get `merch_forecast=True` (momentum overlay excludes them from lifts). Scenario via `MERCH_FC_SCENARIO` env (BASE default / PEAK / MAX). Reads `data/merchant_supplied_forecast.xlsx` |
| `backend/import_merchant_forecast.py` | One-off importer: parses a merchant's raw plan workbook (AMOS layout: Inbound/On Hand/Outbound blocks × BASE/PEAK+20%/MAX+15% × CA/PA, pallet qty + CBM factors) into the normalized `data/merchant_supplied_forecast.xlsx` (meta/groups/plan sheets); copies source to `data/merchant_forecasts/` for provenance |
| `backend/config.py` | Pydantic settings loaded from `.env` |
| `frontend/js/charts.js` | All Chart.js visualizations (~8 chart types) |
| `frontend/js/slotting.js` | Slotting UI (Tools → Slot Merchant): prefills merchant data, calls backend, renders ranked site table |
| `frontend/js/planning.js` | Planning UI: lazy-fetches `/api/planning`, renders network/region summary cards and site-level table with expand-to-merchant-arrivals; toggles between short-term and mid-term views |
| `frontend/js/planning_v2.js` | Planning Sandbox UI: lazy-fetches `/api/planning-sandbox`, renders parallel "Sales Track" (overdue reconciliation → "is it coming or kill it?") and "Ops Track" (clean vs worst-case projection → "what to actually plan for") views into `#planSbxPanel`. Toggles between st (wk13) / mt (wk26) horizons |
| `frontend/js/site_occupancy.js` | Site Occupancy UI: lazy-fetches `/api/site-occupancy`, renders site list with status badges + sparklines, expandable per-site type tabs (All / Bin / Pallette / Shelf / HalfPallet / DoublePallet), and per-merchant drill-down to monthly In/Out/Vol/loc-by-type |
| `frontend/js/capacity_panel.js` | Phase-2 unified panel that replaces Capacity Plan + Plan Sandbox + Site Occupancy in the top nav. One fetch (`/api/capacity-outlook`) feeds three sub-tabs: **Network**, **Sites** (sortable, w13/w26 columns, status badges), **Actions** (action queue). Heavy drill-downs (per-merchant trend, full reconciliation grid) link out to the legacy panels (`planning_v2.js`, `site_occupancy.js`), which remain in the DOM but unrouted from the top nav |
| `frontend/js/mbr.js` | MBR Scorecard: computes monthly history from `SITE_HISTORY`, renders per-region summary for monthly business review. Hazmat inventory and OtPP are **lazy-fetched** (not in `/api/all`) when the MBR panel opens. |
| `frontend/js/table.js` | Site-level data table with sorting/filtering |
| `frontend/js/fts_table.js` | Stepped forecast table: 26-week hierarchical capacity projection (Network → Region → Site → Merchants); lazy-fetches `/api/forecast-ts`; renders expandable rows with per-week util% heat bands |
| `frontend/js/filters.js` | Global filter state (region, site, date range) shared across all views |
| `frontend/js/alerts.js` / `alert_panel.js` | Capacity alert logic and alert panel rendering |
| `frontend/js/brief.js` | Triggers `.docx` brief generation via `POST /api/generate-brief` (body: `{regions: [...]}`) |
| `frontend/js/chat.js` | Claude-powered capacity chat agent; streams responses from `POST /api/chat`; renders lightweight markdown (bold, bullets) in-place during streaming |
| `backend/chat_agent/` | The agent behind `POST /api/chat` (2026-12-18). `context.py`: `ChatContext`, one serialisable snapshot of what the tools read (`from_live()` cached 5 min; `save()`/`load()` for evals; merchant e-mails dropped; pipeline kept only for Active/Future freshness). `tools.py`: 8 read-only tools (`list_sites`, `get_site`, `get_region_summary`, `get_network_outlook`, `search_pipeline`, `get_inbound_wro`, `find_merchant`, `list_site_plan_events`), pydantic-validated, unknown sites return an error with close matches. `agent.py`: streaming manual tool loop; model `CHAT_MODEL` (default `claude-opus-5-5`), effort `CHAT_EFFORT` (default `medium`), server-side refusal fallbacks on, max 8 tool rounds, post-answer check that flags any site code not in the data, one JSONL line per request in `data/chat_logs/` (tools, tokens, $, latency). `PE_util_pct` is deliberately not exposed: in the payload it equals `product_cube_pct` on 68 of 74 sites, so it is not an independent metric |
| `evals/` | Chat eval set (`chat_cases.py`, gold computed from a frozen snapshot), rule-based scorers (`scoring.py`), runner (`python -m evals.run_chat_eval`). Results table in `docs/EVALS.md` |
| `frontend/js/admin_notes.js` | Admin notes UI: modal to create/edit/delete site/region/network annotations; calls `GET|POST|PUT|DELETE /api/admin/notes` |
| `frontend/js/site_plan_admin.js` | Site Plan editor UI (Tools → Edit Site Plan): loads `Site Plan.xlsx` rows via `GET /api/admin/site-plan`, inline-edits fields (open/close dates, sq ft, status, region, notes), persists via `POST /api/admin/site-plan/update` which also rebuilds `site_forecast.json` |
| `frontend/index.html` | Single-page app shell |
| `data/fallback.xlsx` | Excel fallback cache (~12 MB; sheets: universe, historical, merchant_dim, unit_forecast, inbound_wro, merchant_pipeline, hist_inbound, hist_outbound) — `data/` is gitignored; local-only |
| `data/cache/user_breakdown.pkl` · `data/cache/unit_forecast_merchant.pkl` | Pickle sidecars for the two giant sheets, split out of `fallback.xlsx` (see Caching strategy). Read via `db.read_big_sheet()`. Gitignored |
| `data/accuracy.xlsx` | Forecast accuracy output — per-site MAE/RMSE/bias written by `forecast_accuracy.py` |
| `data/historical_raw.xlsx` | Dump of the raw historical sheet for offline inspection |
| `data/Site Plan.xlsx` | Authoritative site directory (280 rows, 17 cols): open/close dates, sq ft timeline, airport codes; red-font rows auto-classified as Closed via openpyxl; status derived as Closed / To be Closed / New Launch / Existing; source for `/api/site-directory` and `/api/site-forecast` |
| `data/Site_Forecast_Ramp_view.xlsx` | Fallback for site sq ft if `Site Plan.xlsx` parsing fails |
| `data/admin_notes.json` | Persisted admin annotations (auto-created on first note save; gitignored) |
| `data/site_forecast.json` | Generated on startup from `Site Plan.xlsx` by `build_site_forecast_from_plan()`; served by `/api/site-forecast` and `/api/site-directory`; regenerated without restart via `GET /api/rebuild-site-forecast` |
| `data/.last_live_fetch` | ISO timestamp of the last successful live DB fetch; written by `db.py` after a full Synapse load completes |
| `backend/queries/hazmat_inventory.sql` | Per-site hazmat inventory weight (lbs); served by `GET /api/hazmat-inventory` for MBR |
| `backend/queries/merchant_dim.sql` | Merchant dimension table (merchant name, ID mapping); used to enrich pipeline and forecast data |
| `backend/queries/orders_per_pallet.sql` | OtPP (Orders per Total Pallet, annualized); served by `GET /api/orders-per-pallet` — uses `Hist_ShipbobLive.dbo_Shipment`; endpoint returns `{status: "live"\|"sql_needs_orders_table"\|"unavailable", data: [...]}` |
| `backend/queries/user_breakdown.sql` | Last-14d per-(date, site, UserId, TypeId) inventory grain; populates `user_site_history` (lazy-fetched via `/api/user-history` after the main `/api/all` payload renders); always use `true_dist_SKUs` (not `dist_SKUs`) for total merchant SKU counts — `dist_SKUs` is per-TypeId and double-counts merchants stored across multiple location types |
| `backend/queries/dim_packagetype.sql` | Authoritative `TypeId → TypeName + PEConversionFactor` from `dbo.DIM_PackageType`. Names preserved as-stored (e.g. "Pallette" not "Pallet") because gas-tank columns key off the raw value |
| `backend/queries/hist_inbound.sql` / `hist_inbound_units.sql` | Last 12 months of received WRO units per (UserId, FC, MonthStart), scoped to the **active-merchant cohort** (non-zero inventory yesterday) so churn doesn't inflate seasonality. Drives per-FC inbound-ramp multipliers in the gas-tank |
| `backend/queries/hist_outbound.sql` / `hist_outbound_units.sql` | Last 12 months of shipped units per (UserId, FC, MonthStart) — same active-merchant cohort. Drives per-FC outbound seasonality multipliers (captures BF/CM peak from prior-year actuals) |
| `backend/queries/merchant_fc_week.sql` | Weekly inbound + outbound + on-hand at (UserId × FC × WeekStart × IsPackagingMat) grain — last 12 months, active-merchant cohort. Tighter rollup that replaces a SKU-level Power BI query (drops `tbl_variants`/COO Mongo joins entirely). Materializes `cube_per_unit` once into `#sku_vol`; HASH(UserId)-distributes each temp; conditional-SUM in lieu of PIVOT for B2B/B2C/Kitting; all quantity SUMs CAST to `BIGINT` to avoid Synapse 8115/22003. Cached as pickle at `data/.gastank_v2_cache/merchant_fc_week.pkl`; consumed by `build_gastank_v2.py` and `site_occupancy.py` |
| `backend/queries/dim_user_names.sql` | Broad UserId → CompanyName lookup from `DIM_User`. Wider than `merchant_dim.sql` (which restricts to UserIds with active inventory at SFN/IC FCs); catches pipeline-only / hub-only / churned merchants whose names would otherwise show blank in joins. Used by gastank V2 to enrich the export sheet |

### `Site Plan.xlsx` column layout (important — easy to misread)

Row 1 is a **group-header band** (cells like `"New 2026"`, `"Planned Exit"`, `"RISK / Debate"` that span multiple columns). The **actual column headers are on row 2**. Anyone parsing this xlsx should key off row 2, not row 1.

| Col | Row-2 header | Notes |
|-----|---|---|
| A | Location | `SFN` / `Hub` / `SIC` / `Sort Center` |
| B | Dom Region | `Midwest`, `SoCal`, `Netherlands`, etc. — maps to JSON region via `_REGION_MAP` |
| C | Location: Name | Display name |
| D | Sq Footage (SB Utilized) | ShipBob's portion only, **not** total building |
| E | Est. CuFt SB Storage Avail. | |
| F | Est. Pallet Eqvl. Storage | |
| G | Airport Code | Primary key for site-plan operations |
| H | FC ID | |
| I | New Launch Contract Need By Date | `contract_date` in JSON |
| **J** | **Site Open Date *Inventory Arriving** | **The launch date — even though row 1 may say "Planned Exit" above it** |
| K | Site Close Date | |
| L–O | Virtual / FTZ / Merchant-Specific / Site Minimums flags | |
| P | Contractual End Date | distinct from K — operational close may run past contract end |
| Q | Notes | |

Common foot-gun: reading row 1's `"Planned Exit"` and assuming column J holds the close date. It does not — J is the open date for new launches.

**`/api/all` constituent endpoints** — `api.js` calls `/api/all` on load, which internally aggregates these lower-level routes (each also callable directly):
- `GET /api/sites` — per-site current metrics (loc cube util, fill rate, product cube %)
- `GET /api/regions` — capacity-weighted region rollup
- `GET /api/trend` — per-site regression slopes and trend lines
- `GET /api/unit-forecast` — 26-week unit forecast from Analytics DB (refreshed if >12h stale)
- `GET /api/inbound-wro` — inbound WRO data (refreshed if >4h stale)
- `GET /api/merchant-pipeline` — SF+JIRA pipeline data

Other notable API endpoints (not reflected by a dedicated file):
- `GET /api/planning` — short-term (wk 4/8/13) and mid-term (wk 26) capacity projections; per-site and per-region status, alert lists, and incoming merchant timelines; lazy-fetched when Planning tab opens
- `GET /api/planning-sandbox` — same shape as `/api/planning` plus `sites[name].reconciliation`, `sites[name].concentration`, `sites[name].clean`, and a top-level `sandbox` block (`sales_track`, `ops_track`, `thresholds`). Joins `merchant_pipeline` × `user_site_history` to classify overdue rows, computes top-2 pipeline share per site, and produces "clean" (worst minus phantom) projections; powers the Planning Sandbox panel
- `GET /api/site-occupancy` — payload for the Site Occupancy view: per-site current snapshot + 8-month projection trajectory + per-merchant drill-down (sourced from `gastank_v3.xlsx` and the cached `merchant_fc_week.pkl`); reuses planning-data capacity ceilings. Heavy build is cached for 5 minutes keyed on (gastank mtime, mfw mtime, planning fingerprint) — concurrent requests share one build pass
- `GET /api/capacity-outlook` — **unified** Plan + Sandbox + Site Occupancy payload powering `capacity_panel.js`. Returns `{network, regions, sites: {<name>: {plan, sandbox, occupancy}}, short_term, mid_term, action_queue, type_tabs, thresholds, data_status}`. Default response suppresses per-merchant detail; pass `?detail=true` to include it (large). 5-min TTL cache keyed on (gastank mtime, mfw mtime, planning fingerprint); detail responses bypass the cache
- `GET /api/forecast-ts` — raw 26-week forecast time-series used by planning and timeline charts; calls `get_forecast_ts()` which uses the in-memory cache
- `GET /api/site-forecast` — sq ft timeline + launch list from `Site_Forecast_Ramp_view.xlsx`
- `GET /api/site-directory` — full site list with status, open/close dates, and notes (also from that xlsx)
- `GET /api/excel-diagnostics` — per-sheet row count + latest date for `fallback.xlsx`; frontend "Data Freshness" panel
- `POST /api/send-alert-email` — sends HTML alert digest to `ALERT_RECIPIENTS` via smtplib
- `GET|POST|PUT|DELETE /api/admin/notes` — CRUD for persistent admin annotations (see `backend/admin_notes.py`)
- `POST /api/chat` — streams a Claude answer built from tool calls over the dashboard data (`backend/chat_agent/`); request/response contract with `chat.js` unchanged (text history in, plain text chunks out); requires `ANTHROPIC_API_KEY` in `.env`. `CHAT_ENGINE=legacy` restores the old path (whole dashboard in one system prompt, `claude-haiku-4-5-20251001`), kept for eval comparison
- `GET /api/chat/eval-snapshot` — writes `data/chat_eval/snapshot_<date>.json`, the frozen data the eval runs against
- `GET /api/accuracy/snapshot` — manually trigger a forecast accuracy snapshot
- `GET /api/accuracy/backfill?weeks_back=N` — retroactively compute accuracy from existing history (idempotent, cap 104 weeks)
- `GET /api/accuracy/data` — return per-site accuracy metrics from `data/accuracy.xlsx`
- `GET /api/rebuild-site-forecast` — regenerate `site_forecast.json` from `data/Site Plan.xlsx` without server restart
- `GET /api/health` — liveness check; returns `{status: "ok"}`
- `GET /api/user-history` — per-merchant inventory grain (UserId × Site × Date × TypeId, last 14 days); split out of `/api/all` and lazy-fetched by the frontend after main paint to keep initial render fast. Pre-compresses the response body and caches the gzipped bytes (so warm hits don't re-gzip ~200 MB on every request); falls back to raw bytes if `Accept-Encoding` doesn't include gzip.
- `GET /api/unit-forecast-merchant` — per-merchant unit forecast (Date × FC × UserID grain) from Analytics DB; lazy-fetched, Excel-first cache, 12h staleness window. Used for per-merchant outbound attribution and churn-aware planning. Returns `source: "excel_cache"` / `"analytics_db_seed"` / `"unavailable"`.
- `GET /api/hist-seasonality` — combined per-(UserId, FC, MonthStart) inbound + outbound history (last 12 months) used to derive gas-tank seasonality multipliers. Excel-first with background DB refresh; returns `source: "excel_cache"` / `"live_db_seed"` / `"excel_fallback"` / `"no_data"`. Backed by `hist_inbound.sql` + `hist_outbound.sql`.
- `GET /api/chat/refresh-context` — clears both chat caches (the agent's `ChatContext` and the legacy prompt) so the next message rebuilds them
- `GET /api/admin/site-plan` — loads all `Site Plan.xlsx` rows as JSON for the Site Plan editor UI
- `POST /api/admin/site-plan/update` — patches a single site's fields in `Site Plan.xlsx` and triggers `site_forecast.json` rebuild (this and the GET above are the only endpoints that mutate `Site Plan.xlsx`)

## Metric Definitions

Defined in `transform.py` and documented in the dashboard methodology strip:
- **Loc Cube Util %**: `Total_cube_capacity_occupied / Total_cube_capacity` (≤100%)
- **Product Cube %**: `Product_cube_stored / Total_cube_capacity` (can exceed 100%)
- **Loc Fill Rate %**: `Occupied_reachable_locs / Total_reachable_locs` (≤100%)
- **Sellable Cube**: `Product_cube_stored − Packaging_mat_cube`
- **Outside Map**: Product stored outside WMS-mapped locations

**Location type → cubic feet conversion** (from `historical.sql`; also drives slotting PE input where 1 PE = 60 cu ft):

| TypeId | Type | Cu ft/loc |
|--------|------|-----------|
| 1 | Bin slot | 0.91 |
| 2 | Pallet | 60.0 |
| 3 | Shelf | 6.71 |
| 4 | Half-pallet | 30.0 |
| 5 | Double-pallet | 120.0 |
| 6 | RingBin | 0.11 |
| 7 | ShoeShelf | 2.0 |

**TypeId names corrected 2026-12-14.** 6 and 7 were listed here (and in `historical.sql`'s comments) as Tote and Cart. `dbo.DIM_PackageType` says **RingBin** and **ShoeShelf**, and the dimension is authoritative. The cu-ft NUMBERS were right all along — the storage chart gives RingBin 4x12x4 = 0.11 and ShoeShelf 12x12x24 = 2.00, reproducing both exactly — so this is a pure naming fix with no numeric effect. It is the same failure mode `pe_factors.py` documents for the PE factors: the types someone had a real measurement for were right, and the ones named by guess were not. Two values in `historical.sql` remain **unreconciled and are deliberately untouched**: TypeIds 10/11 (DrawerBinS/DrawerBinL) both carry 3 cu ft where the chart measures 1.12 and 2.19 — not equal to each other, and both below 3, so drawer-bin cube is overstated; and TypeId 8 (TallPallet) carries 80 against `CUBE_PER_LOC_BY_TYPE`'s 60 and the 75 implied by its PE factor. All 2,988 TallPallet locations are at MDW-14, so beam spacing there settles it. These are physical cu-ft, a different quantity from `pe_factors.py`'s PE-per-location — do not reconcile one with the other.

**Historical SQL date granularity** (`historical.sql`): data is stored at three resolutions — monthly snapshots pre-2026, Sunday week-starts from 2026 up to 14 days ago, and daily for the last 14 days. This affects how trend lines look and why gap sizes vary on the timeline charts.

## Environment Variables (`.env`)

Most keys are read by `backend/config.py` via pydantic-settings (uppercase in `.env`). Exception: `ANTHROPIC_API_KEY` is **not** in the `Settings` class — the `anthropic` SDK reads it directly from `os.environ`. Do not add it to `Settings`.

| Variable | Purpose |
|----------|---------|
| `DB_SERVER` | Azure Synapse server hostname |
| `DB_DATABASE` | Synapse database name (`synapse_sql_datawarehouse`) |
| `DB_USERNAME` / `DB_PASSWORD` | Synapse credentials |
| `DB_DRIVER` | ODBC driver name (default: `ODBC Driver 18 for SQL Server`) |
| `ANALYTICS_SERVER` | Analytics DB server (`shipbobanalytics.database.windows.net`) |
| `ANALYTICS_DATABASE` / `ANALYTICS_USERNAME` / `ANALYTICS_PASSWORD` | Analytics DB credentials |
| `SMTP_HOST` / `SMTP_PORT` | Mail relay (defaults: `localhost` / `587`) |
| `SMTP_USER` / `SMTP_PASS` / `SMTP_FROM` | SMTP auth + sender address |
| `ALERT_RECIPIENTS` | Comma-separated recipient list for alert emails |
| `CACHE_TTL_MINUTES` | In-memory cache TTL (default: `60`) |
| `APP_HOST` / `APP_PORT` | Uvicorn bind (defaults: `127.0.0.1` / `8000`) |
| `ANTHROPIC_API_KEY` | Required for `POST /api/chat`; install `anthropic>=0.40.0` (`pip install anthropic`) |
| `CHAT_MODEL` / `CHAT_EFFORT` / `CHAT_ENGINE` | Chat agent model (default `claude-opus-5-5`), effort (default `medium`), and `legacy` to switch back to the old prompt-stuffing chat |

**Replit migration env vars** (only needed when `PBI_CLIENT_ID` is set; switches `db.py` to query a Power BI semantic model via `executeQueries` instead of ODBC, for headless environments where `ActiveDirectoryInteractive` auth can't open a browser):

| Variable | Purpose |
|----------|---------|
| `PBI_TENANT_ID` | Azure AD tenant ID for service principal auth |
| `PBI_CLIENT_ID` | App registration client ID — setting this switches `db.py` to use `pbi.py` instead of ODBC |
| `PBI_CLIENT_SECRET` | App registration client secret |
| `PBI_DATASET_ID` | Power BI dataset ID (from dataset settings URL) |
| `PBI_WORKSPACE_ID` | Power BI workspace ID (from workspace URL) |

**`_refresh_gastank_inputs` runs its six steps 3-WAY PARALLEL (2026-09-28).** They are fully independent — each queries a different source and writes a different sheet/sidecar, and nothing reads what another writes — and almost all the time is spent waiting on Synapse, not computing. Serial they took ~13 min, the largest single block of a ~35 min chain; 3-way they take **6m 34s** (sum of parts 922.3s vs 394.0s wall = 2.34x). Measured per-step: `user_breakdown` 237.2s, `merchant_pipeline` 225.7s, `universe` 171.0s, `inbound_wro` 149.6s, `merchant_dim` 82.4s, `unit_forecast_merchant` 56.4s — so the two heavyweights are user_breakdown and pipeline, NOT UFM as its row count suggests. Two things make this safe: **(1) every write is already serialised** — `write_big_sheet_merge` and all the small-sheet xlsx upserts take `db._excel_write_lock`, so only the queries overlap (the historical OS-kill OOM in this area was openpyxl deserialising a whole workbook at 5-7 GB transient, not DataFrames of this size); **(2) a serial token warm-up** (`SELECT 1`) runs before the pool, because auth is `ActiveDirectoryInteractive` and firing six cold connections at once risks concurrent interactive-auth attempts. `MAX_PARALLEL = 3` bounds peak memory and simultaneous ODBC connections; the theoretical floor is max(237.2s) ≈ 4 min, so raising it to 4–6 would recover ~2 min more at more concurrent memory. Tasks are submitted longest-first. **Log lines from the six steps now interleave** — the timing table printed at the end is the readable summary.

## Background Jobs

`backend/forecast_accuracy.py` runs a daily scheduler thread (started in FastAPI lifespan). It:
1. Takes a snapshot of current regression slopes and D+7/D+14/D+30 projections
2. Reconciles prior snapshots against actuals from `SITE_HISTORY`
3. Computes per-site MAE/RMSE/bias, writes to `data/accuracy.xlsx`

Tracked metrics: `loc_cube_util_pct`, `loc_fill_pct`, `product_cube_pct`. Reconciliation horizons: 7, 14, 30 days.

**Backfill**: `GET /api/accuracy/backfill?weeks_back=16` calls `backfill_accuracy()` to retroactively compute accuracy from existing `SITE_HISTORY` without lookahead. Idempotent — skips already-reconciled keys. Cap is 104 weeks. The per-site accuracy is surfaced in the site detail modal under an "Accuracy" tab (rendered by `charts.js`).

On startup, the lifespan handler also cleans up any stale `tmp*.xlsx` / `tmp*.json` files left from interrupted writes in the `data/` directory. Two cleanup gaps to be aware of:
- `admin_notes.py` uses `_NOTES_FILE.with_suffix(".tmp")` for its atomic write, producing `data/admin_notes.tmp` — not a `tmp*.json` pattern, so the sweep skips it.
- `cache.py` writes `backend/.cache.json` via `tempfile.mkstemp(suffix=".json", dir=backend/)`, leaving `backend/tmp*.json` on a crashed write. The sweep only scans `data/`, so these accumulate in `backend/`.

Delete either manually if the server crashed mid-write.

## Utility Scripts

One-off scripts in `backend/` (run directly with `python -m backend.<script>`):
- `build_fallback.py` — rebuilds `data/fallback.xlsx` from scratch by querying all DB sheets
- `dump_historical.py` — dumps the `historical` sheet to CSV for inspection
- `clear_stale_unit_forecast.py` — wipes the `unit_forecast` sheet to force a full DB reload on next request
- `check_columns.py` — prints column names from all fallback.xlsx sheets (useful for debugging schema drift)
- `build_flowchart.py` — regenerates `data/Capacity_Dashboard_Flowchart.pdf` (8-page architecture/algorithm map). Requires `reportlab` (in requirements.txt).
- `build_mdw11_chart.py` — regenerates `data/MDW11_capacity_brief.pdf` (6-page MDW-11 capacity brief: KPIs, time-series with pipeline+WRO+outbound, merchant attribution, overdue reconciliation). Requires `matplotlib` (in requirements.txt). Pulls live data from a running uvicorn (must be on :8000). Per-merchant outbound from Analytics DB if reachable, mix-constant approximation otherwise.
- `build_uk_eu_gastank.py` — builds `data/gastank.xlsx` (or region-scoped `data/<slug>_gastank.xlsx` if `TARGET_REGIONS` is set at the top of the file): per-site, per-week capacity projection over a 52-week horizon (covers BF/CM ~wk 30 AND Q1 occupancy peak ~wk 44–48). Formula: `end_cube = start_cube + inbound_total + pipeline − outbound_total`. Inbound multiplier = `SEASONALITY_WEIGHT × seasonal_idx + RECENCY_WEIGHT × recency_idx`; outbound applies a peak-uplift on top of `unit_forecast × cube_per_unit`. **Floor `organic` inbound fallback at 0** — outbound already captures decay; negative organic double-counts. See "Gas-Tank Seasonality" below for the multiplier math.
- `build_gastank_v2.py` — builds `data/gastank_v3.xlsx` (module name kept as `build_gastank_v2.py` to avoid an import-rename cascade across its ~5 importers; output branded "v3" since 2026-08-19, when the seasonal-floor fix from the short-lived v3 experiment fork was promoted into this mainline engine and the fork was deleted — see `docs/gastank_v3_investigation_log.md`): per-**(Site, UserId)** 8-month forward projection. Routes each merchant into one of four buckets — `Established` (≥6mo tenure: 6mo linear slope × prior-year-same-month seasonality), `New_lite` (thin history: weighted blend of own × parent × planning-category × network averages), `Pipeline_only` (in `merchant_pipeline.xlsx` with `EstimatedCube > 0` but no current storage; lump-sum at expected_arrival, ramp outbound 0/30/60/100% over 4mo — **`In Units` on these rows is SYNTHETIC: do not sum or filter on it.** They have no stored inventory by definition, so no own ACU; the engine back-derives units as `EstimatedCube ÷ network-average ACU`, which is why 270 of 335 such rows share the identical implied 0.0801 cuft/unit and why the figures look deceptively precise, e.g. Lulus 5,243,992 units. `Vol Cuft` and `PE` are the trustworthy columns. A `SKUs` of 0 on these rows is also normal — it is an unpopulated SF field (`Number_of_SKUs_2__c`), and pipeline_only sizing runs off `EstimatedCube`/`PEs`, never SKUs), `Deadwood` (>6mo tenure + zero outbound 90d → flat). Inbound layering per month: `committed_in = max(pipeline, wro_scheduled)`; falls back to organic baseline if zero. **Pipeline is PROBABILITY-WEIGHTED (2026-09-28, `apply_pipeline_probability_weight`)** — the engine previously ingested every row at 100% of `EstimatedCube` regardless of funnel stage and never referenced `stage`/`Probability`/`forecast_category` at all. `Probability` is 0–100, fully populated (0 nulls in 6,130 rows) and already 100 on Closed Won, so weighting is a **no-op on committed business** and only discounts the speculative tail: network total 232,765 → 215,142 PE (−7.6%), with `Validating Solution` 10,735 → 2,147 PE (Lulus alone 7,000 → 1,400, a row with no UserId, site or region). **Ticket-backed rows are EXEMPT** — JIRA rows carry `Probability = 0` because SF never populates the field, so a naive weight would zero out the 19,108 PE of `Ticket / Done` access requests; anything whose `input_source` involves a Ticket (`Ticket`, `Both`) keeps full value, as does a missing/unparseable Probability. `PEs` is weighted alongside `EstimatedCube` because `extract_pipeline_only` takes `max(EstimatedCube, PEs × RAMP_CUFT_PER_PE)` — weighting only the cube would let the unweighted PEs side win the max(). Applied **once** at the single entry point (after `resolve_pipeline_sites`) so the monthly lookup, the bucket test and that bucket's volume-cap basis all agree; deliberately NOT pushed into `merchant_pipeline.sql`, so the stored sheet stays raw and slotting / planning / the dashboard are unchanged. `pipeline_weight` is retained as an audit column. **`In Source` column (added 2026-09-28)** mirrors `Out Source` and answers whether a month's inbound is OBSERVED or INFERRED — the distinction between plannable demand and a model opinion. Base values: `wro` (booked WRO, cube-native from `inbound_wro.sql`), `pipeline` (signed SF/JIRA committed cube), `wro+pipeline` (only when `INBOUND_LAYERING_MODE == "sum"`), `organic` (seasonal × historical baseline — NOT committed), `deadwood` (locked at zero); blank on the `Now` row, which is current state. A modifier is appended **only when a downstream clamp actually moved the number**, so the label always explains the figure shown: `+steady` (steady-state lock forced in = out), `+floor` (the in ≥ out floor raised it), `+capped` (demand-anchored `MONTHLY_IN_OUT_RATIO × out` cap bound it), `+winddown` (wind-down dampener bound it). Flows to the GlidePath `Occ` tab next to `In Units`. Measured on the 2026-09-28 build: only **7.2%** of future merchant-months are committed (`wro`/`pipeline`) — 92.8% is inferred, and `organic+floor` is the single largest bucket, i.e. the steady-state floor drives more inbound than seasonality does. **Per-type loc allocation is PATH-INDEPENDENT (standardized 2026-09-23):** `vol[m] >= start_vol → locs[t] = cur_locs[t] + (vol[m]−start_vol)×share[t]/cuft[t]`; `vol[m] < start_vol → locs[t] = cur_locs[t] × (vol[m]/start_vol)`. Additive above today's cube, proportional below, **both anchored to the snapshot** (not to the prior month), so `locs(vol)` is single-valued. `share[t]` is the merchant's cube-by-type mix fixed at the snapshot. The theoretical `CUBE_PER_LOC_BY_TYPE` divisor still governs incremental cube, and applies wholesale only to merchants with no observed footprint (brand-new / pipeline_only). **The only change from the long-standing original is removing path dependence**, which fixed a genuine **ratchet**: growth minted locations at the theoretical rate while depletion scaled proportionally, so an oscillating merchant gained on every up-move and gave back only proportionally on every down-move (AMOS at ABE-5 returned to its exact starting volume of 647,005 cuft carrying 8,118 PE against 5,588 PE at that same volume today). **Backtested** over 5,541 merchant-sites (2026-05-04→2026-09-01, both rules fed ACTUAL observed volumes so only allocation is scored): median abs err 8.5% vs the original's 10.7%, mean 29.7% vs 31.7%, aggregate 491,520 vs 483,962 predicted locations against 518,060 actual; on the 1,213 oscillators median err fell 22.1%→15.9%. **A proportional-at-observed-density variant was built, shipped, and REJECTED by that backtest** — it won the median (9.3%) and every density band below 1.0, but being multiplicative it has unbounded sensitivity to a small starting cube and predicted **2,599,805** locations against 518,060 actual (5x overshoot, 148.8% mean err), inflating the Apr-2027 network forecast +23% and mis-converting PE-denominated commitment cube (Paperlike's 72-PE commitment became 896 PE). Do not "fix" the additive form's −3.9% median bias (−10.4% on growers) by switching to proportional without re-running the backtest. **Note the divisor is THEORETICAL capacity, so corrupted recorded cube still distorts this projection** (AMOS at ONT-11: raw 28,771 → capped 9,914) — that is corrected at source by the derived dims rules in `queries/user_breakdown.sql` / `queries/inbound_wro.sql`, deliberately not compensated for in the allocator. For `established` merchants, `INVENTORY_FLOOR_AT_CURRENT`'s level scales with `SEASONAL_FLOOR_MIN_RATIO=0.5` clip(seas_in[month], 0.5, 1.0) instead of a flat 1.0× floor, so a genuine seasonal trough can decay instead of being held at Now. Caches SQL results to `data/.gastank_v2_cache/`; pass `--refresh-queries` to bypass. **TTL is per-query (2026-09-28)** — `CACHE_TTL_HOURS = 12` by default, overridden in `CACHE_TTL_HOURS_BY_NAME` (keyed on the pickle stem, NOT the `.sql` filename — the `hist_inbound` cache is written by `hist_inbound_v2.sql`). `hist_inbound`, `hist_outbound`, `dim_user_names` and `dim_packagetype` hold **168h (7d)**. Why: a once-daily refresh always missed the flat 12h TTL, so every slow query re-ran. Profiling the 2026-09-24 build, the engine spent **10m14s of 12m36s in SQL** (`merchant_fc_week` 4m36s, `hist_inbound` 2m48s, `dim_user_names` 1m20s, `hist_outbound` 1m19s) and only ~45s on projection math; with every cache warm the same engine runs in **1m58s**. The four extended ones are safe to hold for a week because `fit_trend`/`merchant_seasonality` explicitly EXCLUDE the current partial month, so intra-month staleness cannot move what they read, and prior complete months don't change. **But a CALENDAR-MONTH ROLL breaks that reasoning, so `hist_inbound`/`hist_outbound` additionally invalidate whenever the cache was written in a different month than now** (`_MONTH_BOUNDARY_CACHES` + the month check in `_is_cache_fresh`, added 2026-10-05). The hole: "prior complete months don't change" is true, but a month *becomes* complete at the roll, and the cached copy of that month is whatever partial data existed when it was pulled — and the seasonality/trend helpers key off `pd.Period(datetime.today())`, the REAL calendar rather than the `GASTANK_TODAY` pin, so they start counting last month as complete the instant midnight passes. Caught live on the 2026-10-05 build, exactly 7 days after 2026-09-28: both pickles sat at **165h, just under the 168h wire**, and `hist_inbound` topped out at **2026-08 with no September at all** while `hist_outbound` carried a September **truncated at the 28th** — so inbound and outbound seasonality would have been computed over *different 12-month windows*, which the `MONTHLY_IN_OUT_RATIO` caps then compare against each other. The dim lookups are deliberately NOT in the set (no month axis), and the 12h caches re-pull well inside a month anyway. Cost when it fires is one extra `hist_inbound` + `hist_outbound` pull (~4m), once per month. **`merchant_fc_week` is deliberately NOT extended** — it is already incremental and carries the actual weekly on-hand the momentum overlay compares against, so weekly staleness would blunt the momentum lift; its cost is Synapse scan time, not transfer, so a wider TTL is the wrong fix. Commitment-side inputs (`merchant_pipeline`, `inbound_wro`, `universe`, `merchant_dim`) stay at 12h since they are the fast-moving data. `--detect-relocations` (with `--reloc-weeks`/`--reloc-min-pe`/`--reloc-net-balance-max`/`--reloc-out`) runs a report-only relocation-candidate detector instead of the full build (folded in 2026-08-19 from the former standalone `detect_merchant_relocation.py`) — flags merchants whose actual on-hand PE is leaving one site and arriving at another (the engine has no re-routing mechanism for an established merchant physically moving between two live sites), gated on same-region + net-balance-cancels-out to avoid false positives (e.g. growth at two unrelated sites, or a cross-region merchant). The main build auto-tags any already-detected relocations (`known_relocation`/`relocation_note` columns on the `export` sheet) from the newest `merchant_relocation_candidates_*.xlsx`, if one exists — informational only, does not reroute cube. `NEW_LITE_PIPELINE_RAMP` (overhauled 2026-08-31, see `docs/gastank_v3_investigation_log.md` Investigation 5): holds a barely-arrived new_lite merchant at their SF/JIRA-committed cube instead of their thin actual receipt, sourced from `queries/pipeline_recent_commitments.sql` (same commitment figures as `merchant_pipeline.sql`, but WITHOUT its live-inventory exclusion, which used to erase the commitment the instant the merchant received their first unit — before the ramp ever saw it). No flat size cap (the old `RAMP_MAX_PE=550` blocked legitimate large onboards as hard as bad data) — instead self-correcting: floor lifts once actual/committed reaches `RAMP_MATERIALIZED_PCT=0.80` (graduated) or after `RAMP_LOOKBACK_DAYS=120` without reaching it (expired, flagged `ramp_expired_unmaterialized`/`ramp_pct_at_expiry` on the export sheet + logged at build time for ops review). **Grain fixed twice more, then exempted from a downstream cap (Investigation 8):** the commitment is now keyed by `(UserId, Region)` — not `UserId` alone — so two independent, different-region tickets for the same merchant (Baerskin: Midwest 1,500 + Northeast 2,000) don't get summed and dumped onto one site (fixed 2026-09-04); and within a region with multiple current-state FCs, the committed cube is split proportionally by each FC's share of the merchant's actual cube, not floored at the full amount independently at every FC (Truvani: was projecting to ~12,000 PE combined against a real 6,001-PE commitment across MDW-10 + MDW-14; fixed 2026-09-07). One more layer: `normalize_over_projected.py`'s generic 12% MoM cap doesn't know about the ramp and was throttling Truvani's correctly-attributed 6,013-PE MDW-14 share down to 630 PE by Feb 2027, treating a verified SF/JIRA commitment like unverified organic over-projection — fixed 2026-09-08 by excluding `pipeline_ramped=True AND not ramp_expired_unmaterialized` pairs from the cap's flagged set (same pattern as the pre-existing MerchForecast exclusion); once the ramp itself expires unmaterialized past 120 days, the exclusion lifts automatically and the row falls back to an ordinary capped organic/forecast projection.
- `build_glidepath_export.py` — builds `data/Gastank GlidePath <MM.DD.YYYY> Floored Reach V3 build.xlsx`, the file uploaded to Replit. Reads the newest `gastank_v3_<date>_momentum_normalized.xlsx` and derives its month axis from `gastank_window` (fixing a real staleness bug found in the file it replaces, which had hardcoded month columns that silently desynced on the 2026-08 calendar roll). Standard 7th step of the "Gastank Full refresh" chain. **Capacity is LIVE (2026-09-01)** — both Fullness sheets read `Total_PE_Capacity`/`Reach_PE_Capacity` from the momentum twin's `site_reach_month` sheet (see `build_momentum_overlay.py`), not the retired `data/site_pe_capacity.csv`. That static file was found stale (never updated since its 08-18 seed) and was silently understating capacity at several sites — 5 sites showed >100% Reachable Fullness *today* using it, which resolved to a max of 95% using live capacity. `site_pe_capacity.csv` is left on disk but unread by any code.
- `wro_book.py` — **single source of truth for the open-WRO book the projections run on (2026-11-02, user directive — "the Realtime Storage Optimiser has the correct inbound WRO data").** Every consumer used to read the cached `inbound_wro` sheet, whose `Inbound_Cube` is `Units × (L×W×H×0.00058)` — the **same dims-derived quantity this project has spent months proving corrupt** (AMOS, Paperlike, the 56 rows `data_quality` still flags each build). The Power BI "IB Forecast" model instead carries `Est Pallets`, which this file previously described as "computed from each SKU's recorded pallet pack, so immune to the dims fault by construction". **THAT WAS WRONG (corrected 2026-11-10, NewlyNamed/MDW-10).** The measure applies ONE cu ft/unit PER MERCHANT: 209 of the 238 merchants with 8+ open WROs carry a single identical ratio across every row, and the ratios differ merchant to merchant (0.110, 0.706, 0.401...). It is a merchant-level average, not a per-SKU pallet pack. Consequence: it is **correct on average and wrong on every line**. NewlyNamed books 110,068 units of stickers, inserts and labels (Rectangular Stickers 8.00x5.00x0.10 = 0.0023 cu ft/unit; Circular Stickers 0.0004) at the merchant's blended 0.168 cu ft/unit, set by their boxes and products — **309.1 PE against a real ~10.3 PE, over by ~30x**. The basis is still better than the dims sheet for the corrupt-dims merchants it was adopted to escape, so it stays; but a single WRO's PE is NOT evidence about that WRO. A per-SKU basis is not a drop-in replacement: summing `units x L*W*H` over the open book gives **25,264 PE against the book's 16,766 (+50.7%)** on the 369 pairs with near-complete dims, i.e. it reintroduces exactly the dims overstatement. The fix has to be per-SKU density with observed inventory density preferred where the SKU is already stocked and the `queries/dims_outliers.sql` impossibility rule applied — NOT a straight swap to dims. Mechanics: `storage_optimizer/pbi_client.py --export` evaluates that measure and writes `wro_from_pbi.xlsx` in seconds with no Synapse cost. `queries/inbound_wro_pbi.sql` records the attempt to rebuild the measure in SQL and why it was abandoned (only 14.6% of units have a pallet pack; the report's pallets are neither `units/pack` nor a fixed cu ft). **Reconciled on the 2026-11-02 book: units 42,185,425 vs 42,209,701 (−0.1%) — the SAME WROs — but in-window PE 62,967 vs 52,273 (−17.0%) on identical dates.** The gap is concentrated exactly where dims are corrupt (MDW-14 uid=397632 reads 2,265 PE of cube against 186 PE of booked pallets, 12.2×; ABE-4 uid=356420 4.1×; ABE-5 uid=370145 3.9×) while the **median** common pair is 0.83×, i.e. the sheet understates a typical merchant and a handful of poisoned ones carry the overstatement — the dims signature, not a conversion difference. Also gives real ETAs (the sheet's final CASE snaps every past-due WRO to the current week start, and **22,058 PE / 18.0M units — over a third of the book — is past due**), resolves the three Hub sites (NA-12/NA-26/NA-28) through the transfer plan, and carries WRO id, load type, appointment flag and new-SKU counts. **`Inbound_Cube` is emitted as `Est Pallets × 60`**, so every consumer that divides by `CUFT_PER_PE` recovers the model's own pallet figure exactly and no call site changed shape. **Overdue policy is a setting, not a decision made here** — `WRO_OVERDUE_POLICY` defaults to `snap`, reproducing what `inbound_wro.sql` does today, so this change is basis-only and measurable in isolation; `keep`/`drop` lose the 22,058 PE of past-due book, and `snap:<days>` snaps the young and drops the stale (the age cutoff `planning_v2` already applies to pipeline rows at 60 days — on this book `snap:60` keeps 21,025 PE and drops 1,032 PE over 442 rows). Source selection via `WRO_BOOK_SOURCE` (`auto`/`pbi`/`sheet`); **an export older than `WRO_PBI_MAX_AGE_DAYS` (7) is refused** and the sheet used instead, because the chain rebuilds the sheet every run while the export is refreshed by hand. Consumers: `build_gastank_v2.load_excel_state`, `wro_commitment` (both lookups), `build_momentum_overlay` (WRO-wave lift + `dock_load`), `build_absolute_layered`. `build_uk_eu_gastank.py` is NOT repointed — it is off the standard chain.
- `wro_commitment.py` — **booked-WRO commitment floor for the 12% MoM cap (2026-10-07, user directive — Eight Sleep/LAX-1).** The cap already exempted MerchForecast pins and active `NEW_LITE_PIPELINE_RAMP` rows on the principle that *sourced* growth shouldn't be throttled like unverified trend extrapolation; it did not exempt a booked WRO, which is strictly more observed than either — physical inventory with a date, already scheduled into a building. Eight Sleep at LAX-1 held 16 open WROs (123,301 units / 908 PE; 715 PE landing Oct 2026, 193 PE Nov) against a 688-PE position, and the cap pinned them to `688 × 1.12ⁿ` — 771 PE in October — so the Occ tab showed 36,284 inbound units against 89,377 booked and the merchant didn't reach its committed level until Apr/May 2027. The *peak* was roughly right; the **phasing was ~6 months late**. This is a **FLOOR, not an exemption**: `allowed[m] = min(raw_model[m], max(cap_ladder[m], now + cum_wro[m]))`. The `min()` half is load-bearing — it can only release the cap *up to the model's own projection*, never invent growth; months past the last booked WRO fall back to the ordinary ladder. Measured live on 2026-10-07: Eight Sleep Oct 771 → **1,006.5** (not the 1,454 floor — the model's own raw value bound it), Nov 863 → 1,439; 28 of 75 canonical rows and 18 of 53 export rows released; **network effect only +0.5%**. **Dims-suspect rows get no floor WHILE THE BOOK IS DIMS-DERIVED** — that floor derived from `Inbound_Cube` as `inbound_wro.sql` computes it, the same quantity corrupted for inflated-dims merchants, so applying it there was circular (bad cube justifying release of the cap that contains bad cube). **The exclusion lifts automatically on the Power BI `Est Pallets` basis (2026-11-02)** — pallet packs never touch item dims, and the floor's other input `now_pe` comes from the PE pivot, so no part of the floor is dims-derived; 17 flagged pairs carrying 2,478 PE of booked WRO regain a floor (LTN-1 uid=412550 869 PE, MDW-11 uid=415285 690 PE). `floor_exclusions()` makes that call once and **both** cap implementations ask it, instead of each deciding. Simulated without that exclusion it handed AMOS **+1,751 PE** of peak at ONT-11 and +1,015 at ABE-5, exactly backwards since the cap is load-bearing there; `data_quality.py` already states the rule ("when dims_suspect, prefer PE / type-loc-based cube over VolumeStored-derived numbers"), so this follows the existing convention. **Imported by BOTH cap implementations** (`normalize_over_projected.py` and `build_normalized_canonical.py`) — they re-implement the same cap independently and the 2026-09-08 ramp exemption had to be applied twice for exactly this reason. Audit gains `Booked_WRO_PE` + `WRO_Floor_Applied` columns. Outbound is deliberately NOT subtracted from the floor: it is a ceiling-raiser bounded by `raw_model[m]`, which already nets outbound. Only OPEN WROs count (`inbound_wro` is a full-replace open-orders snapshot), so nothing double-counts against `Now`.
- `divergence_screen.py` — **commitment-vs-projection evidence sheet (2026-11-10, Be Finch/MDW-10).** Four columns per merchant-site: **Committed** (the SF opportunity or JIRA ticket), **Current**, **Booked WRO**, **Projected**. Be Finch read 30 / 195 / 357 / 525 — signed for 30 pallets, holding six times that, with ten times that booked — while both the ticket (SCO-39591) and the opportunity sat unrevised since August. The engine was right throughout: at the merchant's observed packing (84,358 units across 185 Pallette locations = 456 units/pallet) the book's 357 PE is conservative. **The commitment was never missing, only unread** — `merchant_pipeline.sql` drops a merchant the instant they hold live inventory, but `queries/pipeline_recent_commitments.sql` keeps the same figure without that exclusion and the chain already caches it for `NEW_LITE_PIPELINE_RAMP`; this is its second reader. **Moves no PE.** Region→site allocation reuses the ramp's own rule (split by each site's share of current position), so the sheet cannot flag a merchant over an allocation it invented. **Age decides which divergence counts**, on the `RAMP_LOOKBACK_DAYS=120` line: before it `over signed` (projected ≥2× committed) — after it `under signed` (projected ≤0.5×, capped at `UNDER_REVIEW_DAYS=365`, beyond which it is archaeology). Holding *less* before the deadline is NOT a finding — that is what a ramp period is for, and flagging it caught merchants whose commitment was dated in the future. Undated commitments are dropped (they fit neither side) — **4,192 of 9,241, 45% of the book, a data-entry gap no code here can close**. `Record`/`Record Link` deep-link to the winning SF opportunity or JIRA ticket; `SF PE`/`JIRA PE` carry BOTH figures, because where the two records disagree (13 of 40 rows on the first build; Wolfworthy 25 vs 1,200) the disagreement is the finding, not the committed number. Written as the **Divergence** sheet by `build_glidepath_export.py`. NOTE: `pipeline_recent_commitments.sql`'s SF side was split into a per-opportunity temp (`#sf_rows`) + argmax (`#sf_top`) so the opportunity Id could be carried out; `#sf_commit` still takes `MAX()` over it, verified identical by running the old and new queries against Synapse at the same instant. Its `FULL OUTER JOIN ... ON s.Region = t.Region` still cannot match NULL regions, so those merchants emit duplicate unmatched rows and are invisible to this sheet — pre-existing, unfixed.
- `trim_overlay_window.py` — trims a gastank overlay workbook to the `gastank_window` month window; **a required chain step** between the AMOS overlay and `add_pe_to_amos_overlay`. The canonical build carries a 12-month horizon while the export chain is 8 months; untrimmed, the out-of-window months reach `normalize_over_projected` and are left **uncapped**, then the exports silently truncate. Handles both sheet shapes — long (`site_mom`/`merchant_mom`, filters the `Month` column) and wide (`region_summary`/`site_summary`/`export`, drops `"<Metric> <Mon YYYY>"` columns outside the window); all other sheets pass through. Warns when a window month is **absent from the source** (the tell that the pin and the build disagree). `--dry-run` to preview.
- `build_absolute_layered.py` — builds `data/absolute_layered_<today>.xlsx`: a deliberately naive projection that bypasses all forecasting math. Formula is `current_cube + cumsum(WRO_in_month) + cumsum(pipeline_in_month)` (then `/60` for pallets). No seasonality, no regression trend, no inbound/outbound ratio — only observable, committed inflows. Sheets: `merchant_layered`, `site_layered`, `region_layered`, `comparison` (this view vs the gastank model). Use this as a sanity floor when the gas-tank looks off — if absolute-layered is higher than gas-tank, gas-tank is suppressing committed cube; if lower, gas-tank is inferring inbound from seasonality.
- `export_gastank_to_replit.py` — builds `data/gastank_projection_export_<date>.json`/`.csv` (per-merchant `util_pct` rows for Replit ingest). Reads the newest `gastank_v3_<date>_momentum_normalized.xlsx` (glob updated 2026-09-02 — was still looking for the pre-rename `..._fully_normalized.xlsx` and would have silently matched zero files) and derives its month axis from `gastank_window.month_labels()` (was a hardcoded list). **Ceiling fixed 2026-09-02** (see `docs/gastank_v3_investigation_log.md` Investigation 7, un-punting Decision 2): the old `_ceiling()`/`PE_FACTOR` used `TotalLocations` from `site_summary` as a capacity denominator — that column is actually the sum of *currently-occupied* locations (the same naming trap documented for `Total_Sq_ft` elsewhere in this file), making the ceiling self-referential and `util_pct` read ~100% at "Now" for every site by construction. Now reads `Total_PE_Capacity` directly from `site_reach_month` (same live source as `build_glidepath_export.py`). Not part of the standard "Gastank Full refresh" chain — run on demand.

## Planning Engine

`backend/planning.py` converts `get_forecast_ts()` output into structured planning projections. Key logic:
- **Input**: the same 26-week forecast-ts data structure used by the timeline charts (site deltas broken into `pipeline`, `wro`, and per-merchant arrival rows)
- **Status thresholds** (based on projected Loc Cube Util %): At Risk ≥85%, Watch ≥75%, On Track ≥60%, Needs Fill <60%
- **Horizons**: short-term = weeks 1–13 (snapshots at wk 4, 8, 13); mid-term = week 26 cumulative from now
- **Projection method**: cumulative from current occupancy — adds `pipeline + wro` deltas only; outbound is intentionally excluded (already baked into the regression baseline in `transform.py`)
- **Regional rollup**: capacity-weighted (not site-count-weighted) — sums raw cube values across sites, then divides by total regional capacity
- **Alert lists**: at-risk sites sorted descending by projected %; needs-fill sites sorted ascending; both scoped to the selected horizon

`GET /api/planning` is a **synchronous** endpoint (no separate cache) — it calls `get_forecast_ts()` which internally uses the in-memory cache.

## Planning Sandbox

`backend/planning_v2.py` overlays two analyses on top of `build_planning_data()` output. The motivation is that the standard planning view silently counts overdue pipeline as committed inbound — sites can show "At Risk" purely because of stale rows that will never actually arrive.

**Two parallel tracks** (the frontend `planning_v2.js` renders these as side-by-side workstreams):
- **Sales Track**: overdue reconciliation — STUCK + PENDING rows are *phantom* cube; chase the merchant or kill the row
- **Ops Track**: `clean = max(worst − phantom, 0)` projections; this is what ops should actually plan to

**Reconciliation verdicts** (`_classify` in `planning_v2.py`) — applied only to rows where `expected_arrival < today`:
- `LIVE` — UserId currently has stored cube at the site
- `WAS LIVE, ZEROED` — Had cube in the last 14d but is now 0
- `PENDING` — Never appeared in stored history; <60d overdue
- `STUCK` — Never appeared; ≥60d overdue (likely abandoned)
- `NO USER ID` — Pipeline row has no UserId to match

**Phantom-cube subtraction** (important): `clean_cube = max(worst_cube_floored − phantom_cube, 0)` where `worst_cube_floored = max(worst_cube, 0)`. The double-floor matters because `_cumulative_pct` in `planning.py` can return negative cube when organic regression decay outpaces ingest (unphysical), so we floor at 0 *before* subtracting phantom; otherwise the subtraction can produce nonsense at sites with low ingest.

**Headline list split**: any site where `worst_status == "At Risk"` is bucketed by `clean_status`:
- `genuine_at_risk_*` — clean is also At Risk → real ops problem
- `phantom_only_at_risk_*` — clean is below At Risk → pure pipeline-hygiene fix

**Concentration / fragility**: `build_concentration` aggregates merchant arrival cube across all 26 weeks of `forecast_ts.sites[*].deltas[*].merchants[*]`. A site is `fragile` when top-2 share ≥ 75% AND merchant_count ≥ 2 AND total_pipeline_cube > 0.

**Thresholds** (mirrored back in the response under `sandbox.thresholds`): `STUCK_DAYS=60`, `PENDING_DAYS=14` (used as the cutoff for "recent enough to still be PENDING"), `fragile_top2_pct=75`. These reuse `_status` from `planning.py` for At Risk/Watch.

## Slotting Engine

`backend/slotting.py` scores sites for new merchant placement. Key logic:
- Hard knock-outs: capability flags (hazmat, temp control, GMP/GFSI, DG, B2B), site closing within 12 months of go-live
- Scoring weights: cube headroom 40%, reachable fill 40%, trajectory 20%
- Cube headroom accounts for current occupancy + committed pipeline (`merchant_pipeline.EstimatedCube`) + awaiting WRO + merchant ask
- Default SKU density fallback: 3.0 SKUs/loc when a site has no occupancy data
- Pipeline rows outside a ±120-day window (older than 120 days past OR more than 120 days future) are excluded — mirrors the window in `merchant_pipeline.sql`
- Low-SKU merchants (<5 loc ask) pass through reachable-bin saturation as a warning, not a hard knock-out
- `preferred_region` is a **client-side** sort in `slotting.js` — it reorders qualified results but is not sent to the backend
- PE input in the UI converts to cube: `1 PE = 60 cu ft` (matches Pallet type above)

**UI: autocomplete unions `merchant_dim` + `merchant_pipeline`** (in `slotting.js`). Pure-`merchant_dim` would miss SF-Unassigned prospects (no UserId minted yet) — exactly the merchants slotting is most useful for. On panel open, the dropdown is repopulated once `/api/merchant-pipeline` resolves. The lookup function also falls back to `CompanyName` match when no UserId is available.

**UI: density-profile badge** surfaces `cu ft/SKU` on lookup and on the results header. Bands: bin-dense (<1), typical (1–5), shelf/half-pallet (5–20, amber), pallet-dominant (20–50, amber), bulk pallet (≥50, red). High-ratio merchants are flagged because the SKU-density math (using site-average `dist_SKUs_sum / Occupied_reachable_locs`) tends to under-state location demand by 3-5× for pallet-heavy profiles — see e.g. Ultrahuman at 60 cu ft/SKU (51 SKUs / 3,060 cu ft).

**Known limitation — site-average density is a proxy.** The merchant inherits the *site's* observed SKU/loc ratio, which is wrong when the new merchant's product profile differs from the incumbent mix (apparel-heavy site getting a bulk-pallet supplements tenant, or vice versa). Better approaches in priority order: (1) use merchant's own past `user_breakdown` if onboarded before; (2) use a SF `Industry`-segmented median computed from `user_breakdown × merchant_dim`; (3) fall back to site average. Tier 2 is the meaningful unlock and is not yet implemented.

`POST /api/slot-merchant` request body (`requested_pes` is an alternative input — converted to cube as `PEs × 60`):
```json
{
  "requested_cube": 0.0,
  "requested_pes": 0.0,
  "sku_count": 0,
  "needs_hazmat": false,
  "needs_temp_control": false,
  "needs_gfsi": false,
  "needs_dg": false,
  "is_b2b": false,
  "golive_date": "YYYY-MM-DD"
}
```

## Gas-Tank Seasonality

`build_uk_eu_gastank.py` and `build_gastank_v2.py` both derive their multipliers from `hist_inbound.sql` + `hist_outbound.sql` (last 12 months, **active-merchant cohort only** — non-zero inventory yesterday — so churn doesn't inflate seasonality).

**Per-(FC, calendar_month) indices** (computed for inbound and outbound independently):
- `seasonal_idx = same-calendar-month avg / 12-mo avg` — prior-year same-month signal ("Nov was historically 1.2× the avg")
- `recency_idx = trailing-RECENCY_MONTHS avg / 12-mo avg` — current-trend signal ("last 3 mo are 0.85× — peak isn't materializing")
- `blended_mult = SEASONALITY_WEIGHT × seasonal_idx + RECENCY_WEIGHT × recency_idx` (defaults: 0.70 / 0.30, must sum to 1.0; `RECENCY_MONTHS=3`)

**Inbound application** (per (site, week)):
1. `wro_scheduled` from open WROs (`inbound_wro.sql`, cube-native)
2. `inbound_baseline` = per-site avg weekly WRO across first 13 wk where wro > 0
3. `seasonal_inbound = inbound_baseline × in_blended_mult`
4. `wro_seasonal_imputed = max(0, seasonal_inbound − wro_scheduled)` (don't double-count what's already on the books)
5. Falls back to `organic_baseline` (floored at 0) only when both 1 and 4 are zero
6. `inbound_used = wro_scheduled + wro_seasonal_imputed` (or organic fallback)

**Outbound application** — peak-uplift only, never deducts in slow months because `forecast_ts`'s `unit_forecast` already encodes the baseline trajectory:
- `outbound_base = unit_forecast × cube_per_unit` (past unit-forecast horizon → trailing-4-wk mean)
- `outbound_peak_uplift = outbound_base × max(out_blended_mult − 1, 0)`
- `outbound_total = outbound_base + outbound_peak_uplift`

**Why floor `organic` at 0** (also called out as a feedback memory): outbound already captures organic decay; a negative organic inbound double-counts it and produces unphysical cube drops in slow months.

`build_gastank_v2.py` reuses the same active-cohort SQL but applies the seasonality at the **per-merchant** grain (own × parent × planning-category × network blend for `New_lite`, prior-year-same-month for `Established`); see the script docstring for bucket routing.

## Pipeline SQL Data Sources

`backend/queries/merchant_pipeline.sql` is built from **raw SF + JIRA tables**, not the derived fact tables:

| Stage | Source table | Key fields added vs old approach |
|-------|-------------|----------------------------------|
| JIRA (`#ticketdata`) | `sco.FACT_JiraSCOPSTickets` | `D2C_SPM`, `B2B_SPM` (split), `UPO`, `ticket_kitting`, `needs_extra_storage`, `InboundType`, `B2BDestination`, `ticket_ids` (comma list), `TicketCreatedDate` |
| SF (`#sfoppdata`) | `SalesForceOpportunity` + `SalesForceAccount` + `salesforceuser` | `IMName` (impl. mgr), `AEName`, `SFNCapabilities` (raw multi-select string), `PeakMonths/PeakVolume`, `IPPBilling`, `Probability`, `AccountSpecifics` |

**PE fix (v3)**: `pallets = MAX(NumberofPalletsSentinFirstWRO, Pallet_on_Hand__c)`, then `GREATEST(SKUs, pallets)` with a 550-cap guard. Logic: if `GREATEST(SKUs, pallets) ≤ 550` use that value; if `> 550` trust pallets if non-zero, else estimate `SKUs / 5`. v2 resolved pallets as first-WRO-first (`COALESCE(NULLIF(FirstWRO,0), PalletOnHand)`), which sized merchants to their first truck, not their inventory position — DIV Brands: 150 first-WRO vs 1,500 on hand, a 10× under-size. Old (v1) code used `sco.FACT_SalesforcePallets` and had no SKU fallback.

**SF region labels are spaced** (`North East` / `South East` / `South West`) while access-side labels are not (`Northeast` / `Southeast` / `Southwest`). Part A's SF join is on `UserId AND Region`, so unmapped variants silently drop ALL SF opp data for FC-assigned merchants in those regions. The sf_raw normalization CASE (mirrored in Part D) maps the spaced variants.

**Multi-select regions are SPLIT (2026-09-28)** — `Region_s__c` is a multi-select picklist, so a merchant heading to several regions arrived as `North East;South East;West Coast`, matched no CASE branch, fell through the `ELSE` intact and became an unroutable pseudo-region: 324 rows / 21,040 PE that existed in the Occ tab but could not be attributed to any site, so it vanished from every site summary (Kudos 2,500 PE, AG1 1,214, Her Fantasy Box 1,000, Drink LMNT 1,000…). `sf_raw` now does `OUTER APPLY STRING_SPLIT(Region_s__c, ';')`, normalises each token through the same CASE, and the existing `GROUP BY UserId, Region` aggregates them like any single-region row. The five SUM'd demand columns (`SKUs`, `SPM`, `PEs`, `PEs × 60`, `PeakVolume`) are divided by `RegionSplitCount` so the total is **allocated** across the named regions, not duplicated (user directive: a multi-region opp means the merchant is going to all of them). Verified A/B: 324 → 27 multi-select rows, 15,093 PE routed, total delta +0.03% — inside live-SF run-to-run drift. Three gotchas worth keeping: **(1) `OUTER` not `CROSS` APPLY** — `STRING_SPLIT('', ';')` yields one empty row which the non-empty filter removes, so CROSS APPLY would silently DELETE every blank-region opportunity; **(2) `RegionSplitCount` counts semicolons** rather than re-splitting, so it is a plain deterministic scalar (no correlated subquery or window function, both awkward in Synapse) and matches the emitted row count for well-formed strings; a malformed `A;;B` under-allocates one share, which is conservative; **(3) single-region rows are untouched** — no semicolon means count = 1 and one split row.

**Part D (`UserId = 0`) is deliberately NOT split.** It dedups to one opportunity per company via `ROW_NUMBER() PARTITION BY a.Name ORDER BY CloseDate DESC` + `WHERE rn = 1`, so splitting inside that subquery requires adding the region token to the partition key — and doing so **resurrects opportunities the dedup was discarding**, which is a change to *which opps count*, not an allocation. Measured when attempted: +1,835 PE in that block, concentrated in companies whose surviving row previously had 0 PE (evry jewels 30 → 1,010, Death Wish Coffee 0 → 445), with some moving *down* as the dedup winner changed (Faire −161). This was tried, measured and reverted 2026-09-28. To do it correctly the `OUTER APPLY` must sit **outside** the `rn = 1` filter so the winning opp is chosen first and only its region string is split — a restructure, not a tweak. ~5,947 PE stays unroutable meanwhile. Note also that the largest single unassigned row, Lulus at 7,000 PE, has `Region = NULL` outright (not a multi-select), so no split can route it.

**Capability flags from SF**: parsed with LIKE from `SFN_Capabilities_Needed__c` (semicolon-delimited multi-select). Patterns: `%Hazmat%|%Hazardous%|%Dangerous Goods%`, `%Temperature%|%Temp Control%|%Cold%`, `%B2B%`, `%GFSI%|%GMP%`, `%Kitting%`.

**FC resolution in Parts C/D**: joins `DIM_FulfillmentCenter` by name (`NearestAirport_Code_SequenceNumber + ' ' + CenterName = Fulfillment_Center_s__c`) instead of by ID, since raw SF stores site names.

## Planned Migration: Replit + Power BI

The team plans to host on Replit for shared URL access. Because `ActiveDirectoryInteractive` ODBC auth requires a browser, direct Azure Synapse connections are incompatible with headless servers. The migration replaces `db.py` Synapse calls with a `backend/pbi.py` module that queries a Power BI semantic model (Import mode) via the REST `executeQueries` API using a service principal. The frontend and transform/cache layers remain unchanged. (The `pbi.py` module has not yet been written; setting `PBI_CLIENT_ID` today will not change behavior.)

## ARR-1 (Vuori tracker): how stowing works, and how to count

Before you count, change a count, or explain an ARR-1 number, read `docs/arr1_stowing_guide.md`. It describes how stowing is laid out in each section (Left VNA, Left Comingle, Left Regular, Left Temp, Right Regular, ELF zone), which levels are reachable for each location type, and the counting rules already in force in `backend/arr1_daily_snapshot.py`. Each statement is tagged `[Data]`, `[Tracker]` or `[Confirm]`. Do not treat a `[Confirm]` item as fact, and ask before changing tracker logic because of one.

Machine-readable inputs, ARR-1 only, built from the occupancy heatmap artifact (snapshot dated in each file's `as_of`, not refreshed automatically):
- `data/arr1_stowing_rules.json`: facts per section (aisles, bay types, locations by type and level, reachable and occupied shares).
- `data/arr1_heatmap_intel.json`: per aisle counts, map-versus-WMS gaps, aisles missing from `arr1_aisle_map.json`, and a cross-check against `arr1_tracker.json`.
- `data/arr1_bay_intel.json`: per aisle, side and bay detail with the bay type and each level.

Rules that matter most: one location is one ShelfId; reachable is the WMS `IsReachable` flag; reachable locations in aisles 100, 101, 102 and 103 (OTAY return) are excluded; unreachable ones and aisle 103 count; a WMS location that is not on the map is real if it holds stock.
