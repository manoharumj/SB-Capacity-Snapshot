/**
 * capacity_panel.js — Phase 2 of merger plan.
 * Unified panel that replaces Capacity Plan + Plan Sandbox + Site Occupancy
 * in the top nav. Three internal sub-tabs (Network / Sites / Actions),
 * one backend fetch (/api/capacity-outlook), forecast_ts canonical.
 *
 * Row expansion in the Sites tab links into the legacy panels for the
 * heavy drill-downs (per-merchant trend, full reconciliation grid). Those
 * panels are still in the DOM, just unrouted from the top nav.
 */
(function () {
  'use strict';

  let _co        = null;     // /api/capacity-outlook payload
  let _activeSub = 'network';
  let _building  = false;
  let _siteSort  = { col: 'w13', dir: 'desc' };

  window.buildCapacityPanel = function () {
    if (_building) return;
    _building = true;
    const root = document.getElementById('capacityRoot');
    if (!root) { _building = false; return; }
    if (_co) {
      _renderShell(root);
      _building = false;
      return;
    }
    fetch('/api/capacity-outlook')
      .then(r => r.json())
      .then(data => { _co = data; _renderShell(root); })
      .catch(err => {
        root.innerHTML = `<div style="text-align:center;padding:40px;color:var(--red);">
          Failed to load /api/capacity-outlook: ${_esc(String(err))}
        </div>`;
      })
      .finally(() => { _building = false; });
  };

  // Projection file build date (2026-12-14). The date above is when THIS page
  // payload was assembled -- always today -- so on its own it made a month-old
  // projection look fresh. Show the file's own build date, amber > 3 days,
  // red > 7 (thresholds come from the backend).
  function _projFileBadge(pf) {
    if (!pf || !pf.built) {
      const why = pf && pf.level === 'missing' ? 'no projection file' : 'projection age unknown';
      return `<span style="color:#c0392b;font-weight:600">${_esc(why)}</span>`;
    }
    const col = pf.level === 'red' ? '#c0392b' : pf.level === 'amber' ? '#d68910' : 'inherit';
    const wt  = pf.level === 'ok' ? '400' : '600';
    const tip = `${pf.name} built ${pf.built} (${pf.age_days} days old). ` +
                `Rebuilt only by the chain's canonical step (--profile full).`;
    const note = pf.level === 'ok' ? '' : ` &mdash; ${_esc(String(pf.age_days))} days old`;
    return `<span title="${_esc(tip)}" style="color:${col};font-weight:${wt}">` +
           `projection built ${_esc(pf.built)}${note}</span>`;
  }

  // ── Shell with sub-tabs ────────────────────────────────────────────────
  function _renderShell(root) {
    const ds = (_co && _co.data_status) || {};
    const gen = (_co && _co.generated_at) || '';
    root.innerHTML = `
      <div class="cap-wrap">
        <div class="cap-head">
          <div>
            <div class="cap-title">Capacity</div>
            <div class="cap-meta">
              ${_esc((gen || '').split('T')[0] || gen)}
              &middot; ${_projFileBadge(ds.projection_file)}
              &middot; projection: ${_esc(ds.projection_source || '—')}
              (${ds.horizon_weeks || '?'} wk)
              &middot; ${_co ? Object.keys(_co.sites || {}).length : 0} sites
            </div>
          </div>
          <div class="cap-subnav">
            <button class="cap-stab ${_activeSub==='network' ? 'active':''}" data-sub="network">Network</button>
            <button class="cap-stab ${_activeSub==='sites'   ? 'active':''}" data-sub="sites">Sites</button>
            <button class="cap-stab ${_activeSub==='actions' ? 'active':''}" data-sub="actions">Actions</button>
          </div>
        </div>
        <div id="capBody"></div>
      </div>
      ${_styles()}
    `;
    root.querySelectorAll('.cap-stab').forEach(b =>
      b.addEventListener('click', () => { _activeSub = b.dataset.sub; _renderShell(root); }));
    const body = root.querySelector('#capBody');
    if (_activeSub === 'network') body.innerHTML = _renderNetwork();
    else if (_activeSub === 'sites') _renderSites(body);
    else if (_activeSub === 'actions') body.innerHTML = _renderActions();
  }

  // ── Network sub-tab ────────────────────────────────────────────────────
  function _renderNetwork() {
    const n  = _co.network || {};
    const cc = n.capacity_changes || {};
    const ops = n.sandbox_ops || {};
    const sales = n.sandbox_sales || {};
    return `
      <div class="cap-card">
        <div class="cap-h">Network projection</div>
        <div class="cap-trio">
          <div class="ol-num"><div class="lbl">Today</div>
            <div class="val">${_pct(n.current_pct)}</div>
            <div class="sub">${_num(n.eff_cap_st)} cu ft eff. capacity</div></div>
          <div class="ol-num"><div class="lbl">In 13 weeks</div>
            <div class="val">${_pct(n.w13_pct)}</div>
            <div class="sub">${_chip(n.st_status)} · ${cc.opening_count_st || 0} launches · ${cc.closing_count_st || 0} exits</div></div>
          <div class="ol-num"><div class="lbl">In 26 weeks</div>
            <div class="val">${_pct(n.w26_pct)}</div>
            <div class="sub">${_chip(n.mt_status)} · ${cc.opening_count_mt || 0} launches · ${cc.closing_count_mt || 0} exits</div></div>
        </div>
        <div class="cap-driver">
          13-wk drivers:
          <span class="${_signCls(n.pipeline_cube_st)}">${_signed(n.pipeline_cube_st)} pipeline</span> &middot;
          <span class="${_signCls(n.wro_cube_st)}">${_signed(n.wro_cube_st)} WRO</span> &middot;
          <span class="${_signCls(n.organic_cube_st)}">${_signed(n.organic_cube_st)} organic</span> &middot;
          <span class="pos">+${_cube(cc.new_capacity_st)} launches</span> &middot;
          <span class="neg">&minus;${_cube(cc.cap_removed_st)} exits</span>
        </div>
        ${_renderStressScenario(n)}
      </div>

      ${ops.clean_w13_pct != null ? `
      <div class="cap-card">
        <div class="cap-h">Phantom split <span class="cap-h-sub">— Sandbox overlay</span></div>
        <div class="cap-trio">
          <div class="ol-num"><div class="lbl">Worst case (13wk)</div>
            <div class="val">${_pct(ops.worst_w13_pct)}</div>
            <div class="sub">${_chip(ops.worst_w13_status)}</div></div>
          <div class="ol-num"><div class="lbl">Clean (subtract phantom)</div>
            <div class="val">${_pct(ops.clean_w13_pct)}</div>
            <div class="sub">${_chip(ops.clean_w13_status)}</div></div>
          <div class="ol-num"><div class="lbl">Phantom delta</div>
            <div class="val">${ops.phantom_delta_w13 != null ? '+' + Number(ops.phantom_delta_w13).toFixed(1) + 'pp' : '—'}</div>
            <div class="sub">${(sales.stuck_count || 0)} STUCK · ${(sales.pending_count || 0)} PENDING</div></div>
        </div>
      </div>` : ''}

      ${(cc.opening_sites_mt && cc.opening_sites_mt.length) ? `
      <div class="cap-card">
        <div class="cap-h">Launches penciled in <span class="cap-h-sub">— next 6 months</span></div>
        <table class="cap-tbl">
          <thead><tr><th style="width:90px;">Open Date</th><th>Site</th><th>Region · Type</th><th class="num">Capacity</th></tr></thead>
          <tbody>
            ${cc.opening_sites_mt.slice().sort((a,b) => String(a.open_date||'').localeCompare(b.open_date||''))
              .map(l => `<tr>
                <td style="color:var(--muted);font-size:12px;">${_esc(l.open_date||'')}</td>
                <td><strong>${_esc(l.site||'')}</strong></td>
                <td style="color:var(--muted);font-size:12px;">${_esc(l.region||'')} · ${_esc(l.location_type||'')}</td>
                <td class="num"><strong>+${_num(l.cuft||0)}</strong> cu ft</td>
              </tr>`).join('')}
          </tbody>
        </table>
        <div style="text-align:right;color:var(--muted);font-size:11px;margin-top:8px;">
          Total: <strong>+${_cube(cc.new_capacity_mt)}</strong> cu ft over ${cc.opening_count_mt} sites
        </div>
      </div>` : ''}
    `;
  }

  // ── Stress callout: what happens if launches are delayed ──────────────
  function _renderStressScenario(n) {
    const cc = n.capacity_changes || {};
    if (cc.stress_w13 == null && cc.stress_w26 == null) return '';
    // adjusted = with launches (the headline number); stress = without launches
    const baseW13   = cc.adjusted_w13 != null ? cc.adjusted_w13 : n.w13_pct;
    const baseW26   = cc.adjusted_w26 != null ? cc.adjusted_w26 : n.w26_pct;
    const stressW13 = cc.stress_w13;
    const stressW26 = cc.stress_w26;
    const dW13 = (stressW13 != null && baseW13 != null) ? (stressW13 - baseW13) : null;
    const dW26 = (stressW26 != null && baseW26 != null) ? (stressW26 - baseW26) : null;
    const sStatus13 = stressW13 >= 85 ? 'At Risk' : stressW13 >= 75 ? 'Watch' : stressW13 >= 60 ? 'On Track' : 'Needs Fill';
    const sStatus26 = stressW26 >= 85 ? 'At Risk' : stressW26 >= 75 ? 'Watch' : stressW26 >= 60 ? 'On Track' : 'Needs Fill';
    const sign = (v) => v == null ? '' : (v > 0 ? '+' : '') + v.toFixed(1) + 'pp';
    const cls  = (v) => v == null ? '' : (v >= 0 ? 'neg' : 'pos');
    return `
      <div class="cap-stress">
        <div class="cap-stress-h">If launches are delayed (no new sites coming online):</div>
        <div class="cap-stress-row">
          <div>13-wk: <strong>${_pct(stressW13)}</strong> ${_chip(sStatus13)}
            <span class="${cls(dW13)}" style="font-weight:600;">(${sign(dW13)} vs base)</span></div>
          <div>26-wk: <strong>${_pct(stressW26)}</strong> ${_chip(sStatus26)}
            <span class="${cls(dW26)}" style="font-weight:600;">(${sign(dW26)} vs base)</span></div>
        </div>
      </div>
    `;
  }

  // ── Sites sub-tab ──────────────────────────────────────────────────────
  function _renderSites(body) {
    const sitesObj = _co.sites || {};
    const rows = Object.entries(sitesObj).map(([name, s]) => {
      const p = s.plan || {};
      const st = p.st || {};
      const mt = p.mt || {};
      const sb = s.sandbox || {};
      const clean = sb.clean || {};
      const conc  = sb.concentration || {};
      return {
        name,
        region:    p.region,
        current:   p.current_pct,
        w13:       st.w13_pct,
        w26:       mt.w26_pct,
        status_st: st.status,
        status_mt: mt.status,
        clean_w13: (clean.st && clean.st.clean_pct) != null ? clean.st.clean_pct : st.w13_pct,
        phantom:   clean.phantom_cube || 0,
        top2:      conc.top2_share_pct || 0,
        close:     p.close_date,
        plan: p, sandbox: sb, occupancy: s.occupancy || {},
        weekly:    s.weekly || [],
      };
    });

    const sortFn = (a, b) => {
      const k = _siteSort.col;
      const av = a[k]; const bv = b[k];
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      if (typeof av === 'string') return _siteSort.dir === 'asc' ? av.localeCompare(bv) : bv.localeCompare(av);
      return _siteSort.dir === 'asc' ? av - bv : bv - av;
    };
    rows.sort(sortFn);

    const th = (key, label, align='left') => {
      const isActive = _siteSort.col === key;
      const arrow = isActive ? (_siteSort.dir === 'asc' ? ' ▲' : ' ▼') : '';
      return `<th data-sort="${key}" style="text-align:${align};cursor:pointer;${isActive?'color:var(--text);':''}">${label}${arrow}</th>`;
    };

    body.innerHTML = `
      <div class="cap-card">
        <div class="cap-h">Site triage <span class="cap-h-sub">— click row to expand</span></div>
        <table class="cap-tbl">
          <thead><tr>
            ${th('name','Site')}
            ${th('region','Region')}
            ${th('current','Today','right')}
            ${th('w13','W13','right')}
            ${th('clean_w13','Clean W13','right')}
            ${th('w26','W26','right')}
            ${th('status_st','ST','left')}
            ${th('phantom','Phantom','right')}
            ${th('top2','Top-2','right')}
            ${th('close','Closes','left')}
          </tr></thead>
          <tbody>
            ${rows.map((r, i) => _renderSiteRow(r, i)).join('')}
          </tbody>
        </table>
      </div>
    `;
    body.querySelectorAll('th[data-sort]').forEach(h => h.addEventListener('click', () => {
      const k = h.dataset.sort;
      if (_siteSort.col === k) _siteSort.dir = _siteSort.dir === 'asc' ? 'desc' : 'asc';
      else { _siteSort.col = k; _siteSort.dir = (k === 'name' || k === 'region') ? 'asc' : 'desc'; }
      _renderSites(body);
    }));
    body.querySelectorAll('tr.cap-srow').forEach(tr => tr.addEventListener('click', () => {
      const idx = parseInt(tr.dataset.idx, 10);
      const drawer = body.querySelector('tr.cap-sdrawer[data-idx="' + idx + '"]');
      if (!drawer) return;
      drawer.style.display = drawer.style.display === 'none' ? 'table-row' : 'none';
    }));
  }

  function _renderSiteRow(r, idx) {
    const stChip = _chip(r.status_st);
    const closeStr = r.close
      ? `<span style="color:var(--amber);font-size:11px;">${_esc(r.close)}</span>`
      : '<span style="color:var(--muted);">—</span>';
    return `
      <tr class="cap-srow" data-idx="${idx}">
        <td><strong>${_esc(r.name)}</strong></td>
        <td style="color:var(--muted);font-size:12px;">${_esc(r.region || '—')}</td>
        <td class="num">${_pct(r.current)}</td>
        <td class="num"><strong>${_pct(r.w13)}</strong></td>
        <td class="num">${_pct(r.clean_w13)}</td>
        <td class="num">${_pct(r.w26)}</td>
        <td>${stChip}</td>
        <td class="num">${r.phantom > 0 ? _cube(r.phantom) : '—'}</td>
        <td class="num">${r.top2 > 0 ? Number(r.top2).toFixed(0) + '%' : '—'}</td>
        <td>${closeStr}</td>
      </tr>
      <tr class="cap-sdrawer" data-idx="${idx}" style="display:none;">
        <td colspan="10" style="padding:14px 18px;">
          ${_renderSiteDrawer(r)}
        </td>
      </tr>
    `;
  }

  function _renderSiteDrawer(r) {
    const p = r.plan; const sb = r.sandbox;
    const st = p.st || {}; const mt = p.mt || {};
    const rec = (sb.reconciliation || {});
    const recRows = (rec.rows || []).slice(0, 8);
    const conc = sb.concentration || {};
    const weekly = r.weekly || [];

    // ── Weekly pallet table — explicit-math reconciliation ─────────────
    // Math: pallets[t+1] = max(0, pallets[t] + inbound[t+1] - outbound[t+1])
    const cap_pallets = (p.total_cube || 0) / 60;
    const startPallets = (p.occupied_now || 0) / 60;
    const weeklyTbl = weekly.length ? `
      <table class="cap-tbl small">
        <thead><tr>
          <th>Week starting</th>
          <th class="num">Pallets EOW</th>
          <th class="num">&Delta;</th>
          <th class="num">Inbound</th>
          <th class="num">Outbound</th>
          <th class="num">Util</th>
        </tr></thead>
        <tbody>
          <tr style="background:var(--panel2);">
            <td><strong>Today</strong></td>
            <td class="num"><strong>${_num(Math.round(startPallets))}</strong></td>
            <td class="num">&mdash;</td>
            <td class="num">&mdash;</td>
            <td class="num">&mdash;</td>
            <td class="num">${_pct(p.current_pct)}</td>
          </tr>
          ${weekly.map(w => {
            const utilPct = cap_pallets > 0 ? (w.current_pallets / cap_pallets * 100) : 0;
            const isHot = utilPct >= 85;
            const dlt = Math.round(w.delta_pallets);
            return `<tr>
              <td>${_esc(_fmtSun(w.weekstart))}</td>
              <td class="num"${isHot ? ' style="color:var(--red);font-weight:600;"':''}>${_num(Math.round(w.current_pallets))}</td>
              <td class="num" style="${dlt>0?'color:var(--green);':dlt<0?'color:var(--red);':''}">${dlt>0?'+':''}${_num(dlt)}</td>
              <td class="num" style="color:var(--green);">${w.inbound_pallets > 0 ? '+' + _num(Math.round(w.inbound_pallets)) : '&mdash;'}</td>
              <td class="num" style="color:var(--red);">${w.outbound_pallets > 0 ? '&minus;' + _num(Math.round(w.outbound_pallets)) : '&mdash;'}</td>
              <td class="num"${isHot ? ' style="color:var(--red);font-weight:600;"':''}>${utilPct.toFixed(1)}%</td>
            </tr>`;
          }).join('')}
        </tbody>
      </table>` : '<div class="cap-empty">No forecast deltas for this site (likely a virtual / merchant-specific entry).</div>';

    // ── Per-week merchant arrivals (collapsed by week) ─────────────────
    const allMerchants = [];
    weekly.forEach(w => (w.merchants || []).forEach(m =>
      allMerchants.push({ ...m, weekstart: w.weekstart })));
    allMerchants.sort((a, b) => (b.pallets || 0) - (a.pallets || 0));
    const merchantsTbl = allMerchants.length ? `
      <table class="cap-tbl small">
        <thead><tr>
          <th>Week</th><th>Merchant</th><th>Stage</th><th class="num">Pallets</th><th>Arrival</th>
        </tr></thead>
        <tbody>
          ${allMerchants.slice(0, 25).map(m => `<tr>
            <td style="color:var(--muted);font-size:11px;">${_esc(_fmtSun(m.weekstart))}</td>
            <td>${_esc(m.company || '?')}${m.overdue ? ' <span style="color:var(--red);font-size:10px;font-weight:600;">overdue</span>' : ''}</td>
            <td style="font-size:11px;color:var(--muted);">${_esc(m.stage || '')}</td>
            <td class="num"><strong>+${_num(Math.round(m.pallets || 0))}</strong></td>
            <td style="color:var(--muted);font-size:11px;">${_esc(m.arrival || '—')}</td>
          </tr>`).join('')}
        </tbody>
      </table>
      ${allMerchants.length > 25 ? `<div class="cap-dr-meta" style="text-align:right;">+${allMerchants.length - 25} more arrivals not shown</div>` : ''}` :
      '<div class="cap-empty">No merchant arrivals scheduled in next 13 weeks.</div>';

    return `
      <div class="cap-drawer-2col">
        <div>
          <div class="cap-dh">Weekly outlook
            <span class="cap-h-sub">&mdash; explicit math: pallets[t+1] = pallets[t] + inbound &minus; outbound (1 PE = 60 cu ft)</span>
          </div>
          ${weeklyTbl}
          <div class="cap-dr-meta" style="margin-top:8px;">
            Site capacity: <strong>${_num(Math.round(cap_pallets))}</strong> pallets
            (${_num(p.total_cube)} cu ft)
            &middot; w13: <strong>${_pct(st.w13_pct)}</strong> ${_chip(st.status)}
            &middot; w26: <strong>${_pct(mt.w26_pct)}</strong> ${_chip(mt.status)}
            ${p.close_date ? `&middot; <span style="color:var(--amber);">closing ${_esc(p.close_date)}</span>` : ''}
            ${st.w13_pct_regression != null ? `<br><span style="color:var(--muted);font-size:10px;">For reference, regression-based w13: ${_pct(st.w13_pct_regression)} (vs explicit ${_pct(st.w13_pct)})</span>` : ''}
          </div>
        </div>

        <div>
          <div class="cap-dh">Merchant arrivals
            <span class="cap-h-sub">&mdash; ${allMerchants.length} in next 13 weeks</span>
          </div>
          ${merchantsTbl}
        </div>
      </div>

      ${recRows.length ? `
      <div class="cap-card" style="margin-top:14px;">
        <div class="cap-dh">Overdue pipeline
          ${rec.verdict_counts ? '<span class="cap-h-sub">&mdash; ' + Object.entries(rec.verdict_counts).map(([k,v]) => v+' '+k).join(' &middot; ') + '</span>' : ''}
        </div>
        <table class="cap-tbl small">
          <thead><tr><th>Merchant</th><th>Verdict</th><th class="num">Days</th><th class="num">Pallets</th></tr></thead>
          <tbody>
            ${recRows.map(rw => `<tr>
              <td>${_esc(rw.company || rw.UserId || '?')}</td>
              <td>${_verdictChip(rw.verdict)}</td>
              <td class="num">${rw.days_overdue != null ? rw.days_overdue : '—'}</td>
              <td class="num">${_num(Math.round((rw.cube || rw.EstimatedCube || 0) / 60))}</td>
            </tr>`).join('')}
          </tbody>
        </table>
        ${conc.top2_share_pct ? `<div class="cap-dr-meta" style="margin-top:8px;">
          Top-2 merchants: <strong>${Number(conc.top2_share_pct).toFixed(0)}%</strong>
          of ${_num(Math.round((conc.total_pipeline_cube||0)/60))} pallets pipeline
          &mdash; ${_esc((conc.top2_companies || []).join(', '))}
        </div>` : ''}
      </div>` : ''}
    `;
  }

  // ── Actions sub-tab ────────────────────────────────────────────────────
  function _renderActions() {
    const aq = _co.action_queue || { rows: [], ops_count: 0, sales_count: 0 };
    const ops   = aq.rows.filter(r => r.track === 'ops');
    const sales = aq.rows.filter(r => r.track === 'sales');

    const tbl = (rows, emptyMsg) => rows.length ? `
      <table class="cap-tbl">
        <thead><tr><th>Site</th><th>Region</th><th>Reason</th><th>Horizon</th><th class="num">Value</th></tr></thead>
        <tbody>
          ${rows.map(r => `<tr>
            <td><strong>${_esc(r.site || '?')}</strong></td>
            <td style="color:var(--muted);">${_esc(r.region || '—')}</td>
            <td>${_esc(r.reason)}</td>
            <td style="color:var(--muted);font-size:11px;">${_esc(r.horizon || '—')}</td>
            <td class="num">${r.value != null ? (typeof r.value === 'number' ? Number(r.value).toFixed(1) + (r.value > 100 || r.value < 1 ? '' : '%') : _esc(r.value)) : '—'}</td>
          </tr>`).join('')}
        </tbody>
      </table>` : `<div class="cap-empty">${emptyMsg}</div>`;

    return `
      <div class="cap-card">
        <div class="cap-h">Ops queue <span class="cap-h-sub">— ${ops.length} items, real capacity problems</span></div>
        ${tbl(ops, 'No ops actions queued. Network is healthy on this horizon.')}
      </div>
      <div class="cap-card">
        <div class="cap-h">Sales queue <span class="cap-h-sub">— ${sales.length} items, pipeline hygiene</span></div>
        ${tbl(sales, 'No sales actions queued.')}
      </div>
    `;
  }

  // ── Helpers + scoped styles ────────────────────────────────────────────
  function _esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }
  function _pct(v)  { return v == null || isNaN(v) ? '—' : Number(v).toFixed(1) + '%'; }
  function _num(v)  { return v == null ? '—' : Number(v).toLocaleString(); }
  function _cube(v) {
    if (v == null) return '—';
    v = Number(v);
    if (Math.abs(v) >= 1e6) return (v/1e6).toFixed(1) + 'M';
    if (Math.abs(v) >= 1e3) return (v/1e3).toFixed(0) + 'K';
    return v.toFixed(0);
  }
  function _signed(v) {
    if (v == null) return '—';
    return (v >= 0 ? '+' : '−') + _cube(Math.abs(v)) + ' cu ft';
  }
  function _signCls(v) { return (v == null ? '' : (v >= 0 ? 'pos' : 'neg')); }
  function _fmtSun(yyyymmdd) {
    if (!yyyymmdd) return '—';
    const m = String(yyyymmdd).match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return String(yyyymmdd);
    const [, , mm, dd] = m;
    const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    return `Sun ${months[parseInt(mm,10)-1]} ${parseInt(dd,10)}`;
  }
  function _chip(status) {
    if (!status) return '';
    const cls = {'At Risk':'chip-atrisk','Watch':'chip-watch','On Track':'chip-ontrack','Needs Fill':'chip-needsfill'}[status] || 'chip-zeroed';
    return `<span class="ol-chip ${cls}">${_esc(status)}</span>`;
  }
  function _verdictChip(v) {
    if (!v) return '<span style="color:var(--muted);">—</span>';
    const cls = {'STUCK':'chip-stuck','PENDING':'chip-pending','LIVE':'chip-live'}[v] || 'chip-zeroed';
    return `<span class="ol-chip ${cls}">${_esc(v)}</span>`;
  }
  function _styles() {
    // Match the dashboard's existing dark theme — uses CSS variables defined
    // in styles.css (--bg, --panel, --panel2, --border, --text, --muted, and
    // --red/--amber/--green/--blue/--purple plus their *-bg variants).
    return `<style>
      .cap-wrap         { max-width:1280px; margin:0 auto; }
      .cap-head         { display:flex; justify-content:space-between; align-items:center;
                          padding:10px 4px 14px; gap:14px; flex-wrap:wrap; }
      .cap-title        { font-size:22px; font-weight:600; color:var(--text); letter-spacing:-0.02em; }
      .cap-meta         { color:var(--muted); font-size:12px; margin-top:2px; }
      .cap-subnav       { display:flex; gap:4px; border:1px solid var(--border); border-radius:8px;
                          padding:3px; background:var(--panel2); }
      .cap-stab         { padding:6px 14px; border:0; background:transparent; border-radius:6px;
                          font-size:12px; color:var(--muted); cursor:pointer; font-weight:500; }
      .cap-stab:hover   { color:var(--text); }
      .cap-stab.active  { background:var(--blue-bg); color:var(--blue); }

      .cap-card         { background:var(--panel); border:1px solid var(--border); border-radius:10px;
                          padding:18px 22px; margin-bottom:16px; }
      .cap-h            { font-size:14px; font-weight:600; color:var(--text); margin-bottom:14px; }
      .cap-h-sub        { color:var(--muted); font-weight:400; font-size:11px; }

      .cap-trio         { display:grid; grid-template-columns:repeat(3,1fr); gap:14px; margin-bottom:14px; }
      .ol-num           { padding:14px 16px; border:1px solid var(--border); border-radius:8px;
                          background:var(--panel2); }
      .ol-num .lbl      { color:var(--muted); font-size:11px; text-transform:uppercase;
                          letter-spacing:0.06em; font-weight:600; }
      .ol-num .val      { font-size:30px; font-weight:600; color:var(--text); line-height:1.1;
                          margin-top:4px; font-variant-numeric:tabular-nums; }
      .ol-num .sub      { color:var(--muted); font-size:11px; margin-top:4px; }
      .cap-driver       { font-size:12px; color:var(--text); padding-top:12px;
                          border-top:1px dashed var(--border); }
      .cap-driver .pos  { color:var(--green); font-weight:600; }
      .cap-driver .neg  { color:var(--red);   font-weight:600; }

      .cap-tbl          { width:100%; border-collapse:collapse; font-size:13px; color:var(--text); }
      .cap-tbl th       { text-align:left; font-weight:600; color:var(--muted);
                          font-size:11px; text-transform:uppercase; letter-spacing:0.05em;
                          padding:8px 10px; border-bottom:1px solid var(--border); user-select:none;
                          background:var(--panel2); }
      .cap-tbl th:hover { color:var(--text); }
      .cap-tbl td       { padding:9px 10px; border-bottom:1px solid var(--border);
                          font-variant-numeric:tabular-nums; vertical-align:middle; }
      .cap-tbl .num     { text-align:right; }
      .cap-srow         { cursor:pointer; }
      .cap-srow:hover td{ background:var(--panel2); }
      .cap-tbl.small td,
      .cap-tbl.small th { padding:6px 8px; font-size:12px; }
      .cap-empty        { padding:22px; text-align:center; color:var(--muted); font-size:12px; }

      .cap-drawer-grid  { display:grid; grid-template-columns:repeat(3,1fr); gap:24px; }
      .cap-drawer-2col  { display:grid; grid-template-columns:2fr 1fr; gap:24px; }
      @media (max-width:1024px){ .cap-drawer-2col{ grid-template-columns:1fr; } }
      .cap-sdrawer td   { background:var(--panel) !important; border-top:1px solid var(--border); }
      .cap-stress       { margin-top:14px; padding:12px 16px; border-left:3px solid var(--amber);
                          background:var(--amber-bg); border-radius:0 6px 6px 0; }
      .cap-stress-h     { font-size:11px; font-weight:600; color:var(--amber); text-transform:uppercase;
                          letter-spacing:0.05em; margin-bottom:6px; }
      .cap-stress-row   { display:flex; gap:32px; flex-wrap:wrap; font-size:13px; color:var(--text);
                          font-variant-numeric:tabular-nums; }
      .cap-dh           { font-size:12px; font-weight:600; color:var(--text); margin-bottom:8px;
                          text-transform:uppercase; letter-spacing:0.05em; }
      .cap-dr           { font-size:13px; color:var(--text); padding:3px 0;
                          font-variant-numeric:tabular-nums; }
      .cap-dr-meta      { color:var(--muted); font-size:11px; margin-top:8px; line-height:1.5; }

      .ol-chip          { display:inline-block; padding:2px 9px; border-radius:999px;
                          font-size:11px; font-weight:600; line-height:1.6; border:1px solid transparent; }
      .chip-atrisk      { background:var(--red-bg);    color:var(--red);    border-color:var(--red); }
      .chip-watch       { background:var(--amber-bg);  color:var(--amber);  border-color:var(--amber); }
      .chip-ontrack     { background:var(--green-bg);  color:var(--green);  border-color:var(--green); }
      .chip-needsfill   { background:var(--blue-bg);   color:var(--blue);   border-color:var(--blue); }
      .chip-stuck       { background:var(--red-bg);    color:var(--red);    border-color:var(--red); font-weight:700; }
      .chip-pending     { background:var(--amber-bg);  color:var(--amber);  border-color:var(--amber); }
      .chip-live        { background:var(--green-bg);  color:var(--green);  border-color:var(--green); }
      .chip-zeroed      { background:var(--panel2);    color:var(--muted);  border-color:var(--border); }
    </style>`;
  }

  // ── Self-init (Capacity is the default tab; switchTab won't fire) ──────
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => window.buildCapacityPanel());
  } else {
    window.buildCapacityPanel();
  }
})();
