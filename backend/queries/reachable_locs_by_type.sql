-- reachable_locs_by_type.sql
-- Current-state location census: per (Site, TypeId) — TOTAL installed locs,
-- reachable locs, occupied locs, reachable-occupied locs.
--
-- WHY: the reach views (momentum twin site_reach_month / SKU-claim columns)
-- currently know only site-level Total_reachable_locs (historical.sql sums
-- across types) and OCCUPIED locs by type (user_breakdown.sql — inventory
-- grain, empty locations never appear). This query adds the missing piece:
-- installed + empty capacity BY TYPE, so "bins + shelves reachable open" is
-- computable exactly instead of approximated by total reachable open.
--   reachable_open_locs = reachable_locs - reachable_occ_locs   (per type)
-- Bonus: SUM(reachable_locs x PEConversionFactor) gives a TRUE reachable-PE
-- ceiling per site, replacing the today's-reachable-mix ratio assumption in
-- Reach_PE_Capacity.
--
-- Source tables mirror user_breakdown.sql (same filters, so occupied counts
-- reconcile): DIM_Shelf location master + latest complete inventory snapshot.
-- Location filters match historical.sql: BinTypeId IN (1,2), Deleted = 0,
-- FC type 1/2, no test FCs.
--
-- Validation once pulled (firewall-blocked as of 2026-07-28):
--   1. SUM(reachable_locs) per site  ~= universe Total_reachable_locs
--   2. SUM(reachable_occ_locs) per site ~= user_breakdown latest-day
--      SUM(reach_occ_loc_count)  (small drift ok: snapshot-day mismatch)
--
-- Consumer (to wire after validation): cache to
-- data/.gastank_v2_cache/reachable_locs_by_type.pkl; build_momentum_overlay
-- nets the two pick-face claims against their pools (user, 2026-07-28):
--   Pipeline_SKUs_SmallLoc   vs open Bin + Shelf + RingBin + ShoeShelf +
--                               DrawerBinS + DrawerBinL (TypeIds 1,3,6,7,10,11)
--   Pipeline_SKUs_PalletFace vs open reachable Pallette/HalfPallet/etc.
--                               (high-velocity / bulky pick faces)
-- instead of the current total-reachable-open approximation.
-- NOTE: DIM_PackageType TypeIds 6/7 are RingBin/ShoeShelf — historical.sql's
-- comment block (6=Tote 0.11, 7=Cart 2 cuft) predates this and its cube
-- factors for those TypeIds may understate capacity (ShoeShelf ~ Shelf).

SET NOCOUNT ON;

-- ── 1) Latest complete snapshot date (robust to load lag) ────────────────────
IF OBJECT_ID('tempdb..#latest') IS NOT NULL DROP TABLE #latest;

CREATE TABLE #latest
WITH (DISTRIBUTION = ROUND_ROBIN, HEAP)
AS
SELECT MAX(SnapshotDate) AS SnapshotDate
FROM dbo.Fact_InventoryDailySnapshot
WHERE SnapshotDate <  CAST(GETDATE() AS DATE)
  AND SnapshotDate >= CAST(GETDATE() - 7 AS DATE);

-- ── 2) Occupied shelves on that date (distinct ShelfId is enough — one scan) ─
IF OBJECT_ID('tempdb..#occ') IS NOT NULL DROP TABLE #occ;

CREATE TABLE #occ
WITH (DISTRIBUTION = HASH(ShelfId), HEAP)
AS
SELECT DISTINCT fis.ShelfId
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN #latest l ON l.SnapshotDate = fis.SnapshotDate
WHERE fis.Quantity > 0;

-- ── 3) Location master x occupancy, aggregated per (site, type, validated) ──
-- Reconciliation notes (2026-07-29, vs the PowerBI PE-occupancy query):
--   * PE conversion happens in the CONSUMER with fixed factors — DIM_Shelf's
--     dimension has NO usable PEConversionFactor for DrawerBinS/L, TallPallet,
--     BulkPallet, N/A. The PBI query's COALESCE(factor, 1) counts each DRAWER
--     BIN as a FULL PE (~36x overstated) — reconstructed exactly at MKE-2
--     (8,988 vs their 8,911), FTW-1, ARR-1. Raw factor is exported for
--     reference only; do NOT divide by it blindly.
--   * is_validated is a GROUPING COLUMN, not a filter. POLICY (user decision
--     2026-07-29): CAPACITY = validated-only rows (unvalidated locs are not
--     plannable space); OCCUPIED = all rows, with the unvalidated-occupied
--     portion surfaced as an explicit FLAG (Occ_Unvalidated_Locs / _PE in the
--     reach view) — stock in unvalidated locations is physically real but
--     invisible to validated-only reports (~500 PE at ABE-1), so it must be
--     shown, not silently included or dropped. Related existing metric:
--     the dashboard's "Outside Map" (historical.sql NonMapLocationCount)
--     tracks the same fcv-absence at site grain.
--   * COUNT(DISTINCT BinNumber) — FACT_FCValidatedLocations has duplicate rows
--     per BinNumber (documented in historical.sql); non-distinct counts over
--     that join inflate.
SELECT
    a.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName AS SiteName,
    fc.RegionName,
    a.TypeId,
    dpt.Type                                                    AS TypeName,   -- raw, e.g. 'Pallette'
    dpt.PEConversionFactor                                      AS PEConversionFactor_raw,
    CASE WHEN fcv2.BinNumber IS NOT NULL THEN 1 ELSE 0 END      AS is_validated,
    (SELECT SnapshotDate FROM #latest)                          AS SnapshotDate,
    COUNT(DISTINCT a.BinNumber)                                                AS total_locs,
    COUNT(DISTINCT CASE WHEN a.IsReachable = 1 THEN a.BinNumber END)           AS reachable_locs,
    COUNT(DISTINCT CASE WHEN o.ShelfId IS NOT NULL THEN a.BinNumber END)       AS occupied_locs,
    COUNT(DISTINCT CASE WHEN a.IsReachable = 1 AND o.ShelfId IS NOT NULL
                        THEN a.BinNumber END)                                  AS reachable_occ_locs
FROM dbo.DIM_Shelf a
JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = a.FulfillmentCenterId
LEFT JOIN dbo.DIM_PackageType dpt ON dpt.Id = a.TypeId
LEFT JOIN (SELECT DISTINCT BinNumber, FulfillmentCenterId
           FROM sco.FACT_FCValidatedLocations) fcv2
       ON fcv2.BinNumber = a.BinNumber
      AND fcv2.FulfillmentCenterId = a.FulfillmentCenterId
LEFT JOIN #occ o                  ON o.ShelfId = a.ShelfId
WHERE a.BinTypeId IN (1, 2)
  AND a.Deleted = 0
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
GROUP BY
    a.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
    fc.RegionName,
    a.TypeId,
    dpt.Type,
    dpt.PEConversionFactor,
    CASE WHEN fcv2.BinNumber IS NOT NULL THEN 1 ELSE 0 END;

DROP TABLE #occ;
DROP TABLE #latest;
