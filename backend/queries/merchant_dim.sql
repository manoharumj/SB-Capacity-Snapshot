-- Merchant dimension — one row per active UserId with full enrichment
-- Joined to capacity dashboard via UserId from user_breakdown query
SET NOCOUNT ON;

WITH
merchant_segmentation AS
(
    SELECT a.userid,
    a.merchantSegment [Fin_segment]
    FROM fin.DIM_MerchantSegmentation a
    WHERE toMonth = (SELECT MAX(tomonth) FROM fin.DIM_MerchantSegmentation)
    AND merchantSegment <> 'Merchant Plus'
),
product_catalog AS
(
    SELECT
    m.UserId,
    COUNT(CASE WHEN m.Categorization_HazmatClass IS NOT NULL AND TRY_CAST(m.Categorization_HazmatClass AS INT)>0 THEN 1 END) [hazcount],
    COUNT(CASE WHEN t.GMP_GFSI IN (1) THEN 1 END) [GMP_count]
    FROM Hist_Mongo_ProductCatalog.tbl_variant_metadata m WITH (NOLOCK)
    LEFT JOIN sco.DIM_TaxonomyInformation t WITH (NOLOCK)
        ON t.Id = TRY_CAST(m.Categorization_CategoryPath AS INT)
    WHERE m.DWIsCurrent=1
    GROUP BY m.UserId
),
ipp_flag AS
(
    SELECT DISTINCT UserId
    FROM Hist_ShipbobLive.dbo_CustomerPreferenceTable
    WHERE DWIsCurrent = 1
    AND CustomerPreferenceTypeId = 246
),
tenure AS
(
    SELECT UserId, MIN(SnapshotDate) [Min_snapdate]
    FROM fact_inventorydailysnapshot
    WHERE BinTypeId IN (1,2)
    GROUP BY UserId
),
parent_account AS
(
    SELECT
        PUI.externaluserid AS ParentUserID,
        PO.NAME AS ParentAccountName,
        CUI.externaluserid AS ChildUserIDChild,
        CO.NAME AS ChildAccountName
    FROM [Hist_OneID].[dbo_organization] PO
        JOIN [Hist_OneID].[dbo_organization] CO
            ON CO.ParentId = PO.Id
            AND PO.dwiscurrent = 1 AND CO.dwiscurrent = 1
            AND PO.Isdeleted = 0 AND CO.IsDeleted = 0
        JOIN [Hist_OneID].[dbo_useridentity] PUI
            ON PO.OwnerId = PUI.identityid
            AND PUI.dwiscurrent = 1 AND PUI.IsDeleted = 0
        JOIN [Hist_OneID].[dbo_useridentity] CUI
            ON CO.OwnerId = CUI.identityid
            AND CUI.dwiscurrent = 1 AND CUI.IsDeleted = 0
    WHERE PO.externalorgtypeid = 1
    AND PO.pricingoverride IS NULL AND PO.billingoverride IS NULL
    AND PO.parentid IS NULL AND PO.Id <> '23620'
)
SELECT DISTINCT
    du.UserId,
    du.CompanyName,
    du.Email,
    CASE WHEN ipf.UserId IS NOT NULL THEN 'IPP' ELSE 'Non-IPP' END          AS Ipp_flag,
    CASE WHEN du.UserId=323936 THEN 'TikTok' ELSE ms.Fin_segment END        AS Fin_segment,
    CASE WHEN pc.hazcount  > 1 THEN 'Hazmat'     ELSE 'Non Hazmat' END      AS Hazmat_flag,
    CASE WHEN pc.GMP_count > 1 THEN 'GFSI+'      ELSE 'Non GFSI+' END      AS [GMP_GFSI_flag],
    t.Min_snapdate,
    CASE
        WHEN DATEDIFF(MONTH, t.Min_snapdate, GETDATE()) = 0              THEN 'Current Month'
        WHEN DATEDIFF(MONTH, t.Min_snapdate, GETDATE()) BETWEEN 1 AND 3  THEN '0-3 Months Ago'
        WHEN DATEDIFF(MONTH, t.Min_snapdate, GETDATE()) BETWEEN 4 AND 6  THEN '3-6 Months Ago'
        ELSE 'More than 6 Months Ago'
    END                                                                      AS Merchant_Tenure,
    fpc.L1Category,
    fpc.PlanningCategory,
    CASE WHEN pa.ParentAccountName IS NULL THEN 'No parent'
         ELSE pa.ParentAccountName END                                       AS Parent_Account,
    du.SupportManagerName
FROM dbo.DIM_User du
    JOIN dbo.Fact_InventoryAmounts fa
        ON fa.UserId = du.UserId
    JOIN dbo.DIM_FulfillmentCenter fc
        ON fc.FulfillmentCenterId = fa.FulfillmentCenterID
    LEFT JOIN ipp_flag ipf           ON ipf.UserId          = du.UserId
    LEFT JOIN merchant_segmentation ms ON ms.userid         = du.UserId
    LEFT JOIN product_catalog pc     ON pc.userid           = du.UserId
    LEFT JOIN tenure t               ON t.userid            = du.UserId
    LEFT JOIN sco.forecast_productcategory fpc ON fpc.userid = du.UserId
    LEFT JOIN parent_account pa      ON pa.ChildUserIDChild  = du.UserId
WHERE fc.IsActive = 1
    AND fc.IsTestFulfillmentCenter = 0
    AND fc.FulfillmentCenterTypeDesc IN ('SFN', 'Innovation Center')
    AND fa.Deleted = 0
    AND fa.ShelfID > 1
