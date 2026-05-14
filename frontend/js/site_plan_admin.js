/**
 * site_plan_admin.js
 * ──────────────────
 * Admin-only Site Plan editor.
 * Loads Site Plan.xlsx data, allows inline editing, and writes changes back
 * through POST /api/admin/site-plan/update → rebuilds site_forecast.json.
 */

let _spData      = null;   // full rows from /api/admin/site-plan
let _spFiltered  = [];     // currently displayed rows
let _spSearch    = '';
let _spStatus    = '';
let _spRegion    = '';
let _spEditing   = null;   // site_name being edited

// ── Open / close overlay ──────────────────────────────────────────────────────
async function openSitePlanAdmin() {
  const overlay = document.getElementById('sitePlanAdminOverlay');
  if (!overlay) return;
  overlay.style.display = 'flex';
  await _spLoad();
}

function closeSitePlanAdmin() {
  const overlay = document.getElementById('sitePlanAdminOverlay');
  if (overlay) overlay.style.display = 'none';
  _spEditing = null;
}

// ── Data load ─────────────────────────────────────────────────────────────────
async function _spLoad() {
  const container = document.getElementById('spTableContainer');
  if (!container) return;
  container.innerHTML = `<div style="padding:40px;text-align:center;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:10px;"><div class="spinner" style="margin:0 auto 12px;"></div>Loading Site Plan…</div>`;
  try {
    const r = await fetch('/api/admin/site-plan');
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const json = await r.json();
    _spData = json.sites || [];
    _spApplyFilter();
  } catch (e) {
    container.innerHTML = `<div style="padding:24px;color:var(--red);font-family:'IBM Plex Mono',monospace;font-size:10px;">Failed to load: ${e.message}</div>`;
  }
}

// ── Filter helpers ────────────────────────────────────────────────────────────
function _spApplyFilter() {
  const q  = (_spSearch || '').toLowerCase();
  const st = _spStatus;
  const rg = _spRegion;
  _spFiltered = (_spData || []).filter(s => {
    if (st && s.status !== st) return false;
    if (rg && s.region  !== rg) return false;
    if (q && !s.site_name.toLowerCase().includes(q) &&
             !(s.airport_code || '').toLowerCase().includes(q)) return false;
    return true;
  });
  _spRenderTable();
}

function _spOnSearch(v) { _spSearch = v; _spApplyFilter(); }
function _spOnStatus(v) { _spStatus = v; _spApplyFilter(); }
function _spOnRegion(v) { _spRegion = v; _spApplyFilter(); }

// ── Status colour ─────────────────────────────────────────────────────────────
function _spStatusColor(s) {
  if (s === 'Closed')       return '#f87171';
  if (s === 'To be Closed') return '#f59e0b';
  if (s === 'New Launch')   return '#6ab7ff';
  return '#6ee7b7';
}

// ── Table render ──────────────────────────────────────────────────────────────
function _spRenderTable() {
  const container = document.getElementById('spTableContainer');
  if (!container) return;

  // Build unique region list for filter
  const regions  = [...new Set((_spData||[]).map(s => s.region).filter(Boolean))].sort();
  const statuses = ['Existing','New Launch','To be Closed','Closed'];

  const statusSel = document.getElementById('spFilterStatus');
  if (statusSel && !statusSel._populated) {
    statuses.forEach(s => { const o = document.createElement('option'); o.value=s; o.textContent=s; statusSel.appendChild(o); });
    statusSel._populated = true;
  }
  const regionSel = document.getElementById('spFilterRegion');
  if (regionSel && !regionSel._populated) {
    regions.forEach(r => { const o = document.createElement('option'); o.value=r; o.textContent=r; regionSel.appendChild(o); });
    regionSel._populated = true;
  }

  if (!_spFiltered.length) {
    container.innerHTML = `<div style="padding:24px;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:10px;text-align:center;">No sites match.</div>`;
    return;
  }

  const rows = _spFiltered.map(s => {
    const isEdit = _spEditing === s.site_name;
    const sc     = _spStatusColor(s.status);
    const f      = n => !n ? '—' : n;
    if (isEdit) return _spEditRow(s);
    const safeName = s.site_name.replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;');
    return `<tr id="sp-row-${CSS.escape(s.site_name)}"
              data-sp-name="${safeName}"
              onclick="_spOpenEdit(this.dataset.spName)"
              style="cursor:pointer;border-bottom:1px solid #1e1e1c;"
              onmouseover="this.style.background='#1a1a18'" onmouseout="this.style.background=''">
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;font-weight:500;color:#e8e6e1;white-space:nowrap;">${s.site_name.replace(/</g,'&lt;')}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:#6ab7ff;">${s.airport_code||'—'}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:${sc};">${s.status}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:var(--muted);">${s.region||'—'}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:var(--muted);">${s.site_type||'—'}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;text-align:right;">${s.sqft>0?(s.sqft/1000).toFixed(0)+'k':'—'}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;text-align:right;">${s.cuft>0?(s.cuft/1000).toFixed(0)+'k':'—'}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:var(--muted);">${f(s.open_date)}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:${s.close_date?'#f59e0b':'var(--muted)'};">${f(s.close_date)}</td>
      <td style="padding:7px 10px;font-size:9px;font-family:'IBM Plex Mono',monospace;color:var(--muted);max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${(s.notes||'').replace(/"/g,'&quot;')}">${s.notes||'—'}</td>
    </tr>`;
  }).join('');

  container.innerHTML = `
    <div style="font-size:9px;color:var(--muted);font-family:'IBM Plex Mono',monospace;padding:0 0 8px;">
      ${_spFiltered.length} of ${(_spData||[]).length} sites · click a row to edit
    </div>
    <div style="overflow:auto;max-height:calc(100vh - 220px);">
    <table style="width:100%;border-collapse:collapse;font-size:9px;">
      <thead style="position:sticky;top:0;z-index:2;">
        <tr style="background:#0c0c0b;border-bottom:2px solid #2a2a27;">
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">SITE NAME</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">AIRPORT</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">STATUS</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">REGION</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">TYPE</th>
          <th style="padding:7px 10px;text-align:right;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">SQ FT</th>
          <th style="padding:7px 10px;text-align:right;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">CU FT</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">OPEN</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">CLOSE</th>
          <th style="padding:7px 10px;text-align:left;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:8px;font-weight:500;letter-spacing:.5px;">NOTES</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
    </div>`;
}

// ── Inline edit row ───────────────────────────────────────────────────────────
function _spOpenEdit(siteName) {
  _spEditing = siteName;
  _spRenderTable();
  // Scroll to edit row
  setTimeout(() => {
    const row = document.getElementById('sp-row-' + CSS.escape(siteName));
    if (row) row.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, 50);
}

function _spCancelEdit() {
  _spEditing = null;
  _spRenderTable();
}

function _spEditRow(s) {
  const locTypes = ['SFN','SIC','Hub','Sort Center','LTS'];
  const regions  = [...new Set((_spData||[]).map(x=>x.region).filter(Boolean))].sort();
  const isRed    = (s.status === 'Closed');
  const safeName = s.site_name.replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;');
  return `<tr id="sp-row-${CSS.escape(s.site_name)}" data-sp-name="${safeName}" style="background:#131311;border-bottom:2px solid var(--blue);">
    <td colspan="10" style="padding:0;">
      <div style="padding:16px 20px;">
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:600;color:#e8e6e1;margin-bottom:14px;">${s.site_name.replace(/</g,'&lt;')} <span style="font-weight:400;color:var(--muted);">· editing</span></div>
        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px;margin-bottom:14px;">

          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">SQ FT (SB Utilized)</div>
            <input id="sp-sqft" type="number" value="${s.sqft||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">ESTIMATED CU FT</div>
            <input id="sp-cuft" type="number" value="${s.cuft||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">OPEN DATE</div>
            <input id="sp-open_date" type="date" value="${s.open_date||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">CLOSE DATE</div>
            <input id="sp-close_date" type="date" value="${s.close_date||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">CONTRACTUAL END</div>
            <input id="sp-contractual_end_date" type="date" value="${s.contractual_end_date||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">LAUNCH CONTRACT BY</div>
            <input id="sp-launch_contract_date" type="date" value="${s.launch_contract_date||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">AIRPORT CODE</div>
            <input id="sp-airport_code" type="text" value="${s.airport_code||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">FC ID</div>
            <input id="sp-fc_id" type="number" value="${s.fc_id||''}" style="${_spInputStyle()}">
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">LOCATION TYPE</div>
            <select id="sp-location_type" style="${_spInputStyle()}">
              ${locTypes.map(t=>`<option value="${t}"${t===s.site_type?' selected':''}>${t}</option>`).join('')}
            </select>
          </label>
          <label style="display:block;">
            <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">REGION</div>
            <select id="sp-region" style="${_spInputStyle()}">
              ${regions.map(r=>`<option value="${r}"${r===s.region?' selected':''}>${r}</option>`).join('')}
            </select>
          </label>
        </div>

        <label style="display:block;margin-bottom:12px;">
          <div style="font-size:8px;color:var(--muted);font-family:'IBM Plex Mono',monospace;margin-bottom:4px;letter-spacing:.4px;">NOTES</div>
          <textarea id="sp-notes" rows="2" style="${_spInputStyle()}width:100%;resize:vertical;">${s.notes||''}</textarea>
        </label>

        <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;">
          <label style="display:flex;align-items:center;gap:6px;cursor:pointer;user-select:none;">
            <input id="sp-is_closed" type="checkbox" ${isRed?'checked':''} style="width:14px;height:14px;accent-color:#f87171;">
            <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:#f87171;">Mark as Closed (sets red font in xlsx)</span>
          </label>
          <div style="margin-left:auto;display:flex;gap:8px;">
            <button onclick="_spCancelEdit()"
              style="font-family:'IBM Plex Mono',monospace;font-size:9px;padding:6px 14px;border:1px solid #333;border-radius:3px;background:var(--panel2);color:var(--muted);cursor:pointer;">
              Cancel
            </button>
            <button onclick="_spSave(this.closest('tr').dataset.spName)"
              id="spSaveBtn"
              style="font-family:'IBM Plex Mono',monospace;font-size:9px;padding:6px 18px;border:none;border-radius:3px;background:var(--blue);color:#fff;cursor:pointer;font-weight:500;">
              Save to Site Plan.xlsx
            </button>
          </div>
        </div>
        <div id="spSaveStatus" style="font-family:'IBM Plex Mono',monospace;font-size:9px;margin-top:8px;min-height:16px;"></div>
      </div>
    </td>
  </tr>`;
}

function _spInputStyle() {
  return `width:100%;background:#0c0c0b;border:1px solid #333;border-radius:3px;padding:6px 8px;font-family:'IBM Plex Mono',monospace;font-size:9px;color:#e8e6e1;`;
}

// ── Save ──────────────────────────────────────────────────────────────────────
async function _spSave(siteName) {
  const btn = document.getElementById('spSaveBtn');
  const msg = document.getElementById('spSaveStatus');
  if (btn) { btn.disabled = true; btn.textContent = 'Saving…'; }

  const getVal = id => { const el = document.getElementById(id); return el ? el.value : null; };
  const getStr = id => { const v = getVal(id); return v === null ? null : v.trim() || null; };
  const getNum = id => { const v = getStr(id); return v ? parseInt(v, 10) : null; };
  const getCb  = id => { const el = document.getElementById(id); return el ? el.checked : null; };
  // Date inputs: empty string "" means "clear the date" (distinct from null = don't touch)
  const getDate = id => { const v = getVal(id); return v === null ? null : v.trim() || ""; };

  const body = {
    site_name:             siteName,
    sqft:                  getNum('sp-sqft'),
    cuft:                  getNum('sp-cuft'),
    open_date:             getDate('sp-open_date'),
    close_date:            getDate('sp-close_date'),
    contractual_end_date:  getDate('sp-contractual_end_date'),
    launch_contract_date:  getDate('sp-launch_contract_date'),
    airport_code:          getStr('sp-airport_code'),
    fc_id:                 getNum('sp-fc_id'),
    location_type:         getStr('sp-location_type'),
    region:                getStr('sp-region'),
    notes:                 (document.getElementById('sp-notes') || {}).value ?? null,
    is_closed:             getCb('sp-is_closed'),
  };

  try {
    const r = await fetch('/api/admin/site-plan/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await r.json();
    if (!r.ok) throw new Error(json.detail || `HTTP ${r.status}`);

    if (msg) {
      msg.style.color = '#6ee7b7';
      msg.textContent = `Saved. Rebuilt: ${json.rebuilt?.launches} launches, ${json.rebuilt?.closing_2026} closing 2026. Reloading…`;
    }
    _spEditing = null;
    // Reload authoritative data from server to get correct derived status
    await _spLoad();
  } catch (e) {
    if (msg) { msg.style.color = '#f87171'; msg.textContent = `Error: ${e.message}`; }
    if (btn) { btn.disabled = false; btn.textContent = 'Save to Site Plan.xlsx'; }
  }
}
