"""
Capacity planning engine: short-term (0–13 weeks) and mid-term (13–26 weeks).

Consumes the forecast-ts data structure from get_forecast_ts() and applies
planning-specific logic:
  - Cumulative projected util% at planning horizon snapshots
  - Site / region / network status classification
  - Structured alert lists (At Risk / Needs Fill)
  - Upcoming merchant arrival timeline

EXIT-AWARE PROJECTIONS (2026-04):
  Sites with a CloseOrContractEndDate within the 26-week horizon are treated
  as follows at each snapshot week:

    Denominator fix: closing site capacity is removed from the regional/network
    total at the week it closes — so the remaining capacity correctly reflects
    what is actually available.

    Displaced-volume fix: the cube currently stored at a closing site is added
    back to the numerator as "displaced volume" — because that inventory does NOT
    disappear. It has to re-route to the remaining network. Without this the model
    under-counts demand at remaining sites AND over-counts available headroom from
    the closing site, producing an artificially low projected utilisation.

    Example: 3 exits remove 900k cu ft from the denominator while their 600k cu ft
    of displaced cube stays in the numerator → projected % rises ~4–8pp above the
    naive model, reflecting the real constraint.

Status thresholds (based on projected Loc Cube Util %):
  At Risk    >= 85%   needs capacity relief / stop new inbound
  Watch      >= 75%   monitor closely
  On Track   >= 60%   healthy
  Needs Fill  < 60%   needs more merchants or consolidation in-flow
"""

from __future__ import annotations
import logging
import datetime as _dt
from datetime import date
from collections import defaultdict

logger = logging.getLogger(__name__)

# Status thresholds + classifier live in backend/status.py — single source
# of truth shared with planning_v2.py and site_occupancy.py. Re-imported
# here under the original names so existing call sites in this module keep
# working unchanged.
from backend.status import (
    AT_RISK_PCT, WATCH_PCT, ON_TRACK_PCT,
    status_for as _status,
)

SHORT_TERM_WEEKS = 13   # ~3 months
MID_TERM_WEEKS   = 26   # ~6 months


def _to_week_idx(date_str: str, weeks: list[str]) -> int | None:
    """
    Return the index of the first week-start date that is ON or AFTER date_str.

    E.g. if date_str = "2026-05-15" and week[5]="2026-05-10", week[6]="2026-05-17",
    the result is 6 — meaning the site is active through week 5 and gone at week 6.

    Returns None if:
      - date_str is empty / invalid
      - date falls after the 26-week horizon (site closes far out → treat as open)
    """
    if not date_str or str(date_str) in ("", "None", "NaT", "nan"):
        return None
    try:
        d = _dt.date.fromisoformat(str(date_str)[:10])
    except (ValueError, TypeError):
        return None
    for i, w in enumerate(weeks):
        try:
            if _dt.date.fromisoformat(w) >= d:
                return i
        except (ValueError, TypeError):
            continue
    return None  # close date is beyond the 26-week horizon


def _cumulative_pct(site: dict, up_to_idx: int) -> tuple[float, float, list]:
    """
    Return (proj_pct, proj_cube, merchant_arrivals) at the given week index.
    Accumulates pipeline + WRO inbound from week 0 through up_to_idx (inclusive).
    Outbound is intentionally excluded — already baked into the regression baseline.
    """
    total_cap = site.get("total_cube", 0)
    if total_cap <= 0:
        return 0.0, 0.0, []

    occ_now  = site.get("occupied_now", 0.0)
    deltas   = site.get("deltas", [])
    cum      = occ_now
    merchants: list[dict] = []

    for d in deltas[:up_to_idx + 1]:
        cum += d.get("pipeline", 0) + d.get("wro", 0) + d.get("organic", 0)
        for m in d.get("merchants", []):
            merchants.append({
                "week":    d["w"],
                "company": m.get("company", ""),
                "cube":    m.get("cube", 0),
                "pes":     m.get("pes", 0),
                "skus":    m.get("skus", 0),
                "stage":   m.get("stage", ""),
                "arrival": m.get("arrival", ""),
                "overdue": m.get("overdue", False),
            })

    proj_pct = round(cum / total_cap * 100, 1)
    return proj_pct, round(cum, 1), merchants


def build_planning_data(forecast_ts: dict, launches: list = None) -> dict:
    """
    Convert the raw 26-week forecast-ts deltas into planning projections.

    Args:
        forecast_ts: output of get_forecast_ts() —
                     {weeks: [...], wro_last_week: str, sites: {...}, site_count: int}

    Returns:
        Full planning payload with site-level and regional projections at
        planning horizon snapshots plus alert lists.
    """
    from datetime import date as _date
    today_str   = str(_date.today())          # ISO "YYYY-MM-DD" — used to gate displacement
    weeks       = forecast_ts.get("weeks", [])
    wro_last_wk = forecast_ts.get("wro_last_week", "")
    sites_data  = forecast_ts.get("sites", {})

    n = len(weeks)
    w4_i  = min(4,  n - 1)
    w8_i  = min(8,  n - 1)
    w13_i = min(12, n - 1)   # week 13 = index 12 (0-based)
    w26_i = min(25, n - 1)

    # ── Per-site projections ───────────────────────────────────────────────────
    site_plans: dict[str, dict] = {}

    for sn, site in sites_data.items():
        if site.get("is_launch"):
            continue   # future launches handled via the launches parameter, not as active sites
        total_cap = site.get("total_cube", 0)
        if total_cap <= 0:
            continue

        cur_pct  = site.get("occupied_now_pct", 0.0)
        fill_now = site.get("fill_rate_now_pct", 0.0)
        region   = site.get("region", "Unknown")
        deltas   = site.get("deltas", [])

        close_date = str(site.get("close_date") or "")[:10]
        if close_date in ("None", "NaT", "nan"):
            close_date = ""
        close_idx = _to_week_idx(close_date, weeks)

        w4_pct,  _, _                = _cumulative_pct(site, w4_i)
        w8_pct,  _, _                = _cumulative_pct(site, w8_i)
        w13_pct, w13_cube, st_merchs = _cumulative_pct(site, w13_i)
        w26_pct, w26_cube, mt_merchs = _cumulative_pct(site, w26_i)

        wro_st  = sum(d.get("wro",      0) for d in deltas[:SHORT_TERM_WEEKS])
        pipe_st = sum(d.get("pipeline", 0) for d in deltas[:SHORT_TERM_WEEKS])
        org_st  = sum(d.get("organic",  0) for d in deltas[:SHORT_TERM_WEEKS])
        wro_mt  = sum(d.get("wro",      0) for d in deltas[SHORT_TERM_WEEKS:MID_TERM_WEEKS])
        pipe_mt = sum(d.get("pipeline", 0) for d in deltas[SHORT_TERM_WEEKS:MID_TERM_WEEKS])
        org_mt  = sum(d.get("organic",  0) for d in deltas[SHORT_TERM_WEEKS:MID_TERM_WEEKS])

        site_plans[sn] = {
            "region":                region,
            "fc_id":                 site.get("fc_id"),
            "total_cube":            total_cap,
            "occupied_now":          site.get("occupied_now", 0.0),
            "current_pct":           round(cur_pct, 1),
            "fill_rate_now_pct":     round(fill_now, 1),
            "close_date":            close_date,
            "close_idx":             close_idx,
            "is_closing":            close_idx is not None,
            "contractual_end_date":  str(site.get("contractual_end_date") or "")[:10],
            "is_virtual":            bool(site.get("is_virtual", False)),
            "is_merchant_specific":  bool(site.get("is_merchant_specific", False)),
            "st": {
                "w4_pct":        w4_pct,
                "w8_pct":        w8_pct,
                "w13_pct":       w13_pct,
                "w13_cube":      w13_cube,
                "organic_cube":  round(org_st, 1),
                "wro_cube":      round(wro_st, 1),
                "pipeline_cube": round(pipe_st, 1),
                "status":        _status(w13_pct),
                "merchants":     st_merchs,
                "delta_pct":     round(w13_pct - cur_pct, 1),
            },
            "mt": {
                "w26_pct":       w26_pct,
                "w26_cube":      w26_cube,
                "organic_cube":  round(org_mt, 1),
                "wro_cube":      round(wro_mt, 1),
                "pipeline_cube": round(pipe_mt, 1),
                "status":        _status(w26_pct),
                "merchants":     mt_merchs,
                "delta_pct":     round(w26_pct - cur_pct, 1),
            },
        }

    # ── Regional rollup (exit-aware) ───────────────────────────────────────────
    #
    # For each snapshot week N:
    #   eff_cap_wN  = capacity of sites still OPEN at week N  (denominator)
    #   cum_wN      = projected cube from ACTIVE sites only   (part of numerator)
    #   displaced_wN= occupied cube from sites that closed BY week N — this volume
    #                 must be re-placed and is added to the numerator
    #
    # Final %  =  (cum_wN + displaced_wN) / eff_cap_wN

    class _Bucket:
        __slots__ = (
            "total_cube", "occ_now",
            "eff_cap_w4",  "eff_cap_w8",  "eff_cap_w13",  "eff_cap_w26",
            "cum_w4",      "cum_w8",      "cum_w13",      "cum_w26",
            "displaced_w4","displaced_w8","displaced_w13","displaced_w26",
            "new_cap_w4",  "new_cap_w8",  "new_cap_w13",  "new_cap_w26",
            "org_st",     "org_mt",
            "wro_st",     "wro_mt",
            "pipe_st",    "pipe_mt",
            "sites", "closing_sites",
        )
        def __init__(self):
            self.total_cube    = 0.0;  self.occ_now       = 0.0
            self.eff_cap_w4    = 0.0;  self.eff_cap_w8    = 0.0
            self.eff_cap_w13   = 0.0;  self.eff_cap_w26   = 0.0
            self.cum_w4        = 0.0;  self.cum_w8        = 0.0
            self.cum_w13       = 0.0;  self.cum_w26       = 0.0
            self.displaced_w4  = 0.0;  self.displaced_w8  = 0.0
            self.displaced_w13 = 0.0;  self.displaced_w26 = 0.0
            self.new_cap_w4    = 0.0;  self.new_cap_w8    = 0.0
            self.new_cap_w13   = 0.0;  self.new_cap_w26   = 0.0
            self.org_st        = 0.0;  self.org_mt        = 0.0
            self.wro_st        = 0.0;  self.wro_mt        = 0.0
            self.pipe_st       = 0.0;  self.pipe_mt       = 0.0
            self.sites         = []
            self.closing_sites = []

    buckets: dict[str, _Bucket] = defaultdict(_Bucket)

    for sn, sp in site_plans.items():
        site   = sites_data[sn]
        deltas = site.get("deltas", [])
        ci     = sp["close_idx"]   # None = stays open throughout 26-week horizon
        rb     = buckets[sp["region"]]

        rb.total_cube += sp["total_cube"]
        rb.occ_now    += sp["occupied_now"]
        rb.org_st     += sp["st"]["organic_cube"]
        rb.org_mt     += sp["mt"]["organic_cube"]
        rb.wro_st     += sp["st"]["wro_cube"]
        rb.wro_mt     += sp["mt"]["wro_cube"]
        rb.pipe_st    += sp["st"]["pipeline_cube"]
        rb.pipe_mt    += sp["mt"]["pipeline_cube"]
        rb.sites.append(sn)

        if ci is not None:
            rb.closing_sites.append({
                "site":       sn,
                "close_idx":  ci,
                "close_date": sp["close_date"],
                "capacity":   sp["total_cube"],
                "occupied":   sp["occupied_now"],
            })

        # Use default-argument capture to avoid late-binding closure bug in loops
        def _active(idx: int, _ci=ci) -> bool:
            return _ci is None or _ci > idx

        def _proj_cube(idx: int, _ci=ci, _sp=sp, _dl=deltas) -> float:
            if _ci is not None and _ci <= idx:
                return 0.0  # site is gone — volume is counted in displaced, not here
            return _sp["occupied_now"] + sum(
                d.get("pipeline", 0) + d.get("wro", 0) for d in _dl[:idx + 1]
            )

        # Snapshot-specific effective capacity
        rb.eff_cap_w4  += sp["total_cube"] if _active(w4_i)  else 0
        rb.eff_cap_w8  += sp["total_cube"] if _active(w8_i)  else 0
        rb.eff_cap_w13 += sp["total_cube"] if _active(w13_i) else 0
        rb.eff_cap_w26 += sp["total_cube"] if _active(w26_i) else 0

        # Displaced cube per snapshot.
        # Only apply for sites that close IN THE FUTURE (close_date > today).
        # Sites already closed have already redistributed their inventory — adding
        # their occupied_now here would double-count volume already in other sites.
        _future_close = ci is not None and sp["close_date"] > today_str
        if _future_close and not _active(w4_i):   rb.displaced_w4  += sp["occupied_now"]
        if _future_close and not _active(w8_i):   rb.displaced_w8  += sp["occupied_now"]
        if _future_close and not _active(w13_i):  rb.displaced_w13 += sp["occupied_now"]
        if _future_close and not _active(w26_i):  rb.displaced_w26 += sp["occupied_now"]

        # Active-site projected cube
        rb.cum_w4  += _proj_cube(w4_i)
        rb.cum_w8  += _proj_cube(w8_i)
        rb.cum_w13 += _proj_cube(w13_i)
        rb.cum_w26 += _proj_cube(w26_i)

    # ── New site openings: add capacity to denominators ────────────────────────
    # Launches opening AFTER today and within the 26-week horizon expand the
    # effective denominator, reducing projected utilisation at those snapshots.
    # Sites already open (open_date <= today) are already captured in sites_data.
    _opening_sites_st = []
    _opening_sites_mt = []
    for lc in (launches or []):
        open_date = str(lc.get("open_date") or "")[:10]
        cuft      = float(lc.get("cuft") or 0)
        region    = lc.get("region") or "Unknown"
        if not open_date or cuft <= 0:
            continue
        if (lc.get("location_type") or "").strip() == "Hub":
            continue   # Hubs are cross-dock nodes — no stored inventory
        if open_date <= today_str:
            continue  # already open — capacity already in sites_data
        open_idx = _to_week_idx(open_date, weeks)
        if open_idx is None:
            continue  # opens after the 26-week horizon
        rb = buckets[region]   # defaultdict creates bucket if region is new
        if open_idx <= w4_i:  rb.new_cap_w4  += cuft
        if open_idx <= w8_i:  rb.new_cap_w8  += cuft
        if open_idx <= w13_i:
            rb.new_cap_w13 += cuft
            _opening_sites_st.append({"site": lc.get("name",""), "region": region, "open_date": open_date, "cuft": round(cuft), "location_type": lc.get("location_type","")})
        if open_idx <= w26_i:
            rb.new_cap_w26 += cuft
            _opening_sites_mt.append({"site": lc.get("name",""), "region": region, "open_date": open_date, "cuft": round(cuft), "location_type": lc.get("location_type","")})

    def _pct(num: float, den: float) -> float:
        return round(num / den * 100, 1) if den > 0 else 0.0

    regions: dict[str, dict] = {}
    for r, rb in buckets.items():
        eff4  = (rb.eff_cap_w4  + rb.new_cap_w4)  or rb.total_cube
        eff8  = (rb.eff_cap_w8  + rb.new_cap_w8)  or rb.total_cube
        eff13 = (rb.eff_cap_w13 + rb.new_cap_w13) or rb.total_cube
        eff26 = (rb.eff_cap_w26 + rb.new_cap_w26) or rb.total_cube

        cur = _pct(rb.occ_now,                          rb.total_cube)
        w4  = _pct(rb.cum_w4  + rb.displaced_w4,  eff4)
        w8  = _pct(rb.cum_w8  + rb.displaced_w8,  eff8)
        w13 = _pct(rb.cum_w13 + rb.displaced_w13, eff13)
        w26 = _pct(rb.cum_w26 + rb.displaced_w26, eff26)

        regions[r] = {
            "total_cube":        round(rb.total_cube),
            "current_pct":       cur,
            "w4_pct":            w4,
            "w8_pct":            w8,
            "w13_pct":           w13,
            "w26_pct":           w26,
            "st_status":         _status(w13),
            "mt_status":         _status(w26),
            "site_count":        len(rb.sites),
            "delta_st_pct":      round(w13 - cur, 1),
            "delta_mt_pct":      round(w26 - cur, 1),
            "displaced_cube_st": round(rb.displaced_w13),
            "displaced_cube_mt": round(rb.displaced_w26),
            "closing_count_st":  sum(1 for cs in rb.closing_sites if cs["close_idx"] <= w13_i),
            "closing_count_mt":  len(rb.closing_sites),
            "eff_cap_st":        round(eff13),
            "eff_cap_mt":        round(eff26),
            "organic_cube_st":   round(rb.org_st),
            "organic_cube_mt":   round(rb.org_mt),
            "wro_cube_st":       round(rb.wro_st),
            "wro_cube_mt":       round(rb.wro_mt),
            "pipeline_cube_st":  round(rb.pipe_st),
            "pipeline_cube_mt":  round(rb.pipe_mt),
        }

    # ── Network-level summary (exit-aware) ────────────────────────────────────
    all_tc      = sum(rb.total_cube     for rb in buckets.values())
    net_occ     = sum(rb.occ_now        for rb in buckets.values())
    net_ec_w13  = sum(rb.eff_cap_w13 + rb.new_cap_w13 for rb in buckets.values())
    net_ec_w26  = sum(rb.eff_cap_w26 + rb.new_cap_w26 for rb in buckets.values())
    net_cum_w13 = sum(rb.cum_w13       for rb in buckets.values())
    net_cum_w26 = sum(rb.cum_w26       for rb in buckets.values())
    net_dis_w13 = sum(rb.displaced_w13 for rb in buckets.values())
    net_dis_w26 = sum(rb.displaced_w26 for rb in buckets.values())

    net_cur = _pct(net_occ, all_tc)
    net_w13 = _pct(net_cum_w13 + net_dis_w13, net_ec_w13 or all_tc)
    net_w26 = _pct(net_cum_w26 + net_dis_w26, net_ec_w26 or all_tc)

    net_org_st  = sum(rb.org_st  for rb in buckets.values())
    net_org_mt  = sum(rb.org_mt  for rb in buckets.values())
    net_wro_st  = sum(rb.wro_st  for rb in buckets.values())
    net_wro_mt  = sum(rb.wro_mt  for rb in buckets.values())
    net_pipe_st = sum(rb.pipe_st for rb in buckets.values())
    net_pipe_mt = sum(rb.pipe_mt for rb in buckets.values())

    # Stress scenario: existing sites only (no new site capacity counted in denominator).
    # Represents pressure on the live network if new sites are delayed or not yet onboarded.
    net_ec_w13_existing = sum(rb.eff_cap_w13 for rb in buckets.values())
    net_ec_w26_existing = sum(rb.eff_cap_w26 for rb in buckets.values())
    stress_w13 = _pct(net_cum_w13 + net_dis_w13, net_ec_w13_existing or all_tc)
    stress_w26 = _pct(net_cum_w26 + net_dis_w26, net_ec_w26_existing or all_tc)

    # Unadjusted (naive) values for comparison
    old_w13_cube = sum(sp["st"]["w13_cube"] for sp in site_plans.values())
    old_w26_cube = sum(sp["mt"]["w26_cube"] for sp in site_plans.values())
    unadj_w13    = _pct(old_w13_cube, all_tc)
    unadj_w26    = _pct(old_w26_cube, all_tc)

    # ── Capacity changes summary ───────────────────────────────────────────────
    all_closing = sorted(
        [
            {
                "site":       sn,
                "region":     sp["region"],
                "close_date": sp["close_date"],
                "close_idx":  sp["close_idx"],
                "capacity":   sp["total_cube"],
                "occupied":   sp["occupied_now"],
            }
            for sn, sp in site_plans.items() if sp["close_idx"] is not None
        ],
        key=lambda x: x.get("close_date") or "",
    )
    closing_st = [c for c in all_closing if c["close_idx"] <= w13_i]

    cap_changes = {
        "closing_count_st":  len(closing_st),
        "closing_count_mt":  len(all_closing),
        "cap_removed_st":    round(sum(c["capacity"] for c in closing_st)),
        "cap_removed_mt":    round(sum(c["capacity"] for c in all_closing)),
        "displaced_cube_st": round(net_dis_w13),
        "displaced_cube_mt": round(net_dis_w26),
        "unadjusted_w13":    unadj_w13,
        "unadjusted_w26":    unadj_w26,
        "adjusted_w13":      net_w13,
        "adjusted_w26":      net_w26,
        "stress_w13":        stress_w13,
        "stress_w26":        stress_w26,
        "sites":             all_closing,
        "opening_count_st":  len(_opening_sites_st),
        "opening_count_mt":  len(_opening_sites_mt),
        "new_capacity_st":   round(sum(rb.new_cap_w13 for rb in buckets.values())),
        "new_capacity_mt":   round(sum(rb.new_cap_w26 for rb in buckets.values())),
        "opening_sites_st":  _opening_sites_st,
        "opening_sites_mt":  _opening_sites_mt,
    }

    # ── Alert lists ────────────────────────────────────────────────────────────
    at_risk_st, at_risk_mt   = [], []
    needs_fill_st, needs_fill_mt = [], []

    for sn, sp in site_plans.items():
        base = {
            "site":        sn,
            "region":      sp["region"],
            "current_pct": sp["current_pct"],
            "is_closing":  sp["is_closing"],
            "close_date":  sp["close_date"],
        }
        if sp["st"]["status"] == "At Risk":
            at_risk_st.append({**base, "proj_pct": sp["st"]["w13_pct"], "delta": sp["st"]["delta_pct"]})
        if sp["mt"]["status"] == "At Risk":
            at_risk_mt.append({**base, "proj_pct": sp["mt"]["w26_pct"], "delta": sp["mt"]["delta_pct"]})
        if sp["st"]["status"] == "Needs Fill":
            needs_fill_st.append({**base, "proj_pct": sp["st"]["w13_pct"], "delta": sp["st"]["delta_pct"]})
        if sp["mt"]["status"] == "Needs Fill":
            needs_fill_mt.append({**base, "proj_pct": sp["mt"]["w26_pct"], "delta": sp["mt"]["delta_pct"]})

    at_risk_st.sort(key=lambda x: -x["proj_pct"])
    at_risk_mt.sort(key=lambda x: -x["proj_pct"])
    needs_fill_st.sort(key=lambda x: x["proj_pct"])
    needs_fill_mt.sort(key=lambda x: x["proj_pct"])

    def _wk(i: int) -> str | None:
        return weeks[i] if i < n else None

    return {
        "generated_at":  date.today().isoformat(),
        "weeks":         weeks,
        "wro_last_week": wro_last_wk,
        "site_count":    len(site_plans),
        "network": {
            "current_pct":       net_cur,
            "w13_pct":           net_w13,
            "w26_pct":           net_w26,
            "st_status":         _status(net_w13),
            "mt_status":         _status(net_w26),
            "eff_cap_st":        round(net_ec_w13 or all_tc),
            "eff_cap_mt":        round(net_ec_w26 or all_tc),
            "organic_cube_st":   round(net_org_st),
            "organic_cube_mt":   round(net_org_mt),
            "wro_cube_st":       round(net_wro_st),
            "wro_cube_mt":       round(net_wro_mt),
            "pipeline_cube_st":  round(net_pipe_st),
            "pipeline_cube_mt":  round(net_pipe_mt),
            "capacity_changes":  cap_changes,
        },
        "regions":  regions,
        "sites":    site_plans,
        "short_term": {
            "label":      "0–3 months",
            "weeks":      SHORT_TERM_WEEKS,
            "snap_w4":    _wk(w4_i),
            "snap_w8":    _wk(w8_i),
            "snap_w13":   _wk(w13_i),
            "at_risk":    at_risk_st,
            "needs_fill": needs_fill_st,
        },
        "mid_term": {
            "label":      "3–6 months",
            "weeks":      MID_TERM_WEEKS,
            "snap_w26":   _wk(w26_i),
            "at_risk":    at_risk_mt,
            "needs_fill": needs_fill_mt,
        },
    }
