-- Merchant Pipeline: JIRA tickets + Salesforce opportunities → FC-assigned pipeline
-- Base logic from existing pipeline query, enhanced for dashboard integration.
--
-- Output: one row per (UserId, FC) for merchants with site access but no inventory yet.
--         Plus a UNION of unassigned pipeline (JIRA tickets without site access).
--
-- Joins:
--   #ticketdata        = JIRA Site Access Requests (demand profile + capability flags)
--   #siteaccess        = UserFulfillmentCenter (actual FC assignment via ReceivingEnabled)
--   #liveAtSite  / #liveInRegion = Fact_InventoryAmounts (exclude merchants already live)
--   #sfoppdata         = Salesforce opportunities (demand + stage, from raw SF tables)

SET NOCOUNT ON;

-- ─────────────────────────────────────────────────────────────────────────────
-- 1. JIRA ticket data — demand profile + capability flags (raw ticket level)
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#ticketdata') IS NOT NULL DROP TABLE #ticketdata;
CREATE TABLE #ticketdata WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT
    TRY_CAST(SiteAccessRequest_UserId AS BIGINT)                           AS [UserId],
    -- TRY_CAST guard: SiteAccessRequest_RegionFC may be stored as FLOAT in Synapse
    -- (CTAS type inference can infer FLOAT for mostly-NULL columns). Comparing a FLOAT
    -- column to string literals ('West Region') triggers implicit VARCHAR→FLOAT and error 8114.
    CASE
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('West Region')                         THEN 'West Coast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Netherlands','Poland')                 THEN 'Europe'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Midwest Region')                       THEN 'Midwest'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Northeast Region')                     THEN 'Northeast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Southeast Region')                     THEN 'Southeast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Southwest Region')                     THEN 'Southwest'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Canada','Toronto(CA)','Vancouver(CA)')  THEN 'Canada'
        ELSE TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200))
    END                                                                     AS [Region],
    -- TRY_CAST guards: JIRA custom fields in sco.FACT_JiraSCOPSTickets are
    -- stored as VARCHAR. In Synapse, SUM(VARCHAR) raises 8114 (varchar→float).
    SUM(TRY_CAST(SiteAccessRequest_NumberOf_SKUs AS FLOAT))                 AS [ticket_SKUs],
    -- D2C and B2B SPM kept separate; ticket_SPM = total
    SUM(COALESCE(TRY_CAST(SiteAccessRequest_Expected_ordervolume AS FLOAT), 0)) AS [ticket_D2C_SPM],
    SUM(COALESCE(TRY_CAST(SiteAccessRequest_Number_B2BOrders AS FLOAT), 0)) AS [ticket_B2B_SPM],
    SUM(COALESCE(TRY_CAST(SiteAccessRequest_Expected_ordervolume AS FLOAT), 0)
      + COALESCE(TRY_CAST(SiteAccessRequest_Number_B2BOrders AS FLOAT), 0)) AS [ticket_SPM],
    SUM(TRY_CAST(SiteAccessRequest_TotalPallet AS FLOAT))                   AS [ticket_PEs],
    -- Use TRY_CONVERT to force DATE type so COALESCE with DATE sf_arrival_date doesn't
    -- cause an implicit VARCHAR→DATE cast that may fail in Synapse Dedicated.
    TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival))             AS [ticket_arrival_date],
    MIN(created)                                                            AS [ticket_created_date],
    MAX(CASE
        WHEN TRY_CAST(currentStatus AS NVARCHAR(200)) = 'Capacity Team Approver' THEN 'Capacity Team Approver'
        WHEN TRY_CAST(currentStatus AS NVARCHAR(200)) = 'Regional Directors'     THEN 'Regional Directors'
        ELSE TRY_CAST(currentStatus AS NVARCHAR(200))
    END)                                                                    AS [ticket_status],
    -- Capability flags — JIRA Yes/No fields may be stored as FLOAT (1.0/0.0) or
    -- VARCHAR ('Yes'/'No') in Synapse. Wrap with TRY_CAST to NVARCHAR so the
    -- string comparison never triggers implicit VARCHAR→FLOAT coercion (error 8114).
    MAX(CASE WHEN TRY_CAST(SiteAccessRequest_Hazmat AS NVARCHAR(200))
                       IN ('Yes', '1', '1.0', 'True', 'TRUE') THEN 1 ELSE 0 END) AS [needs_hazmat],
    MAX(CASE WHEN SiteAccessRequest_TempControl IS NOT NULL        THEN 1 ELSE 0 END) AS [needs_tempControl],
    MAX(CASE WHEN TRY_CAST([SiteAccessRequest_GFSI+] AS NVARCHAR(200))
                       IN ('Yes', '1', '1.0', 'True', 'TRUE') THEN 1 ELSE 0 END) AS [needs_gfsi],
    MAX(CASE WHEN TRY_CAST(SiteAccessRequest_ShippingDangerousGoods AS NVARCHAR(200))
                       IN ('Yes', '1', '1.0', 'True', 'TRUE') THEN 1 ELSE 0 END) AS [needs_DG],
    -- Additional demand & context fields
    SUM(COALESCE(TRY_CAST(SiteAccessRequest_UnitsB2CShipment AS FLOAT), 0)) AS [ticket_UPO],
    MAX(CASE WHEN SiteAccessRequest_KittingOrders IS NOT NULL
              AND TRY_CAST(SiteAccessRequest_KittingOrders AS NVARCHAR(200)) NOT IN ('No', 'no', '0', '0.0', '')
             THEN 1 ELSE 0 END) AS [ticket_kitting],
    MAX(CASE WHEN TRY_CAST(SiteAccessRequest_Need_more_storage AS NVARCHAR(200))
                       IN ('Yes', 'TRUE', '1', '1.0', 'True') THEN 1 ELSE 0 END) AS [needs_extra_storage],
    -- TRY_CAST INSIDE MAX: these JIRA columns may be BIT or FLOAT in Synapse.
    -- MAX(BIT) is invalid (error 8117); MAX(FLOAT) produces wrong type for UNION.
    -- Placing TRY_CAST inside MAX casts each row value before aggregation.
    MAX(TRY_CAST(SiteAccessRequest_FcFeatures       AS NVARCHAR(500)))       AS [ticket_fc_features],
    MAX(TRY_CAST(SiteAccessRequest_TypeOfDeliveries AS NVARCHAR(500)))       AS [ticket_inbound_type],
    MAX(TRY_CAST(SiteAccessRequest_B2BOrders_Destination AS NVARCHAR(500)))  AS [ticket_b2b_destination],
    COUNT(DISTINCT ticketid)                                                 AS [ticket_count],
    STRING_AGG(CAST(ticketid AS NVARCHAR(50)), ',')                          AS [ticket_ids],
    -- Freshness: use arrival date if present, fall back to ticket creation date.
    -- TRY_CONVERT guards: InventoryArrival/created may be VARCHAR or FLOAT in Synapse;
    -- TRY_CONVERT(DATE,...) returns NULL for non-parseable values instead of raising.
    CASE
        WHEN TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival)) IS NOT NULL
             AND TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival)) < CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
             THEN 'Stale'
        WHEN TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival)) IS NOT NULL
             AND TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival)) > CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
             THEN 'Future'
        WHEN TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival)) IS NOT NULL
             THEN 'Active'
        -- No arrival date: fall back to ticket creation age
        WHEN TRY_CONVERT(DATE, MIN(created)) < CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
             THEN 'Stale'
        ELSE 'Active'
    END                                                                      AS [ticket_freshness]
FROM sco.FACT_JiraSCOPSTickets
-- TRY_CAST guards in WHERE: if requestType or currentStatus are stored as FLOAT in Synapse
-- (CTAS type inference quirk), comparing the column to string literals would force
-- implicit conversion of the literal to FLOAT, raising error 8114. TRY_CAST to NVARCHAR
-- forces string comparison regardless of the stored column type.
WHERE TRY_CAST(requestType AS NVARCHAR(200)) = 'Site Access Requests'
      AND TRY_CAST(currentStatus AS NVARCHAR(200)) NOT IN ('Canceled')
      AND SiteAccessRequest_UserId IS NOT NULL
      AND TRY_CAST(SiteAccessRequest_UserId AS BIGINT) IS NOT NULL
      AND SiteAccessRequest_UserId NOT IN ('12345', '12334')
GROUP BY
    TRY_CAST(SiteAccessRequest_UserId AS BIGINT),
    CASE
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('West Region')                         THEN 'West Coast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Netherlands','Poland')                 THEN 'Europe'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Midwest Region')                       THEN 'Midwest'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Northeast Region')                     THEN 'Northeast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Southeast Region')                     THEN 'Southeast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Southwest Region')                     THEN 'Southwest'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Canada','Toronto(CA)','Vancouver(CA)')  THEN 'Canada'
        ELSE TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200))
    END;


-- ─────────────────────────────────────────────────────────────────────────────
-- 2. Site access data — actual FC assignment (last 120 days)
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#siteaccess') IS NOT NULL DROP TABLE #siteaccess;
CREATE TABLE #siteaccess WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

-- Deduplicate to one row per (UserId, FulfillmentCenterId): a merchant can have
-- multiple roles (roleId 1, 10, 11, 12) or repeated access grants at the same FC
-- within the 365-day window, producing multiple rows for the same (user, site) pair.
-- Keep the most recent access grant (MAX ValidFrom) to eliminate Part A fan-out.
SELECT
    UserId,
    FulfillmentCenterId,
    SiteName,
    Region,
    CompanyName,
    Email,
    AccountManager,
    accessdate
FROM (
    SELECT
        AccountUserId                                                       AS [UserId],
        ufc.FulfillmentCenterId,
        fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName        AS [SiteName],
        CASE
            WHEN fc.NearestAirport_Code_SequenceNumber IN ('PHX-3')         THEN 'Arizona'
            WHEN fc.NearestAirport_Code_SequenceNumber IN ('RNO-3','LAS-1') THEN 'Nevada'
            ELSE fc.RegionName
        END                                                                 AS [Region],
        du.CompanyName,
        du.Email,
        du.AccountManager,
        CONVERT(DATE, ufc.ValidFrom)                                        AS [accessdate],
        ROW_NUMBER() OVER (
            PARTITION BY AccountUserId, ufc.FulfillmentCenterId
            ORDER BY ufc.ValidFrom DESC
        )                                                                   AS _rn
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
          AND CONVERT(DATE, ufc.ValidFrom) >= GETDATE() - 365
) _sa
WHERE _rn = 1;


-- ─────────────────────────────────────────────────────────────────────────────
-- 3. Current active inventory — two granularities:
--    #liveAtSite  : (UserId, FulfillmentCenterId) — exact FC level.
--                   Used in Part A to exclude only the specific FC where the
--                   merchant already has stock. A merchant live at DFW-14 is
--                   still valid pipeline for DFW-15.
--    #liveInRegion: (UserId, RegionName) — region level.
--                   Used in Parts B/C where no specific FC is assigned yet;
--                   exclude merchants who are already live anywhere in that region.
--
-- SOURCE: Fact_InventoryDailySnapshot, NOT Fact_InventoryAmounts (2026-11-25).
--
-- Fact_InventoryAmounts is a LIVE table with no date column and no load marker.
-- When this query ran while that table was mid-reload, #liveAtSite came back
-- substantially empty, `WHERE d.UserId IS NULL` passed nearly everything, and
-- merchants who have held stock for YEARS were emitted as fresh pipeline. It
-- fails silently: no error, no row-count anomaly, and the SQL reads correctly.
--
-- Measured on the 2026-11-25 10:00 build: the sheet carried 3,943 FC-assigned
-- pairs / 66,645.8 PE. The IDENTICAL query two hours later returned 1,994 pairs
-- / 27,137.3 PE, with only 5 genuinely new. 1,954 pairs and ~39,500 PE of
-- already-landed commitment had entered the sheet as demand -- AMOS SWEETS at
-- ONT-17 (live two years, expected_arrival 2024-09-23), Tuft & Paw at EWR-9
-- holding 1,013 locations against a 1,342 PE "incoming", Tin Can at ONT-1
-- showing a 2,000 PE planned arrival on top of its own forecast row, which is
-- the report that started this. Slotting, planning and the alert lists all read
-- this sheet, so every one of them saw phantom committed cube that day.
--
-- It also silently corrupts #access_fc_count below, which counts the merchant's
-- NOT-YET-LIVE FCs: an under-populated exclusion inflates the divisor and
-- UNDER-allocates each site's share (Our Place split 666.7 x 3 in that build
-- against a correct 1,000 x 2).
--
-- The daily snapshot is written once per completed day and is what
-- user_breakdown.sql already reads, so this also makes "live" mean ONE thing
-- across the codebase instead of two. The 7-day window is deliberate: a single
-- bad snapshot day cannot empty the exclusion, and a merchant who held stock
-- any day this week is live today. UserId comes from fact_item -- the snapshot
-- carries InventoryId, not UserId.
--
-- TRADE-OFF, accepted: up to a day of lag, so a merchant receiving their very
-- first unit this morning stays in the pipeline sheet until tomorrow. That is
-- the safe direction of error -- one day of a genuinely-new row outranks 1,954
-- landed commitments reappearing as demand.
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#liveraw') IS NOT NULL DROP TABLE #liveraw;
CREATE TABLE #liveraw WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

SELECT DISTINCT
    fi.UserId                                                               AS [UserId],
    b.FulfillmentCenterId                                                   AS [FulfillmentCenterId],
    CASE
        WHEN fc.NearestAirport_Code_SequenceNumber IN ('PHX-3')            THEN 'Arizona'
        WHEN fc.NearestAirport_Code_SequenceNumber IN ('RNO-3','LAS-1')   THEN 'Nevada'
        ELSE fc.RegionName
    END                                                                     AS [RegionName]
FROM dbo.Fact_InventoryDailySnapshot fis
    JOIN dbo.DIM_Shelf b
        ON b.ShelfId = fis.ShelfId
    JOIN dbo.fact_item fi
        ON fi.InventoryId = fis.InventoryId
    JOIN dbo.DIM_FulfillmentCenter fc
        ON fc.FulfillmentCenterId = b.FulfillmentCenterId
WHERE fis.SnapshotDate >= CAST(DATEADD(DAY, -7, GETDATE()) AS DATE)
      AND fis.SnapshotDate <  CAST(GETDATE() AS DATE)
      AND fis.Quantity > 0
      AND b.Deleted = 0
      AND LEFT(b.binnumber, 6) NOT IN ('P-01-V','P-01-T','P-01-F','P-01-S','P-99-D',
                                        'Z-99-D','P-01-Y','P-02-F','P-02-A')
      AND b.BinTypeId IN (1, 2)
      AND fis.ShelfId > 1
      AND fc.IsTestFulfillmentCenter = 0
      AND fc.FulfillmentCenterTypeDesc IN ('SFN', 'Innovation Center');

IF OBJECT_ID('tempdb.dbo.#liveAtSite') IS NOT NULL DROP TABLE #liveAtSite;
CREATE TABLE #liveAtSite WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT DISTINCT UserId, FulfillmentCenterId FROM #liveraw;

IF OBJECT_ID('tempdb.dbo.#liveInRegion') IS NOT NULL DROP TABLE #liveInRegion;
CREATE TABLE #liveInRegion WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT DISTINCT UserId, RegionName FROM #liveraw;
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
-- 3c. Active receiving sites per region (from 2025 onwards, receivingEnabled = 1)
--     Used to expand JIRA region-only tickets (Part B) to specific candidate sites.
--     One row per FC — the isHeroSite flag is 1 when a site is marked primary for
--     that merchant relationship (useful for ranking candidates later).
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#active_sites_by_region') IS NOT NULL DROP TABLE #active_sites_by_region;
CREATE TABLE #active_sites_by_region WITH (HEAP, DISTRIBUTION=HASH(FulfillmentCenterId)) AS

SELECT
    fc.RegionName                                                           AS [Region],
    ufc.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName            AS [SiteName],
    -- MAX(BIT) is invalid in Synapse (error 8117). TRY_CAST is not applied before the
    -- aggregation in the query plan. Use CASE to produce INT (0/1) before MAX sees it.
    MAX(CASE WHEN ufc.isHeroSite = 1 THEN 1 ELSE 0 END)                    AS [isHeroSite],
    COUNT(DISTINCT ufc.AccountUserId)                                       AS [active_merchant_count],
    MAX(CONVERT(DATE, ufc.ValidFrom))                                       AS [latest_access_grant]
FROM Hist_ShipbobLive.dbo_UserFulfillmentCenter ufc
    LEFT JOIN dbo.DIM_FulfillmentCenter fc
        ON ufc.FulfillmentCenterId = fc.FulfillmentCenterId
    JOIN dbo.DIM_User du
        ON du.UserId = ufc.AccountUserId
WHERE CONVERT(DATE, ufc.ValidFrom) >= '2025-01-01'
  AND ufc.DWIsCurrent = 1
  AND ufc.ReceivingEnabled = 1
  AND du.Active = 1
  AND fc.FulfillmentCenterTypeDesc IN ('SFN', 'Innovation Center')
  AND fc.IsActive = 1
GROUP BY
    fc.RegionName,
    ufc.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName;


-- ─────────────────────────────────────────────────────────────────────────────
-- 4. Salesforce opportunity data — sourced from raw SF tables
--    PE fix (v3): pallets = MAX(NumberofPalletsSentinFirstWRO, PalletsonHand).
--    First-WRO alone sizes the first truck, not the merchant (DIV Brands: 150
--    first-WRO vs 1,500 on hand — 10× under); on-hand alone misses merchants
--    where only the WRO field is populated. Max covers both.
--    Extra fields: IMName, AEName, SFNCapabilities, peak data, IPPBilling, Probability.
-- ─────────────────────────────────────────────────────────────────────────────
IF OBJECT_ID('tempdb.dbo.#sfoppdata') IS NOT NULL DROP TABLE #sfoppdata;
CREATE TABLE #sfoppdata WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS

WITH sf_raw AS (
    SELECT
        TRY_CAST(o.Shipbob_User_ID__c AS BIGINT)                            AS [UserId],
        o.AccountId,
        a.Name                                                              AS [CompanyName],
        o.Name                                                              AS [OppName],
        o.StageName,
        o.Opportunity_Record_Type_Name__c                                   AS [RecordType],
        o.ForecastCategoryName                                              AS [ForecastCategoryName],
        -- FC / region from SF
        o.Fulfillment_Center_s__c                                           AS [FulfillmentCenterName],
        o.Current_Fulfillment_Center_s__c                                   AS [CurrentFCName],
        -- Normalize SF region labels to match #ticketdata conventions so that the
        -- Part C exclusion join (c3.Region = e3.Region) correctly deduplicates
        -- merchants who have both a JIRA ticket and an SF opp for the same region
        -- stored with different label variants (e.g. SF 'West' vs JIRA 'West Coast').
        -- CRITICAL: Part A's SF join is UserId AND Region — SF's spaced spellings
        -- ('North East'/'South East'/'South West') can never equal the access-side
        -- labels ('Northeast'/'Southeast'/'Southwest'), which silently dropped ALL
        -- SF opp data for FC-assigned merchants in those regions (found via DIV
        -- Brands @ EWR-9, 2026-07-15).
        --
        -- MULTI-SELECT SPLIT (2026-09-28 — closes the residual gap this comment
        -- used to just document). Region_s__c is a multi-select picklist, so a
        -- merchant heading to several regions arrives as 'North East;South
        -- East;West Coast'. That whole string never matched any CASE branch, fell
        -- through the ELSE intact, and became an unroutable pseudo-region — 317
        -- rows / 18,458 PE of demand that existed in the Occ tab but could not be
        -- attributed to any site, so it vanished from every site summary (Kudos
        -- 2,500 PE, AG1 1,214, Her Fantasy Box 1,000, Drink LMNT 1,000 …).
        --
        -- Now STRING_SPLIT fans each opportunity into one row per named region
        -- and the CASE normalises each token individually, so the outer
        -- GROUP BY UserId, Region aggregates them like any single-region row.
        -- The demand columns are divided by RegionSplitCount in the outer SELECT,
        -- so the TOTAL is preserved and merely spread across the named regions
        -- (user directive 2026-09-28: a multi-region opp means the merchant is
        -- going to all of them, so allocate rather than duplicate).
        --
        -- OUTER (not CROSS) APPLY is deliberate: STRING_SPLIT('' , ';') yields a
        -- single empty row which the non-empty filter removes, so CROSS APPLY
        -- would silently DELETE every opportunity with a blank region. OUTER
        -- APPLY keeps them with RegionToken = NULL, which the ELSE maps to NULL
        -- exactly as before. Single-region rows are untouched: no semicolon means
        -- RegionSplitCount = 1 and STRING_SPLIT returns one row.
        CASE
            WHEN rt.RegionToken IN ('West Region','West')                          THEN 'West Coast'
            WHEN rt.RegionToken IN ('Netherlands','Poland')                        THEN 'Europe'
            WHEN rt.RegionToken IN ('Midwest Region')                              THEN 'Midwest'
            WHEN rt.RegionToken IN ('Northeast Region','North East')               THEN 'Northeast'
            WHEN rt.RegionToken IN ('Southeast Region','South East')               THEN 'Southeast'
            WHEN rt.RegionToken IN ('Southwest Region','South West')               THEN 'Southwest'
            WHEN rt.RegionToken IN ('Canada','Toronto(CA)','Vancouver(CA)')        THEN 'Canada'
            ELSE rt.RegionToken
        END                                                                 AS [Region],
        -- Even allocation denominator. Counts semicolons rather than re-splitting
        -- so it is a plain deterministic scalar (Synapse-safe, no correlated
        -- subquery or window function needed) and matches the row count
        -- STRING_SPLIT emits for well-formed strings. A malformed 'A;;B' would
        -- under-allocate by one share — conservative, which is the right
        -- direction for a capacity forecast.
        CASE
            WHEN COALESCE(TRY_CAST(o.Region_s__c AS NVARCHAR(400)), '') = '' THEN 1
            ELSE LEN(TRY_CAST(o.Region_s__c AS NVARCHAR(400)))
                 - LEN(REPLACE(TRY_CAST(o.Region_s__c AS NVARCHAR(400)), ';', '')) + 1
        END                                                                 AS [RegionSplitCount],
        -- Demand
        -- TRY_CAST guards: SF tables store numeric picklist fields as NVARCHAR.
        -- Without it, NULLIF / SUM / * arithmetic throw 8114 (varchar→float).
        COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0)              AS [SKUs],
        COALESCE(TRY_CAST(o.Shipments_Per_Month__c AS FLOAT), 0)           AS [SPM],
        -- PE fix (v3): pallets = MAX(first-WRO pallets, pallets-on-hand), then
        -- max(SKUs, pallets) with the 550-cap guard: if max(SKUs, pallets) <= 550
        -- use whichever is larger; if > 550 trust pallets if non-zero, else
        -- estimate SKUs/5. First-WRO-first (v2) sized merchants to the first
        -- truck, not the inventory position (DIV Brands: 150 vs 1,500 on hand).
        -- Uses CASE WHEN instead of GREATEST() for Synapse Dedicated Pool compatibility.
        CASE
            WHEN (CASE WHEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                        AND COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                       THEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0)
                       WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                              >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                       THEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                       ELSE COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                  END) > 550
            THEN CASE
                    WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0) > 0
                      OR COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0) > 0
                    THEN CASE WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                                     >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                              THEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                              ELSE COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                         END
                    ELSE COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) / 5
                 END
            ELSE CASE WHEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                       AND COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                      THEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0)
                      WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                             >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                      THEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                      ELSE COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                 END
        END                                                                 AS [PEs],
        TRY_CAST(o.Backorder_Preorder_Quantity__c AS FLOAT)                 AS [BackorderQty],
        -- Dates
        TRY_CAST(o.CloseDate AS DATE)                                        AS [CloseDate],
        TRY_CAST(o.Expected_Inventory_Arrival_Date__c AS DATE)               AS [ExpectedInventoryArrivalDate],
        TRY_CAST(COALESCE(o.First_Shipment_Date__c,
                          a.Expected_First_Shipment_Date__c) AS DATE)       AS [ExpectedFirstShipmentDate],
        -- People
        b.firstname + ' ' + b.lastname                                      AS [IMName],
        o.Opportunity_Owner_Name__c                                         AS [AEName],
        -- Capability string (multi-select picklist — semicolon delimited)
        o.SFN_Capabilities_Needed__c                                        AS [SFNCapabilities],
        -- Peak demand
        o.Peak_Shipment_Months__c                                           AS [PeakMonths],
        TRY_CAST(o.Peak_Months_Volume_Estimate__c AS FLOAT)                 AS [PeakVolume],
        o.Peak_Shipment_Reason__c                                           AS [PeakReason],
        -- Billing / qualification
        -- IPP_Billing__c is a Salesforce checkbox — stored as BIT in Synapse.
        -- MAX(BIT) is invalid (error 8117); cast to NVARCHAR before aggregation.
        TRY_CAST(o.IPP_Billing__c AS NVARCHAR(50))                         AS [IPPBilling],
        TRY_CAST(o.Probability AS FLOAT)                                    AS [Probability],
        a.Account_Specifics__c                                              AS [AccountSpecifics]
    FROM SalesForceOpportunity o
    JOIN SalesForceAccount a ON a.Id = o.AccountId
    -- One row per named region in the Region_s__c multi-select — see the Region
    -- CASE above. OUTER (not CROSS) APPLY so blank-region opportunities survive:
    -- STRING_SPLIT('', ';') returns a single empty row which the non-empty
    -- filter removes, and CROSS APPLY would then delete the opportunity outright.
    OUTER APPLY (
        SELECT LTRIM(RTRIM(s.value)) AS RegionToken
        FROM STRING_SPLIT(COALESCE(TRY_CAST(o.Region_s__c AS NVARCHAR(400)), ''), ';') s
        WHERE LTRIM(RTRIM(s.value)) <> ''
    ) rt
    LEFT JOIN salesforceuser b ON a.Implementation_Engineer__c = b.id
    -- Exclude ShipBob internal/test accounts (same filter as #siteaccess)
    LEFT JOIN dbo.DIM_User du_sf ON du_sf.UserId = TRY_CAST(o.Shipbob_User_ID__c AS BIGINT)
    WHERE o.StageName IN (
            'Verbal Commitment', 'Implementation', 'Implementation Pushback',
            'Onboarded', 'WRO Received - No Inventory', 'Closed Won',
            'Inventory Placement', 'Negotiation', 'Needs Analysis', 'Proposal',
            'Confirming Problem', 'Validating Solution', 'Evaluating Business Case',
            'Finalizing Agreement', 'Implementing'
          )
      AND COALESCE(o.Opportunity_Record_Type_Name__c, '') NOT IN ('Contract', 'Freight')
      AND (du_sf.Email IS NULL OR du_sf.Email NOT LIKE '%shipbob.com')
      -- No ±120-day hard cutoff here — stale/future records are kept and tagged
      -- in the output via pipeline_freshness so analysts can see the full picture.
)
SELECT
    UserId,
    Region,
    -- Demand divided by RegionSplitCount so a multi-select opportunity is
    -- ALLOCATED across its named regions, preserving the network total, rather
    -- than duplicated at each. Single-region rows have RegionSplitCount = 1.
    SUM(SKUs / RegionSplitCount)                                            AS [sf_SKUs],
    SUM(SPM / RegionSplitCount)                                             AS [sf_SPM],
    SUM(PEs / RegionSplitCount)                                             AS [sf_PEs],
    SUM(PEs * 60.0 / RegionSplitCount)                                      AS [sf_ExpectedCube],
    -- Best arrival date: prefer explicit inventory arrival, then first shipment, then close date
    MIN(COALESCE(ExpectedInventoryArrivalDate,
                 ExpectedFirstShipmentDate,
                 CloseDate))                                                AS [sf_arrival_date],
    -- TRY_CAST inside MAX: Salesforce text/picklist columns land in Synapse as
    -- NVARCHAR, but custom __c fields may occasionally be BIT (checkbox) or another
    -- unexpected type. Wrapping with TRY_CAST(... AS NVARCHAR) inside the MAX ensures
    -- the aggregation always operates on a non-BIT type and avoids error 8117.
    MAX(TRY_CAST(StageName           AS NVARCHAR(200)))                     AS [sf_stage],
    MAX(TRY_CAST(RecordType          AS NVARCHAR(200)))                     AS [sf_record_type],
    MAX(TRY_CAST(ForecastCategoryName AS NVARCHAR(200)))                    AS [sf_forecast_category],
    COUNT(DISTINCT OppName)                                                 AS [sf_opp_count],
    -- Capability flags parsed from SFN multi-select picklist
    MAX(CASE WHEN TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Hazmat%'
               OR TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Dangerous Goods%'
               OR TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Hazardous%'   THEN 1 ELSE 0 END) AS [sf_DG],
    MAX(CASE WHEN TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Temperature%'
               OR TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Temp Control%'
               OR TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Cold%'        THEN 1 ELSE 0 END) AS [sf_TempControl],
    MAX(CASE WHEN TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%B2B%'         THEN 1 ELSE 0 END) AS [sf_B2B],
    MAX(CASE WHEN TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%Kitting%'     THEN 1 ELSE 0 END) AS [sf_Kitting],
    MAX(CASE WHEN TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%GFSI%'
               OR TRY_CAST(SFNCapabilities AS NVARCHAR(1000)) LIKE '%GMP%'         THEN 1 ELSE 0 END) AS [sf_GFSI],
    -- Enrichment fields (one row per UserId+Region so take MAX/first non-null)
    MAX(TRY_CAST(IMName           AS NVARCHAR(500)))                        AS [sf_IMName],
    MAX(TRY_CAST(AEName           AS NVARCHAR(500)))                        AS [sf_AEName],
    MAX(TRY_CAST(SFNCapabilities  AS NVARCHAR(1000)))                       AS [sf_SFNCapabilities],
    MAX(TRY_CAST(PeakMonths       AS NVARCHAR(200)))                        AS [sf_PeakMonths],
    SUM(COALESCE(PeakVolume, 0) / RegionSplitCount)                         AS [sf_PeakVolume],
    MAX(TRY_CAST(IPPBilling       AS NVARCHAR(50)))                         AS [sf_IPPBilling],
    MAX(Probability)                                                        AS [sf_Probability],
    MAX(TRY_CAST(AccountSpecifics AS NVARCHAR(2000)))                       AS [sf_AccountSpecifics],
    -- FC name from SF (best available — may be multi-select; take one value for display)
    MAX(TRY_CAST(FulfillmentCenterName AS NVARCHAR(500)))                   AS [sf_FulfillmentCenterName],
    -- Freshness bucket based on best available arrival date:
    --   Active  = within ±120 days of today (imminent or recently overdue)
    --   Stale   = arrival was >120 days ago (likely onboarded or fell through)
    --   Future  = arrival is >120 days out (real pipeline, just far out)
    --   Unknown = no arrival date on any opp for this merchant+region
    CASE
        WHEN MIN(COALESCE(ExpectedInventoryArrivalDate,
                          ExpectedFirstShipmentDate,
                          CloseDate)) IS NULL
             THEN 'Unknown'
        WHEN MIN(COALESCE(ExpectedInventoryArrivalDate,
                          ExpectedFirstShipmentDate,
                          CloseDate)) < CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
             THEN 'Stale'
        WHEN MIN(COALESCE(ExpectedInventoryArrivalDate,
                          ExpectedFirstShipmentDate,
                          CloseDate)) > CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
             THEN 'Future'
        ELSE 'Active'
    END                                                                     AS [sf_freshness]
FROM sf_raw
WHERE UserId IS NOT NULL
GROUP BY UserId, Region;


-- ─────────────────────────────────────────────────────────────────────────────
-- 4b. FC SPLIT COUNT FOR PART A  (added 2026-11-25)
-- ─────────────────────────────────────────────────────────────────────────────
-- WHY. #siteaccess is one row per (UserId, FulfillmentCenterId), but #ticketdata
-- and #sfoppdata are keyed (UserId, Region). Part A joins them on Region, so a
-- merchant with site access at TWO FCs in one region matched the SAME region-level
-- commitment twice and emitted its FULL PEs at each FC. The commitment was
-- DUPLICATED, not allocated:
--
--     Our Place / West Coast, ticket SCO-25819
--       LAX-1  2,000 PE   +   LAX-2  2,000 PE   =  4,000 PE
--     against a real 2,000 PE commitment, which is what
--     queries/pipeline_recent_commitments.sql (keyed UserId+Region) reports.
--
-- Measured on the 2026-11-25 book: 18 (UserId, Region) groups, 3,192 PE of
-- excess. Mostly inert in the gastank, because extract_pipeline_only only sizes
-- merchants with NO current stock and most of these already hold inventory --
-- but slotting and planning read this sheet directly and were seeing phantom
-- committed cube, so they UNDER-stated headroom at LAX-1/LAX-2, DFW-4/DFW-15
-- and the rest.
--
-- THE COUNT MUST MATCH THE ROWS PART A ACTUALLY EMITS, which is why the live
-- inventory exclusion is repeated here. Part A has `WHERE d.UserId IS NULL`, so
-- a merchant with access at 3 FCs but inventory at 1 emits only 2 rows; dividing
-- by 3 would under-allocate and quietly lose a third of the commitment.
--
-- Same convention as RegionSplitCount above (the 2026-09-28 multi-select region
-- fix): ALLOCATE the demand across the sites, preserving the network total.
IF OBJECT_ID('tempdb.dbo.#access_fc_count') IS NOT NULL DROP TABLE #access_fc_count;
CREATE TABLE #access_fc_count WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT
    a.UserId,
    a.Region,
    COUNT(DISTINCT a.FulfillmentCenterId)                                   AS [FcSplitCount]
FROM #siteaccess a
    LEFT JOIN #liveAtSite d
        ON d.UserId = a.UserId AND d.FulfillmentCenterId = a.FulfillmentCenterId
WHERE d.UserId IS NULL
GROUP BY a.UserId, a.Region;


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
    -- DEMAND IS ALLOCATED ACROSS THE MERCHANT'S FCs IN THIS REGION, NOT REPEATED
    -- (2026-11-25). The region-level ticket/opp joins once per access FC, so
    -- without the divisor the same commitment lands in full at every site. See
    -- #access_fc_count above for the measurement and why the divisor is the
    -- count of EMITTED rows.
    --
    -- UPO IS DELIBERATELY NOT DIVIDED: it is Units Per Order, a RATE. Splitting
    -- a rate across sites is meaningless and would halve a merchant's order
    -- profile. Only extensive quantities are allocated -- the same line the
    -- RegionSplitCount block draws (it divides SKUs/SPM/PEs/cube and leaves
    -- rates alone).
    -- NOTE THE 1.0: ticket_PEs/SKUs/SPM and FcSplitCount are both integral, so a
    -- bare `/` is INTEGER DIVISION in Synapse and 329 PE across 2 FCs would come
    -- out as 164 + 164 = 328, silently losing a PE per split. Forcing decimal
    -- keeps the allocation exact. COALESCE(NULLIF(...,0),1) makes a missing or
    -- zero count a no-op divide rather than a NULL row or a divide-by-zero --
    -- it cannot happen by construction (the count is GROUP BY'd over the very
    -- rows this join emits), but a silent NULL here would blank the demand.
    COALESCE(c.ticket_SKUs,    e.sf_SKUs,    0) * 1.0
        / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1)                          AS [SKUs],
    COALESCE(c.ticket_SPM,     e.sf_SPM,     0) * 1.0
        / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1)                          AS [SPM],
    COALESCE(c.ticket_D2C_SPM, 0) * 1.0
        / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1)                          AS [D2C_SPM],
    COALESCE(c.ticket_B2B_SPM, 0) * 1.0
        / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1)                          AS [B2B_SPM],
    COALESCE(c.ticket_UPO,     0)                                           AS [UPO],
    COALESCE(c.ticket_PEs,     e.sf_PEs,     0) * 1.0
        / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1)                          AS [PEs],
    COALESCE(c.ticket_PEs,     e.sf_PEs,     0) * 60.0
        / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1)                          AS [EstimatedCube],
    -- Expected location demand by type (network-average distribution coefficients)
    ROUND(COALESCE(c.ticket_PEs, e.sf_PEs, 0) * 0.8794
          / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1), 1)                    AS [Exp_Pallet_Locs],
    ROUND(COALESCE(c.ticket_PEs, e.sf_PEs, 0) * 0.1004
          / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1), 1)                    AS [Exp_Shelf_Locs],
    ROUND(COALESCE(c.ticket_PEs, e.sf_PEs, 0) * 0.0110
          / COALESCE(NULLIF(fcq.FcSplitCount, 0), 1), 1)                    AS [Exp_Bin_Locs],
    COALESCE(c.ticket_arrival_date, e.sf_arrival_date)                      AS [expected_arrival],
    COALESCE(e.sf_stage, c.ticket_status)                                   AS [stage],
    e.sf_record_type                                                        AS [sf_record_type],
    COALESCE(e.sf_forecast_category, '')                                    AS [forecast_category],
    -- Capability flags: JIRA takes precedence, SF fills gaps
    CASE WHEN COALESCE(c.needs_hazmat, 0) = 1       OR COALESCE(e.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_hazmat],
    CASE WHEN COALESCE(c.needs_tempControl, 0) = 1  OR COALESCE(e.sf_TempControl, 0) = 1 THEN 1 ELSE 0 END AS [needs_tempControl],
    CASE WHEN COALESCE(c.needs_gfsi, 0) = 1         OR COALESCE(e.sf_GFSI, 0) = 1        THEN 1 ELSE 0 END AS [needs_gfsi],
    CASE WHEN COALESCE(c.needs_DG, 0) = 1           OR COALESCE(e.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_DG],
    COALESCE(e.sf_B2B, 0)                                                   AS [is_B2B],
    COALESCE(c.ticket_kitting, e.sf_Kitting, 0)                             AS [needs_kitting],
    COALESCE(c.needs_extra_storage, 0)                                      AS [needs_extra_storage],
    COALESCE(c.ticket_count, 0)                                             AS [ticket_count],
    COALESCE(e.sf_opp_count, 0)                                             AS [sf_opp_count],
    COALESCE(c.ticket_ids, '')                                               AS [ticket_ids],
    CASE WHEN DATEDIFF(DAY, a.accessdate, GETDATE()) <= 120 THEN 'Active'
         ELSE 'Stale'
    END                                                                     AS [access_age_bucket],
    CASE WHEN inv_any.UserId IS NOT NULL THEN 'Existing Expansion'
         ELSE 'New Merchant'
    END                                                                     AS [merchant_type],
    -- Enrichment
    COALESCE(e.sf_IMName, '')                                               AS [IMName],
    COALESCE(e.sf_AEName, a.AccountManager, '')                             AS [AEName],
    COALESCE(e.sf_SFNCapabilities, c.ticket_fc_features, '')                AS [SFNCapabilities],
    COALESCE(c.ticket_inbound_type, '')                                     AS [InboundType],
    COALESCE(c.ticket_b2b_destination, '')                                  AS [B2BDestination],
    COALESCE(e.sf_PeakMonths, '')                                           AS [PeakMonths],
    COALESCE(e.sf_PeakVolume, 0)                                            AS [PeakVolume],
    COALESCE(e.sf_IPPBilling, '')                                           AS [IPPBilling],
    COALESCE(e.sf_Probability, 0)                                           AS [Probability],
    COALESCE(e.sf_AccountSpecifics, '')                                     AS [AccountSpecifics],
    c.ticket_created_date                                                   AS [TicketCreatedDate],
    -- pipeline_freshness: computed from the resolved expected_arrival date.
    -- Active  = arrival within ±120 days of today (imminent or recently overdue)
    -- Stale   = arrival was >120 days ago (likely already live or abandoned)
    -- Future  = arrival >120 days out (planned but not imminent)
    -- Unknown = no arrival date from either source
    CASE
        WHEN COALESCE(c.ticket_arrival_date, e.sf_arrival_date) IS NULL
             THEN 'Unknown'
        WHEN COALESCE(c.ticket_arrival_date, e.sf_arrival_date)
             < CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
             THEN 'Stale'
        WHEN COALESCE(c.ticket_arrival_date, e.sf_arrival_date)
             > CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
             THEN 'Future'
        ELSE 'Active'
    END                                                                     AS [pipeline_freshness],
    0                                                                       AS [isHeroSite],
    0                                                                       AS [site_active_merchant_count],
    -- What Salesforce THINKS the FC is (Part A merchants have real access, so the UI
    -- can flag when SF disagrees with actual site access). NULL on Parts B/C/D.
    e.sf_FulfillmentCenterName                                              AS [sf_assigned_fc]
FROM #siteaccess a
    LEFT JOIN #ticketdata c
        ON a.UserId = c.UserId AND a.Region = c.Region
    LEFT JOIN #sfoppdata e
        ON e.UserId = a.UserId AND e.Region = a.Region
    -- Exclude only if merchant already has LIVE inventory at this exact FC
    LEFT JOIN #liveAtSite d
        ON d.UserId = a.UserId AND d.FulfillmentCenterId = a.FulfillmentCenterId
    LEFT JOIN #hasanyinventory inv_any
        ON inv_any.UserId = a.UserId
    -- How many FCs this merchant's region-level commitment must be split across.
    -- Built from the SAME rows this query emits (post live-inventory exclusion),
    -- so the allocation always sums back to the original commitment.
    LEFT JOIN #access_fc_count fcq
        ON fcq.UserId = a.UserId AND fcq.Region = a.Region
WHERE d.UserId IS NULL

UNION ALL

-- Part B: Region-only JIRA tickets — expanded to each active receiving site in that region.
-- One output row per (merchant, candidate site). If the region has no active receiving sites
-- (unlikely but possible), falls back to a single region-only row with FulfillmentCenterId=0.
-- The isHeroSite and active_merchant_count columns come from #active_sites_by_region
-- so capacity planners can see which candidate sites are most active.
SELECT
    c.UserId,
    COALESCE(rs.FulfillmentCenterId, 0)                                     AS [FulfillmentCenterId],
    rs.SiteName                                                             AS [SiteName],
    c.Region,
    du.CompanyName,
    du.Email,
    du.AccountManager,
    NULL                                                                    AS [accessdate],
    CASE WHEN rs.FulfillmentCenterId IS NOT NULL
         THEN 'Region Candidate'
         ELSE 'Region Only'
    END                                                                     AS [assignment_type],
    CASE
        WHEN e2.UserId IS NOT NULL THEN 'Both'
        ELSE 'Ticket'
    END                                                                     AS [input_source],
    COALESCE(c.ticket_SKUs,    e2.sf_SKUs,    0)                            AS [SKUs],
    COALESCE(c.ticket_SPM,     e2.sf_SPM,     0)                            AS [SPM],
    COALESCE(c.ticket_D2C_SPM, 0)                                           AS [D2C_SPM],
    COALESCE(c.ticket_B2B_SPM, 0)                                           AS [B2B_SPM],
    COALESCE(c.ticket_UPO,     0)                                           AS [UPO],
    COALESCE(c.ticket_PEs,     e2.sf_PEs,    0)                             AS [PEs],
    COALESCE(c.ticket_PEs,     e2.sf_PEs,    0) * 60                        AS [EstimatedCube],
    ROUND(COALESCE(c.ticket_PEs, e2.sf_PEs, 0) * 0.8794, 1)                AS [Exp_Pallet_Locs],
    ROUND(COALESCE(c.ticket_PEs, e2.sf_PEs, 0) * 0.1004, 1)                AS [Exp_Shelf_Locs],
    ROUND(COALESCE(c.ticket_PEs, e2.sf_PEs, 0) * 0.0110, 1)                AS [Exp_Bin_Locs],
    COALESCE(c.ticket_arrival_date, e2.sf_arrival_date)                     AS [expected_arrival],
    COALESCE(e2.sf_stage, c.ticket_status)                                  AS [stage],
    e2.sf_record_type                                                       AS [sf_record_type],
    COALESCE(e2.sf_forecast_category, '')                                   AS [forecast_category],
    CASE WHEN COALESCE(c.needs_hazmat, 0) = 1       OR COALESCE(e2.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_hazmat],
    CASE WHEN COALESCE(c.needs_tempControl, 0) = 1  OR COALESCE(e2.sf_TempControl, 0) = 1 THEN 1 ELSE 0 END AS [needs_tempControl],
    CASE WHEN COALESCE(c.needs_gfsi, 0) = 1         OR COALESCE(e2.sf_GFSI, 0) = 1        THEN 1 ELSE 0 END AS [needs_gfsi],
    CASE WHEN COALESCE(c.needs_DG, 0) = 1           OR COALESCE(e2.sf_DG, 0) = 1          THEN 1 ELSE 0 END AS [needs_DG],
    COALESCE(e2.sf_B2B, 0)                                                  AS [is_B2B],
    COALESCE(c.ticket_kitting, e2.sf_Kitting, 0)                            AS [needs_kitting],
    COALESCE(c.needs_extra_storage, 0)                                      AS [needs_extra_storage],
    COALESCE(c.ticket_count, 0)                                             AS [ticket_count],
    COALESCE(e2.sf_opp_count, 0)                                            AS [sf_opp_count],
    COALESCE(c.ticket_ids, '')                                              AS [ticket_ids],
    'No Access'                                                             AS [access_age_bucket],
    CASE WHEN inv_any2.UserId IS NOT NULL THEN 'Existing Expansion'
         ELSE 'New Merchant'
    END                                                                     AS [merchant_type],
    COALESCE(e2.sf_IMName, '')                                              AS [IMName],
    COALESCE(e2.sf_AEName, du.AccountManager, '')                           AS [AEName],
    COALESCE(e2.sf_SFNCapabilities, c.ticket_fc_features, '')               AS [SFNCapabilities],
    COALESCE(c.ticket_inbound_type, '')                                     AS [InboundType],
    COALESCE(c.ticket_b2b_destination, '')                                  AS [B2BDestination],
    COALESCE(e2.sf_PeakMonths, '')                                          AS [PeakMonths],
    COALESCE(e2.sf_PeakVolume, 0)                                           AS [PeakVolume],
    COALESCE(e2.sf_IPPBilling, '')                                          AS [IPPBilling],
    COALESCE(e2.sf_Probability, 0)                                          AS [Probability],
    COALESCE(e2.sf_AccountSpecifics, '')                                    AS [AccountSpecifics],
    c.ticket_created_date                                                   AS [TicketCreatedDate],
    CASE
        WHEN COALESCE(c.ticket_arrival_date, e2.sf_arrival_date) IS NULL
             THEN 'Unknown'
        WHEN COALESCE(c.ticket_arrival_date, e2.sf_arrival_date)
             < CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
             THEN 'Stale'
        WHEN COALESCE(c.ticket_arrival_date, e2.sf_arrival_date)
             > CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
             THEN 'Future'
        ELSE 'Active'
    END                                                                     AS [pipeline_freshness],
    COALESCE(rs.isHeroSite, 0)                                              AS [isHeroSite],
    COALESCE(rs.active_merchant_count, 0)                                   AS [site_active_merchant_count],
    CAST(NULL AS NVARCHAR(500))                                             AS [sf_assigned_fc]
FROM #ticketdata c
    JOIN dbo.DIM_User du ON du.UserId = c.UserId
    -- Expand region → candidate active receiving sites (one row per site)
    LEFT JOIN #active_sites_by_region rs
        ON rs.Region = c.Region
    -- Network-wide site access check: Part B is only for merchants with zero site access
    -- anywhere in the network. A region-scoped check (a2.UserId = c.UserId AND a2.Region = c.Region)
    -- fails when the JIRA region label doesn't exactly match fc.RegionName (e.g. JIRA 'Southwest'
    -- vs DIM 'South'), causing merchants like Cabin K9 to leak into Part B and generate phantom
    -- rows at every active site in the region. Checking by UserId alone is the correct gate.
    LEFT JOIN #siteaccess a_any
        ON a_any.UserId = c.UserId
    LEFT JOIN #sfoppdata e2
        ON e2.UserId = c.UserId AND e2.Region = c.Region
    -- Exclude if merchant is already live at this specific candidate site
    LEFT JOIN #liveAtSite d2
        ON d2.UserId = c.UserId AND d2.FulfillmentCenterId = rs.FulfillmentCenterId
    -- Fallback exclusion when region has no active receiving sites (rs.FulfillmentCenterId IS NULL):
    -- d2 join can never match on NULL so we need a region-level check as safety net
    LEFT JOIN #liveInRegion dlr2
        ON dlr2.UserId = c.UserId AND dlr2.RegionName = c.Region
    LEFT JOIN #hasanyinventory inv_any2
        ON inv_any2.UserId = c.UserId
WHERE a_any.UserId IS NULL   -- merchant has NO site access anywhere in the network
      AND c.Region IS NOT NULL
      -- Exclude if live at the specific candidate site (when site is known),
      -- OR if live anywhere in the region (fallback when no candidate sites resolved)
      AND (
          (rs.FulfillmentCenterId IS NOT NULL AND d2.UserId IS NULL)
          OR
          (rs.FulfillmentCenterId IS NULL AND dlr2.UserId IS NULL)
      )

UNION ALL

-- Part C: SF-only pipeline (no site access, no JIRA ticket, including UserId=0)
SELECT
    e3.UserId,
    COALESCE(fc3.FulfillmentCenterId, 0)                                    AS [FulfillmentCenterId],
    CASE WHEN fc3.FulfillmentCenterId IS NOT NULL
         THEN fc3.NearestAirport_Code_SequenceNumber + ' ' + fc3.CenterName
         ELSE NULL
    END                                                                     AS [SiteName],
    COALESCE(e3.Region,
        CASE WHEN fc3.FulfillmentCenterId IS NOT NULL THEN fc3.RegionName ELSE NULL END
    )                                                                       AS [Region],
    COALESCE(du3.CompanyName, e3.sf_FulfillmentCenterName, 'Unknown')       AS [CompanyName],
    du3.Email,
    du3.AccountManager,
    NULL                                                                    AS [accessdate],
    CASE WHEN fc3.FulfillmentCenterId IS NOT NULL THEN 'SF FC Assigned'
         WHEN e3.Region IS NOT NULL               THEN 'SF Region Only'
         ELSE 'SF Unassigned'
    END                                                                     AS [assignment_type],
    'SF'                                                                    AS [input_source],
    e3.sf_SKUs                                                              AS [SKUs],
    e3.sf_SPM                                                               AS [SPM],
    0                                                                       AS [D2C_SPM],
    0                                                                       AS [B2B_SPM],
    0                                                                       AS [UPO],
    e3.sf_PEs                                                               AS [PEs],
    e3.sf_ExpectedCube                                                      AS [EstimatedCube],
    ROUND(e3.sf_PEs * 0.8794, 1)                                            AS [Exp_Pallet_Locs],
    ROUND(e3.sf_PEs * 0.1004, 1)                                            AS [Exp_Shelf_Locs],
    ROUND(e3.sf_PEs * 0.0110, 1)                                            AS [Exp_Bin_Locs],
    e3.sf_arrival_date                                                      AS [expected_arrival],
    e3.sf_stage                                                             AS [stage],
    e3.sf_record_type                                                       AS [sf_record_type],
    COALESCE(e3.sf_forecast_category, '')                                   AS [forecast_category],
    COALESCE(e3.sf_DG, 0)                                                   AS [needs_hazmat],
    COALESCE(e3.sf_TempControl, 0)                                          AS [needs_tempControl],
    COALESCE(e3.sf_GFSI, 0)                                                 AS [needs_gfsi],
    COALESCE(e3.sf_DG, 0)                                                   AS [needs_DG],
    COALESCE(e3.sf_B2B, 0)                                                  AS [is_B2B],
    COALESCE(e3.sf_Kitting, 0)                                              AS [needs_kitting],
    0                                                                       AS [needs_extra_storage],
    0                                                                       AS [ticket_count],
    e3.sf_opp_count                                                         AS [sf_opp_count],
    ''                                                                      AS [ticket_ids],
    'No Access'                                                             AS [access_age_bucket],
    CASE WHEN inv_any3.UserId IS NOT NULL THEN 'Existing Expansion'
         ELSE 'New Merchant'
    END                                                                     AS [merchant_type],
    COALESCE(e3.sf_IMName, '')                                              AS [IMName],
    COALESCE(e3.sf_AEName, '')                                              AS [AEName],
    COALESCE(e3.sf_SFNCapabilities, '')                                     AS [SFNCapabilities],
    ''                                                                      AS [InboundType],
    ''                                                                      AS [B2BDestination],
    COALESCE(e3.sf_PeakMonths, '')                                          AS [PeakMonths],
    COALESCE(e3.sf_PeakVolume, 0)                                           AS [PeakVolume],
    COALESCE(e3.sf_IPPBilling, '')                                          AS [IPPBilling],
    COALESCE(e3.sf_Probability, 0)                                          AS [Probability],
    COALESCE(e3.sf_AccountSpecifics, '')                                    AS [AccountSpecifics],
    NULL                                                                    AS [TicketCreatedDate],
    COALESCE(e3.sf_freshness, 'Unknown')                                    AS [pipeline_freshness],
    0                                                                       AS [isHeroSite],
    0                                                                       AS [site_active_merchant_count],
    CAST(NULL AS NVARCHAR(500))                                             AS [sf_assigned_fc]
FROM #sfoppdata e3
    -- Resolve FC from SF name field → DIM_FulfillmentCenter.
    -- Use only the full "AirportCode CenterName" match — the previous OR clause
    -- (fc3.CenterName = e3.sf_FulfillmentCenterName) could match multiple FCs when
    -- a short name like "Chicago" appears in more than one DIM_FC row, fanning each
    -- SF record into multiple output rows (duplicate merchants per site).
    LEFT JOIN dbo.DIM_FulfillmentCenter fc3
        ON (fc3.NearestAirport_Code_SequenceNumber + ' ' + fc3.CenterName) = e3.sf_FulfillmentCenterName
    LEFT JOIN dbo.DIM_User du3
        ON du3.UserId = e3.UserId
    LEFT JOIN #hasanyinventory inv_any3
        ON inv_any3.UserId = e3.UserId
    -- Check site access by UserId ONLY (no region filter).  The previous region-scoped
    -- check (a3.Region = e3.Region) caused merchants with site access to leak into Part C
    -- when the SF Region label didn't exactly match fc.RegionName (e.g. SF "South" vs
    -- DIM "Southeast"), producing the same merchant in both Part A and Part C.
    -- This mirrors the any-access gate used in Part B.
    LEFT JOIN #siteaccess a_any3
        ON a_any3.UserId = e3.UserId
    -- Check JIRA ticket by UserId+Region: a merchant with a ticket in one region but an
    -- SF opp in a different region should still appear in Part C for the SF region.
    LEFT JOIN #ticketdata c3
        ON c3.UserId = e3.UserId AND c3.Region = e3.Region
    -- Region-level exclusion (no specific FC for SF-only records)
    LEFT JOIN #liveInRegion d3
        ON d3.UserId = e3.UserId AND d3.RegionName = e3.Region
WHERE a_any3.UserId IS NULL
      AND c3.UserId IS NULL
      AND d3.UserId IS NULL
      AND e3.UserId <> 0

UNION ALL

-- Part D: SF opportunities with UserId = 0 (not yet created in ShipBob)
SELECT
    0                                                                       AS [UserId],
    COALESCE(fc4.FulfillmentCenterId, 0)                                    AS [FulfillmentCenterId],
    CASE WHEN fc4.FulfillmentCenterId IS NOT NULL
         THEN fc4.NearestAirport_Code_SequenceNumber + ' ' + fc4.CenterName
         ELSE NULL
    END                                                                     AS [SiteName],
    COALESCE(sf0.Region,
        CASE WHEN fc4.FulfillmentCenterId IS NOT NULL THEN fc4.RegionName ELSE NULL END
    )                                                                       AS [Region],
    sf0.CompanyName,
    NULL                                                                    AS [Email],
    sf0.AEName                                                              AS [AccountManager],
    NULL                                                                    AS [accessdate],
    CASE WHEN fc4.FulfillmentCenterId IS NOT NULL THEN 'SF FC Assigned'
         WHEN sf0.Region IS NOT NULL               THEN 'SF Region Only'
         ELSE 'SF Unassigned'
    END                                                                     AS [assignment_type],
    'SF (no UserID)'                                                        AS [input_source],
    0                                                                       AS [SKUs],
    COALESCE(sf0.SPM, 0)                                                    AS [SPM],
    0                                                                       AS [D2C_SPM],
    0                                                                       AS [B2B_SPM],
    0                                                                       AS [UPO],
    sf0.PEs                                                                 AS [PEs],
    sf0.PEs * 60.0                                                          AS [EstimatedCube],
    ROUND(sf0.PEs * 0.8794, 1)                                              AS [Exp_Pallet_Locs],
    ROUND(sf0.PEs * 0.1004, 1)                                              AS [Exp_Shelf_Locs],
    ROUND(sf0.PEs * 0.0110, 1)                                              AS [Exp_Bin_Locs],
    sf0.ExpectedArrival                                                     AS [expected_arrival],
    sf0.StageName                                                           AS [stage],
    sf0.RecordType                                                          AS [sf_record_type],
    COALESCE(sf0.ForecastCategoryName, '')                                  AS [forecast_category],
    sf0.sf_DG                                                               AS [needs_hazmat],
    sf0.sf_TempControl                                                      AS [needs_tempControl],
    sf0.sf_GFSI                                                             AS [needs_gfsi],
    sf0.sf_DG                                                               AS [needs_DG],
    sf0.sf_B2B                                                              AS [is_B2B],
    sf0.sf_Kitting                                                          AS [needs_kitting],
    0                                                                       AS [needs_extra_storage],
    0                                                                       AS [ticket_count],
    1                                                                       AS [sf_opp_count],
    ''                                                                      AS [ticket_ids],
    'No Access'                                                             AS [access_age_bucket],
    'New Merchant'                                                          AS [merchant_type],
    COALESCE(sf0.IMName, '')                                                AS [IMName],
    COALESCE(sf0.AEName, '')                                                AS [AEName],
    COALESCE(sf0.SFNCapabilities, '')                                       AS [SFNCapabilities],
    ''                                                                      AS [InboundType],
    ''                                                                      AS [B2BDestination],
    COALESCE(sf0.PeakMonths, '')                                            AS [PeakMonths],
    COALESCE(sf0.PeakVolume, 0)                                             AS [PeakVolume],
    COALESCE(sf0.IPPBilling, '')                                            AS [IPPBilling],
    COALESCE(sf0.Probability, 0)                                            AS [Probability],
    COALESCE(sf0.AccountSpecifics, '')                                      AS [AccountSpecifics],
    NULL                                                                    AS [TicketCreatedDate],
    CASE
        WHEN sf0.ExpectedArrival IS NULL
             THEN 'Unknown'
        WHEN sf0.ExpectedArrival < CONVERT(DATE, DATEADD(DAY, -120, GETDATE()))
             THEN 'Stale'
        WHEN sf0.ExpectedArrival > CONVERT(DATE, DATEADD(DAY, +120, GETDATE()))
             THEN 'Future'
        ELSE 'Active'
    END                                                                     AS [pipeline_freshness],
    0                                                                       AS [isHeroSite],
    0                                                                       AS [site_active_merchant_count],
    CAST(NULL AS NVARCHAR(500))                                             AS [sf_assigned_fc]
FROM (
    -- One row per distinct opportunity for UserId=0 (not aggregated since no UserId to group on)
    SELECT
        o.Fulfillment_Center_s__c                                           AS [FCName],
        -- Same label normalization as sf_raw above (keep in sync).
        CASE
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('West Region','West')                          THEN 'West Coast'
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Netherlands','Poland')                        THEN 'Europe'
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Midwest Region')                              THEN 'Midwest'
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Northeast Region','North East')               THEN 'Northeast'
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Southeast Region','South East')               THEN 'Southeast'
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Southwest Region','South West')               THEN 'Southwest'
            WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Canada','Toronto(CA)','Vancouver(CA)')        THEN 'Canada'
            ELSE TRY_CAST(o.Region_s__c AS NVARCHAR(200))
        END                                                                 AS [Region],
        a.Name                                                              AS [CompanyName],
        o.Opportunity_Owner_Name__c                                         AS [AEName],
        b.firstname + ' ' + b.lastname                                      AS [IMName],
        o.StageName,
        o.Opportunity_Record_Type_Name__c                                   AS [RecordType],
        o.ForecastCategoryName                                              AS [ForecastCategoryName],
        -- PE fix (v3): pallets = MAX(first-WRO, on-hand) — keep in sync with the
        -- #sfoppdata PEs expression above.
        CASE
            WHEN (CASE WHEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                        AND COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                       THEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0)
                       WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                              >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                       THEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                       ELSE COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                  END) > 550
            THEN CASE
                    WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0) > 0
                      OR COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0) > 0
                    THEN CASE WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                                     >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                              THEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                              ELSE COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                         END
                    ELSE COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) / 5
                 END
            ELSE CASE WHEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                       AND COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0) >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                      THEN COALESCE(TRY_CAST(o.Number_of_SKUs_2__c AS FLOAT), 0)
                      WHEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                             >= COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                      THEN COALESCE(TRY_CAST(o.Number_of_Pallets_sent_in_First_WRO__c AS FLOAT), 0)
                      ELSE COALESCE(TRY_CAST(o.Pallet_on_Hand__c AS FLOAT), 0)
                 END
        END                                                                 AS [PEs],
        TRY_CAST(o.Shipments_Per_Month__c AS FLOAT)                        AS [SPM],
        TRY_CAST(COALESCE(o.Expected_Inventory_Arrival_Date__c,
                          o.First_Shipment_Date__c,
                          a.Expected_First_Shipment_Date__c,
                          o.CloseDate) AS DATE)                             AS [ExpectedArrival],
        o.SFN_Capabilities_Needed__c                                        AS [SFNCapabilities],
        o.Peak_Shipment_Months__c                                           AS [PeakMonths],
        TRY_CAST(o.Peak_Months_Volume_Estimate__c AS FLOAT)                 AS [PeakVolume],
        TRY_CAST(o.IPP_Billing__c AS NVARCHAR(50))                         AS [IPPBilling],
        TRY_CAST(o.Probability AS FLOAT)                                    AS [Probability],
        a.Account_Specifics__c                                              AS [AccountSpecifics],
        CASE WHEN o.SFN_Capabilities_Needed__c LIKE '%Hazmat%'
               OR o.SFN_Capabilities_Needed__c LIKE '%Dangerous Goods%'
               OR o.SFN_Capabilities_Needed__c LIKE '%Hazardous%'          THEN 1 ELSE 0 END AS [sf_DG],
        CASE WHEN o.SFN_Capabilities_Needed__c LIKE '%Temperature%'
               OR o.SFN_Capabilities_Needed__c LIKE '%Temp Control%'
               OR o.SFN_Capabilities_Needed__c LIKE '%Cold%'               THEN 1 ELSE 0 END AS [sf_TempControl],
        CASE WHEN o.SFN_Capabilities_Needed__c LIKE '%GFSI%'
               OR o.SFN_Capabilities_Needed__c LIKE '%GMP%'                THEN 1 ELSE 0 END AS [sf_GFSI],
        CASE WHEN o.SFN_Capabilities_Needed__c LIKE '%B2B%'                THEN 1 ELSE 0 END AS [sf_B2B],
        CASE WHEN o.SFN_Capabilities_Needed__c LIKE '%Kitting%'            THEN 1 ELSE 0 END AS [sf_Kitting],
        -- NOTE: partitioning by a.Name alone keeps ONE opportunity per company
        -- (latest CloseDate). Do NOT add a region token here to split
        -- multi-selects: widening this key resurrects opportunities the dedup
        -- was discarding (measured 2026-09-28: +1,835 PE in this block — evry
        -- jewels 30 -> 1,010, Death Wish Coffee 0 -> 445), which is a change to
        -- WHICH opps count, not an allocation. To split Part D correctly the
        -- OUTER APPLY must sit OUTSIDE the rn = 1 filter so the winning opp is
        -- chosen first and only ITS region string is split.
        ROW_NUMBER() OVER (
            PARTITION BY a.Name
            ORDER BY o.CloseDate DESC
        )                                                                   AS [rn]
    FROM SalesForceOpportunity o
    JOIN SalesForceAccount a ON a.Id = o.AccountId
    LEFT JOIN salesforceuser b ON a.Implementation_Engineer__c = b.id
    WHERE (TRY_CAST(o.Shipbob_User_ID__c AS BIGINT) IS NULL
           OR TRY_CAST(o.Shipbob_User_ID__c AS BIGINT) = 0)
      AND o.StageName IN (
            'Verbal Commitment', 'Implementation', 'Implementation Pushback',
            'Onboarded', 'WRO Received - No Inventory', 'Closed Won',
            'Inventory Placement', 'Negotiation', 'Needs Analysis', 'Proposal',
            'Confirming Problem', 'Validating Solution', 'Evaluating Business Case',
            'Finalizing Agreement', 'Implementing'
          )
      AND COALESCE(o.Opportunity_Record_Type_Name__c, '') NOT IN ('Contract', 'Freight')
      -- No date filter — stale/future tagged via pipeline_freshness in output
) sf0
    LEFT JOIN dbo.DIM_FulfillmentCenter fc4
        ON (fc4.NearestAirport_Code_SequenceNumber + ' ' + fc4.CenterName) = sf0.FCName
        OR fc4.CenterName = sf0.FCName
WHERE sf0.rn = 1
ORDER BY assignment_type, Region, EstimatedCube DESC;
