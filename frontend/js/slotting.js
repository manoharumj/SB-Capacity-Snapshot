/**
 * slotting.js
 * ───────────
 * Merchant Slotting Decision Engine UI.
 * Accessible from Tools → Slot Merchant.
 *
 * Flow:
 *   1. User types company name → auto-prefill from merchant_dim + pipeline data
 *   2. User adjusts cube/SKU inputs + capability flags + go-live date + preferred region
 *   3. POST /api/slot-merchant → ranked site table with scores + disqualification reasons
 *   4. Preferred-region sites are sorted to the top within qualified results (client-side)
 */

let _slottingOpen = false;

// All top-level section containers that should hide when a full-page overlay is open
const _MAIN_SECTIONS = [
  '#sectionOverview', '#sectionActivity', '#sectionForecast', '#sectionPipeline',
  '#sectionNetwork', '#sectionContract', '#sectionAlerts', '#sectionConsolidation',
  '#networkNarrative', 'footer',
];

function openSlottingPage() {
  // Scroll to top BEFORE hiding content — prevents sticky shell from jumping
  window.scrollTo({ top: 0, behavior: 'instant' });
  // Remove scrolled state so header is fully expanded
  document.getElementById('stickyShell')?.classList.remove('scrolled');

  _slottingOpen = true;
  document.getElementById('slottingPage').style.display = 'block';
  _MAIN_SECTIONS.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => { el.style.display = 'none'; });
  });
  _populateCompanyList();
  _populateRegionList();
  // Eager-load pipeline so the autocomplete picks up unassigned prospects
  // (merchant_dim alone misses any merchant who hasn't onboarded yet).
  _getSlotPipeline().then(_populateCompanyList);
}

function closeSlottingPage() {
  _slottingOpen = false;
  document.getElementById('slottingPage').style.display = 'none';
  // Restore sections — tab visibility is controlled by switchTab state
  _MAIN_SECTIONS.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => { el.style.display = ''; });
  });
  // Re-apply active tab visibility so only the right sections show
  if (typeof switchTab === 'function' && typeof _activeTab !== 'undefined') {
    const activeBtn = document.querySelector(`.tnav-btn[data-tab="${_activeTab}"]`);
    switchTab(_activeTab, activeBtn);
  }
}

function _populateCompanyList() {
  const dl = document.getElementById('slotCompanyList');
  if (!dl) return;
  // Union of onboarded merchants (merchant_dim) and pipeline prospects.
  // Pipeline-only prospects (e.g. SF Unassigned merchants like Ultrahuman)
  // have no UserId yet, so they don't appear in merchant_dim — but they're
  // exactly the merchants slotting is most useful for.
  const dimNames  = (window.MERCHANT_DIM || []).map(m => m.CompanyName).filter(Boolean);
  const pipeNames = (_slotPipelineCache || []).map(p => p.CompanyName).filter(Boolean);
  const names = [...new Set([...dimNames, ...pipeNames])].sort();
  dl.innerHTML = names.map(n => `<option value="${escapeHtml(n)}">`).join('');
}

function _populateRegionList() {
  const sel = document.getElementById('slotRegion');
  if (!sel || sel.options.length > 1) return; // already populated
  const regions = [...new Set((window.ALL_SITES || [])
    .map(s => s.regionname).filter(Boolean))].sort();
  regions.forEach(r => {
    const opt = document.createElement('option');
    opt.value = r;
    opt.textContent = r;
    sel.appendChild(opt);
  });
}

// Classify a merchant's cube/SKU ratio into a storage-mode hint.
// Bin-dense profiles (e.g. cosmetics, supplements) → low cu ft/SKU.
// Pallet-dominant profiles (e.g. beverages, bulk goods) → high cu ft/SKU.
// The current slotting math assumes ~3 SKUs/loc (site default), which is
// fine for bin-density profiles but understates location demand for shelf
// or pallet-heavy merchants. Surfacing this lets the planner sanity-check.
function _densityProfile(cube, skus) {
  if (!cube || !skus) return null;
  const ratio = cube / skus;
  let label, color, hint;
  if (ratio < 1)      { label = 'bin-dense';        color = '#4ade80'; hint = ''; }
  else if (ratio < 5) { label = 'typical bin';       color = '#4ade80'; hint = ''; }
  else if (ratio < 20){ label = 'shelf / half-pallet'; color = '#f59e0b'; hint = ''; }
  else if (ratio < 50){ label = 'pallet-dominant';   color = '#f59e0b'; hint = ' · loc estimate may understate'; }
  else                { label = 'bulk pallet';       color = '#f87171'; hint = ' · loc estimate likely understates 3-5x'; }
  return { ratio, label, color, hint };
}

let _slotPipelineCache = null;
async function _getSlotPipeline() {
  if (_slotPipelineCache) return _slotPipelineCache;
  try {
    const j = await fetch('/api/merchant-pipeline').then(r => r.json());
    _slotPipelineCache = j.data || [];
  } catch { _slotPipelineCache = []; }
  return _slotPipelineCache;
}

async function slottingLookupMerchant() {
  const name = (document.getElementById('slotCompanyName').value || '').trim();
  const status = document.getElementById('slotLookupStatus');
  if (!name) return;

  // Find in merchant_dim
  const m = (window.MERCHANT_DIM || []).find(
    r => (r.CompanyName || '').toLowerCase() === name.toLowerCase()
  );

  // Find latest pipeline row for this merchant
  const pipeline = await _getSlotPipeline();
  let pipelineRows = pipeline.filter(
    p => m && p.UserId && String(p.UserId) === String(m.UserId)
  );
  // Fallback: match by CompanyName for pipeline-only prospects (no merchant_dim row).
  // Catches SF Unassigned merchants like Ultrahuman who haven't been onboarded yet.
  if (pipelineRows.length === 0) {
    pipelineRows = pipeline.filter(
      p => (p.CompanyName || '').toLowerCase() === name.toLowerCase()
    );
  }
  // Pick the row with the highest EstimatedCube as the representative profile
  const p = pipelineRows.sort((a, b) => (b.EstimatedCube || 0) - (a.EstimatedCube || 0))[0];

  if (!m && !p) {
    status.textContent = 'Not found — enter values manually.';
    status.style.color = '#f59e0b';
    return;
  }

  if (p) {
    const cube = parseFloat(p.EstimatedCube) || 0;
    const pes  = parseFloat(p.PEs) || 0;
    if (cube > 0)  document.getElementById('slotCube').value  = Math.round(cube);
    else if (pes > 0) document.getElementById('slotPEs').value = Math.round(pes);
    if (p.SKUs)    document.getElementById('slotSKUs').value   = Math.round(p.SKUs);
    document.getElementById('slotHazmat').checked     = Boolean(+p.needs_hazmat);
    document.getElementById('slotTempControl').checked= Boolean(+p.needs_tempControl);
    document.getElementById('slotGFSI').checked       = Boolean(+p.needs_gfsi);
    document.getElementById('slotDG').checked         = Boolean(+p.needs_DG);
    document.getElementById('slotB2B').checked        = Boolean(+p.is_B2B);
    const arrival = (p.expected_arrival || '').slice(0, 10);
    if (arrival) document.getElementById('slotGoLive').value = arrival;
  }

  // Density profile — cube/SKU ratio hints at storage mode (bin vs pallet)
  const cubeVal = parseFloat(document.getElementById('slotCube').value) || 0;
  const skuVal  = parseInt(document.getElementById('slotSKUs').value)   || 0;
  const dp = _densityProfile(cubeVal, skuVal);
  const dpText = dp
    ? ` · <span style="color:${dp.color};">${dp.ratio.toFixed(1)} cu ft/SKU · ${dp.label}${dp.hint}</span>`
    : '';

  const baseMsg = m
    ? `Found: ${m.CompanyName}${p ? ' · prefilled from pipeline' : ' · no pipeline data — enter manually'}`
    : `Pipeline data found (no dim record) · prefilled`;
  status.innerHTML = baseMsg + dpText;
  status.style.color = '#4ade80';
}

async function runSlotting() {
  const cube   = parseFloat(document.getElementById('slotCube').value)  || 0;
  const pes    = parseFloat(document.getElementById('slotPEs').value)   || 0;
  const skus   = parseInt(document.getElementById('slotSKUs').value)    || 0;
  const golive = document.getElementById('slotGoLive').value || '';
  const preferred_region = document.getElementById('slotRegion').value || '';
  const requested_cube = cube > 0 ? cube : pes * 60;

  if (requested_cube <= 0) {
    document.getElementById('slotResults').innerHTML =
      '<p style="color:#f59e0b;padding:16px;font-family:IBM Plex Mono,monospace;font-size:12px;">Enter cube demand (cu ft) or PEs to run slotting.</p>';
    return;
  }

  const btn = document.getElementById('slotRunBtn');
  btn.disabled = true;
  btn.textContent = 'Scoring…';
  document.getElementById('slotResults').innerHTML =
    '<p style="color:#8a8880;padding:16px;font-family:IBM Plex Mono,monospace;font-size:12px;">Scoring all sites…</p>';

  try {
    const resp = await fetch('/api/slot-merchant', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        requested_cube,
        sku_count:          skus,
        needs_hazmat:       document.getElementById('slotHazmat').checked,
        needs_temp_control: document.getElementById('slotTempControl').checked,
        needs_gfsi:         document.getElementById('slotGFSI').checked,
        needs_dg:           document.getElementById('slotDG').checked,
        is_b2b:             document.getElementById('slotB2B').checked,
        golive_date:        golive,
      }),
    });
    if (!resp.ok) throw new Error(`API ${resp.status}: ${await resp.text()}`);
    const data = await resp.json();
    _renderResults(data, preferred_region);
  } catch (err) {
    document.getElementById('slotResults').innerHTML =
      `<p style="color:#f87171;padding:16px;font-family:IBM Plex Mono,monospace;font-size:12px;">Error: ${escapeHtml(err.message)}</p>`;
  } finally {
    btn.disabled = false;
    btn.textContent = 'Find Best Sites';
  }
}

function _renderResults(data, preferred_region) {
  const results      = data.results || [];
  let qualified      = results.filter(r => !r.disqualified);
  const disqualified = results.filter(r => r.disqualified);

  // Sort preferred region to top within qualified (preserve score order within each group)
  if (preferred_region) {
    const inRegion  = qualified.filter(r => r.region === preferred_region);
    const outRegion = qualified.filter(r => r.region !== preferred_region);
    qualified = [...inRegion, ...outRegion];
  }

  const fmt = v => v == null ? '—'
    : Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(1) + 'M'
    : Math.abs(v) >= 1e3 ? (v / 1e3).toFixed(0) + 'K'
    : Math.round(v).toString();

  const bar = (v, max = 100) => {
    const pct   = Math.min(100, Math.max(0, (v / max) * 100));
    const color = pct >= 60 ? '#4ade80' : pct >= 30 ? '#f59e0b' : '#f87171';
    return `<div style="display:flex;align-items:center;gap:6px;">
      <div style="width:64px;height:5px;background:#2a2a27;border-radius:3px;overflow:hidden;">
        <div style="width:${pct}%;height:100%;background:${color};border-radius:3px;"></div>
      </div>
      <span style="font-size:11px;color:${color};font-weight:600;min-width:28px;">${v != null ? v.toFixed(0) : '—'}</span>
    </div>`;
  };

  const regionNote = preferred_region
    ? ` · preferred: <strong style="color:#6366f1;">${escapeHtml(preferred_region)}</strong>`
    : '';

  const dp = _densityProfile(data.requested_cube, data.sku_count);
  const dpBadge = dp
    ? ` · <span style="color:${dp.color};font-weight:600;">${dp.ratio.toFixed(1)} cu ft/SKU</span>
       <span style="color:${dp.color};">(${dp.label}${dp.hint})</span>`
    : '';

  let html = `<div style="font-family:IBM Plex Mono,monospace;font-size:11px;color:#8a8880;margin-bottom:12px;">
    <strong style="color:#e8e6e1;">${qualified.length}</strong> site${qualified.length !== 1 ? 's' : ''} qualify ·
    <strong style="color:#8a8880;">${disqualified.length}</strong> disqualified ·
    Ask: <strong style="color:#e8e6e1;">${fmt(data.requested_cube)} cu ft</strong>
    ${data.sku_count ? `· <strong style="color:#e8e6e1;">${data.sku_count} SKUs</strong>` : ''}
    ${dpBadge}
    ${data.golive_date ? `· Go-live: <strong style="color:#e8e6e1;">${data.golive_date}</strong>` : ''}
    ${regionNote}
    <span style="color:#555;margin-left:8px;">source: ${data.data_source || '?'}</span>
  </div>`;

  if (qualified.length) {
    const prefHeader = preferred_region
      ? `<th style="padding:7px 8px;">Match</th>` : '';

    html += `<div style="overflow-x:auto;">
    <table style="width:100%;border-collapse:collapse;font-family:IBM Plex Mono,monospace;font-size:11px;min-width:900px;">
      <thead>
        <tr style="border-bottom:2px solid #333;color:#8a8880;text-align:left;">
          <th style="padding:7px 8px;">#</th>
          <th style="padding:7px 8px;">Site</th>
          <th style="padding:7px 8px;">Region</th>
          ${prefHeader}
          <th style="padding:7px 8px;text-align:center;">Score</th>
          <th style="padding:7px 8px;text-align:center;">Cube</th>
          <th style="padding:7px 8px;text-align:center;">Fill</th>
          <th style="padding:7px 8px;text-align:center;">Trajectory</th>
          <th style="padding:7px 8px;text-align:right;">Cube Headroom</th>
          <th style="padding:7px 8px;text-align:right;">Reach Headroom</th>
          <th style="padding:7px 8px;text-align:right;">Now → Proj</th>
          <th style="padding:7px 8px;">Warnings</th>
        </tr>
      </thead>
      <tbody>`;

    // Track rank separately from index so TOP badge follows score within each region group
    let overallRank = 0;
    let prefTopDone = false;
    let anyTopDone  = false;

    qualified.forEach((r, i) => {
      overallRank = i + 1;
      const isPreferred = preferred_region && r.region === preferred_region;
      const isTop = preferred_region
        ? (isPreferred && !prefTopDone)   // TOP = best in preferred region
        : (!anyTopDone);                  // TOP = overall best

      if (isPreferred && !prefTopDone) prefTopDone = true;
      if (!anyTopDone) anyTopDone = true;

      const bg = isTop
        ? 'background:#1a2218;'
        : i % 2 === 0 ? 'background:#191917;' : '';

      const rank = isTop
        ? `<span style="background:${isPreferred ? '#6366f1' : '#4ade80'};color:#fff;border-radius:3px;padding:1px 6px;font-size:10px;font-weight:700;margin-right:5px;">TOP</span>`
        : `<span style="color:#555;">${overallRank}</span>`;

      // Closing-site warning: look up close date from ALL_SITES (qualified sites pass the
      // 12-month hard knock-out, but may still be closing in 12–24 months — show as warning)
      const _siteInfo = (window.ALL_SITES || []).find(s => s.SiteName === r.site);
      const _cdate    = _siteInfo?.CloseOrContractEndDate;
      let closingWarn = '';
      if (_cdate && String(_cdate) !== 'None' && String(_cdate) !== 'null' && String(_cdate) !== '') {
        const _cd  = String(_cdate).split('T')[0];
        const _dtc = Math.round((new Date(_cd) - new Date()) / 86400000);
        if (_dtc < 730) { // within 2 years
          closingWarn = `<span style="color:#fca5a5;display:block;font-weight:700;">🔴 Site closes ${_cd} (${_dtc}d) — consider contract runway</span>`;
        }
      }
      const warns = closingWarn + (r.warnings && r.warnings.length
        ? r.warnings.map(w => {
            if (w.startsWith('[Admin override]')) {
              return `<span style="color:#fb923c;display:block;">⚡ ${escapeHtml(w)}</span>`;
            } else if (w.startsWith('[Note]')) {
              return `<span style="color:#60a5fa;display:block;">📋 ${escapeHtml(w.replace(/^\[Note\]\s*/, ''))}</span>`;
            }
            return `<span style="color:#f59e0b;display:block;">⚠ ${escapeHtml(w)}</span>`;
          }).join('')
        : (closingWarn ? '' : '<span style="color:#4ade80;">✓ Clear</span>'));

      const projColor = r.projected_util_pct > 85 ? '#f87171' : r.projected_util_pct > 70 ? '#f59e0b' : '#4ade80';

      const prefCell = preferred_region
        ? `<td style="padding:8px;text-align:center;">${isPreferred
            ? '<span style="color:#6366f1;font-weight:700;">★ Preferred</span>'
            : '<span style="color:#333;">—</span>'}</td>`
        : '';

      html += `<tr style="${bg}border-bottom:1px solid #222;">
        <td style="padding:8px;">${rank}</td>
        <td style="padding:8px;color:#e8e6e1;font-weight:600;">${escapeHtml(r.site)}</td>
        <td style="padding:8px;color:${isPreferred ? '#6366f1' : '#8a8880'};">${escapeHtml(r.region || '—')}</td>
        ${prefCell}
        <td style="padding:8px;text-align:center;">${bar(r.score)}</td>
        <td style="padding:8px;text-align:center;">${bar(r.cube_score)}</td>
        <td style="padding:8px;text-align:center;">${bar(r.fill_score)}</td>
        <td style="padding:8px;text-align:center;">${bar(r.trajectory_score)}</td>
        <td style="padding:8px;text-align:right;color:#e8e6e1;">${fmt(r.cube_headroom)} cu ft</td>
        <td style="padding:8px;text-align:right;color:#e8e6e1;">${fmt(r.reachable_headroom)} locs</td>
        <td style="padding:8px;text-align:right;white-space:nowrap;">
          <span style="color:#8a8880;">${r.current_util_pct != null ? r.current_util_pct.toFixed(1) : '—'}%</span>
          <span style="color:#555;"> → </span>
          <span style="color:${projColor};">${r.projected_util_pct != null ? r.projected_util_pct.toFixed(1) : '—'}%</span>
        </td>
        <td style="padding:8px;line-height:1.6;">${warns}</td>
      </tr>`;
    });
    html += `</tbody></table></div>`;
  } else {
    html += `<div style="padding:20px;font-family:IBM Plex Mono,monospace;font-size:12px;color:#f87171;">
      No sites qualify with these requirements. Check capability flags or reduce the cube ask.
    </div>`;
  }

  if (disqualified.length) {
    html += `<details style="margin-top:20px;">
      <summary style="font-family:IBM Plex Mono,monospace;font-size:11px;color:#555;cursor:pointer;user-select:none;">
        ▸ ${disqualified.length} disqualified site${disqualified.length !== 1 ? 's' : ''}
      </summary>
      <table style="width:100%;border-collapse:collapse;font-family:IBM Plex Mono,monospace;font-size:11px;margin-top:8px;opacity:0.65;">
        <thead><tr style="border-bottom:1px solid #2a2a27;color:#666;">
          <th style="text-align:left;padding:5px 8px;">Site</th>
          <th style="text-align:left;padding:5px 8px;">Region</th>
          <th style="text-align:left;padding:5px 8px;">Reason</th>
        </tr></thead>
        <tbody>`;
    disqualified.forEach(r => {
      const noteWarns = (r.warnings || []).filter(w => w.startsWith('[Note]'));
      const notesHtml = noteWarns.length
        ? noteWarns.map(w => `<span style="color:#60a5fa;display:block;margin-top:2px;">📋 ${escapeHtml(w.replace(/^\[Note\]\s*/, ''))}</span>`).join('')
        : '';
      html += `<tr style="border-bottom:1px solid #1a1a18;">
        <td style="padding:5px 8px;color:#8a8880;">${escapeHtml(r.site)}</td>
        <td style="padding:5px 8px;color:#555;">${escapeHtml(r.region || '—')}</td>
        <td style="padding:5px 8px;color:#f87171;">${escapeHtml(r.reason || '—')}${notesHtml}</td>
      </tr>`;
    });
    html += `</tbody></table></details>`;
  }

  document.getElementById('slotResults').innerHTML = html;
}

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
