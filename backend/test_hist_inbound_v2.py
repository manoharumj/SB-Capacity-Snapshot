"""Run hist_inbound_v2.sql against Synapse, diff against v1 for DRAIN BUG merchants.

Three checks:
  1. v2 captures real inbound for merchants where v1 (WRO-only) shows ~0
  2. v2 doesn't over-inflate for well-covered merchants (True Classic, RYZE, Vuori)
  3. v2 doesn't return negative or absurd values
"""
import sys, time, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
sys.path.insert(0, str(ROOT))
from backend.db import run_query, load_sql  # noqa

DATA = ROOT / "data"

# ── 1) Run v2 against Synapse ──
print(f"[{pd.Timestamp.now()}] running hist_inbound_v2.sql against Synapse...", flush=True)
t0 = time.perf_counter()
v2 = run_query(load_sql("hist_inbound_v2.sql"))
elapsed = time.perf_counter() - t0
print(f"  v2 returned {len(v2):,} rows in {elapsed:.1f}s", flush=True)
print(f"  v2 cols: {list(v2.columns)}", flush=True)

# Sanity
v2["MonthStart"] = pd.to_datetime(v2["MonthStart"])
neg = (v2["Inbound_Units"] < 0).sum()
print(f"  negative Inbound_Units: {neg}  (expected 0 — query clamps)", flush=True)
print(f"  date range: {v2['MonthStart'].min().date()} to {v2['MonthStart'].max().date()}", flush=True)
print(f"  unique merchants: {v2['UserId'].nunique():,}", flush=True)
print(f"  total Inbound_Units across all rows: {v2['Inbound_Units'].sum():,.0f}", flush=True)

# ── 2) Load v1 from existing fallback.xlsx ──
def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)
xl = _open(DATA / "fallback.xlsx")
v1 = pd.read_excel(xl, sheet_name="hist_inbound")
v1["MonthStart"] = pd.to_datetime(v1["MonthStart"])
print(f"\n[v1 from fallback.xlsx] {len(v1):,} rows, {v1['UserId'].nunique():,} merchants")

# ── 3) Diff for the audit list ──
audit_list = [
    (327896, "BetterMe Inc.",        "DRAIN BUG"),
    (370145, "AMOS SWEETS INC.",     "RISKY"),
    (220214, "Our Place",            "DRAIN BUG"),
    (390625, "True Classic Tees",    "OK"),
    (375247, "Clean Simple Eats",    "DRAIN BUG"),
    (228447, "RYZE",                 "OK"),
    (219650, "Dossier",              "DRAIN BUG"),
    (383426, "Vuori Clothing",       "OK"),
    (269976, "Petlab Co",            "DRAIN BUG"),
    (356420, "Hint, Inc.",           "DRAIN BUG"),
    (314261, "Aroma360",             "DRAIN BUG"),
    (315935, "BRUCE+BOLT LLC",       "DRAIN BUG"),
    (411254, "Love in Faith",        "DRAIN BUG"),
    (268218, "Wholesome Goods",      "DRAIN BUG"),
    (234240, "Bloom Nu LLC",         "DRAIN BUG"),
    (368308, "Arrae-US",             "DRAIN BUG"),
]

def _sum(df, uid):
    return float(df[df["UserId"]==uid]["Inbound_Units"].sum())

print(f"\n{'='*100}")
print(f"v2 vs v1 inbound coverage (12mo total units)")
print(f"{'='*100}")
print(f"{'UserId':>7} {'Merchant':<28} {'Old status':<10} {'v1 IN units':>14} {'v2 IN units':>14} {'lift':>10}")
print("-" * 100)
recovered_drains = 0
for uid, name, status in audit_list:
    v1_u = _sum(v1, uid)
    v2_u = _sum(v2, uid)
    if v1_u > 0:
        lift = f"{(v2_u/v1_u):.1f}x"
    elif v2_u > 0:
        lift = "∞ (v1=0)"
        if status == "DRAIN BUG":
            recovered_drains += 1
    else:
        lift = "-"
    print(f"{uid:>7} {name:<28} {status:<10} {v1_u:>14,.0f} {v2_u:>14,.0f} {lift:>10}")

print(f"\n{'='*100}")
print(f"DRAIN BUG merchants RESOLVED (v2 now shows non-zero): {recovered_drains} of 12")
print(f"{'='*100}")

# ── 4) Save v2 to a temp file for later upsert (don't write fallback.xlsx yet) ──
out_path = DATA / "hist_inbound_v2_test.xlsx"
v2.to_excel(out_path, index=False)
print(f"\nv2 sample written: {out_path}  ({out_path.stat().st_size/1024:.0f} KB)")
print("\nIf the numbers look right, run swap_hist_inbound_v2.py to:")
print("  1. Replace hist_inbound sheet in fallback.xlsx with v2 results")
print("  2. Patch build_gastank_v2.py to load hist_inbound_v2.sql going forward")
print("  3. Invalidate gastank's SQL cache so next build picks up the new data")
