"""Audit hist_inbound coverage for top-N storage merchants.

For each merchant ranked by current stored cube, compare:
   - 12-mo hist_outbound (units shipped)  ← what we know they shipped
   - 12-mo hist_inbound  (units received) ← what gastank uses for organic_in baseline

If a merchant ships large quantities but hist_inbound shows ~0, they receive via
a non-WRO channel (B2B truckload / cross-dock) and the gastank's inbound model
is silently projecting them to drain. Same pathology as AMOS.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

xl = _open(DATA / "fallback.xlsx")

# 1) Top merchants by current stored cube (across all sites)
print("Loading user_breakdown...", flush=True)
ub = pd.read_excel(xl, sheet_name="user_breakdown")
ub["weekstart"] = pd.to_datetime(ub["weekstart"])
latest_per_site = ub.groupby("SiteName")["weekstart"].max().reset_index()
latest_per_site.columns = ["SiteName", "latest_w"]
ub_latest = ub.merge(latest_per_site, on="SiteName")
ub_latest = ub_latest[ub_latest["weekstart"] == ub_latest["latest_w"]]
merchant_cube = ub_latest.groupby("UserId").agg(
    cube=("Product_cube_stored","sum"),
    units=("units_stored","sum"),
    locs=("loc_count","sum"),
    n_sites=("SiteName","nunique"),
).reset_index()
merchant_cube["PE"] = merchant_cube["cube"] / 60

md = pd.read_excel(xl, sheet_name="merchant_dim")[["UserId","CompanyName","Fin_segment","PlanningCategory"]]
merchant_cube = merchant_cube.merge(md, on="UserId", how="left")
top20 = merchant_cube.sort_values("cube", ascending=False).head(20)
print(f"Top 20 merchants: {len(top20)}", flush=True)

# 2) For each, get hist_outbound and hist_inbound totals
print("Loading hist_outbound, hist_inbound...", flush=True)
ho = pd.read_excel(xl, sheet_name="hist_outbound")
hi = pd.read_excel(xl, sheet_name="hist_inbound")

ho_by_uid = ho.groupby("UserId").agg(
    out_units_12mo=("Outbound_Units","sum"),
    out_months=("MonthStart","nunique"),
    out_sites=("SiteName","nunique"),
).reset_index()
hi_by_uid = hi.groupby("UserId").agg(
    in_units_12mo=("Inbound_Units","sum") if "Inbound_Units" in hi.columns else ("UserId","count"),
    in_months=("MonthStart","nunique") if "MonthStart" in hi.columns else ("UserId","count"),
    in_sites=("SiteName","nunique") if "SiteName" in hi.columns else ("UserId","count"),
    in_rows=("UserId","count"),
).reset_index()

audit = top20.merge(ho_by_uid, on="UserId", how="left").merge(hi_by_uid, on="UserId", how="left")
for c in ["out_units_12mo","in_units_12mo","out_months","in_months","in_rows"]:
    audit[c] = audit[c].fillna(0)

# 3) Coverage ratio: how much of outbound is "covered" by recorded inbound
audit["in_coverage_pct"] = (audit["in_units_12mo"] / audit["out_units_12mo"].replace(0, pd.NA) * 100).fillna(0)
audit["status"] = audit["in_coverage_pct"].apply(
    lambda p: "DRAIN BUG" if p < 30 else "RISKY" if p < 70 else "OK"
)

# 4) Print
print(f"\n{'='*130}")
print(f"{'AUDIT — hist_inbound coverage for top-20 storage merchants'}")
print(f"{'='*130}")
print(f"{'Rank':<4} {'UserId':>7} {'Merchant':<32} {'Segment':<14} {'PE stored':>9} {'OUT 12mo':>11} {'IN 12mo':>11} {'IN rows':>7} {'cov %':>6}  Status")
print("-" * 130)
for i, r in audit.iterrows():
    name = (r["CompanyName"] or f"UID{r['UserId']}")[:32]
    seg = str(r["Fin_segment"])[:14]
    rank = str(audit.index.get_loc(i) + 1)
    print(f"{rank:<4} {int(r['UserId']):>7} {name:<32} {seg:<14} {r['PE']:>9,.0f} "
          f"{r['out_units_12mo']:>11,.0f} {r['in_units_12mo']:>11,.0f} {int(r['in_rows']):>7} "
          f"{r['in_coverage_pct']:>5.0f}%  {r['status']}")

# 5) Summary stats
print(f"\n{'='*130}")
drain_bugs = audit[audit["status"] == "DRAIN BUG"]
risky    = audit[audit["status"] == "RISKY"]
print(f"DRAIN BUG (<30% coverage):  {len(drain_bugs):>2}  — {', '.join(drain_bugs['CompanyName'].astype(str).str[:25])}")
print(f"RISKY (30-70% coverage):    {len(risky):>2}  — {', '.join(risky['CompanyName'].astype(str).str[:25])}")
print(f"OK (>=70% coverage):        {len(audit) - len(drain_bugs) - len(risky):>2}")

# 6) Network-wide impact: PE storage held by DRAIN BUG merchants
drain_PE = drain_bugs["PE"].sum()
total_PE = audit["PE"].sum()
print(f"\nDRAIN BUG share of top-20 PE: {drain_PE:,.0f} / {total_PE:,.0f} = {100*drain_PE/total_PE:.0f}%")
print(f"(These merchants will be incorrectly projected to drain in gastank.)")

# 7) Save full audit
out_path = DATA / f"hist_inbound_audit_{pd.Timestamp.now().date().isoformat()}.csv"
audit_full = merchant_cube.merge(ho_by_uid, on="UserId", how="left").merge(hi_by_uid, on="UserId", how="left")
for c in ["out_units_12mo","in_units_12mo","out_months","in_months","in_rows"]:
    audit_full[c] = audit_full[c].fillna(0)
audit_full["in_coverage_pct"] = (audit_full["in_units_12mo"] / audit_full["out_units_12mo"].replace(0, pd.NA) * 100).fillna(0)
audit_full = audit_full.sort_values("cube", ascending=False)
audit_full.to_csv(out_path, index=False)
print(f"\nFull audit (all {len(audit_full)} merchants) written: {out_path.name}")
