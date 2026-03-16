-- Last 14 days · UserId × Site × Date grain · merchant concentration panel
-- Kept minimal: no outside-map join, no DISTINCT counts — just cube and units
SET NOCOUNT ON;

SELECT
    fis.SnapshotDate                                                        AS weekstart,
    fc.NearestAirport_Code_SequenceNumber+' '+fc.CenterName                AS SiteName,
    fc.RegionName                                                           AS regionname,
    a.TypeId,
    fi.UserId,
    SUM((fis.quantity * (fi.LengthDec * fi.WidthDec * fi.HeightDec)) / 1728) AS Product_cube_stored,
    SUM(fis.Quantity)                                                       AS units_stored,
    COUNT(DISTINCT fi.InventoryId)                                          AS dist_SKUs,
    COUNT(DISTINCT a.BinNumber)                                             AS loc_count,
    COUNT(DISTINCT CASE WHEN a.IsReachable = 1 THEN a.BinNumber END)       AS reach_occ_loc_count

FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.DIM_Shelf              a   ON a.ShelfId              = fis.ShelfId
JOIN dbo.DIM_FulfillmentCenter  fc  ON fc.FulfillmentCenterId = a.FulfillmentCenterId
JOIN dbo.fact_item              fi  ON fi.InventoryId         = fis.InventoryId

WHERE fis.SnapshotDate >= CAST(GETDATE() - 14 AS DATE)
  AND fis.SnapshotDate <  CAST(GETDATE()      AS DATE)
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
  AND a.BinTypeId IN (1, 2)
  AND a.Deleted   = 0

GROUP BY
    fis.SnapshotDate,
    fc.NearestAirport_Code_SequenceNumber+' '+fc.CenterName,
    fc.RegionName,
    a.TypeId,
    fi.UserId

ORDER BY fis.SnapshotDate, SiteName