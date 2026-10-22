"""Site-level NEW-vs-EXISTING growth dashboard + expansion-absorption calculator.

Answers James's headline ask: per site, how much of the projected fill is
EXISTING-merchant growth vs NEW (pipeline + new_lite onboards) vs DORMANT, and
— for an expansion decision like YYZ-1 — how much incremental space the ramp
actually demands and what % of a proposed expansion gets absorbed.

Band mapping (gastank_v2 bucket -> band):
  Existing = established        (incumbent tenants)
  New      = new_lite + pipeline_only  (new onboards + committed SF pipeline)
  Dormant  = deadwood           (frozen, zero-outbound)

PE is a LOCATION-FOOTPRINT measure (sum loc_count x PEConversionFactor), NOT
cube/60 — do not convert to cu ft with a 60 constant (densities vary 28-60+).

In:  data/gastank_v3_<today>_fully_normalized.xlsx (merchant_mom, site_summary)
     data/fallback.xlsx (universe: SB_Sq_ft, CloseOrContractEndDate, WC_B2B_flag)
Out: data/growth_split_dashboard_<today>.html  (self-contained, Chart.js via CDN)
"""
import sys, shutil, json
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
_TODAY = pd.Timestamp.today().date().isoformat()
SRC = DATA / f"gastank_v3_{_TODAY}_fully_normalized.xlsx"
if not SRC.exists():
    cands = sorted(DATA.glob("gastank_v3_*_fully_normalized.xlsx"))
    if not cands:
        raise SystemExit(f"No fully_normalized xlsx in {DATA}")
    SRC = cands[-1]
    print(f"Today's file not found — using {SRC.name}", flush=True)
FB = DATA / "fallback.xlsx"
DST = DATA / f"growth_split_dashboard_{_TODAY}.html"

from backend.gastank_window import month_labels, describe
# Derived from GASTANK_TODAY, not hardcoded — see backend/gastank_window.py.
MONTHS = month_labels()
print(describe(), flush=True)
from backend.pe_factors import PE_FACTOR, pe_factor_for  # single source of truth — do not redeclare
BUCKET_TO_BAND = {"established": "Existing", "new_lite": "New",
                  "pipeline_only": "New", "deadwood": "Dormant"}
BANDS = ["Existing", "New", "Dormant"]


def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)


print(f"Loading {SRC.name}...", flush=True)
xl = _open(SRC)
mm = pd.read_excel(xl, sheet_name="merchant_mom")
ss = pd.read_excel(xl, sheet_name="site_summary")
uni = pd.read_excel(_open(FB), sheet_name="universe")
print(f"  merchant_mom {len(mm):,} · site_summary {len(ss)} · universe {len(uni)}", flush=True)

# Universe enrichment keyed by site code prefix (e.g. 'YYZ-1')
def _code(s):
    return str(s).split(" ")[0].strip().upper()
uni["_code"] = uni["SiteName"].map(_code)
uni_by_code = {}
for _, r in uni.iterrows():
    uni_by_code[r["_code"]] = {
        "sb_sqft": float(r["SB_Sq_ft"]) if pd.notna(r.get("SB_Sq_ft")) else None,
        "total_sqft": float(r["Total_Sq_ft"]) if pd.notna(r.get("Total_Sq_ft")) else None,
        "contract_end": str(r["CloseOrContractEndDate"])[:10] if pd.notna(r.get("CloseOrContractEndDate")) else None,
        "b2b_flag": str(r["WC_B2B_flag"]) if pd.notna(r.get("WC_B2B_flag")) else None,
        "partner": str(r["PartnerName"]) if pd.notna(r.get("PartnerName")) else None,
    }

# Ceiling: TotalLocations x current PE/loc (density at status quo)
#
# SITE-AWARE since 2026-10-22. A "BulkPallet" at ABE-5 is physically a DOUBLE
# pallet (2 PE), not the network's 4 — and ABE-5 holds 4,704 occupied
# BulkPallet locations, so the flat factor doubled its ceiling: 18,874 PE
# against a true 9,466, while the GlidePath export (already site-aware) showed
# 9,466 and a live capacity of 14,776. Same error class as the allocator
# divisor — a NAME treated as a physical quantity.
def _ceiling(row):
    site = row.get("SiteName")
    occ_pe = sum(float(row.get(f"current_{t}", 0) or 0) * pe_factor_for(site, t)
                 for t in PE_FACTOR)
    occ_loc = sum(float(row.get(f"current_{t}", 0) or 0) for t in PE_FACTOR)
    if occ_loc <= 0: return 0.0
    return float(row["TotalLocations"]) * (occ_pe / occ_loc)
ss["PE_Ceiling"] = ss.apply(_ceiling, axis=1)

# ── Per-(site, band, month) PE ──
mm["band"] = mm["bucket"].map(BUCKET_TO_BAND).fillna("Existing")
grp = mm.groupby(["SiteName", "band", "Month"])["PE"].sum().reset_index()

site_records = []
for _, r in ss.iterrows():
    site = r["SiteName"]
    code = _code(site)
    sub = grp[grp["SiteName"] == site]
    if sub.empty: continue
    bands = {}
    for band in BANDS:
        s = sub[sub["band"] == band].set_index("Month")["PE"].reindex(MONTHS, fill_value=0)
        bands[band] = [round(float(x), 0) for x in s.tolist()]
    total = [round(bands["Existing"][i] + bands["New"][i] + bands["Dormant"][i], 0) for i in range(len(MONTHS))]
    peak = max(total[1:]) if len(total) > 1 else total[0]
    peak_idx = total.index(peak)
    ceiling = round(float(r["PE_Ceiling"]), 0) if r["PE_Ceiling"] > 0 else None
    u = uni_by_code.get(code, {})
    # Growth attribution Now -> peak
    now_total = total[0]
    g_existing = round(bands["Existing"][peak_idx] - bands["Existing"][0], 0)
    g_new = round(bands["New"][peak_idx] - bands["New"][0], 0)
    net_growth = round(peak - now_total, 0)
    site_records.append({
        "site": site, "code": code,
        "region": str(r["Region"]) if pd.notna(r["Region"]) else "Unknown",
        "merchants": int(r["merchant_count"]) if pd.notna(r["merchant_count"]) else 0,
        "ceiling": ceiling,
        "now": now_total, "peak": peak, "peak_month": MONTHS[peak_idx],
        "feb27": total[-1],
        "util_now": round(now_total / ceiling * 100, 0) if ceiling else None,
        "util_peak": round(peak / ceiling * 100, 0) if ceiling else None,
        "bands": bands, "total": total,
        "g_existing": g_existing, "g_new": g_new, "net_growth": net_growth,
        "demand_over_ceiling": round(peak - ceiling, 0) if ceiling else None,
        "sb_sqft": u.get("sb_sqft"), "total_sqft": u.get("total_sqft"),
        "contract_end": u.get("contract_end"), "b2b_flag": u.get("b2b_flag"),
        "partner": u.get("partner"),
        "pe_per_sqft": round(now_total / u["sb_sqft"], 4) if u.get("sb_sqft") else None,
    })

site_records.sort(key=lambda x: (x["region"], x["site"]))
regions = sorted({r["region"] for r in site_records})

# Network band totals per month
net_bands = {b: [0.0]*len(MONTHS) for b in BANDS}
for sr in site_records:
    for b in BANDS:
        for i in range(len(MONTHS)):
            net_bands[b][i] += sr["bands"][b][i]
net_bands = {b: [round(x, 0) for x in v] for b, v in net_bands.items()}

PAYLOAD = {
    "months": MONTHS, "bands": BANDS, "sites": site_records,
    "net_bands": net_bands, "regions": regions,
    "generated_at": pd.Timestamp.now().isoformat(timespec="minutes"), "source": SRC.name,
}
data_json = json.dumps(PAYLOAD, separators=(",", ":"))
print(f"  {len(site_records)} sites · payload {len(data_json)/1024:.0f} KB", flush=True)

# Sanity print: YYZ-1
yy = next((s for s in site_records if s["code"] == "YYZ-1"), None)
if yy:
    print(f"  YYZ-1 check: Now {yy['now']:.0f} (Exist {yy['bands']['Existing'][0]:.0f} / New {yy['bands']['New'][0]:.0f} / Dorm {yy['bands']['Dormant'][0]:.0f}) "
          f"peak {yy['peak']:.0f}@{yy['peak_month']} ceiling {yy['ceiling']:.0f} util_now {yy['util_now']:.0f}% "
          f"demand_over {yy['demand_over_ceiling']:.0f} | growth exist {yy['g_existing']:+.0f} new {yy['g_new']:+.0f}", flush=True)

HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Growth Split + Expansion — __TODAY__</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.5.1"></script>
<style>
:root{--bg:#f6f7f9;--card:#fff;--hdr:#1d1d1f;--tx:#1d1d1f;--mut:#6e6e73;--bd:#e3e3e8;
--existing:#4C72B0;--new:#55A868;--dormant:#bbb;--risk:#ffd0d0;--watch:#fff1c2;--good:#d4f4dd;--accent:#0066ff;}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--tx);font-size:13px;line-height:1.5}
.wrap{max-width:1500px;margin:0 auto;padding:14px}
.hdr{background:var(--hdr);color:#fff;padding:16px 22px;border-radius:10px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px}
.hdr h1{font-size:18px}.hdr .meta{font-size:11px;color:rgba(255,255,255,.6);margin-top:2px}
.hdr select{padding:5px 10px;border:1px solid rgba(255,255,255,.2);border-radius:6px;background:rgba(255,255,255,.1);color:#fff;font-size:12px}
.hdr select option{background:#1d1d1f}
.grid2{display:grid;grid-template-columns:1.4fr 1fr;gap:14px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px 18px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
.card h3{font-size:13px;margin-bottom:4px}.card .sub{font-size:11px;color:var(--mut);margin-bottom:10px}
canvas{max-height:300px}
table{width:100%;border-collapse:collapse;font-size:12px}
thead th{text-align:left;padding:7px 8px;border-bottom:2px solid var(--bd);color:var(--mut);font-size:10px;text-transform:uppercase;letter-spacing:.4px;cursor:pointer;white-space:nowrap;position:sticky;top:0;background:var(--card)}
thead th.num{text-align:right}
tbody td{padding:6px 8px;border-bottom:1px solid var(--bd)}
tbody td.num{text-align:right;font-variant-numeric:tabular-nums}
tbody tr:hover{background:#f6f6fb;cursor:pointer}tbody tr.sel{background:#e3f0ff}
.pill{display:inline-block;padding:1px 7px;border-radius:10px;font-weight:600;font-size:11px;min-width:40px;text-align:center}
.pill.r{background:var(--risk);color:#b00020}.pill.w{background:var(--watch);color:#8a6a00}.pill.g{background:var(--good);color:#1a7a3a}
.bar{height:9px;border-radius:3px;display:flex;overflow:hidden;min-width:80px;background:#eee}
.bar i{display:block;height:100%}
.legend{display:flex;gap:14px;font-size:11px;color:var(--mut);margin-top:6px}
.legend span{display:inline-flex;align-items:center;gap:5px}.legend i{width:10px;height:10px;border-radius:2px;display:inline-block}
.calc{background:#f0f6ff;border:1px solid #cfe0ff;border-radius:8px;padding:12px 14px;margin-top:10px}
.calc h4{font-size:12px;margin-bottom:8px}
.calc label{font-size:11px;color:var(--mut);display:block;margin-bottom:3px}
.calc input,.calc select{padding:5px 8px;border:1px solid var(--bd);border-radius:6px;font-size:13px;width:130px}
.calc .row{display:flex;gap:14px;align-items:flex-end;flex-wrap:wrap}
.calc .out{margin-top:10px;font-size:13px;line-height:1.7}
.calc .big{font-size:22px;font-weight:700}
.foot{font-size:11px;color:var(--mut);text-align:center;padding:10px}
.note{font-size:11px;color:var(--mut);font-style:italic;margin-top:8px}
</style></head><body>
<div class="wrap">
 <div class="hdr">
  <div><h1>Site-Level Growth Split — New vs Existing</h1><div class="meta" id="meta"></div></div>
  <div><label style="font-size:11px;color:rgba(255,255,255,.7);margin-right:6px">Region</label>
   <select id="fregion"><option value="all">All</option></select></div>
 </div>

 <div class="grid2">
  <div class="card">
   <h3 id="trajTitle">Network — PE by band (Existing / New / Dormant)</h3>
   <div class="sub" id="trajSub">Stacked PE across the 8-month horizon. New = pipeline + new_lite onboards.</div>
   <canvas id="traj"></canvas>
   <div class="legend">
     <span><i style="background:var(--existing)"></i>Existing (established)</span>
     <span><i style="background:var(--new)"></i>New (pipeline + new_lite)</span>
     <span><i style="background:var(--dormant)"></i>Dormant (deadwood)</span>
   </div>
  </div>
  <div class="card">
   <h3 id="siteHdr">Select a site</h3>
   <div class="sub" id="siteMeta">Click a row in the table to load site detail + expansion calculator.</div>
   <div id="calcWrap"></div>
  </div>
 </div>

 <div class="card">
  <h3>Sites — growth attribution &amp; fullness <span style="font-weight:400;color:var(--mut);font-size:11px">— click a row for detail</span></h3>
  <table id="tbl"><thead><tr>
    <th data-s="site">Site</th><th data-s="region">Region</th>
    <th class="num" data-s="now">Now PE</th>
    <th class="num" data-s="peak">Peak PE</th>
    <th class="num" data-s="ceiling">Ceiling</th>
    <th class="num" data-s="util_peak">Peak Util%</th>
    <th class="num" data-s="g_existing">Δ Existing</th>
    <th class="num" data-s="g_new">Δ New</th>
    <th class="num" data-s="newpct">New % of growth</th>
    <th>Now mix</th>
    <th data-s="contract_end">Contract end</th>
  </tr></thead><tbody id="tb"></tbody></table>
 </div>
 <div class="foot">Source: <span id="src"></span> · Generated <span id="ts"></span> · PE = location footprint (loc×PEfactor), not cube/60</div>
</div>
<script>
const D=__DATA__;
let CH=null, SEL=null, SORT={k:"peak",d:-1};
const $=id=>document.getElementById(id);
function fmt(n){if(n==null||isNaN(n))return"—";n=Math.round(n);return n.toLocaleString()}
function pill(p){if(p==null)return'<span>—</span>';let c=p>=100?'r':p>=85?'w':'g';return`<span class="pill ${c}">${Math.round(p)}%</span>`}
function mixbar(s){const t=Math.max(s.now,1);const e=s.bands.Existing[0]/t*100,n=s.bands.New[0]/t*100,d=s.bands.Dormant[0]/t*100;
 return`<div class="bar" title="Existing ${fmt(s.bands.Existing[0])} / New ${fmt(s.bands.New[0])} / Dormant ${fmt(s.bands.Dormant[0])}"><i style="width:${e}%;background:var(--existing)"></i><i style="width:${n}%;background:var(--new)"></i><i style="width:${d}%;background:var(--dormant)"></i></div>`}
function newpct(s){const g=s.g_existing+s.g_new;if(Math.abs(g)<1)return null;return s.g_new/g*100}

function filtered(){const r=$("fregion").value;return D.sites.filter(s=>r==="all"||s.region===r)}

function drawTraj(){
 const sites=filtered();
 let title,bands;
 if(SEL){title=`${SEL.site} — PE by band`;bands={Existing:SEL.bands.Existing,New:SEL.bands.New,Dormant:SEL.bands.Dormant};}
 else{title=($("fregion").value==="all"?"Network":$("fregion").value)+" — PE by band";
  bands={Existing:Array(D.months.length).fill(0),New:Array(D.months.length).fill(0),Dormant:Array(D.months.length).fill(0)};
  sites.forEach(s=>D.bands.forEach(b=>{for(let i=0;i<D.months.length;i++)bands[b][i]+=s.bands[b][i];}));}
 $("trajTitle").textContent=title;
 const ds=[{label:"Existing",data:bands.Existing,backgroundColor:"rgba(76,114,176,.85)",borderColor:"#4C72B0"},
           {label:"New",data:bands.New,backgroundColor:"rgba(85,168,104,.85)",borderColor:"#55A868"},
           {label:"Dormant",data:bands.Dormant,backgroundColor:"rgba(187,187,187,.7)",borderColor:"#bbb"}];
 if(CH){CH.data.labels=D.months;CH.data.datasets.forEach((d,i)=>{d.data=ds[i].data});CH.update("none");return;}
 CH=new Chart($("traj").getContext("2d"),{type:"line",data:{labels:D.months,datasets:ds.map(d=>({...d,fill:true,tension:.3,pointRadius:2,borderWidth:1.5}))},
  options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{display:false},tooltip:{mode:"index",callbacks:{label:c=>c.dataset.label+": "+fmt(c.parsed.y)}}},
   scales:{y:{stacked:true,beginAtZero:true,ticks:{callback:v=>fmt(v)}},x:{stacked:true,grid:{display:false}}}}});
}

function calc(s){
 if(!s)return`<div class="sub">No site selected.</div>`;
 const demand=s.demand_over_ceiling;
 const cap=s.ceiling?`${fmt(s.ceiling)} PE`:"n/a (no ceiling)";
 let h=`<div style="font-size:12px;line-height:1.8">
  <b>${s.site}</b> · ${s.region}${s.partner?` · partner ${s.partner}`:""}<br>
  Now <b>${fmt(s.now)} PE</b> · Peak <b>${fmt(s.peak)}</b> (${s.peak_month}) · Ceiling ${cap} · Util ${pill(s.util_now)}→${pill(s.util_peak)}<br>
  Growth Now→peak: <b>${fmt(s.net_growth)} PE</b> — <span style="color:var(--existing)">Existing ${s.g_existing>=0?'+':''}${fmt(s.g_existing)}</span> · <span style="color:var(--new)">New ${s.g_new>=0?'+':''}${fmt(s.g_new)}</span>
  ${newpct(s)!=null?` (<b>${Math.round(newpct(s))}% new-driven</b>)`:""}<br>
  ${s.contract_end?`Contract end <b>${s.contract_end}</b> · `:""}${s.sb_sqft?`SB ${fmt(s.sb_sqft)} sqft`:""}${s.total_sqft?` of ${fmt(s.total_sqft)} bldg`:""}<br>
  ${s.b2b_flag?`B2B flag: <i>${s.b2b_flag}</i><br>`:""}
  </div>`;
 if(demand!=null){
  h+=`<div class="calc"><h4>Expansion absorption — how much incremental space is used?</h4>
   <div style="font-size:12px;margin-bottom:8px">Unhoused demand at peak: <b>${demand>0?fmt(demand)+' PE':'0 (within ceiling)'}</b>${s.pe_per_sqft?` ≈ ${demand>0?fmt(demand/s.pe_per_sqft):0} sqft at this site's density (${s.pe_per_sqft} PE/sqft)`:""}</div>
   <div class="row">
    <div><label>Proposed expansion</label><input id="expVal" type="number" min="0" step="50" value="${demand>0?Math.ceil(demand/100)*100:500}"></div>
    <div><label>Unit</label><select id="expUnit"><option value="pe">PE</option><option value="sqft">sq ft</option></select></div>
   </div>
   <div class="out" id="calcOut"></div>
   <div class="note">Demand quoted in PE (location footprint), not cu ft. Horizon ends ${D.months[D.months.length-1]} = contract window; further-2027 need is not modeled.</div>
  </div>`;
 } else { h+=`<div class="note" style="margin-top:10px">No derived ceiling for this site (missing current loc mix) — absorption calc unavailable.</div>`; }
 return h;
}

function runCalc(){
 const s=SEL;if(!s||s.demand_over_ceiling==null)return;
 let v=parseFloat($("expVal").value)||0;const unit=$("expUnit").value;
 let addPE=unit==="sqft"?(s.pe_per_sqft?v*s.pe_per_sqft:0):v;
 const demand=Math.max(s.demand_over_ceiling,0);
 const absorbedPE=Math.min(demand,addPE);
 const pct=addPE>0?absorbedPE/addPE*100:0;
 const newCeil=s.ceiling+addPE;
 const peakUtilAfter=newCeil>0?s.peak/newCeil*100:null;
 const short=demand>addPE?demand-addPE:0;
 $("calcOut").innerHTML=`<span class="big">${Math.round(pct)}%</span> of the proposed ${fmt(addPE)} PE expansion is absorbed by the ${s.peak_month} peak.<br>
  Post-expansion ceiling ${fmt(newCeil)} PE → peak util ${pill(peakUtilAfter)}.<br>
  ${short>0?`<b style="color:#b00020">Still ${fmt(short)} PE short</b> — expansion undersized for the modeled peak.`:`Expansion covers the modeled peak with ${fmt(addPE-demand)} PE headroom.`}`;
}

function drawTable(){
 const rows=filtered().slice().sort((a,b)=>{let k=SORT.k;
  if(k==="newpct"){let av=newpct(a)??-1e9,bv=newpct(b)??-1e9;return SORT.d*(av-bv);}
  let av=a[k],bv=b[k];if(av==null)av=-1e9;if(bv==null)bv=-1e9;
  if(typeof av==="string")return SORT.d*av.localeCompare(bv);return SORT.d*(av-bv);});
 $("tb").innerHTML=rows.map(s=>{const np=newpct(s);
  return `<tr data-code="${s.code}" class="${SEL&&SEL.code===s.code?'sel':''}">
   <td>${s.site}</td><td>${s.region}</td>
   <td class="num">${fmt(s.now)}</td><td class="num">${fmt(s.peak)}</td>
   <td class="num">${fmt(s.ceiling)}</td><td class="num">${pill(s.util_peak)}</td>
   <td class="num" style="color:${s.g_existing>=0?'#1a7a3a':'#b00020'}">${s.g_existing>=0?'+':''}${fmt(s.g_existing)}</td>
   <td class="num" style="color:${s.g_new>=0?'#1a7a3a':'#b00020'}">${s.g_new>=0?'+':''}${fmt(s.g_new)}</td>
   <td class="num">${np!=null?Math.round(np)+'%':'—'}</td>
   <td>${mixbar(s)}</td>
   <td>${s.contract_end||'—'}</td>
  </tr>`;}).join("");
 $("tb").querySelectorAll("tr").forEach(tr=>tr.addEventListener("click",()=>{
   SEL=D.sites.find(x=>x.code===tr.dataset.code);
   $("siteHdr").textContent=SEL.site;$("siteMeta").textContent="";
   $("calcWrap").innerHTML=calc(SEL);
   const ev=$("expVal"),eu=$("expUnit");if(ev){ev.addEventListener("input",runCalc);eu.addEventListener("change",runCalc);runCalc();}
   drawTable();drawTraj();
 }));
}

function init(){
 $("meta").textContent=`${D.sites.length} sites · ${D.months.length} months · bands: Existing / New / Dormant`;
 $("src").textContent=D.source;$("ts").textContent=D.generated_at;
 const rs=$("fregion");D.regions.forEach(r=>{const o=document.createElement("option");o.value=r;o.textContent=r;rs.appendChild(o);});
 rs.addEventListener("change",()=>{SEL=null;$("siteHdr").textContent="Select a site";$("calcWrap").innerHTML="";drawTraj();drawTable();});
 document.querySelectorAll("#tbl thead th[data-s]").forEach(th=>th.addEventListener("click",()=>{
   const k=th.dataset.s;if(SORT.k===k)SORT.d*=-1;else{SORT.k=k;SORT.d=-1;}drawTable();}));
 drawTraj();drawTable();
}
init();
</script></body></html>"""

HTML = HTML.replace("__DATA__", data_json).replace("__TODAY__", _TODAY)
print(f"Writing {DST.name}...", flush=True)
DST.write_text(HTML, encoding="utf-8")
print(f"Done: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)
