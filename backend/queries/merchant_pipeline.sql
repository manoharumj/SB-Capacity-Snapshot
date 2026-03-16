-- Merchant Pipeline: JIRA tickets + Salesforce opportunities → FC-assigned pipeline
-- Base logic from existing pipeline query, enhanced for dashboard integration.
--
-- Output: one row per (UserId, FC) for merchants with site access but no inventory yet.
--         Plus a UNION of unassigned pipeline (JIRA tickets without site access).
--
-- Joins:
--   #ticketdata        = JIRA Site Access Requests (demand profile + capability flags)
--   #siteaccess = UserFulfillmentCenter (actual FC assignment via ReceivingEnabled)
--   #currentactiveinventory = Fact_InventoryAmounts (exclude merchants already live)
--   #sfoppdata         = Salesforce opportunities (demand + stage)

SET NOCOUNT ON;

-- ─────────────────────────────────────────────────────────────────────────────
-- 1. JIRA ticket data — demand profile + capability flags
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#ticketdata') IS NOT NULL DROP TABLE #ticketdata;
CREATE TABLE #ticketdata WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT
    SiteAccessRequest_UserId                                               AS [UserId],
    CASE
        WHEN SiteAccessRequest_RegionFC IN ('West Region')                         THEN 'West Coast'
        WHEN SiteAccessRequest_RegionFC IN ('Netherlands','Poland')                 THEN 'Europe'
        WHEN SiteAccessRequest_RegionFC IN ('Midwest Region')                       THEN 'Midwest'
        WHEN SiteAccessRequest_RegionFC IN ('Northeast Region')                     THEN 'Northeast'
        WHEN SiteAccessRequest_RegionFC IN ('Southeast Region')                     THEN 'Southeast'
        WHEN SiteAccessRequest_RegionFC IN ('Southwest Region')                     THEN 'Southwest'
        WHEN SiteAccessRequest_RegionFC IN ('Canada','Toronto(CA)','Vancouver(CA)')  THEN 'Canada'
        ELSE SiteAccessRequest_RegionFC
    END                                                                    AS [Region],
    SUM(SiteAccessRequest_NumberOf_SKUs)                                    AS [ticket_SKUs],
    SUM(SiteAccessRequest_Expected_ordervolume)                             AS [ticket_SPM],
    SUM(SiteAccessRequest_TotalPallet)                                      AS [ticket_PEs],
    MIN(SiteAccessRequest_InventoryArrival)                                 AS [ticket_arrival_date],
    MAX(CASE
        WHEN currentStatus = 'Capacity Team Approver' THEN 'Capacity Team Approver'
        WHEN currentStatus = 'Regional Directors'      THEN 'Regional Directors'
        ELSE currentStatus
    END)                                                                    AS [ticket_status],
    MAX(CASE WHEN SiteAccessRequest_Hazmat = 'Yes'                 THEN 1 ELSE 0 END) AS [needs_hazmat],
    MAX(CASE WHEN SiteAccessRequest_TempControl IS NOT NULL        THEN 1 ELSE 0 END) AS [needs_tempControl],
    MAX(CASE WHEN [SiteAccessRequest_GFSI+] = 'Yes'               THEN 1 ELSE 0 END) AS [needs_gfsi],
    MAX(CASE WHEN SiteAccessRequest_ShippingDangerousGoods = 'Yes' THEN 1 ELSE 0 END) AS [needs_DG],
    COUNT(DISTINCT ticketid)                                                AS [ticket_count]
FROM sco.FACT_JiraSCOPSTickets
WHERE requestType = 'Site Access Requests'
      AND currentStatus NOT IN ('Canceled')
      AND SiteAccessRequest_UserId IS NOT NULL
      AND SiteAccessRequest_UserId NOT IN (12345, 12334)
GROUP BY
    SiteAccessRequest_UserId,
    CASE
        WHEN SiteAccessRequest_RegionFC IN ('West Region')                         THEN 'West Coast'
        WHEN SiteAccessRequest_RegionFC IN ('Netherlands','Poland')                 THEN 'Europe'
        WHEN SiteAccessRequest_RegionFC IN ('Midwest Region')                       THEN 'Midwest'
        WHEN SiteAccessRequest_RegionFC IN ('Northeast Region')                     THEN 'Northeast'
        WHEN SiteAccessRequest_RegionFC IN ('Southeast Region')                     THEN 'Southeast'
        WHEN SiteAccessRequest_RegionFC IN ('Southwest Region')                     THEN 'Southwest'
        WHEN SiteAccessRequest_RegionFC IN ('Canada','Toronto(CA)','Vancouver(CA)')  THEN 'Canada'
        ELSE SiteAccessRequest_RegionFC
    END;


-- ─────────────────────────────────────────────────────────────────────────────
-- 2. Site access data — actual FC assignment (last 120 days)
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#siteaccess') IS NOT NULL DROP TABLE #siteaccess;
CREATE TABLE #siteaccess WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT
    AccountUserId                                                           AS [UserId],
    ufc.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName            AS [SiteName],
    CASE
        WHEN fc.NearestAirport_Code_SequenceNumber IN ('PHX-3')             THEN 'Arizona'
        WHEN fc.NearestAirport_Code_SequenceNumber IN ('RNO-3','LAS-1')    THEN 'Nevada'
        ELSE fc.RegionName
    END                                                                     AS [Region],
    du.CompanyName,
    du.Email,
    du.AccountManager,
    CONVERT(DATE, ufc.ValidFrom)                                            AS [accessdate]
FROM Hist_ShipbobLive.dbo_UserFulfillmentCenter ufc
    JOIN dbo.DIM_User du
        ON du.UserId = ufc.AccountUserId
    JOIN dbo.DIM_FulfillmentCenter fc
        ON fc.FulfillmentCenterId = ufc.FulfillmentCenterId
WHERE DWIsCurrent = 1
      AND ufc.ReceivingEnabled = 1
      AND du.Active = 1
      AND fc.IsActive = 1
      AND fc.FulfillmentCenterTypeDesc IN ('SFN', 'Innovation Center')
      AND du.Email NOT LIKE ('%shipbob.com')
      AND userroleiD IN (1, 10, 11, 12)
      AND CONVERT(DATE, ufc.ValidFrom) >= GETDATE() - 365;


-- ─────────────────────────────────────────────────────────────────────────────
-- 3. Current active inventory — exclude merchants already live
--    MUST use same region mapping as #siteaccess (PHX-3→Arizona, RNO-3/LAS-1→Nevada)
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#currentactiveinventory') IS NOT NULL DROP TABLE #currentactiveinventory;
CREATE TABLE #currentactiveinventory WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT DISTINCT
    a.UserId,
    CASE
        WHEN fc.NearestAirport_Code_SequenceNumber IN ('PHX-3')            THEN 'Arizona'
        WHEN fc.NearestAirport_Code_SequenceNumber IN ('RNO-3','LAS-1')   THEN 'Nevada'
        ELSE fc.RegionName
    END AS [RegionName]
FROM dbo.Fact_InventoryAmounts a
    JOIN dbo.DIM_Shelf b
        ON a.ShelfID = b.ShelfId
    JOIN dbo.DIM_FulfillmentCenter fc
        ON fc.FulfillmentCenterId = a.FulfillmentCenterID
WHERE a.Deleted = 0
      AND b.Deleted = 0
      AND LEFT(b.binnumber, 6) NOT IN ('P-01-V','P-01-T','P-01-F','P-01-S','P-99-D',
                                        'Z-99-D','P-01-Y','P-02-F','P-02-A')
      AND b.BinTypeId IN (1, 2)
      AND a.ShelfID > 1
      AND fc.FulfillmentCenterTypeDesc IN ('SFN', 'Innovation Center');


-- ─────────────────────────────────────────────────────────────────────────────
-- 3b. Global inventory check — merchants with inventory ANYWHERE in the network
--     Used to tag "Existing Expansion" vs "New Merchant" (not for exclusion)
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#hasanyinventory') IS NOT NULL DROP TABLE #hasanyinventory;
CREATE TABLE #hasanyinventory WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT DISTINCT a.UserId
FROM dbo.Fact_InventoryAmounts a
    JOIN dbo.DIM_Shelf b ON a.ShelfID = b.ShelfId
WHERE a.Deleted = 0 AND b.Deleted = 0
      AND b.BinTypeId IN (1, 2) AND a.ShelfID > 1;


-- ─────────────────────────────────────────────────────────────────────────────
-- 4. Salesforce opportunity data — demand + stage
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#sfoppdata') IS NOT NULL DROP TABLE #sfoppdata;
CREATE TABLE #sfoppdata WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT
    UserId,
    Region,
    SUM(SKUCount)                                                           AS [sf_SKUs],
    SUM(ShipmentsPerMonth)                                                  AS [sf_SPM],
    SUM(NumberofPalletsSentinFirstWRO)                                      AS [sf_PEs],
    SUM(CAST(NumberofPalletsSentinFirstWRO AS FLOAT) * 60.0)                AS [sf_ExpectedCube],
    MIN(ExpectedInventoryArrivalDate)                                       AS [sf_arrival_date],
    MAX(StageName)                                                          AS [sf_stage],
    MAX(RecordType)                                                         AS [sf_record_type],
    COUNT(DISTINCT Name)                                                    AS [sf_opp_count],
    MAX(CAST(DangerousGoods AS INT))                                        AS [sf_DG],
    MAX(CAST(TemperatureControlled AS INT))                                  AS [sf_TempControl],
    MAX(CAST(B2B AS INT))                                                    AS [sf_B2B],
    MAX(CAST(Kitting AS INT))                                                AS [sf_Kitting]
FROM sco.FACT_SalesforcePallets
WHERE (
          (CloseDate >= CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
           OR ExpectedInventoryArrivalDate >= CONVERT(DATE, DATEADD(DAY, -120, GETDATE())))
          AND
          (CloseDate <= CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
           OR ExpectedInventoryArrivalDate <= CONVERT(DATE, DATEADD(DAY, +120, GETDATE())))
      )
      AND StageName NOT IN ('Closed Lost')
      AND RecordType NOT IN ('Contract', 'Freight')
      AND UserId IS NOT NULL
GROUP BY UserId, Region;


-- ─────────────────────────────────────────────────────────────────────────────
-- 5. FINAL OUTPUT
-- ─────────────────────────────────────────────────────────────────────────────

-- Part A: FC-assigned (has site access, no inventory yet)
SELECT
    a.UserId,
    a.FulfillmentCenterId,
    a.SiteName,
    a.Region,
    a.CompanyName,
    a.Email,
    a.AccountManager,
    a.accessdate,
    'FC Assigned'                                                           AS [assignment_type],
    CASE
        WHEN c.UserId IS NOT NULL AND e.UserId IS NOT NULL THEN 'Both'
        WHEN c.UserId IS NOT NULL                          THEN 'Ticket'
        WHEN e.UserId IS NOT NULL                          THEN 'SF'
        ELSE 'Access Only'
    END                                                                     AS [input_source],
    COALESCE(c.ticket_SKUs,    e.sf_SKUs,    0)                             AS [SKUs],
    COALESCE(c.ticket_SPM,     e.sf_SPM,     0)                             AS [SPM],
    COALESCE(c.ticket_PEs,     e.sf_PEs,     0)                             AS [PEs],
    COALESCE(c.ticket_PEs,     e.sf_PEs,     0) * 60                        AS [EstimatedCube],
    COALESCE(c.ticket_arrival_date, e.sf_arrival_date)                      AS [expected_arrival],
    COALESCE(e.sf_stage, c.ticket_status)                                   AS [stage],
    e.sf_record_type                                                        AS [sf_record_type],
    CASE WHEN COALESCE(c.needs_hazmat, 0) = 1       OR COALESCE(e.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_hazmat],
    CASE WHEN COALESCE(c.needs_tempControl, 0) = 1  OR COALESCE(e.sf_TempControl, 0) = 1 THEN 1 ELSE 0 END AS [needs_tempControl],
    CASE WHEN COALESCE(c.needs_gfsi, 0) = 1                                               THEN 1 ELSE 0 END AS [needs_gfsi],
    CASE WHEN COALESCE(c.needs_DG, 0) = 1           OR COALESCE(e.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_DG],
    COALESCE(e.sf_B2B, 0)                                                   AS [is_B2B],
    COALESCE(c.ticket_count, 0)                                             AS [ticket_count],
    COALESCE(e.sf_opp_count, 0)                                             AS [sf_opp_count],
    CASE WHEN DATEDIFF(DAY, a.accessdate, GETDATE()) <= 120 THEN 'Active'
         ELSE 'Stale'
    END                                                                     AS [access_age_bucket],
    CASE WHEN inv_any.UserId IS NOT NULL THEN 'Existing Expansion'
         ELSE 'New Merchant'
    END                                                                     AS [merchant_type]
FROM #siteaccess a
    LEFT JOIN #ticketdata c
        ON a.UserId = c.UserId AND a.Region = c.Region
    LEFT JOIN #sfoppdata e
        ON e.UserId = a.UserId AND e.Region = a.Region
    LEFT JOIN #currentactiveinventory d
        ON d.UserId = a.UserId AND d.RegionName = a.Region
    LEFT JOIN #hasanyinventory inv_any
        ON inv_any.UserId = a.UserId
WHERE d.UserId IS NULL

UNION ALL

-- Part B: Unassigned pipeline (JIRA tickets without site access, no inventory)
SELECT
    c.UserId,
    0                                                                       AS [FulfillmentCenterId],
    NULL                                                                    AS [SiteName],
    c.Region,
    du.CompanyName,
    du.Email,
    du.AccountManager,
    NULL                                                                    AS [accessdate],
    'Region Only'                                                           AS [assignment_type],
    CASE
        WHEN e2.UserId IS NOT NULL THEN 'Both'
        ELSE 'Ticket'
    END                                                                     AS [input_source],
    COALESCE(c.ticket_SKUs,    e2.sf_SKUs,    0)                            AS [SKUs],
    COALESCE(c.ticket_SPM,     e2.sf_SPM,     0)                            AS [SPM],
    COALESCE(c.ticket_PEs,     e2.sf_PEs,     0)                            AS [PEs],
    COALESCE(c.ticket_PEs,     e2.sf_PEs,     0) * 60                       AS [EstimatedCube],
    COALESCE(c.ticket_arrival_date, e2.sf_arrival_date)                     AS [expected_arrival],
    COALESCE(e2.sf_stage, c.ticket_status)                                  AS [stage],
    e2.sf_record_type                                                       AS [sf_record_type],
    CASE WHEN COALESCE(c.needs_hazmat, 0) = 1       OR COALESCE(e2.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_hazmat],
    CASE WHEN COALESCE(c.needs_tempControl, 0) = 1  OR COALESCE(e2.sf_TempControl, 0) = 1 THEN 1 ELSE 0 END AS [needs_tempControl],
    CASE WHEN COALESCE(c.needs_gfsi, 0) = 1                                                THEN 1 ELSE 0 END AS [needs_gfsi],
    CASE WHEN COALESCE(c.needs_DG, 0) = 1           OR COALESCE(e2.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_DG],
    COALESCE(e2.sf_B2B, 0)                                                  AS [is_B2B],
    COALESCE(c.ticket_count, 0)                                             AS [ticket_count],
    COALESCE(e2.sf_opp_count, 0)                                            AS [sf_opp_count],
    'No Access'                                                             AS [access_age_bucket],
    CASE WHEN inv_any2.UserId IS NOT NULL THEN 'Existing Expansion'
         ELSE 'New Merchant'
    END                                                                     AS [merchant_type]
FROM #ticketdata c
    JOIN dbo.DIM_User du ON du.UserId = c.UserId
    LEFT JOIN #siteaccess a2
        ON a2.UserId = c.UserId AND a2.Region = c.Region
    LEFT JOIN #sfoppdata e2
        ON e2.UserId = c.UserId AND e2.Region = c.Region
    LEFT JOIN #currentactiveinventory d2
        ON d2.UserId = c.UserId AND d2.RegionName = c.Region
    LEFT JOIN #hasanyinventory inv_any2
        ON inv_any2.UserId = c.UserId
WHERE a2.UserId IS NULL
      AND d2.UserId IS NULL
      AND c.Region IS NOT NULL

UNION ALL

-- Part C: SF-only pipeline (no site access, no JIRA ticket, including UserId=0)
-- These are Salesforce opportunities that don't appear in Part A or Part B
SELECT
    e3.UserId,
    COALESCE(sfp.FulfillmentCenterId, 0)                                    AS [FulfillmentCenterId],
    CASE WHEN sfp.FulfillmentCenterId > 0
         THEN fc3.NearestAirport_Code_SequenceNumber + ' ' + fc3.CenterName
         ELSE NULL
    END                                                                     AS [SiteName],
    COALESCE(e3.Region, 
        CASE WHEN sfp.FulfillmentCenterId > 0 THEN fc3.RegionName ELSE NULL END
    )                                                                       AS [Region],
    COALESCE(du3.CompanyName, sfp.CompanyName, 'Unknown')                   AS [CompanyName],
    du3.Email,
    du3.AccountManager,
    NULL                                                                    AS [accessdate],
    CASE WHEN sfp.FulfillmentCenterId > 0 THEN 'SF FC Assigned'
         WHEN e3.Region IS NOT NULL       THEN 'SF Region Only'
         ELSE 'SF Unassigned'
    END                                                                     AS [assignment_type],
    'SF'                                                                    AS [input_source],
    e3.sf_SKUs                                                              AS [SKUs],
    e3.sf_SPM                                                               AS [SPM],
    e3.sf_PEs                                                               AS [PEs],
    e3.sf_ExpectedCube                                                      AS [EstimatedCube],
    e3.sf_arrival_date                                                      AS [expected_arrival],
    e3.sf_stage                                                             AS [stage],
    e3.sf_record_type                                                       AS [sf_record_type],
    COALESCE(e3.sf_DG, 0)                                                   AS [needs_hazmat],
    COALESCE(e3.sf_TempControl, 0)                                          AS [needs_tempControl],
    0                                                                       AS [needs_gfsi],
    COALESCE(e3.sf_DG, 0)                                                   AS [needs_DG],
    COALESCE(e3.sf_B2B, 0)                                                  AS [is_B2B],
    0                                                                       AS [ticket_count],
    e3.sf_opp_count                                                         AS [sf_opp_count],
    'No Access'                                                             AS [access_age_bucket],
    CASE WHEN inv_any3.UserId IS NOT NULL THEN 'Existing Expansion'
         ELSE 'New Merchant'
    END                                                                     AS [merchant_type]
FROM #sfoppdata e3
    -- Get the best FC info from the raw SF table (sfoppdata is aggregated, doesn't carry FC)
    LEFT JOIN (
        SELECT UserId, Region, FulfillmentCenterId, CompanyName,
               ROW_NUMBER() OVER (PARTITION BY UserId, Region ORDER BY CloseDate DESC) AS rn
        FROM sco.FACT_SalesforcePallets
        WHERE StageName NOT IN ('Closed Lost')
              AND RecordType NOT IN ('Contract', 'Freight')
              AND (CloseDate >= CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
                   OR ExpectedInventoryArrivalDate >= CONVERT(DATE, DATEADD(DAY, -120, GETDATE())))
    ) sfp ON sfp.UserId = e3.UserId AND sfp.Region = e3.Region AND sfp.rn = 1
    LEFT JOIN dbo.DIM_FulfillmentCenter fc3
        ON fc3.FulfillmentCenterId = sfp.FulfillmentCenterId
    LEFT JOIN dbo.DIM_User du3
        ON du3.UserId = e3.UserId
    LEFT JOIN #hasanyinventory inv_any3
        ON inv_any3.UserId = e3.UserId
    -- Exclude anyone already in Part A (has site access)
    LEFT JOIN #siteaccess a3
        ON a3.UserId = e3.UserId AND a3.Region = e3.Region
    -- Exclude anyone already in Part B (has JIRA ticket)
    LEFT JOIN #ticketdata c3
        ON c3.UserId = e3.UserId AND c3.Region = e3.Region
    -- Exclude anyone with active inventory
    LEFT JOIN #currentactiveinventory d3
        ON d3.UserId = e3.UserId AND d3.RegionName = e3.Region
WHERE a3.UserId IS NULL       -- not in site access
      AND c3.UserId IS NULL   -- not in JIRA tickets
      AND d3.UserId IS NULL   -- not already live
      AND e3.UserId <> 0      -- UserId=0 handled in Part D

UNION ALL

-- Part D: SF opportunities with UserId = 0 (not yet created in ShipBob)
-- These are separate because they can't join to site access, JIRA, or inventory tables.
-- We read directly from the SF source table (not the aggregated #sfoppdata).
SELECT
    0                                                                       AS [UserId],
    COALESCE(p.FulfillmentCenterId, 0)                                      AS [FulfillmentCenterId],
    CASE WHEN p.FulfillmentCenterId > 0
         THEN fc4.NearestAirport_Code_SequenceNumber + ' ' + fc4.CenterName
         ELSE NULL
    END                                                                     AS [SiteName],
    COALESCE(p.Region,
        CASE WHEN p.FulfillmentCenterId > 0 THEN fc4.RegionName ELSE NULL END
    )                                                                       AS [Region],
    p.CompanyName,
    NULL                                                                    AS [Email],
    p.AEName                                                                AS [AccountManager],
    NULL                                                                    AS [accessdate],
    CASE WHEN p.FulfillmentCenterId > 0 THEN 'SF FC Assigned'
         WHEN p.Region IS NOT NULL       THEN 'SF Region Only'
         ELSE 'SF Unassigned'
    END                                                                     AS [assignment_type],
    'SF (no UserID)'                                                        AS [input_source],
    0                                                                       AS [SKUs],
    0                                                                       AS [SPM],
    p.NumberofPalletsSentinFirstWRO                                         AS [PEs],
    CAST(p.NumberofPalletsSentinFirstWRO AS FLOAT) * 60.0                   AS [EstimatedCube],
    p.ExpectedInventoryArrivalDate                                          AS [expected_arrival],
    p.StageName                                                             AS [stage],
    p.RecordType                                                            AS [sf_record_type],
    CAST(p.DangerousGoods AS INT)                                           AS [needs_hazmat],
    CAST(p.TemperatureControlled AS INT)                                    AS [needs_tempControl],
    0                                                                       AS [needs_gfsi],
    CAST(p.DangerousGoods AS INT)                                           AS [needs_DG],
    CAST(p.B2B AS INT)                                                      AS [is_B2B],
    0                                                                       AS [ticket_count],
    1                                                                       AS [sf_opp_count],
    'No Access'                                                             AS [access_age_bucket],
    'New Merchant'                                                          AS [merchant_type]
FROM sco.FACT_SalesforcePallets p
    LEFT JOIN dbo.DIM_FulfillmentCenter fc4
        ON fc4.FulfillmentCenterId = p.FulfillmentCenterId
WHERE p.UserId = 0
      AND p.StageName NOT IN ('Closed Lost')
      AND p.RecordType NOT IN ('Contract', 'Freight')
      AND (
          (p.CloseDate >= CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
           OR p.ExpectedInventoryArrivalDate >= CONVERT(DATE, DATEADD(DAY, -120, GETDATE())))
          AND
          (p.CloseDate <= CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
           OR p.ExpectedInventoryArrivalDate <= CONVERT(DATE, DATEADD(DAY, +120, GETDATE())))
      )
ORDER BY assignment_type, Region, EstimatedCube DESC;