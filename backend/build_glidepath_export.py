"""Build the "Gastank GlidePath <date> Floored Reach" workbook — the file that
gets loaded into Replit — automatically, as part of the full refresh.

WHY THIS EXISTS (2026-08-18). This workbook was hand-assembled in Excel from a
template with HARDCODED month columns (Jul 2026 .. Feb 2027). The Python chain's
month window became date-derived on 2026-08-03 (backend/gastank_window.py), but
this manual step never got that fix, so the two silently diverged. Verified
across three consecutive builds (07-29, 08-12, 08-18):

  * `Jul 2026` was present and ENTIRELY ZERO — a month that had already ended,
    which also produced a #DIV/0 in the sheet's own summary row.
  * `Mar 2027` was DROPPED — and Mar 2027 is the peak month for 45 of 65 sites.
    ONT-12 Fontana 2 crosses 100% only in Mar 2027 (100.4%) and therefore read
    99.6% in Replit, silently falling off the at-risk list. ONT-16's peak was
    understated by 10.9 points (195.8% -> 184.9%).

Deriving the months from gastank_window here means that class of drift cannot
recur on a calendar roll.

CAPACITY IS NOW LIVE (2026-09-01) — retired the static, hand-maintained
data/site_pe_capacity.csv. That file was originally adopted because the
gastank's own capacity figures didn't reconcile to it (0/65 sites matched —
YYZ-4 read 941 in the CSV vs 1,957 from the engine). But the CSV turned out to
be the wrong one: byte-identical across three builds (07-29/08-12/08-18,
i.e. never updated since first seeded) and demonstrably STALE — 5 sites
already showed >100% "Now" Reachable Fullness using the CSV's numbers, using
today's ACTUAL on-hand PE, which is only possible if the stated capacity is
too low. Cross-validated against the engine's own live figure: all 5 resolve
to a comfortable max of 95%, and the full over-100%-in-projection count drops
from 37 sites (CSV) to 29 (live) — the CSV was inflating the apparent
capacity crunch at ~8 sites purely from being stale, on top of being wrong
about 5 sites' status *today*.

Both Fullness sheets now source capacity from build_momentum_overlay.py's
`site_reach_month` sheet, using the SAME extrapolate-today's-type-mix method
for both:
    Reach_PE_Capacity  = Total_reachable_locs x (reachable-occupied PE / reachable-occupied locs, today)
    Total_PE_Capacity  = CreatedLocations      x (occupied PE / occupied locs, today — ALL types)
Both ultimately trace to `historical.sql`'s Total_reachable_locs /
CreatedLocations (backend/build_gastank_v2.py's load_reach_capacity()), a
live DB pull refreshed on every "Gastank Full refresh," not a hand-edited file.

KNOWN LIMITATION (same as the CSV it replaces, just less stale): this is
still a snapshot of TODAY's reachable/created location counts, and doesn't
know about capacity being added between now and the projection horizon. A
site with real racking installs planned before March will still show
>100% here. Sites missing from `historical` (very new launches, e.g. before
CLAUDE.md's ATL-14/RTM-2/LTN-2 gaps get resolved) get blank capacity and
blank fill % — visible rather than silently wrong, same policy as before.

LAYOUT — reproduces the hand-built file's original layout so existing
consumers keep working (header on row 3 / index 2):
    row 0 : per-month (month_total - now_total) / month_total   [growth share]
    row 1 : network totals per month, then capacity + free space
    row 2 : header
    row 3+: one row per site
  Sheets: "Total Fullness"  (PE vs live Total_PE_Capacity)
          "Reachable Fullness" (Reach PE vs live Reach_PE_Capacity)
          "Occ"  (merchant_mom passthrough, incl. Site_Reach_PE_Capacity)
  Each Fullness sheet carries a PE block then a % block (month PE / capacity).

OUTPUT is .xlsx — neither openpyxl nor pandas can write .xlsb (pyxlsb is
read-only). Save-As in Excel if the smaller binary format is needed for upload
(history: ~9-10 MB xlsx vs ~3-4 MB xlsb).

NOTE (2026-08-19): the v3 seasonal-floor fix was promoted into the mainline
engine (build_gastank_v2.py — module name kept, output branded "v3") and the
v2/v3 fork is retired — there is one canonical engine now. This script always
targets the "v3"-branded momentum twin (gastank_v3_<date>_momentum_normalized
.xlsx) and always writes the "... Floored Reach V3 build.xlsx" filename, so
every "Gastank Full refresh" produces this file automatically as its 7th step.

Run:
    python -m backend.build_glidepath_export
"""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from backend.gastank_window import month_labels, describe

DATA = Path(__file__).resolve().parent.parent / "data"

from backend.pe_factors import PE_FACTOR  # single source of truth — do not redeclare
from backend.xl_writer import excel_writer  # xlsxwriter fast path (2026-11-16)

OCC_COLS = [
    "Region", "Code", "SiteName", "UserId", "CompanyName", "bucket", "SKUs",
    # "In Source" sits next to "In Units" so the Occ tab answers, per month,
    # whether that inbound is OBSERVED (booked WRO / signed SF-JIRA commitment)
    # or INFERRED (seasonal projection) — see build_gastank_v2's in_source.
    "Month", "In Source", "Out Source", "In Units", "Out Units", "Vol Cuft", "PE", "Δ PE",
    "Reach Locs", *PE_FACTOR,
    "Δ Vol Cuft", "Δ Reach Locs", *[f"Δ {t}" for t in PE_FACTOR],
    "Net Units", "manual_flat", "merch_forecast", "dims_suspect",
    "momentum_lifted", "momentum_lift_pe", "Reach PE", "Δ Reach PE",
    "Site_Reach_PE_Capacity", "Site_Reach_PE_Available",
    # Commitment provenance (2026-11-17, Hope Pass / DFW-15 double count).
    # "Commitment Materialised" = this merchant-site's signed commitment was due
    # on or before the build date AND they now hold stock, i.e. the PE is ALREADY
    # in the Now/forward figures on this row. A consumer keeping its own pipeline
    # or forecast list must suppress its row for these pairs or it counts the
    # same signing twice. See divergence_screen.materialised_commitments.
    "Committed PE", "Committed Date", "Committed Source", "Commitment Materialised",
]


def _fullness_frame(per_site: pd.DataFrame, months: list[str], cap: pd.Series,
                    cap_label: str, free_label: str) -> pd.DataFrame:
    """Assemble one Fullness sheet with the two summary rows above the header."""
    sites = per_site.copy()
    sites["_cap"] = sites["SiteName"].map(cap)

    pe_block = ["Now"] + [m for m in months if m != "Now"]
    body_cols = ["Region", "SiteName"] + pe_block + [cap_label, free_label,
                                                     "Expansion", "Contract End"]
    body = pd.DataFrame(columns=body_cols)
    body["Region"] = sites["Region"].values
    body["SiteName"] = sites["SiteName"].values
    for m in pe_block:
        body[m] = sites[m].values
    body[cap_label] = sites["_cap"].values
    body[free_label] = sites["_cap"].values - sites["Now"].values
    body["Expansion"] = np.nan
    body["Contract End"] = np.nan
    # % block — month PE / capacity. Blank where capacity is unknown/zero
    # (a new site absent from the reference, e.g. RDG-1 before it is added).
    capv = pd.to_numeric(sites["_cap"], errors="coerce").values
    denom = np.where((capv > 0) & np.isfinite(capv), capv, np.nan)
    for m in pe_block:
        body[f"{m}_pct"] = sites[m].values / denom

    net = {m: float(sites[m].sum()) for m in pe_block}
    now = net["Now"]
    # row 0: share of each month's total that is growth since Now. Blank for a
    # zero month rather than #DIV/0 — the dead-Jul column used to produce one.
    r0 = {m: ((net[m] - now) / net[m] if net[m] else np.nan) for m in pe_block}
    r1 = dict(net)
    r1[cap_label] = float(sites["_cap"].sum())
    r1[free_label] = r1[cap_label] - now

    out = pd.DataFrame(columns=list(body.columns))
    out.loc[0] = {c: r0.get(c, np.nan) for c in body.columns}
    out.loc[1] = {c: r1.get(c, np.nan) for c in body.columns}
    out.loc[2] = {c: (c.replace("_pct", "") if c.endswith("_pct") else c)
                  for c in body.columns}
    for i, (_, r) in enumerate(body.iterrows(), start=3):
        out.loc[i] = r
    return out


ENGINE = "v3"   # one canonical engine now — see the NOTE above


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-date", default=None,
                    help="defaults to the NEWEST momentum twin, not today — "
                         "a chain that finishes just before midnight must still be findable")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    print(describe(), flush=True)
    months = month_labels()
    print(f"engine: {ENGINE} | months: {months}", flush=True)

    if args.build_date:
        src = DATA / f"gastank_{ENGINE}_{args.build_date}_momentum_normalized.xlsx"
        if not src.exists():
            raise SystemExit(f"missing {src.name} — run the refresh chain first")
    else:
        import re as _re
        pat = _re.compile(rf"gastank_{ENGINE}_(\d{{4}}-\d{{2}}-\d{{2}})_momentum_normalized\.xlsx$")
        found = sorted((m.group(1), p) for p in DATA.glob(f"gastank_{ENGINE}_*_momentum_normalized.xlsx")
                       if (m := pat.search(p.name)))
        if not found:
            raise SystemExit(f"no gastank_{ENGINE}_<date>_momentum_normalized.xlsx in data/ "
                             f"— run the refresh chain first")
        args.build_date, src = found[-1]
    print(f"source: {src.name}  (build date {args.build_date})", flush=True)

    xl = pd.ExcelFile(src)
    mm = pd.read_excel(xl, "merchant_mom")
    if "site_reach_month" not in xl.sheet_names:
        xl.close()
        raise SystemExit(
            f"{src.name} has no site_reach_month sheet — capacity is now sourced live "
            f"from there (see module docstring), not from a static file. Re-run "
            f"backend.build_momentum_overlay against a canonical built after 2026-09-01."
        )
    srm = pd.read_excel(xl, "site_reach_month")
    xl.close()
    for col in ("Total_PE_Capacity", "Reach_PE_Capacity"):
        if col not in srm.columns:
            raise SystemExit(
                f"site_reach_month is missing '{col}' — re-run backend.build_momentum_overlay "
                f"against a canonical built after 2026-09-01 (adds live capacity columns)."
            )

    # Site-aware (2026-10-12) — must agree with add_pe_to_amos_overlay and
    # build_momentum_overlay, or the Fullness sheets contradict the Occ tab.
    from backend.pe_factors import pe_from_loc_counts
    have = [c for c in PE_FACTOR if c in mm.columns]
    mm["_pe"] = pe_from_loc_counts(mm, site_col="SiteName", types=have)

    present = [m for m in months if m in set(mm["Month"].astype(str))]
    missing = [m for m in months if m not in present]
    if missing:
        print(f"  ! window months absent from source: {missing}", flush=True)

    reg = mm.dropna(subset=["Region"]).groupby("SiteName")["Region"].first()

    # ---- Total Fullness: cube-derived PE ----
    tot = (mm.pivot_table(index="SiteName", columns="Month", values="_pe", aggfunc="sum")
             .reindex(columns=present).fillna(0.0).reset_index())
    tot["Region"] = tot["SiteName"].map(reg)

    # ---- Reachable Fullness: reach PE ----
    if srm is not None and "Reach_PE_Occupied_Momentum" in srm.columns:
        rch = (srm.pivot_table(index="SiteName", columns="Month",
                               values="Reach_PE_Occupied_Momentum", aggfunc="sum")
                  .reindex(columns=present).fillna(0.0).reset_index())
    else:
        rcol = "Reach PE" if "Reach PE" in mm.columns else None
        if not rcol:
            raise SystemExit("no reach PE source (site_reach_month or 'Reach PE')")
        rch = (mm.pivot_table(index="SiteName", columns=["Month"], values=rcol, aggfunc="sum")
                 .reindex(columns=present).fillna(0.0).reset_index())
    rch["Region"] = rch["SiteName"].map(reg)

    cap_t = srm.groupby("SiteName")["Total_PE_Capacity"].first()
    cap_r = srm.groupby("SiteName")["Reach_PE_Capacity"].first()
    nocap = sorted(set(tot["SiteName"])
                   - set(cap_t[cap_t.notna() & (cap_t > 0)].index))
    if nocap:
        print(f"  ! {len(nocap)} site(s) missing live capacity (blank fill %, likely a new "
              f"launch not yet in historical): {nocap[:6]}", flush=True)

    order = ["Region", "SiteName"] + present
    tot = tot[order].sort_values(["Region", "SiteName"])
    rch = rch[order].sort_values(["Region", "SiteName"])

    sh_t = _fullness_frame(tot, present, cap_t, "Total PE", "Free Space")
    sh_r = _fullness_frame(rch, present, cap_r, "Reach_Total PE", "Reach_Free Space")

    occ = mm.copy()
    # Code is the airport-code key most pivots of this tab group on, and it comes
    # from universe.SC_SiteCode — which is NULL for brand-new sites (5 of 73 on the
    # 2026-11-02 build: DFW-16, MKE-3, ONT-20, ONT-21, SYD-4). The old guard only
    # created the column when it was absent ENTIRELY, so a column that existed but
    # carried blanks was left alone and those sites silently fell out of every
    # Code-keyed pivot while still being present in the sheet — 999 rows / 80
    # merchants / 12,093 PE at the horizon on that build, ONT-21 among them.
    # Fill per-row instead, from SiteName, whose leading token IS the code:
    # site_key() reproduces all 68 populated codes exactly. Rows with no SiteName
    # (unrouted pipeline) keep a blank Code, because they genuinely have no site.
    from backend.pe_factors import site_key
    _derived = occ["SiteName"].map(lambda v: site_key(v) if pd.notna(v) else None)
    occ["Code"] = (occ["Code"].fillna(_derived) if "Code" in occ.columns else _derived)

    # ---- Commitment provenance (2026-11-17) ----
    # Tag each merchant-site with its signed commitment and whether that signing
    # has ALREADY LANDED into the numbers on this row. Merged before the OCC_COLS
    # projection so the columns survive it. Per merchant-site, so the value
    # repeats across that pair's month rows -- this sheet is long, that is normal.
    # Loaded ONCE here and reused by the divergence screen below -- without a
    # cached pickle this queries Synapse, and twice would double that cost.
    from backend.divergence_screen import materialised_commitments, load_commitments
    _com = load_commitments()
    try:
        _mat = materialised_commitments(mm, _com, as_of=args.build_date)
        if not _mat.empty:
            occ = occ.merge(_mat, on=["SiteName", "UserId"], how="left")
            occ["Commitment Materialised"] = occ["Commitment Materialised"].fillna(False)
            _pairs = _mat[_mat["Commitment Materialised"]]
            print(f"  commitment provenance: {len(_pairs):,} merchant-site(s) carry a "
                  f"commitment that has already landed ({_pairs['Committed PE'].sum():,.0f} PE "
                  f"signed) — a consumer's own pipeline list must not re-count these",
                  flush=True)
    except Exception as exc:
        print(f"  ! commitment provenance unavailable ({exc}) — columns omitted", flush=True)

    occ = occ[[c for c in OCC_COLS if c in occ.columns]]

    # ---- Divergence screen (2026-11-10) ----
    # Evidence sheet, not a correction: it moves no PE. Four columns per
    # merchant-site -- what they SIGNED for (SF/JIRA), what they HOLD, what is
    # BOOKED to arrive, what we PROJECT -- so a row that stops making sense is
    # visible without reading a model. The commitment comes from
    # pipeline_recent_commitments, which (unlike merchant_pipeline) keeps a
    # merchant's signed figure after they go live; the gastank chain already
    # loads and caches it for the new_lite ramp, and this is its second reader.
    from backend.divergence_screen import build_screen
    try:
        from backend.wro_book import load_wro_book
        _book, _ = load_wro_book()
    except Exception as exc:
        print(f"  ! divergence screen: no WRO book ({exc}) - WRO columns blank", flush=True)
        _book = None
    # _com was loaded above for the commitment-provenance columns; reused here
    # so the commitment book is fetched once per run, not twice.
    if _com is None or _com.empty:
        print("  ! divergence screen: no commitments - nothing to reconcile", flush=True)
    screen = build_screen(mm, _com, _book, as_of=args.build_date)
    if len(screen):
        print(f"  divergence screen: {len(screen)} merchant-site(s); "
              + ", ".join(f"{k} {v}" for k, v in screen["Verdict"].value_counts().items()),
              flush=True)
    else:
        print("  divergence screen: nothing flagged", flush=True)

    tag = f" {ENGINE.upper()} build"
    d = args.build_date.replace("-", ".")
    dst = Path(args.out) if args.out else DATA / f"Gastank GlidePath {d[5:]}.{d[:4]} Floored Reach{tag}.xlsx"
    with excel_writer(dst, mode="w") as xw:
        sh_t.to_excel(xw, sheet_name="Total Fullness", index=False, header=False)
        sh_r.to_excel(xw, sheet_name="Reachable Fullness", index=False, header=False)
        occ.to_excel(xw, sheet_name="Occ", index=False)
        screen.to_excel(xw, sheet_name="Divergence", index=False)

    n_t = float(pd.to_numeric(sh_t.loc[1, "Now"]))
    c_t = float(pd.to_numeric(sh_t.loc[1, "Total PE"]))
    n_r = float(pd.to_numeric(sh_r.loc[1, "Now"]))
    c_r = float(pd.to_numeric(sh_r.loc[1, "Reach_Total PE"]))
    print(f"\nwrote {dst.name} ({dst.stat().st_size/1e6:.1f} MB)")
    print(f"  sites {len(tot)} | Occ rows {len(occ):,} | months {len(present)} ({present[1]}..{present[-1]})")
    print(f"  Total    : Now {n_t:>10,.0f} / cap {c_t:>10,.0f} = {n_t/c_t*100:5.1f}%")
    print(f"  Reachable: Now {n_r:>10,.0f} / cap {c_r:>10,.0f} = {n_r/c_r*100:5.1f}%")
    _implausibility_report(occ, present)
    return 0


# ── IMPLAUSIBILITY REPORT (2026-10-20, user directive) ───────────────────────
# Every large correction found in Oct 2026 reached a delivered file first and
# was caught by the capacity team reading a pivot table: Luggical @ ONT-7 at
# 1,693 PE off 90 booked pallets, DPL Trading @ PHX-3 at 611 PE with no WRO and
# no commitment, AMOS @ ABE-5 doubling on BulkPallet counted at 4 PE instead of
# 2. Each was obvious once looked at and invisible in a 60,000-row sheet.
#
# This prints the same question a reviewer asks -- "what grew a lot, and what
# is actually behind it?" -- at the end of every build, so an outlier has to
# survive the build log before it reaches anyone. It only reads the finished
# Occ frame, changes nothing, and never blocks the build: a projection can be
# both surprising and correct, so these are flags to look at, not errors.
#
# `In Source` is what makes it cheap: a row growing hard on `organic` is a
# model opinion, whereas the same growth on `wro`/`pipeline` is sourced.
_IMPLAUSIBLE_GROWTH_X = 3.0     # peak / Now
_IMPLAUSIBLE_MIN_NOW_PE = 25.0  # ignore dust


def _implausibility_report(occ, months) -> None:
    import pandas as _pd
    fwd = [m for m in months if m != "Now"]
    if not fwd or "In Source" not in occ.columns:
        return
    g = occ.pivot_table(index=["SiteName", "CompanyName"], columns="Month",
                        values="PE", aggfunc="sum")
    if "Now" not in g.columns:
        return
    have = [m for m in fwd if m in g.columns]
    now, peak = g["Now"], g[have].max(axis=1)
    src = (occ[occ["Month"].isin(have)]
           .assign(_s=lambda d: d["In Source"].astype(str))
           .groupby(["SiteName", "CompanyName"])["_s"]
           .apply(lambda s: s.str.startswith(("wro", "pipeline")).any()))
    rep = _pd.DataFrame({"now": now, "peak": peak}).join(src.rename("sourced"))
    rep["x"] = rep.peak / rep.now.replace(0, float("nan"))
    rep["added"] = rep.peak - rep.now
    flag = rep[(rep.now >= _IMPLAUSIBLE_MIN_NOW_PE)
               & (rep.x >= _IMPLAUSIBLE_GROWTH_X)
               & (~rep.sourced.fillna(False))].sort_values("added", ascending=False)
    print(f"\n  [check] merchant-sites growing >={_IMPLAUSIBLE_GROWTH_X:.0f}x on "
          f"INFERRED inbound only (no WRO, no pipeline): {len(flag)}")
    if flag.empty:
        return
    print(f"  [check] they add {flag.added.sum():,.0f} PE of the "
          f"{rep.added.clip(lower=0).sum():,.0f} PE total forward growth "
          f"({100*flag.added.sum()/max(rep.added.clip(lower=0).sum(),1):.0f}%)")
    for (site, co), r in flag.head(10).iterrows():
        print(f"      {str(site)[:26]:26s} {str(co)[:24]:24s} "
              f"{r.now:>7,.0f} -> {r.peak:>8,.0f} PE  ({r.x:4.1f}x)")
    print("  [check] these are model opinion, not booked demand — verify before "
          "sharing the file.")


if __name__ == "__main__":
    raise SystemExit(main())
