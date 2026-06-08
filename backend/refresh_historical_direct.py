"""Refresh historical sheet directly from Synapse — bypasses the server +
disk cache (which hangs on OneDrive lock for 100+ MB writes).

Incremental: reads max(weekstart) from existing fallback.xlsx historical and
queries from (max - 14 days), to cover the daily-resolution window plus
late-arriving corrections.
"""
import sys, shutil, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
from datetime import datetime, timedelta

import pandas as pd

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
sys.path.insert(0, str(ROOT))

from backend.db import run_query, load_sql, upsert_historical_to_excel  # noqa

DATA = ROOT / "data"
FALLBACK = DATA / "fallback.xlsx"

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp") / p.name
        tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)

print(f"[{datetime.now()}] Reading existing historical to find latest weekstart...", flush=True)
xl = _open(FALLBACK)
hist = pd.read_excel(xl, sheet_name="historical", usecols=["weekstart"])
hist["weekstart"] = pd.to_datetime(hist["weekstart"], errors="coerce")
latest = hist["weekstart"].max()
print(f"  latest weekstart in cache: {latest.date()}", flush=True)

cutoff = max(latest - timedelta(days=14), pd.Timestamp("2023-01-01"))
start_date = cutoff.strftime("%Y-%m-%d")
print(f"  incremental start_date:    {start_date}  (lookback 14 days)", flush=True)
print(f"  cache size: {len(hist):,} rows", flush=True)

print(f"\n[{datetime.now()}] Running historical.sql against Synapse...", flush=True)
t0 = time.perf_counter()
sql = load_sql("historical.sql").replace("{start_date}", start_date)
df = run_query(sql)
elapsed = time.perf_counter() - t0
print(f"  Synapse returned {len(df):,} rows in {elapsed:.1f}s", flush=True)

if "weekstart" in df.columns:
    df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")
    fresh_dates = sorted(set(df["weekstart"].dropna()))
    print(f"  fresh data spans: {fresh_dates[0] if fresh_dates else 'n/a'} to {fresh_dates[-1] if fresh_dates else 'n/a'}", flush=True)
    print(f"  unique sites: {df['SiteName'].nunique() if 'SiteName' in df.columns else 'n/a'}", flush=True)

print(f"\n[{datetime.now()}] Upserting into fallback.xlsx...", flush=True)
t0 = time.perf_counter()
upsert_historical_to_excel(df.copy())
print(f"  Excel upsert done in {time.perf_counter()-t0:.1f}s", flush=True)
print(f"\n[{datetime.now()}] DONE", flush=True)
