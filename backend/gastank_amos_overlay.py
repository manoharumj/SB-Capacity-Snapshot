"""Run build_gastank_v2 with AMOS@ABE-5 forecast overlay applied.

Monkey-patches load_unit_forecast_merchant() to inject customer-supplied B2B
unit forecasts for AMOS (UserId 370145) at ABE-5 (FC_Id 183). Forward forecast
uses 2025 same-month for Jul-Dec 2026, 2026 actuals for Jan-Feb 2027.

Writes to a fresh temp file then renames to gastank_v2_<today>_amos.xlsx.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
from datetime import datetime, date
import pandas as pd

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
sys.path.insert(0, str(ROOT))

import backend.build_gastank_v2 as build  # noqa

# Customer-supplied AMOS @ ABE-5 monthly B2B forecast (= Total_Forecasted_Units
# since AMOS is B2B-only). Forward forecast: 2025 same-month for Jul-Dec '26,
# 2026 actuals for Jan-Feb '27.
AMOS_UID, AMOS_FC = 370145, 183
AMOS_OVERRIDES = {
    pd.Period('2026-07', 'M'): 4_073_214,   # 2025 Jul
    pd.Period('2026-08', 'M'):   747_120,   # 2025 Aug
    pd.Period('2026-09', 'M'):   784_673,   # 2025 Sep
    pd.Period('2026-10', 'M'): 1_942_043,   # 2025 Oct
    pd.Period('2026-11', 'M'):   787_020,   # 2025 Nov
    pd.Period('2026-12', 'M'):   981_882,   # 2025 Dec
    pd.Period('2027-01', 'M'): 1_468_418,   # 2026 actual
    pd.Period('2027-02', 'M'):   875_867,   # 2026 actual
}

_original_load = build.load_unit_forecast_merchant
def _patched_load():
    lookup = _original_load()
    print(f"\n[OVERLAY] injecting AMOS@ABE-5 forecast (UserId={AMOS_UID}, FC={AMOS_FC})", flush=True)
    print(f"[OVERLAY] {'month':<10s} {'before':>12s} {'after':>12s}", flush=True)
    for month, val in AMOS_OVERRIDES.items():
        key = (AMOS_UID, AMOS_FC, month)
        old = lookup.get(key, 0.0)
        lookup[key] = float(val)
        print(f"[OVERLAY] {str(month):<10s} {old:>12,.0f} {val:>12,}", flush=True)
    return lookup
build.load_unit_forecast_merchant = _patched_load

# Redirect output to a fresh filename to avoid OneDrive lock contention
TS = datetime.now().strftime("%H%M%S")
TEMP_OUT  = ROOT / "data" / f".gastank_writing_amos_{TS}.xlsx"
FINAL_OUT = ROOT / "data" / f"gastank_v2_{date.today().isoformat()}_amos.xlsx"
print(f"[wrapper] OUTPUT_PATH override:", flush=True)
print(f"[wrapper]   was:  {build.OUTPUT_PATH}", flush=True)
print(f"[wrapper]   temp: {TEMP_OUT}", flush=True)
print(f"[wrapper]   final: {FINAL_OUT}", flush=True)
build.OUTPUT_PATH = TEMP_OUT

print(f"\n[wrapper] starting build at {datetime.now()}", flush=True)
rc = build.main()
print(f"[wrapper] build returned: {rc}", flush=True)

if TEMP_OUT.exists():
    sz = TEMP_OUT.stat().st_size / 1024 / 1024
    print(f"[wrapper] temp file: {sz:.1f} MB", flush=True)
    if FINAL_OUT.exists():
        try: FINAL_OUT.unlink()
        except PermissionError as e:
            print(f"[wrapper] cannot replace final: {e} -- keeping temp as snapshot", flush=True)
            sys.exit(0)
    TEMP_OUT.rename(FINAL_OUT)
    print(f"[wrapper] SUCCESS -- snapshot at {FINAL_OUT}", flush=True)
else:
    print(f"[wrapper] FAILED -- no output produced", flush=True)
    sys.exit(1)
