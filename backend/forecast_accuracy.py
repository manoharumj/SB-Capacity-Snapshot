"""
forecast_accuracy.py
────────────────────
Daily snapshot + accuracy reconciliation for the capacity forecast.

Two operations:
  1. snapshot_forecasts(payload)
       Called daily at ~06:00 local time (after live DB load completes).
       For every site, reads today's regression slope + projected values
       for D+7, D+14, D+30 and writes them to accuracy.xlsx → "snapshots" sheet.

  2. reconcile_actuals(payload)
       Called alongside snapshot. For every prior snapshot row whose
       target_date <= today AND actual not yet filled, looks up the real
       metric value from SITE_HISTORY and writes it back.
       Computes error = actual - projected and writes to "actuals" sheet.

Metrics tracked: loc_cube_util_pct, loc_fill_pct, product_cube_pct

Accuracy file: data/accuracy.xlsx
  Sheet "snapshots"  — one row per (snapshot_date, site, horizon_days)
  Sheet "actuals"    — one row per matched (snapshot_date, site, horizon_days) with actual + error
  Sheet "summary"    — per-site MAE / RMSE / bias (rebuilt on each reconcile)
"""

import logging
import shutil
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

logger = logging.getLogger(__name__)

ACCURACY_FILE = Path(__file__).resolve().parent.parent / "data" / "accuracy.xlsx"

METRICS = ["loc_cube_util_pct", "loc_fill_pct", "product_cube_pct"]
METRIC_LABELS = {
    "loc_cube_util_pct": "Loc Cube Util %",
    "loc_fill_pct":      "Loc Fill Rate %",
    "product_cube_pct":  "Product Cube %",
}
HORIZONS = [7, 14, 30]   # days ahead to project and later reconcile

SNAPSHOT_COLS = [
    "snapshot_date", "site", "region", "horizon_days", "target_date",
    "metric",
    "current_value",     # actual value on snapshot_date
    "projected_value",   # regression projection at target_date
    "slope_pct_per_day", # regression slope used
    "r2",                # regression R²
    "data_source",       # "live_db" or "excel_fallback"
]

ACTUAL_COLS = [
    "snapshot_date", "site", "region", "horizon_days", "target_date",
    "metric",
    "current_value",
    "projected_value",
    "actual_value",
    "error",             # actual - projected (positive = under-forecast)
    "abs_error",
    "pct_error",         # error / projected * 100
    "slope_pct_per_day",
    "r2",
    "reconciled_date",
    "data_source",
]


# ─────────────────────────────────────────────────────────────────────────────
# REGRESSION HELPER  (mirrors weightedLinReg in charts.js)
# ─────────────────────────────────────────────────────────────────────────────

def _weighted_lin_reg(xs, ys, ws):
    """Weighted least-squares linear regression. Returns (slope, intercept, r2)."""
    xs, ys, ws = np.array(xs), np.array(ys), np.array(ws)
    w_sum = ws.sum()
    if w_sum == 0 or len(xs) < 3:
        return None
    mx = (ws * xs).sum() / w_sum
    my = (ws * ys).sum() / w_sum
    cov = (ws * (xs - mx) * (ys - my)).sum()
    var = (ws * (xs - mx) ** 2).sum()
    if var == 0:
        return None
    slope = cov / var
    intercept = my - slope * mx
    # R²
    ss_res = (ws * (ys - (intercept + slope * xs)) ** 2).sum()
    ss_tot = (ws * (ys - my) ** 2).sum()
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return {"slope": slope, "intercept": intercept, "r2": round(r2, 4)}


def _regression_for_site(site_rows: pd.DataFrame, metric: str, as_of: pd.Timestamp = None):
    """
    Run 90-day exponentially-weighted regression on site history for one metric.
    as_of: if given, pretend today is this date (used for backfill — no lookahead).
    Returns dict with slope, intercept, r2, current_value, current_day_offset.
    """
    if as_of is None:
        from datetime import date as _date, timedelta as _td
        as_of = pd.Timestamp(_date.today() - _td(days=0))

    cutoff = as_of - pd.Timedelta(days=90)
    rows = (
        site_rows[["weekstart", metric]]
        .dropna(subset=[metric])
        .sort_values("weekstart")
    )
    # No lookahead: only data up to as_of
    rows = rows[(rows["weekstart"] >= cutoff) & (rows["weekstart"] <= as_of)]
    if len(rows) < 5:
        return None

    base_ts = pd.to_datetime(rows.iloc[0]["weekstart"]).timestamp()
    n = len(rows)
    halflife = 30  # days, matches JS
    xs, ys, ws = [], [], []
    for i, (_, row) in enumerate(rows.iterrows()):
        day_off = (pd.to_datetime(row["weekstart"]).timestamp() - base_ts) / 86400
        age = n - 1 - i
        xs.append(day_off)
        ys.append(float(row[metric]))
        ws.append(0.5 ** (age / halflife))

    reg = _weighted_lin_reg(xs, ys, ws)
    if not reg:
        return None

    return {
        "slope":           reg["slope"],
        "intercept":       reg["intercept"],
        "r2":              reg["r2"],
        "current_value":   ys[-1],
        "current_day_off": xs[-1],
        "last_date":       rows.iloc[-1]["weekstart"],
    }


# ─────────────────────────────────────────────────────────────────────────────
# SNAPSHOT
# ─────────────────────────────────────────────────────────────────────────────

def snapshot_forecasts(payload: dict) -> int:
    """
    Snapshot today's regression projections for all sites × metrics × horizons.
    Skips rows already snapshotted today (idempotent — safe to call multiple times).
    Returns number of new rows written.
    """
    today = date.today().isoformat()
    site_history = payload.get("site_history", [])
    all_sites    = payload.get("sites", [])
    data_source  = payload.get("data_source", "unknown")

    if not site_history:
        logger.warning("forecast_accuracy: no site_history in payload — skipping snapshot")
        return 0

    df_hist = pd.DataFrame(site_history)
    df_hist["weekstart"] = pd.to_datetime(df_hist["weekstart"])

    # Build region lookup
    region_map = {s.get("SiteName", ""): s.get("regionname", "") for s in all_sites}

    new_rows = []
    sites = df_hist["SiteName"].unique()

    for site in sites:
        site_rows = df_hist[df_hist["SiteName"] == site].copy()
        region = region_map.get(site, "")

        for metric in METRICS:
            if metric not in site_rows.columns:
                continue
            reg = _regression_for_site(site_rows, metric)
            if not reg:
                continue

            last_date = pd.to_datetime(reg["last_date"])

            for horizon in HORIZONS:
                target_date = (date.today() + timedelta(days=horizon)).isoformat()
                # Project FROM current_value (last actual data point), not from regression line.
                # This matches the JS forecast chart behavior (dashed line starts from last point).
                # Using intercept + slope * target_day_off gives a regression-line value that
                # can be BELOW current_value when the last point is above the trend — confusing.
                projected = reg["current_value"] + reg["slope"] * horizon
                projected = round(min(100.0, max(0.0, projected)), 3)

                new_rows.append({
                    "snapshot_date":    today,
                    "site":             site,
                    "region":           region,
                    "horizon_days":     horizon,
                    "target_date":      target_date,
                    "metric":           metric,
                    "current_value":    round(reg["current_value"], 3),
                    "projected_value":  projected,
                    "slope_pct_per_day": round(reg["slope"], 5),
                    "r2":               reg["r2"],
                    "data_source":      data_source,
                })

    if not new_rows:
        logger.info("forecast_accuracy: no regression results — nothing to snapshot")
        return 0

    df_new = pd.DataFrame(new_rows, columns=SNAPSHOT_COLS)
    _upsert_sheet(ACCURACY_FILE, "snapshots", df_new, key_cols=["snapshot_date", "site", "metric", "horizon_days"])
    logger.info("forecast_accuracy: snapshotted %d rows for %s", len(df_new), today)
    return len(df_new)


# ─────────────────────────────────────────────────────────────────────────────
# RECONCILE
# ─────────────────────────────────────────────────────────────────────────────

def reconcile_actuals(payload: dict) -> int:
    """
    Match prior snapshots whose target_date <= today against real SITE_HISTORY values.
    Writes matched rows to "actuals" sheet and rebuilds "summary" sheet.
    Returns number of newly reconciled rows.
    """
    today_str = date.today().isoformat()
    site_history = payload.get("site_history", [])
    if not site_history:
        return 0

    # Load snapshots
    try:
        df_snap = pd.read_excel(ACCURACY_FILE, sheet_name="snapshots", dtype=str)
    except Exception:
        logger.info("forecast_accuracy: no snapshots sheet yet — skipping reconcile")
        return 0

    # Already reconciled
    try:
        df_existing_actuals = pd.read_excel(ACCURACY_FILE, sheet_name="actuals", dtype=str)
    except Exception:
        df_existing_actuals = pd.DataFrame(columns=ACTUAL_COLS)

    reconciled_keys = set(
        zip(
            df_existing_actuals.get("snapshot_date", pd.Series([], dtype=str)),
            df_existing_actuals.get("site",          pd.Series([], dtype=str)),
            df_existing_actuals.get("metric",        pd.Series([], dtype=str)),
            df_existing_actuals.get("horizon_days",  pd.Series([], dtype=str)),
        )
    )

    # Pending: target_date <= today, not yet reconciled
    df_snap["target_date_dt"] = pd.to_datetime(df_snap["target_date"], errors="coerce")
    pending = df_snap[df_snap["target_date_dt"] <= pd.Timestamp(today_str)].copy()

    if pending.empty:
        logger.info("forecast_accuracy: no pending snapshots to reconcile")
        return 0

    # Build actual lookup: (site, weekstart_str, metric) → value
    df_hist = pd.DataFrame(site_history)
    df_hist["weekstart"] = pd.to_datetime(df_hist["weekstart"]).dt.strftime("%Y-%m-%d")

    def _lookup_actual(site, target_date_str, metric):
        """
        Find the historical value closest to target_date (within ±6 days).
        ±6 days covers weekly Sunday granularity (nearest Sunday is ≤3 days away)
        without introducing the systematic lookahead bias of the old '>= target_date'
        approach (which would always pick the *next* week when target fell mid-week).
        """
        target_ts = pd.Timestamp(target_date_str)
        rows = df_hist[df_hist["SiteName"] == site].copy()
        if rows.empty or metric not in rows.columns:
            return None
        rows["_date_ts"] = pd.to_datetime(rows["weekstart"])
        rows["_diff"] = (rows["_date_ts"] - target_ts).abs()
        close = rows[rows["_diff"] <= pd.Timedelta(days=6)].sort_values("_diff")
        if close.empty:
            return None
        val = close.iloc[0][metric]
        return float(val) if pd.notna(val) else None

    new_actuals = []
    for _, row in pending.iterrows():
        key = (row["snapshot_date"], row["site"], row["metric"], row["horizon_days"])
        if key in reconciled_keys:
            continue

        actual = _lookup_actual(row["site"], row["target_date"], row["metric"])
        if actual is None:
            continue  # actual not available yet — will be picked up next run

        projected = float(row["projected_value"])
        error     = round(actual - projected, 3)
        abs_error = round(abs(error), 3)
        # Guard against near-zero projected values: a projected of 0.0001 with any
        # real error would produce a nonsensical percentage (e.g. -49,999%).
        # Threshold of 0.5 is meaningful since metrics are on a 0–100% scale.
        pct_error = round(error / projected * 100, 2) if abs(projected) >= 0.5 else None

        new_actuals.append({
            "snapshot_date":    row["snapshot_date"],
            "site":             row["site"],
            "region":           row["region"],
            "horizon_days":     int(row["horizon_days"]),
            "target_date":      row["target_date"],
            "metric":           row["metric"],
            "current_value":    float(row["current_value"]),
            "projected_value":  projected,
            "actual_value":     round(actual, 3),
            "error":            error,
            "abs_error":        abs_error,
            "pct_error":        pct_error,
            "slope_pct_per_day": float(row["slope_pct_per_day"]),
            "r2":               float(row["r2"]),
            "reconciled_date":  today_str,
            "data_source":      row["data_source"],
        })

    if not new_actuals:
        logger.info("forecast_accuracy: no new actuals to reconcile")
        return 0

    df_new_actuals = pd.DataFrame(new_actuals, columns=ACTUAL_COLS)
    df_all_actuals = pd.concat([df_existing_actuals, df_new_actuals], ignore_index=True)

    _upsert_sheet(ACCURACY_FILE, "actuals", df_all_actuals, key_cols=None, replace=True)
    logger.info("forecast_accuracy: reconciled %d new actuals", len(new_actuals))

    # Rebuild summary
    _rebuild_summary(df_all_actuals)
    return len(new_actuals)


# ─────────────────────────────────────────────────────────────────────────────
# BACKFILL — retroactively compute accuracy from existing SITE_HISTORY
# ─────────────────────────────────────────────────────────────────────────────

def backfill_accuracy(payload: dict, weeks_back: int = 16) -> dict:
    """
    Retroactively compute forecast accuracy using historical data only available
    up to each past snapshot date (no lookahead).

    For each Sunday in the last `weeks_back` weeks:
      - Run regression using only data ≤ that date (90-day window)
      - Project D+7, D+14, D+30
      - Look up actual values from site_history at target dates
      - Write snapshot + actuals rows (idempotent — skips already-reconciled keys)

    Returns {"snapshots_written": N, "actuals_written": M, "sites": K}
    """
    site_history = payload.get("site_history", [])
    all_sites    = payload.get("sites", [])
    if not site_history:
        logger.warning("backfill_accuracy: no site_history in payload")
        return {"snapshots_written": 0, "actuals_written": 0, "sites": 0}

    df_hist = pd.DataFrame(site_history)
    df_hist["weekstart"] = pd.to_datetime(df_hist["weekstart"])

    region_map = {s.get("SiteName", ""): s.get("regionname", "") for s in all_sites}
    today = date.today()

    # Generate candidate snapshot dates: every Sunday going back weeks_back weeks
    # Use the actual dates present in site_history for alignment (no gaps on non-snapshot days)
    all_dates_in_hist = sorted(df_hist["weekstart"].dropna().unique())
    cutoff_date = pd.Timestamp(today - timedelta(days=weeks_back * 7))
    # Restrict to dates that are at least min(horizon) days before today so actuals exist
    max_snap_date = pd.Timestamp(today - timedelta(days=min(HORIZONS)))
    candidate_dates = [
        d for d in all_dates_in_hist
        if cutoff_date <= d <= max_snap_date
    ]
    # Sample at most weekly (keep every 7th day approx) to avoid thousands of rows
    sampled: list[pd.Timestamp] = []
    last_kept = None
    for d in candidate_dates:
        if last_kept is None or (d - last_kept).days >= 6:
            sampled.append(d)
            last_kept = d

    if not sampled:
        logger.info("backfill_accuracy: no candidate snapshot dates found")
        return {"snapshots_written": 0, "actuals_written": 0, "sites": 0}

    # Load existing reconciled keys to skip duplicates
    existing_keys: set = set()
    if ACCURACY_FILE.exists():
        try:
            df_ex = pd.read_excel(ACCURACY_FILE, sheet_name="actuals", dtype=str)
            existing_keys = set(
                zip(df_ex.get("snapshot_date", pd.Series([])),
                    df_ex.get("site",          pd.Series([])),
                    df_ex.get("metric",        pd.Series([])),
                    df_ex.get("horizon_days",  pd.Series([])))
            )
        except Exception:
            pass

    # Build actual lookup: (site, weekstart_str) → {metric: value}
    act_lookup: dict[tuple, dict] = {}
    for _, row in df_hist.iterrows():
        k = (row["SiteName"], row["weekstart"].strftime("%Y-%m-%d"))
        act_lookup[k] = {m: row.get(m) for m in METRICS}

    def _lookup_actual(site: str, target_ts: pd.Timestamp):
        """Nearest actual within ±6 days."""
        best, best_diff = None, timedelta(days=7)
        for offset in range(-6, 7):
            candidate = (target_ts + timedelta(days=offset)).strftime("%Y-%m-%d")
            row = act_lookup.get((site, candidate))
            if row:
                diff = timedelta(days=abs(offset))
                if diff < best_diff:
                    best, best_diff = row, diff
                if best_diff == timedelta(0):
                    break  # exact match — can't do better
        return best

    # Pre-group by site once to avoid O(sites × snap_dates) DataFrame scans
    site_groups   = {site: grp for site, grp in df_hist.groupby("SiteName")}
    site_min_date = df_hist.groupby("SiteName")["weekstart"].min()

    new_snaps: list[dict]   = []
    new_actuals: list[dict] = []
    sites_processed: set    = set()

    for snap_ts in sampled:
        snap_date_str = snap_ts.strftime("%Y-%m-%d")
        sites = [s for s, min_d in site_min_date.items() if min_d <= snap_ts]

        for site in sites:
            site_rows = site_groups[site]
            region    = region_map.get(site, "")

            for metric in METRICS:
                if metric not in site_rows.columns:
                    continue
                reg = _regression_for_site(site_rows, metric, as_of=snap_ts)
                if not reg:
                    continue

                sites_processed.add(site)

                for horizon in HORIZONS:
                    key = (snap_date_str, site, metric, str(horizon))
                    projected    = reg["current_value"] + reg["slope"] * horizon
                    projected    = round(min(100.0, max(0.0, projected)), 3)
                    target_ts    = snap_ts + timedelta(days=horizon)
                    target_str   = target_ts.strftime("%Y-%m-%d")

                    new_snaps.append({
                        "snapshot_date":     snap_date_str,
                        "site":              site,
                        "region":            region,
                        "horizon_days":      horizon,
                        "target_date":       target_str,
                        "metric":            metric,
                        "current_value":     round(reg["current_value"], 3),
                        "projected_value":   projected,
                        "slope_pct_per_day": round(reg["slope"], 5),
                        "r2":                reg["r2"],
                        "data_source":       "backfill",
                    })

                    if key in existing_keys:
                        continue

                    actual_row = _lookup_actual(site, target_ts)
                    if actual_row is None:
                        continue
                    actual_val = actual_row.get(metric)
                    if actual_val is None or pd.isna(actual_val):
                        continue
                    actual_val = float(actual_val)

                    error     = round(actual_val - projected, 3)
                    abs_error = round(abs(error), 3)
                    pct_error = round(error / projected * 100, 2) if abs(projected) >= 0.5 else None

                    new_actuals.append({
                        "snapshot_date":     snap_date_str,
                        "site":              site,
                        "region":            region,
                        "horizon_days":      horizon,
                        "target_date":       target_str,
                        "metric":            metric,
                        "current_value":     round(reg["current_value"], 3),
                        "projected_value":   projected,
                        "actual_value":      round(actual_val, 3),
                        "error":             error,
                        "abs_error":         abs_error,
                        "pct_error":         pct_error,
                        "slope_pct_per_day": round(reg["slope"], 5),
                        "r2":                reg["r2"],
                        "reconciled_date":   today.isoformat(),
                        "data_source":       "backfill",
                    })

    if new_snaps:
        df_snaps = pd.DataFrame(new_snaps, columns=SNAPSHOT_COLS)
        _upsert_sheet(ACCURACY_FILE, "snapshots", df_snaps,
                      key_cols=["snapshot_date", "site", "metric", "horizon_days"])

    if new_actuals:
        # Load existing actuals, merge, rebuild summary
        try:
            df_existing_actuals = pd.read_excel(ACCURACY_FILE, sheet_name="actuals", dtype=str)
        except Exception:
            df_existing_actuals = pd.DataFrame(columns=ACTUAL_COLS)

        df_new_actuals  = pd.DataFrame(new_actuals, columns=ACTUAL_COLS)
        df_all_actuals  = pd.concat([df_existing_actuals, df_new_actuals], ignore_index=True)
        # De-duplicate by key (keep last = newer backfill run wins)
        df_all_actuals  = df_all_actuals.drop_duplicates(
            subset=["snapshot_date", "site", "metric", "horizon_days"], keep="last"
        )
        _upsert_sheet(ACCURACY_FILE, "actuals", df_all_actuals, key_cols=None, replace=True)
        _rebuild_summary(df_all_actuals)

    logger.info(
        "backfill_accuracy: %d snapshot rows, %d actuals written across %d sites (%d weeks back)",
        len(new_snaps), len(new_actuals), len(sites_processed), weeks_back,
    )
    return {
        "snapshots_written": len(new_snaps),
        "actuals_written":   len(new_actuals),
        "sites":             len(sites_processed),
        "weeks_back":        weeks_back,
        "snapshot_dates":    len(sampled),
    }


# ─────────────────────────────────────────────────────────────────────────────
# SUMMARY SHEET
# ─────────────────────────────────────────────────────────────────────────────

def _rebuild_summary(df_actuals: pd.DataFrame):
    """Rebuild the summary sheet: MAE / RMSE / Bias per site × metric × horizon."""
    if df_actuals.empty:
        return

    df = df_actuals.copy()
    for col in ["abs_error", "error", "projected_value", "actual_value", "horizon_days"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    summary = (
        df.groupby(["site", "region", "metric", "horizon_days"])
        .agg(
            n_obs          =("abs_error",       "count"),
            mae            =("abs_error",       "mean"),
            rmse           =("error",           lambda x: round(np.sqrt((x**2).mean()), 3)),
            bias           =("error",           "mean"),   # +ve = under-forecast
            mean_projected =("projected_value", "mean"),
            mean_actual    =("actual_value",    "mean"),
        )
        .round(3)
        .reset_index()
    )
    summary["mae"]  = summary["mae"].round(3)
    summary["bias"] = summary["bias"].round(3)
    summary["metric_label"] = summary["metric"].map(METRIC_LABELS)

    _upsert_sheet(ACCURACY_FILE, "summary", summary, key_cols=None, replace=True)
    logger.info("forecast_accuracy: summary rebuilt (%d rows)", len(summary))


# ─────────────────────────────────────────────────────────────────────────────
# EXCEL UPSERT
# ─────────────────────────────────────────────────────────────────────────────

def _upsert_sheet(
    path: Path,
    sheet_name: str,
    df_new: pd.DataFrame,
    key_cols: list | None,
    replace: bool = False,
):
    """
    Write df_new to sheet_name in accuracy.xlsx.
    If replace=True, overwrites the entire sheet.
    If key_cols given, deduplicates: existing rows with same keys as df_new are dropped first.
    Creates the file with formatted headers if it doesn't exist.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    # Load or create
    if path.exists():
        try:
            wb = load_workbook(path)
        except Exception:
            wb = Workbook()
            if "Sheet" in wb.sheetnames:
                del wb["Sheet"]
    else:
        wb = Workbook()
        if "Sheet" in wb.sheetnames:
            del wb["Sheet"]

    # Read existing sheet data
    if sheet_name in wb.sheetnames and not replace:
        ws_existing = wb[sheet_name]
        data = ws_existing.values
        headers = next(data, None)
        if headers:
            # Filter out template annotation rows (first cell starts with "←")
            clean_data = [r for r in data if r[0] is None or not str(r[0]).startswith("←")]
            df_existing = pd.DataFrame(clean_data, columns=headers)
        else:
            df_existing = pd.DataFrame()

        if key_cols and not df_existing.empty:
            # Drop rows whose keys overlap with df_new
            for c in key_cols:
                if c not in df_existing.columns:
                    df_existing[c] = None
            new_keys = set(zip(*[df_new[c].astype(str) for c in key_cols]))
            existing_key_series = df_existing[key_cols].astype(str).apply(tuple, axis=1)
            df_existing = df_existing[~existing_key_series.isin(new_keys)]

        df_final = pd.concat([df_existing, df_new], ignore_index=True)
    else:
        df_final = df_new.copy()

    # Write sheet
    if sheet_name in wb.sheetnames:
        del wb[sheet_name]
    ws = wb.create_sheet(sheet_name)

    # Header row
    header_fill = PatternFill("solid", start_color="1E3A5F")
    header_font = Font(bold=True, color="FFFFFF", name="Arial", size=9)
    for col_idx, col_name in enumerate(df_final.columns, 1):
        cell = ws.cell(row=1, column=col_idx, value=col_name)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    # Data rows
    data_font = Font(name="Arial", size=9)
    for row_idx, row in enumerate(df_final.itertuples(index=False), 2):
        for col_idx, value in enumerate(row, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.font = data_font
            # Colour-code error column: red = over-forecast, green = under
            col_name = df_final.columns[col_idx - 1]
            if col_name == "error" and isinstance(value, (int, float)):
                if value > 1:
                    cell.font = Font(name="Arial", size=9, color="1a7a4a")  # green: actual higher
                elif value < -1:
                    cell.font = Font(name="Arial", size=9, color="c0392b")  # red: actual lower

    # Column widths
    for col_idx, col_name in enumerate(df_final.columns, 1):
        max_len = max(len(str(col_name)), 10)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 2, 28)

    # Freeze header row
    ws.freeze_panes = "A2"

    # Save atomically: wb already holds all sheet data in memory, so writing
    # directly to a temp path (then renaming) is sufficient — no pre-copy needed.
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=path.parent)
    tmp.close()
    wb.save(tmp.name)
    shutil.move(tmp.name, path)