"""
gastank_pivot.py
────────────────
Hierarchical Region → Site → Top-15-Merchants pivot view sourced from
data/gastank_v2.xlsx (the per-(Site, UserId) 8-month projection).

The headline metric is **Occupancy %** computed consistently with the
dashboard's `Loc Cube Util %`:
    occupancy_pct = Total_cube_capacity_occupied / Total_cube_capacity

Anchor logic:
- "Now" month: anchored to the live universe value (`Occ_loc_cube` /
  `Total_cube_capacity` from /api/sites) so the v1 cell matches the
  dashboard's headline tile exactly.
- Future months: project forward by adding gastank's per-site cube growth
  (`vol_cuft[M] − vol_cuft[Now]`) to the current `Occ_loc_cube`, then divide
  by `Total_cube_capacity`. Continuous from today.

Secondary measures (toggleable in the UI):
- vol_cuft   — raw projected stored cube (gastank's native)
- delta_pallette — month-over-month change in Pallette-type locations
                   (matches the user's Excel "Δ Pallette" merchant-growth pivot)
- in_units / out_units — pace context

Top-15 merchants per (site, month) are ranked by absolute Vol Cuft at that
month — the biggest cube consumers — and each row carries share_pct = the
merchant's Vol Cuft divided by the site's total Vol Cuft that month.

Cache: 5-minute TTL keyed on (gastank_v2.xlsx mtime, fallback.xlsx mtime).
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

DATA_DIR      = Path(__file__).resolve().parent.parent / "data"
GASTANK_FILE  = DATA_DIR / "gastank_v2.xlsx"
FALLBACK_FILE = DATA_DIR / "fallback.xlsx"

_lock = threading.Lock()
_cache: dict[str, Any] = {"payload": None, "key": None}

# Status bands — same as backend/status.py (kept inline to avoid circular import)
_AT_RISK = 85.0
_WATCH   = 75.0
_ON_TRACK = 60.0


def _gastank_file() -> Path:
    """Resolved projection source — prefers the normalized planner file
    (floor + 12% cap; see site_occupancy._resolve_v2_path) so this panel
    shows the same numbers as the planner stack. Falls back to the raw
    canonical path when nothing resolves."""
    try:
        from backend.site_occupancy import _resolve_v2_path
        p, _ = _resolve_v2_path()
        if p is not None:
            return p
    except Exception:
        pass
    return GASTANK_FILE


def _cache_key() -> str:
    src = _gastank_file()
    gt = src.stat().st_mtime if src.exists() else 0.0
    fb = FALLBACK_FILE.stat().st_mtime if FALLBACK_FILE.exists() else 0.0
    return f"{gt:.0f}-{fb:.0f}"


def _month_order(label: str) -> int:
    """Sort key — 'Now' first, then chronological."""
    if label == "Now":
        return 0
    try:
        dt = datetime.strptime(label, "%b %Y")
        return dt.year * 12 + dt.month
    except ValueError:
        return 9999


def _band(pct: float | None) -> str:
    """Color band string used by the frontend cell renderer."""
    if pct is None:
        return "na"
    if pct >= _AT_RISK: return "at_risk"
    if pct >= _WATCH:   return "watch"
    if pct >= _ON_TRACK: return "on_track"
    return "low"


def _safe_float(v) -> float:
    try:
        f = float(v)
        if f != f:  # NaN
            return 0.0
        return f
    except (TypeError, ValueError):
        return 0.0


def _r(v, ndigits: int = 1):
    """Round v to ndigits. Returns None for None / NaN / inf instead of leaking
    non-JSON-compliant floats into the payload."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:           # NaN
        return None
    if f in (float("inf"), float("-inf")):
        return None
    return round(f, ndigits)


def _scrub_nans(obj):
    """Recursively replace NaN/Inf floats and numpy NaN with None — final
    safety net so the payload is always JSON-safe even if a column was missed."""
    if obj is None:
        return None
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    if isinstance(obj, (int, str, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: _scrub_nans(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub_nans(x) for x in obj]
    # numpy / pandas scalars
    try:
        import math
        f = float(obj)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return str(obj)


# ─────────────────────────────────────────────────────────────────────────────
# UNIVERSE LOOKUP — site capacity + current occupied cube (the consistency anchor)
# ─────────────────────────────────────────────────────────────────────────────

def _capacity_lookup_from_sites_payload(sites: list[dict]) -> dict[str, dict]:
    """
    Build {SiteName: {Total_cube_capacity, Occ_loc_cube_now, loc_cube_util_now,
                       regionname}} from the dashboard's /api/sites payload.

    This avoids re-reading the 50 MB fallback.xlsx on every cold build.
    """
    out = {}
    for s in sites or []:
        name = s.get("SiteName") or s.get("name")
        if not name:
            continue
        cap = _safe_float(s.get("Total_cube_capacity"))
        occ = _safe_float(s.get("Occ_loc_cube"))
        pct = _safe_float(s.get("loc_cube_util_pct"))
        out[name] = {
            "Total_cube_capacity": cap,
            "Occ_loc_cube_now":    occ,
            "loc_cube_util_now":   pct,
            "regionname":          s.get("regionname") or s.get("region") or "Unknown",
        }
    return out


# ─────────────────────────────────────────────────────────────────────────────
# CORE BUILD
# ─────────────────────────────────────────────────────────────────────────────

def _build_payload(sites_payload: list[dict] | None = None) -> dict:
    src = _gastank_file()
    if not src.exists():
        raise FileNotFoundError(
            f"gastank_v2.xlsx not found at {src}. "
            "Run `python -m backend.build_gastank_v2` first."
        )

    logger.info("gastank_pivot: building (gastank=%s)", src.name)

    site_mom     = pd.read_excel(src, sheet_name="site_mom")
    merchant_mom = pd.read_excel(src, sheet_name="merchant_mom")
    cap_lookup   = _capacity_lookup_from_sites_payload(sites_payload or [])

    # Normalize column names we'll use
    site_mom["Vol Cuft"] = pd.to_numeric(site_mom.get("Vol Cuft", 0), errors="coerce").fillna(0)
    site_mom["In Units"]  = pd.to_numeric(site_mom.get("In Units", 0), errors="coerce").fillna(0)
    site_mom["Out Units"] = pd.to_numeric(site_mom.get("Out Units", 0), errors="coerce").fillna(0)
    site_mom["Pallette"]  = pd.to_numeric(site_mom.get("Pallette", 0), errors="coerce").fillna(0)

    merchant_mom["Vol Cuft"] = pd.to_numeric(merchant_mom.get("Vol Cuft", 0), errors="coerce").fillna(0)
    merchant_mom["Pallette"] = pd.to_numeric(merchant_mom.get("Pallette", 0), errors="coerce").fillna(0)
    merchant_mom["In Units"]  = pd.to_numeric(merchant_mom.get("In Units", 0), errors="coerce").fillna(0)
    merchant_mom["Out Units"] = pd.to_numeric(merchant_mom.get("Out Units", 0), errors="coerce").fillna(0)

    # ── Horizon ────────────────────────────────────────────────────────────
    months = sorted(site_mom["Month"].dropna().unique().tolist(), key=_month_order)

    # ── Per-site → "vol_cuft at Now" lookup, used as the baseline ─────────
    now_vol_by_site = (
        site_mom[site_mom["Month"] == "Now"]
        .set_index("SiteName")["Vol Cuft"].to_dict()
    )
    # Per-site cumulative Δ Pallette baseline at Now (always 0 by definition)
    now_pallette_by_site = (
        site_mom[site_mom["Month"] == "Now"]
        .set_index("SiteName")["Pallette"].to_dict()
    )

    # ── Per-merchant → "vol_cuft / pallette at Now" baseline for Δ math ──
    mnow = merchant_mom[merchant_mom["Month"] == "Now"][
        ["SiteName", "UserId", "Vol Cuft", "Pallette"]
    ].rename(columns={"Vol Cuft": "Vol_Cuft_Now", "Pallette": "Pallette_Now"})
    merchant_mom = merchant_mom.merge(mnow, on=["SiteName", "UserId"], how="left")
    merchant_mom["Vol_Cuft_Now"] = merchant_mom["Vol_Cuft_Now"].fillna(0)
    merchant_mom["Pallette_Now"] = merchant_mom["Pallette_Now"].fillna(0)
    merchant_mom["delta_vol_cuft"] = merchant_mom["Vol Cuft"] - merchant_mom["Vol_Cuft_Now"]
    merchant_mom["delta_pallette"] = merchant_mom["Pallette"] - merchant_mom["Pallette_Now"]

    # ── Build per-site month series ───────────────────────────────────────
    sites_payload: dict[str, dict] = {}
    for site, group in site_mom.groupby("SiteName"):
        cap_row = cap_lookup.get(site, {})
        total_cap = _safe_float(cap_row.get("Total_cube_capacity"))
        occ_now   = _safe_float(cap_row.get("Occ_loc_cube_now"))
        util_now  = _safe_float(cap_row.get("loc_cube_util_now"))
        region    = cap_row.get("regionname") or group["Region"].iloc[0]
        code      = group["Code"].iloc[0] if "Code" in group.columns else ""

        vol_now_gt = _safe_float(now_vol_by_site.get(site, 0))

        site_months = []
        for m in months:
            row = group[group["Month"] == m]
            if row.empty:
                site_months.append({"month": m, "vol_cuft": 0, "occupancy_pct": None,
                                    "in_units": 0, "out_units": 0,
                                    "delta_vol_cuft": 0, "delta_pallette": 0, "band": "na"})
                continue
            r = row.iloc[0]
            vol_m = _safe_float(r["Vol Cuft"])

            if m == "Now":
                # Anchor: use dashboard's exact value for consistency
                pct = util_now if total_cap > 0 else None
            else:
                if total_cap > 0:
                    growth = vol_m - vol_now_gt
                    pct = (occ_now + growth) / total_cap * 100
                else:
                    pct = None

            site_months.append({
                "month":         m,
                "vol_cuft":      _r(vol_m, 1),
                "occupancy_pct": _r(pct, 1) if pct is not None else None,
                "in_units":      int(_safe_float(r["In Units"])),
                "out_units":     int(_safe_float(r["Out Units"])),
                "delta_vol_cuft": _r(_safe_float(r.get("Δ Vol Cuft", 0)), 1),
                "delta_pallette": _r(_safe_float(r["Pallette"]) - _safe_float(now_pallette_by_site.get(site, 0)), 1),
                "band": _band(pct),
            })

        sites_payload[site] = {
            "name":              site,
            "code":              code,
            "region":            region,
            "capacity_cuft":     _r(total_cap, 0),
            "occ_now_cuft":      _r(occ_now, 0),
            "util_now_pct":      _r(util_now, 1),
            "months":            site_months,
            "top_merchants":     {},   # filled below
        }

    # ── Top 15 merchants per (site, month) ranked by abs Vol Cuft ────────
    # Pre-aggregate site totals per month for share_pct denominator
    site_total_by_sm = (
        merchant_mom.groupby(["SiteName", "Month"])["Vol Cuft"].sum().to_dict()
    )

    # Group merchant rows by (site, month) and pick top 15 by vol_cuft
    grp = merchant_mom.groupby(["SiteName", "Month"])
    for (site, month), df in grp:
        if site not in sites_payload:
            continue
        df_sorted = df.sort_values("Vol Cuft", ascending=False).head(15)
        site_total = site_total_by_sm.get((site, month), 0) or 1.0
        rows = []
        for _, r in df_sorted.iterrows():
            vol = _safe_float(r["Vol Cuft"])
            rows.append({
                "userid":         int(_safe_float(r["UserId"])),
                "company":        str(r.get("CompanyName") or ""),
                "bucket":         str(r.get("bucket") or ""),
                "vol_cuft":       _r(vol, 1),
                "share_pct":      _r(vol / site_total * 100, 1) if site_total else 0,
                "delta_vol_cuft": _r(_safe_float(r["delta_vol_cuft"]), 1),
                "delta_pallette": _r(_safe_float(r["delta_pallette"]), 1),
                "in_units":       int(_safe_float(r["In Units"])),
                "out_units":      int(_safe_float(r["Out Units"])),
            })
        sites_payload[site]["top_merchants"][month] = rows

    # ── Region rollups: aggregate site Vol Cuft & capacity per month ────
    regions_payload: dict[str, dict] = {}
    for site, sp in sites_payload.items():
        region = sp["region"] or "Unknown"
        if region not in regions_payload:
            regions_payload[region] = {
                "name":           region,
                "site_count":     0,
                "capacity_cuft":  0.0,
                "occ_now_cuft":   0.0,
                "months":         {m: {"vol_cuft": 0.0, "delta_pallette": 0.0,
                                       "in_units": 0, "out_units": 0} for m in months},
                "sites":          [],
            }
        rp = regions_payload[region]
        rp["site_count"]    += 1
        rp["capacity_cuft"] += sp["capacity_cuft"]
        rp["occ_now_cuft"]  += sp["occ_now_cuft"]
        rp["sites"].append(site)
        for mi in sp["months"]:
            mb = rp["months"][mi["month"]]
            mb["vol_cuft"]       += mi["vol_cuft"]
            mb["delta_pallette"] += mi["delta_pallette"]
            mb["in_units"]       += mi["in_units"]
            mb["out_units"]      += mi["out_units"]

    # Compute region occupancy_pct per month (consistent definition)
    for region, rp in regions_payload.items():
        total_cap = rp["capacity_cuft"]
        occ_now   = rp["occ_now_cuft"]
        # vol at Now (sum of site vols at Now)
        vol_now = rp["months"].get("Now", {}).get("vol_cuft", 0.0)
        month_list = []
        for m in months:
            mb = rp["months"][m]
            vol_m = mb["vol_cuft"]
            if total_cap > 0:
                if m == "Now":
                    pct = occ_now / total_cap * 100
                else:
                    pct = (occ_now + (vol_m - vol_now)) / total_cap * 100
            else:
                pct = None
            month_list.append({
                "month":          m,
                "vol_cuft":       _r(vol_m, 0),
                "occupancy_pct":  _r(pct, 1) if pct is not None else None,
                "in_units":       int(mb["in_units"]),
                "out_units":      int(mb["out_units"]),
                "delta_pallette": _r(mb["delta_pallette"], 1),
                "band":           _band(pct),
            })
        rp["months"] = month_list
        rp["capacity_cuft"] = _r(rp["capacity_cuft"], 0)
        rp["occ_now_cuft"]  = _r(rp["occ_now_cuft"], 0)
        rp["util_now_pct"]  = _r(occ_now / total_cap * 100, 1) if total_cap > 0 else None
        # Sort sites within region by current util desc (hottest first)
        rp["sites"] = sorted(
            rp["sites"],
            key=lambda s: -(sites_payload[s]["util_now_pct"] or 0)
        )

    # ── Network total row ────────────────────────────────────────────────
    net_cap = sum(rp["capacity_cuft"] for rp in regions_payload.values())
    net_occ = sum(rp["occ_now_cuft"]  for rp in regions_payload.values())
    net_vol_now = sum(rp["months"][0]["vol_cuft"] for rp in regions_payload.values() if rp["months"])
    net_months = []
    for i, m in enumerate(months):
        vol_m = sum(rp["months"][i]["vol_cuft"] for rp in regions_payload.values() if i < len(rp["months"]))
        if net_cap > 0:
            if m == "Now":
                pct = net_occ / net_cap * 100
            else:
                pct = (net_occ + (vol_m - net_vol_now)) / net_cap * 100
        else:
            pct = None
        net_months.append({"month": m, "vol_cuft": _r(vol_m, 0),
                           "occupancy_pct": _r(pct, 1) if pct is not None else None,
                           "band": _band(pct)})

    # Final shape
    payload = {
        "generated_at":  datetime.utcnow().isoformat() + "Z",
        "source_mtime":  datetime.fromtimestamp(src.stat().st_mtime).isoformat(),
        "horizon":       months,
        "thresholds":    {"at_risk": _AT_RISK, "watch": _WATCH, "on_track": _ON_TRACK},
        "network": {
            "capacity_cuft": _r(net_cap, 0),
            "occ_now_cuft":  _r(net_occ, 0),
            "util_now_pct":  _r(net_occ / net_cap * 100, 1) if net_cap > 0 else None,
            "months":        net_months,
        },
        "regions": sorted(
            regions_payload.values(),
            key=lambda r: -(r["util_now_pct"] or 0)
        ),
        "sites": sites_payload,   # keyed by SiteName, used for drill-down
    }
    logger.info(
        "gastank_pivot: built — %d regions, %d sites, %d months in horizon",
        len(regions_payload), len(sites_payload), len(months)
    )
    return payload


def build_gastank_pivot(sites_payload: list[dict] | None = None) -> dict:
    """
    Public entry: returns cached payload or rebuilds if cache is stale.

    sites_payload is the dashboard's /api/sites list (used for the capacity
    lookup). Pass it in to avoid re-reading fallback.xlsx — the route handler
    in main.py pulls it from the in-memory CACHE_KEY payload.
    """
    with _lock:
        key = _cache_key()
        if _cache["key"] == key and _cache["payload"] is not None:
            return _cache["payload"]
        try:
            p = _build_payload(sites_payload=sites_payload)
            p = _scrub_nans(p)   # belt-and-suspenders against any missed NaN
            _cache["payload"] = p
            _cache["key"]     = key
            return p
        except Exception:
            logger.exception("gastank_pivot: build failed")
            raise
