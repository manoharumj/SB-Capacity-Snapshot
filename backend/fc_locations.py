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

`DIM_Shelf` is current state, so this carries no date axis and cannot go stale
the way the `historical` snapshot does.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

CACHE = Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache" / "fc_locations.pkl"


def load_location_master(refresh: bool = False) -> pd.DataFrame:
    """The raw master: one row per (site, IsReachable, LocValidity, TypeId)."""
    if not refresh and CACHE.exists():
        return pd.read_pickle(CACHE)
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
