"""Pipeline audit dashboard — isolate SF + JIRA-ticket pipeline clients per site
and cross-reference stored inventory, so site-pivots, inflation, double-counts,
and stale/region-only rows are visible before they distort the gastank.

Sources:
  data/fallback.xlsx :: merchant_pipeline   (SF opportunities + JIRA tickets)
  user_breakdown sidecar (latest week)      (stored / current inventory)
  merchant_dim                              (UserId -> CompanyName for stored)
Out: data/pipeline_audit_<today>.html  (self-contained; filter/search/sort)

Row flags:
  NO SITE       -> FC=0 / no SiteName (region-only, not site-committed)
  STALE         -> expected_arrival > 60 days past (overdue / phantom)
  ALREADY STORED-> UserId has current inventory (a 'new' row that's really live = double-count risk)
  PIVOT?        -> already stored, but at a DIFFERENT site than the pipeline row (site may be stale)
  DUP           -> same CompanyName on >1 pipeline row
  ZERO          -> EstimatedCube = 0 (no capacity impact)
  COMMITTED     -> FC-assigned, cube>0, not stale, not already-stored (the trustworthy pipeline)
"""
import sys, json
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import pandas as pd, numpy as np, warnings; warnings.filterwarnings("ignore")
from pathlib import Path
from datetime import date

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
TODAY = date.today()
OUT = DATA / f"pipeline_audit_{TODAY.isoformat()}.html"

df = pd.read_excel(DATA / "fallback.xlsx", sheet_name="merchant_pipeline")

# stored inventory (latest week) -> UserId -> {site: locs}
from backend.db import read_big_sheet
ub = read_big_sheet("user_breakdown")
ub["loc_count"] = pd.to_numeric(ub["loc_count"], errors="coerce").fillna(0)
latest = ub["weekstart"].max()
ubl = ub[(ub["weekstart"] == latest) & (ub["loc_count"] > 0)]
stored = {}
for uid, g in ubl.groupby("UserId"):
    stored[int(uid)] = g.groupby("SiteName")["loc_count"].sum().round(0).astype(int).to_dict()

def _num(x):
    v = pd.to_numeric(x, errors="coerce")
    return float(v) if v == v else 0.0

dup_counts = df["CompanyName"].value_counts()
rows = []
for _, r in df.iterrows():
    uid = pd.to_numeric(r.get("UserId"), errors="coerce")
    uid = int(uid) if uid == uid else None
    site = str(r.get("SiteName")) if pd.notna(r.get("SiteName")) else ""
    fc = _num(r.get("FulfillmentCenterId"))
    cube = _num(r.get("EstimatedCube")); pe = _num(r.get("PEs"))
    arr = r.get("expected_arrival")
    arr_s = str(arr)[:10] if pd.notna(arr) else ""
    days_over = None
    if arr_s:
        try: days_over = (TODAY - pd.to_datetime(arr_s).date()).days
        except Exception: days_over = None
    company = str(r.get("CompanyName")) if pd.notna(r.get("CompanyName")) else "(unknown)"
    st_sites = stored.get(uid, {}) if uid is not None else {}
    flags = []
    if fc == 0 or not site: flags.append("NO SITE")
    if days_over is not None and days_over > 60: flags.append("STALE")
    if st_sites: flags.append("ALREADY STORED")
    if st_sites and site and not any(site.split(" ")[0] == s.split(" ")[0] for s in st_sites): flags.append("PIVOT?")
    if dup_counts.get(r.get("CompanyName"), 0) > 1: flags.append("DUP")
    if cube <= 0: flags.append("ZERO")
    committed = (fc != 0 and bool(site) and cube > 0 and not st_sites
                 and not (days_over is not None and days_over > 60))
    if committed: flags.append("COMMITTED")
    rows.append({
        "company": company, "uid": uid, "site": site or "—",
        "region": str(r.get("Region")) if pd.notna(r.get("Region")) else "",
        "source": str(r.get("input_source")) if pd.notna(r.get("input_source")) else "",
        "assign": str(r.get("assignment_type")) if pd.notna(r.get("assignment_type")) else "",
        "stage": str(r.get("stage")) if pd.notna(r.get("stage")) else "",
        "cube": round(cube, 0), "pe": round(pe, 1), "arrival": arr_s,
        "days_over": days_over,
        "fresh": str(r.get("pipeline_freshness")) if pd.notna(r.get("pipeline_freshness")) else "",
        "stored_at": "; ".join(f"{s.split(' ')[0]}:{v}" for s, v in st_sites.items()),
        "flags": flags,
    })

# site rollup: committed vs phantom cube per site
site_roll = {}
for r in rows:
    if r["site"] == "—": continue
    s = r["site"]
    d = site_roll.setdefault(s, {"committed": 0.0, "phantom": 0.0, "n": 0})
    d["n"] += 1
    if "COMMITTED" in r["flags"]: d["committed"] += r["cube"]
    else: d["phantom"] += r["cube"]
site_summary = sorted(
    [{"site": s, **v, "total": v["committed"] + v["phantom"]} for s, v in site_roll.items()],
    key=lambda x: -x["total"])

tot = len(rows)
n_committed = sum(1 for r in rows if "COMMITTED" in r["flags"])
n_nosite = sum(1 for r in rows if "NO SITE" in r["flags"])
n_stale = sum(1 for r in rows if "STALE" in r["flags"])
n_stored = sum(1 for r in rows if "ALREADY STORED" in r["flags"])
n_dup = sum(1 for r in rows if "DUP" in r["flags"])
committed_cube = sum(r["cube"] for r in rows if "COMMITTED" in r["flags"])
raw_cube = sum(r["cube"] for r in rows)

sites = sorted({r["site"] for r in rows if r["site"] != "—"})
payload = {"rows": rows, "site_summary": site_summary, "sites": sites,
           "kpi": {"tot": tot, "committed": n_committed, "nosite": n_nosite,
                   "stale": n_stale, "stored": n_stored, "dup": n_dup,
                   "committed_cube": round(committed_cube), "raw_cube": round(raw_cube)},
           "today": TODAY.isoformat(), "latest_stored": str(latest)[:10]}

HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Pipeline Audit — __TODAY__</title>
<style>
*{box-sizing:border-box} body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:20px;background:#f6f7f9;color:#1a1a1a;font-size:13px}
h1{font-size:20px;font-weight:600;margin:0 0 2px} .sub{color:#6b7280;font-size:12px;margin-bottom:16px}
.kpis{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:16px}
.kpi{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:10px 14px;min-width:120px}
.kpi .v{font-size:22px;font-weight:600} .kpi .l{color:#6b7280;font-size:11px;text-transform:uppercase;letter-spacing:.03em}
.kpi.warn .v{color:#b45309} .kpi.bad .v{color:#b91c1c} .kpi.good .v{color:#047857}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;align-items:center}
select,input{padding:7px 10px;border:1px solid #d1d5db;border-radius:8px;font-size:13px;background:#fff}
input#q{min-width:240px}
.wrap{background:#fff;border:1px solid #e5e7eb;border-radius:10px;overflow:auto;max-height:70vh}
table{border-collapse:collapse;width:100%;font-size:12px} th,td{padding:7px 10px;text-align:left;border-bottom:1px solid #f0f0f0;white-space:nowrap}
th{position:sticky;top:0;background:#fafafa;cursor:pointer;font-weight:600;border-bottom:1px solid #e5e7eb}
tr:hover{background:#fafbff} td.num{text-align:right;font-variant-numeric:tabular-nums}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:10px;font-weight:600;margin-right:3px}
.b-COMMITTED{background:#d1fae5;color:#065f46} .b-STALE{background:#fee2e2;color:#991b1b}
.b-NOSITE{background:#fef3c7;color:#92400e} .b-ALREADYSTORED{background:#e0e7ff;color:#3730a3}
.b-PIVOT{background:#fae8ff;color:#86198f} .b-DUP{background:#ffedd5;color:#9a3412} .b-ZERO{background:#f3f4f6;color:#6b7280}
.stored{color:#6b7280;font-size:11px} .over{color:#b91c1c;font-weight:600}
h2{font-size:14px;margin:20px 0 8px}
</style></head><body>
<h1>Pipeline audit — SF + JIRA tickets</h1>
<div class="sub">merchant_pipeline as of __TODAY__ · stored inventory as of __STORED__ · flags computed vs today</div>
<div class="kpis" id="kpis"></div>
<div class="controls">
  <input id="q" placeholder="Search company / UserId…">
  <select id="fSite"><option value="">All sites</option></select>
  <select id="fSrc"><option value="">All sources</option></select>
  <select id="fAssign"><option value="">All assignment types</option></select>
  <select id="fFlag">
    <option value="">All rows</option><option value="COMMITTED">Committed only</option>
    <option value="STALE">Stale</option><option value="NO SITE">No site / region-only</option>
    <option value="ALREADY STORED">Already stored (double-count)</option>
    <option value="PIVOT?">Pivot? (stored elsewhere)</option><option value="DUP">Duplicate company</option>
    <option value="ZERO">Zero cube</option>
  </select>
  <span id="count" style="color:#6b7280"></span>
</div>
<div class="wrap"><table id="t"><thead><tr>
<th data-k="company">Company</th><th data-k="uid">UserId</th><th data-k="site">Pipeline site</th>
<th data-k="source">Source</th><th data-k="assign">Assign type</th><th data-k="stage">Stage</th>
<th data-k="cube" class="num">Est. cu ft</th><th data-k="pe" class="num">PE</th>
<th data-k="arrival">Arrival</th><th data-k="days_over" class="num">Days late</th>
<th data-k="stored_at">Stored at (locs)</th><th data-k="flags">Flags</th>
</tr></thead><tbody id="tb"></tbody></table></div>
<h2>Per-site pipeline: committed vs phantom cu ft</h2>
<div class="wrap" style="max-height:none"><table><thead><tr><th>Site</th><th class="num">Rows</th>
<th class="num">Committed cu ft</th><th class="num">Phantom cu ft</th><th class="num">Total</th></tr></thead>
<tbody id="sb"></tbody></table></div>
<script>
const D=__DATA__;
const K=D.kpi;
document.getElementById('kpis').innerHTML=[
 ['tot','Pipeline rows',''],['committed','Committed rows','good'],
 ['committed_cube','Committed cu ft','good'],['raw_cube','Raw cu ft',''],
 ['nosite','No site','warn'],['stale','Stale','bad'],
 ['stored','Already stored','bad'],['dup','Dup-company rows','warn']
].map(([k,l,c])=>`<div class="kpi ${c}"><div class="v">${(K[k]||0).toLocaleString()}</div><div class="l">${l}</div></div>`).join('');
function fill(id,vals){const s=document.getElementById(id);vals.forEach(v=>{const o=document.createElement('option');o.value=v;o.textContent=v;s.appendChild(o)})}
fill('fSite',D.sites);
fill('fSrc',[...new Set(D.rows.map(r=>r.source).filter(Boolean))].sort());
fill('fAssign',[...new Set(D.rows.map(r=>r.assign).filter(Boolean))].sort());
let sortK='cube',sortDir=-1;
function badges(fl){return fl.map(f=>`<span class="badge b-${f.replace(/[ ?]/g,'')}">${f}</span>`).join('')}
function render(){
 const q=document.getElementById('q').value.toLowerCase();
 const fs=document.getElementById('fSite').value,fsr=document.getElementById('fSrc').value,
 fa=document.getElementById('fAssign').value,ff=document.getElementById('fFlag').value;
 let rs=D.rows.filter(r=>{
  if(q&&!(r.company.toLowerCase().includes(q)||String(r.uid||'').includes(q)))return false;
  if(fs&&r.site!==fs)return false; if(fsr&&r.source!==fsr)return false;
  if(fa&&r.assign!==fa)return false; if(ff&&!r.flags.includes(ff))return false; return true;});
 rs.sort((a,b)=>{let x=a[sortK],y=b[sortK];if(x==null)x=-1;if(y==null)y=-1;
  if(typeof x==='string')return sortDir*x.localeCompare(y);return sortDir*(x-y)});
 document.getElementById('count').textContent=rs.length+' rows · '+rs.reduce((s,r)=>s+r.cube,0).toLocaleString()+' cu ft';
 document.getElementById('tb').innerHTML=rs.map(r=>`<tr>
  <td>${r.company}</td><td class="num">${r.uid??''}</td><td>${r.site}</td>
  <td>${r.source}</td><td>${r.assign}</td><td>${r.stage}</td>
  <td class="num">${r.cube.toLocaleString()}</td><td class="num">${r.pe}</td>
  <td>${r.arrival}</td><td class="num ${r.days_over>60?'over':''}">${r.days_over??''}</td>
  <td class="stored">${r.stored_at}</td><td>${badges(r.flags)}</td></tr>`).join('');
}
document.querySelectorAll('th[data-k]').forEach(th=>th.onclick=()=>{const k=th.dataset.k;if(sortK===k)sortDir*=-1;else{sortK=k;sortDir=-1}render()});
['q','fSite','fSrc','fAssign','fFlag'].forEach(id=>document.getElementById(id).oninput=render);
document.getElementById('sb').innerHTML=D.site_summary.map(s=>`<tr><td>${s.site}</td><td class="num">${s.n}</td>
 <td class="num" style="color:#047857">${s.committed.toLocaleString()}</td>
 <td class="num" style="color:#b45309">${s.phantom.toLocaleString()}</td>
 <td class="num">${s.total.toLocaleString()}</td></tr>`).join('');
render();
</script></body></html>"""
HTML = (HTML.replace("__DATA__", json.dumps(payload, separators=(",", ":")))
            .replace("__TODAY__", TODAY.isoformat()).replace("__STORED__", str(latest)[:10]))
OUT.write_text(HTML, encoding="utf-8")
print(f"rows: {tot}  committed: {n_committed} ({committed_cube:,.0f} cu ft)  raw: {raw_cube:,.0f} cu ft")
print(f"flags — no-site: {n_nosite}  stale: {n_stale}  already-stored: {n_stored}  dup-rows: {n_dup}")
print(f"Wrote {OUT}  ({OUT.stat().st_size/1024:.0f} KB)")
