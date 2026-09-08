"""
Site Occupancy view — per-site weekly/monthly utilization trend + per-merchant
drill-down, sourced from gastank_v3.xlsx (built by build_gastank_v2.py — module
name kept as build_gastank_v2.py to avoid an import-rename cascade; its output
is branded "v3" since the seasonal-floor fix was promoted into it 2026-08-19,
see docs/gastank_v3_investigation_log.md).

Story:
  1. List every site with current util %, status badge, and a sparkline of the
     8-month projected trajectory.
  2. Expand a site → type tabs (All / Bin / Pallette / Shelf / HalfPallet)
     showing utilization over time.
  3. Drill into the site's top growers / decliners by projected Δ Vol Cuft.
  4. Click a merchant → see their per-month In/Out/Vol/loc-by-type at the site.

Data sources:
  - data/gastank_v3.xlsx
      * site_summary  — current snapshot per site (StoredUnits, VolumeStored, ACU)
      * merchant_mom  — per (Site × UserId × Month) future projection
        (Vol Cuft + per-type loc counts: Bin, Pallette, Shelf, ...)
      * export        — full per-merchant snapshot (bucket, tenure, parent, etc.)
  - planning_data  — provides per-site total_cube (capacity ceiling) so we can
                     compute utilization % against gastank's projected cube.
                     Reused from build_planning_data() in backend/planning.py.

Type tabs: gastank stores per-type loc counts only at MONTHLY grain, so the
type-specific tabs use monthly data. The "All" tab can use the same monthly
series (for consistency) — the frontend can still upgrade "All" to weekly via
forecast_ts if richer history is needed there.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from pathlib import Path

logger = logging.getLogger(__name__)

# Status thresholds live in backend/status.py — single source of truth
# shared with planning.py and planning_v2.py. Re-imported under the
# original names so existing call sites in this module keep working.
from backend.status import (
    AT_RISK_PCT, WATCH_PCT, ON_TRACK_PCT,
    status_for as _status,
)


_V2_PATH = Path(__file__).resolve().parent.parent / "data" / "gastank_v3.xlsx"
_MFW_PATH = Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache" / "merchant_fc_week.pkl"
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_cache_lock = threading.Lock()
_cache: dict = {"mtime": None, "payload": None}
_mfw_cache: dict = {"mtime": None, "df": None}
_live_cap_cache: dict = {"mtime": None, "cap": None}
# Per-site historical aggregation cache. Key = pickle mtime. Value =
# {site_name: [history_pt, history_pt, ...]}. Aggregating 392K rows
# via groupby + per-site iteration costs ~2-3s per request — caching
# this lookup once per data refresh drops endpoint p99 to <100ms.
_history_cache: dict = {"mtime": None, "by_site": None, "row_count": 0}
# Full /api/site-occupancy response cache. Keyed on (gastank mtime, mfw
# mtime, planning fingerprint, TTL bucket). Without this, every request
# triggers a full build_planning_data() pass — that's the heavy part of
# the endpoint (forecast-ts re-process, organic-cap regional rollups, etc.)
# and serializes behind Python's GIL, making concurrent requests stack.
RESPONSE_TTL_SECONDS = 300       # 5 minutes — gastank refreshes hourly at
                                  # most, planning_data is deterministic over
                                  # that window so cache is safe.
_response_cache: dict = {"key": None, "payload": None, "expires_at": 0}

# Type names that exist in gastank merchant_mom — kept as a stable set so
# the frontend can rely on these tab names. Any extra types in the data still
# get summed into "All" but won't get their own tab.
TYPE_TABS = ["Bin", "Pallette", "Shelf", "HalfPallet", "DoublePallet"]
# ALL projected location-type columns (superset of TYPE_TABS). The trend
# `by_type` dicts and per-merchant detail rows carry every type so PE
# consumers (network_planner._pe_from_types) count the long-tail types —
# notably DrawerBinS/DrawerBinL (2026-07: ~2.9K drawer locations appeared at
# MKE-2/FTW-1 in a WMS re-typing; excluding them understated Evry Jewels @
# MKE-2 by ~80 PE). TYPE_TABS stays the UI tab list only.
ALL_TYPE_COLS = TYPE_TABS + ["RingBin", "ShoeShelf", "TallPallet",
                             "BulkPallet", "DrawerBinS", "DrawerBinL"]


def _safe_float(v) -> float:
    try:
        f = float(v)
        return f if f == f else 0.0  # NaN guard
    except (TypeError, ValueError):
        return 0.0


def _safe_str(v) -> str:
    """Coerce any pandas value (including NaN) to a clean string."""
    if v is None:
        return ""
    try:
        import math
        if isinstance(v, float) and math.isnan(v):
            return ""
    except Exception:
        pass
    s = str(v).strip()
    if s.lower() in ("nan", "nat", "none", "<na>"):
        return ""
    return s


def _scrub(obj):
    """Recursively replace NaN/inf floats with 0.0 so the response is JSON-safe.
    Pandas DataFrames frequently leave NaN values on .to_dict()/.iterrows();
    FastAPI's default JSON encoder rejects them with "Out of range float values
    are not JSON compliant: nan".
    """
    import math
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(x) for x in obj]
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return 0.0
        return obj
    return obj


def _month_sort_key(label: str) -> int:
    """Sort 'Now' first, then chronologically by yyyy-mm parsed from 'Mmm yyyy'."""
    if label == "Now":
        return 0
    try:
        import datetime as _dt
        return int(_dt.datetime.strptime(label, "%b %Y").strftime("%Y%m"))
    except Exception:
        return 99999999


CUFT_PER_PALLET_EQ = 60.0  # Loc-cube basis: 1 pallet equivalent = 60 cu ft.
                            # Matches Power BI's PE Occupancy and the rest
                            # of the dashboard's cube-per-loc lookup.


def _build_history_by_site():
    """Aggregate merchant_fc_week.pkl to (site → ordered weekly history).

    Cached at the module level keyed on pickle mtime. The aggregation runs
    ONCE per cache invalidation — subsequent requests just pull the dict
    by site name. Without this cache the groupby + per-site iteration
    runs on every API call (392K rows → ~2-3s/request).

    Returns (by_site_dict, status_dict). by_site is None when the pickle
    is missing or unreadable (caller falls back to forecast-only history).
    """
    if not _MFW_PATH.exists():
        return None, {"missing": True, "mtime": None, "row_count": 0,
                       "cached_aggregations": 0}
    mtime = _MFW_PATH.stat().st_mtime
    with _cache_lock:
        if _history_cache["mtime"] == mtime and _history_cache["by_site"] is not None:
            return _history_cache["by_site"], {
                "missing": False, "mtime": mtime,
                "row_count": _history_cache["row_count"],
                "cached_aggregations": len(_history_cache["by_site"]),
                "from_cache": True,
            }
    df = _load_merchant_fc_week()
    if df is None or df.empty:
        return None, {"missing": True, "mtime": mtime, "row_count": 0,
                       "cached_aggregations": 0}
    try:
        import pandas as pd
        agg_cols = {c: "sum" for c in [
            "Inbound_Units", "Inbound_Cube",
            "Outbound_Units_B2B", "Outbound_Units_B2C",
            "Outbound_Units_Kitting", "Outbound_Units_Total",
            "Outbound_Cube_B2B", "Outbound_Cube_B2C",
            "Outbound_Cube_Kitting", "Outbound_Cube_Total",
            "OnHand_Units", "OnHand_Cube", "OnHand_PalletEqs",
        ] if c in df.columns}
        site_week = (df.groupby(["SiteName", "WeekStart"], as_index=False)
                       .agg(agg_cols)
                       .sort_values(["SiteName", "WeekStart"]))
        # Pre-build the per-site list of dicts so request-time work is just
        # a hash lookup. Note: util_pct depends on the per-site total_cube
        # which comes from planning_data — we leave it out here and fill it
        # in build_site_occupancy. Everything ELSE that's expensive (cube,
        # units, B2B/B2C, pallets) is already aggregated.
        by_site: dict[str, list] = {}
        for sn, grp in site_week.groupby("SiteName", sort=False):
            rows = []
            for _, r in grp.iterrows():
                pallet_eqs = _safe_float(r.get("OnHand_PalletEqs"))
                loc_cube   = pallet_eqs * CUFT_PER_PALLET_EQ
                rows.append({
                    "week":            r["WeekStart"].isoformat() if hasattr(r["WeekStart"], "isoformat") else str(r["WeekStart"]),
                    "loc_cube":        round(loc_cube, 1),
                    "onhand_pallets":  round(pallet_eqs, 1),
                    "onhand_cube_product": round(_safe_float(r.get("OnHand_Cube")), 1),
                    "onhand_units":    round(_safe_float(r.get("OnHand_Units")), 1),
                    "inbound_cube":    round(_safe_float(r.get("Inbound_Cube")), 1),
                    "inbound_units":   round(_safe_float(r.get("Inbound_Units")), 1),
                    "outbound_cube":   round(_safe_float(r.get("Outbound_Cube_Total")), 1),
                    "outbound_units":  round(_safe_float(r.get("Outbound_Units_Total")), 1),
                    "outbound_b2b":    round(_safe_float(r.get("Outbound_Units_B2B")), 1),
                    "outbound_b2c":    round(_safe_float(r.get("Outbound_Units_B2C")), 1),
                })
            by_site[str(sn)] = rows
        with _cache_lock:
            _history_cache["mtime"] = mtime
            _history_cache["by_site"] = by_site
            _history_cache["row_count"] = len(df)
        return by_site, {
            "missing": False, "mtime": mtime, "row_count": len(df),
            "cached_aggregations": len(by_site),
            "from_cache": False,
        }
    except Exception as e:
        logger.warning("site_occupancy: history aggregation failed: %s", e)
        return None, {"missing": True, "mtime": mtime, "row_count": 0,
                       "error": str(e)}


def _load_merchant_fc_week():
    """Load the merchant×FC×week pickle written by build_gastank_v2.py.

    Returns a DataFrame or None if the file doesn't exist (i.e. the
    pre-warm step was skipped or the SQL hasn't been run since this
    feature was added). Cached by file mtime to avoid re-reading on
    every request — the pickle is ~50-100K rows, fast but not free.
    """
    if not _MFW_PATH.exists():
        return None
    try:
        mtime = _MFW_PATH.stat().st_mtime
        with _cache_lock:
            if _mfw_cache["mtime"] == mtime and _mfw_cache["df"] is not None:
                return _mfw_cache["df"]
        import pandas as pd
        df = pd.read_pickle(_MFW_PATH)
        with _cache_lock:
            _mfw_cache["mtime"] = mtime
            _mfw_cache["df"] = df
        return df
    except Exception as e:
        logger.warning("site_occupancy: merchant_fc_week load failed: %s", e)
        return None


def load_live_pe_capacity() -> dict:
    """Live per-site Total_PE_Capacity, from the newest momentum-normalized
    workbook's site_reach_month sheet (build_momentum_overlay.py — see
    docs/gastank_v3_investigation_log.md Investigation 6). Used by
    network_planner.py's build_glidepath() so its Total PE figure matches the
    live-capacity fix already applied to build_glidepath_export.py, instead
    of the total_cube/60 approximation (self-admitted ~3% error) it used to
    fall back to unconditionally.

    Cached by file mtime. Returns {} (caller falls back to the /60
    approximation) if no momentum-normalized build exists yet or the read
    fails — this is a live-data upgrade, not a hard requirement.
    """
    cands = sorted(_DATA_DIR.glob("gastank_v3_*_momentum_normalized.xlsx"))
    if not cands:
        return {}
    src = cands[-1]
    try:
        mtime = src.stat().st_mtime
        with _cache_lock:
            if _live_cap_cache["mtime"] == mtime and _live_cap_cache["cap"] is not None:
                return _live_cap_cache["cap"]
        import pandas as pd
        srm = pd.read_excel(src, sheet_name="site_reach_month",
                            usecols=["SiteName", "Total_PE_Capacity"])
        cap = srm.groupby("SiteName")["Total_PE_Capacity"].first()
        cap = {k: float(v) for k, v in cap.items() if pd.notna(v) and v > 0}
        with _cache_lock:
            _live_cap_cache["mtime"] = mtime
            _live_cap_cache["cap"] = cap
        return cap
    except Exception as e:
        logger.warning("site_occupancy: live PE capacity load failed (falling back "
                       "to total_cube/60 in network_planner): %s", e)
        return {}


_NORM_PATH = Path(__file__).resolve().parent.parent / "data" / "gastank_v3_normalized.xlsx"


def _readable(p: Path) -> bool:
    """Quick sanity: exists, is a real workbook (zip magic), not a stub, and
    not exclusively locked by Excel."""
    try:
        if not p.exists() or p.stat().st_size < 1_000_000:
            return False
        with open(p, "rb") as fh:
            return fh.read(2) == b"PK"
    except OSError:
        return False


def _resolve_v2_path() -> tuple[Path | None, float | None]:
    """Pick which gastank file to read (function name kept as _resolve_v2_path
    for historical reasons — it now resolves the v3-branded files).

    Preference order (2026-07-13, user ask — dashboards must show the FLOORED,
    NORMALIZED projection, not the raw canonical):
      1. `data/gastank_v3_normalized.xlsx` — full-horizon normalized planner
         source (engine floor + 12% MoM over-projection cap). Regenerated by
         `python -m backend.build_normalized_canonical` after every canonical
         rebuild. If it's older than the canonical we still prefer it (capped
         but slightly stale beats raw spikes) and log a nudge to regenerate.
      2. `data/gastank_v3.xlsx` — raw canonical (Excel may lock it).
      3. `data/gv3_snap.xlsx` — snapshot fallback, refreshed on every
         successful canonical read so the dashboard survives Excel locks.

    Returns (path, mtime). path is None if nothing is readable.
    """
    snap = _V2_PATH.parent / "gv3_snap.xlsx"
    if _readable(_NORM_PATH):
        if _readable(_V2_PATH) and _V2_PATH.stat().st_mtime > _NORM_PATH.stat().st_mtime + 60:
            logger.warning(
                "normalized planner source is older than the canonical — run "
                "`python -m backend.build_normalized_canonical` to refresh it")
        return _NORM_PATH, _NORM_PATH.stat().st_mtime
    if _V2_PATH.exists():
        # Try a quick lock test — open for read-binary, close immediately.
        try:
            with open(_V2_PATH, "rb") as _fh:
                _fh.read(1)
            return _V2_PATH, _V2_PATH.stat().st_mtime
        except PermissionError:
            pass
    if snap.exists():
        return snap, snap.stat().st_mtime
    if _V2_PATH.exists():
        # Main exists but is locked AND no snapshot — return main path so the
        # caller's read raises a clean error rather than us silently swallowing.
        return _V2_PATH, _V2_PATH.stat().st_mtime
    return None, None


def _refresh_snapshot() -> None:
    """Copy gastank_v3.xlsx → gv3_snap.xlsx so the next request can fall back
    to it when Excel locks the main file. Best-effort — silently skips if
    the main file is locked at copy time too."""
    snap = _V2_PATH.parent / "gv3_snap.xlsx"
    if not _V2_PATH.exists():
        return
    try:
        # Skip if snap is already up to date
        if snap.exists() and snap.stat().st_mtime >= _V2_PATH.stat().st_mtime:
            return
        import shutil
        shutil.copy2(_V2_PATH, snap)
    except (PermissionError, OSError):
        pass


def _load_v2() -> dict:
    """Read gastank_v3.xlsx and produce the static-shaped payload. Cached by
    file mtime so repeated requests don't re-parse the workbook.
    """
    path, mtime = _resolve_v2_path()
    if path is None:
        return {"missing": True, "mtime": None, "sites": {}, "type_tabs": TYPE_TABS,
                "error": None}
    with _cache_lock:
        if _cache["mtime"] == mtime and _cache["payload"] is not None:
            return _cache["payload"]
    try:
        import pandas as pd
        sm = pd.read_excel(path, sheet_name="site_summary", engine="openpyxl")
        mm = pd.read_excel(path, sheet_name="merchant_mom",  engine="openpyxl")
        # 'export' has the full per-merchant context (Parent, Fin_segment, tenure)
        # — used for drill-down enrichment.
        ex = pd.read_excel(path, sheet_name="export", engine="openpyxl",
                           usecols=["SiteName", "UserId", "CompanyName", "Parent_Account",
                                     "Merchant_Tenure", "Fin_segment", "PlanningCategory",
                                     "bucket", "ACU", "StoredUnits", "VolumeStored"])
        # Successful read of the live file — refresh the snapshot so the next
        # request still works if the user reopens Excel.
        if path == _V2_PATH:
            _refresh_snapshot()
    except Exception as e:
        logger.warning("site_occupancy: failed to read %s: %s", path.name, e)
        return {"missing": True, "mtime": mtime, "sites": {}, "type_tabs": TYPE_TABS,
                "error": str(e)}

    # Determine which type columns are present (some workbooks have variants
    # like RingBin, ShoeShelf — those get folded into "All" only).
    type_cols = [t for t in ALL_TYPE_COLS if t in mm.columns]

    sites: dict[str, dict] = {}

    # ── Per-site monthly trend ──────────────────────────────────────────────
    # site_summary has Vol Cuft per future month, but the per-type columns are
    # stored on merchant_mom (since we project per merchant). Aggregate up.
    site_keys = ["Region", "Code", "SiteName"]
    site_meta_cols = [c for c in site_keys + ["StoredUnits", "VolumeStored",
                                                "ACU", "merchant_count"]
                       if c in sm.columns]
    site_meta = sm[site_meta_cols].drop_duplicates(subset=["SiteName"]).set_index("SiteName")

    # Build per-site Month → {vol, by_type} aggregates from merchant_mom
    mm_g = mm.groupby(["SiteName", "Month"], dropna=False)
    vol_per_month = mm_g["Vol Cuft"].sum() if "Vol Cuft" in mm.columns else None
    type_per_month: dict[str, "pd.Series"] = {}
    for t in type_cols:
        type_per_month[t] = mm_g[t].sum()

    months_seen = sorted(set(mm["Month"].dropna().unique()), key=_month_sort_key)

    # ── Per-site top growers / decliners by Vol Cuft delta ──────────────────
    # delta = max(future_vol) - now_vol per (site, userid). Pallette deltas
    # (loc count, not cube) are computed in parallel so the table can show
    # "+X pallets added / -Y pallets removed" — typically the metric ops
    # cares about more than raw cube.
    pivot_vol = (mm.groupby(["SiteName", "UserId", "CompanyName", "bucket", "Month"],
                              dropna=False)["Vol Cuft"].max()
                   .unstack(fill_value=0.0))
    non_now = [c for c in pivot_vol.columns if c != "Now"]
    pivot_vol["_now"] = pivot_vol.get("Now", 0.0)
    if non_now:
        pivot_vol["_max"] = pivot_vol[non_now].max(axis=1)
        pivot_vol["_min"] = pivot_vol[non_now].min(axis=1)
    else:
        pivot_vol["_max"] = pivot_vol["_now"]
        pivot_vol["_min"] = pivot_vol["_now"]
    pivot_vol["_delta_max"] = pivot_vol["_max"] - pivot_vol["_now"]
    pivot_vol["_delta_min"] = pivot_vol["_min"] - pivot_vol["_now"]
    pivot_vol = pivot_vol.reset_index()

    # Parallel pivot on Pallette (loc count) — same shape, used to attach
    # pallet deltas to the grower/decliner rows. Pallette is the dominant
    # cube-storage type (60 cu ft/loc), so its delta closely tracks the
    # site-level "did we add pallet locations" question.
    pallet_pivot = None
    if "Pallette" in mm.columns:
        pallet_pivot = (mm.groupby(["SiteName", "UserId", "Month"],
                                     dropna=False)["Pallette"].max()
                          .unstack(fill_value=0.0))
        non_now_p = [c for c in pallet_pivot.columns if c != "Now"]
        pallet_pivot["p_now"] = pallet_pivot.get("Now", 0.0)
        if non_now_p:
            pallet_pivot["p_max"] = pallet_pivot[non_now_p].max(axis=1)
            pallet_pivot["p_min"] = pallet_pivot[non_now_p].min(axis=1)
        else:
            pallet_pivot["p_max"] = pallet_pivot["p_now"]
            pallet_pivot["p_min"] = pallet_pivot["p_now"]
        pallet_pivot["p_delta_max"] = pallet_pivot["p_max"] - pallet_pivot["p_now"]
        pallet_pivot["p_delta_min"] = pallet_pivot["p_min"] - pallet_pivot["p_now"]
        pallet_pivot = pallet_pivot.reset_index()[
            ["SiteName", "UserId", "p_now", "p_max", "p_min", "p_delta_max", "p_delta_min"]
        ]
        pivot_vol = pivot_vol.merge(pallet_pivot, on=["SiteName", "UserId"], how="left")

    # ── Per-site merchant detail map (for drill-in) ─────────────────────────
    # Indexed by (site, uid) → list of monthly rows. Capped to manageable size
    # in the response — the modal only renders one merchant at a time anyway.
    detail_keys = ["SiteName", "UserId", "CompanyName", "bucket", "Month"]
    detail_metric_cols = [c for c in ["In Units", "Out Units", "Vol Cuft", "Net Units"] + type_cols
                           if c in mm.columns]
    md = mm[detail_keys + detail_metric_cols].copy()

    for site_name, meta_row in site_meta.iterrows():
        if not isinstance(site_name, str) or not site_name:
            continue
        region = meta_row.get("Region")
        code   = meta_row.get("Code")
        cur_units = _safe_float(meta_row.get("StoredUnits"))
        cur_vol   = _safe_float(meta_row.get("VolumeStored"))
        acu       = _safe_float(meta_row.get("ACU"))
        merchant_count = int(_safe_float(meta_row.get("merchant_count")))

        # Build the monthly trend for this site
        trend = []
        for m in months_seen:
            v_total = _safe_float(vol_per_month.get((site_name, m))) if vol_per_month is not None else 0.0
            by_type = {t: _safe_float(type_per_month[t].get((site_name, m)))
                       for t in type_cols}
            trend.append({"month": m, "vol_cuft": round(v_total, 1), "by_type": by_type})

        # Top contributors (growers + decliners) — bring along the matching
        # pallet pivot columns so the UI can show both cube and pallet deltas.
        site_pivot = pivot_vol[pivot_vol["SiteName"] == site_name]
        grower_cols = ["UserId", "CompanyName", "bucket",
                        "_now", "_max", "_delta_max"]
        decliner_cols = ["UserId", "CompanyName", "bucket",
                          "_now", "_min", "_delta_min"]
        if pallet_pivot is not None:
            grower_cols   += ["p_now", "p_max", "p_delta_max"]
            decliner_cols += ["p_now", "p_min", "p_delta_min"]

        growers = (site_pivot.sort_values("_delta_max", ascending=False)
                              .head(10)[grower_cols]
                              .rename(columns={"_now": "now_cube", "_max": "max_cube",
                                                "_delta_max": "delta_cube",
                                                "p_now": "now_pallets",
                                                "p_max": "max_pallets",
                                                "p_delta_max": "delta_pallets"}))
        decliners = (site_pivot.sort_values("_delta_min", ascending=True)
                                .head(10)[decliner_cols]
                                .rename(columns={"_now": "now_cube", "_min": "min_cube",
                                                  "_delta_min": "delta_cube",
                                                  "p_now": "now_pallets",
                                                  "p_min": "min_pallets",
                                                  "p_delta_min": "delta_pallets"}))
        # Only keep decliners whose delta is actually negative — otherwise the
        # list is just the slowest growers and not useful.
        decliners = decliners[decliners["delta_cube"] < 0]

        def _round_records(df, num_cols):
            recs = df.to_dict("records")
            for r in recs:
                for c in num_cols:
                    if c in r:
                        r[c] = round(_safe_float(r[c]))
                r["UserId"] = int(_safe_float(r.get("UserId"))) if r.get("UserId") else 0
            return recs

        cube_round = ["now_cube", "max_cube", "min_cube", "delta_cube",
                       "now_pallets", "max_pallets", "min_pallets", "delta_pallets"]
        growers_list   = _round_records(growers,   cube_round)
        decliners_list = _round_records(decliners, cube_round)

        # Per-merchant detail map (uid → monthly rows)
        site_md = md[md["SiteName"] == site_name]
        detail_by_uid: dict[int, dict] = {}
        for (uid, company, bucket), grp in site_md.groupby(["UserId", "CompanyName", "bucket"],
                                                              dropna=False):
            try:
                uid_i = int(_safe_float(uid))
            except Exception:
                continue
            grp_sorted = grp.sort_values("Month", key=lambda s: s.map(_month_sort_key))
            rows = []
            for _, r in grp_sorted.iterrows():
                rec = {"month": r.get("Month")}
                for c in detail_metric_cols:
                    rec[c] = round(_safe_float(r.get(c)), 1)
                rows.append(rec)
            detail_by_uid[uid_i] = {
                "company": company or f"User {uid_i}",
                "bucket":  bucket or "",
                "rows":    rows,
            }

        sites[site_name] = {
            "region":          _safe_str(region),
            "code":            _safe_str(code),
            "current_units":   round(cur_units),
            "current_cube":    round(cur_vol, 1),
            "acu":             round(acu, 4),
            "merchant_count":  merchant_count,
            "trend":           trend,           # [{month, vol_cuft, by_type:{...}}, ...]
            "growers":         growers_list,    # top 10 by Δ vol cuft
            "decliners":       decliners_list,  # any merchant with negative Δ
            "detail":          detail_by_uid,   # uid → {company, bucket, rows}
        }

    payload = {
        "missing":   False,
        "mtime":     mtime,
        "sites":     sites,
        "type_tabs": [t for t in TYPE_TABS if t in mm.columns],
        "error":     None,
    }
    with _cache_lock:
        _cache["mtime"] = mtime
        _cache["payload"] = payload
    return payload


def build_site_occupancy(planning_data: dict | None = None,
                           planning_provider=None) -> dict:
    """Public entry for the API endpoint.

    Pass either `planning_data` (eager, pre-computed) OR `planning_provider`
    (lazy callable returning planning_data). The lazy path lets callers
    skip the expensive build_planning_data() rebuild when the response
    cache is hot.

    `planning_data` (from /api/planning) provides the canonical per-site
    `current_pct` (Loc Cube Util %, matching the Power BI source-of-truth) and
    `total_cube` (capacity ceiling). Gastank only stores Product cube
    (`VolumeStored`), which under-counts the empty space inside partially-
    filled locations and would read ~20-25pp lower than Power BI.

    To bridge: anchor "Now" to planning's occupied_now, then scale gastank's
    forward Product-cube projections by the per-site overhead ratio
    (occupied_now / VolumeStored) so future-month utilizations match the
    same metric. Empty-location overhead is approximately fixed per site
    over an 8-month horizon, so this scaling holds.

    Full response is cached for RESPONSE_TTL_SECONDS keyed on
    (gastank mtime, merchant_fc_week mtime). When the cache hits,
    planning_provider is NOT called — that's the whole point of the
    cache (avoid re-running build_planning_data for every request).
    """
    import time
    # Key on the RESOLVED source (normalized-preferred), so swapping in a fresh
    # gastank_v3_normalized.xlsx invalidates the cache like a canonical rebuild.
    _, gastank_mtime = _resolve_v2_path()
    gastank_mtime = gastank_mtime or 0
    mfw_mtime     = _MFW_PATH.stat().st_mtime if _MFW_PATH.exists() else 0
    cache_key = (gastank_mtime, mfw_mtime)
    now_ts = time.time()
    # Fast path: cached response, no planning rebuild needed.
    with _cache_lock:
        if (_response_cache["key"] == cache_key
                and _response_cache["payload"] is not None
                and _response_cache["expires_at"] > now_ts):
            return _response_cache["payload"]
    # Cache miss → resolve planning_data lazily if a provider was given.
    if planning_data is None and planning_provider is not None:
        try:
            planning_data = planning_provider()
        except Exception as e:
            logger.warning("site_occupancy: planning_provider failed: %s", e)
            planning_data = None

    import copy
    base = _load_v2()
    # Deep-copy the cached payload — build_site_occupancy mutates per-site
    # `current_cube`, `current_pct`, and trend points to anchor against
    # planning_data. Without the copy, the second call reads already-mutated
    # values and overhead-ratio computation breaks (it expects the original
    # V2 Product cube as the denominator).
    base = copy.deepcopy(base)
    sites = base["sites"]
    if planning_data:
        plan_sites = planning_data.get("sites", {}) or {}
        for sn, site in sites.items():
            ps = plan_sites.get(sn) or {}
            total_cap = _safe_float(ps.get("total_cube"))
            occupied_now = _safe_float(ps.get("occupied_now"))    # Loc cube
            v2_now_cube = _safe_float(site.get("current_cube"))   # Product cube
            site["total_cube"] = round(total_cap, 1)
            # Overhead ratio = (locations occupied × loc cube) / product cube.
            # Captures the empty space inside partially-filled bins/pallets.
            # Defaults to 1.0 if either side is missing (degrades gracefully
            # to the old behavior — Product Cube %).
            overhead = (occupied_now / v2_now_cube) if (v2_now_cube > 0 and occupied_now > 0) else 1.0
            site["overhead_ratio"] = round(overhead, 3)

            # current_pct comes straight from planning (= Power BI source of truth)
            cur_pct = _safe_float(ps.get("current_pct"))
            site["current_pct"]    = round(cur_pct, 1)
            site["current_status"] = _status(cur_pct)
            # Override current_cube with the loc-cube number so the row tooltip
            # reads the same scale Power BI shows.
            site["current_cube"] = round(occupied_now, 1) if occupied_now > 0 else v2_now_cube

            # Build trend in loc-cube terms. The "Now" point is planning's
            # occupied_now; future points are gastank's product cube
            # multiplied by the overhead ratio. util_pct is loc cube / total.
            for pt in site["trend"]:
                if pt.get("month") == "Now":
                    loc_cube = occupied_now if occupied_now > 0 else _safe_float(pt.get("vol_cuft"))
                else:
                    loc_cube = _safe_float(pt.get("vol_cuft")) * overhead
                pt["loc_cube"] = round(loc_cube, 1)
                pt["util_pct"] = round(loc_cube / total_cap * 100, 1) if total_cap > 0 else 0.0
    else:
        for site in sites.values():
            site["total_cube"]     = 0.0
            site["current_pct"]    = 0.0
            site["current_status"] = "Unknown"
            site["overhead_ratio"] = 1.0
            for pt in site["trend"]:
                pt["util_pct"] = 0.0
                pt["loc_cube"] = pt.get("vol_cuft", 0.0)

    # ── Historical weekly trend overlay ────────────────────────────────────
    # Source: merchant_fc_week.sql, pre-aggregated to (site → weekly rows)
    # via _build_history_by_site() and cached by pickle mtime. Per-request
    # cost is a dict lookup + util_pct fill — the heavy groupby ran once
    # per data refresh.
    history_by_site, mfw_status = _build_history_by_site()
    if history_by_site is not None:
        for sn, site in sites.items():
            template = history_by_site.get(sn)
            if not template:
                continue
            total_cap = _safe_float(site.get("total_cube"))
            # Copy the cached rows and patch in util_pct (depends on
            # planning's total_cube, which can change independent of the
            # underlying pickle if site capacities are edited).
            history = []
            for r in template:
                row = dict(r)
                row["util_pct"]   = round(r["loc_cube"] / total_cap * 100, 1) if total_cap > 0 else 0.0
                row["onhand_cube"] = r["loc_cube"]
                history.append(row)
            site["history"] = history

    payload = _scrub({
        "missing":     base["missing"],
        "mtime":       base["mtime"],
        "type_tabs":   base["type_tabs"],
        "sites":       sites,
        "history":     mfw_status,
        "error":       base.get("error"),
    })
    with _cache_lock:
        _response_cache["key"]        = cache_key
        _response_cache["payload"]    = payload
        _response_cache["expires_at"] = now_ts + RESPONSE_TTL_SECONDS
    return payload
