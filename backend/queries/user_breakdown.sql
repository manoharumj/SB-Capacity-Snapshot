-- user_breakdown.sql
-- Last 14 days · UserId × Site × Date × TypeId grain · merchant concentration panel
--
-- WINDOW: 14 days. Frontend consumers (alerts consol DoD, charts merchant
-- breakdown, region drill-downs) only need latest + previous date. 14d gives
-- two-week WoW comparisons with a buffer. Cutting from 30d roughly halves
-- the row count and the Excel write time.
--
-- VALIDATION FIX (2026-03): dist_SKUs double-counting corrected.
--   Previously: COUNT(DISTINCT InventoryId) was computed per TypeId group.
--   If a merchant stored the same SKU in both bins (TypeId=1) and pallets (TypeId=2)
--   on the same day at the same site, the frontend summed both rows and double-counted.
--   Fix: true_dist_SKUs computed in a separate CTE without the TypeId dimension.
--   Frontend should use true_dist_SKUs for total SKU display.
--
-- Also validated vs PowerBI CurrentInvSnapshot:
--   VolumeStored      = Product_cube_stored  ✓ (same L×W×H / 1728 formula)
--   TotalLocations    = SUM(loc_count)        ✓ (COUNT DISTINCT BinNumber)
--   Reachable_locs    = reach_occ_loc_count   ✓ (IsReachable=1 BinNumbers)
--   StoredUnits       = units_stored          ✓ (SUM Quantity)

SET NOCOUNT ON;

-- ── True per-(date, site, user) distinct SKU count (cross-TypeId correct) ────
WITH sku_totals AS (
    SELECT
        fis.SnapshotDate,
        fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName AS SiteName,
        fi.UserId,
        COUNT(DISTINCT fi.InventoryId)                              AS true_dist_SKUs
    FROM dbo.Fact_InventoryDailySnapshot fis
    JOIN dbo.DIM_Shelf             a  ON a.ShelfId             = fis.ShelfId
    JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = a.FulfillmentCenterId
    JOIN dbo.fact_item             fi ON fi.InventoryId         = fis.InventoryId
    WHERE fis.SnapshotDate >= CAST(GETDATE() - 14 AS DATE)
      AND fis.SnapshotDate <  CAST(GETDATE()      AS DATE)
      AND fc.FulfillmentCenterTypeId IN (1, 2)
      AND fc.IsTestFulfillmentCenter  = 0
      AND a.BinTypeId IN (1, 2)
      AND a.Deleted   = 0
    GROUP BY
        fis.SnapshotDate,
        fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
        fi.UserId
)

SELECT
    fis.SnapshotDate                                                            AS weekstart,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName                AS SiteName,
    fc.RegionName                                                               AS regionname,
    a.TypeId,
    fi.UserId,
    SUM((fis.quantity * (fi.LengthDec * fi.WidthDec * fi.HeightDec)) / 1728)   AS Product_cube_stored,
    SUM(fis.Quantity)                                                           AS units_stored,
    -- dist_SKUs: per-TypeId count (useful for location-type breakdown in UI)
    COUNT(DISTINCT fi.InventoryId)                                              AS dist_SKUs,
    -- true_dist_SKUs: cross-TypeId correct total; use this for merchant SKU count display
    MAX(st.true_dist_SKUs)                                                      AS true_dist_SKUs,
    COUNT(DISTINCT a.BinNumber)                                                 AS loc_count,
    COUNT(DISTINCT CASE WHEN a.IsReachable = 1 THEN a.BinNumber END)           AS reach_occ_loc_count

FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.DIM_Shelf             a  ON a.ShelfId             = fis.ShelfId
JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = a.FulfillmentCenterId
JOIN dbo.fact_item             fi ON fi.InventoryId         = fis.InventoryId
LEFT JOIN sku_totals            st ON st.SnapshotDate = fis.SnapshotDate
                                   AND st.SiteName    = fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName
                                   AND st.UserId      = fi.UserId

WHERE fis.SnapshotDate >= CAST(GETDATE() - 14 AS DATE)
  AND fis.SnapshotDate <  CAST(GETDATE()      AS DATE)
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
  AND a.BinTypeId IN (1, 2)
  AND a.Deleted   = 0

GROUP BY
    fis.SnapshotDate,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
    fc.RegionName,
    a.TypeId,
    fi.UserId

ORDER BY fis.SnapshotDate, SiteName;
