select DISTINCT s.ShelfId,
p.Type,
s.FulfillmentCenterId, fc.NearestAirport_Code_SequenceNumber + ' ' + CenterName [FulfillmentCenter],
case when (fc.NearestAirport_Code_SequenceNumber like '%MEL-1%' or fc.NearestAirport_Code_SequenceNumber like '%SYD-1%' or fc.NearestAirport_Code_SequenceNumber like '%SYD-2%') then 'Australia' when fc.NearestAirport_Code_SequenceNumber in ('MAN-1', 'LHR-1', 'BHX-1', 'BRS-1', 'POZ-1', 'AMS-1') then 'UK'
when fc.NearestAirport_Code_SequenceNumber = 'PDX-1' then 'West Coast Region'
when fc.NearestAirport_Code_SequenceNumber = 'DUB-2' then 'UK'
when fc.RegionName in ('Midwest', 'Northeast', 'Southeast', 'Southwest', 'West Coast') then CONCAT(fc.RegionName, ' Region')
else fc.RegionName end as Region,
s.BinNumber, ism.Quantity, ism.BookedQuantity, ism.InventoryId, i.ItemName,du.CompanyName,(i.LengthDec*i.HeightDec*i.WidthDec)*1.00 / 1728 [units_cube],ism.LotNumber,
i.LengthDec,i.WidthDec,i.HeightDec,
case when ism.InventoryId is null or Quantity = 0 then 'Empty' else 'Occupied' end [LocStatus],
i.UserId [ClientId],
convert(date,s.CreatedTimeStamp) [CreatedAt],
right(left(s.BinNumber,10),3) [Aisle], case when len(s.binnumber) = 17 then right(s.binnumber,4) else right(s.binnumber,3) end [Position],
right(left(s.binnumber,12),1) [Elevation], left(s.binnumber,6) [Prefix],
case when left(s.binnumber,6) in ('P-01-V','P-01-T','P-01-F','P-01-S','P-99-D','Z-99-D','P-01-Y','P-02-F') then 1 else 0 end [FlexLocation],
IsReachable,
wz.ZoneTypeName,
wz.ZoneName
from dim_shelf s
left join fact_inventoryamounts ism on s.shelfid = ism.shelfid
left join dim_packagetype p on s.typeid = p.Id
left join fact_item i on i.inventoryid = ism.inventoryid
join dim_warehousezones wz on wz.Warehousezoneid = s.warehousezoneid AND wz.FulfillmentCenterId=s.FulfillmentCenterId
join dim_fulfillmentcenter fc on fc.fulfillmentcenterid = s.fulfillmentcenterid
LEFT JOIN dbo.DIM_User du ON du.UserId=ism.UserId
where s.bintypeid in (1,2)
and s.deleted = 0
and fc.isactive=1
AND fc.IsTestFulfillmentCenter=0
AND s.FulfillmentCenterId=169
and fulfillmentcentertypedesc in ('SFN','Innovation Center')
