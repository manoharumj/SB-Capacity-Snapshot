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

FOUR OF THESE CAME FROM A NAME, NOT A MEASUREMENT (corrected 2026-11-06).
RingBin, ShoeShelf and DrawerBinS/L were set by CLASS — "RingBin/ShoeShelf/
DrawerBin use bin/shelf-class sizes" — i.e. a ring bin was treated as a bin and
a shoe shelf as a shelf because of what the type is called. The capacity team's
storage chart gives the actual dimensions and pallet equivalents, and the chart
is self-verifying: L x W x H / 1728 reproduces its own Cube column on every row.

    type          dims        cu ft   per 2 pallets   PE/loc     was
    Bin           21x7x11      0.94        72          1/36      1/36    ok
    Pallet        48x40x54    60.00         2          1/1       1/1     ok
    Shelf         42x12x23     6.71        21          1/10.5    1/10.5  ok
    ShoeShelf     12x12x24     2.00        32          1/16      1/10.5  WRONG
    RingBin       4x12x4       0.11       108          1/54      1/36    WRONG
    DrawerBinL    23x17x10     2.19        55          1/27.5    1/10.5  WRONG
    DrawerBinS    23x14x7      1.12       107          1/53.5    1/10.5  WRONG

A shoe shelf is a THIRD of a shelf's cube and fits 16 to a pallet, not 10.5; a
ring bin is an EIGHTH of a bin and fits 54, not 36. Measured effect on the
2026-11-06 location master: **-4,643 PE of network capacity** — ShoeShelf
-2,047 (62,537 locations), DrawerBinL -1,610 (27,354), DrawerBinS -986
(12,876), RingBin 0 (none built yet, so it is free to fix now). Site-level is
where it bites: ORD-1 Yorkville -7.2%, MDW-10 Bolingbrook 3 -5.4%, PHL-2
Trenton -4.4%, DFW-11 Denton -3.1%.

Bin, Pallet and Shelf already agreed with the chart, which is the tell that the
other four were inferred rather than looked up: the three types someone had a
real number for are right, and the four they had to guess a class for are not.

TallPallet and BulkPallet are NOT on this chart and are unchanged. TallPallet's
cu ft remains unreconciled (80 in TYPE_CUFT_CAP, 60 in CUBE_PER_LOC_BY_TYPE,
75 implied by 1.25 x 60); all 2,988 of them are at MDW-14, so beam spacing
there settles it.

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
    "RingBin":      1 / 54.0,
    "ShoeShelf":    1 / 16.0,
    "TallPallet":   1.25,      # raw 0.8  (override — DIM_PackageType stores 0)
    "BulkPallet":   4.0,       # raw 0.25 (override — DIM_PackageType stores 0)
    "DrawerBinS":   1 / 53.5,  # raw 10.5 (override — DIM_PackageType stores 0)
    "DrawerBinL":   1 / 27.5,  # raw 10.5 (override — DIM_PackageType stores 0)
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
