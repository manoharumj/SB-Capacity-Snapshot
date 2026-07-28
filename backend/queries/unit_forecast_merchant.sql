-- Unit Forecast: B2B + D2C at Merchant × FC × Date level
-- Window: last 14 days + next 26 weeks (~200 days). Past data beyond 14d is
-- already in SITE_HISTORY at site grain; merchant-grain past is only useful
-- for the most recent reconciliation. Anything older bloats the dataset
-- past Excel's 1,048,576 row sheet limit.
-- Used for: per-merchant outbound attribution, churn-aware planning,
--           merchant-level trajectory inputs to slotting.
-- Source: shipbobanalytics.database.windows.net
--
-- Grain fix (2026-07): each side is pre-aggregated to (Date, FC, UserId)
-- BEFORE the FULL OUTER JOIN. The old query joined the raw tables and then
-- SUMmed both sides in one GROUP BY — any day-key with multiple rows in one
-- table multiplied the other table's values (row fan-out). Verified against
-- fulfilled actuals: the old pull's Actual_D2C ran 1.7x (median) to 3x+ (p90)
-- above hist_outbound truth per merchant, and its D2C forecast ran ~2.5x above
-- the Forecast team's own numbers (e.g. Reformed 412550 @ LTN-1: Nov 2026 read
-- 1.93M vs 758K). Pre-aggregation removes the cross-table fan-out; if a
-- residual gap vs the Forecast team's pivot remains, the Upo table itself has
-- overlapping rows per key and needs a version/channel filter instead.
SELECT
    COALESCE(u.[Date], b.[Date])                            AS [Date],
    COALESCE(u.FulfillmentCenterId, b.FulfillmentCenterId)  AS [FC_Id],
    COALESCE(u.UserId, b.UserId)                            AS [UserID],
    b.Actual_B2B_Units                                      AS [Actual_B2B_Units],
    b.Forecasted_B2B_Units                                  AS [Forecasted_B2B_Units],
    u.Actual_D2C_Units                                      AS [Actual_D2C_Units],
    u.Forecasted_D2C_Units                                  AS [Forecasted_D2C_Units],
    COALESCE(b.Forecasted_B2B_Units, 0)
        + COALESCE(u.Forecasted_D2C_Units, 0)               AS [Total_Forecasted_Units],
    COALESCE(b.Actual_B2B_Units, 0)
        + COALESCE(u.Actual_D2C_Units, 0)                   AS [Total_Actual_Units]
FROM (
    SELECT
        CAST([Date] AS Date)  AS [Date],
        FulfillmentCenterId,
        UserId,
        SUM(quantity)         AS Actual_B2B_Units,
        SUM(quantity_avg)     AS Forecasted_B2B_Units
    FROM forecast_b2b
    WHERE CAST([Date] AS Date) >= CAST(DATEADD(DAY, -14,   GETDATE()) AS DATE)
      AND CAST([Date] AS Date) <  CAST(DATEADD(DAY, 14*13, GETDATE()) AS DATE)
    GROUP BY CAST([Date] AS Date), FulfillmentCenterId, UserId
) b
FULL OUTER JOIN (
    SELECT
        CAST([Date] AS Date)            AS [Date],
        FulfillmentCenterId,
        UserId,
        SUM(Units_B + Units_NB)         AS Actual_D2C_Units,
        SUM(B_units_est + NB_units_est) AS Forecasted_D2C_Units
    FROM dbo.Upo_Forecast_table
    WHERE CAST([Date] AS Date) >= CAST(DATEADD(DAY, -14,   GETDATE()) AS DATE)
      AND CAST([Date] AS Date) <  CAST(DATEADD(DAY, 14*13, GETDATE()) AS DATE)
    GROUP BY CAST([Date] AS Date), FulfillmentCenterId, UserId
) u
    ON  u.FulfillmentCenterId = b.FulfillmentCenterId
    AND u.[Date]              = b.[Date]
    AND u.UserId              = b.UserId
