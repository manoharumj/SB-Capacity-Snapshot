import logging
import threading
import pandas as pd
from pathlib import Path
from backend.config import settings

logger = logging.getLogger(__name__)

QUERIES_DIR = Path(__file__).resolve().parent / "queries"
EXCEL_FILE  = Path(__file__).resolve().parent.parent / "data" / "fallback.xlsx"

# Global lock for ALL Excel write operations — prevents concurrent upserts
# from different background threads from corrupting fallback.xlsx.
# Every upsert function (historical, user_breakdown, unit_forecast,
# inbound_wro, merchant_dim) MUST hold this lock during copy→write→move.
_excel_write_lock = threading.Lock()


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
        f"QueryTimeout=300;"           # 5 min query timeout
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


def run_analytics_query(sql: str) -> "pd.DataFrame":
    """
    Execute a query against the Analytics DB (shipbobanalytics.database.windows.net).
    Uses the same MFA/ActiveDirectory interactive auth as the Synapse connection.
    Configure via env vars: ANALYTICS_SERVER, ANALYTICS_DATABASE,
    ANALYTICS_USERNAME, ANALYTICS_PASSWORD.
    """
    import pyodbc
    from backend.config import settings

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

    conn = pyodbc.connect(odbc_str, autocommit=True)
    try:
        cursor = conn.cursor()
        cursor.execute(sql)
        columns = [col[0] for col in cursor.description]
        rows    = cursor.fetchall()
        return pd.DataFrame.from_records(rows, columns=columns)
    finally:
        conn.close()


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
    # Open via a copied byte buffer so the file is never exclusively locked
    # (handles Windows OneDrive / Excel open-file locking gracefully)
    import io, shutil
    def _read_excel_safe(path, sheet_name):
        try:
            # First attempt: read directly
            return pd.read_excel(path, sheet_name=sheet_name, engine="openpyxl")
        except PermissionError:
            # File is locked (open in Excel) — copy bytes into memory and read from there
            logger.warning("Excel file locked — reading via in-memory copy")
            buf = io.BytesIO()
            with open(path, "rb") as fh:
                shutil.copyfileobj(fh, buf)
            buf.seek(0)
            return pd.read_excel(buf, sheet_name=sheet_name, engine="openpyxl")

    df_universe   = _read_excel_safe(EXCEL_FILE, "universe")
    df_historical = _read_excel_safe(EXCEL_FILE, "historical")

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

    # Optional sheets — only exist after first successful live load
    try:
        df_user = _read_excel_safe(EXCEL_FILE, "user_breakdown")
    except Exception:
        df_user = pd.DataFrame()
    try:
        df_merch = _read_excel_safe(EXCEL_FILE, "merchant_dim")
    except Exception:
        df_merch = pd.DataFrame()
    return df_universe, df_historical, df_user, df_merch


def normalise_columns(df_universe: pd.DataFrame, df_historical: pd.DataFrame):
    """Normalise column names from either source to match transform.py expectations."""
    df_universe   = df_universe.rename(columns={"RegionName": "regionname"})
    df_historical = df_historical.rename(columns={"Occupied_cube_capacity": "Product_cube_stored"})

    return df_universe, df_historical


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


def upsert_user_breakdown_to_excel(df_live: pd.DataFrame) -> None:
    """
    Upsert live user_breakdown data into Excel fallback (user_breakdown sheet).
    Merge key: (weekstart, SiteName, TypeId, UserId)
    """
    import shutil, tempfile

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping user_breakdown upsert")
        return
    if df_live is None or df_live.empty:
        return

    try:
        try:
            df_existing = pd.read_excel(EXCEL_FILE, sheet_name="user_breakdown")
        except Exception:
            df_existing = pd.DataFrame()

        # Normalise dates — copy first to avoid in-place mutation of caller's DataFrame
        if not df_existing.empty:
            df_existing = df_existing.copy()
            df_existing["weekstart"] = pd.to_datetime(df_existing["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")
        if not df_live.empty:
            df_live = df_live.copy()
            df_live["weekstart"] = pd.to_datetime(df_live["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")

        key_cols = ["weekstart", "SiteName", "TypeId", "UserId"]

        if not df_existing.empty:
            # Ensure key cols exist in existing
            for c in key_cols:
                if c not in df_existing.columns:
                    df_existing[c] = None
            live_keys  = df_live[key_cols].drop_duplicates()
            df_existing = df_existing.merge(
                live_keys.assign(_drop=True), on=key_cols, how="left"
            )
            df_existing = df_existing[df_existing["_drop"].isna()].drop(columns=["_drop"])

        df_merged = pd.concat([df_existing, df_live], ignore_index=True) if not df_existing.empty else df_live.copy()
        df_merged = df_merged.sort_values(["weekstart", "SiteName"]).reset_index(drop=True)

        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)

            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_merged.to_excel(writer, sheet_name="user_breakdown", index=False)

            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel user_breakdown sheet updated: %d rows", len(df_merged))

    except Exception as e:
        logger.error("user_breakdown Excel upsert failed (non-fatal): %s", e)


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
    Upsert inbound WRO forecast data into Excel fallback.
    Merge key: (Date, FulfillmentCenterId, UserId) — replaces existing rows with same key.
    """
    import shutil, tempfile

    if not EXCEL_FILE.exists():
        logger.warning("Excel fallback not found — skipping inbound_wro upsert")
        return
    if df_live is None or df_live.empty:
        return

    try:
        try:
            df_existing = pd.read_excel(EXCEL_FILE, sheet_name="inbound_wro")
        except Exception:
            df_existing = pd.DataFrame()

        key_cols = [c for c in ["Date", "FulfillmentCenterId", "UserId"] if c in df_live.columns]
        if not key_cols:
            key_cols = ["Date"]

        # Normalise dates safely — avoid in-place mutation of caller's DataFrame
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
            live_keys = df_live[key_cols].drop_duplicates()
            df_existing = df_existing.merge(
                live_keys.assign(_drop=True), on=key_cols, how="left"
            )
            df_existing = df_existing[df_existing["_drop"].isna()].drop(columns=["_drop"])

        df_merged = pd.concat([df_existing, df_live], ignore_index=True) if not df_existing.empty else df_live.copy()
        sort_cols = [c for c in ["Date", "FulfillmentCenterId"] if c in df_merged.columns]
        df_merged = df_merged.sort_values(sort_cols).reset_index(drop=True)

        with _excel_write_lock:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
            tmp.close()
            shutil.copy2(EXCEL_FILE, tmp.name)

            with pd.ExcelWriter(tmp.name, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
                df_merged.to_excel(writer, sheet_name="inbound_wro", index=False)

            shutil.move(tmp.name, EXCEL_FILE)
        logger.info("Excel inbound_wro sheet updated: %d rows total", len(df_merged))

    except Exception as e:
        logger.error("inbound_wro Excel upsert failed (non-fatal): %s", e)


def load_inbound_wro_from_excel() -> pd.DataFrame:
    """Load inbound WRO fallback from Excel. Returns empty DataFrame if not present."""
    try:
        df = pd.read_excel(EXCEL_FILE, sheet_name="inbound_wro")
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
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
        df_historical = run_query(load_sql("historical.sql"))
        logger.info("Live DB load successful.")
        df_universe, df_historical = normalise_columns(df_universe, df_historical)
        return df_universe, df_historical, "live"
    except Exception as e:
        logger.warning("DB connection failed (%s). Falling back to Excel.", e)
        df_universe, df_historical, _user, _merch = load_excel_fallback()
        df_universe, df_historical = normalise_columns(df_universe, df_historical)
        return df_universe, df_historical, "excel"


def get_excel_diagnostics() -> dict:
    """
    Scan every sheet in fallback.xlsx and return freshness diagnostics:
    per-sheet latest date, row count, and the file's last-modified timestamp.
    Used by the frontend to show whether Excel upserts are actually working.
    """
    from datetime import datetime, timezone
    import io, shutil

    result = {
        "file_exists": EXCEL_FILE.exists(),
        "file_path": str(EXCEL_FILE),
        "file_modified_utc": None,
        "file_size_mb": None,
        "sheets": {},
    }

    if not EXCEL_FILE.exists():
        return result

    try:
        stat = EXCEL_FILE.stat()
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

    return result

# ── Site Forecast / Ramp view loader ─────────────────────────────────────────

SITE_FORECAST_EXCEL = Path(__file__).resolve().parent.parent / "data" / "Site_Forecast_Ramp_view.xlsx"

def load_site_directory() -> list[dict]:
    """
    Load the Site Directory sheet from Site_Forecast_Ramp_view.xlsx.
    Returns a list of dicts with keys:
      site_name, region, site_type, status, sqft, open_date, close_date, notes
    Status values: 'Existing', 'New Launch', 'To be Closed', 'Debate'
    """
    if not SITE_FORECAST_EXCEL.exists():
        logger.warning("Site_Forecast_Ramp_view.xlsx not found — site directory unavailable")
        return []
    try:
        df = pd.read_excel(SITE_FORECAST_EXCEL, sheet_name="Site Directory", header=2)
        df.columns = [str(c).strip() for c in df.columns]
        df = df.dropna(subset=[df.columns[0]]).copy()

        # Normalise column names to what we expect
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

        # Clean up dates
        for col in ["open_date", "close_date"]:
            df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
            df[col] = df[col].where(df[col].notna(), None)

        df["sqft"]      = pd.to_numeric(df["sqft"], errors="coerce").fillna(0).astype(int)
        df["site_name"] = df["site_name"].astype(str).str.strip()
        df["status"]    = df["status"].astype(str).str.strip()
        df["notes"]     = df["notes"].fillna("").astype(str).str.strip()

        import math
        def _clean(v):
            if v is None:
                return None
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                return None
            return v

        records = [
            {k: _clean(v) for k, v in row.items()}
            for row in df.to_dict("records")
        ]
        logger.info("Site directory loaded: %d sites from Site_Forecast_Ramp_view.xlsx", len(records))
        return records
    except Exception as e:
        logger.error("Failed to load site directory: %s", e)
        return []