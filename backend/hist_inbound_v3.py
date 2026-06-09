"""hist_inbound_v3 — cross-database mass balance with Analytics-DB outbound actuals.

Improves on v2 by replacing the small-parcel-only outbound source
(dw.Fact_Shipment) with the COMPLETE outbound (B2B + D2C) from the Analytics
DB's unit_forecast_merchant table. Captures B2B truckload shipments that
bypass dw.Fact_Shipment, fixing the systemic understatement for B2B-heavy
merchants (AMOS, Vuori, RYZE, etc.).

Formula unchanged: Inbound = ΔInv + (Actual_B2B + Actual_D2C)

Three queries (two DBs):
  1. Synapse: inventory totals at 13 month boundaries → ΔInv (existing v2 logic)
  2. Analytics DB: monthly aggregated Actual_B2B + Actual_D2C
  3. Pandas: merge + mass balance + clamp non-negative

Caches the result into data/.gastank_v2_cache/hist_inbound.pkl so the next
build_gastank_v2 run picks it up automatically. Also writes the v3 sample to
data/hist_inbound_v3_test.xlsx for diff inspection.
"""
import sys, time, shutil, pickle
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
sys.path.insert(0, str(ROOT))

from backend.db import run_query, run_analytics_query  # noqa

DATA = ROOT / "data"
CACHE_DIR = DATA / ".gastank_v2_cache"

# ── Synapse: inventory boundaries (same as v2, drop the outbound section) ──
SYNAPSE_SQL = r"""
SET NOCOUNT ON;

IF OBJECT_ID('tempdb..#month_dates') IS NOT NULL DROP TABLE #month_dates;
CREATE TABLE #month_dates
WITH (HEAP, DISTRIBUTION = ROUND_ROBIN) AS
            SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,   0, GETDATE())), MONTH(DATEADD(MONTH,   0, GETDATE())), 1) AS DATE) AS BoundaryDate
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -1, GETDATE())), MONTH(DATEADD(MONTH,  -1, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -2, GETDATE())), MONTH(DATEADD(MONTH,  -2, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -3, GETDATE())), MONTH(DATEADD(MONTH,  -3, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -4, GETDATE())), MONTH(DATEADD(MONTH,  -4, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -5, GETDATE())), MONTH(DATEADD(MONTH,  -5, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -6, GETDATE())), MONTH(DATEADD(MONTH,  -6, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -7, GETDATE())), MONTH(DATEADD(MONTH,  -7, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -8, GETDATE())), MONTH(DATEADD(MONTH,  -8, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH,  -9, GETDATE())), MONTH(DATEADD(MONTH,  -9, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH, -10, GETDATE())), MONTH(DATEADD(MONTH, -10, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH, -11, GETDATE())), MONTH(DATEADD(MONTH, -11, GETDATE())), 1) AS DATE)
UNION ALL   SELECT CAST(DATEFROMPARTS(YEAR(DATEADD(MONTH, -12, GETDATE())), MONTH(DATEADD(MONTH, -12, GETDATE())), 1) AS DATE);

IF OBJECT_ID('tempdb..#inv_boundary') IS NOT NULL DROP TABLE #inv_boundary;
CREATE TABLE #inv_boundary
WITH (HEAP, DISTRIBUTION = HASH(UserId)) AS
SELECT
    fis.SnapshotDate,
    fi.UserId,
    fis.FulfillmentCenterId,
    SUM(CAST(fis.Quantity AS BIGINT)) AS InventoryUnits
FROM dbo.Fact_InventoryDailySnapshot fis
JOIN dbo.FACT_Item fi  ON fi.InventoryId = fis.InventoryId
JOIN #month_dates md   ON md.BoundaryDate = fis.SnapshotDate
WHERE fis.Quantity > 0
  AND fi.UserId IS NOT NULL
  AND fi.UserId <> 323936
GROUP BY fis.SnapshotDate, fi.UserId, fis.FulfillmentCenterId;

SELECT
    b.UserId,
    b.FulfillmentCenterId,
    fc.NearestAirport_Code_SequenceNumber + ' ' + fc.CenterName AS SiteName,
    b.SnapshotDate,
    b.InventoryUnits
FROM #inv_boundary b
JOIN dbo.DIM_FulfillmentCenter fc ON fc.FulfillmentCenterId = b.FulfillmentCenterId
WHERE fc.FulfillmentCenterTypeId IN (1, 2)
  AND fc.IsTestFulfillmentCenter  = 0
OPTION (LABEL = 'CapacityDash:HistInboundV3:InvOnly:v1');

DROP TABLE #month_dates;
DROP TABLE #inv_boundary;
"""

# ── Analytics DB: monthly Actuals (B2B + D2C) — directly from source tables ──
# unit_forecast_merchant.sql aliases these as `forecast_b2b` (B2B) and
# `dbo.Upo_Forecast_table` (D2C). It scopes to last 14 days + next 26 weeks;
# we need 13 months of past data instead, so query the sources directly with
# our own time window.
ANALYTICS_SQL = r"""
SELECT
    UserId                                                AS UserID,
    FulfillmentCenterId                                   AS FC_Id,
    DATEFROMPARTS(YEAR([Date]), MONTH([Date]), 1)         AS MonthStart,
    SUM(ISNULL(Actual_B2B, 0))                            AS Actual_B2B,
    SUM(ISNULL(Actual_D2C, 0))                            AS Actual_D2C,
    SUM(ISNULL(Actual_B2B, 0) + ISNULL(Actual_D2C, 0))    AS Actual_Total
FROM (
    -- B2B actuals
    SELECT b.[Date], b.FulfillmentCenterId, b.UserId,
           b.quantity AS Actual_B2B, 0 AS Actual_D2C
    FROM forecast_b2b b
    WHERE b.[Date] >= DATEFROMPARTS(
            YEAR(DATEADD(MONTH,-13,GETDATE())),
            MONTH(DATEADD(MONTH,-13,GETDATE())), 1)
      AND b.[Date] <  CAST(GETDATE() AS DATE)
      AND b.UserId IS NOT NULL
    UNION ALL
    -- D2C actuals
    SELECT u.[Date], u.FulfillmentCenterId, u.UserId,
           0 AS Actual_B2B, (ISNULL(u.Units_B,0) + ISNULL(u.Units_NB,0)) AS Actual_D2C
    FROM dbo.Upo_Forecast_table u
    WHERE u.[Date] >= DATEFROMPARTS(
            YEAR(DATEADD(MONTH,-13,GETDATE())),
            MONTH(DATEADD(MONTH,-13,GETDATE())), 1)
      AND u.[Date] <  CAST(GETDATE() AS DATE)
      AND u.UserId IS NOT NULL
) src
GROUP BY UserId, FulfillmentCenterId,
         DATEFROMPARTS(YEAR([Date]), MONTH([Date]), 1);
"""

# ── 1) Run Synapse query ──
print(f"[{pd.Timestamp.now()}] running inventory-boundary query on Synapse...", flush=True)
t0 = time.perf_counter()
inv = run_query(SYNAPSE_SQL)
print(f"  Synapse returned {len(inv):,} rows in {time.perf_counter()-t0:.1f}s", flush=True)
inv["SnapshotDate"] = pd.to_datetime(inv["SnapshotDate"])

# ── 2) Run Analytics DB query ──
print(f"[{pd.Timestamp.now()}] running actuals query on Analytics DB...", flush=True)
t0 = time.perf_counter()
act = run_analytics_query(ANALYTICS_SQL)
print(f"  Analytics returned {len(act):,} rows in {time.perf_counter()-t0:.1f}s", flush=True)
act["MonthStart"] = pd.to_datetime(act["MonthStart"])

# ── 3) Compute mass balance in pandas ──
print(f"[{pd.Timestamp.now()}] computing mass balance...", flush=True)
# Self-join inventory: each row joined to next-month row by (UserId, FC)
inv = inv.rename(columns={"InventoryUnits": "Start_Inv_Units"})
inv_next = inv.rename(columns={
    "SnapshotDate":  "NextSnapshotDate",
    "Start_Inv_Units": "End_Inv_Units",
})
inv["NextSnapshotDate"] = inv["SnapshotDate"] + pd.DateOffset(months=1)
merged = inv.merge(
    inv_next[["UserId","FulfillmentCenterId","NextSnapshotDate","End_Inv_Units"]],
    on=["UserId","FulfillmentCenterId","NextSnapshotDate"],
    how="left",
)
merged["End_Inv_Units"] = merged["End_Inv_Units"].fillna(0).astype(int)
merged["Delta_Inv_Units"] = merged["End_Inv_Units"] - merged["Start_Inv_Units"]
# Use SnapshotDate AS MonthStart for join with actuals
merged = merged.rename(columns={"SnapshotDate":"MonthStart"})
# Drop the future-projection row (current month, no end-of-month inv yet)
today_month = pd.Timestamp.today().to_period("M").to_timestamp()
merged = merged[merged["MonthStart"] < today_month]

# Join Analytics actuals
out = merged.merge(
    act.rename(columns={"UserID":"UserId","FC_Id":"FulfillmentCenterId"})[
        ["UserId","FulfillmentCenterId","MonthStart","Actual_B2B","Actual_D2C","Actual_Total"]],
    on=["UserId","FulfillmentCenterId","MonthStart"],
    how="left",
)
for c in ["Actual_B2B","Actual_D2C","Actual_Total"]:
    out[c] = out[c].fillna(0).astype(int)

# Mass balance: Inbound = ΔInv + Actual_Total (clamped non-negative)
out["Outbound_Units"] = out["Actual_Total"]
raw = out["Delta_Inv_Units"] + out["Actual_Total"]
out["Inbound_Units"] = raw.clip(lower=0)

# Select schema that matches v2 (so downstream consumers keep working)
final = out[["UserId","FulfillmentCenterId","SiteName","MonthStart",
             "Start_Inv_Units","End_Inv_Units","Delta_Inv_Units",
             "Actual_B2B","Actual_D2C","Outbound_Units","Inbound_Units"]]
print(f"  final rows: {len(final):,}, merchants: {final['UserId'].nunique():,}", flush=True)
print(f"  total Inbound_Units 12mo: {final['Inbound_Units'].sum():,.0f}", flush=True)

# ── 4) Diff against v2 for the audit list ──
audit = [
    (327896, "BetterMe Inc."),       (370145, "AMOS SWEETS INC."),
    (220214, "Our Place"),            (390625, "True Classic Tees"),
    (375247, "Clean Simple Eats"),    (228447, "RYZE"),
    (219650, "Dossier"),              (383426, "Vuori Clothing"),
    (269976, "Petlab Co"),            (356420, "Hint, Inc."),
    (314261, "Aroma360"),             (315935, "BRUCE+BOLT LLC"),
    (411254, "Love in Faith"),        (268218, "Wholesome Goods"),
    (234240, "Bloom Nu LLC"),         (368308, "Arrae-US"),
]
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)
v2 = pd.read_excel(_open(DATA/"hist_inbound_v2_test.xlsx"))

print(f"\n{'='*90}")
print(f"v3 vs v2 inbound (12mo total)")
print(f"{'='*90}")
print(f"{'UserId':>7} {'Merchant':<26} {'v2 IN':>14} {'v3 IN':>14} {'lift':>9}")
print("-" * 90)
for uid, name in audit:
    v2_u = float(v2[v2["UserId"]==uid]["Inbound_Units"].sum())
    v3_u = float(final[final["UserId"]==uid]["Inbound_Units"].sum())
    lift = f"{v3_u/v2_u:.2f}x" if v2_u > 0 else ("∞" if v3_u > 0 else "-")
    print(f"{uid:>7} {name:<26} {v2_u:>14,.0f} {v3_u:>14,.0f} {lift:>9}")

# ── 5) Save: cache pickle + sample xlsx ──
out_xlsx = DATA / "hist_inbound_v3_test.xlsx"
final2 = final.copy(); final2['MonthStart'] = pd.to_datetime(final2['MonthStart']).dt.to_period('M') if hasattr(final2['MonthStart'].iloc[0], 'date') else final2['MonthStart']
# write xlsx with datetime, but cache with Period
final.to_excel(out_xlsx, index=False)
print(f"\nv3 sample written: {out_xlsx.name}  ({out_xlsx.stat().st_size/1024:.0f} KB)")

cache_file = CACHE_DIR / "hist_inbound.pkl"
# Gastank expects MonthStart as Period('M') (same as hist_outbound cache).
# xlsx already written above with datetime — keep that for diff inspection;
# convert in-memory copy to Period for the pickle.
final_cache = final.copy()
final_cache["MonthStart"] = pd.to_datetime(final_cache["MonthStart"]).dt.to_period("M")
with open(cache_file, "wb") as f:
    pickle.dump(final_cache, f)
print(f"Cached to: {cache_file}  (gastank will use this on next build)")
