"""Floor audit — who the recent-baseline inventory floor is holding flat, and by
how much, with a spotlight on HIGH-OUTBOUND merchants (fast shippers we've put a
ceiling on despite the demand signal).

A merchant is flagged when the organic gastank model wanted to draw them BELOW
today's stored cube and INVENTORY_FLOOR_AT_CURRENT held them flat (floor_applied
in the export sheet). The high-outbound ones are the ones most worth a manual
look — the floor is asserting they'll refill even though they're shipping fast.

In:  data/gastank_v2.xlsx (export sheet — carries the floor_* flag columns)
Out: data/floor_audit_<today>.html  (self-contained; filter/search/sort)
"""
import sys, json
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import pandas as pd, numpy as np, warnings; warnings.filterwarnings("ignore")
from pathlib import Path
from datetime import date

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
TODAY = date.today()
SRC = DATA / "gastank_v2.xlsx"
OUT = DATA / f"floor_audit_{TODAY.isoformat()}.html"
MIN_CUFT = 1.0            # ignore near-empty merchants (rounding dust)
HIGH_TURNS = 0.5          # ships >= 50% of on-hand per month => "high outbound"

df = pd.read_excel(SRC, sheet_name="export", engine="openpyxl")
if "floor_applied" not in df.columns:
    sys.exit("export sheet has no floor_applied column — rebuild gastank_v2 with the flag change first.")

def f(v, d=0.0):
    try:
        x = float(v);  return x if x == x else d
    except (TypeError, ValueError):
        return d

# PE per location type — MIRRORS network_planner.PE_FACTORS (the glide-path /
# normalized-file method): PE = Σ(location_count × factor). These are the
# RECIPROCALS of dim_packagetype.PEConversionFactor (which is locations-per-PE:
# Bin=36, Shelf=10.5), with hardcoded overrides for the zero-factor types
# (TallPallet=2, BulkPallet=4). Multiplying by the raw PEConversionFactor
# instead inflates PE ~300× (Bin 36 vs the correct 1/36) — the earlier bug.
PE_FACTORS = {
    "N/A": 0.0, "Bin": 1/36.0, "Pallette": 1.0, "Shelf": 1/10.5,
    "HalfPallet": 0.5, "DoublePallet": 2.0, "RingBin": 1/36.0,
    "ShoeShelf": 1/10.5, "TallPallet": 2.0, "BulkPallet": 4.0,
    "DrawerBinS": 1/36.0, "DrawerBinL": 1/36.0,
}
def pe_now(r):
    return sum(f(r.get("current_" + t)) * fac for t, fac in PE_FACTORS.items())

rows = []
for _, r in df.iterrows():
    if not bool(r.get("floor_applied")):
        continue
    now_cube = f(r.get("VolumeStored"))
    if now_cube <= MIN_CUFT:
        continue
    out_mo = f(r.get("trailing_out_cuft_mo"))
    turns = out_mo / now_cube if now_cube > 0 else 0.0
    rows.append({
        "region": str(r.get("Region") or "—"),
        "site": str(r.get("SiteName") or "—"),
        "code": str(r.get("Code") or ""),
        "uid": int(r["UserId"]) if pd.notna(r.get("UserId")) else None,
        "company": str(r.get("CompanyName")) if pd.notna(r.get("CompanyName")) else "(unknown)",
        "bucket": str(r.get("bucket") or ""),
        "now_pe": round(pe_now(r), 0),
        "now_cube": round(now_cube, 0),
        "out_mo": round(out_mo, 0),                       # trailing outbound, cuft/mo
        "turns": round(turns, 2),                         # outbound / on-hand per month
        "months": int(f(r.get("floor_months"))),          # # of 12 months clamped
        "lift_end": round(f(r.get("floor_lift_end_cuft")), 0),   # cube propped at horizon end
        "lift_max": round(f(r.get("floor_lift_max_cuft")), 0),   # peak cube propped
        "high": turns >= HIGH_TURNS,
    })

# sort default: high-outbound first, then by outbound magnitude
rows.sort(key=lambda x: (not x["high"], -x["out_mo"]))

net_now_cube = f(df["VolumeStored"].sum())
tot_lift_end = sum(r["lift_end"] for r in rows)
regions = sorted({r["region"] for r in rows})
kpi = {
    "flagged": len(rows),
    "high": sum(1 for r in rows if r["high"]),
    "lift_end": round(tot_lift_end, 0),
    "lift_pct": round(tot_lift_end / net_now_cube * 100, 2) if net_now_cube else 0.0,
}
# per-region rollup
reg = {}
for r in rows:
    d = reg.setdefault(r["region"], {"n": 0, "high": 0, "lift": 0.0})
    d["n"] += 1;  d["high"] += int(r["high"]);  d["lift"] += r["lift_end"]
reg_summary = sorted([{"region": k, **v} for k, v in reg.items()], key=lambda x: -x["lift"])

payload = {"rows": rows, "regions": regions, "reg_summary": reg_summary,
           "today": TODAY.isoformat(), "src": SRC.name, "kpi": kpi, "high_turns": HIGH_TURNS}

HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Floor audit — __TODAY__</title>
<style>
*{box-sizing:border-box} body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:20px;background:#f6f7f9;color:#1a1a1a;font-size:13px}
h1{font-size:20px;font-weight:600;margin:0 0 2px} .sub{color:#6b7280;font-size:12px;margin-bottom:14px;max-width:900px}
.kpis{display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap}
.kpi{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:10px 14px;min-width:130px}
.kpi .v{font-size:22px;font-weight:600} .kpi .l{color:#6b7280;font-size:11px;text-transform:uppercase}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px;align-items:center}
select,input{padding:7px 10px;border:1px solid #d1d5db;border-radius:8px;font-size:13px;background:#fff}
input#q{min-width:220px} label.chk{display:flex;align-items:center;gap:5px;color:#374151}
.wrap{background:#fff;border:1px solid #e5e7eb;border-radius:10px;overflow:auto;max-height:70vh}
table{border-collapse:collapse;width:100%;font-size:12px} th,td{padding:6px 9px;text-align:left;border-bottom:1px solid #f0f0f0;white-space:nowrap}
th{position:sticky;top:0;background:#fafafa;cursor:pointer;font-weight:600} tr:hover{background:#fafbff}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:10px;font-weight:600}
.b-established{background:#d1fae5;color:#065f46} .b-new_lite{background:#dbeafe;color:#1e40af}
.b-deadwood{background:#f3f4f6;color:#6b7280} .b-pipeline_only{background:#fef3c7;color:#92400e}
.hi{background:#fee2e2;color:#991b1b;padding:1px 7px;border-radius:10px;font-size:10px;font-weight:700}
h2{font-size:14px;margin:20px 0 8px}
tr.hirow td{background:#fff7f7}
</style></head><body>
<h1>Floor audit — merchants held flat by the inventory floor</h1>
<div class="sub">These merchants' organic projection wanted to draw them <b>below today's stored cube</b>; the recent-baseline floor (<code>INVENTORY_FLOOR_AT_CURRENT</code>) held them flat instead. <b>HIGH OUTBOUND</b> = ships ≥ __HIGHTURNS__× of its on-hand cube per month (fast shipper we've put a ceiling on — worth a manual sanity check vs a real wind-down). Source: __SRC__ · __TODAY__</div>
<div class="kpis" id="kpis"></div>
<div class="controls">
  <input id="q" placeholder="Search merchant / UserId…">
  <select id="fRegion"><option value="">All regions</option></select>
  <select id="fBucket"><option value="">All buckets</option><option value="established">established</option><option value="new_lite">new_lite</option><option value="deadwood">deadwood</option></select>
  <label class="chk"><input type="checkbox" id="fHigh"> High-outbound only</label>
  <span id="count" style="color:#6b7280"></span>
</div>
<div class="wrap"><table id="t"><thead><tr>
<th data-k="region">Region</th><th data-k="site">Site</th><th data-k="company">Merchant</th><th data-k="uid">UserId</th>
<th data-k="bucket">Bucket</th><th data-k="now_pe" class="num">Now PE</th><th data-k="now_cube" class="num">Now cuft</th>
<th data-k="out_mo" class="num">Out cuft/mo</th><th data-k="turns" class="num">Turns/mo</th>
<th data-k="months" class="num">Floor mo</th><th data-k="lift_end" class="num">Lift @end cuft</th><th data-k="lift_max" class="num">Lift peak cuft</th>
</tr></thead><tbody id="tb"></tbody></table></div>
<h2>Per-region rollup</h2>
<div class="wrap" style="max-height:300px"><table><thead><tr><th>Region</th><th class="num">Floored merchants</th><th class="num">High-outbound</th><th class="num">Cube propped @end</th></tr></thead><tbody id="rb"></tbody></table></div>
<script>
const D=__DATA__,K=D.kpi;
document.getElementById('kpis').innerHTML=[
 ['flagged','Floored merchants'],['high','High-outbound (ceilinged fast shippers)'],
 ['lift_end','Cube propped @ horizon (cuft)'],['lift_pct','…as % of network']
].map(([k,l])=>`<div class="kpi"><div class="v">${(K[k]||0).toLocaleString()}${k==='lift_pct'?'%':''}</div><div class="l">${l}</div></div>`).join('');
D.regions.forEach(s=>{const o=document.createElement('option');o.value=s;o.textContent=s;document.getElementById('fRegion').appendChild(o)});
let sortK='out_mo',sortDir=-1;
function render(){
 const q=document.getElementById('q').value.toLowerCase(),fr=document.getElementById('fRegion').value,
 fb=document.getElementById('fBucket').value,fh=document.getElementById('fHigh').checked;
 let rs=D.rows.filter(r=>{
  if(q&&!(r.company.toLowerCase().includes(q)||String(r.uid||'').includes(q)))return false;
  if(fr&&r.region!==fr)return false; if(fb&&r.bucket!==fb)return false; if(fh&&!r.high)return false; return true;});
 rs.sort((a,b)=>{let x=a[sortK],y=b[sortK];if(typeof x==='string')return sortDir*x.localeCompare(y);return sortDir*((x||0)-(y||0))});
 document.getElementById('count').textContent=rs.length+' merchants · '+rs.reduce((s,r)=>s+r.lift_end,0).toLocaleString()+' cuft propped';
 document.getElementById('tb').innerHTML=rs.map(r=>`<tr class="${r.high?'hirow':''}"><td>${r.region}</td><td>${r.site}</td>
  <td>${r.company}${r.high?' <span class="hi">HIGH OUT</span>':''}</td>
  <td class="num">${r.uid??''}</td><td><span class="badge b-${r.bucket}">${r.bucket}</span></td>
  <td class="num">${r.now_pe.toLocaleString()}</td><td class="num">${r.now_cube.toLocaleString()}</td>
  <td class="num">${r.out_mo.toLocaleString()}</td><td class="num" style="${r.high?'color:#991b1b;font-weight:700':''}">${r.turns.toFixed(2)}</td>
  <td class="num">${r.months}</td><td class="num">${r.lift_end.toLocaleString()}</td><td class="num" style="color:#9ca3af">${r.lift_max.toLocaleString()}</td></tr>`).join('');
}
document.querySelectorAll('th[data-k]').forEach(th=>th.onclick=()=>{const k=th.dataset.k;if(sortK===k)sortDir*=-1;else{sortK=k;sortDir=-1}render()});
['q','fRegion','fBucket'].forEach(id=>document.getElementById(id).oninput=render);
document.getElementById('fHigh').onchange=render;
document.getElementById('rb').innerHTML=D.reg_summary.map(s=>`<tr><td>${s.region}</td><td class="num">${s.n}</td><td class="num" style="color:#991b1b">${s.high}</td><td class="num">${Math.round(s.lift).toLocaleString()}</td></tr>`).join('');
render();
</script></body></html>"""
HTML = (HTML.replace("__DATA__", json.dumps(payload, separators=(",", ":")))
            .replace("__TODAY__", TODAY.isoformat()).replace("__SRC__", SRC.name)
            .replace("__HIGHTURNS__", str(HIGH_TURNS)))
OUT.write_text(HTML, encoding="utf-8")
print(f"flagged merchants: {kpi['flagged']:,}  | high-outbound: {kpi['high']:,}  | "
      f"cube propped @end: {kpi['lift_end']:,.0f} cuft ({kpi['lift_pct']}% of network)")
print("top 12 high-outbound merchants held flat:")
for r in [x for x in rows if x["high"]][:12]:
    print(f"  {r['company'][:26]:<26} {r['site'][:16]:<16} {r['bucket']:<12} "
          f"now={r['now_cube']:>9,.0f}cf  out/mo={r['out_mo']:>8,.0f}cf  turns={r['turns']:.2f}  floor_mo={r['months']}")
print(f"Wrote {OUT}  ({OUT.stat().st_size/1024:.0f} KB)")
