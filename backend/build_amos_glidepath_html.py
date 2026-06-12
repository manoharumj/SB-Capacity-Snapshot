"""One-off: build an interactive HTML dashboard from gastank_v2_<date>_amos_normalized.xlsx.

Renders the GlidePath Pivot heat-banded table (projected PE + utilization %) and a
site-selectable Top-10-merchants-by-PE bar chart. Self-contained (Chart.js via CDN).

Usage: python -m backend.build_amos_glidepath_html
"""
import json
import os
import collections
import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "data", "gastank_v2_2026-06-09_fully_normalized.xlsx")
OUT = os.path.join(ROOT, "data", "gastank_v2_2026-06-09_fully_normalized_glidepath.html")

MONTHS = ["Now", "Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026",
          "Nov 2026", "Dec 2026", "Jan 2027", "Feb 2027"]


def _open_shared(path):
    """Read even if Excel holds an exclusive lock (copy via FileShare.ReadWrite)."""
    import subprocess
    import tempfile
    try:
        return openpyxl.load_workbook(path, read_only=True, data_only=True)
    except PermissionError:
        tmp = os.path.join(tempfile.gettempdir(), "amos_glide_src.xlsx")
        ps = (
            "$fs=[System.IO.File]::Open('{src}','Open','Read','ReadWrite');"
            "$o=[System.IO.File]::Create('{dst}');$fs.CopyTo($o);$o.Close();$fs.Close()"
        ).format(src=path.replace("'", "''"), dst=tmp.replace("'", "''"))
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(
                "Could not read '%s' — it's open in Excel with an exclusive lock. "
                "Close the workbook in Excel and rerun." % os.path.basename(path))
        return openpyxl.load_workbook(tmp, read_only=True, data_only=True)


def extract():
    wb = _open_shared(SRC)
    midx = {m: i for i, m in enumerate(MONTHS)}

    # Total PE capacity per site comes from the GlidePath Pivot sheet (physical
    # capacity, unaffected by projection normalization). The monthly PE values on
    # that sheet can be STALE, so we recompute them from merchant_mom below.
    cap = {}   # site -> (region, total_pe)
    for r in list(wb["GlidePath Pivot"].iter_rows(values_only=True))[3:]:
        if r[1]:
            cap[r[1]] = (r[0], r[12] if isinstance(r[12], (int, float)) else None)

    # Per-site, per-merchant PE by month (full trajectory) — source of truth.
    it = wb["merchant_mom"].iter_rows(values_only=True)
    next(it)
    # site_pe sums ALL rows (incl. null-CompanyName) so the site total reconciles
    # to the pivot; traj keeps only named merchants for the top-N lists.
    site_pe = collections.defaultdict(lambda: [0.0] * len(MONTHS))
    traj = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0] * len(MONTHS)))
    site_region = {}
    for r in it:
        region, site, name, month, pe = r[0], r[2], r[4], r[6], r[11]
        if site and month in midx and isinstance(pe, (int, float)):
            site_pe[site][midx[month]] += pe
            if region and site not in site_region:
                site_region[site] = region
            if name:
                traj[site][name][midx[month]] = round(pe, 1)

    # Site-level GlidePath table = sum of all merchant PE per (site, month).
    sites = []
    for s, pe in site_pe.items():
        region = cap.get(s, (None, None))[0] or site_region.get(s)
        total_pe = cap.get(s, (None, None))[1]
        util = [round(pe[i] / total_pe, 4) if total_pe else None for i in range(len(MONTHS))]
        sites.append({
            "region": region, "site": s,
            "pe": [round(v) for v in pe],
            "total_pe": round(total_pe) if total_pe else None,
            "free": round(total_pe - pe[0]) if total_pe else None,
            "util": util,
        })
    sites.sort(key=lambda x: (x["region"] or "", x["site"]))

    # All named merchants per site (sorted by current PE desc) — powers both the
    # Top-10 display and the what-if "move merchant between FCs" tool.
    allm = {}
    for s, merchants in traj.items():
        nowsort = sorted(merchants.items(), key=lambda kv: -kv[1][0])
        allm[s] = [{"name": n, "pe": [round(v, 1) for v in arr]}
                   for n, arr in nowsort if max(arr) > 0]

    return {"months": MONTHS, "sites": sites, "allm": allm,
            "snapshot": "2026-06-07", "generated": "2026-06-09"}


HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>AMOS Normalized GlidePath</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
  :root{--ink:#1d2530;--muted:#6b7785;--line:#e3e8ee;--bg:#f5f7fa;--card:#fff;}
  *{box-sizing:border-box}
  body{margin:0;font-family:'Segoe UI',Roboto,Arial,sans-serif;color:var(--ink);background:var(--bg);font-size:13px}
  header{background:#101826;color:#fff;padding:16px 24px}
  header h1{margin:0;font-size:19px;font-weight:600}
  header .sub{color:#9fb0c3;font-size:12px;margin-top:3px}
  .wrap{padding:20px 24px;max-width:1750px;margin:0 auto}
  .card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:16px 18px;margin-bottom:22px;box-shadow:0 1px 2px rgba(16,24,38,.04)}
  .card h2{margin:0 0 4px;font-size:15px}
  .card .note{color:var(--muted);font-size:12px;margin-bottom:12px}
  .controls{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
  select{padding:6px 10px;border:1px solid var(--line);border-radius:6px;font-size:13px;background:#fff;color:var(--ink)}
  label{font-weight:600;font-size:12px;color:var(--muted)}
  .tblscroll{overflow-x:auto;max-height:640px}
  table{border-collapse:collapse;width:100%;font-size:12px}
  th,td{padding:5px 8px;text-align:right;white-space:nowrap;border-bottom:1px solid #f0f2f5}
  th{position:sticky;top:0;background:#101826;color:#fff;font-weight:600;font-size:11px;text-align:right;z-index:2}
  th.l,td.l{text-align:left}
  td.region{color:var(--muted)}
  td.site{font-weight:600;text-align:left}
  tbody tr:hover td{filter:brightness(.96)}
  .sep{border-left:2px solid #c9d2dc}
  .legend{display:flex;gap:14px;flex-wrap:wrap;font-size:11px;color:var(--muted);margin-top:10px;align-items:center}
  .sw{display:inline-block;width:13px;height:13px;border-radius:3px;margin-right:5px;vertical-align:-2px}
  .grid2{display:grid;grid-template-columns:1.05fr .95fr;gap:22px}
  @media(max-width:1100px){.grid2{grid-template-columns:1fr}}
  .chartbox{position:relative;height:440px}
  .btn{padding:6px 14px;border:0;border-radius:6px;background:#2f6fb0;color:#fff;font-size:13px;font-weight:600;cursor:pointer}
  .btn:hover{background:#27598f}
  .btn.ghost{background:#eef1f5;color:#1d2530}
  .btn.ghost:hover{background:#e1e6ec}
  .moves{list-style:none;padding:0;margin:10px 0 0}
  .moves li{display:flex;align-items:center;gap:10px;padding:7px 10px;border:1px solid var(--line);border-radius:6px;margin-bottom:6px;font-size:12px;background:#fbfcfe}
  .moves .x{cursor:pointer;color:#b3261e;font-weight:700;margin-left:auto}
  .moves .arrow{color:var(--muted)}
  .changed td{box-shadow:inset 3px 0 0 #2f6fb0}
  .delta-up{color:#b3261e;font-weight:600}
  .delta-dn{color:#1a7f37;font-weight:600}
</style>
</head>
<body>
<header>
  <h1>Fully-Normalized GlidePath &mdash; 8-Month Capacity Outlook</h1>
  <div class="sub">gastank_v2_2026-06-09_fully_normalized &middot; snapshot __SNAP__ &middot; PE = pallet equivalents (60 cu ft) &middot; Util % = projected PE / Total PE capacity</div>
</header>
<div class="wrap">

  <div class="card">
    <h2>Move Merchants Between FCs &mdash; What-If</h2>
    <div class="note">Reassign a merchant from one FC to another; the GlidePath table below updates live. Volumetric move &mdash; the merchant carries its full monthly PE to the destination (assumes the same cube footprint at the new site).</div>
    <div class="controls">
      <label>From FC</label><select id="mvFrom"></select>
      <label>Merchant</label><select id="mvMerchant"></select>
      <label>To FC</label><select id="mvTo"></select>
      <button class="btn" id="mvAdd">Add move</button>
      <button class="btn ghost" id="mvReset">Reset all</button>
    </div>
    <div id="mvStatus" class="note" style="margin:0"></div>
    <ul class="moves" id="mvList"></ul>
  </div>

  <div class="card">
    <h2>Site GlidePath &mdash; Projected Pallet Equivalents &amp; Utilization</h2>
    <div class="note">Left block: projected occupied PE by month. Right block: utilization % vs Total PE capacity (heat-banded). Click any column header to sort. Rows changed by a what-if move are flagged with a blue edge.</div>
    <div class="controls">
      <label>Region</label>
      <select id="regionFilter"><option value="">All regions</option></select>
    </div>
    <div class="tblscroll"><table id="glide"><thead></thead><tbody></tbody></table></div>
    <div class="legend">
      <span><span class="sw" style="background:#f8696b"></span>&ge;100% over capacity</span>
      <span><span class="sw" style="background:#ffb3a7"></span>85&ndash;100% at risk</span>
      <span><span class="sw" style="background:#ffd6a0"></span>75&ndash;85% watch</span>
      <span><span class="sw" style="background:#fff0b8"></span>60&ndash;75% on track</span>
      <span><span class="sw" style="background:#dff0d8"></span>&lt;60% headroom</span>
    </div>
  </div>
  <div class="card">
    <h2>Top 10 Merchants by Site</h2>
    <div class="note">Current occupancy (Now) in pallet equivalents. Pick a site to see its 10 largest tenants.</div>
    <div class="controls"><label>Site</label><select id="siteSelect"></select></div>
    <div class="chartbox" style="height:380px"><canvas id="merchantChart"></canvas></div>
    <div class="note" style="margin-top:14px;margin-bottom:6px">Month-over-month PE position per merchant (&#9650; rising / &#9660; falling vs prior month):</div>
    <div class="tblscroll"><table id="merchantTable"><thead></thead><tbody></tbody></table></div>
  </div>
</div>
<script>
const DATA = __DATA__;
const months = DATA.months;
function utilColor(u){if(u==null)return '';if(u>=1.00)return '#f8696b';if(u>=0.85)return '#ffb3a7';if(u>=0.75)return '#ffd6a0';if(u>=0.60)return '#fff0b8';return '#dff0d8';}
function fmt(n){return n==null?'':n.toLocaleString(undefined,{maximumFractionDigits:0});}
function pct(u){return u==null?'':(u*100).toFixed(1)+'%';}
let sortKey=null,sortDir=-1;
function buildHead(){
  const thead=document.querySelector('#glide thead');
  let h='<tr><th class="l" data-k="region">Region</th><th class="l" data-k="site">Site</th>';
  months.forEach((m,i)=>{h+='<th data-k="pe'+i+'">'+m+'</th>';});
  h+='<th class="sep" data-k="total_pe">Total PE</th><th data-k="free">Free</th>';
  months.forEach((m,i)=>{h+='<th class="'+(i===0?'sep':'')+'" data-k="util'+i+'">'+m+' %</th>';});
  h+='</tr>';thead.innerHTML=h;
  thead.querySelectorAll('th').forEach(th=>{th.style.cursor='pointer';th.onclick=()=>{const k=th.dataset.k;if(sortKey===k){sortDir*=-1;}else{sortKey=k;sortDir=-1;}renderTable();};});
}
function getVal(s,k){if(k==='region')return s.region;if(k==='site')return s.site;if(k==='total_pe')return s.total_pe;if(k==='free')return s.free;if(k.startsWith('pe'))return s.pe[+k.slice(2)];if(k.startsWith('util'))return s.util[+k.slice(4)];}

// Apply active what-if moves to a clone of the base sites, recomputing util/free.
function effectiveSites(){
  const bySite={};
  DATA.sites.forEach(s=>{bySite[s.site]=Object.assign({},s,{pe:s.pe.slice()});});
  MOVES.forEach(mv=>{
    const f=bySite[mv.from], t=bySite[mv.to];
    for(let i=0;i<months.length;i++){if(f)f.pe[i]-=mv.pe[i];if(t)t.pe[i]+=mv.pe[i];}
  });
  Object.values(bySite).forEach(s=>{
    if(s.total_pe){s.util=s.pe.map(v=>v/s.total_pe);s.free=s.total_pe-s.pe[0];}
  });
  return bySite;
}
function affectedSites(){const set=new Set();MOVES.forEach(mv=>{set.add(mv.from);set.add(mv.to);});return set;}

function renderTable(){
  const reg=document.getElementById('regionFilter').value;
  const eff=effectiveSites();const aff=affectedSites();
  let rows=Object.values(eff).filter(s=>!reg||s.region===reg);
  if(sortKey){rows=rows.slice().sort((a,b)=>{let x=getVal(a,sortKey),y=getVal(b,sortKey);if(typeof x==='string'){return sortDir*x.localeCompare(y);}x=x==null?-Infinity:x;y=y==null?-Infinity:y;return sortDir*(x-y);});}
  else{rows.sort((a,b)=>(a.region||'').localeCompare(b.region||'')||a.site.localeCompare(b.site));}
  let html='';
  rows.forEach(s=>{
    const ch=aff.has(s.site)?' changed':'';
    html+='<tr class="'+ch.trim()+'"><td class="l region">'+s.region+'</td><td class="site">'+s.site+'</td>';
    s.pe.forEach(v=>{html+='<td>'+fmt(v)+'</td>';});
    html+='<td class="sep">'+fmt(s.total_pe)+'</td><td>'+fmt(s.free)+'</td>';
    s.util.forEach((u,i)=>{html+='<td class="'+(i===0?'sep':'')+'" style="background:'+utilColor(u)+'">'+pct(u)+'</td>';});
    html+='</tr>';
  });
  document.querySelector('#glide tbody').innerHTML=html;
}
const MOVES=[];
const regions=[...new Set(DATA.sites.map(s=>s.region))].sort();
const rf=document.getElementById('regionFilter');
regions.forEach(r=>{const o=document.createElement('option');o.value=r;o.textContent=r;rf.appendChild(o);});
rf.onchange=renderTable;buildHead();

// ---- What-if: move merchants between FCs ----
const siteNames=DATA.sites.map(s=>s.site).sort();
const mvFrom=document.getElementById('mvFrom'),mvMerchant=document.getElementById('mvMerchant'),mvTo=document.getElementById('mvTo');
function fillSites(selEl,withBlank){selEl.innerHTML=(withBlank?'<option value="">— select —</option>':'')+siteNames.map(s=>'<option value="'+s+'">'+s+'</option>').join('');}
fillSites(mvFrom);fillSites(mvTo);
function fillMerchants(){
  const site=mvFrom.value;const list=DATA.allm[site]||[];
  mvMerchant.innerHTML=list.map((m,i)=>'<option value="'+i+'">'+m.name+' (PE now '+m.pe[0].toLocaleString(undefined,{maximumFractionDigits:0})+')</option>').join('');
}
mvFrom.onchange=fillMerchants;fillMerchants();
document.getElementById('mvAdd').onclick=()=>{
  const from=mvFrom.value,to=mvTo.value,idx=+mvMerchant.value;
  if(from===to){alert('Pick two different FCs.');return;}
  const m=(DATA.allm[from]||[])[idx];if(!m)return;
  MOVES.push({merchant:m.name,from,to,pe:m.pe.slice()});
  renderMoves();renderTable();
};
document.getElementById('mvReset').onclick=()=>{MOVES.length=0;renderMoves();renderTable();};
function renderMoves(){
  const ul=document.getElementById('mvList');
  ul.innerHTML=MOVES.map((mv,i)=>'<li><b>'+mv.merchant+'</b> <span class="arrow">'+mv.from+' &rarr; '+mv.to+'</span> <span>('+mv.pe[0].toLocaleString(undefined,{maximumFractionDigits:0})+' PE now)</span><span class="x" data-i="'+i+'">&times; remove</span></li>').join('');
  ul.querySelectorAll('.x').forEach(x=>{x.onclick=()=>{MOVES.splice(+x.dataset.i,1);renderMoves();renderTable();};});
  document.getElementById('mvStatus').textContent=MOVES.length?(MOVES.length+' move'+(MOVES.length>1?'s':'')+' applied — affected FCs flagged below.'):'';
}
renderTable();

const sel=document.getElementById('siteSelect');
siteNames.forEach(s=>{const o=document.createElement('option');o.value=s;o.textContent=s;sel.appendChild(o);});
let chart=null;
function renderMerchant(){
  const site=sel.value;const list=(DATA.allm[site]||[]).slice(0,10);
  const labels=list.map(x=>x.name);const vals=list.map(x=>x.pe[0]);
  const total=vals.reduce((a,b)=>a+b,0)||1;
  const ctx=document.getElementById('merchantChart');
  if(chart)chart.destroy();
  chart=new Chart(ctx,{type:'bar',data:{labels,datasets:[{label:'PE (Now)',data:vals,backgroundColor:'#2f6fb0',borderRadius:3}]},
    options:{indexAxis:'y',responsive:true,maintainAspectRatio:false,
      plugins:{legend:{display:false},title:{display:true,text:site+' — Top 10 merchants by PE (Now)'}},
      scales:{x:{title:{display:true,text:'Pallet Equivalents'}}}}});
  // month-over-month table: one column per projected month
  let head='<tr><th class="l">#</th><th class="l">Merchant</th>';
  months.forEach(m=>{head+='<th>'+m+'</th>';});head+='<th>Share</th></tr>';
  document.querySelector('#merchantTable thead').innerHTML=head;
  document.querySelector('#merchantTable tbody').innerHTML=list.map((x,i)=>{
    const cells=x.pe.map((v,j)=>{
      const arrow=j>0?(v>x.pe[j-1]*1.001?' \\u25b2':(v<x.pe[j-1]*0.999?' \\u25bc':'')):'';
      const col=arrow.includes('\\u25b2')?'#1a7f37':(arrow.includes('\\u25bc')?'#b3261e':'inherit');
      return '<td style="color:'+col+'">'+v.toLocaleString(undefined,{maximumFractionDigits:0})+arrow+'</td>';
    }).join('');
    return '<tr><td class="l">'+(i+1)+'</td><td class="l" style="font-weight:600">'+x.name+'</td>'+cells+'<td>'+(x.pe[0]/total*100).toFixed(1)+'%</td></tr>';
  }).join('');
}
sel.onchange=renderMerchant;renderMerchant();
</script>
</body>
</html>"""


def main():
    d = extract()
    html = HTML.replace("__SNAP__", d["snapshot"]).replace("__DATA__", json.dumps(d))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print("wrote", OUT, len(html), "bytes;", len(d["sites"]), "sites")


if __name__ == "__main__":
    main()
