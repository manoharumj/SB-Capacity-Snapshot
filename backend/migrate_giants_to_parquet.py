"""One-time migration: move the two giant sheets out of fallback.xlsx into
parquet sidecars, then rebuild fallback.xlsx WITHOUT them.

WHY: every upsert_*_to_excel opens fallback.xlsx with openpyxl mode='a',
which deserializes the ENTIRE workbook (all 10 sheets) into Cell objects just
to replace one small sheet. The two giants — user_breakdown (~7.5M cells) and
unit_forecast_merchant (~8.9M cells) — make that a 5-7 GB transient spike on
every upsert. Under memory pressure (or a mid-write Modern-Standby trim) the
process gets OS-killed with no Python traceback. Moving the giants to parquet
sidecars shrinks fallback.xlsx to small sheets so every upsert is cheap.

SAFETY: uses openpyxl read_only/write_only STREAMING so this migration never
builds the giant in-memory cell graph it's trying to eliminate. Run with the
laptop on AC and standby disabled (powercfg /change standby-timeout-ac 0).

Idempotent: if a sidecar already exists it is overwritten; the rebuild always
drops the giant sheets from the xlsx.
"""
import sys, shutil, tempfile
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd
import openpyxl

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
EXCEL_FILE = ROOT / "data" / "fallback.xlsx"
SIDECAR_DIR = ROOT / "data" / "cache"
SIDECAR_DIR.mkdir(parents=True, exist_ok=True)

GIANT_SHEETS = ["user_breakdown", "unit_forecast_merchant"]


def _stream_sheet_to_df(wb, sheet_name):
    """Read one sheet from a read_only workbook into a DataFrame by streaming
    rows (no full-workbook Cell object graph)."""
    if sheet_name not in wb.sheetnames:
        print(f"  [skip] sheet '{sheet_name}' not in workbook", flush=True)
        return None
    ws = wb[sheet_name]
    rows = ws.iter_rows(values_only=True)
    try:
        header = list(next(rows))
    except StopIteration:
        return pd.DataFrame()
    data = [r for r in rows]
    df = pd.DataFrame(data, columns=header)
    return df


print(f"Opening {EXCEL_FILE.name} (read_only stream)...", flush=True)
wb = openpyxl.load_workbook(EXCEL_FILE, read_only=True, data_only=True)
all_sheets = list(wb.sheetnames)
print(f"  sheets: {all_sheets}", flush=True)

# ── 1. Stream each giant sheet → parquet sidecar ──
for name in GIANT_SHEETS:
    print(f"\nStreaming '{name}' → parquet...", flush=True)
    df = _stream_sheet_to_df(wb, name)
    if df is None:
        print(f"  '{name}' absent — skipping", flush=True)
        continue
    out = SIDECAR_DIR / f"{name}.pkl"
    df.to_pickle(out)
    print(f"  wrote {out.name}: {len(df):,} rows × {len(df.columns)} cols "
          f"({out.stat().st_size/1024/1024:.1f} MB)", flush=True)

# ── 2. Rebuild fallback.xlsx WITHOUT the giants (write_only streaming) ──
keep_sheets = [s for s in all_sheets if s not in GIANT_SHEETS]
print(f"\nRebuilding fallback.xlsx with {len(keep_sheets)} small sheets "
      f"(dropping {GIANT_SHEETS})...", flush=True)
print(f"  keep: {keep_sheets}", flush=True)

wbw = openpyxl.Workbook(write_only=True)
for name in keep_sheets:
    ws_src = wb[name]
    ws_dst = wbw.create_sheet(title=name)
    n = 0
    for row in ws_src.iter_rows(values_only=True):
        ws_dst.append(list(row))
        n += 1
    print(f"  copied '{name}': {n:,} rows", flush=True)
wb.close()

tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", dir=EXCEL_FILE.parent)
tmp.close()
wbw.save(tmp.name)
wbw.close()

# Verify the rebuilt file opens + lacks the giants before swapping
_check = openpyxl.load_workbook(tmp.name, read_only=True)
new_sheets = list(_check.sheetnames)
_check.close()
assert all(g not in new_sheets for g in GIANT_SHEETS), f"rebuild still has giants: {new_sheets}"
assert all(k in new_sheets for k in keep_sheets), f"rebuild missing sheets: {new_sheets}"

shutil.move(tmp.name, EXCEL_FILE)
print(f"\nDone. fallback.xlsx rebuilt: {EXCEL_FILE.stat().st_size/1024/1024:.1f} MB "
      f"(was ~73 MB), sheets={new_sheets}", flush=True)
print(f"Sidecars in {SIDECAR_DIR}:", flush=True)
for p in sorted(SIDECAR_DIR.glob("*.pkl")):
    print(f"  {p.name}: {p.stat().st_size/1024/1024:.1f} MB", flush=True)
