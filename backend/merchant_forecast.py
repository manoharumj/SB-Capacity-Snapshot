"""Merchant-supplied forecast pinning — Out Source = "MerchForecast".

When a merchant hands us their own demand plan (AMOS H2-2026 6-month rolling
forecast, received 2026-07-29), their confirmed ON-HAND trajectory supersedes
the model's inferred trajectory at their covered sites. Their in/out flows are
throughput, not stock deltas — AMOS's PA inbound nets +16.5K plan-pallets by
Dec while their own on-hand plan says 2,955, i.e. most inbound cross-docks
straight out — so flows are carried for display/context, but STOCK is pinned
to the on-hand plan.

Why PE space, not Vol Cuft: AMOS item dims inflate Product_cube (~1.46M cuft
over ~4,200 pallet locs at ONT-11 — physically impossible), so ratios are
computed on PE (type-locs x PE factor) and all stock columns scale together,
preserving today's type mix.

Applied by build_normalized_canonical.py AND normalize_over_projected.py right
after manual_overrides.flatten_flagged (before any site re-aggregation):

  1. resolve covered rows: CompanyName ~ meta.match_regex (word-boundary —
     SAMOSA never matches) AND SiteName ~ groups.SiteRegex (CA / PA)
  2. allocate each group-month ON-HAND cuft target across the group's
     (site, uid) pairs by Now-PE share; pairs with Now PE <= 0 are skipped
  3. stock cols = Now-row values x (target_PE / now_PE); PE snapped exactly
     where the column exists
  4. In/Out Units = plan flow cuft x share, converted to units via the export
     sheet's VolumeStored/StoredUnits (NaN when unavailable — honest unknown;
     AMOS's inflated dims make these units small vs raw history, but they stay
     consistent with this file's own cube accounting)
  5. Out Source = "MerchForecast" on plan months; months past the plan horizon
     hold flat at the last plan month with In = Out ("MerchFC-hold")
  6. Δ stock cols + Net Units recomputed for pinned pairs;
     merch_forecast=True on every row of a pinned pair (momentum overlay
     excludes these from trend/wave lifts — the plan supersedes)

Scenario: MERCH_FC_SCENARIO env — BASE (default) | PEAK (+20%) | MAX (+15% on
peak). Peak/Max are the merchant's reference scenarios, not commitments.
"""
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
PLAN_FILE = DATA / "merchant_supplied_forecast.xlsx"

PE_CUFT = 60.0
PE_FACTOR = {
    "N/A": 0.0, "Bin": 1 / 36.0, "Pallette": 1.0, "Shelf": 1 / 10.5,
    "HalfPallet": 0.5, "DoublePallet": 2.0, "RingBin": 1 / 36.0,
    "ShoeShelf": 1 / 10.5, "TallPallet": 2.0, "BulkPallet": 4.0,
    "DrawerBinS": 1 / 36.0, "DrawerBinL": 1 / 36.0,
}
STOCK_COLS = ["Vol Cuft", "Reach Locs"] + list(PE_FACTOR)


def load_plan():
    """Return (meta: dict, groups: DataFrame, plan: DataFrame) or None if absent."""
    if not PLAN_FILE.exists():
        return None
    xl = pd.ExcelFile(PLAN_FILE)
    meta = dict(pd.read_excel(xl, "meta").values)
    groups = pd.read_excel(xl, "groups")
    plan = pd.read_excel(xl, "plan")
    return meta, groups, plan


def plan_covered_pairs(mm: pd.DataFrame) -> set[tuple]:
    """(SiteName, UserId) pairs the current plan file covers (name x site match).

    Used by normalize_over_projected to keep plan-pinned merchants out of the
    generic 12% MoM cap audit — the pin overwrites their rows afterwards anyway,
    so capping them first only pollutes the audit."""
    loaded = load_plan()
    if loaded is None:
        return set()
    meta, groups, _plan = loaded
    rx = re.compile(str(meta["match_regex"]), re.IGNORECASE)
    name_hit = mm["CompanyName"].astype(str).str.contains(rx, na=False)
    out: set[tuple] = set()
    for _, g in groups.iterrows():
        srx = re.compile(str(g["SiteRegex"]))
        site_hit = mm["SiteName"].astype(str).str.contains(srx, na=False)
        sub = mm[name_hit & site_hit]
        out |= set(zip(sub["SiteName"], sub["UserId"]))
    return out


def _row_pe(df: pd.DataFrame) -> pd.Series:
    pe = pd.Series(0.0, index=df.index)
    for t, f in PE_FACTOR.items():
        if t in df.columns and f:
            pe = pe + pd.to_numeric(df[t], errors="coerce").fillna(0.0) * f
    return pe


def apply_merchant_forecast(mm: pd.DataFrame, export: pd.DataFrame | None = None
                            ) -> tuple[pd.DataFrame, int]:
    """Pin plan-covered merchants' stock to their supplied on-hand trajectory.

    mm: long merchant_mom frame (one row per (site, uid, Month)).
    export: canonical export sheet (for VolumeStored/StoredUnits unit
            conversion of the display flows) — optional.
    Returns (mm, number of pinned (site, uid) pairs).
    """
    loaded = load_plan()
    if loaded is None:
        return mm, 0
    meta, groups, plan = loaded
    scenario = os.environ.get("MERCH_FC_SCENARIO", str(meta.get("scenario_default", "BASE"))).upper()
    plan = plan[plan["Scenario"] == scenario]
    if plan.empty:
        print(f"[merch_fc] no plan rows for scenario {scenario} — skipped")
        return mm, 0

    mm = mm.copy()
    if "merch_forecast" not in mm.columns:
        mm["merch_forecast"] = False

    months_axis = list(dict.fromkeys(mm["Month"].tolist()))
    fut = [m for m in months_axis if m != "Now"]
    # Only pin months strictly in the FUTURE (real calendar, not GASTANK_TODAY):
    # a plan row for the current month is already superseded by the actual
    # census in the Now anchor (AMOS's Jul row said 3.6K PE while 6.6K sat on
    # the floor with July nearly over). The 6-month rolling updates the
    # merchant promised shift this window forward naturally.
    # MERCH_FC_INCLUDE_CURRENT=1 restores pinning of the current month.
    _cur = pd.Period(datetime.today(), freq="M")
    _inc_cur = os.environ.get("MERCH_FC_INCLUDE_CURRENT", "") == "1"

    def _pp(lbl: str) -> pd.Period:
        return pd.Period(pd.to_datetime("01 " + str(lbl)), freq="M")

    plan_months = [m for m in dict.fromkeys(plan["Month"].tolist())
                   if m in fut and (_pp(m) > _cur or (_inc_cur and _pp(m) == _cur))]
    hold_months = [m for m in fut if m not in plan_months
                   and months_axis.index(m) > months_axis.index(plan_months[-1])] if plan_months else []
    if not plan_months:
        print("[merch_fc] plan months don't intersect the month axis — skipped")
        return mm, 0

    rx = re.compile(str(meta["match_regex"]), re.IGNORECASE)
    name_hit = mm["CompanyName"].astype(str).str.contains(rx, na=False)

    # per-(site,uid) cube-per-unit for flow display conversion
    cpu = {}
    if export is not None and {"SiteName", "UserId", "VolumeStored", "StoredUnits"} <= set(export.columns):
        for _, r in export.iterrows():
            v = pd.to_numeric(r["VolumeStored"], errors="coerce")
            u = pd.to_numeric(r["StoredUnits"], errors="coerce")
            if pd.notna(v) and pd.notna(u) and u > 0 and v > 0:
                cpu[(r["SiteName"], r["UserId"])] = float(v) / float(u)

    stock = [c for c in STOCK_COLS if c in mm.columns]
    has_pe = "PE" in mm.columns
    n_pairs = 0
    summary = []

    for _, g in groups.iterrows():
        gname, srx = g["Group"], re.compile(str(g["SiteRegex"]))
        site_hit = mm["SiteName"].astype(str).str.contains(srx, na=False)
        cov = mm[name_hit & site_hit]
        if cov.empty:
            continue
        # Now-PE share per (site, uid)
        now_rows = cov[cov["Month"] == "Now"]
        now_pe = _row_pe(now_rows)
        pair_pe = (pd.DataFrame({"SiteName": now_rows["SiteName"], "UserId": now_rows["UserId"], "_pe": now_pe})
                     .groupby(["SiteName", "UserId"], dropna=False)["_pe"].sum())
        pair_pe = pair_pe[pair_pe > 0]
        tot = float(pair_pe.sum())
        if tot <= 0:
            print(f"[merch_fc] {gname}: no covered pair with Now PE > 0 — skipped")
            continue

        gp = plan[plan["Group"] == gname]
        oh = gp[gp["Flow"] == "onhand"].set_index("Month")["Cuft"]
        fin = gp[gp["Flow"] == "inbound"].set_index("Month")["Cuft"]
        fout = gp[gp["Flow"] == "outbound"].set_index("Month")["Cuft"]

        for (site, uid), pe0 in pair_pe.items():
            share = float(pe0) / tot
            pair_mask = (mm["SiteName"] == site) & (mm["UserId"] == uid)
            base = mm[pair_mask & (mm["Month"] == "Now")]
            if base.empty:
                continue
            base = base.iloc[0]
            _cpu = cpu.get((site, uid), np.nan)
            last_tgt, last_out_units = None, np.nan
            for m in plan_months + hold_months:
                rmask = pair_mask & (mm["Month"] == m)
                if not rmask.any():
                    continue
                if m in plan_months:
                    tgt_pe = float(oh.get(m, 0.0)) / PE_CUFT * share
                    in_cuft = float(fin.get(m, 0.0)) * share
                    out_cuft = float(fout.get(m, 0.0)) * share
                    in_u = in_cuft / _cpu if _cpu and _cpu > 0 else np.nan
                    out_u = out_cuft / _cpu if _cpu and _cpu > 0 else np.nan
                    src = "MerchForecast"
                    last_tgt, last_out_units = tgt_pe, out_u
                else:  # hold flat past the plan horizon, steady-state flows
                    tgt_pe = last_tgt if last_tgt is not None else float(pe0)
                    in_u = out_u = last_out_units
                    src = "MerchFC-hold"
                ratio = tgt_pe / float(pe0)
                for c in stock:
                    mm.loc[rmask, c] = round(float(base[c]) * ratio, 1)
                if has_pe:
                    mm.loc[rmask, "PE"] = round(tgt_pe, 1)
                mm.loc[rmask, "In Units"] = round(in_u, 0) if pd.notna(in_u) else np.nan
                mm.loc[rmask, "Out Units"] = round(out_u, 0) if pd.notna(out_u) else np.nan
                if "Net Units" in mm.columns:
                    mm.loc[rmask, "Net Units"] = (round(in_u - out_u, 0)
                                                  if pd.notna(in_u) and pd.notna(out_u) else np.nan)
                if "Out Source" in mm.columns:
                    mm.loc[rmask, "Out Source"] = src
            mm.loc[pair_mask, "merch_forecast"] = True
            n_pairs += 1
            summary.append((gname, site, uid, float(pe0), share))

    if not n_pairs:
        return mm, 0

    # Δ recompute for pinned pairs (stock cols + PE)
    order = {m: i for i, m in enumerate(months_axis)}
    pinned = mm["merch_forecast"] == True  # noqa: E712 — pandas bool col
    sub = mm[pinned].sort_values("Month", key=lambda s: s.map(order))
    grp = sub.groupby(["SiteName", "UserId"], dropna=False, sort=False)
    for c in stock + (["PE"] if has_pe else []):
        dc = f"Δ {c}"
        if dc in mm.columns:
            mm.loc[sub.index, dc] = grp[c].diff().fillna(0).round(1)

    print(f"[merch_fc] scenario {scenario}: pinned {n_pairs} (site, uid) pairs to the "
          f"supplied on-hand plan ({meta.get('merchant', '?')}, {meta.get('source_file', '?')}):")
    for gname, site, uid, pe0, share in summary:
        print(f"  {gname}  {str(site)[:32]:<32} uid={int(uid):<8} now={pe0:>8,.0f} PE  share={share:5.1%}")
    return mm, n_pairs
