"""Build data/gastank_v3_normalized.xlsx — the FULL-HORIZON (Now + 12 mo)
normalized planner source.

The export chain's `normalize_over_projected.py` produces the trusted
`gastank_v3_<date>_fully_normalized.xlsx`, but only on the trimmed Jul→Feb
window — while the Network Planner / Site Occupancy / capacity-outlook stack
reads the 12-month canonical RAW, so over-projected merchants (e.g. AMOS @
ONT-11: 4,198 → 94,969 PE) blow out the dashboard even though every export
has them capped. This script applies the SAME normalization methodology to
the full canonical axis and writes a sibling file that `site_occupancy`
prefers when present (see `_resolve_v2_path`).

Methodology (mirrors normalize_over_projected.py):
  flag merchants with Now PE >= MIN_PE and peak/now >= RATIO_THRESH,
  then walk forward capping each month's PE at (1+MAX_MOM_GROWTH) x the
  prior CAPPED month (anchored at Now); the per-month scale factor is
  applied to all volume/flow/loc-type columns so the type mix is preserved.
  The engine-level floor (INVENTORY_FLOOR_AT_CURRENT) is already baked into
  the canonical, so floor + cap here == "floored, fully normalized".

In:  data/gastank_v3.xlsx (or data/gv3_snap.xlsx when the canonical is
     locked/missing/mid-rebuild)
Out: data/gastank_v3_normalized.xlsx (sheets: readme, site_summary,
     merchant_mom, export — exactly what site_occupancy reads)

Run after every canonical rebuild:  python -m backend.build_normalized_canonical

NOTE (2026-08-19): this engine is build_gastank_v2.py on disk (module name
kept to avoid an import-rename cascade across ~5 consumers) but its output is
now branded "v3" everywhere — the seasonal-floor fix from the v3 experiment
was promoted into it and the v3 fork files were deleted. See
docs/gastank_v3_investigation_log.md.
"""
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import warnings; warnings.filterwarnings("ignore")
from datetime import datetime
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
OUT  = DATA / "gastank_v3_normalized.xlsx"

# Tunables — keep identical to normalize_over_projected.py
RATIO_THRESH   = 2.5
MIN_PE         = 50.0
MAX_MOM_GROWTH = 0.12

# PE per location type — single source of truth in backend/pe_factors.py.
# Re-exported here because build_momentum_overlay imports PE_FACTOR from this
# module; new code should import from backend.pe_factors directly.
from backend.pe_factors import PE_FACTOR  # noqa: F401  (re-export)
SCALE_COLS_BASE = ["In Units", "Out Units", "Vol Cuft", "Reach Locs"] + list(PE_FACTOR)


def _source() -> Path:
    """Canonical if it's a readable real workbook, else the snapshot."""
    main = DATA / "gastank_v3.xlsx"
    snap = DATA / "gv3_snap.xlsx"
    try:
        if main.exists() and main.stat().st_size > 1_000_000:
            with open(main, "rb") as fh:
                if fh.read(2) == b"PK":
                    return main
    except OSError:
        pass
    if snap.exists():
        return snap
    raise SystemExit("neither gastank_v3.xlsx nor gv3_snap.xlsx is readable")


def main() -> int:
    src = _source()
    print(f"source: {src.name} ({src.stat().st_size/1e6:.1f} MB)")
    xl = pd.ExcelFile(src, engine="openpyxl")
    mm = pd.read_excel(xl, "merchant_mom")
    sm = pd.read_excel(xl, "site_summary")
    ex = pd.read_excel(xl, "export")
    smom = pd.read_excel(xl, "site_mom") if "site_mom" in xl.sheet_names else None

    months = list(dict.fromkeys(mm["Month"].tolist()))          # axis order as written
    fut = [m for m in months if m != "Now"]
    scale_cols = [c for c in SCALE_COLS_BASE if c in mm.columns]
    for c in scale_cols:
        mm[c] = pd.to_numeric(mm[c], errors="coerce").fillna(0.0)
    # Site-aware PE (2026-10-12) — ABE-5 BulkPallet is 2 PE/loc, not 4.
    # Must match add_pe_to_amos_overlay's computation or the dashboard and the
    # export would disagree on the same merchant-site.
    from backend.pe_factors import pe_from_loc_counts
    mm["_pe"] = pe_from_loc_counts(mm, site_col="SiteName")

    key = ["SiteName", "UserId"]
    piv = mm.pivot_table(index=key, columns="Month", values="_pe", aggfunc="sum", fill_value=0.0)
    now = piv.get("Now")
    peak = piv[[m for m in fut if m in piv.columns]].max(axis=1)
    flagged = piv[(now >= MIN_PE) & (peak >= RATIO_THRESH * now)].index

    # Drop actively-ramped merchants (NEW_LITE_PIPELINE_RAMP, build_gastank_v2.py)
    # from the flagged set — a verified SF/JIRA commitment should stay visible
    # at its full committed size for the ramp's own RAMP_LOOKBACK_DAYS window,
    # not be throttled like unverified organic over-projection. Mirrors the
    # same exclusion added to normalize_over_projected.py (2026-09-08, user
    # directive, Truvani case) — this script re-implements the same 12% cap
    # independently, so it needs the same exemption or the live dashboard
    # (this file's consumer) would still throttle what the GlidePath export
    # (normalize_over_projected.py's consumer) now correctly holds at full
    # commitment. Once `ramp_expired_unmaterialized` flips True past the
    # 120-day deadline, this exclusion lifts automatically (upstream ramp
    # floor stops applying, so `now`/`peak` here just reflect an ordinary
    # organic/forecast row, correctly subject to this cap like anyone else).
    n_flagged_pre_ramp_excl = len(flagged)
    if {"pipeline_ramped", "ramp_expired_unmaterialized"} <= set(ex.columns):
        _ramp_active = ex[ex["pipeline_ramped"].fillna(False)
                          & ~ex["ramp_expired_unmaterialized"].fillna(False)]
        _ramp_active_pairs = set(zip(_ramp_active["SiteName"], _ramp_active["UserId"]))
        if _ramp_active_pairs:
            flagged = flagged[[k not in _ramp_active_pairs for k in flagged]]

    print(f"months: {len(months)} ({months[1] if len(months)>1 else ''}…{months[-1]}) | "
          f"merchant-site rows: {len(piv):,} | flagged for cap: {len(flagged):,} "
          f"(excluded {n_flagged_pre_ramp_excl - len(flagged)} actively-ramped)")

    # Booked-WRO commitment floor — mirrors normalize_over_projected.py
    # (2026-10-07, user directive, Eight Sleep/LAX-1). This script
    # re-implements the same 12% cap independently and feeds the live
    # dashboard, so it needs the same floor or the dashboard would keep
    # throttling inbound that the GlidePath export now correctly releases —
    # exactly the divergence the 2026-09-08 ramp exemption had to be applied
    # twice to avoid. Shared logic lives in backend/wro_commitment.py so there
    # is only one copy of the rule.
    from backend.wro_commitment import (booked_wro_pe_by_month, wro_floor,
                                        floor_exclusions)
    # See normalize_over_projected: the dims exclusion is basis-dependent.
    dims_bad = floor_exclusions(ex)
    wro_cum = booked_wro_pe_by_month(months, exclude_pairs=dims_bad)
    n_wro_released = 0

    # per-(site,uid,month) scale factor from the 12% walk
    factors: dict[tuple, dict[str, float]] = {}
    audit = []
    for k in flagged:
        row = piv.loc[k]
        prev = float(row.get("Now", 0.0))
        now_pe = float(row.get("Now", 0.0))
        # `key` is ["SiteName", "UserId"], so k is already (site, uid)
        cum = wro_cum.get((str(k[0]), int(k[1])))
        released = False
        fac = {}
        for m in fut:
            orig = float(row.get(m, 0.0))
            plain_cap = prev * (1.0 + MAX_MOM_GROWTH)
            cap = max(plain_cap, wro_floor(cum, m, now_pe))
            if cap > plain_cap + 0.01 and orig > plain_cap:
                released = True      # the floor actually let more through
            if orig > cap and orig > 0:
                fac[m] = cap / orig
                prev = cap
            else:
                fac[m] = 1.0
                prev = orig if orig > 0 else prev
        if released:
            n_wro_released += 1
        factors[k] = fac
        capped_peak = max((float(row.get(m, 0.0)) * fac[m]) for m in fut) if fut else 0.0
        audit.append((k, float(row.get("Now", 0.0)), float(peak.loc[k]), capped_peak))

    print(f"booked-WRO floor: {n_wro_released} of {len(flagged)} flagged rows "
          f"released above the plain 12% ladder "
          f"({len(wro_cum):,} merchant-sites carry open WROs)")

    # apply factors
    idx = pd.MultiIndex.from_frame(mm[key])
    mvals = mm["Month"].values
    sc = pd.Series(1.0, index=mm.index)
    flagged_set = set(factors)
    for i, (k, m) in enumerate(zip(idx, mvals)):
        if k in flagged_set and m != "Now":
            sc.iat[i] = factors[k].get(m, 1.0)
    for c in scale_cols:
        mm[c] = (mm[c] * sc).round(1)

    # ── BOOKED-INBOUND RESTORE (ported from normalize_over_projected.py,
    # 2026-11-03). `In Units` is in SCALE_COLS_BASE, so the cap multiplies it
    # like every other column — scaling away inbound the engine had pinned to a
    # real booking. The export branch was repaired for exactly this on
    # 2026-10-20; this file re-implements the same cap independently and never
    # got either repair, which is the same "applied twice" trap CLAUDE.md
    # records for the 2026-09-08 ramp exemption.
    # Measured on the 2026-11-02 dashboard file before this port: the normalizer
    # changed In Units on 976 rows and removed 118,436,665 units; 46 cells
    # finished BELOW their booking (3,484,794 units short) against 38 on the
    # engine's raw output, and 7 of them still carried `+wroactual`.
    # site_occupancy._resolve_v2_path prefers this file, so Network Planner,
    # Site Occupancy and Capacity Outlook all read those numbers.
    # Per-month and not cumulative: the cap scales one month's row, so the
    # restoration has to be month-matched or an earlier booking props up a later
    # month.
    from backend.wro_commitment import booked_wro_units_by_month as _bk_units
    _booked_u = _bk_units(months)
    _restored = _restored_units = 0
    if _booked_u and "In Units" in mm.columns:
        _uid_i = pd.to_numeric(mm["UserId"], errors="coerce")
        for _i in mm.index:
            _u = _uid_i.at[_i]
            if pd.isna(_u):
                continue
            _bk = _booked_u.get((str(mm.at[_i, "SiteName"]), int(_u)))
            if not _bk:
                continue
            _want = float(_bk.get(str(mm.at[_i, "Month"]), 0.0))
            if _want <= 0:
                continue
            _have = float(pd.to_numeric(mm.at[_i, "In Units"], errors="coerce") or 0.0)
            if _have < _want - 0.5:
                mm.at[_i, "In Units"] = _want
                _restored += 1
                _restored_units += _want - _have
    print(f"booked-inbound restore: {_restored} row(s) had In Units scaled below "
          f"their booked WRO by the cap; restored {_restored_units:,.0f} units")

    # keep derived cols coherent
    if {"In Units", "Out Units"} <= set(mm.columns):
        mm["Net Units"] = (mm["In Units"] - mm["Out Units"]).round(0)
    order = {m: i for i, m in enumerate(months)}
    mm["_o"] = mm["Month"].map(order)
    mm = mm.sort_values(key + ["_o"])
    grp = mm.groupby(key, dropna=False, sort=False)
    for c in ["Vol Cuft", "Reach Locs"] + [t for t in PE_FACTOR if t in mm.columns]:
        dc = "Δ " + c
        if dc in mm.columns:
            mm[dc] = grp[c].diff().fillna(0).round(1)
    mm = mm.drop(columns=["_o", "_pe"])

    # Manual per-merchant flat overrides (team directive — see manual_overrides.py).
    # Applied BEFORE the site_mom re-aggregation so site totals inherit it.
    from backend.manual_overrides import flatten_flagged, MANUAL_FLAT_UIDS
    mm, n_flat = flatten_flagged(mm)
    if n_flat:
        print(f"manual flat overrides: {n_flat} rows pinned at Now "
              f"(uids: {sorted(MANUAL_FLAT_UIDS)})")


    # ── LABEL TRUTH ─────────────────────────────────────────────────────────
    # `In Source` is only worth having if it explains the number beside it.
    # Runs after flatten_flagged, which sets In Units = Out Units on manual-flat
    # rows by explicit directive and so can leave a row far below its booking.
    # Tests ANY wro-based label, not just `+wroactual` (strengthened 2026-11-03):
    # the narrower test let a manual-flat row keep a plain `wro` label while
    # sitting at 8% of its booking — MDW-14 uid 397632 Nov 2026, booked
    # 2,785,576 units, reported 234,367. A row asserting a booked WRO as the
    # source of a number that is 8% of it is exactly the failure this pass
    # exists to prevent, so the modifier being absent is no reason to skip it.
    if _booked_u and {"In Units", "In Source"} <= set(mm.columns):
        _uid_i = pd.to_numeric(mm["UserId"], errors="coerce")
        _fixed = _demoted = 0
        for _i in mm.index:
            _src = str(mm.at[_i, "In Source"] or "")
            if not _src.startswith("wro"):
                continue
            _u = _uid_i.at[_i]
            if pd.isna(_u):
                continue
            _bk = _booked_u.get((str(mm.at[_i, "SiteName"]), int(_u))) or {}
            _want = float(_bk.get(str(mm.at[_i, "Month"]), 0.0))
            _have = float(pd.to_numeric(mm.at[_i, "In Units"], errors="coerce") or 0.0)
            if _want <= 0 or _have >= _want - 0.5:
                continue
            if "+wroactual" in _src:
                # the claim "a clamp tried to cut below the booking and was
                # overruled" is the one thing that demonstrably did not happen
                mm.at[_i, "In Source"] = _src.replace("+wroactual", "") or "wro"
                _fixed += 1
            else:
                # the booking is not what produced this figure; say so, and keep
                # any modifier that did
                _mods = [t for t in _src.split("+")[1:] if t]
                mm.at[_i, "In Source"] = "+".join(["wro-short"] + _mods)
                _demoted += 1
        if _fixed or _demoted:
            print(f"label truth: dropped '+wroactual' from {_fixed} row(s); "
                  f"relabelled {_demoted} row(s) 'wro-short' whose inbound sits "
                  f"below the booking")

    # Merchant-supplied forecast pinning (Out Source = "MerchForecast" — see
    # backend/merchant_forecast.py; AMOS H2 plan). After flatten, BEFORE the
    # site_mom re-aggregation so site totals inherit the pinned stock.
    from backend.merchant_forecast import apply_merchant_forecast
    mm, n_mf = apply_merchant_forecast(mm, export=ex)

    # Dims-sanity flags (see backend/data_quality.py — AMOS lesson): mark
    # merchant-sites whose stored cube physically can't fit their locations.
    from backend.data_quality import add_dims_flags, mirror_flag_to_mm
    ex, _n_dims = add_dims_flags(ex)
    mm = mirror_flag_to_mm(mm, ex)

    # Rebuild site_mom's value columns from the SCALED merchant_mom (rather
    # than rescaling site_mom independently) so the two sheets stay coherent —
    # the known post-normalize staleness trap. Static id/meta cols pass through.
    if smom is not None:
        agg_cols = [c for c in scale_cols + ["Net Units"] if c in mm.columns and c in smom.columns]
        sums = mm.groupby(["SiteName", "Month"], dropna=False)[agg_cols].sum().round(1)
        smom = smom.set_index(["SiteName", "Month"])
        for c in agg_cols:
            smom[c] = sums[c].reindex(smom.index).fillna(0.0)
        smom = smom.reset_index()
        smom["_o"] = smom["Month"].map(order)
        smom = smom.sort_values(["SiteName", "_o"])
        sgrp = smom.groupby(["SiteName"], dropna=False, sort=False)
        for c in ["Vol Cuft", "Reach Locs"] + [t for t in PE_FACTOR if t in smom.columns]:
            dc = "Δ " + c
            if dc in smom.columns and c in smom.columns:
                smom[dc] = sgrp[c].diff().fillna(0).round(1)
        smom = smom.drop(columns=["_o"])

    readme = pd.DataFrame([
        ["Generated", datetime.now().isoformat(timespec="seconds")],
        ["Source", src.name],
        ["Purpose", "Full-horizon normalized planner source — preferred by "
                    "site_occupancy._resolve_v2_path when present. Regenerate after "
                    "every canonical rebuild: python -m backend.build_normalized_canonical"],
        ["Method", f"engine floor (in canonical) + {MAX_MOM_GROWTH:.0%} MoM PE cap on "
                   f"merchants with Now PE ≥ {MIN_PE:.0f} and peak/now ≥ {RATIO_THRESH}× "
                   "(same tunables as normalize_over_projected.py), applied across the "
                   "full month axis"],
        ["Flagged merchants", str(len(flagged))],
        ["MerchForecast pins", f"{n_mf} (site,uid) pairs pinned to a merchant-supplied "
                               "on-hand plan (see backend/merchant_forecast.py)"],
    ], columns=["field", "value"])

    with pd.ExcelWriter(OUT, engine="openpyxl", mode="w") as xw:
        readme.to_excel(xw, sheet_name="readme", index=False)
        sm.to_excel(xw, sheet_name="site_summary", index=False)
        if smom is not None:
            smom.to_excel(xw, sheet_name="site_mom", index=False)
        mm.to_excel(xw, sheet_name="merchant_mom", index=False)
        ex.to_excel(xw, sheet_name="export", index=False)
    print(f"wrote {OUT.name} ({OUT.stat().st_size/1e6:.1f} MB)")

    audit.sort(key=lambda a: -(a[2] - a[3]))
    print("\ntop capped (site, uid): now PE | raw peak -> capped peak")
    for (site, uid), n, p0, p1 in audit[:8]:
        print(f"  {str(site)[:30]:<30} uid={int(uid) if pd.notna(uid) else '?':<8} "
              f"{n:>8,.0f} | {p0:>9,.0f} -> {p1:>9,.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
