"""Standalone refresh of the gastank's backend inputs (no OOM-prone server).
Order: universe → user_breakdown (current state — the key one) → merchant_dim
→ inbound_wro → merchant_pipeline → unit_forecast_merchant. Reuses
backend.main/backend.db query+coerce+upsert logic so behaviour matches the
endpoints. Connect-resilient (imports _resilient_connect) to survive the
rotating-egress firewall.

universe goes FIRST and was added 2026-09-14: it's the site dimension every
other sheet joins against, and nothing in the operational path used to refresh
it (/api/refresh pulls it live but never persists it; this script didn't touch
it at all). A stale universe sheet makes new sites invisible to the gastank
even when they have live inventory — ATL-14/LTN-2/RTM-2 were silently dropping
1,121 PE. See backend/refresh_universe_sheet.py for the full history.
"""
import sys, gc, time
from concurrent.futures import ThreadPoolExecutor
import backend._resilient_connect  # patches pyodbc.connect FIRST
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import pandas as pd
from backend.db import (
    load_sql, run_query, run_analytics_query,
    upsert_unit_forecast_merchant_to_excel, upsert_inbound_wro_to_excel,
    upsert_user_breakdown_to_excel, upsert_merchant_dim_to_excel,
)
from backend.main import _dedup_pipeline, _upsert_pipeline_to_excel

PIPE_NUM = ["SKUs", "SPM", "PEs", "EstimatedCube",
            "Exp_Pallet_Locs", "Exp_Shelf_Locs", "Exp_Bin_Locs",
            "FulfillmentCenterId", "D2C_SPM", "B2B_SPM", "UPO",
            "needs_hazmat", "needs_tempControl", "needs_gfsi", "needs_DG",
            "is_B2B", "needs_kitting", "needs_extra_storage",
            "ticket_count", "sf_opp_count", "PeakVolume", "Probability",
            "isHeroSite", "site_active_merchant_count"]


def refresh_universe():
    print("\n[1/6] universe (site dimension) — querying Synapse...", flush=True)
    from backend.refresh_universe_sheet import refresh_universe as _ru
    n = _ru(verbose=True)
    print(f"      universe DONE ({n:,} rows)" if n else
          "      universe SKIPPED (empty pull or locked file — using cached sheet)",
          flush=True)


def refresh_user_breakdown():
    print("\n[2/6] user_breakdown (current state) — querying Synapse...", flush=True)
    df = run_query(load_sql("user_breakdown.sql"))
    if "weekstart" in df.columns:
        df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")
    print(f"      {len(df):,} rows — upserting to sidecar...", flush=True)
    upsert_user_breakdown_to_excel(df.copy())
    del df; gc.collect()
    print("      user_breakdown DONE", flush=True)


def refresh_merchant_dim():
    print("\n[3/6] merchant_dim — querying Synapse...", flush=True)
    df = run_query(load_sql("merchant_dim.sql"))
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    if "Min_snapdate" in df.columns:
        df["Min_snapdate"] = pd.to_datetime(df["Min_snapdate"], errors="coerce").dt.strftime("%Y-%m-%d")
    print(f"      {len(df):,} rows — upserting...", flush=True)
    upsert_merchant_dim_to_excel(df.copy())
    print("      merchant_dim DONE", flush=True)


def refresh_inbound_wro():
    print("\n[4/6] inbound_wro — querying Synapse...", flush=True)
    df = run_query(load_sql("inbound_wro.sql"))
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
    print(f"      {len(df):,} rows — upserting (full-replace)...", flush=True)
    upsert_inbound_wro_to_excel(df)
    print("      inbound_wro DONE", flush=True)


def refresh_pipeline():
    print("\n[5/6] merchant_pipeline — querying Synapse (SF+JIRA)...", flush=True)
    df = run_query(load_sql("merchant_pipeline.sql"))
    for col in ["accessdate", "expected_arrival", "TicketCreatedDate"]:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce").dt.strftime("%Y-%m-%d")
    for col in PIPE_NUM:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    if "pipeline_freshness" in df.columns:
        df["pipeline_freshness"] = df["pipeline_freshness"].fillna("Unknown")
    df = _dedup_pipeline(df)
    print(f"      {len(df):,} rows (deduped) — upserting to fallback...", flush=True)
    _upsert_pipeline_to_excel(df.copy())
    print("      merchant_pipeline DONE", flush=True)


def refresh_ufm():
    print("\n[6/6] unit_forecast_merchant — querying Analytics DB...", flush=True)
    df = run_analytics_query(load_sql("unit_forecast_merchant.sql"))
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
    for col in ["Actual_B2B_Units", "Forecasted_B2B_Units", "Actual_D2C_Units",
                "Forecasted_D2C_Units", "Total_Forecasted_Units", "Total_Actual_Units"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    if "Forecasted_B2B_Units" in df.columns and "Forecasted_D2C_Units" in df.columns:
        df["Total_Forecasted_Units"] = df["Forecasted_B2B_Units"] + df["Forecasted_D2C_Units"]
    if "Actual_B2B_Units" in df.columns and "Actual_D2C_Units" in df.columns:
        df["Total_Actual_Units"] = df["Actual_B2B_Units"] + df["Actual_D2C_Units"]
    print(f"      {len(df):,} rows — merging into sidecar pickle...", flush=True)
    upsert_unit_forecast_merchant_to_excel(df.copy())
    del df; gc.collect()
    print("      unit_forecast_merchant DONE", flush=True)


# Concurrency for the six input refreshes (2026-09-28).
#
# WHY: the six steps are fully independent — each queries a different source and
# writes a different sheet/sidecar, and nothing here reads what another writes.
# Run serially they took ~13 min, which was the single largest block of a ~35 min
# chain, and almost all of it is waiting on Synapse rather than computing.
#
# WHY 3 AND NOT 6: two of the six are heavyweight — user_breakdown (~200K rows)
# and unit_forecast_merchant (~1.15M rows, merged into a 173 MB sidecar). Capping
# the pool bounds both peak memory and the number of simultaneous ODBC
# connections. The big sidecar merges cannot overlap anyway: write_big_sheet_merge
# takes db._excel_write_lock, as do all the small-sheet xlsx upserts, so every
# WRITE in this script is already serialised for free — only the queries overlap.
# CLAUDE.md documents a historical OS-kill OOM in this area, but that was openpyxl
# deserialising a whole workbook (5-7 GB transient), not DataFrames of this size.
#
# TOKEN WARM-UP IS LOAD-BEARING: auth is ActiveDirectoryInteractive. The first
# connection may need to mint a token, and firing six of those at once risks
# concurrent interactive-auth attempts. One cheap serial query warms the MSAL
# cache so the pool's connections all reuse it.
#
# Tasks are submitted longest-first so the two heavy ones start immediately and
# the short ones fill in behind them. Note that log lines from the six steps now
# INTERLEAVE; the per-step timing table at the end is the readable summary.
MAX_PARALLEL = 3


def _run_one(fn):
    """Run one refresh, returning (name, error_or_None, seconds)."""
    t0 = time.perf_counter()
    try:
        fn()
        return fn.__name__, None, time.perf_counter() - t0
    except Exception as e:
        print(f"      !! {fn.__name__} FAILED: {e!r}", flush=True)
        return fn.__name__, repr(e), time.perf_counter() - t0


if __name__ == "__main__":
    t_all = time.perf_counter()

    # Warm the AD token on a single serial connection before fanning out.
    try:
        run_query("SELECT 1 AS ok", retries=2)
        print("[auth] Synapse token warm — fanning out", flush=True)
    except Exception as e:
        print(f"[auth] warm-up query failed ({e!r}) — continuing; "
              f"the pool will retry per-task", flush=True)

    # LONGEST-FIRST, AND IT MUST STAY THAT WAY (re-ordered 2026-11-16).
    #
    # The order below is a scheduling decision, not cosmetic. On a 3-wide pool the
    # 6th task cannot start until two others finish, so whichever step is slowest
    # must be submitted FIRST or the whole run ends waiting on it alone.
    #
    # The previous order was labelled "longest-first" but ranked by a stale profile
    # and put refresh_inbound_wro LAST. Measured 2026-11-16: inbound_wro 3,435.8s,
    # pipeline 1,982.6s, user_breakdown 1,838.5s, merchant_dim 1,367.0s, ufm 408.6s,
    # universe 302.9s — so the longest job started ~31 min in and the run took
    # 5,307s wall against a 3,435s critical path. ~1,870s of pure queue tail.
    #
    # NOTE the per-step timer starts INSIDE the worker (_run_one), so those figures
    # are real in-task time, not queue wait. If you re-profile and the ranking
    # changes, re-sort this tuple and update the numbers above.
    tasks = (refresh_inbound_wro, refresh_pipeline, refresh_user_breakdown,
             refresh_merchant_dim, refresh_ufm, refresh_universe)

    results = []
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL,
                            thread_name_prefix="refresh") as pool:
        for r in pool.map(_run_one, tasks):
            results.append(r)

    errs = [(n, e) for n, e, _ in results if e]

    print("\n=== TIMING (wall %.1fs, %d-way parallel) ===" %
          (time.perf_counter() - t_all, MAX_PARALLEL), flush=True)
    for name, err, secs in sorted(results, key=lambda r: -r[2]):
        print(f"  {secs:7.1f}s  {name}{'  FAILED' if err else ''}", flush=True)

    print("\n=== SUMMARY ===", flush=True)
    if errs:
        for name, e in errs:
            print(f"  FAILED {name}: {e[:200]}", flush=True)
        sys.exit(1)
    print("  all gastank inputs refreshed OK", flush=True)
