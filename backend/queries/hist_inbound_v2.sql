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
--
-- BOUNDARY LEVEL = MEDIAN OF THE 7 DAILY SNAPSHOTS AROUND IT (2026-12-14).
-- The mass balance reads on-hand on exactly one day per month, so a snapshot
-- that is wrong on that day becomes a month of receipts. Live case: PHX-3,
-- InventoryId 21704969 (uid 386041), read 44 / 26 on 11-29/11-30, then
-- 120,398,199 on 12-01 and 12-02, then 32 from 12-06. Read on 12-01 alone it
-- booked 120.4M units of November inbound — 67% of the whole network's
-- November inbound — and a matching 120.4M fall in December.
-- Each InventoryId's boundary level is now the LOWER of (a) its reading on
-- the boundary day, as before, and (b) the median of its DAILY TOTALS from
-- D-3 to D+3. The two agree on any real step in stock, whichever side of the
-- boundary it falls, so receipts and drawdowns read exactly as before. They
-- differ only when the boundary day sits ABOVE the days around it, i.e. an
-- upward transient, and then the median wins. A transient lasting more than
-- half the window survives (b) — Love in Faith @ FTW-1 carried an extra ~23M
-- units for 4-6 days at a time in Jul/Aug 2026 — and falls back to (a) plus
-- the month-pair netting below, which already handled it; taking the median
-- alone made that case worse (June inbound 714K -> 36.2M), which is why this
-- is a MIN and not a plain median. Downward one-day dips are not corrected
-- (unchanged from before).
-- No size, ratio or ID is named. Absent on the boundary day = not held, as
-- before. Cost: 91 snapshot days scanned instead of 13 (~85s measured).
IF OBJECT_ID('tempdb..#window_dates') IS NOT NULL DROP TABLE #window_dates;
CREATE TABLE #window_dates
WITH (HEAP, DISTRIBUTION = ROUND_ROBIN) AS
SELECT md.BoundaryDate, CAST(DATEADD(DAY, o.Offset, md.BoundaryDate) AS DATE) AS DayDate
FROM #month_dates md
CROSS JOIN (          SELECT -3 AS Offset UNION ALL SELECT -2 UNION ALL SELECT -1
            UNION ALL SELECT  0 UNION ALL SELECT  1 UNION ALL SELECT  2 UNION ALL SELECT 3) o;

IF OBJECT_ID('tempdb..#item_boundary') IS NOT NULL DROP TABLE #item_boundary;
CREATE TABLE #item_boundary
WITH (HEAP, DISTRIBUTION = HASH(InventoryId)) AS
SELECT
    x.BoundaryDate, x.InventoryId, x.FulfillmentCenterId,
    -- lower of the boundary-day reading and the window median (see header)
    CASE WHEN x.DayOfQty < x.MedianQty THEN x.DayOfQty ELSE x.MedianQty END AS LevelQty
FROM (
    SELECT DISTINCT
        d.BoundaryDate,
        d.InventoryId,
        d.FulfillmentCenterId,
        PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY CAST(d.DayQty AS FLOAT))
            OVER (PARTITION BY d.BoundaryDate, d.InventoryId, d.FulfillmentCenterId) AS MedianQty,
        -- absent on the boundary day = not held, exactly as the old single-day read
        CAST(ISNULL(MAX(CASE WHEN d.SnapshotDate = d.BoundaryDate THEN d.DayQty END)
            OVER (PARTITION BY d.BoundaryDate, d.InventoryId, d.FulfillmentCenterId), 0) AS FLOAT) AS DayOfQty
    FROM (
        -- the snapshot holds one row per item per LOCATION, so total each day first;
        -- a median over raw rows would be a median of location quantities
        SELECT wd.BoundaryDate, fis.SnapshotDate, fis.InventoryId, fis.FulfillmentCenterId,
               SUM(CAST(fis.Quantity AS BIGINT)) AS DayQty
        FROM dbo.Fact_InventoryDailySnapshot fis
        JOIN #window_dates wd ON wd.DayDate = fis.SnapshotDate
        WHERE fis.Quantity >= 0
        GROUP BY wd.BoundaryDate, fis.SnapshotDate, fis.InventoryId, fis.FulfillmentCenterId
    ) d
) x;

IF OBJECT_ID('tempdb..#inv_boundary') IS NOT NULL DROP TABLE #inv_boundary;
CREATE TABLE #inv_boundary
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    ib.BoundaryDate AS SnapshotDate,
    fi.UserId,
    ib.FulfillmentCenterId,
    CAST(ROUND(SUM(ib.LevelQty), 0) AS BIGINT) AS InventoryUnits
FROM #item_boundary ib
JOIN dbo.FACT_Item fi ON fi.InventoryId = ib.InventoryId
WHERE ib.LevelQty > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936
GROUP BY ib.BoundaryDate, fi.UserId, ib.FulfillmentCenterId;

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
--
-- TWO CORRECTIONS (2026-11-03). Both are conservation fixes, not plausibility
-- guards: neither introduces a threshold.
--
-- (a) FIRST-RECEIPT MONTHS WERE STRUCTURALLY ABSENT. The old query read
--     `FROM #inv_boundary b_start`, and #inv_boundary only has a row where
--     Quantity > 0 at that boundary. A merchant-site empty on 1 March and
--     holding 500K units on 1 April produced NO March row at all — the single
--     biggest receipt month of its life was missing, not zero. Measured:
--     2,351 of 9,026 merchant-site pairs (26%) first appear mid-window already
--     holding stock, and 67,326,037 units arrived in a month absent from the
--     series — 55.7M of it in pairs that appeared in the last 6 months, i.e.
--     exactly the new_lite cohort whose thin history the engine then blends
--     against parent and network averages. It also depressed `own_months`,
--     which drives the own-weight in that blend.
--     Fixed by spining every (UserId, FC) across every boundary and taking
--     ISNULL(start, 0), so an empty opening month is a real zero.
--
-- (b) THE CLAMP AT ZERO WAS ASYMMETRIC ABOUT A TRANSIENT. `max(0, ΔInv + Out)`
--     keeps a bad snapshot's RISE as genuine inbound and discards its FALL.
--     Measured: 12,315 months (15.5%) had a negative mass balance and were
--     zeroed, discarding 157,426,669 units — so the engine's own history
--     asserted the network ACCUMULATED 109M units over 12 months while the
--     snapshots it was computed from say it SHED 48M. On the 6-month window
--     fit_trend reads, the sign was flipped near-symmetrically: +11.3M
--     units/month of accumulation against a true −11.1M.
--     Live case, Love in Faith (uid 411254) @ FTW-1: inventory 1,641,513 →
--     71,563,785 → 1,567,084 across Jul/Aug 2026. One bad snapshot day
--     injected 70.5M units of phantom inbound permanently; its 6-month inbound
--     level read 12,153,386 units/mo against a true net flow of 563,335 (21.6x).
--     Fixed by NETTING a negative month against the month that produced it,
--     rather than dropping it: adjusted[m] = max(0, raw[m] + LEAST(0, raw[m+1])).
--     On the case above that gives Jul 982,154 and Aug 0 instead of 70.5M and 0.
--     The clamp itself stays — negative inbound is meaningless — but the mass
--     is now conserved across the pair instead of vanishing.
--     `Discarded_Units` is emitted so what is still dropped stays auditable.

WITH spine AS (
    -- every (UserId, FC) against every boundary, so an opening month that was
    -- empty is a zero rather than an absent row
    SELECT p.UserId, p.FulfillmentCenterId, md.BoundaryDate
    FROM (SELECT DISTINCT UserId, FulfillmentCenterId FROM #inv_boundary) p
    CROSS JOIN #month_dates md
),
balanced AS (
    SELECT
        sp.UserId,
        sp.FulfillmentCenterId,
        sp.BoundaryDate                                   AS MonthStart,
        ISNULL(b_start.InventoryUnits, 0)                 AS Start_Inv_Units,
        ISNULL(b_end.InventoryUnits,   0)                 AS End_Inv_Units,
        ISNULL(b_end.InventoryUnits, 0)
            - ISNULL(b_start.InventoryUnits, 0)           AS Delta_Inv_Units,
        ISNULL(o.Outbound_Units, 0)                       AS Outbound_Units,
        ISNULL(b_end.InventoryUnits, 0) - ISNULL(b_start.InventoryUnits, 0)
            + ISNULL(o.Outbound_Units, 0)                 AS Raw_Inbound_Units
    FROM spine sp
    LEFT JOIN #inv_boundary b_start
           ON b_start.UserId              = sp.UserId
          AND b_start.FulfillmentCenterId = sp.FulfillmentCenterId
          AND b_start.SnapshotDate        = sp.BoundaryDate
    LEFT JOIN #inv_boundary b_end
           ON b_end.UserId              = sp.UserId
          AND b_end.FulfillmentCenterId = sp.FulfillmentCenterId
          AND b_end.SnapshotDate        = DATEADD(MONTH, 1, sp.BoundaryDate)
    LEFT JOIN #out_monthly o
           ON o.UserId              = sp.UserId
          AND o.FulfillmentCenterId = sp.FulfillmentCenterId
          AND o.MonthStart          = sp.BoundaryDate
    -- EXCLUDE THE INCOMPLETE CURRENT MONTH HERE, not after the LEAD. Its end
    -- boundary is next month's first, which does not exist yet, so its raw
    -- balance is (0 - start + outbound) — hugely negative by construction. With
    -- the filter applied later, that artefact was netted back into the LAST
    -- COMPLETE month and wiped it: Love in Faith @ FTW-1 October went from a
    -- genuine +838,603 to 0. It must be a WHERE on the CTE, not an extra ON
    -- predicate of the LEFT JOIN above, or it filters the joined rows instead
    -- of the spine and nothing is excluded at all.
    WHERE sp.BoundaryDate < DATEFROMPARTS(YEAR(GETDATE()), MONTH(GETDATE()), 1)
),
netted AS (
    SELECT b.*,
           LEAD(b.Raw_Inbound_Units) OVER (
               PARTITION BY b.UserId, b.FulfillmentCenterId
               ORDER BY b.MonthStart)                     AS Next_Raw
    FROM balanced b
)
SELECT
    n.UserId,
    n.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName  AS SiteName,
    n.MonthStart,
    n.Start_Inv_Units,
    n.End_Inv_Units,
    n.Delta_Inv_Units,
    n.Outbound_Units,
    -- net the following month's deficit against this month, then clamp
    CASE WHEN n.Raw_Inbound_Units
              + CASE WHEN ISNULL(n.Next_Raw, 0) < 0 THEN n.Next_Raw ELSE 0 END < 0
         THEN 0
         ELSE n.Raw_Inbound_Units
              + CASE WHEN ISNULL(n.Next_Raw, 0) < 0 THEN n.Next_Raw ELSE 0 END
    END                                                           AS Inbound_Units,
    -- mass still dropped after netting, so it is visible rather than silent
    CASE WHEN n.Raw_Inbound_Units
              + CASE WHEN ISNULL(n.Next_Raw, 0) < 0 THEN n.Next_Raw ELSE 0 END < 0
         THEN -(n.Raw_Inbound_Units
              + CASE WHEN ISNULL(n.Next_Raw, 0) < 0 THEN n.Next_Raw ELSE 0 END)
         ELSE 0
    END                                                           AS Discarded_Units
FROM netted n
JOIN dbo.DIM_FulfillmentCenter fc
       ON fc.FulfillmentCenterId = n.FulfillmentCenterId
WHERE fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
  -- (the incomplete current month is already excluded in `balanced`, above)
  -- drop spine rows for a pair that genuinely had nothing either side
  AND NOT (n.Start_Inv_Units = 0 AND n.End_Inv_Units = 0 AND n.Outbound_Units = 0)
OPTION (LABEL = 'CapacityDash:HistInboundV2:v3');

DROP TABLE #month_dates;
DROP TABLE #window_dates;
DROP TABLE #item_boundary;
DROP TABLE #inv_boundary;
DROP TABLE #out_monthly;
