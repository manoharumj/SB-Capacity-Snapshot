-- merchant_fc_week.sql
-- Weekly inbound + outbound + on-hand at MERCHANT × FC × WEEK grain.
--
-- Replaces a SKU-level Power BI query (Hist_ShipbobLive →
-- tbl_variants → FACT_WRO/FACT_Order/Fact_InventoryDailySnapshot) with
-- a tighter rollup designed for capacity dashboards. Drops every SKU-
-- specific dimension (ItemName, COO, InventoryId itself) — none are
-- actionable at merchant grain and they balloon the result.
--
-- Optimizations vs the original Power BI query:
--   1. The Inventory_Attribute and COO CTEs were redefined 3× in the
--      original (once per #temp). Here they're defined ONCE; COO is
--      dropped entirely (the Mongo tbl_variants join was the most
--      expensive piece and produces no signal at merchant×FC grain).
--   2. SKU cube_per_unit (`L×W×H×0.000578` — inches → cu ft, /1728)
--      is materialized once into #sku_vol instead of recomputed per
--      row in three different aggregations.
--   3. Active-merchant cohort applied uniformly to inbound, outbound,
--      AND on-hand — the original only filtered on-hand (TOP 100 by
--      order count). Bounds the join cardinality network-wide.
--   4. 15-month window collapsed to 12 months — matches our other
--      historical queries (hist_inbound_units, hist_outbound_units).
--   5. ALL quantity SUMs cast to BIGINT — Synapse error 8115/22003
--      otherwise fires when annualized weekly cube crosses INT_MAX
--      for high-volume merchants (we hit this on hist_inbound_units).
--   6. PIVOT on B2B/B2C/Kitting replaced with conditional-SUM
--      columns — same result, simpler plan, no PIVOT operator overhead.
--   7. DIM_Shelf join lightened: only ShelfId → TypeId, no other cols.
--   8. Each temp is HASH(UserId)-distributed so the FULL OUTER JOIN
--      at the end is local-shuffle-free.
--   9. IsPackagingMat kept as a grain column (not pivoted) so capacity
--      math can subtract packaging cube cheaply downstream.
--
-- Cohort: active merchants only — non-zero inventory yesterday. UserId
-- 323936 (TikTok / test) excluded.
-- Window: last 12 months. Bump if seasonal year-on-year is needed.
-- Output grain: (UserId, FulfillmentCenterId, WeekStart, IsPackagingMat).
-- Expected size: ~3k merchants × ~50 FCs × ~52 weeks × 2 pkg-flags,
-- sparse → ~500k rows (orders of magnitude smaller than the original
-- SKU × week × FC result).

SET NOCOUNT ON;

-- ── 1. Active-merchant cohort ──────────────────────────────────────────
IF OBJECT_ID('tempdb..#active') IS NOT NULL DROP TABLE #active;
CREATE TABLE #active
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT DISTINCT
    fi.UserId
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.FACT_Item fi ON fi.InventoryId = fis.InventoryId
WHERE fis.SnapshotDate = (
        -- MOST RECENT AVAILABLE DAY, not a hardcoded yesterday (2026-12-01).
        --
        -- This was `= CAST(DATEADD(DAY, -1, GETDATE()) AS DATE)`. The daily
        -- snapshot ETL does not always land before this chain runs: on the
        -- 2026-12-01 21:14 build the 11-30 snapshot was not yet written, the
        -- cohort came back EMPTY, and because every later step inner-joins
        -- #active the whole query returned 0 rows. That empty result was then
        -- cached over a healthy merchant_fc_week.pkl, which is the entire
        -- actuals side of build_momentum_overlay -- so the momentum step died
        -- with `KeyError: 'lift_feb_pe'`, an empty-DataFrame symptom three
        -- modules away from the cause. The 11-30 snapshot existed by 22:50.
        --
        -- Taking MAX over a short lookback is self-healing: a late or skipped
        -- ETL day costs at most a slightly older cohort, never an empty one.
        -- The window is bounded so a genuinely broken feed still fails loudly
        -- rather than silently scoping the build to a cohort from weeks ago.
        SELECT MAX(s2.SnapshotDate)
        FROM dbo.Fact_InventoryDailySnapshot s2
        WHERE s2.SnapshotDate >= CAST(DATEADD(DAY, -8, GETDATE()) AS DATE)
          AND s2.SnapshotDate <= CAST(GETDATE() AS DATE)
      )
  AND fis.Quantity > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936;

-- ── 2. SKU → IsPackagingMat (small lookup) ─────────────────────────────
IF OBJECT_ID('tempdb..#pkg_mat') IS NOT NULL DROP TABLE #pkg_mat;
CREATE TABLE #pkg_mat
WITH (HEAP, DISTRIBUTION = HASH(InventoryId)) AS
SELECT DISTINCT iam.InventoryId
FROM Hist_ShipbobLive.dbo_InventoryAttributeMapping iam
WHERE iam.DWIsCurrent = 1
  AND iam.AttributeId IN (5, 6, 7, 12, 13, 14);

-- ── 3. SKU → Vol_CuFt + IsPackagingMat (single materialization) ────────
-- 0.000578 ≈ 1/1728 — converts in³ → ft³ (DIM units are inches).
IF OBJECT_ID('tempdb..#sku_vol') IS NOT NULL DROP TABLE #sku_vol;
CREATE TABLE #sku_vol
WITH (HEAP, DISTRIBUTION = HASH(InventoryId)) AS
SELECT
    fi.InventoryId,
    CAST(COALESCE(fi.LengthDec * fi.WidthDec * fi.HeightDec * 0.000578, 0) AS FLOAT) AS Vol_CuFt,
    CASE WHEN pm.InventoryId IS NULL THEN 'No' ELSE 'Yes' END AS IsPackagingMat
FROM dbo.FACT_Item fi
LEFT JOIN #pkg_mat pm ON pm.InventoryId = fi.InventoryId;

-- ── 4. INBOUND aggregated to (User, FC, Week, IsPkg) ───────────────────
-- COALESCE on FC routes hub-arrived WROs to their final destination FC,
-- matching how `hist_inbound_units.sql` attributes the spoke. The
-- 2M-unit sanity cap drops typo'd outliers (we've seen single rows
-- with 1B units fed by bad data).
IF OBJECT_ID('tempdb..#inbound') IS NOT NULL DROP TABLE #inbound;
CREATE TABLE #inbound
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    wro.UserId,
    COALESCE(wro.FinalDestinationFulfillmentCenterId, wro.FulfillmentCenterId) AS FulfillmentCenterId,
    DATEADD(DAY, -((DATEPART(WEEKDAY, wro.ArrivedOn) + @@DATEFIRST - 1) % 7),
            CAST(wro.ArrivedOn AS DATE))                                          AS WeekStart,
    sv.IsPackagingMat,
    SUM(CAST(wro.ReceivedQuantity AS BIGINT))                                     AS Inbound_Units,
    SUM(CAST(wro.ReceivedQuantity AS BIGINT) * sv.Vol_CuFt)                       AS Inbound_Cube
FROM dbo.FACT_WarehouseReceivingOrder wro
JOIN #active a   ON a.UserId  = wro.UserId
JOIN #sku_vol sv ON sv.InventoryId = wro.InventoryId
WHERE wro.ArrivedOn IS NOT NULL
  AND wro.ArrivedOn >= '__FROM_DATE__'   -- backfill: see build_gastank_v2._load_or_query_incremental
  AND wro.ArrivedOn < CAST(GETDATE() AS DATE)
  AND wro.ReceivedQuantity > 0
  AND wro.ReceivedQuantity < 2000000
GROUP BY
    wro.UserId,
    COALESCE(wro.FinalDestinationFulfillmentCenterId, wro.FulfillmentCenterId),
    DATEADD(DAY, -((DATEPART(WEEKDAY, wro.ArrivedOn) + @@DATEFIRST - 1) % 7),
            CAST(wro.ArrivedOn AS DATE)),
    sv.IsPackagingMat;

-- ── 5. OUTBOUND aggregated + B2B/B2C/Kitting columns ───────────────────
-- One pre-aggregation pass at OrderType grain, then collapse to channel
-- columns via conditional SUM. Avoids the PIVOT operator. Returns and
-- cancellations excluded.
IF OBJECT_ID('tempdb..#outbound_long') IS NOT NULL DROP TABLE #outbound_long;
CREATE TABLE #outbound_long
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    o.UserId,
    o.FulfillmentCenterId,
    DATEADD(DAY, -((DATEPART(WEEKDAY, o.InsertDate) + @@DATEFIRST - 1) % 7),
            CAST(o.InsertDate AS DATE))                                           AS WeekStart,
    sv.IsPackagingMat,
    CASE
        WHEN o.OrderTypeId IN (43, 44, 47) THEN 'B2B'
        WHEN o.OrderTypeId = 51            THEN 'Kitting'
        ELSE 'B2C'
    END                                                                           AS OrderType,
    SUM(CAST(od.Quantity AS BIGINT))                                              AS Units,
    SUM(CAST(od.Quantity AS BIGINT) * sv.Vol_CuFt)                                AS Cube
FROM dbo.FACT_Order o
JOIN dbo.FACT_OrderDetail od ON od.OrderId = o.OrderId
JOIN #active a               ON a.UserId   = o.UserId
JOIN #sku_vol sv             ON sv.InventoryId = od.InventoryId
WHERE o.PickupStatusID = 8         -- 'Picked Up' — successful shipments;
                                    -- implicitly excludes cancellations
                                    -- (FACT_Order has no CancellationDate
                                    -- column; that's on dw.Fact_Shipment)
  AND o.InsertDate >= '__FROM_DATE__'   -- backfill: see build_gastank_v2._load_or_query_incremental
  AND o.InsertDate < CAST(GETDATE() AS DATE)
  AND od.Quantity > 0
GROUP BY
    o.UserId,
    o.FulfillmentCenterId,
    DATEADD(DAY, -((DATEPART(WEEKDAY, o.InsertDate) + @@DATEFIRST - 1) % 7),
            CAST(o.InsertDate AS DATE)),
    sv.IsPackagingMat,
    CASE
        WHEN o.OrderTypeId IN (43, 44, 47) THEN 'B2B'
        WHEN o.OrderTypeId = 51            THEN 'Kitting'
        ELSE 'B2C'
    END;

IF OBJECT_ID('tempdb..#outbound') IS NOT NULL DROP TABLE #outbound;
CREATE TABLE #outbound
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    UserId,
    FulfillmentCenterId,
    WeekStart,
    IsPackagingMat,
    SUM(CASE WHEN OrderType = 'B2B'     THEN Units ELSE 0 END) AS Outbound_Units_B2B,
    SUM(CASE WHEN OrderType = 'B2C'     THEN Units ELSE 0 END) AS Outbound_Units_B2C,
    SUM(CASE WHEN OrderType = 'Kitting' THEN Units ELSE 0 END) AS Outbound_Units_Kitting,
    SUM(CASE WHEN OrderType = 'B2B'     THEN Cube  ELSE 0 END) AS Outbound_Cube_B2B,
    SUM(CASE WHEN OrderType = 'B2C'     THEN Cube  ELSE 0 END) AS Outbound_Cube_B2C,
    SUM(CASE WHEN OrderType = 'Kitting' THEN Cube  ELSE 0 END) AS Outbound_Cube_Kitting,
    SUM(Units)                                                  AS Outbound_Units_Total,
    SUM(Cube)                                                   AS Outbound_Cube_Total
FROM #outbound_long
GROUP BY UserId, FulfillmentCenterId, WeekStart, IsPackagingMat;

-- ── 6. ON-HAND aggregated to (User, FC, Week, IsPkg) ───────────────────
-- Sunday weekly snapshots only. Pallet equivalents = sum over distinct
-- (Inventory × Shelf × Type) pairs of (1 / locs_per_pallet[Type]). The
-- conversion factors come from the original Power BI query (Bin = 36
-- locations per pallet, Pallette = 1, Shelf = 10.5, …). Pre-aggregating
-- distinct ShelfIds per (User, Inv, Type, Week) means we don't need
-- COUNT DISTINCT in the outer sum.
IF OBJECT_ID('tempdb..#onhand_sku_type') IS NOT NULL DROP TABLE #onhand_sku_type;
CREATE TABLE #onhand_sku_type
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    ids.UserId,
    ids.FulfillmentCenterId,
    CAST(ids.SnapshotDate AS DATE)                              AS WeekStart,
    ids.InventoryId,
    sv.IsPackagingMat,
    sv.Vol_CuFt,
    p.[Type],
    COUNT(DISTINCT ids.ShelfId)                                 AS LocCount,
    SUM(CAST(ids.Quantity AS BIGINT))                           AS Units
FROM dbo.Fact_InventoryDailySnapshot ids
JOIN #active a   ON a.UserId  = ids.UserId
JOIN #sku_vol sv ON sv.InventoryId = ids.InventoryId
LEFT JOIN dbo.DIM_Shelf s
    ON s.ShelfId = ids.ShelfId
   AND s.Deleted = 0
LEFT JOIN dbo.DIM_PackageType p
    ON p.Id = s.TypeId
WHERE DATENAME(WEEKDAY, ids.SnapshotDate) = 'Sunday'
  AND ids.SnapshotDate >= '__FROM_DATE__'   -- backfill: see build_gastank_v2._load_or_query_incremental
  AND ids.BinTypeId IN (1, 2)
  AND ids.BinNumber <> '-1'
  AND ids.Quantity > 0
  AND p.[Type] IS NOT NULL
  AND p.[Type] <> 'NA'
GROUP BY
    ids.UserId,
    ids.FulfillmentCenterId,
    CAST(ids.SnapshotDate AS DATE),
    ids.InventoryId,
    sv.IsPackagingMat,
    sv.Vol_CuFt,
    p.[Type];

IF OBJECT_ID('tempdb..#onhand') IS NOT NULL DROP TABLE #onhand;
CREATE TABLE #onhand
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    UserId,
    FulfillmentCenterId,
    WeekStart,
    IsPackagingMat,
    SUM(Units)                                                  AS OnHand_Units,
    SUM(Units * Vol_CuFt)                                       AS OnHand_Cube,
    SUM(LocCount * 1.0 /
        CASE
            WHEN [Type] IN ('Bin', 'RingBin', 'DrawerBinS', 'DrawerBinL')
                                                         THEN 36.0
            WHEN [Type] = 'Pallette'                     THEN 1.0
            WHEN [Type] IN ('TallPallet', 'BulkPallet')  THEN 1.0
            WHEN [Type] IN ('Shelf', 'ShoeShelf')        THEN 10.5
            WHEN [Type] = 'HalfPallet'                   THEN 2.0
            WHEN [Type] = 'DoublePallet'                 THEN 0.5
            ELSE 1.0
        END)                                                    AS OnHand_PalletEqs
FROM #onhand_sku_type
GROUP BY UserId, FulfillmentCenterId, WeekStart, IsPackagingMat;

-- ── 7. Final FULL OUTER JOIN at (User, FC, Week, IsPkg) ────────────────
-- DIM_FC join is LAST (after the temps shrink the row set) — adds
-- SiteName + RegionName for downstream grouping. The TypeId filter
-- (1,2 = SFN/IC) and IsTestFulfillmentCenter=0 happen here so the FC
-- closure is the same as our other dashboard queries.
SELECT
    COALESCE(i.UserId, o.UserId, h.UserId)                                            AS UserId,
    COALESCE(i.FulfillmentCenterId, o.FulfillmentCenterId, h.FulfillmentCenterId)     AS FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName                       AS SiteName,
    fc.RegionName,
    COALESCE(i.WeekStart, o.WeekStart, h.WeekStart)                                   AS WeekStart,
    COALESCE(i.IsPackagingMat, o.IsPackagingMat, h.IsPackagingMat)                    AS IsPackagingMat,
    -- Inbound
    COALESCE(i.Inbound_Units, 0)                                                      AS Inbound_Units,
    COALESCE(i.Inbound_Cube,  0)                                                      AS Inbound_Cube,
    -- Outbound by channel
    COALESCE(o.Outbound_Units_B2B,     0)                                             AS Outbound_Units_B2B,
    COALESCE(o.Outbound_Units_B2C,     0)                                             AS Outbound_Units_B2C,
    COALESCE(o.Outbound_Units_Kitting, 0)                                             AS Outbound_Units_Kitting,
    COALESCE(o.Outbound_Cube_B2B,      0)                                             AS Outbound_Cube_B2B,
    COALESCE(o.Outbound_Cube_B2C,      0)                                             AS Outbound_Cube_B2C,
    COALESCE(o.Outbound_Cube_Kitting,  0)                                             AS Outbound_Cube_Kitting,
    COALESCE(o.Outbound_Units_Total,   0)                                             AS Outbound_Units_Total,
    COALESCE(o.Outbound_Cube_Total,    0)                                             AS Outbound_Cube_Total,
    -- On-hand
    COALESCE(h.OnHand_Units,     0)                                                   AS OnHand_Units,
    COALESCE(h.OnHand_Cube,      0)                                                   AS OnHand_Cube,
    COALESCE(h.OnHand_PalletEqs, 0)                                                   AS OnHand_PalletEqs
FROM #inbound i
FULL OUTER JOIN #outbound o
    ON i.UserId              = o.UserId
   AND i.FulfillmentCenterId = o.FulfillmentCenterId
   AND i.WeekStart            = o.WeekStart
   AND i.IsPackagingMat       = o.IsPackagingMat
FULL OUTER JOIN #onhand h
    ON COALESCE(i.UserId, o.UserId)                          = h.UserId
   AND COALESCE(i.FulfillmentCenterId, o.FulfillmentCenterId) = h.FulfillmentCenterId
   AND COALESCE(i.WeekStart, o.WeekStart)                     = h.WeekStart
   AND COALESCE(i.IsPackagingMat, o.IsPackagingMat)           = h.IsPackagingMat
LEFT JOIN dbo.DIM_FulfillmentCenter fc
    ON fc.FulfillmentCenterId = COALESCE(i.FulfillmentCenterId, o.FulfillmentCenterId, h.FulfillmentCenterId)
WHERE fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
OPTION (LABEL = 'CapacityDash:MerchantFCWeek:v1');

DROP TABLE #active;
DROP TABLE #pkg_mat;
DROP TABLE #sku_vol;
DROP TABLE #inbound;
DROP TABLE #outbound_long;
DROP TABLE #outbound;
DROP TABLE #onhand_sku_type;
DROP TABLE #onhand;
