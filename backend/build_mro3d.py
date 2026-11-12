"""Build 3D-viewer data for the MRO warehouse concept from its CAD drawing.

Independent sibling of build_warehouse3d.py (Smoketree) — deliberately NOT
importing from it, so nothing about the Smoketree pipeline can be affected by
changes here. Generic geometry helpers below are intentionally duplicated.

Input : data/mro/mro.dxf      (converted from the .dwg via aspose-cad)
        data/mro/atoms.pkl    (cached parse; full DXF extent, not plan-windowed)
Output: data/mro/mro.json          - structured geometry for the Three.js viewer
        data/mro/floor.png         - floor texture
        data/mro/minimap.png       - full plan render (for HUD minimap)
        data/mro/overlay_check.png - QA overlay: extracted rows on top of the plan

Run:  python -m backend.build_mro3d [--no-texture]

Site facts (confirmed by direct DWG inspection, 2026-08-30):
  - Building envelope from A-WALL-EXTR: x 735-8334, y 7576-12674 (in), single
    rectangular building, ~633 x 425 ft. Dock/door wall is the NORTH wall
    (A-DOOR-LEVELER sits at y ~12577-12674).
  - Dominant rack layer "0 - enVista - Rack" (28,647 polylines) is ONE uniform
    selective-rack system used for ~90% of the floor: 42" deep, 96" bay pitch
    (2 pallets/bay), drawn as a beam-face rect (~42"w x 3"h, marks each bay
    boundary) + a post-line rect (~2"w x 96"h, marks each bay's sides) + a
    small pallet-position icon pair per bay. Confirmed via point-level sample
    (see session notes) — geometrically the same family as Smoketree's
    "EXISTING Selective Rack" (depth 42, 2 plt/bay), just drawn with explicit
    per-bay rects instead of simple post rects.
  - Individual pallet-FOOTPRINT icons (~39x48", i.e. a drawn 40x48 pallet) are
    used directly for STAGING areas (no vertical rack) — inbound pallet
    staging (top strip, y ~12000-12400) and pallet staging/retailer labeling
    (center pocket, x ~3350-3800 y ~10450-11300). Counted directly, not via
    bay templates.
  - "0 Mod config 1" + "AAA_SHELVING"/"AAAGREYBIN" (small pocket, x ~7150-7650
    y ~10750-11700) = D2C pick & pack (CFR + shelving, 256 SKUs per the
    concept slide). Densely hatched — modeled as a zone box for this first
    pass, not fully geometrically extracted (small footprint, low priority
    vs. the 800+ bay reserve block).
  - Office block: bottom-right, walled room with furniture layers
    (A-FURN-P-SEAT/TABLE), matches OFFICE/VESTIBULE/OPEN OFFICE/BREAKROOM/
    CONFERENCE/CUBICLE text labels pulled via aspose get_strings().
  - enVista concept-layout slide (26-08-20, shared by user) states: Inbound
    pallet staging 192 cap (avg 108/peak 673 per day); Outbound staging
    (freight+parcel); Pallet staging/retailer labeling 14,200 SF, 340+
    staging; D2C pick & pack, 256 SKUs; Reserve full pallet storage capacity
    18,360 / on-hand 16,000. RACK LEVEL COUNT IS UNCONFIRMED — the drawing's
    own bulk-volume note ("3.5' deep x 33.3' high x 8' long") gives overall
    rack height (400") but not level count; levels=7 is a placeholder
    (matches Smoketree's EXISTING type at a similar 360-400in height) pending
    reconciliation against the 18,360-pallet stated capacity once geometry
    gives a real bay count.
"""
from __future__ import annotations

import json
import math
import pickle
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MRO = ROOT / "data" / "mro"
DXF_PATH = MRO / "mro.dxf"
ATOMS_PKL = MRO / "atoms.pkl"

# Generous plan window — excludes the far-away rack-elevation detail blocks
# and site/civil sheet (which live past x~9000 and out past y~30000+).
PLAN = dict(x0=300.0, x1=8600.0, y0=7300.0, y1=13100.0)

# Building envelope from A-WALL-EXTR extents
BLDG = dict(x0=734.9, x1=8334.1, y0=7576.2, y1=12673.6)

CLEAR_HEIGHT_IN = 480.0  # "CLEAR HEIGHT - 40 FT." (same clear height text as Smoketree)

# Rack-type registry. "MAIN" is the one dominant selective-rack system that
# covers the Reserve Full Pallet Storage zone (levels UNCONFIRMED, see notes).
RACK_TYPES = {
    # levels=5 -> 2021 geo bays x 2 plt/bay x 5 = 20,210 (closest buildable
    # level count to the stated 18,360 capacity, ~10% over; levels=4 would
    # give 16,168, suspiciously close to the *on-hand* 16,000 instead of
    # capacity). UNCONFIRMED — flag until an elevation/rack-schedule exists.
    "MAIN": dict(label="Selective Pallet Rack (Reserve)", height=400, levels=5, depth=42,
                bay=96, color="#4A90D9", category="pallet", plt_per_bay=2,
                note="Levels unconfirmed — 5 fits the stated 18,360-pallet "
                     "capacity best among integer options; verify against the "
                     "rack elevation schedule when available"),
}

# Storage unit dims (inches) — pallet/gaylord reused verbatim from the
# Smoketree project's registry (independently declared here per the
# isolation plan, not imported).
STORAGE_TYPES = {
    "pallet": dict(label="Pallet", w=40, d=48, h=54, cube=60.0, per_2plt_bay=2),
}

# Functional zones, per the enVista "Concept Layout" slide (26-08-20) mapped
# onto the CAD regions identified by direct inspection. Bboxes for the two
# not-yet-geometrically-extracted zones (D2C, Office) are approximate —
# refine once walls/furniture are cross-checked visually.
AREAS = {
    "RESERVE": dict(label="Reserve Full Pallet Storage",
                    stated_pallets=18360, stated_on_hand=16000,
                    note="enVista concept slide 26-08-20. Capacity 18,360 pallets, "
                         "on-hand 16,000. Geometry = MAIN rack type."),
    "INBOUND": dict(label="Inbound Pallet Staging",
                    stated_pallets=192,
                    note="192 pallet capacity; inbound/day avg 108, peak 673. "
                         "Individual pallet-footprint icons, no rack."),
    "RETAIL_LABEL": dict(label="Pallet Staging / Retailer Labelling",
                    stated_sf=14200, stated_pallets=340,
                    note="14,200 SF, 340+ pallet staging positions available. "
                         "Individual pallet-footprint icons, no rack."),
    "D2C": dict(label="D2C Pick & Pack",
                    stated_skus=256,
                    note="CFR (carton flow rack) and shelving, 256 D2C SKUs. "
                         "Zone box for this pass — not yet geometrically extracted."),
    "OUTBOUND": dict(label="Outbound Staging",
                    note="Freight and parcel. Location TBD from dock-door layout."),
}

ZONES = [
    dict(name="Inbound Pallet Staging",              x0=350,  y0=11950, x1=6950, y1=12450, kind="storage"),
    dict(name="Pallet Staging / Retailer Labelling",  x0=3300, y0=10400, x1=3850, y1=11350, kind="storage"),
    dict(name="D2C Pick & Pack (256 SKUs)",           x0=7100, y0=10700, x1=7650, y1=11750, kind="pack"),
    dict(name="Office",                               x0=7250, y0=7576,  x1=8334, y1=8150,  kind="office"),
]


# ---------------------------------------------------------------- DXF parsing

def parse_atoms(dxf_path: Path):
    """One pass over the DXF -> list of (layer, closed, [xy...])."""
    import ezdxf

    t0 = time.time()
    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    print(f"  ezdxf read in {time.time()-t0:.0f}s", flush=True)

    atoms = []
    t0 = time.time()
    for e in msp.query("POLYLINE"):
        pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
        if len(pts) < 2:
            continue
        atoms.append((e.dxf.layer, bool(e.is_closed), pts))
    print(f"  {len(atoms)} atoms collected in {time.time()-t0:.0f}s", flush=True)
    return atoms


def load_atoms(reparse=False):
    if ATOMS_PKL.exists() and not reparse:
        t0 = time.time()
        with open(ATOMS_PKL, "rb") as f:
            atoms = pickle.load(f)
        print(f"atoms.pkl loaded ({len(atoms)} atoms) in {time.time()-t0:.0f}s", flush=True)
        return atoms
    print("parsing DXF (first run, several minutes)...", flush=True)
    atoms = parse_atoms(DXF_PATH)
    with open(ATOMS_PKL, "wb") as f:
        pickle.dump(atoms, f, protocol=4)
    print("atoms cached ->", ATOMS_PKL, flush=True)
    return atoms


# ------------------------------------------------------------------ helpers
# (duplicated from build_warehouse3d.py — generic geometry, not site-specific)

def bbox(pts):
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def is_rect(pts, w_lo, w_hi, h_lo, h_hi):
    p = pts[:-1] if len(pts) > 1 and pts[0] == pts[-1] else pts
    if len(p) != 4:
        return None
    x0, y0, x1, y1 = bbox(p)
    w, h = x1 - x0, y1 - y0
    if w_lo <= w <= w_hi and h_lo <= h <= h_hi:
        return (x0, y0, x1, y1)
    return None


def cluster_1d(vals, gap):
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    groups, cur = [], [order[0]] if order else []
    for i in order[1:]:
        if vals[i] - vals[cur[-1]] > gap:
            groups.append(cur)
            cur = [i]
        else:
            cur.append(i)
    if cur:
        groups.append(cur)
    return groups


def directional_rows(centers, cross_tol, along_gap, min_count):
    n = len(centers)
    unused = set(range(n))
    rows = []

    def pass_dir(idx_pool, orient):
        got = []
        if not idx_pool:
            return got
        idxs = list(idx_pool)
        cross = [centers[i][0] if orient == "v" else centers[i][1] for i in idxs]
        for g in cluster_1d(cross, cross_tol):
            lane = [idxs[k] for k in g]
            along = [centers[i][1] if orient == "v" else centers[i][0] for i in lane]
            for g2 in cluster_1d(along, along_gap):
                row = [lane[k] for k in g2]
                if len(row) >= min_count:
                    got.append(dict(orient=orient, items=row))
        return got

    for r in pass_dir(unused, "v"):
        xs = [centers[i][0] for i in r["items"]]; ys = [centers[i][1] for i in r["items"]]
        if (max(ys) - min(ys)) >= 1.5 * (max(xs) - min(xs) + 1):
            rows.append(r)
            unused -= set(r["items"])
    for r in pass_dir(unused, "h"):
        xs = [centers[i][0] for i in r["items"]]; ys = [centers[i][1] for i in r["items"]]
        if (max(xs) - min(xs)) >= 1.5 * (max(ys) - min(ys) + 1):
            rows.append(r)
            unused -= set(r["items"])
    return rows


def _dedupe(sorted_vals, tol):
    out = []
    for v in sorted_vals:
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


# ------------------------------------------------------------- wall / shell

def extract_wall_runs(atoms, layer="A-WALL-EXTR", snap=3.0, bridge=84.0, min_len=24.0):
    horiz = defaultdict(list)
    vert = defaultdict(list)
    for ly, closed, pts in atoms:
        if ly != layer:
            continue
        for i in range(len(pts) - 1):
            (ax, ay), (bx, by) = pts[i], pts[i + 1]
            if abs(ay - by) <= snap:
                y = round((ay + by) / 2 / snap) * snap
                horiz[y].append((min(ax, bx), max(ax, bx)))
            elif abs(ax - bx) <= snap:
                x = round((ax + bx) / 2 / snap) * snap
                vert[x].append((min(ay, by), max(ay, by)))

    def merge_axis(dd):
        out = []
        keys = sorted(dd.keys())
        used = set()
        for k in keys:
            if k in used:
                continue
            group = [k]
            for k2 in keys:
                if k2 not in used and k2 != k and abs(k2 - k) <= 8.0:
                    group.append(k2); used.add(k2)
            used.add(k)
            ivals = sorted(iv for kk in group for iv in dd[kk])
            merged = []
            for a, b in ivals:
                if merged and a - merged[-1][1] <= bridge:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            pos = sum(group) / len(group)
            for a, b in merged:
                if b - a >= min_len:
                    out.append((pos, a, b))
        return out

    runs = []
    for y, a, b in merge_axis(horiz):
        runs.append(dict(x0=a, y0=y, x1=b, y1=y))
    for x, a, b in merge_axis(vert):
        runs.append(dict(x0=x, y0=a, x1=x, y1=b))
    return runs


def extract_dock_doors(atoms):
    """Cluster A-DOOR-LEVELER geometry along the dock wall into door positions.

    MRO's dock wall is the NORTH wall (y ~12577-12674), unlike Smoketree's.
    """
    xs = []
    for ly, closed, pts in atoms:
        if ly != "A-DOOR-LEVELER":
            continue
        x0, y0, x1, y1 = bbox(pts)
        if y0 > 12400:
            xs.append(((x0 + x1) / 2, x1 - x0))
    if not xs:
        return []
    doors = []
    DOCK_WALL_Y = BLDG["y1"]
    centers = [c for c, w in xs]
    for g in cluster_1d(centers, 40.0):
        cs = [centers[i] for i in g]
        c = sum(cs) / len(cs)
        doors.append(dict(x=round(c, 1), y=DOCK_WALL_Y, w=108))
    doors.sort(key=lambda d: d["x"])
    for i, d in enumerate(doors):
        d["id"] = f"DOCK-{i+1:02d}"
    return doors


def extract_columns(atoms):
    pts_all = []
    for ly, closed, pts in atoms:
        if ly != "S-FRAM-COLUMN":
            continue
        x0, y0, x1, y1 = bbox(pts)
        if x1 - x0 > 40 or y1 - y0 > 40:
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if BLDG["x0"] < cx < BLDG["x1"] and BLDG["y0"] < cy < BLDG["y1"]:
            pts_all.append((cx, cy))
    cols = []
    for cx, cy in pts_all:
        if not any((cx - a) ** 2 + (cy - b) ** 2 < 15 ** 2 for a, b in cols):
            cols.append((cx, cy))
    return [dict(x=round(a, 1), y=round(b, 1)) for a, b in cols]


# ------------------------------------------------------------- rack layers

def rows_from_beam_rects(atoms, layer, rect_w, rect_len, rtype, cross_tol=30.0,
                         along_gap=160.0):
    """One bay boundary drawn as a thin rect (w x len) -> vertical/horizontal rows."""
    rects = []
    for ly, closed, pts in atoms:
        if ly != layer:
            continue
        r = is_rect(pts, rect_w - 2, rect_w + 2, rect_len - 4, rect_len + 4)
        if r:
            rects.append(r)
    if not rects:
        return []
    centers = [((r[0] + r[2]) / 2, (r[1] + r[3]) / 2) for r in rects]
    rows_idx = directional_rows(centers, cross_tol, along_gap, min_count=2)
    rows = []
    for rw in rows_idx:
        items = rw["items"]
        rx0 = min(rects[i][0] for i in items); rx1 = max(rects[i][2] for i in items)
        ry0 = min(rects[i][1] for i in items); ry1 = max(rects[i][3] for i in items)
        along = sorted({round(rects[i][1], 0) for i in items}) if rw["orient"] == "v" \
            else sorted({round(rects[i][0], 0) for i in items})
        bays = []
        for a in along:
            if not bays or a - bays[-1] > rect_len * 0.5:
                bays.append(a)
        depth = RACK_TYPES[rtype]["depth"]
        if rw["orient"] == "v":
            cx = (rx0 + rx1) / 2
            rows.append(dict(orient="v", x0=cx - depth / 2, x1=cx + depth / 2,
                             y0=ry0, y1=ry1, bays=[round(b, 1) for b in bays],
                             bay_len=rect_len, type=rtype))
        else:
            cy = (ry0 + ry1) / 2
            rows.append(dict(orient="h", x0=rx0, x1=rx1, y0=cy - depth / 2,
                             y1=cy + depth / 2, bays=[round(b, 1) for b in bays],
                             bay_len=rect_len, type=rtype))
    return rows


def count_pallet_icons(atoms, region, w_lo=35, w_hi=45, h_lo=44, h_hi=52):
    """Count individually-drawn pallet-footprint icons (~39x48") in a region —
    used for staging zones, which have no vertical rack. Drawn as a box +
    both diagonals (8 points, not a clean 4-point rect), so this checks the
    overall bbox rather than using is_rect."""
    x0, y0, x1, y1 = region
    n = 0
    pts_out = []
    for ly, closed, pts in atoms:
        if ly != "0 - enVista - Rack":
            continue
        bx0, by0, bx1, by1 = bbox(pts)
        w, h = bx1 - bx0, by1 - by0
        if not (w_lo <= w <= w_hi and h_lo <= h <= h_hi):
            continue
        cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            n += 1
            pts_out.append((round(cx, 1), round(cy, 1)))
    return n, pts_out


def split_at_outlier_gaps(frames):
    """Split a frame list where a gap is an outlier vs the row's median bay
    (cross-aisles/tunnels sit between two real frames and would otherwise be
    read as one wide bay). Same fix as build_warehouse3d.py."""
    gaps = [frames[i + 1] - frames[i] for i in range(len(frames) - 1)]
    if not gaps:
        return [frames]
    reg = [g for g in gaps if g <= 200]
    cut = max(1.35 * statistics.median(reg), 60.0) if len(reg) >= 3 else 200.0
    segs, start = [], 0
    for i, g in enumerate(gaps):
        if g > cut or g > 200:
            segs.append(frames[start:i + 1])
            start = i + 1
    segs.append(frames[start:])
    return [s for s in segs if len(s) >= 2]


def finalize_rows(all_rows):
    out = []
    counter = defaultdict(int)
    for r in sorted(all_rows, key=lambda r: (r["type"], r.get("x0", 0), r.get("y0", 0))):
        t = r["type"]
        spec = RACK_TYPES[t]
        length = (r["y1"] - r["y0"]) if r["orient"] == "v" else (r["x1"] - r["x0"])
        if length < 60:
            continue
        if "frames" not in r:
            if "bays" in r:
                bl = r.get("bay_len", spec["bay"])
                fr = [b for b in r["bays"]] + [r["bays"][-1] + bl]
            else:
                start = r["y0"] if r["orient"] == "v" else r["x0"]
                n = max(1, round(length / spec["bay"]))
                fr = [start + i * (length / n) for i in range(n + 1)]
            r["frames"] = fr
        r.pop("bays", None)
        r.pop("bay_len", None)
        for seg in split_at_outlier_gaps(r["frames"]):
            if seg[-1] - seg[0] < 60:
                continue
            nr = dict(r)
            nr["frames"] = [round(f, 1) for f in seg]
            if nr["orient"] == "v":
                nr["y0"], nr["y1"] = seg[0], seg[-1]
            else:
                nr["x0"], nr["x1"] = seg[0], seg[-1]
            counter[t] += 1
            nr["id"] = f"{t}-{counter[t]:03d}"
            nr["height"] = spec["height"]
            nr["levels"] = spec["levels"]
            for k in ("x0", "x1", "y0", "y1"):
                nr[k] = round(nr[k], 1)
            out.append(nr)
    return out


def row_positions(r, spec):
    """Pallet positions per row = bays x levels x plt_per_bay (MAIN type only;
    staging zones are counted separately via count_pallet_icons)."""
    bays = max(0, len(r["frames"]) - 1)
    plt = bays * spec["levels"] * spec.get("plt_per_bay", 0)
    return dict(bays=bays, pallets=plt)


# ---------------------------------------------------------------- textures

SKIP_TEXTURE_LAYERS = {"2DIMEN", "DIM", "Defpoints", "GUIDELINES", "A-ANNO-TEXT SMALL",
                       "A-ANNO-NOTE", "EXISTING$0$1E_MONUMENTS - TEXT",
                       "EXISTING$0$1E_BNDRY - PARCEL TEXT", "1P_BLDGTEXT",
                       "SITE6$0$1P_BLDGTEXT", "SITE$0$1P_BLDGTEXT"}
RACK_LAYERS = {"0 - enVista - Rack", "0 - enVista - Rack 10 ft aisle",
               "0 Mod config 1", "AAA_SHELVING", "AAAGREYBIN", "Shelving"}


def render_texture(atoms, path, include_racks, px_w=8192):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    x0, x1 = BLDG["x0"] - 120, BLDG["x1"] + 120
    y0, y1 = BLDG["y0"] - 120, BLDG["y1"] + 120
    px_h = int(px_w * (y1 - y0) / (x1 - x0))
    dpi = 100
    fig = plt.figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_facecolor("#f4f1ec")

    segs, cols = [], []
    for ly, closed, pts in atoms:
        if ly in SKIP_TEXTURE_LAYERS:
            continue
        if not any(x0 - 200 <= px <= x1 + 200 and y0 - 200 <= py <= y1 + 200 for px, py in pts):
            continue
        if not include_racks and ly in RACK_LAYERS:
            continue
        color = "#3a3a3a"
        if ly.startswith("A-FURN") or ly == "0":
            color = "#7a7a72"
        elif ly in RACK_LAYERS:
            color = "#9a5b3c"
        for i in range(len(pts) - 1):
            (axp, ayp), (bxp, byp) = pts[i], pts[i + 1]
            if (x0 <= axp <= x1 and y0 <= ayp <= y1) or (x0 <= bxp <= x1 and y0 <= byp <= y1):
                segs.append(((axp, ayp), (bxp, byp)))
                cols.append(color)
        if closed and len(pts) > 2:
            segs.append((pts[-1], pts[0]))
            cols.append(color)
    ax.add_collection(LineCollection(segs, colors=cols, linewidths=0.5))
    ax.set_xlim(x0, x1); ax.set_ylim(y0, y1)
    ax.set_xticks([]); ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    fig.savefig(path, facecolor="#f4f1ec")
    plt.close(fig)
    return dict(x0=x0, y0=y0, x1=x1, y1=y1, px_w=px_w, px_h=px_h)


def render_overlay_check(atoms, rows, doors, cols, walls, staging_pts, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    from matplotlib.patches import Rectangle

    fig, ax = plt.subplots(figsize=(24, 16), dpi=110)
    segs = []
    for ly, closed, pts in atoms:
        if ly in SKIP_TEXTURE_LAYERS:
            continue
        if not any(PLAN["x0"] <= x <= PLAN["x1"] and PLAN["y0"] <= y <= PLAN["y1"] for x, y in pts):
            continue
        for i in range(len(pts) - 1):
            segs.append((pts[i], pts[i + 1]))
    ax.add_collection(LineCollection(segs, colors="#cccccc", linewidths=0.2))

    for r in rows:
        c = RACK_TYPES[r["type"]]["color"]
        ax.add_patch(Rectangle((r["x0"], r["y0"]), r["x1"] - r["x0"], r["y1"] - r["y0"],
                               fill=True, alpha=0.45, facecolor=c, edgecolor=c, lw=0.8))
    for cx, cy in staging_pts:
        ax.plot(cx, cy, marker="s", ms=1.5, color="#e07a1f", alpha=0.6)
    for d in doors:
        ax.add_patch(Rectangle((d["x"] - d["w"] / 2, d["y"] - 30), d["w"], 60,
                               fill=True, facecolor="#22aa22", alpha=0.8))
    for c in cols:
        ax.plot(c["x"], c["y"], "k+", ms=4, mew=1)
    for w in walls:
        ax.plot([w["x0"], w["x1"]], [w["y0"], w["y1"]], "-", color="#222266", lw=1.2)
    ax.set_xlim(PLAN["x0"], PLAN["x1"]); ax.set_ylim(PLAN["y0"], PLAN["y1"])
    ax.set_aspect("equal")
    ax.set_title("MRO extraction overlay check")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


# -------------------------------------------------------------------- main

def main():
    args = set(sys.argv[1:])
    MRO.mkdir(parents=True, exist_ok=True)
    atoms = load_atoms(reparse="--reparse" in args)

    print("extracting shell...", flush=True)
    walls = extract_wall_runs(atoms)
    walls_int = extract_wall_runs(atoms, layer="A-WALL-INTR", bridge=18.0)
    walls_int += extract_wall_runs(atoms, layer="A-INT WALL", bridge=18.0)
    doors = extract_dock_doors(atoms)
    columns = extract_columns(atoms)
    print(f"  walls={len(walls)} interior={len(walls_int)} docks={len(doors)} columns={len(columns)}",
          flush=True)

    print("extracting main reserve rack...", flush=True)
    rows = rows_from_beam_rects(atoms, "0 - enVista - Rack", rect_w=42, rect_len=3, rtype="MAIN")
    rows = finalize_rows(rows)
    for r in rows:
        r["area"] = "RESERVE"
        r["positions"] = row_positions(r, RACK_TYPES[r["type"]])
    geo_bays = sum(r["positions"]["bays"] for r in rows)
    geo_pallets = sum(r["positions"]["pallets"] for r in rows)
    print(f"  MAIN: rows={len(rows)} bays={geo_bays} pallets(@levels={RACK_TYPES['MAIN']['levels']})={geo_pallets}"
          f"  (stated capacity: {AREAS['RESERVE']['stated_pallets']})", flush=True)
    if geo_bays:
        implied_levels = AREAS["RESERVE"]["stated_pallets"] / (geo_bays * RACK_TYPES["MAIN"]["plt_per_bay"])
        print(f"  levels implied by stated capacity / geo bays: {implied_levels:.1f}"
              f"  (current placeholder: {RACK_TYPES['MAIN']['levels']})", flush=True)

    print("counting staging pallet icons...", flush=True)
    inbound_n, inbound_pts = count_pallet_icons(atoms, (350, 11950, 6950, 12450))
    retail_n, retail_pts = count_pallet_icons(atoms, (3300, 10400, 3850, 11350))
    print(f"  inbound staging: {inbound_n} icons (stated capacity {AREAS['INBOUND']['stated_pallets']})", flush=True)
    print(f"  retailer-labeling staging: {retail_n} icons (stated 340+)", flush=True)
    AREAS["INBOUND"]["geo_pallets"] = inbound_n
    AREAS["RETAIL_LABEL"]["geo_pallets"] = retail_n
    AREAS["RESERVE"]["geo_bays"] = geo_bays
    AREAS["RESERVE"]["geo_pallets"] = geo_pallets

    tex_meta = None
    if "--no-texture" not in args:
        print("rendering floor texture...", flush=True)
        tex_meta = render_texture(atoms, MRO / "floor.png", include_racks=False, px_w=8192)
        print("rendering minimap...", flush=True)
        render_texture(atoms, MRO / "minimap.png", include_racks=True, px_w=3000)
    else:
        prev = MRO / "mro.json"
        if prev.exists():
            with open(prev, encoding="utf-8") as f:
                tex_meta = json.load(f).get("meta", {}).get("floor_texture")

    print("rendering overlay check...", flush=True)
    render_overlay_check(atoms, rows, doors, columns, walls, inbound_pts + retail_pts,
                         MRO / "overlay_check.png")

    payload = dict(
        meta=dict(units="inches", source="Layout Concept - MRO - 260820.dwg",
                  clear_height_in=CLEAR_HEIGHT_IN, generated=time.strftime("%Y-%m-%d %H:%M"),
                  building=BLDG, floor_texture=tex_meta,
                  note="First-pass extraction. Reserve rack geometry confirmed; D2C pick & pack "
                       "and Outbound staging are zone-box placeholders pending closer extraction. "
                       "Rack level count is a placeholder — see meta.levels_reconciliation."),
        rack_types=RACK_TYPES,
        storage_types=STORAGE_TYPES,
        areas=AREAS,
        walls=walls,
        walls_interior=walls_int,
        dock_doors=doors,
        columns=columns,
        zones=ZONES,
        rack_rows=rows,
        staging_icons=dict(inbound=inbound_pts, retail_label=retail_pts),
    )
    out = MRO / "mro.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    print(f"wrote {out} ({out.stat().st_size/1e6:.1f} MB), rows={len(rows)}", flush=True)


if __name__ == "__main__":
    main()
