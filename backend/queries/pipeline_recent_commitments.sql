-- Recent pipeline commitments — WITHOUT the live-inventory exclusion.
--
-- WHY THIS EXISTS (2026-08-31). merchant_pipeline.sql's #liveAtSite / #liveInRegion
-- exclusion drops a merchant from the pipeline output the instant they have ANY
-- inventory at a site (no minimum-quantity threshold — one pallet is enough).
-- That's correct for merchant_pipeline's other consumers (slotting, planning
-- reconciliation, pipeline dashboards all want "not yet live" to mean exactly
-- that). But it also means a merchant's full SF/JIRA-committed size vanishes
-- from the ONLY source build_gastank_v2.py's NEW_LITE_PIPELINE_RAMP reads,
-- on the same refresh the merchant goes live — before the ramp (which exists
-- specifically to bridge "committed to 1,500 pallets, only received 10 so
-- far") ever gets a chance to apply. Case that surfaced this: Baerskin/DIV
-- Brand (UserId 421758), committed 1,500 PE, went live at EWR-9 with ~10
-- pallets and immediately projected at ~5 PE instead.
--
-- This query intentionally skips that exclusion. It is used ONLY to feed the
-- ramp target (build_gastank_v2.py); the pipeline_only bucket and the monthly
-- committed-inbound layer correctly keep reading the live-filtered
-- merchant_pipeline data, since a merchant who already has inventory should
-- not get a pipeline_only lump-sum or a second additive monthly layer.
--
-- Per (UserId, Region) — NOT per UserId alone (fixed 2026-09-04, see below) —
-- GREATEST(SF-computed PEs, JIRA ticket pallets/SKUs) — same "greater of SF
-- vs ticket" framing used everywhere else in this codebase — plus the
-- winning source's commitment date, so the engine can measure ramp progress
-- against a clock. The engine then applies each region's committed cube only
-- to the merchant's current-state FC(s) that fall in that SAME region.
--
-- REGION GRAIN BUG (found 2026-09-04 via Baerskin/DIV Brand, UserId 421758):
-- the original version of this query grouped by UserId alone, summing ALL of
-- a merchant's open Site Access tickets network-wide. Baerskin has TWO real
-- tickets — SCO-39871 (Midwest Region, 1,500 pallets, filed first) and
-- SCO-41947 (Northeast Region, 2,000 pallets, for their actual EWR-9 launch)
-- — and the UserId-only grain summed them to 3,500 and floored the WHOLE
-- amount onto EWR-9 alone, even though 1,500 of it was a different-region
-- commitment Baerskin has no current inventory against. merchant_pipeline.sql's
-- own #ticketdata/#sfoppdata already group by (UserId, Region) for exactly
-- this reason (documented there as the SF-vs-JIRA-region-label-mismatch
-- fix) — this query now matches that grain instead of re-introducing the bug.
--
-- Same stage/status filters as merchant_pipeline.sql (Canceled tickets and
-- non-pipeline SF stages excluded) so this can't resurrect a genuinely dead
-- or abandoned commitment — only "open or recently-closing, but not yet (or
-- only partially) received."

SET NOCOUNT ON;

-- JIRA side (same filters + region normalization as merchant_pipeline.sql's #ticketdata)
IF OBJECT_ID('tempdb.dbo.#ticket_commit') IS NOT NULL DROP TABLE #ticket_commit;
CREATE TABLE #ticket_commit WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT
    TRY_CAST(SiteAccessRequest_UserId AS BIGINT)               AS [UserId],
    CASE
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('West Region')                         THEN 'West Coast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Netherlands','Poland')                 THEN 'Europe'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Midwest Region')                       THEN 'Midwest'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Northeast Region')                     THEN 'Northeast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Southeast Region')                     THEN 'Southeast'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Southwest Region')                     THEN 'Southwest'
        WHEN TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200)) IN ('Canada','Toronto(CA)','Vancouver(CA)')  THEN 'Canada'
        ELSE TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200))
    END                                                          AS [Region],
    SUM(TRY_CAST(SiteAccessRequest_TotalPallet AS FLOAT))      AS [ticket_PEs],
    SUM(TRY_CAST(SiteAccessRequest_NumberOf_SKUs AS FLOAT))    AS [ticket_SKUs],
    TRY_CONVERT(DATE, MIN(SiteAccessRequest_InventoryArrival)) AS [ticket_arrival_date],
    MIN(created)                                                AS [ticket_created_date]
FROM sco.FACT_JiraSCOPSTickets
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

-- SF side — identical PE-fix formula as merchant_pipeline.sql (lines ~330-357),
-- copied verbatim for consistency, minus the live-exclusion join. Region comes
-- straight from o.Region_s__c (same field + normalization #sfoppdata uses) —
-- no FC-name join needed.
IF OBJECT_ID('tempdb.dbo.#sf_commit') IS NOT NULL DROP TABLE #sf_commit;
CREATE TABLE #sf_commit WITH (HEAP, DISTRIBUTION=HASH(UserId)) AS
SELECT
    TRY_CAST(o.Shipbob_User_ID__c AS BIGINT)                    AS [UserId],
    CASE
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('West Region','West')                          THEN 'West Coast'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Netherlands','Poland')                        THEN 'Europe'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Midwest Region')                              THEN 'Midwest'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Northeast Region','North East')               THEN 'Northeast'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Southeast Region','South East')               THEN 'Southeast'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Southwest Region','South West')               THEN 'Southwest'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Canada','Toronto(CA)','Vancouver(CA)')        THEN 'Canada'
        ELSE TRY_CAST(o.Region_s__c AS NVARCHAR(200))
    END                                                          AS [Region],
    MAX(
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
      END
    )                                                            AS [sf_PEs],
    MAX(TRY_CAST(o.Expected_Inventory_Arrival_Date__c AS DATE))  AS [sf_arrival_date],
    MAX(TRY_CAST(o.LastModifiedDate AS DATETIME))                AS [sf_last_modified]
FROM SalesForceOpportunity o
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
  AND TRY_CAST(o.Shipbob_User_ID__c AS BIGINT) IS NOT NULL
GROUP BY
    TRY_CAST(o.Shipbob_User_ID__c AS BIGINT),
    CASE
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('West Region','West')                          THEN 'West Coast'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Netherlands','Poland')                        THEN 'Europe'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Midwest Region')                              THEN 'Midwest'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Northeast Region','North East')               THEN 'Northeast'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Southeast Region','South East')               THEN 'Southeast'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Southwest Region','South West')               THEN 'Southwest'
        WHEN TRY_CAST(o.Region_s__c AS NVARCHAR(200)) IN ('Canada','Toronto(CA)','Vancouver(CA)')        THEN 'Canada'
        ELSE TRY_CAST(o.Region_s__c AS NVARCHAR(200))
    END;

-- Combine: take the GREATER of SF vs JIRA PER (UserId, Region); keep the
-- winning source's date (fall back to the other source's date if null).
-- Joining on Region too (not just UserId) is the whole point of this fix —
-- a Midwest ticket must never be allowed to out-compete or blend with a
-- Northeast SF opp for the same merchant.
SELECT
    COALESCE(t.UserId, s.UserId)                                  AS [UserId],
    COALESCE(t.Region, s.Region)                                  AS [Region],
    CASE WHEN COALESCE(s.sf_PEs, 0) >= COALESCE(t.ticket_PEs, 0)
         THEN COALESCE(s.sf_PEs, 0) ELSE COALESCE(t.ticket_PEs, 0) END AS [committed_PEs],
    CASE WHEN COALESCE(s.sf_PEs, 0) >= COALESCE(t.ticket_PEs, 0)
         THEN COALESCE(s.sf_arrival_date, t.ticket_arrival_date)
         ELSE COALESCE(t.ticket_arrival_date, s.sf_arrival_date) END  AS [committed_arrival_date],
    CASE WHEN COALESCE(s.sf_PEs, 0) >= COALESCE(t.ticket_PEs, 0)
         THEN 'salesforce' ELSE 'jira' END                          AS [committed_source]
FROM #ticket_commit t
FULL OUTER JOIN #sf_commit s ON s.UserId = t.UserId AND s.Region = t.Region
WHERE COALESCE(t.ticket_PEs, 0) > 0 OR COALESCE(s.sf_PEs, 0) > 0;
