r"""
Dumps the raw historical query output to Excel for validation.
Run from project root:
    .venv\Scripts\python.exe -m backend.dump_historical
(must be run as a MODULE - it imports backend.config / backend.db)
"""
import pandas as pd
from backend.config import settings
from backend.db import run_query, load_sql, HISTORY_START_DATE

print("Running historical query (MFA prompt may appear)...")
# '{start_date}' MUST be substituted — an unsubstituted template fails with
# ODBC 241 and returns 0 rows. See the note in db.load_data().
df = run_query(load_sql("historical.sql").replace("{start_date}", HISTORY_START_DATE))

print(f"Rows: {len(df):,}  |  Columns: {list(df.columns)}")
# ASCII only in console output. A U+2192 arrow here raised UnicodeEncodeError
# on a cp1252 Windows console and killed the script BEFORE the to_excel below,
# so this dumper silently never produced a file (2026-12-14).
print(f"Weekstart range: {df['weekstart'].min()} -> {df['weekstart'].max()}")
print(f"Sites: {df['SiteName'].nunique()}")

out = "data/historical_raw.xlsx"
df.to_excel(out, index=False)
print(f"\nSaved to {out}")
