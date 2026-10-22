"""Single source of truth for PE-per-location conversion factors.

Update here, not in the consumers — same convention as `status.py`.

WHY THIS MODULE EXISTS (2026-09-10). This dict was previously copy-pasted into
~15 backend files. On 2026-09-10 the business-authoritative factors for
TallPallet and DrawerBinS/L were corrected, and every one of those copies was
wrong. The same duplication had already caused the 12% MoM over-projection cap
to need the identical fix applied twice (normalize_over_projected.py and
build_normalized_canonical.py — see docs/gastank_v3_investigation_log.md
Investigation 8). Import from here instead of redeclaring.

UNITS — THE THING EVERYONE GETS WRONG
`DIM_PackageType.PEConversionFactor` is **locations per PE**, not PE per
location, and not cu-ft per location. `dim_packagetype.sql`'s own header
comment ("cu-ft equivalent per location, e.g. 60 for a Pallette") is STALE and
wrong — the stored value for Pallette is 1.0, not 60. Proof it's a reciprocal,
from two unambiguous rows: HalfPallet = 2.0 (two half-pallets = 1 PE) and
DoublePallet = 0.5 (one double-pallet = 2 PE).

    PE = loc_count / raw_PEConversionFactor
       = loc_count * PE_FACTOR[TypeName]      <- what this module provides

Multiplying loc_count by the RAW factor instead inflates PE ~25x network-wide
(Bin 36 vs the correct 1/36).

THE FOUR OVERRIDES
`DIM_PackageType` stores 0 for TallPallet / BulkPallet / DrawerBinS /
DrawerBinL, which would silently drop their PE entirely (BulkPallet alone is
~7% of network PE). The values below come from the capacity team's own
conversion table (2026-09-10) and supersede the earlier guesses:

    type          raw     PE/loc    note
    BulkPallet    0.25    4.0       unchanged from the old override
    TallPallet    0.8     1.25      was 2.0  -> corrected 2026-09-10
    DrawerBinS    10.5    1/10.5    was 1/36 -> corrected 2026-09-10 (shelf-class, not bin-class)
    DrawerBinL    10.5    1/10.5    was 1/36 -> corrected 2026-09-10 (shelf-class, not bin-class)

Network effect of the correction: -57 PE (-0.02%), but site-level effects are
material where those types concentrate — MDW-14 Bolingbrook 5 -13.5%,
MKE-2 Kenosha +9.7%, FTW-1 Fort Worth +3.4%, ARR-1 North Aurora +2.5%.

NOT the same thing as cu-ft per location. `build_gastank_v2.CUBE_PER_LOC_BY_TYPE`
and `data_quality.TYPE_CUFT_CAP` hold physical cu-ft/loc and are a different
quantity — do not "fix" them with these numbers. (Note they also disagree with
each other on TallPallet/BulkPallet and with the factors here; unresolved.)
"""

# PE per occupied location, keyed by DIM_PackageType.Type (names as-stored,
# so "Pallette" not "Pallet").
PE_FACTOR: dict[str, float] = {
    "N/A":          0.0,
    "Bin":          1 / 36.0,
    "Pallette":     1.0,
    "Shelf":        1 / 10.5,
    "HalfPallet":   0.5,
    "DoublePallet": 2.0,
    "RingBin":      1 / 36.0,
    "ShoeShelf":    1 / 10.5,
    "TallPallet":   1.25,      # raw 0.8  (override — DIM_PackageType stores 0)
    "BulkPallet":   4.0,       # raw 0.25 (override — DIM_PackageType stores 0)
    "DrawerBinS":   1 / 10.5,  # raw 10.5 (override — DIM_PackageType stores 0)
    "DrawerBinL":   1 / 10.5,  # raw 10.5 (override — DIM_PackageType stores 0)
}

# Alias — several consumers historically called it PE_FACTORS (plural).
PE_FACTORS = PE_FACTOR

# ── PER-SITE OVERRIDES (2026-10-12, user directive) ───────────────────────
# The type NAME is not always the physical thing. Network-wide a "BulkPallet"
# location really is 4 pallet positions (locations named B-01*), which is why
# PE_FACTOR["BulkPallet"] is 4.0. ABE-5 Wind Gap 2 is the exception: the
# locations carrying that TypeId there are DOUBLE-pallet sized, so they hold 2
# PE, not 4. ABE-5 has 7,677 BulkPallet locations (4,613 occupied), so at the
# network factor the site was being credited with roughly double the pallet
# equivalents it can physically hold.
#
# Keyed on the SITE CODE ("ABE-5"), not the full SiteName, because consumers
# carry the site in three different shapes — the gastank's full
# "ABE-5 Wind Gap 2 (PA)", the bare code from fc_map / site_summary, and the
# airport-code key used by the planning payloads. Matching on the code prefix
# (see `site_key`) means a consumer cannot silently miss the override just
# because it holds the short form; a key miss used to look exactly like "this
# site has no override", which is how ABE-5 kept reading at the network factor
# in the growth-split dashboard and the glide-path PE view long after the
# export was fixed.
#
# Anything not listed falls through to the network PE_FACTOR, so this stays a
# narrow exception rather than a parallel table.
PE_FACTOR_SITE_OVERRIDES: dict[str, dict[str, float]] = {
    "ABE-5": {
        # physically double-pallet, not true bulk — user directive 2026-10-12
        "BulkPallet": 2.0,
    },
}


def site_key(site_name) -> str:
    """Normalise any site label to its code — "ABE-5 Wind Gap 2 (PA)" -> "ABE-5".

    The code is the leading token; everything the codebase stores is either the
    code itself or the code followed by a space and the building name.
    """
    s = str(site_name or "").strip()
    return s.split(" ", 1)[0].upper()


def pe_factor_for(site_name: str | None, type_name: str) -> float:
    """PE per occupied location for `type_name`, honouring per-site overrides.

    Use this instead of indexing PE_FACTOR directly anywhere a SiteName is in
    hand; it falls back to the network factor when the site has no override.
    """
    if site_name:
        site_map = PE_FACTOR_SITE_OVERRIDES.get(site_key(site_name))
        if site_map and type_name in site_map:
            return site_map[type_name]
    return PE_FACTOR.get(type_name, 0.0)


def pe_from_loc_counts(df, site_col: str = "SiteName", types=None):
    """Vectorised PE = sum(loc_count[type] * factor[site, type]) over a frame.

    Applies each site override as a masked correction on top of the network
    factor, so a frame with no overridden sites costs one pass per type.
    """
    import pandas as _pd  # local import keeps module import cheap
    types = [t for t in (types or PE_FACTOR) if t in df.columns]
    out = _pd.Series(0.0, index=df.index)
    sites = (df[site_col].map(site_key) if site_col in df.columns else None)
    for t in types:
        col = _pd.to_numeric(df[t], errors="coerce").fillna(0.0).astype(float)
        out = out + col * PE_FACTOR.get(t, 0.0)
        if sites is None:
            continue
        for site, overrides in PE_FACTOR_SITE_OVERRIDES.items():
            if t not in overrides:
                continue
            m = sites == site
            if m.any():
                out.loc[m] = out.loc[m] - col[m] * PE_FACTOR.get(t, 0.0) \
                                       + col[m] * overrides[t]
    return out


def pe_factor_series(sites, type_names):
    """Per-row PE factor for a LONG frame (one row per (site, TypeName)).

    `pe_from_loc_counts` covers the wide shape (one column per type); this
    covers the other one — user_breakdown, dim_packagetype joins, anything
    carrying a TypeName column. Both exist so no consumer has a reason to
    index PE_FACTOR directly when a SiteName is in hand.
    """
    import pandas as _pd
    tn = _pd.Series(type_names).astype(str)
    out = tn.map(PE_FACTOR).fillna(0.0).astype(float)
    out.index = tn.index
    if sites is None:
        return out
    sn = _pd.Series(sites).map(site_key)
    sn.index = tn.index
    for site, overrides in PE_FACTOR_SITE_OVERRIDES.items():
        m = sn == site
        if not m.any():
            continue
        for t, fac in overrides.items():
            out.loc[m & (tn == t)] = fac
    return out

# 1 PE = 60 cu ft. Used when converting a cube figure to PE without a
# per-type location breakdown.
CUFT_PER_PE = 60.0

# Location-type column names, in DIM_PackageType id order.
LOC_TYPES = list(PE_FACTOR.keys())
