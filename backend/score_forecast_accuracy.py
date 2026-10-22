"""Score gastank projection drops against realized occupancy.

Local equivalent of the Replit "Site Universe Expert" accuracy export, with two
differences that matter:

  1. SNAPSHOT-DATE AWARE. The Replit export scored 2026-08 against the
     2026-08-18 drop — a MID-month snapshot — while a projection for month M is
     END-of-month state (vol_series[M] is the position after month M's inbound
     and outbound are applied). July built +11.6% between day 19 and day 28, so
     comparing end-of-month projections to a day-18 actual structurally
     over-reports over-projection. Here the actuals snapshot is an explicit
     argument, and the output records which snapshot date was used plus how far
     into the month it sits, so a mid-month score is never mistaken for a
     month-end one.

  2. MULTI-ENGINE. Scores any number of projection files side by side (e.g. the
     v2 flat-floor engine vs the v3 seasonal-floor engine) against the same
     actuals, so an engine change can be attributed rather than inferred.

ACTUALS SOURCE: data/cache/user_breakdown.pkl (per date x site x UserId x TypeId
occupied location counts) converted to PE with the standard factors. This is the
same underlying grain the engine's own "Now" column is built from, so a drop
scored against a later user_breakdown snapshot is a like-for-like comparison.
NOTE: the `historical` sheet in fallback.xlsx is NOT used — it is refreshed by
/api/refresh, not by _refresh_gastank_inputs, so it routinely lags by weeks.

USAGE
  # score both engines' 2026-08-18 drops against the latest available actuals
  python -m backend.score_forecast_accuracy --target-month 2026-08

  # after month end, re-score against a specific snapshot
  python -m backend.score_forecast_accuracy --target-month 2026-08 --actuals-date 2026-08-31

  # explicit drop files
  python -m backend.score_forecast_accuracy --target-month 2026-08 \
      --drop v2=data/_accuracy_experiment/drop_2026-08-18/gastank_v2_2026-08-18_momentum_normalized.xlsx \
      --drop v3=data/_accuracy_experiment/drop_2026-08-18/gastank_v3_2026-08-18_momentum_normalized.xlsx

OUT: data/forecast_accuracy_scored_<target_month>_vs_<actuals_date>.csv
     one row per (engine, level, entity); level = network|region|site|merchant
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"

# PE per occupied location — single source of truth in backend/pe_factors.py
# (includes the overrides for the zero-factor DIM_PackageType types).
from backend.pe_factors import (PE_FACTOR, pe_factor_series,  # noqa: F401
                                pe_from_loc_counts)

# Suppression thresholds — match the Replit export so numbers are comparable.
MERCHANT_MIN_MISS = 50.0
MERCHANT_MIN_SIDE = 100.0
SITE_MIN_SIDE = 100.0


def load_actuals(actuals_date: str | None) -> tuple[pd.DataFrame, str]:
    """Per (SiteName, UserId) actual PE at the chosen snapshot date.

    Returns (frame, resolved_date). Picks the latest snapshot <= actuals_date,
    or the latest available when actuals_date is None.
    """
    ub = pd.read_pickle(DATA / "cache" / "user_breakdown.pkl")
    ub["weekstart"] = pd.to_datetime(ub["weekstart"], errors="coerce")
    ub = ub.dropna(subset=["weekstart"])

    if actuals_date:
        want = pd.Timestamp(actuals_date)
        avail = ub.loc[ub["weekstart"] <= want, "weekstart"]
        if avail.empty:
            raise SystemExit(
                f"no user_breakdown snapshot at or before {actuals_date} "
                f"(earliest is {ub['weekstart'].min().date()})")
        snap = avail.max()
        if snap < want:
            print(f"  ! requested {actuals_date} but latest snapshot is {snap.date()} "
                  f"— scoring against {snap.date()}", flush=True)
    else:
        snap = ub["weekstart"].max()

    cur = ub[ub["weekstart"] == snap].copy()

    pkg = pd.read_pickle(DATA / ".gastank_v2_cache" / "dim_packagetype.pkl")
    tname = pkg.set_index("TypeId")["TypeName"]
    cur["TypeName"] = cur["TypeId"].map(tname)
    # site-aware: a BulkPallet at ABE-5 is 2 PE/loc, not the network 4
    cur["_pe"] = (pe_factor_series(cur.get("SiteName"), cur["TypeName"])
                  * pd.to_numeric(cur["loc_count"], errors="coerce").fillna(0.0))

    act = (cur.groupby(["SiteName", "UserId"], dropna=False)["_pe"].sum()
              .reset_index().rename(columns={"_pe": "actual_pe"}))
    return act, str(snap.date())


def intra_month_curve() -> pd.Series:
    """Mean share of a month's END-OF-MONTH network PE that was already on the
    floor at each day-of-month, measured over COMPLETE months only.

    WHY THIS EXISTS. A projection for month M is END-of-month state. Scoring it
    against a mid-month actual is not like-for-like: the network is still
    building. The distortion is not small and it is not noise — it is
    proportional to whatever growth the model projects, which makes a
    mid-month `bias` figure read back the model's own growth assumption with a
    minus sign rather than measuring error. Observed 2026-09-14: Europe
    projected +17.2% and scored −17.2%; UK +21.4% / −21.4%; Southeast
    +15.3% / −15.3%. Three for three to a tenth of a point.

    Dividing a day-D actual by curve[D] estimates where that month will close,
    making the comparison like-for-like.

    LIMITS, stated plainly:
      - One NETWORK-level curve applied to every site/merchant. Sites ramp at
        different rates; a per-site curve would be far noisier with the history
        available, so this trades bias for variance deliberately.
      - Built from however many complete months `user_breakdown` holds (it
        accumulates from ~2026-04). With ~4 complete months this is indicative,
        not precise, and it carries whatever seasonality those months had.
      - Correct fix remains: score month M after M closes. This is the
        second-best option for when you can't wait.
    """
    ub = pd.read_pickle(DATA / "cache" / "user_breakdown.pkl")
    ub["weekstart"] = pd.to_datetime(ub["weekstart"], errors="coerce")
    ub = ub.dropna(subset=["weekstart"])

    pkg = pd.read_pickle(DATA / ".gastank_v2_cache" / "dim_packagetype.pkl")
    tname = pkg.set_index("TypeId")["TypeName"]
    ub["_pe"] = (pe_factor_series(ub.get("SiteName"), ub["TypeId"].map(tname))
                 * pd.to_numeric(ub["loc_count"], errors="coerce").fillna(0.0))

    daily = ub.groupby("weekstart")["_pe"].sum().sort_index()
    df = daily.to_frame("pe")
    df["ym"] = df.index.to_period("M")
    df["dom"] = df.index.day

    # complete months only: the month's last calendar day must be present
    keep = []
    for ym, g in df.groupby("ym"):
        if g["dom"].max() >= ym.days_in_month:
            keep.append(ym)
    if not keep:
        return pd.Series(dtype=float)

    fracs = []
    for ym in keep:
        g = df[df["ym"] == ym]
        eom = float(g.loc[g["dom"] == g["dom"].max(), "pe"].iloc[0])
        if eom <= 0:
            continue
        fracs.append(g.set_index("dom")["pe"] / eom)
    if not fracs:
        return pd.Series(dtype=float)

    curve = pd.concat(fracs, axis=1).mean(axis=1).sort_index()
    curve.attrs["months_used"] = [str(m) for m in keep]
    return curve


def baseline_projection(kind: str, as_of: str, drift_days: int = 60) -> pd.DataFrame:
    """Naive projections built ONLY from information available at `as_of`.

    Without a naive bar, a bias number is uninterpretable — "−15%" could be
    excellent or actively harmful and there is no way to tell. These are the
    bar the engine has to clear to justify its ~10 tuned constants.

      persistence  next month = this month. The classic hard-to-beat baseline
                   for a slow-moving stock series.
      drift        persistence scaled by the network's own trailing growth rate
                   over `drift_days`. Fairer than flat persistence when the
                   network is genuinely growing (~+4%/mo as of 2026-09), so it
                   is the tougher bar of the two.

    No lookahead: both read the snapshot at `as_of` and nothing later.
    """
    act, snap = load_actuals(as_of)
    proj = act.rename(columns={"actual_pe": "projected_pe"}).copy()
    proj["merchant_name"] = None
    proj["bucket"] = f"baseline:{kind}"

    if kind == "persistence":
        return proj, snap, 1.0

    if kind == "drift":
        prior_ts = pd.Timestamp(snap) - pd.Timedelta(days=drift_days)
        prior, prior_snap = load_actuals(str(prior_ts.date()))
        now_tot = float(act["actual_pe"].sum())
        was_tot = float(prior["actual_pe"].sum())
        if was_tot <= 0:
            raise SystemExit("drift baseline: prior-period actual is zero")
        days = (pd.Timestamp(snap) - pd.Timestamp(prior_snap)).days or drift_days
        daily_g = (now_tot / was_tot) ** (1.0 / days)
        g = daily_g ** 30  # one month forward
        proj["projected_pe"] = proj["projected_pe"] * g
        print(f"  drift baseline: {prior_snap} -> {snap} ({days}d) "
              f"= {(now_tot/was_tot - 1)*100:+.2f}% => +{(g-1)*100:.2f}%/mo applied",
              flush=True)
        return proj, snap, g

    raise SystemExit(f"unknown baseline kind {kind!r} (use persistence or drift)")


def load_projection(path: Path, target_month_label: str) -> pd.DataFrame:
    """Per (SiteName, UserId) projected PE for the target month from a drop."""
    mm = pd.read_excel(path, sheet_name="merchant_mom")
    have = [c for c in PE_FACTOR if c in mm.columns]
    if not have:
        raise SystemExit(f"{path.name}: no loc-type columns found in merchant_mom")
    mm["_pe"] = pe_from_loc_counts(mm, site_col="SiteName", types=have)
    sel = mm[mm["Month"].astype(str) == target_month_label]
    if sel.empty:
        months = list(pd.unique(mm["Month"].astype(str)))
        raise SystemExit(f"{path.name}: '{target_month_label}' not in months {months}")
    proj = (sel.groupby(["SiteName", "UserId"], dropna=False)
               .agg(projected_pe=("_pe", "sum"),
                    merchant_name=("CompanyName", "first"),
                    bucket=("bucket", "first"))
               .reset_index())
    return proj


def site_region_map(path: Path) -> pd.Series:
    sm = pd.read_excel(path, sheet_name="site_summary")
    rc = "Region" if "Region" in sm.columns else None
    return sm.set_index("SiteName")[rc] if rc else pd.Series(dtype=object)


def score(engine: str, proj: pd.DataFrame, act: pd.DataFrame,
          regions: pd.Series) -> pd.DataFrame:
    j = proj.merge(act, on=["SiteName", "UserId"], how="outer")
    j["projected_pe"] = j["projected_pe"].fillna(0.0)
    j["actual_pe"] = j["actual_pe"].fillna(0.0)
    j["miss_pe"] = j["projected_pe"] - j["actual_pe"]
    j["region"] = j["SiteName"].map(regions)

    def bias(p, a):
        return (p - a) / a * 100 if a else np.nan

    rows: list[dict] = []

    # network
    P, A = j["projected_pe"].sum(), j["actual_pe"].sum()
    # median absolute site error + within-5% count, over sites material on either side
    s = j.groupby("SiteName", dropna=False)[["projected_pe", "actual_pe"]].sum().reset_index()
    s_mat = s[(s["projected_pe"] >= SITE_MIN_SIDE) | (s["actual_pe"] >= SITE_MIN_SIDE)].copy()
    s_mat["abs_pct"] = (s_mat["projected_pe"] - s_mat["actual_pe"]).abs() / s_mat["actual_pe"].replace(0, np.nan) * 100
    rows.append(dict(engine=engine, level="network", region=None, site_code=None,
                     merchant_name=None, user_id=None, bucket=None,
                     projected_pe=round(P), actual_pe=round(A), miss_pe=round(P - A),
                     bias_pct=round(bias(P, A), 2) if A else np.nan,
                     median_site_abs_pct=round(float(s_mat["abs_pct"].median()), 2),
                     sites_within_5pct=int((s_mat["abs_pct"] <= 5).sum()),
                     total_sites=int(len(s_mat))))

    # region
    for reg, g in j.groupby("region", dropna=False):
        if pd.isna(reg):
            continue
        P, A = g["projected_pe"].sum(), g["actual_pe"].sum()
        gs = g.groupby("SiteName")[["projected_pe", "actual_pe"]].sum().reset_index()
        gs = gs[(gs["projected_pe"] >= SITE_MIN_SIDE) | (gs["actual_pe"] >= SITE_MIN_SIDE)].copy()
        gs["abs_pct"] = (gs["projected_pe"] - gs["actual_pe"]).abs() / gs["actual_pe"].replace(0, np.nan) * 100
        rows.append(dict(engine=engine, level="region", region=reg, site_code=None,
                         merchant_name=None, user_id=None, bucket=None,
                         projected_pe=round(P), actual_pe=round(A), miss_pe=round(P - A),
                         bias_pct=round(bias(P, A), 2) if A else np.nan,
                         median_site_abs_pct=(round(float(gs["abs_pct"].median()), 2)
                                              if len(gs) else np.nan),
                         sites_within_5pct=int((gs["abs_pct"] <= 5).sum()),
                         total_sites=int(len(gs))))

    # site
    for (site, reg), g in j.groupby(["SiteName", "region"], dropna=False):
        P, A = g["projected_pe"].sum(), g["actual_pe"].sum()
        if P < SITE_MIN_SIDE and A < SITE_MIN_SIDE:
            continue
        rows.append(dict(engine=engine, level="site", region=reg, site_code=site,
                         merchant_name=None, user_id=None, bucket=None,
                         projected_pe=round(P), actual_pe=round(A), miss_pe=round(P - A),
                         bias_pct=round(bias(P, A), 2) if A else np.nan,
                         median_site_abs_pct=np.nan, sites_within_5pct=np.nan,
                         total_sites=np.nan))

    # merchant
    for _, r in j.iterrows():
        P, A = r["projected_pe"], r["actual_pe"]
        if abs(P - A) < MERCHANT_MIN_MISS:
            continue
        if P < MERCHANT_MIN_SIDE and A < MERCHANT_MIN_SIDE:
            continue
        rows.append(dict(engine=engine, level="merchant", region=r["region"],
                         site_code=r["SiteName"], merchant_name=r.get("merchant_name"),
                         user_id=r["UserId"], bucket=r.get("bucket"),
                         projected_pe=round(P), actual_pe=round(A), miss_pe=round(P - A),
                         bias_pct=round(bias(P, A), 2) if A else np.nan,
                         median_site_abs_pct=np.nan, sites_within_5pct=np.nan,
                         total_sites=np.nan))
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target-month", required=True, help="e.g. 2026-08")
    ap.add_argument("--actuals-date", default=None,
                    help="score against the latest snapshot <= this date (default: latest available)")
    ap.add_argument("--drop", action="append", default=[],
                    help="engine=path; repeatable. Default: today's v2 + v3 momentum twins")
    ap.add_argument("--adjust-to-month-end", action="store_true",
                    help="scale a mid-month actual up to its estimated month-end "
                         "close using the observed intra-month accumulation curve, "
                         "so an end-of-month projection is compared like-for-like")
    ap.add_argument("--baseline", default=None,
                    help="comma list of naive baselines to score alongside: "
                         "persistence,drift. Without a baseline a bias figure "
                         "has no bar to clear and is uninterpretable")
    ap.add_argument("--baseline-as-of", default=None,
                    help="snapshot the baselines may use (default: the drop's "
                         "build date, else --actuals-date minus one month). Must "
                         "predate the target month or the baseline sees the future")
    args = ap.parse_args()

    tm = pd.Period(args.target_month, freq="M")
    label = tm.strftime("%b %Y")

    drops: dict[str, Path] = {}
    for d in args.drop:
        if "=" not in d:
            raise SystemExit(f"--drop needs engine=path, got {d!r}")
        k, v = d.split("=", 1)
        drops[k] = Path(v)
    if not drops:
        exp = DATA / "_accuracy_experiment" / "drop_2026-08-18"
        for eng, fn in (("v2", "gastank_v2_2026-08-18_momentum_normalized.xlsx"),
                        ("v3", "gastank_v3_2026-08-18_momentum_normalized.xlsx")):
            p = exp / fn
            if p.exists():
                drops[eng] = p
    if not drops:
        raise SystemExit("no drops given and no preserved experiment pair found")

    act, snap = load_actuals(args.actuals_date)
    day = pd.Timestamp(snap).day
    eom = pd.Timestamp(snap).days_in_month
    is_month_end = day >= eom - 2
    print(f"target month : {label}")
    print(f"actuals snap : {snap}  (day {day} of {eom}"
          f"{'' if is_month_end else ' — MID-MONTH'})")

    # ── Like-for-like scoring window ────────────────────────────────────────
    adj = 1.0
    if not is_month_end:
        curve = intra_month_curve()
        frac = float(curve.get(day, np.nan)) if len(curve) else np.nan
        if args.adjust_to_month_end:
            if not (frac == frac) or frac <= 0:
                raise SystemExit(
                    f"--adjust-to-month-end: no intra-month factor for day {day} "
                    f"(curve covers days {list(curve.index)[:1]}..{list(curve.index)[-1:]} "
                    f"from months {curve.attrs.get('months_used')})")
            adj = 1.0 / frac
            act = act.copy()
            act["actual_pe"] = act["actual_pe"] * adj
            print(f"             day-{day} actual is ~{frac*100:.1f}% of a typical "
                  f"month's close (from complete months "
                  f"{', '.join(curve.attrs.get('months_used', []))}) "
                  f"-> scaled x{adj:.4f} to estimate month-end")
        else:
            print("  !! SCORING WINDOW MISMATCH — a projection for this month is "
                  "END-of-month state, the actual is mid-month.")
            if frac == frac and frac > 0:
                print(f"  !! day-{day} typically holds only ~{frac*100:.1f}% of the "
                      f"month's close, so expect bias ~{(frac-1)*100:+.0f}pt from "
                      f"timing ALONE, independent of model quality.")
            print("  !! Re-run with --adjust-to-month-end, or score after the "
                  "month closes. Treat the numbers below as not interpretable.")

    print(f"actual total : {act['actual_pe'].sum():,.0f} PE across "
          f"{act['SiteName'].nunique()} sites / {len(act):,} merchant-sites"
          f"{' (month-end estimate)' if adj != 1.0 else ''}")

    out = []
    for eng, path in drops.items():
        if not path.exists():
            print(f"  ! {eng}: {path} missing — skipped")
            continue
        proj = load_projection(path, label)
        regions = site_region_map(path)
        sc = score(eng, proj, act, regions)
        sc["target_month"] = args.target_month
        sc["actuals_date"] = snap
        sc["actuals_day_of_month"] = day
        sc["actuals_is_month_end"] = is_month_end
        sc["actuals_adjust_factor"] = round(adj, 4)
        sc["scoring_like_for_like"] = bool(is_month_end or adj != 1.0)
        sc["drop_file"] = path.name
        out.append(sc)
        n = sc[sc["level"] == "network"].iloc[0]
        print(f"  {eng:<12} projected {n['projected_pe']:>10,.0f}  actual {n['actual_pe']:>10,.0f}  "
              f"bias {n['bias_pct']:>+7.2f}%  median site |err| {n['median_site_abs_pct']:>5.1f}%  "
              f"within5% {n['sites_within_5pct']}/{n['total_sites']}")

    # ── Naive baselines — the bar the engine has to clear ───────────────────
    if args.baseline:
        as_of = args.baseline_as_of
        if not as_of:
            # default: one month before the target month starts, so the
            # baseline only sees data a real forecaster would have had
            as_of = str((pd.Period(args.target_month, freq="M").to_timestamp()
                         - pd.Timedelta(days=1)).date())
        if pd.Timestamp(as_of) >= pd.Period(args.target_month, freq="M").to_timestamp(how="end"):
            raise SystemExit(f"--baseline-as-of {as_of} is inside/after the target "
                             f"month — the baseline would see the future")
        print(f"\nbaselines as-of {as_of} (no lookahead):")
        regions = site_region_map(next(iter(drops.values())))
        for kind in [k.strip() for k in args.baseline.split(",") if k.strip()]:
            bproj, bsnap, _g = baseline_projection(kind, as_of)
            sc = score(f"baseline:{kind}", bproj, act, regions)
            sc["target_month"] = args.target_month
            sc["actuals_date"] = snap
            sc["actuals_day_of_month"] = day
            sc["actuals_is_month_end"] = is_month_end
            sc["actuals_adjust_factor"] = round(adj, 4)
            sc["scoring_like_for_like"] = bool(is_month_end or adj != 1.0)
            sc["drop_file"] = f"baseline:{kind}@{bsnap}"
            out.append(sc)
            n = sc[sc["level"] == "network"].iloc[0]
            print(f"  {('base:'+kind):<12} projected {n['projected_pe']:>10,.0f}  "
                  f"actual {n['actual_pe']:>10,.0f}  bias {n['bias_pct']:>+7.2f}%  "
                  f"median site |err| {n['median_site_abs_pct']:>5.1f}%  "
                  f"within5% {n['sites_within_5pct']}/{n['total_sites']}")

    if not out:
        raise SystemExit("nothing scored")
    res = pd.concat(out, ignore_index=True)
    dst = DATA / f"forecast_accuracy_scored_{args.target_month}_vs_{snap}.csv"
    res.to_csv(dst, index=False)
    print(f"\nwrote {dst.name}  ({len(res):,} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
