"""
network_planner.py
──────────────────
Network Planner — month-over-month capacity planning with scenario modelling.

PHASE 1 (this file): the BASELINE trajectory. A month-over-month projection of
Loc Cube Util % for every site plus capacity-weighted region and network
rollups, each month classified via status.py thresholds.

Design principle — NO new projection math. The baseline is a pure reshape of
the canonical stack the rest of the dashboard already trusts:

  - build_planning_data()   → canonical per-site total_cube (capacity ceiling,
    sq ft → cube) + occupied_now + current_pct (Loc Cube Util %, the Power BI
    source of truth).
  - build_site_occupancy()  → per-site monthly `trend`, already anchored to
    planning's occupied_now and already expressed in loc-cube terms with a
    per-month util_pct (see site_occupancy.build_site_occupancy docstring for
    the overhead-ratio anchoring). We consume its `trend` directly.

Keeping the baseline a pure reshape means later phases (scenario interventions
— launch / exit / move — and auto-rebalance) can diff cleanly against it: a
scenario is just the baseline with some site-month loc-cube values moved,
added, or removed, then re-rolled-up through the same helpers here.

The month axis is whatever gastank produced ("Now" + N future months), so
extending the horizon from 8 → 12 months is a build_gastank_v2 rebuild, not a
code change here.
"""
from __future__ import annotations

import logging
import datetime as _dt

from backend.status import status_for, THRESHOLDS, AT_RISK_PCT

logger = logging.getLogger(__name__)


def _month_sort_key(label: str) -> int:
    """'Now' first, then chronologically by the 'Mmm YYYY' label.

    Mirrors site_occupancy._month_sort_key so the two panels order identically.
    """
    if label == "Now":
        return 0
    try:
        return int(_dt.datetime.strptime(label, "%b %Y").strftime("%Y%m"))
    except Exception:
        return 99999999


def _f(v) -> float:
    """Coerce to float, NaN → 0.0."""
    try:
        f = float(v)
        return f if f == f else 0.0
    except (TypeError, ValueError):
        return 0.0


def _rollup_series(months: list[str], members: list[dict]) -> list[dict]:
    """Capacity-weighted utilisation per month across a set of member sites.

    Matches planning.py's regional rollup convention: sum occupied loc-cube
    across members, divide by summed capacity — NOT a mean of per-site %.

    members: list of {"total_cube": float, "by_month": {month: loc_cube}}.
             total_cube (capacity) is constant per site across months; a site
             is only counted in a month's denominator if it reports that month.
    """
    out = []
    for mo in months:
        occ = 0.0
        cap = 0.0
        for m in members:
            tc = m["total_cube"]
            if tc <= 0:
                continue
            lc = m["by_month"].get(mo)
            if lc is None:
                continue
            occ += lc
            cap += tc
        util = round(occ / cap * 100, 1) if cap > 0 else 0.0
        out.append({
            "month":      mo,
            "loc_cube":   round(occ, 1),
            "total_cube": round(cap, 1),
            "util_pct":   util,
            "status":     status_for(util),
        })
    return out


def build_baseline(occupancy_provider, horizon: int | None = None) -> dict:
    """Build the month-over-month baseline network trajectory.

    Args:
      occupancy_provider: zero-arg callable returning a build_site_occupancy()
          payload. Each sites[name] carries {region, code, total_cube,
          current_pct, current_status, trend:[{month, loc_cube, util_pct}, ...]}.
      horizon: optional cap on future months returned ("Now" + `horizon`);
          None returns every month present in the data.

    Returns:
      {
        generated_at, months:[...], thresholds:{...},
        network: {series:[{month, loc_cube, total_cube, util_pct, status}]},
        regions: {<region>: {series:[...]}},
        sites:   {<site>: {region, code, total_cube, current_pct,
                            current_status, series:[...]}},
        site_count, horizon_months,
      }
    """
    occ = occupancy_provider() or {}
    occ_sites = occ.get("sites", {}) or {}

    # Global ordered month axis across all sites (sites should share it, but be
    # defensive — a site with no gastank rows simply contributes no months).
    month_set: set[str] = set()
    for s in occ_sites.values():
        for pt in (s.get("trend") or []):
            m = pt.get("month")
            if m:
                month_set.add(m)
    months = sorted(month_set, key=_month_sort_key)
    if horizon is not None and horizon >= 0:
        months = months[: horizon + 1]   # keep "Now" + `horizon` future months
    keep = set(months)

    sites_out: dict[str, dict] = {}
    region_members: dict[str, list] = {}
    network_members: list = []

    for sn, s in occ_sites.items():
        total_cube = _f(s.get("total_cube"))
        region     = s.get("region") or "Unknown"
        by_month: dict[str, float] = {}
        series: list[dict] = []
        for pt in (s.get("trend") or []):
            mo = pt.get("month")
            if not mo or mo not in keep:
                continue
            loc_cube = _f(pt.get("loc_cube"))
            util     = _f(pt.get("util_pct"))
            by_month[mo] = loc_cube
            series.append({
                "month":    mo,
                "loc_cube": round(loc_cube, 1),
                "util_pct": round(util, 1),
                "status":   status_for(util),
            })
        series.sort(key=lambda r: _month_sort_key(r["month"]))

        cur_pct = _f(s.get("current_pct"))
        sites_out[sn] = {
            "region":         region,
            "code":           s.get("code") or "",
            "total_cube":     round(total_cube, 1),
            "current_pct":    round(cur_pct, 1),
            "current_status": s.get("current_status") or status_for(cur_pct),
            "series":         series,
        }
        member = {"total_cube": total_cube, "by_month": by_month}
        region_members.setdefault(region, []).append(member)
        network_members.append(member)

    regions_out = {
        r: {"series": _rollup_series(months, members)}
        for r, members in region_members.items()
    }
    network_series = _rollup_series(months, network_members)

    return {
        "generated_at":   _dt.date.today().isoformat(),
        "months":         months,
        "thresholds":     THRESHOLDS,
        "network":        {"series": network_series},
        "regions":        regions_out,
        "sites":          sites_out,
        "site_count":     len(sites_out),
        "horizon_months": max(0, len(months) - 1),
    }


# ═══════════════════════════════════════════════════════════════════════════
# PHASE 2 — Scenario simulation (launch / exit / move / resize)
# ═══════════════════════════════════════════════════════════════════════════
#
# A scenario is the baseline with a list of interventions applied, rolled
# forward on the same anchored loc-cube substrate so the diff is apples-to-
# apples. Interventions (each a dict, `effective_month` is a month label from
# the axis, e.g. "Sep 2026", or "Now"):
#
#   {type:"launch",  site, region, capacity_cube, effective_month}
#   {type:"exit",    site, redistribute:"auto"|[target_sites], effective_month}
#   {type:"move",    from_site, to_site, user_id, fraction=1.0, effective_month}
#   {type:"resize",  site, capacity_cube, effective_month}
#
# Moves operate at merchant grain: a merchant's loc-cube (product cube ×
# source overhead ratio) is subtracted from the source and added to the
# destination, re-scaled by the destination's overhead ratio (same product,
# different storage efficiency). Exits lump the site's projected loc-cube at
# each month and redistribute it across targets (or all open sites) weighted
# by remaining headroom — a merchant-level exit solver is Phase 3.

_INTERVENTION_PRIORITY = {"launch": 0, "resize": 1, "move": 2, "exit": 3}


def _extract_working(occ: dict):
    """Build the mutable per-site working model from a build_site_occupancy
    payload. Returns (states, months).

    states[name] = {
      region, code, current_pct, current_status, overhead_ratio, total_cube,
      by_month:      {month: loc_cube},          # canonical anchored site series
      cap_by_month:  {month: capacity_cube},     # constant = total_cube initially
      merchants:     {uid: {company, by_month:{month: loc_cube}}},
    }
    Merchant loc-cube = detail "Vol Cuft" (product cube) × site overhead ratio,
    so a site's merchants sum to (approximately) its anchored loc-cube.
    """
    occ_sites = occ.get("sites", {}) or {}
    month_set: set[str] = set()
    for s in occ_sites.values():
        for pt in (s.get("trend") or []):
            if pt.get("month"):
                month_set.add(pt["month"])
    months = sorted(month_set, key=_month_sort_key)

    states: dict[str, dict] = {}
    for nm, s in occ_sites.items():
        tc = _f(s.get("total_cube"))
        oh = _f(s.get("overhead_ratio")) or 1.0
        by_month = {}
        for pt in (s.get("trend") or []):
            mo = pt.get("month")
            if mo:
                by_month[mo] = _f(pt.get("loc_cube"))
        merchants = {}
        for uid, d in (s.get("detail") or {}).items():
            mb = {}
            for row in (d.get("rows") or []):
                mo = row.get("month")
                if mo is None:
                    continue
                mb[mo] = _f(row.get("Vol Cuft")) * oh
            merchants[str(uid)] = {"company": d.get("company") or f"User {uid}", "by_month": mb}
        states[nm] = {
            "region":         s.get("region") or "Unknown",
            "code":           s.get("code") or "",
            "current_pct":    _f(s.get("current_pct")),
            "current_status": s.get("current_status") or status_for(_f(s.get("current_pct"))),
            "overhead_ratio": oh,
            "total_cube":     tc,
            "by_month":       by_month,
            "cap_by_month":   {m: tc for m in months},
            "merchants":      merchants,
        }
    return states, months


def _series_from(by_month: dict, cap_by_month: dict, months: list[str]) -> list[dict]:
    out = []
    for m in months:
        occ = _f(by_month.get(m))
        cap = _f(cap_by_month.get(m))
        util = round(occ / cap * 100, 1) if cap > 0 else 0.0
        out.append({"month": m, "loc_cube": round(occ, 1), "total_cube": round(cap, 1),
                    "util_pct": util, "status": status_for(util)})
    return out


def _rollup_states(states: dict, months: list[str], region: str | None = None) -> list[dict]:
    out = []
    for m in months:
        occ = 0.0
        cap = 0.0
        for st in states.values():
            if region is not None and st["region"] != region:
                continue
            c = _f(st["cap_by_month"].get(m))
            if c <= 0:
                continue
            occ += _f(st["by_month"].get(m))
            cap += c
        util = round(occ / cap * 100, 1) if cap > 0 else 0.0
        out.append({"month": m, "loc_cube": round(occ, 1), "total_cube": round(cap, 1),
                    "util_pct": util, "status": status_for(util)})
    return out


def _redistribute(states: dict, exiting: str, month: str, displaced: float, targets) -> None:
    """Spread `displaced` loc-cube at `month` across candidate sites, weighted
    by remaining headroom (falls back to equal split when no headroom left)."""
    if isinstance(targets, list) and targets:
        cands = [s for s in targets if s in states and s != exiting]
    else:
        cands = [s for s in states if s != exiting
                 and _f(states[s]["cap_by_month"].get(month)) > 0]
    if not cands:
        return
    weights = []
    for s in cands:
        cap = _f(states[s]["cap_by_month"].get(month))
        occ = _f(states[s]["by_month"].get(month))
        weights.append(max(cap - occ, 0.0))
    total_w = sum(weights)
    if total_w <= 0:
        share = displaced / len(cands)
        for s in cands:
            states[s]["by_month"][month] = _f(states[s]["by_month"].get(month)) + share
        return
    for s, w in zip(cands, weights):
        states[s]["by_month"][month] = _f(states[s]["by_month"].get(month)) + displaced * (w / total_w)


def _apply(states: dict, months: list[str], interventions: list[dict]):
    """Return (new_states, human-readable notes) after applying interventions."""
    import copy
    st = copy.deepcopy(states)
    mi = {m: i for i, m in enumerate(months)}

    def _idx(label):
        return mi.get(label, 0)

    ivs = sorted(
        interventions or [],
        key=lambda v: (_idx(v.get("effective_month", "Now")),
                       _INTERVENTION_PRIORITY.get(v.get("type"), 9)),
    )
    notes: list[str] = []
    for v in ivs:
        t = v.get("type")
        em = v.get("effective_month", "Now")
        ei = _idx(em)
        active = [m for m in months if mi[m] >= ei]

        if t == "launch":
            site = v.get("site")
            if not site:
                continue
            cap = _f(v.get("capacity_cube"))
            reg = v.get("region") or "Unknown"
            if site not in st:
                st[site] = {"region": reg, "code": v.get("code") or "",
                            "current_pct": 0.0, "current_status": "Needs Fill",
                            "overhead_ratio": 1.0, "total_cube": cap,
                            "by_month": {m: 0.0 for m in months},
                            "cap_by_month": {m: 0.0 for m in months}, "merchants": {}}
            for m in months:
                st[site]["cap_by_month"][m] = cap if mi[m] >= ei else 0.0
                st[site]["by_month"].setdefault(m, 0.0)
            notes.append(f"Launch {site} ({reg}) at {em}: +{round(cap):,} cu ft capacity")

        elif t == "resize":
            site = v.get("site")
            if site in st:
                cap = _f(v.get("capacity_cube"))
                for m in active:
                    st[site]["cap_by_month"][m] = cap
                notes.append(f"Resize {site} at {em}: capacity → {round(cap):,} cu ft")

        elif t == "move":
            src, dst = v.get("from_site"), v.get("to_site")
            uid = str(v.get("user_id"))
            frac = _f(v.get("fraction")) or 1.0
            if src in st and dst in st and uid in st[src]["merchants"]:
                mer = st[src]["merchants"][uid]
                src_oh = st[src]["overhead_ratio"] or 1.0
                dst_oh = st[dst]["overhead_ratio"] or 1.0
                scale = (dst_oh / src_oh) if src_oh > 0 else 1.0
                for m in active:
                    lc = _f(mer["by_month"].get(m)) * frac
                    if lc == 0:
                        continue
                    st[src]["by_month"][m] = _f(st[src]["by_month"].get(m)) - lc
                    st[dst]["by_month"][m] = _f(st[dst]["by_month"].get(m)) + lc * scale
                st[dst]["merchants"][uid] = {
                    "company": mer["company"],
                    "by_month": {m: _f(mer["by_month"].get(m)) * frac * scale for m in months},
                }
                notes.append(f"Move {mer['company']} {src}→{dst} at {em}")

        elif t == "exit":
            site = v.get("site")
            if site in st:
                targets = v.get("redistribute")
                moved = 0.0
                for m in active:
                    displaced = _f(st[site]["by_month"].get(m))
                    st[site]["by_month"][m] = 0.0
                    st[site]["cap_by_month"][m] = 0.0
                    if displaced > 0:
                        moved = max(moved, displaced)
                        _redistribute(st, site, m, displaced, targets)
                tgt = "auto" if not (isinstance(targets, list) and targets) else ", ".join(targets)
                notes.append(f"Exit {site} at {em}: redistribute up to {round(moved):,} cu ft ({tgt})")

    return st, notes


def _payload_from_states(states: dict, months: list[str]) -> dict:
    sites_out = {}
    regions_map: dict[str, list] = {}
    for nm, st in states.items():
        sites_out[nm] = {
            "region":         st["region"],
            "code":           st["code"],
            "total_cube":     round(st["total_cube"], 1),
            "current_pct":    round(st["current_pct"], 1),
            "current_status": st["current_status"],
            "series":         _series_from(st["by_month"], st["cap_by_month"], months),
        }
        regions_map.setdefault(st["region"], []).append(nm)
    regions_out = {
        r: {"series": _rollup_states({n: states[n] for n in names}, months)}
        for r, names in regions_map.items()
    }
    return {
        "months":  months,
        "network": {"series": _rollup_states(states, months)},
        "regions": regions_out,
        "sites":   sites_out,
    }


def _diff(base: dict, scen: dict, months: list[str]) -> dict:
    def _at_risk_site_months(p):
        return sum(1 for s in p["sites"].values()
                   for pt in s["series"] if pt["util_pct"] >= AT_RISK_PCT)

    b_net = {pt["month"]: pt["util_pct"] for pt in base["network"]["series"]}
    net_delta = [{
        "month":        pt["month"],
        "baseline_pct": b_net.get(pt["month"]),
        "scenario_pct": pt["util_pct"],
        "delta_pp":     round(pt["util_pct"] - _f(b_net.get(pt["month"])), 1),
    } for pt in scen["network"]["series"]]

    site_deltas = []
    for nm, s in scen["sites"].items():
        bs = base["sites"].get(nm)
        s_peak = max((pt["util_pct"] for pt in s["series"]), default=0.0)
        if not bs:
            site_deltas.append({"site": nm, "region": s["region"], "new": True,
                                "baseline_peak": None, "scenario_peak": round(s_peak, 1),
                                "delta_pp": None})
            continue
        b_peak = max((pt["util_pct"] for pt in bs["series"]), default=0.0)
        site_deltas.append({"site": nm, "region": s["region"],
                            "baseline_peak": round(b_peak, 1),
                            "scenario_peak": round(s_peak, 1),
                            "delta_pp": round(s_peak - b_peak, 1)})
    # closed sites (in baseline, gone/zero-capacity in scenario) still listed via scen sites
    site_deltas.sort(key=lambda x: abs(x["delta_pp"]) if x["delta_pp"] is not None else 999, reverse=True)

    return {
        "network": net_delta,
        "at_risk_site_months": {
            "baseline": _at_risk_site_months(base),
            "scenario": _at_risk_site_months(scen),
        },
        "sites": site_deltas,
    }


def simulate(occupancy_provider, interventions: list[dict]) -> dict:
    """Run a scenario: baseline + interventions on the shared anchored substrate.

    Returns {generated_at, months, thresholds, baseline, scenario, diff,
             interventions, notes, site_count}. `baseline` and `scenario` share
             the exact same shape as build_baseline's payload so the frontend
             can overlay them directly.
    """
    occ = occupancy_provider() or {}
    base_states, months = _extract_working(occ)
    scen_states, notes = _apply(base_states, months, interventions)

    base = _payload_from_states(base_states, months)
    scen = _payload_from_states(scen_states, months)
    diff = _diff(base, scen, months)

    return {
        "generated_at":  _dt.date.today().isoformat(),
        "months":        months,
        "thresholds":    THRESHOLDS,
        "baseline":      base,
        "scenario":      scen,
        "diff":          diff,
        "interventions": interventions or [],
        "notes":         notes,
        "site_count":    len(scen["sites"]),
    }


# ═══════════════════════════════════════════════════════════════════════════
# GLIDE PATH — PE (pallet-equivalent) view
# ═══════════════════════════════════════════════════════════════════════════
#
# A second lens on the same substrate that reconciles with the team's trusted
# "Glide path" spreadsheet view. Two differences from the heat-grid baseline:
#
#   1. PE metric — occupied PE = Σ(location_count × PE_factor) from the gastank
#      projected per-type location counts (NOT the overhead-scaled product cube
#      the loc-cube metric uses, which reads hotter). Total PE now prefers the
#      LIVE Total_PE_Capacity (site_occupancy.load_live_pe_capacity(), sourced
#      from build_momentum_overlay.py's site_reach_month — see
#      docs/gastank_v3_investigation_log.md Investigation 6) and falls back to
#      total_cube / 60 (self-admittedly ~3% off) only for a site missing from
#      that live source (e.g. a brand-new launch not yet in `historical`).
#   2. A per-site table with Total PE / Free Space / Contract + an expandable
#      per-merchant PE drill-down grouped Pipeline / Existing (From-exits is
#      layered on the frontend from the active scenario's moves).
#
# PE factors — single source of truth in backend/pe_factors.py.
# build_site_occupancy only surfaces the 5 TYPE_TABS types, so PE is computed
# from those; rarer variants (RingBin, etc.) simply don't appear.
from backend.pe_factors import PE_FACTORS, CUFT_PER_PE, pe_factor_for  # noqa: F401


def _pe_from_types(d, site: str | None = None) -> float:
    """Σ(location_count × PE_factor) over a {type: count} dict.

    `site` is required for correctness wherever it is known: a type NAME is not
    always the same physical thing at every FC. ABE-5's BulkPallet locations
    are double-pallet (2 PE), not the network's 4 — without the site the glide
    path read 18,874 PE there against a 14,776-PE live capacity, i.e. over
    100% full on arithmetic alone, while the GlidePath export said 9,466.
    """
    if not d:
        return 0.0
    tot = 0.0
    for t, factor in PE_FACTORS.items():
        v = d.get(t)
        if v:
            tot += _f(v) * (pe_factor_for(site, t) if site else factor)
    return tot


def build_glidepath(occ_payload: dict, planning_data: dict | None = None,
                    live_pe_capacity: dict | None = None) -> dict:
    """Per-site PE glide-path table. `occ_payload` = build_site_occupancy output;
    `planning_data` supplies contract (close) dates; `live_pe_capacity` (from
    site_occupancy.load_live_pe_capacity(), keyed by SiteName) supplies the
    live Total PE capacity — falls back to total_cube/60 for a site missing
    from it. Returns per-site monthly loc-util% AND pe-util% (frontend
    toggles), Total PE, Free Space, plus capacity-weighted region/network
    rollups for both metrics."""
    occ_sites = occ_payload.get("sites", {}) or {}
    plan_sites = (planning_data or {}).get("sites", {}) or {}
    live_pe_capacity = live_pe_capacity or {}

    month_set: set[str] = set()
    for s in occ_sites.values():
        for pt in (s.get("trend") or []):
            if pt.get("month"):
                month_set.add(pt["month"])
    months = sorted(month_set, key=_month_sort_key)

    sites_out: dict[str, dict] = {}
    region_members: dict[str, list] = {}
    for nm, s in occ_sites.items():
        total_cube = _f(s.get("total_cube"))
        _live_cap = live_pe_capacity.get(nm)
        total_pe = (_live_cap if _live_cap and _live_cap > 0
                    else (total_cube / CUFT_PER_PE if total_cube > 0 else 0.0))
        ps = plan_sites.get(nm) or {}
        contract = str(ps.get("close_date") or ps.get("contractual_end_date") or "")[:10]
        by_month = {pt["month"]: pt for pt in (s.get("trend") or []) if pt.get("month")}

        series = []
        pe_now = None
        for m in months:
            pt = by_month.get(m)
            if not pt:
                series.append({"month": m})
                continue
            loc_cube = _f(pt.get("loc_cube"))
            loc_util = _f(pt.get("util_pct"))
            pe_occ = _pe_from_types(pt.get("by_type"), nm)
            pe_util = (pe_occ / total_pe * 100) if total_pe > 0 else 0.0
            if m == "Now":
                pe_now = pe_occ
            series.append({"month": m, "loc_cube": round(loc_cube, 1),
                           "loc_util_pct": round(loc_util, 1),
                           "pe_occupied": round(pe_occ, 1),
                           "pe_util_pct": round(pe_util, 1)})
        if pe_now is None:
            pe_now = next((x.get("pe_occupied", 0.0) for x in series if "pe_occupied" in x), 0.0)

        sites_out[nm] = {
            "region":         s.get("region") or "Unknown",
            "code":           s.get("code") or "",
            "total_pe":       round(total_pe),
            "total_cube":     round(total_cube, 1),
            "contract_date":  contract if contract not in ("None", "NaT", "nan") else "",
            "free_pe":        round(total_pe - (pe_now or 0.0)),
            "current_pct":    round(_f(s.get("current_pct")), 1),
            "current_status": s.get("current_status") or "",
            "series":         series,
        }
        region_members.setdefault(s.get("region") or "Unknown", []).append(nm)

    def _rollup(names):
        tot_pe = sum(_f(sites_out[n]["total_pe"]) for n in names)
        tot_cube = sum(_f(sites_out[n]["total_cube"]) for n in names)
        out = []
        for i, m in enumerate(months):
            pe_occ = 0.0
            loc_cube = 0.0
            for n in names:
                pt = sites_out[n]["series"][i]
                pe_occ += _f(pt.get("pe_occupied"))
                loc_cube += _f(pt.get("loc_cube"))
            out.append({"month": m,
                        "pe_util_pct": round(pe_occ / tot_pe * 100, 1) if tot_pe > 0 else 0.0,
                        "loc_util_pct": round(loc_cube / tot_cube * 100, 1) if tot_cube > 0 else 0.0})
        return {"total_pe": round(tot_pe), "series": out}

    regions_out = {r: _rollup(ns) for r, ns in region_members.items()}
    network_out = _rollup(list(sites_out.keys()))

    return {
        "generated_at":   _dt.date.today().isoformat(),
        "months":         months,
        "thresholds":     THRESHOLDS,
        "cuft_per_pe":    CUFT_PER_PE,
        "sites":          sites_out,
        "regions":        regions_out,
        "network":        network_out,
        "site_count":     len(sites_out),
        "horizon_months": max(0, len(months) - 1),
    }


_BUCKET_BADGE = {"pipeline_only": "Pipeline", "new_lite": "New (light)",
                 "established": "Existing", "deadwood": "Deadwood"}


def glidepath_merchants(occ_payload: dict, site: str) -> dict:
    """Per-merchant month-over-month PE at one site, grouped Pipeline / Existing,
    each merchant with a PE series + MoM deltas + bucket badge (+ 'lands <month>'
    for pipeline arrivals). From-exits/consolidation is layered on the frontend
    from the active scenario's move interventions."""
    s = (occ_payload.get("sites") or {}).get(site) or {}
    detail = s.get("detail") or {}

    month_set: set[str] = set()
    for d in detail.values():
        for r in (d.get("rows") or []):
            if r.get("month"):
                month_set.add(r["month"])
    months = sorted(month_set, key=_month_sort_key)

    groups: dict[str, list] = {"pipeline": [], "existing": []}
    for uid, d in detail.items():
        rows = {r.get("month"): r for r in (d.get("rows") or []) if r.get("month")}
        pe_by_month = {m: round(_pe_from_types(rows.get(m), site), 1) for m in months}
        peak = max(pe_by_month.values(), default=0.0)
        if peak <= 0:
            continue  # skip merchants with no projected footprint at this site
        bucket = (d.get("bucket") or "").lower()
        grp = "pipeline" if bucket == "pipeline_only" else "existing"
        lands = None
        if grp == "pipeline":
            for m in months:
                if m != "Now" and pe_by_month.get(m, 0.0) > 0:
                    lands = m
                    break
        series = []
        prev = None
        for m in months:
            pe = pe_by_month.get(m, 0.0)
            series.append({"month": m, "pe": pe,
                           "delta": None if prev is None else round(pe - prev, 1)})
            prev = pe
        groups[grp].append({
            "user_id": uid, "company": d.get("company") or f"User {uid}",
            "bucket": bucket, "badge": _BUCKET_BADGE.get(bucket, ""),
            "lands": lands, "pe_now": pe_by_month.get("Now", 0.0),
            "peak_pe": round(peak, 1), "series": series,
        })

    for lst in groups.values():
        lst.sort(key=lambda r: r["peak_pe"], reverse=True)

    def _summ(lst):
        return {"count": len(lst), "pe_now": round(sum(r["pe_now"] for r in lst), 1),
                "merchants": lst}

    return {"site": site, "months": months,
            "pipeline": _summ(groups["pipeline"]),
            "existing": _summ(groups["existing"])}


# ═══════════════════════════════════════════════════════════════════════════
# PHASE 3 — Auto-rebalance (relief plan) + action queue
# ═══════════════════════════════════════════════════════════════════════════
#
# Expansion-first relief: for every site whose PE% peaks at/above the target
# (default 85%), propose the minimum capacity expansion that pulls the peak
# month back under target — UNLESS the site is closing within the horizon, in
# which case expanding is pointless, so fall back to moving its biggest
# merchants out to the highest-headroom non-closing site (same region first).
# Runs on the PE metric (occupied PE ÷ Total PE) so it does NOT chase the
# loc-cube false-red. Emits scenario-ready `proposals` (drop straight into the
# intervention list) plus a dated, ranked `actions` queue and an `unrelievable`
# list for anything the network can't absorb.

def _ceil(x: float) -> int:
    i = int(x)
    return i + 1 if x > i else i


def _ym(contract_date: str):
    """'YYYY-MM-DD' → YYYYMM int, or None."""
    if not contract_date or len(contract_date) < 7:
        return None
    try:
        return int(contract_date[:4]) * 100 + int(contract_date[5:7])
    except (TypeError, ValueError):
        return None


def build_relief_plan(glidepath: dict, occ_payload: dict, target_pct: float = AT_RISK_PCT) -> dict:
    """Expansion-first auto-rebalance over the PE glide-path. Returns
    {proposals, actions, unrelievable, summary} — proposals are intervention
    dicts ready to run through simulate()."""
    months = glidepath.get("months", []) or []
    sites = glidepath.get("sites", {}) or {}
    occ_sites = occ_payload.get("sites", {}) or {}
    if not months:
        return {"generated_at": _dt.date.today().isoformat(), "target_pct": target_pct,
                "months": [], "proposals": [], "actions": [], "unrelievable": [],
                "summary": {"at_risk_sites": 0, "expansions": 0, "moves": 0, "unrelievable": 0,
                            "total_pe_added": 0}}

    last_key = _month_sort_key(months[-1])

    def _closing_within(s) -> bool:
        cym = _ym(s.get("contract_date") or "")
        return cym is not None and cym <= last_key

    # Destination headroom = Total PE − worst-case (peak) occupied PE, so we
    # never route a merchant into a site that itself peaks over capacity.
    dest_free: dict[str, float] = {}
    for n, s in sites.items():
        peak_occ = max((_f(p.get("pe_occupied")) for p in s["series"]), default=0.0)
        dest_free[n] = max(_f(s.get("total_pe")) - peak_occ, 0.0)

    tf = target_pct / 100.0
    proposals, actions, unrelievable = [], [], []
    at_risk = n_exp = n_mv = 0
    total_pe_added = 0.0

    ranked = sorted(sites.items(),
                    key=lambda kv: max((_f(p.get("pe_util_pct")) for p in kv[1]["series"]), default=0.0),
                    reverse=True)
    for name, s in ranked:
        series = s["series"]
        total_pe = _f(s.get("total_pe"))
        peak_util = max((_f(p.get("pe_util_pct")) for p in series), default=0.0)
        if peak_util < target_pct:
            continue
        at_risk += 1
        peak_pt = max(series, key=lambda p: _f(p.get("pe_util_pct")))
        peak_occ = _f(peak_pt.get("pe_occupied"))
        cross = next((p["month"] for p in series if _f(p.get("pe_util_pct")) >= target_pct), months[0])
        region = s.get("region", "Unknown")

        if not _closing_within(s) and total_pe > 0:
            # ── expansion ────────────────────────────────────────────────
            add_pe = max(_ceil(peak_occ / tf - total_pe), 0)
            if add_pe > 0:
                proposals.append({"type": "resize", "site": name,
                                  "capacity_cube": round((total_pe + add_pe) * CUFT_PER_PE),
                                  "effective_month": cross, "_auto": True, "_reason": "expansion",
                                  "_label": f"{name} +{add_pe} PE"})
                actions.append({"site": name, "region": region, "month": cross, "kind": "expand",
                                "detail": f"+{add_pe:,} PE (→ {round(total_pe + add_pe):,})",
                                "pe_before": round(peak_util), "pe_after": round(target_pct),
                                "reason": "over capacity"})
                total_pe_added += add_pe
                n_exp += 1
        else:
            # ── moves fallback (closing site) ────────────────────────────
            need = peak_occ - total_pe * tf
            det = (occ_sites.get(name, {}) or {}).get("detail", {}) or {}
            mlist = []
            for uid, d in det.items():
                row = next((r for r in (d.get("rows") or []) if r.get("month") == peak_pt["month"]), None)
                pe = _pe_from_types(row, name) if row else 0.0
                if pe > 0:
                    mlist.append((uid, d.get("company") or f"User {uid}", pe))
            mlist.sort(key=lambda x: x[2], reverse=True)  # biggest first → fewest moves
            moved = 0.0
            for uid, comp, pe in mlist:
                if moved >= need:
                    break
                cands = [n2 for n2 in dest_free
                         if n2 != name and dest_free[n2] > 0 and not _closing_within(sites[n2])]
                if not cands:
                    break
                same = [c for c in cands if sites[c].get("region") == region]
                pool = same or cands
                dest = max(pool, key=lambda c: dest_free[c])
                proposals.append({"type": "move", "from_site": name, "to_site": dest, "user_id": uid,
                                  "effective_month": cross, "_auto": True, "_reason": "consolidation",
                                  "_label": comp})
                actions.append({"site": name, "region": region, "month": cross, "kind": "move",
                                "detail": f"{comp} → {dest} ({round(pe):,} PE)",
                                "pe_before": round(peak_util), "pe_after": None,
                                "reason": "site closing — consolidate"})
                dest_free[dest] = max(dest_free[dest] - pe, 0.0)
                moved += pe
                n_mv += 1
            if moved < need:
                unrelievable.append({"site": name, "region": region, "peak_pct": round(peak_util),
                                     "shortfall_pe": round(need - moved),
                                     "reason": "closing — insufficient network headroom"})

    actions.sort(key=lambda a: (_month_sort_key(a["month"]), -(a.get("pe_before") or 0)))

    return {
        "generated_at": _dt.date.today().isoformat(),
        "target_pct":   target_pct,
        "months":       months,
        "proposals":    proposals,
        "actions":      actions,
        "unrelievable": unrelievable,
        "summary": {"at_risk_sites": at_risk, "expansions": n_exp, "moves": n_mv,
                    "unrelievable": len(unrelievable), "total_pe_added": round(total_pe_added)},
    }
