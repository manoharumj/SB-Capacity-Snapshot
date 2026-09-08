"""Trim a gastank overlay workbook to the canonical export month window.

WHY: the canonical build carries HORIZON_MONTHS=12 (for the Network Planner)
but the export chain — add_pe -> normalize_over_projected -> momentum ->
growth_split, plus the OL2 comparison — is an 8-month window. If the overlay
workbook is fed to add_pe untrimmed, the out-of-window months survive into
normalize_over_projected, which then leaves them UNCAPPED, and the exports
silently truncate instead of erroring. That failure has bitten this chain
before; it used to be patched up by an ad-hoc inline snippet on each refresh,
which is exactly the kind of step that gets skipped. This makes it a real,
re-runnable chain step.

Two sheet shapes are handled:
  * LONG  (`site_mom`, `merchant_mom`): a `Month` column -> filter rows.
  * WIDE  (`region_summary`, `site_summary`, `export`): columns named
    "<Metric> <Mon YYYY>" (e.g. "Out Source Nov 2026") -> drop columns whose
    trailing month token falls outside the window. Columns with no month token
    (identity/among-them `SiteName`, `UserId`, `Bucket`) are always kept.
Every other sheet is copied through unchanged.

Window comes from backend.gastank_window (GASTANK_TODAY-derived), so this can
never disagree with the build it is trimming.

Run:  python -m backend.trim_overlay_window <workbook.xlsx> [--dry-run]
      (defaults to data/gastank_v3_<today>_amos_all_sites.xlsx)
"""
import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd

from backend.gastank_window import month_labels, describe, NOW_LABEL

DATA = Path(__file__).resolve().parent.parent / "data"
LONG_SHEETS = ("site_mom", "merchant_mom")
_MONTH_TOKEN = re.compile(r"([A-Z][a-z]{2} \d{4})$")


def _keep_column(col: str, allowed: set[str]) -> bool:
    """Keep identity columns and in-window month columns; drop the rest."""
    s = str(col)
    if s == NOW_LABEL or s.endswith(" " + NOW_LABEL):
        return True
    m = _MONTH_TOKEN.search(s)
    if not m:
        return True          # no month token -> identity/metadata column
    return m.group(1) in allowed


def trim(path: Path, dry_run: bool = False) -> int:
    labels = month_labels()
    allowed = set(labels)
    print(describe(), flush=True)
    print(f"[trim] {path.name}", flush=True)
    if not path.exists():
        print(f"[trim] MISSING: {path}", flush=True)
        return 1

    out: dict[str, pd.DataFrame] = {}
    changed = False

    # Context-managed: an unclosed pd.ExcelFile keeps a Windows file handle open
    # and makes the path.unlink() below fail with WinError 32 — which the
    # --dry-run path never reaches, so it hides in testing. Reading each sheet
    # FROM the open handle also parses the workbook once instead of once per
    # sheet (18 MB x ~6 sheets).
    with pd.ExcelFile(path) as xl:
        sheets = list(xl.sheet_names)
        for sheet in sheets:
            df = pd.read_excel(xl, sheet_name=sheet)
            before = df.shape

            if sheet in LONG_SHEETS and "Month" in df.columns:
                found = list(pd.unique(df["Month"].astype(str)))
                df = df[df["Month"].astype(str).isin(allowed)].copy()
                dropped = [m for m in found if m not in allowed]
                if dropped:
                    changed = True
                    print(f"  {sheet:<16} rows {before[0]:>7,} -> {len(df):>7,} "
                          f"(dropped months: {', '.join(dropped)})", flush=True)
                missing = [m for m in labels if m not in found]
                if missing:
                    print(f"  {sheet:<16} !! window months ABSENT from source: "
                          f"{', '.join(missing)}", flush=True)
            else:
                keep = [c for c in df.columns if _keep_column(c, allowed)]
                if len(keep) != len(df.columns):
                    changed = True
                    cut = [str(c) for c in df.columns if c not in keep]
                    toks = sorted({_MONTH_TOKEN.search(c).group(1) for c in cut
                                   if _MONTH_TOKEN.search(c)})
                    print(f"  {sheet:<16} cols {before[1]:>4} -> {len(keep):>4} "
                          f"(dropped {len(cut)} cols for: {', '.join(toks)})", flush=True)
                    df = df[keep]

            out[sheet] = df

    if not changed:
        print("[trim] already within window — nothing to do", flush=True)
        return 0
    if dry_run:
        print("[trim] --dry-run: not writing", flush=True)
        return 0

    tmp = path.with_name(f".{path.stem}.trimming.xlsx")
    with pd.ExcelWriter(tmp, engine="openpyxl", mode="w") as xw:
        for sheet, df in out.items():
            df.to_excel(xw, sheet_name=sheet, index=False)
    path.unlink()
    tmp.rename(path)
    print(f"[trim] rewrote {path.name} ({path.stat().st_size/1024/1024:.1f} MB)",
          flush=True)
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    target = (Path(args[0]) if args
              else DATA / f"gastank_v3_{date.today().isoformat()}_amos_all_sites.xlsx")
    raise SystemExit(trim(target, dry_run=dry))
