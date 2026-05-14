-- dim_user_names.sql
-- Broad CompanyName lookup from DIM_User. The narrower merchant_dim.sql
-- excludes users without active inventory at SFN/IC FCs (pipeline-only,
-- hub-only, churned merchants), leaving their CompanyName blank in any join.
-- This file always returns the name as long as DIM_User has it.
--
-- Scope: every UserId in DIM_User with a non-empty CompanyName who has had
-- ANY non-deleted inventory record (Fact_InventoryAmounts) regardless of FC
-- type. That's broader than merchant_dim's filter and catches the merchants
-- the user flagged as showing blank in the gastank v2 export.

SET NOCOUNT ON;

SELECT
    du.UserId,
    du.CompanyName
FROM dbo.DIM_User du
WHERE du.CompanyName IS NOT NULL
  AND LTRIM(RTRIM(du.CompanyName)) <> ''
  AND EXISTS (
      SELECT 1
      FROM dbo.Fact_InventoryAmounts fa
      WHERE fa.UserId = du.UserId
        AND fa.Deleted = 0
  )
OPTION (LABEL = 'CapacityDash:DimUserNames:v1');
