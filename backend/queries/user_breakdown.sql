-- user_breakdown.sql
-- Last 14 days · UserId × Site × Date × TypeId grain · merchant concentration panel
--
-- WINDOW: 14 days. Frontend consumers (alerts consol DoD, charts merchant
-- breakdown, region drill-downs) only need latest + previous date. 14d gives
-- two-week WoW comparisons with a buffer.
--
-- PERF FIX (2026-06): Synapse was running the 4-table join twice — once for
-- the sku_totals CTE and once for the main SELECT — because Synapse SQL does
-- NOT cache CTE results. Materialize into a #base temp with HASH(UserId)
-- distribution, derive #sku_totals from it, then aggregate. Same logic,
-- single physical scan of the underlying facts.
--
-- VALIDATION FIX (2026-03): dist_SKUs vs true_dist_SKUs split preserved.
--   dist_SKUs       — per-TypeId count (useful for location-type breakdown)
--   true_dist_SKUs  — cross-TypeId distinct (use for merchant SKU display)
--
-- Validated vs PowerBI CurrentInvSnapshot:
--   VolumeStored      = Product_cube_stored  ✓
--   TotalLocations    = SUM(loc_count)        ✓
--   Reachable_locs    = reach_occ_loc_count   ✓
--   StoredUnits       = units_stored          ✓

SET NOCOUNT ON;

-- ── 1) Single materialized base row set (one scan of the facts) ─────────────
IF OBJECT_ID('tempdb..#base') IS NOT NULL DROP TABLE #base;

CREATE TABLE #base
WITH (DISTRIBUTION = HASH(UserId), HEAP)
AS
SELECT
    fis.SnapshotDate,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName AS SiteName,
    fc.RegionName,
    a.TypeId,
    fi.UserId,
    fi.InventoryId,
    a.BinNumber,
    a.IsReachable,
    fis.Quantity,
    fi.LengthDec,
    fi.WidthDec,
    fi.HeightDec
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.DIM_Shelf             a  ON a.ShelfId             = fis.ShelfId
JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = a.FulfillmentCenterId
JOIN dbo.fact_item             fi ON fi.InventoryId         = fis.InventoryId
WHERE fis.SnapshotDate >= CAST(GETDATE() - 14 AS DATE)
  AND fis.SnapshotDate <  CAST(GETDATE()      AS DATE)
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
  AND a.BinTypeId                IN (1, 2)
  AND a.Deleted                   = 0;

-- ── 2) True per-(date,site,user) distinct SKU count (cross-TypeId correct) ──
IF OBJECT_ID('tempdb..#sku_totals') IS NOT NULL DROP TABLE #sku_totals;

CREATE TABLE #sku_totals
WITH (DISTRIBUTION = HASH(UserId), HEAP)
AS
SELECT
    SnapshotDate,
    SiteName,
    UserId,
    COUNT(DISTINCT InventoryId) AS true_dist_SKUs
FROM #base
GROUP BY SnapshotDate, SiteName, UserId;

-- ── 3) Final aggregation at (date, site, region, TypeId, user) grain ────────
SELECT
    b.SnapshotDate                                                                  AS weekstart,
    b.SiteName,
    b.RegionName                                                                    AS regionname,
    b.TypeId,
    b.UserId,
    SUM((b.Quantity * (b.LengthDec * b.WidthDec * b.HeightDec)) / 1728)             AS Product_cube_stored,
    SUM(b.Quantity)                                                                  AS units_stored,
    COUNT(DISTINCT b.InventoryId)                                                    AS dist_SKUs,
    MAX(st.true_dist_SKUs)                                                           AS true_dist_SKUs,
    COUNT(DISTINCT b.BinNumber)                                                      AS loc_count,
    COUNT(DISTINCT CASE WHEN b.IsReachable = 1 THEN b.BinNumber END)                AS reach_occ_loc_count
FROM #base b
LEFT JOIN #sku_totals st
       ON st.SnapshotDate = b.SnapshotDate
      AND st.SiteName     = b.SiteName
      AND st.UserId       = b.UserId
GROUP BY
    b.SnapshotDate,
    b.SiteName,
    b.RegionName,
    b.TypeId,
    b.UserId;

DROP TABLE #base;
DROP TABLE #sku_totals;
