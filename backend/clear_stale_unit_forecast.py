"""
Run this ONCE to clear the stale unit_forecast sheet from fallback.xlsx.
After running, restart uvicorn — the BG loader will repopulate it from Analytics DB.
"""
import pandas as pd
from pathlib import Path
import shutil, tempfile

xl = Path("data/fallback.xlsx")
if not xl.exists():
    print("fallback.xlsx not found")
    exit()

# Read all sheets except unit_forecast
import openpyxl
wb = openpyxl.load_workbook(xl)
sheets = wb.sheetnames
print(f"Sheets in fallback.xlsx: {sheets}")

if "unit_forecast" not in sheets:
    print("unit_forecast sheet not found — nothing to clear")
    exit()

# Remove the stale sheet
del wb["unit_forecast"]
wb.save(xl)
print("unit_forecast sheet removed. Restart uvicorn to re-seed from Analytics DB.")
