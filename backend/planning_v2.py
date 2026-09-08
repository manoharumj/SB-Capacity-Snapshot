"""
Planning sandbox — overlays pipeline reconciliation + concentration callouts on
top of the existing build_planning_data() output.

Three ideas, two from the MDW-11 capacity brief and one from build_gastank_v2:

  1. OVERDUE PIPELINE RECONCILIATION
     Pipeline rows whose expected_arrival is in the past, classified by joining
     against user_site_history:
       LIVE             — UserId currently has stored cube at the site
       WAS LIVE, ZEROED — Had cube in the last 14d but is now 0
       PENDING          — Never appeared in stored history; <60d overdue
       STUCK            — Never appeared; >=60d overdue (likely abandoned)
       NO USER ID       — Pipeline row has no UserId to match
     The PENDING/STUCK volumes are real cube the existing planning view counts
     as committed inbound — the reconciliation lets us subtract them or flag.

  2. PIPELINE CONCENTRATION
     Top-2 share of incoming pipeline cube per site. "MDW-11: Jones Soda +
     Chronos = 98% of incoming" surfaces single-merchant fragility risk that a
     status-only view (At Risk / On Track) can't show.

  3. GASTANK BUCKET OVERLAY (added later — see _load_v2_lookups)
     Each (site, UserId) is bucketed by build_gastank_v2.py as Established /
     New_lite / Pipeline_only / Deadwood. We surface that classification two
     ways:
       (a) on each overdue row, so STUCK + bucket=pipeline_only (clean phantom)
           is distinguishable from STUCK + bucket=deadwood (merchant has stuck
           inventory at the site, not just pipeline hygiene).
       (b) per-site Deadwood callout: tenured merchants with zero outbound for
           90+ days. Their cube is real on-site occupancy, but it's frozen —
           ops can't outbound their way out, so it's a different action class
           than At Risk (chase merchant to ship/exit).

Returned shape: the existing planning payload with three new keys on each site:
  sites[name].reconciliation = {verdict_counts, rows, stuck_pes, ...}
  sites[name].concentration  = {total_pipeline_cube, top2_share_pct, top2_companies}
  sites[name].deadwood       = {cube, merchant_count, pct, merchants[]}
Plus a top-level "sandbox" block with network rollups, fragile-sites list,
deadwood-sites list, and a gastank_status block with V2 file freshness.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from datetime import date
from pathlib import Path

from backend.status import (
    AT_RISK_PCT, WATCH_PCT,
    status_for as _status,
)

logger = logging.getLogger(__name__)

PENDING_DAYS     = 14
STUCK_DAYS       = 60
FRAGILE_TOP2_PCT = 75   # top-2 share at/above which a site's pipeline is "fragile"
DEADWOOD_PCT     = 5    # surface per-site deadwood callout when ≥ this % of capacity

VERDICT_ORDER = {
    "STUCK":            0,
    "PENDING":          1,
    "WAS LIVE, ZEROED": 2,
    "LIVE":             3,
    "NO USER ID":       4,
}

# ── Gastank bucket lookup ────────────────────────────────────────────────
# Sourced from data/gastank_v3.xlsx 'export' sheet (built by
# build_gastank_v2.py — module name kept, output branded "v3"). The lookup is
# cached in this module and invalidated by file mtime — no need to re-read on
# every request.
_V2_PATH = Path(__file__).resolve().parent.parent / "data" / "gastank_v3.xlsx"
_v2_cache_lock = threading.Lock()
_v2_cache: dict = {"mtime": None, "buckets": {}, "stored": {}, "missing": True,
                    "path": str(_V2_PATH), "error": None}


def _load_v2_lookups() -> dict:
    """Return module-level dict with:
        buckets[(SiteName, UserId)] -> "established"|"new_lite"|"pipeline_only"|"deadwood"
        stored[(SiteName, UserId)]  -> {company, cube, units, tenure}
        mtime, missing, path, error — diagnostic fields for the gastank_status banner

    File missing or unreadable returns the cache untouched with missing=True.
    Thread-safe: the lock guards the rebuild path; readers get a snapshot copy.
    """
    try:
        if not _V2_PATH.exists():
            with _v2_cache_lock:
                _v2_cache.update({"mtime": None, "buckets": {}, "stored": {},
                                  "missing": True, "error": None})
                return _v2_cache.copy()
        mtime = _V2_PATH.stat().st_mtime
        with _v2_cache_lock:
            if _v2_cache["mtime"] == mtime and not _v2_cache["missing"]:
                return _v2_cache.copy()

        import pandas as pd
        df = pd.read_excel(
            _V2_PATH, sheet_name="export", engine="openpyxl",
            usecols=["SiteName", "UserId", "CompanyName", "bucket",
                     "VolumeStored", "StoredUnits", "Merchant_Tenure"],
        )
        df = df[df["UserId"].notna() & df["SiteName"].notna()]
        df["UserId"] = df["UserId"].astype("Int64")
        buckets: dict[tuple, str]  = {}
        stored:  dict[tuple, dict] = {}
        for _, r in df.iterrows():
            try:
                uid = int(r["UserId"])
            except (TypeError, ValueError):
                continue
            key = (str(r["SiteName"]), uid)
            buckets[key] = (str(r.get("bucket") or "")).strip().lower()
            stored[key]  = {
                "company": str(r.get("CompanyName") or ""),
                "cube":    float(r.get("VolumeStored") or 0),
                "units":   float(r.get("StoredUnits")  or 0),
                "tenure":  str(r.get("Merchant_Tenure") or ""),
            }
        with _v2_cache_lock:
            _v2_cache.update({"mtime": mtime, "buckets": buckets, "stored": stored,
                              "missing": False, "error": None})
            return _v2_cache.copy()
    except Exception as e:
        logger.warning("gastank_v3 lookup load failed: %s", e)
        with _v2_cache_lock:
            _v2_cache.update({"missing": True, "error": str(e)})
            return _v2_cache.copy()


def _classify(days_overdue: int, user_id, site: str,
              cube_lookup: dict) -> str | None:
    if days_overdue <= 0:
        return None
    if not user_id or str(user_id) in ("0", "None", "nan"):
        return "NO USER ID"
    cube = cube_lookup.get((int(user_id), site))
    if cube is None:
        return "STUCK" if days_overdue >= STUCK_DAYS else "PENDING"
    if cube > 0:
        return "LIVE"
    return "WAS LIVE, ZEROED"


def build_reconciliation(merchant_pipeline: list, user_site_history: list,
                         today_str: str,
                         bucket_lookup: dict | None = None) -> dict:
    """
    Returns dict[site_name] -> {
      verdict_counts: {verdict: count},
      rows:           [{company, verdict, bucket, stage, arrival, days_overdue,
                        pipeline_pes, pipeline_cube}],
      stuck_pes/cube, pending_pes/cube, was_live_pes/cube,
      phantom_pipeline_only_cube  — STUCK+PENDING with V2 bucket=pipeline_only
                                    (real phantom: no live storage anywhere)
      phantom_unclassified_cube   — STUCK+PENDING without V2 bucket info (V2
                                    file missing/stale or row not in export)
    }
    bucket_lookup is the (site, uid) -> bucket map from _load_v2_lookups().
    """
    bucket_lookup = bucket_lookup or {}
    # Latest-weekstart stored cube per (UserId, SiteName)
    latest: dict[tuple, tuple[str, float]] = {}
    for r in user_site_history or []:
        try:
            uid = int(r.get("UserId") or 0)
        except (TypeError, ValueError):
            continue
        if uid <= 0:
            continue
        site = r.get("SiteName") or ""
        if not site:
            continue
        wk = str(r.get("weekstart") or "")[:10]
        cube = float(r.get("Product_cube_stored") or 0)
        # Aggregate across TypeIds for the same week
        key = (uid, site)
        cur = latest.get(key)
        if cur is None or wk > cur[0]:
            latest[key] = (wk, cube)
        elif wk == cur[0]:
            latest[key] = (wk, cur[1] + cube)
    cube_lookup = {k: v[1] for k, v in latest.items()}

    today = date.fromisoformat(today_str)
    out: dict[str, dict] = defaultdict(lambda: {
        "verdict_counts":             {},
        "rows":                       [],
        "stuck_pes":                  0.0, "stuck_cube":   0.0,
        "pending_pes":                0.0, "pending_cube": 0.0,
        "was_live_pes":               0.0, "was_live_cube": 0.0,
        "phantom_pipeline_only_cube": 0.0,
        "phantom_unclassified_cube":  0.0,
    })

    for row in merchant_pipeline or []:
        site = row.get("SiteName") or ""
        if not site:
            continue
        arrival = str(row.get("expected_arrival") or "")[:10]
        if not arrival or arrival in ("None", "NaT", "nan"):
            continue
        try:
            arr_d = date.fromisoformat(arrival)
        except ValueError:
            continue
        days_od = (today - arr_d).days
        if days_od <= 0:
            continue

        verdict = _classify(days_od, row.get("UserId"), site, cube_lookup)
        if not verdict:
            continue

        cube = float(row.get("EstimatedCube") or 0)
        pes  = float(row.get("PEs") or 0)
        # Look up the gastank bucket for this (site, UserId). Empty string when
        # the gastank_v3 file is missing or the row isn't in its export sheet —
        # the UI shows "—" for those.
        try:
            uid_int = int(row.get("UserId") or 0)
        except (TypeError, ValueError):
            uid_int = 0
        bucket = bucket_lookup.get((site, uid_int), "") if uid_int else ""

        rec  = out[site]
        rec["verdict_counts"][verdict] = rec["verdict_counts"].get(verdict, 0) + 1
        rec["rows"].append({
            "company":       row.get("CompanyName") or f"User {row.get('UserId')}",
            "user_id":       row.get("UserId"),
            "verdict":       verdict,
            "bucket":        bucket,
            "stage":         row.get("stage") or "",
            "arrival":       arrival,
            "days_overdue":  days_od,
            "pipeline_pes":  round(pes),
            "pipeline_cube": round(cube),
        })
        if verdict == "STUCK":
            rec["stuck_pes"]  += pes
            rec["stuck_cube"] += cube
        elif verdict == "PENDING":
            rec["pending_pes"]  += pes
            rec["pending_cube"] += cube
        elif verdict == "WAS LIVE, ZEROED":
            rec["was_live_pes"]  += pes
            rec["was_live_cube"] += cube
        # Phantom split: STUCK+PENDING land in pipeline_only (clean) or
        # unclassified (V2 missing / row not found). Other buckets at this
        # verdict are surprising — log and treat as unclassified to avoid
        # double-counting against the clean cube.
        if verdict in ("STUCK", "PENDING"):
            if bucket == "pipeline_only":
                rec["phantom_pipeline_only_cube"] += cube
            else:
                rec["phantom_unclassified_cube"] += cube

    for rec in out.values():
        rec["rows"].sort(key=lambda r: (VERDICT_ORDER.get(r["verdict"], 9),
                                        -r["days_overdue"]))
        rec["stuck_pes"]    = round(rec["stuck_pes"])
        rec["stuck_cube"]   = round(rec["stuck_cube"])
        rec["pending_pes"]  = round(rec["pending_pes"])
        rec["pending_cube"] = round(rec["pending_cube"])
        rec["was_live_pes"] = round(rec["was_live_pes"])
        rec["was_live_cube"] = round(rec["was_live_cube"])
        rec["phantom_pipeline_only_cube"] = round(rec["phantom_pipeline_only_cube"])
        rec["phantom_unclassified_cube"]  = round(rec["phantom_unclassified_cube"])

    return dict(out)


def build_deadwood(planning_data: dict, v2: dict) -> dict:
    """Per-site Deadwood: merchants with bucket=='deadwood' (>6mo tenure AND
    zero outbound across last 90d, per build_gastank_v2.classify_bucket).

    Returns dict[site_name] -> {
        cube:           sum of VolumeStored across deadwood merchants
        merchant_count: how many such merchants at the site
        pct:            cube / site total_cube × 100
        merchants:      top 10 by cube — [{user_id, company, cube, units, tenure}]
    }

    Empty when the V2 file is missing — caller treats that as "no callout."
    """
    out: dict[str, dict] = {}
    if v2.get("missing"):
        return out
    buckets = v2.get("buckets") or {}
    stored  = v2.get("stored") or {}
    sites_data = planning_data.get("sites", {})

    by_site: dict[str, list] = defaultdict(list)
    for (site, uid), bucket in buckets.items():
        if bucket != "deadwood":
            continue
        s = stored.get((site, uid), {})
        cube = float(s.get("cube") or 0)
        if cube <= 0:
            continue
        by_site[site].append({
            "user_id": uid,
            "company": s.get("company") or f"User {uid}",
            "cube":    round(cube),
            "units":   round(float(s.get("units") or 0)),
            "tenure":  s.get("tenure") or "",
        })

    for site, merchants in by_site.items():
        merchants.sort(key=lambda m: -m["cube"])
        total_cube = sum(m["cube"] for m in merchants)
        cap = float(sites_data.get(site, {}).get("total_cube", 0) or 0)
        out[site] = {
            "cube":           total_cube,
            "merchant_count": len(merchants),
            "pct":            round(total_cube / cap * 100, 1) if cap > 0 else 0.0,
            "merchants":      merchants[:10],
        }
    return out


def build_concentration(forecast_ts: dict) -> dict:
    """
    Per-site top-2 share of incoming pipeline cube. Aggregates merchant arrivals
    (from forecast-ts deltas) across the full 26-week horizon by company.
    """
    out: dict[str, dict] = {}
    for sn, site in forecast_ts.get("sites", {}).items():
        per_company: dict[str, float] = defaultdict(float)
        for d in site.get("deltas", []):
            for m in d.get("merchants", []) or []:
                cube = m.get("cube") or 0
                if cube > 0:
                    per_company[m.get("company") or "Unknown"] += cube
        total = sum(per_company.values())
        if total <= 0:
            continue
        ranked = sorted(per_company.items(), key=lambda x: -x[1])
        top2 = ranked[:2]
        top2_share = sum(c for _, c in top2) / total * 100
        out[sn] = {
            "total_pipeline_cube": round(total),
            "top2_share_pct":      round(top2_share, 1),
            "top2_companies":      [c for c, _ in top2],
            "top2_cube":           round(sum(c for _, c in top2)),
            "merchant_count":      len(ranked),
        }
    return out


def _clean_projection(worst_cube: float, occ_now: float, phantom_cube: float,
                       total_cube: float) -> tuple[float, float, float, float]:
    """
    Floor worst_cube at 0 first (planning's `_cumulative_pct` can return negative
    cube when organic regression decay outpaces ingest, which is unphysical).
    Then clean = max(worst_floored - phantom, 0). This keeps clean <= worst at
    both site and network levels.
    Returns (worst_cube_floored, worst_pct_floored, clean_cube, clean_pct).
    """
    if total_cube <= 0:
        return 0.0, 0.0, 0.0, 0.0
    worst_floored = max(worst_cube, 0.0)
    clean_cube    = max(worst_floored - phantom_cube, 0.0)
    return (round(worst_floored, 1), round(worst_floored / total_cube * 100, 1),
            round(clean_cube, 1),    round(clean_cube    / total_cube * 100, 1))


def build_planning_sandbox(forecast_ts: dict, planning_data: dict,
                           merchant_pipeline: list, user_site_history: list) -> dict:
    today = date.today().isoformat()
    v2    = _load_v2_lookups()
    recon = build_reconciliation(merchant_pipeline, user_site_history, today,
                                  bucket_lookup=v2.get("buckets") or {})
    conc  = build_concentration(forecast_ts)
    dead  = build_deadwood(planning_data, v2)

    # ── Per-site overlay: reconciliation, concentration, clean projections ──
    # Network-level worst/clean are derived from planning_data["network"] (which
    # is exit/opening-aware) rather than summed from per-site cubes — otherwise
    # sandbox's network %s diverge from /api/planning's whenever any site is
    # closing, opening, or has displaced volume.
    net_phantom_cube = 0.0

    phantom_only_at_risk_st = []  # worst At Risk but clean is not — pure pipeline-hygiene fix
    genuine_at_risk_st      = []  # clean is At Risk — real ops problem
    phantom_only_at_risk_mt = []
    genuine_at_risk_mt      = []

    for sn, sp in planning_data.get("sites", {}).items():
        r = recon.get(sn, {
            "verdict_counts": {}, "rows": [],
            "stuck_pes": 0, "stuck_cube": 0,
            "pending_pes": 0, "pending_cube": 0,
            "was_live_pes": 0, "was_live_cube": 0,
            "phantom_pipeline_only_cube": 0,
            "phantom_unclassified_cube":  0,
        })
        c = conc.get(sn, {
            "total_pipeline_cube": 0, "top2_share_pct": 0,
            "top2_companies": [], "top2_cube": 0, "merchant_count": 0,
        })
        dw = dead.get(sn, {
            "cube": 0, "merchant_count": 0, "pct": 0.0, "merchants": [],
        })
        sp["reconciliation"] = r
        sp["concentration"]  = c
        sp["deadwood"]       = dw

        phantom_cube = (r.get("stuck_cube", 0) or 0) + (r.get("pending_cube", 0) or 0)
        phantom_pes  = (r.get("stuck_pes",  0) or 0) + (r.get("pending_pes",  0) or 0)
        total_cap    = sp.get("total_cube", 0) or 0
        occ_now      = sp.get("occupied_now", 0) or 0

        # Clean = worst - phantom (both floored at 0)
        raw_worst_st_cube = sp["st"].get("w13_cube", 0)
        raw_worst_mt_cube = sp["mt"].get("w26_cube", 0)

        worst_st_cube, worst_st_pct, clean_st_cube, clean_st_pct = _clean_projection(
            raw_worst_st_cube, occ_now, phantom_cube, total_cap)
        worst_mt_cube, worst_mt_pct, clean_mt_cube, clean_mt_pct = _clean_projection(
            raw_worst_mt_cube, occ_now, phantom_cube, total_cap)

        worst_st_status = _status(worst_st_pct)
        worst_mt_status = _status(worst_mt_pct)
        clean_st_status = _status(clean_st_pct)
        clean_mt_status = _status(clean_mt_pct)

        sp["clean"] = {
            "phantom_cube":  round(phantom_cube),
            "phantom_pes":   round(phantom_pes),
            "st": {
                "clean_pct":      clean_st_pct,
                "clean_cube":     clean_st_cube,
                "worst_pct":      worst_st_pct,
                "worst_cube":     worst_st_cube,
                "phantom_delta_pp": round(worst_st_pct - clean_st_pct, 1),
                "clean_status":   clean_st_status,
                "worst_status":   worst_st_status,
            },
            "mt": {
                "clean_pct":      clean_mt_pct,
                "clean_cube":     clean_mt_cube,
                "worst_pct":      worst_mt_pct,
                "worst_cube":     worst_mt_cube,
                "phantom_delta_pp": round(worst_mt_pct - clean_mt_pct, 1),
                "clean_status":   clean_mt_status,
                "worst_status":   worst_mt_status,
            },
        }

        # Buckets for headline lists
        base = {
            "site":          sn,
            "region":        sp.get("region"),
            "current_pct":   sp.get("current_pct"),
            "phantom_cube":  round(phantom_cube),
            "phantom_pes":   round(phantom_pes),
            "stuck_count":   r["verdict_counts"].get("STUCK", 0),
            "pending_count": r["verdict_counts"].get("PENDING", 0),
        }
        if worst_st_status == "At Risk":
            entry = {**base, "clean_pct": clean_st_pct, "worst_pct": worst_st_pct,
                     "phantom_delta_pp": round(worst_st_pct - clean_st_pct, 1)}
            (genuine_at_risk_st if clean_st_status == "At Risk" else phantom_only_at_risk_st).append(entry)
        if worst_mt_status == "At Risk":
            entry = {**base, "clean_pct": clean_mt_pct, "worst_pct": worst_mt_pct,
                     "phantom_delta_pp": round(worst_mt_pct - clean_mt_pct, 1)}
            (genuine_at_risk_mt if clean_mt_status == "At Risk" else phantom_only_at_risk_mt).append(entry)

        net_phantom_cube += phantom_cube

    fragile_sites = sorted(
        [
            {
                "site":            sn,
                "top2_share_pct":  c["top2_share_pct"],
                "companies":       c["top2_companies"],
                "total_cube":      c["total_pipeline_cube"],
                "merchant_count":  c["merchant_count"],
            }
            for sn, c in conc.items()
            if c["top2_share_pct"] >= FRAGILE_TOP2_PCT and c["merchant_count"] >= 2 and c["total_pipeline_cube"] > 0
        ],
        key=lambda x: -x["top2_share_pct"],
    )

    stuck_sites = sorted(
        [
            {
                "site":          sn,
                "stuck_count":   r["verdict_counts"].get("STUCK", 0),
                "stuck_pes":     r["stuck_pes"],
                "stuck_cube":    r["stuck_cube"],
                "pending_count": r["verdict_counts"].get("PENDING", 0),
                "pending_pes":   r["pending_pes"],
                "pending_cube":  r["pending_cube"],
                "phantom_cube":  r["stuck_cube"] + r["pending_cube"],
                "phantom_pes":   r["stuck_pes"]  + r["pending_pes"],
                "phantom_pipeline_only_cube": r.get("phantom_pipeline_only_cube", 0),
                "phantom_unclassified_cube":  r.get("phantom_unclassified_cube", 0),
            }
            for sn, r in recon.items()
            if (r["verdict_counts"].get("STUCK", 0) + r["verdict_counts"].get("PENDING", 0)) > 0
        ],
        key=lambda x: (-x["phantom_cube"], -x["stuck_count"]),
    )

    deadwood_sites = sorted(
        [
            {
                "site":           sn,
                "cube":           d["cube"],
                "merchant_count": d["merchant_count"],
                "pct":            d["pct"],
                "merchants":      d["merchants"],
            }
            for sn, d in dead.items()
            if d["cube"] > 0
        ],
        # Surface biggest absolute deadwood first; tie-break on pct so a small
        # site with 80% deadwood beats a large site with 0.5% deadwood at the
        # same cube count.
        key=lambda x: (-x["cube"], -x["pct"]),
    )

    # Worst = planning's exit-aware network projection (the value /api/planning shows).
    # Clean = worst minus phantom share, where phantom share is phantom_cube against
    # the same exit-aware effective capacity. This keeps sandbox and planning %s
    # reconciled and makes the phantom delta a pure subtraction.
    net = planning_data.get("network", {})
    worst_w13 = float(net.get("w13_pct", 0) or 0)
    worst_w26 = float(net.get("w26_pct", 0) or 0)
    eff_cap_st = float(net.get("eff_cap_st", 0) or 0)
    eff_cap_mt = float(net.get("eff_cap_mt", 0) or 0)

    phantom_pct_st = (net_phantom_cube / eff_cap_st * 100) if eff_cap_st > 0 else 0.0
    phantom_pct_mt = (net_phantom_cube / eff_cap_mt * 100) if eff_cap_mt > 0 else 0.0

    network_worst_w13 = round(worst_w13, 1)
    network_worst_w26 = round(worst_w26, 1)
    network_clean_w13 = max(round(worst_w13 - phantom_pct_st, 1), 0.0)
    network_clean_w26 = max(round(worst_w26 - phantom_pct_mt, 1), 0.0)

    network_deadwood_cube = sum(d["cube"] for d in dead.values())
    network_deadwood_count = sum(d["merchant_count"] for d in dead.values())
    network_phantom_pipeline_only = sum(r.get("phantom_pipeline_only_cube", 0) for r in recon.values())
    network_phantom_unclassified  = sum(r.get("phantom_unclassified_cube",  0) for r in recon.values())

    planning_data["sandbox"] = {
        "generated_at": today,
        "sales_track": {
            # what to chase down with revenue/sales — phantom = stuck + pending cube
            # the existing /api/planning is silently counting as committed inbound
            "stuck_count":     sum(r["verdict_counts"].get("STUCK", 0)            for r in recon.values()),
            "pending_count":   sum(r["verdict_counts"].get("PENDING", 0)          for r in recon.values()),
            "was_live_count":  sum(r["verdict_counts"].get("WAS LIVE, ZEROED", 0) for r in recon.values()),
            "live_count":      sum(r["verdict_counts"].get("LIVE", 0)             for r in recon.values()),
            "no_user_count":   sum(r["verdict_counts"].get("NO USER ID", 0)       for r in recon.values()),
            "stuck_pes":       sum(r["stuck_pes"]    for r in recon.values()),
            "stuck_cube":      sum(r["stuck_cube"]   for r in recon.values()),
            "pending_pes":     sum(r["pending_pes"]  for r in recon.values()),
            "pending_cube":    sum(r["pending_cube"] for r in recon.values()),
            "phantom_cube":    round(net_phantom_cube),
            "phantom_pes":     sum(r["stuck_pes"] + r["pending_pes"] for r in recon.values()),
            # Phantom split (V2 buckets). When V2 is missing, everything lands in
            # `unclassified` — the classified bucket stays at 0 and the UI badge
            # falls back to "needs V2 rebuild" messaging.
            "phantom_pipeline_only_cube": round(network_phantom_pipeline_only),
            "phantom_unclassified_cube":  round(network_phantom_unclassified),
            # Deadwood: tenured merchants with frozen inventory at the site —
            # different action class than phantom (chase merchant to ship/exit,
            # not pipeline hygiene). Will be 0 / [] when V2 is missing.
            "deadwood_count":  network_deadwood_count,
            "deadwood_cube":   round(network_deadwood_cube),
            "deadwood_sites":  deadwood_sites[:30],
            "stuck_sites":     stuck_sites[:30],
        },
        "ops_track": {
            # what's coming = clean (future-only) projections; ops should plan to this
            "network_current_pct": planning_data.get("network", {}).get("current_pct", 0),
            "clean_w13_pct":       network_clean_w13,
            "clean_w26_pct":       network_clean_w26,
            "worst_w13_pct":       network_worst_w13,
            "worst_w26_pct":       network_worst_w26,
            "phantom_delta_w13":   round(network_worst_w13 - network_clean_w13, 1),
            "phantom_delta_w26":   round(network_worst_w26 - network_clean_w26, 1),
            "clean_w13_status":    _status(network_clean_w13),
            "clean_w26_status":    _status(network_clean_w26),
            "worst_w13_status":    _status(network_worst_w13),
            "worst_w26_status":    _status(network_worst_w26),
            # Site-level callouts for ops planning
            "genuine_at_risk_st":     sorted(genuine_at_risk_st,      key=lambda x: -x["clean_pct"]),
            "phantom_only_at_risk_st":sorted(phantom_only_at_risk_st, key=lambda x: -x["worst_pct"]),
            "genuine_at_risk_mt":     sorted(genuine_at_risk_mt,      key=lambda x: -x["clean_pct"]),
            "phantom_only_at_risk_mt":sorted(phantom_only_at_risk_mt, key=lambda x: -x["worst_pct"]),
            "fragile_sites":          fragile_sites[:20],
            "fragile_site_count":     len(fragile_sites),
        },
        "thresholds": {
            "pending_days_max": STUCK_DAYS - 1,
            "stuck_days_min":   STUCK_DAYS,
            "fragile_top2_pct": FRAGILE_TOP2_PCT,
            "deadwood_pct":     DEADWOOD_PCT,
            "at_risk_pct":      AT_RISK_PCT,
            "watch_pct":        WATCH_PCT,
        },
        # Surfaces the freshness banner — UI shows "OK / stale / missing" so
        # the user knows whether the bucket / deadwood data is current.
        "gastank_status": {
            "missing": v2.get("missing", True),
            "mtime":   v2.get("mtime"),
            "path":    v2.get("path"),
            "error":   v2.get("error"),
            "merchant_count":  len(v2.get("buckets") or {}),
        },
    }

    return planning_data
