"""Refresh ONLY the universe sheet in data/fallback.xlsx from live Synapse.

The full /api/refresh pulls universe live but never writes it back to Excel —
only user_breakdown, merchant_dim, unit_forecast, etc. get persisted. The
gastank build reads universe from fallback.xlsx, so new sites (MDW-14, MKE-2,
ONT-17, MDW-13, ONT-18, etc.) never appear in gastank output.

This script:
  1. Runs the updated universe.sql against Synapse (live)
  2. Atomically replaces the universe sheet in fallback.xlsx
  3. Leaves all other sheets untouched

Run after editing backend/queries/universe.sql or whenever you suspect the
fallback universe sheet is stale vs DIM_FulfillmentCenter.
"""
import sys, shutil, time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from openpyxl import load_workbook

from backend.db import run_query, load_sql, EXCEL_FILE
from backend.transform import clean_universe

print("Running updated universe.sql...", flush=True)
t0 = time.time()
sql = load_sql("universe.sql")
universe_raw = run_query(sql)
print(f"  ← {len(universe_raw):,} rows ({time.time()-t0:.1f}s)", flush=True)

# Apply the same Hub/LTS clean as transform.clean_universe does at load time
universe_clean = clean_universe(universe_raw.copy()) if "FulfillmentCenterTypeDesc" in universe_raw.columns else universe_raw.copy()
print(f"  after clean_universe: {len(universe_clean):,} rows", flush=True)

# Show new sites that weren't there before
TARGETS = ["MDW-13","MDW-14","MKE-2","ONT-17","ONT-18"]
print("\nTarget sites in fresh universe:")
for t in TARGETS:
    hits = universe_clean[universe_clean["SiteName"].astype(str).str.contains(t, na=False, regex=False)]
    if len(hits):
        r = hits.iloc[0]
        print(f"  {t}: ✓ {r['SiteName']}  (TypeId={r.get('FulfillmentCenterTypeId','?')}, Desc={r.get('FulfillmentCenterTypeDesc','?')})")
    else:
        print(f"  {t}: ❌ still missing")

# Write to fallback.xlsx — replace just the universe sheet, preserve others
print(f"\nWriting universe sheet → {EXCEL_FILE}...", flush=True)
fallback_path = Path(EXCEL_FILE)
tmp_path = fallback_path.with_suffix(".tmp.xlsx")
shutil.copy2(fallback_path, tmp_path)

with pd.ExcelWriter(tmp_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as xw:
    universe_clean.to_excel(xw, sheet_name="universe", index=False)

# Atomic swap (Excel may have file locked — fall back gracefully)
try:
    fallback_path.unlink()
    tmp_path.rename(fallback_path)
    print(f"Done: {fallback_path} ({fallback_path.stat().st_size/1024/1024:.1f} MB)", flush=True)
except PermissionError:
    alt = fallback_path.with_name(f"fallback_universe_refreshed.xlsx")
    tmp_path.rename(alt)
    print(f"  ⚠ {fallback_path.name} is locked (open in Excel?) — wrote to {alt.name}", flush=True)
