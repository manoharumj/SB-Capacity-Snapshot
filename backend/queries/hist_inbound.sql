-- hist_inbound.sql
-- Last 12 months of received WRO units per (UserId, FC, MonthStart),
-- restricted to the active-merchant cohort (non-zero inventory yesterday).
-- Used by the capacity gas-tank to derive per-FC inbound-ramp multipliers
-- — captures the seasonal pre-peak inventory build (Sep-Nov) from prior-
-- year actuals, scoped to merchants who still exist so churn doesn't
-- inflate the historical signal.
--
-- Performance: same shape as hist_outbound.sql — HEAP + HASH(FC) cohort,
-- co-located join with FACT_WarehouseReceivingOrder.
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
    a.UserId,
    a.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName     AS SiteName,
    DATEFROMPARTS(YEAR(a.ArrivedOn), MONTH(a.ArrivedOn), 1)         AS MonthStart,
    SUM(a.Quantity)                                                  AS Inbound_Units,
    COUNT(DISTINCT a.RequestId)                                      AS WRO_Count
FROM dbo.FACT_WarehouseReceivingOrder a
JOIN #active_user_fc x
       ON x.UserId             = a.UserId
      AND x.FulfillmentCenterId = a.FulfillmentCenterId
JOIN dbo.DIM_FulfillmentCenter fc
       ON fc.FulfillmentCenterId = a.FulfillmentCenterId
WHERE a.ArrivedOn >= DATEFROMPARTS(YEAR(DATEADD(MONTH,-12,GETDATE())),
                                   MONTH(DATEADD(MONTH,-12,GETDATE())), 1)
  AND a.ArrivedOn <  CAST(GETDATE() AS DATE)
  AND a.Status    = 2
  AND a.BoxStatus = 2
  AND fc.FulfillmentCenterTypeId IN (1,2)
  AND fc.IsTestFulfillmentCenter = 0
GROUP BY
    a.UserId,
    a.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
    DATEFROMPARTS(YEAR(a.ArrivedOn), MONTH(a.ArrivedOn), 1)
OPTION (LABEL = 'CapacityDash:HistInbound:v1');

DROP TABLE #active_user_fc;
