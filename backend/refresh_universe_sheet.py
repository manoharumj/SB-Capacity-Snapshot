"""Refresh ONLY the universe sheet in data/fallback.xlsx from live Synapse.

WHY THIS EXISTS. The full /api/refresh pulls universe live but never writes it
back to Excel — only user_breakdown, merchant_dim, unit_forecast, etc. get
persisted. `build_gastank_v2.load_excel_state()` reads universe FROM
fallback.xlsx, so any site missing from that cached sheet is invisible to the
gastank even when it has live inventory in user_breakdown.

Symptom when it goes stale: a site shows real occupied PE in user_breakdown /
Power BI but 0 (or no row at all) in the gastank export, because
`attach_merchant_attrs` joins on SiteName and can't resolve Region/Code/FCId.

This has now bitten twice:
  - 2026-07-ish: MDW-13, MDW-14, MKE-2, ONT-17, ONT-18 missing
  - 2026-09-14: ATL-14 (135 PE), LTN-2 (291 PE), RTM-2 (694 PE) missing
    — 1,121 PE / 0.42% of network, traced in docs/gastank_v3_investigation_log.md

The first time it was fixed by running this script by hand, which is why it
re-broke: nothing called it on a schedule. It is now invoked as step 1 of
`backend/_refresh_gastank_inputs.py` so the cached sheet can't drift again.

Still runnable standalone:  python -m backend.refresh_universe_sheet
"""
import shutil
import sys
import time
from pathlib import Path

import pandas as pd

from backend.db import run_query, load_sql, EXCEL_FILE
from backend.transform import clean_universe


def refresh_universe(verbose: bool = True) -> int:
    """Query universe.sql live and replace the universe sheet in fallback.xlsx.

    Returns the row count written. Raises on query failure so the caller can
    decide whether a stale universe is tolerable (it usually is — every other
    sheet is still usable — so callers should catch and continue).
    """
    def _say(msg):
        if verbose:
            print(msg, flush=True)

    _say("Running universe.sql (live Synapse)...")
    t0 = time.time()
    universe_raw = run_query(load_sql("universe.sql"))
    _say(f"      {len(universe_raw):,} rows ({time.time()-t0:.1f}s)")

    if universe_raw is None or universe_raw.empty:
        # Empty-guard: never wipe a good sheet on a transient 0-row pull.
        # Mirrors the same guard in db.upsert_inbound_wro_to_excel.
        _say("      !! universe query returned 0 rows — keeping existing sheet")
        return 0

    # Same Hub/Long-Term-Storage drop transform.clean_universe applies at load
    # time, so the cached sheet matches what consumers expect.
    if "FulfillmentCenterTypeDesc" in universe_raw.columns:
        universe_clean = clean_universe(universe_raw.copy())
    else:
        universe_clean = universe_raw.copy()
    _say(f"      after clean_universe: {len(universe_clean):,} rows")

    fallback_path = Path(EXCEL_FILE)
    if not fallback_path.exists():
        _say(f"      !! {fallback_path} not found — skipping universe write")
        return 0

    # MUST hold db._excel_write_lock for the WHOLE copy-modify-rename (2026-11-16).
    #
    # This is a read-modify-write of fallback.xlsx: copy2 the current file, replace
    # one sheet in the copy, swap it back in. Every other writer of this workbook
    # takes _excel_write_lock (db.py upserts, main.py's merchant_pipeline upsert);
    # this one did not. Since _refresh_gastank_inputs runs its six steps 3-way
    # parallel, universe could copy the file, another writer could land its sheet,
    # and the rename here would then silently revert it — a lost update, invisible
    # in the log, on every run. The copy is inside the lock because the snapshot
    # itself is what must be consistent, not just the rename.
    import backend.db as _db
    with _db._excel_write_lock:
        tmp_path = fallback_path.with_suffix(".tmp.xlsx")
        shutil.copy2(fallback_path, tmp_path)
        with pd.ExcelWriter(tmp_path, engine="openpyxl", mode="a",
                            if_sheet_exists="replace") as xw:
            universe_clean.to_excel(xw, sheet_name="universe", index=False)

        try:
            fallback_path.unlink()
            tmp_path.rename(fallback_path)
            _say(f"      universe sheet replaced ({len(universe_clean):,} rows)")
        except PermissionError:
            # fallback.xlsx open in Excel / locked by OneDrive sync.
            alt = fallback_path.with_name("fallback_universe_refreshed.xlsx")
            tmp_path.rename(alt)
            _say(f"      !! {fallback_path.name} is locked (open in Excel?) — "
                 f"wrote to {alt.name} instead; universe NOT updated")
            # Belongs to the PermissionError branch ONLY: 0 means "the caller
            # should report SKIPPED". It briefly sat one level out (2026-11-16,
            # when this block was indented under the lock), which made the success
            # path return 0 too and log "universe SKIPPED" right after "universe
            # sheet replaced (73 rows)". The write was fine; the report was not.
            return 0

    return len(universe_clean)


def _report_sites(site_codes: list[str]) -> None:
    """Print whether specific site codes made it into the cached sheet."""
    try:
        u = pd.read_excel(EXCEL_FILE, sheet_name="universe")
    except Exception as e:
        print(f"  could not re-read universe sheet: {e}", flush=True)
        return
    names = u["SiteName"].astype(str)
    for code in site_codes:
        hits = u[names.str.contains(code, na=False, regex=False)]
        if len(hits):
            r = hits.iloc[0]
            print(f"  {code}: OK  {r['SiteName']}  "
                  f"(TypeId={r.get('FulfillmentCenterTypeId','?')}, "
                  f"Desc={r.get('FulfillmentCenterTypeDesc','?')})", flush=True)
        else:
            print(f"  {code}: still missing", flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    n = refresh_universe()
    if n:
        # The sites that motivated this script, old generation and new.
        print("\nSite check:", flush=True)
        _report_sites(["MDW-13", "MDW-14", "MKE-2", "ONT-17", "ONT-18",
                       "ATL-14", "LTN-2", "RTM-2", "RDG-1"])
