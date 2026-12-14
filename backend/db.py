import logging
import os
import threading
import pandas as pd
from pathlib import Path
from backend.config import settings

logger = logging.getLogger(__name__)

QUERIES_DIR = Path(__file__).resolve().parent / "queries"
EXCEL_FILE  = Path(__file__).resolve().parent.parent / "data" / "fallback.xlsx"

# Full-reload floor for historical.sql's '{start_date}' placeholder. Kept in
# step with main.py's _get_incremental_start_date(), which falls back to the
# same date on a cold start.
HISTORY_START_DATE = "2023-01-01"

# Global lock for ALL Excel write operations — prevents concurrent upserts
# from different background threads from corrupting fallback.xlsx.
# Every upsert function (historical, user_breakdown, unit_forecast,
# inbound_wro, merchant_dim) MUST hold this lock during copy→write→move.
_excel_write_lock = threading.Lock()

# Per-query timeout in seconds, applied to pyodbc connections in run_query.
# 0 / unset disables it (the pre-2026-11-16 behaviour: no timeout at all).
# Override with DB_QUERY_TIMEOUT_SECONDS in the environment.
QUERY_TIMEOUT_SECONDS = int(os.environ.get("DB_QUERY_TIMEOUT_SECONDS", "5400"))

# ── Workbook-level cache ─────────────────────────────────────────────
# fallback.xlsx is ~22 MB and openpyxl re-parses the whole zip on every
# read_excel call. The cold startup path opens it 5–6 times (universe,
# historical, user_breakdown, merchant_dim, unit_forecast, plus a second
# universe read in main.build_payload_from_source). Cache the parsed
# pd.ExcelFile per (path, mtime); read_sheet_cached parses each sheet
# lazily off that single open. Invalidates automatically when the file
# changes on disk (after an upsert).
_workbook_cache: dict[Path, tuple[float, "pd.ExcelFile"]] = {}
_workbook_cache_lock = threading.Lock()


def _open_workbook_cached(path: Path) -> "pd.ExcelFile":
    """Return a pd.ExcelFile for `path`, reusing one parse across mtime."""
    p = Path(path)
    mtime = p.stat().st_mtime
    with _workbook_cache_lock:
        cached = _workbook_cache.get(p)
        if cached and cached[0] == mtime:
            return cached[1]
        # File changed (or first access) — reopen. Use a copied byte buffer
        # so OneDrive / Excel-open file locking doesn't fail the read.
        import io, shutil
        try:
            xl = pd.ExcelFile(p, engine="openpyxl")
        except PermissionError:
            buf = io.BytesIO()
            with open(p, "rb") as fh:
                shutil.copyfileobj(fh, buf)
            buf.seek(0)
            xl = pd.ExcelFile(buf, engine="openpyxl")
        # Close the previous one if present so its file handle is freed.
        if cached:
            try: cached[1].close()
            except Exception: pass
        _workbook_cache[p] = (mtime, xl)
        return xl


def read_sheet_cached(path: Path, sheet_name: str, **kwargs) -> "pd.DataFrame":
    """Read one sheet from a cached workbook open. ~10-20× faster than
    read_excel on warm hits because openpyxl doesn't re-parse the zip."""
    xl = _open_workbook_cached(path)
    return xl.parse(sheet_name=sheet_name, **kwargs)


def invalidate_workbook_cache(path: Path | None = None) -> None:
    """Drop the cached open for `path` (or all paths). Call after upserts so
    the next read sees fresh data without waiting for natural mtime drift."""
    with _workbook_cache_lock:
        if path is None:
            for _mt, xl in _workbook_cache.values():
                try: xl.close()
                except Exception: pass
            _workbook_cache.clear()
        else:
            cached = _workbook_cache.pop(Path(path), None)
            if cached:
                try: cached[1].close()
                except Exception: pass


def _build_synapse_odbc() -> str:
    """Build the Synapse ODBC connection string, forcing TCP to avoid Named Pipes fallback."""
    driver = settings.db_driver
    server = settings.db_server
    # Force TCP protocol explicitly — prevents fallback to Named Pipes which is
    # blocked by Azure firewall and causes error 53 / 40615
    if not server.startswith("tcp:"):
        server = f"tcp:{server},1433"
    return (
        f"DRIVER={{{driver}}};"
        f"SERVER={server};"
        f"DATABASE={settings.db_database};"
        f"UID={settings.db_username};"
        f"Authentication=ActiveDirectoryInteractive;"
        f"Encrypt=yes;TrustServerCertificate=no;"
        f"LoginTimeout=60;ConnectTimeout=60;"
        # NB: there is deliberately no QueryTimeout here. It was present for a long
        # time, commented "5 min query timeout", and did NOTHING — QueryTimeout is
        # not a recognised MSODBCSQL connection keyword, so the driver ignored it
        # silently. pyodbc sets a query timeout on the connection/cursor instead;
        # see QUERY_TIMEOUT_SECONDS and its use in run_query below.
        f"Packet Size=32767;"          # larger packets → fewer round-trips, less TCP abort risk
    )


def run_query(sql: str, retries: int = 2) -> pd.DataFrame:
    """
    Executes a SQL string against Synapse and returns results as a DataFrame.
    - Forces TCP (no Named Pipes) to avoid Azure firewall blocks (error 40615/53)
    - Retries up to `retries` times on transient TCP errors (10053 / 10054)
    - Uses larger packet size to reduce mid-stream abort risk on large result sets
    """
    import pyodbc, time
    TRANSIENT_ERRORS = {10053, 10054, 10060, 258}  # TCP abort, reset, timeout

    odbc_str = _build_synapse_odbc()
    last_err = None

    for attempt in range(retries + 1):
        try:
            conn = pyodbc.connect(odbc_str, autocommit=True)
            # Real query timeout (2026-11-16). The connection string's old
            # QueryTimeout=300 was a no-op, so a runaway query ran until the server
            # or TCP killed it — which is how a single step reached 57 minutes
            # without tripping anything. conn.timeout is the setting pyodbc
            # actually honours; cursors inherit it.
            #
            # The default is DELIBERATELY GENEROUS, not tight. Some steps are
            # legitimately long (user_breakdown scans 14 days of
            # Fact_InventoryDailySnapshot and took 1,838s on 2026-11-16). The goal
            # is to turn an infinite hang into a loud, fast-enough failure, NOT to
            # cap honest work. Lower it only with a measurement in hand.
            if QUERY_TIMEOUT_SECONDS:
                conn.timeout = QUERY_TIMEOUT_SECONDS
            try:
                cursor = conn.cursor()
                cursor.execute(sql)
                # Multi-statement SQL (e.g. DROP + CREATE + SELECT) produces multiple
                # result sets. Advance through them with nextset() until we find one
                # that has columns (i.e. an actual SELECT result).
                df = None
                while True:
                    if cursor.description:
                        cols = [d[0] for d in cursor.description]
                        rows = cursor.fetchall()
                        df = pd.DataFrame.from_records(rows, columns=cols)
                    if not cursor.nextset():
                        break
                if df is None:
                    df = pd.DataFrame()
                # pyodbc returns SQL Server DECIMAL/NUMERIC columns as Python Decimal
                # objects. Pandas operations (/ * + -) fail with
                # "unsupported operand type: float / Decimal". Cast everything numeric here
                # once, at the DB boundary so the rest of the pipeline never sees Decimal.
                from decimal import Decimal as _Decimal
                for col in df.columns:
                    if df[col].dtype == object:
                        # Check if any non-null value is a Decimal instance
                        sample = df[col].dropna()
                        if len(sample) and isinstance(sample.iloc[0], _Decimal):
                            df[col] = pd.to_numeric(df[col], errors="coerce")
                logger.info("Query OK (attempt %d): %d rows, cols=%s",
                            attempt + 1, len(df), list(df.columns))
                return df
            finally:
                conn.close()
        except Exception as e:
            last_err = e
            err_str   = str(e)
            # Check if it's a transient error worth retrying
            is_transient = any(str(code) in err_str for code in TRANSIENT_ERRORS)
            if is_transient and attempt < retries:
                wait = 5 * (attempt + 1)
                logger.warning("Transient DB error (attempt %d/%d), retrying in %ds: %s",
                               attempt + 1, retries + 1, wait, e)
                time.sleep(wait)
            else:
                raise

    raise last_err


def load_sql(filename: str) -> str:
    """Reads a .sql file from the queries/ directory."""
    path = QUERIES_DIR / filename
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def run_analytics_query(sql: str, retries: int = 2) -> "pd.DataFrame":
    """
    Execute a query against the Analytics DB (shipbobanalytics.database.windows.net).
    Uses the same MFA/ActiveDirectory interactive auth as the Synapse connection.
    Configure via env vars: ANALYTICS_SERVER, ANALYTICS_DATABASE,
    ANALYTICS_USERNAME, ANALYTICS_PASSWORD.

    RETRY + LOGGING ADDED 2026-11-16. This function had neither, while its Synapse
    twin run_query() has had both for a long time — so the one step in the
    six-input refresh that could fail silently was unit_forecast_merchant, the
    only one that comes through here. It duly did: a 10053 TCP abort mid-fetch
    ("connection aborted by the software in your host machine", SQLGetData) killed
    the whole refresh 461.8s in, with nothing in the log to say how far it had got
    or that an attempt had even been made.

    10053 is in run_query's TRANSIENT_ERRORS set precisely because it is worth
    retrying, and this query is a ~1.1M row fetch, so a mid-stream abort is the
    likeliest failure it has. Same retry policy and same log lines as run_query,
    deliberately — two functions doing the same job should fail the same way.
    """
    import pyodbc, time
    from backend.config import settings

    TRANSIENT_ERRORS = {10053, 10054, 10060, 258}  # TCP abort, reset, timeout

    server   = settings.analytics_server
    database = settings.analytics_database or "ShipBobAnalytics"
    username = settings.analytics_username or settings.db_username
    password = settings.analytics_password or settings.db_password
    driver   = settings.db_driver

    if username and password:
        odbc_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={username};"
            f"PWD={password};"
            "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;"
        )
    else:
        odbc_str = (
            f"DRIVER={{{driver}}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            "Authentication=ActiveDirectoryInteractive;"
            "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;"
        )

    last_err = None
    for attempt in range(retries + 1):
        try:
            conn = pyodbc.connect(odbc_str, autocommit=True)
            if QUERY_TIMEOUT_SECONDS:
                conn.timeout = QUERY_TIMEOUT_SECONDS
            try:
                cursor = conn.cursor()
                cursor.execute(sql)
                columns = [col[0] for col in cursor.description]
                rows    = cursor.fetchall()
                df = pd.DataFrame.from_records(rows, columns=columns)
                logger.info("Analytics query OK (attempt %d): %d rows, cols=%s",
                            attempt + 1, len(df), list(df.columns))
                return df
            finally:
                conn.close()
        except Exception as e:
            last_err = e
            is_transient = any(str(code) in str(e) for code in TRANSIENT_ERRORS)
            if is_transient and attempt < retries:
                wait = 5 * (attempt + 1)
                logger.warning("Transient Analytics DB error (attempt %d/%d), "
                               "retrying in %ds: %s",
                               attempt + 1, retries + 1, wait, e)
                time.sleep(wait)
            else:
                raise

    raise last_err


def load_excel_fallback() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Loads universe + historical data from the fallback Excel file.
    Expected sheets: 'universe' and 'historical'.
    Returns (df_universe, df_historical).
    """
    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Fallback Excel not found at {EXCEL_FILE}. "
            "Export your data and save it as data/fallback.xlsx with "
            "sheets named 'universe' and 'historical'."
        )
    logger.info("Loading fallback data from %s", EXCEL_FILE)
    # Single workbook open — all 4 sheets parse off the same in-memory openpyxl
    # workbook (was 4 separate read_excel calls = 4× full xlsx zip+xml parses).
    df_universe   = read_sheet_cached(EXCEL_FILE, "universe")
    if "FulfillmentCenterTypeDesc" in df_universe.columns:
        df_universe = df_universe[~df_universe["FulfillmentCenterTypeDesc"].isin({"Hub", "Long Term Storage"})].copy()
    df_historical = read_sheet_cached(EXCEL_FILE, "historical")

    # Purge hollow rows: rows where Product_cube_stored is null/zero but
    # Total_cube_capacity is populated (capacity-only rows from #created temp table
    # written before #occupied was available — typically today's date).
    # These rows corrupt the regression by injecting 0% at the latest date.
    if "Product_cube_stored" in df_historical.columns and "Total_cube_capacity" in df_historical.columns:
        has_cap  = pd.to_numeric(df_historical["Total_cube_capacity"],  errors="coerce").fillna(0) > 0
        no_occ   = pd.to_numeric(df_historical["Product_cube_stored"],  errors="coerce").fillna(0) == 0
        no_orl   = pd.to_numeric(df_historical.get("Occupied_reachable_locs", pd.Series(dtype=float)), errors="coerce").fillna(0) == 0
        hollow   = has_cap & no_occ & no_orl
        n_hollow = hollow.sum()
        if n_hollow > 0:
            logger.info("load_excel_fallback: purging %d hollow rows (capacity-only, no occupancy)", n_hollow)
            df_historical = df_historical[~hollow].copy()

    # user_breakdown now lives in a pickle sidecar (data/cache/user_breakdown.pkl);
    # read_big_sheet falls back to the legacy xlsx sheet if the sidecar is absent.
    df_user = read_big_sheet("user_breakdown")
    # merchant_dim stays a (small) xlsx sheet.
    try:
        df_merch = read_sheet_cached(EXCEL_FILE, "merchant_dim")
    except Exception:
        df_merch = pd.DataFrame()
    return df_universe, df_historical, df_user, df_merch


def normalise_columns(df_universe: pd.DataFrame, df_historical: pd.DataFrame):
    """Normalise column names from either source to match transform.py expectations."""
    df_universe   = df_universe.rename(columns={"RegionName": "regionname"})
    df_historical = df_historical.rename(columns={"Occupied_cube_capacity": "Product_cube_stored"})

    return df_universe, df_historical


# ── Large-sheet pickle sidecars ──────────────────────────────────────────────
# The two giant sheets (user_breakdown ~681K rows / 7.5M cells, and
# unit_forecast_merchant ~989K rows / 8.9M cells) used to live inside
# fallback.xlsx. Because every upsert opens the workbook with openpyxl
# mode="a" — which deserializes EVERY sheet into Cell objects just to replace
# one — keeping the giants in the workbook made each small-sheet upsert a
# 5-7 GB transient memory spike. Under memory pressure (or a Modern-Standby
# working-set trim mid-write) the OS killed the process with no Python
# traceback. These two sheets now live in their own pickle sidecars at
# data/cache/<name>.pkl so fallback.xlsx stays small and every upsert is cheap.
# See backend/migrate_giants_to_parquet.py for the one-time migration.
SIDECAR_DIR = Path(__file__).resolve().parent.parent / "data" / "cache"
_SIDECAR_SHEETS = {"user_breakdown", "unit_forecast_merchant"}


def _sidecar_path(name: str) -> Path:
    return SIDECAR_DIR / f"{name}.pkl"


def read_big_sheet(name: str) -> pd.DataFrame:
    """Read a large sheet from its pickle sidecar (data/cache/<name>.pkl).

    Falls back to the legacy xlsx sheet if the sidecar is absent (pre-migration
    / first run on a fresh checkout). Returns an empty DataFrame on any failure.
    """
    p = _sidecar_path(name)
    if p.exists():
        try:
            return pd.read_pickle(p)
        except Exception as e:
            logger.warning("sidecar read failed for %s (%s) — falling back to xlsx", name, e)
    try:
        return read_sheet_cached(EXCEL_FILE, name)
    except Exception:
        return pd.DataFrame()


_PARTIAL_PULL_MIN_RATIO = 0.85   # live pull must retain >=85% of rows it replaces

# How much history each pickle sidecar keeps, in days back from TODAY (not from
# the frame's own max date — see the prune in write_big_sheet_merge for why that
# distinction protects unit_forecast_merchant's forward horizon). A sheet absent
# from this map is never pruned.
#
# user_breakdown: the query pulls 14 days and the gastank reads only the LATEST
# snapshot; /api/user-history is documented as last-14-days. 160 days had
# accumulated by 2026-10-19 purely because nothing trimmed. 90 covers any
# WoW/MoM comparison with room to spare.
#
# unit_forecast_merchant is deliberately NOT listed yet: it mixes past actuals
# with the forward forecast and /api/unit-forecast-merchant serves both, so a
# retention figure for it is a product decision, not a cleanup.
SIDECAR_RETENTION_DAYS: dict[str, int] = {
    "user_breakdown": 90,
}


class PartialPullError(ValueError):
    """A live pull looks truncated against what it would overwrite.

    Raised by `write_big_sheet_merge` and deliberately re-raised past that
    function's otherwise-non-fatal write handler: a swallowed partial-pull
    warning is how bad forecast data reaches a dashboard while the refresh
    still prints DONE. Callers should treat it as a failed refresh step.
    """


def write_big_sheet_merge(name: str, df_live: pd.DataFrame, key_cols: list,
                          sort_cols: list | None = None, date_col: str | None = None,
                          partial_pull_guard: bool = True) -> None:
    """Key-merge df_live into the pickle sidecar for `name` (atomic write).

    Replaces existing rows whose key matches df_live, retains other existing
    rows, appends new rows. No xlsx whole-workbook rewrite — writes only the
    one pickle. Mirrors the row-merge semantics the old xlsx upserts used.

    PARTIAL-PULL GUARD (2026-08-06): the merge is faithful — it replaces every
    key the live frame carries. That makes it a silent amplifier for a *partial*
    source read: on 2026-08-06 the UFM refresh caught Analytics'
    Upo_Forecast_table mid-load and returned 977,465 rows where a re-pull 50 min
    later returned 1,131,895. The merge dutifully overwrote good keys with the
    sparse ones, collapsing forward D2C forecast ~10x network-wide (Nov 29.6M ->
    2.2M) with NO error raised — the kind of failure that reaches leadership as a
    confidently wrong glide path. Sibling of the existing 0-row guard in
    `_load_or_query`: a pull that shrinks sharply against what it is about to
    replace is refused rather than cached. Set partial_pull_guard=False (or env
    SIDECAR_ALLOW_PARTIAL=1) for a deliberate narrowing.
    """
    import shutil, tempfile
    if df_live is None or df_live.empty:
        return
    try:
        SIDECAR_DIR.mkdir(parents=True, exist_ok=True)
        df_live = df_live.copy()
        df_existing = read_big_sheet(name)  # sidecar-first, xlsx fallback (migration bridge)

        # Normalise the date key to string on both sides so merge keys match
        if date_col:
            if date_col in df_live.columns:
                df_live[date_col] = pd.to_datetime(df_live[date_col], errors="coerce").dt.strftime("%Y-%m-%d")
            if not df_existing.empty and date_col in df_existing.columns:
                df_existing = df_existing.copy()
                df_existing[date_col] = pd.to_datetime(df_existing[date_col], errors="coerce").dt.strftime("%Y-%m-%d")

        kc = [c for c in key_cols if c in df_live.columns] or [key_cols[0]]
        if not df_existing.empty:
            for c in kc:
                if c not in df_existing.columns:
                    df_existing[c] = None
            # Partial-pull guard: compare the live frame against the existing rows
            # covering the SAME DATE WINDOW. Comparing against key-matched rows
            # instead would be useless — a partial pull replaces exactly as many
            # rows as it carries, so that ratio is always ~1.0 and never trips.
            allow = os.environ.get("SIDECAR_ALLOW_PARTIAL") == "1"
            if partial_pull_guard and not allow and date_col and date_col in df_live.columns:
                lo, hi = df_live[date_col].min(), df_live[date_col].max()
                in_window = int(((df_existing[date_col] >= lo)
                                 & (df_existing[date_col] <= hi)).sum())
                if in_window > 0 and len(df_live) < _PARTIAL_PULL_MIN_RATIO * in_window:
                    raise PartialPullError(
                        f"{name}: refusing to merge a likely PARTIAL pull — live frame has "
                        f"{len(df_live):,} rows for {lo}..{hi} but the sidecar already holds "
                        f"{in_window:,} rows in that window "
                        f"({len(df_live)/in_window:.1%} < {_PARTIAL_PULL_MIN_RATIO:.0%}). The "
                        f"source was probably mid-load; re-run once it settles. Existing "
                        f"sidecar left UNTOUCHED. Set SIDECAR_ALLOW_PARTIAL=1 to force."
                    )

            live_keys = df_live[kc].drop_duplicates()
            df_existing = df_existing.merge(live_keys.assign(_drop=True), on=kc, how="left")
            df_existing = df_existing[df_existing["_drop"].isna()].drop(columns=["_drop"])
            df_merged = pd.concat([df_existing, df_live], ignore_index=True)
        else:
            df_merged = df_live

        # RETENTION PRUNE (2026-10-19, user directive). The merge is cumulative
        # and nothing ever trimmed it, so a sidecar fed by a 14-day query grew
        # without bound: user_breakdown held 160 distinct dates / 2,309,246 rows
        # / 260 MB on disk and 578 MB resident, gaining ~14,300 rows a day. Every
        # refresh then loads that whole frame to merge ~186K new rows into it,
        # which is where the ~1.3 GB working set during a refresh came from —
        # the QUERY is small, the merge is not. Left alone it reaches ~5M rows
        # within a year with merge cost scaling linearly.
        #
        # The cut is by DATE, not by row count, and keeps everything from
        # (today - retention) onward. Keeping the forward side matters:
        # unit_forecast_merchant carries FUTURE forecast dates, so a naive
        # "keep the newest N rows" or a window anchored on max(date) would
        # delete the forecast horizon. Anchoring on today preserves it.
        #
        # Only sheets listed in SIDECAR_RETENTION_DAYS are pruned; anything
        # absent keeps today's unbounded behaviour.
        _ret = SIDECAR_RETENTION_DAYS.get(name)
        if _ret and date_col and date_col in df_merged.columns:
            _cut = (pd.Timestamp.today().normalize()
                    - pd.Timedelta(days=int(_ret))).strftime("%Y-%m-%d")
            _before = len(df_merged)
            _d = pd.to_datetime(df_merged[date_col], errors="coerce")
            # keep undated rows rather than silently dropping them
            df_merged = df_merged[_d.isna() | (_d >= _cut)]
            _dropped = _before - len(df_merged)
            if _dropped:
                logger.info("sidecar %s: pruned %d row(s) older than %s "
                            "(%d-day retention), %d -> %d rows",
                            name, _dropped, _cut, int(_ret), _before, len(df_merged))

        if sort_cols:
            sc = [c for c in sort_cols if c in df_merged.columns]
            if sc:
                df_merged = df_merged.sort_values(sc).reset_index(drop=True)

        p = _sidecar_path(name)
        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pkl", dir=p.parent)
            tmp.close()
            df_merged.to_pickle(tmp.name)
            shutil.move(tmp.name, p)
        logger.info("sidecar %s updated: %d rows total", name, len(df_merged))
    except PartialPullError:
        # Must NOT be swallowed — a silently-skipped merge that still reports
        # success is precisely how the 2026-08-06 partial UFM pull reached the
        # sidecar. Let the caller fail loudly.
        logger.error("sidecar %s: PARTIAL PULL REFUSED (see message) — sidecar unchanged", name)
        raise
    except Exception as e:
        logger.error("sidecar %s write failed (non-fatal): %s", name, e)


def upsert_merchant_dim_to_excel(df_live: pd.DataFrame) -> None:
    """
    Replace the merchant_dim sheet in Excel fallback with latest live data.
    This is a full replace (not incremental) — merchant metadata is small and changes infrequently.
    """
    import shutil, tempfile

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping merchant_dim upsert")
        return
    if df_live is None or df_live.empty:
        return

    try:
        df_live["UserId"] = pd.to_numeric(df_live["UserId"], errors="coerce").astype("Int64")

        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)

            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_live.to_excel(writer, sheet_name="merchant_dim", index=False)

            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel merchant_dim sheet updated: %d rows", len(df_live))

    except Exception as e:
        logger.error("merchant_dim Excel upsert failed (non-fatal): %s", e)


def upsert_unit_forecast_to_excel(df_live: pd.DataFrame) -> None:
    """
    Upsert unit_forecast data into Excel fallback.
    Merge key: (Date, UserID, FC_Id) — replaces any existing rows with same key.
    """
    import shutil, tempfile

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping unit_forecast upsert")
        return
    if df_live is None or df_live.empty:
        return

    try:
        try:
            df_existing = pd.read_excel(EXCEL_FILE, sheet_name="unit_forecast")
        except Exception:
            df_existing = pd.DataFrame()

        # UserID was removed from the FC-level unit forecast query — key is now (Date, FC_Id)
        key_cols = [c for c in ["Date", "FC_Id"] if c in df_live.columns]
        if not key_cols:
            key_cols = ["Date"]

        # Normalise date col — copy first to avoid in-place mutation of caller's DataFrame
        if not df_existing.empty and "Date" in df_existing.columns:
            df_existing = df_existing.copy()
            df_existing["Date"] = pd.to_datetime(df_existing["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        if "Date" in df_live.columns:
            df_live = df_live.copy()
            df_live["Date"] = pd.to_datetime(df_live["Date"], errors="coerce").dt.strftime("%Y-%m-%d")

        if not df_existing.empty:
            for c in key_cols:
                if c not in df_existing.columns:
                    df_existing[c] = None
            live_keys   = df_live[key_cols].drop_duplicates()
            df_existing = df_existing.merge(
                live_keys.assign(_drop=True), on=key_cols, how="left"
            )
            df_existing = df_existing[df_existing["_drop"].isna()].drop(columns=["_drop"])

        df_merged = pd.concat([df_existing, df_live], ignore_index=True) if not df_existing.empty else df_live.copy()
        sort_cols = [c for c in ["Date", "FC_Id"] if c in df_merged.columns]
        df_merged = df_merged.sort_values(sort_cols).reset_index(drop=True)

        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)

            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_merged.to_excel(writer, sheet_name="unit_forecast", index=False)

            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel unit_forecast sheet updated: %d rows total", len(df_merged))

    except Exception as e:
        logger.error("unit_forecast Excel upsert failed (non-fatal): %s", e)


def upsert_unit_forecast_merchant_to_excel(df_live: pd.DataFrame) -> None:
    """Upsert per-merchant unit_forecast into the pickle sidecar.

    Merge key: (Date, FC_Id, UserID). Formerly a sheet in fallback.xlsx; moved
    to data/cache/unit_forecast_merchant.pkl so a ~989K-row sheet no longer
    forces an openpyxl whole-workbook deserialize on every upsert. Name kept
    for caller compatibility (main.py, build_gastank_v2).
    """
    write_big_sheet_merge(
        "unit_forecast_merchant", df_live,
        key_cols=["Date", "FC_Id", "UserID"],
        sort_cols=["Date", "FC_Id", "UserID"], date_col="Date",
    )


def upsert_user_breakdown_to_excel(df_live: pd.DataFrame) -> None:
    """Upsert live user_breakdown into the pickle sidecar.

    Merge key: (weekstart, SiteName, TypeId, UserId). Formerly a sheet in
    fallback.xlsx; moved to data/cache/user_breakdown.pkl (see
    upsert_unit_forecast_merchant_to_excel for the why). Name kept for
    caller compatibility.
    """
    write_big_sheet_merge(
        "user_breakdown", df_live,
        key_cols=["weekstart", "SiteName", "TypeId", "UserId"],
        sort_cols=["weekstart", "SiteName"], date_col="weekstart",
    )


def upsert_historical_to_excel(df_live: pd.DataFrame) -> None:
    """
    Upsert live historical data into the Excel fallback file.
    - Merge key: (weekstart, SiteName, TypeId, UserId) — all four for exact row match
    - New dates are appended; existing rows are overwritten with live values
    - Universe sheet is left untouched
    - Writes atomically via a temp file to avoid corruption on crash
    """
    import shutil, tempfile
    from openpyxl import load_workbook

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping upsert")
        return

    try:
        # Load existing historical sheet
        df_existing = pd.read_excel(EXCEL_FILE, sheet_name="historical")

        # Normalise column names so both DataFrames use same schema before concat
        # Live DB uses Product_cube_stored; old Excel may use Occupied_cube_capacity
        df_existing = df_existing.rename(columns={"Occupied_cube_capacity": "Product_cube_stored"})
        df_live     = df_live.rename(columns={"Occupied_cube_capacity": "Product_cube_stored"})

        # Normalise weekstart to date string for consistent merging
        for df in [df_existing, df_live]:
            df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")

        # Build merge key — handle UserId being absent in old Excel rows
        key_cols = ["weekstart", "SiteName", "TypeId"]
        if "UserId" in df_live.columns and "UserId" in df_existing.columns:
            key_cols.append("UserId")
        elif "UserId" in df_live.columns:
            df_existing["UserId"] = None

        # Drop existing rows that appear in the live data (will be replaced)
        live_keys = df_live[key_cols].drop_duplicates()
        df_existing = df_existing.merge(
            live_keys.assign(_drop=True), on=key_cols, how="left"
        )
        df_existing = df_existing[df_existing["_drop"].isna()].drop(columns=["_drop"])

        # Drop hollow live rows (capacity exists but no occupancy data)
        # These occur when #created runs for today but #occupied is still empty
        # (Fact_InventoryDailySnapshot only has rows for dates < GETDATE())
        if "Product_cube_stored" in df_live.columns:
            hollow = df_live["Product_cube_stored"].isna() & (df_live.get("OccupiedLocations", pd.Series([0]*len(df_live))).fillna(0) == 0)
            n_hollow = hollow.sum()
            if n_hollow > 0:
                logger.info("Skipping %d hollow rows (capacity only, no occupancy) from historical upsert", n_hollow)
                df_live = df_live[~hollow]

        # Concatenate: old (minus replaced rows) + all live rows
        df_merged = pd.concat([df_existing, df_live], ignore_index=True)
        df_merged = df_merged.sort_values(["weekstart", "SiteName"]).reset_index(drop=True)

        rows_before = len(df_existing)
        rows_after  = len(df_merged)
        new_rows    = rows_after - rows_before
        logger.info(
            "Excel upsert: %d existing rows + %d live rows → %d total (%d net new)",
            rows_before, len(df_live), rows_after, new_rows
        )

        # Write to temp file first, then replace — avoids corrupt Excel on error
        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(
                delete=False, suffix=".xlsx",
                dir=EXCEL_FILE.parent
            )
            tmp.close()

            # Copy existing file to preserve universe sheet + any other sheets
            shutil.copy2(EXCEL_FILE, tmp.name)

            # Overwrite only the historical sheet
            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_merged.to_excel(writer, sheet_name="historical", index=False)

            # Atomic replace
            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel fallback updated successfully at %s", EXCEL_FILE)

    except Exception as e:
        logger.error("Excel upsert failed (non-fatal): %s", e)
        # Never crash the main load — Excel sync failure is non-fatal


def upsert_inbound_wro_to_excel(df_live: pd.DataFrame) -> None:
    """
    Write the inbound WRO snapshot to Excel fallback as a FULL SHEET REPLACE.

    inbound_wro.sql returns the CURRENT set of still-open (STATUS=0) WROs, with
    overdue ones re-snapped to the current week-start. It is a snapshot, not an
    append-only series: a WRO that arrives/closes/cancels drops out of the
    result, and an overdue WRO's snapped Date moves forward each week. The old
    key-merge on (Date, FulfillmentCenterId, UserId) only overwrote colliding
    keys and RETAINED every prior row whose key was absent from the new result —
    so closed/re-ETA'd/re-snapped WROs lingered forever and inbound cube
    monotonically over-accumulated, inflating planning/gas-tank inbound. Full
    replace drops those phantoms cleanly each refresh.

    The empty-guard prevents a transient 0-row query from wiping a good sheet.
    """
    import shutil, tempfile

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping inbound_wro upsert")
        return
    if df_live is None or df_live.empty:
        logger.info("inbound_wro live result empty — keeping existing sheet (no replace)")
        return

    try:
        df_live = df_live.copy()
        if "Date" in df_live.columns:
            df_live["Date"] = pd.to_datetime(df_live["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        sort_cols = [c for c in ["Date", "FulfillmentCenterId"] if c in df_live.columns]
        if sort_cols:
            df_live = df_live.sort_values(sort_cols).reset_index(drop=True)

        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)

            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_live.to_excel(writer, sheet_name="inbound_wro", index=False)

            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel inbound_wro sheet REPLACED: %d rows (full snapshot)", len(df_live))

    except Exception as e:
        logger.error("inbound_wro Excel upsert failed (non-fatal): %s", e)


_WRO_MAX_UNITS_PER_ROW = 100_000_000   # 100M
_WRO_MAX_CUBE_PER_ROW  = 1_000_000     # 1M cu ft

def load_inbound_wro_from_excel() -> pd.DataFrame:
    """Load inbound WRO fallback from Excel. Returns empty DataFrame if not present.

    Drops rows whose Inbound_Units or Inbound_Cube exceed sanity thresholds — these
    are upstream data-entry errors (e.g. a billion-unit single-WRO row) that would
    otherwise dominate site/region projections. Source data in the sheet is left
    untouched so the audit trail survives.
    """
    try:
        df = pd.read_excel(EXCEL_FILE, sheet_name="inbound_wro")
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        units = pd.to_numeric(df.get("Inbound_Units", 0), errors="coerce").fillna(0)
        cube  = pd.to_numeric(df.get("Inbound_Cube",  0), errors="coerce").fillna(0)
        bogus = (units > _WRO_MAX_UNITS_PER_ROW) | (cube > _WRO_MAX_CUBE_PER_ROW)
        if bogus.any():
            logger.warning(
                "WRO sanity filter dropped %d row(s): max units=%.0f, max cube=%.0f",
                int(bogus.sum()), units[bogus].max(), cube[bogus].max(),
            )
            df = df[~bogus].reset_index(drop=True)
        return df
    except Exception:
        return pd.DataFrame()


# ── Historical seasonality (12-month inbound + outbound by month) ─────────────
# Used by the capacity gas-tank to derive per-FC seasonal multipliers from
# prior-year actuals (BF/CM outbound peak; Sep-Nov inbound ramp). Data is
# monthly-aggregated and active-merchant-cohort-filtered in SQL — small result
# set, refreshed daily.

def _upsert_seasonality_sheet(df_live: pd.DataFrame, sheet_name: str) -> None:
    """Replace the named sheet wholesale (monthly aggregates — small enough that
    full replacement is simpler than key-merge upserts). Atomic write."""
    import shutil, tempfile

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping %s upsert", sheet_name)
        return
    if df_live is None or df_live.empty:
        logger.info("%s: live query returned 0 rows — skipping write", sheet_name)
        return
    try:
        df_live = df_live.copy()
        if "MonthStart" in df_live.columns:
            df_live["MonthStart"] = pd.to_datetime(df_live["MonthStart"], errors="coerce").dt.strftime("%Y-%m-%d")
        sort_cols = [c for c in ["MonthStart", "FulfillmentCenterId", "UserId"] if c in df_live.columns]
        if sort_cols:
            df_live = df_live.sort_values(sort_cols).reset_index(drop=True)

        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)
            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_live.to_excel(writer, sheet_name=sheet_name, index=False)
            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel %s sheet updated: %d rows", sheet_name, len(df_live))
    except Exception as e:
        logger.error("%s Excel upsert failed (non-fatal): %s", sheet_name, e)


def upsert_hist_outbound_to_excel(df_live: pd.DataFrame) -> None:
    _upsert_seasonality_sheet(df_live, "hist_outbound")


def upsert_hist_inbound_to_excel(df_live: pd.DataFrame) -> None:
    _upsert_seasonality_sheet(df_live, "hist_inbound")


def load_hist_outbound_from_excel() -> pd.DataFrame:
    try:
        df = pd.read_excel(EXCEL_FILE, sheet_name="hist_outbound")
        if "MonthStart" in df.columns:
            df["MonthStart"] = pd.to_datetime(df["MonthStart"], errors="coerce").dt.strftime("%Y-%m-%d")
        return df
    except Exception:
        return pd.DataFrame()


def load_hist_inbound_from_excel() -> pd.DataFrame:
    try:
        df = pd.read_excel(EXCEL_FILE, sheet_name="hist_inbound")
        if "MonthStart" in df.columns:
            df["MonthStart"] = pd.to_datetime(df["MonthStart"], errors="coerce").dt.strftime("%Y-%m-%d")
        return df
    except Exception:
        return pd.DataFrame()


def load_data() -> tuple[pd.DataFrame, pd.DataFrame, str]:
    """
    Try live DB first. On any failure, fall back to Excel.
    After a successful live load, upserts the historical data back to Excel
    so the fallback stays current.
    Returns (df_universe, df_historical, source)
    where source is 'live' or 'excel'.
    """
    try:
        logger.info("Attempting live DB connection...")
        df_universe   = run_query(load_sql("universe.sql"))
        # historical.sql is a FORMAT TEMPLATE — it carries a '{start_date}'
        # placeholder. Leaving it unsubstituted ships the literal string
        # '{start_date}' to Synapse, which fails with ODBC 241 ("conversion
        # failed when converting date and/or time from character string") and
        # returns 0 rows. That error was previously attributed to the SQL
        # itself and used to justify parking the live-historical migration in
        # build_gastank_v2.load_excel_state() — the diagnosis searched for a
        # '__FROM_DATE__' placeholder, didn't find one, and concluded
        # substitution wasn't involved. It was: the placeholder is named
        # '{start_date}'. main.py and refresh_historical_direct.py always
        # substituted it, which is why only this path and dump_historical.py
        # ever hit the 241.
        # This is the full-reload entry point, so it uses the same
        # 2023-01-01 floor as main.py's _get_incremental_start_date().
        df_historical = run_query(
            load_sql("historical.sql").replace("{start_date}", HISTORY_START_DATE)
        )
        logger.info("Live DB load successful.")
        df_universe, df_historical = normalise_columns(df_universe, df_historical)
        return df_universe, df_historical, "live"
    except Exception as e:
        logger.warning("DB connection failed (%s). Falling back to Excel.", e)
        df_universe, df_historical, _user, _merch = load_excel_fallback()
        df_universe, df_historical = normalise_columns(df_universe, df_historical)
        return df_universe, df_historical, "excel"


_diag_cache: tuple | None = None  # (mtime_ns, result)


def get_excel_diagnostics() -> dict:
    """
    Scan every sheet in fallback.xlsx and return freshness diagnostics:
    per-sheet latest date, row count, and the file's last-modified timestamp.
    Cached by file mtime — returns immediately if the file hasn't changed.
    Used by the frontend to show whether Excel upserts are actually working.
    """
    global _diag_cache
    from datetime import datetime, timezone
    import io, shutil

    try:
        stat = EXCEL_FILE.stat()
        mtime_ns = stat.st_mtime_ns
        if _diag_cache is not None and _diag_cache[0] == mtime_ns:
            return _diag_cache[1]
    except FileNotFoundError:
        return {"file_exists": False, "file_path": str(EXCEL_FILE),
                "file_modified_utc": None, "file_size_mb": None, "sheets": {}}
    except Exception:
        stat = None
        mtime_ns = None

    result = {
        "file_exists": True,
        "file_path": str(EXCEL_FILE),
        "file_modified_utc": None,
        "file_size_mb": None,
        "sheets": {},
    }

    if stat is not None:
        try:
            result["file_modified_utc"] = datetime.fromtimestamp(
                stat.st_mtime, tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M UTC")
            result["file_size_mb"] = round(stat.st_size / (1024 * 1024), 2)
        except Exception:
            pass

    # Sheet-level diagnostics — date column varies by sheet
    sheet_date_col = {
        "historical":     "weekstart",
        "user_breakdown": "weekstart",
        "unit_forecast":  "Date",
        "inbound_wro":    "Date",
        "merchant_dim":   "Min_snapdate",
        "universe":       None,            # no date column — just report row count
    }

    def _read_safe(sheet):
        try:
            return pd.read_excel(EXCEL_FILE, sheet_name=sheet, engine="openpyxl")
        except PermissionError:
            buf = io.BytesIO()
            with open(EXCEL_FILE, "rb") as fh:
                shutil.copyfileobj(fh, buf)
            buf.seek(0)
            return pd.read_excel(buf, sheet_name=sheet, engine="openpyxl")

    for sheet, date_col in sheet_date_col.items():
        info = {"rows": 0, "latest_date": None, "earliest_date": None, "status": "missing"}
        try:
            df = _read_safe(sheet)
            info["rows"] = len(df)
            if df.empty:
                info["status"] = "empty"
            elif date_col and date_col in df.columns:
                dates = pd.to_datetime(df[date_col], errors="coerce").dropna()
                # Strip sentinel/placeholder dates (year ≥ 2100) before freshness calc
                dates = dates[dates.dt.year < 2100]
                if not dates.empty:
                    info["latest_date"] = dates.max().strftime("%Y-%m-%d")
                    info["earliest_date"] = dates.min().strftime("%Y-%m-%d")
                    # Staleness check: how many days old is the latest row?
                    age_days = (pd.Timestamp.now().normalize() - dates.max().normalize()).days
                    info["age_days"] = age_days
                    if age_days <= 1:
                        info["status"] = "fresh"
                    elif age_days <= 7:
                        info["status"] = "recent"
                    else:
                        info["status"] = "stale"
                else:
                    info["status"] = "no_dates"
            else:
                info["status"] = "ok"  # no date column to check (e.g. universe)
        except Exception as e:
            info["status"] = "error"
            info["error"] = str(e)
        result["sheets"][sheet] = info

    if mtime_ns is not None:
        _diag_cache = (mtime_ns, result)
    return result

# ── Site Forecast / Ramp view loader ─────────────────────────────────────────

SITE_FORECAST_EXCEL = Path(__file__).resolve().parent.parent / "data" / "Site_Forecast_Ramp_view.xlsx"


SITE_PLAN_EXCEL = Path(__file__).resolve().parent.parent / "data" / "Site Plan.xlsx"

# Dom Region → dashboard region name
_REGION_MAP = {
    "SoCal":       "West Coast",
    "West":        "West Coast",
    "Midwest":     "Midwest",
    "Northeast":   "Northeast",
    "Southwest":   "Southwest",
    "Southeast":   "Southeast",
    "Canada":      "Canada",
    "Mexico":      "Mexico",
    "Australia":   "Australia",
    "UK":          "UK",
    "Netherlands": "Europe",
    "Spain":       "Europe",
    "Germany":     "Europe",
    "Poland":      "Europe",
    "Ireland":     "Europe",
}

# Location type column values → canonical type name
_LOCTYPE_NORM = {
    "Hub": "Hub", "SIC": "SIC", "SFN": "SFN", "Sort Center": "Sort Center",
    "LTS": "LTS", "CANADA": "SFN", "MEXICO": "SFN",
    "AUSTRALIA": "SFN", "UK": "SFN", "EU": "SFN",
}


# ── Locating the sheet, header row and colour legend (2026-12-14) ─────────
# Site Plan.xlsx is now a values+formatting copy of the SITE PLAN tab of the
# OL3 Site Forecast workbook. That tab differs from the old file in three ways
# every reader used to assume: the sheet is "SITE PLAN" not "Sheet1", headers
# sit on row 3 not row 2, and five extra columns shift every position. Readers
# below find the header row by its "Location: Name" cell and address columns
# by NAME, so a future layout change moves nothing.
#
# The row-1 band is a LEGEND: each label cell ("New 2026-2027", "New 2028",
# "New 2029", "Planned Exit", "RISK / Debate") is filled in the colour the
# planners paint site rows with. We read the key from the sheet itself rather
# than hard-coding theme colours, so recolouring the legend re-keys the parser.
SITE_PLAN_SHEETS = ("SITE PLAN", "Site Plan", "Sheet1")


def site_plan_sheet(wb):
    """(worksheet, header_row_1indexed) for a Site Plan workbook."""
    ws = next((wb[n] for n in SITE_PLAN_SHEETS if n in wb.sheetnames), wb.active)
    for r in range(1, 11):
        if any(str(c.value).strip() == "Location: Name"
               for c in ws[r] if c.value is not None):
            return ws, r
    raise ValueError(f"Site Plan: no 'Location: Name' header in the first 10 rows of {ws.title!r}")


def site_plan_header_index() -> int:
    """0-indexed header row for pandas read_excel(header=...)."""
    import openpyxl
    wb = openpyxl.load_workbook(SITE_PLAN_EXCEL, read_only=True, data_only=True)
    try:
        ws = next((wb[n] for n in SITE_PLAN_SHEETS if n in wb.sheetnames), wb.active)
        for r, row in enumerate(ws.iter_rows(min_row=1, max_row=10, values_only=True), start=1):
            if any(str(v).strip() == "Location: Name" for v in row if v is not None):
                return r - 1
    finally:
        wb.close()
    raise ValueError("Site Plan: header row not found")


def _is_placeholder_code(code) -> bool:
    import re
    c = str(code).strip() if code is not None else ""
    return not re.match(r"^[A-Za-z]{2,4}-\d", c)


def _fill_key(cell) -> str | None:
    """Stable identity for a cell's fill colour, or None if unfilled."""
    f = cell.fill
    if not f or not f.fill_type:
        return None
    c = f.fgColor
    if c is None:
        return None
    if c.type == "theme":
        return f"theme{c.theme}{round(c.tint or 0, 2):+.2f}"
    if c.type == "rgb" and c.rgb:
        rgb = str(c.rgb).upper()[-6:]
        return None if rgb == "FFFFFF" else rgb   # white = visually unfilled
    if c.type == "indexed":
        return f"idx{c.indexed}"
    return None


def _site_plan_legend(ws) -> dict:
    """fill_key -> band label, read from the row-1 legend cells."""
    legend = {}
    for c in ws[1]:
        v = c.value
        if not isinstance(v, str):
            continue
        k = _fill_key(c)
        if k is None:
            continue
        lab = v.strip()
        low = lab.lower()
        if low.startswith("new"):
            legend[k] = ("launch", lab)
        elif "exit" in low:
            legend[k] = ("planned_exit", lab)
        elif "risk" in low or "debate" in low:
            legend[k] = ("risk", lab)
    return legend


def _parse_site_plan() -> list[dict]:
    """
    Read Site Plan.xlsx and return one dict per real site row.
    Red font marks closed sites; fills are decoded via the row-1 legend
    (see _site_plan_legend and the colour rules in the loop below).
    Derives status from colour + dates: Closed / To be Closed / New Launch / Existing.
    """
    import math, openpyxl
    from datetime import datetime, date

    wb = openpyxl.load_workbook(SITE_PLAN_EXCEL, data_only=True)
    ws, hdr = site_plan_sheet(wb)
    all_rows = list(ws.iter_rows(values_only=False))

    headers = [c.value for c in all_rows[hdr - 1]]
    H = {str(h).strip(): i for i, h in enumerate(headers) if h}
    legend = _site_plan_legend(ws)
    skipped: dict[str, list[str]] = {"do_not_use": [], "unrecognised_fill": [], "risk": []}

    today = date.today()
    records: list[dict] = []

    def _dt(v) -> "date | None":
        if v is None:
            return None
        if isinstance(v, (datetime, date)):
            return v.date() if isinstance(v, datetime) else v
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
        except Exception:
            return None

    def _clean(v):
        if v is None:
            return None
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return v

    for row in all_rows[hdr:]:
        loc_type_raw = row[H["Location"]].value if "Location" in H else None
        site_name    = row[H["Location: Name"]].value if "Location: Name" in H else None

        # Skip blank rows, legend/lookup rows (numeric Location), header rows
        if not site_name or not isinstance(site_name, str):
            continue
        if not loc_type_raw or isinstance(loc_type_raw, (int, float)):
            continue
        site_name = site_name.strip()
        if not site_name:
            continue

        # Red font colour → already closed
        name_cell = row[H["Location: Name"]]
        font_rgb  = ""
        try:
            if name_cell.font and name_cell.font.color and name_cell.font.color.type == "rgb":
                font_rgb = (name_cell.font.color.rgb or "").upper()
        except Exception:
            pass
        is_red = font_rgb == "FFFF0000"

        # Planners' colour coding (2026-12-14, user directive):
        #   red font                     -> closed
        #   "DO NOT USE" in the name     -> excluded
        #   fill in the row-1 legend     -> New <year> launch / Planned Exit / Risk
        #   a fill NOT in the legend     -> ignored, and named in the log, so a
        #                                   row nobody has classified can't
        #                                   quietly enter the plan (e.g. the pink
        #                                   'New ONT SIC' on the 2026-12 sheet)
        #   Risk / Debate                -> ignored the same way: undecided
        if "do not use" in site_name.lower():
            skipped["do_not_use"].append(site_name)
            continue
        fk = _fill_key(name_cell)
        band_kind, band_label = legend.get(fk, (None, None)) if fk else (None, None)
        if fk and band_kind is None and not is_red:
            skipped["unrecognised_fill"].append(f"{site_name} [{fk}]")
            continue
        if band_kind == "risk":
            skipped["risk"].append(site_name)
            continue

        dom_region  = row[H["Dom Region"]].value if "Dom Region" in H else None
        sqft        = row[H["Sq Footage (SB Utilized)"]].value if "Sq Footage (SB Utilized)" in H else None
        cuft        = row[H["Est. CuFt SB Storage Avail."]].value if "Est. CuFt SB Storage Avail." in H else None
        airport     = row[H["Airport Code"]].value if "Airport Code" in H else None
        fc_id       = row[H["FC ID"]].value if "FC ID" in H else None
        open_d      = _dt(row[H["Site Open Date *Inventory Arriving"]].value) if "Site Open Date *Inventory Arriving" in H else None
        close_d     = _dt(row[H["Site Close Date"]].value) if "Site Close Date" in H else None
        contract_d  = _dt(row[H["Contractual End Date"]].value) if "Contractual End Date" in H else None
        launch_d    = _dt(row[H["New Launch Contract Need By Date"]].value) if "New Launch Contract Need By Date" in H else None
        is_virtual  = bool(row[H["Virtual Site?"]].value) if "Virtual Site?" in H else False
        is_ftz      = bool(row[H["FTZ Site?"]].value) if "FTZ Site?" in H else False
        merch_spec  = bool(row[H["Merchant Specific?"]].value) if "Merchant Specific?" in H else False
        notes       = str(row[H["Notes"]].value or "").strip() if "Notes" in H else ""

        loc_type = _LOCTYPE_NORM.get(str(loc_type_raw).strip(), str(loc_type_raw).strip())
        region   = _REGION_MAP.get(str(dom_region or "").strip(), str(dom_region or "").strip())

        # Derive status
        if is_red or (close_d and close_d < today):
            status = "Closed"
        elif close_d and close_d >= today:
            status = "To be Closed"
        elif not open_d or open_d > today:
            status = "New Launch"
        else:
            status = "Existing"

        records.append({
            "site_name":            site_name,
            "region":               _clean(region),
            "site_type":            loc_type,
            "status":               status,
            "sqft":                 int(sqft) if sqft and not isinstance(sqft, float) or (isinstance(sqft, float) and not math.isnan(sqft)) else 0,
            "open_date":            open_d.isoformat() if open_d else None,
            "close_date":           close_d.isoformat() if close_d else None,
            "contractual_end_date": contract_d.isoformat() if contract_d else None,
            "launch_contract_date": launch_d.isoformat() if launch_d else None,
            "cuft":                 int(cuft) if cuft and not (isinstance(cuft, float) and math.isnan(cuft)) else 0,
            "airport_code":         str(airport).strip() if airport else None,
            "fc_id":                (int(fc_id) if isinstance(fc_id, (int, float)) and not (isinstance(fc_id, float) and math.isnan(fc_id)) else int(str(fc_id).split()[0]) if fc_id and str(fc_id).split()[0].isdigit() else None),
            "is_virtual":           is_virtual,
            "is_ftz":               is_ftz,
            "is_merchant_specific": merch_spec,
            "notes":                notes,
            "plan_band":            band_label,
            "planned_exit":         band_kind == "planned_exit",
            # A sized placeholder ("D2C-centric 300k [GT]") rather than a real
            # building. Counted in the plan (user directive 2026-12-14) but
            # labelled. Real sites always have a digit straight after the dash
            # (ONT-20, NA-5, "ONT-1 SC"); planners give placeholders a region
            # stem and a letter (SOC-N1, WES-N1, MID-DG, MID-B2B/Ryze).
            "is_placeholder":       _is_placeholder_code(airport),
        })

    for why, names in skipped.items():
        if names:
            logger.info("Site Plan: skipped %d row(s) (%s): %s", len(names), why, "; ".join(names))
    return records


def load_site_directory() -> list[dict]:
    """
    Load site directory from Site Plan.xlsx (primary) with fallback to
    Site_Forecast_Ramp_view.xlsx.
    Returns a list of dicts with keys:
      site_name, region, site_type, status, sqft, open_date, close_date, notes
    Status values: 'Existing', 'New Launch', 'To be Closed', 'Closed'
    """
    if SITE_PLAN_EXCEL.exists():
        try:
            records = _parse_site_plan()
            logger.info("Site directory loaded: %d sites from Site Plan.xlsx", len(records))
            return records
        except Exception as e:
            logger.error("Failed to load Site Plan.xlsx — falling back: %s", e)

    # Fallback: old Site_Forecast_Ramp_view.xlsx
    if not SITE_FORECAST_EXCEL.exists():
        logger.warning("Site_Forecast_Ramp_view.xlsx not found — site directory unavailable")
        return []
    try:
        df = pd.read_excel(SITE_FORECAST_EXCEL, sheet_name="Site Directory", header=2)
        df.columns = [str(c).strip() for c in df.columns]
        df = df.dropna(subset=[df.columns[0]]).copy()
        col_map = {
            df.columns[0]: "site_name",
            df.columns[1]: "region",
            df.columns[2]: "site_type",
            df.columns[3]: "status",
            df.columns[4]: "sqft",
            df.columns[8]: "open_date",
            df.columns[9]: "close_date",
            df.columns[10]: "notes",
        }
        df = df.rename(columns=col_map)[[
            "site_name", "region", "site_type", "status",
            "sqft", "open_date", "close_date", "notes"
        ]]
        for col in ["open_date", "close_date"]:
            df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
            df[col] = df[col].where(df[col].notna(), None)
        df["sqft"]      = pd.to_numeric(df["sqft"], errors="coerce").fillna(0).astype(int)
        df["site_name"] = df["site_name"].astype(str).str.strip()
        df["status"]    = df["status"].astype(str).str.strip()
        df["notes"]     = df["notes"].fillna("").astype(str).str.strip()
        import math
        def _clean(v):
            if v is None: return None
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)): return None
            return v
        records = [{k: _clean(v) for k, v in row.items()} for row in df.to_dict("records")]
        logger.info("Site directory loaded: %d sites from Site_Forecast_Ramp_view.xlsx", len(records))
        return records
    except Exception as e:
        logger.error("Failed to load site directory: %s", e)
        return []


def build_site_forecast_from_plan() -> dict:
    """
    Generate site_forecast.json from Site Plan.xlsx.
    Writes the result to data/site_forecast.json and returns it.
    """
    import json, math
    from datetime import date
    from dateutil.relativedelta import relativedelta

    sites = _parse_site_plan()
    today = date.today()

    # ── Launches: New Launch sites (future open date) ─────────────────────
    launches = []
    for s in sites:
        if s["status"] != "New Launch":
            continue
        launches.append({
            "name":          s["site_name"],
            "region":        s["region"],
            "location_type": s["site_type"],
            "open_date":     s["open_date"],
            "contract_date": s["launch_contract_date"],
            "sqft":          s["sqft"],
            "cuft":          s["cuft"],
            "airport":       s["airport_code"],
            "notes":         s["notes"],
            "plan_band":     s.get("plan_band"),
            "is_placeholder": s.get("is_placeholder", False),
        })
    launches.sort(key=lambda x: (x["open_date"] or "9999"))

    # ── Closing lists ────────────────────────────────────────────────────
    def _closing_year(sites, year):
        out = []
        for s in sites:
            if not s["close_date"]:
                continue
            try:
                if date.fromisoformat(s["close_date"]).year == year:
                    out.append({
                        "name":       s["site_name"],
                        "region":     s["region"],
                        "close_date": s["close_date"],
                        "sqft":       s["sqft"],
                        "airport":    s["airport_code"],
                        "notes":      s["notes"],
                    })
            except Exception:
                pass
        return sorted(out, key=lambda x: x["close_date"])

    # ── Monthly sq ft timeline (Jan 2024 → Dec 2028) ──────────────────────
    start = date(2024, 1, 1)
    end   = date(2028, 12, 1)
    timeline = []
    cur = start
    while cur <= end:
        month_str = cur.strftime("%Y-%m")
        month_end = (cur + relativedelta(months=1)) - relativedelta(days=1)

        existing = new_launch = to_close = 0
        by_type: dict[str, int] = {}

        for s in sites:
            sq = s["sqft"] or 0
            if sq == 0:
                continue
            open_d  = date.fromisoformat(s["open_date"])  if s["open_date"]  else None
            close_d = date.fromisoformat(s["close_date"]) if s["close_date"] else None
            st = s["status"]

            # Skip already-closed sites entirely
            if st == "Closed":
                continue

            # Not yet open this month → counts as new_launch (planned future sq ft)
            if open_d and open_d > month_end:
                new_launch += sq
                continue

            # Currently open this month
            if open_d is None or open_d <= month_end:
                # Has already closed by this month's end → skip
                if close_d and close_d <= cur:
                    continue
                if close_d:
                    to_close += sq
                else:
                    existing += sq
                by_type[s["site_type"]] = by_type.get(s["site_type"], 0) + sq

        timeline.append({
            "month":       month_str,
            "existing":    existing,
            "new_launch":  new_launch,
            "to_close":    to_close,
            "hub":         by_type.get("Hub", 0),
            "sort_center": by_type.get("Sort Center", 0),
            "sfn":         by_type.get("SFN", 0),
            "sic":         by_type.get("SIC", 0),
            "lts":         by_type.get("LTS", 0),
        })
        cur += relativedelta(months=1)

    result = {
        "sqft_timeline": timeline,
        "launches":      launches,
        "closing_2026":  _closing_year(sites, 2026),
        "closing_2027":  _closing_year(sites, 2027),
    }

    out_path = SITE_PLAN_EXCEL.parent / "site_forecast.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    logger.info("site_forecast.json rebuilt: %d months, %d launches, %d+%d closings",
                len(timeline), len(launches),
                len(result["closing_2026"]), len(result["closing_2027"]))
    return result


def update_site_plan_row(site_name: str, fields: dict) -> bool:
    """
    Update specific fields for a named site row in Site Plan.xlsx.
    Supported field keys:
      sqft, cuft, open_date, close_date, contractual_end_date,
      launch_contract_date, notes, location_type, region, airport_code,
      fc_id, is_virtual, is_ftz, is_merchant_specific,
      is_closed  (True → set red font on name cell; False → clear to black)
    Date values should be "YYYY-MM-DD" strings or None to clear.
    Returns True if the row was found and saved.
    """
    import math as _math, os as _os
    import openpyxl
    from openpyxl.styles import Font
    from datetime import date as _date, datetime as _dt

    FIELD_COL = {
        "sqft":                  "Sq Footage (SB Utilized)",
        "cuft":                  "Est. CuFt SB Storage Avail.",
        "open_date":             "Site Open Date *Inventory Arriving",
        "close_date":            "Site Close Date",
        "contractual_end_date":  "Contractual End Date",
        "launch_contract_date":  "New Launch Contract Need By Date",
        "notes":                 "Notes",
        "location_type":         "Location",
        "region":                "Dom Region",
        "airport_code":          "Airport Code",
        "fc_id":                 "FC ID",
        "is_virtual":            "Virtual Site?",
        "is_ftz":                "FTZ Site?",
        "is_merchant_specific":  "Merchant Specific?",
    }
    DATE_FIELDS = {"open_date", "close_date", "contractual_end_date", "launch_contract_date"}

    wb = openpyxl.load_workbook(str(SITE_PLAN_EXCEL), data_only=False)
    ws, hdr = site_plan_sheet(wb)
    raw_rows = list(ws.iter_rows(values_only=False))

    headers = [c.value for c in raw_rows[hdr - 1]]
    H      = {str(h).strip(): i   for i, h in enumerate(headers) if h}      # 0-indexed
    col_1i = {str(h).strip(): i+1 for i, h in enumerate(headers) if h}      # 1-indexed

    # Locate target row (data starts the row after the header)
    target = None
    for row_idx, row in enumerate(raw_rows[hdr:], start=hdr + 1):
        if "Location: Name" not in H:
            continue
        val = row[H["Location: Name"]].value
        if val and str(val).strip() == site_name.strip():
            target = row_idx
            break

    if target is None:
        logger.warning("update_site_plan_row: '%s' not found", site_name)
        return False

    for field, value in fields.items():
        # ── Red-font toggle for "Closed" status ──────────────────────
        if field == "is_closed":
            if "Location: Name" not in H:
                continue
            cell = ws.cell(row=target, column=col_1i["Location: Name"])
            old  = cell.font or Font()
            color = "FFFF0000" if value else "FF000000"
            cell.font = Font(
                name=old.name, size=old.size, bold=old.bold,
                italic=old.italic, underline=old.underline,
                strike=old.strike, color=color,
            )
            continue

        # ── Regular cell update ───────────────────────────────────────
        col_name = FIELD_COL.get(field)
        if not col_name or col_name not in col_1i:
            continue

        # Convert date strings → Python date objects; "" or None → clear the cell
        if field in DATE_FIELDS:
            if value and str(value).strip():
                try:
                    value = _date.fromisoformat(str(value).strip()[:10])
                except Exception:
                    value = None
            else:
                value = None   # clears the cell in Excel

        ws.cell(row=target, column=col_1i[col_name]).value = value

    # Atomic save: tempfile → rename
    tmp = SITE_PLAN_EXCEL.with_name(SITE_PLAN_EXCEL.stem + "_edit_tmp.xlsx")
    try:
        wb.save(str(tmp))
        _os.replace(str(tmp), str(SITE_PLAN_EXCEL))
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise

    logger.info("Site Plan updated: '%s' fields=%s", site_name, list(fields.keys()))
    return True