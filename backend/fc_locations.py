"""Per-site, per-type, per-reachability capacity from the LOCATION MASTER.

Single source of truth for "how much can this building hold", replacing two
derivations that were both wrong (see queries/fc_locations.sql for the full
case):

  * `historical.sql`'s cu-ft CASE has no branch for TypeId 9, so BulkPallet
    capacity reads ZERO — ABE-5 reports 4,271 cu ft for a building with 7,701
    BulkPallet locations. `historical` also emits a row only for a (site, type)
    holding stock, so a built-but-empty pool is invisible: 92% of ONT-21's
    reachable building was missing from its own denominator.
  * `build_momentum_overlay` sized capacity as
    `locations x (occupied PE / occupied locations today)`, extrapolating
    today's OCCUPIED mix across the whole site.

Measured on 2026-11-03 against the master, 71 sites:

    Total  model 466,046 PE vs true 461,210 (+1.0%)   absolute error 50,739 PE
    Reach  model 133,089 PE vs true 124,074 (+7.3%)   absolute error 22,831 PE

The small net and the large absolute are the point: the errors cancel in
aggregate and do not cancel per site — MDW-12 -5,410 PE, YYZ-1 +3,103,
MDW-10 +2,873, DFW-15 -2,785. The error is also uncorrelated with how full a
site looks (corr -0.03 with occupancy), so it cannot be spotted from the
dashboard; it has to be removed structurally.

PE is counted per type through `pe_factors.pe_factor_series`, so per-site
overrides (ABE-5's double-pallet BulkPallet) apply here exactly as everywhere
else, and no dims-derived quantity is involved at any point.

`DIM_Shelf` is current state, so the QUERY carries no date axis and cannot go
stale the way the `historical` snapshot does.

THE CACHE CAN, AND DID (2026-12-14). The sentence above used to stop at "cannot
go stale", and that half-truth cost six weeks of capacity. `DIM_Shelf` not
having a date axis says nothing about how old the PICKLE is, and `load_location
_master` had NO TTL — `if CACHE.exists(): return it`, forever. The file was
written 2026-11-03 and still being served on 2026-12-14, so every capacity
number downstream was a six-week-old building.

What it looked like from outside: the workbook disagreed with live WMS at 38 of
71 sites, in BOTH directions, and no filter, slice or conversion explained it.
Sites that had built racking read master-LOW (YYZ-7 DoublePallet 1,292 cached
vs 2,140 live; ONT-16 BulkPallet 37 vs 143) and sites that had torn it out read
master-HIGH (ABE-1 -2,508 Pallette, DFW-11 -1,705, ONT-6 -1,983). A stale
snapshot is the only cause that errs in both directions at once, which is the
tell we should have read sooner. DFW-16 did not exist on 2026-11-03 at all, so
it was absent from the master entirely and `build_momentum_overlay`'s "sites
absent from the master fall back to the old ratio" path quietly MANUFACTURED
883 PE of reach capacity and 1,562 PE of total for it, from the very
extrapolation this module exists to replace.

A TTL is now enforced below. Note the fallback makes a stale or missing master
fail SILENTLY and plausibly rather than loudly — so the TTL is the only control
there is.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

CACHE = Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache" / "fc_locations.pkl"


# Hours before the cached master is re-pulled. Locations are built and torn out
# continuously, so this is live operational data, not a settled historical fact
# — 12h matches the chain's other fast-moving commitment-side caches
# (merchant_pipeline, inbound_wro, universe, merchant_dim) rather than the 168h
# the seasonality pulls hold. Override with FC_LOCATIONS_TTL_HOURS.
CACHE_TTL_HOURS = 12


def _cache_age_hours() -> float:
    import time
    return (time.time() - CACHE.stat().st_mtime) / 3600.0


def load_location_master(refresh: bool = False) -> pd.DataFrame:
    """The raw master: one row per (site, IsReachable, LocValidity, TypeId).

    Honours CACHE_TTL_HOURS. Before 2026-12-14 this returned any cache that
    existed, with no age check at all — see the module docstring.
    """
    import os
    ttl = float(os.environ.get("FC_LOCATIONS_TTL_HOURS", CACHE_TTL_HOURS))
    if not refresh and CACHE.exists():
        age = _cache_age_hours()
        if age <= ttl:
            return pd.read_pickle(CACHE)
        logger.warning("fc_locations cache is %.1fh old (TTL %.0fh) — re-pulling "
                       "the location master", age, ttl)
    from backend.db import run_query, load_sql
    df = run_query(load_sql("fc_locations.sql"))
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    df.to_pickle(CACHE)
    return df


def capacity_by_site(master: pd.DataFrame | None = None) -> pd.DataFrame:
    """SiteName -> Total_PE_Capacity, Reach_PE_Capacity, and the loc counts.

    Both map validities are summed: a location absent from the validated map is
    still a real location that holds stock, which is the same rule the ARR-1
    stowing work settled on.
    """
    from backend.pe_factors import pe_factor_series

    df = master if master is not None else load_location_master()
    if df is None or df.empty:
        return pd.DataFrame(columns=["SiteName", "Total_PE_Capacity", "Reach_PE_Capacity",
                                     "Total_Created_Locs", "Total_Reachable_Locs"])
    df = df.copy()
    df["locations"] = pd.to_numeric(df["locations"], errors="coerce").fillna(0.0)
    df["_pe"] = df["locations"] * pe_factor_series(df["SiteName"], df["TypeName"])
    reach = df["IsReachable"] == 1

    out = pd.DataFrame({
        "Total_PE_Capacity":    df.groupby("SiteName")["_pe"].sum(),
        "Total_Created_Locs":   df.groupby("SiteName")["locations"].sum(),
        "Reach_PE_Capacity":    df[reach].groupby("SiteName")["_pe"].sum(),
        "Total_Reachable_Locs": df[reach].groupby("SiteName")["locations"].sum(),
    })
    # A site with no reachable locations at all is a real state (a new FC
    # receiving to reserve before pick faces are built). It is 0, not missing —
    # leaving it NaN is what made ONT-21 the only null of 70 and dropped its
    # whole reachable row to blank.
    out[["Reach_PE_Capacity", "Total_Reachable_Locs"]] = (
        out[["Reach_PE_Capacity", "Total_Reachable_Locs"]].fillna(0.0))
    return out.round(1).reset_index()
