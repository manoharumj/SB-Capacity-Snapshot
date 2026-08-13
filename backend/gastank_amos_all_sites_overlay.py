"""Run build_gastank_v2 with AMOS forecast overlay at ALL of his sites
(not just ABE-5). Same methodology as gastank_amos_overlay.py — prior-year-
same-month outbound — but extended to ONT-11, ABE-5, ONT-7, ABE-3, ONT-1.

Source: v3 mass-balance cache (data/.gastank_v2_cache/hist_inbound.pkl) has
AMOS's actual outbound by (site, month) for the last 12 months. Use:
  - Jul-Dec 2026 forward forecast = 2025-same-month actual outbound
  - Jan-Feb 2027 forecast = 2026-Jan / 2026-Feb actual outbound

This overrides the Analytics-DB unit_forecast_merchant values which are
causing the Nov '26 spike (AMOS @ ONT-11 jumped 8.8K → 30.3K PE in one month
because the model's Nov outbound forecast was abnormally low).
"""
import sys, pickle
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
from datetime import datetime, date
import pandas as pd

ROOT = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity")
sys.path.insert(0, str(ROOT))

import backend.build_gastank_v2 as build  # noqa

AMOS_UID = 370145
# FCID lookup per CLAUDE.md / universe + earlier data
AMOS_FCS = {
    247: "ONT-11 San Bernardino",
    183: "ABE-5 Wind Gap 2",
    182: "ONT-7 Riverside",
    75:  "ABE-3 Bethlehem 3",
    10:  "ONT-1 Moreno Valley",
}

# Build the override map from v3 cache: outbound by (UserId, FC_Id, future_month)
# = 2025-same-month-prior-year actual (or 2026 actual for Jan/Feb 2027)
print(f"Loading v3 cache (hist_inbound.pkl with Outbound_Units column)...", flush=True)
v3 = pickle.load(open(ROOT / "data" / ".gastank_v2_cache" / "hist_inbound.pkl", "rb"))
amos = v3[v3["UserId"] == AMOS_UID].copy()
amos["MonthPeriod"] = amos["MonthStart"] if hasattr(amos["MonthStart"].iloc[0], "year") else pd.PeriodIndex(amos["MonthStart"], freq="M")

# Build a per-(FC, MonthPeriod) outbound map for prior-year lookup
def _get(fc, year, month):
    """Return outbound units for AMOS @ FC at (year, month). 0 if missing."""
    target = pd.Period(f"{year}-{month:02d}", freq="M")
    row = amos[(amos["FulfillmentCenterId"] == fc) & (amos["MonthPeriod"] == target)]
    if len(row): return float(row["Outbound_Units"].iloc[0])
    return 0.0

# Forward months (period objects to match build_gastank_v2's expectations).
# Derived from GASTANK_TODAY so the overlay window can never drift out of step
# with the build it is overlaying — see backend/gastank_window.py.
from backend.gastank_window import forward_periods, describe
print(describe(), flush=True)
FORWARD = [(p.year, p.month) for p in forward_periods()]

OVERRIDES = {}  # (uid, fc, month_period) -> units
for fc, site_name in AMOS_FCS.items():
    print(f"\n[OVERLAY] AMOS @ {site_name} (FC {fc}):", flush=True)
    for (y, m) in FORWARD:
        # Prior-year-same-month: Aug '26 <- Aug '25; Jan '27 <- Jan '26. The old
        # code special-cased 2027 -> 2026; y-1 reproduces both branches exactly
        # and keeps working as the window rolls.
        src_y = y - 1
        val = _get(fc, src_y, m)
        period = pd.Period(f"{y}-{m:02d}", freq="M")
        OVERRIDES[(AMOS_UID, fc, period)] = val
        print(f"  {y}-{m:02d}  ← {src_y}-{m:02d} actual = {val:>12,.0f}", flush=True)

# Monkey-patch the loader
_original_load = build.load_unit_forecast_merchant
def _patched_load():
    lookup = _original_load()
    overrides_applied = 0
    for key, val in OVERRIDES.items():
        lookup[key] = val
        overrides_applied += 1
    print(f"\n[OVERLAY] applied {overrides_applied} overrides across {len(AMOS_FCS)} AMOS sites", flush=True)
    return lookup
build.load_unit_forecast_merchant = _patched_load

# Redirect output to a fresh filename
TS = datetime.now().strftime("%H%M%S")
TEMP_OUT  = ROOT / "data" / f".gastank_writing_amos_all_{TS}.xlsx"
FINAL_OUT = ROOT / "data" / f"gastank_v2_{date.today().isoformat()}_amos_all_sites.xlsx"
print(f"\n[wrapper] OUTPUT_PATH override:", flush=True)
print(f"[wrapper]   temp:  {TEMP_OUT}", flush=True)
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
            print(f"[wrapper] cannot replace final: {e} — keeping temp", flush=True); sys.exit(0)
    TEMP_OUT.rename(FINAL_OUT)
    print(f"[wrapper] SUCCESS — snapshot at {FINAL_OUT}", flush=True)
else:
    print(f"[wrapper] FAILED — no output produced", flush=True)
    sys.exit(1)
