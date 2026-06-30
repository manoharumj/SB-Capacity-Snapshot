"""Standalone refresh of the gastank's backend inputs (no OOM-prone server).
Order: user_breakdown (current state — the key one) → merchant_dim → inbound_wro
→ merchant_pipeline → unit_forecast_merchant. Reuses backend.main/backend.db
query+coerce+upsert logic so behaviour matches the endpoints. Connect-resilient
(imports _resilient_connect) to survive the rotating-egress firewall.
"""
import sys, gc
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


def refresh_user_breakdown():
    print("\n[1/5] user_breakdown (current state) — querying Synapse...", flush=True)
    df = run_query(load_sql("user_breakdown.sql"))
    if "weekstart" in df.columns:
        df["weekstart"] = pd.to_datetime(df["weekstart"], errors="coerce").dt.strftime("%Y-%m-%d")
    print(f"      {len(df):,} rows — upserting to sidecar...", flush=True)
    upsert_user_breakdown_to_excel(df.copy())
    del df; gc.collect()
    print("      user_breakdown DONE", flush=True)


def refresh_merchant_dim():
    print("\n[2/5] merchant_dim — querying Synapse...", flush=True)
    df = run_query(load_sql("merchant_dim.sql"))
    df["UserId"] = pd.to_numeric(df["UserId"], errors="coerce").astype("Int64")
    if "Min_snapdate" in df.columns:
        df["Min_snapdate"] = pd.to_datetime(df["Min_snapdate"], errors="coerce").dt.strftime("%Y-%m-%d")
    print(f"      {len(df):,} rows — upserting...", flush=True)
    upsert_merchant_dim_to_excel(df.copy())
    print("      merchant_dim DONE", flush=True)


def refresh_inbound_wro():
    print("\n[3/5] inbound_wro — querying Synapse...", flush=True)
    df = run_query(load_sql("inbound_wro.sql"))
    if "Date" in df.columns:
        df["Date"] = pd.to_datetime(df["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
    print(f"      {len(df):,} rows — upserting (full-replace)...", flush=True)
    upsert_inbound_wro_to_excel(df)
    print("      inbound_wro DONE", flush=True)


def refresh_pipeline():
    print("\n[4/5] merchant_pipeline — querying Synapse (SF+JIRA)...", flush=True)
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
    print("\n[5/5] unit_forecast_merchant — querying Analytics DB...", flush=True)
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


if __name__ == "__main__":
    errs = []
    for fn in (refresh_user_breakdown, refresh_merchant_dim, refresh_inbound_wro,
               refresh_pipeline, refresh_ufm):
        try:
            fn()
        except Exception as e:
            errs.append((fn.__name__, repr(e)))
            print(f"      !! {fn.__name__} FAILED: {e!r}", flush=True)
    print("\n=== SUMMARY ===", flush=True)
    if errs:
        for name, e in errs:
            print(f"  FAILED {name}: {e[:200]}", flush=True)
        sys.exit(1)
    print("  all gastank inputs refreshed OK", flush=True)
