// ═══════════════════════════════════════════════════════════════════════════════
// OCCUPANCY PIVOT — Region → Site → Top 15 Merchants
// Sourced from /api/gastank-pivot (data/gastank_v3.xlsx + universe capacity).
// Tools → Occupancy Pivot.
// ═══════════════════════════════════════════════════════════════════════════════

let _gpData          = null;
let _gpExpanded      = {};   // 'R:Northeast' | 'S:ABE-1 ...' → bool
let _gpMeasure       = 'occupancy_pct';   // 'occupancy_pct' | 'vol_cuft' | 'delta_pallette'
let _gpMerchantSort  = 'Now';             // which month to rank top-15 by
let _gpOpen          = false;

// Top-level container ids
const _GP_PANEL_ID   = 'gastankPivotPage';

// Reuse Slotting/SitePlan overlay pattern — hide main sections when open
const _GP_MAIN_SECTIONS = [
  '#sectionOverview', '#sectionActivity', '#sectionForecast', '#sectionPipeline',
  '#sectionNetwork', '#sectionContract', '#sectionAlerts', '#sectionConsolidation',
  '#networkNarrative', 'footer',
];

async function openGastankPivot() {
  window.scrollTo({ top: 0, behavior: 'instant' });
  document.getElementById('stickyShell')?.classList.remove('scrolled');
  _gpOpen = true;
  _ensureGpContainer();
  document.getElementById(_GP_PANEL_ID).style.display = 'block';
  _GP_MAIN_SECTIONS.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => { el.style.display = 'none'; });
  });
  await _gpLoad();
}

function closeGastankPivot() {
  _gpOpen = false;
  const p = document.getElementById(_GP_PANEL_ID);
  if (p) p.style.display = 'none';
  _GP_MAIN_SECTIONS.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => { el.style.display = ''; });
  });
  if (typeof switchTab === 'function' && typeof _activeTab !== 'undefined') {
    const activeBtn = document.querySelector(`.tnav-btn[data-tab="${_activeTab}"]`);
    switchTab(_activeTab, activeBtn);
  }
}

function _ensureGpContainer() {
  if (document.getElementById(_GP_PANEL_ID)) return;
  const wrapper = document.createElement('div');
  wrapper.id = _GP_PANEL_ID;
  wrapper.style.cssText = 'display:none;padding:20px 32px 80px;max-width:none;';
  wrapper.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px;">
      <div>
        <h2 style="margin:0 0 4px;font-family:'IBM Plex Mono',monospace;font-size:14px;font-weight:600;color:#e8e6e1;letter-spacing:0.04em;">
          OCCUPANCY PIVOT
        </h2>
        <div style="font-size:11px;color:#8a8880;font-family:'IBM Plex Mono',monospace;">
          Region → Site → Top 15 Merchants · monthly view · sourced from gastank_v3.xlsx
        </div>
      </div>
      <button onclick="closeGastankPivot()" style="background:none;border:1px solid #2a2a27;color:#8a8880;padding:6px 14px;font-family:'IBM Plex Mono',monospace;font-size:11px;cursor:pointer;border-radius:3px;">× Close</button>
    </div>
    <div id="gpControls" style="display:flex;gap:14px;align-items:center;flex-wrap:wrap;background:#1a1f1e;border:1px solid #2a2a27;border-radius:4px;padding:10px 14px;margin-bottom:14px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:#8a8880;">
      <span>Measure:</span>
      <label style="cursor:pointer;"><input type="radio" name="gpMeasure" value="occupancy_pct" checked onchange="setGpMeasure(this.value)"> Occupancy %</label>
      <label style="cursor:pointer;"><input type="radio" name="gpMeasure" value="vol_cuft" onchange="setGpMeasure(this.value)"> Vol Cuft</label>
      <label style="cursor:pointer;"><input type="radio" name="gpMeasure" value="delta_pallette" onchange="setGpMeasure(this.value)"> Δ Pallette</label>
      <span style="margin-left:20px;">Rank Top-15 by month:</span>
      <select id="gpRankMonth" onchange="setGpMerchantSort(this.value)" style="background:#0e1413;color:#e8e6e1;border:1px solid #2a2a27;padding:3px 8px;font-family:'IBM Plex Mono',monospace;font-size:11px;border-radius:3px;"></select>
      <span style="margin-left:auto;color:#555;">Status bands match Loc Cube Util%: ≥85 At Risk · ≥75 Watch · ≥60 On Track</span>
    </div>
    <div id="gpStatus" style="font-family:'IBM Plex Mono',monospace;font-size:11px;color:#8a8880;margin-bottom:8px;"></div>
    <div id="gpTable"></div>
  `;
  document.body.appendChild(wrapper);
}

async function _gpLoad() {
  const status = document.getElementById('gpStatus');
  const table  = document.getElementById('gpTable');
  status.textContent = 'Loading /api/gastank-pivot…';
  table.innerHTML = '';
  if (_gpData) { _gpRender(); status.textContent = ''; return; }
  try {
    const r = await fetch('/api/gastank-pivot');
    if (!r.ok) {
      const detail = await r.text();
      status.innerHTML = `<span style="color:#f87171;">Error ${r.status}: ${detail.slice(0, 250)}</span>`;
      return;
    }
    _gpData = await r.json();
    _gpPopulateMonthDropdown();
    _gpRender();
    status.textContent = `Loaded · ${_gpData.regions.length} regions · ${Object.keys(_gpData.sites).length} sites · horizon ${_gpData.horizon.length} months`;
  } catch (e) {
    status.innerHTML = `<span style="color:#f87171;">Fetch failed: ${e.message}</span>`;
  }
}

function _gpPopulateMonthDropdown() {
  const sel = document.getElementById('gpRankMonth');
  if (!sel || !_gpData) return;
  sel.innerHTML = _gpData.horizon
    .map(m => `<option value="${m}" ${m === _gpMerchantSort ? 'selected' : ''}>${m}</option>`)
    .join('');
}

function setGpMeasure(v)        { _gpMeasure = v; _gpRender(); }
function setGpMerchantSort(v)   { _gpMerchantSort = v; _gpRender(); }
function toggleGpRow(key)       { _gpExpanded[key] = !_gpExpanded[key]; _gpRender(); }

// ── Cell helpers ────────────────────────────────────────────────────────────

function _gpBandColor(band) {
  switch (band) {
    case 'at_risk':  return '#f87171';
    case 'watch':    return '#f59e0b';
    case 'on_track': return '#4ade80';
    case 'low':      return '#6b7280';
    default:         return '#444';
  }
}

function _gpFmtPct(v)    { return v == null ? '—' : `${v.toFixed(1)}%`; }
function _gpFmtCuft(v)   { return v == null ? '—' : Math.abs(v) >= 1e6 ? (v/1e6).toFixed(1)+'M' : Math.abs(v) >= 1e3 ? (v/1e3).toFixed(0)+'K' : Math.round(v); }
function _gpFmtDelta(v)  { if (v == null) return '—'; const s = v > 0 ? '+' : ''; return `${s}${v.toFixed(0)}`; }

function _gpCell(monthEntry, measure) {
  if (!monthEntry) return `<td style="padding:5px 8px;text-align:right;color:#444;">—</td>`;
  let val, display, color;
  if (measure === 'occupancy_pct') {
    val = monthEntry.occupancy_pct;
    display = _gpFmtPct(val);
    color = _gpBandColor(monthEntry.band);
  } else if (measure === 'vol_cuft') {
    val = monthEntry.vol_cuft;
    display = _gpFmtCuft(val);
    color = '#e8e6e1';
  } else if (measure === 'delta_pallette') {
    val = monthEntry.delta_pallette;
    display = _gpFmtDelta(val);
    color = val > 0 ? '#f59e0b' : val < 0 ? '#4ade80' : '#8a8880';
  }
  return `<td style="padding:5px 8px;text-align:right;color:${color};font-weight:600;">${display}</td>`;
}

// ── Render ──────────────────────────────────────────────────────────────────

function _gpRender() {
  if (!_gpData) return;
  const table  = document.getElementById('gpTable');
  const months = _gpData.horizon;

  const hdrCells = months.map(m =>
    `<th style="padding:7px 8px;text-align:right;font-weight:600;color:#8a8880;background:#1a1f1e;${m === _gpMerchantSort ? 'color:#c8a84b;' : ''}">${m}</th>`
  ).join('');

  let html = `<div style="overflow-x:auto;border:1px solid #2a2a27;border-radius:4px;">
    <table style="width:100%;border-collapse:collapse;font-family:'IBM Plex Mono',monospace;font-size:11px;min-width:1200px;">
      <thead><tr style="border-bottom:2px solid #2a2a27;">
        <th style="padding:7px 12px;text-align:left;font-weight:600;color:#8a8880;background:#1a1f1e;min-width:280px;">Region / Site / Merchant</th>
        ${hdrCells}
      </tr></thead>
      <tbody>`;

  // Network row
  const net = _gpData.network;
  html += `<tr style="background:#161a19;border-bottom:1px solid #2a2a27;">
    <td style="padding:7px 12px;color:#e8e6e1;font-weight:700;">NETWORK · ${_gpData.regions.length} regions</td>
    ${net.months.map(m => _gpCell(m, _gpMeasure)).join('')}
  </tr>`;

  // Region rows + sites + merchants
  for (const region of _gpData.regions) {
    const rKey  = 'R:' + region.name;
    const rExp  = !!_gpExpanded[rKey];
    html += `<tr style="border-bottom:1px solid #1f2423;cursor:pointer;background:#13181773;" onclick="toggleGpRow('${rKey.replace(/'/g, "\\'")}')">
      <td style="padding:6px 12px;color:#e8e6e1;font-weight:600;">
        <span style="color:#c8a84b;display:inline-block;width:14px;">${rExp ? '▼' : '▶'}</span>
        ${region.name} <span style="color:#8a8880;font-weight:400;">· ${region.site_count} sites</span>
      </td>
      ${region.months.map(m => _gpCell(m, _gpMeasure)).join('')}
    </tr>`;
    if (!rExp) continue;
    for (const siteName of region.sites) {
      const site = _gpData.sites[siteName];
      if (!site) continue;
      const sKey = 'S:' + siteName;
      const sExp = !!_gpExpanded[sKey];
      html += `<tr style="border-bottom:1px solid #1a1f1e;cursor:pointer;" onclick="toggleGpRow('${sKey.replace(/'/g, "\\'")}')">
        <td style="padding:5px 12px 5px 36px;color:#e8e6e1;">
          <span style="color:#8a8880;display:inline-block;width:14px;">${sExp ? '▼' : '▶'}</span>
          ${siteName}
        </td>
        ${site.months.map(m => _gpCell(m, _gpMeasure)).join('')}
      </tr>`;
      if (!sExp) continue;
      // Top 15 merchants for this site at the selected sort month
      const merchants = (site.top_merchants[_gpMerchantSort] || []);
      if (merchants.length === 0) {
        html += `<tr><td colspan="${months.length + 1}" style="padding:6px 64px;color:#666;font-style:italic;">no merchant rows for ${_gpMerchantSort}</td></tr>`;
        continue;
      }
      // Header strip
      html += `<tr style="background:#0a0d0c;">
        <td style="padding:4px 12px 4px 64px;color:#666;font-size:10px;letter-spacing:0.06em;">TOP 15 MERCHANTS · ranked by Vol Cuft @ ${_gpMerchantSort}</td>
        ${months.map(m => '<td></td>').join('')}
      </tr>`;
      merchants.forEach((mer, idx) => {
        const cells = months.map(month => {
          // Pull this merchant's row at each month from top_merchants[month] (best-effort)
          const list = site.top_merchants[month] || [];
          const hit = list.find(r => r.userid === mer.userid);
          if (!hit) {
            return `<td style="padding:4px 8px;text-align:right;color:#444;">—</td>`;
          }
          let val, display, color;
          if (_gpMeasure === 'occupancy_pct') {
            // For merchants, show their share of site % (not cap-relative occupancy)
            val = hit.share_pct;
            display = val == null ? '—' : `${val.toFixed(1)}%`;
            color = '#8ab4ee';
          } else if (_gpMeasure === 'vol_cuft') {
            val = hit.vol_cuft;
            display = _gpFmtCuft(val);
            color = '#e8e6e1';
          } else {
            val = hit.delta_pallette;
            display = _gpFmtDelta(val);
            color = val > 0 ? '#f59e0b' : val < 0 ? '#4ade80' : '#8a8880';
          }
          return `<td style="padding:4px 8px;text-align:right;color:${color};">${display}</td>`;
        }).join('');
        const bucketColor = mer.bucket === 'established' ? '#4ade80' :
                            mer.bucket === 'new_lite'    ? '#8ab4ee' :
                            mer.bucket === 'pipeline_only' ? '#c8a84b' : '#8a8880';
        html += `<tr style="border-bottom:1px dotted #1a1f1e;">
          <td style="padding:4px 12px 4px 64px;color:#aaa;font-size:10.5px;">
            <span style="color:#555;display:inline-block;width:20px;">#${idx + 1}</span>
            ${mer.company || '(no name)'} <span style="color:#555;">· ${mer.userid}</span>
            <span style="color:${bucketColor};margin-left:6px;font-size:9.5px;">${mer.bucket}</span>
          </td>
          ${cells}
        </tr>`;
      });
    }
  }

  html += `</tbody></table></div>`;
  html += `<div style="margin-top:12px;font-size:10.5px;color:#666;font-family:'IBM Plex Mono',monospace;">
    Occupancy % = Total cube capacity occupied ÷ Total cube capacity (matches Loc Cube Util %).
    'Now' is anchored to the live universe value; future months project growth from gastank_v3.
    Δ Pallette shows change vs Now in pallet-type locations (merchant-growth lens).
    Source built ${_gpData.generated_at?.slice(0, 19) || '—'} from gastank_v3.xlsx (mtime ${_gpData.source_mtime?.slice(0, 19) || '—'}).
  </div>`;

  table.innerHTML = html;
}
