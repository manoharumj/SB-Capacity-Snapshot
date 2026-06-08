-- hist_inbound_v2.sql
-- Last 12 months of INFERRED inbound units per (UserId, FC, MonthStart), via
-- mass balance against the daily inventory snapshot instead of WROs.
--
-- WHY: hist_inbound.sql sources only dbo.FACT_WarehouseReceivingOrder. B2B
-- truckload / cross-dock / pallet-direct receipts that bypass the WRO workflow
-- are invisible there. An audit of the top-20 storage merchants found 12 of
-- them with ≤10% WRO coverage vs their outbound (Dossier, Hint, Clean Simple
-- Eats, etc. all show 0 WRO rows in 12mo despite millions in outbound). The
-- gastank's organic_in baseline then falls to ~0 for those merchants and the
-- projection silently drains them — driver behind the AMOS@ABE-5 issue.
--
-- METHOD: mass balance.  Inbound = ΔInventory + Outbound
--   ΔInventory = inventory_at_month_END - inventory_at_month_START
--   Outbound   = SUM shipment units that month
--   Inbound    = ΔInv + Out  (clamped at 0 — negatives = data hygiene, treat as 0)
--
-- This captures EVERY channel that increased on-hand inventory regardless of
-- how it physically arrived (WRO, B2B truck, transfer-in, return, adjustment).
--
-- PERF TRICKS for Synapse:
--   1. Filter Fact_InventoryDailySnapshot to JUST 13 month-boundary days (not
--      365) via a REPLICATEd #month_dates table — partition pruning if the
--      fact is partitioned on SnapshotDate (it typically is).
--   2. HEAP + DISTRIBUTION=HASH(UserId) on every temp so the final mass-balance
--      join is fully colocated — no data movement between distributions.
--   3. Pre-aggregate to (UserId, FC, SnapshotDate) before any joins so the
--      delta computation is on summarized rows, not raw inventory items.
--   4. Single scan each of Fact_InventoryDailySnapshot and dbo_Shipment.
--   5. DIM_FulfillmentCenter joined LAST on already-aggregated rows.
-- ─────────────────────────────────────────────────────────────────────────────

SET NOCOUNT ON;

-- ── 1) 13 month-boundary dates (first-of-month for last 12 months + opening) ──
-- Synapse Dedicated SQL Pool does NOT support VALUES as a derived table source
-- → use UNION ALL of SELECT-constants. Also does NOT support REPLICATE on
-- USER temp tables → use ROUND_ROBIN (13 rows; distribution choice is moot).
-- The join filter pushdown to Fact_InventoryDailySnapshot still works.
IF OBJECT_ID('tempdb..#month_dates') IS NOT NULL DROP TABLE #month_dates;
CREATE TABLE #month_dates
WITH (HEAP, DISTRIBUTION = ROUND_ROBIN) AS
            SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,   0, GETDATE())), MONTH(DATEADD(MONTH,   0, GETDATE())), 1) AS DATE) AS BoundaryDate
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -1, GETDATE())), MONTH(DATEADD(MONTH,  -1, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -2, GETDATE())), MONTH(DATEADD(MONTH,  -2, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -3, GETDATE())), MONTH(DATEADD(MONTH,  -3, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -4, GETDATE())), MONTH(DATEADD(MONTH,  -4, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -5, GETDATE())), MONTH(DATEADD(MONTH,  -5, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -6, GETDATE())), MONTH(DATEADD(MONTH,  -6, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -7, GETDATE())), MONTH(DATEADD(MONTH,  -7, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -8, GETDATE())), MONTH(DATEADD(MONTH,  -8, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -9, GETDATE())), MONTH(DATEADD(MONTH,  -9, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH, -10, GETDATE())), MONTH(DATEADD(MONTH, -10, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH, -11, GETDATE())), MONTH(DATEADD(MONTH, -11, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH, -12, GETDATE())), MONTH(DATEADD(MONTH, -12, GETDATE())), 1) AS DATE);

-- ── 2) Inventory totals at each month boundary, per (UserId, FC) ──
-- Single scan of Fact_InventoryDailySnapshot, filtered to 13 specific dates.
-- HASH(UserId) so the self-join below stays colocated.
IF OBJECT_ID('tempdb..#inv_boundary') IS NOT NULL DROP TABLE #inv_boundary;
CREATE TABLE #inv_boundary
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    fis.SnapshotDate,
    fi.UserId,
    fis.FulfillmentCenterId,
    SUM(CAST(fis.Quantity AS BIGINT)) AS InventoryUnits
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.FACT_Item fi  ON fi.InventoryId = fis.InventoryId
JOIN #month_dates md   ON md.BoundaryDate = fis.SnapshotDate
WHERE fis.Quantity > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936
GROUP BY fis.SnapshotDate, fi.UserId, fis.FulfillmentCenterId;

-- ── 3) Outbound units per (UserId, FC, MonthStart), 12-month window ──
-- Single scan of dw.Fact_Shipment (same source as hist_outbound.sql — uses
-- CompletionDateUTC / TotalUnitsShipped). Same HASH(UserId) so the final
-- mass-balance JOIN is colocated with #inv_boundary.
-- BIGINT cast prevents 8115 overflow on heavy-volume merchants.
-- Filters match hist_outbound.sql: positive units, not cancelled, not a return.
IF OBJECT_ID('tempdb..#out_monthly') IS NOT NULL DROP TABLE #out_monthly;
CREATE TABLE #out_monthly
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    s.UserId,
    s.FulfillmentCenterId,
    DATEFROMPARTS(YEAR(s.CompletionDateUTC), MONTH(s.CompletionDateUTC), 1) AS MonthStart,
    SUM(CAST(s.TotalUnitsShipped AS BIGINT))               AS Outbound_Units
FROM dw.Fact_Shipment s
WHERE s.CompletionDateUTC >= DATEFROMPARTS(YEAR(DATEADD(MONTH,-12,GETDATE())),
                                            MONTH(DATEADD(MONTH,-12,GETDATE())), 1)
  AND s.CompletionDateUTC <  CAST(GETDATE() AS DATE)
  AND s.TotalUnitsShipped > 0
  AND s.CancellationDate IS NULL
  AND (s.ReturnTypeId IS NULL OR s.ReturnTypeId = 0)
  AND s.UserId IS NOT NULL
  AND s.UserId <> 323936
GROUP BY s.UserId, s.FulfillmentCenterId,
         DATEFROMPARTS(YEAR(s.CompletionDateUTC), MONTH(s.CompletionDateUTC), 1);

-- ── 4) Mass balance: Inbound = (end_inv − start_inv) + outbound ──
-- Self-join #inv_boundary on next-month boundary (colocated via UserId).
-- Then attach outbound and the DIM lookup. Returns the components so callers
-- can audit; gastank only needs Inbound_Units.
SELECT
    b_start.UserId,
    b_start.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName  AS SiteName,
    b_start.SnapshotDate                                          AS MonthStart,
    b_start.InventoryUnits                                         AS Start_Inv_Units,
    ISNULL(b_end.InventoryUnits, 0)                                AS End_Inv_Units,
    ISNULL(b_end.InventoryUnits, 0) - b_start.InventoryUnits       AS Delta_Inv_Units,
    ISNULL(o.Outbound_Units, 0)                                    AS Outbound_Units,
    -- Inbound = ΔInv + Outbound, clamped non-negative
    -- (negatives = data hygiene quirks; treat as 0 so seasonality isn't poisoned)
    CASE
        WHEN (ISNULL(b_end.InventoryUnits, 0) - b_start.InventoryUnits
              + ISNULL(o.Outbound_Units, 0)) < 0 THEN 0
        ELSE (ISNULL(b_end.InventoryUnits, 0) - b_start.InventoryUnits
              + ISNULL(o.Outbound_Units, 0))
    END                                                            AS Inbound_Units
FROM #inv_boundary b_start
LEFT JOIN #inv_boundary b_end
       ON b_end.UserId             = b_start.UserId
      AND b_end.FulfillmentCenterId = b_start.FulfillmentCenterId
      AND b_end.SnapshotDate        = DATEADD(MONTH, 1, b_start.SnapshotDate)
LEFT JOIN #out_monthly o
       ON o.UserId             = b_start.UserId
      AND o.FulfillmentCenterId = b_start.FulfillmentCenterId
      AND o.MonthStart          = b_start.SnapshotDate
JOIN dbo.DIM_FulfillmentCenter fc
       ON fc.FulfillmentCenterId  = b_start.FulfillmentCenterId
WHERE fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
  -- Skip the still-in-progress current month (no valid end-of-month inventory yet)
  AND b_start.SnapshotDate < DATEFROMPARTS(YEAR(GETDATE()), MONTH(GETDATE()), 1)
OPTION (LABEL = 'CapacityDash:HistInboundV2:v1');

DROP TABLE #month_dates;
DROP TABLE #inv_boundary;
DROP TABLE #out_monthly;
