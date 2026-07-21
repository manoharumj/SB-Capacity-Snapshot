"""Build 3D-viewer data for the Smoketree warehouse concept from its CAD drawing.

Input : data/warehouse3d/smoketree.dxf  (converted from the .dwg via aspose-cad)
Output: data/warehouse3d/smoketree.json     - structured geometry for the Three.js viewer
        data/warehouse3d/floor.png          - floor texture (plan minus extruded rack layers)
        data/warehouse3d/minimap.png        - full plan render (for HUD minimap)
        data/warehouse3d/overlay_check.png  - QA overlay: extracted rows on top of the plan

Run:  python -m backend.build_warehouse3d [--no-texture] [--reparse]

The DXF is a flattened R12 export (everything is POLYLINE), so rack rows are
reconstructed by clustering their plan-view components:
  TYPE I               3"x96" beam-face rects  -> vertical VNA rows, 8 ft bays
  TYPE T               3"x143" rects           -> 12 ft bay row
  ---UMH-EXISTING...   5"x8" post rects        -> existing selective rack rows
  0-$-FP-RKG-2-FRAMES  90-vertex frame outlines-> VNA bank frames (upper-left grid)
  CUSTOMER SUPPLIED / AAA_SHELVING / LIBRARYSHELF -> segment-cluster row boxes

Units: DXF is inches. JSON keeps inches; the viewer converts to feet.
First parse of the 700 MB DXF takes a few minutes; atoms are cached to
atoms.pkl so later runs start in seconds (--reparse to force).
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
W3D = ROOT / "data" / "warehouse3d"
DXF_PATH = W3D / "smoketree.dxf"
ATOMS_PKL = W3D / "atoms.pkl"

# Main plan-view footprint (inches). Everything else on the sheet is details/phases.
PLAN = dict(x0=1500.0, x1=11700.0, y0=7350.0, y1=12250.0)

# Building envelope from A-WALL-EXTR extents
BLDG = dict(x0=1750.0, x1=11393.0, y0=7582.0, y1=12059.0)

CLEAR_HEIGHT_IN = 480.0  # "CLEAR HEIGHT - 40 FT."

# Rack-type registry: visual + parametric defaults (heights from the drawing's
# elevation notes: 8/10/20/30 ft uprights, TYPE-I bank 33.3 ft overall).
# category: what a position at each level is; plt_per_bay: pallets per bay
# opening; level 1 of a pallet rack is reachable, upper levels are not.
# counted=False -> visual overlay only, excluded from position totals
# (FP-2 frames redraw the same VNA bank TYPE I already counts).
RACK_TYPES = {
    "TYPE_I":    dict(label="VNA Reserve Rack (Type H)", height=400, levels=8, depth=42,  bay=96,  color="#4A90D9", category="pallet", plt_per_bay=2),
    "TYPE_T":    dict(label="VNA Reserve Rack (Type T1)", height=360, levels=6, depth=42, bay=143, color="#7B68AE", category="pallet", plt_per_bay=3),
    "EXISTING":  dict(label="Existing Selective Rack",  height=360, levels=7, depth=42,  bay=99,  color="#D97B4A", category="pallet", plt_per_bay=2),
    # Layer "CUSTOMER SUPPLIED": four floor rows of gaylord boxes flanking the
    # conveyor/sorter spine; each ~43x50" cell is drawn + labeled
    # "GAYLORD BOX 40"W x 48"L x 42"H" in the DWG. No rack structure.
    "CUSTOMER":  dict(label="Customer-Supplied Gaylord Staging", height=42, levels=1, depth=50, bay=43, color="#C94A6B", category="gaylord", no_frame=True),
    "SHELVING":  dict(label="Shelving (8 ft)",          height=96,  levels=4, depth=24,  bay=48,  color="#4AA96C", category="shelf"),
    "LIBRARY":   dict(label="Library Bins (6.6 ft)",    height=79,  levels=5, depth=24,  bay=96,  color="#2E8B8B", category="bin"),
    "FP_BIN":    dict(label="VNA Bank Frames (FP-2)",   height=400, levels=5, depth=42,  bay=96,  color="#3A6EA5", category="pallet", plt_per_bay=2, counted=False),
    "FLOOR":     dict(label="Area 2 Floor Bays (pick + 5-high reserve)", height=360, levels=6, depth=48, bay=96, color="#C9A227", category="pallet", plt_per_bay=2),
    "CAGE":      dict(label="Security Cage",            height=96,  levels=1, depth=24,  bay=96,  color="#888888", category="shelf"),
}

# Pick-face counts as annotated on the concept plan (flattened text, read from
# high-res crops of the drawing). Ratios: Elev I bay = 2 pallet + 7 case faces;
# Elev A bay = 21 case faces. FLR PLTS PICK = 120 floor pallet pick bays.
PICK_FACES = dict(
    stated=[
        dict(bank="Elevation I (VNA bank)", bays=290, pallet=580, case=2030),
        dict(bank="Elevation A (east bank)", bays=472, pallet=0, case=9912),
        dict(bank="I - 38 Bays (satellite)", bays=38, pallet=76, case=266),
        dict(bank="120 FLR PLTS PICK (floor)", bays=120, pallet=120, case=0),
    ],
    totals=dict(pallet=776, case=12208, total=12984),
    note=("Shelving 537 bays, Library 589 bays and 90 FLR BAYS SHELVING PICK "
          "are pick areas without stated face counts on the drawing."),
    # User convention (2026-07-14): bins + shelves + reachable pallets all
    # count as pick faces. Capacity: 2 Vuori cases per shelf.
    convention=dict(
        reachable_pallets=[
            dict(src="Elevation I floor (stated)", faces=580),
            dict(src="I - 38 Bays (stated)", faces=76),
            dict(src="120 FLR PLTS PICK (stated)", faces=120),
            dict(src="Elevation A floor (472 bays x 2)*", faces=944),
            dict(src="TYPE T (16 x 12-ft bays x 3)", faces=48),
        ],
        shelves=[
            dict(src="Elevation I rack case faces (stated)", faces=2030),
            dict(src="Elevation A rack case faces (stated)", faces=9912),
            dict(src="I - 38 case faces (stated)", faces=266),
            dict(src="Shelving block 537 bays x 4 levels", faces=2148),
            dict(src="90 FLR BAYS SHELVING PICK x 4 levels", faces=360),
        ],
        bins=[
            dict(src="Library 589 bays x 5 levels", faces=2945),
        ],
        totals=dict(reachable_pallets=1768, shelves=14716, bins=2945, total=19429),
        cases_per_shelf=2,
        case_capacity_shelving=5016,   # (2148+360) x 2 Vuori cases
        case_capacity_all_shelf_faces=29432,  # 14716 x 2 if rack case faces hold 2 too
        caveat=("*Elevation A floor pallets may already be inside its 9,912 "
                "case faces; if so subtract 944 -> 18,561 total."),
    ),
)

# Named zones, hand-read off the plan (labels are flattened text in the DXF).
ZONES = [
    dict(name="Spare Parts",                 x0=1750,  y0=11449, x1=2350,  y1=12059, kind="support"),
    dict(name="Batch",                       x0=10850, y0=11449, x1=11393, y1=12059, kind="support"),
    dict(name="PIT Charge",                  x0=11000, y0=9900,  x1=11393, y1=10800, kind="support"),
    dict(name="IT Cage",                     x0=10950, y0=8800,  x1=11330, y1=9250,  kind="support"),
    dict(name="Office",                      x0=10300, y0=7582,  x1=11393, y1=8450,  kind="office"),
    dict(name="Breakroom / Front Office",    x0=6600,  y0=7582,  x1=8300,  y1=8300,  kind="office"),
    dict(name="Pack (74 stations)",          x0=6300,  y0=8400,  x1=8300,  y1=9700,  kind="pack"),
    dict(name="ELF",                         x0=5600,  y0=7850,  x1=6050,  y1=8700,  kind="storage"),
    dict(name="LUS Floor Strip",             x0=1950,  y0=7582,  x1=5950,  y1=7830,  kind="storage"),
    dict(name="Area 2C - 24x24 Shelving (47 bays)", x0=4972, y0=7855, x1=5521, y1=8870, kind="storage"),
]


# ---------------------------------------------------------------- DXF parsing

def parse_atoms(dxf_path: Path):
    """One pass over the DXF -> list of (layer, closed, [xy...]) inside PLAN."""
    import ezdxf

    t0 = time.time()
    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    print(f"  ezdxf read in {time.time()-t0:.0f}s", flush=True)

    x0, x1, y0, y1 = PLAN["x0"], PLAN["x1"], PLAN["y0"], PLAN["y1"]
    atoms = []
    t0 = time.time()
    for e in msp.query("POLYLINE"):
        pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
        if len(pts) < 2:
            continue
        # keep entity if any vertex is inside the plan window
        if not any(x0 <= px <= x1 and y0 <= py <= y1 for px, py in pts):
            continue
        atoms.append((e.dxf.layer, bool(e.is_closed), pts))
    print(f"  {len(atoms)} plan atoms collected in {time.time()-t0:.0f}s", flush=True)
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

def bbox(pts):
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def is_rect(pts, w_lo, w_hi, h_lo, h_hi):
    """Axis-aligned rect w/h test on a polyline's points."""
    p = pts[:-1] if len(pts) > 1 and pts[0] == pts[-1] else pts
    if len(p) != 4:
        return None
    x0, y0, x1, y1 = bbox(p)
    w, h = x1 - x0, y1 - y0
    if w_lo <= w <= w_hi and h_lo <= h <= h_hi:
        return (x0, y0, x1, y1)
    return None


def cluster_1d(vals, gap):
    """Sort values, split where consecutive difference > gap -> list of groups (indices)."""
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
    """Cluster point features into vertical and horizontal rows.

    Returns list of dicts: {orient, items(indices)}.
    Vertical pass first; leftovers go to the horizontal pass.
    """
    n = len(centers)
    unused = set(range(n))
    rows = []

    def pass_dir(idx_pool, orient):
        got = []
        if not idx_pool:
            return got
        idxs = list(idx_pool)
        # cross axis: x for vertical rows, y for horizontal rows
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
        # accept vertical rows only if elongated along Y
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


# ------------------------------------------------------------- wall / shell

def extract_wall_runs(atoms, layer="A-WALL-EXTR", snap=3.0, bridge=84.0, min_len=24.0):
    """Merge dashed/collinear wall segments into clean axis-aligned runs."""
    horiz = defaultdict(list)   # y -> [(x0,x1)]
    vert = defaultdict(list)    # x -> [(y0,y1)]
    for ly, closed, pts in atoms:
        if ly != layer:
            continue
        for i in range(len(pts) - 1):
            (ax, ay), (bx, by) = pts[i], pts[i + 1]
            if abs(ay - by) <= snap:                      # horizontal
                y = round((ay + by) / 2 / snap) * snap
                horiz[y].append((min(ax, bx), max(ax, bx)))
            elif abs(ax - bx) <= snap:                    # vertical
                x = round((ax + bx) / 2 / snap) * snap
                vert[x].append((min(ay, by), max(ay, by)))

    def merge_axis(dd):
        out = []
        # merge nearby parallel lines (inner/outer wall face) into one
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
    """Cluster A-DOOR-LEVELER geometry along the north wall into door positions."""
    xs = []
    for ly, closed, pts in atoms:
        if ly != "A-DOOR-LEVELER":
            continue
        x0, y0, x1, y1 = bbox(pts)
        if y0 > 11250:                      # levelers sit at the north dock face
            xs.append(((x0 + x1) / 2, x1 - x0))
    if not xs:
        return []
    doors = []
    DOCK_WALL_Y = 11449.0                   # north wall of the main body
    centers = [c for c, w in xs]
    for g in cluster_1d(centers, 40.0):     # pieces of one leveler are close together
        cs = [centers[i] for i in g]
        c = sum(cs) / len(cs)
        doors.append(dict(x=round(c, 1), y=DOCK_WALL_Y, w=108))  # 9 ft opening
    doors.sort(key=lambda d: d["x"])
    for i, d in enumerate(doors):
        d["id"] = f"DOCK-{i+1:02d}"
    return doors


def extract_columns(atoms):
    """Building columns: small closed shapes on S-FRAM-COLUMN inside the shell."""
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
    # dedupe within 15"
    cols = []
    for cx, cy in pts_all:
        if not any((cx - a) ** 2 + (cy - b) ** 2 < 15 ** 2 for a, b in cols):
            cols.append((cx, cy))
    return [dict(x=round(a, 1), y=round(b, 1)) for a, b in cols]


# ------------------------------------------------------------- rack layers

def rows_from_beam_rects(atoms, layer, rect_w, rect_len, rtype, cross_tol=30.0,
                         along_gap=160.0):
    """TYPE I / TYPE T: each bay drawn as a thin rect (w x len, vertical rows)."""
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
        # bay positions along the row (dedupe front/back faces)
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


def rows_from_posts(atoms, layer, rtype):
    """UMH existing rack: cluster 5x8 post rects into rows; frames -> bays.

    Posts in the bottom-left block (under the 140/120/90 FLR BAYS + LUS zones)
    mark floor-stack lanes, not rack — classified as FLOOR. The handful of
    posts up in the Spare Parts tower are ignored.
    """
    posts_rack, posts_floor = [], []
    for ly, closed, pts in atoms:
        if ly != layer:
            continue
        r = is_rect(pts, 3, 11, 3, 11)
        if r:
            cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
            if cy > 11449:
                continue                          # spare-parts tower oddments
            if cx < 6200 and cy < 8900:
                posts_floor.append((cx, cy))      # FLR-BAYS floor lanes
            else:
                posts_rack.append((cx, cy))
    rows = []
    for posts, t in ((posts_rack, rtype), (posts_floor, "FLOOR")):
        if not posts:
            continue
        # wide cross tolerance so back-to-back pairs land in one cluster...
        rows_idx = directional_rows(posts, cross_tol=55.0, along_gap=140.0, min_count=4)
        for rw in rows_idx:
            items = rw["items"]
            pts = [(posts[i][0], posts[i][1]) for i in items]
            if rw["orient"] == "v":
                cross = [p[0] for p in pts]; along = [p[1] for p in pts]
            else:
                cross = [p[1] for p in pts]; along = [p[0] for p in pts]
            # ...then split the cluster into post-lines and pair adjacent
            # lines a frame-depth apart into individual racks, so
            # back-to-back rows count (and render) as two racks.
            # 6" tolerance: back-to-back flue gaps run ~11", so anything
            # looser merges the two middle post-lines of a pair
            lines = []
            for g in cluster_1d(cross, 6.0):
                lines.append((sum(cross[k] for k in g) / len(g), [items[k] for k in g]))
            lines.sort()
            racks = []   # (item_indices, forced_width_center or None)
            i = 0
            while i < len(lines):
                gap = lines[i + 1][0] - lines[i][0] if i + 1 < len(lines) else None
                if gap is not None and 20.0 <= gap <= 60.0:   # frame depth, not flue
                    racks.append((lines[i][1] + lines[i + 1][1], None))
                    i += 2
                else:
                    # lone edge line: synthesize the standard 42" frame depth
                    racks.append((lines[i][1], lines[i][0]))
                    i += 1
            for rack_items, lone_center in racks:
                if len(rack_items) < 4:
                    continue
                xs = [posts[j][0] for j in rack_items]
                ys = [posts[j][1] for j in rack_items]
                if rw["orient"] == "v":
                    frames = _dedupe(sorted(round(y, 0) for y in ys), 12.0)
                    cx0, cx1 = ((lone_center - 21, lone_center + 21)
                                if lone_center is not None else (min(xs) - 2, max(xs) + 2))
                    rows.append(dict(orient="v", x0=cx0, x1=cx1,
                                     y0=min(ys), y1=max(ys), frames=frames, type=t))
                else:
                    frames = _dedupe(sorted(round(x, 0) for x in xs), 12.0)
                    cy0, cy1 = ((lone_center - 21, lone_center + 21)
                                if lone_center is not None else (min(ys) - 2, max(ys) + 2))
                    rows.append(dict(orient="h", x0=min(xs), x1=max(xs),
                                     y0=cy0, y1=cy1, frames=frames, type=t))
    return rows


def rows_from_frame_outlines(atoms, layer, rtype, vtx_min=60):
    """FP-RKG-2: each frame is a dense multi-vertex outline; cluster frame bboxes."""
    frames = []
    for ly, closed, pts in atoms:
        if ly != layer or len(pts) < vtx_min:
            continue
        x0, y0, x1, y1 = bbox(pts)
        frames.append(((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0))
    if not frames:
        return []
    centers = [(f[0], f[1]) for f in frames]
    rows_idx = directional_rows(centers, cross_tol=40.0, along_gap=160.0, min_count=3)
    rows = []
    for rw in rows_idx:
        items = rw["items"]
        xs = [centers[i][0] for i in items]; ys = [centers[i][1] for i in items]
        if rw["orient"] == "v":
            fr = _dedupe(sorted(round(y, 0) for y in ys), 12.0)
            w = max(frames[i][2] for i in items)
            cx = sum(xs) / len(xs)
            rows.append(dict(orient="v", x0=cx - w / 2, x1=cx + w / 2,
                             y0=min(ys) - 24, y1=max(ys) + 24, frames=fr, type=rtype))
        else:
            fr = _dedupe(sorted(round(x, 0) for x in xs), 12.0)
            h = max(frames[i][3] for i in items)
            cy = sum(ys) / len(ys)
            rows.append(dict(orient="h", x0=min(xs) - 24, x1=max(xs) + 24,
                             y0=cy - h / 2, y1=cy + h / 2, frames=fr, type=rtype))
    return rows


def rows_from_ticks(atoms, layer, rtype, region, tick_lo, tick_hi,
                    edge_lo=None, edge_hi=None, cross_tol=8.0, min_ticks=4):
    """Rows for shelving-style banks drawn as bay boxes: cross ticks (short
    horizontal segments = unit depth) locate each vertical row; long vertical
    edge segments give the true bay boundaries. Counts stay honest because
    frames come from drawn geometry, not an assumed pitch."""
    x0, y0, x1, y1 = region
    ticks = []       # (x_center, y) of depth ticks
    edges = []       # (x_center, y_lo, y_hi) of bay edge segments
    for ly, closed, pts in atoms:
        if ly != layer:
            continue
        for i in range(len(pts) - 1):
            (ax, ay), (bx, by) = pts[i], pts[i + 1]
            cx, cy = (ax + bx) / 2, (ay + by) / 2
            if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                continue
            dx, dy = abs(bx - ax), abs(by - ay)
            if tick_lo <= dx <= tick_hi and dy < 4:
                ticks.append((cx, cy))
            elif edge_lo and edge_lo <= dy <= edge_hi and dx < 4:
                edges.append((cx, min(ay, by), max(ay, by)))
    if not ticks:
        return []
    rows = []
    txs = [t[0] for t in ticks]
    for g in cluster_1d(txs, cross_tol):
        row_ticks = [ticks[k] for k in g]
        if len(row_ticks) < min_ticks:
            continue
        rx = sum(t[0] for t in row_ticks) / len(row_ticks)
        # bay boundaries: prefer drawn edge endpoints near this row
        ys = []
        if edges:
            for ex, elo, ehi in edges:
                if abs(ex - rx) <= (tick_hi / 2 + 4):
                    ys += [elo, ehi]
        if not ys:
            ys = [t[1] for t in row_ticks]
        frames = _dedupe(sorted(round(v, 0) for v in ys), 12.0)
        if len(frames) < 2:
            continue
        depth = tick_hi
        rows.append(dict(orient="v", x0=rx - depth / 2, x1=rx + depth / 2,
                         y0=frames[0], y1=frames[-1], frames=frames, type=rtype))
    return rows


def rows_from_segments(atoms, layer, rtype, region=None, cross_tol=26.0,
                       along_gap=80.0, min_count=6, max_rect=400.0):
    """Generic: cluster small-entity centers into row boxes (shelving etc.)."""
    centers = []
    for ly, closed, pts in atoms:
        if ly != layer:
            continue
        x0, y0, x1, y1 = bbox(pts)
        if x1 - x0 > max_rect or y1 - y0 > max_rect:
            continue                                   # skip zone-outline rects
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if region and not (region[0] <= cx <= region[2] and region[1] <= cy <= region[3]):
            continue
        centers.append((cx, cy))
    if not centers:
        return []
    rows_idx = directional_rows(centers, cross_tol, along_gap, min_count)
    rows = []
    depth = RACK_TYPES[rtype]["depth"]
    for rw in rows_idx:
        items = rw["items"]
        xs = [centers[i][0] for i in items]; ys = [centers[i][1] for i in items]
        if rw["orient"] == "v":
            cx = sum(xs) / len(xs)
            w = max(depth, (max(xs) - min(xs)))
            rows.append(dict(orient="v", x0=cx - w / 2, x1=cx + w / 2,
                             y0=min(ys), y1=max(ys), type=rtype))
        else:
            cy = sum(ys) / len(ys)
            h = max(depth, (max(ys) - min(ys)))
            rows.append(dict(orient="h", x0=min(xs), x1=max(xs),
                             y0=cy - h / 2, y1=cy + h / 2, type=rtype))
    return rows


def _dedupe(sorted_vals, tol):
    out = []
    for v in sorted_vals:
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def merge_paired_face_rows(rows, pair_gap=50.0, overlap_frac=0.5):
    """Racks drawn with front + back beam-face lines produce two parallel rows
    ~45 in apart. Merge each pair into one physical row (union bbox, one set
    of bays)."""
    used = [False] * len(rows)
    out = []
    for i, a in enumerate(rows):
        if used[i]:
            continue
        best = None
        for j in range(i + 1, len(rows)):
            b = rows[j]
            if used[j] or b["orient"] != a["orient"] or b["type"] != a["type"]:
                continue
            if a["orient"] == "v":
                gap = abs((a["x0"] + a["x1"]) / 2 - (b["x0"] + b["x1"]) / 2)
                lo, hi = max(a["y0"], b["y0"]), min(a["y1"], b["y1"])
                span = min(a["y1"] - a["y0"], b["y1"] - b["y0"])
            else:
                gap = abs((a["y0"] + a["y1"]) / 2 - (b["y0"] + b["y1"]) / 2)
                lo, hi = max(a["x0"], b["x0"]), min(a["x1"], b["x1"])
                span = min(a["x1"] - a["x0"], b["x1"] - b["x0"])
            if gap <= pair_gap and span > 0 and (hi - lo) >= overlap_frac * span:
                best = j
                break
        if best is not None:
            b = rows[best]
            used[best] = True
            merged = dict(a)
            merged["x0"] = min(a["x0"], b["x0"]); merged["x1"] = max(a["x1"], b["x1"])
            merged["y0"] = min(a["y0"], b["y0"]); merged["y1"] = max(a["y1"], b["y1"])
            if "bays" in a and "bays" in b:
                allb = sorted(set(a["bays"]) | set(b["bays"]))
                merged["bays"] = _dedupe(allb, a.get("bay_len", 96) * 0.5)
            out.append(merged)
        else:
            out.append(a)
        used[i] = True
    return out


# Storage unit dimensions (inches, user-provided 2026-07-14).
# "per_2plt_bay" = how many units fit a standard 2-pallet bay.
STORAGE_TYPES = {
    "bin":          dict(label="Bin",           w=7,  d=21, h=11, cube=0.94, per_2plt_bay=72),
    "pallet":       dict(label="Pallet",        w=40, d=48, h=54, cube=60.0, per_2plt_bay=2),
    "shelf":        dict(label="Shelf",         w=42, d=12, h=23, cube=6.71, per_2plt_bay=21),
    "shoe_shelf":   dict(label="Shoe Shelf",    w=12, d=12, h=24, cube=2.0,  per_2plt_bay=32),
    "ring_bin":     dict(label="Ring Bin",      w=4,  d=12, h=4,  cube=0.11, per_2plt_bay=108),
    "drawer_bin_l": dict(label="Drawer Bin (L)", w=23, d=17, h=10, cube=2.19, per_2plt_bay=None),
    "drawer_bin_s": dict(label="Drawer Bin (S)", w=23, d=14, h=7,  cube=1.12, per_2plt_bay=None),
    # From DWG text on layer CUSTOMER SUPPLIED (not in the user's dims table)
    "gaylord":      dict(label="Gaylord Box",   w=40, d=48, h=42, cube=46.67, per_2plt_bay=2),
}

# ---------------------------------------------------------------------------
# AREA census — authoritative numbers from the IE deck
# "Layout Summary - ShipBob - 260721.pdf" (enVista; supersedes 260714).
# Do not re-derive these from geometry; geometry is used only to locate rows
# and assign them to areas.
# NOTE (26-07-21): the "ARR new floor plan 7.20.26" PDF re-arranges the floor —
# 4&5 shelving becomes two banks w/ 10' center aisle (480 bays), sorter +
# gaylord staging move south with the new ARR line, and a 4,250 SF staging
# block is added on the dock side. Rack GEOMETRY here still comes from the
# 26-06-30 concept DWG, so the 45 geometry check reads high until an updated
# DWG is provided for re-extraction.
# Per user (2026-07-14): TYPE H racks (Area 6, with TYPE T1) are unreachable —
# reserve only ("reserve pick faces"), they house inventory but are NOT
# pick faces.
AREAS = {
    "2A": dict(label="Area 2A — Floor Returns (140 FLR BAYS RTNS)",
               bays=140, pick_bins=11200, pick_shelves=0, pick_plt=0,
               reserve_plt=1400, reserve_cases=0,
               note="80 bins/bay floor + 5-high pallet reserve above (10 plt/bay)"),
    "2B": dict(label="Area 2B — Floor Pallet Pick (120 FLR PLTS PICK)",
               bays=60, pick_bins=1920, pick_shelves=0, pick_plt=120,
               reserve_plt=600, reserve_cases=0,
               note="2 pallet pick faces/bay + 32 return bins/bay + 5-high reserve"),
    "2C": dict(label="Area 2C — Floor Shelving Pick (90 FLR BAYS)",
               bays=90, pick_bins=0, pick_shelves=1096, pick_plt=0,
               reserve_plt=900, reserve_cases=0,
               note="4-level shelving: 43 bays 24x48x16 + 47 bays 24x24x16; 5-high reserve above"),
    "45": dict(label="Area 4 & 5 — Grey Bin Shelving (480 BAYS)",
               bays=480, pick_bins=15360, pick_shelves=0, pick_plt=0,
               reserve_plt=0, reserve_cases=0,
               note="480 bays 24x12x16 (single config, 32 bins/bay); floor-level "
                    "bin pick, 6 ft aisles; ARR plan 26-07-20 splits into two "
                    "banks with a 10 ft center aisle — geometry still 26-06-30 DWG"),
    "6":  dict(label="Area 6 — VNA Reserve (TYPE H 291 + TYPE T1 15)",
               bays=306, pick_bins=0, pick_shelves=0, pick_plt=0,
               reserve_plt=0, reserve_cases=57804,
               note="Reserve case storage, wire-guided VNA. NOT pickable (user: TYPE H = reserve only). 19,378 SKUs / ~2.5M units"),
    "EAST": dict(label="East Existing Bank (Elev A + I-38) — not in IE deck",
               bays=510, pick_bins=0, pick_shelves=10178, pick_plt=76,
               reserve_plt=4080, reserve_cases=0,
               note="From concept drawing: Elev A 472 bays x 21 case faces = 9,912 + I-38: 76 plt + 266 case; reserve plt = 8/bay (drawing template)"),
    "CUST": dict(label="Customer-Supplied Gaylord Staging — not in IE deck",
               bays=86, pick_bins=0, pick_shelves=0, pick_plt=0,
               reserve_plt=0, reserve_cases=0, gaylords=86,
               note="Drawing text: GAYLORD BOX 40\"W x 48\"L x 42\"H, one per cell; "
                    "4 floor rows flanking the conveyor/sorter spine (layer "
                    "CUSTOMER SUPPLIED). Single level, no rack. Pick-face "
                    "classification TBD by user — excluded from pick/reserve totals."),
}

# Standard bay template (user-provided, 2026-07-14): a bay is built from
# levels A(bottom)..J(top). Bin level = 12 bins, shelf level = 7 shelves
# (shelf levels sit at A/C/E), pallet level = 2 pallets; level-A pallets are
# reachable, levels G-J pallets are not. Per-bay position mixes below follow
# that template and reproduce the drawing's stated pick faces exactly:
#   Elev I  bay = 2 reach plt (A) + 7 shelves (1 lvl)  -> 580 + 2,030 @ 290 bays
#   Elev A  bay = 21 shelves (A/C/E) + 8 unreach plt   -> 9,912 case  @ 472 bays
BAY_TEMPLATE = {
    "TYPE_I":   dict(bins=0,  shelves=7,  reach_plt=2, unreach_plt=8),
    "EXISTING": dict(bins=0,  shelves=21, reach_plt=0, unreach_plt=8),
    "TYPE_T":   dict(bins=0,  shelves=0,  reach_plt=3, unreach_plt=9),
    "CUSTOMER": dict(bins=0,  shelves=0,  reach_plt=0, unreach_plt=0),  # gaylord staging, not rack
    "SHELVING": dict(bins=0,  shelves=21, reach_plt=0, unreach_plt=0),
    "LIBRARY":  dict(bins=84, shelves=0,  reach_plt=0, unreach_plt=0),
    "FLOOR":    dict(bins=0,  shelves=0,  reach_plt=1, unreach_plt=0),
    "CAGE":     dict(bins=0,  shelves=7,  reach_plt=0, unreach_plt=0),
}


def row_positions(r, spec):
    """Storage positions per row = bays x the standard bay template."""
    bays = max(0, len(r["frames"]) - 1)
    if spec.get("counted") is False:
        return dict(bins=0, shelves=0, reach_plt=0, unreach_plt=0, bays=bays)
    t = BAY_TEMPLATE.get(r["type"], dict(bins=0, shelves=0, reach_plt=0, unreach_plt=0))
    return dict(bins=bays * t["bins"], shelves=bays * t["shelves"],
                reach_plt=bays * t["reach_plt"],
                unreach_plt=bays * t["unreach_plt"], bays=bays)


def split_at_outlier_gaps(frames):
    """Split a frame list where a gap is an outlier vs the row's median bay.

    Cross-aisles and tunnels sit between two real frames, so the extraction
    sees them as one wide "bay" (e.g. FP frames bridging the TYPE T cross-row
    at 146" vs 99" median; TYPE T bridging the N-S VNA aisles at 167" vs
    120" median). Those spans are travel space, not storage — rendering beams
    or counting bays across them is wrong. Gaps > 200" always split.
    """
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
    """Assign ids, synthesize frames/bays where missing, drop degenerate rows."""
    out = []
    counter = defaultdict(int)
    for r in sorted(all_rows, key=lambda r: (r["type"], r.get("x0", 0), r.get("y0", 0))):
        t = r["type"]
        spec = RACK_TYPES[t]
        length = (r["y1"] - r["y0"]) if r["orient"] == "v" else (r["x1"] - r["x0"])
        if length < 60:
            continue
        if "frames" not in r:
            if "bays" in r:                     # beam rects: frames at bay boundaries
                bl = r.get("bay_len", spec["bay"])
                fr = [b for b in r["bays"]] + [r["bays"][-1] + bl]
            else:                                # synthesized at type pitch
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


# ---------------------------------------------------------------- textures

RACK_LAYERS = {"TYPE I", "TYPE T", "---UMH-EXISTING RACK PHASE 3",
               "0-$-FP-RKG-2-FRAMES", "CUSTOMER SUPPLIED", "AAA_SHELVING",
               "LIBRARYSHELF", "Cage"}
SKIP_TEXTURE_LAYERS = {"2DIMEN", "DIM", "Defpoints", "GUIDELINES",
                       "EXISTING$0$1E_MONUMENTS - TEXT",
                       "EXISTING$0$1E_BNDRY - PARCEL TEXT"}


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
        if not include_racks and ly in RACK_LAYERS:
            continue
        color = "#3a3a3a"
        if ly.startswith("A-FURN") or ly == "0":
            color = "#7a7a72"
        elif ly in ("NWS Wire Guidance",):
            color = "#b08a3e"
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


def render_overlay_check(atoms, rows, doors, cols, walls, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    from matplotlib.patches import Rectangle

    fig, ax = plt.subplots(figsize=(30, 14), dpi=110)
    segs = []
    for ly, closed, pts in atoms:
        if ly in SKIP_TEXTURE_LAYERS:
            continue
        for i in range(len(pts) - 1):
            segs.append((pts[i], pts[i + 1]))
    ax.add_collection(LineCollection(segs, colors="#cccccc", linewidths=0.2))

    for r in rows:
        c = RACK_TYPES[r["type"]]["color"]
        ax.add_patch(Rectangle((r["x0"], r["y0"]), r["x1"] - r["x0"], r["y1"] - r["y0"],
                               fill=True, alpha=0.45, facecolor=c, edgecolor=c, lw=0.8))
    for d in doors:
        ax.add_patch(Rectangle((d["x"] - d["w"] / 2, d["y"] - 30), d["w"], 60,
                               fill=True, facecolor="#22aa22", alpha=0.8))
    for c in cols:
        ax.plot(c["x"], c["y"], "k+", ms=4, mew=1)
    for w in walls:
        ax.plot([w["x0"], w["x1"]], [w["y0"], w["y1"]], "-", color="#222266", lw=1.2)
    ax.set_xlim(PLAN["x0"], PLAN["x1"]); ax.set_ylim(PLAN["y0"], PLAN["y1"])
    ax.set_aspect("equal")
    ax.set_title("extraction overlay check")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


# -------------------------------------------------------------------- main

def main():
    args = set(sys.argv[1:])
    W3D.mkdir(parents=True, exist_ok=True)
    atoms = load_atoms(reparse="--reparse" in args)

    print("extracting shell...", flush=True)
    walls = extract_wall_runs(atoms)
    walls_int = extract_wall_runs(atoms, layer="A-INT WALL", bridge=18.0)
    walls_int += extract_wall_runs(atoms, layer="A-WALL-INTR", bridge=18.0)
    doors = extract_dock_doors(atoms)
    columns = extract_columns(atoms)
    print(f"  walls={len(walls)} interior={len(walls_int)} docks={len(doors)} columns={len(columns)}",
          flush=True)

    print("extracting racks...", flush=True)
    rows = []
    rows += merge_paired_face_rows(rows_from_beam_rects(atoms, "TYPE I", 3, 96, "TYPE_I"))
    rows += merge_paired_face_rows(rows_from_beam_rects(atoms, "TYPE T", 3, 143, "TYPE_T"))
    rows += rows_from_posts(atoms, "---UMH-EXISTING RACK PHASE 3", "EXISTING")
    rows += rows_from_frame_outlines(atoms, "0-$-FP-RKG-2-FRAMES", "FP_BIN")
    rows += rows_from_ticks(atoms, "CUSTOMER SUPPLIED", "CUSTOMER",
                            region=(6300, 8500, 7100, 11200),
                            tick_lo=44, tick_hi=50, cross_tol=12.0)
    rows += rows_from_ticks(atoms, "AAA_SHELVING", "SHELVING",
                            region=(4000, 8900, 5800, 11200),
                            tick_lo=20, tick_hi=26, edge_lo=90, edge_hi=100)
    # NOTE: no separate LIBRARY extraction — the hatched "library" block is
    # Area 2C's 47-bay 24x24x16 shelving section, already covered by the
    # FLOOR post rows there (extracting both double-counted 2C).
    rows = finalize_rows(rows)

    # assign each row to an IE area; the three Area-2 zone boxes come from the
    # big AAA_SHELVING outline rects along the south strip
    zone_rects = []
    for ly, closed, pts in atoms:
        if ly != "AAA_SHELVING":
            continue
        p = pts[:-1] if len(pts) > 1 and pts[0] == pts[-1] else pts
        if len(p) != 4:
            continue
        bx0, by0, bx1, by1 = bbox(p)
        if 450 <= bx1 - bx0 <= 1600 and 900 <= by1 - by0 <= 1100 and 7700 <= (by0 + by1) / 2 <= 8900:
            zone_rects.append((bx0, bx1))
    zone_rects.sort()
    if len(zone_rects) >= 3:
        split_ab = (zone_rects[0][1] + zone_rects[1][0]) / 2
        split_bc = (zone_rects[1][1] + zone_rects[2][0]) / 2
    else:
        split_ab, split_bc = 3450.0, 4700.0
    AREA_OF_TYPE = {"TYPE_I": "6", "FP_BIN": "6", "TYPE_T": "6",
                    "SHELVING": "45", "LIBRARY": "2C",
                    "EXISTING": "EAST", "CUSTOMER": "CUST"}
    geo_bays = defaultdict(int)
    for r in rows:
        a = AREA_OF_TYPE.get(r["type"])
        if r["type"] == "FLOOR":
            cx = (r["x0"] + r["x1"]) / 2
            a = "2A" if cx < split_ab else ("2B" if cx < split_bc else "2C")
        r["area"] = a
        if a and RACK_TYPES[r["type"]].get("counted", True):
            geo_bays[a] += max(0, len(r["frames"]) - 1)
    print("geometric bays per area (vs IE stated):", flush=True)
    for a, spec in AREAS.items():
        print(f"  {a:5s} geo={geo_bays.get(a, 0):5d}  stated={spec['bays']}", flush=True)

    by_type = defaultdict(int)
    position_totals = {}
    for r in rows:
        spec = RACK_TYPES[r["type"]]
        pos = row_positions(r, spec)
        r["positions"] = pos
        by_type[r["type"]] += 1
        tt = position_totals.setdefault(r["type"], dict(
            rows=0, bays=0, bins=0, shelves=0, reach_plt=0, unreach_plt=0,
            counted=spec.get("counted", True)))
        tt["rows"] += 1
        for k in ("bays", "bins", "shelves", "reach_plt", "unreach_plt"):
            tt[k] += pos[k]
    grand = dict(bins=0, shelves=0, reach_plt=0, unreach_plt=0)
    for t, tt in position_totals.items():
        print(f"  {t:10s} rows={tt['rows']:4d} bays={tt['bays']:5d} "
              f"bins={tt['bins']:5d} shelves={tt['shelves']:5d} "
              f"reach={tt['reach_plt']:5d} unreach={tt['unreach_plt']:5d}"
              f"{'  (not counted)' if not tt['counted'] else ''}", flush=True)
        if tt["counted"]:
            for k in grand:
                grand[k] += tt[k]
    grand["total"] = sum(grand.values())
    position_totals["_grand"] = grand
    print(f"  GRAND      bins={grand['bins']} shelves={grand['shelves']} "
          f"reach={grand['reach_plt']} unreach={grand['unreach_plt']} "
          f"total={grand['total']}", flush=True)

    tex_meta = None
    if "--no-texture" not in args:
        print("rendering floor texture...", flush=True)
        tex_meta = render_texture(atoms, W3D / "floor.png", include_racks=False, px_w=8192)
        print("rendering minimap...", flush=True)
        render_texture(atoms, W3D / "minimap.png", include_racks=True, px_w=3000)
    else:
        # keep the previous texture metadata so the viewer floor still works
        prev = W3D / "smoketree.json"
        if prev.exists():
            with open(prev, encoding="utf-8") as f:
                tex_meta = json.load(f).get("meta", {}).get("floor_texture")

    print("rendering overlay check...", flush=True)
    render_overlay_check(atoms, rows, doors, columns, walls, W3D / "overlay_check.png")

    payload = dict(
        meta=dict(units="inches", source="ShipBob Smoketree - Concept - 260630.dwg",
                  clear_height_in=CLEAR_HEIGHT_IN, generated=time.strftime("%Y-%m-%d %H:%M"),
                  building=BLDG, floor_texture=tex_meta),
        rack_types=RACK_TYPES,
        storage_types=STORAGE_TYPES,
        bay_template=BAY_TEMPLATE,
        pick_faces=PICK_FACES,
        position_totals=position_totals,
        areas={k: dict(v, geo_bays=geo_bays.get(k, 0)) for k, v in AREAS.items()},
        walls=walls,
        walls_interior=walls_int,
        dock_doors=doors,
        columns=columns,
        zones=ZONES,
        rack_rows=rows,
    )
    out = W3D / "smoketree.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    print(f"wrote {out} ({out.stat().st_size/1e6:.1f} MB), rows={len(rows)}", flush=True)


if __name__ == "__main__":
    main()
