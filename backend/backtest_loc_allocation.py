"""Backtest the per-type location allocator — scores the RULE, never the inputs.

Method (same as the 2026-09-23 path-independence backtest recorded in
CLAUDE.md): take each merchant-site's ACTUAL cube at T0 and its ACTUAL cube at
T1, feed the actual T1 cube to each candidate allocation rule, and compare the
locations it predicts against the locations actually observed at T1. Because
every rule is handed the same true volume, differences are attributable only to
the allocation, not to any volume forecast.

Rules compared
  current   locs[t] = cur[t] + (vol1-vol0)*share[t] / CUBE_PER_LOC[t]   (vol up)
            locs[t] = cur[t] * (vol1/vol0)                              (vol down)
  maxdiv    identical, except the divisor is max(CUBE_PER_LOC[t], observed
            cu ft per occupied location of that type at T0)

WHY maxdiv. The theoretical divisor assumes recorded cube is physically sane.
Where it is not, the inflation converts straight into phantom locations: DPL
Trading @ PHX-3 records 18,090 cu ft across 13 pallet positions (1,392 cu ft
each against a 60 cu ft physical ceiling, 23x impossible), so tripling its cube
minted 598 extra pallet positions and took it 13 -> 611 PE with no WRO and no
commitment behind it. Dividing instead by what the merchant demonstrably packs
per location cancels the inflation, because the same corrupted unit appears in
numerator and denominator.

NOT the rejected variant. CLAUDE.md records that proportional-at-observed-
density was built, shipped and rejected (5x aggregate overshoot). That rule was
MULTIPLICATIVE. This keeps the additive form intact and changes only the
divisor, and it can never mint MORE locations than the current rule -- a strict
floor on the divisor is a strict cap on invented locations.

Run: python -m backend.backtest_loc_allocation
Read-only. Prints a comparison; changes nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backend.build_gastank_v2 import CUBE_PER_LOC_BY_TYPE, DEFAULT_CUBE_PER_LOC

DATA = Path(__file__).resolve().parent.parent / "data"
TYPE_NAMES = {0: "N/A", 1: "Bin", 2: "Pallette", 3: "Shelf", 4: "HalfPallet",
              5: "DoublePallet", 6: "RingBin", 7: "ShoeShelf", 8: "TallPallet",
              9: "BulkPallet", 10: "DrawerBinS", 11: "DrawerBinL"}
MIN_CUBE = 50.0          # ignore dust positions


def _load() -> pd.DataFrame:
    for p in (DATA / "_prev" / "user_breakdown_pre_prune.pkl",
              DATA / "cache" / "user_breakdown.pkl"):
        if p.exists():
            print(f"source: {p.name}")
            d = pd.read_pickle(p)
            d["weekstart"] = pd.to_datetime(d["weekstart"], errors="coerce")
            return d
    raise SystemExit("no user_breakdown sidecar found")


def main() -> int:
    d = _load()
    d["TypeName"] = d["TypeId"].map(TYPE_NAMES)
    dates = sorted(d["weekstart"].dropna().unique())
    t0, t1 = dates[0], dates[-1]
    span = (pd.Timestamp(t1) - pd.Timestamp(t0)).days
    print(f"window: {pd.Timestamp(t0).date()} -> {pd.Timestamp(t1).date()} ({span} days)\n")

    key = ["UserId", "SiteName", "TypeName"]
    a = (d[d.weekstart == t0].groupby(key)
         .agg(cube0=("Product_cube_stored", "sum"), loc0=("loc_count", "sum")))
    b = (d[d.weekstart == t1].groupby(key)
         .agg(cube1=("Product_cube_stored", "sum"), loc1=("loc_count", "sum")))
    j = a.join(b, how="inner").reset_index()
    j = j[j.TypeName.notna()]

    # merchant-site totals drive the additive/proportional branch
    tot = j.groupby(["UserId", "SiteName"]).agg(v0=("cube0", "sum"), v1=("cube1", "sum"))
    tot = tot[tot.v0 >= MIN_CUBE]
    j = j.merge(tot.reset_index(), on=["UserId", "SiteName"], how="inner")
    j["share"] = j.cube0 / j.v0.replace(0, np.nan)
    j["theo"] = j.TypeName.map(CUBE_PER_LOC_BY_TYPE).fillna(DEFAULT_CUBE_PER_LOC)
    j["obs"] = j.cube0 / j.loc0.replace(0, np.nan)
    j = j[j.theo > 0]

    delta = (j.v1 - j.v0).values
    up = delta > 0
    scale = np.where(j.v0 > 0, j.v1 / j.v0.replace(0, np.nan), 1.0)

    def predict(div):
        add = np.where(up, delta * j["share"].fillna(0).values / div, 0.0)
        down = j.loc0.values * np.clip(scale, 0, None)
        return np.where(up, j.loc0.values + add, down)

    preds = {
        "current  (theoretical divisor)": predict(j["theo"].values),
        "maxdiv   (max(theo, observed))": predict(
            np.maximum(j["theo"].values, np.nan_to_num(j["obs"].values, nan=0.0))),
    }
    act = j.loc1.values
    print(f"scored {j.groupby(['UserId','SiteName']).ngroups:,} merchant-sites "
          f"/ {len(j):,} merchant-site-types\n")
    print(f"  {'rule':34s} {'predicted':>12s} {'actual':>12s} {'aggregate':>10s} "
          f"{'median err':>11s} {'MAE':>8s}")
    for name, pr in preds.items():
        pr = np.nan_to_num(pr, nan=0.0)
        m = act > 0
        err = (pr[m] - act[m]) / act[m]
        print(f"  {name:34s} {pr.sum():>12,.0f} {act.sum():>12,.0f} "
              f"{100*(pr.sum()/act.sum()-1):>+9.1f}% {100*np.median(err):>+10.1f}% "
              f"{100*np.median(np.abs(err)):>7.1f}%")

    # where the rules diverge at all
    diff = np.abs(preds["maxdiv   (max(theo, observed))"]
                  - preds["current  (theoretical divisor)"])
    touched = diff > 0.5
    print(f"\n  rows where maxdiv differs: {int(touched.sum()):,} of {len(j):,} "
          f"({100*touched.mean():.1f}%) — it only ever REDUCES invented locations")
    if touched.any():
        t = j[touched].copy()
        t["cur_pred"] = preds["current  (theoretical divisor)"][touched]
        t["new_pred"] = preds["maxdiv   (max(theo, observed))"][touched]
        t["actual"] = act[touched]
        t["gain"] = (t.cur_pred - t.actual).abs() - (t.new_pred - t.actual).abs()
        g = (t.groupby(["UserId", "SiteName"])
             .agg(cur=("cur_pred", "sum"), new=("new_pred", "sum"),
                  actual=("actual", "sum"), gain=("gain", "sum"))
             .sort_values("gain", ascending=False))
        print(f"  total accuracy gain: {g.gain.sum():>+,.0f} locations\n")
        print("  biggest improvements (predicted -> actual):")
        print(g.head(10).round(0).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
