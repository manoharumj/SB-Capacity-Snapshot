-- fc_locations.sql
--
-- THE LOCATION MASTER: every built location at every live FC, by type and by
-- reachability. This is the capacity DENOMINATOR, and it is dims-free.
--
-- PROVENANCE. This is the user's own validated Synapse query ("N8N Replit
-- Total Locations", 2026-11-03), unchanged in its joins, filters and grain.
-- The only additions are the PEConversionFactor column and the long-form
-- (one row per TypeId) shape, so callers do not have to parse eleven
-- COUNT(DISTINCT CASE ...) columns back into a type axis.
--
-- WHY IT EXISTS. Capacity has been derived two ways, both wrong:
--
--   1. `historical.sql` sums `CreatedLocations x <cu-ft CASE>`, and that CASE
--      has NO branch for TypeId 9 (BulkPallet) — so BulkPallet locations
--      contribute ZERO capacity. ABE-5 Wind Gap 2 reports 4,271 cu ft of
--      capacity for a building holding 8,379 locations, 7,701 of them
--      BulkPallet; its 95% Loc Cube Util % is computed over 0.45% of the site.
--      `historical` also emits a row only for a (site, type) that is HOLDING
--      STOCK, so a built-but-empty location pool is invisible: ONT-21's 3,978
--      Shelf and 1,632 Bin locations are absent entirely, leaving 92% of its
--      reachable building out of the denominator.
--
--   2. `build_momentum_overlay` sizes capacity as
--      `locations x (occupied PE / occupied locations today)` — extrapolating
--      today's OCCUPIED type mix across the whole building. Measured against
--      per-type truth over 72 sites: 53,401 PE of absolute error on Total and
--      24,036 PE on Reach, with Reach overstated 8.9% net. The error is
--      uncorrelated with how full a site looks (corr -0.03), so it cannot be
--      screened for from the dashboard.
--
-- Both disappear if capacity is counted per type from the location master,
-- which is what this query provides.
--
-- NOT A SNAPSHOT. `DIM_Shelf` is current state, so this has no date axis and
-- no lag — unlike `historical`, which is a daily snapshot that runs days to
-- months stale per site.
--
-- GRAIN: one row per (FulfillmentCenterId, IsReachable, LocValidity, TypeId).
-- `LocValidity` separates locations that appear on the FC's validated map from
-- those that do not; both are real locations, so callers wanting total
-- capacity should sum across it rather than filter to 'On Map'.

SELECT
    A.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName   AS SiteName,
    fc.RegionName,
    A.IsReachable,
    CASE WHEN fcv.BinNumber IS NULL THEN 'Not on Map' ELSE 'On Map' END AS LocValidity,
    A.TypeId,
    dpt.Type                                                      AS TypeName,
    -- locations-per-PE as stored; PE = loc_count / NULLIF(factor, 0).
    -- Four types store 0 and carry overrides in backend/pe_factors.py — the
    -- raw value is passed through here and resolved there, so this query has
    -- no opinion about it.
    MAX(dpt.PEConversionFactor)                                   AS PEConversionFactor,
    COUNT(DISTINCT A.BinNumber)                                   AS locations
FROM dbo.DIM_Shelf A
    JOIN dbo.DIM_FulfillmentCenter fc
        ON fc.FulfillmentCenterId = A.FulfillmentCenterId
    LEFT JOIN sco.FACT_FCValidatedLocations fcv
        ON fcv.BinNumber = A.BinNumber
       AND fcv.FulfillmentCenterId = A.FulfillmentCenterId
    LEFT JOIN dbo.DIM_PackageType dpt
        ON dpt.Id = A.TypeId
WHERE A.Deleted = 0
  AND fc.FulfillmentCenterTypeId IN (1, 2)
  AND A.BinTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter = 0
  AND fc.IsActive = 1
GROUP BY A.FulfillmentCenterId,
         fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName,
         fc.RegionName,
         A.IsReachable,
         CASE WHEN fcv.BinNumber IS NULL THEN 'Not on Map' ELSE 'On Map' END,
         A.TypeId,
         dpt.Type
OPTION (LABEL = 'CapacityDash:FCLocations:v1');
