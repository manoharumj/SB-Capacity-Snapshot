"""Data-quality flags for merchant-level cube accounting.

Dims-sanity check (AMOS lesson, 2026-07-29): some merchants' item dims are
inflated, so Product_cube (Quantity x L x W x H) wildly overstates physical
volume — AMOS @ ONT-11 carried 1.46M "cuft" across ~4,200 pallet locations
(347 cuft per 60-cuft pallet loc, ~5.8x physical). Every AMOS projection
blow-up traced back to that: cube-based trajectories, cube-derived flows and
cube-per-unit conversions all inherit the poison. Location counts (and PE
derived from them) are the trustworthy lens.

`add_dims_flags(export)` computes, per (SiteName, UserId) row:
    dims_ratio   = VolumeStored / sum(current_<type> locs x physical cuft cap)
    dims_suspect = ratio >= DIMS_SUSPECT_RATIO (default 2.5)

Threshold rationale: legit overfill / dense stacking runs 1.2-1.5x (Product
Cube % is allowed to exceed 100), so 2.5x separates real dims garbage from
honest density. Rows with < MIN_LOC_CUFT of location capacity are skipped
(dust / pure outside-map storage — a different problem, not a dims one).

Consumers: build_normalized_canonical.py and normalize_over_projected.py call
this on the export sheet and mirror the flag onto merchant_mom rows so pivots
can filter on it. Downstream guidance: when dims_suspect, prefer PE /
type-loc-based cube (locs x physical cap) over VolumeStored-derived numbers.
"""
import numpy as np
import pandas as pd

# Physical cuft per occupied location, by DIM_PackageType.Type name.
# RingBin/ShoeShelf/DrawerBin use bin/shelf-class sizes (DIM_PackageType is
# authoritative for names; historical.sql's 6=Tote/7=Cart comment is stale).
# Physical cu ft per location. Bin / Pallette / Shelf / ShoeShelf / RingBin /
# DrawerBinS / DrawerBinL are the capacity team's storage chart (2026-11-06),
# where L x W x H / 1728 reproduces the chart's own Cube column on every row —
# see pe_factors.py for the full table and what it corrected. The four that
# changed had been set by TYPE NAME rather than by measurement.
TYPE_CUFT_CAP = {
    "N/A": 0.0, "Bin": 0.94, "Pallette": 60.0, "Shelf": 6.71,
    "HalfPallet": 30.0, "DoublePallet": 120.0, "RingBin": 0.11,
    "ShoeShelf": 2.0, "TallPallet": 80.0, "BulkPallet": 240.0,
    "DrawerBinS": 1.12, "DrawerBinL": 2.19,
}
# BulkPallet was 120.0 until 2026-10-07. CLAUDE.md recorded this table as
# disagreeing with pe_factors.PE_FACTOR on BulkPallet and marked it unresolved;
# the user (Network & Capacity Planning) confirmed the physical fact — one bulk
# pallet location = 4 normal pallets — so the two now agree: PE_FACTOR 4.0
# PE/loc x CUFT_PER_PE 60 = 240 cu ft/loc. The old 120 understated bulk capacity
# and so OVERSTATED dims_ratio for bulk-heavy rows, producing false
# dims_suspect flags. Measured impact on the 2026-10-05 export: 54 -> 52
# flagged, the two dropped being Kiwi Biosciences @ ABE-5 (3.59 -> 1.80) and
# Liquid Youth Nutrition @ RNO-3 (2.92 -> 1.62) — both bulk-heavy, both honest
# density rather than dims garbage. TallPallet (80.0 here vs PE_FACTOR's
# 1.25 x 60 = 75) is still unreconciled and was NOT touched.
DIMS_SUSPECT_RATIO = 2.5
MIN_LOC_CUFT = 500.0   # need a meaningful location footprint to judge dims


def dims_ratio_series(export: pd.DataFrame) -> pd.Series:
    """stored cube / physical location capacity, per export row.

    THE ONLY definition of this ratio. `add_dims_flags` and
    `wro_commitment.dims_suspect_pairs` both call it — they previously each
    computed it, and on 2026-10-12 they disagreed: the site-aware BulkPallet
    ceiling had been added here but not there, so AMOS @ ABE-5 came out
    suspect (2.51) for the dims_suspect column and NOT suspect (1.26) for the
    gate gating the booked-WRO floor. It therefore got a WRO floor on
    dims-corrupted cube, which released it from 7,488 PE to 10,488 by May 2027.
    Do not re-implement this; call it.

    Capacity is SITE-AWARE: ABE-5's BulkPallet locations are double-pallet
    sized (120 cu ft), not the network 240. Using the network figure there
    inflates the denominator and HIDES real dims problems at that site.
    Mirrors pe_factors.PE_FACTOR_SITE_OVERRIDES.
    """
    from backend.pe_factors import (PE_FACTOR_SITE_OVERRIDES, CUFT_PER_PE,
                                    site_key)

    cap = pd.Series(0.0, index=export.index)
    sites = export["SiteName"].map(site_key) if "SiteName" in export.columns else None
    for t, c in TYPE_CUFT_CAP.items():
        col = f"current_{t}"
        if col not in export.columns or not c:
            continue
        vals = pd.to_numeric(export[col], errors="coerce").fillna(0.0)
        cap = cap + vals * c
        if sites is None:
            continue
        for site, ov in PE_FACTOR_SITE_OVERRIDES.items():
            if t not in ov:
                continue
            m = sites == site
            if m.any():
                cap.loc[m] = cap.loc[m] - vals[m] * c + vals[m] * (ov[t] * CUFT_PER_PE)
    vol = pd.to_numeric(export.get("VolumeStored"), errors="coerce").fillna(0.0)
    ratio = np.where(cap >= MIN_LOC_CUFT, vol / cap.replace(0, np.nan), np.nan)
    return pd.Series(ratio, index=export.index)


def add_dims_flags(export: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Add dims_ratio + dims_suspect to the export frame. Returns (df, n_flagged)."""
    export = export.copy()
    ratio = dims_ratio_series(export)
    export["dims_ratio"] = ratio.round(2)
    export["dims_suspect"] = ratio >= DIMS_SUSPECT_RATIO
    n = int(export["dims_suspect"].sum())
    if n:
        worst = export[export["dims_suspect"]].nlargest(5, "dims_ratio")
        print(f"[dims] {n} merchant-sites flagged dims_suspect (stored cube >= "
              f"{DIMS_SUSPECT_RATIO}x physical loc capacity). Worst:")
        for _, r in worst.iterrows():
            print(f"  {str(r.get('SiteName'))[:30]:<30} uid={r.get('UserId')} "
                  f"{str(r.get('CompanyName'))[:24]:<24} ratio={r['dims_ratio']:.1f}x "
                  f"({r.get('VolumeStored'):,.0f} cuft stored)")
    return export, n


def mirror_flag_to_mm(mm: pd.DataFrame, export: pd.DataFrame) -> pd.DataFrame:
    """Copy dims_suspect onto merchant_mom rows by (SiteName, UserId)."""
    if "dims_suspect" not in export.columns:
        return mm
    # groupby-max: export can carry duplicate (site, uid) keys (e.g. NaN-uid
    # pipeline rows) — any flagged duplicate marks the pair suspect
    key = (export.groupby(["SiteName", "UserId"], dropna=False)["dims_suspect"].max())
    idx = pd.MultiIndex.from_frame(mm[["SiteName", "UserId"]])
    mm = mm.copy()
    mm["dims_suspect"] = idx.map(key).fillna(False).astype(bool)
    return mm
