-- hist_outbound_units.sql
-- Last 12 months of shipped units, grouped by (UserId × FC × MonthStart).
-- Active-merchant cohort = anyone with non-zero stored inventory on the MOST
-- RECENT available daily snapshot (searched over the last 10 days).
--
-- WHY "most recent available" not "yesterday": the cohort used to gate on
-- SnapshotDate = yesterday exactly. When that one day's Fact_InventoryDailySnapshot
-- partition isn't populated yet (load lag / weekend), the cohort came back EMPTY
-- and the whole query returned 0 rows — which silently collapsed every merchant
-- to 'deadwood' in build_gastank_v2 (or forced a different-cohort reconstruction
-- fallback that inflates the forward projection). Anchoring on MAX(SnapshotDate)
-- over a 10-day lookback keeps the identical "current inventory holders" semantics
-- but is immune to a missing single day. (2026-06-30 hardening.)
--
-- Skips cancelled shipments and returns (ReturnTypeId IS NULL OR = 0) so the
-- counts are clean outbound volume only. Output feeds build_gastank_v2.py
-- as the outbound baseline (recent 3-month MA) and as the prior-year basis
-- for per-merchant seasonality indices.

SET NOCOUNT ON;

-- Newest inventory-snapshot day actually present in the last 10 days (immune to
-- a missing 'yesterday' partition). Empty only if the snapshot fact has had no
-- load for 10+ days — a real outage the build SHOULD fail loudly on.
DECLARE @snap DATE = (
    SELECT MAX(SnapshotDate)
    FROM dbo.Fact_InventoryDailySnapshot
    WHERE SnapshotDate >= CAST(DATEADD(DAY,-10,GETDATE()) AS DATE)
      AND SnapshotDate <= CAST(GETDATE() AS DATE)
);

IF OBJECT_ID('tempdb..#active_user_fc') IS NOT NULL DROP TABLE #active_user_fc;
CREATE TABLE #active_user_fc
WITH (HEAP, DISTRIBUTION=HASH(FulfillmentCenterId)) AS
SELECT DISTINCT
    fi.UserId,
    fis.FulfillmentCenterId
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.FACT_Item fi ON fi.InventoryId = fis.InventoryId
WHERE fis.SnapshotDate = @snap
  AND fis.Quantity > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936;

SELECT
    s.UserId,
    s.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName    AS SiteName,
    DATEFROMPARTS(YEAR(s.CompletionDateUTC), MONTH(s.CompletionDateUTC), 1) AS MonthStart,
    SUM(CAST(s.TotalUnitsShipped AS BIGINT))                       AS Outbound_Units,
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
