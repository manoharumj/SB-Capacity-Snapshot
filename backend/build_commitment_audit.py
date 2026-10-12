"""Commitment audit — every ACTIVE ramp commitment, traced back to its source.

WHY (2026-10-12, user directive): the NEW_LITE_PIPELINE_RAMP honours a SF/JIRA
commitment at 100% and exempts it from the 12% MoM cap for RAMP_LOOKBACK_DAYS.
That is the right call for a real commitment and a large unforced error for a
bad one, and the base rate is poor: of 4,132 expired ramps on the 2026-10-12
build the MEDIAN materialisation at expiry was 0.0% and 70% never received a
single unit. Baerskin at EWR-9 was projecting 687 -> 6,040 PE (8.8x) off two
JIRA tickets totalling 3,500 PE.

The user's instruction is to KEEP the exemption but not lose sight of it, and
to be able to go fix the bad ones at source. So this reports rather than
changes anything: it writes data/commitment_audit_<date>.xlsx listing each
active commitment with the JIRA ticket key (or SF opportunity) behind it, what
the merchant actually holds today, the implied materialisation %, how many days
are left before the ramp expires, and the PE the projection is carrying on it.

Run:  python -m backend.build_commitment_audit
Read-only. Not part of the standard refresh chain.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

import backend._resilient_connect  # noqa: F401  (patches pyodbc.connect)
from backend.db import run_query, read_big_sheet
from backend.build_gastank_v2 import (
    RAMP_LOOKBACK_DAYS, RAMP_MATERIALIZED_PCT, RAMP_CUFT_PER_PE,
    RAMP_COMMITMENT_EXCLUDE_UIDS,
)

DATA = Path(__file__).resolve().parent.parent / "data"

TICKET_SQL = """
SELECT
    TRY_CAST(SiteAccessRequest_UserId AS BIGINT)                AS UserId,
    -- The ticket identifier column is `ticketid` (merchant_pipeline.sql line
    -- 78 aggregates it into ticket_ids). It is NOT `key` -- that both parses
    -- as a reserved word and does not exist on this table.
    TRY_CAST(ticketid AS NVARCHAR(50))                          AS ticket_key,
    TRY_CAST(currentStatus AS NVARCHAR(100))                    AS ticket_status,
    TRY_CAST(SiteAccessRequest_RegionFC AS NVARCHAR(200))       AS ticket_region,
    TRY_CAST(SiteAccessRequest_TotalPallet AS FLOAT)            AS ticket_PEs,
    TRY_CAST(SiteAccessRequest_NumberOf_SKUs AS FLOAT)          AS ticket_SKUs,
    TRY_CONVERT(DATE, SiteAccessRequest_InventoryArrival)       AS ticket_arrival,
    TRY_CONVERT(DATE, created)                                  AS ticket_created
FROM sco.FACT_JiraSCOPSTickets
WHERE TRY_CAST(requestType AS NVARCHAR(200)) = 'Site Access Requests'
  AND TRY_CAST(currentStatus AS NVARCHAR(200)) NOT IN ('Canceled')
  AND SiteAccessRequest_UserId IS NOT NULL
  AND TRY_CAST(SiteAccessRequest_UserId AS BIGINT) IS NOT NULL
"""


def _newest(pattern: str) -> Path | None:
    hits = sorted(DATA.glob(pattern))
    return hits[-1] if hits else None


def main() -> int:
    exp_path = _newest("gastank_v3_*_amos_all_sites_pe.xlsx")
    mom_path = _newest("gastank_v3_*_momentum_normalized.xlsx")
    if exp_path is None or mom_path is None:
        print("need a built chain first (export + momentum workbooks)")
        return 1
    print(f"export : {exp_path.name}")
    print(f"momentum: {mom_path.name}")

    ex = pd.read_excel(exp_path, sheet_name="export")
    ex["UserId"] = pd.to_numeric(ex["UserId"], errors="coerce")

    active = ex[ex["pipeline_ramped"].fillna(False).astype(bool)
                & ~ex["ramp_expired_unmaterialized"].fillna(False).astype(bool)].copy()
    print(f"active ramp merchant-sites: {len(active):,}")
    if active.empty:
        print("nothing to audit")
        return 0

    # what the projection is actually carrying on them
    mm = pd.read_excel(mom_path, sheet_name="merchant_mom")
    from backend.pe_factors import pe_from_loc_counts
    mm["_pe"] = pe_from_loc_counts(mm, site_col="SiteName")
    piv = mm.pivot_table(index=["SiteName", "UserId"], columns="Month",
                         values="_pe", aggfunc="sum")
    months = [c for c in piv.columns if c != "Now"]
    carry = pd.DataFrame({
        "proj_now": piv.get("Now", pd.Series(dtype=float)),
        "proj_peak": piv[months].max(axis=1) if months else 0.0,
    }).reset_index()
    carry["UserId"] = pd.to_numeric(carry["UserId"], errors="coerce")

    # the commitments the ramp is using
    commit = pd.read_pickle(DATA / ".gastank_v2_cache" / "pipeline_recent_commitments.pkl")
    commit["UserId"] = pd.to_numeric(commit["UserId"], errors="coerce")

    # JIRA tickets, so each row is traceable to something fixable
    try:
        tick = run_query(TICKET_SQL)
        tick["UserId"] = pd.to_numeric(tick["UserId"], errors="coerce")
        tick = tick[tick["UserId"].isin(set(active["UserId"].dropna()))]
        agg = (tick.sort_values("ticket_PEs", ascending=False)
                   .groupby("UserId")
                   .agg(ticket_keys=("ticket_key", lambda s: ", ".join(dict.fromkeys(s.dropna()))),
                        ticket_status=("ticket_status", "first"),
                        ticket_PEs_total=("ticket_PEs", "sum"),
                        ticket_arrival=("ticket_arrival", "min"),
                        ticket_created=("ticket_created", "min"))
                   .reset_index())
        print(f"JIRA tickets matched for {len(agg):,} of them")
    except Exception as e:
        print(f"JIRA lookup failed ({e!r}) — report will omit ticket keys")
        agg = pd.DataFrame(columns=["UserId", "ticket_keys", "ticket_status",
                                    "ticket_PEs_total", "ticket_arrival",
                                    "ticket_created"])

    # Collapse commitments to ONE row per UserId before joining. A merchant can
    # hold several (UserId, Region) commitments — Baerskin has Northeast 2,000
    # and Midwest 1,500 — and joining them row-wise fans the merchant-site out,
    # repeating the SAME projection uplift against each commitment. That both
    # double-counts the headline total and makes the sheet read as if there are
    # more problems than there are. Keep every commitment visible in the text
    # columns, but carry one numeric row per merchant.
    commit_g = (commit.sort_values("committed_PEs", ascending=False)
                      .groupby("UserId")
                      .agg(committed_PEs=("committed_PEs", "sum"),
                           commit_regions=("Region", lambda s: ", ".join(
                               dict.fromkeys(s.dropna().astype(str)))),
                           committed_source=("committed_source", lambda s: ", ".join(
                               dict.fromkeys(s.dropna().astype(str)))),
                           committed_arrival_date=("committed_arrival_date", "min"),
                           n_commitments=("committed_PEs", "size"))
                      .reset_index())

    out = (active[["SiteName", "UserId", "CompanyName", "VolumeStored"]]
           .drop_duplicates(subset=["SiteName", "UserId"])
           .merge(commit_g, on="UserId", how="left")
           .merge(carry, on=["SiteName", "UserId"], how="left")
           .merge(agg, on="UserId", how="left"))

    out["actual_PE"] = out["VolumeStored"] / RAMP_CUFT_PER_PE
    out["materialised_pct"] = (100 * out["actual_PE"]
                               / out["committed_PEs"].replace(0, pd.NA)).round(1)
    arr = pd.to_datetime(out["committed_arrival_date"], errors="coerce")
    out["days_since_arrival"] = (pd.Timestamp(datetime.today().date()) - arr).dt.days
    out["days_to_ramp_expiry"] = RAMP_LOOKBACK_DAYS - out["days_since_arrival"]
    out["proj_uplift_PE"] = (out["proj_peak"] - out["proj_now"]).round(0)
    out["already_dropped"] = out["UserId"].astype("Int64").isin(
        list(RAMP_COMMITMENT_EXCLUDE_UIDS))

    # worst first: biggest projection uplift riding the least-materialised commitment
    out["_rank"] = out["proj_uplift_PE"].fillna(0) * (
        1 - out["materialised_pct"].fillna(0).clip(0, 100) / 100)
    out = out.sort_values("_rank", ascending=False).drop(columns=["_rank"])

    cols = ["CompanyName", "UserId", "SiteName", "commit_regions", "n_commitments",
            "committed_PEs", "committed_source", "ticket_keys", "ticket_status",
            "committed_arrival_date", "days_since_arrival", "days_to_ramp_expiry",
            "actual_PE", "materialised_pct", "proj_now", "proj_peak",
            "proj_uplift_PE", "already_dropped"]
    out = out[[c for c in cols if c in out.columns]]

    stamp = datetime.today().strftime("%Y-%m-%d")
    dest = DATA / f"commitment_audit_{stamp}.xlsx"
    with pd.ExcelWriter(dest, engine="openpyxl") as w:
        out.to_excel(w, sheet_name="active_commitments", index=False)
    print(f"\nwrote {dest.name}  ({len(out):,} rows)")

    print(f"\n  graduation needs {RAMP_MATERIALIZED_PCT*100:.0f}% materialised; "
          f"ramp expires {RAMP_LOOKBACK_DAYS}d after committed arrival")
    print(f"  total projection uplift riding active commitments: "
          f"{out['proj_uplift_PE'].sum():,.0f} PE")
    show = out.head(15)
    print("\n=== worst offenders (big uplift, little materialised) ===")
    for _, r in show.iterrows():
        print(f"  {str(r['CompanyName'])[:22]:22s} {str(r['SiteName'])[:26]:26s} "
              f"commit {r['committed_PEs'] or 0:>7,.0f} PE  "
              f"actual {r['actual_PE'] or 0:>7,.0f}  "
              f"{(r['materialised_pct'] if pd.notna(r['materialised_pct']) else 0):>5.1f}%  "
              f"uplift {r['proj_uplift_PE'] or 0:>7,.0f} PE  "
              f"{str(r.get('ticket_keys') or '—')[:28]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
