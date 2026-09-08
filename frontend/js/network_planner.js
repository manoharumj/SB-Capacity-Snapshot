/**
 * network_planner.js — Network Planner (Phases 1 + 2 + Glide path)
 * ─────────────────────────────────────────────────────────────────
 * Phase 1: month-over-month baseline — network/region trajectory chart +
 *          site × month status heat grid.
 * Phase 2: scenario builder — stack launch / exit / move / resize
 *          interventions, simulate against the baseline, overlay
 *          scenario-vs-baseline on the chart and heat grid, and save/load.
 * Glide path: per-site PE table (Total PE / Free PE / Expansion stepper /
 *          Contract) with a Loc-Cube-Util% ↔ PE% metric toggle, region
 *          filter, and expandable per-merchant PE drill-down grouped
 *          Pipeline / Existing / From-exits. The expansion stepper adds PE
 *          capacity live and registers a resize intervention.
 *
 * Auto-rebalance + action queue/timeline arrive in Phase 3. Self-contained;
 * reuses REGION_COLORS / TOOLTIP_DEFAULTS from charts.js when present.
 */
(function () {
  'use strict';

  let _np       = null;          // /api/planner/baseline payload
  let _building = false;
  let _sort     = 'peak';        // heat-grid row order: 'peak' | 'name'
  let _chart    = null;          // Chart.js instance (owned locally)
  let _view     = 'baseline';    // 'baseline' | 'scenario'

  // scenario builder state
  let _ivs      = [];            // list of intervention dicts
  let _result   = null;          // /api/planner/simulate payload
  let _relief   = null;          // /api/planner/auto-rebalance payload
  let _saved    = [];            // saved scenarios
  let _loadedId = null;          // id of the currently-loaded saved scenario
  let _form     = { type: 'move' };
  let _merchants = {};           // site -> [{user_id, company, current_loc_cube}]

  // glide-path (PE view) state
  let _mode     = 'heat';        // per-site view: 'heat' | 'glide'
  let _metric   = 'loc';         // glide cell metric: 'loc' (Loc Cube Util%) | 'pe' (PE%)
  let _gp       = null;          // /api/planner/glidepath payload
  let _gpMerch  = {};            // site -> /api/planner/glidepath/merchants payload
  let _gpExp    = {};            // site -> added PE via the expansion stepper
  let _gpOpen   = {};            // site -> row-expanded bool
  let _gpRegion = '';            // region filter ('' = all)
  let _group    = 'flat';        // row grouping: 'flat' | 'region' (drill-down)
  let _regionOpen = {};          // region -> expanded bool (region drill-down)
  const _EXP_STEP = 250;         // PE per +/- click on the expansion stepper

  window.buildNetworkPlanner = function () {
    if (_building) return;
    _building = true;
    const root = document.getElementById('networkPlannerRoot');
    if (!root) { _building = false; return; }
    if (_np) { _render(root); _building = false; return; }
    Promise.all([
      fetch('/api/planner/baseline').then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }),
      fetch('/api/planner/scenarios').then(r => r.ok ? r.json() : { scenarios: [] }).catch(() => ({ scenarios: [] })),
    ]).then(([base, sc]) => {
      _np = base; _saved = (sc && sc.scenarios) || [];
      _render(root);
    }).catch(err => {
      root.innerHTML = `<div style="text-align:center;padding:40px;color:var(--red,#ef4444);">
        Failed to load /api/planner/baseline: ${_esc(String(err))}</div>`;
    }).finally(() => { _building = false; });
  };

  // ── helpers ─────────────────────────────────────────────────────────────
  function _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g,
      c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function _pct(v) { return (v == null || isNaN(v)) ? '—' : Number(v).toFixed(1) + '%'; }
  function _num(v) { return (v == null || isNaN(v)) ? '—' : Math.round(v).toLocaleString(); }

  const STATUS_COLORS = {
    'At Risk': '#ef4444', 'Watch': '#f59e0b', 'On Track': '#22c55e',
    'Needs Fill': '#3b82f6', 'Unknown': '#6b7280',
  };
  const _statusColor = s => STATUS_COLORS[s] || '#6b7280';
  const _maxUtil = series => (series || []).reduce((m, p) => Math.max(m, p.util_pct || 0), 0);
  const _months = () => (_np && _np.months) || [];
  const _sitesObj = () => (_np && _np.sites) || {};

  // ── main render ───────────────────────────────────────────────────────────
  function _render(root) {
    const months = _months();
    if (!months.length) {
      root.innerHTML = `<div class="np-wrap">${_head()}
        <div class="np-card"><div style="padding:40px;text-align:center;color:#8a8880;">
        No projection data. gastank_v3.xlsx is missing or empty — run
        <code>python -m backend.build_gastank_v2</code> to populate it.</div></div></div>${_styles()}`;
      return;
    }
    root.innerHTML = `
      <div class="np-wrap">
        ${_head()}
        ${_scenarioCard()}
        ${_reliefCard()}
        <div class="np-card">
          <div class="np-h">Utilization trajectory
            <span class="np-sub" id="npChartSub"></span>
            <span class="np-sortbtns">
              <button class="np-sb ${_view === 'baseline' ? 'on' : ''}" data-view="baseline">Baseline</button>
              <button class="np-sb ${_view === 'scenario' ? 'on' : ''}" data-view="scenario" ${_result ? '' : 'disabled'}>Scenario</button>
            </span>
          </div>
          <div style="position:relative;height:340px;"><canvas id="npTrajectory"></canvas></div>
        </div>
        <div class="np-card">
          <div class="np-h">Per-site projection
            <span class="np-sub" id="npGridSub"></span>
            <span class="np-sortbtns">
              <button class="np-sb ${_mode === 'heat' ? 'on' : ''}" data-mode="heat">Heat grid</button>
              <button class="np-sb ${_mode === 'glide' ? 'on' : ''}" data-mode="glide">Glide path</button>
            </span>
          </div>
          <div class="np-ctrls" ${_mode === 'glide' ? '' : 'style="display:none;"'}>
            <span class="np-seg">
              <button class="np-sb ${_metric === 'loc' ? 'on' : ''}" data-metric="loc">Loc Cube Util%</button>
              <button class="np-sb ${_metric === 'pe' ? 'on' : ''}" data-metric="pe">PE%</button>
            </span>
            <select class="np-in" id="npRegionFilter" style="width:150px;">
              <option value="">All regions</option>
              ${Object.keys((_gp && _gp.regions) || (_np && _np.regions) || {}).sort()
                .map(r => `<option value="${_esc(r)}" ${r === _gpRegion ? 'selected' : ''}>${_esc(r)}</option>`).join('')}
            </select>
            <span class="np-seg">
              <button class="np-sb ${_group === 'flat' ? 'on' : ''}" data-group="flat">Flat</button>
              <button class="np-sb ${_group === 'region' ? 'on' : ''}" data-group="region">By region</button>
            </span>
            <span class="np-spacer"></span>
            <span class="np-seg">
              <button class="np-sb ${_sort === 'peak' ? 'on' : ''}" data-sort="peak">Peak</button>
              <button class="np-sb ${_sort === 'name' ? 'on' : ''}" data-sort="name">A&ndash;Z</button>
            </span>
          </div>
          <div class="np-ctrls" ${_mode === 'heat' ? '' : 'style="display:none;"'}>
            <span class="np-seg">
              <button class="np-sb ${_group === 'flat' ? 'on' : ''}" data-group="flat">Flat</button>
              <button class="np-sb ${_group === 'region' ? 'on' : ''}" data-group="region">By region</button>
            </span>
            <span class="np-spacer"></span>
            <span class="np-seg">
              <button class="np-sb ${_sort === 'peak' ? 'on' : ''}" data-sort="peak">Peak</button>
              <button class="np-sb ${_sort === 'name' ? 'on' : ''}" data-sort="name">A&ndash;Z</button>
            </span>
          </div>
          <div class="np-grid-scroll" id="npGrid"></div>
        </div>
      </div>
      ${_styles()}
    `;
    _bindShell(root);
    _renderForm();
    _renderIvList();
    _renderView();
  }

  function _head() {
    const gen = (_np && _np.generated_at) || '';
    const n   = (_np && _np.site_count) || 0;
    const h   = (_np && _np.horizon_months) || Math.max(0, _months().length - 1);
    return `<div class="np-head">
      <div><div class="np-title">Network Planner</div>
        <div class="np-meta">${_esc(gen)} &middot; ${n} sites &middot; ${h}-month horizon</div></div>
      <div class="np-note">Baseline + scenario modelling &middot; auto-rebalance coming next</div>
    </div>`;
  }

  // ── scenario builder card ─────────────────────────────────────────────────
  function _scenarioCard() {
    const savedOpts = _saved.map(s =>
      `<option value="${_esc(s.id)}" ${s.id === _loadedId ? 'selected' : ''}>${_esc(s.name)}</option>`).join('');
    return `<div class="np-card">
      <div class="np-h">Scenario builder
        <span class="np-sub">— stack launch / exit / move / resize, then run</span></div>
      <div class="np-form" id="npFormFields"></div>
      <div class="np-ivlist" id="npIvList"></div>
      <div class="np-actions">
        <button class="np-btn primary" id="npRun">Run scenario</button>
        <button class="np-btn accent" id="npRelief">⚡ Generate relief plan</button>
        <button class="np-btn" id="npClear">Clear</button>
        <span class="np-spacer"></span>
        <input class="np-in" id="npName" placeholder="scenario name" style="width:150px;">
        <button class="np-btn" id="npSave">Save</button>
        <select class="np-in" id="npLoad" style="width:150px;">
          <option value="">Load saved…</option>${savedOpts}
        </select>
        <button class="np-btn danger" id="npDelete" ${_loadedId ? '' : 'disabled'}>Delete</button>
      </div>
      <div class="np-summary" id="npSummary"></div>
    </div>`;
  }

  function _renderForm() {
    const box = document.getElementById('npFormFields');
    if (!box) return;
    const t = _form.type;
    const monthsSel = `<select class="np-in" data-f="effective_month">${
      _months().map(m => `<option value="${_esc(m)}">${_esc(m)}</option>`).join('')}</select>`;
    const siteSel = (field) => `<select class="np-in" data-f="${field}">
      <option value="">site…</option>${Object.keys(_sitesObj()).sort()
        .map(s => `<option value="${_esc(s)}">${_esc(s)}</option>`).join('')}</select>`;
    const regionSel = `<select class="np-in" data-f="region">
      <option value="">region…</option>${Object.keys((_np && _np.regions) || {}).sort()
        .map(r => `<option value="${_esc(r)}">${_esc(r)}</option>`).join('')}</select>`;

    let fields = '';
    if (t === 'launch') {
      fields = `<input class="np-in" data-f="site" placeholder="new site name" style="width:130px;">
        ${regionSel}<input class="np-in" data-f="capacity_cube" type="number" placeholder="capacity cu ft" style="width:120px;">`;
    } else if (t === 'resize') {
      fields = `${siteSel('site')}<input class="np-in" data-f="capacity_cube" type="number" placeholder="new capacity cu ft" style="width:140px;">`;
    } else if (t === 'exit') {
      fields = `${siteSel('site')}<span class="np-hint">redistribute → auto (headroom-weighted)</span>`;
    } else { // move
      fields = `${siteSel('from_site')}
        <select class="np-in" data-f="user_id" id="npMoveMerchant"><option value="">merchant…</option></select>
        <span class="np-arrow">→</span>${siteSel('to_site')}
        <input class="np-in" data-f="fraction" type="number" step="0.1" min="0.1" max="1" value="1" title="fraction" style="width:60px;">`;
    }

    box.innerHTML = `
      <select class="np-in" id="npType">
        ${['move', 'launch', 'exit', 'resize'].map(x =>
          `<option value="${x}" ${x === t ? 'selected' : ''}>${x[0].toUpperCase() + x.slice(1)}</option>`).join('')}
      </select>
      ${fields}
      <span class="np-when">at</span> ${monthsSel}
      <button class="np-btn" id="npAdd">+ Add</button>`;

    // preselect a sensible default month (first future month)
    const msel = box.querySelector('[data-f="effective_month"]');
    if (msel && _months().length > 1) msel.value = _months()[1];

    box.querySelector('#npType').addEventListener('change', e => { _form = { type: e.target.value }; _renderForm(); });
    box.querySelector('#npAdd').addEventListener('click', _addIntervention);
    const fromSel = box.querySelector('[data-f="from_site"]');
    if (fromSel) fromSel.addEventListener('change', e => _loadMerchants(e.target.value));
  }

  function _loadMerchants(site) {
    const sel = document.getElementById('npMoveMerchant');
    if (!sel || !site) return;
    const fill = list => {
      sel.innerHTML = `<option value="">merchant…</option>` + list.map(m =>
        `<option value="${_esc(m.user_id)}">${_esc(m.company)} (${_num(m.current_loc_cube)} cu)</option>`).join('');
    };
    if (_merchants[site]) { fill(_merchants[site]); return; }
    sel.innerHTML = `<option value="">loading…</option>`;
    fetch('/api/planner/site-merchants?site=' + encodeURIComponent(site))
      .then(r => r.json()).then(j => { _merchants[site] = j.merchants || []; fill(_merchants[site]); })
      .catch(() => { sel.innerHTML = `<option value="">(failed to load)</option>`; });
  }

  function _addIntervention() {
    const box = document.getElementById('npFormFields');
    const g = f => { const el = box.querySelector(`[data-f="${f}"]`); return el ? el.value.trim() : ''; };
    const t = _form.type;
    const em = g('effective_month') || _months()[0];
    let iv = null;
    if (t === 'launch') {
      if (!g('site') || !g('capacity_cube')) return alert('Launch needs a site name and capacity.');
      iv = { type: 'launch', site: g('site'), region: g('region') || 'Unknown',
             capacity_cube: Number(g('capacity_cube')), effective_month: em };
    } else if (t === 'resize') {
      if (!g('site') || !g('capacity_cube')) return alert('Resize needs a site and new capacity.');
      iv = { type: 'resize', site: g('site'), capacity_cube: Number(g('capacity_cube')), effective_month: em };
    } else if (t === 'exit') {
      if (!g('site')) return alert('Exit needs a site.');
      iv = { type: 'exit', site: g('site'), redistribute: 'auto', effective_month: em };
    } else {
      if (!g('from_site') || !g('to_site') || !g('user_id')) return alert('Move needs from-site, merchant, and to-site.');
      if (g('from_site') === g('to_site')) return alert('Move from and to sites must differ.');
      const msel = box.querySelector('#npMoveMerchant');
      const label = msel && msel.selectedOptions[0] ? msel.selectedOptions[0].textContent : g('user_id');
      iv = { type: 'move', from_site: g('from_site'), to_site: g('to_site'),
             user_id: g('user_id'), fraction: Number(g('fraction') || 1),
             effective_month: em, _label: label };
    }
    _ivs.push(iv);
    _renderIvList();
  }

  function _renderIvList() {
    const box = document.getElementById('npIvList');
    if (!box) return;
    if (!_ivs.length) { box.innerHTML = `<span class="np-empty2">No interventions yet — add launches, exits, or moves above.</span>`; return; }
    box.innerHTML = _ivs.map((v, i) => {
      let txt = '';
      if (v.type === 'launch') txt = `Launch <b>${_esc(v.site)}</b> (${_esc(v.region)}) +${_num(v.capacity_cube)} cu`;
      else if (v.type === 'resize') txt = `Resize <b>${_esc(v.site)}</b> → ${_num(v.capacity_cube)} cu`;
      else if (v.type === 'exit') txt = `Exit <b>${_esc(v.site)}</b> (redistribute auto)`;
      else txt = `Move <b>${_esc((v._label || v.user_id))}</b> ${_esc(v.from_site)}→${_esc(v.to_site)}${v.fraction < 1 ? ' ×' + v.fraction : ''}`;
      return `<span class="np-chip np-${v.type}">${txt} <span class="np-at">@ ${_esc(v.effective_month)}</span>
        <span class="np-x" data-rm="${i}">✕</span></span>`;
    }).join('');
    box.querySelectorAll('.np-x').forEach(x =>
      x.addEventListener('click', () => { _ivs.splice(Number(x.dataset.rm), 1); _renderIvList(); }));
  }

  // ── shell-level bindings (run/clear/save/load/delete, view + sort) ─────────
  function _bindShell(root) {
    root.querySelectorAll('.np-sb[data-sort]').forEach(b =>
      b.addEventListener('click', () => { _sort = b.dataset.sort; _render(root); }));
    root.querySelectorAll('.np-sb[data-view]').forEach(b =>
      b.addEventListener('click', () => { if (b.disabled) return; _view = b.dataset.view; _render(root); }));
    root.querySelectorAll('.np-sb[data-mode]').forEach(b =>
      b.addEventListener('click', () => { _mode = b.dataset.mode; _render(root); }));
    root.querySelectorAll('.np-sb[data-metric]').forEach(b =>
      b.addEventListener('click', () => { _metric = b.dataset.metric; _render(root); }));
    root.querySelectorAll('.np-sb[data-group]').forEach(b =>
      b.addEventListener('click', () => { _group = b.dataset.group; _render(root); }));
    const rf = root.querySelector('#npRegionFilter');
    if (rf) rf.addEventListener('change', e => { _gpRegion = e.target.value; _render(root); });

    const run = root.querySelector('#npRun');
    if (run) run.addEventListener('click', _runScenario);
    const relief = root.querySelector('#npRelief');
    if (relief) relief.addEventListener('click', () => _generateRelief(root));
    const clr = root.querySelector('#npClear');
    if (clr) clr.addEventListener('click', () => {
      _ivs = []; _result = null; _relief = null; _view = 'baseline'; _loadedId = null;
      _render(root);
    });
    const save = root.querySelector('#npSave');
    if (save) save.addEventListener('click', () => _saveScenario(root));
    const load = root.querySelector('#npLoad');
    if (load) load.addEventListener('change', e => _loadScenario(e.target.value, root));
    const del = root.querySelector('#npDelete');
    if (del) del.addEventListener('click', () => _deleteScenario(root));
  }

  function _runScenario() {
    if (!_ivs.length) return alert('Add at least one intervention first.');
    const btn = document.getElementById('npRun');
    if (btn) { btn.disabled = true; btn.textContent = 'Running…'; }
    fetch('/api/planner/simulate', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ interventions: _ivs.map(_stripPriv) }),
    }).then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(res => { _result = res; _view = 'scenario'; _render(document.getElementById('networkPlannerRoot')); })
      .catch(err => alert('Simulate failed: ' + err))
      .finally(() => { if (btn) { btn.disabled = false; btn.textContent = 'Run scenario'; } });
  }

  function _saveScenario(root) {
    const name = (document.getElementById('npName') || {}).value || 'Scenario ' + (_saved.length + 1);
    if (!_ivs.length) return alert('Nothing to save — add interventions first.');
    const body = { name, interventions: _ivs.map(_stripPriv) };
    fetch('/api/planner/scenarios', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }).then(r => r.json()).then(s => {
      _saved.push(s); _loadedId = s.id; _render(root);
    }).catch(err => alert('Save failed: ' + err));
  }

  function _loadScenario(id, root) {
    if (!id) return;
    const s = _saved.find(x => x.id === id);
    if (!s) return;
    _ivs = (s.interventions || []).map(v => ({ ...v }));
    _loadedId = id;
    _result = null; _view = 'baseline';
    _render(root);
    _runScenario();
  }

  function _deleteScenario(root) {
    if (!_loadedId) return;
    if (!confirm('Delete this saved scenario?')) return;
    fetch('/api/planner/scenarios/' + encodeURIComponent(_loadedId), { method: 'DELETE' })
      .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(() => { _saved = _saved.filter(s => s.id !== _loadedId); _loadedId = null; _render(root); })
      .catch(err => alert('Delete failed: ' + err));
  }

  // strip _-prefixed UI-only keys before sending interventions to the backend
  function _stripPriv(v) { const c = {}; for (const k in v) if (!k.startsWith('_')) c[k] = v[k]; return c; }

  // ── auto-rebalance / relief plan (Phase 3) ────────────────────────────────
  function _generateRelief(root) {
    const btn = document.getElementById('npRelief');
    if (btn) { btn.disabled = true; btn.textContent = 'Solving…'; }
    fetch('/api/planner/auto-rebalance', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ target_pct: (_np.thresholds || {}).at_risk || 85 }),
    }).then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(res => {
        _relief = res;
        // merge proposals into the intervention list (replace prior auto ones, keep manual)
        _ivs = _ivs.filter(v => !v._auto).concat((res.proposals || []).map(p => ({ ...p })));
        _result = null; _view = 'baseline';
        _render(root);
        const card = document.getElementById('npReliefCard');
        if (card) card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      })
      .catch(err => alert('Auto-rebalance failed: ' + err))
      .finally(() => { if (btn) { btn.disabled = false; btn.textContent = '⚡ Generate relief plan'; } });
  }

  function _reliefCard() {
    if (!_relief) return '';
    const s = _relief.summary || {};
    const acts = _relief.actions || [];
    const unrel = _relief.unrelievable || [];
    const rows = acts.map(a => {
      const kindCol = a.kind === 'expand' ? '#22c55e' : a.kind === 'move' ? '#3b82f6' : '#ef4444';
      const kindTxt = a.kind === 'expand' ? 'Expand' : a.kind === 'move' ? 'Move' : a.kind;
      const ba = a.pe_after != null
        ? `<span style="color:#ef4444;">${a.pe_before}%</span> → <span style="color:#22c55e;">&lt;${a.pe_after}%</span>`
        : `<span style="color:#ef4444;">${a.pe_before}%</span>`;
      return `<tr>
        <td class="np-aq-mo">${_esc(a.month)}</td>
        <td><span class="np-akind" style="color:${kindCol};">${kindTxt}</span></td>
        <td class="np-aq-site">${_esc(a.site)}</td>
        <td>${_esc(a.detail)}</td>
        <td class="np-aq-ba">${ba}</td>
        <td class="np-aq-rsn">${_esc(a.reason)}</td></tr>`;
    }).join('');
    const unrelHtml = unrel.length ? `<div class="np-unrel">
      ⚠ ${unrel.length} site(s) can't be relieved by the network:
      ${unrel.map(u => `<span class="np-unrel-chip">${_esc(u.site)} (${u.peak_pct}%, short ${_num(u.shortfall_pe)} PE)</span>`).join(' ')}
    </div>` : '';

    return `<div class="np-card" id="npReliefCard">
      <div class="np-h">Relief plan
        <span class="np-sub">— expansion-first, target &lt;${_relief.target_pct}% PE · proposals added to the scenario above (edit, then Run)</span></div>
      <div class="np-relsum">
        <span class="np-relstat"><b>${s.at_risk_sites || 0}</b> at-risk</span>
        <span class="np-relstat" style="color:#22c55e;"><b>${s.expansions || 0}</b> expansions <span class="np-dim">(+${_num(s.total_pe_added)} PE)</span></span>
        <span class="np-relstat" style="color:#3b82f6;"><b>${s.moves || 0}</b> moves</span>
        <span class="np-relstat" style="color:#ef4444;"><b>${s.unrelievable || 0}</b> unrelievable</span>
      </div>
      ${unrelHtml}
      ${acts.length ? `<div class="np-aq-title">Action queue <span class="np-sub">— dated, earliest first</span></div>
      <div class="np-grid-scroll" style="max-height:300px;"><table class="np-aqtbl">
        <thead><tr><th>When</th><th>Action</th><th>Site</th><th>Detail</th><th>PE</th><th>Why</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <div class="np-aq-title">Timeline</div>${_timeline()}` : `<div class="np-empty2">No at-risk sites at the ${_relief.target_pct}% PE threshold — network is clear. 🎉</div>`}
    </div>`;
  }

  function _timeline() {
    const months = _relief.months || [];
    const KIND = { expand: ['⬆', '#22c55e'], move: ['→', '#3b82f6'], exit: ['✕', '#ef4444'], launch: ['+', '#22c55e'], resize: ['⬆', '#f59e0b'] };
    // collect markers per (site, month) from relief actions + manual interventions
    const bySite = {};
    (_relief.actions || []).forEach(a => {
      (bySite[a.site] = bySite[a.site] || {})[a.month] = a.kind;
    });
    _ivs.filter(v => !v._auto).forEach(v => {
      const site = v.site || v.from_site;
      if (!site) return;
      (bySite[site] = bySite[site] || {})[v.effective_month] = v.type;
    });
    const sites = Object.keys(bySite).sort();
    if (!sites.length) return '';
    const head = `<tr><th class="np-sticky">Site</th>${months.map(m => `<th>${_esc(m)}</th>`).join('')}</tr>`;
    const body = sites.map(site => {
      const cells = months.map(m => {
        const k = bySite[site][m];
        if (!k) return `<td></td>`;
        const [sym, col] = KIND[k] || ['•', '#8a8880'];
        return `<td><span class="np-tlmark" style="color:${col};border-color:${col};" title="${_esc(k)} @ ${_esc(m)}">${sym}</span></td>`;
      }).join('');
      return `<tr><td class="np-sticky np-name">${_esc(site)}</td>${cells}</tr>`;
    }).join('');
    return `<div class="np-grid-scroll" style="max-height:260px;"><table class="np-grid np-tl">
      <thead>${head}</thead><tbody>${body}</tbody></table></div>
      <div class="np-tllegend"><span style="color:#22c55e;">⬆ expand</span> <span style="color:#3b82f6;">→ move</span> <span style="color:#ef4444;">✕ exit</span> <span style="color:#22c55e;">+ launch</span></div>`;
  }

  // ── view (chart + grid), baseline or scenario ─────────────────────────────
  function _renderView() {
    const months = _months();
    const scenView = _view === 'scenario' && _result;
    const chartSub = document.getElementById('npChartSub');
    const gridSub  = document.getElementById('npGridSub');
    const summary  = document.getElementById('npSummary');

    if (scenView) {
      const ar = _result.diff.at_risk_site_months || {};
      const dd = (ar.scenario || 0) - (ar.baseline || 0);
      const ddTxt = dd === 0 ? 'no change' : (dd > 0 ? `+${dd} worse` : `${dd} better`);
      const ddCol = dd > 0 ? '#ef4444' : (dd < 0 ? '#22c55e' : '#8a8880');
      if (summary) summary.innerHTML =
        `<b>Scenario impact:</b> at-risk site-months
         ${ar.baseline || 0} → <b>${ar.scenario || 0}</b>
         <span style="color:${ddCol};font-weight:600;">(${ddTxt})</span>
         &middot; ${(_result.notes || []).length} action(s)
         ${(_result.notes || []).map(n => `<div class="np-noteline">• ${_esc(n)}</div>`).join('')}`;
      if (chartSub) chartSub.textContent = '— baseline (dashed) vs scenario (solid), network';
      if (gridSub)  gridSub.textContent = '— scenario util %, Δ vs baseline';
    } else {
      if (summary) summary.innerHTML = '';
      if (chartSub) chartSub.textContent = '— network & regions, Loc Cube Util % month over month';
      if (gridSub)  gridSub.textContent = '— red ≥85% · amber ≥75% · green ≥60%';
    }

    if (_mode === 'glide' && gridSub) {
      gridSub.textContent = _metric === 'pe'
        ? '— PE% (occupied PE ÷ Total PE) · expand a row for merchant detail'
        : '— Loc Cube Util% · toggle PE% for the reconciled view';
    }

    _drawChart(months, scenView);
    if (_mode === 'glide') _ensureGlideThenDraw();
    else _drawGrid(months, scenView);
  }

  // ── glide-path (PE) table ─────────────────────────────────────────────────
  function _ensureGlideThenDraw() {
    const box = document.getElementById('npGrid');
    if (!box) return;
    if (_gp) { _drawGlide(box); return; }
    box.innerHTML = `<div style="padding:30px;text-align:center;color:#8a8880;">Loading glide path…</div>`;
    fetch('/api/planner/glidepath')
      .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(gp => { _gp = gp; _drawGlide(box); })
      .catch(err => { box.innerHTML = `<div style="padding:30px;text-align:center;color:var(--red,#ef4444);">Failed to load glide path: ${_esc(String(err))}</div>`; });
  }

  const _bandColor = u => u >= 100 ? '#ef4444' : u >= 85 ? '#ef4444' : u >= 75 ? '#f59e0b' : u >= 60 ? '#22c55e' : '#3b82f6';

  // Effective util for a month given the site's expansion (added PE).
  function _glideUtil(site, pt, addedPe) {
    if (!pt || pt.pe_occupied == null) return null;
    if (_metric === 'pe') {
      const cap = (site.total_pe || 0) + (addedPe || 0);
      return cap > 0 ? (pt.pe_occupied / cap) * 100 : 0;
    }
    const capCube = (site.total_cube || 0) + (addedPe || 0) * (_gp.cuft_per_pe || 60);
    return capCube > 0 ? (pt.loc_cube / capCube) * 100 : 0;
  }

  function _movesIntoSite(site) {
    // From-exits/consolidation provenance from the active scenario's moves.
    return _ivs.filter(v => v.type === 'move' && v.to_site === site);
  }

  function _drawGlide(box) {
    const months = _gp.months || [];
    let entries = Object.entries(_gp.sites || {});
    if (_gpRegion) entries = entries.filter(([, s]) => s.region === _gpRegion);
    const peakOf = s => Math.max(0, ...s.series.map(p => _glideUtil(s, p, _gpExp[nameKey(s)]) || 0));
    function nameKey(s) { return s._name; }
    // attach name for expansion keying
    entries.forEach(([n, s]) => { s._name = n; });
    const sortFn = _sort === 'peak' ? (a, b) => peakOf(b[1]) - peakOf(a[1]) : (a, b) => a[0].localeCompare(b[0]);

    const head = `<tr>
      <th class="np-sticky">Site</th><th class="np-reg">Region</th>
      ${months.map(m => `<th>${_esc(m)}</th>`).join('')}
      <th class="np-numh">Total PE</th><th class="np-numh">Free PE</th>
      <th class="np-numh">Expansion</th><th class="np-numh">Contract</th></tr>`;

    const _siteRow = (name, s) => {
      const added = _gpExp[name] || 0;
      const byMonth = {}; (s.series || []).forEach(p => byMonth[p.month] = p);
      const cells = months.map(m => {
        const p = byMonth[m];
        const u = _glideUtil(s, p, added);
        if (u == null) return `<td class="np-empty">&middot;</td>`;
        const col = _bandColor(u);
        const w = Math.max(2, Math.min(100, u));
        return `<td class="np-fillcell" title="${_esc(name)} · ${_esc(m)}: ${u.toFixed(1)}%">
          <span class="np-fill"><span class="np-fillbar" style="width:${w}%;background:${col}33;border-color:${col};"></span>
          <span class="np-filltxt" style="color:${col};">${Math.round(u)}%</span></span></td>`;
      }).join('');
      const effTotalPe = (s.total_pe || 0) + added;
      const nowPt = byMonth['Now'];
      const freePe = Math.round(effTotalPe - (nowPt ? nowPt.pe_occupied : 0));
      const cons = _movesIntoSite(name);
      const consBadge = cons.length
        ? `<span class="np-consbadge" title="incoming: ${cons.map(c => _esc(c.from_site)).join(', ')}">+${cons.length}</span>` : '';
      const open = !!_gpOpen[name];
      const indent = _group === 'region' ? 'style="padding-left:22px;"' : '';
      return `<tr class="np-grow" data-site="${_esc(name)}">
        <td class="np-sticky np-name" ${indent}><span class="np-caret">${open ? '▾' : '▸'}</span> ${_esc(name)} ${consBadge}</td>
        <td class="np-reg">${_esc(s.region || '')}</td>
        ${cells}
        <td class="np-num">${_num(effTotalPe)}</td>
        <td class="np-num">${_num(freePe)}</td>
        <td class="np-num"><span class="np-step">
          <button class="np-stepb" data-exp="${_esc(name)}" data-dir="-1">−</button>
          <span class="np-stepv">${added ? '+' + _num(added) : '0'}</span>
          <button class="np-stepb" data-exp="${_esc(name)}" data-dir="1">+</button></span></td>
        <td class="np-num np-contract">${_esc(s.contract_date || '—')}</td>
      </tr>
      ${open ? `<tr class="np-drill" data-drill="${_esc(name)}"><td colspan="${months.length + 6}"><div class="np-drillbox" id="npDrill-${_cssId(name)}">Loading merchants…</div></td></tr>` : ''}`;
    };

    let bodyHtml;
    if (_group === 'region') {
      const byReg = {};
      entries.forEach(([n, s]) => { (byReg[s.region || 'Unknown'] = byReg[s.region || 'Unknown'] || []).push([n, s]); });
      bodyHtml = Object.keys(byReg).sort().map(r => {
        const rd = (_gp.regions || {})[r] || { series: [] };
        const rBy = {}; (rd.series || []).forEach(p => rBy[p.month] = p);
        const rcells = months.map(m => {
          const p = rBy[m];
          if (!p) return `<td class="np-empty">&middot;</td>`;
          const u = _metric === 'pe' ? p.pe_util_pct : p.loc_util_pct;
          const col = _bandColor(u);
          const w = Math.max(2, Math.min(100, u));
          return `<td class="np-fillcell"><span class="np-fill"><span class="np-fillbar" style="width:${w}%;background:${col}33;border-color:${col};"></span><span class="np-filltxt" style="color:${col};">${Math.round(u)}%</span></span></td>`;
        }).join('');
        const rTotalPe = rd.total_pe || 0;
        const rFree = Math.round(rTotalPe - byReg[r].reduce((sum, [, s]) => {
          const now = (s.series || []).find(p => p.month === 'Now'); return sum + (now ? _num0(now.pe_occupied) : 0);
        }, 0));
        const open = !!_regionOpen[r];
        const regRow = `<tr class="np-rrow" data-region="${_esc(r)}">
          <td class="np-sticky np-rname"><span class="np-caret">${open ? '▾' : '▸'}</span> ${_esc(r)}</td>
          <td class="np-reg">${byReg[r].length} sites</td>
          ${rcells}
          <td class="np-num">${_num(rTotalPe)}</td><td class="np-num">${_num(rFree)}</td>
          <td class="np-num"></td><td class="np-num"></td></tr>`;
        const siteRows = open ? byReg[r].sort(sortFn).map(([n, s]) => _siteRow(n, s)).join('') : '';
        return regRow + siteRows;
      }).join('');
    } else {
      bodyHtml = entries.sort(sortFn).map(([name, s]) => _siteRow(name, s)).join('');
    }

    box.innerHTML = `<table class="np-grid np-glide"><thead>${head}</thead><tbody>${bodyHtml}</tbody></table>`;

    box.querySelectorAll('.np-stepb').forEach(b => b.addEventListener('click', e => {
      e.stopPropagation();
      const site = b.dataset.exp, dir = Number(b.dataset.dir);
      _gpExp[site] = Math.max(0, (_gpExp[site] || 0) + dir * _EXP_STEP);
      _syncExpansionIntervention(site);
      _drawGlide(box);
    }));
    box.querySelectorAll('tr.np-grow .np-name').forEach(nm => nm.addEventListener('click', () => {
      const site = nm.closest('tr').dataset.site;
      _gpOpen[site] = !_gpOpen[site];
      _drawGlide(box);
      if (_gpOpen[site]) _loadDrill(site);
    }));
    box.querySelectorAll('tr.np-rrow .np-rname').forEach(rn => rn.addEventListener('click', () => {
      const r = rn.closest('tr').dataset.region;
      _regionOpen[r] = !_regionOpen[r];
      _drawGlide(box);
    }));
    Object.keys(_gpOpen).forEach(site => { if (_gpOpen[site]) _loadDrill(site); });
  }

  function _num0(v) { const n = Number(v); return isNaN(n) ? 0 : n; }

  function _cssId(s) { return String(s).replace(/[^A-Za-z0-9_-]/g, '_'); }

  // An expansion on the glide table registers a resize intervention so it
  // persists into the scenario / simulate run.
  function _syncExpansionIntervention(site) {
    const s = _gp.sites[site];
    if (!s) return;
    const added = _gpExp[site] || 0;
    _ivs = _ivs.filter(v => !(v.type === 'resize' && v._fromExpansion && v.site === site));
    if (added > 0) {
      const newCube = (s.total_cube || 0) + added * (_gp.cuft_per_pe || 60);
      _ivs.push({ type: 'resize', site, capacity_cube: Math.round(newCube),
                  effective_month: (_gp.months && _gp.months[0]) || 'Now', _fromExpansion: true });
    }
    _renderIvList();
  }

  function _loadDrill(site) {
    const el = document.getElementById('npDrill-' + _cssId(site));
    if (!el) return;
    const render = () => _renderDrill(el, site);
    if (_gpMerch[site]) { render(); return; }
    fetch('/api/planner/glidepath/merchants?site=' + encodeURIComponent(site))
      .then(r => r.json()).then(j => { _gpMerch[site] = j; render(); })
      .catch(() => { el.innerHTML = `<div style="color:var(--red,#ef4444);">Failed to load merchants.</div>`; });
  }

  function _renderDrill(el, site) {
    const data = _gpMerch[site];
    if (!data) return;
    const months = data.months || [];
    const bBadge = { 'Pipeline': '#f59e0b', 'New (light)': '#3b82f6', 'Existing': '#22c55e', 'Deadwood': '#6b7280' };
    const grp = (title, g, extraTag) => {
      if (!g || !g.count) return '';
      const rows = g.merchants.slice(0, 12).map(m => {
        const badgeCol = bBadge[m.badge] || '#6b7280';
        const lands = m.lands ? `<span class="np-mbadge" style="color:#f59e0b;">lands ${_esc(m.lands)}</span>` : '';
        const cells = months.map(mo => {
          const pt = (m.series || []).find(x => x.month === mo) || {};
          const d = pt.delta;
          const dTxt = (d == null || d === 0) ? '' : `<span style="color:${d > 0 ? '#22c55e' : '#ef4444'};font-size:9px;"> ${d > 0 ? '+' : ''}${Math.round(d)}</span>`;
          return `<td>${pt.pe != null ? Math.round(pt.pe) : '—'}${dTxt}</td>`;
        }).join('');
        return `<tr><td class="np-mname">${_esc(m.company)}
          <span class="np-mbadge" style="color:${badgeCol};">${_esc(m.badge)}</span>${lands}${extraTag ? extraTag(m) : ''}</td>${cells}</tr>`;
      }).join('');
      const more = g.count > 12 ? `<tr><td class="np-mmore" colspan="${months.length + 1}">+${g.count - 12} more…</td></tr>` : '';
      return `<div class="np-grouphd"><b>${title}</b> · ${g.count} client${g.count === 1 ? '' : 's'} · ${_num(g.pe_now)} PE now</div>
        <table class="np-mtbl"><thead><tr><th class="np-mname">Merchant</th>${months.map(m => `<th>${_esc(m)}</th>`).join('')}</tr></thead>
        <tbody>${rows}${more}</tbody></table>`;
    };
    // From exits / consolidation — moved-in merchants from the active scenario
    const moves = _movesIntoSite(site);
    let fromExits = '';
    if (moves.length) {
      const rows = moves.map(mv => {
        const label = mv._label || ('User ' + mv.user_id);
        return `<tr><td class="np-mname">${_esc(label)}
          <span class="np-mbadge" style="color:#8b5cf6;">from ${_esc(mv.from_site)}</span></td>
          <td colspan="${months.length}" style="color:#8a8880;">moves in @ ${_esc(mv.effective_month)} — run scenario to project</td></tr>`;
      }).join('');
      fromExits = `<div class="np-grouphd"><b>From exits / consolidation</b> · ${moves.length} incoming</div>
        <table class="np-mtbl"><tbody>${rows}</tbody></table>`;
    }
    el.innerHTML = `<div class="np-drillhead">Merchant month-over-month PE at <b>${_esc(site)}</b> — grouped by type.</div>
      ${grp('Pipeline', data.pipeline)}
      ${grp('Existing', data.existing)}
      ${fromExits}`;
  }

  function _drawGrid(months, scenView) {
    const box = document.getElementById('npGrid');
    if (!box) return;
    const sites = scenView ? _result.scenario.sites : _sitesObj();
    const baseSites = scenView ? _result.baseline.sites : null;

    const regionsObj = scenView ? (_result.scenario.regions || {}) : ((_np && _np.regions) || {});
    const entries = Object.entries(sites).map(([name, s]) => ({ name, s, peak: _maxUtil(s.series) }));
    const sortFn = _sort === 'peak' ? (a, b) => b.peak - a.peak : (a, b) => a.name.localeCompare(b.name);

    const head = `<tr><th class="np-sticky">Site</th><th class="np-reg">Region</th>
      ${months.map(m => `<th>${_esc(m)}</th>`).join('')}</tr>`;

    const _siteRowH = ({ name, s }) => {
      const byMonth = {}; (s.series || []).forEach(p => byMonth[p.month] = p);
      const baseBy = {}; if (baseSites && baseSites[name]) (baseSites[name].series || []).forEach(p => baseBy[p.month] = p);
      const cells = months.map(m => {
        const p = byMonth[m];
        if (!p) return `<td class="np-empty">&middot;</td>`;
        const c = _statusColor(p.status);
        let delta = '';
        if (scenView && baseBy[m]) {
          const d = Math.round(p.util_pct - baseBy[m].util_pct);
          if (d !== 0) delta = `<span class="np-d" style="color:${d > 0 ? '#ef4444' : '#22c55e'};">${d > 0 ? '▲' : '▼'}${Math.abs(d)}</span>`;
        }
        return `<td style="background:${c}22;color:${c};font-weight:600;"
          title="${_esc(name)} · ${_esc(m)}: ${_pct(p.util_pct)} (${_esc(p.status)})">${
          p.util_pct != null ? Math.round(p.util_pct) : '—'}${delta}</td>`;
      }).join('');
      const indent = _group === 'region' ? 'style="padding-left:22px;"' : '';
      return `<tr><td class="np-sticky np-name" ${indent} title="${_esc(name)}">${_esc(name)}</td>
        <td class="np-reg">${_esc(s.region || '')}</td>${cells}</tr>`;
    };

    let body;
    if (_group === 'region') {
      const byReg = {};
      entries.forEach(e => { (byReg[e.s.region || 'Unknown'] = byReg[e.s.region || 'Unknown'] || []).push(e); });
      body = Object.keys(byReg).sort().map(r => {
        const rd = regionsObj[r] || { series: [] };
        const rBy = {}; (rd.series || []).forEach(p => rBy[p.month] = p);
        const rcells = months.map(m => {
          const p = rBy[m];
          if (!p) return `<td class="np-empty">&middot;</td>`;
          const c = _statusColor(p.status);
          return `<td style="background:${c}22;color:${c};font-weight:600;" title="${_esc(r)} · ${_esc(m)}: ${_pct(p.util_pct)}">${p.util_pct != null ? Math.round(p.util_pct) : '—'}</td>`;
        }).join('');
        const open = !!_regionOpen[r];
        const regRow = `<tr class="np-rrow" data-region="${_esc(r)}">
          <td class="np-sticky np-rname"><span class="np-caret">${open ? '▾' : '▸'}</span> ${_esc(r)}</td>
          <td class="np-reg">${byReg[r].length} sites</td>${rcells}</tr>`;
        const siteRows = open ? byReg[r].sort(sortFn).map(_siteRowH).join('') : '';
        return regRow + siteRows;
      }).join('');
    } else {
      body = entries.sort(sortFn).map(_siteRowH).join('');
    }
    box.innerHTML = `<table class="np-grid"><thead>${head}</thead><tbody>${body}</tbody></table>`;
    box.querySelectorAll('tr.np-rrow .np-rname').forEach(rn => rn.addEventListener('click', () => {
      const r = rn.closest('tr').dataset.region;
      _regionOpen[r] = !_regionOpen[r];
      _drawGrid(months, scenView);
    }));
  }

  function _drawChart(months, scenView) {
    if (typeof Chart === 'undefined') return;
    if (_chart) { try { _chart.destroy(); } catch (e) {} _chart = null; }
    const cv = document.getElementById('npTrajectory');
    if (!cv) return;

    const regionColors = (typeof REGION_COLORS !== 'undefined') ? REGION_COLORS : {};
    const fallback = ['#3b82f6', '#0891b2', '#8b5cf6', '#f59e0b', '#0f766e', '#be123c', '#22c55e', '#9333ea'];
    const seriesAt = (payload, key) => {
      const src = key === 'network' ? (payload.network && payload.network.series) : null;
      const map = {}; (src || []).forEach(p => map[p.month] = p.util_pct);
      return months.map(m => (map[m] != null ? map[m] : null));
    };
    const datasets = [];

    if (scenView) {
      datasets.push({ label: 'Network — baseline', data: seriesAt(_result.baseline, 'network'),
        borderColor: '#8a8880', backgroundColor: '#8a8880', borderDash: [6, 4],
        borderWidth: 2, pointRadius: 0, tension: 0.25, order: 2, spanGaps: true });
      datasets.push({ label: 'Network — scenario', data: seriesAt(_result.scenario, 'network'),
        borderColor: '#e8e6e1', backgroundColor: '#e8e6e1',
        borderWidth: 3, pointRadius: 2, tension: 0.25, order: 0, spanGaps: true });
    } else {
      const netSeries = (_np.network && _np.network.series) || [];
      const nmap = {}; netSeries.forEach(p => nmap[p.month] = p.util_pct);
      datasets.push({ label: 'Network', data: months.map(m => nmap[m] != null ? nmap[m] : null),
        borderColor: '#e8e6e1', backgroundColor: '#e8e6e1',
        borderWidth: 3, pointRadius: 2, tension: 0.25, order: 0, spanGaps: true });
      Object.entries(_np.regions || {}).forEach(([r, rd], i) => {
        const col = regionColors[r] || fallback[i % fallback.length];
        const bm = {}; (rd.series || []).forEach(p => bm[p.month] = p.util_pct);
        datasets.push({ label: r, data: months.map(m => bm[m] != null ? bm[m] : null),
          borderColor: col, backgroundColor: col, borderWidth: 1.5,
          pointRadius: 0, tension: 0.25, order: 2, spanGaps: true });
      });
    }

    const th = ((_np && _np.thresholds) || {}).at_risk || 85;
    datasets.push({ label: `At Risk (${th}%)`, data: months.map(() => th),
      borderColor: '#ef4444', borderDash: [6, 4], borderWidth: 1, pointRadius: 0, order: 1, fill: false });

    const tt = Object.assign({}, (typeof TOOLTIP_DEFAULTS !== 'undefined' ? TOOLTIP_DEFAULTS : {}), {
      callbacks: { label: c => `${c.dataset.label}: ${c.parsed.y == null ? '—' : c.parsed.y.toFixed(1) + '%'}` },
    });

    _chart = new Chart(cv, {
      type: 'line', data: { labels: months, datasets },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { labels: { color: '#8a8880', boxWidth: 12, font: { size: 11 } } }, tooltip: tt },
        scales: {
          x: { ticks: { color: '#8a8880', font: { size: 10 } }, grid: { color: 'rgba(42,42,39,0.4)' } },
          y: { ticks: { color: '#8a8880', callback: v => v + '%' },
               grid: { color: 'rgba(42,42,39,0.4)' }, suggestedMin: 0, suggestedMax: 100 },
        },
      },
    });
  }

  // ── styles ──────────────────────────────────────────────────────────────
  function _styles() {
    return `<style>
      .np-wrap { display:flex; flex-direction:column; gap:14px; }
      .np-head { display:flex; justify-content:space-between; align-items:flex-end; }
      .np-title { font-size:18px; font-weight:600; color:#e8e6e1; }
      .np-meta { font-size:12px; color:#8a8880; margin-top:2px; }
      .np-note { font-size:11px; color:#8a8880; font-style:italic; }
      .np-card { background:#1e1e1c; border:1px solid #2a2a27; border-radius:8px; padding:14px; }
      .np-h { font-size:13px; font-weight:600; color:#e8e6e1; margin-bottom:10px; display:flex; align-items:center; gap:8px; }
      .np-sub { font-size:11px; font-weight:400; color:#8a8880; }
      .np-sortbtns { margin-left:auto; display:flex; gap:4px; }
      .np-sb { background:#141412; border:1px solid #2a2a27; color:#8a8880; font-size:11px; padding:3px 9px; border-radius:5px; cursor:pointer; }
      .np-sb.on { background:#2a2a27; color:#e8e6e1; }
      .np-sb:disabled { opacity:0.4; cursor:not-allowed; }
      .np-form { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-bottom:10px; }
      .np-in { background:#141412; border:1px solid #2a2a27; color:#e8e6e1; font-size:12px; padding:4px 7px; border-radius:5px; }
      .np-when, .np-arrow, .np-hint { color:#8a8880; font-size:12px; }
      .np-arrow { color:#e8e6e1; font-weight:600; }
      .np-hint { font-style:italic; }
      .np-btn { background:#2a2a27; border:1px solid #3a3a35; color:#e8e6e1; font-size:12px; padding:4px 11px; border-radius:5px; cursor:pointer; }
      .np-btn.primary { background:#2563eb; border-color:#2563eb; }
      .np-btn.danger { background:#3a1414; border-color:#5a1e1e; color:#f87171; }
      .np-btn:disabled { opacity:0.4; cursor:not-allowed; }
      .np-actions { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:10px 0 4px; }
      .np-spacer { flex:1; }
      .np-ivlist { display:flex; flex-wrap:wrap; gap:6px; min-height:22px; }
      .np-chip { background:#141412; border:1px solid #2a2a27; border-radius:12px; font-size:11px; color:#e8e6e1; padding:3px 9px; display:inline-flex; align-items:center; gap:6px; }
      .np-chip.np-launch { border-left:3px solid #22c55e; }
      .np-chip.np-exit { border-left:3px solid #ef4444; }
      .np-chip.np-move { border-left:3px solid #3b82f6; }
      .np-chip.np-resize { border-left:3px solid #f59e0b; }
      .np-at { color:#8a8880; }
      .np-x { cursor:pointer; color:#8a8880; font-weight:700; }
      .np-x:hover { color:#ef4444; }
      .np-empty2 { color:#8a8880; font-size:12px; font-style:italic; }
      .np-summary { margin-top:10px; font-size:12px; color:#c9c7c0; }
      .np-noteline { color:#8a8880; font-size:11px; margin-top:2px; }
      .np-grid-scroll { overflow:auto; max-height:620px; }
      .np-grid { border-collapse:separate; border-spacing:0; font-size:12px; width:100%; }
      .np-grid th, .np-grid td { padding:5px 8px; text-align:center; white-space:nowrap; border-bottom:1px solid #232320; }
      .np-grid thead th { position:sticky; top:0; background:#141412; color:#8a8880; font-weight:500; z-index:2; }
      .np-grid th.np-sticky, .np-grid td.np-sticky { position:sticky; left:0; background:#1e1e1c; text-align:left; z-index:1; }
      .np-grid thead th.np-sticky { z-index:3; background:#141412; }
      .np-name { color:#e8e6e1; font-weight:500; max-width:200px; overflow:hidden; text-overflow:ellipsis; }
      .np-reg { color:#8a8880; text-align:left; font-size:11px; }
      .np-empty { color:#3a3a35; }
      .np-d { font-size:9px; margin-left:3px; font-weight:700; }
      /* glide-path controls + table */
      .np-ctrls { display:flex; align-items:center; gap:10px; margin-bottom:10px; }
      .np-seg { display:inline-flex; gap:4px; }
      .np-glide th.np-numh { text-align:right; }
      .np-glide td.np-num { text-align:right; color:#c9c7c0; white-space:nowrap; }
      .np-glide td.np-contract { color:#8a8880; font-size:11px; }
      .np-fillcell { padding:3px 5px !important; min-width:52px; }
      .np-fill { position:relative; display:block; height:17px; border-radius:3px; overflow:hidden; background:#141412; }
      .np-fillbar { position:absolute; left:0; top:0; bottom:0; border-right:2px solid; border-color:transparent; }
      .np-filltxt { position:relative; z-index:1; display:block; text-align:center; line-height:17px; font-weight:600; font-size:11px; }
      .np-caret { color:#8a8880; font-size:10px; margin-right:2px; }
      .np-grow .np-name { cursor:pointer; }
      .np-grow:hover .np-name { color:#fff; }
      .np-consbadge { background:#2a2140; border:1px solid #4c3a7a; color:#c4b5fd; font-size:10px; padding:0 5px; border-radius:8px; margin-left:4px; }
      .np-step { display:inline-flex; align-items:center; gap:4px; }
      .np-stepb { background:#141412; border:1px solid #2a2a27; color:#e8e6e1; width:20px; height:20px; border-radius:4px; cursor:pointer; line-height:1; }
      .np-stepb:hover { background:#2a2a27; }
      .np-stepv { min-width:44px; text-align:right; color:#c4b5fd; font-size:11px; }
      .np-drill td { background:#141412; padding:0 !important; }
      .np-drillbox { padding:12px 16px; }
      .np-drillhead { color:#8a8880; font-size:12px; margin-bottom:8px; }
      .np-grouphd { color:#e8e6e1; font-size:12px; margin:10px 0 4px; }
      .np-mtbl { border-collapse:collapse; font-size:11px; width:100%; margin-bottom:6px; }
      .np-mtbl th { color:#8a8880; font-weight:500; text-align:right; padding:3px 7px; }
      .np-mtbl td { text-align:right; padding:3px 7px; color:#c9c7c0; border-bottom:1px solid #232320; }
      .np-mtbl th.np-mname, .np-mtbl td.np-mname { text-align:left; color:#e8e6e1; }
      .np-mbadge { font-size:9px; margin-left:5px; font-weight:600; }
      .np-mmore { color:#8a8880; font-style:italic; text-align:left !important; }
      /* relief plan / action queue / timeline */
      .np-btn.accent { background:#3a2a12; border-color:#7a5a1e; color:#fbbf24; }
      .np-relsum { display:flex; gap:16px; flex-wrap:wrap; margin-bottom:8px; font-size:13px; color:#c9c7c0; }
      .np-relstat b { font-size:15px; }
      .np-dim { color:#8a8880; font-weight:400; font-size:11px; }
      .np-unrel { background:#2a1414; border:1px solid #5a1e1e; border-radius:6px; padding:8px 10px; margin-bottom:8px; font-size:12px; color:#f8b4b4; }
      .np-unrel-chip { display:inline-block; background:#3a1414; border-radius:8px; padding:1px 7px; margin:2px; font-size:11px; }
      .np-aq-title { font-size:12px; font-weight:600; color:#e8e6e1; margin:12px 0 6px; }
      .np-aqtbl { border-collapse:collapse; width:100%; font-size:12px; }
      .np-aqtbl th { position:sticky; top:0; background:#141412; color:#8a8880; font-weight:500; text-align:left; padding:5px 8px; }
      .np-aqtbl td { padding:5px 8px; border-bottom:1px solid #232320; color:#c9c7c0; vertical-align:top; }
      .np-aq-mo { white-space:nowrap; color:#e8e6e1; }
      .np-aq-site { white-space:nowrap; color:#e8e6e1; font-weight:500; }
      .np-akind { font-weight:600; }
      .np-aq-ba { white-space:nowrap; font-weight:600; }
      .np-aq-rsn { color:#8a8880; }
      .np-tl td, .np-tl th { text-align:center; min-width:44px; }
      .np-tlmark { display:inline-block; width:18px; height:18px; line-height:16px; border:1px solid; border-radius:4px; font-size:11px; font-weight:700; }
      .np-tllegend { margin-top:6px; font-size:11px; display:flex; gap:14px; }
      /* region drill-down rows */
      .np-rrow td { background:#20201d; border-bottom:1px solid #33332e; }
      .np-rrow .np-rname { cursor:pointer; color:#e8e6e1; font-weight:700; }
      .np-rrow:hover .np-rname { color:#fff; }
      .np-rrow td.np-reg { color:#8a8880; font-size:11px; }
    </style>`;
  }
})();
