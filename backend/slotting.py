"""
slotting.py
───────────
Merchant slotting decision engine.

Given a merchant's capacity requirements (cube demand, SKU count, capability flags),
scores all active sites and returns a ranked recommendation list.

Two constraints must BOTH be satisfied for a site to qualify:
  1. Cube headroom    — available cube after: current occupancy + committed pipeline
                        (merchant_pipeline.EstimatedCube) + awaiting WRO + merchant ask
  2. Reachable fill   — available reachable locations after pipeline SKU pressure
                        and the merchant's SKU demand (using site's observed SKU density)

Qualified sites are scored on three dimensions:
  - Cube headroom %     (weight 0.40)
  - Reachable fill %    (weight 0.40)
  - Trajectory score    (weight 0.20)  — penalises sites filling up fast

Hard knock-outs before scoring:
  - Site capability flags (hazmat, temp control, GMP/GFSI, DG, B2B)
  - SC_status contains "clos" (Closed / Closing / To be Closed) — ops scorecard signal
  - SiteStatus == "Closed Sites" — from historical SQL (belt-and-suspenders for stale Excel)
  - Site already closed (CloseOrContractEndDate in the past)
  - Site closing within 12 months of the merchant's go-live date
"""

import logging
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# Score weights (must sum to 1.0)
W_CUBE       = 0.40
W_REACHABLE  = 0.40
W_TRAJECTORY = 0.20

# Fallback SKU density when a site has no occupancy data yet
_DEFAULT_SKUS_PER_LOC = 3.0


def score_sites(
    requested_cube: float,
    sku_count: int,
    needs_hazmat: bool,
    needs_temp_control: bool,
    needs_gfsi: bool,
    needs_dg: bool,
    is_b2b: bool,
    golive_date: str,
    sites: list[dict],
    site_history: list[dict],
    pipeline: list[dict],
    inbound_wro: list[dict],
    site_notes: dict[str, list[str]] | None = None,
) -> list[dict]:
    """
    Score and rank all sites for a merchant slotting request.

    Returns list of result dicts sorted: qualified first (score desc),
    then disqualified (name asc).

    site_notes: dict keyed by site name → list of admin note texts. Used to:
      - Override close-date disqualification if note mentions expansion/eligibility
      - Append note text to the result's warnings list as context
    """
    today  = date.today()
    golive = _parse_date(golive_date) or (today + timedelta(days=30))
    days_to = max(0, (golive - today).days)
    site_notes = site_notes or {}

    # Pre-aggregate pipeline cube + SKUs per FulfillmentCenterId.
    # Use pipeline_freshness from SQL (Active / Future / Stale / Unknown).
    # Only Active rows count as near-term capacity pressure.
    # Future rows are too speculative; Stale are likely already onboarded.
    # Rows with Unknown freshness (no arrival date) are treated as Active pressure.
    pipeline_cube_by_fc: dict[int, float] = {}
    pipeline_skus_by_fc: dict[int, float] = {}
    # Count Access Only merchants per FC: FC-assigned rows with zero cube
    # These have site access but no JIRA/SF cube estimate — headroom gap.
    access_only_count_by_fc: dict[int, int] = {}
    for row in pipeline:
        fc_id = _to_int(row.get("FulfillmentCenterId"))
        if not fc_id:
            continue
        freshness = str(row.get("pipeline_freshness") or "Unknown")
        if freshness in ("Stale", "Future"):
            continue   # not near-term pressure
        cube = float(row.get("EstimatedCube") or 0)
        pipeline_cube_by_fc[fc_id] = pipeline_cube_by_fc.get(fc_id, 0.0) + cube
        pipeline_skus_by_fc[fc_id] = pipeline_skus_by_fc.get(fc_id, 0.0) + float(row.get("SKUs") or 0)
        # Track FC-assigned rows with no cube estimate
        if cube == 0 and str(row.get("assignment_type") or "") in ("FC Assigned", "SF FC Assigned"):
            access_only_count_by_fc[fc_id] = access_only_count_by_fc.get(fc_id, 0) + 1

    # Pre-aggregate future WRO cube per site name (only rows dated >= today)
    today_str = today.isoformat()
    wro_cube_by_site: dict[str, float] = {}
    for row in inbound_wro:
        if str(row.get("Date", "")) >= today_str:
            name = row.get("SiteName", "")
            wro_cube_by_site[name] = wro_cube_by_site.get(name, 0.0) + float(row.get("Inbound_Cube") or 0)

    # Compute per-site regression slopes from last 90 days of site_history
    slopes = _compute_slopes(site_history)

    results = []
    for site in sites:
        fc_id = _to_int(site.get("FulfillmentCenterId"))
        site_name = site.get("SiteName", "")
        results.append(_score_one_site(
            site              = site,
            requested_cube    = requested_cube,
            sku_count         = sku_count,
            needs_hazmat      = needs_hazmat,
            needs_temp_control= needs_temp_control,
            needs_gfsi        = needs_gfsi,
            needs_dg          = needs_dg,
            is_b2b            = is_b2b,
            golive            = golive,
            days_to           = days_to,
            pipeline_cube     = pipeline_cube_by_fc.get(fc_id, 0.0),
            pipeline_skus     = pipeline_skus_by_fc.get(fc_id, 0.0),
            wro_cube          = wro_cube_by_site.get(site_name, 0.0),
            slope             = slopes.get(site_name, 0.0),
            access_only_count = access_only_count_by_fc.get(fc_id, 0),
            notes             = site_notes.get(site_name, []),
        ))

    # Qualified first (by score desc), disqualified after (by site name)
    results.sort(key=lambda r: (r["disqualified"], -r["score"], r["site"]))
    return results


# ─────────────────────────────────────────────────────────────────────────────
# PER-SITE SCORING
# ─────────────────────────────────────────────────────────────────────────────

def _score_one_site(
    site: dict,
    requested_cube: float,
    sku_count: int,
    needs_hazmat: bool,
    needs_temp_control: bool,
    needs_gfsi: bool,
    needs_dg: bool,
    is_b2b: bool,
    golive: date,
    days_to: int,
    pipeline_cube: float,
    pipeline_skus: float,
    wro_cube: float,
    slope: float,
    access_only_count: int = 0,
    notes: list[str] | None = None,
) -> dict:
    name   = site.get("SiteName", "")
    region = site.get("regionname", "")
    fc_id  = site.get("FulfillmentCenterId")
    notes  = notes or []

    # Check admin notes for expansion/eligibility override keywords
    expansion_override = any(
        kw in n.lower()
        for n in notes
        for kw in ("expansion", "eligible", "available space", "extra space", "capacity available")
    )

    # ── Hard filter 1: capability flags ──────────────────────────────────
    cap_fail = _capability_check(site, needs_hazmat, needs_temp_control, needs_gfsi, needs_dg, is_b2b)
    if cap_fail:
        return _disq(name, region, fc_id, pipeline_cube, wro_cube, cap_fail, notes=notes)

    # ── Hard filter 2: SC_status / SiteStatus active check ──────────────
    # SC_status comes from sco.FACT_WeeklyCapacityScorecard (ops-maintained weekly).
    # SiteStatus comes from historical SQL: "Active Sites" or "Closed Sites".
    # Check both because stale Excel may have one but not the other.
    sc_status   = str(site.get("SC_status") or "").strip().lower()
    site_status = str(site.get("SiteStatus") or "").strip().lower()
    if "clos" in sc_status:
        return _disq(name, region, fc_id, pipeline_cube, wro_cube,
                     f"Site scorecard status: '{site.get('SC_status')}' — not accepting new merchants",
                     notes=notes)
    if site_status == "closed sites":
        return _disq(name, region, fc_id, pipeline_cube, wro_cube,
                     "Site is closed (historical status = 'Closed Sites')",
                     notes=notes)

    # ── Hard filter 3: closing within 12 months of go-live ───────────────
    # Admin note with expansion/eligible keyword overrides close-date disqualification.
    today_local = date.today()
    close_str = site.get("CloseOrContractEndDate")
    if close_str:
        close = _parse_date(str(close_str))
        if close:
            if close < today_local:
                return _disq(name, region, fc_id, pipeline_cube, wro_cube,
                             f"Site already closed {close.isoformat()}",
                             notes=notes)
            if close <= golive + timedelta(days=365):
                if expansion_override:
                    # Admin note says expansion space available — allow through with warning
                    notes = list(notes)  # don't mutate original
                    notes.insert(0, f"[Admin override] Close date {close.isoformat()} within 12 months of go-live, but admin note indicates expansion space available")
                else:
                    return _disq(name, region, fc_id, pipeline_cube, wro_cube,
                                 f"Site closes {close.isoformat()} — within 12 months of go-live",
                                 notes=notes)

    # ── Constraint 1: cube headroom ───────────────────────────────────────
    total_cube = float(site.get("Total_cube_capacity") or 0)
    occ_cube   = float(site.get("Occ_loc_cube") or 0)
    util_pct   = float(site.get("loc_cube_util_pct") or 0)

    if total_cube <= 0:
        return _disq(name, region, fc_id, pipeline_cube, wro_cube, "No cube capacity data available", notes=notes)

    available_cube = total_cube - occ_cube
    cube_headroom  = available_cube - pipeline_cube - wro_cube - requested_cube

    if cube_headroom < 0:
        if expansion_override:
            # Admin note indicates expansion space — allow through with a prominent warning
            notes = list(notes)
            notes.insert(0, f"[Admin override] Cube shows {cube_headroom:+,.0f} cu ft deficit but admin note indicates expansion space available")
        else:
            return _disq(name, region, fc_id, pipeline_cube, wro_cube,
                         f"Cube full — {cube_headroom:+,.0f} cu ft after pipeline + WRO + ask",
                         cube_headroom=cube_headroom, notes=notes)

    # ── Constraint 2: reachable location headroom ─────────────────────────
    total_reach = float(site.get("Total_reachable_locs") or 0)
    occ_reach   = float(site.get("Occupied_reachable_locs") or 0)
    dist_skus   = float(site.get("dist_SKUs_sum") or 0)
    fill_pct    = float(site.get("loc_fill_pct") or 0)

    # SKU density: distinct SKUs per occupied reachable location
    skus_per_loc = (dist_skus / occ_reach) if occ_reach > 0 else _DEFAULT_SKUS_PER_LOC
    skus_per_loc = max(skus_per_loc, 0.5)   # floor prevents infinite location demand

    avail_reach        = max(0.0, total_reach - occ_reach)
    pipeline_loc_ask   = pipeline_skus / skus_per_loc
    merchant_loc_ask   = sku_count / skus_per_loc if sku_count > 0 else 0.0
    reachable_headroom = avail_reach - pipeline_loc_ask - merchant_loc_ask

    # Hard knock-out only applies when the merchant itself needs meaningful bin/shelf
    # space (≥ 5 locations). A low-SKU merchant (e.g. 1 SKU / bulk-pallet storage)
    # barely touches reachable locations — disqualifying them because pipeline pressure
    # has saturated bins would be a false negative. Downgrade to a warning instead.
    if reachable_headroom < 0:
        if merchant_loc_ask >= 5 and not expansion_override:
            return _disq(name, region, fc_id, pipeline_cube, wro_cube,
                         f"Bin/shelf full — {reachable_headroom:+.0f} reachable locs after pipeline SKU pressure",
                         cube_headroom=cube_headroom,
                         reachable_headroom=reachable_headroom,
                         notes=notes)
        # Low-SKU merchant: let them through but warn that bins are tight
        reachable_tight_warning = (
            f"Reachable bins tight (pipeline pressure {reachable_headroom:+.0f} locs) "
            f"— low impact for {sku_count} SKU merchant"
        )
    else:
        reachable_tight_warning = None

    # ── Scores ────────────────────────────────────────────────────────────
    cube_score     = min(100.0, cube_headroom / total_cube * 100)
    # Cap fill_score at 0 if headroom is negative (low-SKU pass-through case)
    fill_score     = min(100.0, max(0.0, reachable_headroom / total_reach * 100)) if total_reach > 0 else 0.0
    proj_util      = min(100.0, max(0.0, util_pct + slope * days_to))
    traj_score     = max(0.0, 100.0 - proj_util)
    final_score    = cube_score * W_CUBE + fill_score * W_REACHABLE + traj_score * W_TRAJECTORY

    warnings = []
    if reachable_tight_warning:
        warnings.append(reachable_tight_warning)
    if proj_util > 85:
        warnings.append(f"Projected {proj_util:.1f}% cube util at go-live")
    if fill_pct > 85:
        warnings.append(f"Reachable fill already at {fill_pct:.1f}%")
    if pipeline_cube > 0 and total_cube > 0 and pipeline_cube / total_cube > 0.5:
        warnings.append(f"Pipeline absorbs {pipeline_cube / total_cube * 100:.0f}% of total cube")
    if wro_cube > 0:
        warnings.append(f"WRO inbound: {wro_cube:,.0f} cu ft awaiting arrival")
    if access_only_count > 0:
        warnings.append(
            f"{access_only_count} merchant{'s' if access_only_count != 1 else ''} have site access "
            f"with no cube estimate — actual headroom may be lower than calculated"
        )
    # Append admin notes as informational context
    for note_text in notes:
        if not note_text.startswith("[Admin override]"):
            warnings.append(f"[Note] {note_text}")
        else:
            warnings.append(note_text)

    return {
        "site":               name,
        "region":             region,
        "fc_id":              fc_id,
        "score":              round(final_score, 1),
        "cube_score":         round(cube_score, 1),
        "fill_score":         round(fill_score, 1),
        "trajectory_score":   round(traj_score, 1),
        "cube_headroom":      round(cube_headroom, 0),
        "reachable_headroom": round(reachable_headroom, 0),
        "pipeline_cube":      round(pipeline_cube, 0),
        "wro_cube":           round(wro_cube, 0),
        "current_util_pct":   round(util_pct, 1),
        "projected_util_pct": round(proj_util, 1),
        "fill_pct":           round(fill_pct, 1),
        "total_cube":         round(total_cube, 0),
        "disqualified":       False,
        "reason":             None,
        "warnings":           warnings,
    }


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _capability_check(
    site: dict,
    needs_hazmat: bool,
    needs_temp_control: bool,
    needs_gfsi: bool,
    needs_dg: bool,
    is_b2b: bool,
) -> str | None:
    def flag(key: str) -> bool:
        v = site.get(key)
        return bool(v) and str(v).strip() not in ("0", "False", "false", "None", "nan", "")

    missing = []
    if needs_hazmat       and not flag("WC_Haz_flag"):         missing.append("Hazmat")
    if needs_temp_control and not flag("WC_TempControl_flag"): missing.append("Temp Control")
    if needs_gfsi         and not flag("GMP_GFSI_flag"):       missing.append("GMP/GFSI")
    if needs_dg           and not flag("WC_DG_flag"):          missing.append("Dangerous Goods")
    if is_b2b             and not flag("WC_B2B_flag"):         missing.append("B2B")
    return f"Missing capabilities: {', '.join(missing)}" if missing else None


def _compute_slopes(site_history: list[dict], days: int = 90) -> dict[str, float]:
    """Exponentially weighted linear regression slope (pct/day) for loc_cube_util_pct."""
    if not site_history:
        return {}
    df = pd.DataFrame(site_history)
    if "weekstart" not in df.columns or "loc_cube_util_pct" not in df.columns:
        return {}

    df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce")
    cutoff = pd.Timestamp.now() - pd.Timedelta(days=days)
    df = df[df["weekstart"] >= cutoff].dropna(subset=["loc_cube_util_pct"])

    slopes: dict[str, float] = {}
    for site_name, grp in df.groupby("SiteName"):
        grp = grp.sort_values("weekstart")
        if len(grp) < 3:
            slopes[site_name] = 0.0
            continue
        xs = (grp["weekstart"] - grp["weekstart"].iloc[0]).dt.days.values.astype(float)
        ys = grp["loc_cube_util_pct"].values.astype(float)
        n  = len(xs)
        ws = np.array([0.5 ** ((n - 1 - i) / 30.0) for i in range(n)])
        w  = ws.sum()
        if w == 0:
            slopes[site_name] = 0.0
            continue
        mx, my = (ws * xs).sum() / w, (ws * ys).sum() / w
        var = (ws * (xs - mx) ** 2).sum()
        slopes[site_name] = float((ws * (xs - mx) * (ys - my)).sum() / var) if var > 0 else 0.0

    return slopes


def _disq(
    name: str, region: str, fc_id: Any,
    pipeline_cube: float, wro_cube: float,
    reason: str,
    cube_headroom: float | None = None,
    reachable_headroom: float | None = None,
    notes: list[str] | None = None,
) -> dict:
    # Include admin notes as info on disqualified sites so UI can surface them
    warnings = [f"[Note] {n}" for n in (notes or [])]
    return {
        "site":               name,
        "region":             region,
        "fc_id":              fc_id,
        "score":              0.0,
        "cube_score":         0.0,
        "fill_score":         0.0,
        "trajectory_score":   0.0,
        "cube_headroom":      round(cube_headroom, 0) if cube_headroom is not None else None,
        "reachable_headroom": round(reachable_headroom, 0) if reachable_headroom is not None else None,
        "pipeline_cube":      round(pipeline_cube, 0),
        "wro_cube":           round(wro_cube, 0),
        "current_util_pct":   None,
        "projected_util_pct": None,
        "fill_pct":           None,
        "total_cube":         None,
        "disqualified":       True,
        "reason":             reason,
        "warnings":           warnings,
    }


def _parse_date(s: str) -> date | None:
    for fmt in (
        "%Y-%m-%d",           # 2026-04-01
        "%Y-%m-%dT%H:%M:%S",  # 2026-04-01T00:00:00
        "%m/%d/%Y",           # 04/01/2026
        "%d-%b-%y",           # 1-apr-26  (DB raw format)
        "%d-%b-%Y",           # 1-Apr-2026
        "%d/%m/%Y",           # 01/04/2026
    ):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except (ValueError, TypeError):
            continue
    return None


def _to_int(v: Any) -> int:
    try:
        return int(float(v)) if v is not None else 0
    except (ValueError, TypeError):
        return 0
