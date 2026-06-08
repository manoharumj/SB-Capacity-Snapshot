"""Swap fallback.xlsx hist_inbound sheet to v2 (mass-balance) + patch gastank.

Three steps:
  1. Write hist_inbound_v2_test.xlsx into fallback.xlsx's hist_inbound sheet
     (gastank reads UserId/FC/SiteName/MonthStart/Inbound_Units — v2 has all
     of those plus diagnostic extras which are harmless).
  2. Patch backend/build_gastank_v2.py to load hist_inbound_v2.sql going
     forward (so future refreshes use the mass-balance query).
  3. Delete data/.gastank_v2_cache/hist_inbound.pkl so the next build re-reads
     the freshly-written hist_inbound sheet instead of the stale cache.
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
from openpyxl import load_workbook

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
DATA = ROOT / "data"
FALLBACK = DATA / "fallback.xlsx"
V2_TEST  = DATA / "hist_inbound_v2_test.xlsx"
CACHE_DIR = DATA / ".gastank_v2_cache"

# ── 1) Replace hist_inbound sheet in fallback.xlsx with v2 results ──
print(f"[1/3] Loading v2 from {V2_TEST.name}...", flush=True)
v2 = pd.read_excel(V2_TEST)
print(f"      {len(v2):,} rows, {v2['UserId'].nunique():,} merchants", flush=True)

print(f"      Reading existing fallback.xlsx (this takes ~30s on OneDrive)...", flush=True)
sheets = {}
with pd.ExcelFile(FALLBACK) as xl:
    for sn in xl.sheet_names:
        sheets[sn] = pd.read_excel(xl, sheet_name=sn)
print(f"      Loaded {len(sheets)} sheets", flush=True)

# Backup original hist_inbound for sanity rollback
orig_in = sheets.get("hist_inbound")
if orig_in is not None:
    print(f"      Original hist_inbound: {len(orig_in):,} rows, {orig_in['UserId'].nunique():,} merchants", flush=True)
    backup_path = DATA / "hist_inbound_v1_backup.xlsx"
    orig_in.to_excel(backup_path, index=False)
    print(f"      v1 backed up to {backup_path.name}", flush=True)

sheets["hist_inbound"] = v2
print(f"      hist_inbound replaced — write back to fallback.xlsx (slow OneDrive write)...", flush=True)

# Atomic write (write to temp, then rename)
TMP = FALLBACK.with_suffix(".swap.xlsx")
with pd.ExcelWriter(TMP, engine="openpyxl") as xw:
    for sn, df in sheets.items():
        df.to_excel(xw, sheet_name=sn[:31], index=False)
print(f"      Temp written, swapping into canonical...", flush=True)
shutil.move(TMP, FALLBACK)
print(f"      [OK] fallback.xlsx updated", flush=True)

# ── 2) Patch build_gastank_v2.py to load hist_inbound_v2.sql ──
print(f"\n[2/3] Patching build_gastank_v2.py...", flush=True)
gv2 = ROOT / "backend" / "build_gastank_v2.py"
src = gv2.read_text(encoding="utf-8")
# The _DATASOURCES tuple has ("hist_inbound", "hist_inbound_units.sql", ...) or similar
# Find the right one and swap. Actually it uses hist_inbound.sql currently.
old = '"hist_inbound", "hist_inbound.sql"'
new = '"hist_inbound", "hist_inbound_v2.sql"'
if old in src:
    src = src.replace(old, new)
    gv2.write_text(src, encoding="utf-8")
    print(f"      [OK] swapped: {old}  →  {new}", flush=True)
else:
    print(f"      [WARN] '{old}' not found — checking other patterns...", flush=True)
    # Try alternate patterns
    import re
    m = re.search(r'"hist_inbound"\s*,\s*"hist_inbound[^"]*"', src)
    if m:
        print(f"      Found: {m.group(0)} — please patch manually", flush=True)

# ── 3) Invalidate the gastank's SQL cache ──
print(f"\n[3/3] Invalidating gastank SQL cache...", flush=True)
cache_file = CACHE_DIR / "hist_inbound.pkl"
if cache_file.exists():
    cache_file.unlink()
    print(f"      [OK] deleted {cache_file.name} — next gastank build will re-pull from Synapse", flush=True)
else:
    print(f"      [SKIP] {cache_file.name} not found (already clean)", flush=True)

print(f"\nDONE. Next gastank build will use the mass-balance hist_inbound.", flush=True)
print(f"Run: python -m backend.build_gastank_v2", flush=True)
