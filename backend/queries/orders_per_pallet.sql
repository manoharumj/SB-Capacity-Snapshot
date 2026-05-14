-- orders_per_pallet.sql
-- OtPP (Orders per Total Pallet Available, annualized) — per site, per month
-- MBR target: > 650 OtPP/yr for SIC sites (ABE-1, ARR-1, FTW-1, ONT-1)
--
-- Formula:
--   OtPP_annualized = OrderCount × 12 / TotalPE_capacity
--   where TotalPE_capacity = SUM(DIM_Shelf locations × PEConversionFactor from DIM_PackageType)
-- Orders table: Hist_ShipbobLive.dbo_Shipment (ShipDate, FulfillmentCenterId, ShipmentId)
--
-- Data source: synapse_sql_datawarehouse (same DB as universe.sql / historical.sql)
-- Filters: SIC + SFN active sites only; pallet-type locations only
-- ─────────────────────────────────────────────────────────────────────────────

WITH

-- ── A. Current pallet-equivalent capacity per site ───────────────────────────
-- Uses DIM_PackageType.PEConversionFactor (authoritative — same source as
-- PowerBI FCCapacity.CreatedPE). 1.0 = full pallet, 0.5 = half, 2.0 = double, etc.
pallet_cap AS (
    SELECT
        fc.FulfillmentCenterId,
        fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName AS SiteName,
        SUM(COALESCE(dpt.PEConversionFactor, 1.0))                  AS TotalPE
    FROM dbo.DIM_Shelf              a
    JOIN dbo.DIM_FulfillmentCenter  fc  ON fc.FulfillmentCenterId = a.FulfillmentCenterId
    JOIN dbo.DIM_PackageType        dpt ON dpt.Id                 = a.TypeId
    WHERE UPPER(dpt.Type) IN ('PALLET','PALLETTE','HALF-PALLET','DOUBLE-PALLET','FLOOR')
      AND a.BinTypeId IN (1, 2)
      AND a.Deleted   = 0
      AND fc.FulfillmentCenterTypeId IN (1, 2)
      AND fc.IsTestFulfillmentCenter  = 0
    GROUP BY
        fc.FulfillmentCenterId,
        fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName
),

-- ── B. Monthly fulfilled order counts per FC ────────────────────────────────
monthly_orders AS (
    SELECT
        o.FulfillmentCenterId,
        DATEFROMPARTS(YEAR(o.ShipDate), MONTH(o.ShipDate), 1) AS MonthStart,
        COUNT(DISTINCT o.ShipmentId)                          AS OrderCount
    FROM Hist_ShipbobLive.dbo_Shipment o
    WHERE o.ShipDate >= DATEADD(MONTH, -13, CAST(GETDATE() AS DATE))
      AND o.ShipDate <  CAST(GETDATE() AS DATE)
      AND o.FulfillmentCenterId IS NOT NULL
    GROUP BY
        o.FulfillmentCenterId,
        DATEFROMPARTS(YEAR(o.ShipDate), MONTH(o.ShipDate), 1)
)

-- ── Final: annualized OtPP per site per month ────────────────────────────────
SELECT
    pc.SiteName,
    mo.MonthStart,
    mo.OrderCount,
    ROUND(pc.TotalPE, 1)                                  AS TotalPE_capacity,
    CASE
        WHEN pc.TotalPE > 0
        THEN ROUND(CAST(mo.OrderCount AS FLOAT) * 12.0 / pc.TotalPE, 1)
        ELSE NULL
    END                                                   AS OtPP_annualized
FROM  monthly_orders mo
JOIN  pallet_cap     pc ON pc.FulfillmentCenterId = mo.FulfillmentCenterId
ORDER BY pc.SiteName, mo.MonthStart;
