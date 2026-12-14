/**
 * charts.js
 * ─────────
 * All Chart.js initialisation and update functions.
 * Reads from the shared state in filters.js (ALL_TREND, ALL_REGIONS).
 */

const REGION_COLORS = {
  "Northeast":  "#3b82f6",
  "West Coast": "#0891b2",
  "Midwest":    "#8b5cf6",
  "Southwest":  "#f59e0b",
  "Southeast":  "#0f766e",
  "Canada":     "#be123c",
  "UK":         "#22c55e",
  "Australia":  "#9333ea",
  "Europe":     "#6d28d9",
};

const TOOLTIP_DEFAULTS = {
  backgroundColor: "#1e1e1c",
  titleColor:      "#e8e6e1",
  bodyColor:       "#8a8880",
  borderColor:     "#2a2a27",
  borderWidth:     1,
  padding:         10,
  boxPadding:      4,
};

let charts = {};
let trendMetric = "loc_cube_util_pct";
let atRiskFilterActive = false;

const METRIC_LABELS = {
  loc_cube_util_pct: "Loc Cube Util %",
  loc_fill_pct:      "Loc Fill Rate %",
  product_cube_pct:  "Product Cube %",
  dist_SKUs_sum:     "SKUs (zonal)",
  Total_Sq_ft:       "Total Sq Ft",
  prod_density:      "Prod Density (Product cu ft / sq ft)",
};

function dc(id) {
  if (charts[id]) { charts[id].destroy(); delete charts[id]; }
}

function barColor(v) {
  return v >= 85 ? "#ef4444" : v >= 70 ? "#f59e0b" : "#22c55e";
}

function formatCube(v) {
  if (!v) return "—";
  return v >= 1e6 ? (v / 1e6).toFixed(2) + "M cu" : (v / 1000).toFixed(1) + "K cu";
}

// ── Delta badge helper ─────────────────────────────────────────────
function deltaBadge(current, previous, suffix = "%", invert = false) {
  if (previous == null || previous === 0) return "";
  const diff = current - previous;
  if (Math.abs(diff) < 0.05) return "";
  const positive = invert ? diff < 0 : diff > 0;
  const color = positive ? "#22c55e" : "#ef4444";
  const sign  = diff > 0 ? "+" : "";
  return `<span style="font-size:10px;font-weight:500;color:${color};margin-left:6px;" title="vs same day last week">${sign}${diff.toFixed(1)}${suffix} vs LW</span>`;
}

// ── KPI cards ─────────────────────────────────────────────────────
function updateKPIs(sites) {
  setText("kpiSites", sites.length);
  // Update KPI subtitles to show weighted average label

  // Weighted network average: sum(occupied) / sum(total) across filtered sites
  // Note: aggregate_site_week renames Total_cube_capacity_occupied → Occ_loc_cube
  const sumOccCube  = sites.reduce((a, b) => a + (b.Occ_loc_cube || 0), 0);
  const sumTotCube  = sites.reduce((a, b) => a + (b.Total_cube_capacity || 0), 0);
  const sumOccLocs  = sites.reduce((a, b) => a + (b.Occupied_reachable_locs || 0), 0);
  const sumTotLocs  = sites.reduce((a, b) => a + (b.Total_reachable_locs || 0), 0);
  const curLocCube  = sumTotCube > 0 ? (sumOccCube / sumTotCube) * 100 : 0;
  const curLocFill  = sumTotLocs > 0 ? (sumOccLocs / sumTotLocs) * 100 : 0;
  // AT-RISK uses loc_fill_pct (reachable space) — consistent with forecast panel
  const atRisk      = sites.filter(x => (x.loc_fill_pct ?? x.loc_cube_util_pct) >= 85).length;

  // Filter PREV_SITES to same sites as current filtered view
  const siteNames  = new Set(sites.map(s => s.SiteName));
  const prevFiltered = (PREV_SITES || []).filter(d => siteNames.has(d.SiteName));

  const riskActive = atRiskFilterActive ? "background:#ef444422;border-radius:4px;cursor:pointer;padding:2px 6px;" : "cursor:pointer;padding:2px 6px;border-radius:4px;";
  if (prevFiltered.length) {
    const pSumOccCube = prevFiltered.reduce((a, b) => a + (b.Occ_loc_cube || 0), 0);
    const pSumTotCube = prevFiltered.reduce((a, b) => a + (b.Total_cube_capacity || 0), 0);
    const pSumOccLocs = prevFiltered.reduce((a, b) => a + (b.Occupied_reachable_locs || 0), 0);
    const pSumTotLocs = prevFiltered.reduce((a, b) => a + (b.Total_reachable_locs || 0), 0);
    const prevLocCube = pSumTotCube > 0 ? (pSumOccCube / pSumTotCube) * 100 : null;
    const prevLocFill = pSumTotLocs > 0 ? (pSumOccLocs / pSumTotLocs) * 100 : null;
    const prevAtRisk  = prevFiltered.filter(d => ((d.loc_fill_pct ?? d.loc_cube_util_pct) || 0) >= 85).length;

    setHTML("kpiLocCube", curLocCube.toFixed(1) + "%" + deltaBadge(curLocCube, prevLocCube));
    setHTML("kpiLocFill", curLocFill.toFixed(1) + "%" + deltaBadge(curLocFill, prevLocFill));
    // At-risk delta shown as integer count change
    const riskDiff = atRisk - prevAtRisk;
    const riskDeltaHtml = riskDiff !== 0
      ? `<span style="font-size:10px;font-weight:500;color:${riskDiff > 0 ? "#ef4444" : "#22c55e"};margin-left:6px;">${riskDiff > 0 ? "+" : ""}${riskDiff}</span>`
      : "";
    setHTML("kpiRisk", `<span onclick="toggleAtRiskFilter()" style="${riskActive}" title="Click to filter at-risk sites">${atRisk}</span>` + riskDeltaHtml);
  } else {
    setText("kpiLocCube", curLocCube.toFixed(1) + "%");
    setText("kpiLocFill", curLocFill.toFixed(1) + "%");
    setHTML("kpiRisk", `<span onclick="toggleAtRiskFilter()" style="${riskActive}" title="Click to filter at-risk sites">${atRisk}</span>`);
  }

  setText("kpiOutside", sites.filter(x => x.has_outside_map).length);
  const sqft = sites.reduce((a, b) => a + (b.Total_Sq_ft || 0), 0);
  setText("kpiSqft", (sqft / 1e6).toFixed(1) + "M");

  // ── Network situation narrative — based on Loc Fill Rate (reachable space) ──
  const atCapacity = sites.filter(x => (x.loc_fill_pct ?? x.loc_cube_util_pct) >= 90).length;
  const critical   = sites.filter(x => (x.loc_fill_pct ?? x.loc_cube_util_pct) >= 85 && (x.loc_fill_pct ?? x.loc_cube_util_pct) < 90).length;
  const healthy    = sites.filter(x => (x.loc_fill_pct ?? x.loc_cube_util_pct) < 70).length;
  let headline = "";
  if (atCapacity >= 3) {
    headline = `⚠ ${atCapacity} sites at or above 90% fill rate — network is under significant pressure.`;
  } else if (atCapacity > 0 && critical > 0) {
    headline = `⚠ ${atCapacity} site${atCapacity>1?"s":""} at capacity · ${critical} in the critical zone — action needed.`;
  } else if (atCapacity > 0) {
    headline = `⚠ ${atCapacity} site${atCapacity>1?"s":""} at or above 90% fill rate.`;
  } else if (critical > 0) {
    headline = `${critical} site${critical>1?"s":""} approaching the 85% fill rate threshold — monitor closely.`;
  } else if (healthy >= Math.round(sites.length * 0.7)) {
    headline = `Network is healthy — ${healthy} of ${sites.length} sites below 70% fill rate.`;
  } else {
    headline = `${sites.length} sites tracked · network avg ${curLocFill.toFixed(1)}% Loc Fill Rate.`;
  }
  const narrativeEl = document.getElementById("networkNarrative");
  if (narrativeEl) narrativeEl.textContent = headline;
}

function setText(id, val) {
  const el = document.getElementById(id);
  if (el) el.textContent = val;
}

function setHTML(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

// ── At-Risk filter toggle ─────────────────────────────────────────
function toggleAtRiskFilter() {
  atRiskFilterActive = !atRiskFilterActive;
  applyFilters();
}

// ── Bar chart ─────────────────────────────────────────────────────
function updateBarChart(sites) {
  dc("bar");
  const displaySites = atRiskFilterActive ? sites.filter(s => (s.loc_fill_pct ?? s.loc_cube_util_pct) >= 85) : sites;

  const barMetric = document.getElementById("fMetric")?.value || "loc_cube_util_pct";
  const label     = METRIC_LABELS[barMetric] || barMetric;

  // Compute derived density metrics on the fly
  const sitesWithDensity = displaySites.map(s => ({
    ...s,
    prod_density: s.Total_Sq_ft > 0 ? +(s.Product_cube_stored / s.Total_Sq_ft).toFixed(2) : 0,
  }));
  const data = [...sitesWithDensity].sort((a, b) => (b[barMetric] || 0) - (a[barMetric] || 0));

  // Build prev week lookup by SiteName
  const prevMap = {};
  (PREV_SITES || []).forEach(p => { prevMap[p.SiteName] = p; });

  const title = document.getElementById("barTitle");
  if (title) title.textContent = atRiskFilterActive
    ? `${label} by Site — At-Risk Only (Loc Fill Rate ≥ 85%)`
    : `${label} by Site — Latest Snapshot`;

  const ctx = document.getElementById("cBar")?.getContext("2d");
  if (!ctx) return;

  const isPercent = ["loc_cube_util_pct", "loc_fill_pct", "product_cube_pct"].includes(barMetric);
  const isDensity = barMetric === "prod_density";

    charts.bar = new Chart(ctx, {
    type: "bar",
    data: {
      labels:   data.map(s => (s.SiteName || "").split(" ").slice(0, 2).join(" ")),
      datasets: [{
        label:           label,
        data:            data.map(s => s[barMetric] || 0),
        backgroundColor: data.map(s => isDensity
          ? (s.prod_density >= 5 ? "#8b5cf6" : s.prod_density >= 2 ? "#0891b2" : "#22c55e") + "cc"
          : barColor(s.loc_cube_util_pct) + "cc"),
        borderColor: data.map(s => isDensity
          ? (s.prod_density >= 5 ? "#8b5cf6" : s.prod_density >= 2 ? "#0891b2" : "#22c55e")
          : barColor(s.loc_cube_util_pct)),
        borderWidth: 1, borderRadius: 2,
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      onClick: (e, elements) => { if (elements.length) openSiteModal(data[elements[0].index].SiteName); },
      plugins: {
        legend: { display: false },
        tooltip: {
          ...TOOLTIP_DEFAULTS,
          callbacks: {
            title:  items => data[items[0].dataIndex].SiteName,
            label:  item  => {
              const s    = data[item.dataIndex];
              const prev = prevMap[s.SiteName];
              const diff = prev ? ((s.loc_cube_util_pct || 0) - (prev.loc_cube_util_pct || 0)) : null;
              const deltaStr = diff != null && Math.abs(diff) >= 0.05
                ? ` (${diff > 0 ? "+" : ""}${diff.toFixed(1)}% WoW)`  : "";
              const capD = s.Total_Sq_ft > 0 ? (s.Total_cube_capacity / s.Total_Sq_ft).toFixed(2) : "—";
              const occD  = s.Total_Sq_ft > 0 ? (s.Occ_loc_cube        / s.Total_Sq_ft).toFixed(2) : "—";
              const prodD = s.Total_Sq_ft > 0 ? (s.Product_cube_stored / s.Total_Sq_ft).toFixed(2) : "—";
              return [
                ` Loc Cube Util:  ${s.loc_cube_util_pct?.toFixed(1)}%${deltaStr}`,
                ` Loc Fill Rate:  ${s.loc_fill_pct?.toFixed(1)}%`,
                ` Product Cube %: ${s.product_cube_pct?.toFixed(1)}%`,
                ` Cap Density:    ${capD} cu ft/sq ft`,
                ` Occ Density:    ${occD} cu ft/sq ft`,
                ` Prod Density:   ${prodD} cu ft/sq ft`,
                ` Outside Map:    ${s.has_outside_map ? "⚠ YES (" + formatCube(s.Outside_map_cube) + ")" : "No"}`,
                ` Sellable Cube:  ${formatCube(s.Sellable_product_cube)}`,
                ` SKUs (zonal):   ${s.dist_SKUs_sum?.toLocaleString() ?? "—"}`,
              ];
            },
          },
        },
      },
      scales: {
        x: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, maxRotation: 55 }, grid: { color: "#2a2a27" } },
        y: {
          ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => isPercent ? v + "%" : isDensity ? v.toFixed(1) + " cu/sf" : v.toLocaleString() },
          grid: { color: "#2a2a27" },
          max:   (isPercent && barMetric !== "product_cube_pct") ? 100 : undefined,
          title: { display: true, text: label, color: "#5a5953", font: { size: 10 } },
        },
      },
    },
  });
}

// ── Trend chart ───────────────────────────────────────────────────
function setTrendMetric(metric, btn) {
  trendMetric = metric;
  document.querySelectorAll(".tab-btn").forEach(b => {
    b.style.borderColor = "var(--border)";
    b.style.background  = "var(--panel2)";
    b.style.color       = "var(--muted)";
  });
  btn.style.borderColor = "var(--blue)";
  btn.style.background  = "var(--blue-bg)";
  btn.style.color       = "var(--blue)";
  buildTrendChart();
}

function buildTrendChart() {
  dc("trend");
  const regions = [...new Set(ALL_TREND.map(d => d.regionname))].sort();
  const weeks   = [...new Set(ALL_TREND.map(d => d.weekstart))].sort();
  const label   = METRIC_LABELS[trendMetric] || trendMetric;

  // Track which region is isolated (null = all shown)
  if (!charts._trendIsolated) charts._trendIsolated = null;

  const datasets = regions.map(r => ({
    label:           r,
    data:            weeks.map(w => { const row = ALL_TREND.find(d => d.regionname === r && d.weekstart === w); return row ? row[trendMetric] : null; }),
    borderColor:     REGION_COLORS[r] || "#5a5953",
    backgroundColor: (REGION_COLORS[r] || "#5a5953") + "18",
    borderWidth: 2,
    pointRadius: 0,          // invisible normally
    pointHitRadius: 20,      // large invisible hit area
    pointHoverRadius: 5,     // visible dot on hover
    pointHoverBorderWidth: 2,
    tension: 0.3, spanGaps: true,
  }));

  const ctx = document.getElementById("cTrend")?.getContext("2d");
  if (!ctx) return;

  charts.trend = new Chart(ctx, {
    type: "line",
    data: { labels: weeks, datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: {
        mode: "index",        // show all regions at hovered x position
        intersect: false,     // trigger anywhere on vertical slice
        axis: "x",
      },
      plugins: {
        legend: {
          labels: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, boxWidth: 12 },
          onClick: (e, legendItem, legend) => {
            const chart   = legend.chart;
            const clicked = legendItem.text;
            const allVisible = chart.data.datasets.every((_, i) => chart.isDatasetVisible(i));
            const onlyThis   = chart.data.datasets.every((ds, i) =>
              ds.label === clicked ? chart.isDatasetVisible(i) : !chart.isDatasetVisible(i)
            );

            if (e.native?.ctrlKey || e.native?.metaKey) {
              // Ctrl+click — toggle this region on/off while keeping others
              const cur = chart.isDatasetVisible(chart.data.datasets.findIndex(ds => ds.label === clicked));
              chart.data.datasets.forEach((ds, i) => {
                if (ds.label === clicked) chart.setDatasetVisibility(i, !cur);
              });
            } else if (allVisible || onlyThis) {
              // All shown, or already isolated — isolate this one
              chart.data.datasets.forEach((ds, i) =>
                chart.setDatasetVisibility(i, ds.label === clicked)
              );
            } else {
              // Some subset shown — restore all
              chart.data.datasets.forEach((_, i) => chart.setDatasetVisibility(i, true));
            }
            chart.update();
          },
        },
        tooltip: {
          ...TOOLTIP_DEFAULTS,
          mode: "index",
          intersect: false,
          callbacks: {
            title: items => items[0]?.label || "",
            label: item => {
              if (item.raw == null) return null;
              return ` ${item.dataset.label}: ${item.raw.toFixed(1)}%`;
            },
          },
          itemSort: (a, b) => (b.raw ?? 0) - (a.raw ?? 0),  // sort highest first
        },
      },
      scales: {
        x: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, maxTicksLimit: 8 }, grid: { color: "#2a2a27" } },
        y: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => v + "%" }, grid: { color: "#2a2a27" },
             title: { display: true, text: label, color: "#5a5953", font: { size: 10 } } },
      },
    },
  });
}

// ── Scatter chart ─────────────────────────────────────────────────
function updateScatterChart(sites) {
  dc("scatter");

  const validSites = sites.filter(s => s.Total_Sq_ft > 0 && s.loc_cube_util_pct != null);
  const maxSqft    = Math.max(...validSites.map(s => s.Total_Sq_ft), 1);
  const regions    = [...new Set(validSites.map(s => s.regionname))];

  const datasets = regions.map(r => {
    const col = REGION_COLORS[r] || "#5a5953";
    const pts  = validSites.filter(s => s.regionname === r);
    return {
      label: r,
      type:  "bubble",
      data:  pts.map(s => ({
        x: s.Total_Sq_ft,
        y: s.loc_cube_util_pct,
        // Bubble radius scaled by sq ft relative to largest site
        r: Math.max(5, Math.sqrt(s.Total_Sq_ft / maxSqft) * 28),
        s,
      })),
      // Colour by util tier (matches bar chart logic), border = region colour
      backgroundColor: pts.map(s => barColor(s.loc_cube_util_pct) + "99"),
      borderColor:     pts.map(s => barColor(s.loc_cube_util_pct)),
      borderWidth: 1.5,
      // Keep region in legend via a subtle ring
      hoverBorderColor: col,
      hoverBorderWidth: 3,
    };
  });

  const ctx = document.getElementById("cScatter")?.getContext("2d");
  if (!ctx) return;

  charts.scatter = new Chart(ctx, {
    type: "bubble", data: { datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      onClick: (e, elements) => {
        if (elements.length) openSiteModal(elements[0].element.$context.raw.s.SiteName);
      },
      plugins: {
        legend: {
          labels: {
            color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, boxWidth: 12,
            // Show region colour in legend via a custom colour getter
            generateLabels: chart => regions.map((r, i) => ({
              text:            r,
              fillStyle:       (REGION_COLORS[r] || "#5a5953") + "88",
              strokeStyle:     REGION_COLORS[r] || "#5a5953",
              lineWidth:       1.5,
              datasetIndex:    i,
              hidden:          !chart.isDatasetVisible(i),
            })),
          },
          onClick: (e, legendItem, legend) => {
            const chart      = legend.chart;
            const clicked    = legendItem.text;
            const allVisible = chart.data.datasets.every((_, i) => chart.isDatasetVisible(i));
            const onlyThis   = chart.data.datasets.every((ds, i) =>
              ds.label === clicked ? chart.isDatasetVisible(i) : !chart.isDatasetVisible(i)
            );
            if (e.native?.ctrlKey || e.native?.metaKey) {
              const idx = chart.data.datasets.findIndex(ds => ds.label === clicked);
              chart.setDatasetVisibility(idx, !chart.isDatasetVisible(idx));
            } else if (allVisible || onlyThis) {
              chart.data.datasets.forEach((ds, i) =>
                chart.setDatasetVisibility(i, ds.label === clicked)
              );
            } else {
              chart.data.datasets.forEach((_, i) => chart.setDatasetVisibility(i, true));
            }
            chart.update();
          },
        },
        tooltip: {
          ...TOOLTIP_DEFAULTS,
          callbacks: {
            title: () => "",
            label: item => {
              const s = item.raw.s;
              return [
                ` ${s.SiteName}  [${s.regionname}]`,
                ` ──────────────────────`,
                ` Loc Cube Util:  ${s.loc_cube_util_pct?.toFixed(1)}%`,
                ` Loc Fill Rate:  ${s.loc_fill_pct?.toFixed(1)}%`,
                ` Product Cube:   ${s.product_cube_pct?.toFixed(1)}%`,
                ` Sq Ft:          ${s.Total_Sq_ft?.toLocaleString()}`,
                ` Outside Map:    ${s.has_outside_map ? "⚠ YES" : "No"}`,
                ` Click to drill in →`,
              ];
            },
          },
        },
      },
      scales: {
        x: {
          ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => (v/1000).toFixed(0) + "K" },
          grid: { color: "#2a2a27" },
          title: { display: true, text: "Total Sq Ft", color: "#5a5953", font: { size: 10 } },
        },
        y: {
          min: 0, max: 100,
          ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => v + "%" },
          grid: { color: "#2a2a27" },
          title: { display: true, text: "Loc Cube Util %", color: "#5a5953", font: { size: 10 } },
        },
      },
    },
  });
}

// ── Region chart ──────────────────────────────────────────────────
function buildRegionChart() {
  dc("region");
  const ctx = document.getElementById("cRegion")?.getContext("2d");
  if (!ctx) return;
  charts.region = new Chart(ctx, {
    type: "bar",
    data: {
      labels:   ALL_REGIONS.map(r => r.regionname),
      datasets: [
        { type: "bar",  label: "Loc Cube Util %", data: ALL_REGIONS.map(r => r.med_loc_cube_util),
          backgroundColor: ALL_REGIONS.map(r => (REGION_COLORS[r.regionname] || "#5a5953") + "cc"), borderRadius: 2, yAxisID: "y" },
        { type: "line", label: "Loc Fill Rate %", data: ALL_REGIONS.map(r => r.med_loc_fill),
          borderColor: "#1a1a18", backgroundColor: "transparent", borderWidth: 2,
          pointRadius: 4, pointBackgroundColor: "#1a1a18", tension: 0.2, yAxisID: "y" },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, boxWidth: 12 } },
        tooltip: { ...TOOLTIP_DEFAULTS, callbacks: { afterBody: items => {
          const r = ALL_REGIONS[items[0].dataIndex];
          return [`Sites: ${r.sites}`, `Outside-map sites: ${r.outside_map_sites}`, `Median Product Cube %: ${r.med_product_cube}%`];
        }}},
      },
      scales: {
        x: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" } }, grid: { color: "#2a2a27" } },
        y: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => v + "%" }, grid: { color: "#2a2a27" }, max: 100 },
      },
    },
  });
}

// ── Histogram ─────────────────────────────────────────────────────
function buildHistChart() {
  dc("hist");
  const bins   = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100];
  const labels = bins.slice(0, -1).map((b, i) => `${b}–${bins[i + 1]}`);
  const cubeCount = new Array(bins.length - 1).fill(0);
  const fillCount = new Array(bins.length - 1).fill(0);

  ALL_SITES.forEach(s => {
    for (let i = 0; i < bins.length - 1; i++) {
      if (s.loc_cube_util_pct >= bins[i] && s.loc_cube_util_pct < bins[i + 1]) { cubeCount[i]++; break; }
    }
    for (let i = 0; i < bins.length - 1; i++) {
      if (s.loc_fill_pct >= bins[i] && s.loc_fill_pct < bins[i + 1]) { fillCount[i]++; break; }
    }
  });

  const ctx = document.getElementById("cHist")?.getContext("2d");
  if (!ctx) return;
  charts.hist = new Chart(ctx, {
    type: "bar",
    data: { labels, datasets: [
      { label: "Loc Cube Util %", data: cubeCount, backgroundColor: "#22c55e55", borderColor: "#22c55e", borderWidth: 1, borderRadius: 2 },
      { label: "Loc Fill Rate %", data: fillCount, backgroundColor: "#3b82f655", borderColor: "#3b82f6", borderWidth: 1, borderRadius: 2 },
    ]},
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, boxWidth: 10 } },
        tooltip: { ...TOOLTIP_DEFAULTS },
      },
      scales: {
        x: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, maxRotation: 45 }, grid: { color: "#2a2a27" } },
        y: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" } }, grid: { color: "#2a2a27" },
             title: { display: true, text: "# Sites", color: "#5a5953", font: { size: 10 } } },
      },
    },
  });
}

// ── Contract / Exit Risk Radar ────────────────────────────────────
function buildContractChart() {
  dc("contract");
  const ctx = document.getElementById("cContract")?.getContext("2d");
  if (!ctx) return;

  const today   = new Date();
  const sites   = ALL_SITES.filter(s => s.CloseOrContractEndDate && s.CloseOrContractEndDate !== "None");

  if (!sites.length) {
    ctx.font = "13px IBM Plex Mono";
    ctx.fillStyle = "#9ca3af";
    ctx.textAlign = "center";
    ctx.fillText("No contract date data available", ctx.canvas.width / 2, 140);
    return;
  }

  // Urgency colour: red <90d, amber 90-180d, green >180d, grey = past
  function urgencyColor(dateStr) {
    const d    = new Date(dateStr);
    const days = (d - today) / (1000 * 60 * 60 * 24);
    if (days < 0)   return "#9ca3af";   // already expired
    if (days <= 90) return "#ef4444";   // critical
    if (days <= 180) return "#f59e0b";  // watch
    return "#22c55e";                   // healthy
  }

  function urgencyLabel(dateStr) {
    const days = (new Date(dateStr) - today) / (1000 * 60 * 60 * 24);
    if (days < 0)    return "Expired";
    if (days <= 90)  return "Critical (≤90d)";
    if (days <= 180) return "Watch (≤180d)";
    return "OK (>180d)";
  }

  const maxSqft = Math.max(...sites.map(s => s.Total_Sq_ft || 0), 1);

  const dataset = {
    label: "Sites",
    data: sites.map(s => ({
      x: new Date(s.CloseOrContractEndDate).getTime(),
      y: s.loc_cube_util_pct || 0,
      r: Math.max(5, Math.sqrt((s.Total_Sq_ft || 0) / maxSqft) * 28),
      s,
    })),
    backgroundColor: sites.map(s => urgencyColor(s.CloseOrContractEndDate) + "99"),
    borderColor:     sites.map(s => urgencyColor(s.CloseOrContractEndDate)),
    borderWidth: 1.5,
  };

  // Vertical line at today
  const todayLine = {
    id: "todayLine",
    afterDraw(chart) {
      const { ctx: c, scales: { x, y } } = chart;
      const xPos = x.getPixelForValue(today.getTime());
      c.save();
      c.beginPath();
      c.moveTo(xPos, y.top);
      c.lineTo(xPos, y.bottom);
      c.strokeStyle = "#5a5953";
      c.lineWidth = 1;
      c.setLineDash([4, 4]);
      c.stroke();
      c.fillStyle = "#5a5953";
      c.font = "9px IBM Plex Mono";
      c.fillText("Today", xPos + 4, y.top + 10);
      c.restore();
    }
  };

  charts.contract = new Chart(ctx, {
    type: "bubble",
    data: { datasets: [dataset] },
    options: {
      responsive: true, maintainAspectRatio: false,
      onClick: (e, elements) => { if (elements.length) openSiteModal(elements[0].element.$context.raw.s.SiteName); },
      plugins: {
        legend: { display: false },
        tooltip: {
          ...TOOLTIP_DEFAULTS,
          callbacks: {
            label: item => {
              const s    = item.raw.s;
              const days = Math.round((new Date(s.CloseOrContractEndDate) - today) / (1000 * 60 * 60 * 24));
              const risk = days < 0 ? "Expired — review" : days <= 90 ? "⚠ Critical — act now" : days <= 180 ? "Watch — plan renewal" : "Healthy";
              return [
                ` ${s.SiteName}  [${s.regionname}]`,
                ` ─────────────────────────`,
                ` Contract end: ${s.CloseOrContractEndDate?.split("T")[0]}`,
                ` ${days > 0 ? days + "d away" : Math.abs(days) + "d ago"}  ·  ${risk}`,
                ` ─────────────────────────`,
                ` Loc Cube Util: ${s.loc_cube_util_pct?.toFixed(1)}%`,
                ` Loc Fill Rate: ${s.loc_fill_pct?.toFixed(1)}%`,
                ` Sq Ft:         ${s.Total_Sq_ft?.toLocaleString()}`,
                ` Click to open site detail →`,
              ];
            },
            title: () => "",
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          ticks: {
            color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" },
            callback: v => new Date(v).toLocaleDateString("en-US", { month: "short", year: "2-digit" }),
            maxTicksLimit: 12,
          },
          grid: { color: "#2a2a27" },
          title: { display: true, text: "Contract / Close Date", color: "#5a5953", font: { size: 10 } },
        },
        y: {
          min: 0, max: 100,
          ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => v + "%" },
          grid: { color: "#2a2a27" },
          title: { display: true, text: "Loc Cube Util %", color: "#5a5953", font: { size: 10 } },
        },
      },
    },
    plugins: [todayLine],
  });
}

// ── Site Drill-Down Modal ─────────────────────────────────────────
let modalMetric = "loc_cube_util_pct";
let modalSite   = null;

function openSiteModal(siteName) {
  modalSite = siteName;
  const s   = ALL_SITES.find(x => x.SiteName === siteName);
  if (!s) return;

  // Header
  document.getElementById("modalSiteName").textContent = s.SiteName;
  document.getElementById("modalSiteMeta").textContent =
    [s.regionname, s.FulfillmentCenterTypeDesc, s.Country, s.SC_status].filter(Boolean).join(" · ");

  // KPI pills
  const _cdate = s.CloseOrContractEndDate && s.CloseOrContractEndDate !== "None"
    ? String(s.CloseOrContractEndDate).split("T")[0] : null;
  const contractInfo = _cdate ? ` · Contract ends: ${_cdate}` : "";
  // Compute total occupied + created locs for this site from SITE_HISTORY latest week
  const siteLatestHist = SITE_HISTORY.filter(d => d.SiteName === siteName);
  const latestWeek     = siteLatestHist.length
    ? siteLatestHist.reduce((a,b) => a.weekstart > b.weekstart ? a : b).weekstart : null;
  const latestHistRows = siteLatestHist.filter(d => d.weekstart === latestWeek);
  const totalOccLocs   = latestHistRows.reduce((s,r) => s + (r.Occupied_locs_total || 0), 0);
  const totalCreLocs   = latestHistRows.reduce((s,r) => s + (r.Created_locs        || 0), 0);
  const locsDisplay    = totalCreLocs > 0
    ? `${Math.round(totalOccLocs).toLocaleString()} / ${Math.round(totalCreLocs).toLocaleString()}`
    : "—";

  document.getElementById("modalKpis").innerHTML = [
    { label: "Loc Cube Util",    value: (s.loc_cube_util_pct?.toFixed(1) ?? "—") + "%", color: barColor(s.loc_cube_util_pct), tip: "Cube occupied ÷ total cube capacity. Primary space metric. ≥85% = critical." },
    { label: "Loc Fill Rate",    value: (s.loc_fill_pct?.toFixed(1)      ?? "—") + "%", color: "#3b82f6",                     tip: "Occupied reachable locations ÷ total reachable locations. Can diverge from Cube Util if SKU mix is uneven (e.g. many small items in pallets)." },
    { label: "Product Cube %",   value: (s.product_cube_pct?.toFixed(1)  ?? "—") + "%", color: "#8b5cf6",                     tip: "Product cube stored ÷ sellable cube. Excludes packaging material. Lower than Loc Cube Util = empty space within occupied locations." },
    { label: "Sellable Cube",    value: formatCube(s.Sellable_product_cube),              color: "#0f766e",                    tip: "Total cube available for product storage. Excludes aisles, staging, dock areas." },
    { label: "Total Sq Ft",      value: s.Total_Sq_ft ? s.Total_Sq_ft.toLocaleString() : "—", color: "#f59e0b",               tip: "Total warehouse floor area in sq ft including all zones." },
    { label: "SKUs (zonal)",     value: s.dist_SKUs_sum?.toLocaleString() ?? "—",         color: "#374151",                    tip: "Distinct SKUs stored at this site this week, summed across all location zones." },
    { label: "Occ / Total Locs", value: locsDisplay,                                      color: "#0f766e",                    tip: "Occupied locations ÷ total created locations. Denominator includes all created bin/shelf/pallet slots." },
  ].map(k => `
    <div style="background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;padding:8px 14px;min-width:120px;cursor:help;" title="${k.tip || ""}">
      <div style="font-size:9px;color:#8a8880;font-family:'IBM Plex Mono',monospace;text-transform:uppercase;margin-bottom:2px;">${k.label}</div>
      <div style="font-size:16px;font-weight:700;color:${k.color};">${k.value}</div>
    </div>`).join("") + `<div style="font-size:10px;color:#8a8880;align-self:center;font-family:'IBM Plex Mono',monospace;">${contractInfo}</div>`;

  // Capability badges
  const caps = [
    { key: "WC_TempControl_flag", label: "❄ Temp Control", color: "#0891b2" },
    { key: "WC_DG_flag",          label: "⚡ DG",           color: "#f59e0b" },
    { key: "WC_Haz_flag",         label: "☣ Haz",          color: "#ef4444" },
    { key: "WC_B2B_flag",         label: "🏭 B2B",          color: "#8b5cf6" },
    { key: "GMP_GFSI_flag",       label: "✓ GMP/GFSI",     color: "#22c55e" },
  ];
  const capHtml = caps
    .filter(c => s[c.key] && s[c.key] !== "No" && s[c.key] !== "-" && s[c.key] !== "no")
    .map(c => `<span style="display:inline-block;background:${c.color}18;border:1px solid ${c.color}44;
      color:${c.color};border-radius:3px;padding:2px 8px;font-size:10px;font-family:'IBM Plex Mono',monospace;
      font-weight:600;">${c.label}: ${s[c.key]}</span>`).join("");
  const capDiv = document.getElementById("modalCaps");
  if (capDiv) capDiv.innerHTML = capHtml || "<span style='color:#5a5953;font-size:10px;font-family:IBM Plex Mono,monospace;'>No special capabilities</span>";

  // Reset to trend tab on open
  _modalActiveTab = "trend";
  document.getElementById("modalTrendPanel").style.display    = "block";
  document.getElementById("modalMerchantsPanel").style.display = "none";
  document.getElementById("modalAccuracyPanel").style.display  = "none";
  document.querySelectorAll("#siteModal .tab-btn").forEach(b => {
    b.style.borderColor = "var(--border)";
    b.style.background  = "var(--panel2)";
    b.style.color       = "var(--muted)";
  });
  const mTab1 = document.getElementById("mTab1");
  if (mTab1) { mTab1.style.borderColor="var(--blue)"; mTab1.style.background="var(--blue-bg)"; mTab1.style.color="var(--blue)"; }
  document.getElementById("siteModal").style.display = "flex";
  renderModalTrend();
  // Kick off WRO fetch in background; re-render trend tab once data arrives
  // so WRO-adjusted line appears even if WRO wasn't pre-loaded
  if (!_inboundWroData) {
    loadInboundWro().then(() => {
      if (modalSite === siteName) renderModalTrend();
    });
  }
}

function closeModal() {
  document.getElementById("siteModal").style.display = "none";
  _modalTrendRendering = false;
  _modalMerchantUid = null;   // reset drill state so next open lands on the list
  if (charts.modalTrend)    { charts.modalTrend.destroy();    delete charts.modalTrend; }
  if (charts.accuracyTrend) { charts.accuracyTrend.destroy(); delete charts.accuracyTrend; }
}

// ── Modal tab switcher (trend vs merchants) ───────────────────────
let _modalActiveTab = "trend";

function setModalTab(tab, btn) {
  _modalActiveTab = tab;
  // Reset all tab buttons (safe here — this IS the tab-level switcher)
  document.querySelectorAll("#siteModal .tab-btn").forEach(b => {
    b.style.borderColor = "var(--border)";
    b.style.background  = "var(--panel2)";
    b.style.color       = "var(--muted)";
  });
  btn.style.borderColor = "var(--blue)";
  btn.style.background  = "var(--blue-bg)";
  btn.style.color       = "var(--blue)";

  // Show/hide panels
  document.getElementById("modalTrendPanel").style.display     = tab === "trend"     ? "block" : "none";
  document.getElementById("modalMerchantsPanel").style.display = tab === "merchants" ? "block" : "none";
  const _pipPanel = document.getElementById("modalPipelinesPanel");
  if (_pipPanel) _pipPanel.style.display                       = tab === "pipelines" ? "block" : "none";
  document.getElementById("modalAccuracyPanel").style.display  = tab === "accuracy"  ? "block" : "none";

  if (tab === "merchants") {
    renderModalMerchants();
  } else if (tab === "pipelines") {
    renderModalPipelines();
  } else if (tab === "accuracy") {
    renderAccuracyPanel();
  } else if (tab === "trend") {
    // Returning to trend — destroy stale chart and re-render with fresh canvas dimensions
    if (charts.modalTrend) { charts.modalTrend.destroy(); delete charts.modalTrend; }
    requestAnimationFrame(() => requestAnimationFrame(() => renderModalTrend()));
  }
}

// State: when set, renderModalMerchants shows per-merchant drill instead of list
let _modalMerchantUid = null;
// Lazy caches for the per-merchant drill
let _forecastTsCache = null;
let _unitForecastMerchantCache = null;

function renderModalMerchants() {
  // Drill view takes over the panel when a merchant is selected
  if (_modalMerchantUid != null) {
    renderModalMerchantDrill(_modalMerchantUid);
    return;
  }
  const panel = document.getElementById("modalMerchantsPanel");
  if (!panel || !modalSite) return;
  // Forecast data loaded async separately — render works with or without it

  // TypeId → location type grouping
  // Bins: 1,6,10,11  Shelves: 3,7  Half-pallets: 4  Pallets: 2,5,8,9
  const BIN_TYPES        = new Set([1, 6, 10, 11]);
  const SHELF_TYPES      = new Set([3, 7]);
  const HALF_PAL_TYPES   = new Set([4]);
  const PALLET_TYPES     = new Set([2, 5, 8, 9]);

  const fmt = n => Math.round(n).toLocaleString();

  const siteData = (USER_SITE_HISTORY || []).filter(d => d.SiteName === modalSite);
  if (!siteData.length) {
    panel.innerHTML = `<div style="padding:40px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">
      No merchant data available — hit Refresh to load live data</div>`;
    return;
  }

  const dates      = [...new Set(siteData.map(d => d.weekstart))].sort();
  const latestDate = dates[dates.length - 1];

  // Find closest available date to exactly 7 days before latestDate (±1 day tolerance)
  const latestMs  = new Date(latestDate).getTime();
  const target7d  = latestMs - 7 * 24 * 60 * 60 * 1000;
  const prevDate  = dates.reduce((best, d) => {
    const diff = Math.abs(new Date(d).getTime() - target7d);
    if (diff <= 86400000) { // within ±1 day
      return (!best || diff < Math.abs(new Date(best).getTime() - target7d)) ? d : best;
    }
    return best;
  }, null);

  const latestRows = siteData.filter(d => d.weekstart === latestDate);
  const prevRows   = prevDate ? siteData.filter(d => d.weekstart === prevDate) : [];

  // prev cube + loc breakdown per merchant
  const prevMap = {};
  prevRows.forEach(r => {
    const uid = r.UserId;
    if (!prevMap[uid]) prevMap[uid] = { cube: 0, bins: 0, shelves: 0, halfPals: 0, pallets: 0, totalLocs: 0 };
    prevMap[uid].cube      += r.Product_cube_stored || 0;
    prevMap[uid].totalLocs += r.loc_count || 0;
    const locs = r.loc_count || 0;
    const tid  = r.TypeId;
    if (BIN_TYPES.has(tid))          prevMap[uid].bins     += locs;
    else if (SHELF_TYPES.has(tid))   prevMap[uid].shelves  += locs;
    else if (HALF_PAL_TYPES.has(tid))prevMap[uid].halfPals += locs;
    else if (PALLET_TYPES.has(tid))  prevMap[uid].pallets  += locs;
  });

  // Roll up by UserId — cube/units/skus + actual loc_count per TypeId
  const byMerchant = {};
  latestRows.forEach(r => {
    const uid = r.UserId;
    if (!byMerchant[uid]) byMerchant[uid] = { cube: 0, units: 0, skus: 0, bins: 0, shelves: 0, halfPals: 0, pallets: 0, totalLocs: 0 };
    const m   = byMerchant[uid];
    m.cube      += r.Product_cube_stored || 0;
    m.units     += r.units_stored        || 0;
    m.skus      += r.dist_SKUs           || 0;
    m.totalLocs += r.loc_count           || 0;
    const locs = r.loc_count || 0;
    const tid  = r.TypeId;
    if (BIN_TYPES.has(tid))          m.bins     += locs;
    else if (SHELF_TYPES.has(tid))   m.shelves  += locs;
    else if (HALF_PAL_TYPES.has(tid))m.halfPals += locs;
    else if (PALLET_TYPES.has(tid))  m.pallets  += locs;
  });

  const ranked = Object.entries(byMerchant)
    .map(([uid, v]) => ({
      uid: +uid, ...v,
      prev:           prevMap[uid]?.cube      || 0,
      prevBins:       prevMap[uid]?.bins      || 0,
      prevShelves:    prevMap[uid]?.shelves   || 0,
      prevHalfPals:   prevMap[uid]?.halfPals  || 0,
      prevPallets:    prevMap[uid]?.pallets   || 0,
      prevTotalLocs:  prevMap[uid]?.totalLocs || 0,
    }))
    .sort((a, b) => b.cube - a.cube)
    .slice(0, 15);

  const totalCube = ranked.reduce((s, r) => s + r.cube, 0);
  const top2pct   = ranked.length >= 2
    ? ((ranked[0].cube + ranked[1].cube) / totalCube * 100).toFixed(0) : null;

  const segColors = {
    "SMB": "#3b82f6", "Mid-Market": "#8b5cf6", "Enterprise": "#0f766e",
    "Strategic": "#f59e0b", "TikTok": "#e11d48", "Micro": "#0891b2",
    "Small": "#6366f1", "—": "#9ca3af"
  };

  let warningHtml = "";
  if (top2pct && +top2pct >= 60) {
    warningHtml = `<div style="background:rgba(239,68,68,0.1);border:1px solid #fca5a5;border-radius:4px;padding:8px 12px;
      margin-bottom:12px;font-size:11px;color:#ef4444;font-family:IBM Plex Mono,monospace;">
      ⚠️ Concentration risk: top 2 merchants own <strong>${top2pct}%</strong> of cube at this site
    </div>`;
  }

  const rows = ranked.map((r, i) => {
    const m      = getMerchant(r.uid);
    const name   = m.CompanyName || `User ${r.uid}`;
    const seg    = m.Fin_segment || "—";
    const segCol = segColors[seg] || "#5a5953";
    const ipp    = m.Ipp_flag === "IPP"
      ? `<span style="background:rgba(245,158,11,0.1);color:#f59e0b;border:1px solid rgba(245,158,11,0.3);border-radius:2px;
          padding:1px 5px;font-size:9px;font-weight:600;margin-left:4px;">IPP</span>` : "";
    const pct    = totalCube > 0 ? (r.cube / totalCube * 100).toFixed(1) : 0;
    const delta  = r.prev > 0 ? r.cube - r.prev : null;
    const dHtml  = delta !== null
      ? `<span style="font-size:9px;color:${delta >= 0 ? "#ef4444" : "#22c55e"};margin-left:3px;">
          ${delta >= 0 ? "▲" : "▼"} ${fmt(Math.abs(delta))}</span>` : "";
    const barW   = Math.max(2, +pct);

    // Location type breakdown with ▲▼ deltas vs prior period
    // Use raw totalLocs (from m.totalLocs) as the authoritative count — it includes ALL TypeIds.
    // The bucketed sum (bins + shelves + pallets) silently drops any TypeId not in the three sets.
    const totalLocs     = r.totalLocs || (r.bins + r.shelves + r.pallets);
    const prevTotalLocs = r.prevTotalLocs || (r.prevBins + r.prevShelves + r.prevPallets);
    const hasPrevLoc    = prevDate && prevTotalLocs > 0;

    const fmtLocDelta = (curr, prev) => {
      if (!hasPrevLoc) return "";
      const d = curr - prev;
      if (d === 0) return "";
      const col = d > 0 ? "#ef4444" : "#22c55e";
      return `<span style="color:${col};font-size:8px;margin-left:2px;">${d > 0 ? "▲" : "▼"}${fmt(Math.abs(d))}</span>`;
    };

    const totalDelta = hasPrevLoc ? totalLocs - prevTotalLocs : null;
    const totalDeltaHtml = totalDelta !== null && totalDelta !== 0
      ? `<span style="color:${totalDelta > 0 ? '#ef4444' : '#22c55e'};font-size:8px;margin-left:3px;">${totalDelta > 0 ? "▲" : "▼"}${fmt(Math.abs(totalDelta))}</span>`
      : "";

    // Cube-density tooltip
    const cubePerLoc     = totalLocs     > 0 ? (r.cube / totalLocs).toFixed(1)     : null;
    const prevCubePerLoc = prevTotalLocs > 0 ? (r.prev / prevTotalLocs).toFixed(1) : null;
    const densityTip     = cubePerLoc
      ? `title="Cube density: ${cubePerLoc} cu/loc${prevCubePerLoc ? ` vs ${prevCubePerLoc} cu/loc last week` : ''}"`
      : '';

    // 4-type location breakdown grid
    const locTypes = [
      { label: 'Bins',    val: r.bins,     prev: r.prevBins     },
      { label: 'Shelves', val: r.shelves,  prev: r.prevShelves  },
      { label: 'H-Pal',  val: r.halfPals, prev: r.prevHalfPals },
      { label: 'Pallets', val: r.pallets,  prev: r.prevPallets  },
    ].filter(t => t.val > 0);

    const locHtml = locTypes.length ? `
      <div style="margin-top:4px;display:flex;flex-wrap:wrap;gap:4px 8px;" ${densityTip}>
        <span style="font-size:9px;color:#6a6860;font-family:IBM Plex Mono,monospace;white-space:nowrap;">
          ${fmt(totalLocs)} locs${totalDeltaHtml}
        </span>
        ${locTypes.map(t => {
          const d = hasPrevLoc ? t.val - t.prev : null;
          const dHtml = d !== null && d !== 0
            ? `<span style="font-size:8px;color:${d>0?'#ef4444':'#22c55e'};margin-left:1px;">${d>0?'▲':'▼'}${fmt(Math.abs(d))}</span>`
            : '';
          return `<span style="font-size:9px;font-family:IBM Plex Mono,monospace;white-space:nowrap;">
            <span style="color:#5a5953;">${t.label}</span>
            <span style="color:#8a8880;font-weight:600;margin-left:2px;">${fmt(t.val)}</span>${dHtml}
          </span>`;
        }).join('')}
      </div>` : "";



    return `<tr style="border-bottom:1px solid #1e1e1c;cursor:pointer;" onclick="openMerchantDrill(${r.uid})" onmouseover="this.style.background='#1e1e1c'" onmouseout="this.style.background=''">
      <td style="padding:7px 6px;font-size:11px;color:#8a8880;font-family:IBM Plex Mono,monospace;width:18px;">${i+1}</td>
      <td style="padding:7px 6px;font-size:12px;font-weight:600;color:#e8e6e1;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
        ${name}${ipp}
        <div style="font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;">${m.Parent_Account && m.Parent_Account !== 'No parent' ? '↳ ' + m.Parent_Account : ''}</div>
      </td>
      <td style="padding:7px 6px;white-space:nowrap;">
        <span style="background:${segCol}18;color:${segCol};border:1px solid ${segCol}44;border-radius:2px;
          padding:1px 6px;font-size:9px;font-family:IBM Plex Mono,monospace;font-weight:600;">${seg}</span>
      </td>
      <td style="padding:7px 6px;font-size:11px;font-family:IBM Plex Mono,monospace;text-align:right;white-space:nowrap;">
        ${fmt(r.cube)} cu ${dHtml}
      </td>
      <td style="padding:7px 6px;width:90px;">
        <div style="background:#2a2a27;border-radius:2px;height:6px;width:80px;">
          <div style="background:${barW > 30 ? '#ef4444' : barW > 15 ? '#f59e0b' : '#22c55e'};height:6px;border-radius:2px;width:${Math.min(barW,100)}%;"></div>
        </div>
        <div style="font-size:9px;color:#8a8880;font-family:IBM Plex Mono,monospace;text-align:right;">${pct}%</div>
      </td>
      <td style="padding:7px 6px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;white-space:nowrap;">
        ${fmt(r.units)} units
        ${locHtml}
      </td>
    </tr>`;
  }).join("");

  panel.innerHTML = `
    <div style="margin-bottom:8px;font-size:10px;color:#5a5953;font-family:IBM Plex Mono,monospace;">
      Top merchants by cube · as of ${latestDate} · ▲▼ vs ${prevDate || "no prior date"}
    </div>
    ${warningHtml}
    <div style="max-height:340px;overflow-y:auto;">
      <table style="width:100%;border-collapse:collapse;">
        <thead>
          <tr style="border-bottom:1px solid #2a2a27;">
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">#</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">MERCHANT</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;" title="Financial segment: SMB / Mid-Market / Enterprise / Strategic / TikTok · IPP = Inbound Processing Priority flag">SEGMENT</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:right;font-weight:500;" title="Product cube stored at this site this week · ▲▼ = change vs prior 7 days">CUBE ▲▼</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;" title="This merchant's cube as % of top-15 merchants' combined cube at this site">SHARE</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;" title="Units stored · location breakdown: Bins (small slots) · Shelves (medium) · H-Pal (half-pallet, 30 cu ft) · Pallets (60 cu ft) · ▲▼ = change vs prior week">UNITS · BINS / SHELVES / H-PAL / PALLETS ▲▼</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}

// ── Per-merchant drill: Current pallets + Inbound + Outbound ──────────────
// Triggered by clicking a merchant row in the Merchants tab.
function openMerchantDrill(uid) {
  _modalMerchantUid = +uid;
  renderModalMerchantDrill(uid);
}
function closeMerchantDrill() {
  _modalMerchantUid = null;
  renderModalMerchants();
}
function _loadForecastTs() {
  if (_forecastTsCache) return Promise.resolve(_forecastTsCache);
  return fetch('/api/forecast-ts')
    .then(r => r.ok ? r.json() : null)
    .then(j => { _forecastTsCache = j; return j; })
    .catch(() => null);
}
// Per-(fc_id,user_id) slice cache so each merchant drill fetches ~5KB instead
// of the full ~200MB sheet. Keyed on `${fc}::${uid}`. Cache is per-session.
const _ufmSliceCache = new Map();
function _loadUnitForecastMerchant(fcId, userId) {
  // Sliced fetch when both filters provided (recommended hot path)
  if (fcId != null && userId != null) {
    const key = `${fcId}::${userId}`;
    if (_ufmSliceCache.has(key)) return Promise.resolve(_ufmSliceCache.get(key));
    const url = `/api/unit-forecast-merchant?fc_id=${encodeURIComponent(fcId)}&user_id=${encodeURIComponent(userId)}`;
    return fetch(url)
      .then(r => r.ok ? r.json() : null)
      .then(j => { _ufmSliceCache.set(key, j); return j; })
      .catch(() => null);
  }
  // Unsliced fallback — only used by callers that explicitly need the full set
  if (_unitForecastMerchantCache) return Promise.resolve(_unitForecastMerchantCache);
  return fetch('/api/unit-forecast-merchant')
    .then(r => r.ok ? r.json() : null)
    .then(j => { _unitForecastMerchantCache = j; return j; })
    .catch(() => null);
}

async function renderModalMerchantDrill(uid) {
  const panel = document.getElementById("modalMerchantsPanel");
  if (!panel || !modalSite) return;
  const merchant = (typeof getMerchant === 'function') ? getMerchant(uid) : {};
  const name = merchant.CompanyName || `User ${uid}`;
  const PE_CUFT = 60;

  panel.innerHTML = `
    <div style="margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;">
      <div>
        <button onclick="closeMerchantDrill()" style="background:var(--panel2);border:1px solid var(--border);color:var(--muted);
          padding:4px 10px;border-radius:3px;font-size:11px;cursor:pointer;font-family:IBM Plex Mono,monospace;margin-right:10px;">← back</button>
        <span style="font-size:14px;font-weight:600;color:var(--text);">${name}</span>
        <span style="color:var(--muted);font-size:11px;margin-left:8px;font-family:IBM Plex Mono,monospace;">UserId ${uid} · ${modalSite}</span>
      </div>
    </div>
    <div id="merchantDrillBody" style="font-size:12px;color:var(--text);">
      <div style="padding:30px;text-align:center;color:var(--muted);font-size:11px;font-family:IBM Plex Mono,monospace;">Loading inbound + outbound forecast…</div>
    </div>
  `;

  // ── Compute current pallets (PE) from USER_SITE_HISTORY ──────────────
  const siteRow = (window.ALL_SITES || []).find(s => s.SiteName === modalSite);
  const fcId = siteRow ? siteRow.FulfillmentCenterId : null;
  const ush = (window.USER_SITE_HISTORY || []).filter(r => r.SiteName === modalSite && +r.UserId === +uid);
  const dates = [...new Set(ush.map(r => r.weekstart))].sort();
  const latestDate = dates[dates.length - 1];
  const latestRows = ush.filter(r => r.weekstart === latestDate);
  const currentCube = latestRows.reduce((s, r) => s + (+r.Product_cube_stored || 0), 0);
  const currentPE   = currentCube / PE_CUFT;
  const currentLocs = latestRows.reduce((s, r) => s + (+r.loc_count || 0), 0);
  const PALLET_TYPES = new Set([2, 5, 8, 9]);
  const palletLocs   = latestRows.filter(r => PALLET_TYPES.has(+r.TypeId))
                                  .reduce((s, r) => s + (+r.loc_count || 0), 0);

  // ── Fetch forecast deltas + per-merchant outbound (sliced) in parallel ────
  const [fts, ufm] = await Promise.all([
    _loadForecastTs(),
    _loadUnitForecastMerchant(fcId, +uid),   // slice: ~5 KB instead of ~200 MB
  ]);

  // Inbound from forecast_ts (next 13 weeks at this site, filtered to merchant by company name match)
  const inboundByWeek = {};
  let inboundDataMissing = false;
  if (fts && fts.sites && fts.sites[modalSite]) {
    const deltas = (fts.sites[modalSite].deltas || []).slice(0, 13);
    for (const d of deltas) {
      let cube = 0;
      for (const m of (d.merchants || [])) {
        const co = (m.company || '').trim().toLowerCase();
        if (co && co === (name || '').trim().toLowerCase()) {
          cube += +m.cube || 0;
        }
      }
      inboundByWeek[d.w] = cube;
    }
  } else {
    inboundDataMissing = true;
  }

  // Outbound from /api/unit-forecast-merchant — filter (FC_Id, UserID), aggregate by week (Sun)
  const outboundByWeek = {};
  let outboundDataMissing = false;
  let cubePerUnit = 0;
  // Approx cube/unit from current snapshot — used to convert unit forecast to cube
  if (currentCube > 0) {
    const totalUnits = latestRows.reduce((s, r) => s + (+r.units_stored || 0), 0);
    if (totalUnits > 0) cubePerUnit = currentCube / totalUnits;
  }
  if (ufm && Array.isArray(ufm.data) && fcId != null) {
    // unit-forecast-merchant rows: { Date, FC_Id, UserID, Forecasted_B2B_Units, Forecasted_D2C_Units, Total_Forecasted_Units, ... }
    const rows = ufm.data.filter(r => +r.FC_Id === +fcId && +r.UserID === +uid);
    if (rows.length === 0) outboundDataMissing = true;
    else {
      // Map each row Date → its containing week's Sunday
      const _toSun = (dStr) => {
        const d = new Date(dStr + 'T00:00:00Z');
        const wd = d.getUTCDay(); // 0 = Sun
        d.setUTCDate(d.getUTCDate() - wd);
        return d.toISOString().slice(0, 10);
      };
      for (const r of rows) {
        const wk = _toSun(r.Date);
        // Prefer component sum — Total_Forecasted_Units is sometimes 0 even when
        // Forecasted_B2B_Units / Forecasted_D2C_Units have real values.
        const total = +r.Total_Forecasted_Units || 0;
        const components = (+r.Forecasted_B2B_Units || 0) + (+r.Forecasted_D2C_Units || 0);
        outboundByWeek[wk] = (outboundByWeek[wk] || 0) + Math.max(total, components);
      }
    }
  } else {
    outboundDataMissing = true;
  }

  // Build list of weeks (Sundays for next 13 weeks). Anchor on forecast_ts weeks if available, else compute.
  let weeks = [];
  if (fts && fts.weeks) weeks = fts.weeks.slice(0, 13);
  else {
    const today = new Date();
    const wd    = today.getUTCDay();
    today.setUTCDate(today.getUTCDate() - wd);
    for (let i = 0; i < 13; i++) {
      const d = new Date(today);
      d.setUTCDate(d.getUTCDate() + i * 7);
      weeks.push(d.toISOString().slice(0, 10));
    }
  }

  // Build the per-week table — running PE = max(0, prev + inbound - outbound)
  const fmt = n => Math.round(n).toLocaleString();
  const fmtSun = (d) => {
    const m = String(d).match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return d;
    const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    return `Sun ${months[+m[2]-1]} ${+m[3]}`;
  };

  let running = currentPE;
  const rows = [];
  for (const wk of weeks) {
    const inCube = inboundByWeek[wk] || 0;
    const inPE   = inCube / PE_CUFT;
    const outUnits = outboundByWeek[wk] || 0;
    const outPE  = (cubePerUnit > 0 ? outUnits * cubePerUnit : 0) / PE_CUFT;
    const prev = running;
    running = Math.max(0, running + inPE - outPE);
    rows.push({ wk, prev, inPE, outPE, running });
  }

  const tableHtml = `
    <table style="width:100%;border-collapse:collapse;font-size:11px;font-family:IBM Plex Mono,monospace;">
      <thead>
        <tr style="border-bottom:1px solid var(--border);">
          <th style="padding:6px 8px;text-align:left;color:var(--muted);font-weight:500;">Week starting</th>
          <th style="padding:6px 8px;text-align:right;color:var(--muted);font-weight:500;">Pallets EOW</th>
          <th style="padding:6px 8px;text-align:right;color:var(--muted);font-weight:500;">Inbound</th>
          <th style="padding:6px 8px;text-align:right;color:var(--muted);font-weight:500;">Outbound</th>
          <th style="padding:6px 8px;text-align:right;color:var(--muted);font-weight:500;">&Delta;</th>
        </tr>
      </thead>
      <tbody>
        <tr style="background:var(--panel2);">
          <td style="padding:6px 8px;color:var(--text);"><strong>Today</strong></td>
          <td style="padding:6px 8px;text-align:right;color:var(--text);"><strong>${fmt(currentPE)}</strong></td>
          <td style="padding:6px 8px;text-align:right;color:var(--muted);">&mdash;</td>
          <td style="padding:6px 8px;text-align:right;color:var(--muted);">&mdash;</td>
          <td style="padding:6px 8px;text-align:right;color:var(--muted);">&mdash;</td>
        </tr>
        ${rows.map(r => {
          const dlt = Math.round(r.inPE - r.outPE);
          const dColor = dlt > 0 ? 'var(--green)' : dlt < 0 ? 'var(--red)' : 'var(--muted)';
          return `<tr style="border-bottom:1px solid var(--border);">
            <td style="padding:6px 8px;color:var(--text);">${fmtSun(r.wk)}</td>
            <td style="padding:6px 8px;text-align:right;color:var(--text);">${fmt(r.running)}</td>
            <td style="padding:6px 8px;text-align:right;color:var(--green);">${r.inPE > 0 ? '+' + fmt(r.inPE) : '&mdash;'}</td>
            <td style="padding:6px 8px;text-align:right;color:var(--red);">${r.outPE > 0 ? '&minus;' + fmt(r.outPE) : '&mdash;'}</td>
            <td style="padding:6px 8px;text-align:right;color:${dColor};">${dlt > 0 ? '+' : ''}${fmt(dlt)}</td>
          </tr>`;
        }).join('')}
      </tbody>
    </table>
  `;

  const notes = [];
  if (inboundDataMissing)  notes.push(`<span style="color:var(--amber);">⚠ no forecast_ts inbound for this site (showing zeros)</span>`);
  if (outboundDataMissing) notes.push(`<span style="color:var(--amber);">⚠ no per-merchant unit forecast (outbound shown as zero)</span>`);
  if (cubePerUnit === 0 && !outboundDataMissing) notes.push(`<span style="color:var(--amber);">⚠ no current inventory at this site — outbound cube/unit conversion unavailable</span>`);

  document.getElementById("merchantDrillBody").innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:14px;">
      <div style="padding:10px 12px;border:1px solid var(--border);border-radius:4px;background:var(--panel2);">
        <div style="font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:0.06em;font-weight:600;">Current PE</div>
        <div style="font-size:22px;color:var(--text);font-weight:600;margin-top:2px;">${fmt(currentPE)}</div>
        <div style="font-size:10px;color:var(--muted);font-family:IBM Plex Mono,monospace;">${fmt(currentCube)} cu ft</div>
      </div>
      <div style="padding:10px 12px;border:1px solid var(--border);border-radius:4px;background:var(--panel2);">
        <div style="font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:0.06em;font-weight:600;">Pallet locations</div>
        <div style="font-size:22px;color:var(--text);font-weight:600;margin-top:2px;">${fmt(palletLocs)}</div>
        <div style="font-size:10px;color:var(--muted);font-family:IBM Plex Mono,monospace;">of ${fmt(currentLocs)} total locs</div>
      </div>
      <div style="padding:10px 12px;border:1px solid var(--border);border-radius:4px;background:var(--panel2);">
        <div style="font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:0.06em;font-weight:600;">PE in 13 wk</div>
        <div style="font-size:22px;color:var(--text);font-weight:600;margin-top:2px;">${fmt(running)}</div>
        <div style="font-size:10px;color:var(--muted);font-family:IBM Plex Mono,monospace;">${running > currentPE ? 'growing' : running < currentPE ? 'shrinking' : 'flat'}</div>
      </div>
    </div>
    <div style="margin-bottom:6px;font-size:10px;color:var(--muted);font-family:IBM Plex Mono,monospace;">
      Math: pallets[t+1] = max(0, pallets[t] + inbound − outbound) · 1 PE = 60 cu ft
    </div>
    ${notes.length ? `<div style="margin-bottom:8px;font-size:10px;font-family:IBM Plex Mono,monospace;">${notes.join(' · ')}</div>` : ''}
    ${tableHtml}
  `;
}

// ── Modal Pipelines tab — JIRA + SF rows for the current site ──────────────
// Filters merchant_pipeline.data by FulfillmentCenterId / SiteName and groups
// rows by source (JIRA-only / SF-only / both). Keeps the layout dense — one
// row per pipeline entry with key fields that drive site-level decisions.
async function renderModalPipelines() {
  const panel = document.getElementById("modalPipelinesPanel");
  if (!panel || !modalSite) return;

  panel.innerHTML = `<div style="padding:24px;text-align:center;color:#8a8880;font-family:IBM Plex Mono,monospace;font-size:11px;">
    Loading pipelines for ${modalSite}…</div>`;

  const data = await loadPipelineData();
  if (!data || !data.length) {
    panel.innerHTML = `<div style="padding:32px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:11px;">
      No pipeline data — hit Refresh to load from DB</div>`;
    return;
  }

  // Filter to this site (match by SiteName first, fall back to FC id from sites global)
  const siteRow = (window.ALL_SITES || []).find(s => s.SiteName === modalSite);
  const fcId    = siteRow ? siteRow.FulfillmentCenterId : null;
  const rows = data.filter(r =>
    r.SiteName === modalSite ||
    (fcId != null && r.FulfillmentCenterId === fcId)
  );

  if (!rows.length) {
    panel.innerHTML = `<div style="padding:32px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:11px;">
      No pipeline rows assigned to this site.</div>`;
    return;
  }

  const fmt     = n => n == null ? '—' : Math.round(n).toLocaleString();
  const fmtCube = n => !n ? '—' : n >= 1e6 ? (n/1e6).toFixed(1)+'M' : n >= 1000 ? (n/1000).toFixed(1)+'K' : Math.round(n);
  const _src = (r) => {
    const j = (r.ticket_count || 0) > 0 || (r.ticket_ids && String(r.ticket_ids).trim());
    const s = (r.sf_opp_count  || 0) > 0 || (r.sf_record_type && String(r.sf_record_type).trim());
    if (j && s) return 'BOTH';
    if (j)      return 'JIRA';
    if (s)      return 'SF';
    return (r.input_source || '—').toUpperCase();
  };
  const srcChip = (src) => {
    const colors = { JIRA: '#3b82f6', SF: '#8b5cf6', BOTH: '#0891b2' };
    const c = colors[src] || '#5a5953';
    return `<span style="background:${c}18;color:${c};border:1px solid ${c}44;border-radius:2px;
      padding:1px 6px;font-size:9px;font-weight:600;font-family:IBM Plex Mono,monospace;">${src}</span>`;
  };
  const stageColor = s => ({
    "Done":"#5a5953","Done [overdue]":"#ef4444","Closed Won":"#22c55e",
    "Implementation":"#3b82f6","Implementing":"#3b82f6",
    "Implementation Pushback":"#f59e0b","Capacity Team Approver":"#8b5cf6",
    "Regional Directors":"#6366f1","Verbal Commitment":"#0891b2",
    "Negotiation":"#d97706","Proposal":"#9ca3af","Needs Analysis":"#6b7280"
  })[s] || "#5a5953";

  // Sort: future arrivals first by date asc; overdue/past at end with red flag
  const today = new Date().toISOString().slice(0, 10);
  rows.sort((a, b) => {
    const ad = a.expected_arrival || '9999-99-99';
    const bd = b.expected_arrival || '9999-99-99';
    return ad.localeCompare(bd);
  });

  const totals = rows.reduce((t, r) => {
    t.cube += +r.EstimatedCube || 0;
    t.pes  += +r.PEs           || 0;
    const src = _src(r);
    t[src] = (t[src] || 0) + 1;
    return t;
  }, { cube: 0, pes: 0 });

  const tbody = rows.map(r => {
    const src     = _src(r);
    const overdue = r.expected_arrival && r.expected_arrival < today
                    && !String(r.stage || '').includes("Closed Won");
    const stage   = r.stage || '—';
    const sCol    = stageColor(stage);
    const arrStr  = r.expected_arrival
      ? `<span style="${overdue ? 'color:#ef4444;font-weight:600;' : ''}">${r.expected_arrival}${overdue ? ' ⚠' : ''}</span>`
      : '<span style="color:#5a5953;">—</span>';
    const caps = [
      r.needs_hazmat       ? 'Haz' : '',
      r.needs_tempControl  ? 'TC'  : '',
      r.needs_gfsi         ? 'GFSI' : '',
      r.needs_DG           ? 'DG'  : '',
      r.is_B2B             ? 'B2B' : '',
      r.needs_kitting      ? 'Kit' : '',
    ].filter(Boolean).join(' · ');
    const tickets = r.ticket_ids ? `<span style="color:#5a5953;font-size:9px;">${r.ticket_ids}</span>` : '';
    return `<tr style="border-bottom:1px solid #1e1e1c;">
      <td style="padding:7px 6px;">${srcChip(src)}</td>
      <td style="padding:7px 6px;font-size:11px;color:#e8e6e1;font-weight:600;">
        ${r.CompanyName || `User ${r.UserId || '?'}`}
        <div style="font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;">
          ${r.AccountManager ? r.AccountManager : ''}${r.IMName ? ' · IM ' + r.IMName : ''}${r.AEName ? ' · AE ' + r.AEName : ''}
        </div>
        ${tickets}
      </td>
      <td style="padding:7px 6px;">
        <span style="background:${sCol}18;color:${sCol};border:1px solid ${sCol}44;border-radius:2px;
          padding:1px 6px;font-size:9px;font-weight:600;font-family:IBM Plex Mono,monospace;white-space:nowrap;">${stage}</span>
        ${r.Probability != null ? `<span style="color:#8a8880;font-size:9px;margin-left:4px;font-family:IBM Plex Mono,monospace;">${Math.round(r.Probability)}%</span>` : ''}
      </td>
      <td style="padding:7px 6px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;white-space:nowrap;">${arrStr}</td>
      <td style="padding:7px 6px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;text-align:right;white-space:nowrap;">
        <strong style="color:#e8e6e1;">${fmt(r.PEs)}</strong> PE · ${fmtCube(r.EstimatedCube)} cu
      </td>
      <td style="padding:7px 6px;font-size:9px;color:#8a8880;font-family:IBM Plex Mono,monospace;white-space:nowrap;">${caps || '—'}</td>
    </tr>`;
  }).join("");

  const summaryHtml = `
    <div style="margin-bottom:10px;font-size:10px;color:#5a5953;font-family:IBM Plex Mono,monospace;">
      ${rows.length} pipeline row${rows.length === 1 ? '' : 's'} for this site ·
      <strong style="color:#e8e6e1;">${fmt(totals.pes)}</strong> PE
      &middot; <strong style="color:#e8e6e1;">${fmtCube(totals.cube)}</strong> cu ft expected
      &middot; ${(totals.JIRA || 0)} JIRA &middot; ${(totals.SF || 0)} SF &middot; ${(totals.BOTH || 0)} both
    </div>
  `;

  panel.innerHTML = `
    ${summaryHtml}
    <div style="max-height:380px;overflow-y:auto;">
      <table style="width:100%;border-collapse:collapse;">
        <thead>
          <tr style="border-bottom:1px solid #2a2a27;">
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">SOURCE</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">MERCHANT · OWNERS · TICKETS</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">STAGE</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;" title="Expected arrival date — red if overdue">ARRIVAL</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:right;font-weight:500;">VOLUME</th>
            <th style="padding:4px 6px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">CAPABILITIES</th>
          </tr>
        </thead>
        <tbody>${tbody}</tbody>
      </table>
    </div>`;
}

// ── Accuracy synopsis — plain-English narrative from summary + actuals ───────
function _buildAccuracySynopsis(summary, actuals, metric, siteHistory) {
  if (!summary.length && !actuals.length) return '';

  const get = h => summary.find(r => +r.horizon_days === h) || null;
  const s7  = get(7), s14 = get(14), s30 = get(30);

  const mae7  = s7  ? +s7.mae  : null;
  const mae30 = s30 ? +s30.mae : null;
  const bias30 = s30 ? +s30.bias : null;
  const meanActual = s7 ? +s7.mean_actual : (s14 ? +s14.mean_actual : null);

  const sentences = [];

  // ── 1. Short-term confidence ──────────────────────────────────────────────
  if (mae7 != null) {
    const confTier = mae7 <= 1.5 ? 'tight' : mae7 <= 3 ? 'moderate' : 'loose';
    const levelNote = meanActual != null
      ? (meanActual >= 85 ? ` — and this site is already at ${meanActual.toFixed(0)}%, so even small errors have operational weight`
       : meanActual >= 70 ? ` at current utilisation of ${meanActual.toFixed(0)}%`
       : '')
      : '';
    sentences.push(`D+7 forecasts are <strong>${confTier}</strong> at ±${mae7.toFixed(1)}pp${levelNote}.`);
  }

  // ── 2. Bias story ─────────────────────────────────────────────────────────
  if (bias30 != null && Math.abs(bias30) >= 0.5) {
    const dir    = bias30 > 0 ? 'under-projects' : 'over-projects';
    const action = bias30 > 0
      ? 'actual values keep coming in higher than projected'
      : 'the site tends to perform better than the model expects';
    const severity = Math.abs(bias30) >= 3 ? 'consistently and significantly' : Math.abs(bias30) >= 1.5 ? 'consistently' : 'mildly';
    sentences.push(`At 30 days out the model ${severity} <strong>${dir}</strong> by ${Math.abs(bias30).toFixed(1)}pp — ${action}.`);
  } else if (bias30 != null) {
    sentences.push(`The model is well-calibrated at D+30 (bias ${bias30 > 0 ? '+' : ''}${bias30.toFixed(1)}pp).`);
  }

  // ── 3. Degradation — how fast does accuracy fall off? ────────────────────
  if (mae7 != null && mae30 != null) {
    const ratio = mae30 / mae7;
    if (ratio >= 3) {
      sentences.push(`Accuracy degrades sharply over time (D+30 MAE is ${ratio.toFixed(1)}× the D+7 MAE) — the 30-day projection is directional at best.`);
    } else if (ratio <= 1.4) {
      sentences.push(`Accuracy holds up well at longer horizons (D+30 MAE only ${ratio.toFixed(1)}× D+7), suggesting the trend is stable.`);
    }
  }

  // ── 4. Worst single miss ──────────────────────────────────────────────────
  const d7actuals = actuals.filter(r => +r.horizon_days === 7 && r.abs_error != null);
  let worstD7 = null;
  if (d7actuals.length) {
    worstD7 = d7actuals.reduce((a, b) => (+b.abs_error > +a.abs_error ? b : a));
    if (+worstD7.abs_error >= 3) {
      const dir = +worstD7.error > 0 ? 'came in higher' : 'came in lower';
      sentences.push(`Biggest D+7 miss: <strong>${worstD7.snapshot_date}</strong> — projected ${(+worstD7.projected_value).toFixed(1)}%, actual ${(+worstD7.actual_value).toFixed(1)}% (${dir} by ${(+worstD7.abs_error).toFixed(1)}pp), likely a step-change the linear trend couldn't anticipate.`);
    }
  }

  // ── 5. Operational takeaway ───────────────────────────────────────────────
  if (bias30 != null && bias30 >= 1.5 && meanActual != null && meanActual >= 85) {
    sentences.push(`Treat D+30 projections as a floor — add ~${Math.ceil(bias30)}pp buffer when making capacity decisions here.`);
  } else if (bias30 != null && bias30 <= -1.5) {
    sentences.push(`D+30 tends to overestimate pressure — projections here can be read with slight optimism.`);
  }

  // ── 6. Merchant pattern attribution ──────────────────────────────────────
  // Correlate misses and bias to merchant-level cube changes from USER_SITE_HISTORY
  if (siteHistory && siteHistory.length) {
    // Aggregate per (merchant, week): sum Product_cube_stored across all TypeIds
    const weekMerchMap = {};
    siteHistory.forEach(r => {
      const wk = r.weekstart ? String(r.weekstart).split('T')[0] : null;
      if (!wk) return;
      if (!weekMerchMap[wk]) weekMerchMap[wk] = {};
      const uid = String(r.UserId);
      weekMerchMap[wk][uid] = (weekMerchMap[wk][uid] || 0) + (r.product_cube_stored || 0);
    });
    const weeks = Object.keys(weekMerchMap).sort();

    // ── 6a. Miss attribution: biggest merchant surge in the miss window ─────
    if (worstD7 && +worstD7.abs_error >= 3 && weeks.length >= 2) {
      const missDate = worstD7.target_date || worstD7.snapshot_date;
      const closest = weeks.reduce((best, w) =>
        Math.abs(new Date(w) - new Date(missDate)) < Math.abs(new Date(best) - new Date(missDate)) ? w : best
      );
      const closestIdx = weeks.indexOf(closest);
      const prevWeek   = closestIdx > 0 ? weeks[closestIdx - 1] : null;

      if (prevWeek) {
        const curMap  = weekMerchMap[closest];
        const prevMap = weekMerchMap[prevWeek];
        const siteCubePrev = Object.values(prevMap).reduce((s, v) => s + v, 0);

        // Find merchant with the biggest week-over-week cube jump in that window
        let topUid = null, topDelta = 0;
        Object.keys(curMap).forEach(uid => {
          const delta = (curMap[uid] || 0) - (prevMap[uid] || 0);
          if (delta > topDelta) { topDelta = delta; topUid = uid; }
        });

        if (topUid && siteCubePrev > 0 && topDelta / siteCubePrev >= 0.03) {
          const m    = typeof getMerchant === 'function' ? getMerchant(+topUid) : null;
          const name = m?.CompanyName && m.CompanyName !== `User ${topUid}` ? m.CompanyName : `Merchant ${topUid}`;
          const pct  = (topDelta / siteCubePrev * 100).toFixed(0);
          const isNew = !(prevMap[topUid]);
          sentences.push(`That miss coincides with <strong>${name}</strong> ${isNew ? 'arriving as a new merchant' : 'adding ~' + Math.round(topDelta).toLocaleString() + ' cu ft (+' + pct + '% of site cube)'} that week — a step-in the linear trend can't anticipate.`);
        }
      }
    }

    // ── 6b. Bias attribution: consistently growing merchant ─────────────────
    if (bias30 != null && bias30 >= 1.5 && weeks.length >= 4) {
      const recentWeeks = weeks.slice(-8);
      const firstMap = weekMerchMap[recentWeeks[0]] || {};
      const lastMap  = weekMerchMap[recentWeeks[recentWeeks.length - 1]] || {};

      let topGrowthUid = null, topGrowth = 0;
      Object.keys(lastMap).forEach(uid => {
        const growth = (lastMap[uid] || 0) - (firstMap[uid] || 0);
        if (growth > topGrowth) { topGrowth = growth; topGrowthUid = uid; }
      });

      const siteTotalFirst = Object.values(firstMap).reduce((s, v) => s + v, 0);
      if (topGrowthUid && siteTotalFirst > 0 && topGrowth / siteTotalFirst >= 0.05) {
        const m    = typeof getMerchant === 'function' ? getMerchant(+topGrowthUid) : null;
        const name = m?.CompanyName && m.CompanyName !== `User ${topGrowthUid}` ? m.CompanyName : `Merchant ${topGrowthUid}`;
        const pct  = (topGrowth / siteTotalFirst * 100).toFixed(0);
        sentences.push(`The sustained under-projection tracks a consistent ramp from <strong>${name}</strong> (+${Math.round(topGrowth).toLocaleString()} cu ft, +${pct}% of site cube over ${recentWeeks.length} weeks) — their trajectory outpaces the site-level linear fit.`);
      }
    }
  }

  if (!sentences.length) return '';

  return `<div style="margin-bottom:16px;padding:12px 14px;background:#141412;border:1px solid #2a2a27;border-left:3px solid #6366f1;border-radius:5px;font-size:10px;color:#c8c6c1;font-family:'IBM Plex Sans',sans-serif;line-height:1.8;">
    ${sentences.map(s => `<div style="margin-bottom:2px;">· ${s}</div>`).join('')}
  </div>`;
}

// ── Forecast vs Actual accuracy panel ────────────────────────────────────────
function renderAccuracyPanel() {
  const panel = document.getElementById("modalAccuracyPanel");
  if (!panel || !modalSite) return;

  const metricLabel = METRIC_LABELS[modalMetric] || modalMetric;
  const isPercent   = ["loc_cube_util_pct","loc_fill_pct","product_cube_pct"].includes(modalMetric);
  const s     = ALL_SITES.find(x => x.SiteName === modalSite);
  const color = REGION_COLORS[s?.regionname] || "#3b82f6";

  panel.innerHTML = `<div style="font-size:11px;color:#5a5953;padding:20px 0;font-family:'IBM Plex Mono',monospace;">⏳ Loading accuracy data…</div>`;

  _loadAccuracyData().then(acc => {
    const summary = (acc?.summary || []).filter(r => r.site === modalSite && r.metric === modalMetric);
    const actuals = (acc?.actuals || []).filter(r => r.site === modalSite && r.metric === modalMetric);

    const horizons = [7, 14, 30];
    const fmt1 = v => v != null ? (+v).toFixed(1) : '—';
    const fmtI = v => v != null ? Math.round(+v) : '—';

    // ── Stat pills per horizon ────────────────────────────────────────────
    const pillsHtml = horizons.map(h => {
      const r = summary.find(x => +x.horizon_days === h);
      if (!r) return `<div style="flex:1;background:#1a1a18;border:1px solid #2a2a27;border-radius:5px;padding:10px;text-align:center;opacity:0.5;">
        <div style="font-size:10px;font-weight:700;color:#e8e6e1;">D+${h}</div>
        <div style="font-size:9px;color:#5a5953;margin-top:4px;">no data yet</div>
      </div>`;
      const mae  = r.mae  != null ? +r.mae  : null;
      const rmse = r.rmse != null ? +r.rmse : null;
      const bias = r.bias != null ? +r.bias : null;
      const n    = r.n_obs != null ? +r.n_obs : null;
      const conf = mae == null ? '#5a5953' : mae <= 2 ? '#22c55e' : mae <= 4 ? '#d97706' : '#ef4444';
      const confLbl = mae == null ? '' : mae <= 2 ? 'High confidence' : mae <= 4 ? 'Moderate' : 'Low confidence';
      const biasLbl = bias == null ? '' : bias > 0.3 ? '↑ under-projects' : bias < -0.3 ? '↓ over-projects' : '✓ well-calibrated';
      return `<div style="flex:1;background:#1a1a18;border:1px solid #2a2a27;border-top:2px solid ${conf};border-radius:5px;padding:10px;">
        <div style="font-size:11px;font-weight:700;color:#e8e6e1;margin-bottom:6px;">D+${h}</div>
        <div style="font-size:18px;font-weight:700;color:${conf};font-family:'IBM Plex Mono',monospace;">±${fmt1(mae)}pp</div>
        <div style="font-size:9px;color:${conf};margin-top:2px;">${confLbl}</div>
        <div style="margin-top:8px;font-size:9px;color:#8a8880;line-height:1.8;">
          <div>MAE <span style="color:#c8c6c1;float:right;">${fmt1(mae)}pp</span></div>
          <div>RMSE <span style="color:#c8c6c1;float:right;">${fmt1(rmse)}pp</span></div>
          <div>Bias <span style="color:${bias != null && Math.abs(+bias) > 0.3 ? '#f59e0b' : '#c8c6c1'};float:right;">${bias != null ? (bias > 0 ? '+' : '') + fmt1(bias) + 'pp' : '—'}</span></div>
          ${n ? `<div style="margin-top:4px;color:#5a5953;">${fmtI(n)} observations</div>` : ''}
          ${biasLbl ? `<div style="margin-top:2px;color:#d97706;font-size:8px;">${biasLbl}</div>` : ''}
        </div>
      </div>`;
    }).join('');

    // ── Forecast vs Actual chart ──────────────────────────────────────────
    let chartHtml = '';
    let hasChartData = false;

    if (actuals.length) {
      // Build per-horizon series grouped by target_date
      const byDate = {};
      actuals.forEach(r => {
        const k = r.target_date;
        if (!byDate[k]) byDate[k] = { target_date: k };
        byDate[k][`proj_${r.horizon_days}`] = r.projected_value != null ? +r.projected_value : null;
        byDate[k][`actual_${r.horizon_days}`] = r.actual_value != null ? +r.actual_value : null;
      });
      const dates = Object.keys(byDate).sort();

      if (dates.length >= 2) {
        hasChartData = true;
        chartHtml = `<div style="height:200px;margin-top:16px;position:relative;">
          <canvas id="cAccuracyTrend"></canvas>
        </div>
        <div style="font-size:8px;color:#5a5953;margin-top:6px;font-family:'IBM Plex Mono',monospace;">
          Solid = actual · Dashed = projected from that horizon's snapshot · gap shows forecast error
        </div>`;

        // Build datasets
        const buildSeries = (field, dashArr, alpha, label) => ({
          label,
          data: dates.map(d => byDate[d][field] ?? null),
          borderColor: color + alpha,
          backgroundColor: 'transparent',
          borderWidth: 1.5,
          borderDash: dashArr,
          pointRadius: 3,
          pointBackgroundColor: color + alpha,
          tension: 0.3,
          spanGaps: true,
        });

        // Chart rendered after innerHTML set
        window._accChartData = {
          labels: dates,
          datasets: [
            buildSeries('actual_7',  [],     'ff', 'Actual'),
            buildSeries('proj_7',    [4,3],  'aa', 'D+7 projected'),
            buildSeries('proj_14',   [4,3],  '66', 'D+14 projected'),
            buildSeries('proj_30',   [4,3],  '44', 'D+30 projected'),
          ],
          isPercent,
        };
      }
    }

    const siteHistoryForSite = (typeof USER_SITE_HISTORY !== 'undefined' ? USER_SITE_HISTORY : []).filter(r => r.SiteName === modalSite);
    const synopsis = actuals.length ? _buildAccuracySynopsis(summary, actuals, modalMetric, siteHistoryForSite) : '';

    const emptyNote = !actuals.length
      ? `<div style="padding:14px 16px;background:#1a1a18;border:1px solid #2a2a27;border-radius:5px;font-size:9px;color:#8a8880;font-family:'IBM Plex Mono',monospace;line-height:1.7;">
          No reconciled forecasts yet. The accuracy engine snapshots projections daily — D+7 entries appear after a week of live snapshots.<br>
          <strong style="color:#c8c6c1;">Backfill from existing history instead:</strong> runs the regression against past data (no lookahead) to build accuracy stats immediately.
          <div style="margin-top:10px;">
            <button onclick="_runAccuracyBackfill(this)" style="background:#1e2a3a;border:1px solid #3b82f6;color:#3b82f6;border-radius:4px;padding:5px 14px;font-size:9px;cursor:pointer;font-family:'IBM Plex Mono',monospace;">
              ⚡ Backfill accuracy (last 16 weeks)
            </button>
            <span id="backfillStatus" style="margin-left:10px;color:#5a5953;"></span>
          </div>
        </div>`
      : (!hasChartData ? `<div style="padding:10px 0;font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">Need at least 2 reconciled dates to render chart.</div>` : '');

    panel.innerHTML = `
      <div style="font-family:'IBM Plex Sans',sans-serif;">
        <div style="font-size:12px;font-weight:600;color:#e8e6e1;margin-bottom:4px;">Forecast Track Record · ${metricLabel}</div>
        <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:14px;">
          How well past projections matched reality — lower MAE = tighter uncertainty cone on the trend chart
        </div>
        <div style="display:flex;gap:10px;margin-bottom:16px;">${pillsHtml}</div>
        ${synopsis}
        ${emptyNote}
        ${chartHtml}
      </div>`;

    // Render chart after DOM update
    if (hasChartData && window._accChartData) {
      requestAnimationFrame(() => {
        const ctx2 = document.getElementById('cAccuracyTrend');
        if (!ctx2) return;
        if (charts.accuracyTrend) { charts.accuracyTrend.destroy(); delete charts.accuracyTrend; }
        charts.accuracyTrend = new Chart(ctx2, {
          type: 'line',
          data: { labels: window._accChartData.labels, datasets: window._accChartData.datasets },
          options: {
            responsive: true, maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            plugins: {
              legend: {
                display: true,
                labels: { color: '#8a8880', font: { size: 9, family: 'IBM Plex Mono' }, boxWidth: 20 }
              },
              tooltip: {
                ...TOOLTIP_DEFAULTS,
                callbacks: {
                  label: item => item.raw != null
                    ? ` ${item.dataset.label}: ${item.raw.toFixed(1)}${window._accChartData.isPercent ? '%' : ''}`
                    : null,
                }
              }
            },
            scales: {
              x: { ticks: { color: '#5a5953', font: { size: 8 }, maxTicksLimit: 8 }, grid: { color: '#1f1f1d' } },
              y: {
                ticks: { color: '#8a8880', font: { size: 9 }, callback: v => v + (window._accChartData.isPercent ? '%' : '') },
                grid: { color: '#1f1f1d' },
              }
            }
          }
        });
      });
    }
  });
}

function setModalMetric(metric, btn) {
  modalMetric     = metric;
  _modalActiveTab = "trend";

  // Reset ONLY the metric buttons (mTab1-4), not the Merchants tab button
  ["mTab1","mTab2","mTab3","mTab4"].forEach(id => {
    const b = document.getElementById(id);
    if (!b) return;
    b.style.borderColor = "var(--border)";
    b.style.background  = "var(--panel2)";
    b.style.color       = "var(--muted)";
  });
  // Also reset Merchants + Accuracy tab to unselected state
  ["mTab5","mTab6"].forEach(id => {
    const b = document.getElementById(id);
    if (b) { b.style.borderColor = "var(--border)"; b.style.background = "var(--panel2)"; b.style.color = "var(--muted)"; }
  });
  btn.style.borderColor = "var(--blue)";
  btn.style.background  = "var(--blue-bg)";
  btn.style.color       = "var(--blue)";

  // Show trend panel
  document.getElementById("modalTrendPanel").style.display     = "block";
  document.getElementById("modalMerchantsPanel").style.display = "none";
  document.getElementById("modalAccuracyPanel").style.display  = "none";

  // If chart existed while panel was hidden, destroy it so canvas is clean
  if (charts.modalTrend) { charts.modalTrend.destroy(); delete charts.modalTrend; }

  // Double rAF: first frame applies display:block, second frame has real dimensions
  requestAnimationFrame(() => requestAnimationFrame(() => renderModalTrend()));
}

let _modalTrendRendering = false;
function renderModalTrend() {
  // Prevent concurrent renders (double-rAF race condition)
  if (_modalTrendRendering) return;

  // Destroy any existing chart first
  if (charts.modalTrend) {
    charts.modalTrend.destroy();
    delete charts.modalTrend;
  }

  const canvas = document.getElementById("cModalTrend");
  if (!canvas) return;
  const panel = document.getElementById("modalTrendPanel");
  if (panel && panel.style.display === "none") return;

  // Guard zero-size canvas — happens when panel just became visible
  if (canvas.offsetWidth === 0 || canvas.offsetHeight === 0) {
    requestAnimationFrame(() => renderModalTrend());
    return;
  }

  _modalTrendRendering = true;
  try {
  const ctx = canvas.getContext("2d");
  if (!ctx || !modalSite) return;

  const history = SITE_HISTORY
    .filter(d => {
      if (d.SiteName !== modalSite) return false;
      // Exclude hollow rows (capacity-only, no occupancy) — they inject 0% into the chart
      const v = d.loc_fill_pct ?? d.loc_cube_util_pct ?? d.product_cube_pct;
      if (v === 0 && (d.Occ_loc_cube == null || d.Occ_loc_cube === 0)) return false;
      return true;
    })
    .sort((a, b) => a.weekstart > b.weekstart ? 1 : -1);

  if (!history.length) {
    ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    ctx.font = "12px IBM Plex Mono";
    ctx.fillStyle = "#9ca3af";
    ctx.textAlign = "center";
    ctx.fillText(
      SITE_HISTORY.length === 0
        ? "Hit Refresh to load site history from live DB"
        : "No history found for this site",
      ctx.canvas.width / 2, 120
    );
    return;
  }

  const weeks  = history.map(d => String(d.weekstart).split("T")[0]);
  const values = history.map(d => d[modalMetric] ?? null);
  const label  = METRIC_LABELS[modalMetric] || modalMetric;
  const s      = ALL_SITES.find(x => x.SiteName === modalSite);
  const color  = REGION_COLORS[s?.regionname] || "#3b82f6";
  const isPercent = ["loc_cube_util_pct","loc_fill_pct","product_cube_pct"].includes(modalMetric);
  const isDensity = modalMetric === "prod_density";

  // Reference lines for 85% and 70%
  const annotations85 = isPercent ? [{
    type: "line", scaleID: "y", value: 85,
    borderColor: "#ef444444", borderWidth: 1, borderDash: [4,4],
    label: { display: true, content: "85% critical", color: "#ef4444", font: { size: 9 }, position: "end" }
  }, {
    type: "line", scaleID: "y", value: 70,
    borderColor: "#f59e0b44", borderWidth: 1, borderDash: [4,4],
  }] : [];

  // ── Weighted regression forecast projection ─────────────────────────────
  // Use last 90 days of history, exponentially weighted, project 90 days forward
  let forecastLabels = [];
  let forecastValues = [];
  let regSlope = null, regIntercept = null;
  let d85Days = null, d90Days = null;
  let currentUtil = null;

  if (isPercent && values.filter(v => v != null).length >= 5) {
    const recentHistory = history.slice(-90);
    const baseDate = new Date(recentHistory[0].weekstart).getTime();
    const n        = recentHistory.length;
    const halflife = 30;
    const xs = [], ys = [], ws = [];
    recentHistory.forEach((d, i) => {
      const v = d[modalMetric];
      if (v == null) return;
      const dayOff = (new Date(d.weekstart).getTime() - baseDate) / 86400000;
      const age    = n - 1 - i;
      xs.push(dayOff);
      ys.push(v);
      ws.push(Math.pow(0.5, age / halflife));
    });
    const reg = weightedLinReg(xs, ys, ws);
    // Show projection for any site with meaningful slope OR already above threshold
    // (so we can visually confirm plateau/decline at capacity sites)
    const latestVal = ys[ys.length - 1] || 0;
    const slopeThreshold = latestVal >= 85 ? -0.5 : 0.01; // show plateau lines for critical sites
    if (reg && reg.slope > slopeThreshold) {
      regSlope     = reg.slope;
      regIntercept = reg.intercept;
      currentUtil = ys[ys.length - 1];
      const currentDayOff = xs[xs.length - 1];
      // Project forward from lastHistDate + d days.
      // Use string comparison (YYYY-MM-DD) to decide which dates are in the future —
      // avoids UTC-midnight vs local-midnight ambiguity that caused dates to be skipped.
      const lastHistDate = new Date(recentHistory[recentHistory.length-1].weekstart).getTime();
      const todayStr = new Date().toISOString().split("T")[0]; // UTC date string
      const rawDays = [1,2,3,4,5,6,7,8,9,10,11,12,13,14,21,28,35,42,49,56,63,70,77,84,91];
      for (const d of rawDays) {
        const projDate    = new Date(lastHistDate + d * 86400000);
        const projDateStr = projDate.toISOString().split("T")[0];
        if (projDateStr <= todayStr) continue; // skip today and any past dates
        const projUtil = Math.min(100, regIntercept + regSlope * (currentDayOff + d));
        forecastLabels.push(projDateStr);
        forecastValues.push(+projUtil.toFixed(2));
      }
      // Days to threshold
      if (currentUtil < 85) d85Days = Math.round((85 - currentUtil) / regSlope);
      if (currentUtil < 90) d90Days = Math.round((90 - currentUtil) / regSlope);
    }
  }

  // ── WRO-adjusted projection ──────────────────────────────────────────────
  // Layer pending inbound WRO cube onto regression — catches step-change risk
  // (backdated/overdue WROs, large arrivals) invisible to pure trend extrapolation.
  // Only meaningful for cube-based metrics; loc_fill_pct requires loc-count conversion.
  let wroAdjValues  = [];
  let wroTotalCube  = 0;
  let wroD85Days    = null;
  const _wroMetrics = new Set(['loc_cube_util_pct', 'product_cube_pct']);

  if (_wroMetrics.has(modalMetric) && isPercent && forecastLabels.length) {
    const totalCap   = +(s?.Total_cube_capacity || 0);
    const lastHistStr = weeks[weeks.length - 1] || '';

    // Aggregate WRO cube by date for this site — future of last snapshot only
    const wroByDate = {};
    (_inboundWroData || []).forEach(r => {
      if (r.SiteName !== modalSite) return;
      const d = (r.Date || '').split('T')[0];
      if (!d || d <= lastHistStr) return;
      wroByDate[d] = (wroByDate[d] || 0) + (+(r.Inbound_Cube) || 0);
    });

    if (totalCap > 0 && Object.keys(wroByDate).length) {
      const wroEntries = Object.entries(wroByDate).sort((a, b) => a[0] > b[0] ? 1 : -1);
      wroTotalCube = wroEntries.reduce((s, [, c]) => s + c, 0);
      let cumCube = 0, ei = 0;
      wroAdjValues = forecastLabels.map((projDateStr, fi) => {
        while (ei < wroEntries.length && wroEntries[ei][0] <= projDateStr) {
          cumCube += wroEntries[ei][1];
          ei++;
        }
        const pp = (cumCube / totalCap) * 100;
        return +Math.min(100, forecastValues[fi] + pp).toFixed(2);
      });
      // Days to 85% on WRO-adjusted line
      if (currentUtil != null && currentUtil < 85) {
        for (let i = 0; i < wroAdjValues.length; i++) {
          if (wroAdjValues[i] >= 85) {
            const today = new Date(); today.setHours(0, 0, 0, 0);
            wroD85Days = Math.round((new Date(forecastLabels[i]) - today) / 86400000);
            break;
          }
        }
      }
    }
  }

  // Merge historical + forecast labels
  const allLabels   = [...weeks, ...forecastLabels];
  const histData    = [...values, ...forecastLabels.map(() => null)];
  const projData    = [...weeks.map(() => null), ...forecastValues];
  const wroAdjData  = [...weeks.map(() => null), ...wroAdjValues];

  // Connect projected lines to the last historical value (bridge point)
  if (forecastValues.length && values.filter(v => v != null).length) {
    const lastHistIdx  = histData.map((v,i) => v != null ? i : -1).filter(i => i >= 0).pop();
    const lastHistLabel = allLabels[lastHistIdx];
    const firstFcstLabel = forecastLabels[0];
    // Only draw connector if last historical date is strictly before first forecast date
    if (lastHistLabel && firstFcstLabel && lastHistLabel < firstFcstLabel) {
      projData[lastHistIdx]   = values[lastHistIdx];
      if (wroAdjValues.length) wroAdjData[lastHistIdx] = values[lastHistIdx];
    }
    // If lastHistLabel === firstFcstLabel (same date), skip connector — avoid double-labelling
  }

  // Forecast summary badge — rendered as DOM element above chart
  const summaryEl = document.getElementById("modalForecastSummary");
  if (summaryEl) {
    if (isPercent && forecastValues.length && regSlope !== null) {
      const urgCol = d => d === null ? "#9ca3af" : d <= 14 ? "#ef4444" : d <= 30 ? "#f59e0b" : d <= 60 ? "#d97706" : "#22c55e";
      const fmtD   = d => d === null ? "—" : d <= 0 ? "NOW" : `${d}d`;
      const slopeWk = (regSlope * 7).toFixed(2);

      // ── Site-level story: what is actually happening here? ─────────
      // Pull last 4 data points to assess recent trajectory vs long-run slope
      const recentValsModal = values.filter(v => v != null).slice(-4);
      const recentSlopeModal = recentValsModal.length >= 2
        ? (recentValsModal[recentValsModal.length-1] - recentValsModal[0]) / (recentValsModal.length - 1) / 7
        : null;
      const latestUtil = values.filter(v => v != null).slice(-1)[0] || 0;
      const isPlateauingModal = recentSlopeModal !== null && recentSlopeModal < 0.02 && regSlope > 0.05;

      let storySentence = "";
      if (latestUtil >= 90 && isPlateauingModal) {
        storySentence = `<span style="color:#ef4444;font-weight:700;">AT CAPACITY · trending flat</span> — site is operationally full. Recent weeks show no further fill; long-run slope (+${slopeWk}%/wk) reflects historical run-up, not current trajectory.`;
      } else if (latestUtil >= 90) {
        storySentence = `<span style="color:#ef4444;font-weight:700;">AT CAPACITY</span> — above 90% and still filling at +${slopeWk}%/wk. Immediate relief needed.`;
      } else if (latestUtil >= 85 && isPlateauingModal) {
        storySentence = `<span style="color:#f59e0b;font-weight:700;">IN CRITICAL ZONE · pace slowing</span> — above 85% but recent trajectory is flattening. Watch for reversal.`;
      } else if (latestUtil >= 85) {
        storySentence = `<span style="color:#ef4444;font-weight:700;">CRITICAL</span> — above 85% and filling at +${slopeWk}%/wk.` +
          (d85Days !== null && d85Days <= 0 ? "" : "") +
          (d90Days !== null && d90Days > 0 ? ` Hits 90% in <strong>${fmtD(d90Days)}</strong>.` : "");
      } else if (isPlateauingModal) {
        storySentence = `Filling historically (+${slopeWk}%/wk overall) but <strong>pace slowing in recent weeks</strong>.` +
          (d85Days !== null && d85Days > 0 ? ` At this rate, 85% in <strong style="color:${urgCol(d85Days)};">${fmtD(d85Days)}</strong>.` : "");
      } else {
        storySentence = `Filling at +${slopeWk}%/wk.` +
          (d85Days !== null && d85Days > 0 ? ` Hits 85% in <strong style="color:${urgCol(d85Days)};">${fmtD(d85Days)}</strong>` : "") +
          (d90Days !== null && d90Days > 0 ? ` · 90% in <strong style="color:${urgCol(d90Days)};">${fmtD(d90Days)}</strong>` : "") + ".";
      }

      // Fetch accuracy data lazily — inject uncertainty cone + append note (non-blocking)
      _loadAccuracyData().then(acc => {
        const summaryEl2 = document.getElementById("modalForecastSummary");
        // ── Summary note ────────────────────────────────────────────────────
        if (summaryEl2) {
          const r7  = (acc?.summary || []).find(r => r.site === modalSite && r.metric === modalMetric && +r.horizon_days === 7);
          const r14 = (acc?.summary || []).find(r => r.site === modalSite && r.metric === modalMetric && +r.horizon_days === 14);
          const r30 = (acc?.summary || []).find(r => r.site === modalSite && r.metric === modalMetric && +r.horizon_days === 30);
          const mae7  = r7?.mae  != null ? +r7.mae  : null;
          const mae14 = r14?.mae != null ? +r14.mae : null;
          const mae30 = r30?.mae != null ? +r30.mae : null;
          const bias7 = r7?.bias != null ? +r7.bias : null;
          const n7    = r7?.n_obs != null ? +r7.n_obs : null;

          if (mae7 != null) {
            // Confidence classification uses D+7 MAE as primary signal
            const confLabel = mae7 <= 2 ? 'High' : mae7 <= 4 ? 'Moderate' : 'Low';
            const confColor = mae7 <= 2 ? '#22c55e' : mae7 <= 4 ? '#d97706' : '#ef4444';
            const biasDir   = bias7 == null ? '' : bias7 > 0.3 ? ' · tends to under-project' : bias7 < -0.3 ? ' · tends to over-project' : ' · well-calibrated';
            const noteHtml  = `<div style="margin-top:5px;padding:4px 8px;background:#1a1a18;border-left:3px solid ${confColor};border-radius:0 3px 3px 0;font-size:9px;font-family:'IBM Plex Mono',monospace;color:#8a8880;display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              <span style="color:${confColor};font-weight:700;">${confLabel} confidence</span>
              <span>D+7 ±${mae7.toFixed(1)}pp${mae14 != null ? ` · D+14 ±${mae14.toFixed(1)}pp` : ''}${mae30 != null ? ` · D+30 ±${mae30.toFixed(1)}pp` : ''}${biasDir}</span>
              ${n7 ? `<span style="color:#5a5953;">${n7} data pts · <button onclick="setModalTab('accuracy',document.getElementById('mTab6'))" style="background:none;border:none;color:#5a5953;cursor:pointer;text-decoration:underline;font-size:9px;padding:0;">view forecast track record</button></span>` : ''}
            </div>`;
            summaryEl2.innerHTML = summaryEl2.innerHTML + noteHtml;
          }
        }

        // ── Uncertainty cone on projection line ──────────────────────────
        const chart = charts.modalTrend;
        if (!chart || !projData.some(v => v != null)) return;

        const r7c  = (acc?.summary || []).find(r => r.site === modalSite && r.metric === modalMetric && +r.horizon_days === 7);
        const r14c = (acc?.summary || []).find(r => r.site === modalSite && r.metric === modalMetric && +r.horizon_days === 14);
        const r30c = (acc?.summary || []).find(r => r.site === modalSite && r.metric === modalMetric && +r.horizon_days === 30);
        const m7  = r7c?.mae  != null ? +r7c.mae  : null;
        const m14 = r14c?.mae != null ? +r14c.mae : null;
        const m30 = r30c?.mae != null ? +r30c.mae : null;
        if (m7 == null && m14 == null && m30 == null) return;

        // Linear interpolation: MAE grows with horizon → widening cone
        const todayMs = (() => { const t = new Date(); t.setHours(0,0,0,0); return t.getTime(); })();
        const getMaeForDays = d => {
          if (d <= 0)  return 0;
          if (m7  != null && d <= 7)  return m7  * (d / 7);
          if (m7  != null && m14 != null && d <= 14) return m7  + (m14 - m7)  * ((d -  7) / 7);
          if (m14 != null && m30 != null && d <= 30) return m14 + (m30 - m14) * ((d - 14) / 16);
          return m30 ?? m14 ?? m7 ?? 0;
        };

        const upperBand = projData.map((v, i) => {
          if (v == null) return null;
          const d = Math.max(0, Math.round((new Date(allLabels[i]).getTime() - todayMs) / 86400000));
          return Math.min(100, +(v + getMaeForDays(d)).toFixed(2));
        });
        const lowerBand = projData.map((v, i) => {
          if (v == null) return null;
          const d = Math.max(0, Math.round((new Date(allLabels[i]).getTime() - todayMs) / 86400000));
          return Math.max(0, +(v - getMaeForDays(d)).toFixed(2));
        });

        const maxMae = m30 ?? m14 ?? m7;
        const bandAlpha = maxMae > 4 ? '2a' : maxMae > 2 ? '22' : '18';
        const fcstIdx = chart.data.datasets.findIndex(d => d.label === 'Forecast (regression)');
        if (fcstIdx < 0) return;
        // Splice band datasets directly before the forecast line so they render behind it
        chart.data.datasets.splice(fcstIdx, 0,
          { label: '_bandUpper', data: upperBand, borderWidth: 0, pointRadius: 0, fill: '+1', backgroundColor: color + bandAlpha, tension: 0.3 },
          { label: '_bandLower', data: lowerBand, borderWidth: 0, pointRadius: 0, fill: false, backgroundColor: 'transparent', tension: 0.3 }
        );
        chart.update('none');
      });

      // WRO impact chip — shown when pending inbound would materially move utilisation
      const _totalCap = +(s?.Total_cube_capacity || 0);
      const _wroImpactPp = (_totalCap > 0 && wroTotalCube > 0)
        ? (wroTotalCube / _totalCap * 100) : 0;
      const wroChip = (_wroImpactPp >= 1) ? (() => {
        const impStr  = _wroImpactPp.toFixed(1);
        const cuStr   = wroTotalCube >= 1000
          ? `${(wroTotalCube / 1000).toFixed(0)}k` : Math.round(wroTotalCube).toLocaleString();
        const chipCol = _wroImpactPp >= 10 ? '#ef4444' : _wroImpactPp >= 5 ? '#f97316' : '#f59e0b';
        const d85note = wroD85Days != null
          ? ` · hits 85% in <strong style="color:${chipCol};">${wroD85Days}d</strong> with WRO`
          : (currentUtil != null && currentUtil + _wroImpactPp >= 85 ? ` · <strong style="color:${chipCol};">crosses 85% on arrival</strong>` : '');
        return `<div style="margin-top:5px;padding:4px 8px;background:#1a120a;border-left:3px solid ${chipCol};border-radius:0 3px 3px 0;font-size:9px;font-family:'IBM Plex Mono',monospace;color:#c8c6c1;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <span style="color:${chipCol};font-weight:700;">⚠ WRO RISK</span>
          <span>${cuStr} cu ft inbound · <strong>+${impStr}pp</strong> on arrival${d85note}</span>
          <span style="color:#5a5953;">regression alone understates pressure</span>
        </div>`;
      })() : '';

      summaryEl.innerHTML = `
        <span style="font-size:10px;font-family:IBM Plex Mono,monospace;line-height:1.5;">
          ${storySentence}
          &nbsp;<span style="color:#a78bfa;font-size:9px;">⋯ projected</span>
        </span>${wroChip}`;
      summaryEl.style.display = "block";
    } else {
      summaryEl.innerHTML = "";
      summaryEl.style.display = "none";
    }
  }

  // Register crosshair inline plugin for this chart instance
  const crosshairPlugin = {
    id: "crosshairPlugin",
    afterDraw(chart) {
      if (!chart._crosshairX) return;
      const { ctx: c, chartArea: { top, bottom } } = chart;
      c.save();
      c.beginPath();
      c.setLineDash([3, 3]);
      c.strokeStyle = "#9ca3af66";
      c.lineWidth = 1;
      c.moveTo(chart._crosshairX, top);
      c.lineTo(chart._crosshairX, bottom);
      c.stroke();
      c.setLineDash([]);
      c.restore();
    },
    afterEvent(chart, args) {
      const e = args.event;
      if (e.type === "mousemove") { chart._crosshairX = e.x; chart.draw(); }
      else if (e.type === "mouseout") { chart._crosshairX = null; chart.draw(); }
    }
  };

  charts.modalTrend = new Chart(ctx, {
    type: "line",
    plugins: [crosshairPlugin],
    data: {
      labels: allLabels,
      datasets: [
        {
          label,
          data: histData,
          borderColor: color,
          backgroundColor: color + "18",
          borderWidth: 2.5,
          pointRadius: 2,
          tension: 0.3,
          fill: true,
          spanGaps: true,
        },
        {
          label: "Forecast (regression)",
          data: projData,
          // Plateau sites (≥85%, near-flat slope): amber dashed to show "holding at capacity"
          // Filling sites: region color dashed to show continued trajectory
          borderColor: (regSlope !== null && Math.abs(regSlope) < 0.02 && (currentUtil||0) >= 85)
            ? "#f59e0b" : color,
          backgroundColor: (regSlope !== null && Math.abs(regSlope) < 0.02 && (currentUtil||0) >= 85)
            ? "#f59e0b10" : color + "10",
          borderWidth: 2,
          borderDash: (regSlope !== null && Math.abs(regSlope) < 0.02 && (currentUtil||0) >= 85)
            ? [3, 3] : [5, 4],
          pointRadius: projData.map(v => v != null ? 4 : 0),
          pointHoverRadius: 7,
          pointBackgroundColor: (regSlope !== null && Math.abs(regSlope) < 0.02 && (currentUtil||0) >= 85)
            ? "#f59e0bcc" : color + "cc",
          pointBorderColor: (regSlope !== null && Math.abs(regSlope) < 0.02 && (currentUtil||0) >= 85)
            ? "#f59e0b" : color,
          pointBorderWidth: 1.5,
          pointHitRadius: 12,
          tension: 0.3,
          fill: false,
          spanGaps: false,
        },
        ...(wroAdjValues.length ? [{
          label: "With pending WRO",
          data: wroAdjData,
          borderColor: "#f97316",
          backgroundColor: "#f9731610",
          borderWidth: 2,
          borderDash: [4, 3],
          pointRadius: wroAdjData.map(v => v != null ? 3 : 0),
          pointHoverRadius: 6,
          pointBackgroundColor: "#f97316cc",
          pointBorderColor: "#f97316",
          pointBorderWidth: 1,
          pointHitRadius: 10,
          tension: 0.3,
          fill: false,
          spanGaps: false,
        }] : [])
      ]
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      // Crosshair plugin — vertical line follows cursor across historical + forecast
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          ...TOOLTIP_DEFAULTS,
          mode: "index",
          intersect: false,
          callbacks: {
            filter: item => !item.dataset.label?.startsWith('_band'),
            title:  items => {
              const lbl = items[0].label;
              // Mark forecast dates clearly — only future dates get the forecast label
              const today = new Date(); today.setHours(0,0,0,0);
              const isForecast = items.some(i => i.dataset.label === 'Forecast (regression)' && i.raw != null)
                              && new Date(lbl) > today;
              return isForecast ? `📅 ${lbl}  (forecast)` : lbl;
            },
            label:  item  => {
              if (item.dataset.label === 'Forecast (regression)') {
                if (item.raw == null) return null;
                const today    = new Date(); today.setHours(0,0,0,0);
                const ptDate   = new Date(item.label);
                const daysOut  = Math.round((ptDate - today) / 86400000);
                if (daysOut <= 0) return null;
                return ` ⋯ Trend only: ${item.raw.toFixed(1)}% · ${daysOut}d from now`;
              }
              if (item.dataset.label === 'With pending WRO') {
                if (item.raw == null) return null;
                const today   = new Date(); today.setHours(0,0,0,0);
                const daysOut = Math.round((new Date(item.label) - today) / 86400000);
                if (daysOut <= 0) return null;
                return ` ⚠ With WRO: ${item.raw.toFixed(1)}% · ${daysOut}d from now`;
              }
              if (item.dataset.label?.startsWith('_band')) return null;
              return ` ${label}: ${item.raw != null ? item.raw.toFixed(1) + (isPercent ? "%" : "") : "—"}`;
            },
            afterBody: items => {
              // For forecast points: show remaining days to 85/90/100 from that point
              const fcstItem = items.find(i => i.dataset.label === 'Forecast (regression)' && i.raw != null);
              if (fcstItem && isPercent && regSlope != null && regSlope > 0) {
                const projUtil = fcstItem.raw;
                const rem85  = projUtil < 85  ? Math.round((85  - projUtil) / (regSlope * 7)) : null;
                const rem90  = projUtil < 90  ? Math.round((90  - projUtil) / (regSlope * 7)) : null;
                const rem100 = projUtil < 100 ? Math.round((100 - projUtil) / (regSlope * 7)) : null;
                const urgC   = d => d == null ? "#9ca3af" : d <= 2 ? "#ef4444" : d <= 4 ? "#f59e0b" : "#22c55e";
                const fmtW   = d => d == null ? "already reached" : d <= 0 ? "this week" : `${d}wk away`;
                const lines  = ["─────────────────────", " From this point:"];
                if (rem85  != null) lines.push(` → 85%:  ${fmtW(rem85)}`);
                if (rem90  != null) lines.push(` → 90%:  ${fmtW(rem90)}`);
                if (rem100 != null) lines.push(` → 100%: ${fmtW(rem100)}`);
                lines.push(` Slope: +${(regSlope * 7).toFixed(2)}%/wk`);
                return lines;
              }
              // Historical data path — location breakdown
              if (!isPercent) return [];
              const date = items[0].label;
              const rows = (USER_SITE_HISTORY || []).filter(d =>
                d.SiteName === modalSite && String(d.weekstart).split("T")[0] === date
              );
              if (!rows.length) return [];

              const BIN_TYPES    = new Set([1, 6, 10, 11]);
              const SHELF_TYPES  = new Set([3, 7]);
              const PALLET_TYPES = new Set([2, 4, 5, 8, 9]);

              let bins = 0, shelves = 0, pallets = 0;
              rows.forEach(r => {
                const locs = r.loc_count || 0;
                const tid  = r.TypeId;
                if (BIN_TYPES.has(tid))         bins    += locs;
                else if (SHELF_TYPES.has(tid))  shelves += locs;
                else if (PALLET_TYPES.has(tid)) pallets += locs;
              });
              const nonPallets = bins + shelves;
              const total      = nonPallets + pallets;
              if (!total) return [];

              const allDates = [...new Set((USER_SITE_HISTORY || [])
                .filter(d => d.SiteName === modalSite)
                .map(d => String(d.weekstart).split("T")[0]))].sort();
              const idx      = allDates.indexOf(date);
              const prevDate = idx > 0 ? allDates[idx - 1] : null;
              let prevBins = 0, prevShelves = 0, prevPallets = 0;
              if (prevDate) {
                (USER_SITE_HISTORY || [])
                  .filter(d => d.SiteName === modalSite && String(d.weekstart).split("T")[0] === prevDate)
                  .forEach(r => {
                    const locs = r.loc_count || 0;
                    const tid  = r.TypeId;
                    if (BIN_TYPES.has(tid))         prevBins    += locs;
                    else if (SHELF_TYPES.has(tid))  prevShelves += locs;
                    else if (PALLET_TYPES.has(tid)) prevPallets += locs;
                  });
              }
              const prevNonPallets = prevBins + prevShelves;
              const prevTotal      = prevNonPallets + prevPallets;

              const fmtDelta = (curr, prev) => {
                if (!prevDate || prev === 0) return "";
                const d = curr - prev;
                if (d === 0) return " (nc)";
                return d > 0 ? ` (+${d.toLocaleString()})` : ` (${d.toLocaleString()})`;
              };

              const lines = ["─────────────────────"];
              lines.push(` Locs: ${total.toLocaleString()}${fmtDelta(total, prevTotal)}`);
              lines.push(`  Pallets:     ${pallets.toLocaleString()}${fmtDelta(pallets, prevPallets)}`);
              lines.push(`  Non-pallets: ${nonPallets.toLocaleString()}${fmtDelta(nonPallets, prevNonPallets)}`);
              if (bins)    lines.push(`    Bins:    ${bins.toLocaleString()}${fmtDelta(bins, prevBins)}`);
              if (shelves) lines.push(`    Shelves: ${shelves.toLocaleString()}${fmtDelta(shelves, prevShelves)}`);
              return lines;
            },
          }
        },
      },
      scales: {
        x: { ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, maxTicksLimit: 10 }, grid: { color: "#2a2a27" } },
        y: {
          min: 0,
          max: isPercent ? 100 : undefined,
          ticks: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, callback: v => isPercent ? v + "%" : isDensity ? v.toFixed(1) + " cu/sf" : v.toLocaleString() },
          grid: { color: "#2a2a27" },
          title: { display: true, text: label, color: "#5a5953", font: { size: 10 } }
        }
      }
    }
  });
  } catch (err) {
    console.error("renderModalTrend error:", err);
  } finally {
    _modalTrendRendering = false;
  }
}

// Close modal on backdrop click
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("siteModal").addEventListener("click", e => {
    if (e.target === document.getElementById("siteModal")) closeModal();
  });
});

// ── Leaderboard CSV Export ───────────────────────────────────────
function exportLeaderboard() {
  const fmt = n => Math.round(n).toLocaleString();

  if (!USER_SITE_HISTORY || !USER_SITE_HISTORY.length) {
    alert("No live data available — hit Refresh first.");
    return;
  }

  const BIN_TYPES    = new Set([1, 6, 10, 11]);
  const SHELF_TYPES  = new Set([3, 7]);
  const PALLET_TYPES = new Set([2, 4, 5, 8, 9]);

  const allDates   = [...new Set(USER_SITE_HISTORY.map(d => d.weekstart))].sort();
  const latestDate = allDates[allDates.length - 1];
  const latestMs   = new Date(latestDate).getTime();
  const target7d   = latestMs - 7 * 24 * 60 * 60 * 1000;
  const prevDate   = allDates.reduce((best, d) => {
    const diff = Math.abs(new Date(d).getTime() - target7d);
    if (diff <= 86400000) return (!best || diff < Math.abs(new Date(best).getTime() - target7d)) ? d : best;
    return best;
  }, null);

  const latestRows = USER_SITE_HISTORY.filter(d => d.weekstart === latestDate);
  const prevRows   = prevDate ? USER_SITE_HISTORY.filter(d => d.weekstart === prevDate) : [];
  const prevMap    = {};
  prevRows.forEach(r => { prevMap[r.UserId] = (prevMap[r.UserId] || 0) + (r.Product_cube_stored || 0); });

  const byMerchant = {};
  latestRows.forEach(r => {
    const uid = r.UserId;
    if (!byMerchant[uid]) byMerchant[uid] = { cube: 0, units: 0, locs: 0, bins: 0, shelves: 0, pallets: 0, reach: 0, skus: 0, sites: new Set() };
    const m = byMerchant[uid];
    m.cube  += r.Product_cube_stored || 0;
    m.units += r.units_stored        || 0;
    m.skus  += r.dist_SKUs           || 0;
    m.reach += r.reach_occ_loc_count || 0;
    const lc = r.loc_count || 0;
    const tid = r.TypeId;
    if (BIN_TYPES.has(tid))         { m.bins    += lc; m.locs += lc; }
    else if (SHELF_TYPES.has(tid))  { m.shelves += lc; m.locs += lc; }
    else if (PALLET_TYPES.has(tid)) { m.pallets += lc; m.locs += lc; }
    m.sites.add(r.SiteName);
  });

  // Apply same filters as leaderboard
  const segFilter = document.getElementById("mlSegFilter")?.value  || "";
  const ippFilter = document.getElementById("mlIppFilter")?.value  || "";
  const search    = (document.getElementById("mlSearch")?.value    || "").toLowerCase();
  const sortBy    = document.getElementById("mlSortBy")?.value     || "cube";

  let merchants = Object.entries(byMerchant).map(([uid, v]) => {
    const m    = getMerchant(+uid);
    const prev = prevMap[uid] || 0;
    const cube = v.cube;
    return {
      uid: +uid,
      name:          m.CompanyName          || `User ${uid}`,
      email:         m.Email                || "",
      segment:       m.Fin_segment          || "—",
      ipp:           m.Ipp_flag             || "Non-IPP",
      tenure:        m.Merchant_Tenure      || "—",
      hazmat:        m.Hazmat_flag          || "—",
      gmp:           m.GMP_GFSI_flag        || "—",
      l1cat:         m.L1Category           || "—",
      plancat:       m.PlanningCategory     || "—",
      parent:        m.Parent_Account       || "No parent",
      csm:           m.SupportManagerName   || "—",
      cube,
      prev,
      cube_delta:    prev > 0 ? cube - prev : null,
      cube_delta_pct: prev > 0 ? ((cube - prev) / prev * 100) : null,
      locs:          v.locs,
      bins:          v.bins,
      shelves:       v.shelves,
      pallets:       v.pallets,
      reach:         v.reach,
      pct_pallets:   v.locs > 0 ? (v.pallets / v.locs * 100) : null,
      pct_reach:     v.locs > 0 ? (v.reach   / v.locs * 100) : null,
      units:         v.units,
      skus:          v.skus,
      avg_cube_unit: v.units > 0 ? (cube / v.units) : null,
      site_count:    v.sites.size,
      sites:         [...v.sites].join("; "),
    };
  });

  const catFilterEx = document.getElementById("mlCatFilter")?.value || "";
  if (segFilter)   merchants = merchants.filter(m => m.segment === segFilter);
  if (ippFilter)   merchants = merchants.filter(m => m.ipp     === ippFilter);
  if (catFilterEx) merchants = merchants.filter(m => m.l1cat   === catFilterEx);
  if (search)      merchants = merchants.filter(m => m.name.toLowerCase().includes(search) || String(m.uid).includes(search));

  if (sortBy === "cube")   merchants.sort((a, b) => b.cube  - a.cube);
  if (sortBy === "locs")   merchants.sort((a, b) => b.locs  - a.locs);
  if (sortBy === "units")  merchants.sort((a, b) => b.units - a.units);
  if (sortBy === "growth") merchants.sort((a, b) => (b.cube_delta ?? -Infinity) - (a.cube_delta ?? -Infinity));

  const headers = [
    "Rank","UserId","CompanyName","Email","Segment","IPP_Flag","Tenure",
    "Hazmat","GMP_GFSI","L1_Category","Planning_Category","Parent_Account","CSM",
    "Cube_cu","Cube_prev_cu","Cube_7d_Delta_cu","Cube_7d_Delta_pct",
    "Total_Locs","Bins","Shelves","Pallets","Reachable_Locs",
    "Pct_Pallets","Pct_Reachable","Units","SKUs","Avg_Cube_per_Unit",
    "Site_Count","Sites","As_of_Date","Vs_Date"
  ];

  const r2 = n => n != null ? Math.round(n * 100) / 100 : "";

  const csvRows = merchants.map((r, i) => [
    i+1, r.uid, `"${r.name}"`, `"${r.email}"`, r.segment, r.ipp, r.tenure,
    r.hazmat, r.gmp, `"${r.l1cat}"`, `"${r.plancat}"`, `"${r.parent}"`, `"${r.csm}"`,
    r2(r.cube), r2(r.prev), r2(r.cube_delta), r2(r.cube_delta_pct),
    r.locs, r.bins, r.shelves, r.pallets, r.reach,
    r2(r.pct_pallets), r2(r.pct_reach), r.units, r.skus, r2(r.avg_cube_unit),
    r.site_count, `"${r.sites}"`, latestDate, prevDate || ""
  ].join(","));

  const csv  = [headers.join(","), ...csvRows].join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const url  = URL.createObjectURL(blob);
  const a    = document.createElement("a");
  a.href     = url;
  a.download = `merchant_leaderboard_${latestDate}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

// ── Network Merchant Leaderboard ─────────────────────────────────

// ── Leaderboard Multi-Select Helpers ─────────────────────────────

function toggleMlDropdown(menuId, btn) {
  // Close all other open menus first
  document.querySelectorAll('.ml-multisel-menu.open').forEach(m => {
    if (m.id !== menuId) m.classList.remove('open');
  });
  const menu = document.getElementById(menuId);
  menu.classList.toggle('open');
  btn.classList.toggle('active', menu.classList.contains('open'));
}

// Close dropdowns when clicking outside
document.addEventListener('click', e => {
  if (!e.target.closest('.ml-multisel')) {
    document.querySelectorAll('.ml-multisel-menu.open').forEach(m => m.classList.remove('open'));
    document.querySelectorAll('.ml-multisel-btn.active').forEach(b => b.classList.remove('active'));
  }
});

function mlSelectAll(menuId, prefix, allChk) {
  document.querySelectorAll(`#${menuId} input[data-ml="${prefix}"]`)
    .forEach(c => { c.checked = allChk.checked; });
  updateMlCount(menuId, prefix);
  buildMerchantLeaderboard();
}

function mlCheckItem(menuId, prefix) {
  const all  = document.querySelectorAll(`#${menuId} input[data-ml="${prefix}"]`);
  const chkd = [...all].filter(c => c.checked);
  const allChk = document.querySelector(`#${menuId} .ml-select-all input`);
  if (allChk) allChk.checked = chkd.length === all.length;
  updateMlCount(menuId, prefix);
  buildMerchantLeaderboard();
}

function updateMlCount(menuId, prefix) {
  const all   = document.querySelectorAll(`#${menuId} input[data-ml="${prefix}"]`);
  const chkd  = [...all].filter(c => c.checked);
  const isAll = chkd.length === all.length;
  // Find count badge — button is sibling of menu in same .ml-multisel
  const wrap  = document.getElementById(menuId)?.closest('.ml-multisel');
  const badge = wrap?.querySelector('.ml-multisel-count');
  const btn   = wrap?.querySelector('.ml-multisel-btn');
  if (badge) {
    badge.textContent = isAll ? '' : chkd.length;
    badge.classList.toggle('visible', !isAll);
  }
  if (btn) btn.classList.toggle('active', !isAll);
}

function filterMlDropdown(menuId, query) {
  const q = query.toLowerCase();
  document.querySelectorAll(`#${menuId} .ml-multisel-item:not(.ml-select-all)`).forEach(item => {
    const txt = item.textContent.toLowerCase();
    item.classList.toggle('ml-hidden', q.length > 0 && !txt.includes(q));
  });
}

function getMlSelected(menuId, prefix) {
  // Returns Set of checked values, or null if all checked (= no filter)
  const all  = [...document.querySelectorAll(`#${menuId} input[data-ml="${prefix}"]`)];
  if (!all.length) return null;
  const chkd = all.filter(c => c.checked).map(c => c.value);
  return chkd.length === all.length ? null : new Set(chkd);
}

function populateMlDropdown(menuId, prefix, values, onchange) {
  const menu = document.getElementById(menuId);
  if (!menu) return;
  // Find the divider — insert items after it
  const divider = menu.querySelector('.ml-multisel-divider');
  if (!divider) return;
  // Clear any previously inserted items
  [...menu.querySelectorAll(`label[data-mlitem="${prefix}"]`)].forEach(el => el.remove());

  values.forEach(v => {
    const label = document.createElement('label');
    label.className = 'ml-multisel-item';
    label.dataset.mlitem = prefix;
    label.innerHTML = `<input type="checkbox" data-ml="${prefix}" value="${v.replace(/"/g,'&quot;')}" checked onchange="${onchange}"> ${v}`;
    menu.appendChild(label);
  });
}

// ── Init leaderboard multi-select dropdowns ───────────────────────
// Called once after ALL_SITES is populated, and on re-init
let _mlFiltersReady = false;
function initMlFilters() {
  if (!ALL_SITES.length) return;

  // Re-populate FC multi-select if site list has changed or first run
  const currentFcs = [...new Set(ALL_SITES.map(s => s.SiteName).filter(Boolean))].sort();
  const existingFcs = [...document.querySelectorAll("#mlFcMenu input[data-ml='mlFc']")].map(i => i.value);

  if (JSON.stringify(existingFcs) !== JSON.stringify(currentFcs)) {
    populateMlDropdown("mlFcMenu", "mlFc", currentFcs, "mlCheckItem('mlFcMenu','mlFc')");
  }
  _mlFiltersReady = true;
}

function buildMerchantLeaderboard() {
  const body = document.getElementById("merchantLeaderBody");
  if (!body) return;

  const segFilter  = document.getElementById("mlSegFilter")?.value  || "";
  const ippFilter  = document.getElementById("mlIppFilter")?.value  || "";
  const catFilter  = document.getElementById("mlCatFilter")?.value  || "";
  const sortBy     = document.getElementById("mlSortBy")?.value     || "cube";
  const search     = (document.getElementById("mlSearch")?.value    || "").toLowerCase();

  // Populate L1 Category options dynamically from MERCHANT_DIM
  const catSel = document.getElementById("mlCatFilter");
  if (catSel && catSel.options.length <= 1) {
    const cats = [...new Set(MERCHANT_DIM.map(m => m.L1Category).filter(Boolean))].sort();
    cats.forEach(c => {
      const o = document.createElement("option");
      o.value = c; o.textContent = c;
      catSel.appendChild(o);
    });
  }

  // Populate Region + FC multi-selects (repopulate if ALL_SITES changed)
  initMlFilters();
  // Read active selections (null = all selected = no filter)
  // mlRegionFilter drives region on the Merchant tab (independent of osRegion on Story tab)
  const _sharedRegion = document.getElementById('mlRegionFilter')?.value || '';
  const mlRegions = _sharedRegion
    ? new Set([_sharedRegion])
    : null;
  const mlFcs     = getMlSelected("mlFcMenu", "mlFc");

  const fmt = n => Math.round(n).toLocaleString();

  if (!USER_SITE_HISTORY || !USER_SITE_HISTORY.length) {
    body.innerHTML = `<div style="padding:32px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">
      Hit Refresh to load live merchant data</div>`;
    return;
  }

  const BIN_TYPES    = new Set([1, 6, 10, 11]);
  const SHELF_TYPES  = new Set([3, 7]);
  const PALLET_TYPES = new Set([2, 4, 5, 8, 9]);

  // Get latest and prev dates across all sites
  const allDates   = [...new Set(USER_SITE_HISTORY.map(d => d.weekstart))].sort();
  const latestDate = allDates[allDates.length - 1];
  const latestMs   = new Date(latestDate).getTime();
  const target7d   = latestMs - 7 * 24 * 60 * 60 * 1000;
  const prevDate   = allDates.reduce((best, d) => {
    const diff = Math.abs(new Date(d).getTime() - target7d);
    if (diff <= 86400000) return (!best || diff < Math.abs(new Date(best).getTime() - target7d)) ? d : best;
    return best;
  }, null);

  const latestRows = USER_SITE_HISTORY.filter(d => {
    if (d.weekstart !== latestDate)                  return false;
    if (mlRegions && !mlRegions.has(d.regionname))  return false;
    if (mlFcs && !mlFcs.has(d.SiteName))            return false;
    return true;
  });
  const prevRows = prevDate ? USER_SITE_HISTORY.filter(d => {
    if (d.weekstart !== prevDate)                    return false;
    if (mlRegions && !mlRegions.has(d.regionname))  return false;
    if (mlFcs && !mlFcs.has(d.SiteName))            return false;
    return true;
  }) : [];

  // Aggregate prev cube + SKUs per merchant
  const prevMap    = {};
  const prevSkuMap = {};
  // Track max true_dist_SKUs per merchant (cross-TypeId correct count)
  // true_dist_SKUs is the same value for all TypeId rows of the same merchant×site×date,
  // so MAX across rows gives the correct network-wide distinct SKU count.
  prevRows.forEach(r => {
    prevMap[r.UserId]    = (prevMap[r.UserId]    || 0) + (r.Product_cube_stored || 0);
    prevSkuMap[r.UserId] = Math.max(prevSkuMap[r.UserId] || 0, r.true_dist_SKUs || r.dist_SKUs || 0);
  });

  // Aggregate latest by merchant — network-wide
  const byMerchant = {};
  latestRows.forEach(r => {
    const uid = r.UserId;
    if (!byMerchant[uid]) byMerchant[uid] = { cube: 0, units: 0, locs: 0, bins: 0, shelves: 0, pallets: 0, reach: 0, skus: 0, sites: new Set() };
    const m = byMerchant[uid];
    m.cube  += r.Product_cube_stored  || 0;
    m.units += r.units_stored         || 0;
    // Use true_dist_SKUs (cross-TypeId correct) when available; fall back to dist_SKUs
    m.skus  = Math.max(m.skus, r.true_dist_SKUs || r.dist_SKUs || 0);
    m.reach += r.reach_occ_loc_count  || 0;
    const lc = r.loc_count || 0;
    const tid = r.TypeId;
    if (BIN_TYPES.has(tid))         { m.bins    += lc; m.locs += lc; }
    else if (SHELF_TYPES.has(tid))  { m.shelves += lc; m.locs += lc; }
    else if (PALLET_TYPES.has(tid)) { m.pallets += lc; m.locs += lc; }
    m.sites.add(r.SiteName);
  });

  const segColors = {
    "SMB": "#3b82f6", "Mid-Market": "#8b5cf6", "Enterprise": "#0f766e",
    "Strategic": "#f59e0b", "TikTok": "#e11d48", "Micro": "#0891b2",
    "Small": "#6366f1", "—": "#9ca3af"
  };

  // Build ranked list with merchant dim data applied + filters
  let merchants = Object.entries(byMerchant).map(([uid, v]) => {
    const m    = getMerchant(+uid);
    const prev = prevMap[uid] || 0;
    return {
      uid: +uid, ...v,
      sites: [...v.sites],
      skus: v.skus,
      reach: v.reach,
      prev,
      skuPrev: prevSkuMap[+uid] || 0,
      growth: prev > 0 ? ((v.cube - prev) / prev * 100) : null,
      name:   m.CompanyName  || `User ${uid}`,
      seg:    m.Fin_segment  || "—",
      ipp:    m.Ipp_flag     || "Non-IPP",
      tenure: m.Merchant_Tenure || "—",
      csm:    m.SupportManagerName || "—",
      cat:    m.L1Category       || "—",
      parent: m.Parent_Account && m.Parent_Account !== "No parent" ? m.Parent_Account : null,
    };
  });

  // Apply filters
  if (segFilter) merchants = merchants.filter(m => m.seg    === segFilter);
  if (ippFilter) merchants = merchants.filter(m => m.ipp    === ippFilter);
  if (catFilter) merchants = merchants.filter(m => m.cat    === catFilter);
  if (search)    merchants = merchants.filter(m => m.name.toLowerCase().includes(search) || String(m.uid).includes(search));

  // Sort
  if (sortBy === "cube")   merchants.sort((a, b) => b.cube  - a.cube);
  if (sortBy === "locs")   merchants.sort((a, b) => b.locs  - a.locs);
  if (sortBy === "units")  merchants.sort((a, b) => b.units - a.units);
  // Sort by absolute cube delta (not %) — filters out noise from tiny merchants
  if (sortBy === "growth") merchants.sort((a, b) => {
    const da = a.prev > 0 ? a.cube - a.prev : -Infinity;
    const db = b.prev > 0 ? b.cube - b.prev : -Infinity;
    return db - da;
  });

  const top = merchants.slice(0, 25);
  const maxCube = top[0]?.cube || 1;

  // Update subtitle
  const sub = document.getElementById("merchantLeaderSub");
  if (sub) sub.textContent = `${merchants.length} merchants · as of ${latestDate} · ▲▼ vs ${prevDate || "—"} · showing top ${Math.min(25, merchants.length)}`;

  if (!top.length) {
    body.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">No merchants match filters</div>`;
    return;
  }

  const rows = top.map((r, i) => {
    const segCol  = segColors[r.seg] || "#5a5953";
    const ipp     = r.ipp === "IPP"
      ? `<span style="background:rgba(245,158,11,0.1);color:#f59e0b;border:1px solid rgba(245,158,11,0.3);border-radius:2px;padding:1px 5px;font-size:9px;font-weight:600;margin-left:4px;">IPP</span>` : "";
    const barPct  = Math.min(100, (r.cube / maxCube * 100)).toFixed(1);
    const barCol  = barPct > 60 ? "#ef4444" : barPct > 30 ? "#f59e0b" : "#22c55e";
    const dVal    = r.prev > 0 ? r.cube - r.prev : null;
    const dHtml   = dVal !== null
      ? `<span style="font-size:9px;color:${dVal >= 0 ? "#ef4444" : "#22c55e"};margin-left:3px;">${dVal >= 0 ? "▲" : "▼"} ${fmt(Math.abs(dVal))}</span>` : "";
    const absDelta = r.prev > 0 ? r.cube - r.prev : null;
    const growHtml = absDelta !== null
      ? `<span style="font-size:11px;font-weight:600;color:${absDelta >= 0 ? "#ef4444" : "#22c55e"};">
           ${absDelta >= 0 ? "▲" : "▼"} ${fmt(Math.abs(absDelta))} cu
         </span>
         <span style="font-size:9px;color:#5a5953;margin-left:3px;">${r.growth !== null ? Math.abs(r.growth).toFixed(1)+"%" : ""}</span>`
      : `<span style="color:#5a5953;font-size:9px;">—</span>`;
    const sitesHtml = r.sites.length > 1
      ? `<span style="font-size:9px;color:#8b5cf6;font-family:IBM Plex Mono,monospace;">${r.sites.length} sites</span>`
      : `<span style="font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;">${r.sites[0] || "—"}</span>`;
    const pctPallets  = r.locs > 0 ? (r.pallets / r.locs * 100).toFixed(0) : null;
    const pctPallHtml = pctPallets !== null ? `<span style="color:#8b5cf6;">${pctPallets}% pallet</span>` : "";
    const pctReach    = r.locs > 0 ? (r.reach / r.locs * 100).toFixed(0) : null;
    const pctReachHtml = pctReach !== null ? `<span style="color:#3b82f6;">${pctReach}% reach</span>` : "";
    const avgCubeUnit = r.units > 0 ? (r.cube / r.units) : null;
    const avgCubeHtml = avgCubeUnit !== null ? `<span style="color:#0f766e;">${avgCubeUnit.toFixed(3)} cu/u</span>` : "";

    return `<tr style="border-bottom:1px solid #1e1e1c;${i % 2 === 0 ? '' : 'background:#1e1e1c;'}cursor:pointer;"
      onclick="_mlOpenModal(${r.uid})"
      onmouseover="this.style.background='#252520'" onmouseout="this.style.background='${i%2===0?'transparent':'#1e1e1c'}'">
      <td style="padding:6px 8px;font-size:11px;color:#5a5953;font-family:IBM Plex Mono,monospace;width:24px;">${i+1}</td>
      <td style="padding:6px 8px;font-size:12px;font-weight:600;color:#e8e6e1;min-width:180px;max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
        ${r.name}${ipp}
        ${r.cat && r.cat !== "—" ? `<div style="font-size:9px;color:#6366f1;font-family:IBM Plex Mono,monospace;">${r.cat}</div>` : ""}
        ${r.parent ? `<div style="font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;">↳ ${r.parent}</div>` : ""}
      </td>
      <td style="padding:6px 8px;">
        <span style="background:${segCol}18;color:${segCol};border:1px solid ${segCol}44;border-radius:2px;padding:1px 6px;font-size:9px;font-family:IBM Plex Mono,monospace;font-weight:600;white-space:nowrap;">${r.seg}</span>
      </td>
      <td style="padding:6px 8px;font-size:11px;font-family:IBM Plex Mono,monospace;text-align:right;white-space:nowrap;">
        <div>${fmt(r.cube)} cu ${dHtml}</div>
        <div style="background:#2a2a27;border-radius:2px;height:4px;width:80px;margin-top:3px;">
          <div style="background:${barCol};height:4px;border-radius:2px;width:${barPct}%;"></div>
        </div>
      </td>
      <td style="padding:6px 8px;font-size:10px;font-family:IBM Plex Mono,monospace;white-space:nowrap;">
        <div style="font-weight:600;color:#8a8880;">${fmt(r.locs)} locs</div>
        <div style="font-size:9px;margin-top:2px;">${[pctPallHtml, pctReachHtml, avgCubeHtml].filter(Boolean).join(' · ')}</div>
      </td>
      <td style="padding:6px 8px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;white-space:nowrap;">${fmt(r.units)} units</td>
      <td style="padding:6px 8px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;white-space:nowrap;">
        <div>${fmt(r.skus)} SKUs</div>
        ${r.skuPrev > 0 ? `<div style="font-size:9px;color:${r.skus - r.skuPrev >= 0 ? '#22c55e' : '#ef4444'};">
          ${r.skus - r.skuPrev >= 0 ? '▲' : '▼'} ${fmt(Math.abs(r.skus - r.skuPrev))}
        </div>` : ''}
      </td>
      <td style="padding:6px 8px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;">${sitesHtml}</td>
      <td style="padding:6px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${r.csm}">${r.csm}</td>
    </tr>`;
  }).join("");

  body.innerHTML = `<table style="width:100%;border-collapse:collapse;">
    <thead>
      <tr style="border-bottom:1px solid #2a2a27;position:sticky;top:0;background:#161614;z-index:1;">
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">#</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">MERCHANT</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">SEGMENT</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:right;font-weight:500;">CUBE</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">LOCATIONS</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">UNITS</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">SKUs</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">SITE(S)</th>
        <th style="padding:4px 8px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">CSM</th>
      </tr>
    </thead>
    <tbody>${rows}</tbody>
  </table>`;
}
// ── Sparkline SVG helper ─────────────────────────────────────────
function buildSparkline(values, currentUtil) {
  if (!values || values.length < 2) return "<span style='color:#5a5953;font-size:9px;'>—</span>";

  const W = 80, H = 24, pad = 2;

  // Apply simple moving average (window=3) to smooth noise
  const smoothed = values.map((v, i) => {
    const w = [values[i-2], values[i-1], v, values[i+1], values[i+2]]
      .filter(x => x != null);
    return w.reduce((a, b) => a + b, 0) / w.length;
  });

  const min = Math.min(...smoothed);
  const max = Math.max(...smoothed);
  const range = max - min || 1;

  const pts = smoothed.map((v, i) => ({
    x: pad + (i / (smoothed.length - 1)) * (W - pad * 2),
    y: H - pad - ((v - min) / range) * (H - pad * 2),
  }));

  // Smooth cubic bezier path
  let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  for (let i = 1; i < pts.length; i++) {
    const prev = pts[i - 1];
    const curr = pts[i];
    const cpx  = (prev.x + curr.x) / 2;
    d += ` C ${cpx.toFixed(1)} ${prev.y.toFixed(1)}, ${cpx.toFixed(1)} ${curr.y.toFixed(1)}, ${curr.x.toFixed(1)} ${curr.y.toFixed(1)}`;
  }

  const col = currentUtil >= 85 ? "#ef4444" : currentUtil >= 70 ? "#f59e0b" : "#3b82f6";

  const ref85y = H - pad - ((85 - min) / range) * (H - pad * 2);
  const refLine = (min < 85 && max >= 70)
    ? `<line x1="${pad}" y1="${ref85y.toFixed(1)}" x2="${W-pad}" y2="${ref85y.toFixed(1)}"
        stroke="#ef4444" stroke-width="0.5" stroke-dasharray="2,2" opacity="0.5"/>`
    : "";

  const last = pts[pts.length - 1];
  return `<svg width="${W}" height="${H}" style="display:block;">
    ${refLine}
    <path d="${d}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>
    <circle cx="${last.x.toFixed(1)}" cy="${last.y.toFixed(1)}" r="2" fill="${col}"/>
  </svg>`;
}


// ── Global region filter helper ──────────────────────────────────
function getGlobalRegion() {
  return document.getElementById("fRegion")?.value || "";
}

// ── Capacity Forecast Panel ───────────────────────────────────────
// Linear regression helper: returns {slope, intercept, r2}
function linReg(xs, ys) {
  const n  = xs.length;
  if (n < 2) return null;
  const mx = xs.reduce((a,b) => a+b, 0) / n;
  const my = ys.reduce((a,b) => a+b, 0) / n;
  let num = 0, den = 0, ssTot = 0, ssRes = 0;
  for (let i = 0; i < n; i++) {
    num += (xs[i] - mx) * (ys[i] - my);
    den += (xs[i] - mx) ** 2;
  }
  const slope     = den !== 0 ? num / den : 0;
  const intercept = my - slope * mx;
  for (let i = 0; i < n; i++) {
    ssTot += (ys[i] - my) ** 2;
    ssRes += (ys[i] - (slope * xs[i] + intercept)) ** 2;
  }
  const r2 = ssTot > 0 ? 1 - ssRes / ssTot : 0;
  return { slope, intercept, r2 };
}

// Weighted linear regression — ws are per-point weights (higher = more influence)
function weightedLinReg(xs, ys, ws) {
  const n = xs.length;
  if (n < 2) return null;
  const sw  = ws.reduce((a,b) => a+b, 0);
  const swx = xs.reduce((s,x,i) => s + ws[i]*x, 0);
  const swy = ys.reduce((s,y,i) => s + ws[i]*y, 0);
  const swxx = xs.reduce((s,x,i) => s + ws[i]*x*x, 0);
  const swxy = xs.reduce((s,x,i) => s + ws[i]*x*ys[i], 0);
  const den  = sw*swxx - swx*swx;
  if (Math.abs(den) < 1e-10) return null;
  const slope     = (sw*swxy - swx*swy) / den;
  const intercept = (swy - slope*swx) / sw;
  // Weighted R²
  const my = swy / sw;
  let ssTot = 0, ssRes = 0;
  for (let i = 0; i < n; i++) {
    ssTot += ws[i] * (ys[i] - my) ** 2;
    ssRes += ws[i] * (ys[i] - (slope*xs[i] + intercept)) ** 2;
  }
  const r2 = ssTot > 0 ? Math.max(0, 1 - ssRes/ssTot) : 0;
  return { slope, intercept, r2 };
}

// Days from current util to reach a threshold (null if not filling or already past)
function daysToThreshold(currentUtil, slope, threshold) {
  if (currentUtil >= threshold) {
    // Already at/past threshold — only show NOW if still filling or flat
    // If actively declining, show — (site is moving away from the threshold)
    return slope < -0.05 ? null : 0;
  }
  if (slope <= 0) return null;                    // not filling and not yet there
  return Math.round((threshold - currentUtil) / slope);
}

function urgencyColor(days) {
  if (days === null) return "#9ca3af";
  if (days === 0)    return "#ef4444";
  if (days <= 14)    return "#ef4444";
  if (days <= 30)    return "#f59e0b";
  if (days <= 60)    return "#d97706";
  return "#22c55e";
}

// ── Forecast Accuracy cache ───────────────────────────────────────────────────
let _accuracyData = null;
async function _loadAccuracyData() {
  if (_accuracyData) return _accuracyData;
  try {
    const r = await fetch('/api/accuracy/data');
    const j = await r.json();
    _accuracyData = j;
  } catch { _accuracyData = { actuals: [], summary: [] }; }
  return _accuracyData;
}

async function _runAccuracyBackfill(btn) {
  const statusEl = document.getElementById('backfillStatus');
  btn.disabled = true;
  btn.textContent = '⏳ Running backfill…';
  if (statusEl) statusEl.textContent = '';
  try {
    const r = await fetch('/api/accuracy/backfill?weeks_back=16');
    const j = await r.json();
    if (j.status === 'ok') {
      if (statusEl) statusEl.textContent = `✓ ${j.actuals_written} actuals written across ${j.sites} sites`;
      // Bust cache so next open re-fetches
      _accuracyData = null;
      // Re-render panel with fresh data
      setTimeout(() => renderAccuracyPanel(), 300);
    } else {
      if (statusEl) statusEl.textContent = `Error: ${j.detail || 'unknown'}`;
      btn.disabled = false; btn.textContent = '⚡ Backfill accuracy (last 16 weeks)';
    }
  } catch (e) {
    if (statusEl) statusEl.textContent = `Request failed: ${e.message}`;
    btn.disabled = false; btn.textContent = '⚡ Backfill accuracy (last 16 weeks)';
  }
}

// ── Unit Forecast cache (FC-level) ───────────────────────────────────────────
let _unitForecastData  = null;
let _unitForecastFetch = null;

async function loadUnitForecast() {
  if (_unitForecastData) return _unitForecastData;
  if (_unitForecastFetch) return _unitForecastFetch;
  _unitForecastFetch = fetch(`${typeof API_BASE !== 'undefined' ? API_BASE : ''}/api/unit-forecast`)
    .then(r => r.ok ? r.json() : { data: [] })
    .then(j => {
      _unitForecastData = j.data || [];
      _unitForecastFetch = null;
      return _unitForecastData;
    })
    .catch(() => { _unitForecastFetch = null; return []; });
  return _unitForecastFetch;
}

// ── Inbound WRO cache (open WROs, expected arrivals) ─────────────────────────
let _inboundWroData    = null;
let _inboundWroFetch   = null;
let _inboundWroFetchedAt = 0;
const _INBOUND_WRO_TTL_MS = 30 * 60 * 1000; // 30 minutes client-side cache

async function loadInboundWro() {
  // Return cached data if fresh (within TTL)
  if (_inboundWroData && (Date.now() - _inboundWroFetchedAt) < _INBOUND_WRO_TTL_MS) {
    return _inboundWroData;
  }
  if (_inboundWroFetch) return _inboundWroFetch;
  _inboundWroFetch = fetch(`${typeof API_BASE !== 'undefined' ? API_BASE : ''}/api/inbound-wro`)
    .then(r => r.ok ? r.json() : { data: [] })
    .then(j => {
      _inboundWroData    = j.data || [];
      _inboundWroFetchedAt = Date.now();
      _inboundWroFetch   = null;
      return _inboundWroData;
    })
    .catch(() => { _inboundWroFetch = null; return []; });
  return _inboundWroFetch;
}

function buildFcIdMap() {
  const map = {};
  (ALL_SITES || []).forEach(s => {
    if (s.FulfillmentCenterId != null) map[s.FulfillmentCenterId] = s.SiteName;
  });
  return map;
}

function computeUnitForecastSlope(siteName, totalCapacityCube, fcUnitRows, forMetric) {
  // forMetric: "loc_fill_pct" → use reachable_cube_per_unit (IsReachable=1 locs only)
  //            anything else  → use full site average (all locs)
  // This matters because Loc Fill Rate denominator = reachable locs only.
  // Reachable is IsReachable=1 in the WMS — which can include reachable pallets
  // and half-pallets, not just bins/shelves.  We do NOT generalise by TypeId.
  if (!fcUnitRows || !fcUnitRows.length) return null;
  const today = new Date();

  // Pull cube-per-unit from SITE_HISTORY which now carries both ratios
  // computed in transform.py from the IsReachable flag in the SQL
  const siteRows = (SITE_HISTORY || []).filter(d => d.SiteName === siteName);
  let cubePerUnit = 0;

  if (siteRows.length) {
    if (forMetric === "loc_fill_pct") {
      // Use only reachable cube / reachable units
      const totReachCube  = siteRows.reduce((s, r) => s + (r.Reachable_cube_stored  || 0), 0);
      // reachable_cube_per_unit is pre-computed in transform.py; use latest non-null value
      const latestRatio = siteRows
        .filter(r => r.reachable_cube_per_unit > 0)
        .sort((a, b) => b.weekstart > a.weekstart ? 1 : -1)[0];
      cubePerUnit = latestRatio ? latestRatio.reachable_cube_per_unit : 0;
    } else {
      // Loc Cube Util / Product Cube % — use full site ratio
      const latestRatio = siteRows
        .filter(r => r.nonreachable_cube_per_unit > 0 || r.reachable_cube_per_unit > 0)
        .sort((a, b) => b.weekstart > a.weekstart ? 1 : -1)[0];
      if (latestRatio) {
        // Weighted blend: reachable + non-reachable weighted by occupied locs
        const rLocs  = latestRatio.Occupied_reachable_locs  || 1;
        const nrLocs = Math.max(0, (latestRatio.Occupied_locs_total || 0) - rLocs);
        const total  = rLocs + nrLocs || 1;
        const rCpu   = latestRatio.reachable_cube_per_unit    || 0;
        const nrCpu  = latestRatio.nonreachable_cube_per_unit || 0;
        cubePerUnit  = (rCpu * rLocs + nrCpu * nrLocs) / total;
      }
    }
  }

  // Fallback: 0.03 cu ft/unit is a reasonable floor for mixed inventory
  if (!cubePerUnit || cubePerUnit > 5) cubePerUnit = 0.03;

  // Compare dates as strings (YYYY-MM-DD) to avoid UTC-midnight timezone issue.
  // new Date("2026-03-09") parses as midnight UTC which is yesterday-evening in
  // negative-offset timezones (EST, PST etc.), causing today's rows to be filtered out.
  const todayStr = today.toISOString().split("T")[0];
  const future = fcUnitRows
    .map(r => ({ dateStr: (r.Date || "").slice(0, 10), units: (r.Total_Forecasted_Units || 0) }))
    .filter(r => r.dateStr >= todayStr)
    .sort((a, b) => a.dateStr > b.dateStr ? 1 : -1)
    .slice(0, 90);

  if (future.length < 3) return null;

  // Use total cube capacity for all metrics.
  // Both loc_fill_pct and loc_cube_util_pct are 0-100% scales; the depletion
  // adjustment is a relative %/day offset — it doesn't need per-metric precision.
  // The old loc_fill_pct branch used reachLocs × cubePerUnit which mixed
  // "location count × cu ft per unit" — wrong units → inflated outboundRate.
  const cap = totalCapacityCube || 1;

  // Convert outbound units to a marginal daily rate (%/day of capacity)
  // — same units as the historical reg.slope.
  // BUG FIX: future[].date was undefined (property is dateStr, a string).
  // Compute horizonDays from the dateStr strings instead.
  const firstDate = new Date(future[0].dateStr + "T12:00:00");
  const lastDate  = new Date(future[future.length - 1].dateStr + "T12:00:00");
  const horizonDays = Math.max(14, (lastDate - firstDate) / 86400000);
  const totalUnits  = future.reduce((s, r) => s + r.units, 0);
  const outboundRate = (totalUnits * cubePerUnit / cap / horizonDays) * 100;
  if (outboundRate <= 0) return null;
  return { slope: outboundRate, rowCount: future.length, cubePerUnit, forMetric };
}

async function buildForecastPanel() {
  const body = document.getElementById("forecastBody");
  if (!body) return;

  const regionFilter = getGlobalRegion();
  const sortBy      = document.querySelector(".fc-sort-btn.active")?.dataset?.sort || "d85";
  const onlyFilling = document.getElementById("fcOnlyFilling")?.checked ?? true;

  if (!SITE_HISTORY || !SITE_HISTORY.length) {
    body.innerHTML = `<div style="padding:32px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">Hit Refresh to load forecast data</div>`;
    return;
  }

  // unit_forecast is pre-seeded from /api/all payload in setData() — no fetch needed
  // inbound WRO is still a separate endpoint (too large to bundle in /api/all)
  if (!_inboundWroData) await loadInboundWro();
  if (!_pipelineData)   await loadPipelineData();

  // Build FC_Id → SiteName and SiteName → FC_Id maps
  const fcIdToSite = buildFcIdMap();
  const siteToFcId = {};
  // fcId from Object.entries is already a string (all JS object keys are strings)
  // Normalise via Math.round to handle float keys like "5.0" → "5"
  Object.entries(fcIdToSite).forEach(([fcId, sn]) => {
    siteToFcId[sn] = String(Math.round(Number(fcId)));
  });

  // Index unit-forecast rows by FC_Id.
  // FC_Id (from unit_forecast) matches FulfillmentCenterId (from universe) — same SQL Server INT.
  // Store as String since JS object keys are always strings.
  // NOTE: _unitForecastData is seeded by setData() in filters.js as window._unitForecastData.
  // The local `let _unitForecastData` in this file may still be null if loadUnitForecast() wasn't called.
  // Always prefer the window-scoped version set by the payload.
  const ufData = window._unitForecastData || _unitForecastData || [];
  const unitByFc = {};
  ufData.forEach(r => {
    if (r.FC_Id != null) {
      const key = String(Math.round(r.FC_Id)); // round handles float 5.0 → "5"
      if (!unitByFc[key]) unitByFc[key] = [];
      unitByFc[key].push(r);
    }
  });

  // Index inbound WRO rows by SiteName (already resolved to final destination FC)
  const inboundBySite = {};
  (_inboundWroData || []).forEach(r => {
    const sn = r.SiteName;
    if (!sn) return;
    if (!inboundBySite[sn]) inboundBySite[sn] = [];
    inboundBySite[sn].push(r);
  });

  // Index pipeline rows by SiteName (FC-assigned merchants only)
  const pipelineBySite = {};
  (_pipelineData || []).forEach(r => {
    if (!r.SiteName) return;
    if (!pipelineBySite[r.SiteName]) pipelineBySite[r.SiteName] = [];
    pipelineBySite[r.SiteName].push(r);
  });

  // Build per-site weighted regression from SITE_HISTORY
  const bySite = {};
  SITE_HISTORY.forEach(d => {
    if (!bySite[d.SiteName]) bySite[d.SiteName] = [];
    bySite[d.SiteName].push(d);
  });

  const forecasts = [];
  Object.entries(bySite).forEach(([site, rows]) => {
    const s = ALL_SITES.find(x => x.SiteName === site);
    if (!s) return;
    if (regionFilter && s.regionname !== regionFilter) return;

    const sorted = rows
      .filter(d => {
        const v = d.loc_fill_pct ?? d.loc_cube_util_pct;
        if (v == null) return false;
        // Exclude hollow rows: capacity-only rows with no occupancy data
        // (written before Fact_InventoryDailySnapshot was available for that date)
        // They inject 0% at the latest date and massively corrupt the regression.
        if (v === 0 && (d.Occ_loc_cube == null || d.Occ_loc_cube === 0)) return false;
        return true;
      })
      .sort((a, b) => a.weekstart > b.weekstart ? 1 : -1);

    // Limit to last 90 CALENDAR DAYS — not last 90 data points.
    // SITE_HISTORY has mixed granularity: monthly (pre-2026), weekly, daily.
    // slice(-90) would include years of old monthly rows, diluting the regression.
    const cutoff90d = new Date(Date.now() - 90 * 86400000).toISOString().slice(0,10);
    const window90  = sorted.filter(d => d.weekstart >= cutoff90d);
    if (window90.length < 3) return;

    const latestDate = window90[window90.length - 1].weekstart;
    const base       = new Date(window90[0].weekstart).getTime();
    const n          = window90.length;
    const halflife   = 30;
    const xs = [], ys = [], ws = [];
    window90.forEach((d, i) => {
      const dayOffset = (new Date(d.weekstart).getTime() - base) / 86400000;
      const util      = d.loc_fill_pct ?? d.loc_cube_util_pct;
      const age       = n - 1 - i;
      const w         = Math.pow(0.5, age / halflife);
      xs.push(dayOffset); ys.push(util); ws.push(w);
    });

    const reg = weightedLinReg(xs, ys, ws);
    if (!reg) return;

    const currentUtil = ys[ys.length - 1];
    const sparkValues = ys.slice(-14);
    const d85  = daysToThreshold(currentUtil, reg.slope, 85);
    const d90  = daysToThreshold(currentUtil, reg.slope, 90);
    const d100 = daysToThreshold(currentUtil, reg.slope, 100);

    // "Filling only" filter: exclude flat/declining sites, BUT always keep sites
    // already at or above 85% — they're critical regardless of current slope
    if (onlyFilling && reg.slope <= 0.03 && currentUtil < 85) return;

    // Determine active metric from LATEST row (sorted[-1]), not oldest (sorted[0])
    // Old data may have null loc_fill_pct; the recent data is what matters
    const latestRow = sorted[sorted.length - 1];
    const activeForecastMetric = latestRow?.loc_fill_pct != null
      ? "loc_fill_pct" : "loc_cube_util_pct";

    // ── Outbound depletion slope (slows fill rate) ────────────────────────
    const fcId   = siteToFcId[site];  // String e.g. "5", or undefined
    const fcRows = fcId ? (unitByFc[fcId] || []) : [];
    const ufSlope = computeUnitForecastSlope(site, s.Total_cube_capacity || 1, fcRows, activeForecastMetric);

    // ── Inbound acceleration slope (speeds fill rate) ─────────────────────
    // Inbound_Cube is raw cu ft (Units × cuft_per_unit), same units as Product_cube_stored.
    // Convert to % util per day using site total cube capacity.
    const siteWroRows  = inboundBySite[site] || [];
    let inboundSlope   = null;
    let hasInboundAdj  = false;
    if (siteWroRows.length >= 2) {
      const cap        = s.Total_cube_capacity || 1;
      const today      = new Date();
      const base       = today.getTime();
      const wroXs = [], wroYs = [];
      // Cumulative inbound cube by date — slope = rate of cube arriving per day as % of capacity
      let cumCube = 0;
      // Aggregate WRO rows by date first.
      // Overdue WROs are already snapped to current week-start by the SQL.
      // To avoid a single-day spike from many late WROs piling up on week-start,
      // we spread the current-week bucket evenly across days 0, 3, 7, 10
      // (i.e. two weeks of smoothed delivery pressure).
      const today0 = new Date(); today0.setHours(0,0,0,0);
      const currentWeekStart = new Date(today0);
      currentWeekStart.setDate(today0.getDate() - (today0.getDay()));  // Sunday

      const wroByDate = {};
      siteWroRows
        .filter(r => r.Date && r.Inbound_Cube > 0)
        .forEach(r => {
          const d = r.Date.slice(0, 10);
          wroByDate[d] = (wroByDate[d] || 0) + (r.Inbound_Cube || 0);
        });

      // Build sorted entries, spreading current-week-start cube across 4 sub-points
      const spreadDays = [0, 3, 7, 10];
          // Convert WRO arrivals to a simple daily rate (%/day of site capacity)
      // — same units as reg.slope (marginal %/day).
      // Cumulative regression would always slope up (not comparable to reg.slope).
      // Simple approach: total expected cube over the horizon / horizon days.
      const allWroDates = Object.keys(wroByDate).map(d => new Date(d));
      const maxDayOff = allWroDates.reduce((mx, dt) => {
        const off = (dt.getTime() - base) / 86400000;
        return Math.max(mx, off);
      }, 14); // minimum 14-day horizon
      const horizonDays = Math.max(14, Math.min(90, maxDayOff));
      const totalWroCube = Object.values(wroByDate).reduce((s, c) => s + c, 0);
      // Daily rate = how many %/day of site capacity is arriving on average
      const wroRate = (totalWroCube / cap / horizonDays) * 100;
      if (wroRate > 0) {
        inboundSlope  = wroRate;
        hasInboundAdj = true;
      }
    }

    // ── Pipeline pressure (new merchants going live within 90 days) ───────
    const sitePipeRows = pipelineBySite[site] || [];
    let pipelineSlope  = null;
    let hasPipelineAdj = false;
    if (sitePipeRows.length > 0) {
      const pipeCap      = s.Total_cube_capacity || 1;
      const todayStr     = new Date().toISOString().slice(0, 10);
      const horizonStr   = new Date(Date.now() + 90 * 86400000).toISOString().slice(0, 10);
      const pipeByDate   = {};
      sitePipeRows.forEach(r => {
        if (r.access_age_bucket === 'Stale') return;
        if (r.input_source === 'Access Only') return;
        const arrival = (r.expected_arrival || '').slice(0, 10);
        if (arrival && arrival < todayStr) return;
        if (arrival && arrival > horizonStr) return;
        const key = arrival || todayStr;
        pipeByDate[key] = (pipeByDate[key] || 0) + (r.EstimatedCube || 0);
      });
      const pipeDates = Object.keys(pipeByDate);
      if (pipeDates.length > 0) {
        const pBase    = Date.now();
        const maxOff   = pipeDates.reduce((mx, d) => Math.max(mx, (new Date(d + 'T12:00:00').getTime() - pBase) / 86400000), 14);
        const pHorizon = Math.max(14, Math.min(90, maxOff));
        const totalPipeCube = Object.values(pipeByDate).reduce((s, c) => s + c, 0);
        const pRate = (totalPipeCube / pipeCap / pHorizon) * 100;
        if (pRate > 0) { pipelineSlope = pRate; hasPipelineAdj = true; }
      }
    }

    // ── Combine: regression + inbound boost − outbound depletion ──────────
    // adjSlope = historical trend + inbound pressure − outbound depletion
    // Each component is bounded to avoid wild swings from sparse data.
    let adjSlope   = reg.slope;
    let hasUnitAdj = false;
    if (ufSlope && ufSlope.slope > 0) {
      // Outbound depletion: cap at the raw ufSlope (don't let depletion exceed actual rate),
      // and never let depletion push a flat/declining slope further negative.
      // Old cap (reg.slope × 0.5) zeroed out adjustments when reg.slope ≈ 0.
      const depletionAdj = Math.min(ufSlope.slope, Math.max(reg.slope, 0));
      adjSlope   = reg.slope - depletionAdj;
      hasUnitAdj = true;
    }
    if (hasInboundAdj && inboundSlope > 0) {
      // Inbound acceleration: use wroRate directly — it's already bounded by horizonDays (14–90d).
      // Old cap (reg.slope × 0.6) silenced WROs for flat sites.
      // New cap: inbound can add at most 2× the long-run slope OR the raw wroRate, whichever smaller.
      // This prevents a single massive WRO batch from creating an unrealistic spike,
      // while still registering meaningful pressure at flat/plateauing sites.
      const inboundAdj = Math.min(inboundSlope, Math.max(reg.slope * 2, inboundSlope));
      adjSlope   = adjSlope + inboundAdj;
    }
    if (hasPipelineAdj && pipelineSlope > 0) {
      // Pipeline: new merchants arriving — cube pressure is real and near-term.
      // No cap applied: pipeline cube is committed (SF/JIRA), not probabilistic.
      adjSlope = adjSlope + pipelineSlope;
    }
    adjSlope = Math.max(0, adjSlope); // floor at 0 — never predict negative fill

    const adj85  = daysToThreshold(currentUtil, adjSlope, 85);
    const adj90  = daysToThreshold(currentUtil, adjSlope, 90);
    const adj100 = daysToThreshold(currentUtil, adjSlope, 100);

    // ── Recent slope: use a minimum 14-day span, not a fixed row count ──────
    // CRITICAL: the last 14 days of SITE_HISTORY is DAILY granularity.
    // "Last 4 rows" = only 3 days of data — pure day-to-day noise that produces
    // wildly inaccurate "+0.2%/wk" labels for sites that are actually plateauing.
    // Fix: walk back from the latest row until we have >= 14 days of span,
    // taking at minimum the last 4 rows as a safety floor.
    let _recentSlopePctPerDay = null;
    {
      const _allRows = window90;
      const _lastRow = _allRows[_allRows.length - 1];
      const _lastDate = new Date(_lastRow.weekstart).getTime();
      const _minSpanMs = 14 * 86400000; // 14 days minimum

      // Find the earliest row that gives us >= 14d span
      let _startIdx = Math.max(0, _allRows.length - 4); // floor: at least 4 rows
      for (let _i = _allRows.length - 2; _i >= 0; _i--) {
        const _span = _lastDate - new Date(_allRows[_i].weekstart).getTime();
        if (_span >= _minSpanMs) { _startIdx = _i; break; }
      }

      const _rFirst = _allRows[_startIdx];
      const _rLast  = _lastRow;
      const _vFirst = _rFirst.loc_fill_pct ?? _rFirst.loc_cube_util_pct;
      const _vLast  = _rLast.loc_fill_pct  ?? _rLast.loc_cube_util_pct;
      const _ds     = (_lastDate - new Date(_rFirst.weekstart).getTime()) / 86400000;
      if (_vFirst != null && _vLast != null && _ds > 0) {
        _recentSlopePctPerDay = (_vLast - _vFirst) / _ds;
      }
    }
    const _spanDays = Math.round(
      (new Date(window90[window90.length-1].weekstart) - new Date(window90[0].weekstart)) / 86400000
    );

    forecasts.push({
      site, currentUtil, slope: reg.slope, r2: reg.r2,
      d85, d90, d100,
      adj85, adj90, adj100, adjSlope, hasUnitAdj,
      ufRowCount:           ufSlope ? ufSlope.rowCount   : 0,
      ufSlope:              ufSlope ? ufSlope.slope       : 0,
      cubePerUnit:          ufSlope ? ufSlope.cubePerUnit : null,
      forecastMetric:       ufSlope ? ufSlope.forMetric   : null,
      hasInboundAdj,
      inboundSlope:         hasInboundAdj ? inboundSlope  : null,
      inboundWroCount:      siteWroRows.length,
      hasPipelineAdj,
      pipelineSlope:        hasPipelineAdj ? pipelineSlope : null,
      pipelineCount:        sitePipeRows.filter(r => r.access_age_bucket !== 'Stale' && r.input_source !== 'Access Only' && r.SiteName).length,
      recentSlopePctPerDay: _recentSlopePctPerDay,   // %/day, actual date-based
      dataSpanDays:         _spanDays,               // actual calendar days in window
      latestDate, region: s.regionname, status: s.SC_status,
      sparkValues, dataPoints: window90.length,
      metric: latestRow?.loc_fill_pct != null ? "Fill Rate" : "Cube Util",
    });
  });

  // Sort using adjusted values
  if (sortBy === "d85")   forecasts.sort((a, b) => (a.adj85  ?? 9999) - (b.adj85  ?? 9999));
  if (sortBy === "d90")   forecasts.sort((a, b) => (a.adj90  ?? 9999) - (b.adj90  ?? 9999));
  if (sortBy === "d100")  forecasts.sort((a, b) => (a.adj100 ?? 9999) - (b.adj100 ?? 9999));
  if (sortBy === "util")  forecasts.sort((a, b) => b.currentUtil - a.currentUtil);
  if (sortBy === "slope") forecasts.sort((a, b) => b.adjSlope - a.adjSlope);
  if (sortBy === "inbound") forecasts.sort((a, b) => (b.inboundSlope || 0) - (a.inboundSlope || 0));

  const unitCoverage     = forecasts.filter(f => f.hasUnitAdj).length;
  const inboundCoverage  = forecasts.filter(f => f.hasInboundAdj).length;
  const pipelineCoverage = forecasts.filter(f => f.hasPipelineAdj).length;
  const atCapNow   = forecasts.filter(f => f.currentUtil >= 90).length;
  const critNow    = forecasts.filter(f => f.currentUtil >= 85 && f.currentUtil < 90).length;
  const hits85_30d = forecasts.filter(f => f.adj85 !== null && f.adj85 <= 30 && f.currentUtil < 85).length;

  // Update sub text
  const sub = document.getElementById("forecastSub");
  if (sub) {
    let subParts = [`${forecasts.length} sites filling`];
    if (atCapNow > 0)    subParts.push(`${atCapNow} at capacity now`);
    if (critNow > 0)     subParts.push(`${critNow} critical`);
    if (hits85_30d > 0)  subParts.push(`${hits85_30d} hit 85% within 30d`);
    if (unitCoverage > 0)    subParts.push(`outbound adj on ${unitCoverage} sites`);
    if (pipelineCoverage > 0) subParts.push(`pipeline adj on ${pipelineCoverage} sites`);
    sub.textContent = subParts.join(" · ");
  }

  // Update KPI strip
  const kpiStrip = document.getElementById("fcKpiStrip");
  if (kpiStrip) {
    const totalBackdatedCube = forecasts.reduce((s, f) => {
      const siteWro = inboundBySite[f.site] || [];
      const todayStr = new Date().toISOString().slice(0,10);
      return s + siteWro.filter(r => (r.Date||"").slice(0,10) < todayStr).reduce((a,r) => a + (r.Inbound_Cube||0), 0);
    }, 0);
    const totalFutureWroCube = forecasts.reduce((s, f) => {
      const siteWro = inboundBySite[f.site] || [];
      const todayStr = new Date().toISOString().slice(0,10);
      return s + siteWro.filter(r => (r.Date||"").slice(0,10) >= todayStr && (r.Date||"").slice(0,4) !== "9999").reduce((a,r) => a + (r.Inbound_Cube||0), 0);
    }, 0);
    kpiStrip.innerHTML = [
      { label: 'Fill Rate ≥ 90%',   value: atCapNow,    color: '#ef4444' },
      { label: 'Fill Rate 85–90%',  value: critNow,     color: '#f59e0b' },
      { label: 'Hit 85% Fill in 30d', value: hits85_30d, color: '#d97706' },
      { label: 'Filling Sites', value: forecasts.length, color: '#e8e6e1' },
      { label: 'Outbound Adj', value: unitCoverage, color: '#06b6d4' },
      { label: 'Inbound WRO Adj', value: inboundCoverage, color: '#8b5cf6' },
      { label: 'Pipeline Adj', value: pipelineCoverage, color: '#a78bfa' },
    ].map(k => `<div class="fc-kpi"><div class="fc-kpi-label">${k.label}</div><div class="fc-kpi-value" style="color:${k.color};">${k.value}</div></div>`).join("");
  }

  if (!forecasts.length) {
    body.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">No filling sites found</div>`;
    return;
  }

  const fmtDays = (regD, adjD, hasAdj) => {
    const d = hasAdj ? adjD : regD;
    if (d === null) return `<span style="color:#5a5953;">—</span>`;
    if (d === 0)    return `<span style="font-weight:700;color:#ef4444;">NOW</span>`;
    const col = d <= 14 ? "#ef4444" : d <= 30 ? "#f59e0b" : d <= 60 ? "#d97706" : "#22c55e";
    const primary = `<span style="font-weight:600;color:${col};">${d}d</span>`;
    if (!hasAdj || regD === null || adjD === null) return primary;
    const delta = adjD - regD;
    if (Math.abs(delta) < 2) return primary;
    const arrow = delta > 0
      ? `<span title="Outbound depletion extends runway by +${delta}d" style="font-size:8px;color:#22c55e;margin-left:2px;">+${delta}d</span>`
      : `<span title="Net fill exceeds outbound: shortened by ${Math.abs(delta)}d" style="font-size:8px;color:#ef4444;margin-left:2px;">${delta}d</span>`;
    return primary + arrow;
  };

  // Build rows
  const rows = forecasts.map((f, i) => {
    const utilCol  = f.currentUtil >= 85 ? "#ef4444" : f.currentUtil >= 70 ? "#f59e0b" : "#e8e6e1";
    const absSlope = Math.abs(f.adjSlope);

    // Situation
    const recentRows = (SITE_HISTORY || [])
      .filter(d => d.SiteName === f.site)
      .sort((a, b) => a.weekstart > b.weekstart ? 1 : -1);
    let recentSlope = null;
    if (recentRows.length >= 2) {
      const lastDate  = new Date(recentRows[recentRows.length - 1].weekstart).getTime();
      const minSpanMs = 14 * 86400000;
      let startIdx    = Math.max(0, recentRows.length - 4);
      for (let ii = recentRows.length - 2; ii >= 0; ii--) {
        if (lastDate - new Date(recentRows[ii].weekstart).getTime() >= minSpanMs) { startIdx = ii; break; }
      }
      const rFirst  = recentRows[startIdx];
      const rLast   = recentRows[recentRows.length - 1];
      const vFirst  = rFirst.loc_fill_pct ?? rFirst.loc_cube_util_pct;
      const vLast   = rLast.loc_fill_pct  ?? rLast.loc_cube_util_pct;
      const daySpan = (new Date(rLast.weekstart) - new Date(rFirst.weekstart)) / 86400000;
      recentSlope   = (vFirst != null && vLast != null && daySpan > 0) ? (vLast - vFirst) / daySpan : null;
    }
    const isPlateauing   = recentSlope !== null && recentSlope < 0.03  && f.adjSlope > 0.03;
    const isDecelerating = recentSlope !== null && recentSlope < f.adjSlope * 0.5 && f.adjSlope > 0.03;

    let situation, situationColor;
    if (f.currentUtil >= 90)                      { situation = "AT CAPACITY";            situationColor = "#ef4444"; }
    else if (f.currentUtil >= 85 && isPlateauing) { situation = "AT LIMIT · PLATEAUING";  situationColor = "#f59e0b"; }
    else if (f.currentUtil >= 85)                 { situation = "CRITICAL · STILL FILLING";situationColor = "#ef4444"; }
    else if (isPlateauing)                        { situation = "APPROACHING · SLOWING";   situationColor = "#f59e0b"; }
    else if (isDecelerating)                      { situation = "FILLING · DECELERATING";  situationColor = "#d97706"; }
    else if (absSlope < 0.1)                      { situation = "FILLING SLOWLY";          situationColor = "#8a8880"; }
    else if (absSlope < 0.3)                      { situation = "FILLING STEADILY";        situationColor = "#d97706"; }
    else                                          { situation = "FILLING FAST";            situationColor = "#ef4444"; }

    const recentRateWk  = f.recentSlopePctPerDay != null ? f.recentSlopePctPerDay * 7 : null;
    const recentRateStr = recentRateWk == null           ? "no trend"
                        : Math.abs(recentRateWk) <= 0.21 ? "stable"
                        : recentRateWk < 0               ? `${recentRateWk.toFixed(1)}%/wk`
                        :                                  `+${recentRateWk.toFixed(1)}%/wk`;
    const rateColor = recentRateWk == null ? "#5a5953"
                    : recentRateWk > 2 ? "#ef4444"
                    : recentRateWk > 0.5 ? "#f59e0b" : "#22c55e";

    // Tooltip data
    const recentWkStr = f.recentSlopePctPerDay != null
      ? `recent: ${f.recentSlopePctPerDay >= 0 ? '+' : ''}${(f.recentSlopePctPerDay*7).toFixed(2)}%/wk`
      : "recent: n/a";
    const longRunWkStr = `long-run: ${f.slope >= 0 ? '+' : ''}${(f.slope * 7).toFixed(2)}%/wk (90d wtd)`;
    const adjWkStr     = `adj: ${f.adjSlope >= 0 ? '+' : ''}${(f.adjSlope * 7).toFixed(2)}%/wk (used for projection)`;
    const outboundStr  = f.hasUnitAdj
      ? `outbound adj: ${f.ufRowCount}d fcst · ${f.cubePerUnit ? f.cubePerUnit.toFixed(3) + ' cu ft/unit' : 'fallback 0.03'}`
      : "no outbound adj";
    const inboundStr   = f.hasInboundAdj
      ? `inbound adj: ${f.inboundWroCount} WRO rows · +${(f.inboundSlope * 7).toFixed(2)}%/wk`
      : "no inbound WRO data";
    const pipelineStr  = f.hasPipelineAdj
      ? `pipeline adj: ${f.pipelineCount} merchants · +${(f.pipelineSlope * 7).toFixed(2)}%/wk`
      : "no pipeline";
    const adjTooltip = `${recentWkStr} | ${longRunWkStr} | ${adjWkStr} | ${outboundStr} | ${inboundStr} | ${pipelineStr}`;

    const hasAnyAdj = f.hasUnitAdj || f.hasInboundAdj || f.hasPipelineAdj;
    const adjBadge = hasAnyAdj
      ? `<span class="fc-adj-badge" title="${adjTooltip}">◈ ${[f.hasInboundAdj && 'inbound', f.hasPipelineAdj && 'pipeline', f.hasUnitAdj && 'outbound'].filter(Boolean).join('+')} adj</span>
         ${f.hasUnitAdj ? `<span style="font-size:8px;font-family:'IBM Plex Mono',monospace;color:#22c55e;margin-left:2px;" title="Outbound depletion: ${f.ufRowCount}d forecast · ${f.ufSlope ? (f.ufSlope*7).toFixed(2) : '0'}%/wk depletion · ${f.cubePerUnit ? f.cubePerUnit.toFixed(3) : '?'} cu/unit">▼ out ${f.ufSlope ? (f.ufSlope*7).toFixed(1) : '0'}%/wk</span>` : ''}
         ${f.hasInboundAdj ? `<span style="font-size:8px;font-family:'IBM Plex Mono',monospace;color:#ef4444;margin-left:2px;" title="Inbound WRO: ${f.inboundWroCount} rows · +${f.inboundSlope ? (f.inboundSlope*7).toFixed(2) : '0'}%/wk pressure">▲ WRO +${f.inboundSlope ? (f.inboundSlope*7).toFixed(1) : '0'}%/wk</span>` : ''}
         ${f.hasPipelineAdj ? `<span style="font-size:8px;font-family:'IBM Plex Mono',monospace;color:#a78bfa;margin-left:2px;" title="Pipeline: ${f.pipelineCount} merchants · +${f.pipelineSlope ? (f.pipelineSlope*7).toFixed(2) : '0'}%/wk pressure">▲ pipe +${f.pipelineSlope ? (f.pipelineSlope*7).toFixed(1) : '0'}%/wk</span>` : ''}`
      : `<span class="fc-warn-badge" title="${adjTooltip} | no WRO data">⚠ no forecast data</span>`;

    // Sparkline
    const sparkSvg = buildSparkline(f.sparkValues, f.currentUtil);

    // Util bar
    const utilW = Math.min(100, Math.max(0, f.currentUtil));
    const barCol = f.currentUtil >= 85 ? "#ef4444" : f.currentUtil >= 70 ? "#f59e0b" : "#22c55e";

    // Merchant context: top by cube + growing merchants
    const siteMerch = (USER_SITE_HISTORY || []).filter(d => d.SiteName === f.site);
    let merchantHtml = "";
    if (siteMerch.length) {
      const dates      = [...new Set(siteMerch.map(d => d.weekstart))].sort();
      const latestDate = dates[dates.length - 1];
      const latestMs   = new Date(latestDate).getTime();
      const target7d   = latestMs - 7 * 24 * 60 * 60 * 1000;
      const prevDate   = dates.reduce((best, d) => {
        const diff = Math.abs(new Date(d).getTime() - target7d);
        if (diff <= 86400000) return (!best || diff < Math.abs(new Date(best).getTime() - target7d)) ? d : best;
        return best;
      }, null);
      const latestRows = siteMerch.filter(d => d.weekstart === latestDate);
      const prevRows   = prevDate ? siteMerch.filter(d => d.weekstart === prevDate) : [];
      const prevMap    = {};
      prevRows.forEach(r => { prevMap[r.UserId] = (prevMap[r.UserId] || 0) + (r.Product_cube_stored || 0); });
      const byU = {};
      latestRows.forEach(r => { byU[r.UserId] = (byU[r.UserId] || 0) + (r.Product_cube_stored || 0); });
      const allMerch = Object.entries(byU)
        .map(([uid, cube]) => {
          const prev  = prevMap[uid] || 0;
          const delta = prev > 0 ? cube - prev : 0;
          const m     = getMerchant(+uid);
          return { uid: +uid, name: m.CompanyName || `User ${uid}`, cube, delta };
        });
      const totalCube = allMerch.reduce((s, m) => s + m.cube, 0);
      // Top 2 by cube (dominant holders)
      const top2 = [...allMerch].sort((a, b) => b.cube - a.cube).slice(0, 2);
      // Top growers (delta > 0, sorted by delta, up to 2)
      const topGrowing = [...allMerch].filter(m => m.delta > 200).sort((a, b) => b.delta - a.delta).slice(0, 2);

      const pills = [];
      top2.forEach(m => {
        const pct = totalCube > 0 ? (m.cube / totalCube * 100).toFixed(0) : 0;
        pills.push(`<span style="background:rgba(59,130,246,0.1);border:1px solid rgba(59,130,246,0.3);border-radius:2px;padding:1px 6px;
          font-size:9px;font-family:IBM Plex Mono,monospace;color:#93c5fd;white-space:nowrap;"
          title="${m.name}: ${Math.round(m.cube).toLocaleString()} cu ft · ${pct}% of site cube">
          ${m.name} ${pct}%
        </span>`);
      });
      topGrowing.forEach(m => {
        if (top2.some(t => t.uid === m.uid)) return; // don't duplicate
        pills.push(`<span style="background:rgba(245,158,11,0.1);border:1px solid rgba(245,158,11,0.3);border-radius:2px;padding:1px 6px;
          font-size:9px;font-family:IBM Plex Mono,monospace;color:#f59e0b;white-space:nowrap;"
          title="${m.name}: growing ▲${Math.round(m.delta).toLocaleString()} cu ft WoW">
          ${m.name} ▲${Math.round(m.delta/1000).toFixed(1)}K cu
        </span>`);
      });
      if (pills.length) {
        merchantHtml = `<div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap;">${pills.join('')}</div>`;
      }
    }

    // WRO inbound mini bars
    const siteWroRows = inboundBySite[f.site] || [];
    let wroHtml = "";
    if (siteWroRows.length) {
      const todayStr = new Date().toISOString().slice(0,10);
      const wroByWeek = {};
      siteWroRows.filter(r => r.Date && r.Inbound_Cube > 0 && (r.Date||"").slice(0,4) !== "9999").forEach(r => {
        const d = new Date(r.Date);
        const sun = new Date(d); sun.setDate(d.getDate() - d.getDay());
        const wk = sun.toISOString().slice(0,10);
        wroByWeek[wk] = (wroByWeek[wk] || 0) + (r.Inbound_Cube || 0);
      });
      const weeks = Object.entries(wroByWeek).sort((a,b) => a[0] > b[0] ? 1 : -1).slice(0, 8);
      if (weeks.length) {
        const maxC = Math.max(...weeks.map(w => w[1]));
        wroHtml = `<div class="fc-wro-bars">` +
          weeks.map(([wk, cube]) => {
            const h = maxC > 0 ? Math.max(3, (cube / maxC) * 28) : 3;
            const isBackdated = wk < todayStr;
            return `<div class="fc-wro-bar ${isBackdated ? 'backdated' : 'future'}" style="height:${h.toFixed(0)}px;"
              title="${wk}: ${cube >= 1e3 ? (cube/1e3).toFixed(1)+'K' : cube.toFixed(0)} cu ft${isBackdated ? ' (BACKDATED)' : ''}"></div>`;
          }).join("") + `</div>`;
      }
    }
    if (!wroHtml) wroHtml = `<span style="color:#5a5953;font-size:9px;">—</span>`;

    const rowId = `fcRow_${i}`;
    return `<div class="fc-row" onclick="toggleFcDetail('${rowId}', '${f.site.replace(/'/g, "\\'")}')">
      <div>
        <div class="fc-site-name" onclick="event.stopPropagation();openSiteModal('${f.site.replace(/'/g, "\\'")}')">${f.site}</div>
        <div style="display:flex;gap:6px;align-items:center;margin-top:3px;flex-wrap:wrap;">
          <span class="fc-situation" style="color:${situationColor};">${situation}</span>
          <span class="fc-region-tag">${f.region}</span>
          ${adjBadge}
        </div>
        ${merchantHtml}
      </div>
      <div>
        <div class="fc-util-val" style="color:${utilCol};">${f.currentUtil.toFixed(1)}%</div>
        <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:2px;">Loc Fill Rate</div>
        <div class="fc-util-bar">
          <div class="fc-util-bar-fill" style="width:${utilW}%;background:${barCol};"></div>
          <div class="fc-util-bar-mark" style="left:85%;background:rgba(239,68,68,0.4);"></div>
          <div class="fc-util-bar-mark" style="left:90%;background:rgba(239,68,68,0.2);"></div>
        </div>
      </div>
      <div style="display:flex;flex-direction:column;align-items:center;">
        ${sparkSvg}
        <span style="font-size:8px;color:#5a5953;margin-top:2px;">${f.dataSpanDays}d data</span>
      </div>
      <div>
        <div class="fc-rate-val" style="color:${rateColor};">${recentRateStr}</div>
        <div class="fc-rate-sub">Δ14d: ${f.recentSlopePctPerDay != null ? (f.recentSlopePctPerDay*14 >= 0 ? '+' : '') + (f.recentSlopePctPerDay*14).toFixed(1) + '%' : '—'}</div>
      </div>
      <div>
        <div class="fc-days-val">${fmtDays(f.d85, f.adj85, f.hasUnitAdj || f.hasInboundAdj || f.hasPipelineAdj)}</div>
        <div class="fc-days-label">→ 85%</div>
      </div>
      <div>
        <div class="fc-days-val">${fmtDays(f.d90, f.adj90, f.hasUnitAdj || f.hasInboundAdj || f.hasPipelineAdj)}</div>
        <div class="fc-days-label">→ 90%</div>
      </div>
      <div>
        <div class="fc-days-val">${fmtDays(f.d100, f.adj100, f.hasUnitAdj || f.hasInboundAdj || f.hasPipelineAdj)}</div>
        <div class="fc-days-label">→ 100%</div>
      </div>
    </div>
    <div id="${rowId}" style="display:none;background:#161614;"></div>`;
  }).join("");

  body.innerHTML = rows;
}

// ── Forecast CSV Export ───────────────────────────────────────────
function exportForecast() {
  const body = document.getElementById("forecastBody");
  if (!body || !body.querySelector("table")) {
    alert("No forecast data to export — build the panel first.");
    return;
  }
  // Re-derive forecast data for export (same logic, no filters skipped)
  const regionFilter = getGlobalRegion();
  const onlyFilling  = document.getElementById("fcOnlyFilling")?.checked ?? true;

  const forecasts = [];
  const bySite = {};
  SITE_HISTORY.forEach(d => {
    if (!bySite[d.SiteName]) bySite[d.SiteName] = [];
    bySite[d.SiteName].push(d);
  });

  Object.entries(bySite).forEach(([site, rows]) => {
    const s = ALL_SITES.find(x => x.SiteName === site);
    if (!s) return;
    if (regionFilter && s.regionname !== regionFilter) return;

    const sorted = rows
      .filter(d => (d.loc_fill_pct ?? d.loc_cube_util_pct) != null)
      .sort((a, b) => a.weekstart > b.weekstart ? 1 : -1);
    // Use 90 CALENDAR DAYS (not last 90 rows) — matches buildForecastPanel logic.
    // slice(-90) would pull years of old monthly data and dilute the regression.
    const cutoff90d  = new Date(Date.now() - 90 * 86400000).toISOString().slice(0, 10);
    const window90   = sorted.filter(d => d.weekstart >= cutoff90d);
    if (window90.length < 5) return;

    const base     = new Date(window90[0].weekstart).getTime();
    const halflife = 30;
    const n        = window90.length;
    const xs = [], ys = [], ws = [];
    window90.forEach((d, i) => {
      xs.push((new Date(d.weekstart).getTime() - base) / 86400000);
      ys.push(d.loc_fill_pct ?? d.loc_cube_util_pct);
      ws.push(Math.pow(0.5, (n - 1 - i) / halflife));
    });
    const reg = weightedLinReg(xs, ys, ws);
    if (!reg) return;

    const currentUtil = ys[ys.length - 1];
    if (onlyFilling && reg.slope <= 0.03) return;
    const metric = window90[window90.length - 1].loc_fill_pct != null ? "Fill Rate" : "Cube Util";

    forecasts.push({
      site, region: s.regionname, status: s.SC_status || "",
      currentUtil, slope: reg.slope, r2: reg.r2, metric,
      dataPoints: window90.length,
      d85:  daysToThreshold(currentUtil, reg.slope, 85),
      d90:  daysToThreshold(currentUtil, reg.slope, 90),
      d100: daysToThreshold(currentUtil, reg.slope, 100),
      latestDate: window90[window90.length-1].weekstart,
    });
  });

  forecasts.sort((a, b) => (a.d85 ?? 9999) - (b.d85 ?? 9999));

  const headers = ["Site","Region","Status","Metric","Data_Points","Current_pct","Slope_pct_per_day","R2","Days_to_85pct","Days_to_90pct","Days_to_100pct","As_of_Date"];
  const r2f = n => n != null ? Math.round(n * 10) / 10 : "";
  const csvRows = forecasts.map(f => [
    `"${f.site}"`, `"${f.region}"`, `"${f.status}"`,
    `"${f.metric}"`, f.dataPoints,
    f.currentUtil.toFixed(2), f.slope.toFixed(4), f.r2.toFixed(3),
    r2f(f.d85), r2f(f.d90), r2f(f.d100), f.latestDate
  ].join(","));

  const csv  = [headers.join(","), ...csvRows].join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const url  = URL.createObjectURL(blob);
  const a    = document.createElement("a"); a.href = url;
  a.download = `capacity_forecast_${new Date().toISOString().split("T")[0]}.csv`;
  a.click(); URL.revokeObjectURL(url);
}

// ── Loc Type Pill Toggle ─────────────────────────────────────────
function toggleLocPill(btn) {
  btn.classList.toggle("active");
  const typeColors = { "SFN": "#22c55e", "Hub": "#8b5cf6", "Sort Center": "#0891b2", "SIC": "#f59e0b" };
  // Restyle all pills immediately
  document.querySelectorAll(".loc-pill").forEach(p => {
    const col = typeColors[p.dataset.val] || "#374151";
    if (p.classList.contains("active")) {
      p.style.background  = col + "18";
      p.style.borderColor = col;
      p.style.color       = col;
      p.style.fontWeight  = "600";
    } else {
      p.style.background  = "#2a2a27";
      p.style.borderColor = "#d1d5db";
      p.style.color       = "#374151";
      p.style.fontWeight  = "400";
    }
  });
  // Defer chart rebuild so classList changes are committed to DOM first
  requestAnimationFrame(() => buildGrowthPanel());
}

// ── Network Growth Plan Panel ─────────────────────────────────────
let _sqFtChart = null;
let _siteForecast = null;

async function loadSiteForecast() {
  if (_siteForecast) return _siteForecast;
  try {
    const res = await fetch(`${typeof API_BASE !== 'undefined' ? API_BASE : ''}/api/site-forecast`);
    _siteForecast = await res.json();
  } catch(e) {
    _siteForecast = { sqft_timeline: [], launches: [] };
  }
  return _siteForecast;
}

async function buildGrowthPanel() {
  const data        = await loadSiteForecast();
  const horizonDays = parseInt(document.getElementById("gpHorizon")?.value || "365");
  // Multi-select loc type pills — collect all active ones
  const activeLocPills = Array.from(document.querySelectorAll(".loc-pill.active")).map(b => b.dataset.val);
  const locTypes       = new Set(activeLocPills);  // empty = All Types
  const locType        = activeLocPills.length === 1 ? activeLocPills[0] : ""; // for single-type chart mode
  const regionFilter = getGlobalRegion();

  const today    = new Date();
  const fmtK     = n => n >= 1000000 ? (n/1000000).toFixed(2)+'M' : n >= 1000 ? Math.round(n/1000)+'K' : n;
  const fmtDate  = s => { const d = new Date(s); return d.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}); };
  const daysAway = s => Math.round((new Date(s) - today) / 86400000);

  // ── Populate region filter ──
  // ── Sq Ft Chart ──
  const timeline  = data.sqft_timeline || [];
  const labels    = timeline.map(d => d.month);

  // When filtering by loc type, show only that type's sq ft
  // Otherwise show the standard Existing / New Launch / To Be Closed split
  const locTypeKeyMap  = { "Hub": "hub", "Sort Center": "sort_center", "SFN": "sfn", "SIC": "sic" };
  const locTypeColors  = { "Hub": "#8b5cf6", "Sort Center": "#0891b2", "SIC": "#f59e0b", "SFN": "#22c55e" };

  // Build per-pill dataset series — one coloured bar per active pill, stacked
  const hasFilter = locTypes.size > 0;
  const existing  = hasFilter ? timeline.map(() => 0) : timeline.map(d => d.existing);
  const newLaunch = hasFilter ? timeline.map(() => 0) : timeline.map(d => d.new_launch);
  const toClose   = hasFilter ? timeline.map(() => 0) : timeline.map(d => d.to_close);

  // One dataset per active pill so each gets its own colour in the legend
  const pillDatasets = activeLocPills.map(pill => ({
    label:           pill,
    data:            timeline.map(d => d[locTypeKeyMap[pill]] || 0),
    backgroundColor: (locTypeColors[pill] || "#374151") + "44",
    borderColor:     locTypeColors[pill]  || "#374151",
    borderWidth: 1, stack: "sqft", barPercentage: 0.9, categoryPercentage: 0.9,
  }));

  const total = hasFilter
    ? timeline.map(d => activeLocPills.reduce((s, p) => s + (d[locTypeKeyMap[p]] || 0), 0))
    : timeline.map(d => d.existing + d.new_launch + d.to_close);

  // Today marker index
  const todayStr = today.toISOString().slice(0,7);
  const todayIdx = labels.findIndex(l => l >= todayStr);

  const ctx = document.getElementById("cSqFtGrowth");
  if (ctx) {
    if (_sqFtChart) _sqFtChart.destroy();

    // Same isolate/multi-select legend logic as other charts
    const sqFtDatasets = [
      ...(hasFilter ? pillDatasets : [
        { label: "Existing",     data: existing, backgroundColor: "#22c55e44", borderColor: "#22c55e", borderWidth: 1, stack: "sqft", barPercentage: 0.9, categoryPercentage: 0.9 },
        { label: "New Launch",   data: newLaunch, backgroundColor: "#3b82f644", borderColor: "#3b82f6", borderWidth: 1, stack: "sqft", barPercentage: 0.9, categoryPercentage: 0.9 },
        { label: "To Be Closed", data: toClose,  backgroundColor: "#f8717144", borderColor: "#f87171", borderWidth: 1, stack: "sqft", barPercentage: 0.9, categoryPercentage: 0.9 },
      ]),
      { label: "Total", data: total, type: "line", borderColor: "#1a1a18", borderWidth: 2,
        pointRadius: 0, fill: false, tension: 0.3, order: -1 }
    ];

    _sqFtChart = new Chart(ctx, {
      type: "bar",
      data: { labels, datasets: sqFtDatasets },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            labels: { color: "#5a5953", font: { size: 9, family: "IBM Plex Mono" }, boxWidth: 10 },
            onClick: (e, legendItem, legend) => {
              const chart   = legend.chart;
              const clicked = legendItem.datasetIndex;
              // Skip "Total" line from isolation logic
              const barIdxs = hasFilter ? activeLocPills.map((_, i) => i) : [0, 1, 2];
              if (!barIdxs.includes(clicked)) {
                // toggle total line normally
                const meta = chart.getDatasetMeta(clicked);
                meta.hidden = !meta.hidden;
                chart.update();
                return;
              }
              const allVisible = barIdxs.every(i => !chart.getDatasetMeta(i).hidden);
              const onlyThis   = barIdxs.every(i =>
                i === clicked ? !chart.getDatasetMeta(i).hidden : chart.getDatasetMeta(i).hidden
              );
              if (allVisible || !onlyThis) {
                // Isolate clicked
                barIdxs.forEach(i => { chart.getDatasetMeta(i).hidden = (i !== clicked); });
              } else {
                // Show all
                barIdxs.forEach(i => { chart.getDatasetMeta(i).hidden = false; });
              }
              chart.update();
            }
          },
          tooltip: {
            callbacks: {
              label: ctx => ` ${ctx.dataset.label}: ${fmtK(ctx.raw)} sq ft`,
              footer: items => {
                const tot = items.filter(i => i.dataset.label !== "Total")
                                  .reduce((s, i) => s + (i.raw || 0), 0);
                return `Total: ${fmtK(tot)} sq ft`;
              }
            }
          }
        },
        scales: {
          x: {
            stacked: true,
            ticks: { color: "#9ca3af", font: { size: 8, family: "IBM Plex Mono" },
              maxTicksLimit: 20, callback: (v, i) => labels[i]?.slice(0, 7) },
            grid: { display: false }
          },
          y: {
            stacked: true,
            ticks: { color: "#9ca3af", font: { size: 9, family: "IBM Plex Mono" }, callback: v => fmtK(v) },
            grid: { color: "#2a2a27" }
          }
        }
      }
    });

    // Draw "Today" line via afterDraw plugin — scoped to sqft chart only
    if (todayIdx >= 0) {
      const todayPlugin = {
        id: "sqftTodayLine",
        afterDraw(chart) {
          if (chart.canvas.id !== "cSqFtGrowth") return;
          const { ctx: c, chartArea: { top, bottom }, scales: { x } } = chart;
          const xPos = x.getPixelForValue(todayIdx);
          c.save();
          c.beginPath();
          c.setLineDash([4, 3]);
          c.strokeStyle = "#f59e0b";
          c.lineWidth   = 1.5;
          c.moveTo(xPos, top);
          c.lineTo(xPos, bottom);
          c.stroke();
          c.setLineDash([]);
          c.fillStyle = "#f59e0b";
          c.font = "9px IBM Plex Mono";
          c.fillText("Today", xPos + 4, top + 12);
          c.restore();
        }
      };
      Chart.register(todayPlugin);
    }
  }

  // ── KPI Pills ──
  const nowIdx  = todayIdx >= 0 ? todayIdx : timeline.length - 1;
  const end2026 = labels.findIndex(l => l >= "2027-01");
  const end2027 = labels.findIndex(l => l >= "2028-01");

  const totalNow   = total[nowIdx]   || 0;
  const total2026  = total[end2026 > 0 ? end2026 - 1 : nowIdx] || 0;
  const total2027  = total[end2027 > 0 ? end2027 - 1 : nowIdx] || 0;
  const typeFilter2026 = l => (!locTypes.size || locTypes.has(l.location_type));
  const launches2026 = data.launches.filter(l => l.open_date >= todayStr && l.open_date < "2027-01-01" && typeFilter2026(l)).length;
  const launches2027 = data.launches.filter(l => l.open_date >= "2027-01-01" && l.open_date < "2028-01-01" && typeFilter2026(l)).length;

  const kpis = [
    { label: "Network Sq Ft Today", value: fmtK(totalNow),  color: "#22c55e" },
    { label: "End of 2026",         value: fmtK(total2026), color: "#3b82f6", sub: `+${fmtK(total2026 - totalNow)} vs now` },
    { label: "End of 2027",         value: fmtK(total2027), color: "#8b5cf6", sub: `+${fmtK(total2027 - totalNow)} vs now` },
    { label: "Launches 2026",       value: launches2026,    color: "#0891b2" },
    { label: "Launches 2027",       value: launches2027,    color: "#0891b2" },
    { label: "Closures 2026",       value: Array.isArray(data.closing_2026) ? data.closing_2026.length : (data.closing_2026 ?? "—"), color: "#ef4444", sub: "sites closing" },
    { label: "Closures 2027",       value: Array.isArray(data.closing_2027) ? data.closing_2027.length : (data.closing_2027 ?? "—"), color: "#f59e0b", sub: "sites closing" },
  ];
  const growthKpiTips = {
    "Network Sq Ft Today": "Total sq ft across all currently live sites (filtered by region/type if active)",
    "End of 2026":   "Projected total sq ft by Dec 2026 including planned launches and closures",
    "End of 2027":   "Projected total sq ft by Dec 2027 including planned launches and closures",
    "Launches 2026": "Number of new site launches planned to open in calendar year 2026",
    "Launches 2027": "Number of new site launches planned to open in calendar year 2027",
    "Closures 2026": "Sites planned to close in 2026 — reduces network capacity",
    "Closures 2027": "Sites planned to close in 2027 — reduces network capacity",
  };
  document.getElementById("growthKpis").innerHTML = kpis.map(k => `
    <div style="background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;padding:8px 14px;min-width:130px;cursor:help;" title="${growthKpiTips[k.label] || ""}">
      <div style="font-size:9px;color:#8a8880;font-family:'IBM Plex Mono',monospace;text-transform:uppercase;margin-bottom:2px;">${k.label}</div>
      <div style="font-size:16px;font-weight:700;color:${k.color};">${k.value}</div>
      ${k.sub ? `<div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${k.sub}</div>` : ""}
    </div>`).join("");

  // ── Launch Timeline ──
  // Build set of live airport codes from ALL_SITES (first token of SiteName e.g. "ONT-1")
  const liveSiteCodes = new Set(
    (ALL_SITES || []).map(s => (s.SiteName || "").split(" ")[0].toUpperCase())
  );

  // A launch is "complete" only if its airport_key already exists in live DB — not just date
  // Show: future launches + past-date launches that aren't live yet (overdue)
  const cutoff = horizonDays < 999
    ? new Date(today.getTime() + horizonDays * 86400000)
    : new Date("2099-01-01");

  // Extract airport code from name (e.g. 'MDW-x2 "MDW-13" GLG...' → 'MDW-13')
  // Needed when airport_key is absent and the real code is embedded in the name string
  const _extractCode = name => { const m = (name||'').match(/\b([A-Z]{2,4}-\d+[A-Z]?)\b/); return m ? m[1] : null; };
  const _isLive = l => (l.airport_key && liveSiteCodes.has(l.airport_key.toUpperCase())) ||
                       (_extractCode(l.name) && liveSiteCodes.has(_extractCode(l.name)));

  let launches = (data.launches || []).filter(l => {
    const d          = new Date(l.open_date);
    const isOverdue  = d < today && !_isLive(l);   // past date but not in DB yet
    const isUpcoming = d >= today && d <= cutoff;
    return isUpcoming || isOverdue;
  }).map(l => ({
    ...l,
    isOverdue: new Date(l.open_date) < today && !_isLive(l)
  }));

  if (regionFilter) launches = launches.filter(l => l.region === regionFilter);
  if (locTypes.size) launches = launches.filter(l => locTypes.has(l.location_type));

  // Group by quarter
  const byQuarter = {};
  launches.forEach(l => {
    const d = new Date(l.open_date);
    const q = `${d.getFullYear()} Q${Math.ceil((d.getMonth()+1)/3)}`;
    if (!byQuarter[q]) byQuarter[q] = [];
    byQuarter[q].push(l);
  });

  const statusColors = { "Existing":"#22c55e","New Launch":"#3b82f6","To be Closed":"#ef4444","Debate":"#f59e0b","Closed":"#9ca3af" };

  let html = "";
  if (!launches.length) {
    html = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">No launches in selected horizon</div>`;
  } else {
    Object.entries(byQuarter).forEach(([q, sites]) => {
      const qSqFt = sites.reduce((s, l) => s + (l.sqft || 0), 0);
      html += `<div style="margin-bottom:16px;">
        <div style="font-size:10px;font-weight:700;color:#8a8880;font-family:'IBM Plex Mono',monospace;
          border-bottom:1px solid #2a2a27;padding-bottom:4px;margin-bottom:8px;">
          ${q} &nbsp;·&nbsp; ${sites.length} sites &nbsp;·&nbsp; ${fmtK(qSqFt)} sq ft
        </div>
        <table style="width:100%;border-collapse:collapse;">
        <thead><tr style="background:#1e1e1c;">
          <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">SITE</th>
          <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;" title="Planned open date · Purple NOT LIVE YET = date passed but site not in system yet">OPEN DATE</th>
          <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;" title="Deadline by which the contract must be signed">CONTRACT BY</th>
          <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:right;font-weight:500;" title="Physical size of this launch — sq ft (floor area) and cu ft (cubic storage capacity)">SQ FT / CU FT</th>
        </tr></thead>`;

      sites.forEach((l, i) => {
        const days     = daysAway(l.open_date);
        const urgency  = l.isOverdue ? "#8b5cf6" : days <= 30 ? "#ef4444" : days <= 90 ? "#f59e0b" : "#22c55e";
        const overdueBadge = l.isOverdue
          ? `<span style="background:rgba(139,92,246,0.1);color:#8b5cf6;border:1px solid rgba(216,180,254,0.3);border-radius:2px;
              padding:1px 5px;font-size:9px;font-weight:600;margin-left:6px;">NOT LIVE YET</span>`
          : "";
        const contract = l.contract_date
          ? `<span style="color:#5a5953;font-size:9px;">Contract by ${fmtDate(l.contract_date)}</span>`
          : "";
        const notes = l.notes && l.notes !== 'nan'
          ? `<div style="font-size:9px;color:#5a5953;margin-top:2px;font-style:italic;">${l.notes.slice(0,120)}${l.notes.length>120?'…':''}</div>`
          : "";

        html += `<tr style="border-bottom:1px solid #1e1e1c;${i%2===0?'':'background:#1e1e1c;'}">
          <td style="padding:7px 10px;min-width:260px;">
            <div style="font-size:12px;font-weight:600;color:${l.is_placeholder ? '#8a8880' : '#e8e6e1'};">${l.name}${l.is_placeholder
              ? `<span title="Sized placeholder from the Site Plan, not a named building yet" style="background:rgba(138,136,128,0.12);color:#8a8880;border:1px dashed #5a5953;border-radius:2px;padding:1px 5px;font-size:9px;font-weight:600;margin-left:6px;">PLANNED</span>`
              : ''}</div>
            <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${l.region}${l.airport ? ' · '+l.airport : ''}</div>
            ${notes}
          </td>
          <td style="padding:7px 10px;white-space:nowrap;">
            <div style="font-size:11px;font-weight:600;color:${urgency};">${fmtDate(l.open_date)}${overdueBadge}</div>
            <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${l.isOverdue ? Math.abs(days)+"d overdue" : days+"d away"}</div>
          </td>
          <td style="padding:7px 10px;white-space:nowrap;">${contract}</td>
          <td style="padding:7px 10px;text-align:right;white-space:nowrap;">
            <div style="font-size:11px;font-weight:600;color:#8a8880;">${fmtK(l.sqft)} sq ft</div>
            <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${fmtK(l.cuft)} cu ft</div>
          </td>
        </tr>`;
      });

      html += `</table></div>`;
    });
  }

  document.getElementById("launchTimelineBody").innerHTML = html;

  // ── Closures & Contract Exits Timeline ─────────────────────────────────
  // Source-of-truth resolution per site, in priority order:
  //   1. Site Plan close_date (window._siteDirByCode, fed from site_forecast.json
  //      which is built from Site Plan.xlsx) — owner-curated, kept current
  //   2. DB universe CloseOrContractEndDate (ALL_SITES) — stale snapshot fallback
  // Sites that exist only in Site Plan (not in ALL_SITES because the DB hasn't
  // caught up — e.g. NA-5, YYZ-5, NA-15 OLD) are appended as synthetic rows so
  // the panel stays in sync with the Site Plan.
  let closures = [];
  const closureBody = document.getElementById("closureTimelineBody");
  if (closureBody) {
    const _parseClose = (raw) => {
      if (!raw || raw === "None" || raw === "NaT") return null;
      const d = new Date(raw);
      return isNaN(d.getTime()) ? null : d;
    };
    const _seenCodes = new Set();

    closures = (ALL_SITES || [])
      .map(s => {
        const dir = (typeof getSiteDirEntry === "function") ? getSiteDirEntry(s.SiteName) : null;
        // Site Plan wins; fall back to DB column. Track the airport code so we
        // can detect SP-only closures below without double-counting.
        const code = (s.SiteName || "").match(/\b([A-Z]{2,4}-\d+[A-Z]?)\b/);
        if (code) _seenCodes.add(code[1].toUpperCase());
        const sp_cd = dir && dir.close_date ? dir.close_date : null;
        const db_cd = s.CloseOrContractEndDate;
        const d     = _parseClose(sp_cd) || _parseClose(db_cd);
        if (!d || d < today) return null;
        return {
          ...s,
          // Surface the resolved close date back onto the row so the renderer
          // (which reads c.CloseOrContractEndDate for the formatted display)
          // shows the Site Plan date when that's what we used.
          CloseOrContractEndDate: sp_cd || db_cd,
          _closeDate:             d,
          _daysAway:              Math.round((d - today) / 86400000),
          _closeSource:           _parseClose(sp_cd) ? "site_plan" : "db",
        };
      })
      .filter(Boolean);

    // Append SP-only closures: sites that have a future Site Plan close_date
    // but aren't represented in ALL_SITES (DB hasn't onboarded them, or they're
    // hub/sort-center rows the universe query filters out).
    const dir = window._siteDirectory || [];
    dir.forEach(entry => {
      const d = _parseClose(entry.close_date);
      if (!d || d < today) return;
      const codeMatch = (entry.site_name || entry.airport || "").match(/\b([A-Z]{2,4}-\d+[A-Z]?)\b/);
      const code = codeMatch ? codeMatch[1].toUpperCase()
                              : (entry.airport || "").toUpperCase();
      if (!code || _seenCodes.has(code)) return;  // already covered by ALL_SITES pass
      _seenCodes.add(code);
      closures.push({
        SiteName:               entry.site_name,
        regionname:              entry.region,
        FulfillmentCenterTypeDesc: entry.site_type,
        Total_Sq_ft:             entry.sqft || 0,
        loc_cube_util_pct:       null,            // no DB → no utilization
        CloseOrContractEndDate:  entry.close_date,
        _closeDate:              d,
        _daysAway:               Math.round((d - today) / 86400000),
        _closeSource:            "site_plan_only",
      });
    });

    if (regionFilter) closures = closures.filter(c => c.regionname === regionFilter);
    closures.sort((a, b) => a._closeDate - b._closeDate);

    if (!closures.length) {
      closureBody.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">No upcoming closures / contract exits</div>`;
    } else {
      // Group by quarter
      const closureByQ = {};
      closures.forEach(c => {
        const d = c._closeDate;
        const q = `${d.getFullYear()} Q${Math.ceil((d.getMonth()+1)/3)}`;
        if (!closureByQ[q]) closureByQ[q] = [];
        closureByQ[q].push(c);
      });

      let closureHtml = "";
      const closureSqft = closures.reduce((s, c) => s + (c.Total_Sq_ft || 0), 0);
      Object.entries(closureByQ).forEach(([q, sites]) => {
        const qSqFt = sites.reduce((s, c) => s + (c.Total_Sq_ft || 0), 0);
        closureHtml += `<div style="margin-bottom:16px;">
          <div style="font-size:10px;font-weight:700;color:#8a8880;font-family:'IBM Plex Mono',monospace;
            border-bottom:1px solid #2a2a27;padding-bottom:4px;margin-bottom:8px;">
            ${q} &nbsp;·&nbsp; ${sites.length} sites &nbsp;·&nbsp; ${fmtK(qSqFt)} sq ft
          </div>
          <table style="width:100%;border-collapse:collapse;">
          <thead><tr style="background:#1e1e1c;">
            <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">SITE</th>
            <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">CLOSE DATE</th>
            <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:left;font-weight:500;">UTIL</th>
            <th style="padding:4px 10px;font-size:9px;color:#5a5953;font-family:IBM Plex Mono,monospace;text-align:right;font-weight:500;">SQ FT</th>
          </tr></thead>`;

        sites.forEach((c, i) => {
          const urgency = c._daysAway <= 30 ? "#ef4444" : c._daysAway <= 90 ? "#f59e0b" : "#22c55e";
          const utilCol = (c.loc_cube_util_pct || 0) >= 85 ? "#ef4444" : (c.loc_cube_util_pct || 0) >= 70 ? "#f59e0b" : "#22c55e";
          closureHtml += `<tr style="border-bottom:1px solid #1e1e1c;${i%2===0?'':'background:#1e1e1c;'}cursor:pointer;" onclick="openSiteModal('${(c.SiteName||'').replace(/'/g, "\\'")}')">
            <td style="padding:7px 10px;min-width:200px;">
              <div style="font-size:12px;font-weight:600;color:#e8e6e1;">${c.SiteName || '—'}</div>
              <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${c.regionname || ''} · ${c.FulfillmentCenterTypeDesc || ''}</div>
            </td>
            <td style="padding:7px 10px;white-space:nowrap;">
              <div style="font-size:11px;font-weight:600;color:${urgency};">${fmtDate(c.CloseOrContractEndDate)}</div>
              <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${c._daysAway}d away</div>
            </td>
            <td style="padding:7px 10px;white-space:nowrap;">
              <span style="font-size:11px;font-weight:600;color:${utilCol};">${c.loc_cube_util_pct != null ? c.loc_cube_util_pct.toFixed(1)+'%' : '—'}</span>
            </td>
            <td style="padding:7px 10px;text-align:right;white-space:nowrap;">
              <div style="font-size:11px;font-weight:600;color:#8a8880;">${fmtK(c.Total_Sq_ft || 0)} sq ft</div>
            </td>
          </tr>`;
        });
        closureHtml += `</table></div>`;
      });
      closureBody.innerHTML = closureHtml;
    }
  }

  const locTypeLabel = locTypes.size ? ` · ${activeLocPills.join(' + ')} only` : '';
  document.getElementById("growthPlanSub").textContent =
    `${launches.length} launches · ${closures ? closures.length : 0} closures in next ${horizonDays === 999 ? 'all time' : horizonDays+'d'} · ${fmtK(totalNow)} sq ft today${locTypeLabel}`;
}
// ── Network Activity Panel Tab Switcher ──────────────────────────────────────
function setNetworkActivityTab(tab, btn) {
  // Update tab button styles
  ['naTab1','naTab2'].forEach(id => {
    const b = document.getElementById(id);
    if (!b) return;
    b.style.borderBottom = '3px solid transparent';
    b.style.color        = '#6b7280';
    b.style.fontWeight   = '400';
  });
  btn.style.borderBottom = '3px solid #3b82f6';
  btn.style.color        = '#3b82f6';
  btn.style.fontWeight   = '700';

  const storyEl     = document.getElementById('naStoryPanel');
  const merchantsEl = document.getElementById('naMerchantsPanel');
  if (storyEl)     storyEl.style.display     = tab === 'story'     ? 'block' : 'none';
  if (merchantsEl) merchantsEl.style.display  = tab === 'merchants' ? 'block' : 'none';

  if (tab === 'merchants') buildMerchantLeaderboard();
  if (tab === 'story')     buildOccupancyStory();
}


// ── Merchant chart tooltip helpers (global — called from inline SVG handlers) ──
function _mmShow(el, date, locs, prevLocs, cube, prevCube) {
  el.setAttribute('r', '7');
  const tip = document.getElementById('mmTip');
  if (!tip) return;
  const dLocs = prevLocs != null ? locs - prevLocs : null;
  const dCube = prevCube != null ? cube - prevCube : null;
  const dLocsStr = dLocs == null ? ''
    : `<div style="font-size:10px;color:${dLocs<0?'#22c55e':dLocs>0?'#ef4444':'#8a8880'};font-weight:600;">`
    + (dLocs>=0?'▲ ':'▼ ') + Math.abs(Math.round(dLocs)).toLocaleString() + ' locs WoW</div>';
  const dCubeStr = dCube == null ? ''
    : `<div style="font-size:9px;color:${dCube<0?'#22c55e':dCube>0?'#ef4444':'#8a8880'};">`
    + (dCube>=0?'▲ ':'▼ ') + Math.abs(Math.round(dCube)).toLocaleString() + ' cu WoW</div>';
  tip.innerHTML =
    `<div style="font-size:9px;color:#5a5953;margin-bottom:2px;">${date}</div>`
    + `<div style="font-size:14px;font-weight:700;color:#e8e6e1;margin-bottom:2px;">${Math.round(locs).toLocaleString()} locs</div>`
    + `<div style="font-size:10px;color:#8a8880;margin-bottom:3px;">${Math.round(cube).toLocaleString()} cu</div>`
    + dLocsStr + dCubeStr;
  // Position above the circle, clamped inside the container
  const svgEl = el.closest('svg');
  const con   = document.getElementById('mmChart');
  if (!svgEl || !con) { tip.style.display = 'block'; return; }
  const sr = svgEl.getBoundingClientRect(), cr = con.getBoundingClientRect();
  const sx = sr.width  / (parseFloat(svgEl.getAttribute('width'))  || sr.width);
  const sy = sr.height / (parseFloat(svgEl.getAttribute('height')) || sr.height);
  const cx = parseFloat(el.getAttribute('cx')), cy = parseFloat(el.getAttribute('cy'));
  let left = sr.left - cr.left + cx * sx - 54;
  let top  = sr.top  - cr.top  + cy * sy - 72;
  if (left < 0) left = 0;
  if (left + 110 > cr.width) left = cr.width - 114;
  tip.style.left    = left + 'px';
  tip.style.top     = top  + 'px';
  tip.style.display = 'block';
}
function _mmHide(el) {
  el.setAttribute('r', '4');
  const tip = document.getElementById('mmTip');
  if (tip) tip.style.display = 'none';
}

// ── Wrapper called from the Merchant Leaderboard rows ────────────────────────
// Sets region context from the shared osRegion filter (or '' for all) and clears
// site filter so the modal shows the merchant across all sites.
function _mlOpenModal(uid) {
  window._osRegionFilter = document.getElementById('osRegion')?.value || '';
  window._osSiteFilter   = '';
  openMerchantModal(uid);
}

// ── Merchant Detail Modal ─────────────────────────────────────────────────────
// fcFilter: site name to scope to, '' = all sites (network-wide for this merchant)
function openMerchantModal(uid, fcFilter) {
  if (fcFilter === undefined) fcFilter = '';
  const regionFilter = window._osRegionFilter || '';
  const m   = getMerchant(uid);
  const name = m.CompanyName || `User ${uid}`;
  const seg  = m.Fin_segment || '—';

  // All rows for this merchant (respecting region filter only — FC filter is handled separately)
  const allMerchantRows = (USER_SITE_HISTORY || []).filter(r =>
    r.UserId === uid &&
    (!regionFilter || r.regionname === regionFilter)
  );
  if (!allMerchantRows.length) {
    alert('No history data found for this merchant in the current filter.');
    return;
  }

  // Distinct FCs this merchant uses (sorted by latest loc count desc)
  const fcLocMap = {};
  const fcLatestDate = {};
  allMerchantRows.forEach(r => {
    if (!fcLatestDate[r.SiteName] || r.weekstart > fcLatestDate[r.SiteName]) {
      fcLatestDate[r.SiteName] = r.weekstart;
      fcLocMap[r.SiteName] = r.loc_count || 0;
    }
  });
  const allFcs = Object.keys(fcLocMap).sort((a, b) => fcLocMap[b] - fcLocMap[a]);
  const isMultiSite = allFcs.length > 1;

  // Apply FC filter for the data view
  const rows = fcFilter
    ? allMerchantRows.filter(r => r.SiteName === fcFilter)
    : allMerchantRows;

  // ── Aggregation: monthly buckets for pre-current-year, weekly for this year ──
  // Pre-current-year: keep only the last snapshot per calendar month (point-in-time, not cumulative)
  // Current year: keep every weekly snapshot as-is
  const thisYear = new Date().getFullYear();
  const getBucket = ws => parseInt(ws.slice(0, 4)) < thisYear ? ws.slice(0, 7) : ws;
  // For monthly buckets, find the latest weekstart in each month to use as canonical row
  const bucketLatest = {};
  rows.forEach(r => {
    const b = getBucket(r.weekstart);
    if (!bucketLatest[b] || r.weekstart > bucketLatest[b]) bucketLatest[b] = r.weekstart;
  });

  const weekMap = {};
  rows.forEach(r => {
    const b = getBucket(r.weekstart);
    if (bucketLatest[b] !== r.weekstart) return; // skip non-latest rows in monthly buckets
    if (!weekMap[b]) weekMap[b] = { locs: 0, cube: 0, units: 0 };
    weekMap[b].locs  += r.loc_count           || 0;
    weekMap[b].cube  += r.Product_cube_stored  || 0;
    weekMap[b].units += r.units_stored         || 0;
  });
  const weeks = Object.keys(weekMap).sort();
  const latest = weekMap[weeks[weeks.length - 1]];
  // Human-readable label for a bucket key (YYYY-MM → "MMM YY", YYYY-MM-DD → "MM-DD")
  const bucketLabel = b => {
    if (b.length === 7) {
      const [y, m] = b.split('-');
      return ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][+m-1] + " '" + y.slice(2);
    }
    return b.slice(5); // MM-DD for current-year weekly
  };

  const segColors = {'SMB':'#3b82f6','Mid-Market':'#8b5cf6','Enterprise':'#0f766e','Strategic':'#f59e0b','TikTok':'#e11d48','Micro':'#0891b2','Small':'#6366f1'};
  const segCol = segColors[seg] || '#6b7280';
  const mono   = "font-family:'IBM Plex Mono',monospace;";

  // FC filter pill bar (only shown for multi-site merchants)
  const fcPills = isMultiSite ? `
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:14px;padding:10px 12px;background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;">
      <span style="${mono}font-size:8px;color:#5a5953;align-self:center;margin-right:4px;">FILTER BY FC:</span>
      <button onclick="openMerchantModal(${uid},'')"
        style="border:1px solid ${fcFilter===''?'#22c55e':'#2a2a27'};background:${fcFilter===''?'rgba(34,197,94,0.12)':'transparent'};
          color:${fcFilter===''?'#22c55e':'#8a8880'};border-radius:3px;padding:3px 9px;${mono}font-size:9px;cursor:pointer;font-weight:${fcFilter===''?'700':'400'};">
        All (${allFcs.length} sites)
      </button>
      ${allFcs.map(fc => {
        const active = fcFilter === fc;
        return `<button onclick="openMerchantModal(${uid},'${fc.replace(/'/g, "\\'")}')"
          style="border:1px solid ${active?'#22c55e':'#2a2a27'};background:${active?'rgba(34,197,94,0.12)':'transparent'};
            color:${active?'#22c55e':'#8a8880'};border-radius:3px;padding:3px 9px;${mono}font-size:9px;cursor:pointer;font-weight:${active?'700':'400'};"
          title="${Math.round(fcLocMap[fc]).toLocaleString()} locs">
          ${fc}
        </button>`;
      }).join('')}
    </div>` : '';

  // KPI summary row
  const wowLocs = weeks.length >= 2 ? latest.locs - weekMap[weeks[weeks.length - 2]].locs : null;
  const wowCube = weeks.length >= 2 ? latest.cube - weekMap[weeks[weeks.length - 2]].cube : null;
  const fmtD = v => v == null ? '—' : (v >= 0 ? '▲ ' : '▼ ') + Math.abs(Math.round(v)).toLocaleString();
  const fmtDCu = v => v == null ? '—' : (v >= 0 ? '▲ ' : '▼ ') + Math.abs(Math.round(v)).toLocaleString() + ' cu';
  const kpiCol = v => v == null ? '#8a8880' : v < 0 ? '#22c55e' : v > 0 ? '#ef4444' : '#8a8880';

  // History table rows (newest first)
  const tableRows = [...weeks].reverse().map((d, i) => {
    const v = weekMap[d];
    const prevWeek = weeks[weeks.indexOf(d) - 1];
    const pv   = prevWeek ? weekMap[prevWeek] : null;
    const dLocs = pv ? v.locs - pv.locs : null;
    const dCube = pv ? v.cube - pv.cube : null;
    const dLocsCol = dLocs == null ? '#8a8880' : dLocs < 0 ? '#22c55e' : dLocs > 0 ? '#ef4444' : '#8a8880';
    const dCubeCol = dCube == null ? '#8a8880' : dCube < 0 ? '#22c55e' : dCube > 0 ? '#ef4444' : '#8a8880';
    const isMonthly = d.length === 7;
    const bg = i%2===0 ? '' : 'background:#1e1e1c;';
    return `<tr style="border-bottom:1px solid #1e1e1c;${bg}">
      <td style="padding:5px 8px;${mono}font-size:11px;color:${isMonthly?'#5a5953':'#8a8880'};" title="${isMonthly?'monthly snapshot':'weekly snapshot'}">${bucketLabel(d)}</td>
      <td style="padding:5px 8px;${mono}font-size:11px;text-align:right;color:#e8e6e1;">${Math.round(v.locs).toLocaleString()}</td>
      <td style="padding:5px 8px;${mono}font-size:11px;text-align:right;color:${dLocsCol};font-weight:${dLocs && Math.abs(dLocs)>5?'700':'400'};">
        ${dLocs == null ? '<span style="color:#3a3a37;">first week</span>' : fmtD(dLocs)}</td>
      <td style="padding:5px 8px;${mono}font-size:11px;text-align:right;color:#e8e6e1;">${Math.round(v.cube).toLocaleString()}</td>
      <td style="padding:5px 8px;${mono}font-size:11px;text-align:right;color:${dCubeCol};">${dCube == null ? '' : fmtDCu(dCube)}</td>
      <td style="padding:5px 8px;${mono}font-size:11px;text-align:right;color:#8a8880;">${Math.round(v.units).toLocaleString()}</td>
    </tr>`;
  }).join('');

  // Interactive SVG sparkline (locs, full history)
  const locsArr = weeks.map(d => weekMap[d].locs);
  const cubeArr = weeks.map(d => weekMap[d].cube);
  const min = Math.min(...locsArr), max = Math.max(...locsArr), range = max - min || 1;
  const W = 560, H = 72;
  const PAD_L = 4, PAD_R = 4, PAD_T = 8, PAD_B = 4;
  const IW = W - PAD_L - PAD_R, IH = H - PAD_T - PAD_B;
  const ptX = i => PAD_L + Math.round((i / (locsArr.length - 1)) * IW);
  const ptY = v => PAD_T + Math.round(IH - ((v - min) / range) * IH);
  const sparkColor = locsArr[locsArr.length-1] <= locsArr[0] ? '#22c55e' : '#ef4444';
  const midVal = (min + max) / 2;
  const guides = [
    { v: max, label: Math.round(max).toLocaleString() },
    { v: midVal, label: Math.round(midVal).toLocaleString() },
    { v: min, label: Math.round(min).toLocaleString() },
  ];
  const guideLines = range > 0 ? guides.map(g =>
    `<line x1="${PAD_L}" y1="${ptY(g.v)}" x2="${W - PAD_R}" y2="${ptY(g.v)}" stroke="#2a2a27" stroke-width="1"/>`
    + `<text x="${PAD_L}" y="${ptY(g.v) - 2}" font-family="IBM Plex Mono,monospace" font-size="7" fill="#3a3a37">${g.label}</text>`
  ).join('') : '';
  const polyPts = locsArr.map((v, i) => `${ptX(i)},${ptY(v)}`).join(' ');
  const dots = locsArr.map((v, i) => {
    const d    = bucketLabel(weeks[i]);
    const pL   = i > 0 ? locsArr[i-1] : 'null';
    const pC   = i > 0 ? Math.round(cubeArr[i-1]) : 'null';
    const isLast = i === locsArr.length - 1;
    return `<circle cx="${ptX(i)}" cy="${ptY(v)}" r="${isLast ? 5 : 4}" fill="${sparkColor}"`
      + ` opacity="${isLast ? '1' : '0.65'}" style="cursor:pointer;transition:r 0.08s;"`
      + ` onmouseover="_mmShow(this,'${d.replace(/'/g, "\\'")}',${Math.round(v)},${pL},${Math.round(cubeArr[i])},${pC})"`
      + ` onmouseout="_mmHide(this)"/>`;
  }).join('');
  const tickLabels = locsArr.map((_, i) => {
    if (i !== 0 && i !== locsArr.length - 1 && i % 4 !== 0) return '';
    return `<text x="${ptX(i)}" y="${H + 10}" text-anchor="middle" font-family="IBM Plex Mono,monospace" font-size="7" fill="#5a5953">${bucketLabel(weeks[i])}</text>`;
  }).join('');

  const preYearCount = weeks.filter(w => w.length === 7).length;
  const granularityNote = preYearCount > 0
    ? `${preYearCount} monthly + ${weeks.length - preYearCount} weekly`
    : `${weeks.length} weeks`;
  const scopeLabel = fcFilter ? fcFilter : (regionFilter || 'All regions');
  const sparkHTML = locsArr.length >= 2 ? `
    <div style="margin:14px 0 6px;">
      <div style="${mono}font-size:9px;color:#5a5953;margin-bottom:6px;">LOCATION COUNT — ${granularityNote} · <span style="color:${sparkColor};">hover dots for detail</span></div>
      <div id="mmChart" style="position:relative;">
        <div id="mmTip" style="display:none;position:absolute;background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;padding:7px 10px;pointer-events:none;z-index:10;min-width:108px;font-family:'IBM Plex Mono',monospace;box-shadow:0 4px 12px rgba(0,0,0,0.5);"></div>
        <svg width="${W}" height="${H + 14}" viewBox="0 0 ${W} ${H + 14}" style="display:block;overflow:visible;width:100%;max-width:${W}px;">
          ${guideLines}
          <polyline points="${polyPts}" fill="none" stroke="${sparkColor}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" opacity="0.9"/>
          ${dots}
          ${tickLabels}
        </svg>
      </div>
    </div>` : '';

  const html = `
    <div id="merchantModal" onclick="if(event.target===this)closeMerchantModal()"
      style="position:fixed;inset:0;background:#000000cc;z-index:1100;display:flex;align-items:center;justify-content:center;">
      <div style="background:#161614;border:1px solid #2a2a27;border-radius:6px;width:90%;max-width:680px;max-height:88vh;overflow-y:auto;padding:24px;position:relative;">
        <button onclick="closeMerchantModal()" style="position:absolute;top:14px;right:18px;background:none;border:none;font-size:20px;cursor:pointer;color:#8a8880;">✕</button>
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:4px;">
          <span style="font-size:17px;font-weight:700;color:#e8e6e1;">${name}</span>
          <span style="background:${segCol}18;color:${segCol};border:1px solid ${segCol}44;border-radius:2px;padding:2px 7px;font-size:9px;${mono}font-weight:600;">${seg}</span>
          <span style="${mono}font-size:9px;color:#5a5953;">uid ${uid}</span>
        </div>
        <div style="${mono}font-size:10px;color:#5a5953;margin-bottom:14px;">${scopeLabel} · ${weeks.length} weeks of data</div>
        ${fcPills}
        <div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:14px;">
          ${[
            { label: 'LOCS NOW',   value: Math.round(latest.locs).toLocaleString(), col: '#e8e6e1' },
            { label: 'WoW LOCS Δ', value: fmtD(wowLocs),  col: kpiCol(wowLocs) },
            { label: 'CUBE NOW',   value: Math.round(latest.cube).toLocaleString()+' cu', col: '#e8e6e1' },
            { label: 'WoW CUBE Δ', value: fmtDCu(wowCube), col: kpiCol(wowCube) },
            { label: 'UNITS NOW',  value: Math.round(latest.units).toLocaleString(), col: '#8a8880' },
          ].map(k => `<div style="background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;padding:6px 12px;">
            <div style="${mono}font-size:8px;color:#5a5953;margin-bottom:2px;">${k.label}</div>
            <div style="${mono}font-size:14px;font-weight:700;color:${k.col};">${k.value}</div>
          </div>`).join('')}
        </div>
        ${sparkHTML}
        <div style="overflow-x:auto;border:1px solid #2a2a27;border-radius:4px;margin-top:10px;">
          <table style="width:100%;border-collapse:collapse;">
            <thead>
              <tr style="border-bottom:1px solid #2a2a27;background:#161614;">
                <th style="padding:5px 8px;${mono}font-size:8px;color:#5a5953;text-align:left;font-weight:500;">WEEK</th>
                <th style="padding:5px 8px;${mono}font-size:8px;color:#5a5953;text-align:right;font-weight:500;">LOCS</th>
                <th style="padding:5px 8px;${mono}font-size:8px;color:#5a5953;text-align:right;font-weight:500;">Δ LOCS</th>
                <th style="padding:5px 8px;${mono}font-size:8px;color:#5a5953;text-align:right;font-weight:500;">CUBE</th>
                <th style="padding:5px 8px;${mono}font-size:8px;color:#5a5953;text-align:right;font-weight:500;">Δ CUBE</th>
                <th style="padding:5px 8px;${mono}font-size:8px;color:#5a5953;text-align:right;font-weight:500;">UNITS</th>
              </tr>
            </thead>
            <tbody>${tableRows}</tbody>
          </table>
        </div>
      </div>
    </div>`;

  // Inject or replace
  const existing = document.getElementById('merchantModal');
  if (existing) existing.remove();
  document.body.insertAdjacentHTML('beforeend', html);
}

function closeMerchantModal() {
  const el = document.getElementById('merchantModal');
  if (el) el.remove();
}

// ── Region Occupancy Story Panel ──────────────────────────────────────────────
// Answers: "NE dropped X% WoW — which merchants released/added locations?"
// Logic:
//   1. Per region: compute weighted cube util & loc fill for latest vs prev date
//   2. Show the delta story at the top (which regions moved and by how much)
//   3. For the selected region: rank merchants by location delta (released = green, added = red)
//   4. Explain the cube vs locs divergence inline

function buildOccupancyStory() {
  const container = document.getElementById('occupancyStoryBody');
  if (!container) return;

  const regionFilter = document.getElementById('osRegion')?.value || '';
  const siteFilter   = document.getElementById('osSite')?.value  || '';
  // Stash for openMerchantModal which runs outside this closure
  window._osRegionFilter = regionFilter;
  window._osSiteFilter   = siteFilter;

  // Populate / show-hide the FC drilldown select based on region selection
  const osSiteEl = document.getElementById('osSite');
  if (osSiteEl) {
    if (regionFilter) {
      const sitesInReg = [...new Set((window.ALL_SITES || [])
        .filter(s => s.regionname === regionFilter).map(s => s.SiteName))].sort();
      if (osSiteEl.options.length - 1 !== sitesInReg.length) {
        const cur = osSiteEl.value;
        osSiteEl.innerHTML = '<option value="">All FCs</option>' +
          sitesInReg.map(s => `<option value="${s}"${s === cur ? ' selected' : ''}>${s}</option>`).join('');
      }
      osSiteEl.style.display = '';
    } else {
      osSiteEl.innerHTML = '<option value="">All FCs</option>';
      osSiteEl.style.display = 'none';
    }
  }
  // viewMode resolved after latestD/prevD are computed below

  // USER_SITE_HISTORY loads async in the background — may not be ready yet on first call.
  // Show a spinner and auto-retry every 3s for up to 60s rather than a dead blank panel.
  if (!USER_SITE_HISTORY.length) {
    if (!window._osRetryCount) window._osRetryCount = 0;
    if (window._osRetryCount < 20) {
      window._osRetryCount++;
      container.innerHTML = `
        <div style="padding:32px;text-align:center;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-size:12px;">
          <div style="margin-bottom:8px;">⏳ Waiting for merchant data to load from live DB…</div>
          <div style="font-size:10px;">Auto-retrying (${window._osRetryCount}/20) — or hit Refresh to force a live reload</div>
        </div>`;
      clearTimeout(window._osRetryTimer);
      window._osRetryTimer = setTimeout(buildOccupancyStory, 3000);
    } else {
      window._osRetryCount = 0;
      container.innerHTML = `
        <div style="padding:32px;text-align:center;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-size:12px;">
          No merchant data available — hit <strong>Refresh</strong> to load live data from DB.
          <div style="font-size:10px;margin-top:6px;">USER_SITE_HISTORY requires a live DB connection (last 14 days of merchant breakdowns).</div>
        </div>`;
    }
    return;
  }
  window._osRetryCount = 0; // reset on success
  clearTimeout(window._osRetryTimer);

  if (!SITE_HISTORY.length) {
    container.innerHTML = `<div style="padding:32px;text-align:center;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-size:12px;">
      No site history — hit Refresh</div>`;
    return;
  }

  const mono = "font-family:'IBM Plex Mono',monospace;";

  // ── Step 1: Region-level WoW delta from SITE_HISTORY ─────────────────────
  // Get latest two dates across all site history
  const allDates  = [...new Set(SITE_HISTORY.map(d => d.weekstart))].sort();
  const latestD   = allDates[allDates.length - 1];
  // Find prev: closest date ~7 days before latest (within ±1 day)
  const latestMs  = new Date(latestD).getTime();
  const target7d  = latestMs - 7 * 86400000;
  const prevD     = allDates.reduce((best, d) => {
    const diff = Math.abs(new Date(d).getTime() - target7d);
    if (diff > 86400000) return best;
    return (!best || diff < Math.abs(new Date(best).getTime() - target7d)) ? d : best;
  }, null);

  if (!prevD) {
    container.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">
      No prior-week data available — need at least 2 dates in site history.</div>`;
    return;
  }

  // ── Auto-detect sort direction based on region's net loc movement ─────────
  // Now that latestD / prevD are known, compute whether the selected region is
  // net-adding or net-releasing locations — then auto-set the dropdown accordingly.
  // If the user has explicitly chosen a cube sort, leave it alone.
  const _regionDeltaForSort = (() => {
    const _snaps = {};
    SITE_HISTORY.forEach(r => {
      if (r.weekstart !== latestD && r.weekstart !== prevD) return;
      if (regionFilter && r.regionname !== regionFilter) return;
      const b = r.weekstart === latestD ? 'lat' : 'prv';
      if (!_snaps[b]) _snaps[b] = { occLocs: 0 };
      _snaps[b].occLocs += r.Occupied_reachable_locs || 0;
    });
    return (_snaps.lat?.occLocs || 0) - (_snaps.prv?.occLocs || 0);
  })();
  const _osViewEl    = document.getElementById('osView');
  const _currentView = _osViewEl?.value || 'auto';
  let viewMode;
  if (_currentView === 'auto') {
    // Card was clicked — auto-pick based on region net direction
    viewMode = _regionDeltaForSort >= 0 ? 'locs_added' : 'locs_released';
    if (_osViewEl) _osViewEl.value = viewMode; // update dropdown to show what was chosen
  } else {
    // User explicitly picked from dropdown (locs_released/locs_added/cube_dropped/cube_added)
    viewMode = _currentView;
  }

  // Row limit state (persist across re-renders via window)
  if (!window._osRowLimit) window._osRowLimit = 20;
  const rowLimit = window._osRowLimit;

  // Aggregate SITE_HISTORY by region × date AND by site × date (for expansion breakdown)
  const regionSnap = {}; // { regionname: { latest: {...}, prev: {...} } }
  const siteSnap   = {}; // { siteName:   { latest: {...}, prev: {...} } }
  SITE_HISTORY.forEach(r => {
    if (r.weekstart !== latestD && r.weekstart !== prevD) return;
    const reg  = r.regionname || '—';
    const site = r.SiteName   || '—';
    // Region snap
    if (!regionSnap[reg]) regionSnap[reg] = {
      latest: { occ: 0, cap: 0, occLocs: 0, totLocs: 0 },
      prev:   { occ: 0, cap: 0, occLocs: 0, totLocs: 0 }
    };
    const rb = r.weekstart === latestD ? regionSnap[reg].latest : regionSnap[reg].prev;
    rb.occ     += r.Occ_loc_cube              || 0;
    rb.cap     += r.Total_cube_capacity        || 0;
    rb.occLocs += r.Occupied_reachable_locs    || 0;
    rb.totLocs += r.Total_reachable_locs       || 0;
    // Skip sites not in selected region filter
    if (regionFilter && reg !== regionFilter) return;
    if (!siteSnap[site]) siteSnap[site] = {
      latest: { occLocs: 0, totLocs: 0, occ: 0, cap: 0 },
      prev:   { occLocs: 0, totLocs: 0, occ: 0, cap: 0 }
    };
    const sb = r.weekstart === latestD ? siteSnap[site].latest : siteSnap[site].prev;
    sb.occLocs += r.Occupied_reachable_locs || 0;
    sb.totLocs += r.Total_reachable_locs    || 0;
    sb.occ     += r.Occ_loc_cube            || 0;
    sb.cap     += r.Total_cube_capacity     || 0;
  });

  // Compute deltas per region — track all four components of the cube util formula
  // Cube Util % = Occ_cube / Total_cap. It can DROP even when locs are ADDED if
  // Total_cap (new locations created/mapped) grew faster than Occ_cube.
  const regionDeltas = Object.entries(regionSnap).map(([reg, s]) => {
    const latestCube = s.latest.cap > 0 ? s.latest.occ / s.latest.cap * 100 : null;
    const prevCube   = s.prev.cap   > 0 ? s.prev.occ   / s.prev.cap   * 100 : null;
    const latestFill = s.latest.totLocs > 0 ? s.latest.occLocs / s.latest.totLocs * 100 : null;
    const prevFill   = s.prev.totLocs   > 0 ? s.prev.occLocs   / s.prev.totLocs   * 100 : null;
    const cubeDelta  = latestCube != null && prevCube != null ? latestCube - prevCube : null;
    const fillDelta  = latestFill != null && prevFill != null ? latestFill - prevFill : null;
    // Raw component deltas — explains the direction of cube util movement
    const occCubeDelta = s.latest.occ - s.prev.occ;         // did occupied cube go up or down?
    const capDelta     = s.latest.cap - s.prev.cap;          // did total capacity change?
    const occLocsDelta = s.latest.occLocs - s.prev.occLocs;  // occupied locs added/released
    const totLocsDelta = s.latest.totLocs - s.prev.totLocs;  // total locs created/removed
    return {
      reg, latestCube, prevCube, cubeDelta, latestFill, prevFill, fillDelta,
      latestOccLocs: s.latest.occLocs, prevOccLocs: s.prev.occLocs,
      locsDelta: occLocsDelta,
      occCubeDelta, capDelta, occLocsDelta, totLocsDelta,
      latestOcc: s.latest.occ, latestCap: s.latest.cap,
      prevOcc: s.prev.occ, prevCap: s.prev.cap,
    };
  }).sort((a, b) => (a.cubeDelta ?? 0) - (b.cubeDelta ?? 0)); // biggest drops first

  // FC-level delta — used when osSite is selected to show single-FC metrics in headline
  const siteDelta = siteFilter && siteSnap[siteFilter] ? (() => {
    const s = siteSnap[siteFilter];
    const latestCube = s.latest.cap > 0 ? s.latest.occ / s.latest.cap * 100 : null;
    const prevCube   = s.prev.cap   > 0 ? s.prev.occ   / s.prev.cap   * 100 : null;
    const latestFill = s.latest.totLocs > 0 ? s.latest.occLocs / s.latest.totLocs * 100 : null;
    const prevFill   = s.prev.totLocs   > 0 ? s.prev.occLocs   / s.prev.totLocs   * 100 : null;
    return {
      latestCube, prevCube,
      cubeDelta:   latestCube != null && prevCube != null ? latestCube - prevCube : null,
      latestFill, prevFill,
      fillDelta:   latestFill != null && prevFill != null ? latestFill - prevFill : null,
      occCubeDelta: s.latest.occ - s.prev.occ,
      capDelta:     s.latest.cap - s.prev.cap,
      occLocsDelta: s.latest.occLocs - s.prev.occLocs,
      totLocsDelta: s.latest.totLocs - s.prev.totLocs,
      locsDelta:    s.latest.occLocs - s.prev.occLocs,
    };
  })() : null;

  // ── Step 2: Region story cards ────────────────────────────────────────────
  const regionCards = regionDeltas.map(r => {
    const isSelected   = regionFilter === r.reg;
    const cubeCol      = r.cubeDelta == null ? '#9ca3af' : r.cubeDelta < -0.5 ? '#22c55e' : r.cubeDelta > 0.5 ? '#ef4444' : '#6b7280';
    const fillCol      = r.fillDelta == null ? '#9ca3af' : r.fillDelta < -0.5 ? '#22c55e' : r.fillDelta > 0.5 ? '#ef4444' : '#6b7280';
    const cubeSign     = r.cubeDelta == null ? '' : r.cubeDelta >= 0 ? '+' : '';
    const fillSign     = r.fillDelta == null ? '' : r.fillDelta >= 0 ? '+' : '';
    const locsDeltaStr = r.locsDelta === 0 ? 'locs flat'
                       : r.locsDelta > 0   ? `▲ ${Math.round(r.locsDelta).toLocaleString()} locs`
                       :                     `▼ ${Math.round(Math.abs(r.locsDelta)).toLocaleString()} locs`;
    const locsCol      = r.locsDelta < -50 ? '#22c55e' : r.locsDelta > 50 ? '#ef4444' : '#6b7280';

    // Flag: util dropped AND new empty locations were created (FC capacity expansion)
    const newCreated    = (r.totLocsDelta || 0);
    const newFilled     = (r.occLocsDelta || 0);
    const expansionFlag = (r.cubeDelta || 0) < -0.3 && newCreated > 0 && newCreated > newFilled;
    const cardBorder    = expansionFlag
      ? (isSelected ? '2px solid #3b82f6' : '1px solid #bfdbfe')
      : (isSelected ? '2px solid #3b82f6' : '1px solid #e5e7eb');

    const fmtL = n => (n >= 0 ? '+' : '') + Math.round(n).toLocaleString();
    const createdStr = `${fmtL(newCreated)} created`;
    const filledStr  = `${fmtL(newFilled)} filled`;
    const tooltip    = `WMS map: ${createdStr} · Occupied: ${filledStr} · Empty added: ${Math.round(newCreated - newFilled).toLocaleString()} locs`;

    return `<div onclick="document.getElementById('osRegion').value='${r.reg}';document.getElementById('osView').value='auto';buildOccupancyStory();"
      title="${tooltip}"
      style="background:${isSelected?'#eff6ff':expansionFlag?'#eff6ff':'#f9fafb'};border:${cardBorder};
        border-radius:6px;padding:10px 14px;cursor:pointer;min-width:160px;flex:1;">
      <div style="${mono}font-size:10px;font-weight:700;color:#8a8880;margin-bottom:6px;">${r.reg}${expansionFlag ? ' <span style=\"font-size:8px;color:#3b82f6;\"title=\"Util dropped because capacity expanded faster than occupancy\">cap↑</span>' : ''}</div>
      <div style="display:flex;gap:12px;align-items:flex-end;">
        <div>
          <div style="${mono}font-size:9px;color:#5a5953;">CUBE UTIL</div>
          <div style="${mono}font-size:14px;font-weight:700;color:${cubeCol};">
            ${r.latestCube != null ? r.latestCube.toFixed(1)+'%' : '—'}
          </div>
          <div style="${mono}font-size:9px;color:${cubeCol};">
            ${r.cubeDelta != null ? cubeSign+r.cubeDelta.toFixed(2)+'% WoW' : ''}
          </div>
        </div>
        <div>
          <div style="${mono}font-size:9px;color:#5a5953;">LOC FILL</div>
          <div style="${mono}font-size:14px;font-weight:700;color:${fillCol};">
            ${r.latestFill != null ? r.latestFill.toFixed(1)+'%' : '—'}
          </div>
          <div style="${mono}font-size:9px;color:${fillCol};">
            ${r.fillDelta != null ? fillSign+r.fillDelta.toFixed(2)+'% WoW' : ''}
          </div>
        </div>
      </div>
      <div style="${mono}font-size:9px;color:${locsCol};margin-top:4px;font-weight:600;">${locsDeltaStr}</div>
      ${expansionFlag
        ? `<div style="${mono}font-size:8px;color:#3b82f6;margin-top:2px;font-weight:600;">📦 ${createdStr} · ${filledStr}</div>`
        : (newCreated !== 0 || newFilled !== 0)
          ? `<div style="${mono}font-size:8px;color:#5a5953;margin-top:2px;">${createdStr} · ${filledStr}</div>`
          : ''}
    </div>`;
  }).join('');

  // ── Step 3: Selected region — merchant-level location + cube delta ─────────
  // Use USER_SITE_HISTORY (UserId × site × date grain)
  const uDates = [...new Set(USER_SITE_HISTORY.map(d => d.weekstart))].sort();
  const uLatest = uDates[uDates.length - 1];
  const uTarget7 = new Date(uLatest).getTime() - 7 * 86400000;
  const uPrev    = uDates.reduce((best, d) => {
    const diff = Math.abs(new Date(d).getTime() - uTarget7);
    if (diff > 86400000) return best;
    return (!best || diff < Math.abs(new Date(best).getTime() - uTarget7)) ? d : best;
  }, null);

  // Build per-merchant location history for sparklines (last 6 weeks)
  const SPARK_WEEKS = 6;
  const sparkDates = uDates.slice(-SPARK_WEEKS);
  const uidLocsHistory = {}; // uid → { weekstart: locs }
  USER_SITE_HISTORY.forEach(r => {
    if (!sparkDates.includes(r.weekstart)) return;
    if (regionFilter && r.regionname !== regionFilter) return;
    if (siteFilter   && r.SiteName   !== siteFilter)   return;
    const uid = r.UserId;
    if (!uidLocsHistory[uid]) uidLocsHistory[uid] = {};
    uidLocsHistory[uid][r.weekstart] = (uidLocsHistory[uid][r.weekstart] || 0) + (r.loc_count || 0);
  });

  // Filter to selected region + optional FC drilldown
  const latestU = USER_SITE_HISTORY.filter(d =>
    d.weekstart === uLatest &&
    (!regionFilter || d.regionname === regionFilter) &&
    (!siteFilter   || d.SiteName   === siteFilter));
  const prevU   = uPrev ? USER_SITE_HISTORY.filter(d =>
    d.weekstart === uPrev &&
    (!regionFilter || d.regionname === regionFilter) &&
    (!siteFilter   || d.SiteName   === siteFilter)) : [];

  // Aggregate by UserId
  const byUser = {};
  latestU.forEach(r => {
    const uid = r.UserId;
    if (!byUser[uid]) byUser[uid] = { cube: 0, locs: 0, units: 0 };
    byUser[uid].cube  += r.Product_cube_stored || 0;
    byUser[uid].locs  += r.loc_count           || 0;
    byUser[uid].units += r.units_stored        || 0;
  });
  const prevByUser = {};
  prevU.forEach(r => {
    const uid = r.UserId;
    if (!prevByUser[uid]) prevByUser[uid] = { cube: 0, locs: 0 };
    prevByUser[uid].cube += r.Product_cube_stored || 0;
    prevByUser[uid].locs += r.loc_count           || 0;
  });

  // Build ranked list with deltas
  const merchants = Object.entries(byUser).map(([uid, v]) => {
    const p     = prevByUser[uid] || { cube: 0, locs: 0 };
    const m     = getMerchant(+uid);
    return {
      uid: +uid,
      name:       m.CompanyName  || `User ${uid}`,
      seg:        m.Fin_segment  || '—',
      cube:       v.cube,
      locs:       v.locs,
      units:      v.units,
      prevCube:   p.cube,
      prevLocs:   p.locs,
      cubeDelta:  p.cube > 0 ? v.cube - p.cube : null,
      locsDelta:  p.locs > 0 ? v.locs - p.locs : null,
      cubePerLoc: v.locs > 0 ? v.cube / v.locs : null,
      // cube-up/locs-flat divergence flag
      divergent: p.locs > 0 && p.cube > 0 &&
                 Math.abs(v.locs - p.locs) <= 2 &&          // locs essentially flat
                 Math.abs(v.cube - p.cube) / p.cube > 0.02,  // but cube moved >2%
      // per-week loc count for sparkline (oldest → newest, null if no data that week)
      history: sparkDates.map(d => (uidLocsHistory[uid] || {})[d] ?? null),
    };
  });

  // Sort by the selected view mode
  // 'locs_released' = ascending (most negative = biggest releasers at top)
  // 'locs_added'    = descending (most positive = biggest adders at top)
  // 'cube_dropped'  = ascending (most negative cube delta first)
  // 'cube_added'    = descending (most positive cube delta first)
  const sorted = [...merchants].sort((a, b) => {
    if (viewMode === 'locs_released') return (a.locsDelta ?? 0) - (b.locsDelta ?? 0);  // most negative first
    if (viewMode === 'locs_added')    return (b.locsDelta ?? 0) - (a.locsDelta ?? 0);  // most positive first
    if (viewMode === 'cube_dropped')  return (a.cubeDelta ?? 0) - (b.cubeDelta ?? 0);  // most negative first
    if (viewMode === 'cube_added')    return (b.cubeDelta ?? 0) - (a.cubeDelta ?? 0);  // most positive first
    return (a.locsDelta ?? 0) - (b.locsDelta ?? 0); // default: released
  });

  const regionLabel  = siteFilter ? siteFilter : (regionFilter || 'All Regions');
  const regionDelta  = regionDeltas.find(r => r.reg === regionFilter);

  // Closing-site notice when a specific FC is selected
  const _siteObj = siteFilter ? (window.ALL_SITES || []).find(s => s.SiteName === siteFilter) : null;
  const _cdateFC = _siteObj?.CloseOrContractEndDate;
  let closingSiteNote = '';
  if (_cdateFC && String(_cdateFC) !== 'None' && String(_cdateFC) !== 'null') {
    const _cdStr = String(_cdateFC).split('T')[0];
    const _dtcFC = Math.round((new Date(_cdStr) - new Date()) / 86400000);
    if (_dtcFC < 730) {
      const dtcColor = _dtcFC < 90 ? '#ef4444' : _dtcFC < 365 ? '#f59e0b' : '#8a8880';
      closingSiteNote = `<div style="background:rgba(239,68,68,0.08);border:1px solid rgba(239,68,68,0.3);border-radius:4px;
        padding:6px 12px;margin-bottom:10px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:${dtcColor};">
        ⚠ ${siteFilter} has a planned close date: <strong>${_cdStr}</strong> (${_dtcFC < 0 ? 'past date' : _dtcFC+'d'}).
        ${_dtcFC < 180 ? 'Inventory consolidation out of this site should be in progress.' : 'Begin planning inventory consolidation.'}
      </div>`;
    }
  }
  const fmtCu        = n => n == null ? '—' : Math.abs(n) >= 1000 ? (n/1000).toFixed(1)+'K cu' : Math.round(n)+'cu';
  const fmtN         = n => n == null ? '—' : (n >= 0 ? '+' : '') + Math.round(n).toLocaleString();

  // ── Story headline ───────────────────────────────────────────────────────
  // When a specific FC is selected, use its metrics; otherwise use the region aggregate
  const activeDelta = siteDelta || regionDelta;
  let headline = '';
  if (activeDelta) {
    const cubeMove  = activeDelta.cubeDelta;
    const locsMove  = activeDelta.locsDelta;
    const cubeCol   = cubeMove  < -0.5  ? '#22c55e'  : cubeMove  > 0.5  ? '#ef4444' : '#6b7280';
    const locsCol   = locsMove  < -50   ? '#22c55e'  : locsMove  > 50   ? '#ef4444' : '#6b7280';

    const fmtCuSigned = n => (n >= 0 ? '+' : '') + (Math.abs(n) >= 1000 ? (n/1000).toFixed(1)+'K' : Math.round(n).toLocaleString()) + ' cu';
    const fmtLocSigned = n => (n >= 0 ? '+' : '') + Math.round(n).toLocaleString() + ' locs';

    // ── Root-cause explanation ────────────────────────────────────────────
    // Total_cube_capacity = SUM(CreatedLocations × CubeConversionFactor) — directly proportional.
    // So if cube util drops while locations were added, the ONLY explanation is:
    //   the FC added NEW EMPTY locations to the WMS map (CreatedLocations ↑)
    //   faster than merchants filled them (OccupiedLocations ↑ but by less).
    // There is no separate denominator — locations IS the capacity.
    let divergenceNote = '';
    const occD = activeDelta.occCubeDelta;   // change in occupied cube (OccupiedLocs × factor)
    const capD = activeDelta.capDelta;        // change in total capacity (CreatedLocs × factor)
    const occL = activeDelta.occLocsDelta;   // change in occupied locations
    const totL = activeDelta.totLocsDelta;   // change in total created locations (WMS map)

    const newLocsCreated  = totL > 0;          // FC added new locations to the map
    const newLocsFilled   = occL > 0;          // merchants filled more locations
    const moreCreatedThanFilled = totL > occL; // capacity grew faster than occupancy

    if (cubeMove != null && cubeMove < -0.3 && newLocsCreated && moreCreatedThanFilled) {
      // NEW EMPTY LOCATIONS added — the only way util drops when locs increase
      // For region view: show per-site breakdown; for single FC view, just show the FC's numbers
      let siteExpHtml = '';
      if (!siteFilter) {
        const siteExpansions = Object.entries(siteSnap)
          .map(([site, s]) => ({
            site,
            totDelta: (s.latest.totLocs || 0) - (s.prev.totLocs || 0),
            occDelta: (s.latest.occLocs || 0) - (s.prev.occLocs || 0),
          }))
          .filter(s => s.totDelta > 10)
          .sort((a, b) => b.totDelta - a.totDelta);

        siteExpHtml = (siteExpansions.length
          ? `<div style="font-weight:700;color:#3b82f6;font-family:'IBM Plex Mono',monospace;font-size:10px;margin-bottom:6px;">Which sites expanded:</div>`
            + siteExpansions.map(s =>
              `<div style="display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px solid #dbeafe;font-family:'IBM Plex Mono',monospace;font-size:10px;">
                <span style="font-weight:600;color:#e8e6e1;min-width:180px;">${s.site}</span>
                <span>
                  <span style="color:#ef4444;font-weight:600;">${s.totDelta >= 0 ? '+' : ''}${Math.round(s.totDelta).toLocaleString()} created</span>
                  &nbsp;·&nbsp;
                  <span style="color:#22c55e;">${s.occDelta >= 0 ? '+' : ''}${Math.round(s.occDelta).toLocaleString()} filled</span>
                  &nbsp;·&nbsp;
                  <span style="color:#5a5953;">${Math.round(s.totDelta - s.occDelta).toLocaleString()} still empty</span>
                </span>
              </div>`).join('')
          : '<div style="color:#5a5953;font-size:9px;font-family:IBM Plex Mono,monospace;">No individual sites with significant expansion</div>');
      }

      divergenceNote = `
        <div style="background:rgba(59,130,246,0.1);border:1px solid #bfdbfe;border-radius:4px;padding:10px 14px;margin-top:8px;">
          <div style="font-family:'IBM Plex Mono',monospace;font-size:11px;font-weight:700;color:#3b82f6;margin-bottom:6px;">
            📦 FC Capacity Expansion — new locations added to WMS map
          </div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:#8a8880;line-height:1.8;margin-bottom:${siteExpHtml ? '10px' : '0'};">
            <b>${siteFilter ? siteFilter : 'Region total'}:</b> <span style="color:#ef4444;">${fmtLocSigned(totL)} created</span>
            &nbsp;·&nbsp; <span style="color:#22c55e;">${fmtLocSigned(occL)} filled by merchants</span>
            &nbsp;·&nbsp; <b>${Math.round(totL - occL).toLocaleString()} new empty locs</b> diluting util %
          </div>
          ${siteExpHtml}
        </div>`;
    } else if (cubeMove != null && cubeMove < -0.3 && occD < 0) {
      // Merchants genuinely removed product — both occupied locs and cube dropped
      divergenceNote = `
        <div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:4px;padding:10px 14px;margin-top:8px;">
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:#8a8880;line-height:1.8;">
            <b>Occupied locs:</b> <span style="color:#22c55e;">${fmtLocSigned(occL)}</span>
            &nbsp;·&nbsp; <b>Total created:</b> ${fmtLocSigned(totL)}<br>
            Merchants genuinely removed product — occupied locations dropped, util followed.
          </div>
        </div>`;
    } else if (cubeMove != null && cubeMove > 0.3 && newLocsFilled) {
      // Util rose — merchants filled faster than new locations were created
      divergenceNote = `
        <div style="background:rgba(245,158,11,0.1);border:1px solid rgba(245,158,11,0.3);border-radius:4px;padding:10px 14px;margin-top:8px;">
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:#8a8880;line-height:1.8;">
            <b>Occupied locs:</b> <span style="color:#ef4444;">${fmtLocSigned(occL)}</span>
            &nbsp;·&nbsp; <b>Total created:</b> ${fmtLocSigned(totL)}<br>
            Merchants filled locations faster than new ones were mapped — utilization pressure building.
          </div>
        </div>`;
    }

    headline = `
      <div style="background:#1e1e1c;border:1px solid #2a2a27;border-radius:6px;padding:14px 18px;margin-bottom:16px;">
        <div style="${mono}font-size:13px;font-weight:700;color:#e8e6e1;margin-bottom:8px;">
          ${regionLabel} · WoW story (${prevD} → ${latestD})
        </div>
        <div style="display:flex;gap:24px;flex-wrap:wrap;margin-bottom:8px;">
          <div>
            <span style="${mono}font-size:11px;color:#8a8880;">CUBE UTIL </span>
            <span style="${mono}font-size:13px;font-weight:700;color:${cubeCol};">
              ${activeDelta.latestCube != null ? activeDelta.latestCube.toFixed(1)+'%' : '—'}
            </span>
            <span style="${mono}font-size:11px;color:${cubeCol};">
              (${cubeMove >= 0 ? '+' : ''}${cubeMove != null ? cubeMove.toFixed(2)+'% WoW' : '—'})
            </span>
          </div>
          <div>
            <span style="${mono}font-size:11px;color:#8a8880;">LOC FILL </span>
            <span style="${mono}font-size:13px;font-weight:700;color:${activeDelta.fillDelta < -0.5 ? '#22c55e' : activeDelta.fillDelta > 0.5 ? '#ef4444' : '#6b7280'};">
              ${activeDelta.latestFill != null ? activeDelta.latestFill.toFixed(1)+'%' : '—'}
            </span>
            <span style="${mono}font-size:11px;color:${activeDelta.fillDelta < -0.5 ? '#22c55e' : '#ef4444'};">
              (${activeDelta.fillDelta >= 0 ? '+' : ''}${activeDelta.fillDelta != null ? activeDelta.fillDelta.toFixed(2)+'% WoW' : '—'})
            </span>
          </div>
          <div>
            <span style="${mono}font-size:11px;color:#8a8880;">LOCATIONS </span>
            <span style="${mono}font-size:13px;font-weight:700;color:${locsCol};">
              ${locsMove >= 0 ? '+' : ''}${Math.round(locsMove).toLocaleString()} locs WoW
            </span>
          </div>
        </div>
        ${divergenceNote ? `<div style="${mono}font-size:10px;margin-top:4px;">${divergenceNote}</div>` : ''}
        <div style="${mono}font-size:10px;color:#5a5953;margin-top:6px;">
          Cube Util = Σ occupied cube ÷ Σ total cube capacity (WMS location-weighted, not merchant-weighted).
          Loc Fill = Σ occupied reachable locs ÷ Σ total reachable locs.
          Merchant table below shows who drove the change.
        </div>
      </div>`;
  }

  // ── Merchant table — SIDE-BY-SIDE gainers vs releasers ───────────────────
  const segColors = { 'SMB':'#3b82f6','Mid-Market':'#8b5cf6','Enterprise':'#0f766e','Strategic':'#f59e0b','TikTok':'#e11d48','Micro':'#0891b2','Small':'#6366f1','—':'#9ca3af' };

  // Split merchants into two lists
  const gainers   = [...merchants].filter(r => (r.locsDelta ?? 0) > 0 || (r.cubeDelta ?? 0) > 0)
                                  .sort((a, b) => (b.locsDelta ?? 0) - (a.locsDelta ?? 0));
  const releasers = [...merchants].filter(r => (r.locsDelta ?? 0) < 0 || (r.cubeDelta ?? 0) < 0)
                                  .sort((a, b) => (a.locsDelta ?? 0) - (b.locsDelta ?? 0));

  // Also keep a full sorted list for backward compat with expand/collapse
  const _netDir   = _regionDeltaForSort >= 0 ? 'net ADD region' : 'net RELEASE region';
  const viewLabel = {
    'locs_released': `biggest location drops`,
    'locs_added':    `biggest location gains`,
    'cube_dropped':  'biggest cube drops',
    'cube_added':    'cube biggest cube gains',
  }[viewMode] || 'locations';

  const totalMerchants = merchants.length;

  // Mini sparkline SVG (locs over last N weeks, oldest→newest)
  function sparkSVG(series, color) {
    const nonNull = series.filter(v => v != null);
    if (nonNull.length < 2) return '<span style="color:#3a3a37;font-size:9px;font-family:IBM Plex Mono,monospace;">—</span>';
    const min = Math.min(...nonNull), max = Math.max(...nonNull);
    const range = max - min || 1;
    const W = 54, H = 18;
    // map each index to x; skip nulls in polyline
    const pts = series
      .map((v, i) => v == null ? null : `${Math.round((i / (series.length - 1)) * W)},${Math.round(H - ((v - min) / range) * (H - 4) - 2)}`)
      .filter(Boolean);
    const [lx, ly] = pts[pts.length - 1].split(',').map(Number);
    return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="display:block;overflow:visible;">` +
      `<polyline points="${pts.join(' ')}" fill="none" stroke="${color}" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" opacity="0.85"/>` +
      `<circle cx="${lx}" cy="${ly}" r="2.5" fill="${color}"/></svg>`;
  }

  // Row renderer — shared between both tables
  function renderRow(r, i, side) {
    const segCol  = ({'SMB':'#3b82f6','Mid-Market':'#8b5cf6','Enterprise':'#0f766e','Strategic':'#f59e0b','TikTok':'#e11d48','Micro':'#0891b2','Small':'#6366f1'})[r.seg] || '#6b7280';
    const locsCol = r.locsDelta == null ? '#9ca3af' : r.locsDelta < 0 ? '#22c55e' : r.locsDelta > 0 ? '#ef4444' : '#6b7280';
    const cubeCol = r.cubeDelta == null ? '#9ca3af' : r.cubeDelta < 0 ? '#22c55e' : r.cubeDelta > 0 ? '#ef4444' : '#6b7280';
    const locsSign = r.locsDelta == null ? '' : r.locsDelta >= 0 ? '▲' : '▼';
    const cubeSign = r.cubeDelta == null ? '' : r.cubeDelta >= 0 ? '▲' : '▼';
    const divBadge = r.divergent
      ? `<span title="Cube changed >2% but locations barely moved" style="background:rgba(139,92,246,0.1);border:1px solid rgba(216,180,254,0.3);color:#8b5cf6;border-radius:2px;padding:1px 5px;font-size:8px;font-family:'IBM Plex Mono',monospace;margin-left:4px;">⇅</span>`
      : '';
    const cubePerLocStr = r.cubePerLoc != null ? r.cubePerLoc.toFixed(1)+' cu/loc' : '—';
    const bg = i%2===0 ? '' : 'background:#1e1e1c;';
    return '<tr onclick="openMerchantModal(' + r.uid + ')" style="border-bottom:1px solid #1e1e1c;cursor:pointer;' + bg + '" onmouseover="this.style.background=\'#252521\'" onmouseout="this.style.background=\'' + (i%2===0 ? 'transparent' : '#1e1e1c') + '\'">'
      + '<td style="padding:5px 6px;font-size:10px;color:#5a5953;font-family:IBM Plex Mono,monospace;width:20px;">' + (i+1) + '</td>'
      + '<td style="padding:5px 6px;font-size:11px;font-weight:600;color:#e8e6e1;max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + r.name + divBadge + '</td>'
      + '<td style="padding:5px 6px;"><span style="background:' + segCol + '18;color:' + segCol + ';border:1px solid ' + segCol + '44;border-radius:2px;padding:1px 5px;font-size:8px;font-family:IBM Plex Mono,monospace;font-weight:600;">' + r.seg + '</span></td>'
      + '<td style="padding:5px 6px;font-size:11px;font-family:IBM Plex Mono,monospace;text-align:right;color:' + locsCol + ';font-weight:' + (r.locsDelta && Math.abs(r.locsDelta) > 5 ? '700' : '400') + ';">'
        + (r.locsDelta != null ? locsSign + ' ' + Math.abs(Math.round(r.locsDelta)).toLocaleString() : '—')
        + '<div style="font-size:9px;color:#5a5953;font-weight:400;">' + r.locs.toLocaleString() + ' now</div></td>'
      + '<td style="padding:5px 6px;font-size:11px;font-family:IBM Plex Mono,monospace;text-align:right;color:' + cubeCol + ';font-weight:' + (r.cubeDelta && Math.abs(r.cubeDelta) > 500 ? '700' : '400') + ';">'
        + (r.cubeDelta != null ? cubeSign + ' ' + fmtCu(Math.abs(r.cubeDelta)) : '—')
        + '<div style="font-size:9px;color:#5a5953;font-weight:400;">' + fmtCu(r.cube) + ' now</div></td>'
      + '<td style="padding:5px 6px;font-size:10px;color:#8a8880;font-family:IBM Plex Mono,monospace;text-align:right;">' + r.units.toLocaleString() + '</td>'
      + '<td style="padding:4px 6px;text-align:center;vertical-align:middle;">' + (() => {
          const nonNull = (r.history || []).filter(v => v != null);
          if (nonNull.length < 2) return '<span style="color:#3a3a37;">—</span>';
          const trendCol = nonNull[nonNull.length - 1] <= nonNull[0] ? '#22c55e' : '#ef4444';
          return sparkSVG(r.history, trendCol);
        })() + '</td>'
      + '</tr>';
  }

  // Table builder for one side
  function buildHalfTable(list, label, labelColor, emptyMsg) {
    const limit = window._osRowLimit || 20;
    const shown = list.slice(0, limit);
    const hasMore = limit < list.length;
    const rows = shown.map((r, i) => renderRow(r, i, label)).join('');
    return `
      <div style="flex:1;min-width:320px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <span style="${mono}font-size:11px;font-weight:700;color:${labelColor};">${label}</span>
          <span style="${mono}font-size:10px;color:#5a5953;">${list.length} merchants</span>
        </div>
        <div style="overflow-x:auto;border:1px solid #2a2a27;border-radius:5px;">
        <table style="width:100%;border-collapse:collapse;">
          <thead>
            <tr style="border-bottom:1px solid #2a2a27;background:#161614;">
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:left;font-weight:500;">#</th>
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:left;font-weight:500;">MERCHANT</th>
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:left;font-weight:500;">SEG</th>
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:right;font-weight:500;">LOCS Δ</th>
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:right;font-weight:500;">CUBE Δ</th>
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:right;font-weight:500;">UNITS</th>
              <th style="padding:4px 6px;font-size:8px;color:#5a5953;${mono}text-align:center;font-weight:500;" title="${sparkDates.length}w locs trend">TREND</th>
            </tr>
          </thead>
          <tbody>${rows || `<tr><td colspan="7" style="padding:16px;text-align:center;color:#5a5953;font-size:11px;${mono}">${emptyMsg}</td></tr>`}</tbody>
        </table>
        </div>
        ${hasMore ? `<div style="text-align:center;margin-top:6px;">
          <button onclick="window._osRowLimit=${Math.min(limit+10, list.length)};buildOccupancyStory();"
            style="background:#2a2a27;color:#8a8880;border:1px solid #333;border-radius:3px;padding:3px 10px;${mono}font-size:10px;cursor:pointer;">
            Show more (${list.length - shown.length} remaining)</button>
        </div>` : ''}
      </div>`;
  }

  const gainersHTML   = buildHalfTable(gainers,   '▲ ADDED · Top Gainers',     '#ef4444', 'No merchants added locations this week');
  const releasersHTML = buildHalfTable(releasers, '▼ RELEASED · Top Releasers', '#22c55e', 'No merchants released locations this week');

  container.innerHTML = `
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px;">${regionCards}</div>
    ${closingSiteNote}
    ${headline}
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:6px;">
      <div style="${mono}font-size:10px;color:#5a5953;">
        ${regionLabel} · ${uLatest}${uPrev ? ' vs '+uPrev : ''} · ${totalMerchants} merchants total
        <span style="color:#8b5cf6;margin-left:8px;">⇅ = density shift</span>
        <span style="color:#22c55e;margin-left:8px;">green = released</span>
        <span style="color:#ef4444;margin-left:8px;">red = added</span>
      </div>
    </div>
    <div style="display:flex;gap:16px;flex-wrap:wrap;">
      ${gainersHTML}
      ${releasersHTML}
    </div>`;
}
// ── Merchant Pipeline Panel ──────────────────────────────────────────────────
// All merchants in this dataset have NO active inventory (filtered by SQL).
// "Done" = JIRA ticket approved, awaiting inventory. These are part of the pipeline.
let _pipelineData = null;
let _pipelineFetch = null;

async function loadPipelineData() {
  if (_pipelineData) return _pipelineData;
  if (_pipelineFetch) return _pipelineFetch;
  _pipelineFetch = fetch(`${typeof API_BASE !== 'undefined' ? API_BASE : ''}/api/merchant-pipeline`)
    .then(r => r.ok ? r.json() : { data: [] })
    .then(j => { _pipelineData = j.data || []; _pipelineFetch = null; return _pipelineData; })
    .catch(() => { _pipelineFetch = null; return []; });
  return _pipelineFetch;
}

async function buildPipelinePanel() {
  const body = document.getElementById("pipelineBody");
  if (!body) return;
  const data = await loadPipelineData();
  if (!data || !data.length) {
    body.innerHTML = `<div style="padding:32px;text-align:center;color:#5a5953;font-family:IBM Plex Mono,monospace;font-size:12px;">No pipeline data — hit Refresh to load from DB</div>`;
    return;
  }

  const regionFilter = getGlobalRegion();
  const stageFilter  = document.getElementById("pipelineStageFilter")?.value || "";
  const selectedFc   = document.getElementById("pipelineFcFilter")?.value || "";
  const searchQuery  = (document.getElementById("pipelineSearchFilter")?.value || "").trim().toLowerCase();
  const mono = "font-family:'IBM Plex Mono',monospace;";
  const fmt = n => Math.round(n).toLocaleString();
  const fmtCube = n => n >= 1e6 ? (n/1e6).toFixed(1)+'M' : n >= 1000 ? (n/1000).toFixed(1)+'K' : Math.round(n)+'';
  const stageColor = s => ({"Done":"#5a5953","Closed Won":"#22c55e","Implementation":"#3b82f6","Implementing":"#3b82f6","Implementation Pushback":"#f59e0b","Capacity Team Approver":"#8b5cf6","Regional Directors":"#6366f1","Verbal Commitment":"#0891b2","Negotiation":"#d97706","Proposal":"#9ca3af","Needs Analysis":"#6b7280"})[s] || "#5a5953";

  // Source of truth for "where can this merchant send inventory":
  //  FC Assigned (SQL Part A) = real site access → truth; SF* (Part C/D) = Salesforce
  //  fallback; Region Candidate/Only (Part B) = no access, region guess.
  const truthOf = d => {
    const a = String(d.assignment_type || '');
    if (a === 'FC Assigned')   return { key:'access',     label:'Site Access', color:'#22c55e' };
    if (a.indexOf('SF') === 0) return { key:'salesforce', label:'Salesforce',  color:'#0891b2' };
    return { key:'region', label:'Region/JIRA', color:'#f59e0b' };
  };

  // Site codes a merchant is actually authorized for (from their Part A 'FC Assigned' rows).
  const siteCodeOf = s => { const m = String(s || '').match(/[A-Z]{2,4}-\d+/); return m ? m[0] : null; };
  const accessCodesByUser = {};
  data.forEach(d => {
    if (d.assignment_type === 'FC Assigned') {
      const code = siteCodeOf(d.SiteName);
      if (code) (accessCodesByUser[String(d.UserId)] = accessCodesByUser[String(d.UserId)] || new Set()).add(code);
    }
  });
  // Mismatch = access merchant whose Salesforce-assigned FC(s) are NOT among their access sites.
  // Returns {sf, access} or null. Conservative: only flags when sf_assigned_fc resolves to a
  // site code and none overlap the merchant's authorized set. (sf_assigned_fc is added by the
  // merchant_pipeline.sql Part A change; before the cache refreshes it's undefined → no flags.)
  const mismatchOf = d => {
    if (d.assignment_type !== 'FC Assigned' || !d.sf_assigned_fc) return null;
    const access = accessCodesByUser[String(d.UserId)];
    if (!access || !access.size) return null;
    const sfCodes = String(d.sf_assigned_fc).match(/[A-Z]{2,4}-\d+/g) || [];
    if (!sfCodes.length) return null;
    return sfCodes.some(c => access.has(c)) ? null : { sf: sfCodes.join(', '), access: [...access].join(', ') };
  };

  let filtered = data.slice();
  if (regionFilter) filtered = filtered.filter(d => d.Region === regionFilter);
  if (searchQuery) filtered = filtered.filter(d =>
    (d.CompanyName || "").toLowerCase().includes(searchQuery) ||
    (d.Email || "").toLowerCase().includes(searchQuery)
  );

  const accessOnly = filtered.filter(d => d.input_source === "Access Only");
  let pipeline = filtered.filter(d => d.input_source !== "Access Only");
  // Rows with expected_arrival before Nov 2025 are demoted to Stale regardless of
  // their access_age_bucket — arrival is too far in the past to be actionable.
  pipeline = pipeline.map(d => {
    const arr = d.expected_arrival ? String(d.expected_arrival).split("T")[0] : null;
    if (arr && arr < "2025-11-01") return { ...d, access_age_bucket: "Stale" };
    // Also honour backend pipeline_freshness=Stale for null-arrival rows (>120d past by accessdate)
    if (!arr && d.pipeline_freshness === "Stale") return { ...d, access_age_bucket: "Stale" };
    return d;
  });
  // Region Candidate rows (Part B fan-out) have a SiteName assigned by the SQL but no
  // confirmed FC access. Treat them as region-level so one merchant doesn't appear under
  // every FC in a region in the summary table. They still appear in the region drill-down.
  pipeline = pipeline.map(d =>
    d.assignment_type === 'Region Candidate' ? { ...d, SiteName: null } : d
  );

  if (stageFilter) pipeline = pipeline.filter(d => d.stage === stageFilter);

  // ── Eligible Window filter ────────────────────────────────────────────────
  // Access date ≤ 120d ago (Active bucket) AND expected arrival within next 120 days
  const eligibleWindow = document.getElementById("pipelineEligibleFilter")?.dataset.active === "1";
  if (eligibleWindow) {
    const todayStr  = new Date().toISOString().split("T")[0];
    const cutoff    = new Date(Date.now() + 120 * 86400000).toISOString().split("T")[0];
    pipeline = pipeline.filter(d => {
      const accessOk  = d.access_age_bucket === "Active";
      const arr       = d.expected_arrival ? String(d.expected_arrival).split("T")[0] : null;
      const arrivalOk = arr && arr >= todayStr && arr <= cutoff;
      return accessOk && arrivalOk;
    });
  }

  // Populate stage dropdown once
  const stageSel = document.getElementById("pipelineStageFilter");
  if (stageSel && stageSel.options.length <= 1) {
    [...new Set(data.filter(d => d.input_source !== "Access Only").map(d => d.stage).filter(Boolean))].sort().forEach(s => {
      const o = document.createElement("option"); o.value = s; o.textContent = s; stageSel.appendChild(o);
    });
  }

  // Populate FC + region dropdown
  const fcSel = document.getElementById("pipelineFcFilter");
  if (fcSel) {
    const fcs = [...new Set(pipeline.filter(d => d.SiteName).map(d => d.SiteName))].sort();
    const regs = [...new Set(pipeline.filter(d => !d.SiteName).map(d => d.Region).filter(Boolean))].sort();
    const allOpts = [...fcs.map(f => ({v:f, l:f})), ...regs.map(r => ({v:'__region:'+r, l:r+' (region only)'}))];
    const cur = [...fcSel.options].slice(1).map(o => o.value);
    const need = allOpts.map(o => o.v);
    if (JSON.stringify(cur) !== JSON.stringify(need)) {
      const prev = fcSel.value;
      fcSel.innerHTML = '<option value="">All FCs / Regions</option>';
      allOpts.forEach(o => { const opt = document.createElement("option"); opt.value = o.v; opt.textContent = o.l; fcSel.appendChild(opt); });
      if (need.includes(prev)) fcSel.value = prev;
    }
  }

  // Drill filter
  let isRegionDrill = false, drillLabel = selectedFc, drillData = pipeline;
  if (selectedFc.startsWith("__region:")) {
    const dr = selectedFc.replace("__region:", "");
    drillData = pipeline.filter(d => (d.Region || 'Unknown') === dr && !d.SiteName);
    isRegionDrill = true;
    drillLabel = dr + " (region only)";
  } else if (selectedFc) {
    drillData = pipeline.filter(d => d.SiteName === selectedFc);
  }

  // KPIs
  const totalPEs = pipeline.reduce((s,d) => s + (d.PEs||0), 0);
  const totalCube = pipeline.reduce((s,d) => s + (d.EstimatedCube||0), 0);
  const totalSPM = pipeline.reduce((s,d) => s + (d.SPM||0), 0);
  const totalSKUs = pipeline.reduce((s,d) => s + (d.SKUs||0), 0);

  const activeCount = pipeline.filter(d => d.access_age_bucket !== 'Stale').length;
  const staleCount = pipeline.filter(d => d.access_age_bucket === 'Stale').length;

  document.getElementById("pipelineKpis").innerHTML = [
    { label: "Active Pipeline", value: activeCount, color: "#22c55e" },
    { label: "Stale (>120d)", value: staleCount, color: "#f59e0b" },
    { label: "Total PEs", value: fmt(totalPEs), color: "#3b82f6" },
    { label: "Est. Cube", value: fmtCube(totalCube) + ' cu ft', color: "#8b5cf6" },
    { label: "Total SPM", value: fmt(totalSPM), color: "#0891b2" },
    { label: "Hazmat", value: pipeline.filter(d=>d.needs_hazmat===1).length, color: "#ef4444" },
    { label: "GFSI", value: pipeline.filter(d=>d.needs_gfsi===1).length, color: "#0f766e" },
  ].map(k => `<div style="background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;padding:8px 14px;min-width:90px;">
    <div style="font-size:9px;color:#8a8880;${mono}text-transform:uppercase;margin-bottom:2px;">${k.label}</div>
    <div style="font-size:16px;font-weight:700;color:${k.color};">${k.value}</div></div>`).join("");

  let html = "";

  // ── Source-of-truth reconciliation strip (site access vs Salesforce fallback) ──
  {
    const allM = pipeline.concat(accessOnly);
    const cnt = { access:0, salesforce:0, region:0 };
    allM.forEach(d => { const k = truthOf(d).key; cnt[k] = (cnt[k]||0) + 1; });
    const mmUsers = new Set(); allM.forEach(d => { if (mismatchOf(d)) mmUsers.add(String(d.UserId)); });
    const tot = allM.length || 1;
    const pc = n => Math.round(n*100/tot);
    html += `<div style="margin-bottom:14px;padding:10px 12px;background:#1e1e1c;border:1px solid #2a2a27;border-radius:5px;">
      <div style="${mono}font-size:10px;color:#8a8880;text-transform:uppercase;margin-bottom:6px;">Inventory-destination source of truth · ${allM.length} merchants</div>
      <div style="display:flex;gap:18px;flex-wrap:wrap;${mono}font-size:11px;">
        <span><span style="color:#22c55e;font-weight:700;">${cnt.access}</span> <span style="color:#8a8880;">Site Access (truth) · ${pc(cnt.access)}%</span></span>
        <span><span style="color:#0891b2;font-weight:700;">${cnt.salesforce}</span> <span style="color:#8a8880;">Salesforce (fallback) · ${pc(cnt.salesforce)}%</span></span>
        <span><span style="color:#f59e0b;font-weight:700;">${cnt.region}</span> <span style="color:#8a8880;">Region/JIRA, no access · ${pc(cnt.region)}%</span></span>
        ${mmUsers.size ? `<span><span style="color:#ef4444;font-weight:700;">${mmUsers.size}</span> <span style="color:#8a8880;">⚠ SF-FC conflicts</span></span>` : ''}
      </div>
      <div style="${mono}font-size:9px;color:#5a5953;margin-top:6px;">Site access = where the merchant is actually authorized to send inventory. No access → Salesforce-assigned FC is the fallback.</div>
    </div>`;
  }

  // ── DEFAULT VIEW: FC summary table, split by Active vs Stale ────────
  if (!selectedFc) {
    // Helper to build a summary table from a list of merchants
    function buildSummaryTable(merchants, sectionTitle, sectionColor, collapsed) {
      const groups = {};
      merchants.forEach(d => {
        const key = d.SiteName || ('__region:' + (d.Region || 'Unknown'));
        if (!groups[key]) groups[key] = { key, label: d.SiteName || d.Region || 'Unknown', region: d.Region, isFc: !!d.SiteName, n: 0, PEs: 0, cube: 0, SPM: 0, SKUs: 0, active: 0, done: 0 };
        groups[key].n++;
        groups[key].PEs += d.PEs || 0;
        groups[key].cube += d.EstimatedCube || 0;
        groups[key].SPM += d.SPM || 0;
        groups[key].SKUs += d.SKUs || 0;
        d.stage === "Done" ? groups[key].done++ : groups[key].active++;
      });
      const sorted = Object.values(groups).sort((a, b) => b.PEs - a.PEs);
      const secPEs = merchants.reduce((s,d)=>s+(d.PEs||0),0);
      const secCube = merchants.reduce((s,d)=>s+(d.EstimatedCube||0),0);

      let t = `<div style="margin-bottom:16px;">
        <div onclick="const b=this.nextElementSibling;b.style.display=b.style.display==='none'?'block':'none';"
          style="cursor:pointer;display:flex;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid #2a2a27;">
          <span style="font-size:12px;font-weight:700;color:${sectionColor};${mono}">${sectionTitle}</span>
          <span style="font-size:10px;color:#5a5953;${mono}">${merchants.length} merchants · ${fmt(secPEs)} PEs · ${fmtCube(secCube)} cu ft</span>
        </div>
        <div style="display:${collapsed ? 'none' : 'block'};">
        <table style="width:100%;border-collapse:collapse;">
        <thead><tr style="background:#1e1e1c;">
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:left;">FC / REGION</th>
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:right;">MERCHANTS</th>
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:right;">ACTIVE / DONE</th>
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:right;">PEs</th>
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:right;">EST. CUBE</th>
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:right;">SPM</th>
          <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:right;">SKUs</th>
        </tr></thead><tbody>`;

      sorted.forEach((g, i) => {
        const v = g.isFc ? g.label : g.key;
        const isUnknown = !g.isFc && g.label === 'Unknown';
        const clickAttr = isUnknown ? '' : `onclick="document.getElementById('pipelineFcFilter').value='${v.replace(/'/g,"\\'")}';buildPipelinePanel();"`;
        t += `<tr ${clickAttr} style="${isUnknown ? '' : 'cursor:pointer;'}border-bottom:1px solid #1e1e1c;${i%2?'background:#1e1e1c;':''}">
          <td style="padding:7px 10px;"><span style="font-size:12px;font-weight:600;color:${g.isFc?'#e8e6e1':'#f59e0b'};">${g.label}</span>
            <span style="font-size:9px;color:#5a5953;${mono}margin-left:6px;">${g.isFc ? g.region||'' : 'no FC'}</span></td>
          <td style="padding:7px 10px;font-size:12px;${mono}text-align:right;font-weight:600;color:#e8e6e1;">${g.n}</td>
          <td style="padding:7px 10px;font-size:10px;${mono}text-align:right;"><span style="color:#8b5cf6;">${g.active}</span> / <span style="color:#5a5953;">${g.done}</span></td>
          <td style="padding:7px 10px;font-size:12px;${mono}text-align:right;color:#3b82f6;font-weight:600;">${fmt(g.PEs)}</td>
          <td style="padding:7px 10px;font-size:11px;${mono}text-align:right;color:#8a8880;">${fmtCube(g.cube)} cu ft</td>
          <td style="padding:7px 10px;font-size:11px;${mono}text-align:right;color:#8a8880;">${fmt(g.SPM)}</td>
          <td style="padding:7px 10px;font-size:11px;${mono}text-align:right;color:#8a8880;">${fmt(g.SKUs)}</td>
        </tr>`;
      });
      t += `</tbody></table></div></div>`;
      return t;
    }

    // Split pipeline by access_age_bucket
    const activePipeline = pipeline.filter(d => d.access_age_bucket !== 'Stale');
    const stalePipeline = pipeline.filter(d => d.access_age_bucket === 'Stale');

    html += buildSummaryTable(activePipeline, 'ACTIVE PIPELINE', '#22c55e', false);
    if (stalePipeline.length > 0) {
      html += buildSummaryTable(stalePipeline, 'STALE — ACCESS >120 DAYS, NO INVENTORY (cleanup or followup)', '#f59e0b', true);
    }

    // ── ⚠ Access Reconciliation: SF-assigned FC conflicts with actual site access ──
    {
      const seen = new Set(); const mmRows = [];
      data.forEach(d => {
        const x = mismatchOf(d);
        if (!x) return;
        const uid = String(d.UserId);
        if (seen.has(uid)) return;
        seen.add(uid);
        mmRows.push({ co: d.CompanyName || ('User ' + d.UserId), uid, region: d.Region || '—', sf: x.sf, access: x.access });
      });
      if (mmRows.length) {
        mmRows.sort((a, b) => (a.co || '').localeCompare(b.co || ''));
        html += `<div style="margin-top:12px;border-top:1px solid #2a2a27;padding-top:8px;">
          <div onclick="const b=this.nextElementSibling;b.style.display=b.style.display==='none'?'block':'none';"
            style="cursor:pointer;${mono}font-size:11px;font-weight:700;color:#ef4444;">▶ ⚠ Access Reconciliation · ${mmRows.length} merchants — Salesforce-assigned FC not in their site access</div>
          <div style="display:none;margin-top:6px;overflow-x:auto;">
          <table style="width:100%;border-collapse:collapse;"><thead><tr style="background:#1e1e1c;">
            <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:left;">MERCHANT</th>
            <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:left;">REGION</th>
            <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:left;">SF-ASSIGNED FC</th>
            <th style="padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:left;">ACTUAL SITE ACCESS</th>
          </tr></thead><tbody>`;
        mmRows.forEach((r, i) => {
          html += `<tr style="border-bottom:1px solid #1e1e1c;${i % 2 ? 'background:#1e1e1c;' : ''}">
            <td style="padding:6px 10px;font-size:11px;color:#e8e6e1;">${r.co} <span style="color:#5a5953;${mono}font-size:9px;">#${r.uid}</span></td>
            <td style="padding:6px 10px;font-size:10px;color:#8a8880;${mono}">${r.region}</td>
            <td style="padding:6px 10px;font-size:10px;color:#0891b2;${mono}">${r.sf}</td>
            <td style="padding:6px 10px;font-size:10px;color:#22c55e;${mono}">${r.access}</td>
          </tr>`;
        });
        html += `</tbody></table></div></div>`;
      }
    }

    // Access-only collapsed
    if (accessOnly.length > 0) {
      // Group by UserId so a merchant with access at multiple FCs shows as one row
      // with all their sites listed, instead of appearing N times.
      const aoByUser = {};
      accessOnly.forEach(d => {
        const uid = String(d.UserId);
        if (!aoByUser[uid]) aoByUser[uid] = { ...d, _sites: [] };
        if (d.SiteName && !aoByUser[uid]._sites.includes(d.SiteName)) aoByUser[uid]._sites.push(d.SiteName);
      });
      const aoGrouped = Object.values(aoByUser);
      const aoBr = {}; aoGrouped.forEach(d => { const r = d.Region||"?"; aoBr[r]=(aoBr[r]||0)+1; });
      html += `<div style="margin-top:12px;border-top:1px solid #2a2a27;padding-top:8px;">
        <div onclick="this.nextElementSibling.style.display=this.nextElementSibling.style.display==='none'?'block':'none';"
          style="cursor:pointer;${mono}font-size:10px;color:#5a5953;">▶ Access Only · ${aoGrouped.length} merchants · ${Object.entries(aoBr).sort((a,b)=>b[1]-a[1]).map(([r,n])=>r+': '+n).join(' · ')}</div>
        <div style="display:none;margin-top:6px;max-height:200px;overflow-y:auto;">`;
      aoGrouped.slice(0,50).forEach(r => {
        const sites = r._sites.length ? r._sites.join(', ') : (r.Region||'—');
        html += `<div style="font-size:10px;color:#5a5953;${mono}padding:2px 0;opacity:0.6;">${r.CompanyName||'User '+r.UserId} · <span style="color:#8a8880;">${sites}</span> · ${r.accessdate ? String(r.accessdate).split("T")[0] : '—'}</div>`;
      });
      if (aoGrouped.length > 50) html += `<div style="padding:4px;color:#5a5953;${mono}font-size:9px;">+ ${aoGrouped.length-50} more</div>`;
      html += `</div></div>`;
    }

  // ── DRILL-DOWN VIEW: side-by-side JIRA + SF ────────────────────────────
  } else {
    // Ticket-priority dedup: rows with input_source="Both" (merchant has a ticket
    // AND an SF opp at this FC) appear ONLY in the JIRA column. The SQL already
    // uses ticket data for PEs/SKUs/arrival on Both rows, so JIRA is the source
    // of truth. SF column shows SF-only deals — useful for spotting sales→ops
    // handoffs where a closed deal hasn't yet generated a JIRA ticket.
    const jira = drillData.filter(d => (d.input_source === "Ticket" || d.input_source === "Both") && d.access_age_bucket !== "Stale");
    const sf   = drillData.filter(d => d.input_source === "SF" && d.access_age_bucket !== "Stale");
    const drillStale = drillData.filter(d => d.access_age_bucket === "Stale");
    const aoLocal = isRegionDrill ? accessOnly.filter(d => (d.Region||'Unknown') === selectedFc.replace("__region:","")) : accessOnly.filter(d => d.SiteName === selectedFc);

    html += `<div style="margin-bottom:12px;display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
      <button onclick="document.getElementById('pipelineFcFilter').value='';buildPipelinePanel();"
        style="background:#2a2a27;color:#8a8880;border:1px solid #333;border-radius:3px;padding:4px 12px;${mono}font-size:10px;cursor:pointer;">← Back</button>
      <span style="${mono}font-size:13px;font-weight:700;color:#e8e6e1;">${drillLabel}</span>
      <span style="${mono}font-size:10px;color:#5a5953;">${drillData.length} merchants · ${fmt(drillData.reduce((s,d)=>s+(d.PEs||0),0))} PEs · ${fmtCube(drillData.reduce((s,d)=>s+(d.EstimatedCube||0),0))} cu ft · ${fmt(drillData.reduce((s,d)=>s+(d.SPM||0),0))} SPM</span>
    </div>`;

    html += `<div style="display:flex;gap:16px;flex-wrap:wrap;">`;

    // Shared table renderer
    function tbl(title, tColor, rows, showArrival) {
      const tPEs = rows.reduce((s,d)=>s+(d.PEs||0),0), tSPM = rows.reduce((s,d)=>s+(d.SPM||0),0), tSKUs = rows.reduce((s,d)=>s+(d.SKUs||0),0), tCube = rows.reduce((s,d)=>s+(d.EstimatedCube||0),0);
      let h = `<div style="flex:1;min-width:380px;">
        <div style="${mono}font-size:11px;font-weight:700;color:${tColor};margin-bottom:4px;">${title} · ${rows.length}</div>
        <div style="${mono}font-size:9px;color:#5a5953;margin-bottom:8px;">${fmt(tPEs)} PEs · ${fmtCube(tCube)} cu ft · ${fmt(tSPM)} SPM · ${fmt(tSKUs)} SKUs</div>
        <div style="overflow-x:auto;border:1px solid #2a2a27;border-radius:5px;max-height:400px;overflow-y:auto;">
        <table style="width:100%;border-collapse:collapse;"><thead><tr style="background:#1e1e1c;">
          <th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:left;">MERCHANT</th>
          <th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:left;">SOURCE</th>
          <th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:left;">STAGE</th>
          <th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:right;">PEs</th>
          <th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:right;">SPM</th>
          <th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:right;">SKUs</th>`;
      if (showArrival) h += `<th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:left;">ARRIVAL</th>`;
      h += `<th style="padding:4px 8px;font-size:9px;color:#5a5953;${mono}text-align:left;">FLAGS</th></tr></thead><tbody>`;
      rows.sort((a,b)=>(b.PEs||0)-(a.PEs||0)).forEach((r,i)=>{
        const sc = stageColor(r.stage);
        const src = truthOf(r);
        const mm = mismatchOf(r);
        const fl = []; if(r.needs_hazmat===1) fl.push('<span style="color:#ef4444;">HAZ</span>'); if(r.needs_gfsi===1) fl.push('<span style="color:#0f766e;">GFSI</span>'); if(r.needs_DG===1) fl.push('<span style="color:#f59e0b;">DG</span>'); if(r.is_B2B===1) fl.push('<span style="color:#8b5cf6;">B2B</span>');
        const arr = r.expected_arrival ? String(r.expected_arrival).split("T")[0] : "—";
        const od = r.expected_arrival && String(r.expected_arrival).split("T")[0] < new Date().toISOString().split("T")[0];
        h += `<tr style="border-bottom:1px solid #1e1e1c;${i%2?'background:#1e1e1c;':''}">
          <td style="padding:5px 8px;"><div style="font-size:11px;font-weight:600;color:#e8e6e1;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${r.CompanyName||'User '+r.UserId}${r.merchant_type==='Existing Expansion' ? ' <span style="font-size:8px;color:#f59e0b;border:1px solid #f59e0b44;border-radius:2px;padding:0 3px;">EXP</span>' : ''}</div><div style="font-size:8px;color:#5a5953;${mono}">${r.Email||''}</div></td>
          <td style="padding:5px 8px;"><span style="font-size:8px;font-weight:700;color:${src.color};border:1px solid ${src.color}44;border-radius:2px;padding:1px 4px;${mono}white-space:nowrap;">${src.label}</span>${mm ? ` <span title="Salesforce-assigned FC ${mm.sf} not in this merchant's site access (${mm.access})" style="color:#ef4444;font-weight:700;cursor:help;">⚠</span>` : ''}</td>
          <td style="padding:5px 8px;color:${sc};font-size:10px;${mono}font-weight:600;">${r.stage||'—'}</td>
          <td style="padding:5px 8px;font-size:11px;${mono}text-align:right;color:#3b82f6;font-weight:600;">${r.PEs||0}</td>
          <td style="padding:5px 8px;font-size:10px;${mono}text-align:right;color:#8a8880;">${fmt(r.SPM||0)}</td>
          <td style="padding:5px 8px;font-size:10px;${mono}text-align:right;color:#8a8880;">${r.SKUs||0}</td>`;
        if (showArrival) h += `<td style="padding:5px 8px;font-size:10px;${mono}color:${od?'#ef4444':'#8a8880'};">${arr}${od?' <span style="font-size:8px;">OD</span>':''}</td>`;
        h += `<td style="padding:5px 8px;font-size:9px;${mono}">${fl.join(' ')||'—'}</td></tr>`;
      });
      if (!rows.length) h += `<tr><td colspan="${showArrival?8:7}" style="padding:16px;text-align:center;color:#5a5953;${mono}font-size:11px;">None</td></tr>`;
      h += `</tbody></table></div></div>`;
      return h;
    }

    html += tbl("JIRA Tickets (incl. Both)", "#6366f1", jira, true);
    html += tbl("Salesforce-only (no ticket yet)", "#0891b2", sf, true);
    html += `</div>`;

    if (drillStale.length > 0) {
      html += `<div style="margin-top:10px;border-top:1px solid #2a2a27;padding-top:8px;">
        <div onclick="const b=this.nextElementSibling;b.style.display=b.style.display==='none'?'block':'none';"
          style="cursor:pointer;${mono}font-size:10px;color:#f59e0b;">▶ STALE (pre-Nov 2025 or >120 days past) · ${drillStale.length} merchants — ${drillStale.reduce((s,d)=>s+(d.PEs||0),0)} PEs</div>
        <div style="display:none;margin-top:6px;max-height:200px;overflow-y:auto;">`;
      drillStale.sort((a,b)=>(b.PEs||0)-(a.PEs||0)).forEach(r => {
        const arr = r.expected_arrival ? String(r.expected_arrival).split("T")[0] : '—';
        html += `<div style="font-size:10px;color:#5a5953;${mono}padding:3px 0;border-bottom:1px solid #1e1e1c;">
          <span style="color:#8a8880;">${r.CompanyName||'User '+r.UserId}</span>
          <span style="margin-left:8px;">${r.stage||'—'}</span>
          <span style="margin-left:8px;color:#3b82f6;">${r.PEs||0} PEs</span>
          <span style="margin-left:8px;">${arr}</span>
        </div>`;
      });
      html += `</div></div>`;
    }

    if (aoLocal.length > 0) {
      html += `<div style="margin-top:12px;border-top:1px solid #2a2a27;padding-top:8px;">
        <div onclick="this.nextElementSibling.style.display=this.nextElementSibling.style.display==='none'?'block':'none';"
          style="cursor:pointer;${mono}font-size:10px;color:#5a5953;">▶ Access Only · ${aoLocal.length} merchants</div>
        <div style="display:none;margin-top:6px;">`;
      aoLocal.forEach(r => { html += `<div style="font-size:10px;color:#5a5953;${mono}padding:2px 0;opacity:0.6;">${r.CompanyName||'User '+r.UserId} · <span style="color:#8a8880;">${r.SiteName||r.Region||'—'}</span> · ${r.accessdate ? String(r.accessdate).split("T")[0] : '—'}</div>`; });
      html += `</div></div>`;
    }
  }

  body.innerHTML = html;
  const sub = document.getElementById("pipelineSub");
  if (sub) {
    const an = pipeline.filter(d => d.SiteName).length, rn = pipeline.filter(d => !d.SiteName).length;
    sub.textContent = `${pipeline.length} merchants · ${fmtCube(totalCube)} cu ft pipeline cube · ${fmt(totalPEs)} PEs · ${an} FC-assigned · ${rn} region-only` + (accessOnly.length ? ` · ${accessOnly.length} access-only` : '');
  }
}

// ── Pipeline tab switcher ──────────────────────────────────────────────────────
let _pipelineActiveTab = 'pipeline';

function switchPipelineTab(tab) {
  _pipelineActiveTab = tab;
  const isPipeline = tab === 'pipeline';
  document.getElementById('pipelineBody').style.display       = isPipeline ? '' : 'none';
  document.getElementById('conversionBody').style.display     = isPipeline ? 'none' : '';
  document.getElementById('pipelineKpis').style.display       = isPipeline ? '' : 'none';
  document.getElementById('pipelineFilters').style.display    = isPipeline ? '' : 'none';
  document.getElementById('conversionSearchBar').style.display = isPipeline ? 'none' : 'flex';
  if (!isPipeline) { const el = document.getElementById('conversionSearchInput'); if (el) el.value = ''; }

  const btnP = document.getElementById('pipelineTabPipeline');
  const btnC = document.getElementById('pipelineTabConversion');
  if (btnP) { btnP.style.background = isPipeline ? '#22c55e22' : 'var(--panel2)'; btnP.style.color = isPipeline ? '#22c55e' : 'var(--muted)'; btnP.style.borderColor = isPipeline ? '#22c55e55' : 'var(--border)'; }
  if (btnC) { btnC.style.background = !isPipeline ? '#3b82f622' : 'var(--panel2)'; btnC.style.color = !isPipeline ? '#3b82f6' : 'var(--muted)'; btnC.style.borderColor = !isPipeline ? '#3b82f655' : 'var(--border)'; }

  if (!isPipeline) buildConversionTab();
}

// ── Deal Conversion tab ────────────────────────────────────────────────────────
async function buildConversionTab() {
  const body = document.getElementById('conversionBody');
  if (!body) return;
  body.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-size:11px;">Building conversion table…</div>`;

  const pipe = await loadPipelineData();
  const actuals = window.USER_SITE_HISTORY || [];
  const mono = "font-family:'IBM Plex Mono',monospace;";
  const fmt  = n => Math.round(n).toLocaleString();
  const fmtF = (n, d=1) => Number(n).toFixed(d);

  if (!pipe.length || !actuals.length) {
    body.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-size:11px;">No data — pipeline or inventory actuals unavailable</div>`;
    return;
  }

  // ── Populate and read FC/Region filter ───────────────────────────────────────
  const fcSel = document.getElementById('conversionFcFilter');
  const selectedFc = fcSel?.value || '';
  if (fcSel) {
    const activePipe = pipe.filter(r => r.input_source !== 'Access Only');
    const fcs  = [...new Set(activePipe.filter(r => r.SiteName).map(r => r.SiteName))].sort();
    const regs = [...new Set(activePipe.filter(r => !r.SiteName).map(r => r.Region).filter(Boolean))].sort();
    const allOpts = [...fcs.map(f => ({v:f, l:f})), ...regs.map(r => ({v:'__region:'+r, l:r+' (region only)'}))];
    const cur = [...fcSel.options].slice(1).map(o => o.value);
    const need = allOpts.map(o => o.v);
    if (JSON.stringify(cur) !== JSON.stringify(need)) {
      const prev = fcSel.value;
      fcSel.innerHTML = '<option value="">All FCs / Regions</option>';
      allOpts.forEach(o => { const opt = document.createElement('option'); opt.value = o.v; opt.textContent = o.l; fcSel.appendChild(opt); });
      if (need.includes(prev)) fcSel.value = prev;
    }
  }

  // ── Apply FC/Region filter to pipe and actuals ────────────────────────────────
  let filteredPipe = pipe;
  let filteredActuals = actuals;
  if (selectedFc.startsWith('__region:')) {
    const dr = selectedFc.replace('__region:', '');
    filteredPipe    = pipe.filter(r => r.Region === dr);
    filteredActuals = actuals.filter(r => r.regionname === dr);
  } else if (selectedFc) {
    filteredPipe    = pipe.filter(r => r.SiteName === selectedFc);
    filteredActuals = actuals.filter(r => r.SiteName === selectedFc);
  }

  // ── Build actuals index: userId → latest snapshot date only ─────────────────
  // Pass 1: find the most recent weekstart per user (14-day window has multiple dates)
  const maxDateByUser = {};
  filteredActuals.forEach(r => {
    const key = String(r.UserId);
    const week = String(r.weekstart || '');
    if (!maxDateByUser[key] || week > maxDateByUser[key]) maxDateByUser[key] = week;
  });
  // Pass 2: sum cube/skus/locs only for rows matching that latest date
  const actualMap = {};
  filteredActuals.forEach(r => {
    const key = String(r.UserId);
    if (String(r.weekstart || '') !== maxDateByUser[key]) return;
    if (!actualMap[key]) actualMap[key] = { _date: maxDateByUser[key], cube: 0, skus: 0, locs: 0 };
    actualMap[key].cube += parseFloat(r.Product_cube_stored || 0);
    actualMap[key].skus  = Math.max(actualMap[key].skus, parseInt(r.true_dist_SKUs || 0));
    actualMap[key].locs += parseInt(r.loc_count || 0);
  });

  // ── Group pipeline by userId only, sum estimates across filtered sites ────────
  const estMap = {};
  filteredPipe.forEach(r => {
    if (r.input_source === 'Access Only') return;
    const key = String(r.UserId);
    if (!estMap[key]) {
      estMap[key] = {
        name: r.CompanyName || ('User ' + r.UserId),
        email: r.Email || '',
        stage: r.stage || '—',
        estPEs: 0, estCube: 0, estSKUs: 0,
      };
    }
    estMap[key].estPEs  += parseFloat(r.PEs || 0);
    estMap[key].estCube += parseFloat(r.EstimatedCube || 0);
    estMap[key].estSKUs  = Math.max(estMap[key].estSKUs, parseInt(r.SKUs || 0));
    if (r.stage && r.stage !== '—') estMap[key].stage = r.stage;
  });

  // ── Join: keep only merchants that have actuals ───────────────────────────
  const rows = [];
  Object.entries(estMap).forEach(([key, est]) => {
    const act = actualMap[key];
    if (!act) return;
    const cubePct = est.estCube > 0 ? (act.cube / est.estCube) * 100 : null;
    const actPEs  = act.cube / 60;
    const pePct   = est.estPEs > 0 ? (actPEs / est.estPEs) * 100 : null;
    rows.push({ ...est, actCube: act.cube, actSKUs: act.skus, actPEs, actDate: act._date, cubePct, pePct });
  });

  if (!rows.length) {
    body.innerHTML = `<div style="padding:24px;text-align:center;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-size:11px;">No pipeline merchants found with live inventory actuals yet.<br>Merchants show here once they have inventory in the system.</div>`;
    return;
  }

  rows.sort((a, b) => (b.actCube || 0) - (a.actCube || 0));

  // ── KPIs ──────────────────────────────────────────────────────────────────
  const validPct = rows.filter(r => r.cubePct !== null);
  const avgConv  = validPct.length ? validPct.reduce((s,r) => s + r.cubePct, 0) / validPct.length : 0;
  const over     = validPct.filter(r => r.cubePct >= 100).length;
  const under    = validPct.filter(r => r.cubePct < 50).length;
  const totalEstCube = rows.reduce((s,r) => s + r.estCube, 0);
  const totalActCube = rows.reduce((s,r) => s + r.actCube, 0);

  const kpiStyle = `background:#1e1e1c;border:1px solid #2a2a27;border-radius:4px;padding:10px 16px;min-width:130px;`;
  let html = `<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px;">
    <div style="${kpiStyle}"><div style="${mono}font-size:9px;color:#5a5953;">MATCHED MERCHANTS</div><div style="${mono}font-size:18px;font-weight:700;color:#e8e6e1;">${rows.length}</div></div>
    <div style="${kpiStyle}"><div style="${mono}font-size:9px;color:#5a5953;">AVG CUBE CONVERSION</div><div style="${mono}font-size:18px;font-weight:700;color:${avgConv>=80?'#22c55e':avgConv>=50?'#f59e0b':'#ef4444'};">${fmtF(avgConv)}%</div></div>
    <div style="${kpiStyle}"><div style="${mono}font-size:9px;color:#5a5953;">TOTAL EST. CUBE</div><div style="${mono}font-size:18px;font-weight:700;color:#3b82f6;">${fmt(Math.round(totalEstCube))} cu ft</div></div>
    <div style="${kpiStyle}"><div style="${mono}font-size:9px;color:#5a5953;">TOTAL ACT. CUBE</div><div style="${mono}font-size:18px;font-weight:700;color:#8b5cf6;">${fmt(Math.round(totalActCube))} cu ft</div></div>
    <div style="${kpiStyle}"><div style="${mono}font-size:9px;color:#5a5953;">OVER ESTIMATE (≥100%)</div><div style="${mono}font-size:18px;font-weight:700;color:#22c55e;">${over}</div></div>
    <div style="${kpiStyle}"><div style="${mono}font-size:9px;color:#5a5953;">UNDER 50% CONVERSION</div><div style="${mono}font-size:18px;font-weight:700;color:#ef4444;">${under}</div></div>
  </div>`;

  // ── Table ─────────────────────────────────────────────────────────────────
  const convBar = pct => {
    if (pct === null) return '—';
    const c = pct >= 100 ? '#22c55e' : pct >= 75 ? '#0891b2' : pct >= 50 ? '#f59e0b' : '#ef4444';
    const w = Math.min(pct, 150);
    return `<div style="display:flex;align-items:center;gap:6px;">
      <div style="flex:1;min-width:60px;height:6px;background:#2a2a27;border-radius:3px;overflow:hidden;">
        <div style="height:100%;width:${w}%;background:${c};border-radius:3px;"></div>
      </div>
      <span style="${mono}font-size:10px;color:${c};font-weight:600;">${fmtF(pct)}%</span>
    </div>`;
  };

  const stageColor = s => ({"Done":"#5a5953","Closed Won":"#22c55e","Implementation":"#3b82f6","Implementing":"#3b82f6","Implementation Pushback":"#f59e0b"})[s] || "#5a5953";
  const thStyle = `padding:6px 10px;font-size:9px;color:#5a5953;${mono}text-align:`;
  html += `<div style="overflow-x:auto;border:1px solid #2a2a27;border-radius:5px;">
  <table style="width:100%;border-collapse:collapse;">
  <thead><tr style="background:#1e1e1c;position:sticky;top:0;">
    <th style="${thStyle}left;">MERCHANT</th>
    <th style="${thStyle}left;">STAGE</th>
    <th style="${thStyle}right;">EST. PEs</th>
    <th style="${thStyle}right;">ACT. PEs</th>
    <th style="${thStyle}right;">EST. CUBE</th>
    <th style="${thStyle}right;">ACT. CUBE</th>
    <th style="${thStyle}right;">EST. SKUs</th>
    <th style="${thStyle}right;">ACT. SKUs</th>
    <th style="${thStyle}left;min-width:140px;">CUBE CONV.</th>
    <th style="${thStyle}left;">SNAPSHOT</th>
  </tr></thead><tbody>`;

  rows.forEach((r, i) => {
    const bg = i % 2 ? 'background:#1e1e1c;' : '';
    html += `<tr style="border-bottom:1px solid #1e1e1c;${bg}">
      <td style="padding:7px 10px;">
        <div style="${mono}font-size:11px;font-weight:600;color:#e8e6e1;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${r.name}</div>
        <div style="${mono}font-size:8px;color:#5a5953;">${r.email}</div>
      </td>
      <td style="padding:7px 10px;${mono}font-size:10px;font-weight:600;color:${stageColor(r.stage)};">${r.stage}</td>
      <td style="padding:7px 10px;${mono}font-size:11px;text-align:right;color:#3b82f6;">${fmtF(r.estPEs, 0)}</td>
      <td style="padding:7px 10px;${mono}font-size:11px;text-align:right;color:#8b5cf6;">${fmtF(r.actPEs, 0)}</td>
      <td style="padding:7px 10px;${mono}font-size:10px;text-align:right;color:#5a5953;">${fmt(Math.round(r.estCube))}</td>
      <td style="padding:7px 10px;${mono}font-size:10px;text-align:right;color:#8a8880;">${fmt(Math.round(r.actCube))}</td>
      <td style="padding:7px 10px;${mono}font-size:10px;text-align:right;color:#5a5953;">${r.estSKUs || '—'}</td>
      <td style="padding:7px 10px;${mono}font-size:10px;text-align:right;color:#8a8880;">${r.actSKUs || '—'}</td>
      <td style="padding:7px 10px;">${convBar(r.cubePct)}</td>
      <td style="padding:7px 10px;${mono}font-size:9px;color:#5a5953;">${r.actDate || '—'}</td>
    </tr>`;
  });

  html += `</tbody></table></div>
  <div style="${mono}font-size:9px;color:#5a5953;margin-top:8px;padding:0 4px;">
    Actuals from last 14-day inventory snapshot · Est. from JIRA + Salesforce pipeline · ACT. PEs = actual cube ÷ 60
  </div>`;

  body.innerHTML = html;
}

function filterConversionTable() {
  const q = (document.getElementById('conversionSearchInput')?.value || '').trim().toLowerCase();
  document.querySelectorAll('#conversionBody tbody tr').forEach(tr => {
    tr.style.display = (!q || (tr.querySelector('td')?.textContent || '').toLowerCase().includes(q)) ? '' : 'none';
  });
}

