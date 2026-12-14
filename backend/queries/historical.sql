SET NOCOUNT ON;


IF OBJECT_ID('tempdb.dbo.#Total_locations_created') IS NOT NULL DROP TABLE #Total_locations_created;
CREATE TABLE #Total_locations_created WITH (HEAP, DISTRIBUTION=HASH(fulfillmentcenterid)) AS

WITH dates AS (
    SELECT CalendarDate
    FROM dim_date
    WHERE CalendarDate >= '{start_date}'
      AND CalendarDate <= GETDATE()-1
      AND (
          -- Pre-2026: month start only
          (YEAR(CalendarDate) < 2026 AND DAY(CalendarDate) = 1)
          OR
          -- 2026 onwards: Sunday week starts (monthly before last 14 days)
          (YEAR(CalendarDate) >= 2026 AND DATEPART(WEEKDAY, CalendarDate) = 1
           AND CalendarDate < CAST(GETDATE()-14 AS DATE))
          OR
          -- Last 14 days: every day
          CalendarDate >= CAST(GETDATE()-14 AS DATE)
      )
)
SELECT 
    d.CalendarDate,
	a.FulfillmentCenterId,
	fc.NearestAirport_Code_SequenceNumber+' '+fc.CenterName [SiteName],
	CASE WHEN fc.IsActive=1 THEN 'Active Sites' ELSE 'Closed Sites' END [SiteStatus],
	fc.RegionName,
	a.TypeId,
	CASE WHEN dpt.Type='Pallette' THEN 'Pallet' ELSE dpt.Type END [Space_type],
	COALESCE(dpt.PEConversionFactor,1) [PEConversionFactor],
	-- Cube conversion factors (cubic feet per location slot):
	--   1 = Bin slot        → 0.91 cu ft
	--   2 = Pallet          → 60   cu ft
	--   3 = Shelf           → 6.71 cu ft
	--   4 = Half-pallet     → 30   cu ft
	--   5 = Double-pallet   → 120  cu ft
	--   6 = RingBin         → 0.11 cu ft
	--   7 = ShoeShelf       → 2    cu ft
	--   8 = TallPallet      → 80   cu ft   (UNRECONCILED, see below)
	--  10 = DrawerBinS      → 3    cu ft   (SUSPECT, see below)
	--  11 = DrawerBinL      → 3    cu ft   (SUSPECT, see below)
	--
	-- NAMES CORRECTED 2026-12-14. TypeIds 6/7/10/11 were commented here as
	-- Tote / Cart / Cage / Rack. dbo.DIM_PackageType says RingBin / ShoeShelf /
	-- DrawerBinS / DrawerBinL, and the dimension is authoritative. Note the
	-- NUMBERS were right all along: the capacity team's storage chart gives
	-- RingBin 4x12x4 = 0.11 cu ft and ShoeShelf 12x12x24 = 2.00 cu ft, which
	-- reproduce these two exactly. Only the labels were wrong -- someone named
	-- the slot by guess and the guess outlived the measurement. No numeric
	-- change here; this is a naming fix so the next reader isn't misled.
	-- (The same wrong names are in CLAUDE.md's TypeId table -- fixed there too.)
	--
	-- TWO VALUES ABOVE ARE STILL OPEN, deliberately left alone:
	--   10/11 both carry 3 cu ft, but the chart measures DrawerBinS
	--   23x14x7 = 1.12 and DrawerBinL 23x17x10 = 2.19 -- neither is 3, and the
	--   two are not equal. This OVERSTATES drawer-bin cube.
	--   8 carries 80, while CUBE_PER_LOC_BY_TYPE says 60 and the PE factor
	--   (1.25 x 60) implies 75. All 2,988 TallPallet locations are at MDW-14,
	--   so beam spacing there settles it.
	-- Both are physical cu-ft, a DIFFERENT quantity from pe_factors.py's
	-- PE-per-location -- do not "fix" either with numbers from that module.
	-- Unknown TypeIds: CASE returns NULL → SUM excludes them (same as ELSE NULL).
	CASE
	WHEN a.TypeId = 1 THEN 0.91
	WHEN a.TypeId = 2 THEN 60
	WHEN a.TypeId = 3 THEN 6.71
	WHEN a.TypeId = 4 THEN 30
	WHEN a.TypeId = 5 THEN 120
	WHEN a.TypeId = 6 THEN 0.11
	WHEN a.TypeId = 7 THEN 2
	WHEN a.TypeId IN (10,11) THEN 3
	WHEN a.typeid = 8 THEN 80
	END Cubeconversionfactor,
	-- DISTINCT: sco.FACT_FCValidatedLocations can have multiple rows per BinNumber,
	-- so without DISTINCT the counts would be inflated for validated locations.
    COUNT(DISTINCT a.BinNumber) AS LocationCount,
	COUNT(DISTINCT CASE WHEN fcv.BinNumber IS NULL  THEN a.BinNumber END ) [NonMapLocationCount],
	COUNT(DISTINCT CASE WHEN a.IsReachable=1 THEN a.BinNumber END ) [ReachableLocations]

FROM dates d
LEFT JOIN Hist_ShipbobLive.dbo_Shelf a
    ON d.CalendarDate BETWEEN a.ValidFrom AND a.ValidTo
    AND a.BinTypeId IN (1, 2)
    AND a.Deleted = 0
LEFT JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId=a.FulfillmentCenterId
LEFT JOIN dbo.DIM_PackageType dpt ON dpt.Id=a.TypeId
LEFT JOIN sco.FACT_FCValidatedLocations fcv ON fcv.BinNumber=a.BinNumber AND fcv.FulfillmentCenterId = a.FulfillmentCenterId
WHERE fc.FulfillmentCentertypeid IN (1,2)
AND fc.IsTestFulfillmentCenter=0
GROUP BY
  d.CalendarDate,
	a.FulfillmentCenterId,
	fc.NearestAirport_Code_SequenceNumber+' '+fc.CenterName ,
	CASE WHEN fc.IsActive=1 THEN 'Active Sites' ELSE 'Closed Sites' END ,
	fc.RegionName,
	a.TypeId,
	CASE WHEN dpt.Type='Pallette' THEN 'Pallet' ELSE dpt.Type END,
	COALESCE(dpt.PEConversionFactor,1),
	CASE 
	WHEN a.TypeId = 1 THEN 0.91
	WHEN a.TypeId = 2 THEN 60
	WHEN a.TypeId = 3 THEN 6.71
	WHEN a.TypeId = 4 THEN 30
	WHEN a.TypeId = 5 THEN 120
	WHEN a.TypeId = 6 THEN 0.11
	WHEN a.TypeId = 7 THEN 2
	WHEN a.TypeId IN (10,11) THEN 3
	WHEN a.typeid = 8 THEN 80
	END;


IF OBJECT_ID('tempdb.dbo.#Total_locations_occupied') IS NOT NULL DROP TABLE #Total_locations_occupied;
CREATE TABLE #Total_locations_occupied WITH (HEAP, DISTRIBUTION=HASH(fulfillmentcenterid)) AS

WITH dates AS (
    SELECT CalendarDate
    FROM dim_date
    WHERE CalendarDate >= '{start_date}'
      AND CalendarDate <= GETDATE()-1
      AND (
          (YEAR(CalendarDate) < 2026 AND DAY(CalendarDate) = 1)
          OR
          (YEAR(CalendarDate) >= 2026 AND DATEPART(WEEKDAY, CalendarDate) = 1
           AND CalendarDate < CAST(GETDATE()-14 AS DATE))
          OR
          CalendarDate >= CAST(GETDATE()-14 AS DATE)
      )
),
Inventory_Attribute AS (
SELECT DISTINCT InventoryId
FROM Hist_ShipbobLive.dbo_InventoryAttributeMapping iam 
WHERE iam.DWIsCurrent = 1 AND iam.AttributeId IN (5,6,7,12,13,14)
)

SELECT 
    fis.SnapshotDate,
	a.FulfillmentCenterId,
	fc.NearestAirport_Code_SequenceNumber+' '+fc.CenterName [SiteName],
	CASE WHEN fc.IsActive=1 THEN 'Active Sites' ELSE 'Closed Sites' END [SiteStatus],
	fc.RegionName,
	a.TypeId,
	case WHEN dpt.Type='Pallette' THEN 'Pallet' ELSE dpt.Type END [Space_type],
	COALESCE(dpt.PEConversionFactor,1) [PEConversionFactor],
	CASE 
	WHEN a.TypeId = 1 THEN 0.91
	WHEN a.TypeId = 2 THEN 60
	WHEN a.TypeId = 3 THEN 6.71
	WHEN a.TypeId = 4 THEN 30
	WHEN a.TypeId = 5 THEN 120
	WHEN a.TypeId = 6 THEN 0.11
	WHEN a.TypeId = 7 THEN 2
	WHEN a.TypeId IN (10,11) THEN 3
	WHEN a.typeid = 8 THEN 80
	END Cubeconversionfactor,
    COUNT(DISTINCT a.BinNumber) AS LocationCount,
	COUNT(DISTINCT  CASE WHEN fcv.BinNumber IS NULL  THEN a.BinNumber END ) [NonMapLocationCount],
	COUNT(DISTINCT CASE WHEN a.IsReachable=1 THEN a.BinNumber END ) [ReachableLocations],
	SUM((fis.quantity*(fi.LengthDec*fi.WidthDec*fi.HeightDec))/1728) [TotalCubeStored],
	SUM( CASE WHEN ia.InventoryId IS NOT NULL THEN (fis.quantity*(fi.LengthDec*fi.WidthDec*fi.HeightDec))/1728 END ) [Packaging_mat_cube],
	SUM(CASE WHEN fcv.binnumber is NULL THEN (fis.quantity*(fi.LengthDec*fi.WidthDec*fi.HeightDec))/1728 END) [CubeStoredOutsideMap],
	COUNT(DISTINCT fi.InventoryId) [dist_SKUs],
	COUNT(DISTINCT fi.UserId) [#merchants],
	SUM(fis.Quantity) [units_stored],
	-- Reachable split: cube and units in IsReachable=1 locations only
	-- (includes any TypeId — bins, shelves, reachable pallets, half-pallets etc.)
	SUM(CASE WHEN a.IsReachable=1 THEN (fis.quantity*(fi.LengthDec*fi.WidthDec*fi.HeightDec))/1728 ELSE 0 END) [Reachable_cube_stored],
	SUM(CASE WHEN a.IsReachable=1 THEN fis.Quantity ELSE 0 END) [Reachable_units_stored]

FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dates b ON b.CalendarDate=fis.SnapshotDate
LEFT JOIN dbo.DIM_Shelf a ON a.ShelfId=fis.ShelfId
LEFT JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId=a.FulfillmentCenterId
LEFT JOIN dbo.DIM_PackageType dpt ON dpt.Id=a.TypeId
LEFT JOIN fact_item fi ON fi.inventoryid=fis.inventoryid
LEFT JOIN Inventory_Attribute ia ON ia.inventoryid=fi.inventoryid
LEFT JOIN sco.FACT_FCValidatedLocations fcv ON fcv.BinNumber=fis.BinNumber AND fcv.FulfillmentCenterId=fis.FulfillmentCenterId
WHERE fc.FulfillmentCentertypeid IN (1,2)
AND fc.IsTestFulfillmentCenter=0
AND a.BinTypeId IN (1, 2)
AND a.Deleted=0

GROUP BY
  fis.SnapshotDate,
	a.FulfillmentCenterId,
	fc.NearestAirport_Code_SequenceNumber+' '+fc.CenterName ,
	CASE WHEN fc.IsActive=1 THEN 'Active Sites' ELSE 'Closed Sites' END ,
	fc.RegionName,
	a.TypeId,
	case WHEN dpt.Type='Pallette' THEN 'Pallet' ELSE dpt.Type END,
	COALESCE(dpt.PEConversionFactor,1),
	CASE 
	WHEN a.TypeId = 1 THEN 0.91
	WHEN a.TypeId = 2 THEN 60
	WHEN a.TypeId = 3 THEN 6.71
	WHEN a.TypeId = 4 THEN 30
	WHEN a.TypeId = 5 THEN 120
	WHEN a.TypeId = 6 THEN 0.11
	WHEN a.TypeId = 7 THEN 2
	WHEN a.TypeId IN (10,11) THEN 3
	WHEN a.typeid = 8 THEN 80
	END;



WITH dates AS (
    SELECT CalendarDate [Weekstart]
    FROM dim_date
    WHERE CalendarDate >= '{start_date}'
      AND CalendarDate <= GETDATE()-1
      AND (
          (YEAR(CalendarDate) < 2026 AND DAY(CalendarDate) = 1)
          OR
          (YEAR(CalendarDate) >= 2026 AND DATEPART(WEEKDAY, CalendarDate) = 1
           AND CalendarDate < CAST(GETDATE()-14 AS DATE))
          OR
          CalendarDate >= CAST(GETDATE()-14 AS DATE)
      )
),
basedata AS (
SELECT 
Weekstart,
a.FulfillmentCenterId,
a.SiteName,
a.RegionName,
a.SiteStatus,
a.TypeId,
a.Space_type,
a.PEConversionFactor,
a.Cubeconversionfactor,
a.LocationCount [Total_created_locations],
a.NonMapLocationCount [Total_Non_Map_created_locations],
a.ReachableLocations [Total_reachable_created_locations],
b.LocationCount [Occupied_locations],
b.NonMapLocationCount [Occupied_Non_Map_locations],
b.ReachableLocations [Occupied_reachable_locations],
b.TotalCubeStored,
b.Packaging_mat_cube,
b.dist_SKUs,
b.#merchants,
b.units_stored,
b.Reachable_cube_stored,
b.Reachable_units_stored,
CubeStoredOutsideMap

FROM dates d
LEFT JOIN dbo.#Total_locations_created a ON a.CalendarDate=d.Weekstart
LEFT JOIN dbo.#Total_locations_occupied b 
ON b.FulfillmentCenterId = a.FulfillmentCenterId
AND b.TypeId = a.TypeId
AND a.CalendarDate=b.SnapshotDate
)

SELECT 
weekstart,
basedata.SiteName,
regionname,
basedata.SiteStatus,
basedata.TypeId,
basedata.dist_SKUs,
SUM(basedata.Total_created_locations * basedata.Cubeconversionfactor) [Total_cube_capacity],
SUM(basedata.Occupied_locations* basedata.Cubeconversionfactor) [Total_cube_capacity_occupied],
SUM(basedata.TotalCubeStored) [Product_cube_stored],
SUM(CubeStoredOutsideMap) [CubeStoredOutsideMap],
SUM(Packaging_mat_cube) [Packaging_mat_cube],
SUM(basedata.Occupied_locations) [OccupiedLocations],
SUM(basedata.Total_created_locations) [CreatedLocations],
SUM(basedata.Total_reachable_created_locations ) [Total_reachable_locs],
SUM(basedata.Occupied_reachable_locations  ) [Occupied_reachable_locs],
-- Reachable cube/units: IsReachable=1 regardless of TypeId
SUM(basedata.Reachable_cube_stored)           [Reachable_cube_stored],
SUM(basedata.Reachable_units_stored)          [Reachable_units_stored],
-- PE capacity: sum of (location count × PEConversionFactor from DIM_PackageType)
-- Replaces the hardcoded /60 approximation used previously.
SUM(basedata.Total_created_locations * basedata.PEConversionFactor) [Total_PE_capacity]

FROM basedata

where basedata.sitestatus='Active Sites'

GROUP BY 
weekstart,
basedata.SiteName,
regionname,
basedata.SiteStatus,
basedata.TypeId,
basedata.dist_SKUs
ORDER BY weekstart