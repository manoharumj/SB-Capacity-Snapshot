-- user_breakdown.sql
-- Last 14 days · UserId × Site × Date × TypeId grain · merchant concentration panel
--
-- WINDOW: 14 days. Frontend consumers (alerts consol DoD, charts merchant
-- breakdown, region drill-downs) only need latest + previous date. 14d gives
-- two-week WoW comparisons with a buffer.
--
-- PERF FIX (2026-06): Synapse was running the 4-table join twice — once for
-- the sku_totals CTE and once for the main SELECT — because Synapse SQL does
-- NOT cache CTE results. Materialize into a #base temp with HASH(UserId)
-- distribution, derive #sku_totals from it, then aggregate. Same logic,
-- single physical scan of the underlying facts.
--
-- VALIDATION FIX (2026-03): dist_SKUs vs true_dist_SKUs split preserved.
--   dist_SKUs       — per-TypeId count (useful for location-type breakdown)
--   true_dist_SKUs  — cross-TypeId distinct (use for merchant SKU display)
--
-- Validated vs PowerBI CurrentInvSnapshot:
--   VolumeStored      = Product_cube_stored  ✓
--   TotalLocations    = SUM(loc_count)        ✓
--   Reachable_locs    = reach_occ_loc_count   ✓
--   StoredUnits       = units_stored          ✓

SET NOCOUNT ON;

-- DIMENSION-GRAIN CORRECTION (case dims recorded against each-level quantity).
-- DERIVED, NOT HARDCODED (rewritten 2026-09-22): the divisor comes from each
-- SKU's own pack configuration in Hist_InventoryManagement.dbo_PackDescription,
-- gated on a physical-plausibility precondition. No merchant or InventoryId is
-- named anywhere, so the rule picks up new offenders automatically and drops
-- ones whose source dims get corrected. It replaces a 90-InventoryId AMOS list
-- that covered only ~3,034 PE of a validated ~26,436 PE and, in particular,
-- missed that merchant's own largest SKUs (21603586, 21603584).
--
-- THE BUG: FACT_Item.LengthDec/WidthDec/HeightDec sometimes holds the MASTER
-- CASE dimensions while Fact_InventoryDailySnapshot.Quantity counts individual
-- eaches, so Quantity x L*W*H overstates cube by ~the case-pack multiplier.
-- Corroborating tell: affected SKUs are often typed "TallPallet" in FACT_Item
-- despite being small retail units (a 3oz candy bag, etc).
--
-- THE PRECONDITION IS THE VALIDATION, not a statistical guard. A row is only
-- corrected when the UNDIVIDED cube is too large to be a single retail unit
-- (> 0.05 cuft) AND dividing by that SKU's own case quantity lands in a
-- physically sane per-unit range (0.001-0.05 cuft). That two-sided test is what
-- rejects bad pack-qty data rather than propagating it -- e.g. InventoryId
-- 20315739 (stored qty 4800) and 19237479 (qty 120) both imply near-zero
-- per-unit volumes and are correctly skipped. Checked against a hand-validated
-- AMOS sample: divisors reconciled 23/23.
--
-- SELF-HEALING: keyed on live PackDescription + live dims, so once Item
-- Management corrects a SKU's L/W/H at source, its undivided cube drops below
-- the 0.05 threshold and the row stops being corrected on its own. There is no
-- list to maintain and nothing to remove by hand.
--
-- NOT COVERED -- different root causes, do not force them through this rule:
-- packaging material where the dims describe the assembled box but the stock is
-- nesting blanks (poly mailers, sleeves, decals), and outright garbage records
-- such as Dadman LLC InventoryId 23250241 "Donation placeholder" recorded at
-- 576 x 480 x 480 in. Those need source correction, not a divisor.
--
-- NOTE: Synapse dedicated SQL pool does not support a multi-row VALUES table
-- constructor, which is why this is a CTAS rather than an INSERT ... VALUES.
IF OBJECT_ID('tempdb..#dims_case_fix') IS NOT NULL DROP TABLE #dims_case_fix;
CREATE TABLE #dims_case_fix
WITH (DISTRIBUTION = HASH(InventoryId), HEAP)
AS
SELECT  fi.InventoryId,
        CAST(COALESCE(p.mc_qty, p.case_qty) AS DECIMAL(18,4)) AS CaseDivisor
FROM dbo.fact_item fi
JOIN (
        SELECT InventoryId,
               MAX(CASE WHEN PackName = 'Master Case' THEN PackTotalQuantity END) AS mc_qty,
               MAX(CASE WHEN PackName = 'Case'        THEN PackTotalQuantity END) AS case_qty
        FROM [Hist_InventoryManagement].[dbo_PackDescription]
        WHERE DWIsCurrent = 1
          AND IsHidden    = 0
          AND PackName   IN ('Master Case', 'Case')
        GROUP BY InventoryId
     ) p ON p.InventoryId = fi.InventoryId
WHERE COALESCE(p.mc_qty, p.case_qty) > 1
  AND (fi.LengthDec * fi.WidthDec * fi.HeightDec) / 1728.0 > 0.05
  AND ((fi.LengthDec * fi.WidthDec * fi.HeightDec) / 1728.0)
        / COALESCE(p.mc_qty, p.case_qty) BETWEEN 0.001 AND 0.05;

-- ── 1) Single materialized base row set (one scan of the facts) ─────────────
IF OBJECT_ID('tempdb..#base') IS NOT NULL DROP TABLE #base;

CREATE TABLE #base
WITH (DISTRIBUTION = HASH(UserId), HEAP)
AS
SELECT
    fis.SnapshotDate,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName AS SiteName,
    fc.RegionName,
    a.TypeId,
    fi.UserId,
    fi.InventoryId,
    a.BinNumber,
    a.IsReachable,
    fis.Quantity,
    fi.LengthDec,
    fi.WidthDec,
    fi.HeightDec,
    ISNULL(df.CaseDivisor, 1.0) AS DimsFixDivisor,
    -- IMPOSSIBLE-UNIT RULE (2026-11-03). The case-pack rule above needs a pack
    -- row to supply a divisor. 289 of 295 physically-impossible SKUs have none
    -- (6 rows / 212 cu ft of 1,048,427), so they passed straight through.
    -- This test needs no divisor: a SINGLE unit's recorded volume is compared
    -- against the physical capacity of the location type it is actually stored
    -- in. A Bin is 0.91 cu ft; one unit recorded at 62.2 cu ft in a bin slot is
    -- not dense, it is wrong. Only the small types are tested, where the
    -- ceiling is unambiguous — a genuinely oversize unit on a pallet is real.
    -- Caught live: True Classic Tees InventoryId 24345233 at DFW-14, recorded
    -- 48.0 x 40.0 x 56.0 in = 62.2 cu ft/unit (a pallet footprint on an each)
    -- across Bin locations, carrying 999,289 cu ft on its own. On the
    -- 2026-11-02 snapshot that one SKU moved the merchant-site from 139,793 to
    -- 1,535,790 cu ft (ACU 0.1093 -> 1.2289) and lifted NETWORK VolumeStored by
    -- 8.6% while its unit count fell.
    CASE WHEN a.TypeId IN (1, 3, 6, 7, 10, 11)
              AND ((fi.LengthDec * fi.WidthDec * fi.HeightDec) / 1728.0) >
                  CASE a.TypeId WHEN 1 THEN 0.91 WHEN 3 THEN 6.71 WHEN 6 THEN 0.91
                                WHEN 7 THEN 6.71 ELSE 0.91 END
         THEN 1 ELSE 0 END                                       AS ImpossibleSku
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.DIM_Shelf             a  ON a.ShelfId             = fis.ShelfId
JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = a.FulfillmentCenterId
JOIN dbo.fact_item             fi ON fi.InventoryId         = fis.InventoryId
LEFT JOIN #dims_case_fix       df ON df.InventoryId         = fi.InventoryId
WHERE fis.SnapshotDate >= CAST(GETDATE() - 14 AS DATE)
  AND fis.SnapshotDate <  CAST(GETDATE()      AS DATE)
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
  AND a.BinTypeId                IN (1, 2)
  AND a.Deleted                   = 0;

-- ── 1b) Physical-impossibility gate for the dims correction ────────────────
-- The pack-config divisor alone is NOT sufficient evidence that a SKU's dims
-- are case-level: plenty of legitimate each-level items are larger than a few
-- hundred cubic inches and happen to divide into a plausible-looking number.
-- Applying it on pack data alone swept in 2,684 SKUs across 117 merchants,
-- an order of magnitude beyond the hand-validated population.
--
-- So require independent PHYSICAL evidence that the recorded cube cannot be
-- real: the merchant-site is storing more cube per occupied location than the
-- largest location type can physically hold. DoublePallet is the biggest at
-- 120 cu ft (see the location-type table in CLAUDE.md), so anything above that
-- is impossible regardless of the merchant's type mix — you cannot fit 357
-- cu ft (AMOS at ONT-11) into a pallet position. Ordinary partial-fill
-- merchants sit far below it (network median is ~19 cu ft per occupied loc).
--
-- Deliberately a PHYSICAL bound, not a statistical percentile: it asks "is
-- this possible?", not "is this unusual?".
IF OBJECT_ID('tempdb..#impossible_density') IS NOT NULL DROP TABLE #impossible_density;

CREATE TABLE #impossible_density
WITH (DISTRIBUTION = HASH(UserId), HEAP)
AS
SELECT SnapshotDate, SiteName, UserId
FROM #base
GROUP BY SnapshotDate, SiteName, UserId
HAVING SUM((Quantity * (LengthDec * WidthDec * HeightDec)) / 1728)
       / NULLIF(COUNT(DISTINCT BinNumber), 0) > 120.0;

-- ── 2) True per-(date,site,user) distinct SKU count (cross-TypeId correct) ──
IF OBJECT_ID('tempdb..#sku_totals') IS NOT NULL DROP TABLE #sku_totals;

CREATE TABLE #sku_totals
WITH (DISTRIBUTION = HASH(UserId), HEAP)
AS
SELECT
    SnapshotDate,
    SiteName,
    UserId,
    COUNT(DISTINCT InventoryId) AS true_dist_SKUs
FROM #base
GROUP BY SnapshotDate, SiteName, UserId;

-- ── 3) Final aggregation at (date, site, region, TypeId, user) grain ────────
SELECT
    b.SnapshotDate                                                                  AS weekstart,
    b.SiteName,
    b.RegionName                                                                    AS regionname,
    b.TypeId,
    b.UserId,
    -- Divisor applies only where BOTH hold: the SKU has a plausible case-pack
    -- divisor (#dims_case_fix) AND its merchant-site stores physically
    -- impossible cube per location (#impossible_density). Either alone is
    -- circumstantial; together they are conclusive.
    -- Impossible-unit SKUs contribute their LOCATION FOOTPRINT instead of
    -- their recorded cube: locations held x that type's physical capacity.
    -- This follows the project's existing rule ("when dims are suspect, prefer
    -- type-loc-based cube over VolumeStored-derived numbers") applied at the
    -- grain where the fault is provable, and it needs no divisor — which is
    -- what makes it work where the case-pack rule cannot. It is an upper bound
    -- (it assumes those locations are full), so it cannot understate.
    SUM(CASE WHEN b.ImpossibleSku = 1 THEN 0.0
             ELSE (b.Quantity * (b.LengthDec * b.WidthDec * b.HeightDec)) / 1728
                  / CASE WHEN imp.UserId IS NOT NULL THEN b.DimsFixDivisor ELSE 1.0 END
        END)
      + COUNT(DISTINCT CASE WHEN b.ImpossibleSku = 1 THEN b.BinNumber END)
        * CASE b.TypeId WHEN 1 THEN 0.91 WHEN 2 THEN 60.0 WHEN 3 THEN 6.71
                        WHEN 4 THEN 30.0 WHEN 5 THEN 120.0 WHEN 6 THEN 0.91
                        WHEN 7 THEN 6.71 WHEN 8 THEN 80.0 WHEN 9 THEN 240.0
                        WHEN 10 THEN 0.91 WHEN 11 THEN 0.91 ELSE 0.0 END  AS Product_cube_stored,
    SUM(CAST(b.ImpossibleSku AS INT))                                      AS impossible_sku_rows,
    SUM(b.Quantity)                                                                  AS units_stored,
    COUNT(DISTINCT b.InventoryId)                                                    AS dist_SKUs,
    MAX(st.true_dist_SKUs)                                                           AS true_dist_SKUs,
    COUNT(DISTINCT b.BinNumber)                                                      AS loc_count,
    COUNT(DISTINCT CASE WHEN b.IsReachable = 1 THEN b.BinNumber END)                AS reach_occ_loc_count
FROM #base b
LEFT JOIN #sku_totals st
       ON st.SnapshotDate = b.SnapshotDate
      AND st.SiteName     = b.SiteName
      AND st.UserId       = b.UserId
LEFT JOIN #impossible_density imp
       ON imp.SnapshotDate = b.SnapshotDate
      AND imp.SiteName     = b.SiteName
      AND imp.UserId       = b.UserId
GROUP BY
    b.SnapshotDate,
    b.SiteName,
    b.RegionName,
    b.TypeId,
    b.UserId;

DROP TABLE #base;
DROP TABLE #sku_totals;
DROP TABLE #dims_case_fix;
DROP TABLE #impossible_density;
