-- dims_outliers.sql
--
-- Find the SPECIFIC InventoryIds whose recorded dims make their stored cube
-- physically impossible for the locations they sit in. Diagnostic, run on
-- demand — not part of any refresh.
--
-- WHY. The project's standing rule is to prove and fix the individual bad
-- record rather than clamp the aggregate (AMOS case-vs-each, Paperlike
-- millimetres). This query is the "prove" half: it names the InventoryId, the
-- merchant, the site, the raw dims and the implied cu ft per unit, so Item
-- Management can correct the source.
--
-- The test is PHYSICAL IMPOSSIBILITY, not a statistical threshold: a unit's
-- recorded volume is compared against the capacity of the location type it is
-- actually stored in. A Bin is 0.91 cu ft; a single unit recorded at 5,000
-- cu ft in a bin slot is not dense, it is wrong.
--
-- Grain: one row per (UserId, SiteName, TypeId, InventoryId).
-- Derived from the user's validated "N8N Replit Current Inventory" query —
-- same joins, same filters, same Vol_stored expression.

SELECT
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName   AS SiteName,
    fa.UserId,
    du.CompanyName,
    A.TypeId,
    fa.InventoryID,
    fi.ItemName,
    SUM(CAST(fa.Quantity AS BIGINT))                              AS units,
    COUNT(DISTINCT A.BinNumber)                                   AS locs,
    CAST(fi.LengthDec AS DECIMAL(18,3))                           AS LengthDec,
    CAST(fi.WidthDec  AS DECIMAL(18,3))                           AS WidthDec,
    CAST(fi.HeightDec AS DECIMAL(18,3))                           AS HeightDec,
    -- cu ft for ONE unit, as the cube formula computes it
    CAST((fi.LengthDec * fi.WidthDec * fi.HeightDec) / 1728.0
         AS DECIMAL(18,4))                                        AS cuft_per_unit,
    -- total stored cube attributed to this SKU here
    CAST(SUM(CAST(fa.Quantity AS BIGINT)
             * (fi.LengthDec * fi.WidthDec * fi.HeightDec) / 1728.0)
         AS DECIMAL(18,1))                                        AS vol_stored,
    -- physical capacity of the locations it occupies, by type
    CAST(COUNT(DISTINCT A.BinNumber) *
         CASE A.TypeId
              WHEN 1 THEN 0.91  WHEN 2 THEN 60.0 WHEN 3 THEN 6.71
              WHEN 4 THEN 30.0  WHEN 5 THEN 120.0 WHEN 6 THEN 0.91
              WHEN 7 THEN 6.71  WHEN 8 THEN 80.0 WHEN 9 THEN 240.0
              WHEN 10 THEN 0.91 WHEN 11 THEN 0.91 ELSE 0.0 END
         AS DECIMAL(18,1))                                        AS phys_cap_cuft
FROM dbo.Fact_InventoryAmounts fa
    JOIN dbo.DIM_Shelf A
        ON fa.ShelfID = A.ShelfId
    JOIN dbo.DIM_FulfillmentCenter fc
        ON fc.FulfillmentCenterId = A.FulfillmentCenterId
    LEFT JOIN dbo.fact_item fi
        ON fi.InventoryId = fa.InventoryID
    LEFT JOIN dbo.DIM_User du
        ON du.UserId = fa.UserId
WHERE A.Deleted = 0
  AND fa.Deleted = 0
  AND fa.ShelfID > 1
  AND fa.BinTypeID IN (1, 2)
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
  AND fc.IsActive = 1
  AND fa.Quantity > 0
  AND fi.LengthDec > 0 AND fi.WidthDec > 0 AND fi.HeightDec > 0
  -- A single unit that cannot fit in the location type holding it.
  -- Pallette/DoublePallet/BulkPallet/TallPallet are large enough that a real
  -- oversize unit is plausible, so the test is applied to the small types only,
  -- where the physical ceiling is unambiguous.
  AND A.TypeId IN (1, 3, 6, 7, 10, 11)
  AND ((fi.LengthDec * fi.WidthDec * fi.HeightDec) / 1728.0) >
      CASE A.TypeId
           WHEN 1 THEN 0.91 WHEN 3 THEN 6.71 WHEN 6 THEN 0.91
           WHEN 7 THEN 6.71 WHEN 10 THEN 0.91 ELSE 0.91 END
GROUP BY fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
         fa.UserId, du.CompanyName, A.TypeId, fa.InventoryID, fi.ItemName,
         fi.LengthDec, fi.WidthDec, fi.HeightDec
OPTION (LABEL = 'CapacityDash:DimsOutliers:v1');
