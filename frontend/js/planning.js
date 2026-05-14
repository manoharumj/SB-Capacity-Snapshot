// planning.js — Leadership Capacity Review
// Lazy-fetches /api/planning when the Capacity Plan tab is first opened.

let _planData     = null;
let _planView     = 'st';   // 'st' | 'mt'
let _planFetching = false;
let _planRegion   = '';     // used by fts_table.js sync
let _planExpanded = {};     // RCA expand state — persists across ST/MT toggle
let _conflictsOpen = false; // routing conflicts expand state


// ── Site row merchant expand toggle ──────────────────────────────────────────
function _planToggleRow(el) {
  const id = el.dataset.rm;
  if (!id) return;
  const panel = document.getElementById(id);
  if (!panel) return;
  const open = panel.style.display !== 'none';
  panel.style.display = open ? 'none' : 'block';
  const caret = el.querySelector('.rm-caret');
  if (caret) caret.textContent = open ? '▼' : '▲';
}

// ── RCA toggle ────────────────────────────────────────────────────────────────
function _planToggle(id) {
  _planExpanded[id] = !_planExpanded[id];
  const el = document.getElementById(id);
  if (el) el.style.display = _planExpanded[id] ? 'block' : 'none';
  const caret = document.getElementById(id + '-caret');
  if (caret) caret.textContent = _planExpanded[id] ? '▲' : '▼';
}
function _rcaD(id) { return _planExpanded[id] ? 'block' : 'none'; }
function _rcaC(id) { return _planExpanded[id] ? '▲' : '▼'; }
function _safeId(s) { return (s||'').replace(/[^a-zA-Z0-9]/g,'_'); }

// ── Helpers ──────────────────────────────────────────────────────────────────
function _fmtDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso + 'T00:00:00');
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}
function _fmtCube(c) {
  if (!c && c !== 0) return '—';
  if (c >= 1000000) return (c / 1000000).toFixed(1) + 'M';
  if (c >= 1000) return (c / 1000).toFixed(1) + 'k';
  return Math.round(c).toLocaleString();
}
function _pctColor(p) {
  return p >= 85 ? 'var(--red)' : p >= 75 ? 'var(--amber)' : p >= 60 ? 'var(--green)' : 'var(--blue)';
}
function _pctBg(p) {
  return p >= 85 ? 'var(--red-bg)' : p >= 75 ? 'var(--amber-bg)' : p >= 60 ? 'var(--green-bg)' : 'var(--blue-bg)';
}
function _pctLabel(p) {
  return p >= 85 ? 'At Risk' : p >= 75 ? 'Watch' : p >= 60 ? 'On Track' : 'Needs Fill';
}
function _utilBar(pct) {
  const w = Math.min(pct || 0, 100);
  return `<div style="display:flex;align-items:center;gap:6px;">
    <div style="flex:1;height:4px;background:var(--panel);border-radius:2px;overflow:hidden;">
      <div style="width:${w}%;height:100%;background:${_pctColor(pct)};border-radius:2px;"></div>
    </div>
    <span style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:${_pctColor(pct)};min-width:36px;text-align:right;">${pct}%</span>
  </div>`;
}

// ── RCA sub-tables ────────────────────────────────────────────────────────────
function _rcaSiteTable(rows, projField) {
  if (!rows.length) return '<div style="padding:8px 12px;font-size:8px;color:var(--muted);">No data.</div>';
  return `<table style="width:100%;border-collapse:collapse;font-family:\'IBM Plex Mono\',monospace;font-size:10px;">
    <thead><tr style="border-bottom:1px solid var(--border);">
      <th style="padding:5px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">SITE</th>
      <th style="padding:5px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">REGION</th>
      <th style="padding:5px 8px;text-align:right;color:var(--muted);font-size:9px;font-weight:500;">NOW</th>
      <th style="padding:5px 8px;text-align:right;color:var(--muted);font-size:9px;font-weight:500;">PROJ</th>
      <th style="padding:5px 8px;text-align:right;color:var(--muted);font-size:9px;font-weight:500;">Δ</th>
      <th style="padding:5px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">STATUS</th>
    </tr></thead>
    <tbody>
    ${rows.map(r => {
      const proj = r[projField] ?? '—';
      const now  = r.current_pct ?? '—';
      const delta = (typeof proj === 'number' && typeof now === 'number') ? (proj - now).toFixed(1) : '—';
      const status = typeof proj === 'number' ? _pctLabel(proj) : '—';
      return `<tr style="border-bottom:1px solid rgba(255,255,255,0.04);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
        <td style="padding:4px 8px;color:var(--text);font-weight:500;">${r.sn.replace(/</g,'&lt;')}${r.is_closing ? ` <span style="color:var(--amber);font-size:8px;">EXIT</span>` : ''}</td>
        <td style="padding:4px 8px;color:var(--muted);">${r.region}</td>
        <td style="padding:4px 8px;text-align:right;color:${typeof now==='number'?_pctColor(now):'var(--muted)'};">${typeof now==='number'?now+'%':'—'}</td>
        <td style="padding:4px 8px;text-align:right;font-weight:500;color:${typeof proj==='number'?_pctColor(proj):'var(--muted)'};">${typeof proj==='number'?proj+'%':'—'}</td>
        <td style="padding:4px 8px;text-align:right;font-size:9px;color:${parseFloat(delta)>0?'var(--amber)':parseFloat(delta)<0?'var(--green)':'var(--muted)'};">${delta==='—'?'—':parseFloat(delta)>0?'+'+delta+'pp':delta+'pp'}</td>
        <td style="padding:4px 8px;font-size:9px;color:${typeof proj==='number'?_pctColor(proj):'var(--muted)'};">${status}</td>
      </tr>`;
    }).join('')}
    </tbody>
  </table>`;
}

function _rcaMerchantTable(entries) {
  if (!entries.length) return '<div style="padding:8px 12px;font-size:8px;color:var(--muted);">No merchants.</div>';
  return `<table style="width:100%;border-collapse:collapse;font-family:\'IBM Plex Mono\',monospace;font-size:10px;">
    <thead><tr style="border-bottom:1px solid var(--border);">
      <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">MERCHANT</th>
      <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">SITE</th>
      <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">REGION</th>
      <th style="padding:4px 8px;text-align:right;color:var(--muted);font-size:9px;font-weight:500;">CUBE</th>
      <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">WEEK</th>
    </tr></thead>
    <tbody>
    ${entries.sort((a,b) => (b.cube||0) - (a.cube||0)).slice(0, 30).map(m => `
      <tr style="border-bottom:1px solid rgba(255,255,255,0.04);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
        <td style="padding:3px 8px;color:var(--text);">${(m.company||'').replace(/</g,'&lt;')}</td>
        <td style="padding:3px 8px;color:var(--muted);font-size:9px;">${(m.site||'').replace(/</g,'&lt;')}</td>
        <td style="padding:3px 8px;color:var(--muted);font-size:9px;">${m.region||'—'}</td>
        <td style="padding:3px 8px;text-align:right;color:var(--blue);">${_fmtCube(m.cube)}</td>
        <td style="padding:3px 8px;color:var(--muted);font-size:9px;">${_fmtDate(m.week||m.w||m.arrival)}</td>
      </tr>`).join('')}
    </tbody>
  </table>`;
}

// ── Region focus modal ────────────────────────────────────────────────────────
function _openRegionModal(reg) {
  if (!_planData) return;
  const d    = _planData;
  const isMT = _planView === 'mt';
  const rv   = d.regions[reg];
  if (!rv) return;

  // Snap date labels (same logic as _renderPlanningPanel)
  const _weeks  = d.weeks || [];
  const _snapST = _weeks[12] ? new Date(_weeks[12]+'T00:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : 'Jun 28, 2026';
  const _snapMT = _weeks[25] ? new Date(_weeks[25]+'T00:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : 'Sep 27, 2026';

  const rNow  = rv.current_pct;
  const rW13  = rv.w13_pct;
  const rW26  = rv.w26_pct;
  const rPct  = isMT ? rW26 : rW13;
  const effCap = isMT ? rv.eff_cap_mt : rv.eff_cap_st;  // surviving capacity at horizon
  const displaced = isMT ? rv.displaced_cube_mt : rv.displaced_cube_st;

  // Split sites: active vs closing within this horizon
  const allRegEntries = Object.entries(d.sites)
    .filter(([, sp]) => (sp.region || 'Unknown') === reg);

  const closingInHorizon = new Set(
    allRegEntries
      .filter(([, sp]) => {
        if (!sp.is_closing || !sp.close_date) return false;
        if (isMT) return true;  // ST: close_date within ~13wk
        const closeMs = new Date(sp.close_date).getTime();
        const horizonMs = Date.now() + 13 * 7 * 86400000;
        return closeMs <= horizonMs;
      })
      .map(([sn]) => sn)
  );

  const activeSites  = allRegEntries.filter(([sn]) => !closingInHorizon.has(sn))
    .map(([sn, sp]) => ({ sn, sp }))
    .sort((a, b) => {
      const pa = isMT ? (b.sp.mt?.w26_pct || 0) : (b.sp.st?.w13_pct || 0);
      const pb = isMT ? (a.sp.mt?.w26_pct || 0) : (a.sp.st?.w13_pct || 0);
      return pa - pb;
    });
  const exitingSites = allRegEntries.filter(([sn]) => closingInHorizon.has(sn))
    .map(([sn, sp]) => ({ sn, sp }))
    .sort((a, b) => (a.sp.close_date || '').localeCompare(b.sp.close_date || ''));

  // Absorption math
  // headroom at surviving sites AFTER absorbing displaced = (1 - rPct/100) * effCap
  // headroom BEFORE exits (raw individual site headroom, ignoring displaced landing)
  const rawHeadroom = activeSites.reduce((sum, { sp }) => {
    const proj = isMT ? sp.mt?.w26_pct : sp.st?.w13_pct;
    return sum + (proj != null && sp.total_cube ? Math.round((1 - proj/100) * sp.total_cube) : 0);
  }, 0);
  const netAfterAbsorption = displaced > 0 ? rawHeadroom - displaced : null;
  // Net headroom after all inflows (pipeline + WRO + displaced) = (1 - rPct/100) * effCap
  const netPostAll = (rPct != null && effCap) ? Math.round((1 - rPct/100) * effCap) : null;

  // Launch-phase vs operational headroom split
  // projLaunches computed below — forward-ref safe because we use after declaration
  // launchPhaseHeadroom: capacity in new sites that haven't been operationally proven yet
  // operationalHeadroom: headroom in existing mature sites only

  // Pipeline
  let pipeCube = 0, pipeCount = 0;
  for (const { sp } of activeSites) {
    const h = isMT ? sp.mt : sp.st;
    for (const m of (h?.merchants || [])) {
      if (m.overdue) continue;
      const cu = (m.cube || 0) || Math.round((m.pes || 0) * 60);
      if (cu > 0) { pipeCube += cu; pipeCount++; }
    }
  }

  // Launch risk
  const cc = d.network?.capacity_changes || {};
  const projLaunches = (isMT ? (cc.opening_sites_mt || []) : (cc.opening_sites_st || []))
    .filter(l => l.region === reg && ['SFN', 'SIC'].includes(l.location_type || ''));
  const projNewCap      = projLaunches.reduce((s, l) => s + (l.cuft || 0), 0);
  const regTotalCube    = allRegEntries.reduce((s, [, sp]) => s + (sp.total_cube || 0), 0);
  const stressNum       = rPct != null && regTotalCube > 0 && projNewCap > 0
    ? Math.round(rPct * (effCap || regTotalCube) / (regTotalCube) * 10) / 10 : null;

  // Operational vs launch-phase headroom breakdown
  // New sites (projLaunches) are in launch/ramp mode — not available for routing today.
  // Their projected headroom = (1 - (their proj pct / 100)) * their cuft.
  // We approximate as ~their full cuft if they are not yet open (100% empty).
  const today = new Date().toISOString().slice(0, 10);
  const launchPhaseHeadroom = projLaunches.reduce((s, l) => {
    const launchSite = Object.values(d.sites).find(sp =>
      sp.region === reg && (l.site || '').startsWith(l.site.split(' ')[0])
    );
    const projPct = launchSite ? (isMT ? launchSite.mt?.w26_pct : launchSite.st?.w13_pct) : null;
    const headroom = projPct != null ? Math.round((1 - projPct / 100) * (l.cuft || 0)) : (l.cuft || 0);
    return s + headroom;
  }, 0);
  const operationalHeadroom = netPostAll !== null ? Math.max(0, netPostAll - launchPhaseHeadroom) : null;
  const isTransitionZone = projLaunches.length > 0 && (isMT ? rv.closing_count_mt : rv.closing_count_st) > 0;

  // MT changes that ONLY affect W26 (happen in W14–W26, not already in W13).
  // These shift the W26 denominator vs the W13 denominator — explains why W26 ≠ W13.
  const stSiteNames  = new Set((cc.opening_sites_st || []).map(l => l.site));

  // Launches opening in W14–W26 only (expand denominator)
  const mtOnlyLaunch = (cc.opening_sites_mt || [])
    .filter(l => l.region === reg && !stSiteNames.has(l.site) && (l.location_type || '') !== 'Hub');
  const mtOnlyNewCap = mtOnlyLaunch.reduce((s, l) => s + (l.cuft || 0), 0);

  // Exits closing in W14–W26 only (shrink denominator)
  // cc.sites has {site, close_date, close_idx, capacity, region?}
  // Cross-reference with d.sites to get region if not on cc entry
  const stClosingNames = new Set(
    (cc.sites || []).filter(c => (c.close_idx !== undefined ? c.close_idx <= 12 : false)).map(c => c.site)
  );
  const mtOnlyExit = (cc.sites || []).filter(c => {
    if (stClosingNames.has(c.site)) return false;   // already a ST exit
    if (c.close_idx === undefined || c.close_idx > 25) return false;  // outside 26w
    // match region: check cc entry's region field, fallback to d.sites
    const cReg = c.region || (d.sites[c.site]?.region) || '';
    return cReg === reg;
  });
  const mtOnlyCapRemoved = mtOnlyExit.reduce((s, c) => s + (c.capacity || 0), 0);

  // Bar helper
  const modalBar = (pct, ref) => {
    const w  = Math.min(pct || 0, 100);
    const rw = ref != null ? Math.min(ref, 100) : null;
    return `<div style="position:relative;height:5px;background:rgba(255,255,255,0.06);border-radius:3px;overflow:hidden;">
      ${rw != null ? `<div style="position:absolute;top:0;left:0;width:${rw}%;height:100%;background:rgba(255,255,255,0.12);"></div>` : ''}
      <div style="position:absolute;top:0;left:0;width:${w}%;height:100%;background:${_pctColor(pct)};border-radius:3px;"></div>
    </div>`;
  };

  // MT horizon end date for "nearing contract" threshold (26 weeks from today)
  const _mtHorizonMs = Date.now() + 26 * 7 * 86400000;

  // ── Site row builder ──────────────────────────────────────────────────────
  const siteRow = ({ sn, sp }, isExit) => {
    const now  = sp.current_pct;
    const w13  = sp.st?.w13_pct;
    const w26  = sp.mt?.w26_pct;
    const proj = isMT ? w26 : w13;
    const h    = isMT ? sp.mt : sp.st;
    const hr   = (!isExit && proj != null && sp.total_cube) ? Math.round((1 - proj/100) * sp.total_cube) : null;
    const allMerch = isExit ? [] : (h?.merchants || [])
      .filter(m => (m.cube || 0) > 0 || (m.pes || 0) > 0);
    const merchants = allMerch.filter(m => !m.overdue)
      .sort((a, b) => ((b.cube || b.pes*60 || 0) - (a.cube || a.pes*60 || 0)));
    const overdueM  = allMerch.filter(m => m.overdue)
      .sort((a, b) => ((b.cube || b.pes*60 || 0) - (a.cube || a.pes*60 || 0)));
    const hasM  = merchants.length > 0 || overdueM.length > 0;
    const rowId = 'rm-' + _safeId(sn);
    const bg    = isExit ? '#0c0a08' : '#111110';

    // Flags
    const isMerchSpecific = sp.is_virtual && sp.is_merchant_specific;
    // Has a confirmed close date but NOT already shown in this horizon's exits section
    // e.g. ONT-11 (closes Aug) appears as active in ST view but deserves a warning tag
    const confirmedExitBeyond = sp.close_date && !closingInHorizon.has(sn);
    // Contract nearing: contractual_end_date within MT horizon and not already an exit
    const contractMs = sp.contractual_end_date ? new Date(sp.contractual_end_date + 'T00:00:00').getTime() : null;
    const nearingContract = contractMs && contractMs > Date.now() && contractMs <= _mtHorizonMs && !sp.close_date;

    if (isExit) {
      // Exit site: show what inventory is leaving (occupied_now = displaced source)
      const occupied = sp.occupied_now || 0;
      return `<div style="background:${bg};border-bottom:1px solid #1e1e1c;">
        <div style="display:grid;grid-template-columns:1fr 90px 110px 100px;align-items:center;gap:8px;padding:8px 16px;">
          <div>
            <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:#6a5840;">${sn.replace(/</g,'&lt;')}</span>
            <span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(245,158,11,.15);color:var(--amber);margin-left:8px;">EXIT ${(sp.close_date||'').substring(0,7)}</span>
            ${sp.total_cube ? `<span style="font-size:9px;color:#4a4030;margin-left:8px;">${_fmtCube(sp.total_cube)} total</span>` : ''}
          </div>
          <div style="text-align:right;font-family:'IBM Plex Mono',monospace;font-size:8px;color:#6a5840;">${now != null ? now + '%' : '—'}</div>
          <div style="text-align:right;">
            <div style="font-size:9px;font-weight:500;font-family:'IBM Plex Mono',monospace;color:var(--amber);">${_fmtCube(occupied)}</div>
            <div style="font-size:8px;color:#5a5030;font-family:'IBM Plex Mono',monospace;">inventory to relocate</div>
          </div>
          <div style="text-align:right;">
            <span style="font-size:9px;padding:2px 7px;border-radius:3px;background:rgba(245,158,11,.12);color:var(--amber);font-family:'IBM Plex Mono',monospace;font-weight:500;">Exiting</span>
          </div>
        </div>
      </div>`;
    }

    // Active site
    const d13 = typeof w13 === 'number' && typeof now === 'number' ? (w13 - now).toFixed(1) : null;
    const d26 = typeof w26 === 'number' && typeof now === 'number' ? (w26 - now).toFixed(1) : null;
    const statusPct = proj ?? now;
    return `<div style="background:${bg};border-bottom:1px solid #1a1a18;">
      <div ${hasM ? `data-rm="${rowId}" onclick="_planToggleRow(this)"` : ''}
           style="display:grid;grid-template-columns:1fr 56px 72px 72px 90px 70px 18px;align-items:center;gap:6px;padding:8px 16px;cursor:${hasM?'pointer':'default'};user-select:none;"
           onmouseover="this.style.background='rgba(255,255,255,0.02)'" onmouseout="this.style.background=''">
        <div>
          <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:#e8e6e1;">${sn.replace(/</g,'&lt;')}</span>
          ${sp.total_cube ? `<span style="font-size:9px;color:#3a3830;margin-left:8px;">${_fmtCube(sp.total_cube)}</span>` : ''}
          ${isMerchSpecific ? `<span style="font-size:8px;padding:1px 5px;border-radius:2px;background:rgba(139,92,246,.15);color:#a78bfa;margin-left:5px;font-family:'IBM Plex Mono',monospace;">MERCHANT SPECIFIC</span>` : ''}
          ${nearingContract ? `<span style="font-size:8px;padding:1px 5px;border-radius:2px;background:rgba(245,158,11,.12);color:var(--amber);margin-left:5px;font-family:'IBM Plex Mono',monospace;" title="Contract ends ${sp.contractual_end_date}">CONTRACT ${sp.contractual_end_date?.substring(0,7)}</span>` : ''}
          ${confirmedExitBeyond ? `<span style="font-size:8px;padding:1px 5px;border-radius:2px;background:rgba(239,68,68,.08);color:#f87171;margin-left:5px;font-family:'IBM Plex Mono',monospace;" title="Confirmed exit ${sp.close_date}">CLOSING ${sp.close_date?.substring(0,7)}</span>` : ''}
        </div>
        <div style="text-align:right;font-family:'IBM Plex Mono',monospace;font-size:8px;color:${_pctColor(now)};">${now != null ? now + '%' : '—'}</div>
        <div style="text-align:right;font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:${w13 != null ? _pctColor(w13) : '#3a3830'};">
          ${w13 != null ? w13 + '%' : '—'}
          ${d13 != null ? `<div style="font-size:8px;font-weight:400;color:${parseFloat(d13)>0?'var(--red)':parseFloat(d13)<0?'var(--green)':'#3a3830'};">${parseFloat(d13)>0?'+':''}${d13}pp</div>` : ''}
        </div>
        <div style="text-align:right;font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:${w26 != null ? _pctColor(w26) : '#3a3830'};">
          ${w26 != null ? w26 + '%' : '—'}
          ${d26 != null ? `<div style="font-size:8px;font-weight:400;color:${parseFloat(d26)>0?'var(--red)':parseFloat(d26)<0?'var(--green)':'#3a3830'};">${parseFloat(d26)>0?'+':''}${d26}pp</div>` : ''}
        </div>
        <div style="text-align:right;">
          ${hr != null ? `
          <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:700;color:${hr < 0 ? 'var(--red)' : hr < 30000 ? 'var(--amber)' : 'var(--green)'};">${hr < 0 ? '−'+_fmtCube(Math.abs(hr)) : _fmtCube(hr)}</div>
          <div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;">headroom</div>
          ` : '<span style="color:#3a3830;font-size:8px;">—</span>'}
        </div>
        <div style="text-align:right;">
          <span style="font-size:9px;padding:2px 7px;border-radius:3px;background:${_pctBg(statusPct)};color:${_pctColor(statusPct)};font-family:'IBM Plex Mono',monospace;font-weight:500;">${_pctLabel(statusPct)}</span>
        </div>
        <div style="text-align:center;font-size:9px;color:#3a3830;" class="rm-caret">${hasM ? '▼' : ''}</div>
      </div>
      <div id="${rowId}" style="display:none;background:rgba(0,0,0,0.25);border-top:1px solid rgba(255,255,255,0.03);padding:8px 16px 12px 32px;">
        ${merchants.length > 0 ? `
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;margin-bottom:5px;">
          PIPELINE IN · ${merchants.length} · ${_fmtCube(merchants.reduce((s,m)=>s+(m.cube||Math.round((m.pes||0)*60)||0),0))} · counted in projection
        </div>
        <div style="display:grid;grid-template-columns:1fr 80px 70px;gap:1px;margin-bottom:6px;">
          ${merchants.slice(0,12).map(m => {
            const cu = (m.cube||0)>0 ? m.cube : Math.round((m.pes||0)*60);
            return `<div style="font-size:8px;color:#c8c6c1;font-family:'IBM Plex Mono',monospace;padding:2px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${(m.company||'').replace(/</g,'&lt;')}</div>
              <div style="font-size:8px;color:#6ab7ff;font-family:'IBM Plex Mono',monospace;padding:2px 0;text-align:right;">${_fmtCube(cu)}</div>
              <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;padding:2px 0;text-align:right;">${_fmtDate(m.week||m.arrival||m.w)}</div>`;
          }).join('')}
        </div>
        ${merchants.length > 12 ? `<div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:3px;">+${merchants.length-12} more</div>` : ''}
        ` : ''}
        ${overdueM.length > 0 ? (() => {
          const overdueTotal = overdueM.reduce((s,m)=>s+(m.cube||Math.round((m.pes||0)*60)||0),0);
          return `<div style="margin-top:${merchants.length>0?'8px':'0'};padding:6px 8px;background:rgba(245,158,11,0.06);border-left:2px solid rgba(245,158,11,0.4);border-radius:0 3px 3px 0;">
            <div style="font-size:8px;color:#b87a20;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;margin-bottom:4px;">
              ⚠ OVERDUE · ${overdueM.length} merchants · ${_fmtCube(overdueTotal)} cu ft · NOT in projection (assumed in baseline — verify WROs landed)
            </div>
            <div style="display:grid;grid-template-columns:1fr 80px 70px;gap:1px;">
              ${overdueM.slice(0,12).map(m => {
                const cu = (m.cube||0)>0 ? m.cube : Math.round((m.pes||0)*60);
                return `<div style="font-size:8px;color:#7a6a50;font-family:'IBM Plex Mono',monospace;padding:2px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${(m.company||'').replace(/</g,'&lt;')}</div>
                  <div style="font-size:8px;color:#7a6a50;font-family:'IBM Plex Mono',monospace;padding:2px 0;text-align:right;">${_fmtCube(cu)}</div>
                  <div style="font-size:8px;color:#5a5030;font-family:'IBM Plex Mono',monospace;padding:2px 0;text-align:right;">${_fmtDate(m.arrival||m.week||m.w)}</div>`;
              }).join('')}
            </div>
            ${overdueM.length > 12 ? `<div style="font-size:8px;color:#3a3020;font-family:'IBM Plex Mono',monospace;margin-top:3px;">+${overdueM.length-12} more</div>` : ''}
          </div>`;
        })() : ''}
      </div>
    </div>`;
  };

  // ── Absorption verdict ────────────────────────────────────────────────────
  const absorbVerdict = () => {
    if (!displaced || displaced === 0) return '';
    const gap = netAfterAbsorption;
    const isGap = gap != null && gap < 0;
    const isTight = gap != null && gap >= 0 && gap < 50000;
    const color   = isGap ? 'var(--red)' : isTight ? 'var(--amber)' : 'var(--green)';
    const icon    = isGap ? '⚠' : isTight ? '△' : '✓';
    const verdict = isGap
      ? `Gap of ${_fmtCube(Math.abs(gap))} — existing sites cannot absorb without a new launch`
      : isTight
      ? `Tight fit — only ${_fmtCube(gap)} remaining after absorption`
      : `Absorbable — ${_fmtCube(gap)} headroom remains after absorbing exits`;
    return `
    <div style="border-bottom:1px solid ${isGap?'rgba(239,68,68,.3)':isTight?'rgba(245,158,11,.25)':'rgba(16,185,129,.2)'};background:${isGap?'rgba(239,68,68,.06)':isTight?'rgba(245,158,11,.05)':'rgba(16,185,129,.04)'};padding:12px 20px;">
      <div style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:10px;">EXIT ABSORPTION ANALYSIS · ${isMT?'3–6 MONTHS':'0–3 MONTHS'}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr 1fr;gap:1px;background:#1a1a18;border:1px solid #1a1a18;border-radius:4px;overflow:hidden;margin-bottom:10px;">
        <div style="background:#0d0d0c;padding:10px 14px;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">INVENTORY LEAVING</div>
          <div style="font-size:18px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:var(--amber);line-height:1;">${_fmtCube(displaced)}</div>
          <div style="font-size:8px;color:#4a4030;font-family:'IBM Plex Mono',monospace;margin-top:2px;">${exitingSites.length} site${exitingSites.length!==1?'s':''} closing</div>
        </div>
        <div style="background:#0d0d0c;padding:10px 14px;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">AVAILABLE HEADROOM</div>
          <div style="font-size:18px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${rawHeadroom>0?'var(--green)':'var(--red)'};line-height:1;">${_fmtCube(rawHeadroom)}</div>
          <div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:2px;">${activeSites.length} surviving site${activeSites.length!==1?'s':''}</div>
        </div>
        <div style="background:#0d0d0c;padding:10px 14px;border-left:2px solid ${color};">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">NET DELTA</div>
          <div style="font-size:18px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${color};line-height:1;">${gap!=null?(gap<0?'−'+_fmtCube(Math.abs(gap)):'+'+_fmtCube(gap)):'—'}</div>
          <div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:2px;">${gap!=null?(gap<0?'shortfall':'surplus'):'—'}</div>
        </div>
        <div style="background:#0d0d0c;padding:10px 14px;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">POST-ALL HEADROOM</div>
          <div style="font-size:18px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${netPostAll!=null?(netPostAll<0?'var(--red)':netPostAll<50000?'var(--amber)':'var(--green)'):'#3a3830'};line-height:1;">${netPostAll!=null?(netPostAll<0?'−'+_fmtCube(Math.abs(netPostAll)):_fmtCube(netPostAll)):'—'}</div>
          <div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:2px;">after pipeline + WRO</div>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;">
        <span style="font-size:8px;color:${color};">${icon}</span>
        <span style="font-family:'IBM Plex Mono',monospace;font-size:8px;color:${color};font-weight:500;">${verdict}</span>
      </div>
    </div>`;
  };

  // ── Launch risk banner ────────────────────────────────────────────────────
  const launchBanner = () => {
    const hasStLaunches = projLaunches.length > 0;
    const hasMtOnly     = !isMT && mtOnlyLaunch.length > 0;
    if (!hasStLaunches && !hasMtOnly) return '';
    const slipPct = stressNum;
    const slipDelta = slipPct != null ? Math.round((slipPct - rPct) * 10) / 10 : null;
    const renderChip = (l, dimmed) => `
      <span style="display:inline-flex;align-items:center;gap:4px;font-family:'IBM Plex Mono',monospace;font-size:9px;padding:2px 8px;border-radius:3px;background:${dimmed?'rgba(16,185,129,.06)':'rgba(245,158,11,.08)'};border:1px solid ${dimmed?'rgba(16,185,129,.2)':'rgba(245,158,11,.18)'};">
        <span style="color:${dimmed?'#c8e6c1':'#e8e6e1'};font-weight:500;">${l.site.replace(/</g,'&lt;')}</span>
        <span style="color:#5a5953;">${_fmtDate(l.open_date)}</span>
        <span style="color:var(--green);">+${_fmtCube(l.cuft)}</span>
        ${l.location_type?`<span style="font-size:8px;padding:1px 4px;border-radius:2px;background:${l.location_type==='SIC'?'rgba(139,92,246,.2)':'rgba(34,197,94,.15)'};color:${l.location_type==='SIC'?'#a78bfa':'#4ade80'};">${l.location_type}</span>`:''}
      </span>`;
    return `
    <div style="border-bottom:1px solid rgba(245,158,11,.25);background:rgba(245,158,11,0.05);padding:10px 20px;">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap;">
        <div style="flex:1;min-width:0;">
          ${hasStLaunches ? `
          <div style="font-size:9px;color:var(--amber);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;margin-bottom:6px;">
            NEW LAUNCHES IN HORIZON · ${projLaunches.length} site${projLaunches.length!==1?'s':''} · +${_fmtCube(projNewCap)} capacity
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:5px;margin-bottom:${hasMtOnly?'10px':'0'};">
            ${projLaunches.map(l => renderChip(l, false)).join('')}
          </div>` : ''}
          ${hasMtOnly ? `
          <div style="font-size:9px;color:#10b981;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;margin-bottom:6px;">
            ${_snapMT} CAPACITY EXPANSION · ${mtOnlyLaunch.length} site${mtOnlyLaunch.length!==1?'s':''} opening after ${_snapST} · +${_fmtCube(mtOnlyNewCap)}
            <span style="font-weight:400;color:#3a7a5a;margin-left:6px;">explains why ${_snapMT} drops below ${_snapST}</span>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:5px;">
            ${mtOnlyLaunch.map(l => renderChip(l, true)).join('')}
          </div>` : ''}
        </div>
        ${slipPct != null ? `
        <div style="text-align:right;flex-shrink:0;padding-left:16px;border-left:1px solid rgba(245,158,11,.2);">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">if all slip</div>
          <div style="font-size:22px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${_pctColor(slipPct)};line-height:1;">${slipPct}%</div>
          <div style="font-size:9px;color:var(--amber);font-family:'IBM Plex Mono',monospace;margin-top:2px;">+${slipDelta}pp vs ${rPct}% projected</div>
          ${slipPct>=85&&rPct<85?`<div style="font-size:8px;margin-top:3px;color:var(--red);font-family:'IBM Plex Mono',monospace;font-weight:500;">→ crosses At Risk</div>`:''}
          ${slipPct>=75&&rPct<75?`<div style="font-size:8px;margin-top:3px;color:var(--amber);font-family:'IBM Plex Mono',monospace;font-weight:500;">→ crosses Watch</div>`:''}
        </div>` : ''}
      </div>
    </div>`;
  };

  const modalId = 'regionFocusModal';
  const existing = document.getElementById(modalId);
  if (existing) existing.remove();

  const modal = document.createElement('div');
  modal.id = modalId;
  modal.style.cssText = 'position:fixed;inset:0;z-index:9999;display:flex;align-items:flex-start;justify-content:center;padding:40px 16px;overflow-y:auto;background:rgba(0,0,0,0.72);backdrop-filter:blur(2px);';

  modal.innerHTML = `
    <div style="width:100%;max-width:900px;background:#111110;border:1px solid #2a2a27;border-radius:6px;overflow:hidden;box-shadow:0 24px 64px rgba(0,0,0,0.6);" onclick="event.stopPropagation()">

      <!-- Header -->
      <div style="display:flex;justify-content:space-between;align-items:center;padding:14px 20px;border-bottom:1px solid #1e1e1c;background:#0c0c0b;">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <span style="font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:700;color:#e8e6e1;">${reg}</span>
          <span style="font-size:9px;color:#5a5953;padding:2px 8px;border:1px solid #2a2a27;border-radius:3px;font-family:'IBM Plex Mono',monospace;">${activeSites.length} active · ${exitingSites.length} exiting</span>
          <span style="font-size:9px;color:#5a5953;font-family:'IBM Plex Mono',monospace;">${isMT?'3–6 months':'0–3 months'} view</span>
        </div>
        <button onclick="document.getElementById('${modalId}').remove()" style="background:none;border:1px solid #2a2a27;color:#5a5953;font-size:8px;cursor:pointer;border-radius:3px;padding:3px 10px;font-family:'IBM Plex Mono',monospace;" onmouseover="this.style.borderColor='#5a5953'" onmouseout="this.style.borderColor='#2a2a27'">✕</button>
      </div>

      <!-- KPI strip: NOW · W13 · W26 · headroom after exits+pipeline · pipeline in -->
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr 1fr 1fr;border-bottom:1px solid #1e1e1c;">
        <div style="padding:12px 18px;border-right:1px solid #1e1e1c;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:4px;">NOW</div>
          <div style="font-size:22px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${_pctColor(rNow)};line-height:1;">${rNow}%</div>
          <div style="margin-top:6px;">${modalBar(rNow)}</div>
        </div>
        <div style="padding:12px 18px;border-right:1px solid #1e1e1c;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:4px;">${_snapST}</div>
          <div style="font-size:22px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${_pctColor(rW13)};line-height:1;">${rW13??'—'}%</div>
          <div style="margin-top:6px;">${modalBar(rW13,rNow)}</div>
        </div>
        <div style="padding:12px 18px;border-right:1px solid #1e1e1c;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:4px;">${_snapMT}</div>
          <div style="font-size:22px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${_pctColor(rW26)};line-height:1;">${rW26??'—'}%</div>
          <div style="margin-top:6px;">${modalBar(rW26,rNow)}</div>
          ${!isMT && (mtOnlyNewCap > 0 || mtOnlyCapRemoved > 0) ? (() => {
            const netCapDelta = mtOnlyNewCap - mtOnlyCapRemoved;
            const netColor    = netCapDelta > 0 ? '#10b981' : netCapDelta < 0 ? '#f87171' : '#5a5953';
            const netBg       = netCapDelta > 0 ? 'rgba(16,185,129,.08)'  : netCapDelta < 0 ? 'rgba(248,113,113,.08)' : 'rgba(255,255,255,.04)';
            const netBorder   = netCapDelta > 0 ? 'rgba(16,185,129,.18)'  : netCapDelta < 0 ? 'rgba(248,113,113,.18)' : '#2a2a27';
            const sign        = netCapDelta >= 0 ? '+' : '−';
            return `
            <div style="margin-top:5px;padding:4px 6px;border-radius:3px;background:${netBg};border:1px solid ${netBorder};">
              ${mtOnlyNewCap > 0 ? `<div style="font-size:9px;color:#10b981;font-family:'IBM Plex Mono',monospace;">+${_fmtCube(mtOnlyNewCap)} · ${mtOnlyLaunch.length} launch${mtOnlyLaunch.length!==1?'es':''} after ${_snapST}</div>` : ''}
              ${mtOnlyCapRemoved > 0 ? `<div style="font-size:9px;color:#f87171;font-family:'IBM Plex Mono',monospace;">−${_fmtCube(mtOnlyCapRemoved)} · ${mtOnlyExit.length} exit${mtOnlyExit.length!==1?'s':''} after ${_snapST}</div>` : ''}
              <div style="font-size:8px;font-weight:700;color:${netColor};font-family:'IBM Plex Mono',monospace;margin-top:2px;border-top:1px solid ${netBorder};padding-top:2px;">
                ${sign}${_fmtCube(Math.abs(netCapDelta))} net capacity · explains ${_snapMT} vs ${_snapST}
              </div>
            </div>`;
          })() : ''}
        </div>
        <div style="padding:12px 18px;border-right:1px solid #1e1e1c;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:4px;">HEADROOM · ${isMT?_snapMT:_snapST}</div>
          <div style="font-size:20px;font-weight:700;font-family:'IBM Plex Mono',monospace;line-height:1;color:${netPostAll!=null?(netPostAll<0?'var(--red)':netPostAll<50000?'var(--amber)':'var(--green)'):'#3a3830'};">
            ${netPostAll!=null?(netPostAll<0?'−'+_fmtCube(Math.abs(netPostAll)):_fmtCube(netPostAll)):'—'}
          </div>
          ${launchPhaseHeadroom > 0 ? `
          <div style="margin-top:5px;padding:3px 6px;border-radius:3px;background:rgba(245,158,11,.06);border:1px solid rgba(245,158,11,.18);">
            <div style="font-size:9px;color:#f59e0b;font-family:'IBM Plex Mono',monospace;font-weight:500;">~${_fmtCube(launchPhaseHeadroom)} in launch/ramp sites</div>
            <div style="font-size:9px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:1px;">~${operationalHeadroom!==null?_fmtCube(operationalHeadroom):'—'} in operational sites</div>
          </div>` : `<div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:4px;">after exits + inflow</div>`}
          ${displaced>0?`<div style="font-size:8px;color:#5a4a30;font-family:'IBM Plex Mono',monospace;margin-top:2px;">${_fmtCube(displaced)} displaced inside</div>`:''}
        </div>
        <div style="padding:12px 18px;">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:4px;">PIPELINE IN</div>
          <div style="font-size:20px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:#6ab7ff;line-height:1;">${_fmtCube(pipeCube)}</div>
          <div style="font-size:8px;color:#3a3830;font-family:'IBM Plex Mono',monospace;margin-top:4px;">${pipeCount} merchant arrival${pipeCount!==1?'s':''}</div>
        </div>
        ${(() => {
          const rData = d.regions?.[reg] || {};
          const orgCubeR  = isMT ? (rData.organic_cube_mt  || 0) : (rData.organic_cube_st  || 0);
          const wroCubeR  = isMT ? (rData.wro_cube_mt      || 0) : (rData.wro_cube_st      || 0);
          const effCapR   = isMT ? (rData.eff_cap_mt       || 1) : (rData.eff_cap_st       || 1);
          const orgPpR    = +(orgCubeR / effCapR * 100).toFixed(1);
          const wroPpR    = +(wroCubeR / effCapR * 100).toFixed(1);
          if (!orgCubeR && !wroCubeR) return '';
          return `
        <div style="padding:12px 18px;border-left:1px solid rgba(255,255,255,0.05);">
          <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;margin-bottom:6px;">OTHER DRIVERS</div>
          ${orgCubeR ? `<div style="display:flex;justify-content:space-between;margin-bottom:3px;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">Organic trend</div>
            <div style="font-size:9px;font-weight:500;font-family:'IBM Plex Mono',monospace;color:${orgPpR>=0?'var(--amber)':'var(--green)'};">${orgPpR>=0?'+':''}${orgPpR}pp</div>
          </div>` : ''}
          ${wroCubeR ? `<div style="display:flex;justify-content:space-between;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">WRO inbound</div>
            <div style="font-size:9px;font-weight:500;font-family:'IBM Plex Mono',monospace;color:var(--blue);">+${wroPpR}pp</div>
          </div>` : ''}
        </div>`;
        })()}
      </div>

      <!-- Transition zone warning -->
      ${isTransitionZone ? `
      <div style="border-bottom:1px solid rgba(245,158,11,.3);background:rgba(245,158,11,.05);padding:10px 20px;">
        <div style="display:flex;align-items:flex-start;gap:10px;">
          <span style="font-size:8px;color:var(--amber);flex-shrink:0;">⚡</span>
          <div>
            <div style="font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:700;color:var(--amber);margin-bottom:3px;">TRANSITION ZONE — exits and launches active in the same horizon</div>
            <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);line-height:1.5;">
              The headline % is suppressed by ${_fmtCube(projNewCap)} of new capacity in launch/ramp mode — this space is not available for routing today.
              Operational headroom in mature sites is ~${operationalHeadroom!==null?_fmtCube(operationalHeadroom):'—'}.
              Do not use aggregate % to approve new merchant routing without ops sign-off.
            </div>
          </div>
        </div>
      </div>` : ''}

      <!-- Absorption analysis (only if exits) -->
      ${absorbVerdict()}

      <!-- Launch risk (only if launches in this region) -->
      ${launchBanner()}

      <!-- Active sites table header -->
      <div style="display:grid;grid-template-columns:1fr 56px 72px 72px 90px 70px 18px;gap:6px;padding:5px 16px;background:#0c0c0b;border-bottom:1px solid #1e1e1c;">
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;">ACTIVE SITES</div>
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">NOW</div>
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">${_snapST}</div>
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">${_snapMT}</div>
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">HEADROOM</div>
        <div style="font-size:8px;color:#5a5953;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">STATUS</div>
        <div></div>
      </div>

      <!-- Site rows -->
      <div style="max-height:55vh;overflow-y:auto;">
        ${activeSites.map(s => siteRow(s, false)).join('') || '<div style="padding:16px;font-size:8px;color:#3a3830;font-family:\'IBM Plex Mono\',monospace;">No active sites.</div>'}

        ${exitingSites.length > 0 ? `
        <!-- Exit sites separator -->
        <div style="display:grid;grid-template-columns:1fr 90px 110px 100px;gap:8px;padding:5px 16px;background:#080807;border-top:1px solid #2a1a08;border-bottom:1px solid #2a1a08;">
          <div style="font-size:8px;color:#5a4020;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;">EXITING SITES · INVENTORY TO RELOCATE</div>
          <div style="font-size:8px;color:#5a4020;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">NOW</div>
          <div style="font-size:8px;color:#5a4020;font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;text-align:right;">OCCUPIED CUBE</div>
          <div></div>
        </div>
        ${exitingSites.map(s => siteRow(s, true)).join('')}
        ` : ''}
      </div>

      <!-- Footer -->
      <div style="padding:7px 20px;background:#0c0c0b;border-top:1px solid #1e1e1c;font-size:8px;color:#2a2820;font-family:'IBM Plex Mono',monospace;text-align:right;">
        Esc or click outside to close · projections: pipeline + WRO inflow only · displaced volume modelled at region level
      </div>
    </div>`;

  modal.addEventListener('click', () => modal.remove());
  const onKey = e => { if (e.key === 'Escape') { modal.remove(); document.removeEventListener('keydown', onKey); } };
  document.addEventListener('keydown', onKey);
  document.body.appendChild(modal);
}

// ── Entry point ───────────────────────────────────────────────────────────────
async function buildPlanningPanel(forceRefresh = false) {
  const el = document.getElementById('planningPanel');
  if (!el) return;
  if (!_planData || forceRefresh) {
    if (_planFetching) return;
    _planFetching = true;
    el.innerHTML = `<div style="padding:48px;text-align:center;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:9px;">
      <div class="spinner" style="margin:0 auto 12px;"></div>Loading…</div>`;
    try {
      const r = await fetch('/api/planning');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      _planData = await r.json();
    } catch (e) {
      el.innerHTML = `<div style="padding:24px;color:var(--red);font-family:'IBM Plex Mono',monospace;font-size:9px;">Failed: ${e.message}</div>`;
      _planFetching = false;
      return;
    }
    _planFetching = false;
  }
  _renderPlanningPanel(el);
}

// ── Render ────────────────────────────────────────────────────────────────────
function _renderPlanningPanel(el) {
  const d    = _planData;
  const isMT = _planView === 'mt';
  const net  = d.network;
  const cc   = net.capacity_changes || {};

  const projPct   = isMT ? net.w26_pct   : net.w13_pct;
  const stressPct = isMT ? cc.stress_w26  : cc.stress_w13;
  const adjPct    = isMT ? cc.adjusted_w26 : cc.adjusted_w13;
  const horizLbl  = isMT ? '3–6 months' : '0–3 months';

  // Snap dates from actual week-start Sundays
  const _weeks     = d.weeks || [];
  const _snapST    = _weeks[12] ? new Date(_weeks[12]+'T00:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : 'Jun 28, 2026';
  const _snapMT    = _weeks[25] ? new Date(_weeks[25]+'T00:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : 'Sep 27, 2026';
  const snapLabel  = isMT ? _snapMT : _snapST;   // the horizon's end date label
  const openSites = isMT ? (cc.opening_sites_mt || []) : (cc.opening_sites_st || []);
  const openCt    = isMT ? (cc.opening_count_mt || 0) : (cc.opening_count_st || 0);
  const newCap    = isMT ? (cc.new_capacity_mt || 0)  : (cc.new_capacity_st || 0);
  const displaced = isMT ? (cc.displaced_cube_mt || 0) : (cc.displaced_cube_st || 0);

  // Per-site list for RCA detail tables
  const allSiteRows = Object.entries(d.sites)
    .map(([sn, sp]) => ({
      sn,
      region:       sp.region || 'Unknown',
      current_pct:  sp.current_pct,
      st_proj:      sp.st?.w13_pct,
      mt_proj:      sp.mt?.w26_pct,
      is_closing:   sp.is_closing,
      close_date:   sp.close_date,
      organic_st:   sp.st?.organic_cube || 0,
      organic_mt:   sp.mt?.organic_cube || 0,
      pipeline_st:  sp.st?.pipeline_cube || 0,
      pipeline_mt:  sp.mt?.pipeline_cube || 0,
      wro_st:       sp.st?.wro_cube || 0,
      wro_mt:       sp.mt?.wro_cube || 0,
      total_cube:   sp.total_cube || 0,
    }));

  // Aggregate pipeline across all sites for the current horizon
  const pipeByRegion = {};   // region → {cube, count, merchants[]}
  const pipeByWeek   = {};   // week → [{company, site, region, cube, stage, pes}]
  for (const [sn, sp] of Object.entries(d.sites)) {
    const h = isMT ? sp.mt : sp.st;
    for (const m of (h.merchants || [])) {
      if (m.overdue) continue;
      const cube = m.cube || 0;
      const pes  = m.pes  || 0;
      if (cube <= 0 && pes <= 0) continue;
      const reg = sp.region || 'Unknown';
      if (!pipeByRegion[reg]) pipeByRegion[reg] = { cube: 0, count: 0, merchants: [] };
      const effCube = cube || Math.round(pes * 60);
      pipeByRegion[reg].cube  += effCube;
      pipeByRegion[reg].count += 1;
      const wk = m.week || m.arrival || m.w || '';
      const entry = { company: m.company, site: sn, region: reg, cube: effCube, stage: m.stage, pes, week: wk };
      pipeByRegion[reg].merchants.push(entry);
      if (!pipeByWeek[wk]) pipeByWeek[wk] = [];
      pipeByWeek[wk].push(entry);
    }
  }
  const pipeWeeks = Object.keys(pipeByWeek).filter(Boolean).sort().slice(0, 8);
  const totalPipeCube  = Object.values(pipeByRegion).reduce((s, r) => s + r.cube, 0);
  const totalPipeCount = Object.values(pipeByRegion).reduce((s, r) => s + r.count, 0);

  // At-risk and needs-fill lists
  const atRiskList   = (isMT ? d.mid_term : d.short_term).at_risk   || [];
  const needsFillList = (isMT ? d.mid_term : d.short_term).needs_fill || [];

  // ── RCA: all-sites table sorted by current % (for KPI Today)
  const sitesByNow = [...allSiteRows].sort((a,b) => (b.current_pct||0) - (a.current_pct||0));
  // RCA: all-sites table sorted by projected % (for KPI Projected)
  const sitesByProj = [...allSiteRows].sort((a,b) =>
    ((isMT ? b.mt_proj : b.st_proj) || 0) - ((isMT ? a.mt_proj : a.st_proj) || 0));

  let html = `
  <!-- Header -->
  <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:20px;">
    <div style="display:flex;gap:6px;">
      <button onclick="_planView='st';_renderPlanningPanel(document.getElementById('planningPanel'))"
        style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;padding:5px 16px;border-radius:3px;cursor:pointer;border:1px solid var(--border);
               background:${!isMT ? 'var(--blue)' : 'var(--panel2)'};color:${!isMT ? '#fff' : 'var(--muted)'};">
        0–3 months
      </button>
      <button onclick="_planView='mt';_renderPlanningPanel(document.getElementById('planningPanel'))"
        style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;padding:5px 16px;border-radius:3px;cursor:pointer;border:1px solid var(--border);
               background:${isMT ? 'var(--blue)' : 'var(--panel2)'};color:${isMT ? '#fff' : 'var(--muted)'};">
        3–6 months
      </button>
    </div>
    <div style="display:flex;align-items:center;gap:10px;">
      <span style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">${d.site_count} sites · through ${snapLabel} · ${d.generated_at}</span>
      <button onclick="buildPlanningPanel(true)"
        style="font-family:'IBM Plex Mono',monospace;font-size:9px;padding:4px 12px;border:1px solid var(--border);border-radius:3px;background:var(--panel2);color:var(--muted);cursor:pointer;">
        ↻ Refresh
      </button>
    </div>
  </div>

  <!-- ① KPI CARDS -->
  <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:24px;">

    <!-- Today -->
    <div style="background:var(--panel2);border:1px solid var(--border);border-radius:4px;overflow:hidden;">
      <div style="padding:16px 18px;">
        <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;">NETWORK TODAY</div>
        <div style="font-size:32px;font-weight:700;color:${_pctColor(net.current_pct)};font-family:'IBM Plex Mono',monospace;line-height:1;margin-top:8px;">${net.current_pct}%</div>
        <div style="font-size:10px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-top:6px;">${_pctLabel(net.current_pct)} · ${d.site_count} active sites</div>
        <div style="margin-top:10px;display:flex;gap:12px;flex-wrap:wrap;">
          <span style="font-size:8px;color:var(--red);font-family:'IBM Plex Mono',monospace;">⬤ ${atRiskList.length} at risk</span>
          <span style="font-size:8px;color:var(--blue);font-family:'IBM Plex Mono',monospace;">⬤ ${needsFillList.length} needs fill</span>
        </div>
      </div>
    </div>

    <!-- Projected -->
    <div style="background:var(--panel2);border:1px solid ${_pctColor(adjPct)};border-radius:4px;overflow:hidden;">
      <div style="padding:16px 18px;">
        <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;">PROJECTED · ${horizLbl.toUpperCase()}</div>
        <div style="font-size:32px;font-weight:700;color:${_pctColor(adjPct)};font-family:'IBM Plex Mono',monospace;line-height:1;margin-top:8px;">${adjPct ?? projPct}%</div>
        <div style="font-size:10px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-top:6px;">${_pctLabel(adjPct ?? projPct)} · all ${openCt} launches on time</div>
        <div style="margin-top:10px;font-size:8px;color:var(--green);font-family:'IBM Plex Mono',monospace;">+${_fmtCube(newCap)} new capacity added</div>
      </div>
    </div>

    <!-- Stress -->
    <div style="background:var(--panel2);border:1px solid ${_pctColor(stressPct)};border-radius:4px;overflow:hidden;">
      <div style="padding:16px 18px;">
        <div style="font-size:9px;color:var(--amber);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;">IF LAUNCHES DELAYED</div>
        <div style="font-size:32px;font-weight:700;color:${_pctColor(stressPct)};font-family:'IBM Plex Mono',monospace;line-height:1;margin-top:8px;">${stressPct ?? '—'}%</div>
        <div style="font-size:10px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-top:6px;">${_pctLabel(stressPct)} · existing sites only</div>
        ${stressPct && adjPct ? `<div style="margin-top:10px;font-size:8px;color:var(--amber);font-family:'IBM Plex Mono',monospace;">↑ ${Math.round((stressPct - adjPct) * 10) / 10}pp risk if all ${openCt} sites slip</div>` : ''}
      </div>
    </div>

  </div>

  <!-- ② PROJECTION DRIVERS BREAKDOWN -->
  ${(() => {
    const effCap = isMT ? net.eff_cap_mt : net.eff_cap_st;
    // Guard: if backend didn't return component fields (e.g. old cached response), skip the section
    if (!effCap || effCap < 1000) return '';

    const orgCube  = isMT ? (net.organic_cube_mt  || 0) : (net.organic_cube_st  || 0);
    const wroCube  = isMT ? (net.wro_cube_mt      || 0) : (net.wro_cube_st      || 0);
    const pipeCube = isMT ? (net.pipeline_cube_mt || 0) : (net.pipeline_cube_st || 0);
    const exitCube = isMT ? (cc.displaced_cube_mt || 0) : (cc.displaced_cube_st || 0);
    const newCapCb = isMT ? (cc.new_capacity_mt   || 0) : (cc.new_capacity_st   || 0);

    // pp contribution of each driver relative to effective capacity
    const toPp  = cube => +(cube / effCap * 100).toFixed(1);
    const orgPp  = toPp(orgCube);
    const wroPp  = toPp(wroCube);
    const pipePp = toPp(pipeCube);
    const exitPp = toPp(exitCube);
    // Launch impact = utilization WITH new launches minus WITHOUT (should be negative — they add capacity)
    const launchImpactPp = (adjPct != null && stressPct != null) ? +(adjPct - stressPct).toFixed(1) : 0;

    const allDrivers = [
      { label: 'Organic growth',  pp: orgPp,          cube: orgCube,  color: orgPp >= 0 ? 'var(--amber)' : 'var(--green)' },
      { label: 'WRO inbound',     pp: wroPp,          cube: wroCube,  color: 'var(--blue)' },
      { label: 'Sales pipeline',  pp: pipePp,         cube: pipeCube, color: 'var(--purple)' },
      { label: 'Site exits',      pp: exitPp,         cube: exitCube, color: 'var(--red)' },
      { label: 'New launches',    pp: launchImpactPp, cube: newCapCb, color: 'var(--green)' },
    ];
    // Only show drivers that have a meaningful contribution
    const drivers = allDrivers.filter(dr => Math.abs(dr.pp) >= 0.1);
    if (!drivers.length) return '';

    const maxAbsPp = Math.max(...drivers.map(dr => Math.abs(dr.pp)), 0.1);

    return `
    <div style="background:var(--panel2);border:1px solid var(--border);border-radius:4px;padding:14px 18px;margin-bottom:20px;">
      <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:700;color:var(--muted);letter-spacing:.5px;margin-bottom:12px;">
        PROJECTION DRIVERS · ${horizLbl.toUpperCase()} · what moves util% from ${net.current_pct}% → ${adjPct ?? projPct}%
      </div>
      <div style="display:flex;flex-direction:column;gap:7px;">
        ${drivers.map(dr => {
          const barW = Math.min(100, Math.round(Math.abs(dr.pp) / maxAbsPp * 100));
          const isNeg = dr.pp < 0;
          const sign  = dr.pp > 0 ? '+' : '';
          return `
          <div style="display:grid;grid-template-columns:130px 1fr 60px 70px;align-items:center;gap:10px;">
            <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);">${dr.label}</div>
            <div style="height:8px;background:rgba(255,255,255,0.05);border-radius:2px;overflow:hidden;">
              <div style="height:100%;width:${barW}%;background:${dr.color};border-radius:2px;opacity:${isNeg ? 0.55 : 0.8};${isNeg ? 'margin-left:auto;' : ''}"></div>
            </div>
            <div style="font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;color:${dr.color};text-align:right;">${sign}${dr.pp}pp</div>
            <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);text-align:right;">${_fmtCube(Math.abs(dr.cube))} cu ft</div>
          </div>`;
        }).join('')}
      </div>
    </div>`;
  })()}

  <!-- ③ EXIT IMPACT BANNER -->
  ${(() => {
    const exitCt = isMT ? cc.closing_count_mt : cc.closing_count_st;
    if (!exitCt || exitCt === 0) return '';
    const capRm = isMT ? cc.cap_removed_mt : cc.cap_removed_st;
    const exitSites = (cc.sites || []).filter(c => isMT || (c.close_idx !== undefined ? c.close_idx <= 12 : true));
    return `
    <div style="border:1px solid rgba(239,68,68,.35);background:var(--red-bg);border-radius:4px;padding:12px 16px;margin-bottom:20px;">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:12px;">
        <div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:700;color:var(--red);margin-bottom:4px;">
            ⚡ EXIT IMPACT — ${exitCt} site${exitCt>1?'s':''} closing within ${horizLbl}
          </div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:8px;color:var(--muted);">
            ${_fmtCube(capRm)} cu ft removed · ${_fmtCube(displaced)} cu ft displaced volume to re-route
          </div>
          ${exitSites.length > 0 ? `<div style="margin-top:6px;font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);">
            ${exitSites.slice(0,6).map(c => `<span style="display:inline-block;margin-right:12px;margin-bottom:2px;">${c.site} <span style="color:var(--amber);">${(c.close_date||'').substring(0,7)}</span> · ${_fmtCube(c.capacity)} cap</span>`).join('')}
            ${exitSites.length > 6 ? `<span>+${exitSites.length-6} more</span>` : ''}
          </div>` : ''}
        </div>
        <div style="display:flex;gap:20px;flex-shrink:0;">
          <div style="text-align:center;">
            <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">Existing sites only</div>
            <div style="font-size:22px;font-weight:700;color:${_pctColor(stressPct)};font-family:'IBM Plex Mono',monospace;">${stressPct ?? '—'}%</div>
            <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">if launches delayed</div>
          </div>
          <div style="text-align:center;">
            <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:3px;">With ${openCt} new site${openCt!==1?'s':''}</div>
            <div style="font-size:22px;font-weight:700;color:${_pctColor(adjPct)};font-family:'IBM Plex Mono',monospace;">${adjPct ?? '—'}%</div>
            <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">if on time</div>
          </div>
        </div>
      </div>
    </div>`;
  })()}

  <!-- ④ ROUTING CONFLICTS -->
  ${(() => {
    const conflicts = [];

    // ── Pass 1: merchants at CLOSING sites ──────────────────────────────────
    const closedSiteMerchKeys = new Set(); // track for dedup in pass 2
    for (const [sn, sp] of Object.entries(d.sites)) {
      if (!sp.close_date) continue;
      const seen = new Set();
      for (const h of [sp.st, sp.mt]) {
        for (const m of (h?.merchants || [])) {
          const arrDate = m.week || m.arrival || m.w || '';
          const key = (m.company || '') + '|' + arrDate;
          if (seen.has(key)) continue;
          seen.add(key);
          const cu = (m.cube || 0) > 0 ? m.cube : Math.round((m.pes || 0) * 60);
          if (cu <= 0 && !m.overdue) continue;
          const globalKey = sn + '|' + (m.company || '') + '|' + arrDate;
          closedSiteMerchKeys.add(globalKey);
          if (m.overdue) {
            conflicts.push({ site: sn, region: sp.region || '', company: m.company || '', arrival: arrDate, close_date: sp.close_date, proj_pct: null, type: 'overdue' });
          } else if (arrDate && arrDate > sp.close_date) {
            conflicts.push({ site: sn, region: sp.region || '', company: m.company || '', arrival: arrDate, close_date: sp.close_date, proj_pct: null, type: 'after_close' });
          }
        }
      }
    }

    // ── Pass 2: merchants arriving at sites projected ≥90% ─────────────────
    const seenHighUtil = new Set();
    for (const [sn, sp] of Object.entries(d.sites)) {
      const horizonChecks = [
        { h: sp.st, proj: sp.st?.w13_pct },
        { h: sp.mt, proj: sp.mt?.w26_pct },
      ];
      for (const { h, proj } of horizonChecks) {
        if (!proj || proj < 90) continue;
        for (const m of (h?.merchants || [])) {
          if (m.overdue) continue;
          const cu = (m.cube || 0) > 0 ? m.cube : Math.round((m.pes || 0) * 60);
          if (cu <= 0) continue;
          const arrDate = m.week || m.arrival || m.w || '';
          const globalKey = sn + '|' + (m.company || '') + '|' + arrDate;
          if (closedSiteMerchKeys.has(globalKey)) continue; // already captured above
          if (seenHighUtil.has(globalKey)) continue;
          seenHighUtil.add(globalKey);
          conflicts.push({ site: sn, region: sp.region || '', company: m.company || '', arrival: arrDate, close_date: sp.close_date || '', proj_pct: proj, type: 'high_util' });
        }
      }
    }

    if (!conflicts.length) return '';

    // Sort: overdue → after_close → high_util, then by site name
    const typeOrder = { overdue: 0, after_close: 1, high_util: 2 };
    conflicts.sort((a, b) => {
      const td = (typeOrder[a.type] ?? 3) - (typeOrder[b.type] ?? 3);
      return td !== 0 ? td : a.site.localeCompare(b.site);
    });

    const closingCount  = conflicts.filter(c => c.type !== 'high_util').length;
    const highUtilCount = conflicts.filter(c => c.type === 'high_util').length;
    const subtitle = [
      closingCount  > 0 ? `${closingCount} at closing sites` : '',
      highUtilCount > 0 ? `${highUtilCount} arriving at ≥90% sites` : '',
    ].filter(Boolean).join(' · ');

    const isOpen = _conflictsOpen;
    return `
    <div style="border:1px solid rgba(239,68,68,.3);background:rgba(239,68,68,.04);border-radius:4px;margin-bottom:20px;overflow:hidden;">
      <!-- Collapsed header — always visible -->
      <div onclick="_conflictsOpen=!_conflictsOpen;_renderPlanningPanel(document.getElementById('planningPanel'))"
           style="display:flex;justify-content:space-between;align-items:center;padding:9px 14px;cursor:pointer;user-select:none;"
           onmouseover="this.style.background='rgba(239,68,68,.06)'" onmouseout="this.style.background=''">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <span style="font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:700;color:var(--red);">ROUTING CONFLICTS</span>
          <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);">${subtitle}</span>
          ${conflicts.filter(c=>c.type==='overdue').length > 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(239,68,68,.15);color:var(--red);">${conflicts.filter(c=>c.type==='overdue').length} OVERDUE</span>` : ''}
          ${conflicts.filter(c=>c.type==='after_close').length > 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(245,158,11,.12);color:var(--amber);">${conflicts.filter(c=>c.type==='after_close').length} AFTER CLOSE</span>` : ''}
          ${conflicts.filter(c=>c.type==='high_util').length > 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(245,158,11,.08);color:var(--amber);">${conflicts.filter(c=>c.type==='high_util').length} AT ≥90%</span>` : ''}
        </div>
        <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);">${isOpen ? '▲ collapse' : '▼ expand'}</span>
      </div>
      <!-- Expanded detail -->
      ${isOpen ? `
      <div style="border-top:1px solid rgba(239,68,68,.2);padding:10px 14px 14px;">
        <div style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);margin-bottom:8px;">
          Destination changes must be made in Salesforce / SiteAccess. Use Add Note to annotate pending actions.
        </div>
        <table style="width:100%;border-collapse:collapse;font-family:'IBM Plex Mono',monospace;font-size:10px;">
          <thead><tr style="border-bottom:1px solid rgba(239,68,68,.2);">
            <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">MERCHANT</th>
            <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">SITE</th>
            <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">REGION</th>
            <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">ARRIVAL</th>
            <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">CONTEXT</th>
            <th style="padding:4px 8px;text-align:left;color:var(--muted);font-size:9px;font-weight:500;">ISSUE</th>
            <th style="padding:4px 8px;"></th>
          </tr></thead>
          <tbody>
          ${conflicts.map(c => {
            const safeSite   = c.site.replace(/</g,'&lt;').replace(/>/g,'&gt;');
            const safeCo     = (c.company||'').replace(/</g,'&lt;').replace(/>/g,'&gt;');
            const isHighUtil = c.type === 'high_util';
            const isOverdue  = c.type === 'overdue';
            const rowHover   = isHighUtil ? 'rgba(245,158,11,.06)' : 'rgba(239,68,68,.06)';
            const rowBorder  = isHighUtil ? 'rgba(245,158,11,.1)' : 'rgba(239,68,68,.08)';
            const noteText   = isHighUtil
              ? (c.company||'').replace(/'/g,"\\'") + ' arriving at ' + c.site.replace(/'/g,"\\'") + ' projected ' + c.proj_pct + '% — review destination'
              : (c.company||'').replace(/'/g,"\\'") + ' routing conflict at ' + c.site.replace(/'/g,"\\'") + ' — site closes ' + (c.close_date||'').substring(0,7);
            const noteTarget = c.site.replace(/'/g,"\\'");
            const contextCell = isHighUtil
              ? `<span style="font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;color:var(--red);">${c.proj_pct}%</span><span style="font-size:8px;color:#5a5953;margin-left:3px;">proj</span>`
              : `<span style="font-family:'IBM Plex Mono',monospace;font-size:8px;color:var(--amber);">${(c.close_date||'').substring(0,7)}</span>`;
            const issueBg    = isOverdue ? 'rgba(239,68,68,.15)' : 'rgba(245,158,11,.12)';
            const issueColor = isOverdue ? 'var(--red)' : 'var(--amber)';
            const issueLabel = isOverdue ? 'OVERDUE · CLOSING SITE' : isHighUtil ? 'ARRIVES AT ≥90% SITE' : 'ARRIVES AFTER CLOSE';
            return `<tr style="border-bottom:1px solid ${rowBorder};" onmouseover="this.style.background='${rowHover}'" onmouseout="this.style.background=''">
              <td style="padding:5px 8px;color:var(--text);font-weight:500;">${safeCo}</td>
              <td style="padding:5px 8px;color:var(--amber);">${safeSite}</td>
              <td style="padding:5px 8px;color:var(--muted);font-size:9px;">${c.region}</td>
              <td style="padding:5px 8px;color:${isOverdue?'var(--red)':'var(--text)'};">${isOverdue?'OVERDUE':_fmtDate(c.arrival)}</td>
              <td style="padding:5px 8px;">${contextCell}</td>
              <td style="padding:5px 8px;">
                <span style="font-size:8px;padding:1px 5px;border-radius:2px;background:${issueBg};color:${issueColor};">${issueLabel}</span>
              </td>
              <td style="padding:5px 8px;">
                <button onclick="openAdminNotesFor('${noteTarget}','action','${noteText}')"
                  style="font-family:'IBM Plex Mono',monospace;font-size:9px;padding:2px 8px;background:none;border:1px solid #2a2a27;color:#5a5953;border-radius:2px;cursor:pointer;"
                  onmouseover="this.style.borderColor='var(--blue)';this.style.color='var(--blue)'"
                  onmouseout="this.style.borderColor='#2a2a27';this.style.color='#5a5953'">Add Note</button>
              </td>
            </tr>`;
          }).join('')}
          </tbody>
        </table>
      </div>` : ''}
    </div>`;
  })()}

  <!-- ⑤ REGIONAL BREAKDOWN — click a card for full detail -->
  <div style="margin-bottom:24px;">
    <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;text-transform:uppercase;margin-bottom:10px;">Regional Breakdown · click a card for full detail</div>
    <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:8px;">
    ${Object.entries(d.regions).sort((a,b) => {
        const pa = isMT ? b[1].w26_pct : b[1].w13_pct;
        const pb = isMT ? a[1].w26_pct : a[1].w13_pct;
        return pa - pb;
      }).map(([reg, rv]) => {
        const rPct       = isMT ? rv.w26_pct : rv.w13_pct;
        const rNow       = rv.current_pct;
        const delta      = Math.round((rPct - rNow) * 10) / 10;
        const closingCt  = isMT ? rv.closing_count_mt : rv.closing_count_st;
        const openingCt  = (isMT ? (cc.opening_sites_mt||[]) : (cc.opening_sites_st||[]))
          .filter(l => l.region === reg && l.location_type !== 'Hub').length;
        const isTransition = closingCt > 0 && openingCt > 0;
        const borderColor  = isTransition ? 'rgba(245,158,11,.3)' : 'var(--border)';
        return `<div style="background:var(--panel2);border:1px solid ${borderColor};border-radius:4px;overflow:hidden;transition:border-color .15s;">
          <div onclick="_openRegionModal('${reg.replace(/'/g, "\\'")}')"
               style="padding:10px 14px;cursor:pointer;user-select:none;"
               onmouseover="this.parentElement.style.borderColor=_pctColor(${rPct})" onmouseout="this.parentElement.style.borderColor='${borderColor}'">
            <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:6px;">
              <div style="display:flex;align-items:center;gap:6px;">
                <span style="font-family:'IBM Plex Mono',monospace;font-size:11px;font-weight:600;color:var(--text);">${reg}</span>
                ${isTransition ? `<span style="font-size:9px;padding:1px 5px;border-radius:2px;background:rgba(245,158,11,.12);color:var(--amber);font-family:'IBM Plex Mono',monospace;font-weight:500;">⚡ TRANSITION</span>` : ''}
              </div>
              <div style="display:flex;align-items:center;gap:8px;">
                <span style="font-family:'IBM Plex Mono',monospace;font-size:8px;color:var(--muted);">${rv.site_count} sites</span>
                <span style="font-size:9px;color:var(--muted);">↗</span>
              </div>
            </div>
            ${_utilBar(rPct)}
            <div style="display:flex;justify-content:space-between;margin-top:6px;align-items:center;">
              <span style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">Now ${rNow}% → <span style="color:${_pctColor(rPct)};font-weight:500;">${rPct}%</span></span>
              <div style="display:flex;gap:6px;align-items:center;">
                ${closingCt > 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(245,158,11,.12);color:var(--amber);font-family:'IBM Plex Mono',monospace;">↘ ${closingCt} exit${closingCt>1?'s':''}</span>` : ''}
                ${openingCt > 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(16,185,129,.1);color:var(--green);font-family:'IBM Plex Mono',monospace;">↗ ${openingCt} launch${openingCt>1?'es':''}</span>` : ''}
                ${delta > 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(239,68,68,.1);color:var(--red);font-family:'IBM Plex Mono',monospace;">+${delta}pp</span>` : delta < 0 ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(16,185,129,.1);color:var(--green);font-family:'IBM Plex Mono',monospace;">${delta}pp</span>` : ''}
              </div>
            </div>
          </div>
        </div>`;
      }).join('')}
    </div>
  </div>

  <!-- ⑥ LAUNCH RISK — SFN + SIC only -->
  ${(() => {
    const sfnSic = openSites.filter(lc => ['SFN', 'SIC'].includes(lc.location_type || ''))
      .sort((a,b) => (a.open_date||'').localeCompare(b.open_date||''));
    const sfnSicCap = sfnSic.reduce((s, lc) => s + (lc.cuft || 0), 0);
    return `<div style="margin-bottom:24px;">
    <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.5px;text-transform:uppercase;margin-bottom:10px;">
      SFN + SIC Launches in this Horizon · ${sfnSic.length} sites · +${_fmtCube(sfnSicCap)} capacity
      ${stressPct && adjPct ? `<span style="margin-left:12px;color:var(--amber);">Delay risk: ${adjPct}% → ${stressPct}% (+${Math.round((stressPct-adjPct)*10)/10}pp)</span>` : ''}
    </div>
    ${sfnSic.length === 0
      ? `<div style="color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:9px;padding:12px 0;">No SFN/SIC launches in this horizon.</div>`
      : `<div style="border:1px solid var(--border);border-radius:4px;overflow:hidden;">
          <table style="width:100%;border-collapse:collapse;font-family:'IBM Plex Mono',monospace;font-size:10px;">
            <thead><tr style="background:var(--panel2);border-bottom:1px solid var(--border);">
              <th style="padding:7px 12px;text-align:left;color:var(--muted);font-weight:500;font-size:9px;">SITE</th>
              <th style="padding:7px 12px;text-align:left;color:var(--muted);font-weight:500;font-size:9px;">TYPE</th>
              <th style="padding:7px 12px;text-align:left;color:var(--muted);font-weight:500;font-size:9px;">REGION</th>
              <th style="padding:7px 12px;text-align:left;color:var(--muted);font-weight:500;font-size:9px;">OPENS</th>
              <th style="padding:7px 12px;text-align:right;color:var(--muted);font-weight:500;font-size:9px;">CAPACITY</th>
              <th style="padding:7px 12px;text-align:left;color:var(--muted);font-weight:500;font-size:9px;">RISK IF DELAYED</th>
            </tr></thead>
            <tbody>
            ${sfnSic.map(lc => {
              const siteFrac = newCap > 0 ? lc.cuft / newCap : 0;
              const singleImpact = stressPct && adjPct ? Math.round((stressPct - adjPct) * siteFrac * 10) / 10 : null;
              return `<tr style="border-bottom:1px solid var(--border);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
                <td style="padding:7px 12px;color:var(--text);font-weight:500;">${lc.site.replace(/</g,'&lt;')}</td>
                <td style="padding:7px 12px;"><span style="font-size:9px;padding:2px 6px;border-radius:2px;background:${lc.location_type==='SIC'?'rgba(139,92,246,.15)':'rgba(34,197,94,.12)'};color:${lc.location_type==='SIC'?'#a78bfa':'#4ade80'};">${lc.location_type}</span></td>
                <td style="padding:7px 12px;color:var(--muted);">${lc.region}</td>
                <td style="padding:7px 12px;color:var(--text);">${_fmtDate(lc.open_date)}</td>
                <td style="padding:7px 12px;text-align:right;color:var(--green);">+${_fmtCube(lc.cuft)}</td>
                <td style="padding:7px 12px;">
                  ${singleImpact !== null && singleImpact > 0
                    ? `<span style="color:var(--amber);font-size:8px;">+${singleImpact}pp to network</span>`
                    : '<span style="color:var(--muted);font-size:8px;">—</span>'}
                </td>
              </tr>`;
            }).join('')}
            </tbody>
          </table>
        </div>`
    }
  </div>`;
  })()}

  `;

  el.innerHTML = html;

  // Keep FTS table in sync if visible
  if (typeof _renderFtsTable === 'function') requestAnimationFrame(_renderFtsTable);
}

// ── Pipeline Summary Panel (lives in Forecast & Pipeline tab) ─────────────────
let _pipeSummaryView = 'st';

async function buildPipelineSummaryPanel(forceRefresh = false) {
  const el = document.getElementById('planPipelineSummaryContainer');
  if (!el) return;
  if (!_planData || forceRefresh) {
    if (_planFetching) return;
    _planFetching = true;
    el.innerHTML = `<div style="padding:32px;text-align:center;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:9px;">
      <div class="spinner" style="margin:0 auto 12px;"></div>Loading pipeline data…</div>`;
    try {
      const r = await fetch('/api/planning');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      _planData = await r.json();
    } catch (e) {
      el.innerHTML = `<div style="padding:16px;color:var(--red);font-family:'IBM Plex Mono',monospace;font-size:9px;">Failed: ${e.message}</div>`;
      _planFetching = false;
      return;
    }
    _planFetching = false;
  }
  _renderPipelineSummary(el);
}

function _renderPipelineSummary(el) {
  const d    = _planData;
  const isMT = _pipeSummaryView === 'mt';
  const horizLbl = isMT ? '3–6 months' : '0–3 months';

  // Build pipeline maps
  const pipeByRegion = {};
  const pipeByWeek   = {};
  for (const [sn, sp] of Object.entries(d.sites)) {
    const h = isMT ? sp.mt : sp.st;
    for (const m of (h.merchants || [])) {
      if (m.overdue) continue;
      const cube = m.cube || 0;
      const pes  = m.pes  || 0;
      if (cube <= 0 && pes <= 0) continue;
      const reg = sp.region || 'Unknown';
      if (!pipeByRegion[reg]) pipeByRegion[reg] = { cube: 0, count: 0, merchants: [] };
      const effCube = cube || Math.round(pes * 60);
      pipeByRegion[reg].cube  += effCube;
      pipeByRegion[reg].count += 1;
      const wk = m.week || m.arrival || m.w || '';
      const entry = { company: m.company, site: sn, region: reg, cube: effCube, stage: m.stage, pes, week: wk };
      pipeByRegion[reg].merchants.push(entry);
      if (!pipeByWeek[wk]) pipeByWeek[wk] = [];
      pipeByWeek[wk].push(entry);
    }
  }
  const pipeWeeks      = Object.keys(pipeByWeek).filter(Boolean).sort().slice(0, 13);
  const totalPipeCube  = Object.values(pipeByRegion).reduce((s, r) => s + r.cube, 0);
  const totalPipeCount = Object.values(pipeByRegion).reduce((s, r) => s + r.count, 0);

  el.innerHTML = `
  <div style="display:flex;align-items:center;gap:8px;margin-bottom:16px;flex-wrap:wrap;">
    <button onclick="_pipeSummaryView='st';_renderPipelineSummary(document.getElementById('planPipelineSummaryContainer'))"
      style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;padding:4px 14px;border-radius:3px;cursor:pointer;border:1px solid var(--border);
             background:${!isMT?'var(--blue)':'var(--panel2)'};color:${!isMT?'#fff':'var(--muted)'};">0–3 months</button>
    <button onclick="_pipeSummaryView='mt';_renderPipelineSummary(document.getElementById('planPipelineSummaryContainer'))"
      style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;padding:4px 14px;border-radius:3px;cursor:pointer;border:1px solid var(--border);
             background:${isMT?'var(--blue)':'var(--panel2)'};color:${isMT?'#fff':'var(--muted)'};">3–6 months</button>
    <span style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-left:4px;">
      ${totalPipeCount} merchants · ${_fmtCube(totalPipeCube)} cu ft · ${horizLbl} horizon
    </span>
    <button onclick="buildPipelineSummaryPanel(true)" style="margin-left:auto;font-family:'IBM Plex Mono',monospace;font-size:9px;padding:4px 10px;border:1px solid var(--border);border-radius:3px;background:var(--panel2);color:var(--muted);cursor:pointer;">↻ Refresh</button>
  </div>

  <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;">

    <!-- By region -->
    <div>
      <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;margin-bottom:8px;">BY REGION · click to see merchants</div>
      <div style="border:1px solid var(--border);border-radius:4px;overflow:hidden;">
        ${Object.entries(pipeByRegion).sort((a,b) => b[1].cube - a[1].cube).map(([reg, rv]) => {
          const barW  = totalPipeCube > 0 ? Math.round(rv.cube / totalPipeCube * 100) : 0;
          const rcaId = 'pspr-' + _safeId(reg);
          return `<div style="border-bottom:1px solid var(--border);">
            <div onclick="_planToggle('${rcaId}')" style="padding:8px 12px;cursor:pointer;user-select:none;"
                 onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
              <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:5px;">
                <span style="font-family:'IBM Plex Mono',monospace;font-size:11px;font-weight:600;color:var(--text);">${reg}</span>
                <div style="display:flex;align-items:center;gap:8px;">
                  <div>
                    <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:var(--blue);">${_fmtCube(rv.cube)}</span>
                    <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);margin-left:6px;">${rv.count} merchants</span>
                  </div>
                  <span id="${rcaId}-caret" style="font-size:9px;color:var(--muted);">${_rcaC(rcaId)}</span>
                </div>
              </div>
              <div style="display:flex;align-items:center;gap:8px;">
                <div style="flex:1;height:5px;background:var(--panel);border-radius:2px;overflow:hidden;">
                  <div style="width:${barW}%;height:100%;background:var(--blue);border-radius:2px;"></div>
                </div>
                <span style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;min-width:32px;text-align:right;">${barW}%</span>
              </div>
            </div>
            <div id="${rcaId}" style="display:${_rcaD(rcaId)};border-top:1px solid var(--border);max-height:280px;overflow-y:auto;">
              ${_rcaMerchantTable(rv.merchants)}
            </div>
          </div>`;
        }).join('')}
      </div>
    </div>

    <!-- By week -->
    <div>
      <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-weight:500;letter-spacing:.4px;margin-bottom:8px;">ARRIVAL SCHEDULE · click to see merchants</div>
      <div style="border:1px solid var(--border);border-radius:4px;overflow:hidden;">
        ${pipeWeeks.length === 0
          ? `<div style="padding:16px;font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">No future pipeline in this horizon.</div>`
          : pipeWeeks.map((wk, wi) => {
              const entries = (pipeByWeek[wk] || []);
              const sorted  = [...entries].sort((a,b) => (b.cube||0) - (a.cube||0));
              const wkCube  = entries.reduce((s, m) => s + (m.cube || 0), 0);
              const top3    = sorted.slice(0, 3);
              const rcaId   = 'pspw-' + wi;
              return `<div style="border-bottom:1px solid var(--border);">
                <div onclick="_planToggle('${rcaId}')" style="padding:8px 12px;cursor:pointer;user-select:none;"
                     onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
                  <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:4px;">
                    <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:var(--text);">${_fmtDate(wk)}</span>
                    <div style="display:flex;align-items:center;gap:8px;">
                      <div>
                        <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:500;color:var(--blue);">${_fmtCube(wkCube)}</span>
                        <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:var(--muted);margin-left:5px;">${entries.length} merchant${entries.length!==1?'s':''}</span>
                      </div>
                      <span id="${rcaId}-caret" style="font-size:9px;color:var(--muted);">${_rcaC(rcaId)}</span>
                    </div>
                  </div>
                  <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
                    ${top3.map(m => (m.company||'').replace(/</g,'&lt;')).join(' · ')}${entries.length > 3 ? ` +${entries.length-3} more` : ''}
                  </div>
                </div>
                <div id="${rcaId}" style="display:${_rcaD(rcaId)};border-top:1px solid var(--border);max-height:280px;overflow-y:auto;">
                  ${_rcaMerchantTable(sorted)}
                </div>
              </div>`;
            }).join('')}
      </div>
    </div>

  </div>`;
}
