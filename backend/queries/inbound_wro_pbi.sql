-- inbound_wro_pbi.sql
--
-- MANUAL RUN ONLY. Not read by main.py, not part of any scheduled or background refresh.
-- Run it with  storage_optimizer\run_wro_pbi_query.py --yes  (the runner refuses without --yes).
--
-- PURPOSE
-- Reproduce the Power BI "Live Incoming WRO Data" report, so the Capacity app and the storage
-- optimiser can use the same WRO numbers the team reads. The base is the IB Forecast dashboard
-- query (owner: Koustav Ghosh). Output is one row per WRO and final destination, with the same
-- column names as the report's export, so the result can be dropped in wherever that export is
-- read (storage_optimizer\build_snapshot.py --wro-export=...).
--
-- COST — READ BEFORE RUNNING
-- The dashboard's own run of the base query took over 10 minutes in the warehouse log (19 runs
-- were cancelled at an average of ~617 s; none completed in the sample). Expect the same here:
-- at least 10 minutes, upper bound unknown. The dominant cost is `new_skus`, which scans every
-- Fact_InventoryDailySnapshot row ever recorded for each inbound SKU to find its first stow
-- date. It is kept exactly as the report has it, because "new SKU" in the report means
-- "never stowed anywhere", and changing the test would change the numbers. Do not wire this
-- into a refresh that runs more than occasionally.
--
-- DIFFERENCES FROM THE BASE QUERY (none change a number the report shows, unless noted)
--   * Dropped: country of origin (a Mongo catalogue join), created-by, item name, and the
--     "first-time at this FC" flag. None feed units, pallets, SKU counts or dates, and the COO
--     join is expensive.
--   * Appointment is aggregated once per PO instead of joined onto every SKU row.
--   * `pallets` takes MAX(PackTotalQuantity) per SKU. The base uses SELECT DISTINCT, which
--     returns two rows for a SKU recorded with two pallet sizes and double-counts its units.
--     If the report's totals turn out higher than this query's, that is the reason; see the
--     [Pack rows >1] diagnostic.
--
-- ASSUMPTIONS I COULD NOT CONFIRM FROM THE BASE QUERY — check against the report after a run
--   1. Final destination. The base query stops at the first (hub) destination. The report's
--      "Final Destination" comes from the model, so it is rebuilt here from the transfer plan,
--      exactly as inbound_wro.sql does it (transfer-plan units replace the WRO quantity).
--   2. "ETA/Appt" is taken as the appointment date when one exists, else the WRO's ETA.
--   3. "Est Pallets" — RESOLVED, AND IT DOES NOT MATCH. First run, 2026-10-29 (1,261 s, 9,630
--      rows), against the report's export:
--        units 42.89M vs 43.23M (-0.8%) | new SKUs 22,366 vs 22,092 (+1.2%) |
--        WRO x final destination rows whose units agree within 0.5%: 94.0% |
--        pallets 340,656 (pack + cu ft/60) and 250,885 (pack only) vs 53,169.
--      Only 14.6% of units have a pallet pack, and on the rows whose units agree the report's
--      pallets are neither units/pack nor a fixed cu ft (median 47 cu ft per pallet, 9 to 149
--      between rows). The report's pallet estimate is computed in the Power BI model from
--      inputs not in this query. Get that measure's definition before relying on pallets from
--      SQL; until then take Est Pallets from the export. Units, new SKUs, ETA, load type and
--      final destination from this query are usable.
--
-- OUTPUT (names match the report's export where it has the column)
--   Industry, WRO ID, User ID, Company Name, Units, Distinct SKUs, Case Pick SKUs,
--   Case Pick%, #New SKUs, Est Pallets, ETA/Appt, First Destination, Final Destination,
--   Appt, LoadType
--   Extra: ETA (original), Pallets (pack only), Units with pallet pack, Cu ft (raw dims),
--          Pack rows >1

WITH live_wro AS (
    SELECT wro.UserId,
           pc.Industry,
           wro.RequestID                                                       [WRO ID],
           wro.PurchaseOrderNumber,
           wroid.InventoryId,
           SUM(wroip.ItemQuantity)                                             [Qty],
           u.CompanyName,
           CONCAT(fc.NearestAirport_Code_SequenceNumber, ' ', fc.CenterName)   [First Destination],
           wro.FulfillmentCenterId                                             [HubFC],
           CAST(wro.ExpectedDateOfArrival AS DATE)                             [expecteddateofarrival],
           CASE WHEN wro.PackageType = 1 THEN 'Parcel'
                WHEN wro.PackageType = 2 THEN 'Pallet'
                WHEN wro.PackageType = 3 THEN 'FLC'
                ELSE 'Other' END                                               [LoadType]
    FROM Hist_ShipbobLive.dbo_WarehouseReceivingOrder wro
        JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderInventoryDetails wroid
            ON wroid.DWIsCurrent = 1 AND wroid.RequestId = wro.RequestID
        JOIN hist_shipboblive.dbo_WarehouseReceivingOrderInventoryPackaging wroip
            ON wroip.InventoryDetailsId = wroid.Id AND wroip.DWIsCurrent = 1
        JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderPackagingDetails wropd
            ON wropd.Id = wroip.PackagingDetailsId AND wropd.DWIsCurrent = 1
        LEFT JOIN dbo.DIM_User u ON u.UserId = wro.UserId
        LEFT JOIN dbo.DIM_FulfillmentCenter fc ON wro.FulfillmentCenterId = fc.FulfillmentCenterId
        LEFT JOIN product_analysts.vw_users pc ON wro.UserId = pc.UserId
    WHERE wro.DWIsCurrent = 1
          AND wro.STATUS = 0
          AND wro.InsertDate > DATEADD(MONTH, -4, GETDATE())
          AND wro.userid <> 323936
          AND fc.FulfillmentCenterTypeId <> 3
          AND fc.IsTestFulfillmentCenter = 0
    GROUP BY wro.UserId, pc.Industry, wro.RequestID, wro.PurchaseOrderNumber, u.CompanyName,
             wroid.InventoryId,
             CONCAT(fc.NearestAirport_Code_SequenceNumber, ' ', fc.CenterName),
             wro.FulfillmentCenterId, CAST(wro.ExpectedDateOfArrival AS DATE),
             CASE WHEN wro.PackageType = 1 THEN 'Parcel'
                  WHEN wro.PackageType = 2 THEN 'Pallet'
                  WHEN wro.PackageType = 3 THEN 'FLC'
                  ELSE 'Other' END
),
transfers AS (   -- final destination, as in inbound_wro.sql
    SELECT DISTINCT tp.ReferenceId, tpl.TransferPlanLineId, tpl.InventoryId,
           tpl.quantity [TransferUnits], tpl.DestinationFulfillmentCenterId
    FROM Hist_InboundManagement.dbo_TransferPlan tp
        LEFT JOIN Hist_InboundManagement.dbo_TransferPlanLine tpl
            ON tpl.TransferPlanId = tp.TransferPlanId AND tpl.IsDeleted = 0 AND tpl.DWIsCurrent = 1
    WHERE tp.ReferenceId IN (SELECT DISTINCT [WRO ID] FROM live_wro)
),
transfer_units AS (
    SELECT t.ReferenceId, t.InventoryId, t.DestinationFulfillmentCenterId,
           SUM(t.TransferUnits) [Transfer Units]
    FROM transfers t
    GROUP BY t.ReferenceId, t.InventoryId, t.DestinationFulfillmentCenterId
),
pallets AS (
    SELECT InventoryId, MAX(PackTotalQuantity) AS PackTotalQuantity, COUNT(DISTINCT PackTotalQuantity) AS PackRows
    FROM [Hist_InventoryManagement].[dbo_PackDescription]
    WHERE PackName = 'Pallet' AND DWIsCurrent = 1 AND IsHidden = 0
    GROUP BY InventoryId
),
merch_dims AS (  -- only feeds the cu ft fallback when a SKU has no recorded dimensions
    SELECT i.UserId, AVG((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058) [Vol]
    FROM dbo.FACT_Item i
    WHERE i.UserId IN (SELECT DISTINCT UserId FROM live_wro) AND i.UserId <> 323936
    GROUP BY i.UserId
),
case_pick AS (
    SELECT DISTINCT InventoryId, 'Yes' [CasePick]
    FROM Hist_ShipbobLive.dbo_InventoryAttributeMapping
    WHERE AttributeId = 8 AND DWIsCurrent = 1
),
new_skus AS (    -- the expensive step; unchanged logic: no snapshot row ever = new
    SELECT w.InventoryId, CAST(MIN(i.SnapshotDate) AS DATE) [StowDate]
    FROM (SELECT DISTINCT InventoryId FROM live_wro) w
        LEFT JOIN dbo.Fact_InventoryDailySnapshot i ON i.InventoryId = w.InventoryId
    GROUP BY w.InventoryId
),
appt AS (
    SELECT od.refNumber, CAST(MAX(od.Scheduled) AS DATE) [ApptDate]
    FROM sco.FACT_OpenDockNova od
    WHERE od.isActive = 1
          AND od.status IN ('NoShow', 'Scheduled', 'Completed', 'Arrived', 'Requested')
          AND od.loadTypeDirection = 'Inbound'
          AND od.createDateTime > DATEADD(WEEK, -7, GETDATE())
    GROUP BY od.refNumber
),
sku_lines AS (
    SELECT a.UserId, a.Industry, a.[WRO ID], a.PurchaseOrderNumber, a.InventoryId, a.CompanyName,
           a.[First Destination], a.expecteddateofarrival, a.LoadType,
           COALESCE(t.DestinationFulfillmentCenterId, a.HubFC)  AS FinalFC,
           COALESCE(t.[Transfer Units], a.Qty)                  AS Units,
           p.PackTotalQuantity                                  AS UnitsPerPallet,
           p.PackRows                                           AS PackRows,
           CASE WHEN n.StowDate IS NULL THEN 1 ELSE 0 END      AS IsNew,
           CASE WHEN c.CasePick = 'Yes' THEN 1 ELSE 0 END      AS IsCasePick,
           CASE WHEN ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058) = 0 THEN d.Vol
                ELSE ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058) END AS Cuft
    FROM live_wro a
        LEFT JOIN transfer_units t ON a.[WRO ID] = t.ReferenceId AND a.InventoryId = t.InventoryId
        LEFT JOIN dbo.FACT_Item i ON i.InventoryId = a.InventoryId
        LEFT JOIN merch_dims d ON d.UserId = a.UserId
        LEFT JOIN new_skus n ON n.InventoryId = a.InventoryId
        LEFT JOIN pallets p ON p.InventoryId = a.InventoryId
        LEFT JOIN case_pick c ON c.InventoryId = a.InventoryId
)
SELECT s.Industry                                                         AS [Industry],
       s.[WRO ID]                                                         AS [WRO ID],
       s.UserId                                                           AS [User ID],
       s.CompanyName                                                      AS [Company Name],
       SUM(s.Units)                                                       AS [Units],
       COUNT(DISTINCT s.InventoryId)                                      AS [Distinct SKUs],
       COUNT(DISTINCT CASE WHEN s.IsCasePick = 1 THEN s.InventoryId END) AS [Case Pick SKUs],
       SUM(CASE WHEN s.IsCasePick = 1 THEN s.Units ELSE 0 END) * 1.0
           / NULLIF(SUM(s.Units), 0)                                      AS [Case Pick%],
       COUNT(DISTINCT CASE WHEN s.IsNew = 1 THEN s.InventoryId END)       AS [#New SKUs],
       -- NOT Power BI's "Est Pallets". Run on 2026-10-29 this summed to 340,656 against the
       -- report's 53,169, so the report's pallets come from model logic this query cannot see.
       -- Named so it cannot be mistaken for the report's column when the result is read.
       SUM(CASE WHEN s.UnitsPerPallet > 0 THEN s.Units * 1.0 / s.UnitsPerPallet
                ELSE s.Units * ISNULL(s.Cuft, 0) / 60.0 END)              AS [Pallets (approx, NOT Power BI)],
       COALESCE(ap.ApptDate, s.expecteddateofarrival)                     AS [ETA/Appt],
       s.[First Destination]                                              AS [First Destination],
       CONCAT(fc2.NearestAirport_Code_SequenceNumber, ' ', fc2.CenterName) AS [Final Destination],
       CASE WHEN ap.ApptDate IS NOT NULL THEN 'Yes' ELSE 'No' END         AS [Appt],
       s.LoadType                                                         AS [LoadType],
       s.expecteddateofarrival                                            AS [ETA],
       SUM(CASE WHEN s.UnitsPerPallet > 0 THEN s.Units * 1.0 / s.UnitsPerPallet END) AS [Pallets (pack only)],
       SUM(CASE WHEN s.UnitsPerPallet > 0 THEN s.Units ELSE 0 END)        AS [Units with pallet pack],
       SUM(s.Units * ISNULL(s.Cuft, 0))                                   AS [Cu ft (raw dims)],
       SUM(CASE WHEN s.PackRows > 1 THEN 1 ELSE 0 END)                    AS [Pack rows >1]
FROM sku_lines s
    LEFT JOIN dbo.DIM_FulfillmentCenter fc2 ON fc2.FulfillmentCenterId = s.FinalFC
    LEFT JOIN appt ap ON ap.refNumber = s.PurchaseOrderNumber
GROUP BY s.Industry, s.[WRO ID], s.UserId, s.CompanyName, s.PurchaseOrderNumber,
         s.[First Destination], s.FinalFC,
         CONCAT(fc2.NearestAirport_Code_SequenceNumber, ' ', fc2.CenterName),
         s.expecteddateofarrival, ap.ApptDate, s.LoadType;
