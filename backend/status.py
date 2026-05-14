"""
status.py
─────────
Single source of truth for capacity-utilization status thresholds.

Used by planning.py, planning_v2.py, site_occupancy.py, and the unified
capacity-outlook endpoint. Thresholds are defined once here so badges line
up across all views and so future tweaks (e.g. dropping At Risk to 80%)
require one change, not three.
"""

# ── Thresholds (Loc Cube Util %) ──────────────────────────────────────
AT_RISK_PCT  = 85.0   # ≥ this → At Risk (immediate ops/sales action)
WATCH_PCT    = 75.0   # ≥ this and < At Risk → Watch
ON_TRACK_PCT = 60.0   # ≥ this and < Watch → On Track ; < this → Needs Fill

# Mirrored as a dict for response payloads — frontends and the unified
# `/api/capacity-outlook` endpoint surface this so the UI doesn't hard-code
# the numbers.
THRESHOLDS = {
    "at_risk":  AT_RISK_PCT,
    "watch":    WATCH_PCT,
    "on_track": ON_TRACK_PCT,
}


def status_for(pct: float) -> str:
    """Classify a utilization % into one of:
        'At Risk' | 'Watch' | 'On Track' | 'Needs Fill'
    Mirrors the original logic verbatim — see planning._status()."""
    if pct >= AT_RISK_PCT:  return "At Risk"
    if pct >= WATCH_PCT:    return "Watch"
    if pct >= ON_TRACK_PCT: return "On Track"
    return "Needs Fill"
