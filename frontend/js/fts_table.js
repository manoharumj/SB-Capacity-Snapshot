// ═══════════════════════════════════════════════════════════════════════════════
// STEPPED FORECAST TABLE — 26-Week Hierarchical Capacity Projection
// Network → Region → Site → Merchants
// Exit-aware: closing sites removed from denominator; displaced inventory
// redistributed equally to new (is_launch) sites opening in the same region.
// ═══════════════════════════════════════════════════════════════════════════════

let _ftsData     = null;
let _ftsExpanded = {};   // 'R:Northeast' | 'S:ABE-1 ...' → true/false

async function buildForecastTimeSeries() {
  const el = document.getElementById('ftsTableContainer');
  if (!el) return;
  if (_ftsData) { _renderFtsTable(); return; }

  el.innerHTML = '<div style="padding:28px;text-align:center;color:#5a5953;font-family:\'IBM Plex Mono\',monospace;font-size:12px;">Loading projection data…</div>';
  try {
    const r = await fetch('/api/forecast-ts');
    if (!r.ok) throw new Error('HTTP ' + r.status);
    _ftsData = await r.json();
  } catch(e) {
    el.innerHTML = '<div style="padding:16px;color:#ef4444;font-family:\'IBM Plex Mono\',monospace;font-size:11px;">Failed to load: ' + e.message + '</div>';
    return;
  }
  _renderFtsTable();
}

// ── Redistribution ────────────────────────────────────────────────────────────
// For each closing site: compute occupied cube at close_date (occupied_now + all
// pipeline/WRO deltas that land before the close week).  Distribute equally to
// new (is_launch) sites in the same region that open at or after close_date.
// Falls back to all network-level new sites if no regional match.
// Returns: { siteName → extraCube to inject at open week }
function _ftsComputeRedist(allSites, weeks) {
  const redistMap  = {};           // sn → extraCube
  const stHorizon  = weeks[12] || '';   // only ST exits (≤ week 13) get redistributed

  // All opening sites: [ { sn, sd } ]
  const openingSites = Object.entries(allSites)
    .filter(([, sd]) => sd.is_launch && sd.open_date)
    .map(([sn, sd]) => ({ sn, sd }));

  for (const [, sd] of Object.entries(allSites)) {
    if (!sd.close_date) continue;
    if (stHorizon && sd.close_date > stHorizon) continue;  // MT exit — leave in projection as-is

    // Compute cumulative occupied cube at the moment the site closes
    const deltaMap = {};
    for (const d of (sd.deltas || [])) deltaMap[d.w] = d;
    let cum = sd.occupied_now || 0;
    for (const w of weeks) {
      if (w >= sd.close_date) break;
      const d = deltaMap[w] || {};
      cum += (d.pipeline || 0) + (d.wro || 0);
    }
    if (cum <= 0) continue;  // nothing to redistribute

    // Find same-region opening sites that open on or after close_date
    const sameReg = openingSites.filter(
      ({ sd: os }) => os.region === sd.region && os.open_date >= sd.close_date
    );
    const recipients = sameReg.length > 0
      ? sameReg
      : openingSites.filter(({ sd: os }) => os.open_date >= sd.close_date);

    if (!recipients.length) continue;

    const perSite = cum / recipients.length;
    for (const { sn } of recipients) {
      redistMap[sn] = (redistMap[sn] || 0) + perSite;
    }
  }
  return redistMap;
}

// ── Per-site projection ───────────────────────────────────────────────────────
// extraCube: redistributed inventory injected at the first active week (open_date)
function _ftsProjSite(sd, weeks, extraCube) {
  const tc        = sd.total_cube || 0;
  const closeDate = sd.close_date || '';
  const openDate  = sd.open_date  || '';
  const deltaMap  = {};
  for (const d of (sd.deltas || [])) deltaMap[d.w] = d;
  let cum        = sd.occupied_now || 0;
  let extraAdded = false;
  return weeks.map(w => {
    if (openDate  && w <  openDate)  return null;
    if (closeDate && w >= closeDate) return null;
    const d = deltaMap[w] || {};
    cum += (d.pipeline || 0) + (d.wro || 0);
    if (!extraAdded && extraCube > 0) { cum += extraCube; extraAdded = true; }
    return tc > 0 ? Math.round(Math.min(cum / tc * 100, 200) * 10) / 10 : null;
  });
}

// ── Rollup projection with redistribution ────────────────────────────────────
// siteItems: [ { sn, sd } ]   redistMap: { sn → extraCube } (may be null)
function _ftsRollupProjR(siteItems, weeks, redistMap) {
  const num = new Array(weeks.length).fill(0);
  const den = new Array(weeks.length).fill(0);
  for (const { sn, sd } of siteItems) {
    if (!sd.total_cube) continue;
    const closeDate  = sd.close_date || '';
    const openDate   = sd.open_date  || '';
    const deltaMap   = {};
    for (const d of (sd.deltas || [])) deltaMap[d.w] = d;
    const extraCube  = (redistMap && redistMap[sn]) || 0;
    let cum        = sd.occupied_now || 0;
    let extraAdded = false;
    weeks.forEach((w, i) => {
      if (openDate  && w <  openDate)  return;
      if (closeDate && w >= closeDate) return;
      const d = deltaMap[w] || {};
      cum += (d.pipeline || 0) + (d.wro || 0);
      if (!extraAdded && extraCube > 0) { cum += extraCube; extraAdded = true; }
      num[i] += cum;
      den[i] += sd.total_cube;
    });
  }
  return num.map((n, i) => den[i] > 0 ? Math.round(n / den[i] * 1000) / 10 : null);
}

// Current weighted util% for a set of site objects (no redistribution — NOW is actual)
function _ftsCurrentPct(siteArr) {
  let num = 0, den = 0;
  for (const sd of siteArr) {
    if (!sd.total_cube) continue;
    // Include ALL sites that have capacity now — future close_dates don't affect TODAY
    num += sd.occupied_now || 0;
    den += sd.total_cube;
  }
  return den > 0 ? Math.round(num / den * 1000) / 10 : null;
}

// ── Cell helpers ──────────────────────────────────────────────────────────────
function _ftsPctCell(pct, isNow) {
  if (pct === null || pct === undefined)
    return `<td style="text-align:center;color:#333;font-size:9px;padding:3px 4px;${isNow ? 'border-right:2px solid #2a2a27;background:rgba(255,255,255,.02);' : 'border-right:1px solid #1a1a18;'}">—</td>`;
  const col = pct >= 85 ? '#ef4444' : pct >= 75 ? '#f59e0b' : pct >= 60 ? '#10b981' : '#3b82f6';
  const bg  = pct >= 85 ? 'rgba(239,68,68,.13)' : pct >= 75 ? 'rgba(245,158,11,.12)' : pct >= 60 ? 'rgba(16,185,129,.08)' : 'rgba(59,130,246,.1)';
  const extraStyle = isNow ? 'border-right:2px solid #2a2a27;font-weight:700;' : 'border-right:1px solid #1a1a18;';
  return `<td style="padding:3px 4px;text-align:center;font-family:'IBM Plex Mono',monospace;font-size:10px;color:${col};background:${bg};${extraStyle}white-space:nowrap;">${pct}%</td>`;
}

function _ftsStatusLabel(pct) {
  if (pct === null || pct === undefined) return '';
  if (pct >= 85) return '<span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(239,68,68,.15);color:#ef4444;font-family:\'IBM Plex Mono\',monospace;margin-left:5px;">AT RISK</span>';
  if (pct >= 75) return '<span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(245,158,11,.12);color:#f59e0b;font-family:\'IBM Plex Mono\',monospace;margin-left:5px;">WATCH</span>';
  if (pct < 60)  return '<span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(59,130,246,.1);color:#3b82f6;font-family:\'IBM Plex Mono\',monospace;margin-left:5px;">NEEDS FILL</span>';
  return '';
}

function _fmtCuFt(c) {
  if (!c) return '';
  if (c >= 1000000) return (c / 1000000).toFixed(1) + 'M';
  if (c >= 1000)    return Math.round(c / 1000) + 'k';
  return Math.round(c).toString();
}

function _ftsToggle(key) {
  _ftsExpanded[key] = !_ftsExpanded[key];
  _renderFtsTable();
}

function _ftsClearRegionFilter() {
  if (typeof _planRegion !== 'undefined') _planRegion = '';
  const sel = document.querySelector('.plan-region-select');
  if (sel) sel.value = '';
  if (typeof _renderPlanningPanel === 'function') {
    _renderPlanningPanel(document.getElementById('planningPanel'));
  } else {
    _renderFtsTable();
  }
}

function _ftsBindClicks(el) {
  if (el._ftsBound) return;
  el._ftsBound = true;
  el.addEventListener('click', e => {
    if (e.target.closest('[data-fts-clear]')) { _ftsClearRegionFilter(); return; }
    const row = e.target.closest('[data-ftskey]');
    if (row) _ftsToggle(row.dataset.ftskey);
  });
}

// ── Main render ───────────────────────────────────────────────────────────────
function _renderFtsTable() {
  const el = document.getElementById('ftsTableContainer');
  if (!el || !_ftsData) return;

  const regFilter = (typeof _planRegion !== 'undefined') ? _planRegion : '';
  const weeks     = _ftsData.weeks || [];
  const allSites  = _ftsData.sites || {};

  // Week date headers
  const wkHdrs = weeks.map(w => {
    const d = new Date(w + 'T12:00:00');
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  });

  // Compute redistribution map once (network-wide)
  const redistMap = _ftsComputeRedist(allSites, weeks);

  // Group sites by region (apply filter)
  const regions = {};
  for (const [sn, sd] of Object.entries(allSites)) {
    const reg = sd.region || 'Unknown';
    if (regFilter && reg !== regFilter) continue;
    if (!regions[reg]) regions[reg] = [];
    regions[reg].push({ sn, sd });
  }

  if (regFilter) _ftsExpanded['R:' + regFilter] = true;

  // Network rollup — all sites as {sn, sd} pairs
  const stHorizon = weeks[12] || '';   // ST horizon boundary for exit logic

  const allItems  = Object.entries(allSites).map(([sn, sd]) => ({ sn, sd }));
  const netNow    = _ftsCurrentPct(Object.values(allSites));
  const netProj   = _ftsRollupProjR(allItems, weeks, redistMap);

  // Region rollups
  const regNow  = {};
  const regProj = {};
  for (const [reg, sites] of Object.entries(regions)) {
    regNow[reg]  = _ftsCurrentPct(sites.map(s => s.sd));
    regProj[reg] = _ftsRollupProjR(sites, weeks, redistMap);
  }

  // Total displaced and total redistributed (for footnote)
  const totalRedist = Object.values(redistMap).reduce((s, v) => s + v, 0);

  const STICKY      = 'position:sticky;left:0;z-index:1;';
  const NOW_HDR_STY = 'padding:4px 5px;text-align:center;color:#6ab7ff;font-size:9px;min-width:54px;white-space:nowrap;border-right:2px solid #2a2a27;font-weight:700;';

  const filterBadge = regFilter
    ? `<span data-fts-clear="1" style="margin-left:10px;padding:2px 8px;background:rgba(59,130,246,.15);border:1px solid rgba(59,130,246,.3);border-radius:3px;font-size:10px;color:#6ab7ff;cursor:pointer;">Filtered: ${regFilter} ×</span>`
    : '';

  const redistNote = totalRedist > 0
    ? ` · <span style="color:#10b981;">exit inventory redistributed to new sites (${_fmtCuFt(totalRedist)} ft³)</span>`
    : '';

  let html = '<div style="overflow-x:auto;">'
    + `<div style="padding:6px 4px 4px;font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;letter-spacing:.4px;">EXIT-AWARE PROJECTION · ST exits removed from denominator · displaced inventory spread to launches${filterBadge}${redistNote}</div>`
    + '<table style="border-collapse:collapse;font-family:\'IBM Plex Mono\',monospace;width:100%;">'
    + '<thead><tr style="background:#0c0c0b;border-bottom:2px solid #2a2a27;">'
    + `<th style="${STICKY}background:#0c0c0b;padding:6px 12px;text-align:left;color:#5a5953;font-size:9px;text-transform:uppercase;letter-spacing:.5px;min-width:240px;font-weight:600;">Hierarchy</th>`
    + `<th style="${NOW_HDR_STY}">NOW</th>`
    + wkHdrs.map(h => `<th style="padding:4px 5px;text-align:center;color:#5a5953;font-size:9px;min-width:54px;white-space:nowrap;border-right:1px solid #1a1a18;">${h}</th>`).join('')
    + '</tr></thead><tbody>';

  // ── Network row ────────────────────────────────────────────────────────────
  html += `<tr style="background:#161614;border-bottom:2px solid #2a2a27;">
    <td style="${STICKY}background:#161614;padding:6px 12px;font-size:11px;font-weight:700;color:#e8e6e1;">⬡ NETWORK${regFilter ? ' <span style="font-size:9px;color:#5a5953;">(full)</span>' : ''}</td>
    ${_ftsPctCell(netNow, true)}
    ${netProj.map(p => _ftsPctCell(p, false)).join('')}
  </tr>`;

  // ── Region rows ────────────────────────────────────────────────────────────
  for (const [reg, sites] of Object.entries(regions).sort((a, b) => a[0].localeCompare(b[0]))) {
    const rKey    = 'R:' + reg;
    const rExp    = !!_ftsExpanded[rKey];
    const rArrow  = rExp ? '▼' : '▶';
    const rNowPct = regNow[reg];
    const rNoteBadge = (typeof window.getAdminNoteBadgeHtml === 'function')
      ? window.getAdminNoteBadgeHtml('region', reg) : '';

    html += `<tr data-ftskey="${rKey.replace(/"/g,'&quot;')}" style="background:#111110;border-bottom:1px solid #222220;cursor:pointer;">
      <td style="${STICKY}background:#111110;padding:5px 12px;font-size:10px;font-weight:600;color:#c8c6c1;">
        <span style="color:#5a5953;margin-right:6px;">${rArrow}</span>${reg}
        <span style="color:#5a5953;font-size:9px;margin-left:6px;">(${sites.length})</span>
        ${rNoteBadge}
      </td>
      ${_ftsPctCell(rNowPct, true)}
      ${regProj[reg].map(p => _ftsPctCell(p, false)).join('')}
    </tr>`;

    if (!rExp) continue;

    // ── Site rows (sorted by current util desc, exits last) ──────────────────
    const sorted = [...sites].sort((a, b) => {
      const aExit = a.sd.close_date ? 1 : 0;
      const bExit = b.sd.close_date ? 1 : 0;
      if (aExit !== bExit) return aExit - bExit;
      return (b.sd.occupied_now_pct || 0) - (a.sd.occupied_now_pct || 0);
    });

    for (const { sn, sd } of sorted) {
      const extraCube  = redistMap[sn] || 0;
      const proj       = _ftsProjSite(sd, weeks, extraCube);
      const nowPct     = sd.close_date ? null : (sd.occupied_now_pct ?? null);
      const sKey       = 'S:' + sn;
      const sExp       = !!_ftsExpanded[sKey];
      const sArrow     = sExp ? '▼' : '▶';

      const exitTag    = sd.close_date
        ? ` <span style="font-size:8px;padding:1px 4px;border-radius:2px;background:rgba(245,158,11,.12);color:#f59e0b;">EXIT ${sd.close_date.substring(0, 7)}</span>`
        : '';
      const launchTag  = sd.is_launch
        ? ` <span style="font-size:8px;padding:1px 4px;border-radius:2px;background:rgba(16,185,129,.12);color:#10b981;">LAUNCH ${sd.open_date.substring(0, 7)}</span>`
        : '';
      const redistTag  = extraCube > 0
        ? ` <span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(16,185,129,.08);color:#3a7a5a;" title="Absorbed ${_fmtCuFt(extraCube)} ft³ displaced from exiting sites">+${_fmtCuFt(extraCube)} absorbed</span>`
        : '';
      const capTag     = sd.total_cube
        ? `<span style="font-size:8px;color:#2a2a27;margin-left:6px;">${_fmtCuFt(sd.total_cube)} ft³</span>`
        : '';
      const statusBadge = _ftsStatusLabel(nowPct);

      const siteToken  = sn.split(' ')[0].toUpperCase();
      const sNoteBadge = (typeof window.getAdminNoteBadgeHtml === 'function')
        ? window.getAdminNoteBadgeHtml('site', sn) || window.getAdminNoteBadgeHtml('site', siteToken) : '';

      const hasMerch  = (sd.deltas || []).some(d => (d.merchants || []).some(m => (m.cube || 0) > 0 || (m.pes || 0) > 0));
      const toggleEl  = hasMerch
        ? `<span style="color:#5a5953;margin-right:5px;">${sArrow}</span>`
        : '<span style="display:inline-block;width:14px;"></span>';
      const isStExit  = sd.close_date && (!stHorizon || sd.close_date <= stHorizon);
      const exitDim   = isStExit ? 'opacity:0.6;' : '';

      html += `<tr ${hasMerch ? `data-ftskey="${sKey.replace(/"/g,'&quot;')}"` : ''} style="background:#0d0d0c;border-bottom:1px solid #1e1e1c;${hasMerch ? 'cursor:pointer;' : ''}${exitDim}">
        <td style="${STICKY}background:#0d0d0c;padding:4px 12px 4px 26px;font-size:10px;">
          ${toggleEl}<span style="font-weight:600;color:#c8c6c1;">${sn.replace(/</g,'&lt;')}</span>${exitTag}${launchTag}${redistTag}${capTag}${statusBadge}${sNoteBadge}
        </td>
        ${_ftsPctCell(nowPct, true)}
        ${proj.map(p => _ftsPctCell(p, false)).join('')}
      </tr>`;

      if (!sExp || !hasMerch) continue;

      // ── Merchant sub-rows ────────────────────────────────────────────────
      const mData   = {};   // company → { cubes[], overdue, estimate, stage }
      const dMap    = {};
      for (const d of (sd.deltas || [])) dMap[d.w] = d;
      for (const [wi, w] of weeks.entries()) {
        for (const m of (dMap[w]?.merchants || [])) {
          const cu = m.cube || 0;
          const pe = m.pes  || 0;
          if (cu <= 0 && pe <= 0) continue;
          const displayCube = cu > 0 ? Math.round(cu) : Math.round(pe * 60);
          if (!mData[m.company]) mData[m.company] = { cubes: new Array(weeks.length).fill(null), overdue: false, estimate: false, stage: '' };
          mData[m.company].cubes[wi] = displayCube;
          if (m.overdue)  mData[m.company].overdue  = true;
          if (m.cube_est) mData[m.company].estimate = true;
          if (m.stage)    mData[m.company].stage     = m.stage;
        }
      }

      for (const [company, info] of Object.entries(mData)) {
        const safeCo = company.replace(/</g, '&lt;').replace(/>/g, '&gt;');
        const { cubes, overdue, estimate, stage } = info;
        const nameCol  = overdue ? '#4a4844' : '#6a6860';
        const stageTag = overdue
          ? '<span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(239,68,68,.12);color:#ef4444;margin-left:4px;">OVERDUE</span>'
          : estimate
          ? '<span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(16,185,129,.08);color:#3a7a5a;margin-left:4px;">~PE EST</span>'
          : stage
          ? `<span style="font-size:7px;padding:1px 4px;border-radius:2px;background:rgba(255,255,255,.05);color:#5a5953;margin-left:4px;">${stage.replace(/</g,'&lt;').substring(0,14).toUpperCase()}</span>`
          : '';
        html += `<tr style="background:#0a0a09;border-bottom:1px solid #181816;${overdue ? 'opacity:0.55;' : ''}">
          <td style="${STICKY}background:#0a0a09;padding:3px 12px 3px 42px;font-size:9px;color:${nameCol};">
            📦 ${safeCo}${stageTag}
          </td>
          <td style="border-right:2px solid #2a2a27;background:#0a0a09;"></td>
          ${cubes.map(cu => {
            if (cu === null || cu === undefined) return '<td style="border-right:1px solid #1a1a18;"></td>';
            const v = cu >= 1000 ? (cu / 1000).toFixed(1) + 'k' : cu;
            const col = overdue ? '#3a3830' : '#6ab7ff';
            return `<td style="padding:3px 4px;text-align:center;font-family:'IBM Plex Mono',monospace;font-size:9px;color:${col};border-right:1px solid #1a1a18;">${v}</td>`;
          }).join('')}
        </tr>`;
      }
    }
  }

  html += '</tbody></table></div>';
  el.innerHTML = html;
  _ftsBindClicks(el);
}
