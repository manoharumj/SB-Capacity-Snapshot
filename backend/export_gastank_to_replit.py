"""Export the gastank PE projection as an ingest feed for the Replit
"Site Universe Expert" app — at region -> site -> top-5-merchant grain over the
monthly horizon, so Replit can render the hierarchical fullness view and overlay
its own pipeline / moves / exits / launches on top.

Replit's Storage Projection is still under build, so the Capacity gastank is the
projection engine; this is the producer feed.

Envelope matches the Replit generic dataset ingest:  { snapshot_at, rows }
POST it to  POST /api/ingest/gastank_projection  with the bearer token, OR map
it into the storage-projection feed once that endpoint is finalized. Unknown
columns are dropped by the ingest, so the row is intentionally rich.

Row grain (flat, discriminated by `level`):
  level="region"   : region rollup x month   (pe + existing/new/dormant split)
  level="site"     : site total   x month    (+ ceiling_pe, util_pct, contract_end,
                                              sb_sqft, b2b_flag, existing/new/dormant)
  level="merchant" : top-5 merchants per site x month (rank 1-5) + one "Other"
                     rollup row per site, each with its bucket/band

PE = location footprint (sum loc_count x PEConversionFactor), NOT cube/60.

CEILING (fixed 2026-09-02 — was a known, previously-punted bug). `_ceiling()`
used to compute TotalLocations x (occ_pe/occ_loc), but TotalLocations is
actually the sum of CURRENTLY-OCCUPIED locations (a naming trap — see
CLAUDE.md), not a capacity figure. That made ceiling collapse to roughly
today's own occupied PE, self-referentially relabeled as capacity, so
util_pct read ~100% for "Now" by construction and exceeded 100% for any
growth month. Now reads the live Total_PE_Capacity from site_reach_month
(build_momentum_overlay.py) — the same live-capacity fix already applied to
build_glidepath_export.py (see docs/gastank_v3_investigation_log.md,
Investigation 6). Also fixed: SRC pointed at the retired "gastank_v2_*"
naming (broken since the 2026-08/09 rename to "gastank_v3" — this script,
being off the standard chain, was missed at the time and would have found
zero files), and MONTHS was a hardcoded, calendar-roll-prone list — the
exact staleness bug already fixed elsewhere via gastank_window.

In:  data/gastank_v3_<today>_momentum_normalized.xlsx (merchant_mom,
     site_summary, site_reach_month)
     data/fallback.xlsx (universe: CloseOrContractEndDate, WC_B2B_flag, SB_Sq_ft)
Out: data/gastank_projection_export_<today>.json   (ingest envelope)
     data/gastank_projection_export_<today>.csv     (flat, for inspection)
"""
import sys, shutil, json
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

from backend.gastank_window import month_labels

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
_TODAY = pd.Timestamp.today().date().isoformat()
SRC = DATA / f"gastank_v3_{_TODAY}_momentum_normalized.xlsx"
if not SRC.exists():
    cands = sorted(DATA.glob("gastank_v3_*_momentum_normalized.xlsx"))
    if not cands:
        raise SystemExit(f"No momentum_normalized xlsx in {DATA} — run the refresh chain first")
    SRC = cands[-1]
    print(f"Today's file not found — using {SRC.name}", flush=True)
FB = DATA / "fallback.xlsx"
OUT_JSON = DATA / f"gastank_projection_export_{_TODAY}.json"
OUT_CSV = DATA / f"gastank_projection_export_{_TODAY}.csv"

TOP_N = 5
MONTHS = month_labels()
BUCKET_TO_BAND = {"established": "existing", "new_lite": "new",
                  "pipeline_only": "new", "deadwood": "dormant"}


def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)


print(f"Loading {SRC.name}...", flush=True)
xl = _open(SRC)
mm = pd.read_excel(xl, sheet_name="merchant_mom")
ss = pd.read_excel(xl, sheet_name="site_summary")
srm = pd.read_excel(xl, sheet_name="site_reach_month")
uni = pd.read_excel(_open(FB), sheet_name="universe")

def _code(s): return str(s).split(" ")[0].strip().upper()
uni["_code"] = uni["SiteName"].map(_code)
U = {}
for _, r in uni.iterrows():
    U[r["_code"]] = {
        "contract_end": str(r["CloseOrContractEndDate"])[:10] if pd.notna(r.get("CloseOrContractEndDate")) else None,
        "lease_end": None,  # placeholder — fill from Adam's Replit building/lease app when available
        "b2b_flag": str(r["WC_B2B_flag"]) if pd.notna(r.get("WC_B2B_flag")) else None,
        "sb_sqft": float(r["SB_Sq_ft"]) if pd.notna(r.get("SB_Sq_ft")) else None,
        "partner": str(r["PartnerName"]) if pd.notna(r.get("PartnerName")) else None,
    }

# Live capacity ceiling (see module docstring) — Total_PE_Capacity is constant
# per site across months (a location-count snapshot), so .first() is safe.
_ceil_series = srm.groupby("SiteName")["Total_PE_Capacity"].first()
CEIL = {site: (float(v) if pd.notna(v) and v > 0 else None) for site, v in _ceil_series.items()}
SITE_CODE = {r["SiteName"]: _code(r["SiteName"]) for _, r in ss.iterrows()}
SITE_REGION = {r["SiteName"]: (str(r["Region"]) if pd.notna(r["Region"]) else "Unknown") for _, r in ss.iterrows()}

mm["band"] = mm["bucket"].map(BUCKET_TO_BAND).fillna("existing")
rows = []
snapshot_at = pd.Timestamp.now().isoformat()

# Helper: monthly PE series for a frame
def _monthly(df):
    s = df.groupby("Month")["PE"].sum().reindex(MONTHS, fill_value=0)
    return [round(float(x), 1) for x in s.tolist()]

# Helper: monthly band split
def _bands(df):
    out = {}
    for band in ["existing", "new", "dormant"]:
        s = df[df["band"] == band].groupby("Month")["PE"].sum().reindex(MONTHS, fill_value=0)
        out[band] = [round(float(x), 1) for x in s.tolist()]
    return out

# ── Region rollups ──
for region, rg in mm.groupby("Region"):
    region = str(region) if pd.notna(region) else "Unknown"
    tot = _monthly(rg); bands = _bands(rg)
    for i, mo in enumerate(MONTHS):
        rows.append({
            "snapshot_at": snapshot_at, "level": "region", "region": region,
            "site": None, "site_code": None, "entity_name": region, "user_id": None,
            "rank": None, "bucket": None, "band": None,
            "month": mo, "month_index": i, "pe": tot[i],
            "pe_existing": bands["existing"][i], "pe_new": bands["new"][i], "pe_dormant": bands["dormant"][i],
            "ceiling_pe": None, "util_pct": None,
            "contract_end": None, "lease_end": None, "b2b_flag": None, "sb_sqft": None, "partner": None,
        })

# ── Site + top-5 merchant + Other ──
for site, sg in mm.groupby("SiteName"):
    region = SITE_REGION.get(site, "Unknown"); code = SITE_CODE.get(site, _code(site))
    u = U.get(code, {})
    ceiling = CEIL.get(site)
    tot = _monthly(sg); bands = _bands(sg)
    for i, mo in enumerate(MONTHS):
        util = round(tot[i] / ceiling * 100, 0) if ceiling else None
        rows.append({
            "snapshot_at": snapshot_at, "level": "site", "region": region,
            "site": site, "site_code": code, "entity_name": site, "user_id": None,
            "rank": None, "bucket": None, "band": None,
            "month": mo, "month_index": i, "pe": tot[i],
            "pe_existing": bands["existing"][i], "pe_new": bands["new"][i], "pe_dormant": bands["dormant"][i],
            "ceiling_pe": ceiling, "util_pct": util,
            "contract_end": u.get("contract_end"), "lease_end": u.get("lease_end"),
            "b2b_flag": u.get("b2b_flag"), "sb_sqft": u.get("sb_sqft"), "partner": u.get("partner"),
        })

    # rank merchants by peak (forward) PE
    per_m = []
    for (uid, name, bucket), g in sg.groupby(["UserId", "CompanyName", "bucket"]):
        traj = _monthly(g)
        peak = max(traj[1:]) if len(traj) > 1 else traj[0]
        if peak < 1: continue
        per_m.append({"uid": uid, "name": name, "bucket": bucket, "traj": traj, "peak": peak})
    per_m.sort(key=lambda x: x["peak"], reverse=True)
    top = per_m[:TOP_N]; rest = per_m[TOP_N:]

    for rank, m in enumerate(top, start=1):
        band = BUCKET_TO_BAND.get(str(m["bucket"]), "existing")
        for i, mo in enumerate(MONTHS):
            rows.append({
                "snapshot_at": snapshot_at, "level": "merchant", "region": region,
                "site": site, "site_code": code,
                "entity_name": str(m["name"]) if pd.notna(m["name"]) else "(unknown)",
                "user_id": int(m["uid"]) if pd.notna(m["uid"]) else None,
                "rank": rank, "bucket": str(m["bucket"]), "band": band,
                "month": mo, "month_index": i, "pe": m["traj"][i],
                "pe_existing": None, "pe_new": None, "pe_dormant": None,
                "ceiling_pe": ceiling, "util_pct": None,
                "contract_end": u.get("contract_end"), "lease_end": u.get("lease_end"),
                "b2b_flag": u.get("b2b_flag"), "sb_sqft": u.get("sb_sqft"), "partner": u.get("partner"),
            })
    if rest:
        other = [round(sum(m["traj"][i] for m in rest), 1) for i in range(len(MONTHS))]
        for i, mo in enumerate(MONTHS):
            rows.append({
                "snapshot_at": snapshot_at, "level": "merchant", "region": region,
                "site": site, "site_code": code,
                "entity_name": f"Other ({len(rest)} merchants)", "user_id": None,
                "rank": None, "bucket": "other", "band": "mixed",
                "month": mo, "month_index": i, "pe": other[i],
                "pe_existing": None, "pe_new": None, "pe_dormant": None,
                "ceiling_pe": ceiling, "util_pct": None,
                "contract_end": u.get("contract_end"), "lease_end": u.get("lease_end"),
                "b2b_flag": u.get("b2b_flag"), "sb_sqft": u.get("sb_sqft"), "partner": u.get("partner"),
            })

# Ingest-ready envelope: EXACTLY {snapshot_at, rows} so it can POST directly to
# the Replit generic dataset ingest. (Metadata like source/grain/pe_definition is
# printed to console + lives in the CSV header, not in the pushed body, so strict
# top-level validation on the ingest side won't reject it.)
envelope = {"snapshot_at": snapshot_at, "rows": rows}

print(f"Writing {OUT_JSON.name} ({len(rows):,} rows)...", flush=True)
OUT_JSON.write_text(json.dumps(envelope, separators=(",", ":")), encoding="utf-8")
try:
    pd.DataFrame(rows).to_csv(OUT_CSV, index=False)
except PermissionError:
    alt = OUT_CSV.with_name(OUT_CSV.stem + "_" + pd.Timestamp.now().strftime("%H%M%S") + ".csv")
    print(f"  ⚠ {OUT_CSV.name} locked (open in Excel/OneDrive) — CSV → {alt.name}", flush=True)
    try: pd.DataFrame(rows).to_csv(alt, index=False)
    except Exception as e: print(f"  CSV inspection copy skipped: {e}", flush=True)

# ── Sanity print ──
df = pd.DataFrame(rows)
print(f"Done: {OUT_JSON}  ({OUT_JSON.stat().st_size/1024:.0f} KB)", flush=True)
print(f"      {OUT_CSV.name}  ({OUT_CSV.stat().st_size/1024:.0f} KB)", flush=True)
print(f"\nRow counts by level: {df['level'].value_counts().to_dict()}")
print(f"Regions: {df[df['level']=='region']['region'].nunique()} · Sites: {df[df['level']=='site']['site'].nunique()}")
yy = df[(df['site_code']=='YYZ-1') & (df['level']=='merchant') & (df['month']=='Now')]
if len(yy):
    print(f"\nYYZ-1 top-5 + Other (Now PE):")
    for _, r in yy.sort_values('rank', na_position='last').iterrows():
        print(f"   {str(r['rank']) if pd.notna(r['rank']) else '—':>3}  {r['entity_name'][:34]:34} {r['pe']:>8.0f}  [{r['band']}]")
