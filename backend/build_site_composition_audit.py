"""Site-composition audit — the authoritative per-site merchant breakdown from the
gastank (merchant_mom), with a multi-site detector to catch the double-counts /
phantom consolidations that a downstream overlay (e.g. the Replit app) can invent.

Pick a site -> every merchant with bucket, Now + monthly PE. A merchant present at
>1 site is flagged (consolidation / double-count candidate) with its full site list.

In:  data/gastank_v2_<latest>_fully_normalized.xlsx (merchant_mom)
Out: data/site_composition_audit_<today>.html (self-contained; filter/search/sort)
"""
import sys, json
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import pandas as pd, numpy as np, warnings; warnings.filterwarnings("ignore")
from pathlib import Path
from datetime import date

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
TODAY = date.today()
src = sorted(DATA.glob("gastank_v2_*_fully_normalized.xlsx"))[-1]
OUT = DATA / f"site_composition_audit_{TODAY.isoformat()}.html"
MONTHS = ["Now","Jul 2026","Aug 2026","Sep 2026","Oct 2026","Nov 2026","Dec 2026","Jan 2027","Feb 2027"]

mm = pd.read_excel(src, sheet_name="merchant_mom")
mm["PE"] = pd.to_numeric(mm["PE"], errors="coerce").fillna(0.0)
# per (site, merchant) monthly PE
piv = mm.pivot_table(index=["SiteName","UserId","CompanyName","bucket"], columns="Month",
                     values="PE", aggfunc="sum", fill_value=0.0).reset_index()
for m in MONTHS:
    if m not in piv.columns: piv[m] = 0.0
piv["peak"] = piv[[m for m in MONTHS if m != "Now"]].max(axis=1)
# a merchant "present" at a site if any month PE > 0
piv["present"] = (piv[MONTHS].abs().sum(axis=1) > 0)

# multi-site: UserId present at >1 site
present = piv[piv["present"]]
sites_per_uid = present.groupby("UserId")["SiteName"].apply(lambda s: sorted(set(s))).to_dict()
nsite_per_uid = {u: len(v) for u, v in sites_per_uid.items()}

rows = []
for _, r in piv.iterrows():
    uid = r["UserId"]; uid = int(uid) if pd.notna(uid) else None
    ns = nsite_per_uid.get(r["UserId"], 1)
    if not r["present"] and ns <= 1:  # drop pure-zero singletons to keep it tight
        continue
    others = [s for s in sites_per_uid.get(r["UserId"], []) if s != r["SiteName"]]
    rows.append({
        "site": r["SiteName"], "uid": uid,
        "company": str(r["CompanyName"]) if pd.notna(r["CompanyName"]) else "(unknown)",
        "bucket": str(r["bucket"]),
        "now": round(float(r["Now"]), 0), "peak": round(float(r["peak"]), 0),
        "traj": [round(float(r[m]), 0) for m in MONTHS],
        "nsite": ns, "others": "; ".join(s.split(" ")[0] for s in others),
        "multi": ns > 1,
    })

# per-site summary
site_sum = {}
for r in rows:
    d = site_sum.setdefault(r["site"], {"now": 0.0, "n": 0, "multi": 0,
                                        "established": 0.0, "new_lite": 0.0,
                                        "pipeline_only": 0.0, "deadwood": 0.0})
    d["now"] += r["now"]; d["n"] += 1
    if r["multi"]: d["multi"] += 1
    if r["bucket"] in d: d[r["bucket"]] += r["now"]
site_summary = sorted([{"site": s, **v} for s, v in site_sum.items()], key=lambda x: -x["now"])
sites = sorted(site_sum.keys())

# multi-site roster (the double-count / consolidation candidates)
multi_roster = []
for uid, sl in sites_per_uid.items():
    if len(sl) < 2: continue
    sub = present[present["UserId"] == uid]
    comp = sub["CompanyName"].iloc[0] if len(sub) else "(unknown)"
    per = {s.split(" ")[0]: round(float(sub[sub["SiteName"] == s]["Now"].sum()), 0) for s in sl}
    multi_roster.append({"uid": int(uid) if pd.notna(uid) else None, "company": str(comp),
                         "nsite": len(sl), "now_total": round(sum(per.values()), 0), "per": per})
multi_roster.sort(key=lambda x: (-x["nsite"], -x["now_total"]))

payload = {"rows": rows, "site_summary": site_summary, "sites": sites, "months": MONTHS,
           "multi_roster": multi_roster[:200], "today": TODAY.isoformat(), "src": src.name,
           "kpi": {"sites": len(sites), "merchant_rows": len(rows),
                   "multi": sum(1 for r in rows if r["multi"]),
                   "multi_uids": len(multi_roster)}}

HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Site composition audit — __TODAY__</title>
<style>
*{box-sizing:border-box} body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:20px;background:#f6f7f9;color:#1a1a1a;font-size:13px}
h1{font-size:20px;font-weight:600;margin:0 0 2px} .sub{color:#6b7280;font-size:12px;margin-bottom:14px}
.kpis{display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap}
.kpi{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:10px 14px;min-width:120px}
.kpi .v{font-size:22px;font-weight:600} .kpi .l{color:#6b7280;font-size:11px;text-transform:uppercase}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;align-items:center}
select,input{padding:7px 10px;border:1px solid #d1d5db;border-radius:8px;font-size:13px;background:#fff}
input#q{min-width:220px} label.chk{display:flex;align-items:center;gap:5px;color:#374151}
.wrap{background:#fff;border:1px solid #e5e7eb;border-radius:10px;overflow:auto;max-height:66vh}
table{border-collapse:collapse;width:100%;font-size:12px} th,td{padding:6px 9px;text-align:left;border-bottom:1px solid #f0f0f0;white-space:nowrap}
th{position:sticky;top:0;background:#fafafa;cursor:pointer;font-weight:600} tr:hover{background:#fafbff}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:10px;font-weight:600}
.b-established{background:#d1fae5;color:#065f46} .b-new_lite{background:#dbeafe;color:#1e40af}
.b-pipeline_only{background:#fef3c7;color:#92400e} .b-deadwood{background:#f3f4f6;color:#6b7280}
.multi{background:#fae8ff;color:#86198f;padding:1px 7px;border-radius:10px;font-size:10px;font-weight:600}
h2{font-size:14px;margin:20px 0 8px}
</style></head><body>
<h1>Site composition audit</h1>
<div class="sub">Authoritative per-site merchant PE from __SRC__ · this is the local truth to check the Replit consolidation view against · __TODAY__</div>
<div class="kpis" id="kpis"></div>
<div class="controls">
  <input id="q" placeholder="Search merchant / UserId…">
  <select id="fSite"><option value="">All sites</option></select>
  <select id="fBucket"><option value="">All buckets</option><option value="established">established</option><option value="new_lite">new_lite</option><option value="pipeline_only">pipeline_only</option><option value="deadwood">deadwood</option></select>
  <label class="chk"><input type="checkbox" id="fMulti"> Multi-site only (double-count / consolidation candidates)</label>
  <span id="count" style="color:#6b7280"></span>
</div>
<div class="wrap"><table id="t"><thead><tr>
<th data-k="site">Site</th><th data-k="company">Merchant</th><th data-k="uid">UserId</th>
<th data-k="bucket">Bucket</th><th data-k="now" class="num">Now PE</th><th data-k="peak" class="num">Peak PE</th>
<th data-k="nsite" class="num">#Sites</th><th data-k="others">Also at</th>
<th>Jul</th><th>Aug</th><th>Sep</th><th>Oct</th><th>Nov</th><th>Dec</th><th>Jan</th><th>Feb</th>
</tr></thead><tbody id="tb"></tbody></table></div>
<h2>Multi-site merchants — consolidation / double-count candidates (Now PE per site)</h2>
<div class="wrap" style="max-height:340px"><table><thead><tr><th>Merchant</th><th class="num">UserId</th><th class="num">#Sites</th><th class="num">Now PE total</th><th>Per site</th></tr></thead><tbody id="mb"></tbody></table></div>
<h2>Per-site totals</h2>
<div class="wrap" style="max-height:340px"><table><thead><tr><th>Site</th><th class="num">Merchants</th><th class="num">Multi-site</th><th class="num">Now PE</th><th class="num">Established</th><th class="num">New_lite</th><th class="num">Pipeline</th><th class="num">Deadwood</th></tr></thead><tbody id="sb"></tbody></table></div>
<script>
const D=__DATA__,K=D.kpi;
document.getElementById('kpis').innerHTML=[['sites','Sites'],['merchant_rows','Merchant-site rows'],['multi','Multi-site rows'],['multi_uids','Multi-site merchants']].map(([k,l])=>`<div class="kpi"><div class="v">${(K[k]||0).toLocaleString()}</div><div class="l">${l}</div></div>`).join('');
D.sites.forEach(s=>{const o=document.createElement('option');o.value=s;o.textContent=s;document.getElementById('fSite').appendChild(o)});
let sortK='now',sortDir=-1;
function render(){
 const q=document.getElementById('q').value.toLowerCase(),fs=document.getElementById('fSite').value,
 fb=document.getElementById('fBucket').value,fm=document.getElementById('fMulti').checked;
 let rs=D.rows.filter(r=>{
  if(q&&!(r.company.toLowerCase().includes(q)||String(r.uid||'').includes(q)))return false;
  if(fs&&r.site!==fs)return false; if(fb&&r.bucket!==fb)return false; if(fm&&!r.multi)return false; return true;});
 rs.sort((a,b)=>{let x=a[sortK],y=b[sortK];if(typeof x==='string')return sortDir*x.localeCompare(y);return sortDir*((x||0)-(y||0))});
 document.getElementById('count').textContent=rs.length+' rows · Now '+rs.reduce((s,r)=>s+r.now,0).toLocaleString()+' PE';
 document.getElementById('tb').innerHTML=rs.map(r=>`<tr><td>${r.site}</td><td>${r.company}${r.multi?' <span class="multi">×'+r.nsite+'</span>':''}</td>
  <td class="num">${r.uid??''}</td><td><span class="badge b-${r.bucket}">${r.bucket}</span></td>
  <td class="num">${r.now.toLocaleString()}</td><td class="num">${r.peak.toLocaleString()}</td>
  <td class="num">${r.nsite}</td><td style="color:#6b7280">${r.others}</td>`+
  r.traj.slice(1).map(v=>`<td class="num" style="color:#9ca3af">${v.toLocaleString()}</td>`).join('')+`</tr>`).join('');
}
document.querySelectorAll('th[data-k]').forEach(th=>th.onclick=()=>{const k=th.dataset.k;if(sortK===k)sortDir*=-1;else{sortK=k;sortDir=-1}render()});
['q','fSite','fBucket'].forEach(id=>document.getElementById(id).oninput=render);
document.getElementById('fMulti').onchange=render;
document.getElementById('mb').innerHTML=D.multi_roster.map(m=>`<tr><td>${m.company}</td><td class="num">${m.uid??''}</td><td class="num">${m.nsite}</td><td class="num">${m.now_total.toLocaleString()}</td><td style="color:#6b7280">${Object.entries(m.per).map(([s,v])=>s+':'+v).join('  ')}</td></tr>`).join('');
document.getElementById('sb').innerHTML=D.site_summary.map(s=>`<tr><td>${s.site}</td><td class="num">${s.n}</td><td class="num" style="color:#86198f">${s.multi}</td><td class="num">${Math.round(s.now).toLocaleString()}</td><td class="num">${Math.round(s.established).toLocaleString()}</td><td class="num">${Math.round(s.new_lite).toLocaleString()}</td><td class="num">${Math.round(s.pipeline_only).toLocaleString()}</td><td class="num">${Math.round(s.deadwood).toLocaleString()}</td></tr>`).join('');
render();
</script></body></html>"""
HTML = (HTML.replace("__DATA__", json.dumps(payload, separators=(",", ":")))
            .replace("__TODAY__", TODAY.isoformat()).replace("__SRC__", src.name))
OUT.write_text(HTML, encoding="utf-8")
print(f"src: {src.name}  sites: {len(sites)}  rows: {len(rows)}  multi-site merchants: {len(multi_roster)}")
mk = [s for s in site_summary if s['site'].startswith('MKE-2')]
if mk: print(f"MKE-2 check: Now PE={mk[0]['now']:,.0f}  merchants={mk[0]['n']}  multi-site={mk[0]['multi']}")
print(f"Wrote {OUT}  ({OUT.stat().st_size/1024:.0f} KB)")
