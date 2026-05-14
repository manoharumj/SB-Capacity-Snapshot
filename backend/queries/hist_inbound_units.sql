-- hist_inbound_units.sql  (v2 — includes Hub→spoke transfer flow)
-- Last 12 months of received-WRO units, attributed to the FC where the
-- inventory actually ended up (the spoke), NOT where the WRO first landed
-- (the Hub).
--
-- v1 was missing inventory that flowed Hub → spoke via TransferPlan, leaving
-- many spoke FCs (e.g. ONT-1, ABE-4) with near-zero inbound while their
-- outbound was healthy. Cross-check against Darc Sport @ ONT-1: workbook
-- shows 162k/mo IB; v1 returned 5k/mo (32× under).
--
-- Logic:
--   1. Pull received WROs (Status=2 AND BoxStatus=2 AND ArrivedOn in past 12mo).
--   2. For each WRO, find any TransferPlan rows that reference it.
--   3. UNION:
--        residuals — WRO quantity minus sum-of-transfers, credited at the
--                    Hub FC (covers direct receipts AND partial-transfer
--                    portions that stayed at the Hub).
--        transfers — each TransferPlanLine quantity, credited at the
--                    DestinationFulfillmentCenterId.
--   4. Group by (UserId, FCId, MonthStart) and sum.
--
-- Cohort: active merchants (anyone with non-zero stored inventory yesterday)
-- to keep the cardinality reasonable. UserId 323936 excluded (test/internal).

SET NOCOUNT ON;

IF OBJECT_ID('tempdb..#active_users') IS NOT NULL DROP TABLE #active_users;
CREATE TABLE #active_users
WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT DISTINCT
    fi.UserId
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.FACT_Item fi ON fi.InventoryId = fis.InventoryId
WHERE fis.SnapshotDate = CAST(DATEADD(DAY,-1,GETDATE()) AS DATE)
  AND fis.Quantity > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936;

-- ── 1. Received WROs in last 12 months ─────────────────────────────────────
IF OBJECT_ID('tempdb..#wro') IS NOT NULL DROP TABLE #wro;
CREATE TABLE #wro
WITH (HEAP, DISTRIBUTION=HASH(RequestId)) AS
SELECT
    a.UserId,
    a.FulfillmentCenterId                                            AS HubFC,
    a.RequestId,
    a.Quantity,
    DATEFROMPARTS(YEAR(a.ArrivedOn), MONTH(a.ArrivedOn), 1)          AS MonthStart
FROM dbo.FACT_WarehouseReceivingOrder a
JOIN #active_users x ON x.UserId = a.UserId
WHERE a.ArrivedOn >= DATEFROMPARTS(YEAR(DATEADD(MONTH,-12,GETDATE())),
                                    MONTH(DATEADD(MONTH,-12,GETDATE())), 1)
  AND a.ArrivedOn <  CAST(GETDATE() AS DATE)
  AND a.Status    = 2
  AND a.BoxStatus = 2;

-- ── 2. TransferPlan lines for those WROs ───────────────────────────────────
IF OBJECT_ID('tempdb..#transfers') IS NOT NULL DROP TABLE #transfers;
CREATE TABLE #transfers
WITH (HEAP, DISTRIBUTION=HASH(RequestId)) AS
SELECT
    tp.ReferenceId                          AS RequestId,
    tpl.DestinationFulfillmentCenterId,
    SUM(CAST(tpl.quantity AS BIGINT))       AS TransferUnits
FROM Hist_InboundManagement.dbo_TransferPlan tp
JOIN Hist_InboundManagement.dbo_TransferPlanLine tpl
    ON tpl.TransferPlanId = tp.TransferPlanId
   AND tpl.IsDeleted    = 0
   AND tpl.DWIsCurrent  = 1
WHERE tp.ReferenceId IN (SELECT RequestId FROM #wro)
GROUP BY tp.ReferenceId, tpl.DestinationFulfillmentCenterId;

-- ── 3. Total transferred per WRO (for residual calc) ───────────────────────
IF OBJECT_ID('tempdb..#wro_transfer_totals') IS NOT NULL DROP TABLE #wro_transfer_totals;
CREATE TABLE #wro_transfer_totals
WITH (HEAP, DISTRIBUTION=HASH(RequestId)) AS
SELECT RequestId, SUM(CAST(TransferUnits AS BIGINT)) AS TotalTransferred
FROM #transfers
GROUP BY RequestId;

-- ── 4. Combine residuals (Hub leftovers) + spoke transfers, then aggregate ─
WITH combined AS (
    -- Hub residuals: WRO quantity minus what was transferred out
    SELECT
        w.UserId,
        w.HubFC                            AS FulfillmentCenterId,
        w.MonthStart,
        w.Quantity - COALESCE(tt.TotalTransferred, 0) AS Inbound_Units,
        w.RequestId
    FROM #wro w
    LEFT JOIN #wro_transfer_totals tt ON tt.RequestId = w.RequestId
    WHERE w.Quantity - COALESCE(tt.TotalTransferred, 0) > 0

    UNION ALL

    -- Spoke transfers: each TransferPlanLine credited at its destination
    SELECT
        w.UserId,
        t.DestinationFulfillmentCenterId   AS FulfillmentCenterId,
        w.MonthStart,
        t.TransferUnits                    AS Inbound_Units,
        w.RequestId
    FROM #transfers t
    JOIN #wro w ON w.RequestId = t.RequestId
)
SELECT
    c.UserId,
    c.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName     AS SiteName,
    c.MonthStart,
    SUM(CAST(c.Inbound_Units AS BIGINT))                             AS Inbound_Units,
    COUNT(DISTINCT c.RequestId)                                      AS WRO_Count
FROM combined c
JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = c.FulfillmentCenterId
WHERE fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
GROUP BY
    c.UserId,
    c.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
    c.MonthStart
OPTION (LABEL = 'CapacityDash:HistInbound:v2');

DROP TABLE #active_users;
DROP TABLE #wro;
DROP TABLE #transfers;
DROP TABLE #wro_transfer_totals;
