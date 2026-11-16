"""trim -> add_pe -> normalize, in ONE pass over the workbook.

    python -m backend.build_export_pipeline
    python -m backend.build_export_pipeline --keep-intermediates
    python -m backend.build_export_pipeline --src <workbook.xlsx>

WHY (2026-11-16)
----------------
These three stages used to be three processes, each reading the whole
~14 MB overlay workbook, changing one or two sheets, and writing the whole
thing back out so the next one could read it again. Measured on the real
gastank_v3_2026-11-16_fully_normalized.xlsx (9 sheets):

    pd.ExcelFile() open                      5.1 s
    read all 9 sheets                       61.7 s   (merchant_mom 41.5, export 19.5)
    write all 9 sheets (xlsxwriter)         68.2 s
    ---------------------------------------------
    one full read+write round trip        ~149  s

merchant_mom (60,831 x 45) and export (6,759 x 191) are ~97% of that; in the
canonical workbook their sheet XML is 138 MB and 63 MB uncompressed against
1.9 MB for every other sheet combined. The three stages were separately measured
at 90-100% serialisation -- trim in particular is a row filter and a column drop,
i.e. essentially no compute at all.

So this module removes TWO full round trips (~4m50s) by keeping the frames in
memory between stages. It changes NO arithmetic: it calls the exact same
functions the standalone scripts call --

    trim_overlay_window.trim_frames(sheets)   -> (sheets, changed)
    add_pe_to_amos_overlay.apply_pe(sheets)   -> sheets
    normalize_over_projected.normalize_frames(sheets)
                                              -> (sheets, audit_df, site_rollup)

-- and writes the same two outputs through normalize_over_projected.write_outputs.
There is deliberately ONE implementation of each stage, shared with the
standalone modules, so the merged and unmerged paths cannot drift apart.

WHAT YOU GIVE UP, AND HOW TO GET IT BACK
----------------------------------------
The two intermediate files are no longer written by default:

    gastank_v3_<date>_amos_all_sites.xlsx   (trim rewrites this IN PLACE)
    gastank_v3_<date>_amos_all_sites_pe.xlsx

Nothing downstream reads either -- normalize was their only consumer -- but they
are a forensic trail this project has leaned on before. `--keep-intermediates`
writes both, which costs back roughly the time this module saves. Use it when a
build looks wrong and you want to see the frames between stages.

ORDER IS LOAD-BEARING. trim MUST run before add_pe: the canonical build carries
a 12-month horizon while the export window is 8 months, and an untrimmed
workbook reaches normalize with out-of-window months that it then leaves
UNCAPPED, after which the exports silently truncate. See the module docstring in
trim_overlay_window.py -- that failure has happened.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backend.gastank_window import describe
from backend.xl_writer import excel_writer
from backend.trim_overlay_window import trim_frames
from backend.add_pe_to_amos_overlay import apply_pe, _open
from backend.normalize_over_projected import normalize_frames, write_outputs

DATA = Path(__file__).resolve().parent.parent / "data"


def _write_workbook(sheets: dict, path: Path, label: str) -> None:
    t0 = time.perf_counter()
    with excel_writer(path, mode="w") as xw:
        for sn, df in sheets.items():
            df.to_excel(xw, sheet_name=str(sn)[:31], index=False)
    print(f"  [{label}] wrote {path.name} "
          f"({path.stat().st_size/1024/1024:.1f} MB, {time.perf_counter()-t0:.1f}s)",
          flush=True)


def run(src: Path, keep_intermediates: bool = False) -> int:
    print(describe(), flush=True)
    if not src.exists():
        print(f"!! MISSING source workbook: {src}", flush=True)
        return 1

    timings: list[tuple[str, float]] = []

    # ---- read ONCE -------------------------------------------------------
    print(f"\n=== reading {src.name}", flush=True)
    t0 = time.perf_counter()
    xl = _open(src)
    sheets = {sn: pd.read_excel(xl, sheet_name=sn) for sn in xl.sheet_names}
    dt = time.perf_counter() - t0
    timings.append(("read", dt))
    print(f"  {len(sheets)} sheets in {dt:.1f}s "
          f"(merchant_mom {sheets['merchant_mom'].shape})", flush=True)

    # ---- stage 1: trim ---------------------------------------------------
    print("\n=== trim", flush=True)
    t0 = time.perf_counter()
    sheets, changed = trim_frames(sheets)
    timings.append(("trim", time.perf_counter() - t0))
    if not changed:
        print("  already within window — nothing to drop", flush=True)
    if keep_intermediates:
        _write_workbook(sheets, src, "trim")   # trim rewrites IN PLACE, as before

    # ---- stage 2: add_pe -------------------------------------------------
    print("\n=== add_pe", flush=True)
    t0 = time.perf_counter()
    sheets = apply_pe(sheets)
    timings.append(("add_pe", time.perf_counter() - t0))
    if keep_intermediates:
        pe_path = src.with_name(src.name.replace("_amos_all_sites",
                                                 "_amos_all_sites_pe"))
        _write_workbook(sheets, pe_path, "add_pe")

    # ---- stage 3: normalize ---------------------------------------------
    print("\n=== normalize_over_projected", flush=True)
    t0 = time.perf_counter()
    sheets, audit_df, site_rollup = normalize_frames(sheets)
    timings.append(("normalize", time.perf_counter() - t0))

    # ---- write ONCE ------------------------------------------------------
    # Derive the output names from the SOURCE filename, not date.today(), so a
    # run that straddles midnight cannot write its output under a different date
    # than the workbook it read.
    stem = src.name.replace("_amos_all_sites.xlsx", "")
    dst = DATA / f"{stem}_fully_normalized.xlsx"
    build_date = stem.replace("gastank_v3_", "")
    audit = DATA / f"over_projected_audit_{build_date}.xlsx"

    t0 = time.perf_counter()
    write_outputs(sheets, audit_df, site_rollup, dst, audit)
    timings.append(("write", time.perf_counter() - t0))

    total = sum(d for _, d in timings)
    print("\n" + "=" * 60)
    print(f"=== TIMING (total {total:.1f}s = {total/60:.1f} min) ===")
    for name, d in timings:
        print(f"  {d:7.1f}s  {name}")
    print("=" * 60)
    print("Saved two full workbook round trips vs running the three steps "
          "separately." if not keep_intermediates else
          "--keep-intermediates: wrote both intermediates, so no round trips saved.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Run trim -> add_pe -> normalize in a single pass.")
    ap.add_argument("--src", default=None,
                    help="overlay workbook (default: "
                         "data/gastank_v3_<today>_amos_all_sites.xlsx)")
    ap.add_argument("--keep-intermediates", action="store_true",
                    help="also write the trimmed and _pe workbooks (forensic "
                         "trail; costs back the time this module saves)")
    args = ap.parse_args()

    src = (Path(args.src) if args.src else
           DATA / f"gastank_v3_{pd.Timestamp.today().date().isoformat()}"
                  f"_amos_all_sites.xlsx")
    return run(src, keep_intermediates=args.keep_intermediates)


if __name__ == "__main__":
    raise SystemExit(main())
