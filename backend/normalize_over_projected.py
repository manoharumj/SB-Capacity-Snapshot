"""Cap over-projected merchant PE with a MoM growth limit.

Find merchants whose forward PE balloons unreasonably (peak/now >= RATIO_THRESH
and now >= MIN_PE), then walk forward month-by-month capping each month's PE
at MAX_MOM_GROWTH × prior month. This catches both:
  - Single-month spikes (e.g. AMOS Nov +241%)
  - Compound creep (e.g. Clean Simple Eats: 8 months × ~30% MoM = 3.3× total)

Anchor: PE at "Now" stays untouched. Forward months are capped if and only if
the original projection exceeds (1 + MAX_MOM_GROWTH) × prior cumulative cap.
Months projected at or below the cap are left as-is.

Per (UserId, SiteName) row group:
  new_PE[Now] = original_PE[Now]
  For each forward month j:
    cap = new_PE[j-1] × (1 + MAX_MOM_GROWTH)
    new_PE[j] = min(original_PE[j], cap)
  Then scale_factor = new_PE / original_PE applied to all loc-type / Vol Cuft
  / In/Out Units / Net Units columns to preserve type mix.

Source: data/gastank_v3_2026-06-09_amos_normalized.xlsx
Output: data/gastank_v3_2026-06-09_fully_normalized.xlsx
        + data/over_projected_audit_<today>.xlsx (before/after per merchant)
"""
import sys, shutil
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
_TODAY = pd.Timestamp.today().date().isoformat()
SRC  = DATA / f"gastank_v3_{_TODAY}_amos_normalized.xlsx"
if not SRC.exists():
    # The manual AMOS linear-override step (normalize_amos_pe.py) is retired for
    # builds where its hard-coded Oct anchor (10,193 PE) has drifted; read the
    # PE-added overlay directly and let the generic cap below handle AMOS too.
    SRC = DATA / f"gastank_v3_{_TODAY}_amos_all_sites_pe.xlsx"
DST  = DATA / f"gastank_v3_{_TODAY}_fully_normalized.xlsx"
AUDIT = DATA / f"over_projected_audit_{_TODAY}.xlsx"

# Tunables
RATIO_THRESH    = 2.5    # flag if peak / now >= 2.5×
MIN_PE          = 50.0   # only consider merchants with Now PE >= 50 (avoid tiny baselines)
MAX_MOM_GROWTH  = 0.12   # 12% MoM = ~2.5× over 8 months — the upper edge of "plausible"

from backend.gastank_window import month_labels, describe
# Derived from GASTANK_TODAY, not hardcoded — see backend/gastank_window.py.
# This one matters most in the chain: line ~82 does
# `piv.reindex(columns=MONTHS, fill_value=0)`, so a list that disagrees with the
# build turns the stale month into an all-zero column AND drops the new
# horizon-end month outright — an uncapped, silently truncated export.
MONTHS = month_labels()
print(describe(), flush=True)

# Manual AMOS linear override (normalize_amos_pe.py) retired for the 2026-06-17+
# builds — its hard-coded Oct anchor (10,193 PE) drifted to 17,366 in the fresh
# pull, and the inflation is now end-to-end (ONT-11 → 46,869 by Feb, 18× Now),
# not just a November spike. AMOS now gets the same generic 12% MoM cap as every
# other over-projected merchant, anchored at its real Now value (no stale const).
EXCLUDE_UIDS = set()  # was {370145} AMOS SWEETS INC.
from backend.pe_factors import PE_FACTOR  # single source of truth — do not redeclare
# Module level (2026-11-16): this import used to sit mid-script, so when the
# transform body was extracted into normalize_frames() it became a local and
# write_outputs() — which lives outside that function — could not see it.
from backend.xl_writer import excel_writer

def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)


def normalize_frames(sheets: dict):
    """Apply the 12% MoM over-projection cap and every post-cap correction.

    Returns (sheets, audit_df, site_rollup). Mutates `sheets` in place as well.

    EXTRACTED 2026-11-16 from this module's former top-level script body. The
    code between here and the return is BYTE-FOR-BYTE the previous logic, shifted
    right by one indent level and nothing else -- it was moved programmatically,
    not retyped, specifically so no line could be altered in transit.

    Why: backend/build_export_pipeline.py now runs trim -> add_pe -> normalize in
    ONE pass over the frames. Previously each stage read and rewrote the same
    ~14 MB workbook to hand off to the next, and those three stages were measured
    at 90-100% serialisation -- one read+write pass is ~149 s and merchant_mom +
    export are ~97% of it. There is still only ONE implementation: main() below
    calls this too, so running the module standalone behaves exactly as before.
    """
    mm = sheets["merchant_mom"]

    # Force scalable cols to float. "Reach Locs" is loc-derived, so a capped
    # merchant's reachable locs must scale down with everything else (presence-
    # guarded below — no-ops on older files without the column).
    SCALE_BASE = ["In Units","Out Units","Vol Cuft","PE","Net Units","Reach Locs"] + list(PE_FACTOR.keys())
    DELTA_COLS = [f"Δ {c}" for c in SCALE_BASE if f"Δ {c}" in mm.columns]
    SCALE_COLS = [c for c in SCALE_BASE + DELTA_COLS if c in mm.columns]
    for c in SCALE_COLS:
        mm[c] = mm[c].astype(float)

    # ── Find flagged merchants ────────────────────────────────────────────────
    piv = mm.pivot_table(index=["UserId","SiteName","CompanyName","bucket"],
                         columns="Month", values="PE", fill_value=0)
    piv = piv.reindex(columns=MONTHS, fill_value=0)
    piv["Peak"] = piv[MONTHS[1:]].max(axis=1)
    piv["Ratio"] = piv["Peak"] / piv["Now"].replace(0, float("nan"))
    flag = piv[(piv["Now"] >= MIN_PE) & (piv["Ratio"] >= RATIO_THRESH)].copy()
    # Drop already-normalized merchants (AMOS)
    pre_excl_count = len(flag)
    flag = flag[~flag.index.get_level_values("UserId").isin(EXCLUDE_UIDS)]
    # Drop plan-pinned merchants (MerchForecast — backend/merchant_forecast.py):
    # the pin overwrites their rows after this cap anyway; capping first would
    # only pollute the audit with superseded numbers.
    from backend.merchant_forecast import apply_merchant_forecast, plan_covered_pairs
    from backend.xl_writer import excel_writer  # xlsxwriter fast path (2026-11-16)
    _mf_pairs = plan_covered_pairs(mm)
    if _mf_pairs:
        flag = flag[[(s, u) not in _mf_pairs
                     for u, s in zip(flag.index.get_level_values("UserId"),
                                     flag.index.get_level_values("SiteName"))]]

    # Drop actively-ramped merchants (NEW_LITE_PIPELINE_RAMP, build_gastank_v2.py):
    # an explicit SF/JIRA commitment should stay visible at its full committed
    # size for the ramp's own RAMP_LOOKBACK_DAYS (120-day) window, not be treated
    # like an unverified organic-trend over-projection and throttled to 12%/mo —
    # that's a real, sourced number, not a guess (2026-09-07 user directive,
    # triggered by Truvani/MDW-14: a verified 6,001-PE commitment was being
    # capped down to 630 PE by Feb 2027, the same as noisy trend extrapolation
    # would be). Once the ramp itself gives up — `ramp_expired_unmaterialized`,
    # past the 120-day deadline — the floor stops applying upstream and this
    # merchant's row reverts to an ordinary organic/forecast projection, which
    # is then correctly subject to this same generic cap like anyone else. So
    # the fall-through to "established client, reasonable cap" already happens
    # on its own; this exclusion only needs to cover the STILL-ACTIVE window.
    if "export" in sheets and {"pipeline_ramped", "ramp_expired_unmaterialized"} <= set(sheets["export"].columns):
        _exp = sheets["export"]
        _ramp_active = _exp[_exp["pipeline_ramped"].fillna(False)
                             & ~_exp["ramp_expired_unmaterialized"].fillna(False)]
        _ramp_active_pairs = set(zip(_ramp_active["UserId"], _ramp_active["SiteName"]))
        if _ramp_active_pairs:
            flag = flag[[(u, s) not in _ramp_active_pairs
                         for u, s in zip(flag.index.get_level_values("UserId"),
                                         flag.index.get_level_values("SiteName"))]]

    flag = flag.sort_values("Peak", ascending=False)
    print(f"Flagged: {len(flag)} (UserId, SiteName) pairs  (excluded {pre_excl_count - len(flag)} hand-normalized/plan-pinned/actively-ramped)")

    # Booked-WRO commitment floor (2026-10-07, user directive — Eight Sleep/LAX-1).
    # A merchant is NOT excluded from the cap for having open WROs; the cap simply
    # may not throttle a month below the inventory already scheduled into the
    # building by then. See backend/wro_commitment.py for why this is a floor and
    # not an exemption, and why outbound is not subtracted.
    from backend.wro_commitment import (booked_wro_pe_by_month, wro_floor,
                                         floor_exclusions)
    # Dims-suspect rows are skipped only while the book is dims-derived; on the
    # Power BI pallet-pack basis the exclusion lifts. One decision, both caps.
    _dims_bad = floor_exclusions(sheets.get("export"))
    _wro_cum = booked_wro_pe_by_month(MONTHS, exclude_pairs=_dims_bad)
    _wro_released = 0
    print(f"  dims-suspect pairs denied a WRO floor: {len(_dims_bad)}")

    # Build audit rows: before vs after per merchant
    audit_rows = []
    total_before = 0.0
    total_after = 0.0

    # ── For each flagged merchant, cap forward months at (1+MAX_MOM_GROWTH) × prior ─
    for (uid, site, name, bucket), row in flag.iterrows():
        pre_vals = [float(row[m]) for m in MONTHS]
        new_vals = [pre_vals[0]]  # Now stays
        _cum = _wro_cum.get((site, int(uid)))
        _row_released = False
        for j in range(1, len(MONTHS)):
            prior = new_vals[-1]
            plain_cap = prior * (1 + MAX_MOM_GROWTH) if prior > 0 else pre_vals[j]
            # Never throttle below Now + what is already booked to land by this
            # month. Bounded by pre_vals[j] below, so this can only release the
            # cap up to the model's own projection — never invent growth.
            cap = max(plain_cap, wro_floor(_cum, MONTHS[j], pre_vals[0]))
            if cap > plain_cap + 0.01 and pre_vals[j] > plain_cap:
                _row_released = True     # the floor actually let more through
            new_vals.append(min(pre_vals[j], cap))
        if _row_released:
            _wro_released += 1

        # Apply scaling to merchant_mom rows for this (uid, site)
        for j, m in enumerate(MONTHS):
            if j == 0: continue  # Now untouched
            if new_vals[j] >= pre_vals[j] - 0.01: continue  # not capped → leave row alone
            mask = (mm["UserId"] == uid) & (mm["SiteName"] == site) & (mm["Month"] == m)
            if not mask.any(): continue
            old_pe = float(mm.loc[mask, "PE"].sum())
            new_pe = new_vals[j]
            if old_pe <= 0:
                mm.loc[mask, "PE"] = new_pe
                if "Pallette" in mm.columns:
                    mm.loc[mask, "Pallette"] = new_pe / PE_FACTOR["Pallette"]
                continue
            scale = new_pe / old_pe
            mm.loc[mask, SCALE_COLS] = mm.loc[mask, SCALE_COLS] * scale
            mm.loc[mask, "PE"] = new_pe  # snap exactly

        # Detect first capped month for audit display
        first_cap = next((MONTHS[j] for j in range(1, len(MONTHS))
                          if new_vals[j] < pre_vals[j] - 0.01), "none")
        audit_rows.append({
            "SiteName": site, "UserId": uid, "CompanyName": name, "bucket": bucket,
            "First_Capped": first_cap, "MoM_Cap": f"{MAX_MOM_GROWTH*100:.0f}%",
            "Now": round(pre_vals[0], 0),
            "Peak_Before": round(max(pre_vals[1:]), 0),
            "Peak_After":  round(max(new_vals[1:]), 0),
            "Feb27_Before": round(pre_vals[-1], 0),
            "Feb27_After":  round(new_vals[-1], 0),
            "Inflation_PE_Removed": round(sum(pre_vals[1:]) - sum(new_vals[1:]), 0),
            "Booked_WRO_PE": round(max(_cum.values()) if _cum else 0.0, 0),
            "WRO_Floor_Applied": bool(_row_released),
        })
        total_before += sum(pre_vals[1:])
        total_after  += sum(new_vals[1:])

    print(f"Booked-WRO floor: {_wro_released} of {len(flag)} flagged rows released "
          f"above the plain 12% ladder ({len(_wro_cum):,} merchant-sites carry open WROs)")

    # Recompute Δ PE for affected rows
    # ── RESTORE BOOKED INBOUND AFTER THE CAP (2026-10-20, user directive) ───────
    # The cap scales EVERY column in SCALE_BASE by its factor, and SCALE_BASE
    # includes "In Units". So inbound the engine had deliberately pinned to a
    # booked WRO (WRO_ACTUALS_PRIORITY) was being scaled away here, while the row
    # kept its `+wroactual` label and still claimed the booking had won. That is
    # the worst combination: the number is wrong AND the provenance column says it
    # is right.
    #
    # The cap's job is to bound the POSITION (PE / cube), not to rewrite observed
    # inbound. So the position stays capped exactly as before and only `In Units`
    # is restored, to at least what is physically booked for that same month.
    # Month-matched, never cumulative — an earlier month's booking must not prop
    # up a later one.
    #
    # Rows held flat by MANUAL_FLAT_UIDS are left alone: flatten_flagged sets
    # In Units = Out Units by explicit user directive, and that overrides this.
    # Their label is corrected instead, below.
    from backend.wro_commitment import booked_wro_units_by_month as _bk_units
    _booked_u = _bk_units(MONTHS)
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
    print(f"Booked-inbound restore: {_restored} row(s) had In Units scaled below "
          f"their booked WRO by the cap; restored {_restored_units:,.0f} units")

    # `Net Units` is in SCALE_BASE, so the cap scales it like any other column —
    # but the booked-inbound restore above then raises `In Units` without it,
    # leaving 3 rows where Net != In - Out (max error 669,167 units). Recompute it
    # from the two columns it is defined by, the way build_normalized_canonical
    # already does. Cheap, and it removes a published number that contradicts the
    # two beside it.
    if {"In Units", "Out Units", "Net Units"} <= set(mm.columns):
        _ni = pd.to_numeric(mm["In Units"], errors="coerce").fillna(0.0)
        _no = pd.to_numeric(mm["Out Units"], errors="coerce").fillna(0.0)
        _bad = int(((_ni - _no) - pd.to_numeric(mm["Net Units"], errors="coerce")
                    .fillna(0.0)).abs().gt(0.5).sum())
        mm["Net Units"] = (_ni - _no).round(0)
        if _bad:
            print(f"Net Units: recomputed {_bad} row(s) that disagreed with In - Out")

    print("Recomputing Δ PE...", flush=True)
    mm["_o"] = mm["Month"].map({m: i for i, m in enumerate(MONTHS)})
    mm = mm.sort_values(["UserId","SiteName","_o"]).reset_index(drop=True)
    mm["Δ PE"] = mm.groupby(["UserId","SiteName"])["PE"].diff().fillna(0).round(1)
    mm = mm.drop(columns="_o")

    # Manual per-merchant flat overrides (team directive — see backend/manual_overrides.py):
    # pins flagged merchants at their Now row across the horizon, independent of the
    # generic ratio-triggered cap above (which merchants under the 2.5x trigger escape).
    from backend.manual_overrides import flatten_flagged, MANUAL_FLAT_UIDS
    mm, _n_flat = flatten_flagged(mm)
    if _n_flat:
        print(f"manual flat overrides: {_n_flat} rows pinned at Now (uids: {sorted(MANUAL_FLAT_UIDS)})", flush=True)

    # ── LABEL TRUTH (2026-10-20) ────────────────────────────────────────────────
    # `In Source` is only useful if it explains the number beside it. A row whose
    # inbound ends BELOW its booked WRO must not keep claiming `+wroactual` — that
    # modifier means "a clamp tried to cut below the booking and was overruled",
    # which is precisely what did NOT happen. This runs after flatten_flagged so
    # manual-flat rows (In Units deliberately set to Out Units) are caught too.
    if _booked_u and {"In Units", "In Source"} <= set(mm.columns):
        _uid_i = pd.to_numeric(mm["UserId"], errors="coerce")
        _fixed = 0
        for _i in mm.index:
            _src = str(mm.at[_i, "In Source"] or "")
            # ANY wro-based label, not just "+wroactual" (2026-11-03). The narrower
            # test left manual-flat rows asserting a plain `wro` source for a figure
            # that is a fraction of the booking — MDW-14 uid 397632 Nov 2026,
            # 234,367 reported against 2,785,576 booked, 4 rows / 2.68M units, which
            # was 95% of this branch's entire residual shortfall.
            if not _src.startswith("wro"):
                continue
            _u = _uid_i.at[_i]
            if pd.isna(_u):
                continue
            _bk = _booked_u.get((str(mm.at[_i, "SiteName"]), int(_u))) or {}
            _want = float(_bk.get(str(mm.at[_i, "Month"]), 0.0))
            _have = float(pd.to_numeric(mm.at[_i, "In Units"], errors="coerce") or 0.0)
            if _want > 0 and _have < _want - 0.5:
                if "+wroactual" in _src:
                    # keep the base source, drop the claim the booking survived
                    mm.at[_i, "In Source"] = _src.replace("+wroactual", "") or "wro"
                else:
                    _mods = [t for t in _src.split("+")[1:] if t]
                    mm.at[_i, "In Source"] = "+".join(["wro-short"] + _mods)
                _fixed += 1
        if _fixed:
            print(f"label truth: dropped '+wroactual' from {_fixed} row(s) whose "
                  f"inbound still sits below the booked WRO")

    # Merchant-supplied forecast pinning (Out Source = "MerchForecast") — stock
    # pinned to the merchant's own on-hand plan; see backend/merchant_forecast.py.
    mm, _n_mf = apply_merchant_forecast(mm, export=sheets.get("export"))

    # Dims-sanity flags (backend/data_quality.py — AMOS lesson): mark merchant-
    # sites whose stored cube physically can't fit their locations.
    from backend.data_quality import add_dims_flags, mirror_flag_to_mm
    if "export" in sheets:
        sheets["export"], _n_dims = add_dims_flags(sheets["export"])
        mm = mirror_flag_to_mm(mm, sheets["export"])

    sheets["merchant_mom"] = mm

    # ── Audit ──
    audit_df = pd.DataFrame(audit_rows).sort_values("Inflation_PE_Removed", ascending=False)
    print(f"\n=== Top 15 normalized merchants ===")
    print(audit_df.head(15).to_string(index=False))
    print(f"\nNetwork PE-month sum across flagged merchants:")
    print(f"  Before: {total_before:>12,.0f}")
    print(f"  After:  {total_after:>12,.0f}")
    print(f"  Removed: {total_before - total_after:>+12,.0f}  ({(total_before-total_after)/total_before*100:.0f}% reduction)")

    # Per-site rollup
    site_rollup = audit_df.groupby("SiteName").agg(
        n_merchants=("UserId","count"),
        total_inflation_removed=("Inflation_PE_Removed","sum"),
    ).sort_values("total_inflation_removed", ascending=False)
    print(f"\n=== Per-site inflation removed (top 20) ===")
    print(site_rollup.head(20).to_string())

    return sheets, audit_df, site_rollup


def main() -> int:
    print(f"Loading {SRC.name}...", flush=True)
    xl = _open(SRC)
    sheets = {sn: pd.read_excel(xl, sheet_name=sn) for sn in xl.sheet_names}

    sheets, audit_df, site_rollup = normalize_frames(sheets)

    write_outputs(sheets, audit_df, site_rollup, DST, AUDIT)
    return 0


# ── Write outputs (fallback to timestamped name if target is locked in Excel) ──
def _safe_write(target: Path, write_fn):
    try:
        write_fn(target)
        print(f"Done: {target}  ({target.stat().st_size/1024/1024:.1f} MB)", flush=True)
    except PermissionError:
        ts = pd.Timestamp.now().strftime("%H%M%S")
        alt = target.with_name(f"{target.stem}_{ts}{target.suffix}")
        print(f"  ⚠ {target.name} is locked (open in Excel?) — writing to {alt.name}", flush=True)
        write_fn(alt)
        print(f"Done: {alt}  ({alt.stat().st_size/1024/1024:.1f} MB)", flush=True)

def write_outputs(sheets: dict, audit_df, site_rollup, dst: Path, audit: Path) -> None:
    """Write the normalized workbook and its audit. Same two files as before."""
    print(f"\nWriting {dst.name}...", flush=True)

    def _write_main(path):
        with excel_writer(path) as xw:
            for sn, df in sheets.items():
                df.to_excel(xw, sheet_name=sn[:31], index=False)
    _safe_write(dst, _write_main)

    print(f"Writing {audit.name}...", flush=True)

    def _write_audit(path):
        with excel_writer(path) as xw:
            audit_df.to_excel(xw, sheet_name="merchant_audit", index=False)
            site_rollup.to_excel(xw, sheet_name="site_rollup")
    _safe_write(audit, _write_audit)


if __name__ == "__main__":
    raise SystemExit(main())
