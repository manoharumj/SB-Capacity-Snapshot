"""Peak-to-peak variance review — weekly outbound seasonality by merchant, the
signal that drives the gastank's peak projections.

Reproduces/extends the merchant weekly-multiplier heatmap (Evry Jewels 21x at
BF, etc.) from merchant_fc_week ACTUALS, and adds the capacity lens: which
merchants are spiky (transient peak-week space need that average-based sizing
misses) and which SITES are most exposed (do their spikes coincide?).

Metric: weekly Outbound_Units_Total over the prior-year Oct-Dec window, as a
multiplier vs each merchant's pre-ramp baseline (mean of the first 4 weeks).
Prior-year Oct-Dec is what the model uses to project THIS year's peak.

In:  data/.gastank_v2_cache/merchant_fc_week.pkl  (weekly outbound actuals)
     data/.gastank_v2_cache/dim_user_names.pkl    (UserId -> CompanyName)
Out: data/peak_variance_review_<today>.html  (self-contained heatmap + rankings)
"""
import sys, json
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
CACHE = DATA / ".gastank_v2_cache"
_TODAY = pd.Timestamp.today().date().isoformat()
DST = DATA / f"peak_variance_review_{_TODAY}.html"

WIN_START, WIN_END = "2025-09-28", "2025-12-28"   # 14 Sunday-weeks, Oct-Dec peak season (ACTUAL)
FWD_START, FWD_END = "2026-09-27", "2026-12-27"   # same season, NEXT year (PROJECTED, from UFM forecast)
BASELINE_WEEKS = 4          # pre-ramp baseline = mean of first N weeks
MIN_TOTAL_UNITS = 50_000    # volume floor — ignore tiny merchants (multiplier noise)
TOP_HEATMAP = 35            # merchants shown in the heatmap (ranked by spikiness)

print("Loading merchant_fc_week + names...", flush=True)
mfw = pd.read_pickle(CACHE / "merchant_fc_week.pkl")
names = pd.read_pickle(CACHE / "dim_user_names.pkl").drop_duplicates("UserId").set_index("UserId")["CompanyName"]
mfw["WeekStart"] = pd.to_datetime(mfw["WeekStart"])
win = mfw[(mfw["WeekStart"] >= WIN_START) & (mfw["WeekStart"] <= WIN_END)].copy()
weeks = sorted(win["WeekStart"].dt.normalize().unique())
week_labels = [f"W{i+1}" for i in range(len(weeks))]
week_dates = [pd.Timestamp(w).strftime("%b %d '%y") for w in weeks]
print(f"  {len(weeks)} actual weeks: {week_dates[0]}..{week_dates[-1]}", flush=True)

# Primary site per (UserId) over the window = site with most outbound
site_out = win.groupby(["UserId", "SiteName"])["Outbound_Units_Total"].sum().reset_index()
primary_site = site_out.sort_values("Outbound_Units_Total", ascending=False).drop_duplicates("UserId").set_index("UserId")
region_of = win.dropna(subset=["RegionName"]).drop_duplicates("SiteName").set_index("SiteName")["RegionName"].to_dict()

def _profile(g):
    """g: Series indexed by WeekStart. Returns (vals, baseline, mult, peak_mult, peak_idx, ramp_idx, weeks_active).

    Baseline = pre-ramp (first N weeks) mean, FLOORED at 25% of the window mean
    so a merchant that shipped ~nothing in early Oct (a launch/seasonal-only,
    not a spiky incumbent) doesn't divide-by-~0 and explode to 1000x+. This
    keeps genuinely-spiky incumbents (Evry ~20x) intact while taming artifacts.
    weeks_active lets us separate sustained shippers from intermittent ones.
    """
    s = g.reindex(weeks, fill_value=0.0).astype(float)
    vals = s.tolist()
    window_mean = pd.Series(vals).mean()
    early = pd.Series(vals[:BASELINE_WEEKS]).mean()
    base = max(early, 0.25 * window_mean)          # floor against near-zero early weeks
    if base <= 0:
        base = window_mean if window_mean > 0 else 1.0
    mult = [round(v / base, 2) if base > 0 else 0.0 for v in vals]
    peak_mult = max(mult) if mult else 0.0
    peak_idx = mult.index(peak_mult) if mult else 0
    ramp_idx = next((i for i, m in enumerate(mult) if m >= 1.25 and i >= BASELINE_WEEKS), None)
    weeks_active = int(sum(1 for v in vals if v > 0))
    return vals, base, mult, peak_mult, peak_idx, ramp_idx, weeks_active

# Per-merchant profiles
merch = []
for uid, g in win.groupby("UserId"):
    wk = g.groupby("WeekStart")["Outbound_Units_Total"].sum()
    total = float(wk.sum())
    if total < MIN_TOTAL_UNITS:
        continue
    vals, base, mult, pk, pk_i, ramp_i, wact = _profile(wk)
    psite = primary_site.loc[uid, "SiteName"] if uid in primary_site.index else None
    sustained = wact >= 10   # shipped in >=10 of 14 weeks → spiky INCUMBENT vs launch
    merch.append({
        "uid": int(uid),
        "name": str(names.get(uid, f"UserId {uid}")),
        "site": str(psite) if psite else "—",
        "region": region_of.get(psite, "—") if psite else "—",
        "total": round(total, 0),
        "baseline_wk": round(base, 0),
        "mult": mult,
        "peak_mult": round(pk, 1),
        "peak_week": week_labels[pk_i],
        "peak_date": week_dates[pk_i],
        "peak_units": round(vals[pk_i], 0),
        "ramp_week": week_labels[ramp_i] if ramp_i is not None else "—",
        "weeks_active": wact,
        "sustained": sustained,
        "band": ("Launch/Intermittent" if not sustained
                 else "Extreme" if pk >= 5 else "High" if pk >= 2 else "Smooth"),
    })
merch.sort(key=lambda m: m["peak_mult"], reverse=True)
print(f"  {len(merch)} merchants over {MIN_TOTAL_UNITS:,} units", flush=True)

# ── FORWARD: 2026 Oct-Dec projected outbound from the UFM forecast (the gastank's
# own outbound driver) — lets us compare projected seasonal spike vs prior-year
# actual to catch over/under-statement.
print("Loading UFM forecast for forward weeks...", flush=True)
_ufm_path = DATA / "cache" / "unit_forecast_merchant.pkl"   # sidecar (db.read_big_sheet location)
if not _ufm_path.exists():
    _ufm_path = CACHE / "unit_forecast_merchant.pkl"          # legacy fallback
ufm = pd.read_pickle(_ufm_path)
ufm["Date"] = pd.to_datetime(ufm["Date"])
fwd = ufm[(ufm["Date"] >= FWD_START) & (ufm["Date"] <= FWD_END)].copy()
# snap each forecast date to its Sunday week-start so it aligns with the actual grid
fwd["wk"] = fwd["Date"] - pd.to_timedelta((fwd["Date"].dt.weekday + 1) % 7, unit="D")
fwd_weeks = sorted(fwd["wk"].dt.normalize().unique())
fwd_labels = [f"P{i+1}" for i in range(len(fwd_weeks))]
fwd_dates = [pd.Timestamp(w).strftime("%b %d '%y") for w in fwd_weeks]
print(f"  {len(fwd_weeks)} projected weeks: {fwd_dates[0] if fwd_dates else 'n/a'}..{fwd_dates[-1] if fwd_dates else 'n/a'}", flush=True)

def _fwd_profile(g):
    s = g.reindex(fwd_weeks, fill_value=0.0).astype(float)
    vals = s.tolist()
    wm = pd.Series(vals).mean()
    early = pd.Series(vals[:BASELINE_WEEKS]).mean()
    base = max(early, 0.25 * wm)
    if base <= 0:
        base = wm if wm > 0 else 1.0
    mult = [round(v / base, 2) if base > 0 else 0.0 for v in vals]
    pk = max(mult) if mult else 0.0
    pki = mult.index(pk) if mult else 0
    return mult, round(pk, 1), pki, float(pd.Series(vals).sum())

fwd_by_uid = {}
for uid, g in fwd.groupby("UserID"):
    wk = g.groupby("wk")["Total_Forecasted_Units"].sum()
    if wk.sum() <= 0:
        continue
    fmult, fpk, fpki, ftot = _fwd_profile(wk)
    fwd_by_uid[int(uid)] = {"mult": fmult, "peak": fpk, "peak_wk": fwd_labels[fpki] if fwd_labels else "—", "total": ftot}

# Merge forward into each merchant + over/under-statement status
n_hot = n_cool = n_aligned = n_nofcst = 0
for m in merch:
    f = fwd_by_uid.get(m["uid"])
    if not f:
        m.update({"fwd_mult": None, "fwd_peak": None, "fwd_peak_wk": "—", "status": "no fcst"})
        n_nofcst += 1
        continue
    m["fwd_mult"] = f["mult"]; m["fwd_peak"] = f["peak"]; m["fwd_peak_wk"] = f["peak_wk"]
    a = m["peak_mult"] or 0.0
    if a <= 0:
        m["status"] = "—"
    elif f["peak"] >= 1.3 * a:
        m["status"] = "Overstating"; n_hot += 1
    elif f["peak"] <= 0.7 * a:
        m["status"] = "Understating"; n_cool += 1
    else:
        m["status"] = "Aligned"; n_aligned += 1
print(f"  forecast vs actual peak: Overstating {n_hot} · Understating {n_cool} · Aligned {n_aligned} · no-fcst {n_nofcst}", flush=True)

# Network row
net_wk = win.groupby("WeekStart")["Outbound_Units_Total"].sum()
nvals, nbase, nmult, npk, npk_i, nramp_i, _ = _profile(net_wk)
network = {"name": "Network", "total": round(float(net_wk.sum()), 0), "mult": nmult,
           "peak_mult": round(npk, 1), "peak_week": week_labels[npk_i], "peak_date": week_dates[npk_i],
           "ramp_week": week_labels[nramp_i] if nramp_i is not None else "—"}

# Site exposure: per site, peak-week multiplier of aggregated outbound + how many Extreme merchants
site_rows = []
for site, g in win.groupby("SiteName"):
    wk = g.groupby("WeekStart")["Outbound_Units_Total"].sum()
    total = float(wk.sum())
    if total < MIN_TOTAL_UNITS:
        continue
    vals, base, mult, pk, pk_i, ramp_i, _ = _profile(wk)
    extreme_here = [m for m in merch if m["site"] == site and m["band"] == "Extreme"]
    high_here = [m for m in merch if m["site"] == site and m["band"] == "High"]
    site_rows.append({
        "site": str(site), "region": region_of.get(site, "—"),
        "total": round(total, 0), "peak_mult": round(pk, 1),
        "peak_week": week_labels[pk_i], "peak_date": week_dates[pk_i],
        "n_extreme": len(extreme_here), "n_high": len(high_here),
        "extreme_names": ", ".join(m["name"] for m in extreme_here[:5]),
    })
site_rows.sort(key=lambda s: (s["n_extreme"], s["peak_mult"]), reverse=True)

PAYLOAD = {
    "week_labels": week_labels, "week_dates": week_dates,
    "fwd_labels": fwd_labels, "fwd_dates": fwd_dates,
    "network": network, "merchants": merch, "sites": site_rows,
    "regions": sorted({m["region"] for m in merch if m["region"] != "—"}),
    "top_heatmap": TOP_HEATMAP, "baseline_weeks": BASELINE_WEEKS,
    "min_units": MIN_TOTAL_UNITS, "generated_at": pd.Timestamp.now().isoformat(timespec="minutes"),
}
data_json = json.dumps(PAYLOAD, separators=(",", ":"))
print(f"  payload {len(data_json)/1024:.0f} KB", flush=True)

# headline
from collections import Counter
bc = Counter(m["band"] for m in merch)
print(f"\n  bands: {dict(bc)}")
print("  Top 6 spiky INCUMBENTS (sustained ≥10wk):")
for m in [x for x in merch if x["sustained"]][:6]:
    print(f"    {m['name'][:30]:30} {m['peak_mult']:>5.1f}x @ {m['peak_week']} ({m['peak_date']}) · active {m['weeks_active']}/14 · {m['site']}")

HTML = r"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Peak-to-Peak Variance Review — __TODAY__</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--hdr:#1d1d1f;--tx:#1d1d1f;--mut:#6e6e73;--bd:#e6e6ea;--accent:#0066ff}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--tx);font-size:13px}
.wrap{max-width:1600px;margin:0 auto;padding:14px}
.hdr{background:var(--hdr);color:#fff;padding:16px 22px;border-radius:10px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px}
.hdr h1{font-size:18px}.hdr .meta{font-size:11px;color:rgba(255,255,255,.6);margin-top:3px}
.hdr select{padding:5px 10px;border:1px solid rgba(255,255,255,.2);border-radius:6px;background:rgba(255,255,255,.1);color:#fff;font-size:12px}
.hdr select option{background:#1d1d1f}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:14px}
.kpi{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:12px 16px}
.kpi .l{font-size:10px;color:var(--mut);text-transform:uppercase;letter-spacing:.5px;font-weight:600}
.kpi .v{font-size:24px;font-weight:700;margin-top:3px}.kpi .s{font-size:11px;color:var(--mut)}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px 18px;margin-bottom:14px;overflow-x:auto}
.card h3{font-size:14px;margin-bottom:3px}.card .sub{font-size:11px;color:var(--mut);margin-bottom:10px}
table{border-collapse:collapse;font-size:11.5px;width:100%}
th{text-align:left;padding:6px 8px;color:var(--mut);font-size:10px;text-transform:uppercase;letter-spacing:.4px;border-bottom:2px solid var(--bd);white-space:nowrap;cursor:pointer;position:sticky;top:0;background:var(--card)}
th.num,td.num{text-align:right;font-variant-numeric:tabular-nums}
td{padding:5px 8px;border-bottom:1px solid #f0f0f3;white-space:nowrap}
tr:hover td{background:#f6f6fb}
.hm td{text-align:center;padding:4px 5px;font-weight:600;border:1px solid #fff;border-radius:3px}
.hm td.name{text-align:left;font-weight:500;white-space:nowrap;max-width:230px;overflow:hidden;text-overflow:ellipsis}
.hm td.meta{text-align:left;font-weight:400;color:var(--mut);font-size:10px}
.band{display:inline-block;padding:1px 7px;border-radius:9px;font-size:10px;font-weight:700}
.b-ext{background:#ffd0d0;color:#b00020}.b-high{background:#ffe8c2;color:#8a5a00}.b-smooth{background:#dbe7f5;color:#345}.b-launch{background:#e8e0f5;color:#5a3d8a}
.foot{font-size:11px;color:var(--mut);text-align:center;padding:10px}
.legend{font-size:10px;color:var(--mut);margin-top:8px;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.legend i{width:22px;height:12px;border-radius:2px;display:inline-block}
</style></head><body>
<div class="wrap">
 <div class="hdr">
  <div><h1>Peak-to-Peak Variance Review</h1>
   <div class="meta" id="meta"></div></div>
  <div style="display:flex;gap:14px;align-items:center;flex-wrap:wrap">
   <span><label style="font-size:11px;color:rgba(255,255,255,.7);margin-right:6px">Region</label>
   <select id="freg"><option value="all">All</option></select></span>
   <span><label style="font-size:11px;color:rgba(255,255,255,.7);margin-right:6px">Site</label>
   <select id="fsite"><option value="all">All</option></select></span>
   <span><label style="font-size:11px;color:rgba(255,255,255,.7);margin-right:6px">Band</label>
   <select id="fband"><option value="all">All</option><option>Extreme</option><option>High</option><option>Smooth</option><option value="Launch/Intermittent">Launch/Intermittent</option></select></span>
   <span><label style="font-size:11px;color:rgba(255,255,255,.7);margin-right:6px">Merchant</label>
   <input id="fmerch" type="search" placeholder="search name…" style="padding:5px 9px;border:1px solid rgba(255,255,255,.2);border-radius:6px;background:rgba(255,255,255,.1);color:#fff;font-size:12px;width:150px"></span>
   <button id="freset" style="padding:5px 11px;border:1px solid rgba(255,255,255,.25);background:transparent;color:#fff;border-radius:6px;font-size:11px;cursor:pointer">Reset</button></div>
 </div>
 <div class="kpis" id="kpis"></div>

 <div class="card">
  <h3>Weekly outbound multiplier — Oct→Dec peak season <span style="font-weight:400;color:var(--mut)">(× vs pre-ramp baseline)</span></h3>
  <div class="sub" id="hmSub"></div>
  <table class="hm" id="hm"></table>
  <div class="legend">multiplier: <i style="background:#dbe7f5"></i>≤1× <i style="background:#fff1c2"></i>~1.5× <i style="background:#ffc98a"></i>~2.5× <i style="background:#ff9a6a"></i>~4× <i style="background:#f5644b"></i>~7× <i style="background:#c4001a"></i>≥10× &nbsp;·&nbsp; ramped weeks where the merchant exceeds its own baseline</div>
 </div>

 <div class="card">
  <h3>Spikiness ranking <span style="font-weight:400;color:var(--mut)">— peak-week multiplier = transient capacity risk</span></h3>
  <div class="sub">Extreme (&gt;5×) merchants need peak-week space far above their average footprint; average-based site sizing under-provisions them.</div>
  <table id="rank"><thead><tr>
   <th data-s="name">Merchant</th><th data-s="site">Primary site</th><th data-s="region">Region</th>
   <th class="num" data-s="total">Total units</th>
   <th class="num" data-s="peak_mult">Actual ×<br><span style="font-weight:400;color:#aaa">'25</span></th>
   <th class="num" data-s="fwd_peak">Proj ×<br><span style="font-weight:400;color:#aaa">'26</span></th>
   <th data-s="status">Fcst vs actual</th>
   <th data-s="peak_week">Peak wk</th><th data-s="band">Band</th>
  </tr></thead><tbody id="rankb"></tbody></table>
 </div>

 <div class="card">
  <h3>Site exposure <span style="font-weight:400;color:var(--mut)">— where spikes concentrate</span></h3>
  <div class="sub">Sites hosting Extreme/High merchants face compounded peak-week demand. A high site peak × with multiple Extreme tenants = the capacity pinch points.</div>
  <table id="site"><thead><tr>
   <th data-s="site">Site</th><th data-s="region">Region</th><th class="num" data-s="total">Total units</th>
   <th class="num" data-s="peak_mult">Site peak ×</th><th data-s="peak_week">Peak wk</th>
   <th class="num" data-s="n_extreme">#Extreme</th><th class="num" data-s="n_high">#High</th><th>Extreme tenants</th>
  </tr></thead><tbody id="siteb"></tbody></table>
 </div>
 <div class="foot">Source: merchant_fc_week actuals (Oct–Dec '25 = prior-year seasonality) · multiplier vs first-<span id="bw"></span>-week baseline · Generated <span id="ts"></span></div>
</div>
<script>
const D=__DATA__;
const $=id=>document.getElementById(id);
function fmt(n){if(n==null||isNaN(n))return"—";n=Math.round(n);if(Math.abs(n)>=1e6)return(n/1e6).toFixed(1)+"M";if(Math.abs(n)>=1e3)return(n/1e3).toFixed(0)+"K";return n.toLocaleString()}
function heat(m){ // multiplier -> bg color
 if(m==null)return"#fff";
 if(m<=1.05)return"#dbe7f5"; if(m<1.5)return"#eef4ec"; if(m<2)return"#fff1c2";
 if(m<3)return"#ffc98a"; if(m<5)return"#ff9a6a"; if(m<8)return"#f5644b"; if(m<12)return"#e02a1f"; return"#a8000f";}
function tcolor(m){return m>=5?"#fff":"#333"}
function bandPill(b){const c=b==='Extreme'?'b-ext':b==='High'?'b-high':b==='Smooth'?'b-smooth':'b-launch';return`<span class="band ${c}">${b}</span>`}
let SORT={k:'peak_mult',d:-1}, SORTS={k:'n_extreme',d:-1};

function filtered(){
 const r=$("freg").value,b=$("fband").value,s=$("fsite").value,q=($("fmerch").value||"").trim().toLowerCase();
 return D.merchants.filter(m=>
   (r==="all"||m.region===r) && (b==="all"||m.band===b) &&
   (s==="all"||m.site===s) && (!q||m.name.toLowerCase().includes(q)));
}
// site dropdown options react to the selected region
function refreshSiteOptions(){
 const r=$("freg").value, sel=$("fsite");
 const cur=sel.value;
 const sites=[...new Set(D.merchants.filter(m=>r==="all"||m.region===r).map(m=>m.site))].filter(x=>x&&x!=="—").sort();
 sel.innerHTML='<option value="all">All</option>'+sites.map(s=>`<option${s===cur?' selected':''}>${s}</option>`).join("");
 if(![...sel.options].some(o=>o.value===cur)) sel.value="all";
}

function kpis(){const ms=filtered();
 const ext=ms.filter(m=>m.band==='Extreme').length,hi=ms.filter(m=>m.band==='High').length;
 const top=ms.slice().sort((a,b)=>b.peak_mult-a.peak_mult)[0];
 $("kpis").innerHTML=`
  <div class="kpi"><div class="l">Network peak</div><div class="v">${D.network.peak_mult}×</div><div class="s">@ ${D.network.peak_week} (${D.network.peak_date})</div></div>
  <div class="kpi"><div class="l">Extreme merchants</div><div class="v" style="color:#b00020">${ext}</div><div class="s">&gt;5× peak-to-baseline</div></div>
  <div class="kpi"><div class="l">High</div><div class="v" style="color:#8a5a00">${hi}</div><div class="s">2–5×</div></div>
  <div class="kpi"><div class="l">Spikiest</div><div class="v">${top?top.peak_mult+'×':'—'}</div><div class="s">${top?top.name.slice(0,22):''}</div></div>
  <div class="kpi"><div class="l">In scope</div><div class="v">${ms.length}</div><div class="s">merchants &gt;${fmt(D.min_units)} units</div></div>`;
}
function drawHeatmap(){
 // sustained spiky incumbents first, then by peak multiplier — so launches don't dominate
 const ms=filtered().slice().sort((a,b)=>(b.sustained-a.sustained)||(b.peak_mult-a.peak_mult)).slice(0,D.top_heatmap);
 const DIV='<th style="background:#1d1d1f;color:#fff;font-size:9px;padding:2px 4px">2026<br>proj→</th>';
 let h='<thead><tr><th>Merchant</th><th>Site</th>';
 D.week_labels.forEach((w,i)=>h+=`<th class="num" title="Actual ${D.week_dates[i]}">${w}<br><span style="font-weight:400;color:#aaa">${D.week_dates[i].slice(0,6)}</span></th>`);
 h+=DIV;
 D.fwd_labels.forEach((w,i)=>h+=`<th class="num" title="Projected ${D.fwd_dates[i]}" style="background:#f3f0fa">${w}<br><span style="font-weight:400;color:#a99">${D.fwd_dates[i].slice(0,6)}</span></th>`);
 h+='</tr></thead><tbody>';
 // network row (actual only)
 h+='<tr><td class="name" style="font-weight:700">Network</td><td class="meta">all</td>';
 D.network.mult.forEach(m=>h+=`<td style="background:${heat(m)};color:${tcolor(m)}">${m.toFixed(1)}</td>`);
 h+='<td style="background:#1d1d1f"></td>'+D.fwd_labels.map(()=>'<td style="background:#faf8ff;color:#ccc">·</td>').join('');
 h+='</tr>';
 ms.forEach(mr=>{h+=`<tr><td class="name" title="${mr.name}">${mr.name}</td><td class="meta">${mr.site.split(' ')[0]}</td>`;
  mr.mult.forEach(m=>h+=`<td style="background:${heat(m)};color:${tcolor(m)}">${m.toFixed(1)}</td>`);
  h+='<td style="background:#1d1d1f"></td>';
  if(mr.fwd_mult){mr.fwd_mult.forEach(m=>h+=`<td style="background:${heat(m)};color:${tcolor(m)}">${m.toFixed(1)}</td>`);}
  else{h+=D.fwd_labels.map(()=>'<td style="background:#faf8ff;color:#ccc" title="no forecast">·</td>').join('');}
  h+='</tr>';});
 h+='</tbody>';$("hm").innerHTML=h;
 $("hmSub").innerHTML=`Top ${Math.min(ms.length,D.top_heatmap)} by peak multiplier · <b>left = 2025 actual</b>, <b>right (shaded) = 2026 projected</b> (UFM forecast = gastank outbound driver) · cell = week ÷ pre-ramp baseline · compare the two blocks to spot over/under-statement`;
}
function drawRank(){
 const ms=filtered().slice().sort((a,b)=>{let k=SORT.k,av=a[k],bv=b[k];if(typeof av==="string")return SORT.d*av.localeCompare(bv);return SORT.d*(av-bv);});
 const stCol={'Overstating':'#b00020','Understating':'#8a5a00','Aligned':'#1a7a3a'};
 $("rankb").innerHTML=ms.slice(0,120).map(m=>`<tr>
  <td>${m.name}</td><td>${m.site}</td><td>${m.region}</td>
  <td class="num">${fmt(m.total)}</td>
  <td class="num" style="font-weight:700;color:${m.peak_mult>=5?'#b00020':m.peak_mult>=2?'#8a5a00':'#345'}">${m.peak_mult}×</td>
  <td class="num" style="font-weight:700;color:#5a3d8a">${m.fwd_peak!=null?m.fwd_peak+'×':'—'}</td>
  <td style="font-weight:600;color:${stCol[m.status]||'#888'}">${m.status||'—'}</td>
  <td>${m.peak_week} <span style="color:#aaa">${m.peak_date}</span></td><td>${bandPill(m.band)}</td></tr>`).join("");
}
function drawSites(){
 const r=$("freg").value, fs=$("fsite").value;
 const ss=D.sites.filter(s=>(r==="all"||s.region===r)&&(fs==="all"||s.site===fs)).slice().sort((a,b)=>{let k=SORTS.k,av=a[k],bv=b[k];if(typeof av==="string")return SORTS.d*av.localeCompare(bv);return SORTS.d*(av-bv);});
 $("siteb").innerHTML=ss.map(s=>`<tr>
  <td>${s.site}</td><td>${s.region}</td><td class="num">${fmt(s.total)}</td>
  <td class="num" style="font-weight:700;color:${s.peak_mult>=2.5?'#b00020':s.peak_mult>=1.8?'#8a5a00':'#345'}">${s.peak_mult}×</td>
  <td>${s.peak_week} <span style="color:#aaa">${s.peak_date}</span></td>
  <td class="num">${s.n_extreme||''}</td><td class="num">${s.n_high||''}</td>
  <td style="white-space:normal;color:var(--mut);font-size:10.5px">${s.extreme_names||'—'}</td></tr>`).join("");
}
function redraw(){kpis();drawHeatmap();drawRank();drawSites();}
function init(){
 $("meta").textContent=`${D.merchants.length} merchants · ${D.week_labels.length} weeks (${D.week_dates[0]}–${D.week_dates[D.week_dates.length-1]}) · prior-year actuals`;
 $("bw").textContent=D.baseline_weeks;$("ts").textContent=D.generated_at;
 const rs=$("freg");D.regions.forEach(r=>{const o=document.createElement("option");o.value=r;o.textContent=r;rs.appendChild(o);});
 refreshSiteOptions();
 $("freg").onchange=()=>{refreshSiteOptions();redraw();};
 $("fsite").onchange=redraw;$("fband").onchange=redraw;
 $("fmerch").oninput=redraw;
 $("freset").onclick=()=>{$("freg").value="all";$("fband").value="all";$("fmerch").value="";refreshSiteOptions();$("fsite").value="all";redraw();};
 document.querySelectorAll("#rank th[data-s]").forEach(th=>th.onclick=()=>{const k=th.dataset.s;if(SORT.k===k)SORT.d*=-1;else{SORT.k=k;SORT.d=-1;}drawRank();});
 document.querySelectorAll("#site th[data-s]").forEach(th=>th.onclick=()=>{const k=th.dataset.s;if(SORTS.k===k)SORTS.d*=-1;else{SORTS.k=k;SORTS.d=-1;}drawSites();});
 redraw();
}
init();
</script></body></html>"""
HTML = HTML.replace("__DATA__", data_json).replace("__TODAY__", _TODAY)
DST.write_text(HTML, encoding="utf-8")
print(f"\nDone: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)
