-- Inbound WRO Forecast: open WROs awaiting arrival
-- Based on working query — minimal changes:
--   1. Final SELECT uses Units * Cuft (raw cu ft) instead of /60 (PEs)
--   2. SiteName resolved via DIM_FulfillmentCenter for frontend matching
--   3. Overdue WROs (past ExpectedDateOfArrival) snapped to current week start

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
pallets AS (
    SELECT DISTINCT InventoryId, PackTotalQuantity
    FROM [Hist_InventoryManagement].[dbo_PackDescription]
    WHERE PackName = 'Pallet' AND DWIsCurrent = 1 AND IsHidden = 0
),
merch_dims AS (
    SELECT i.UserId,
           AVG((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058) [Vol]
    FROM dbo.FACT_Item i
        JOIN live_wro w ON w.UserId = i.UserId
    WHERE i.UserId <> 323936
    GROUP BY i.UserId
),
case_pick AS (
    SELECT DISTINCT InventoryId, 'Yes' [CasePick]
    FROM Hist_ShipbobLive.dbo_InventoryAttributeMapping
    WHERE AttributeId = 8 AND DWIsCurrent = 1
),
new_skus AS (
    SELECT w.InventoryId, CAST(MIN(i.SnapshotDate) AS DATE) [StowDate]
    FROM live_wro w
        LEFT JOIN dbo.Fact_InventoryDailySnapshot i ON i.InventoryId = w.InventoryId
    GROUP BY w.InventoryId
),
final AS (
    SELECT DISTINCT
        a.UserId,
        a.[WRO ID],
        a.InventoryId,
        COALESCE(t.[Transfer Units], a.Qty)              [Units],
        COALESCE(t.DestinationFulfillmentCenterId, a.HubFC) [FC],
        CASE
            WHEN ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058) = 0 THEN d.Vol
            ELSE ((i.LengthDec * i.WidthDec * i.HeightDec) * 0.00058)
        END [Cuft],
        -- Overdue WROs snapped to current week start (Sunday) instead of being dropped
        CASE
            WHEN a.expecteddateofarrival < CAST(GETDATE() AS DATE)
            THEN DATEADD(DAY, -(DATEPART(WEEKDAY, GETDATE()) - 1), CAST(GETDATE() AS DATE))
            ELSE a.expecteddateofarrival
        END [Date]
    FROM live_wro a
        LEFT JOIN (
            SELECT DISTINCT wro.FulfillmentCenterId AS [FirstFCID], wro.UserId, 1 [Flag]
            FROM dbo.FACT_WarehouseReceivingOrder wro
                JOIN DIM_User u ON u.UserId = wro.UserId
                LEFT JOIN DIM_FulfillmentCenter fc ON wro.FulfillmentCenterId = fc.FulfillmentCenterId
            WHERE Status = 2 AND BoxStatus = 2
                  AND ArrivedOn >= DATEADD(MONTH, -12, GETDATE())
                  AND fc.FulfillmentCenterTypeId <> 3
                  AND fc.IsTestFulfillmentCenter = 0
                  AND wro.UserId <> 323936
        ) b ON a.UserId = b.UserId AND a.HubFC = b.FirstFCID
        LEFT JOIN FACT_Item i ON i.InventoryId = a.InventoryId
        LEFT JOIN merch_dims d ON d.UserId = a.UserId
        LEFT JOIN new_skus n ON n.InventoryId = a.InventoryId
        LEFT JOIN pallets p ON p.InventoryId = a.InventoryId
        LEFT JOIN case_pick c ON c.InventoryId = a.InventoryId
        LEFT JOIN transfer_units t
            ON a.[WRO ID] = t.ReferenceId AND a.InventoryId = t.InventoryId
        LEFT JOIN sco.FACT_OpenDockNova od
            ON a.PurchaseOrderNumber = od.refNumber AND od.isActive = 1
               AND od.status IN ('NoShow', 'Scheduled', 'Completed', 'Arrived', 'Requested')
               AND od.loadTypeDirection = 'Inbound'
               AND od.createDateTime > DATEADD(WEEK, -7, GETDATE())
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