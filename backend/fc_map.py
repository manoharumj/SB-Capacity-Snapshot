"""
fc_map.py
─────────
Parser for the ops-maintained FC storage maps in SharePoint:
  Supply Chain Operations → Shared Documents → FC Maps → <SITE>.xlsx

These maps are the AUTHORITATIVE installed-location census for a building.
Unlike DIM_Shelf (which is the WMS's view) they are maintained by ops ahead of
the WMS, so map-vs-WMS is a real signal, not noise — see `BHX-3, locations that
are not on FC maps but are occupied.xlsx` for the hand-built version of exactly
that delta.

Workbook shape (per SOP "Editing FC Storage Maps", jmathew, 2026-02-02)
───────────────────────────────────────────────────────────────────────
GRID sheet
    col A          aisle number (e.g. 110)
    col B          'Odd' | 'Even'  — each aisle has two faces
    rows 1-2       bay START numbers per column (row 1 odd, row 2 even)
    cell (r, c)    Bay Configuration ID, or blank if no rack at that position

BAY CONFIGURATION sheet
    row 1          <SITE>  A  B  C  D ... (elevation letters)
    col A          config ID (e.g. 'ATL-14-2')
    cell           '<count> <type>'  e.g. '18 bins', '3 pallets', '11 shelves'

Derived rules (all from the SOP, none invented here)
────────────────────────────────────────────────────
  * REACHABILITY   elevations A-F reachable; G and above unreachable.
                   Exceptions must be explicitly requested, so a site with
                   reachable G+ racking is a data-entry exception, not the norm.
  * BIN NUMBER     P-01-100-A-1001 = picktype-floor-aisle-elevation-binid
  * FLEX / BULK    aisle-column prefixes: FLEX 'P-01-F-108', BULK 'B-01-A-108'.
                   Same bay/config rules otherwise.

SCOPE — what this module does and does not do
─────────────────────────────────────────────
DOES   count installed locations by (type, reachable, storage_class). This is
       fully determined by the grid x config expansion. No estimation.
DOES NOT reconstruct individual BinNumbers. The SOP says "each bay uses one bin
       ID across all its elevations", but observed bay-start steps are 40
       (ATL-14), 36 (ATL-12), 50 (RDG-1) — consistent with 2 x locations-per-
       elevation, i.e. one ID PER LOCATION, not per bay. Those two readings
       disagree and the SOP does not settle it. Reconstructing ids on the wrong
       reading would silently produce a map->WMS join that looks plausible and
       is wrong, so it is deliberately left out until validated against
       DIM_Shelf.BinNumber for a site with a known-good map.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

logger = logging.getLogger(__name__)

# Elevations A-F reachable, G+ not (SOP: "Reachability").
REACHABLE_ELEVATIONS = frozenset("ABCDEF")

# Map the free-text type words ops write in the Bay Configuration sheet onto the
# DIM_PackageType.Type spellings used everywhere else in this repo. 'Pallette'
# is the real stored spelling (see CLAUDE.md) -- do not "correct" it to Pallet,
# the gas-tank columns key off the raw value.
_TYPE_WORDS: dict[str, str] = {
    "bin": "Bin",
    "bins": "Bin",
    "shelf": "Shelf",
    "shelves": "Shelf",
    "pallet": "Pallette",
    "pallets": "Pallette",
    "pallette": "Pallette",
    "pallettes": "Pallette",
    "halfpallet": "HalfPallet",
    "doublepallet": "DoublePallet",
    "tallpallet": "TallPallet",
    "bulkpallet": "BulkPallet",
    "drawerbin": "DrawerBinS",
    "ringbin": "RingBin",
    "shoeshelf": "ShoeShelf",
}

# '18 bins', '3 Pallets', '11 shelves', '4  half pallets'
_CELL_RE = re.compile(r"^\s*(\d+)\s+([A-Za-z][A-Za-z\s]*?)\s*$")

_SIDES = {"odd", "even"}


@dataclass(frozen=True)
class BayLocation:
    """One homogeneous block of locations at a single bay elevation."""

    elevation: str
    loc_type: str
    count: int

    @property
    def reachable(self) -> bool:
        return self.elevation.upper() in REACHABLE_ELEVATIONS


@dataclass
class SiteMap:
    site: str
    source: Path
    # config id -> the locations installed at each of its elevations
    configs: dict[str, list[BayLocation]] = field(default_factory=dict)
    # one entry per occupied grid cell: (aisle, side, bay_index, config_id)
    bays: list[tuple[str, str, int, str]] = field(default_factory=list)
    # parse problems worth surfacing rather than swallowing
    warnings: list[str] = field(default_factory=list)


def _norm_type(word: str) -> str | None:
    key = re.sub(r"[^a-z]", "", word.lower())
    if key in _TYPE_WORDS:
        return _TYPE_WORDS[key]
    # 'half pallets' -> 'halfpallets' -> strip trailing s
    if key.endswith("s") and key[:-1] in _TYPE_WORDS:
        return _TYPE_WORDS[key[:-1]]
    return None


def _parse_config_cell(raw) -> tuple[int, str] | None:
    """'18 bins' -> (18, 'Bin'). Returns None for blanks/unparseable."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    m = _CELL_RE.match(text)
    if not m:
        return None
    count = int(m.group(1))
    loc_type = _norm_type(m.group(2))
    if loc_type is None or count <= 0:
        return None
    return count, loc_type


def _looks_like_grid(rows: list[list]) -> bool:
    """Grid sheet = some row has Odd/Even in column B."""
    return any(
        len(r) > 1 and str(r[1]).strip().lower() in _SIDES
        for r in rows
        if r
    )


def _looks_like_config(rows: list[list]) -> bool:
    """Config sheet = some cell parses as '<n> <type>'."""
    return any(
        _parse_config_cell(c) is not None
        for r in rows
        for c in (r[1:] if r else [])
    )


def _read_config_sheet(rows: list[list], smap: SiteMap) -> None:
    """Row 1 = elevation letters; col A = config id; cells = '<n> <type>'."""
    header = rows[0] if rows else []
    # Column index -> elevation letter. Col A holds the site code, not a letter.
    elevations: dict[int, str] = {}
    for idx, cell in enumerate(header[1:], start=1):
        text = str(cell).strip().upper() if cell is not None else ""
        if len(text) == 1 and text.isalpha():
            elevations[idx] = text
    if not elevations:
        smap.warnings.append("bay-config sheet has no elevation letters in row 1")
        return

    for row in rows[1:]:
        if not row or row[0] is None:
            continue
        config_id = str(row[0]).strip()
        if not config_id:
            continue
        locs: list[BayLocation] = []
        for idx, elevation in elevations.items():
            if idx >= len(row):
                continue
            parsed = _parse_config_cell(row[idx])
            if parsed is None:
                # Blank elevation is normal (a bay need not use every level).
                # Non-blank-but-unparseable is not, and is worth flagging.
                raw = row[idx]
                if raw is not None and str(raw).strip():
                    smap.warnings.append(
                        f"{config_id} elevation {elevation}: "
                        f"could not parse {str(raw).strip()!r}"
                    )
                continue
            count, loc_type = parsed
            locs.append(BayLocation(elevation, loc_type, count))
        if locs:
            smap.configs[config_id] = locs


def _read_grid_sheet(rows: list[list], smap: SiteMap) -> None:
    """col A = aisle, col B = Odd/Even, cells from col C = Bay Configuration ID."""
    for row in rows:
        if not row or len(row) < 3:
            continue
        side_raw = str(row[1]).strip().lower() if row[1] is not None else ""
        if side_raw not in _SIDES:
            continue  # header band or spacer row
        aisle = str(row[0]).strip() if row[0] is not None else ""
        if not aisle:
            continue
        # Excel stores a bare aisle number as float -> '110.0'. Keep it as the
        # integer string ops write, so it matches the aisle segment of a
        # BinNumber later. FLEX/BULK aisles are already strings ('P-01-F-108').
        if re.fullmatch(r"\d+\.0", aisle):
            aisle = aisle[:-2]
        for bay_index, cell in enumerate(row[2:], start=1):
            if cell is None:
                continue
            config_id = str(cell).strip()
            if not config_id:
                continue
            smap.bays.append((aisle, side_raw, bay_index, config_id))


def _storage_class(aisle: str) -> str:
    """FLEX and BULK are aisle-prefix variants (SOP: 'FLEX and Bulk Location Setup')."""
    head = aisle.strip().upper()
    if head.startswith("B-"):
        return "Bulk"
    if re.match(r"^P-\d+-F-", head):
        return "Flex"
    return "Permanent"


def parse_site_map(path: str | Path) -> SiteMap:
    """Parse one FC Maps/<SITE>.xlsx into a SiteMap.

    Sheets are identified by CONTENT, not name -- real files use 'Sheet1'/
    'Sheet2' as often as the SOP's 'Bay Configuration'.
    """
    path = Path(path)
    smap = SiteMap(site=path.stem.strip(), source=path)

    wb = load_workbook(path, data_only=True, read_only=True)
    try:
        sheets = {ws.title: [list(r) for r in ws.iter_rows(values_only=True)]
                  for ws in wb.worksheets}
    finally:
        wb.close()

    grid_rows = config_rows = None
    for title, rows in sheets.items():
        if grid_rows is None and _looks_like_grid(rows):
            grid_rows = rows
            continue
        if config_rows is None and _looks_like_config(rows):
            config_rows = rows

    if config_rows is None:
        smap.warnings.append("no bay-configuration sheet found")
    else:
        _read_config_sheet(config_rows, smap)
    if grid_rows is None:
        smap.warnings.append("no grid sheet found")
    else:
        _read_grid_sheet(grid_rows, smap)

    # A bay pointing at a config that does not exist contributes ZERO capacity
    # and would otherwise vanish silently -- the exact failure mode that let
    # whole sites drop out of the gastank universe sheet. Surface it loudly.
    missing: dict[str, int] = {}
    for _aisle, _side, _idx, config_id in smap.bays:
        if config_id not in smap.configs:
            missing[config_id] = missing.get(config_id, 0) + 1
    for config_id, n in sorted(missing.items()):
        smap.warnings.append(
            f"{n} bay(s) reference undefined config {config_id!r} -- "
            f"their capacity is NOT counted"
        )
    return smap


def site_capacity(smap: SiteMap) -> "pd.DataFrame":
    """Expand grid x config into a per-(type, reachable, storage_class) census.

    Columns: site, loc_type, reachable, storage_class, locs, pe.
    PE uses backend.pe_factors -- the single source of truth -- so a map-derived
    ceiling is directly comparable to the gastank's Total_PE_Capacity.
    """
    import pandas as pd

    from backend.pe_factors import PE_FACTOR

    rows: list[dict] = []
    for aisle, _side, _bay_index, config_id in smap.bays:
        locs = smap.configs.get(config_id)
        if not locs:
            continue  # already warned about in parse_site_map
        klass = _storage_class(aisle)
        for loc in locs:
            rows.append(
                {
                    "site": smap.site,
                    "loc_type": loc.loc_type,
                    "reachable": loc.reachable,
                    "storage_class": klass,
                    "locs": loc.count,
                }
            )
    if not rows:
        return pd.DataFrame(
            columns=["site", "loc_type", "reachable", "storage_class", "locs", "pe"]
        )

    df = (
        pd.DataFrame(rows)
        .groupby(["site", "loc_type", "reachable", "storage_class"], as_index=False)["locs"]
        .sum()
    )
    unknown = sorted(set(df["loc_type"]) - set(PE_FACTOR))
    if unknown:
        smap.warnings.append(
            f"no PE factor for type(s) {unknown} -- counted as 0 PE"
        )
    # site-aware — ABE-5 BulkPallet is 2 PE/loc, not the network 4
    from backend.pe_factors import pe_factor_series
    df["pe"] = df["locs"] * pe_factor_series(df["site"], df["loc_type"])
    return df.sort_values(
        ["storage_class", "reachable", "loc_type"], ascending=[True, False, True]
    ).reset_index(drop=True)
