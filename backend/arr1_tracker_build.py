"""Build the ARR-1 daily position tracker page from data/arr1_tracker.json.

    python -m backend.arr1_tracker_build        ->  data/arr1_tracker.html

Run it after backend/arr1_daily_snapshot.py. The page is a single self-contained HTML file.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TPL = Path(__file__).resolve().parent / "arr1_tracker.tpl.html"
SRC = ROOT / "data" / "arr1_tracker.json"
OUT = ROOT / "data" / "arr1_tracker.html"


def _rng(xs: list[int]) -> str:
    xs = sorted(xs)
    out, s, p = [], xs[0], xs[0]
    for x in xs[1:]:
        if x == p + 1:
            p = x
            continue
        out.append((s, p))
        s = p = x
    out.append((s, p))
    return ", ".join(f"{a}" if a == b else f"{a}–{b}" for a, b in out)


def aisle_text(asof: str) -> dict:
    """Per-part aisle combinations for the tooltips: the aisle map, minus excluded aisles and aisles with no WMS locations."""
    import json
    import pandas as pd
    from backend import arr1_daily_snapshot as m

    amap = {int(k): v for k, v in json.loads(m.AISLE_MAP.read_text()).items()}
    raw = pd.read_pickle(m.snap_path(asof), compression="gzip")
    have = set(pd.to_numeric(raw["Aisle"], errors="coerce").dropna().astype(int))
    by: dict[tuple[str, str], list[int]] = {}
    for a, v in amap.items():
        if a not in have or v["side"] not in ("Left", "Right", "Temp"):
            continue
        by.setdefault((v["side"], v["zone"]), []).append(a)

    def part(side: str, zones: list[str]) -> str:
        return " · ".join(f"{z} {_rng(by[(side, z)])}" for z in zones if (side, z) in by)

    left, left_non = part("Left", ["VNA", "Comingle", "Regular"]), part("Left", ["Comingle", "Regular"])
    temp = part("Temp", ["Temp"])
    right = part("Right", ["Regular"])
    ex = " Reachable locations in aisles " + ", ".join(str(a) for a in sorted(m.EXCLUDE_AISLES)) + " (OTAY return) are excluded."
    com = _rng(by[("Left", "Comingle")]) if ("Left", "Comingle") in by else ""
    return {
        "building": f"Left: {left}. Right: {right}. Temp: {temp}.{ex}",
        "left": left + "." + ex, "left_vna": part("Left", ["VNA"]), "left_non": left_non + "." + ex, "right": right,
        "zf_building": f"Left: {left}. Right: {right}.{ex}", "zf_left": left + "." + ex,
        "zf_left_vna": part("Left", ["VNA"]), "zf_left_comingle": f"{com} (reachable locations only).{ex}",
        "zf_left_rest": part("Left", ["Regular"]) + ", plus the unreachable Comingle locations", "temp": temp, "zf_right": right,
    }


def build() -> Path:
    import json
    data = SRC.read_text(encoding="utf-8").replace("</", "<\\/")
    ais = json.dumps(aisle_text(json.loads(SRC.read_text(encoding="utf-8"))["asof"]), ensure_ascii=False).replace("</", "<\\/")
    html = TPL.read_text(encoding="utf-8").replace("/*DATA*/", "var T=" + data + ";\nvar AIS=" + ais + ";")
    OUT.write_text(html, encoding="utf-8")
    return OUT


if __name__ == "__main__":
    print(build())
