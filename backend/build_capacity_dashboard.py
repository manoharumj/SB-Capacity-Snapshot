"""Self-contained interactive HTML dashboard over the fully-normalized gastank.

Reads data/gastank_v2_<today>_fully_normalized.xlsx and emits
data/capacity_dashboard_<today>.html — a single file, all data embedded as
JSON, Chart.js via CDN. Opens directly in a browser, no server needed.

Filters: Region, Site, Bucket
KPIs:    Network Now PE, Peak PE (any month), # At-Risk sites (Util > 100%),
         # merchants in scope
Charts:  PE trajectory by month for current scope
         Per-site Util% bar (Peak PE / TotalLocs-derived ceiling)
Tables:  Site summary (sortable, with sparkline + util band)
         Top merchants by Peak PE (filterable by site)

Pre-aggregation: ~60K merchant_mom rows → ~6.5K (site, merchant) records,
each with a 9-element monthly PE array. Total embedded JSON ~80KB.
"""
import sys, shutil, json, html
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
import pandas as pd

DATA = Path(r"C:\Users\ManoharU\OneDrive - ShipBob Inc\Desktop\Capacity\data")
_TODAY = pd.Timestamp.today().date().isoformat()
SRC = DATA / f"gastank_v2_{_TODAY}_fully_normalized.xlsx"
if not SRC.exists():
    # Fall back to the most recent fully_normalized file
    candidates = sorted(DATA.glob("gastank_v2_*_fully_normalized.xlsx"))
    if not candidates:
        raise SystemExit(f"No fully_normalized xlsx found in {DATA}")
    SRC = candidates[-1]
    print(f"Today's file not found — using most recent: {SRC.name}", flush=True)

DST = DATA / f"capacity_dashboard_{_TODAY}.html"

MONTHS = ["Now", "Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026", "Nov 2026",
          "Dec 2026", "Jan 2027", "Feb 2027"]

PE_FACTOR = {"Bin": 1/36, "Pallette": 1.0, "Shelf": 1/10.5, "HalfPallet": 0.5,
             "DoublePallet": 2.0, "RingBin": 1/36, "ShoeShelf": 1/10.5,
             "TallPallet": 2.0, "BulkPallet": 4.0, "DrawerBinS": 1/36, "DrawerBinL": 1/36}


def _open(p):
    try: return pd.ExcelFile(p)
    except PermissionError:
        tmp = Path(r"C:\Temp")/p.name; tmp.parent.mkdir(exist_ok=True); shutil.copy2(p, tmp)
        return pd.ExcelFile(tmp)


print(f"Loading {SRC.name}...", flush=True)
xl = _open(SRC)
mm = pd.read_excel(xl, sheet_name="merchant_mom")
ss = pd.read_excel(xl, sheet_name="site_summary")
print(f"  merchant_mom: {len(mm):,} rows · site_summary: {len(ss)} sites", flush=True)

# ── Per-site capacity ceiling (PE) — TotalLocs × current PE/loc ──
def _ceiling(row):
    occ_pe = sum(float(row.get(f"current_{t}", 0) or 0) * PE_FACTOR.get(t, 0) for t in PE_FACTOR)
    occ_loc = sum(float(row.get(f"current_{t}", 0) or 0) for t in PE_FACTOR)
    if occ_loc <= 0:
        return 0.0
    return float(row["TotalLocations"]) * (occ_pe / occ_loc)

ss["PE_Ceiling"] = ss.apply(_ceiling, axis=1).round(0)

# ── Per-site monthly PE (sum across merchants) ──
site_monthly = mm.groupby(["SiteName", "Month"])["PE"].sum().reset_index()
site_pivot = site_monthly.pivot(index="SiteName", columns="Month", values="PE").fillna(0)
site_pivot = site_pivot.reindex(columns=MONTHS, fill_value=0).round(0)

# ── Per-(site, merchant) records ──
print("Aggregating per-(site, merchant) records...", flush=True)
records = []
grouped = mm.groupby(["SiteName", "UserId", "CompanyName", "bucket", "Region"])
for (site, uid, name, bucket, region), g in grouped:
    monthly = g.groupby("Month")["PE"].sum()
    monthly = monthly.reindex(MONTHS, fill_value=0).round(0).astype(float)
    peak = float(monthly.max())
    if peak < 1: continue  # drop merchants with no meaningful PE anywhere
    records.append({
        "site": site,
        "uid": int(uid) if pd.notna(uid) else 0,
        "name": str(name) if pd.notna(name) else "(unknown)",
        "bucket": str(bucket) if pd.notna(bucket) else "unknown",
        "region": str(region) if pd.notna(region) else "Unknown",
        "now": float(monthly["Now"]),
        "peak": peak,
        "feb27": float(monthly["Feb 2027"]),
        "trajectory": monthly.tolist(),  # 9 values
    })
print(f"  {len(records):,} merchant×site records (peak ≥ 1 PE)", flush=True)

# ── Per-site summary ──
site_records = []
for _, r in ss.iterrows():
    site = r["SiteName"]
    if site not in site_pivot.index: continue
    traj = site_pivot.loc[site].tolist()
    peak = max(traj[1:]) if traj else 0  # peak across forward months
    ceiling = float(r["PE_Ceiling"]) if r["PE_Ceiling"] > 0 else None
    util = (peak / ceiling * 100) if ceiling else None
    site_records.append({
        "site": site,
        "code": str(r.get("Code", "")) if pd.notna(r.get("Code")) else "",
        "region": str(r["Region"]) if pd.notna(r["Region"]) else "Unknown",
        "total_locs": float(r["TotalLocations"]) if pd.notna(r["TotalLocations"]) else 0,
        "merchants": int(r["merchant_count"]) if pd.notna(r["merchant_count"]) else 0,
        "ceiling": ceiling,
        "now": float(traj[0]),
        "peak": float(peak),
        "feb27": float(traj[-1]),
        "util_pct": round(util, 0) if util is not None else None,
        "trajectory": [round(x, 0) for x in traj],
    })

# Sort sites for deterministic display
site_records.sort(key=lambda x: (x["region"], x["site"]))

# Filter option lists
regions = sorted({r["region"] for r in site_records})
buckets = sorted({r["bucket"] for r in records})

print(f"  {len(site_records)} sites · {len(regions)} regions · {len(buckets)} buckets", flush=True)

# ── Build HTML ──
PAYLOAD = {
    "months": MONTHS,
    "sites": site_records,
    "merchants": records,
    "regions": regions,
    "buckets": buckets,
    "generated_at": pd.Timestamp.now().isoformat(timespec="minutes"),
    "source": SRC.name,
}

# Compact JSON (no spaces)
data_json = json.dumps(PAYLOAD, separators=(",", ":"))
print(f"  payload: {len(data_json)/1024:.0f} KB", flush=True)

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Capacity Dashboard — """ + _TODAY + """</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.5.1"></script>
<style>
:root {
    --bg-primary: #f6f7f9;
    --bg-card: #ffffff;
    --bg-header: #1d1d1f;
    --text-primary: #1d1d1f;
    --text-secondary: #6e6e73;
    --text-on-dark: #ffffff;
    --border: #e3e3e8;
    --row-alt: #fafafa;
    --good: #d4f4dd;
    --good-fg: #1a7a3a;
    --watch: #fff1c2;
    --watch-fg: #8a6a00;
    --risk: #ffd0d0;
    --risk-fg: #b00020;
    --accent: #0066ff;
    --gap: 14px;
    --radius: 10px;
}
* { margin:0; padding:0; box-sizing:border-box }
body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg-primary);
    color: var(--text-primary);
    line-height: 1.5;
    font-size: 13px;
}
.dashboard { max-width: 1600px; margin: 0 auto; padding: var(--gap); }
.dashboard-header {
    background: var(--bg-header);
    color: var(--text-on-dark);
    padding: 16px 22px;
    border-radius: var(--radius);
    margin-bottom: var(--gap);
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
}
.dashboard-header h1 { font-size: 18px; font-weight: 600 }
.dashboard-header .meta { font-size: 11px; color: rgba(255,255,255,0.6); margin-top: 2px }
.filters { display: flex; gap: 12px; align-items: center; flex-wrap: wrap }
.filter-group { display: flex; align-items: center; gap: 6px }
.filter-group label {
    font-size: 11px;
    color: rgba(255,255,255,0.7);
    text-transform: uppercase;
    letter-spacing: 0.5px;
}
.filter-group select {
    padding: 5px 10px;
    border: 1px solid rgba(255,255,255,0.2);
    border-radius: 6px;
    background: rgba(255,255,255,0.1);
    color: var(--text-on-dark);
    font-size: 12px;
    min-width: 140px;
    cursor: pointer;
}
.filter-group select option { background: var(--bg-header); color: var(--text-on-dark) }
.btn-reset {
    padding: 5px 12px;
    border: 1px solid rgba(255,255,255,0.3);
    background: transparent;
    color: var(--text-on-dark);
    border-radius: 6px;
    font-size: 11px;
    cursor: pointer;
}
.btn-reset:hover { background: rgba(255,255,255,0.1) }

.kpi-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: var(--gap);
    margin-bottom: var(--gap);
}
.kpi-card {
    background: var(--bg-card);
    border-radius: var(--radius);
    padding: 14px 18px;
    box-shadow: 0 1px 2px rgba(0,0,0,0.04);
    border: 1px solid var(--border);
}
.kpi-label {
    font-size: 10px;
    color: var(--text-secondary);
    text-transform: uppercase;
    letter-spacing: 0.6px;
    margin-bottom: 4px;
    font-weight: 600;
}
.kpi-value {
    font-size: 24px;
    font-weight: 700;
    line-height: 1.1;
}
.kpi-sub { font-size: 11px; color: var(--text-secondary); margin-top: 3px }

.chart-row {
    display: grid;
    grid-template-columns: 2fr 1fr;
    gap: var(--gap);
    margin-bottom: var(--gap);
}
.chart-container {
    background: var(--bg-card);
    border-radius: var(--radius);
    padding: 14px 18px;
    border: 1px solid var(--border);
    box-shadow: 0 1px 2px rgba(0,0,0,0.04);
}
.chart-container h3 { font-size: 13px; font-weight: 600; margin-bottom: 10px }
.chart-container canvas { max-height: 280px }

.table-section {
    background: var(--bg-card);
    border-radius: var(--radius);
    padding: 14px 18px;
    margin-bottom: var(--gap);
    border: 1px solid var(--border);
    box-shadow: 0 1px 2px rgba(0,0,0,0.04);
    overflow-x: auto;
}
.table-section h3 { font-size: 13px; font-weight: 600; margin-bottom: 10px }
table.data-table { width: 100%; border-collapse: collapse; font-size: 12px }
.data-table thead th {
    text-align: left;
    padding: 8px 10px;
    border-bottom: 2px solid var(--border);
    color: var(--text-secondary);
    font-weight: 600;
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    cursor: pointer;
    user-select: none;
    white-space: nowrap;
    background: var(--bg-card);
    position: sticky;
    top: 0;
    z-index: 1;
}
.data-table thead th:hover { color: var(--text-primary); background: var(--row-alt) }
.data-table thead th.numeric { text-align: right }
.data-table tbody td { padding: 7px 10px; border-bottom: 1px solid var(--border) }
.data-table tbody td.numeric { text-align: right; font-variant-numeric: tabular-nums }
.data-table tbody tr:hover { background: var(--row-alt) }
.data-table tbody tr:nth-child(even) { background: var(--row-alt) }
.data-table tbody tr:nth-child(even):hover { background: #f0f0f3 }
.data-table tbody tr.selected { background: #e3f0ff !important }
.util-pill {
    display: inline-block;
    padding: 1px 7px;
    border-radius: 10px;
    font-weight: 600;
    font-size: 11px;
    min-width: 42px;
    text-align: center;
}
.util-good { background: var(--good); color: var(--good-fg) }
.util-watch { background: var(--watch); color: var(--watch-fg) }
.util-risk { background: var(--risk); color: var(--risk-fg) }
.sparkline { width: 100px; height: 22px; vertical-align: middle }
.click-hint { color: var(--text-secondary); font-size: 11px; margin-left: 6px; font-weight: normal }
.tabs { display: flex; gap: 0; border-bottom: 1px solid var(--border); margin-bottom: 10px }
.tab {
    padding: 6px 14px;
    cursor: pointer;
    font-size: 12px;
    font-weight: 500;
    color: var(--text-secondary);
    border-bottom: 2px solid transparent;
    margin-bottom: -1px;
}
.tab.active { color: var(--accent); border-bottom-color: var(--accent) }
.tab:hover { color: var(--text-primary) }

.dashboard-footer {
    font-size: 11px;
    color: var(--text-secondary);
    text-align: center;
    padding: 12px;
}

@media (max-width: 980px) {
    .chart-row { grid-template-columns: 1fr }
    .dashboard-header { flex-direction: column; align-items: flex-start }
}
</style>
</head>
<body>
<div class="dashboard">
    <div class="dashboard-header">
        <div>
            <h1>Capacity Dashboard</h1>
            <div class="meta" id="meta-line"></div>
        </div>
        <div class="filters">
            <div class="filter-group">
                <label>Region</label>
                <select id="filter-region"><option value="all">All</option></select>
            </div>
            <div class="filter-group">
                <label>Site</label>
                <select id="filter-site"><option value="all">All</option></select>
            </div>
            <div class="filter-group">
                <label>Bucket</label>
                <select id="filter-bucket"><option value="all">All</option></select>
            </div>
            <button class="btn-reset" onclick="dashboard.reset()">Reset</button>
        </div>
    </div>

    <div class="kpi-row">
        <div class="kpi-card">
            <div class="kpi-label">PE Now</div>
            <div class="kpi-value" id="kpi-now"></div>
            <div class="kpi-sub" id="kpi-now-sub"></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Peak PE (forward)</div>
            <div class="kpi-value" id="kpi-peak"></div>
            <div class="kpi-sub" id="kpi-peak-sub"></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Feb 2027 PE</div>
            <div class="kpi-value" id="kpi-feb"></div>
            <div class="kpi-sub" id="kpi-feb-sub"></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">At-Risk Sites</div>
            <div class="kpi-value" id="kpi-risk"></div>
            <div class="kpi-sub">Util ≥ 100% at peak</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Sites in scope</div>
            <div class="kpi-value" id="kpi-sites"></div>
            <div class="kpi-sub" id="kpi-merch-sub"></div>
        </div>
    </div>

    <div class="chart-row">
        <div class="chart-container">
            <h3>PE Trajectory — selected scope</h3>
            <canvas id="chart-trajectory"></canvas>
        </div>
        <div class="chart-container">
            <h3>Peak Util % by Site</h3>
            <canvas id="chart-util"></canvas>
        </div>
    </div>

    <div class="table-section">
        <h3>Sites <span class="click-hint">— click row to filter merchants below</span></h3>
        <table class="data-table" id="site-table">
            <thead>
                <tr>
                    <th data-sort="site">Site</th>
                    <th data-sort="region">Region</th>
                    <th class="numeric" data-sort="merchants">Merchants</th>
                    <th class="numeric" data-sort="ceiling">Ceiling PE</th>
                    <th class="numeric" data-sort="now">Now PE</th>
                    <th class="numeric" data-sort="peak">Peak PE</th>
                    <th class="numeric" data-sort="feb27">Feb '27 PE</th>
                    <th class="numeric" data-sort="util_pct">Util %</th>
                    <th>Trajectory</th>
                </tr>
            </thead>
            <tbody id="site-tbody"></tbody>
        </table>
    </div>

    <div class="table-section">
        <h3>Top Merchants <span class="click-hint" id="merchant-scope-label"></span></h3>
        <table class="data-table" id="merchant-table">
            <thead>
                <tr>
                    <th data-sort="name" data-table="merchant">Merchant</th>
                    <th data-sort="site" data-table="merchant">Site</th>
                    <th data-sort="bucket" data-table="merchant">Bucket</th>
                    <th class="numeric" data-sort="now" data-table="merchant">Now PE</th>
                    <th class="numeric" data-sort="peak" data-table="merchant">Peak PE</th>
                    <th class="numeric" data-sort="feb27" data-table="merchant">Feb '27 PE</th>
                    <th class="numeric" data-sort="delta" data-table="merchant">Δ (Feb−Now)</th>
                </tr>
            </thead>
            <tbody id="merchant-tbody"></tbody>
        </table>
    </div>

    <div class="dashboard-footer">
        Source: <span id="footer-source"></span> · Generated <span id="footer-time"></span>
    </div>
</div>

<script>
const DATA = __DATA_PLACEHOLDER__;

const COLORS = ["#4C72B0","#DD8452","#55A868","#C44E52","#8172B3","#937860","#DA8BC3","#8C8C8C","#CCB974","#64B5CD"];

function fmt(n) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    if (Math.abs(n) >= 1e6) return (n/1e6).toFixed(1) + "M";
    if (Math.abs(n) >= 1e3) return (n/1e3).toFixed(1) + "K";
    return Math.round(n).toLocaleString();
}

function utilPill(p) {
    if (p === null || p === undefined) return "<span>—</span>";
    let cls = "util-good";
    if (p >= 100) cls = "util-risk";
    else if (p >= 85) cls = "util-watch";
    return `<span class="util-pill ${cls}">${Math.round(p)}%</span>`;
}

function sparklineSVG(values, width = 100, height = 22) {
    if (!values || values.length < 2) return "";
    const max = Math.max(...values, 1);
    const min = Math.min(...values, 0);
    const range = max - min || 1;
    const stepX = width / (values.length - 1);
    const pts = values.map((v, i) => {
        const x = (i * stepX).toFixed(1);
        const y = (height - ((v - min) / range) * (height - 2) - 1).toFixed(1);
        return `${x},${y}`;
    }).join(" ");
    const lastY = (height - ((values[values.length-1] - min) / range) * (height - 2) - 1).toFixed(1);
    return `<svg class="sparkline" viewBox="0 0 ${width} ${height}"><polyline points="${pts}" fill="none" stroke="#4C72B0" stroke-width="1.5"/><circle cx="${(width).toFixed(1)}" cy="${lastY}" r="2" fill="#4C72B0"/></svg>`;
}

class Dashboard {
    constructor(data) {
        this.data = data;
        this.filtered = { sites: data.sites, merchants: data.merchants };
        this.selectedSite = null;
        this.sortBy = { site: "peak", site_dir: -1, merchant: "peak", merchant_dir: -1 };
        this.charts = {};
        this.init();
    }
    init() {
        // Meta line
        document.getElementById("meta-line").textContent =
            `${this.data.sites.length} sites · ${this.data.merchants.length.toLocaleString()} merchant-site records · ${this.data.months.length} months`;
        document.getElementById("footer-source").textContent = this.data.source;
        document.getElementById("footer-time").textContent = this.data.generated_at;

        this.populateFilters();
        this.attachEvents();
        this.applyFilters();
    }
    populateFilters() {
        const regionSel = document.getElementById("filter-region");
        this.data.regions.forEach(r => {
            const o = document.createElement("option");
            o.value = r; o.textContent = r; regionSel.appendChild(o);
        });
        const bucketSel = document.getElementById("filter-bucket");
        this.data.buckets.forEach(b => {
            const o = document.createElement("option");
            o.value = b; o.textContent = b; bucketSel.appendChild(o);
        });
        this.refreshSiteFilter();
    }
    refreshSiteFilter() {
        const region = document.getElementById("filter-region").value;
        const siteSel = document.getElementById("filter-site");
        const current = siteSel.value;
        siteSel.innerHTML = '<option value="all">All</option>';
        const sites = this.data.sites.filter(s => region === "all" || s.region === region);
        sites.forEach(s => {
            const o = document.createElement("option");
            o.value = s.site; o.textContent = s.site;
            siteSel.appendChild(o);
        });
        if (current && (current === "all" || sites.some(s => s.site === current))) {
            siteSel.value = current;
        }
    }
    attachEvents() {
        document.getElementById("filter-region").addEventListener("change", () => {
            this.refreshSiteFilter();
            this.applyFilters();
        });
        document.getElementById("filter-site").addEventListener("change", () => this.applyFilters());
        document.getElementById("filter-bucket").addEventListener("change", () => this.applyFilters());

        document.querySelectorAll("#site-table thead th[data-sort]").forEach(th => {
            th.addEventListener("click", () => this.sort("site", th.dataset.sort));
        });
        document.querySelectorAll("#merchant-table thead th[data-sort]").forEach(th => {
            th.addEventListener("click", () => this.sort("merchant", th.dataset.sort));
        });
    }
    reset() {
        document.getElementById("filter-region").value = "all";
        document.getElementById("filter-site").value = "all";
        document.getElementById("filter-bucket").value = "all";
        this.selectedSite = null;
        this.refreshSiteFilter();
        this.applyFilters();
    }
    applyFilters() {
        const region = document.getElementById("filter-region").value;
        const site = document.getElementById("filter-site").value;
        const bucket = document.getElementById("filter-bucket").value;

        // If filter-site changes from "all" to specific, also set selectedSite
        if (site !== "all") this.selectedSite = site;
        else this.selectedSite = null;

        this.filtered.sites = this.data.sites.filter(s => {
            if (region !== "all" && s.region !== region) return false;
            if (site !== "all" && s.site !== site) return false;
            return true;
        });
        this.filtered.merchants = this.data.merchants.filter(m => {
            if (region !== "all" && m.region !== region) return false;
            if (site !== "all" && m.site !== site) return false;
            if (bucket !== "all" && m.bucket !== bucket) return false;
            return true;
        });

        this.renderKPIs();
        this.renderCharts();
        this.renderSiteTable();
        this.renderMerchantTable();
    }
    renderKPIs() {
        const sites = this.filtered.sites;
        const merchants = this.filtered.merchants;

        const totalNow = merchants.reduce((s, m) => s + m.now, 0);
        const totalFeb = merchants.reduce((s, m) => s + m.feb27, 0);

        // Peak = max across months for the in-scope trajectory
        const monthly = this.aggregateMonthly(merchants);
        const peakIdx = monthly.reduce((iMax, v, i, arr) => v > arr[iMax] ? i : iMax, 0);
        const peakVal = monthly[peakIdx];
        const peakMonth = this.data.months[peakIdx];

        const atRisk = sites.filter(s => s.util_pct !== null && s.util_pct >= 100).length;

        document.getElementById("kpi-now").textContent = fmt(totalNow);
        document.getElementById("kpi-now-sub").textContent =
            `${merchants.length.toLocaleString()} merchant-rows`;
        document.getElementById("kpi-peak").textContent = fmt(peakVal);
        document.getElementById("kpi-peak-sub").textContent = `Peak: ${peakMonth}`;
        document.getElementById("kpi-feb").textContent = fmt(totalFeb);
        const growth = totalNow > 0 ? ((totalFeb - totalNow) / totalNow * 100) : 0;
        document.getElementById("kpi-feb-sub").textContent =
            (growth >= 0 ? "+" : "") + growth.toFixed(0) + "% vs Now";
        document.getElementById("kpi-risk").textContent = atRisk + "/" + sites.length;
        document.getElementById("kpi-sites").textContent = sites.length;
        const uniqMerchants = new Set(merchants.map(m => m.uid)).size;
        document.getElementById("kpi-merch-sub").textContent =
            `${uniqMerchants.toLocaleString()} unique merchants`;
    }
    aggregateMonthly(merchants) {
        const out = new Array(this.data.months.length).fill(0);
        merchants.forEach(m => {
            m.trajectory.forEach((v, i) => { out[i] += v; });
        });
        return out;
    }
    renderCharts() {
        // Trajectory chart
        const monthly = this.aggregateMonthly(this.filtered.merchants);
        if (this.charts.traj) {
            this.charts.traj.data.datasets[0].data = monthly;
            this.charts.traj.update("none");
        } else {
            const ctx = document.getElementById("chart-trajectory").getContext("2d");
            this.charts.traj = new Chart(ctx, {
                type: "line",
                data: {
                    labels: this.data.months,
                    datasets: [{
                        label: "Total PE",
                        data: monthly,
                        borderColor: "#4C72B0",
                        backgroundColor: "rgba(76,114,176,0.1)",
                        borderWidth: 2,
                        fill: true,
                        tension: 0.3,
                        pointRadius: 3,
                        pointHoverRadius: 5,
                    }]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { display: false },
                        tooltip: { callbacks: { label: ctx => "PE: " + fmt(ctx.parsed.y) } },
                    },
                    scales: {
                        y: { beginAtZero: true, ticks: { callback: v => fmt(v) } },
                        x: { grid: { display: false } }
                    }
                }
            });
        }

        // Util bar chart — top 20 by util
        const sitesByUtil = [...this.filtered.sites]
            .filter(s => s.util_pct !== null)
            .sort((a, b) => b.util_pct - a.util_pct)
            .slice(0, 20);
        const labels = sitesByUtil.map(s => s.code || s.site.split(" ")[0]);
        const values = sitesByUtil.map(s => s.util_pct);
        const bgColors = values.map(v => v >= 100 ? "#f8a8a8" : v >= 85 ? "#fce39a" : "#a8e0b8");

        if (this.charts.util) {
            this.charts.util.data.labels = labels;
            this.charts.util.data.datasets[0].data = values;
            this.charts.util.data.datasets[0].backgroundColor = bgColors;
            this.charts.util.update("none");
        } else {
            const ctx = document.getElementById("chart-util").getContext("2d");
            this.charts.util = new Chart(ctx, {
                type: "bar",
                data: {
                    labels: labels,
                    datasets: [{
                        label: "Util %",
                        data: values,
                        backgroundColor: bgColors,
                        borderWidth: 0,
                        borderRadius: 3,
                    }]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    indexAxis: "y",
                    plugins: {
                        legend: { display: false },
                        tooltip: { callbacks: { label: ctx => "Util: " + Math.round(ctx.parsed.x) + "%" } },
                    },
                    scales: {
                        x: { beginAtZero: true, ticks: { callback: v => v + "%" } },
                        y: { grid: { display: false } }
                    }
                }
            });
        }
    }
    sort(table, field) {
        const key = table + "_dir";
        if (this.sortBy[table] === field) {
            this.sortBy[key] *= -1;
        } else {
            this.sortBy[table] = field;
            this.sortBy[key] = -1;
        }
        if (table === "site") this.renderSiteTable();
        else this.renderMerchantTable();
    }
    renderSiteTable() {
        const tbody = document.getElementById("site-tbody");
        const field = this.sortBy.site;
        const dir = this.sortBy.site_dir;
        const sorted = [...this.filtered.sites].sort((a, b) => {
            let av = a[field], bv = b[field];
            if (av === null) av = -Infinity;
            if (bv === null) bv = -Infinity;
            if (typeof av === "string") return dir * av.localeCompare(bv);
            return dir * (av - bv);
        });
        tbody.innerHTML = sorted.map(s => `
            <tr data-site="${s.site}" class="${s.site === this.selectedSite ? "selected" : ""}">
                <td>${s.site}</td>
                <td>${s.region}</td>
                <td class="numeric">${s.merchants}</td>
                <td class="numeric">${fmt(s.ceiling)}</td>
                <td class="numeric">${fmt(s.now)}</td>
                <td class="numeric">${fmt(s.peak)}</td>
                <td class="numeric">${fmt(s.feb27)}</td>
                <td class="numeric">${utilPill(s.util_pct)}</td>
                <td>${sparklineSVG(s.trajectory)}</td>
            </tr>
        `).join("");
        // Click handler — set site filter
        tbody.querySelectorAll("tr").forEach(tr => {
            tr.addEventListener("click", () => {
                const site = tr.dataset.site;
                document.getElementById("filter-site").value = site;
                this.applyFilters();
            });
        });
    }
    renderMerchantTable() {
        const tbody = document.getElementById("merchant-tbody");
        const field = this.sortBy.merchant;
        const dir = this.sortBy.merchant_dir;

        // Compute Δ on-the-fly if user clicked it
        const enriched = this.filtered.merchants.map(m => ({...m, delta: m.feb27 - m.now}));
        const sorted = enriched.sort((a, b) => {
            let av = a[field], bv = b[field];
            if (av === null) av = -Infinity;
            if (bv === null) bv = -Infinity;
            if (typeof av === "string") return dir * av.localeCompare(bv);
            return dir * (av - bv);
        });
        const top = sorted.slice(0, 100);  // cap at 100 for browser perf

        const label = document.getElementById("merchant-scope-label");
        const scope = [];
        const region = document.getElementById("filter-region").value;
        const site = document.getElementById("filter-site").value;
        const bucket = document.getElementById("filter-bucket").value;
        if (region !== "all") scope.push("region=" + region);
        if (site !== "all") scope.push("site=" + site);
        if (bucket !== "all") scope.push("bucket=" + bucket);
        label.textContent = scope.length
            ? `— filtered: ${scope.join(", ")} · showing top ${Math.min(top.length, 100)} of ${sorted.length.toLocaleString()}`
            : `— top 100 of ${sorted.length.toLocaleString()} (filter to narrow)`;

        tbody.innerHTML = top.map(m => `
            <tr>
                <td>${escapeHtml(m.name)}</td>
                <td>${m.site}</td>
                <td>${m.bucket}</td>
                <td class="numeric">${fmt(m.now)}</td>
                <td class="numeric">${fmt(m.peak)}</td>
                <td class="numeric">${fmt(m.feb27)}</td>
                <td class="numeric" style="color: ${m.delta > 0 ? '#1a7a3a' : m.delta < 0 ? '#b00020' : '#6e6e73'}">${m.delta > 0 ? "+" : ""}${fmt(m.delta)}</td>
            </tr>
        `).join("");
    }
}

function escapeHtml(s) {
    if (s === null || s === undefined) return "";
    return String(s).replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
}

const dashboard = new Dashboard(DATA);
window.dashboard = dashboard;
</script>
</body>
</html>
"""

# Substitute the data payload
HTML = HTML.replace("__DATA_PLACEHOLDER__", data_json)

print(f"Writing {DST.name}...", flush=True)
DST.write_text(HTML, encoding="utf-8")
print(f"Done: {DST}  ({DST.stat().st_size/1024:.0f} KB)", flush=True)
print(f"\nOpen in browser:")
print(f"  start \"\" \"{DST}\"  (Windows)")
print(f"  open \"{DST}\"      (macOS)")
