-- dim_packagetype.sql
-- Authoritative TypeId → Type-name + PEConversionFactor mapping.
-- PEConversionFactor is the cu-ft equivalent per location, e.g. 60 for a Pallette.
-- Names are returned exactly as stored — no spelling normalization (so "Pallette"
-- stays "Pallette"). Output drives per-type columns in the gas-tank projection.

SELECT
    Id              AS TypeId,
    Type            AS TypeName,
    PEConversionFactor
FROM dbo.DIM_PackageType
ORDER BY Id;
