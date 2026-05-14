-- hazmat_inventory.sql
-- Per-site hazmat inventory weight (lbs) — latest snapshot date only.
-- Used by MBR: "# Non-Haz Sites >10k lbs Flammable On-Hand"
--
-- Methodology:
--   - Filters fact_item.is_hazmat = 1 (flammable / hazardous items)
--   - Weight = SUM(quantity × WeightOz) / 16  →  lbs
--   - Latest available snapshot only (GETDATE()-1)
--   - Active SFN/SIC sites only (FulfillmentCenterTypeId IN (1,2))

SELECT
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName  AS SiteName,
    SUM(fis.Quantity * ISNULL(fi.WeightOz, 0) / 16.0)            AS hazmat_lbs,
    SUM(fis.Quantity)                                             AS hazmat_units,
    COUNT(DISTINCT fi.InventoryId)                                AS hazmat_skus
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.DIM_Shelf             a   ON a.ShelfId              = fis.ShelfId
JOIN dbo.DIM_FulfillmentCenter fc  ON fc.FulfillmentCenterId = a.FulfillmentCenterId
JOIN dbo.fact_item             fi  ON fi.InventoryId         = fis.InventoryId
WHERE fis.SnapshotDate         = CAST(GETDATE() - 1 AS DATE)
  AND fi.is_hazmat             = 1
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
  AND a.BinTypeId              IN (1, 2)
  AND a.Deleted                = 0
GROUP BY
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName
ORDER BY hazmat_lbs DESC;
