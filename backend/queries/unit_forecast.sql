-- Unit Forecast: B2B + D2C forecasted units aggregated to FC × Date
-- Aggregated at FC level — dashboard only needs site-level velocity.
-- Filtered to future dates only to keep the payload small.
-- Source: shipbobanalytics.database.windows.net
--
-- Each source is pre-aggregated to FC × Date BEFORE the join.
-- Previous version joined on UserId then dropped it in GROUP BY — this caused
-- double-counting when a merchant existed in one table but not the other,
-- because the FULL OUTER JOIN emitted separate rows per UserId before aggregation.

WITH b2b_agg AS (
    SELECT
        FulfillmentCenterId,
        CAST(date AS Date)    AS [Date],
        SUM(quantity)         AS [Actual_B2B_Units],
        SUM(quantity_avg)     AS [Forecasted_B2B_Units]
    FROM forecast_b2b
    WHERE CAST(date AS Date) >= CAST(GETDATE() AS Date)
    GROUP BY FulfillmentCenterId, CAST(date AS Date)
),
d2c_agg AS (
    SELECT
        FulfillmentCenterId,
        CAST(Date AS Date)                  AS [Date],
        SUM(Units_B  + Units_NB)            AS [Actual_D2C_Units],
        SUM(B_units_est + NB_units_est)     AS [Forecasted_D2C_Units]
    FROM dbo.Upo_Forecast_table
    WHERE CAST(Date AS Date) >= CAST(GETDATE() AS Date)
    GROUP BY FulfillmentCenterId, CAST(Date AS Date)
)
SELECT
    COALESCE(b.[Date],  d.[Date])                           AS [Date],
    COALESCE(b.FulfillmentCenterId, d.FulfillmentCenterId)  AS [FC_Id],
    ISNULL(b.Actual_B2B_Units,     0)                       AS [Actual_B2B_Units],
    ISNULL(b.Forecasted_B2B_Units, 0)                       AS [Forecasted_B2B_Units],
    ISNULL(d.Actual_D2C_Units,     0)                       AS [Actual_D2C_Units],
    ISNULL(d.Forecasted_D2C_Units, 0)                       AS [Forecasted_D2C_Units],
    ISNULL(b.Forecasted_B2B_Units, 0)
        + ISNULL(d.Forecasted_D2C_Units, 0)                 AS [Total_Forecasted_Units],
    ISNULL(b.Actual_B2B_Units, 0)
        + ISNULL(d.Actual_D2C_Units, 0)                     AS [Total_Actual_Units]
FROM b2b_agg b
FULL OUTER JOIN d2c_agg d
    ON  d.FulfillmentCenterId = b.FulfillmentCenterId
    AND d.[Date]              = b.[Date]
