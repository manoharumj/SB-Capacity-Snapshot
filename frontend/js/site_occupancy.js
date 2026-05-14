// Site Occupancy — per-site monthly utilization trend with storage-type tabs
// and merchant drill-down. Data: /api/site-occupancy (built from gastank_v2.xlsx).
//
// Story per the user's vision: "site by site, month/week over week occupancy
// rates % different tabs for different storage types Bins/Pallets/Shelves etc.
// Once we see a risk flag need to be able to drill it down to a merchant."

let _siteOccData    = null;
let _siteOccType    = 'All';    // active type tab — 'All' or one of payload.type_tabs
let _siteOccSearch  = '';
let _siteOccRegion  = 'All';
let _siteOccCharts  = {};       // siteIdx → Chart.js instance, for cleanup on re-render

// Status colors mirror the planning sandbox so badges read consistently.
function _siteOccStatusColor(s) {
  return s === 'At Risk'    ? 'var(--red)'
       : s === 'Watch'      ? 'var(--amber)'
       : s === 'On Track'   ? 'var(--green)'
       : s === 'Needs Fill' ? 'var(--blue)'
       : 'var(--muted)';
}

const _BUCKET_LBL = {pipeline_only:'PIPELINE', deadwood:'DEADWOOD', established:'ESTABLISHED', new_lite:'NEW'};
const _BUCKET_CLR = {pipeline_only:'var(--blue)', deadwood:'var(--purple)', established:'var(--green)', new_lite:'var(--amber)'};
function _bktBadge(b) {
  if (!b) return `<span style="color:var(--muted);">—</span>`;
  const c = _BUCKET_CLR[b] || 'var(--muted)';
  const l = _BUCKET_LBL[b] || b.toUpperCase();
  return `<span style="color:${c};font-weight:700;font-size:9px;letter-spacing:0.4px;">${l}</span>`;
}

async function buildSiteOccupancyPanel() {
  const root = document.getElementById('siteOccPanel');
  if (!root) return;
  if (_siteOccData == null) {
    root.innerHTML = `<div style="padding:32px;text-align:center;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:12px;">Loading site occupancy…</div>`;
    try {
      const res = await fetch('/api/site-occupancy');
      _siteOccData = await res.json();
    } catch (e) {
      root.innerHTML = `<div style="padding:32px;color:var(--red);font-family:'IBM Plex Mono',monospace;">Failed to load: ${e.message}</div>`;
      return;
    }
  }
  _renderSiteOcc();
}

function _renderSiteOcc() {
  const root = document.getElementById('siteOccPanel');
  if (!root || !_siteOccData) return;
  const d = _siteOccData;

  // Cleanup any open charts before re-rendering — avoids "canvas already in use"
  // errors when the user toggles a type tab that triggers a full re-render.
  Object.values(_siteOccCharts).forEach(c => { try { c.destroy(); } catch(_) {} });
  _siteOccCharts = {};

  if (d.missing) {
    root.innerHTML = `<div style="padding:32px;color:var(--amber);font-family:'IBM Plex Mono',monospace;font-size:12px;">
      ⚠ Gastank V2 file missing — run <code style="color:var(--text);">python -m backend.build_gastank_v2</code> to populate this view.
      ${d.error ? `<div style="margin-top:6px;color:var(--muted);font-size:10px;">Last error: ${(d.error||'').replace(/</g,'&lt;')}</div>` : ''}
    </div>`;
    return;
  }

  const sites = Object.entries(d.sites || {}).map(([sn, s]) => ({...s, name: sn}));
  const regions = ['All', ...Array.from(new Set(sites.map(s => s.region).filter(Boolean))).sort()];
  const filtered = sites.filter(s =>
    (_siteOccRegion === 'All' || s.region === _siteOccRegion) &&
    (!_siteOccSearch || (s.name||'').toLowerCase().includes(_siteOccSearch.toLowerCase()))
  );
  // Sort by current % desc — surface the most-utilized sites first
  filtered.sort((a, b) => (b.current_pct||0) - (a.current_pct||0));

  const ageDays = d.mtime ? Math.floor((Date.now()/1000 - d.mtime) / 86400) : null;
  const freshness = ageDays === null ? '' :
    ageDays >= 7 ? `<span style="color:var(--amber);">◔ V2 ${ageDays}d old</span>` :
                    `<span style="color:var(--muted);">V2 ${ageDays === 0 ? 'today' : ageDays + 'd old'}</span>`;

  root.innerHTML = `
    <div style="padding:0 0 12px;color:var(--text);">
      <div style="display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:14px;gap:14px;flex-wrap:wrap;">
        <div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:14px;font-weight:700;color:var(--text);letter-spacing:0.4px;">SITE OCCUPANCY</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);margin-top:3px;letter-spacing:0.3px;">
            Per-site utilization trend · type tabs filter the chart and contributors · expand a site → drill into the merchants driving it
          </div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:9.5px;color:var(--muted);margin-top:2px;">
            ${freshness} · ${filtered.length} site${filtered.length===1?'':'s'} ${_siteOccSearch || _siteOccRegion!=='All' ? 'filtered' : 'total'}
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;align-items:flex-end;">
          <input id="siteOccSearch" type="text" value="${(_siteOccSearch||'').replace(/"/g,'&quot;')}"
                 placeholder="search site name…" oninput="setSiteOccSearch(this.value)"
                 style="font-family:'IBM Plex Mono',monospace;font-size:11px;background:var(--panel);border:1px solid var(--border);color:var(--text);padding:5px 9px;border-radius:3px;width:220px;">
          <select onchange="setSiteOccRegion(this.value)"
                  style="font-family:'IBM Plex Mono',monospace;font-size:11px;background:var(--panel);border:1px solid var(--border);color:var(--text);padding:5px 9px;border-radius:3px;">
            ${regions.map(r => `<option value="${r}" ${r===_siteOccRegion?'selected':''}>${r==='All'?'All regions':r}</option>`).join('')}
          </select>
        </div>
      </div>

      <div style="display:flex;gap:6px;margin-bottom:12px;flex-wrap:wrap;">
        ${_typeTab('All', 'All', 'weekly grain (forecast-ts) + monthly')}
        ${(d.type_tabs||[]).map(t => _typeTab(t, t, 'monthly grain (gastank V2)')).join('')}
        <div style="flex:1;text-align:right;font-family:'IBM Plex Mono',monospace;font-size:9.5px;color:var(--muted);align-self:center;">
          ${_siteOccType === 'All' ? 'All loc types · monthly trend' : `${_siteOccType} only · monthly grain`}
        </div>
      </div>

      <div id="siteOccList">
        ${filtered.map((s, i) => _siteCard(s, i)).join('')}
        ${filtered.length === 0 ? `<div style="padding:32px;text-align:center;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:11px;">No sites match the current filter.</div>` : ''}
      </div>
    </div>
  `;
}

function setSiteOccSearch(v) { _siteOccSearch = v; _renderSiteOcc(); }
function setSiteOccRegion(v) { _siteOccRegion = v; _renderSiteOcc(); }
function setSiteOccType(t)   { _siteOccType   = t; _renderSiteOcc(); }

function _typeTab(value, label, hint) {
  const active = _siteOccType === value;
  return `<button onclick="setSiteOccType('${value}')" title="${hint}"
    style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;font-weight:600;letter-spacing:0.3px;
      background:${active?'var(--text)':'transparent'};color:${active?'var(--bg)':'var(--muted)'};
      border:1px solid ${active?'var(--text)':'var(--border)'};padding:5px 12px;border-radius:3px;cursor:pointer;
      transition:all .15s;">${label}</button>`;
}

function _siteCard(s, i) {
  const status   = s.current_status || 'Unknown';
  const cstatus  = _siteOccStatusColor(status);
  const trend    = s.trend || [];
  const sparkline = _sparkline(trend, _siteOccType);

  return `
    <div style="background:var(--panel);border:1px solid var(--border);border-radius:4px;margin-bottom:8px;overflow:hidden;">
      <div onclick="toggleSiteOcc(${i})" style="padding:10px 14px;display:flex;align-items:center;gap:14px;cursor:pointer;transition:background .12s;"
           onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
        <div style="flex:0 0 auto;font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);width:14px;" id="soc-arrow-${i}">▸</div>
        <div style="flex:0 1 240px;min-width:0;">
          <div style="font-family:'IBM Plex Mono',monospace;font-size:12px;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${(s.name||'').replace(/</g,'&lt;')}</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:9.5px;color:var(--muted);">${(s.region||'')} · ${(s.code||'—')}</div>
        </div>
        <div style="flex:0 0 90px;text-align:right;">
          <div style="font-family:'IBM Plex Mono',monospace;font-size:18px;font-weight:700;color:${cstatus};line-height:1;">${(s.current_pct||0).toFixed(1)}%</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);margin-top:3px;">${status}</div>
        </div>
        <div style="flex:1 1 auto;min-width:140px;">${sparkline}</div>
        <div style="flex:0 0 auto;font-family:'IBM Plex Mono',monospace;font-size:9.5px;color:var(--muted);text-align:right;">
          <div>${(s.merchant_count||0).toLocaleString()} merchants</div>
          <div>${Math.round(s.current_cube||0).toLocaleString()} / ${Math.round(s.total_cube||0).toLocaleString()} cu ft</div>
        </div>
      </div>
      <div id="soc-body-${i}" style="display:none;padding:14px 18px;border-top:1px solid var(--border);background:var(--panel2);">
        ${_siteExpanded(s, i)}
      </div>
    </div>
  `;
}

// Inline SVG sparkline — quicker than spinning up Chart.js per row, and matches
// the dashboard's other sparkline patterns. Maps the projected utilization %
// (or vol if total_cube unknown) across trend points.
function _sparkline(trend, typeFilter) {
  if (!trend || trend.length < 2) return '';
  const vals = trend.map(p => {
    if (typeFilter === 'All') return p.util_pct || 0;
    // Type-specific: use loc count from by_type. Without a per-type capacity
    // we fall back to a 0..max scaled view.
    const v = (p.by_type || {})[typeFilter] || 0;
    return v;
  });
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const range = max - min || 1;
  const W = 200, H = 28;
  const pts = vals.map((v, i) => {
    const x = (i / (vals.length - 1)) * W;
    const y = H - ((v - min) / range) * H;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  // Risk shading — color the line by where the LAST value lands relative to
  // status thresholds (only meaningful for 'All' since type tabs don't have
  // a util% reference).
  let stroke = 'var(--muted)';
  if (typeFilter === 'All') {
    const last = vals[vals.length - 1];
    stroke = last >= 85 ? 'var(--red)' : last >= 75 ? 'var(--amber)' : last >= 60 ? 'var(--green)' : 'var(--blue)';
  }
  return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="display:block;"><polyline fill="none" stroke="${stroke}" stroke-width="1.5" points="${pts}"/></svg>`;
}

function toggleSiteOcc(i) {
  const body  = document.getElementById(`soc-body-${i}`);
  const arrow = document.getElementById(`soc-arrow-${i}`);
  if (!body) return;
  const open = body.style.display !== 'none';
  body.style.display = open ? 'none' : '';
  if (arrow) arrow.textContent = open ? '▸' : '▾';
  if (!open) {
    // Lazy-render the chart on first expand (or re-render after type tab change)
    setTimeout(() => _renderSiteChart(i), 30);
  } else if (_siteOccCharts[i]) {
    try { _siteOccCharts[i].destroy(); } catch(_) {}
    delete _siteOccCharts[i];
  }
}

function _siteExpanded(s, i) {
  const growers   = s.growers || [];
  const decliners = s.decliners || [];

  return `
    <div style="display:grid;grid-template-columns:2fr 1fr;gap:14px;">
      <div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--text);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:6px;">
          ${_siteOccType === 'All' ? 'UTILIZATION % — monthly projection' : `${_siteOccType} — loc count, monthly`}
        </div>
        <div style="background:var(--panel);border:1px solid var(--border);border-radius:3px;padding:10px;height:220px;">
          <canvas id="soc-chart-${i}"></canvas>
        </div>
      </div>

      <div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--green);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:6px;">
          ▲ TOP GROWERS (${growers.length})
        </div>
        ${_growersTable(growers, s.name, i, 'grow')}
        ${decliners.length > 0 ? `
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--red);letter-spacing:0.5px;text-transform:uppercase;margin:10px 0 6px;">
            ▼ DECLINING (${decliners.length})
          </div>
          ${_growersTable(decliners, s.name, i, 'dec')}
        ` : ''}
      </div>
    </div>
  `;
}

function _growersTable(rows, siteName, siteIdx, kind) {
  if (!rows || !rows.length) {
    return `<div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);">None.</div>`;
  }
  const isGrow = kind === 'grow';
  const valColor = isGrow ? 'var(--green)' : 'var(--red)';
  return `
    <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10px;border-collapse:collapse;">
      <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
        <th style="padding:4px 6px;font-weight:500;font-size:9px;">MERCHANT</th>
        <th style="padding:4px 6px;font-weight:500;font-size:9px;">BKT</th>
        <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;" title="Cube delta over horizon (cu ft)">Δ CUBE</th>
        <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;" title="Pallet locations added or removed over horizon">Δ PALLETS</th>
      </tr></thead>
      <tbody>
      ${rows.map(r => {
        const dCube    = Math.round(r.delta_cube||0);
        const dPallets = Math.round(r.delta_pallets||0);
        return `
          <tr style="border-bottom:1px solid rgba(255,255,255,0.04);cursor:pointer;" onclick="openSiteOccMerchant('${siteName.replace(/'/g, "\\'")}', ${r.UserId})" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''" title="${(r.now_cube||0).toLocaleString()} → ${(isGrow?(r.max_cube||0):(r.min_cube||0)).toLocaleString()} cu ft · ${(r.now_pallets||0)} → ${(isGrow?(r.max_pallets||0):(r.min_pallets||0))} pallets">
            <td style="padding:4px 6px;color:var(--text);overflow:hidden;text-overflow:ellipsis;max-width:160px;white-space:nowrap;">${(r.CompanyName||'').replace(/</g,'&lt;')}</td>
            <td style="padding:4px 6px;">${_bktBadge(r.bucket)}</td>
            <td style="padding:4px 6px;text-align:right;color:${valColor};font-weight:700;">${dCube>=0?'+':''}${dCube.toLocaleString()}</td>
            <td style="padding:4px 6px;text-align:right;color:${valColor};font-weight:700;">${dPallets>=0?'+':''}${dPallets.toLocaleString()}</td>
          </tr>`;
      }).join('')}
      </tbody>
    </table>
  `;
}

function _renderSiteChart(siteIdx) {
  const canvas = document.getElementById(`soc-chart-${siteIdx}`);
  if (!canvas || typeof Chart === 'undefined') return;
  const d = _siteOccData;
  const sites = Object.entries(d.sites || {}).map(([sn, s]) => ({...s, name: sn}))
    .filter(s => (_siteOccRegion==='All' || s.region===_siteOccRegion) &&
                  (!_siteOccSearch || (s.name||'').toLowerCase().includes(_siteOccSearch.toLowerCase())))
    .sort((a, b) => (b.current_pct||0) - (a.current_pct||0));
  const s = sites[siteIdx];
  if (!s) return;

  const isUtilPct = _siteOccType === 'All';
  const yLabel = isUtilPct ? 'Utilization %' : `${_siteOccType} loc count`;
  const history = s.history || [];   // weekly historical (merchant_fc_week.sql)
  const trend   = s.trend || [];     // monthly forecast (gastank V2)

  // Build a single time-axis: [historical weeks…, "Now", monthly future…].
  // For type tabs (Bin/Pallette/etc) we don't have historical loc counts,
  // so the chart falls back to forecast-only. "All" mode shows both.
  const labels = [];
  const histValues = [];
  const projValues = [];
  if (isUtilPct && history.length) {
    history.forEach(h => {
      labels.push(h.week);
      histValues.push(h.util_pct || 0);
      projValues.push(null);
    });
  }
  // Forecast points — start with "Now" (carry the last historical % into the
  // first forecast slot so the dashed line connects to the solid line)
  const lastHist = histValues.length ? histValues[histValues.length - 1] : null;
  trend.forEach((p, i) => {
    labels.push(p.month);
    histValues.push(null);
    let val = isUtilPct ? (p.util_pct || 0) : ((p.by_type || {})[_siteOccType] || 0);
    if (i === 0 && lastHist !== null && p.month === 'Now') {
      val = lastHist;  // anchor "Now" to the last historical week's util
    }
    projValues.push(val);
  });
  // Extend the historical line by one point so the join with forecast is
  // visually continuous — Chart.js won't draw across nulls otherwise.
  if (isUtilPct && history.length && trend.length) {
    const joinIdx = history.length;  // first forecast index
    histValues[joinIdx] = lastHist;
  }

  const showHistory = isUtilPct && history.length > 0;

  if (_siteOccCharts[siteIdx]) {
    try { _siteOccCharts[siteIdx].destroy(); } catch(_) {}
  }
  const datasets = [];
  if (showHistory) {
    datasets.push({
      label: 'Historical (actual)',
      data: histValues,
      borderColor: '#3b82f6',
      backgroundColor: 'rgba(59,130,246,0.10)',
      fill: false,
      tension: 0.25,
      pointRadius: 2,
      pointHoverRadius: 4,
      spanGaps: false,
    });
    datasets.push({
      label: 'Forecast (projection)',
      data: projValues,
      borderColor: '#10b981',
      backgroundColor: 'rgba(16,185,129,0.10)',
      fill: false,
      tension: 0.25,
      borderDash: [5, 4],
      pointRadius: 3,
      pointHoverRadius: 5,
      spanGaps: false,
    });
  } else {
    datasets.push({
      label: yLabel,
      data: projValues,
      borderColor: '#10b981',
      backgroundColor: 'rgba(16,185,129,0.10)',
      fill: true,
      tension: 0.25,
      pointRadius: 3,
      pointHoverRadius: 5,
    });
  }

  _siteOccCharts[siteIdx] = new Chart(canvas, {
    type: 'line',
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: showHistory ? {
          display: true, position: 'top', align: 'end',
          labels: { font: {family: 'IBM Plex Mono', size: 9}, color: '#9ca3af', boxWidth: 16 },
        } : { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => `${ctx.dataset.label}: ${ctx.parsed.y.toLocaleString()}${isUtilPct?'%':''}`,
          },
        },
        annotation: isUtilPct ? {
          annotations: {
            atRisk: { type: 'line', yMin: 85, yMax: 85, borderColor: 'rgba(239,68,68,0.5)', borderWidth: 1, borderDash: [4,4] },
            watch:  { type: 'line', yMin: 75, yMax: 75, borderColor: 'rgba(245,158,11,0.5)', borderWidth: 1, borderDash: [4,4] },
          },
        } : undefined,
      },
      scales: {
        x: {
          ticks: {
            font: {family: 'IBM Plex Mono', size: 8}, color: '#9ca3af',
            maxRotation: 0, autoSkip: true, autoSkipPadding: 12,
          },
        },
        y: {
          beginAtZero: !isUtilPct,
          ticks: {
            font: {family: 'IBM Plex Mono', size: 9}, color: '#9ca3af',
            callback: (v) => isUtilPct ? v.toFixed(0)+'%' : v.toLocaleString(),
          },
        },
      },
    },
  });
}

// ── Merchant drill-in modal ────────────────────────────────────────────────
function openSiteOccMerchant(siteName, userId) {
  const d = _siteOccData;
  const s = d?.sites?.[siteName];
  if (!s) return;
  const det = (s.detail || {})[userId];
  if (!det) return;

  let modal = document.getElementById('siteOccModal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'siteOccModal';
    modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.65);z-index:9999;display:flex;align-items:center;justify-content:center;padding:24px;';
    modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
    document.body.appendChild(modal);
  }
  const rows = det.rows || [];
  const typeCols = (d.type_tabs || []);
  modal.innerHTML = `
    <div style="background:var(--panel);border:1px solid var(--border);border-radius:6px;max-width:1100px;width:100%;max-height:88vh;overflow:auto;padding:18px 22px;">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px;">
        <div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:14px;font-weight:700;color:var(--text);">${(det.company||'').replace(/</g,'&lt;')}</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);margin-top:3px;">
            ${siteName.replace(/</g,'&lt;')} · UserId ${userId} · ${_bktBadge(det.bucket)}
          </div>
        </div>
        <button onclick="document.getElementById('siteOccModal').remove()"
                style="background:transparent;border:1px solid var(--border);color:var(--muted);padding:5px 12px;border-radius:3px;cursor:pointer;font-family:'IBM Plex Mono',monospace;font-size:10px;">close</button>
      </div>
      <div style="overflow-x:auto;">
        <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
          <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
            <th style="padding:6px 8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">MONTH</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;">IN UNITS</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;">OUT UNITS</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;">NET</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;color:var(--green);">VOL CU FT</th>
            ${typeCols.map(t => `<th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;color:var(--muted);">${t.toUpperCase()}</th>`).join('')}
          </tr></thead>
          <tbody>
          ${rows.map(r => `
            <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
              <td style="padding:5px 8px;color:var(--text);font-weight:500;">${r.month||''}</td>
              <td style="padding:5px 8px;text-align:right;color:var(--muted);">${Math.round(r['In Units']||0).toLocaleString()}</td>
              <td style="padding:5px 8px;text-align:right;color:var(--muted);">${Math.round(r['Out Units']||0).toLocaleString()}</td>
              <td style="padding:5px 8px;text-align:right;color:${(r['Net Units']||0)>=0?'var(--green)':'var(--red)'};font-weight:700;">${(r['Net Units']||0)>=0?'+':''}${Math.round(r['Net Units']||0).toLocaleString()}</td>
              <td style="padding:5px 8px;text-align:right;color:var(--text);font-weight:600;">${Math.round(r['Vol Cuft']||0).toLocaleString()}</td>
              ${typeCols.map(t => `<td style="padding:5px 8px;text-align:right;color:var(--muted);">${Math.round(r[t]||0).toLocaleString()}</td>`).join('')}
            </tr>
          `).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
}
