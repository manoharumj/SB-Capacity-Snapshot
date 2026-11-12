"""ARR-1 daily location snapshot and position-change tracker feed.

Standalone. It does not import or write anything the gastank chain uses.

What one run does
  1. Pulls every pickable ARR-1 location (FulfillmentCenterId 169) with `queries/arr1_locations.sql`.
  2. Adds the two columns the query does not have, from the previous load:
       Building Side + zone type  <- data/arr1_aisle_map.json   (one side/zone per aisle)
       Units Per Case              <- data/arr1_upc_map.json     (by ItemName)
     A location in an aisle that is not in the map is NOT guessed. It is written to
     data/arr1_unmapped_aisles.csv and shown as an alert; add the aisle to the JSON map.
  3. Saves the day's snapshot to data/arr1_snapshots/arr1_<date>.pkl.
  4. Appends the day's position to data/arr1_daily_position.csv (one row per date and part).
  5. Writes data/arr1_tracker.json: today against the previous snapshot, the daily series,
     SKU movers and location changes. The tracker artifact is built from that file.

Usage
  python -m backend.arr1_daily_snapshot                      # pull live and run
  python -m backend.arr1_daily_snapshot --from-pickle X.pkl --date 2026-10-08   # no DB call

Auth. Default is the project's Synapse connection (ActiveDirectoryInteractive, which needs
someone to approve a sign-in). For an unattended run set ARR1_SQL_USER and ARR1_SQL_PASSWORD
in the environment or .env; they are used for plain SQL login and are never logged.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SNAPS = DATA / "arr1_snapshots"
SQL_FILE = Path(__file__).resolve().parent / "queries" / "arr1_locations.sql"
AISLE_MAP = DATA / "arr1_aisle_map.json"
UPC_MAP = DATA / "arr1_upc_map.json"
CUBE_MAP = DATA / "arr1_cube_map.json"        # ItemName -> cu ft per unit (recorded dims)
POSITION_CSV = DATA / "arr1_daily_position.csv"
WEEKLY_CSV = DATA / "arr1_weekly_history.csv"
TRACKER_JSON = DATA / "arr1_tracker.json"
UNMAPPED_CSV = DATA / "arr1_unmapped_aisles.csv"

# Alternative "fullness by zone" view
VNA_BOX_PER_BAY = 12                   # grid fit of a 24x16x12.5 in case in a VNA opening
LOC_CUFT = {"Bin": 0.94, "DrawerBinL": 2.19, "DrawerBinS": 1.12, "Shelf": 6.71, "Pallette": 60.0}
COMINGLE_CUBE_FULL = 0.80              # a Comingle location at or above this share of its cube is treated as full
COMINGLE_SLOTS = 3                    # WMS: a Comingle-enabled location holds up to 3 SKUs
OTHER_SLOTS = 1                       # every other location holds 1 SKU
FLAT_UPC = 20.0                       # units per case assumed when a SKU has none
BOX_CUFT = 24 * 16 * 12.5 / 1728
NODES = ["building", "left", "left_vna", "left_non", "right", "temp", "elf"]
# Box ceilings (today's boxes plus empty case locations), from the Oct 7 capacity model.
# OTAY return aisles 100-103: only their REACHABLE locations are excluded from every calculation (ops rule 2026-11-02,
# aisle 103 added 2026-11-05; before that, aisles 100/102/103 were dropped whole). Unreachable locations in these aisles still count.
# Ceilings re-derived 2026-11-02 on the Oct 7 data under this rule: left_non 39,204 -> 46,212; 103 is back in.
EXCLUDE_AISLES = {100, 101, 102, 103}
# Re-derived 2026-11-05 under aisles 100-103 reachable-excluded, aisle 50 on the left (its 53 Vuori-usable pallet locations
# added at today's boxes + room, since it did not exist on Oct 7) and the 2026-11-02 units-per-case map.
# 2026-11-05 (later): aisles 190 and 213 split off the left side as their own "Temp" part (ceiling 6,330); left 120,001 -> 113,671.
CEILING = {"building": 204785, "left": 113671, "left_vna": 73561, "left_non": 40110, "right": 84783, "temp": 6330}

log = logging.getLogger("arr1_daily")


# ------------------------------------------------------------------ pull
def pull_live() -> pd.DataFrame:
    sql = SQL_FILE.read_text(encoding="utf-8")
    user, pwd = os.environ.get("ARR1_SQL_USER"), os.environ.get("ARR1_SQL_PASSWORD")
    if user and pwd:
        import pyodbc
        from backend.config import settings
        server = settings.db_server if settings.db_server.startswith("tcp:") else f"tcp:{settings.db_server},1433"
        cs = (f"DRIVER={{{settings.db_driver}}};SERVER={server};DATABASE={settings.db_database};"
              f"UID={user};PWD={pwd};Encrypt=yes;TrustServerCertificate=no;LoginTimeout=60;QueryTimeout=300")
        with pyodbc.connect(cs, autocommit=True) as conn:
            cur = conn.cursor()
            cur.execute(sql)
            cols = [d[0] for d in cur.description]
            return pd.DataFrame.from_records(cur.fetchall(), columns=cols)
    from backend.db import run_query
    return run_query(sql, retries=1)


# ------------------------------------------------------------------ enrich
def enrich(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    df = df.copy()
    df["A"] = pd.to_numeric(df["Aisle"], errors="coerce").astype("Int64")
    amap = {int(k): v for k, v in json.loads(AISLE_MAP.read_text()).items()}
    df["Building Side"] = df["A"].map(lambda a: amap.get(int(a), {}).get("side") if pd.notna(a) else None)
    df["Type.1"] = df["A"].map(lambda a: amap.get(int(a), {}).get("zone") if pd.notna(a) else None)
    upc = json.loads(UPC_MAP.read_text())
    df["Units Per Case"] = df["ItemName"].map(upc)
    df["has_upc"] = df["Units Per Case"].notna()
    q = df["Quantity"].fillna(0)
    df["q"] = q
    df["boxes"] = np.where(df.has_upc, q / df["Units Per Case"].where(df.has_upc, 1), q / FLAT_UPC)
    df["occ"] = df["LocStatus"].eq("Occupied")
    df["Lot"] = df["LotNumber"].fillna("None")
    unm = df[df["Building Side"].isna()].drop_duplicates("ShelfId")
    unm = unm[["ShelfId", "BinNumber", "Type", "Aisle", "Prefix", "LocStatus", "CompanyName", "CreatedAt"]]
    return df, unm


def apply_upc(df: pd.DataFrame) -> pd.DataFrame:
    """Re-derive units-per-case, boxes and building side / zone from the CURRENT maps, so a refreshed map restates saved
    snapshots (snapshots store what the maps said on the day they were pulled)."""
    df = df.copy()
    amap = {int(k): v for k, v in json.loads(AISLE_MAP.read_text()).items()}
    a = pd.to_numeric(df["Aisle"], errors="coerce")
    df["Building Side"] = a.map(lambda x: amap.get(int(x), {}).get("side") if pd.notna(x) else None)
    df["Type.1"] = a.map(lambda x: amap.get(int(x), {}).get("zone") if pd.notna(x) else None)
    df["Units Per Case"] = df["ItemName"].map(json.loads(UPC_MAP.read_text()))
    df["has_upc"] = df["Units Per Case"].notna()
    q = df["Quantity"].fillna(0)
    df["boxes"] = np.where(df.has_upc, q / df["Units Per Case"].where(df.has_upc, 1), q / FLAT_UPC)
    return df


def vuori_view(df: pd.DataFrame) -> pd.DataFrame:
    """Drop locations occupied by another merchant, so what is left is what Vuori holds or could use.
    Also drops the REACHABLE locations of the OTAY return aisles (EXCLUDE_AISLES), which are out of scope for every
    number here; the unreachable locations of those aisles stay in."""
    df = df[~(pd.to_numeric(df["Aisle"], errors="coerce").isin(EXCLUDE_AISLES) & df["IsReachable"].astype(bool))]
    other = df[df.occ & (df["CompanyName"] != "Vuori Clothing")]["ShelfId"].unique()
    return df[~df["ShelfId"].isin(other)]


# ------------------------------------------------------------------ summary
def _mask(L: pd.DataFrame, n: str):
    s, z = L["side"], L["zone"]
    return {
        "building": L.index == L.index,
        "left": s == "Left",
        "left_vna": (s == "Left") & (z == "VNA"),
        "left_non": (s == "Left") & (z != "VNA"),
        "right": s == "Right",
        "temp": s == "Temp",
        "elf": s == "ELF",
    }[n]


def pick_faces(vv: pd.DataFrame) -> pd.DataFrame:
    """One row per REACHABLE location with its pick-face numbers.

    Every reachable location is ONE pick face (slot), Comingle included:
      slots  = 1
      used   = 1 when the location counts as occupied:
                 Comingle      -> its stock cube is at or above COMINGLE_CUBE_FULL (80%) of the bin or shelf;
                                  below that it is still open, even if it already holds a SKU or two
                 everything else -> it holds any SKU
      empty  = slots - used
    `faces` is the number of used pick faces; `skus` is the distinct SKUs inside (a SKU split over several
    rows, e.g. by lot, is one). `over` = SKUs beyond what the WMS allows in a location (3 Comingle, 1 other),
    shown separately and never netted off.
    """
    cube = json.loads(CUBE_MAP.read_text()) if CUBE_MAP.exists() else {}
    r = vv[vv["IsReachable"].astype(bool)]
    loc = r.drop_duplicates("ShelfId").set_index("ShelfId")[["Building Side", "Type.1", "Type"]]
    occ = r[r.occ & r["InventoryId"].notna()]
    skus = occ.groupby("ShelfId")["InventoryId"].nunique()
    lot = occ.groupby("ShelfId")["Lot"].first()
    cu = (occ["q"] * occ["ItemName"].map(cube).fillna(0.0)).groupby(occ["ShelfId"]).sum()
    loc["skus"] = skus.reindex(loc.index).fillna(0).astype(int)
    loc["lot"] = lot.reindex(loc.index)
    loc["cube_share"] = cu.reindex(loc.index).fillna(0.0) / loc["Type"].map(LOC_CUFT).fillna(1.0)
    comingle = loc["Type.1"] == "Comingle"
    loc["slots"] = OTHER_SLOTS
    loc["faces"] = np.where(comingle, loc["cube_share"] >= COMINGLE_CUBE_FULL, loc["skus"] > 0).astype(int)
    loc["empty_slots"] = (loc["slots"] - loc["faces"]).clip(lower=0)
    # Alternative rule for the tracker's toggle: a location is in use only if it holds ANY SKU (Comingle included)
    loc["faces_any"] = (loc["skus"] > 0).astype(int)
    loc["empty_any"] = (loc["slots"] - loc["faces_any"]).clip(lower=0)
    rule_slots = np.where(comingle, COMINGLE_SLOTS, OTHER_SLOTS)
    loc["over"] = (loc["skus"] - rule_slots).clip(lower=0)
    return loc.rename(columns={"Building Side": "side", "Type.1": "zone"})


def zone_fullness(vv: pd.DataFrame) -> dict:
    """Alternative fullness, each zone measured its own way. Returned as extra parts named zf_*.

      VNA       bay fill      = boxes / (bays x 12 boxes per bay)
      Comingle  cube and SKU  = per reachable Comingle location, max(cube share, SKUs/3), capped at 1; mean over locations
      the rest  binary        = occupied locations / locations (any SKU = occupied)
    A part's roll-up is the location-weighted mean of its zones. ELF is left out of the building roll-up.
    """
    cube = json.loads(CUBE_MAP.read_text()) if CUBE_MAP.exists() else {}
    d = vv.copy()
    d["cu"] = d["q"] * d["ItemName"].map(cube).fillna(0.0)
    g = d.groupby("ShelfId").agg(side=("Building Side", "first"), zone=("Type.1", "first"), T=("Type", "first"),
                                 reach=("IsReachable", "first"), occ=("occ", "max"), b=("boxes", "sum"), cu=("cu", "sum"),
                                 faces=("InventoryId", lambda s: s.dropna().nunique()))
    g["reach"] = g["reach"].astype(bool)
    vna = g[(g.side == "Left") & (g.zone == "VNA")]
    com = g[(g.side == "Left") & (g.zone == "Comingle") & g.reach]
    left_rest = g[(g.side == "Left") & (g.zone != "VNA") & ~g.index.isin(com.index)]
    right = g[g.side == "Right"]
    cap = com["T"].map(LOC_CUFT).fillna(1.0)
    score = np.maximum((com["cu"] / cap).clip(upper=1.0), (com["faces"] / COMINGLE_SLOTS).clip(upper=1.0))
    share = (com["cu"] / cap).where(com["cu"] > 0, 0.0)
    buckets = {"cb_0": int((share <= 0).sum()), "cb_50": int(((share > 0) & (share < 0.5)).sum()),
               "cb_75": int(((share >= 0.5) & (share < 0.75)).sum()), "cb_100": int(((share >= 0.75) & (share <= 1.0)).sum()),
               "cb_over": int((share > 1.0).sum()), "cb_nocube": int(((share <= 0) & (com["faces"] > 0)).sum())}
    zones = {
        "zf_left_vna": {"locations": len(vna), "occupied": int(vna.occ.sum()), "fullness": float(vna.b.sum() / (len(vna) * VNA_BOX_PER_BAY) * 100) if len(vna) else 0.0},
        "zf_left_comingle": {"locations": len(com), "occupied": int(com.occ.sum()), "fullness": float(score.mean() * 100) if len(com) else 0.0,
                             "cube_full": int(((com["cu"] / cap) >= COMINGLE_CUBE_FULL).sum()), "sku_full": int((com["faces"] >= COMINGLE_SLOTS).sum()), **buckets},
        "zf_left_rest": {"locations": len(left_rest), "occupied": int(left_rest.occ.sum()), "fullness": float(left_rest.occ.mean() * 100) if len(left_rest) else 0.0},
        "zf_right": {"locations": len(right), "occupied": int(right.occ.sum()), "fullness": float(right.occ.mean() * 100) if len(right) else 0.0},
    }
    def roll(keys):
        n = sum(zones[k]["locations"] for k in keys)
        return {"locations": n, "occupied": sum(zones[k]["occupied"] for k in keys),
                "fullness": sum(zones[k]["fullness"] * zones[k]["locations"] for k in keys) / n if n else 0.0}
    zones["zf_left"] = roll(["zf_left_vna", "zf_left_comingle", "zf_left_rest"])
    zones["zf_building"] = roll(["zf_left_vna", "zf_left_comingle", "zf_left_rest", "zf_right"])
    for z in zones.values():
        z["fullness"] = round(z["fullness"], 2)
    return zones


def summarize(vv: pd.DataFrame) -> dict:
    """Per part: locations, occupied, empty, boxes, units, and B2B/D2C units and boxes."""
    L = vv.groupby("ShelfId").agg(side=("Building Side", "first"), zone=("Type.1", "first"),
                                  occ=("occ", "max"), b=("boxes", "sum"), q=("q", "sum"))
    lots = vv[vv.occ].groupby(["ShelfId", "Lot"]).agg(q=("q", "sum"), b=("boxes", "sum")).reset_index()
    lots = lots.join(L[["side", "zone"]], on="ShelfId")
    PF = pick_faces(vv)
    out = {}
    for n in NODES:
        x = L[_mask(L, n)]
        lo = lots[np.asarray(_mask(lots.set_index("ShelfId"), n))] if len(lots) else lots
        row = {"locations": int(len(x)), "occupied": int(x.occ.sum()), "empty": int((~x.occ).sum()),
               "boxes": round(float(x.b.sum()), 1), "units": int(x.q.sum())}
        for lot in ("B2B", "D2C"):
            r = lo[lo.Lot == lot]
            row[f"units_{lot}"] = int(r.q.sum())
            row[f"boxes_{lot}"] = round(float(r.b.sum()), 1)
        pf = PF[_mask(PF, n)] if len(PF) else PF
        row.update({"reach_locs": int(len(pf)), "reach_occ": int((pf.faces > 0).sum()),
                    "pick_faces": int(pf.faces.sum()), "pick_slots": int(pf.slots.sum()), "pick_skus": int(pf.skus.sum()),
                    "pick_empty": int(pf.empty_slots.sum()), "pick_faces_any": int(pf.faces_any.sum()), "pick_empty_any": int(pf.empty_any.sum()),
                    "pick_faces_B2B": int(pf[pf.lot == "B2B"].faces.sum()), "pick_faces_D2C": int(pf[pf.lot == "D2C"].faces.sum()),
                    "over_locs": int((pf.over > 0).sum()), "over_faces": int(pf.over.sum())})
        if n in CEILING:
            row["ceiling"] = CEILING[n]
            row["fullness"] = round(row["boxes"] / CEILING[n] * 100, 2)
        out[n] = row
    out.update(zone_fullness(vv))
    return out


# ------------------------------------------------------------------ snapshot IO
def snap_path(date: str) -> Path:
    return SNAPS / f"arr1_{date}.pkl"


KEEP = ["ShelfId", "BinNumber", "Type", "Aisle", "Elevation", "IsReachable", "LocStatus", "CompanyName", "InventoryId",
        "ItemName", "Quantity", "LotNumber", "Units Per Case", "Building Side", "Type.1", "boxes", "q", "occ", "Lot", "has_upc"]


def save_snapshot(df: pd.DataFrame, date: str) -> Path:
    SNAPS.mkdir(parents=True, exist_ok=True)
    p = snap_path(date)
    df[[c for c in KEEP if c in df.columns]].to_pickle(p, compression="gzip")
    return p


def previous_snapshot_date(date: str) -> str | None:
    dates = sorted(p.stem.replace("arr1_", "") for p in SNAPS.glob("arr1_*.pkl"))
    prior = [d for d in dates if d < date]
    return prior[-1] if prior else None


def append_position(date: str, summ: dict) -> None:
    rows = [{"date": date, "part": n, **v} for n, v in summ.items()]
    new = pd.DataFrame(rows)
    if POSITION_CSV.exists():
        old = pd.read_csv(POSITION_CSV)
        old = old[old.date != date]
        new = pd.concat([old, new], ignore_index=True)
    new.sort_values(["date", "part"]).to_csv(POSITION_CSV, index=False)


# ------------------------------------------------------------------ changes
def sku_movers(today_v: pd.DataFrame, prev_v: pd.DataFrame, top: int = 12) -> dict:
    t = today_v[today_v.occ & (today_v.CompanyName == "Vuori Clothing")].groupby("ItemName").q.sum()
    p = prev_v[prev_v.occ & (prev_v.CompanyName == "Vuori Clothing")].groupby("ItemName").q.sum()
    d = t.sub(p, fill_value=0).sort_values()
    lot = today_v[today_v.occ].groupby("ItemName").Lot.agg(lambda s: "/".join(sorted(set(s))))
    def rows(s):
        return [{"item": i, "change": int(v), "now": int(t.get(i, 0)), "lot": lot.get(i, "")} for i, v in s.items()]
    return {"up": rows(d[d > 0].tail(top)[::-1]), "down": rows(d[d < 0].head(top)),
            "items_up": int((d > 0).sum()), "items_down": int((d < 0).sum()), "items_same": int((d == 0).sum()),
            "gross_up": int(d[d > 0].sum()), "gross_down": int(d[d < 0].sum())}


def location_changes(today: pd.DataFrame, prev: pd.DataFrame) -> dict:
    tl = today.drop_duplicates("ShelfId").set_index("BinNumber")
    pl = prev.drop_duplicates("ShelfId").set_index("BinNumber")
    added = tl[~tl.index.isin(pl.index)]
    removed = pl[~pl.index.isin(tl.index)]
    both = tl.index.intersection(pl.index)
    became_occ = int(((tl.loc[both, "occ"]) & (~pl.loc[both, "occ"])).sum())
    became_empty = int(((~tl.loc[both, "occ"]) & (pl.loc[both, "occ"])).sum())
    def grp(x):
        g = x.groupby(["Building Side", "Type.1", "Type"], dropna=False).size().reset_index(name="n")
        return [{"side": r["Building Side"] if pd.notna(r["Building Side"]) else "unmapped",
                 "zone": r["Type.1"] if pd.notna(r["Type.1"]) else "", "type": r["Type"], "n": int(r["n"])} for _, r in g.iterrows()]
    return {"added": int(len(added)), "removed": int(len(removed)), "added_by": grp(added), "removed_by": grp(removed),
            "became_occupied": became_occ, "became_empty": became_empty}


def compare_blocks(date: str, today_v: pd.DataFrame) -> dict:
    """Comparison bases for the tracker: yesterday (previous snapshot) and the same day last week."""
    out = {}
    week = (dt.date.fromisoformat(date) - dt.timedelta(days=7)).isoformat()
    for key, target in (("day", previous_snapshot_date(date)), ("week", week if snap_path(week).exists() else None)):
        if not target:
            continue
        pv = vuori_view(apply_upc(pd.read_pickle(snap_path(target), compression="gzip")))
        out[key] = {"date": target, "parts": summarize(pv), "movers": sku_movers(today_v, pv),
                    "locations": location_changes(today_v, pv)}
    return out


def build_tracker(date: str, prev_date: str | None, summ: dict, prev_summ: dict | None,
                  today_v: pd.DataFrame, prev_v: pd.DataFrame | None, unm: pd.DataFrame, extras: dict) -> dict:
    series = []
    if POSITION_CSV.exists():
        s = pd.read_csv(POSITION_CSV)
        series = s.to_dict(orient="records")
    weekly = pd.read_csv(WEEKLY_CSV).to_dict(orient="records") if WEEKLY_CSV.exists() else []
    out = {"asof": date, "prev": prev_date, "generated": dt.datetime.now().isoformat(timespec="minutes"),
           "parts": summ, "prev_parts": prev_summ, "series": series, "weekly": weekly,
           "unmapped": json.loads(unm.assign(CreatedAt=unm["CreatedAt"].astype(str)).to_json(orient="records")),
           "ceiling": CEILING, "flat_upc": FLAT_UPC}
    out["compare"] = compare_blocks(date, today_v)
    if prev_v is not None:
        out["movers"] = sku_movers(today_v, prev_v)
        out["locations"] = location_changes(today_v, prev_v)
    out.update(extras)
    return out


# ------------------------------------------------------------------ main
def run(date: str, df_raw: pd.DataFrame) -> dict:
    df, unm = enrich(df_raw)
    if len(unm):
        unm.to_csv(UNMAPPED_CSV, index=False)
        log.warning("%d locations in aisles that are not in the aisle map; see %s", len(unm), UNMAPPED_CSV)
    elif UNMAPPED_CSV.exists():
        UNMAPPED_CSV.unlink()
    save_snapshot(df, date)
    today_v = vuori_view(df)
    summ = summarize(today_v)
    append_position(date, summ)
    pdate = previous_snapshot_date(date)
    prev_v = prev_summ = None
    if pdate:
        prev_v = vuori_view(apply_upc(pd.read_pickle(snap_path(pdate), compression="gzip")))
        prev_summ = summarize(prev_v)
    tracker = build_tracker(date, pdate, summ, prev_summ, today_v, prev_v, unm, {})
    TRACKER_JSON.write_text(json.dumps(tracker, separators=(",", ":"), default=str), encoding="utf-8")
    log.info("snapshot %s saved; tracker written (%s)", date, TRACKER_JSON)
    return tracker


def rebuild() -> dict:
    """Recompute every saved snapshot's summary (use after adding a metric) and rewrite the tracker feed."""
    dates = sorted(p.stem.replace("arr1_", "") for p in SNAPS.glob("arr1_*.pkl"))
    if POSITION_CSV.exists():
        POSITION_CSV.unlink()
    summs, views = {}, {}
    for d in dates:
        views[d] = vuori_view(apply_upc(pd.read_pickle(snap_path(d), compression="gzip")))
        summs[d] = summarize(views[d])
        append_position(d, summs[d])
    today, prev = dates[-1], (dates[-2] if len(dates) > 1 else None)
    unm = pd.read_csv(UNMAPPED_CSV) if UNMAPPED_CSV.exists() else pd.DataFrame(columns=["ShelfId", "BinNumber", "Type", "Aisle", "Prefix", "LocStatus", "CompanyName", "CreatedAt"])
    tracker = build_tracker(today, prev, summs[today], summs.get(prev), views[today], views.get(prev), unm, {})
    TRACKER_JSON.write_text(json.dumps(tracker, separators=(",", ":"), default=str), encoding="utf-8")
    return tracker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-pickle", help="use a saved pull instead of querying the database")
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--rebuild", action="store_true", help="recompute all saved snapshots, no DB call")
    a = ap.parse_args()
    if a.rebuild:
        t = rebuild()
        print("rebuilt", t["asof"], "vs", t["prev"])
        return
    df = pd.read_pickle(a.from_pickle) if a.from_pickle else pull_live()
    t = run(a.date, df)
    b = t["parts"]["building"]
    print(f"{a.date}: building {b['occupied']:,} locations occupied, {b['boxes']:,.0f} boxes, {b['units']:,} units")


if __name__ == "__main__":
    main()
