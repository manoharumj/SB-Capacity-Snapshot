-- Inbound WRO Forecast: open WROs awaiting arrival
-- Based on working query — minimal changes:
--   1. Final SELECT uses Units * Cuft (raw cu ft) instead of /60 (PEs)
--   2. SiteName resolved via DIM_FulfillmentCenter for frontend matching
--   3. Overdue WROs (past ExpectedDateOfArrival) snapped to current week start

-- DIMS CORRECTION LOOKUP (derived, no hardcoded InventoryIds — 2026-09-22).
-- Two independent recording faults inflate FACT_Item-derived cube. Both are
-- corrected by a divisor, and in both cases THE PRECONDITION IS THE VALIDATION:
-- a row is only corrected when the raw value is impossible for a single unit
-- AND the corrected value lands in a physically sane range. A fault that fails
-- either side is left alone rather than force-fitted.
--
--   1. CASE-vs-EACH. L/W/H holds the MASTER CASE dimensions while quantity
--      counts eaches. Divisor = that SKU's own Master Case / Case pack qty
--      from Hist_InventoryManagement.dbo_PackDescription. Mirrors the rule in
--      user_breakdown.sql — see that file's header for the full proof.
--   2. MILLIMETRES-AS-INCHES. L/W/H captured in mm but this formula
--      (x0.00058 = 1/1728) assumes inches, so cube is 25.4^3 = 16387.064x too
--      large. Found at Paperlike GmbH (UK): raw dims like 330 x 240 x 4 imply
--      183-350 cuft for a screen protector; /16387.064 gives 0.011-0.021
--      cuft/unit, landing among that product line's correctly-entered siblings.
--      Gate is deliberately far above any real single sellable unit (the
--      largest legitimate item seen is a 22.3 cuft Walmart display stand).
--
-- Both are SELF-HEALING: keyed on live dims, so a source correction by Item
-- Management drops the row out of the lookup automatically.
IF OBJECT_ID('tempdb..#wro_dims_fix') IS NOT NULL DROP TABLE #wro_dims_fix;
CREATE TABLE #wro_dims_fix
WITH (DISTRIBUTION = HASH(InventoryId), HEAP)
AS
SELECT InventoryId, CAST(Divisor AS DECIMAL(18,4)) AS Divisor
FROM (
    -- 1. case-vs-each. Gated on PHYSICAL IMPOSSIBILITY, not pack data alone:
    --    the merchant must be storing more cube per occupied location than the
    --    largest location type can hold (DoublePallet, 120 cu ft), which cannot
    --    be true of correctly recorded dims. Pack config alone matched 2,684
    --    SKUs / 117 merchants — an order of magnitude past the validated set —
    --    because plenty of legitimate each-level items are big enough to divide
    --    into a plausible-looking number.
    SELECT  fi.InventoryId,
            COALESCE(p.mc_qty, p.case_qty) AS Divisor
    FROM dbo.FACT_Item fi
    JOIN (
            SELECT InventoryId,
                   MAX(CASE WHEN PackName = 'Master Case' THEN PackTotalQuantity END) AS mc_qty,
                   MAX(CASE WHEN PackName = 'Case'        THEN PackTotalQuantity END) AS case_qty
            FROM [Hist_InventoryManagement].[dbo_PackDescription]
            WHERE DWIsCurrent = 1 AND IsHidden = 0
              AND PackName IN ('Master Case', 'Case')
            GROUP BY InventoryId
         ) p ON p.InventoryId = fi.InventoryId
    JOIN (
            SELECT fi2.UserId
            FROM dbo.Fact_InventoryDailySnapshot fis2
            JOIN dbo.DIM_Shelf  a2  ON a2.ShelfId     = fis2.ShelfId
            JOIN dbo.fact_item  fi2 ON fi2.InventoryId = fis2.InventoryId
            WHERE fis2.SnapshotDate >= CAST(GETDATE() - 3 AS DATE)
              AND a2.BinTypeId IN (1, 2)
              AND a2.Deleted    = 0
            GROUP BY fi2.UserId
            HAVING SUM((fis2.Quantity
                        * (fi2.LengthDec * fi2.WidthDec * fi2.HeightDec)) / 1728)
                   / NULLIF(COUNT(DISTINCT a2.BinNumber), 0) > 120.0
         ) imp ON imp.UserId = fi.UserId
    WHERE COALESCE(p.mc_qty, p.case_qty) > 1
      AND ((fi.LengthDec * fi.WidthDec * fi.HeightDec) * 0.00058) > 0.05
      AND (((fi.LengthDec * fi.WidthDec * fi.HeightDec) * 0.00058)
            / COALESCE(p.mc_qty, p.case_qty)) BETWEEN 0.001 AND 0.05

    UNION ALL

    -- 2. millimetres recorded into an inches formula. The decisive test is a
    --    LINEAR dimension over 100 inches (8+ feet) — impossible for a storable
    --    unit, and the actual signature of a mm value sitting in an inches
    --    field (Paperlike: 330 x 240 x 4). A raw-cuft threshold alone is NOT
    --    safe here: a real pallet is ~60 cu ft, so a >50 cu ft gate wrongly
    --    caught legitimate pallet-sized SKUs ("Mental Boost - PALLET" at 65.7
    --    cu ft) and would have crushed them by 16,387x.
    SELECT  fi.InventoryId,
            16387.064 AS Divisor
    FROM dbo.FACT_Item fi
    WHERE (fi.LengthDec > 100 OR fi.WidthDec > 100 OR fi.HeightDec > 100)
      AND ((fi.LengthDec * fi.WidthDec * fi.HeightDec) * 0.00058) > 50.0
      AND (((fi.LengthDec * fi.WidthDec * fi.HeightDec) * 0.00058)
            / 16387.064) BETWEEN 0.0005 AND 0.5
) u;

IF OBJECT_ID('tempdb.dbo.#awaiting_arrival_WROs') IS NOT NULL DROP TABLE #awaiting_arrival_WROs;
CREATE TABLE #awaiting_arrival_WROs WITH (HEAP, DISTRIBUTION=ROUND_ROBIN) AS

WITH live_wro
AS (SELECT wro.UserId,
           pc.Industry,
           wro.RequestID [WRO ID],
           wro.PurchaseOrderNumber,
           wroid.InventoryId,
           i.ItemName,
           SUM(wroip.ItemQuantity) [Qty],
           u.CompanyName,
           u2.Email [CreatedBy],
           CONCAT(fc.NearestAirport_Code_SequenceNumber, ' ', fc.CenterName) [First Destination],
           wro.FulfillmentCenterId [HubFC],
           CAST(wro.ExpectedDateOfArrival AS DATE) [expecteddateofarrival],
           CASE
               WHEN wro.PackageType = 1 THEN 'Parcel'
               WHEN wro.PackageType = 2 THEN 'Pallet'
               WHEN wro.PackageType = 3 THEN 'FLC'
               ELSE 'Other'
           END [LoadType]
    FROM Hist_ShipbobLive.dbo_WarehouseReceivingOrder wro
        JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderInventoryDetails wroid
            ON wroid.DWIsCurrent = 1 AND wroid.RequestId = wro.RequestID
        JOIN hist_shipboblive.dbo_WarehouseReceivingOrderInventoryPackaging wroip
            ON wroip.InventoryDetailsId = wroid.Id AND wroip.DWIsCurrent = 1
        JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderPackagingDetails wropd
            ON wropd.Id = wroip.PackagingDetailsId AND wropd.DWIsCurrent = 1
        LEFT JOIN dbo.DIM_User u
            ON u.UserId = wro.UserId
        LEFT JOIN dbo.DIM_FulfillmentCenter fc
            ON wro.FulfillmentCenterId = fc.FulfillmentCenterId
        LEFT JOIN dbo.DIM_User u2
            ON u2.UserId = wro.Createdbyuserid
        LEFT JOIN fact_item i
            ON wroid.inventoryid = i.inventoryid
        LEFT JOIN product_analysts.vw_users pc
            ON wro.UserId = pc.UserId
    WHERE wro.DWIsCurrent = 1
          AND wro.STATUS = 0
          AND wro.InsertDate > DATEADD(MONTH, -4, GETDATE())
          AND wro.userid <> 323936
          AND fc.FulfillmentCenterTypeId <> 3
          AND fc.IsTestFulfillmentCenter = 0
    GROUP BY wro.UserId, pc.Industry, wro.RequestID, wro.PurchaseOrderNumber,
             u.CompanyName, u2.Email, wroid.InventoryId, i.ItemName,
             CONCAT(fc.NearestAirport_Code_SequenceNumber, ' ', fc.CenterName),
             wro.FulfillmentCenterId, CAST(wro.ExpectedDateOfArrival AS DATE),
             CASE WHEN wro.PackageType = 1 THEN 'Parcel'
                  WHEN wro.PackageType = 2 THEN 'Pallet'
                  WHEN wro.PackageType = 3 THEN 'FLC'
                  ELSE 'Other' END),
transfers AS (
    SELECT DISTINCT tp.ReferenceId, tpl.TransferPlanLineId, tpl.InventoryId,
           i.ItemName, tpl.quantity [TransferUnits],
           tpl.DestinationFulfillmentCenterId,
           CONCAT(fc2.NearestAirport_Code_SequenceNumber, ' ', fc2.CenterName) [Final Destination]
    FROM Hist_InboundManagement.dbo_TransferPlan tp
        LEFT JOIN Hist_InboundManagement.dbo_TransferPlanLine tpl
            ON tpl.TransferPlanId = tp.TransferPlanId AND tpl.IsDeleted = 0 AND tpl.DWIsCurrent = 1
        LEFT JOIN dbo.DIM_FulfillmentCenter fc2
            ON fc2.FulfillmentCenterId = tpl.DestinationFulfillmentCenterId
        LEFT JOIN fact_item i ON i.InventoryId = tpl.InventoryId
    WHERE tp.ReferenceId IN (
        SELECT wro.RequestID
        FROM Hist_ShipbobLive.dbo_WarehouseReceivingOrder wro
            JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderInventoryDetails wroid
                ON wroid.DWIsCurrent = 1 AND wroid.RequestId = wro.RequestID
            JOIN hist_shipboblive.dbo_WarehouseReceivingOrderInventoryPackaging wroip
                ON wroip.InventoryDetailsId = wroid.Id AND wroip.DWIsCurrent = 1
            JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderPackagingDetails wropd
                ON wropd.Id = wroip.PackagingDetailsId AND wropd.DWIsCurrent = 1
            LEFT JOIN dbo.DIM_FulfillmentCenter fc
                ON fc.FulfillmentCenterId = wro.FulfillmentCenterId
        WHERE wro.DWIsCurrent = 1 AND wro.STATUS = 0
              AND wro.UserId <> 323936
              AND wro.InsertDate > DATEADD(MONTH, -4, GETDATE())
              AND fc.FulfillmentCenterTypeDesc LIKE ('Hub'))
),
transfer_units AS (
    SELECT t.ReferenceId, t.InventoryId, t.ItemName,
           t.DestinationFulfillmentCenterId, t.[Final Destination],
           SUM(t.TransferUnits) [Transfer Units]
    FROM transfers t
    GROUP BY t.ReferenceId, t.InventoryId, t.ItemName,
             t.DestinationFulfillmentCenterId, t.[Final Destination]
),
merch_dims AS (
    -- THE ZERO-DIMS FALLBACK, AND WHY IT EXCLUDES IMPOSSIBLE ROWS (2026-12-09).
    --
    -- `final` below prices a SKU with no recorded dims at this merchant average.
    -- Averaged over the merchant's WHOLE catalogue, one impossible row poisons
    -- every zero-dims SKU that merchant books, however unrelated.
    --
    -- Caught on the 2026-12-09 book: UserId 256171 ("Shipbob", an internal test
    -- account) owns two rows whose L, W and H are each the InventoryId itself --
    -- 24,402,986 inches a side, 8.4e18 cu ft a unit. The SKUs actually on its
    -- four open WROs have dims of ZERO, so each took this average, and 583 units
    -- priced out at 7.7e16 PE against a 75,589 PE book. Dropping the account
    -- alone gives 4,006 rows / 35,851,683 units / 75,589 PE.
    --
    -- #wro_dims_fix cannot catch this and should not: both its branches apply a
    -- DIVISOR and validate that the result lands in a sane range, and no divisor
    -- turns 8.4e18 into a tee shirt. It correctly declines; the raw value then
    -- reached the average untouched. Unusable dims and ABSENT dims are the same
    -- condition, and this CTE is already the answer to the second one.
    --
    -- The gate is the same impossibility test used elsewhere in this project: a
    -- single unit larger than the biggest location type (DoublePallet, 120 cu ft)
    -- cannot be stowed as one unit, so the recording is wrong whatever the item.
    -- It sits ABOVE every legitimate pallet-sized SKU seen (the largest real one
    -- is a 65.7 cu ft "Mental Boost - PALLET"), so no real item is excluded.
    -- Zero-dims rows are excluded too -- averaging a zero in understates the
    -- fallback for exactly the SKUs that depend on it.
    --
    -- THIS IS NOT A CLAMP. No output is capped; impossible rows are kept out of
    -- an AVERAGE they were never evidence for. Their own per-SKU cube is still
    -- whatever FACT_Item says, corrected by #wro_dims_fix where a divisor lands.
    -- Self-healing: keyed on live dims, so a source correction restores the row.
    -- Also protects Paperlike GmbH (UK), whose 8 mm-recorded SKUs (610.9 cu ft,
    -- 339 in a side) the mm branch already corrects per SKU but not in here.
    SELECT i.UserId,
           AVG(CASE WHEN ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058)
                         BETWEEN 0.000001 AND 120.0
                    THEN (i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058
               END) [Vol]
    FROM dbo.FACT_Item i
        JOIN live_wro w ON w.UserId = i.UserId
    WHERE i.UserId <> 323936
    GROUP BY i.UserId
),
-- REMOVED 2026-11-16 — five dead joins and their CTEs. See the note on `final`
-- below. They were: pallets (dbo_PackDescription), case_pick
-- (dbo_InventoryAttributeMapping), new_skus (an UNDATED scan of
-- dbo.Fact_InventoryDailySnapshot), the inline `b` first-FC subquery, and
-- sco.FACT_OpenDockNova. Not one of them contributed a column to the output.
final AS (
    SELECT DISTINCT
        a.UserId,
        a.[WRO ID],
        a.InventoryId,
        COALESCE(t.[Transfer Units], a.Qty)              [Units],
        COALESCE(t.DestinationFulfillmentCenterId, a.HubFC) [FC],
        -- Dims corrections applied via #wro_dims_fix (derived, no hardcoded
        -- InventoryIds) — see the lookup definition at the top of this file.
        CASE
            WHEN ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058) = 0 THEN d.Vol
            ELSE ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058)
                 / ISNULL(wdf.Divisor, 1.0)
        END [Cuft],
        -- Overdue WROs snapped to current week start (Sunday) instead of being dropped
        CASE
            WHEN a.expecteddateofarrival < CAST(GETDATE() AS DATE)
            THEN DATEADD(DAY, -(DATEPART(WEEKDAY, GETDATE()) - 1), CAST(GETDATE() AS DATE))
            ELSE a.expecteddateofarrival
        END [Date]
    -- ONLY JOIN WHAT THE PROJECTION ABOVE ACTUALLY READS (pruned 2026-11-16).
    --
    -- This block used to carry five more LEFT JOINs — b (first-FC flag), new_skus,
    -- pallets, case_pick and sco.FACT_OpenDockNova — none of which contributed a
    -- single column to the SELECT above or to the final aggregation below. They
    -- were not free: `pallets` is not unique on InventoryId and `od` has many dock
    -- rows per PurchaseOrderNumber, so both FANNED THE ROW SET OUT and the
    -- SELECT DISTINCT then had to shuffle and collapse it again. `new_skus` was
    -- the worst: an UNDATED LEFT JOIN over dbo.Fact_InventoryDailySnapshot — the
    -- largest fact table here — reading its entire history to compute a MIN that
    -- nothing selected. (Compare user_breakdown.sql, which scans the same table
    -- with a SARGable 14-day window.)
    --
    -- WHY REMOVING THEM CANNOT CHANGE THE RESULT: all five were LEFT JOINs, so
    -- they could never drop a row, and none of their columns is projected — any
    -- rows they multiplied were EXACT duplicates of the projected tuple, which the
    -- SELECT DISTINCT was already collapsing.
    --
    -- VERIFIED, NOT ASSUMED: both versions were run against the same live database
    -- state, twice. Identical every time — 4,106 rows each, zero keys unique to
    -- either side, and Inbound_SKUs / Inbound_Units / Inbound_Cube equal to the
    -- last unit (53,355 / 37,479,430 / 4.613934746647e18).
    --
    -- THIS IS A CLARITY CHANGE, NOT A PERFORMANCE ONE — do not let the next person
    -- re-derive a speed claim from it. Alternating back-to-back runs under the same
    -- conditions: pruned 187.1s / 91.1s, unpruned 126.1s / 94.0s. No measurable
    -- difference; the optimizer was evidently already discarding these joins. The
    -- 3,435.8s this step took on the morning of 2026-11-16 was Synapse contention
    -- (the UNPRUNED query ran in 82–129s hours later), NOT query shape. Removing
    -- dead joins is still right — they were a standing invitation to believe a
    -- column was available that nothing selected — but budget no time saving.
    --
    -- If you ever need one of these columns back, re-add the join AND the column
    -- together — a join whose output is unused is dead weight here, not harmless.
    FROM live_wro a
        LEFT JOIN FACT_Item i ON i.InventoryId = a.InventoryId
        LEFT JOIN #wro_dims_fix wdf ON wdf.InventoryId = a.InventoryId
        LEFT JOIN merch_dims d ON d.UserId = a.UserId
        LEFT JOIN transfer_units t
            ON a.[WRO ID] = t.ReferenceId AND a.InventoryId = t.InventoryId
)

-- Final aggregation: raw cu ft (Units * Cuft), not PEs (/60)
-- SiteName added for frontend FC matching
SELECT
    f.Date,
    CONCAT(fc.NearestAirport_Code_SequenceNumber, ' ', fc.CenterName) [SiteName],
    f.FC                                                               [FulfillmentCenterId],
    f.UserId,
    COUNT(DISTINCT f.InventoryId)                                      [Inbound_SKUs],
    SUM(f.Units)                                                       [Inbound_Units],
    SUM(f.Units * f.Cuft)                                              [Inbound_Cube]
FROM final f
    LEFT JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = f.FC
GROUP BY f.Date, CONCAT(fc.NearestAirport_Code_SequenceNumber, ' ', fc.CenterName), f.FC, f.UserId;

-- Return the temp table so run_query can fetch the result set.
-- Without this, CTAS above writes to #table but returns no rows to the client.
SELECT * FROM #awaiting_arrival_WROs;