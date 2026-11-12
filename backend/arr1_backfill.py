"""Backfill ARR-1 daily snapshots from Synapse's own daily inventory history.

The live location pull only shows today. `dbo.Fact_InventoryDailySnapshot` keeps one row per
(SnapshotDate, ShelfId, InventoryId) with Quantity, ItemName, LotNumber and UserId, so any past day
can be rebuilt at location level.

How a past day is rebuilt
  * Universe  = ARR-1's CURRENT pickable locations (dim_shelf, not deleted), limited to those created on
                or before that day. Locations deleted since then are not in dim_shelf, so they are missing
                from older days (reported at the end).
  * Occupied  = a location with a snapshot row whose Quantity > 0 that day; every other location is empty.
  * Side/zone, units per case, boxes: the same maps the live run uses (data/arr1_*_map.json).
  * Dates that already have a snapshot file are left alone unless --overwrite is given.

    python -m backend.arr1_backfill --from 2026-09-20 --to 2026-10-11
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.arr1_daily_snapshot import SNAPS, enrich, rebuild, save_snapshot, snap_path  # noqa: E402
from backend.db import run_query  # noqa: E402

log = logging.getLogger("arr1_backfill")

UNIVERSE_SQL = """
SELECT DISTINCT s.ShelfId, p.Type, s.BinNumber, s.IsReachable,
       CONVERT(date, s.CreatedTimeStamp) AS CreatedAt,
       RIGHT(LEFT(s.BinNumber,10),3) AS Aisle,
       CASE WHEN LEN(s.BinNumber) = 17 THEN RIGHT(s.BinNumber,4) ELSE RIGHT(s.BinNumber,3) END AS Position,
       RIGHT(LEFT(s.BinNumber,12),1) AS Elevation, LEFT(s.BinNumber,6) AS Prefix
FROM dim_shelf s
LEFT JOIN dim_packagetype p ON s.typeid = p.Id
JOIN dim_fulfillmentcenter fc ON fc.fulfillmentcenterid = s.fulfillmentcenterid
WHERE s.bintypeid IN (1,2) AND s.deleted = 0 AND s.FulfillmentCenterId = 169
  AND fc.isactive = 1 AND fc.IsTestFulfillmentCenter = 0
"""

DAILY_SQL = """
SELECT fis.SnapshotDate, fis.ShelfId, fis.InventoryId, fis.Quantity, fis.BookedQuantity,
       fis.ItemName, fis.LotNumber, fis.UserId, du.CompanyName
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.DIM_Shelf s ON s.ShelfId = fis.ShelfId
LEFT JOIN dbo.DIM_User du ON du.UserId = fis.UserId
WHERE s.FulfillmentCenterId = 169 AND s.BinTypeId IN (1,2) AND s.Deleted = 0
  AND fis.SnapshotDate >= '{d0}' AND fis.SnapshotDate <= '{d1}'
"""


def build_day(universe: pd.DataFrame, rows: pd.DataFrame, day: str) -> pd.DataFrame:
    uni = universe[pd.to_datetime(universe["CreatedAt"]) <= pd.Timestamp(day)]
    r = rows[(rows["Quantity"] > 0)]
    df = uni.merge(r.drop(columns=["SnapshotDate"]), on="ShelfId", how="left")
    df["LocStatus"] = df["InventoryId"].notna().map({True: "Occupied", False: "Empty"})
    return df


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d0", required=True)
    ap.add_argument("--to", dest="d1", required=True)
    ap.add_argument("--overwrite", action="store_true")
    a = ap.parse_args()

    import datetime as dt
    universe = run_query(UNIVERSE_SQL, retries=1)
    log.info("universe: %d locations", len(universe))
    SNAPS.mkdir(parents=True, exist_ok=True)
    universe.to_pickle(SNAPS.parent / "arr1_universe.pkl")
    live_shelves = set(universe.ShelfId)
    d, end = dt.date.fromisoformat(a.d0), dt.date.fromisoformat(a.d1)
    done, skipped, empty, gone_rows = [], [], [], 0
    # one day per query: the whole range in one go ran past 15 minutes and the connection was reset
    while d <= end:
        day = d.isoformat()
        d += dt.timedelta(days=1)
        if snap_path(day).exists() and not a.overwrite:
            skipped.append(day)
            continue
        rows = run_query(DAILY_SQL.format(d0=day, d1=day), retries=2)
        if rows.empty:
            empty.append(day)
            log.info("%s: no snapshot rows in the table for this date", day)
            continue
        gone_rows += int((~rows.ShelfId.isin(live_shelves)).sum())
        df, unm = enrich(build_day(universe, rows, day))
        save_snapshot(df, day)
        done.append(day)
        log.info("%s: saved (%d locations, %d occupied rows, %d unmapped)", day, df.ShelfId.nunique(), int(df.occ.sum()), len(unm))
    log.info("saved %s | kept existing %s | no data %s | rows on locations deleted since: %d", done, skipped, empty, gone_rows)
    rebuild()
    log.info("tracker feed rebuilt")


if __name__ == "__main__":
    main()
