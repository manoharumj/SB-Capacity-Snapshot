-- Unit Forecast: B2B + D2C at Merchant × FC × Date level
-- Filtered to 2026-01-01 onward to keep dataset manageable.
-- Used for per-merchant forward-looking demand signals.
-- Source: shipbobanalytics.database.windows.net
SELECT
    CAST(COALESCE(u.Date, b.date) AS Date)                 AS [Date],
    COALESCE(u.FulfillmentCenterId, b.FulfillmentCenterId) AS [FC_Id],
    COALESCE(u.UserId, b.UserId)                           AS [UserID],
    SUM(b.quantity)                                        AS [Actual_B2B_Units],
    SUM(b.quantity_avg)                                    AS [Forecasted_B2B_Units],
    SUM(u.Units_B  + u.Units_NB)                           AS [Actual_D2C_Units],
    SUM(u.B_units_est + u.NB_units_est)                    AS [Forecasted_D2C_Units],
    SUM(b.quantity_avg)
        + SUM(u.B_units_est + u.NB_units_est)              AS [Total_Forecasted_Units],
    SUM(b.quantity)
        + SUM(u.Units_B + u.Units_NB)                      AS [Total_Actual_Units]
FROM forecast_b2b b
FULL OUTER JOIN dbo.Upo_Forecast_table u
    ON  u.FulfillmentCenterId = b.FulfillmentCenterId
    AND u.Date                = b.Date
    AND u.UserId              = b.UserId
WHERE CAST(COALESCE(u.Date, b.date) AS Date) >= '2026-01-01'
GROUP BY
    CAST(COALESCE(u.Date, b.date) AS Date),
    COALESCE(u.FulfillmentCenterId, b.FulfillmentCenterId),
    COALESCE(u.UserId, b.UserId)
