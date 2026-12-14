"""
capacity_outlook.py
───────────────────
Unified projection model — single endpoint that bundles Capacity Plan +
Planning Sandbox + Site Occupancy under one roof.

Design commitment:
    forecast_ts (planning.build_planning_data) is the CANONICAL projection.
    gastank_v3.xlsx (site_occupancy) provides per-merchant detail ONLY —
    it is never surfaced as a competing site-level projection.

The response always carries one `current_pct` / `w13_pct` / `w26_pct` per
site (sourced from planning). Per-merchant drill-down (monthly in/out by
type, growers/decliners) comes from site_occupancy. Reconciliation, phantom
split, fragility flags come from sandbox.

This module is a pure orchestrator. It does not introduce new projection
math. It composes existing builder outputs, joins by site name, and emits
a triage-ready action queue.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from backend.status import THRESHOLDS

logger = logging.getLogger(__name__)


def build_capacity_outlook(
    forecast_ts: dict,
    planning_data: dict,
    sandbox: dict,
    occupancy: dict,
    *,
    include_occupancy_detail: bool = False,
) -> dict:
    """Compose the three views into one unified payload, joined by site name.

    Args:
        forecast_ts:      output of get_forecast_ts() — kept for caller debug,
                          not used for shape (planning_data already encodes it).
        planning_data:    output of planning.build_planning_data().
        sandbox:          output of planning_v2.build_planning_sandbox().
        occupancy:        output of site_occupancy.build_site_occupancy().
        include_occupancy_detail:
                          When False (default), the heavy per-merchant `detail`
                          dict (~11 MB across all sites) is stripped from the
                          response. Frontends should lazy-fetch /api/site-occupancy
                          for the detail on row-expand. Set True only for
                          debugging / one-off scripts that need everything in
                          one shot.
    """
    sandbox_sites: dict = sandbox.get("sites", {}) if sandbox else {}
    occ_sites:     dict = occupancy.get("sites", {}) if occupancy else {}
    plan_sites:    dict = planning_data.get("sites", {}) if planning_data else {}
    fts_sites:     dict = (forecast_ts or {}).get("sites", {}) or {}

    # ── Per-site composition ─────────────────────────────────────────────
    PALLET_CUFT = 60.0     # 1 PE = 60 cu ft (Pallet location type, see CLAUDE.md)
    HORIZON_WK  = 13       # weekly drilldown stops at the short-term horizon

    sites: dict[str, dict] = {}
    for name, plan_site in plan_sites.items():
        sb_site  = sandbox_sites.get(name, {}) or {}
        occ_site = occ_sites.get(name, {})     or {}

        # ── Per-week pallet roll-up (drives the drawer drilldown) ────────
        # Explicit-math projection — uses only committed inbound (pipeline +
        # WRO) and forecast outbound. The regression-baseline `organic` term
        # from forecast_ts is intentionally NOT applied here: it represents
        # historical net trajectory and double-counts when explicit forecast
        # data is present. This makes the math reconcile cleanly:
        #     running[t+1] = max(0, running[t] + inbound[t+1] - outbound[t+1])
        # Per-week merchant arrivals are also surfaced for drilldown.
        weekly: list[dict] = []
        fts_site = fts_sites.get(name)
        cube_w4 = cube_w8 = cube_w13 = cube_w26 = (plan_site.get("occupied_now") or 0)
        if fts_site:
            running = (plan_site.get("occupied_now") or 0) / PALLET_CUFT
            cube_running = (plan_site.get("occupied_now") or 0)
            full_deltas = (fts_site.get("deltas") or [])
            for idx, d in enumerate(full_deltas[:26]):
                pipeline = float(d.get("pipeline")  or 0)
                wro      = float(d.get("wro")       or 0)
                outbound = float(d.get("outbound")  or 0)
                cube_running = max(0.0, cube_running + pipeline + wro - outbound)
                # Snapshot canonical horizon points (uses 0-based week indexes).
                if idx == 3:  cube_w4  = cube_running
                if idx == 7:  cube_w8  = cube_running
                if idx == 12: cube_w13 = cube_running
                if idx == 25: cube_w26 = cube_running
                # First 13 weeks fully materialized for the drawer table.
                if idx < HORIZON_WK:
                    prev = running
                    running = cube_running / PALLET_CUFT
                    # Only surface merchants with real expected cube — overdue
                    # rows with cube=0 are pipeline noise, captured separately
                    # in the sandbox reconciliation block.
                    merch_rows = []
                    for m in (d.get("merchants") or []):
                        cube = float(m.get("cube") or 0)
                        if cube <= 0:
                            continue
                        merch_rows.append({
                            "company":  m.get("company"),
                            "pallets":  round(cube / PALLET_CUFT, 1),
                            "stage":    m.get("stage"),
                            "arrival":  m.get("arrival"),
                            "overdue":  bool(m.get("overdue")),
                        })
                    weekly.append({
                        "weekstart":        d.get("w"),
                        "current_pallets":  round(running, 1),
                        "delta_pallets":    round(running - prev, 1),
                        "inbound_pallets":  round((pipeline + wro) / PALLET_CUFT, 1),
                        "outbound_pallets": round(outbound / PALLET_CUFT, 1),
                        "merchants":        merch_rows,
                    })

        # ── Override headline projections with explicit math ─────────────
        # plan_site.st.w13_pct (etc) come from planning.py's regression-based
        # formula. We replace them with the explicit math values so the
        # Sites-table headline reconciles with the drawer's per-week table.
        # The originals are preserved under `*_regression` for transparency.
        total_cube = plan_site.get("total_cube") or 0
        plan_overlay = dict(plan_site)
        if fts_site and total_cube > 0:
            def _pct(c): return round(c / total_cube * 100, 1)
            st_orig = dict(plan_overlay.get("st") or {})
            mt_orig = dict(plan_overlay.get("mt") or {})
            from backend.status import status_for as _sf
            st_orig.update({
                "w4_pct":  _pct(cube_w4),
                "w8_pct":  _pct(cube_w8),
                "w13_pct": _pct(cube_w13),
                "w13_cube": round(cube_w13, 0),
                "status":  _sf(_pct(cube_w13)),
                "w13_pct_regression": (plan_site.get("st") or {}).get("w13_pct"),
            })
            mt_orig.update({
                "w26_pct": _pct(cube_w26),
                "w26_cube": round(cube_w26, 0),
                "status":  _sf(_pct(cube_w26)),
                "w26_pct_regression": (plan_site.get("mt") or {}).get("w26_pct"),
            })
            plan_overlay["st"] = st_orig
            plan_overlay["mt"] = mt_orig

        # Sandbox overlays — only keys that add new information vs planning
        sandbox_block = {
            "reconciliation": sb_site.get("reconciliation"),
            "concentration":  sb_site.get("concentration"),
            "clean":          sb_site.get("clean"),
            "deadwood":       sb_site.get("deadwood"),
        }

        # Occupancy block — strip `detail` (heavy per-merchant rows) by default.
        # `current_pct_v2` and `total_cube_v2` are intentionally renamed with
        # the _v2 suffix to make it visually obvious they are NOT the canonical
        # numbers — those live in plan_site.current_pct / total_cube.
        occ_block: dict[str, Any] = {
            "trend":          occ_site.get("trend"),
            "growers":        occ_site.get("growers"),
            "decliners":      occ_site.get("decliners"),
            "current_pct_v2": occ_site.get("current_pct"),
            "total_cube_v2":  occ_site.get("total_cube"),
        }
        if include_occupancy_detail and "detail" in occ_site:
            occ_block["detail"] = occ_site["detail"]

        sites[name] = {
            "plan":      plan_overlay,     # explicit-math projection (+ *_regression for ref)
            "sandbox":   sandbox_block,    # phantom split + fragility + deadwood
            "occupancy": occ_block,        # merchant-grain enrichment only
            "weekly":    weekly,           # per-week pallet drilldown (Sunday weekstarts)
        }

    # ── Network rollup ───────────────────────────────────────────────────
    net = dict(planning_data.get("network", {}))
    sb_top = sandbox.get("sandbox", {}) if sandbox else {}
    if sb_top.get("ops_track"):
        net["sandbox_ops"] = sb_top["ops_track"]
    if sb_top.get("sales_track"):
        net["sandbox_sales"] = sb_top["sales_track"]

    # ── Action queue (flat triage list, mixed Ops + Sales tracks) ────────
    action_queue = _build_action_queue(planning_data, sandbox)

    return {
        "generated_at": planning_data.get("generated_at"),
        "weeks":        planning_data.get("weeks"),
        "site_count":   planning_data.get("site_count"),
        "network":      net,
        "regions":      planning_data.get("regions"),
        "sites":        sites,
        "short_term":   planning_data.get("short_term"),
        "mid_term":     planning_data.get("mid_term"),
        "action_queue": action_queue,
        "type_tabs":    occupancy.get("type_tabs", []) if occupancy else [],
        "thresholds":   {**THRESHOLDS, **(sb_top.get("thresholds") or {})},
        "data_status":  {
            "projection_file":        _projection_file_status(),
            "projection_source":      "forecast_ts",
            "projection_method":      "explicit_inbound_minus_outbound",
            "projection_method_note": "running[t+1] = max(0, running[t] + (pipeline+wro)[t+1] - outbound[t+1]). Regression baseline ('organic') intentionally excluded — it double-counts when explicit forecast is present. Original regression-based projections preserved under sites[*].plan.st.w13_pct_regression and .mt.w26_pct_regression for reference.",
            "horizon_weeks":          26,
            "merchant_detail_source": "gastank_v3",
            "occupancy_horizon_months": 8,
            "gastank_status":         sb_top.get("gastank_status") or {
                "missing": occupancy.get("missing") if occupancy else True,
                "mtime":   occupancy.get("mtime")   if occupancy else None,
                "error":   occupancy.get("error")   if occupancy else None,
            },
        },
    }


def _build_action_queue(planning_data: dict, sandbox: dict) -> dict:
    """Flatten the various at-risk / needs-fill / stuck / fragile / deadwood
    lists into one triage-ready structure grouped by track.

    Two tracks (mirrors planning_v2's mental model):
        ops:   real capacity problems requiring physical action
        sales: pipeline-hygiene fixes (chase or kill stale rows)
    """
    sb_top  = (sandbox.get("sandbox") if sandbox else {}) or {}
    ops     = sb_top.get("ops_track")   or {}
    sales   = sb_top.get("sales_track") or {}
    plan_st = planning_data.get("short_term") or {}
    plan_mt = planning_data.get("mid_term")   or {}

    def _row(item: Any, track: str, reason: str, horizon: str) -> dict:
        # Inputs vary in shape (plain string, list of [site, pct], dict).
        # Normalize to a flat row.
        if isinstance(item, dict):
            return {
                "site":    item.get("site") or item.get("name"),
                "region":  item.get("region"),
                "status":  item.get("status"),
                "value":   item.get("pct") or item.get("clean_pct") or item.get("worst_pct"),
                "cube":    item.get("cube") or item.get("phantom_cube") or item.get("stuck_cube"),
                "track":   track,
                "reason":  reason,
                "horizon": horizon,
                "extra":   item,
            }
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            return {
                "site":    item[0],
                "region":  None,
                "status":  None,
                "value":   item[1],
                "cube":    None,
                "track":   track,
                "reason":  reason,
                "horizon": horizon,
                "extra":   None,
            }
        return {
            "site":    str(item),
            "region":  None,
            "status":  None,
            "value":   None,
            "cube":    None,
            "track":   track,
            "reason":  reason,
            "horizon": horizon,
            "extra":   None,
        }

    rows: list[dict] = []
    for it in (ops.get("genuine_at_risk_st") or []):
        rows.append(_row(it, "ops",   "Genuine At Risk (clean)",        "st"))
    for it in (ops.get("genuine_at_risk_mt") or []):
        rows.append(_row(it, "ops",   "Genuine At Risk (clean)",        "mt"))
    for it in (ops.get("phantom_only_at_risk_st") or []):
        rows.append(_row(it, "sales", "At Risk only because of phantom", "st"))
    for it in (ops.get("phantom_only_at_risk_mt") or []):
        rows.append(_row(it, "sales", "At Risk only because of phantom", "mt"))
    for it in (ops.get("fragile_sites") or []):
        rows.append(_row(it, "ops",   "Top-2 concentration ≥ 75%",       "—"))
    for it in (plan_st.get("needs_fill") or []):
        rows.append(_row(it, "ops",   "Needs Fill",                      "st"))
    for it in (plan_mt.get("needs_fill") or []):
        rows.append(_row(it, "ops",   "Needs Fill",                      "mt"))
    for it in (sales.get("stuck_sites") or []):
        rows.append(_row(it, "sales", "Stuck pipeline (60+ days overdue)", "—"))
    for it in (sales.get("deadwood_sites") or []):
        rows.append(_row(it, "sales", "Deadwood (frozen on-site cube)",   "—"))

    # Stable ordering: ops before sales, then descending value (utilization or cube).
    def _sort_key(r: dict) -> tuple:
        v = r.get("value")
        return (0 if r["track"] == "ops" else 1, -(v if isinstance(v, (int, float)) else 0))
    rows.sort(key=_sort_key)

    return {
        "rows":         rows,
        "ops_count":    sum(1 for r in rows if r["track"] == "ops"),
        "sales_count":  sum(1 for r in rows if r["track"] == "sales"),
    }


# ── Endpoint orchestrator (called from main.py) ──────────────────────────

def get_capacity_outlook(
    *,
    forecast_ts_provider:   Callable[[], dict],
    planning_provider:      Callable[[], dict],
    sandbox_provider:       Callable[[dict], dict],   # takes planning_data
    occupancy_provider:     Callable[[Callable[[], dict]], dict],  # takes planning_provider
    include_occupancy_detail: bool = False,
) -> dict:
    """Wire the four providers together.

    Provider injection (rather than direct imports of main.py helpers) keeps
    this module independently testable and free of FastAPI / cache coupling.
    The endpoint in main.py adapts the get_*() helpers into these provider
    callables.
    """
    ts            = forecast_ts_provider()
    planning_data = planning_provider()
    sandbox       = sandbox_provider(planning_data)
    occupancy     = occupancy_provider(lambda: planning_data)
    return build_capacity_outlook(
        forecast_ts=ts,
        planning_data=planning_data,
        sandbox=sandbox,
        occupancy=occupancy,
        include_occupancy_detail=include_occupancy_detail,
    )


# ── Projection file age (2026-12-14) ─────────────────────────────────────
# The panel header used to show only `generated_at` -- when THIS payload was
# assembled, i.e. always "today" -- beside the projection file's NAME. The
# file itself is only rewritten by the chain's `canonical` step, which the
# default `--profile glidepath` skips, so on 2026-12-14 the dashboard read a
# 2026-11-16 projection under a 2026-12-14 date. A fresh date beside old data
# is worse than no date. Surface the file's own build date and age.
AMBER_DAYS = 3   # chain runs ~daily: 3 days = a build was skipped
RED_DAYS = 7     # a different week's building


def _projection_file_status() -> dict:
    from datetime import datetime
    try:
        from backend.site_occupancy import _resolve_v2_path
        path, mtime = _resolve_v2_path()
    except Exception as exc:  # never break the panel over a status field
        return {"name": None, "built": None, "age_days": None,
                "level": "unknown", "error": str(exc)}
    if path is None or mtime is None:
        return {"name": None, "built": None, "age_days": None, "level": "missing"}
    age = (datetime.now().timestamp() - mtime) / 86400.0
    level = "red" if age > RED_DAYS else "amber" if age > AMBER_DAYS else "ok"
    return {"name": path.name,
            "built": datetime.fromtimestamp(mtime).date().isoformat(),
            "age_days": round(age, 1), "level": level,
            "amber_days": AMBER_DAYS, "red_days": RED_DAYS}
