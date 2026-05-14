-- hist_outbound.sql
-- Last 12 months of outbound shipped units per (UserId, FC, MonthStart),
-- restricted to the active-merchant cohort (those with non-zero stored
-- inventory yesterday). Used by the capacity gas-tank to derive per-FC
-- monthly seasonality multipliers — captures Black Friday / Cyber Monday
-- outbound peak from prior-year actuals, scoped to merchants who still
-- exist at the site so churn doesn't pollute the signal.
--
-- Performance:
--   * #active_user_fc: HEAP + HASH(FulfillmentCenterId) so the join with
--     dw.Fact_Shipment is co-located on the same hash key.
--   * Inventory cohort uses single-day SnapshotDate (yesterday) — cheap.
--   * Final aggregation pre-buckets to MonthStart so result set is small
--     (≈ |active_users × FC × 12| rows, well under 100k typical).
-- ─────────────────────────────────────────────────────────────────────────────

SET NOCOUNT ON;

IF OBJECT_ID('tempdb..#active_user_fc') IS NOT NULL DROP TABLE #active_user_fc;
CREATE TABLE #active_user_fc
WITH (HEAP, DISTRIBUTION=HASH(FulfillmentCenterId)) AS
SELECT DISTINCT
    fi.UserId,
    fis.FulfillmentCenterId
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.FACT_Item fi ON fi.InventoryId = fis.InventoryId
WHERE fis.SnapshotDate = CAST(DATEADD(DAY,-1,GETDATE()) AS DATE)
  AND fis.Quantity > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936;

SELECT
    s.UserId,
    s.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName    AS SiteName,
    DATEFROMPARTS(YEAR(s.CompletionDateUTC), MONTH(s.CompletionDateUTC), 1) AS MonthStart,
    SUM(s.TotalUnitsShipped)                                       AS Outbound_Units,
    COUNT(DISTINCT s.ShipmentId)                                   AS Shipment_Count
FROM dw.Fact_Shipment s
JOIN #active_user_fc x
       ON x.UserId             = s.UserId
      AND x.FulfillmentCenterId = s.FulfillmentCenterId
JOIN dbo.DIM_FulfillmentCenter fc
       ON fc.FulfillmentCenterId = s.FulfillmentCenterId
WHERE s.CompletionDateUTC >= DATEFROMPARTS(YEAR(DATEADD(MONTH,-12,GETDATE())),
                                            MONTH(DATEADD(MONTH,-12,GETDATE())), 1)
  AND s.CompletionDateUTC <  CAST(GETDATE() AS DATE)
  AND s.TotalUnitsShipped > 0
  AND s.CancellationDate IS NULL
  AND (s.ReturnTypeId IS NULL OR s.ReturnTypeId = 0)
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
GROUP BY
    s.UserId,
    s.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
    DATEFROMPARTS(YEAR(s.CompletionDateUTC), MONTH(s.CompletionDateUTC), 1)
OPTION (LABEL = 'CapacityDash:HistOutbound:v2');

DROP TABLE #active_user_fc;
