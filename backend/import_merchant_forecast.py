"""Import a merchant-supplied demand plan into data/merchant_supplied_forecast.xlsx.

Currently understands the AMOS H2-2026 layout (received 2026-07-29 via email):
one sheet, three flow blocks (Inbound / On Hand / Outbound). Each block has a
raw pallet-qty header table followed by a "pallet cbm est" table carrying the
CBM-per-pallet factor in col B and month labels, then BASE / PEAK+20% / MAX+15%
scenario rows split CA / PA.

Email context worth keeping with the data:
  - 6-month rolling horizon (was 9); monthly updates promised >= 4 wks ahead
  - Peak/Max are REFERENCE scenarios, not commitments (>= 1 mo notice pledged)
  - Significant volume shifts to the East Coast (PA) before September
  - Pallet conversion: inbound 1.86 CBM/plt; outbound/on-hand 1.54 CBM/plt in
    the sheet (the email says 1.56 for outbound — sheet value wins, delta 1.3%)

Usage:
  python -m backend.import_merchant_forecast "C:\\path\\to\\2026 H2 Forecast Plan -SHIPBOB 2026-07-29.xlsx" [--year 2026]

Writes data/merchant_supplied_forecast.xlsx (sheets: meta, groups, plan) and
copies the source workbook to data/merchant_forecasts/ for provenance.
Consumed by backend.merchant_forecast.apply_merchant_forecast.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import shutil
from datetime import date
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
OUT = DATA / "merchant_supplied_forecast.xlsx"
PROVENANCE_DIR = DATA / "merchant_forecasts"

FLOW_ANCHORS = {"inbound": "inbound", "on hand": "onhand", "outbound": "outbound"}
SCENARIOS = {"BASE": "BASE", "PEAK+20%": "PEAK", "MAX+15%": "MAX"}
CBM_TO_CUFT = 35.3147


def parse_amos(path: Path, year: int) -> pd.DataFrame:
    raw = pd.read_excel(path, sheet_name=0, header=None)
    rows = []
    flow = None
    months: list[str] = []
    cbm = None
    collecting = False
    for _, r in raw.iterrows():
        c0 = str(r[0]).strip() if pd.notna(r[0]) else ""
        if c0.lower() in FLOW_ANCHORS:
            flow = FLOW_ANCHORS[c0.lower()]
            collecting = False
            continue
        if c0.lower().startswith("pallet cbm est"):
            cbm = float(r[1])
            months = [f"{str(v).strip()} {year}" for v in r[2:8] if pd.notna(v)]
            collecting = True
            continue
        if collecting and c0 in SCENARIOS:
            group = str(r[1]).strip()
            vals = [float(v) if pd.notna(v) else 0.0 for v in r[2:2 + len(months)]]
            for mo, plt in zip(months, vals):
                rows.append({
                    "Scenario": SCENARIOS[c0], "Group": group, "Flow": flow,
                    "Month": mo, "Pallets": plt, "CBM_per_pallet": cbm,
                    "Cuft": round(plt * cbm * CBM_TO_CUFT, 1),
                })
        elif collecting and c0 == "" and pd.isna(r[1]):
            collecting = False
    return pd.DataFrame(rows)


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    src = Path(sys.argv[1])
    year = 2026
    for a in sys.argv[2:]:
        if a.startswith("--year"):
            year = int(a.split("=", 1)[1]) if "=" in a else int(sys.argv[sys.argv.index(a) + 1])
    plan = parse_amos(src, year)
    if plan.empty:
        print("parsed 0 rows — layout changed?")
        return 1

    meta = pd.DataFrame([
        ["merchant", "AMOS"],
        ["match_col", "CompanyName"],
        # \bAMOS\b — word boundary so SAMOSA US/UK never match
        ["match_regex", r"\bAMOS\b"],
        ["scenario_default", "BASE"],
        ["source_file", src.name],
        ["received", date.today().isoformat()],
        ["horizon", "6-month rolling (monthly updates promised >= 4 wks ahead)"],
        ["notes", "Peak/Max = reference scenarios, not commitments. East-coast "
                  "(PA) shift before Sep. On-hand plan is authoritative for stock; "
                  "in/out flows are throughput (cross-dock heavy) and are NOT "
                  "flow-consistent with the on-hand series."],
    ], columns=["field", "value"])
    groups = pd.DataFrame([
        ["CA", r"\(CA\)"],
        ["PA", r"\(PA\)"],
    ], columns=["Group", "SiteRegex"])

    PROVENANCE_DIR.mkdir(exist_ok=True)
    shutil.copy2(src, PROVENANCE_DIR / src.name)

    with pd.ExcelWriter(OUT, engine="openpyxl", mode="w") as xw:
        meta.to_excel(xw, sheet_name="meta", index=False)
        groups.to_excel(xw, sheet_name="groups", index=False)
        plan.to_excel(xw, sheet_name="plan", index=False)
    print(f"wrote {OUT.name}: {len(plan)} plan rows "
          f"({plan.Scenario.nunique()} scenarios x {plan.Group.nunique()} groups "
          f"x {plan.Flow.nunique()} flows x {plan.Month.nunique()} months)")
    print(f"provenance copy: {PROVENANCE_DIR / src.name}")

    print("\nBASE on-hand (pallets -> PE-equivalents @60cuft):")
    oh = plan[(plan.Scenario == "BASE") & (plan.Flow == "onhand")]
    p = oh.pivot_table(index="Group", columns="Month", values="Cuft", aggfunc="sum") / 60.0
    print(p[[m for m in oh.Month.unique()]].round(0).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
