-- wro_sku_cube.sql
--
-- PER-SKU cube for every OPEN WRO, replacing the merchant-average basis.
--
-- WHY (NewlyNamed @ MDW-10, uid 421570, 2026-11-10). The Power BI book's
-- `Est Pallets` applies ONE cu ft/unit per MERCHANT -- 209 of the 238 merchants
-- with 8+ open WROs carry a single identical ratio on every row. It is correct
-- on average and wrong on every line. NewlyNamed books 110,068 units of
-- stickers, inserts and labels (Rectangular Stickers 8.00x5.00x0.10 = 0.0023
-- cu ft/unit; Circular Stickers 0.0004) at their blended 0.168 cu ft/unit, set
-- by their boxes and products: 309.1 PE against a real ~10.3 PE, ~30x over.
--
-- WHY NOT JUST USE DIMS. Summing `units x L*W*H` over the open book gives
-- 25,264 PE against the book's 16,766 (+50.7%) across the 369 merchant-sites
-- with near-complete dims -- that is the dims corruption the Power BI basis was
-- adopted to escape (uid 407927 @ FC 179: book 892 PE vs dims 61 PE; uid 220214
-- @ FC 287: 430 vs 0.5). Both bases are wrong, in opposite directions, on
-- different merchants.
--
-- THE RULE. Dims, CAPPED BY THE SKU'S OWN STORED FOOTPRINT. A SKU already in
-- stock occupies a known number of locations of a known type, and that is a
-- physical fact independent of its recorded dims -- unlike `Product_cube_stored`
-- or `VolumeStored`, which are themselves `units x L*W*H` and so inherit the
-- fault. If recorded dims imply more cube than the SKU's actual shelf space can
-- hold, the dims are wrong and the footprint wins. Small, honest dims (a
-- sticker) pass through untouched; inflated dims are bound.
--
-- This is the same principle as queries/dims_outliers.sql -- compare recorded
-- volume against the physical capacity of the locations actually holding it --
-- applied as a correction rather than only as a report, and it follows the
-- standing rule on this project: fix the specific bad record, never clamp the
-- aggregate.
--
-- NEW SKUs. A SKU never stocked anywhere has no footprint, and often no dims
-- either -- which is exactly why the Power BI measure prices a WRO as
-- merchant-average x units in the first place. That fallback is RIGHT when it
-- is the only information available, so this query does not try to replace it:
-- it returns `units_priced` (units it could price per-SKU) alongside
-- `units_total`, and the caller prices the remainder on the merchant average.
-- `units_new_sku` reports how much of the book rests on that fallback.
--
-- A new SKU WITH dims is priced on its dims and CANNOT be checked, since the
-- impossibility test needs a footprint. That is an accepted, reported exposure,
-- not a solved problem.
--
-- GRAIN: one row per (UserId, FulfillmentCenterId, RequestID).

SET NOCOUNT ON;

-- What each stocked SKU physically occupies right now, by location type.
IF OBJECT_ID('tempdb.dbo.#footprint') IS NOT NULL DROP TABLE #footprint;
CREATE TABLE #footprint WITH (HEAP, DISTRIBUTION=HASH(InventoryID)) AS
SELECT
    fa.InventoryID,
    SUM(CAST(fa.Quantity AS BIGINT))                              AS units_stored,
    SUM(CASE A.TypeId
             WHEN 1 THEN 0.91  WHEN 2 THEN 60.0  WHEN 3 THEN 6.71
             WHEN 4 THEN 30.0  WHEN 5 THEN 120.0 WHEN 6 THEN 0.11
             WHEN 7 THEN 2.0   WHEN 8 THEN 80.0  WHEN 9 THEN 240.0
             WHEN 10 THEN 1.12 WHEN 11 THEN 2.19 ELSE 0.0 END)    AS loc_cuft,
    -- capacity of the LARGEST location this SKU sits in. One unit cannot be
    -- bigger than the biggest box holding it; that is a proof, not a threshold.
    MAX(CASE A.TypeId
             WHEN 1 THEN 0.91  WHEN 2 THEN 60.0  WHEN 3 THEN 6.71
             WHEN 4 THEN 30.0  WHEN 5 THEN 120.0 WHEN 6 THEN 0.11
             WHEN 7 THEN 2.0   WHEN 8 THEN 80.0  WHEN 9 THEN 240.0
             WHEN 10 THEN 1.12 WHEN 11 THEN 2.19 ELSE 0.0 END)    AS max_loc_cuft
FROM dbo.Fact_InventoryAmounts fa
    JOIN dbo.DIM_Shelf A ON A.ShelfId = fa.ShelfID
WHERE fa.Deleted = 0 AND A.Deleted = 0
  AND fa.ShelfID > 1 AND fa.BinTypeID IN (1, 2)
  AND fa.Quantity > 0
GROUP BY fa.InventoryID;

-- Open WRO lines.
IF OBJECT_ID('tempdb.dbo.#wro_lines') IS NOT NULL DROP TABLE #wro_lines;
CREATE TABLE #wro_lines WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT
    wro.UserId,
    wro.FulfillmentCenterId,
    wro.RequestID,
    wroid.InventoryId,
    SUM(CAST(wroid.Quantity AS BIGINT))                           AS units
FROM Hist_ShipbobLive.dbo_WarehouseReceivingOrder wro
    JOIN Hist_ShipbobLive.dbo_WarehouseReceivingOrderInventoryDetails wroid
        ON wroid.DWIsCurrent = 1 AND wroid.RequestId = wro.RequestID
WHERE wro.DWIsCurrent = 1
  AND wro.Status = 0
  AND wro.InsertDate > DATEADD(MONTH, -6, GETDATE())
GROUP BY wro.UserId, wro.FulfillmentCenterId, wro.RequestID, wroid.InventoryId;

SELECT
    l.UserId,
    l.FulfillmentCenterId,
    l.RequestID,
    SUM(l.units)                                                  AS units_total,
    -- units we can price per-SKU; the rest stay on the caller's basis
    SUM(CASE WHEN i.LengthDec > 0 AND i.WidthDec > 0 AND i.HeightDec > 0
             THEN l.units ELSE 0 END)                             AS units_priced,
    SUM(CASE WHEN i.LengthDec > 0 AND i.WidthDec > 0 AND i.HeightDec > 0
             THEN l.units *
                  -- Dims, REPLACED only where they are physically impossible:
                  -- one recorded unit larger than the largest location actually
                  -- holding the SKU. Then the footprint is the better estimate.
                  CASE WHEN f.units_stored > 0 AND f.max_loc_cuft > 0
                        AND (i.LengthDec * i.WidthDec * i.HeightDec) / 1728.0
                            > f.max_loc_cuft
                       THEN f.loc_cuft / f.units_stored
                       ELSE (i.LengthDec * i.WidthDec * i.HeightDec) / 1728.0
                  END
             ELSE 0 END)                                          AS cuft_priced,
    -- audit: cube removed by the impossibility substitution, and on how many SKUs
    SUM(CASE WHEN i.LengthDec > 0 AND f.units_stored > 0 AND f.max_loc_cuft > 0
                  AND (i.LengthDec * i.WidthDec * i.HeightDec) / 1728.0
                      > f.max_loc_cuft
             THEN l.units * ((i.LengthDec * i.WidthDec * i.HeightDec) / 1728.0
                             - f.loc_cuft / f.units_stored)
             ELSE 0 END)                                          AS cuft_capped_off,
    COUNT(DISTINCT CASE WHEN i.LengthDec > 0 AND f.units_stored > 0 AND f.max_loc_cuft > 0
                             AND (i.LengthDec * i.WidthDec * i.HeightDec) / 1728.0
                                 > f.max_loc_cuft
                        THEN l.InventoryId END)                   AS skus_capped,
    -- NEW TO THE NETWORK: never stocked anywhere, so no footprint exists to
    -- check dims against. Reported so the caller can see its exposure.
    SUM(CASE WHEN f.units_stored IS NULL THEN l.units ELSE 0 END) AS units_new_sku,
    COUNT(DISTINCT CASE WHEN f.units_stored IS NULL
                        THEN l.InventoryId END)                   AS skus_new,
    COUNT(DISTINCT l.InventoryId)                                 AS skus
FROM #wro_lines l
    LEFT JOIN dbo.fact_item i  ON i.InventoryId = l.InventoryId
    LEFT JOIN #footprint   f   ON f.InventoryID = l.InventoryId
GROUP BY l.UserId, l.FulfillmentCenterId, l.RequestID
OPTION (LABEL = 'CapacityDash:WROSkuCube:v1');
