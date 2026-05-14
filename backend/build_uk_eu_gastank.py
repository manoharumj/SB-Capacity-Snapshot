"""
build_uk_eu_gastank.py
──────────────────────
Builds data/gastank.xlsx — a per-site, per-week capacity ("gas tank")
projection across all active fulfillment centers with merchant-level
attribution and prior-year-derived seasonality (inbound ramp + outbound
BF/CM peak).

Default: all regions. Set TARGET_REGIONS = {"UK","Europe"} (or any subset)
at the top of this file to scope to a region — output filename auto-switches
to data/<slug>_gastank.xlsx in that case.

Horizon: 35 weeks (extends past forecast_ts' 26-week horizon to cover
Black Friday / Cyber Monday outbound peak).

Formula per (site, week):
    end_cube = start_cube + inbound_total + pipeline - outbound_total

Multiplier construction (both inbound and outbound):
    seasonal_idx[fc][month] — same-calendar-month avg / 12-mo avg
    recency_idx[fc]         — trailing-RECENCY_MONTHS avg / 12-mo avg
    blended_mult            — SEASONALITY_WEIGHT × seasonal + RECENCY_WEIGHT × recency
    Both indices are cube-units-invariant (ratios). Tunable at file top.

Inbound side:
    wro_scheduled         — open WROs from inbound_wro.sql (cube)
    inbound_baseline      — per-site avg weekly wro across first 13 weeks
                            where wro > 0 (current run-rate, cube-native)
    seasonal_inbound      — inbound_baseline × in_blended_mult
    wro_seasonal_imputed  — max(0, seasonal_inbound − wro_scheduled)
    organic_fallback      — used only when both above are 0; floored at 0
    inbound_used          — wro_scheduled + wro_seasonal_imputed (or organic)

Outbound side:
    outbound_base         — unit_forecast × cube_per_unit (forecast_ts);
                            past unit_forecast horizon, trailing-4-wk mean
    outbound_peak_uplift  — outbound_base × max(out_blended_mult − 1, 0)
    outbound_total        — outbound_base + outbound_peak_uplift

Pipeline (unchanged):
    Ticket + SF opportunity arrivals, deduped vs WRO at (site, UserId) level.

Run:
    # server must be running on :8000
    python -m backend.build_uk_eu_gastank
"""
from __future__ import annotations

import json
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

API_BASE = "http://127.0.0.1:8000"
# Set to a set like {"UK", "Europe"} to scope the build; None = all regions.
# Output filename auto-switches: None → gastank.xlsx; {"UK","Europe"} → uk_eu_gastank.xlsx.
TARGET_REGIONS: set[str] | None = None
ROOT = Path(__file__).resolve().parent.parent
FALLBACK_XLSX = ROOT / "data" / "fallback.xlsx"


def _output_path(regions: set[str] | None) -> Path:
    if regions is None or len(regions) == 0:
        return ROOT / "data" / "gastank.xlsx"
    slug = "_".join(sorted(r.lower().replace(" ", "") for r in regions))
    return ROOT / "data" / f"{slug}_gastank.xlsx"


OUTPUT_PATH = _output_path(TARGET_REGIONS)


def _region_match(region: str) -> bool:
    """True if the region passes the TARGET_REGIONS filter (None = match all)."""
    if TARGET_REGIONS is None or len(TARGET_REGIONS) == 0:
        return True
    return (region or "").strip() in TARGET_REGIONS


HORIZON_WEEKS = 52   # full year — covers BF/CM (~wk 30) AND Q1 occupancy peak (~wk 44-48)

# ── Seasonality / recency blend weights ──────────────────────────────────────
# Each per-(FC, calendar_month) multiplier is the weighted average of:
#   seasonal_idx — that calendar month's units / 12-mo avg (prior-year same-
#                  month signal — "Nov was historically 1.2× the avg")
#   recency_idx  — last RECENCY_MONTHS units / 12-mo avg (current-trend
#                  signal — "last 3 months have been 0.85× the avg, things
#                  have shifted")
# Final multiplier = SEASONALITY_WEIGHT × seasonal_idx + RECENCY_WEIGHT × recency_idx
# Weights must sum to 1.0. Defaults favor seasonality but lean some weight on
# recent trend so we don't blindly forecast a peak that isn't materializing.
SEASONALITY_WEIGHT = 0.70
RECENCY_WEIGHT = 0.30
RECENCY_MONTHS = 3


def _snap_to_sunday(d: date) -> date:
    """Snap a date back to its containing Sunday (week start used by forecast_ts)."""
    return d - timedelta(days=(d.weekday() + 1) % 7)


def _fetch_json(path: str, timeout: int = 300) -> dict[str, Any]:
    with urllib.request.urlopen(f"{API_BASE}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _compute_cube_per_unit_by_fc() -> dict[int, float]:
    """Per-FC reachable_cube_per_unit from the latest historical row. Used to
    convert hist_inbound (units) and trailing outbound (units) → cube for the
    seasonality math."""
    out: dict[int, float] = {}
    try:
        h = pd.read_excel(FALLBACK_XLSX, sheet_name="historical")
    except Exception as e:
        print(f"WARN: cannot read historical for cpu lookup: {e}", file=sys.stderr)
        return out
    if h.empty:
        return out
    h["weekstart"] = pd.to_datetime(h.get("weekstart"), errors="coerce")
    if "Reachable_cube_stored" not in h.columns or "Reachable_units_stored" not in h.columns:
        return out
    # Use last 60 days of data, sum cube and units per site, derive ratio
    cutoff = pd.Timestamp.now() - pd.Timedelta(days=60)
    h2 = h[h["weekstart"] >= cutoff].copy()
    if h2.empty:
        h2 = h
    cube = pd.to_numeric(h2["Reachable_cube_stored"], errors="coerce").fillna(0)
    units = pd.to_numeric(h2["Reachable_units_stored"], errors="coerce").fillna(0)
    h2 = h2.assign(_cube=cube, _units=units)
    site_to_fc: dict[str, int] = {}
    # Try to map SiteName → FC_Id via universe sheet
    try:
        u = pd.read_excel(FALLBACK_XLSX, sheet_name="universe")
        for _, ur in u.iterrows():
            sn = str(ur.get("SiteName") or "").strip()
            fc = ur.get("FulfillmentCenterId")
            try:
                site_to_fc[sn] = int(float(fc)) if pd.notna(fc) else 0
            except (ValueError, TypeError):
                continue
    except Exception:
        pass
    grp = h2.groupby("SiteName")[["_cube", "_units"]].sum()
    for sn, row in grp.iterrows():
        if row["_units"] <= 0:
            continue
        cpu = float(row["_cube"]) / float(row["_units"])
        fc_id = site_to_fc.get(str(sn).strip())
        if fc_id:
            out[fc_id] = cpu
    return out


def _compute_seasonal_multipliers(
    rows: list[dict[str, Any]],
    units_col: str,
) -> tuple[dict[int, dict[int, float]], dict[int, dict[int, float]], dict[int, float]]:
    """Per FC, decompose into seasonality and recency indices and a blended
    multiplier. Returns three dicts:

      seasonal_idx[fc][month] — same-calendar-month avg / 12-mo avg
      blended_mult[fc][month] — SEASONALITY_WEIGHT × seasonal + RECENCY_WEIGHT × recency
      recency_idx[fc]         — trailing-RECENCY_MONTHS-month avg / 12-mo avg
                                (single value per FC — the same recent-trend
                                signal applies to all forecast months)

    Missing data → 1.0 (neutral). Empty FC → omitted from dicts (lookup
    defaults to 1.0 in the gas-tank loop).
    """
    if not rows:
        return {}, {}, {}
    df = pd.DataFrame(rows)
    if df.empty or units_col not in df.columns:
        return {}, {}, {}
    df["MonthStart"] = pd.to_datetime(df["MonthStart"], errors="coerce")
    df = df.dropna(subset=["MonthStart"])
    df["FC"] = pd.to_numeric(df["FulfillmentCenterId"], errors="coerce")
    df = df.dropna(subset=["FC"])
    df["FC"] = df["FC"].astype(int)
    df["units"] = pd.to_numeric(df[units_col], errors="coerce").fillna(0)
    # Sum across UserIds → per (FC, MonthStart)
    g = df.groupby(["FC", "MonthStart"], as_index=False)["units"].sum()
    g["month"] = g["MonthStart"].dt.month
    g = g.sort_values(["FC", "MonthStart"])

    seasonal_out: dict[int, dict[int, float]] = {}
    recency_out: dict[int, float] = {}
    blended_out: dict[int, dict[int, float]] = {}

    for fc, sub in g.groupby("FC"):
        avg = sub["units"].mean()
        if avg <= 0:
            continue
        # Seasonality index: same-calendar-month avg / 12-mo avg
        per_month = sub.groupby("month")["units"].mean()
        seasonal = {int(m): float(v / avg) for m, v in per_month.items()}
        seasonal_out[int(fc)] = seasonal
        # Recency index: trailing N months / 12-mo avg
        trailing = sub.tail(RECENCY_MONTHS)
        recency = float(trailing["units"].mean() / avg) if len(trailing) > 0 else 1.0
        recency_out[int(fc)] = recency
        # Blended per month
        blended_out[int(fc)] = {
            m: SEASONALITY_WEIGHT * s + RECENCY_WEIGHT * recency
            for m, s in seasonal.items()
        }
    return seasonal_out, blended_out, recency_out


def _compute_pipeline_per_site_week(
    fts: dict[str, Any],
    include_stale: bool,
) -> dict[str, dict[str, float]]:
    """Per (site, week_str) → pipeline cube. Re-derives from merchant_pipeline
    sheet directly (bypassing forecast_ts) so we can flip the Stale filter.

    forecast_ts excludes pipeline_freshness=Stale rows on the assumption they're
    already live (would double-count occupied_now). For sales accountability,
    we want a view that includes them — the gap between with-stale and
    without-stale is what hasn't materialized yet.

    Mirrors forecast_ts dedup: drops pipeline rows whose (site, UserId) has a
    future WRO at the same site (counted in WRO deltas already).

    Stale rows have arrival dates in the past — snapped to current week to
    appear as overdue inbound (matching the SQL CASE in inbound_wro.sql).
    """
    out: dict[str, dict[str, float]] = {}
    if not FALLBACK_XLSX.exists():
        return out
    try:
        df_p = pd.read_excel(FALLBACK_XLSX, sheet_name="merchant_pipeline")
    except Exception as e:
        print(f"WARN: cannot read merchant_pipeline: {e}", file=sys.stderr)
        return out

    df_p["EstimatedCube"] = pd.to_numeric(df_p.get("EstimatedCube", 0), errors="coerce").fillna(0)
    df_p["PEs"] = pd.to_numeric(df_p.get("PEs", 0), errors="coerce").fillna(0)
    df_p["FulfillmentCenterId"] = pd.to_numeric(df_p.get("FulfillmentCenterId", 0), errors="coerce").fillna(0)
    df_p["expected_arrival"] = pd.to_datetime(df_p.get("expected_arrival"), errors="coerce")
    df_p["UserId"] = pd.to_numeric(df_p.get("UserId", 0), errors="coerce")

    # Build (site, UserId) WRO dedup set
    sites = fts.get("sites", {})
    weeks_str = fts.get("weeks", [])
    today = date.today()
    this_sunday = _snap_to_sunday(today)
    week_set = set(weeks_str)

    # FC → site name map (mirrors forecast_ts)
    fc_to_site: dict[str, str] = {}
    site_map: set[str] = set()
    for sn, s in sites.items():
        site_map.add(sn)
        fc_id = s.get("fc_id")
        if fc_id is not None:
            try:
                fc_to_site[str(int(float(fc_id)))] = sn
            except (ValueError, TypeError):
                pass

    # Build dedup set from inbound_wro
    wro_pairs: set[tuple[str, str]] = set()
    try:
        wro = pd.read_excel(FALLBACK_XLSX, sheet_name="inbound_wro")
        wro["Date"] = pd.to_datetime(wro.get("Date"), errors="coerce")
        wro["UserId"] = pd.to_numeric(wro.get("UserId"), errors="coerce")
        wro["site_clean"] = wro.get("SiteName", "").astype(str).str.strip()
        for _, r in wro.iterrows():
            sn = r["site_clean"]
            dt = r["Date"].date() if pd.notna(r["Date"]) else None
            uid = r.get("UserId")
            if not sn or dt is None or dt < today or pd.isna(uid):
                continue
            wro_pairs.add((sn, str(int(float(uid)))))
    except Exception:
        pass

    for _, row in df_p.iterrows():
        freshness = str(row.get("pipeline_freshness") or "Unknown")
        if freshness == "Stale" and not include_stale:
            continue
        # Resolve site
        sn = str(row.get("SiteName") or "").strip()
        if not sn or sn not in site_map:
            fc_key = str(int(row["FulfillmentCenterId"])) if row["FulfillmentCenterId"] > 0 else None
            sn = fc_to_site.get(fc_key, "") if fc_key else ""
        if not sn or sn not in site_map:
            continue
        # Dedup against future WRO at (site, UserId)
        uid_raw = row.get("UserId")
        if pd.notna(uid_raw):
            try:
                uid_str = str(int(float(uid_raw)))
                if (sn, uid_str) in wro_pairs:
                    continue
            except (ValueError, TypeError):
                pass
        # Determine bucket week
        arr = row["expected_arrival"]
        if pd.isna(arr):
            if freshness != "Future":
                continue
            arr_date = this_sunday
        else:
            arr_date = arr.date()
        if arr_date < this_sunday:
            arr_date = this_sunday   # snap overdue to current week
        wk = _snap_to_sunday(arr_date).isoformat()
        if wk not in week_set:
            continue
        # Cube: prefer EstimatedCube, fall back to PEs × 60
        cube = float(row["EstimatedCube"]) if row["EstimatedCube"] > 0 else float(row["PEs"]) * 60.0
        if cube <= 0:
            continue
        out.setdefault(sn, {})
        out[sn][wk] = out[sn].get(wk, 0.0) + cube
    return out


def _compute_anchor_util_path(fts: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Per (site, forecast_week_str) → prior-year same-week util%.

    For each forecast week, snap to prior-year same-week (W − 365 days, then
    re-snap to nearest historical Sunday weekstart). util% = product_cube /
    total_cube_capacity at that historical row. Returned in 0-100 scale.

    Sites with no prior-year data return an empty dict — caller falls back to
    flow-based projection.
    """
    out: dict[str, dict[str, float]] = {}
    try:
        h = pd.read_excel(FALLBACK_XLSX, sheet_name="historical")
    except Exception as e:
        print(f"WARN: cannot read historical for anchor path: {e}", file=sys.stderr)
        return out
    # Use Total_cube_capacity_occupied (Loc Cube Util numerator — same metric
    # as the dashboard) when available; fall back to Product_cube_stored.
    occ_col = "Total_cube_capacity_occupied" if "Total_cube_capacity_occupied" in h.columns else "Product_cube_stored"
    if h.empty or occ_col not in h.columns or "Total_cube_capacity" not in h.columns:
        return out

    h["weekstart"] = pd.to_datetime(h.get("weekstart"), errors="coerce")
    h = h.dropna(subset=["weekstart"]).copy()
    h["pcs"] = pd.to_numeric(h[occ_col], errors="coerce").fillna(0)
    h["cap"] = pd.to_numeric(h["Total_cube_capacity"], errors="coerce").fillna(0)
    # Sum across TypeIds → one row per (site, weekstart)
    wk = h.groupby(["SiteName", "weekstart"], as_index=False)[["pcs", "cap"]].sum()
    wk = wk[wk["cap"] > 0]
    wk["util"] = (wk["pcs"] / wk["cap"]) * 100.0
    wk = wk.sort_values(["SiteName", "weekstart"])

    weeks_str = fts.get("weeks", [])
    sites = fts.get("sites", {})
    today = date.today()
    base_weeks = list(weeks_str) + [
        (datetime.strptime(weeks_str[-1], "%Y-%m-%d").date() + timedelta(weeks=i)).isoformat()
        for i in range(1, HORIZON_WEEKS - len(weeks_str) + 1)
    ] if weeks_str else []

    for sn in sites.keys():
        sub = wk[wk["SiteName"] == sn]
        if sub.empty:
            continue
        # Build a sorted list of (timestamp, util) for nearest-neighbor lookup
        ts = sub["weekstart"].values
        utils = sub["util"].values
        path: dict[str, float] = {}
        for w in base_weeks[:HORIZON_WEEKS]:
            target_dt = datetime.strptime(w, "%Y-%m-%d").date() - timedelta(days=365)
            target_ts = pd.Timestamp(target_dt)
            # Find the closest historical weekstart within ±14 days
            diffs = abs(ts - target_ts.to_datetime64())
            idx = diffs.argmin()
            if pd.Timedelta(diffs[idx]).days <= 14:
                path[w] = float(utils[idx])
        if path:
            out[sn] = path
    return out


def _compute_inbound_baseline_per_site(fts: dict[str, Any]) -> dict[str, float]:
    """Per site, average WEEKLY inbound cube derived from a cube-conservation
    identity over the trailing 12 months:

        gross_inbound_cube = Δ(Product_cube_stored) + outbound_cube

    Where Δ(Product_cube_stored) is the YoY change from `historical` and
    outbound_cube comes from the trailing-4-week mean of forecast_ts'
    outbound (which we already trust — it's unit_forecast × cube_per_unit).

    Falls back to first-13-weeks-wro_scheduled mean when historical data is
    missing for the site. This anchors the baseline in the rate at which
    cube has actually been arriving across the past year — not in a sparsely-
    populated forward WRO schedule.
    """
    out: dict[str, float] = {}
    sites = fts.get("sites", {})

    # Trailing-4-week outbound from forecast_ts as the cube outflow rate
    out_by_site: dict[str, float] = {}
    for sn, s in sites.items():
        deltas = s.get("deltas", []) or []
        last4 = deltas[:4]
        vals = [float(d.get("outbound") or 0) for d in last4]
        out_by_site[sn] = sum(vals) / max(len(vals), 1) if vals else 0.0

    # Historical product_cube growth rate per site
    cube_growth_by_site: dict[str, float] = {}
    try:
        h = pd.read_excel(FALLBACK_XLSX, sheet_name="historical")
        h["weekstart"] = pd.to_datetime(h.get("weekstart"), errors="coerce")
        h = h.dropna(subset=["weekstart"])
        if "Product_cube_stored" in h.columns:
            h["pcs"] = pd.to_numeric(h["Product_cube_stored"], errors="coerce").fillna(0)
            # Per (site, weekstart) — sum across TypeId rows (some sheets split per type)
            wk = h.groupby(["SiteName", "weekstart"], as_index=False)["pcs"].sum()
            wk = wk.sort_values(["SiteName", "weekstart"])
            now = pd.Timestamp.now().normalize()
            year_ago = now - pd.Timedelta(days=365)
            for sn, sub in wk.groupby("SiteName"):
                sub = sub.sort_values("weekstart")
                # Latest cube
                latest = sub[sub["weekstart"] <= now].tail(1)
                base = sub[sub["weekstart"] <= year_ago].tail(1)
                if not latest.empty and not base.empty:
                    delta = float(latest["pcs"].iloc[0] - base["pcs"].iloc[0])
                    # Convert annual delta → weekly rate
                    cube_growth_by_site[str(sn).strip()] = delta / 52.0
    except Exception as e:
        print(f"WARN: historical Δcube derivation failed: {e}", file=sys.stderr)

    # Combine: inbound_baseline = weekly outbound + weekly Δ(cube)
    for sn, s in sites.items():
        outflow = out_by_site.get(sn, 0.0)
        growth = cube_growth_by_site.get(sn.strip(), None)
        if growth is not None:
            out[sn] = max(outflow + growth, 0.0)
        else:
            # Fallback to forecast_ts wro_scheduled avg (old method)
            deltas = s.get("deltas", []) or []
            first_window = deltas[:13]
            wro_vals = [float(d.get("wro") or 0) for d in first_window if (d.get("wro") or 0) > 0]
            out[sn] = sum(wro_vals) / len(wro_vals) if wro_vals else 0.0
    return out


def fetch_forecast_ts() -> dict[str, Any]:
    """Pull /api/forecast-ts from the running uvicorn instance."""
    return _fetch_json("/api/forecast-ts", timeout=300)


def fetch_seasonality() -> dict[str, Any]:
    """Pull /api/hist-seasonality (12-month inbound + outbound by FC × month)."""
    try:
        return _fetch_json("/api/hist-seasonality", timeout=600)
    except Exception as e:
        print(f"WARN: hist-seasonality fetch failed ({e}); proceeding without seasonality", file=sys.stderr)
        return {"outbound": [], "inbound": [], "rows": {"outbound": 0, "inbound": 0}, "source": "unavailable"}


def _extend_weeks(weeks_str: list[str], target_count: int) -> list[str]:
    """Extend the forecast_ts week list to `target_count` weeks (Sunday-aligned).
    Returns the full week list including any synthesized weeks past the original."""
    if len(weeks_str) >= target_count:
        return weeks_str[:target_count]
    last = datetime.strptime(weeks_str[-1], "%Y-%m-%d").date() if weeks_str else _snap_to_sunday(date.today())
    extra = []
    for i in range(1, target_count - len(weeks_str) + 1):
        extra.append((last + timedelta(weeks=i)).isoformat())
    return weeks_str + extra


def build_site_week_rows(
    fts: dict[str, Any],
    seasonality: dict[str, Any],
) -> list[dict[str, Any]]:
    """One row per (site, week) over the extended HORIZON_WEEKS horizon.

    Inbound side:
      wro_scheduled        from forecast_ts.deltas[wk].wro
      seasonal_inbound     from hist_inbound × cpu_by_fc / 4.33
      wro_seasonal_imputed = max(0, seasonal_inbound − wro_scheduled)
      inbound_used         = wro_scheduled + wro_seasonal_imputed
                             (or organic floored at 0 if both above are 0)

    Outbound side:
      outbound_base        from forecast_ts.deltas[wk].outbound (or
                           trailing-4-wk mean past unit_forecast horizon)
      seasonal_multiplier  from hist_outbound (per FC, per calendar month)
      outbound_peak_uplift = outbound_base × max(multiplier − 1, 0)
      outbound_total       = outbound_base + outbound_peak_uplift
    """
    rows: list[dict[str, Any]] = []
    base_weeks: list[str] = fts.get("weeks", [])
    weeks: list[str] = _extend_weeks(base_weeks, HORIZON_WEEKS)
    base_week_set = set(base_weeks)
    sites: dict[str, Any] = fts.get("sites", {})

    out_seasonal, out_blended, out_recency = _compute_seasonal_multipliers(
        seasonality.get("outbound", []), "Outbound_Units")
    in_seasonal, in_blended, in_recency = _compute_seasonal_multipliers(
        seasonality.get("inbound", []), "Inbound_Units")
    inbound_baseline_by_site = _compute_inbound_baseline_per_site(fts)
    anchor_path = _compute_anchor_util_path(fts)
    pipeline_active = _compute_pipeline_per_site_week(fts, include_stale=False)
    pipeline_stress = _compute_pipeline_per_site_week(fts, include_stale=True)

    for site_name, s in sites.items():
        region = (s.get("region") or "").strip()
        if not _region_match(region):
            continue
        total_cube = float(s.get("total_cube") or 0)
        starting_cube = float(s.get("occupied_now") or 0)
        # Two parallel flow runners — active-only and with-stale pipeline
        running_active = starting_cube
        running_stress = starting_cube
        running = starting_cube   # primary projection (relative anchor)
        deltas_by_wk = {d["w"]: d for d in s.get("deltas", [])}
        try:
            fc_id = int(float(s.get("fc_id"))) if s.get("fc_id") is not None else None
        except (ValueError, TypeError):
            fc_id = None
        site_pipe_active = pipeline_active.get(site_name, {})
        site_pipe_stress = pipeline_stress.get(site_name, {})

        # Pre-compute trailing-4-week outbound mean from the last 4 weeks of
        # forecast_ts data — used to extrapolate outbound past the horizon.
        last_4 = base_weeks[-4:] if len(base_weeks) >= 4 else base_weeks
        trail_outs = [float(deltas_by_wk.get(w, {}).get("outbound") or 0) for w in last_4]
        trailing_outbound = sum(trail_outs) / len(trail_outs) if trail_outs else 0.0

        organic_baseline = 0.0
        if base_weeks:
            organic_baseline = float(deltas_by_wk.get(base_weeks[0], {}).get("organic") or 0)

        for idx, wk in enumerate(weeks):
            d = deltas_by_wk.get(wk, {})
            wk_date = datetime.strptime(wk, "%Y-%m-%d").date()
            wk_month = wk_date.month
            in_extension = wk not in base_week_set

            wro_sched = float(d.get("wro") or 0)
            pipeline_active_wk = float(site_pipe_active.get(wk, 0.0))
            pipeline_stress_wk = float(site_pipe_stress.get(wk, 0.0))
            # For anchor-mode "pipeline" column shown in output, default to active
            pipeline = pipeline_active_wk
            organic = float(d.get("organic") or organic_baseline)

            # ── Outbound: base + peak uplift ──────────────────────────────
            if in_extension:
                outbound_base = trailing_outbound
            else:
                outbound_base = float(d.get("outbound") or 0)
            out_seasonal_idx = 1.0
            out_blended_mult = 1.0
            out_recency_idx = 1.0
            if fc_id is not None:
                if fc_id in out_seasonal:
                    out_seasonal_idx = out_seasonal[fc_id].get(wk_month, 1.0)
                if fc_id in out_blended:
                    out_blended_mult = out_blended[fc_id].get(wk_month, 1.0)
                if fc_id in out_recency:
                    out_recency_idx = out_recency[fc_id]
            outbound_peak_uplift = max(outbound_base * (out_blended_mult - 1.0), 0.0)
            outbound_total = outbound_base + outbound_peak_uplift

            # ── Inbound: scheduled + seasonal imputed (else organic) ─────
            # Multiplier-only model: per-FC monthly index from hist_inbound
            # (unit-invariant ratio), applied to the site's own current
            # weekly WRO baseline (cube-native — no unit conversion).
            in_seasonal_idx = 1.0
            in_blended_mult = 1.0
            in_recency_idx = 1.0
            if fc_id is not None:
                if fc_id in in_seasonal:
                    in_seasonal_idx = in_seasonal[fc_id].get(wk_month, 1.0)
                if fc_id in in_blended:
                    in_blended_mult = in_blended[fc_id].get(wk_month, 1.0)
                if fc_id in in_recency:
                    in_recency_idx = in_recency[fc_id]
            inbound_baseline = inbound_baseline_by_site.get(site_name, 0.0)
            seasonal_inbound = inbound_baseline * in_blended_mult
            wro_seasonal_imputed = max(0.0, seasonal_inbound - wro_sched)

            if wro_sched + wro_seasonal_imputed > 0:
                inbound_used = wro_sched + wro_seasonal_imputed
                inbound_source = "wro_scheduled" if wro_sched > 0 and wro_seasonal_imputed == 0 else (
                    "seasonal_imputed" if wro_sched == 0 else "wro_plus_seasonal"
                )
            else:
                inbound_used = max(organic, 0.0)
                inbound_source = "organic_fallback" if organic > 0 else "none"

            # ── Two flow projections + relative anchor ────────────────────
            # flow_active : today + cumsum(inbound + pipeline_ACTIVE - outbound)
            # flow_stress : today + cumsum(inbound + pipeline_WITH_STALE - outbound)
            # anchor      : today_util + (prior_anchor_W − prior_anchor_today),
            #               applied to total_cube. Captures last year's shape.
            #
            # util_pct_main = max(anchor, flow_active) — primary "what we expect"
            # util_pct_stress = max(anchor, flow_stress) — accountability case
            # gap = stress − main = how much sales-team stale pipeline
            #       inflates the projection.
            running_active = max(running_active + (inbound_used + pipeline_active_wk - outbound_total), 0.0)
            running_stress = max(running_stress + (inbound_used + pipeline_stress_wk - outbound_total), 0.0)
            flow_active_util = (running_active / total_cube * 100.0) if total_cube > 0 else 0
            flow_stress_util = (running_stress / total_cube * 100.0) if total_cube > 0 else 0

            site_anchor = anchor_path.get(site_name, {})
            anchor_util_w = site_anchor.get(wk)
            anchor_util_w0 = site_anchor.get(weeks[0]) if weeks else None
            today_util = (starting_cube / total_cube * 100.0) if total_cube > 0 else 0
            if anchor_util_w is not None and anchor_util_w0 is not None and total_cube > 0:
                shifted_util = max(today_util + (anchor_util_w - anchor_util_w0), 0.0)
                anchor_end_util = shifted_util
                projection_source = "anchor"
            else:
                anchor_end_util = None
                projection_source = "flow"

            # Hybrid: max of available views
            if anchor_end_util is not None:
                main_util = max(anchor_end_util, flow_active_util)
                stress_util = max(anchor_end_util, flow_stress_util)
            else:
                main_util = flow_active_util
                stress_util = flow_stress_util
            end = total_cube * main_util / 100.0   # primary running cube uses MAIN
            start = running
            net_change = end - start
            running = end
            # Diagnostic output util:
            util_pct_anchor = round(anchor_end_util, 2) if anchor_end_util is not None else None

            rows.append({
                "region": region,
                "site": site_name,
                "week_idx": idx,
                "week": wk,
                "total_cube": round(total_cube, 1),
                "start_cube": round(start, 1),
                # Inbound breakdown
                "wro_scheduled": round(wro_sched, 1),
                "inbound_baseline": round(inbound_baseline, 1),
                "in_seasonal_idx": round(in_seasonal_idx, 3),
                "in_recency_idx": round(in_recency_idx, 3),
                "in_blended_mult": round(in_blended_mult, 3),
                "seasonal_inbound": round(seasonal_inbound, 1),
                "wro_seasonal_imputed": round(wro_seasonal_imputed, 1),
                "organic_fallback": round(organic, 1),
                "inbound_used": round(inbound_used, 1),
                "inbound_source": inbound_source,
                "pipeline": round(pipeline, 1),
                # Outbound breakdown
                "outbound_base": round(outbound_base, 1),
                "out_seasonal_idx": round(out_seasonal_idx, 3),
                "out_recency_idx": round(out_recency_idx, 3),
                "out_blended_mult": round(out_blended_mult, 3),
                "outbound_peak_uplift": round(outbound_peak_uplift, 1),
                "outbound_total": round(outbound_total, 1),
                # Roll-up — three projections shown side by side
                "net_change": round(net_change, 1),
                "end_cube": round(end, 1),
                "util_pct": round(main_util, 2),                 # primary view (max of anchor / active flow)
                "util_pct_stress": round(stress_util, 2),         # with-stale view (sales accountability)
                "util_pct_anchor": util_pct_anchor,                # relative anchor only
                "util_pct_flow_active": round(flow_active_util, 2),
                "util_pct_flow_stress": round(flow_stress_util, 2),
                "accountability_gap_pp": round(stress_util - main_util, 2),
                "headroom_cube": round(max(total_cube - end, 0), 1),
                "anchor_util_pct": round(anchor_util_w, 2) if anchor_util_w is not None else None,
                "pipeline_active": round(pipeline_active_wk, 1),
                "pipeline_stale_only": round(pipeline_stress_wk - pipeline_active_wk, 1),
                "projection_source": projection_source,
                "merchant_count": len(d.get("merchants", []) or []),
                "horizon_extension": in_extension,
            })

    return rows


def _load_wro_merchants_for_target_sites(
    target_site_names: set[str],
    weeks_str: list[str],
) -> list[dict[str, Any]]:
    """Build per-merchant WRO contribution rows directly from fallback.xlsx.

    forecast_ts only attributes *pipeline* rows to merchants — WRO is collapsed
    to a per-week cube total. For live sites where most inbound comes from
    existing merchants topping up (e.g. MAN-1, where Fit Litter UK drives most
    of the WRO), that hides the actual contributors. We re-read the WRO sheet
    here and join UserId → CompanyName via merchant_dim.

    Mirrors forecast_ts WRO filtering: only future-dated rows (date >= today),
    skip year=9999 (no-ETA), bucket to Sunday week start, snap overdue rows to
    current week (matches the SQL CASE clause).
    """
    rows: list[dict[str, Any]] = []
    if not FALLBACK_XLSX.exists():
        return rows
    try:
        wro = pd.read_excel(FALLBACK_XLSX, sheet_name="inbound_wro")
    except Exception as e:
        print(f"WARN: could not read inbound_wro: {e}", file=sys.stderr)
        return rows

    if wro.empty:
        return rows

    # Date / cube prep — mirror forecast_ts coercions
    wro["Date"] = pd.to_datetime(wro.get("Date", pd.Series(dtype="object")), errors="coerce")
    wro["Inbound_Cube"] = pd.to_numeric(wro.get("Inbound_Cube", 0), errors="coerce").fillna(0)
    wro["Inbound_Units"] = pd.to_numeric(wro.get("Inbound_Units", 0), errors="coerce").fillna(0)
    wro["Inbound_SKUs"] = pd.to_numeric(wro.get("Inbound_SKUs", 0), errors="coerce").fillna(0)
    wro["UserId"] = pd.to_numeric(wro.get("UserId", 0), errors="coerce")

    today = date.today()
    week_set = set(weeks_str)
    this_sunday = _snap_to_sunday(today)

    # UserId → CompanyName via merchant_dim (best effort)
    name_map: dict[int, str] = {}
    try:
        md = pd.read_excel(FALLBACK_XLSX, sheet_name="merchant_dim")
        if "UserId" in md.columns and "CompanyName" in md.columns:
            md["UserId"] = pd.to_numeric(md["UserId"], errors="coerce")
            for _, mr in md.dropna(subset=["UserId"]).iterrows():
                name_map[int(mr["UserId"])] = str(mr.get("CompanyName") or "").strip()
    except Exception as e:
        print(f"WARN: could not read merchant_dim: {e}", file=sys.stderr)

    # Filter + bucket
    wro = wro.dropna(subset=["Date"])
    wro["site_clean"] = wro.get("SiteName", "").astype(str).str.strip()
    wro = wro[wro["site_clean"].isin(target_site_names)]
    wro = wro[wro["Inbound_Cube"] > 0]

    # Drop year=9999 (no-ETA) and past-dated rows that aren't snappable
    wro = wro[wro["Date"].dt.year < 9999]

    bucketed: dict = {}   # (site, wk, uid) -> {cube, units, skus, arrival_dates, rows}
    for _, r in wro.iterrows():
        sn = r["site_clean"]
        dt = r["Date"].date()
        # Only keep future-dated rows (>= today). Past WROs are already in occupied_now.
        if dt < today:
            continue
        # Snap overdue (which would be < today) is already filtered above; future ones go through
        wk = _snap_to_sunday(dt).isoformat()
        if wk not in week_set:
            continue
        uid_raw = r.get("UserId")
        try:
            uid = int(uid_raw) if pd.notna(uid_raw) else 0
        except (ValueError, TypeError):
            uid = 0
        key = (sn, wk, uid)
        b = bucketed.setdefault(key, {
            "cube": 0.0, "units": 0, "skus": 0, "arrival_dates": set(), "rows": 0,
        })
        b["cube"] += float(r["Inbound_Cube"])
        b["units"] += int(r["Inbound_Units"])
        b["skus"] += int(r["Inbound_SKUs"])
        b["arrival_dates"].add(dt.isoformat())
        b["rows"] += 1

    for (sn, wk, uid), b in bucketed.items():
        merchant = name_map.get(uid, f"UserId {uid}" if uid else "(unknown)")
        rows.append({
            "site": sn,
            "week": wk,
            "merchant": merchant,
            "user_id": uid or "",
            "source": "wro",
            "cube": round(b["cube"], 1),
            "pes": round(b["cube"] / 60.0, 1),
            "units": b["units"],
            "skus": b["skus"],
            "expected_arrival": min(b["arrival_dates"]) if b["arrival_dates"] else "",
            "stage": f"WRO ({b['rows']} row{'s' if b['rows'] != 1 else ''})",
            "overdue": False,
            "cube_estimated_from_pes": False,
        })
    return rows


def build_merchant_rows(fts: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per (site, week, merchant) — who's contributing each week.

    Combines pipeline arrivals (from forecast_ts) and WRO arrivals (re-derived
    from fallback.xlsx so we can attribute by UserId → CompanyName). No
    double-counting: forecast_ts already drops pipeline rows whose
    (site, UserId) has a future WRO at the same site.
    """
    rows: list[dict[str, Any]] = []
    sites: dict[str, Any] = fts.get("sites", {})
    weeks_str: list[str] = fts.get("weeks", [])

    target_site_names = {sn for sn, s in sites.items()
                          if _region_match((s.get("region") or "").strip())}
    site_to_region = {sn: (s.get("region") or "").strip() for sn, s in sites.items()}

    # Pipeline rows (already in forecast_ts)
    for site_name, s in sites.items():
        region = (s.get("region") or "").strip()
        if not _region_match(region):
            continue
        for d in s.get("deltas", []) or []:
            wk = d.get("w")
            for m in d.get("merchants", []) or []:
                rows.append({
                    "region": region,
                    "site": site_name,
                    "week": wk,
                    "merchant": m.get("company") or "",
                    "user_id": "",   # pipeline merchant rows from forecast_ts don't expose UserId
                    "source": "pipeline",
                    "cube": float(m.get("cube") or 0),
                    "pes": float(m.get("pes") or 0),
                    "units": 0,
                    "skus": int(m.get("skus") or 0),
                    "expected_arrival": m.get("arrival") or "",
                    "stage": m.get("stage") or "",
                    "overdue": bool(m.get("overdue") or False),
                    "cube_estimated_from_pes": bool(m.get("cube_est") or False),
                })

    # WRO rows (re-derived so we can show merchant names)
    for w in _load_wro_merchants_for_target_sites(target_site_names, weeks_str):
        w["region"] = site_to_region.get(w["site"], "")
        rows.append(w)

    rows.sort(key=lambda r: (r["region"], r["site"], r["week"], r["source"], -r["cube"]))
    return rows


def build_region_summary(site_week: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Capacity-weighted region rollup per week (sum cube / sum total)."""
    if not site_week:
        return []
    df = pd.DataFrame(site_week)
    g = df.groupby(["region", "week", "week_idx"], as_index=False).agg(
        total_cube=("total_cube", "sum"),
        end_cube=("end_cube", "sum"),
        wro_scheduled=("wro_scheduled", "sum"),
        seasonal_inbound=("seasonal_inbound", "sum"),
        wro_seasonal_imputed=("wro_seasonal_imputed", "sum"),
        inbound_used=("inbound_used", "sum"),
        pipeline_active=("pipeline_active", "sum"),
        pipeline_stale_only=("pipeline_stale_only", "sum"),
        outbound_base=("outbound_base", "sum"),
        outbound_peak_uplift=("outbound_peak_uplift", "sum"),
        outbound_total=("outbound_total", "sum"),
        net_change=("net_change", "sum"),
        site_count=("site", "nunique"),
    )
    g["util_pct"] = (g["end_cube"] / g["total_cube"] * 100).round(2)
    # Capacity-weighted stress util (region rollup of per-site stress projections)
    df_stress = df.copy()
    df_stress["stress_cube"] = df_stress["total_cube"] * df_stress["util_pct_stress"] / 100.0
    sg = df_stress.groupby(["region", "week_idx"], as_index=False).agg(
        stress_cube=("stress_cube", "sum"),
        total_cube_=("total_cube", "sum"),
    )
    sg["util_pct_stress"] = (sg["stress_cube"] / sg["total_cube_"] * 100).round(2)
    g = g.merge(sg[["region", "week_idx", "util_pct_stress"]], on=["region", "week_idx"], how="left")
    g["accountability_gap_pp"] = (g["util_pct_stress"] - g["util_pct"]).round(2)
    g["headroom_cube"] = (g["total_cube"] - g["end_cube"]).round(1)
    g = g.sort_values(["region", "week_idx"]).reset_index(drop=True)
    return g.to_dict(orient="records")


def build_wow_pivot(site_week: list[dict[str, Any]]) -> pd.DataFrame:
    """Wide pivot: site × week → end_cube (for at-a-glance WoW reading)."""
    if not site_week:
        return pd.DataFrame()
    df = pd.DataFrame(site_week)
    pivot = df.pivot_table(
        index=["region", "site"],
        columns="week",
        values="util_pct",
        aggfunc="first",
    )
    week_cols = sorted(pivot.columns)
    pivot = pivot[week_cols]
    pivot = pivot.sort_index()
    return pivot


def build_top_contributors(merchants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per (site, merchant) total cube across the 26-week horizon, sorted desc.

    Quickly answers "who is the biggest inbound contributor at this site?" without
    requiring the user to scan the per-week merchant attribution sheet.
    """
    if not merchants:
        return []
    df = pd.DataFrame(merchants)
    if df.empty or "cube" not in df.columns:
        return []
    df = df[df["cube"] > 0].copy()
    if df.empty:
        return []
    g = df.groupby(["region", "site", "merchant", "source"], as_index=False).agg(
        total_cube=("cube", "sum"),
        total_pes=("pes", "sum"),
        total_units=("units", "sum"),
        total_skus=("skus", "sum"),
        weeks_with_arrival=("week", "nunique"),
        first_arrival=("expected_arrival", "min"),
        last_arrival=("expected_arrival", "max"),
    )
    g["total_cube"] = g["total_cube"].round(1)
    g["total_pes"] = g["total_pes"].round(1)
    g = g.sort_values(["region", "site", "total_cube"], ascending=[True, True, False]).reset_index(drop=True)
    return g.to_dict(orient="records")


def build_top_movers(site_week: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For each site, week-over-week util pp change — surfaces who's
    accelerating or draining each week."""
    if not site_week:
        return []
    df = pd.DataFrame(site_week)
    df = df.sort_values(["region", "site", "week_idx"])
    df["util_pp_change"] = df.groupby(["region", "site"])["util_pct"].diff().fillna(0).round(2)
    df["cube_change"] = df.groupby(["region", "site"])["end_cube"].diff().fillna(0).round(1)
    out = df[df["week_idx"] > 0][[
        "region", "site", "week_idx", "week", "start_cube", "end_cube",
        "cube_change",
        "util_pct", "util_pct_stress", "accountability_gap_pp",
        "util_pp_change",
        "util_pct_anchor", "util_pct_flow_active", "util_pct_flow_stress",
        "projection_source",
        "wro_scheduled", "inbound_baseline",
        "in_seasonal_idx", "in_recency_idx", "in_blended_mult",
        "seasonal_inbound", "wro_seasonal_imputed",
        "organic_fallback", "inbound_used",
        "pipeline_active", "pipeline_stale_only",
        "outbound_base",
        "out_seasonal_idx", "out_recency_idx", "out_blended_mult",
        "outbound_peak_uplift", "outbound_total",
        "merchant_count", "horizon_extension",
    ]].copy()
    out = out.sort_values(["region", "site", "week_idx"]).reset_index(drop=True)
    return out.to_dict(orient="records")


def _autosize(ws, df: pd.DataFrame, min_w: int = 10, max_w: int = 32) -> None:
    for i, col in enumerate(df.columns, 1):
        try:
            sample = df[col].astype(str).head(200)
            w = max(len(str(col)), int(sample.str.len().max() or 0)) + 2
        except Exception:
            w = len(str(col)) + 2
        ws.column_dimensions[get_column_letter(i)].width = min(max(w, min_w), max_w)


def write_xlsx(
    site_week: list[dict[str, Any]],
    merchants: list[dict[str, Any]],
    summary: list[dict[str, Any]],
    movers: list[dict[str, Any]],
    contributors: list[dict[str, Any]],
    pivot: pd.DataFrame,
    fts: dict[str, Any],
) -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    df_sw = pd.DataFrame(site_week)
    df_m = pd.DataFrame(merchants)
    df_sum = pd.DataFrame(summary)
    df_mv = pd.DataFrame(movers)
    df_tc = pd.DataFrame(contributors)

    meta = pd.DataFrame([
        ["Generated", datetime.now().isoformat(timespec="seconds")],
        ["Horizon weeks", HORIZON_WEEKS],
        ["forecast_ts horizon", len(fts.get("weeks", []))],
        ["WRO last scheduled week", fts.get("wro_last_week") or "(none)"],
        ["Regions", ", ".join(sorted(TARGET_REGIONS)) if TARGET_REGIONS else "ALL"],
        ["Sites included", df_sw["site"].nunique() if not df_sw.empty else 0],
        ["Inbound: WRO scheduled",
         "From inbound_wro.sql (open WROs awaiting arrival). Cube units."],
        ["Inbound: baseline",
         "Per-site avg of wro_scheduled across the first 13 weeks where wro "
         "> 0. Cube-native — sidesteps the WRO header.Quantity vs shipment "
         "unit mismatch."],
        ["Inbound: seasonality + recency blend",
         f"in_blended_mult = {SEASONALITY_WEIGHT:.0%} × in_seasonal_idx + "
         f"{RECENCY_WEIGHT:.0%} × in_recency_idx. "
         "in_seasonal_idx = same-calendar-month avg / 12-mo avg from "
         "hist_inbound (prior-year same-month signal). in_recency_idx = "
         f"trailing-{RECENCY_MONTHS}-month avg / 12-mo avg (current-trend "
         "signal — single value per FC, applied across all forecast months "
         "to dampen seasonal forecast when recent volume has shifted)."],
        ["Inbound: imputation rule",
         "seasonal_inbound = inbound_baseline × in_blended_mult; "
         "wro_seasonal_imputed = max(0, seasonal_inbound − wro_scheduled). "
         "Adds only — never reduces."],
        ["Inbound: organic fallback",
         "Used only when both wro_scheduled and seasonal_inbound are 0. "
         "Floored at 0 (negative regression slope is decay; outbound forecast "
         "already captures decay)."],
        ["Outbound: base",
         "From unit_forecast × per-site reachable_cube_per_unit. Past the "
         "unit_forecast horizon, uses trailing-4-week mean from forecast_ts."],
        ["Outbound: seasonality + recency blend",
         f"out_blended_mult = {SEASONALITY_WEIGHT:.0%} × out_seasonal_idx + "
         f"{RECENCY_WEIGHT:.0%} × out_recency_idx. Same construction as "
         "inbound, sourced from hist_outbound (12-mo active-cohort shipments)."],
        ["Outbound: peak uplift rule",
         "outbound_peak_uplift = outbound_base × max(out_blended_mult − 1, 0). "
         "Adds only — never reduces base outbound."],
        ["Projection model",
         "HYBRID. Three views computed per (site, week):\n"
         "  • flow_active: today + cumsum(inbound + pipeline_active − outbound)\n"
         "  • flow_stress: today + cumsum(inbound + pipeline_with_stale − outbound)\n"
         "  • anchor: today_util + (prior_year_util_W − prior_year_util_today)\n"
         "util_pct = max(anchor, flow_active) — primary planning view\n"
         "util_pct_stress = max(anchor, flow_stress) — sales accountability case\n"
         "accountability_gap_pp = stress − main → pp inflated by stale pipeline.\n"
         "Sites with no prior-year data: anchor unavailable, fall back to flow."],
        ["Stale pipeline handling",
         "merchant_pipeline.sql tags rows pipeline_freshness=Stale when "
         "expected_arrival is >120 days past today (assumed already live). "
         "The dashboard's normal logic excludes them to avoid double-counting "
         "occupied_now. The stress view re-includes them, snapped to current "
         "week, so you can see what the projection would look like if those "
         "rows are NOT actually live yet — the gap quantifies what sales "
         "still owes operationally."],
        ["Tunable weights (flow model only)",
         f"SEASONALITY_WEIGHT={SEASONALITY_WEIGHT}, RECENCY_WEIGHT={RECENCY_WEIGHT}, "
         f"RECENCY_MONTHS={RECENCY_MONTHS}. Edit at top of "
         "backend/build_uk_eu_gastank.py to retune."],
        ["Pipeline dedup",
         "JIRA × SF dedup in SQL. forecast_ts drops pipeline rows whose "
         "(site, UserId) has a future WRO at the same site."],
    ], columns=["field", "value"])

    with pd.ExcelWriter(OUTPUT_PATH, engine="openpyxl") as xw:
        meta.to_excel(xw, sheet_name="readme", index=False)
        df_sum.to_excel(xw, sheet_name="region_summary", index=False)
        df_sw.to_excel(xw, sheet_name="site_week", index=False)
        df_mv.to_excel(xw, sheet_name="wow_changes", index=False)
        if not pivot.empty:
            pivot.reset_index().to_excel(xw, sheet_name="util_pivot", index=False)
        df_tc.to_excel(xw, sheet_name="top_contributors", index=False)
        df_m.to_excel(xw, sheet_name="merchants", index=False)

        wb = xw.book
        header_fill = PatternFill("solid", fgColor="1F2937")
        header_font = Font(bold=True, color="FFFFFF")
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="left", vertical="center")
            ws.freeze_panes = "A2"

        _autosize(wb["readme"], meta)
        if not df_sum.empty:
            _autosize(wb["region_summary"], df_sum)
        if not df_sw.empty:
            _autosize(wb["site_week"], df_sw)
        if not df_mv.empty:
            _autosize(wb["wow_changes"], df_mv)
        if not pivot.empty:
            _autosize(wb["util_pivot"], pivot.reset_index())
        if not df_tc.empty:
            _autosize(wb["top_contributors"], df_tc)
        if not df_m.empty:
            _autosize(wb["merchants"], df_m)


def main() -> int:
    try:
        fts = fetch_forecast_ts()
    except Exception as e:
        print(f"ERROR fetching /api/forecast-ts: {e}", file=sys.stderr)
        print("Is the server running on :8000?", file=sys.stderr)
        return 1

    sites_in_target = [
        sn for sn, s in (fts.get("sites") or {}).items()
        if _region_match((s.get("region") or "").strip())
    ]
    if not sites_in_target:
        scope = sorted(TARGET_REGIONS) if TARGET_REGIONS else "ALL"
        print(f"No sites matched region filter {scope} in forecast-ts payload.",
              file=sys.stderr)
        return 2

    print("Fetching seasonality data...")
    seasonality = fetch_seasonality()
    print(f"  hist_seasonality source: {seasonality.get('source')}, rows: {seasonality.get('rows')}")

    site_week = build_site_week_rows(fts, seasonality)
    merchants = build_merchant_rows(fts)
    summary = build_region_summary(site_week)
    movers = build_top_movers(site_week)
    contributors = build_top_contributors(merchants)
    pivot = build_wow_pivot(site_week)

    write_xlsx(site_week, merchants, summary, movers, contributors, pivot, fts)

    pipe_rows = sum(1 for r in merchants if r.get("source") == "pipeline")
    wro_rows = sum(1 for r in merchants if r.get("source") == "wro")
    extension_rows = sum(1 for r in site_week if r.get("horizon_extension"))
    print(f"Wrote {OUTPUT_PATH}")
    print(f"  Sites: {len(sites_in_target)} ({sorted(set(s.split()[0] for s in sites_in_target))})")
    print(f"  site_week rows:      {len(site_week)} ({extension_rows} synthesized in horizon extension)")
    print(f"  merchant rows:       {len(merchants)} (pipeline={pipe_rows}, wro={wro_rows})")
    print(f"  contributor rows:    {len(contributors)}")
    print(f"  WRO last week:       {fts.get('wro_last_week') or '(none)'}")
    print(f"  horizon:             {HORIZON_WEEKS} weeks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
