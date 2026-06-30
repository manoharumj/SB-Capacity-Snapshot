"""Rebuild hist_outbound from the fresh merchant_fc_week.pkl.

Why not the canonical hist_outbound_units.sql pull: (1) the Synapse firewall is
flapping on the current egress IP (40615), and (2) that query's active-merchant
cohort keys off YESTERDAY's Fact_InventoryDailySnapshot — when that snapshot
isn't populated the cohort is empty and the query returns 0 rows (which silently
collapsed every merchant to 'deadwood' in the prior build).

merchant_fc_week is the same shipped-units source at (UserId × FC × WeekStart)
grain with a 12-month active cohort. Summing its Outbound_Units_Total to monthly
yields an equivalent (arguably broader/cleaner) hist_outbound. Shipment_Count is
unused by build_gastank_v2, so it's set to the week-count.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import pandas as pd
from backend.build_gastank_v2 import _normalize_history, _cache_path

mfw_path = _cache_path("merchant_fc_week")
out_path = _cache_path("hist_outbound")

mfw = pd.read_pickle(mfw_path)
print(f"merchant_fc_week: {len(mfw):,} rows", flush=True)
print(f"  WeekStart range: {pd.to_datetime(mfw['WeekStart']).min().date()} -> {pd.to_datetime(mfw['WeekStart']).max().date()}", flush=True)

# Product shipments only (exclude packaging-material rows, matching shipped-units).
# IsPackagingMat is a STRING "No"/"Yes" — NOT 0/1 or bool, so match on the value.
is_pkg = mfw["IsPackagingMat"].astype(str).str.strip().str.lower().isin(["yes", "y", "1", "true"])
prod = mfw[~is_pkg].copy()
print(f"  product rows (IsPackagingMat=No): {len(prod):,}  (packaging rows excluded: {int(is_pkg.sum()):,})", flush=True)

prod["MonthStart"] = pd.to_datetime(prod["WeekStart"]).dt.to_period("M").dt.to_timestamp()
g = (prod.groupby(["UserId", "FulfillmentCenterId", "SiteName", "MonthStart"], dropna=False)
         .agg(Outbound_Units=("Outbound_Units_Total", "sum"),
              Shipment_Count=("WeekStart", "nunique"))
         .reset_index())

print(f"\nreconstructed hist_outbound: {len(g):,} rows", flush=True)
if len(g) == 0:
    print("RESULT: EMPTY — merchant_fc_week had no product outbound. Aborting.", flush=True)
    sys.exit(2)

g = _normalize_history(g, "Outbound_Units")
g.to_pickle(out_path)
print(f"  WROTE {len(g):,} rows -> {out_path}", flush=True)
print(f"  MonthStart range: {g['MonthStart'].min()} -> {g['MonthStart'].max()}", flush=True)
print(f"  distinct UserIds: {g['UserId'].nunique()}  FCs: {g['FulfillmentCenterId'].nunique()}", flush=True)
print(f"  total Outbound_Units (12mo): {g['Outbound_Units'].sum():,.0f}", flush=True)
# per-month totals for a quick seasonality eyeball
mm = g.groupby("MonthStart")["Outbound_Units"].sum()
print("  monthly totals:", flush=True)
for m, v in mm.items():
    print(f"    {m}  {v:>14,.0f}", flush=True)
print("RESULT: OK", flush=True)
