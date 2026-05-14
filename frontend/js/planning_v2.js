// Planning Sandbox — overlays /api/planning-sandbox results.
// Two parallel workstreams sharing the same data:
//   SALES TRACK: overdue reconciliation → "is it coming or kill it?"
//   OPS TRACK:   clean (future-only) projection vs worst-case → "what to actually plan for"

let _planSbxData = null;
let _planSbxView = 'st';   // 'st' = wk13, 'mt' = wk26

const VERDICT_COLOR_VAR = {
  'STUCK':            'var(--red)',
  'PENDING':          'var(--blue)',
  'WAS LIVE, ZEROED': 'var(--amber)',
  'LIVE':             'var(--green)',
  'NO USER ID':       'var(--muted)',
};

// Gastank V2 bucket vocabulary — see build_gastank_v2.classify_bucket
const BUCKET_LABEL = {
  'pipeline_only': 'PIPELINE',
  'deadwood':      'DEADWOOD',
  'established':   'ESTABLISHED',
  'new_lite':      'NEW',
};
const BUCKET_COLOR_VAR = {
  'pipeline_only': 'var(--blue)',     // legit incoming, just slow
  'deadwood':      'var(--purple)',   // frozen inventory at site
  'established':   'var(--green)',    // tenured + shipping
  'new_lite':      'var(--amber)',    // thin history, volatile
};
function _bucketBadge(b) {
  if (!b) return `<span style="color:var(--muted);font-weight:500;">—</span>`;
  const c = BUCKET_COLOR_VAR[b] || 'var(--muted)';
  const l = BUCKET_LABEL[b] || b.toUpperCase();
  return `<span style="color:${c};font-weight:700;font-size:9px;letter-spacing:0.4px;">${l}</span>`;
}

function _gastankStatusBanner(gs) {
  if (!gs) return '';
  if (gs.missing) {
    return `<div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--amber);background:rgba(255,176,32,0.08);border:1px solid rgba(255,176,32,0.3);border-radius:3px;padding:8px 12px;margin-bottom:10px;">
      ⚠ Gastank V2 file missing — bucket badges and Deadwood callout disabled. Run <code style="color:var(--text);">python -m backend.build_gastank_v2</code> to populate.
      ${gs.error ? `<div style="margin-top:4px;color:var(--muted);font-size:9.5px;">Last error: ${(gs.error||'').replace(/</g,'&lt;')}</div>` : ''}
    </div>`;
  }
  const ageDays = gs.mtime ? Math.floor((Date.now()/1000 - gs.mtime) / 86400) : null;
  if (ageDays !== null && ageDays >= 7) {
    return `<div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--amber);background:rgba(255,176,32,0.05);border:1px solid rgba(255,176,32,0.2);border-radius:3px;padding:6px 10px;margin-bottom:10px;">
      ◔ Gastank V2 is ${ageDays}d old (${gs.merchant_count?.toLocaleString()} merchants). Buckets may be stale.
    </div>`;
  }
  return '';
}

function _statusColor(status) {
  return status === 'At Risk'    ? 'var(--red)'
       : status === 'Watch'      ? 'var(--amber)'
       : status === 'On Track'   ? 'var(--green)'
       : status === 'Needs Fill' ? 'var(--blue)'
       : 'var(--muted)';
}

async function buildPlanningSandboxPanel() {
  const root = document.getElementById('planSbxPanel');
  if (!root) return;
  if (_planSbxData == null) {
    root.innerHTML = `<div style="padding:32px;text-align:center;color:var(--muted);font-family:'IBM Plex Mono',monospace;font-size:12px;">Loading sandbox…</div>`;
    try {
      const res = await fetch('/api/planning-sandbox');
      _planSbxData = await res.json();
    } catch (e) {
      root.innerHTML = `<div style="padding:32px;color:var(--red);font-family:'IBM Plex Mono',monospace;">Failed to load: ${e.message}</div>`;
      return;
    }
  }
  _renderPlanSbx();
}

function _renderPlanSbx() {
  const root = document.getElementById('planSbxPanel');
  if (!root || !_planSbxData) return;
  const d   = _planSbxData;
  const sb  = d.sandbox || {};
  const sales = sb.sales_track || {};
  const ops   = sb.ops_track   || {};

  root.innerHTML = `
    <div style="padding:0 0 12px;color:var(--text);">
      <div style="display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:12px;gap:12px;flex-wrap:wrap;">
        <div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:14px;font-weight:700;color:var(--text);letter-spacing:0.4px;">PLANNING SANDBOX</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);margin-top:3px;letter-spacing:0.3px;">
            Sales track (chase overdue) + Ops track (plan clean) — toggle horizon to see how phantom cube inflates projections
          </div>
        </div>
        <div style="display:flex;gap:6px;">
          ${_btn('st','Short-term (wk 13)')}
          ${_btn('mt','Mid-term (wk 26)')}
        </div>
      </div>

      ${_gastankStatusBanner(sb.gastank_status)}
      ${_salesTrack(sales, sb.thresholds)}
      ${_opsTrack(ops, sb.thresholds)}
      ${_siteTable(d)}
    </div>
  `;
}

function _btn(view, label) {
  const active = _planSbxView === view;
  return `<button onclick="setPlanSbxView('${view}')"
    style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;font-weight:600;letter-spacing:0.3px;
      background:${active?'var(--text)':'transparent'};color:${active?'var(--bg)':'var(--muted)'};
      border:1px solid ${active?'var(--text)':'var(--border)'};padding:6px 14px;border-radius:3px;cursor:pointer;
      transition:all .15s;">${label}</button>`;
}
function setPlanSbxView(v) { _planSbxView = v; _renderPlanSbx(); }

function _kpi(label, val, sub, color) {
  const c = color || 'var(--text)';
  return `<div style="flex:1;background:var(--panel);border:1px solid var(--border);border-radius:4px;padding:11px 14px;min-width:0;">
    <div style="font-family:'IBM Plex Mono',monospace;font-size:9.5px;font-weight:600;color:var(--muted);letter-spacing:0.6px;text-transform:uppercase;">${label}</div>
    <div style="font-family:'IBM Plex Mono',monospace;font-size:22px;font-weight:700;color:${c};margin-top:5px;line-height:1;">${val}</div>
    <div style="font-family:'IBM Plex Mono',monospace;font-size:9.5px;color:var(--muted);margin-top:4px;">${sub||''}</div>
  </div>`;
}

// ── SALES TRACK ─────────────────────────────────────────────────────────────
function _salesTrack(s, th) {
  const phantom_cube      = s.phantom_cube || 0;
  const phantom_pes       = s.phantom_pes  || 0;
  const phantom_clean     = s.phantom_pipeline_only_cube || 0;
  const phantom_unknown   = s.phantom_unclassified_cube  || 0;
  const deadwood_cube     = s.deadwood_cube  || 0;
  const deadwood_count    = s.deadwood_count || 0;
  return `
    <div style="border-left:3px solid var(--red);background:var(--panel);border:1px solid var(--border);border-radius:4px;padding:14px 16px;margin-bottom:14px;">
      <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:10px;">
        <div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:12px;font-weight:700;color:var(--red);letter-spacing:0.5px;">▸ SALES TRACK</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);margin-top:2px;">
            Phantom (kill or chase pipeline) + Deadwood (chase merchant to ship/exit) — both inflate site %s but need different actions.
          </div>
        </div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:11px;color:var(--text);text-align:right;">
          Phantom: <span style="color:var(--red);font-weight:700;">${phantom_cube.toLocaleString()} cu ft</span>
          · Deadwood: <span style="color:var(--purple);font-weight:700;">${deadwood_cube.toLocaleString()} cu ft</span>
        </div>
      </div>
      <div style="display:flex;gap:8px;">
        ${_kpi('STUCK', `${(s.stuck_count||0).toLocaleString()}`, `${(s.stuck_pes||0).toLocaleString()} PEs · ${(s.stuck_cube||0).toLocaleString()} cu ft · ≥${th?.stuck_days_min||60}d overdue`, 'var(--red)')}
        ${_kpi('PENDING', `${(s.pending_count||0).toLocaleString()}`, `${(s.pending_pes||0).toLocaleString()} PEs · ${(s.pending_cube||0).toLocaleString()} cu ft · <${th?.stuck_days_min||60}d overdue`, 'var(--blue)')}
        ${_kpi('DEADWOOD', `${deadwood_count.toLocaleString()}`, `${deadwood_cube.toLocaleString()} cu ft · stored cube, 0 outbound 90d`, 'var(--purple)')}
        ${_kpi('WAS LIVE, ZEROED', `${(s.was_live_count||0).toLocaleString()}`, 'churned out — confirm exit', 'var(--amber)')}
        ${_kpi('LIVE (overdue)', `${(s.live_count||0).toLocaleString()}`, 'arrived after expected date — OK', 'var(--green)')}
      </div>
      ${_phantomSplitHint(phantom_clean, phantom_unknown)}
      ${_stuckSitesTable(s.stuck_sites)}
      ${_deadwoodSitesTable(s.deadwood_sites, th)}
    </div>
  `;
}

function _phantomSplitHint(clean, unknown) {
  // Only render when V2 buckets are loaded (otherwise everything is unknown
  // and there's no signal to add). Threshold cube > 0 to suppress on quiet
  // networks.
  const total = clean + unknown;
  if (total <= 0 || clean <= 0) return '';
  const pct = (clean / total * 100).toFixed(0);
  return `<div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);margin-top:6px;padding:4px 0;">
    Of phantom cube, <span style="color:var(--blue);font-weight:700;">${clean.toLocaleString()} cu ft (${pct}%)</span> is V2-confirmed pipeline-only — clean phantom, kill rows.
    Remainder <span style="color:var(--muted);font-weight:700;">${unknown.toLocaleString()} cu ft</span> is unclassified (V2 row missing or stale).
  </div>`;
}

function _stuckSitesTable(stuck) {
  if (!stuck || !stuck.length) return '';
  return `
    <details style="margin-top:10px;">
      <summary style="cursor:pointer;font-family:'IBM Plex Mono',monospace;font-size:10.5px;font-weight:600;color:var(--muted);letter-spacing:0.4px;list-style:none;padding:6px 0;">
        <span style="color:var(--red);">▸</span> SITES WITH PHANTOM PIPELINE  <span style="color:var(--muted);">(${stuck.length})</span> — sorted by phantom cu ft
      </summary>
      <div style="margin-top:6px;">
        <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
          <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
            <th style="padding:6px 8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">SITE</th>
            <th style="padding:6px 8px;text-align:right;color:var(--red);font-weight:500;font-size:9px;letter-spacing:0.4px;">STUCK</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">STUCK CUBE</th>
            <th style="padding:6px 8px;text-align:right;color:var(--blue);font-weight:500;font-size:9px;letter-spacing:0.4px;">PENDING</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">PENDING CUBE</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">PHANTOM TOTAL</th>
          </tr></thead>
          <tbody>
          ${stuck.map(r => `
            <tr style="border-bottom:1px solid rgba(255,255,255,0.04);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
              <td style="padding:6px 8px;color:var(--text);font-weight:500;">${(r.site||'').replace(/</g,'&lt;')}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--red);font-weight:700;">${r.stuck_count||0}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--text);">${(r.stuck_cube||0).toLocaleString()}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--blue);font-weight:700;">${r.pending_count||0}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--text);">${(r.pending_cube||0).toLocaleString()}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--red);font-weight:700;">${(r.phantom_cube||0).toLocaleString()}</td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </details>
  `;
}

function _deadwoodSitesTable(deadwood, th) {
  if (!deadwood || !deadwood.length) return '';
  const minPct = th?.deadwood_pct ?? 5;
  return `
    <details style="margin-top:10px;">
      <summary style="cursor:pointer;font-family:'IBM Plex Mono',monospace;font-size:10.5px;font-weight:600;color:var(--muted);letter-spacing:0.4px;list-style:none;padding:6px 0;">
        <span style="color:var(--purple);">▸</span> SITES WITH DEADWOOD INVENTORY  <span style="color:var(--muted);">(${deadwood.length})</span> — frozen on-site cube, sorted by impact
      </summary>
      <div style="margin-top:6px;">
        <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
          <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
            <th style="padding:6px 8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">SITE</th>
            <th style="padding:6px 8px;text-align:right;color:var(--purple);font-weight:500;font-size:9px;letter-spacing:0.4px;">DEADWOOD CUBE</th>
            <th style="padding:6px 8px;text-align:right;color:var(--purple);font-weight:500;font-size:9px;letter-spacing:0.4px;">% OF SITE</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;"># MERCHANTS</th>
            <th style="padding:6px 8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">TOP MERCHANTS (by cube)</th>
          </tr></thead>
          <tbody>
          ${deadwood.map(r => {
            const top3 = (r.merchants||[]).slice(0,3).map(m => `${(m.company||'').replace(/</g,'&lt;')} (${(m.cube||0).toLocaleString()})`).join(' · ');
            const hot = r.pct >= minPct;
            return `
            <tr style="border-bottom:1px solid rgba(255,255,255,0.04);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
              <td style="padding:6px 8px;color:var(--text);font-weight:500;">${(r.site||'').replace(/</g,'&lt;')}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--purple);font-weight:700;">${(r.cube||0).toLocaleString()}</td>
              <td style="padding:6px 8px;text-align:right;color:${hot?'var(--purple)':'var(--muted)'};font-weight:${hot?'700':'400'};">${(r.pct||0).toFixed(1)}%</td>
              <td style="padding:6px 8px;text-align:right;color:var(--muted);">${r.merchant_count||0}</td>
              <td style="padding:6px 8px;color:var(--muted);">${top3}</td>
            </tr>`;
          }).join('')}
          </tbody>
        </table>
      </div>
    </details>
  `;
}

// ── OPS TRACK ───────────────────────────────────────────────────────────────
function _opsTrack(o, th) {
  const view = _planSbxView;
  const cleanPct = view === 'st' ? (o.clean_w13_pct||0) : (o.clean_w26_pct||0);
  const worstPct = view === 'st' ? (o.worst_w13_pct||0) : (o.worst_w26_pct||0);
  const cleanStatus = view === 'st' ? o.clean_w13_status : o.clean_w26_status;
  const worstStatus = view === 'st' ? o.worst_w13_status : o.worst_w26_status;
  const phantomDelta = view === 'st' ? (o.phantom_delta_w13||0) : (o.phantom_delta_w26||0);
  const horizonLabel = view === 'st' ? 'wk 13' : 'wk 26';

  const genuine = view === 'st' ? (o.genuine_at_risk_st || []) : (o.genuine_at_risk_mt || []);
  const phantomOnly = view === 'st' ? (o.phantom_only_at_risk_st || []) : (o.phantom_only_at_risk_mt || []);

  return `
    <div style="border-left:3px solid var(--green);background:var(--panel);border:1px solid var(--border);border-radius:4px;padding:14px 16px;margin-bottom:14px;">
      <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:10px;">
        <div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:12px;font-weight:700;color:var(--green);letter-spacing:0.5px;">▸ OPS TRACK</div>
          <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);margin-top:2px;">
            Plan storage + ops to the <strong style="color:var(--text);">CLEAN</strong> projection. Compare against worst to size the phantom risk.
          </div>
        </div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:11px;color:var(--text);text-align:right;">Network util at ${horizonLabel}</div>
      </div>
      <div style="display:flex;gap:8px;margin-bottom:10px;">
        ${_kpi('CURRENT', `${(o.network_current_pct||0).toFixed(1)}%`, 'today', 'var(--text)')}
        ${_kpi(`CLEAN @ ${horizonLabel}`, `${cleanPct.toFixed(1)}%`, `excludes phantom · plan to this`, _statusColor(cleanStatus))}
        ${_kpi(`WORST @ ${horizonLabel}`, `${worstPct.toFixed(1)}%`, `current /api/planning value`, _statusColor(worstStatus))}
        ${_kpi('PHANTOM Δ', `+${phantomDelta.toFixed(1)}pp`, `inflation if no sales chase`, 'var(--amber)')}
        ${_kpi('FRAGILE SITES', `${o.fragile_site_count||0}`, `top-2 ≥ ${th?.fragile_top2_pct||75}% of incoming`, 'var(--purple)')}
      </div>

      ${_calloutLists(genuine, phantomOnly, horizonLabel)}
      ${_fragileSitesTable(o.fragile_sites)}
    </div>
  `;
}

function _calloutLists(genuine, phantomOnly, horizonLabel) {
  if (!genuine.length && !phantomOnly.length) {
    return `<div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);padding:6px 0;">No At-Risk sites at ${horizonLabel} on either projection.</div>`;
  }
  return `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:10px;">
      <div style="background:var(--panel2);border:1px solid var(--border);border-left:3px solid var(--red);border-radius:3px;padding:10px 12px;">
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--red);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:6px;">
          ⚠ GENUINELY AT RISK @ ${horizonLabel} (${genuine.length})
        </div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);margin-bottom:8px;">
          Clean projection still ≥85% — real ops problem regardless of pipeline cleanup.
        </div>
        ${genuine.length === 0
          ? `<div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);">None — clean projections OK.</div>`
          : `<table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10px;border-collapse:collapse;">
              <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
                <th style="padding:4px 6px;font-weight:500;font-size:9px;">SITE</th>
                <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;">CLEAN %</th>
                <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;">WORST %</th>
                <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;">Δ</th>
              </tr></thead>
              <tbody>${genuine.slice(0,12).map(r=>`
                <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
                  <td style="padding:4px 6px;color:var(--text);font-weight:500;">${(r.site||'').replace(/</g,'&lt;')}</td>
                  <td style="padding:4px 6px;text-align:right;color:var(--red);font-weight:700;">${r.clean_pct.toFixed(1)}%</td>
                  <td style="padding:4px 6px;text-align:right;color:var(--muted);">${r.worst_pct.toFixed(1)}%</td>
                  <td style="padding:4px 6px;text-align:right;color:var(--amber);">+${r.phantom_delta_pp.toFixed(1)}</td>
                </tr>`).join('')}
              </tbody>
            </table>`}
      </div>

      <div style="background:var(--panel2);border:1px solid var(--border);border-left:3px solid var(--amber);border-radius:3px;padding:10px 12px;">
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--amber);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:6px;">
          ✱ PHANTOM-ONLY AT RISK @ ${horizonLabel} (${phantomOnly.length})
        </div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);margin-bottom:8px;">
          Worst is At Risk only because of phantom cube — fixed by cleaning pipeline, no ops action needed.
        </div>
        ${phantomOnly.length === 0
          ? `<div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);">None.</div>`
          : `<table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10px;border-collapse:collapse;">
              <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
                <th style="padding:4px 6px;font-weight:500;font-size:9px;">SITE</th>
                <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;">CLEAN %</th>
                <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;">WORST %</th>
                <th style="padding:4px 6px;text-align:right;font-weight:500;font-size:9px;">PHANTOM</th>
              </tr></thead>
              <tbody>${phantomOnly.slice(0,12).map(r=>`
                <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
                  <td style="padding:4px 6px;color:var(--text);font-weight:500;">${(r.site||'').replace(/</g,'&lt;')}</td>
                  <td style="padding:4px 6px;text-align:right;color:var(--green);">${r.clean_pct.toFixed(1)}%</td>
                  <td style="padding:4px 6px;text-align:right;color:var(--red);font-weight:700;">${r.worst_pct.toFixed(1)}%</td>
                  <td style="padding:4px 6px;text-align:right;color:var(--text);">${(r.phantom_cube||0).toLocaleString()}</td>
                </tr>`).join('')}
              </tbody>
            </table>`}
      </div>
    </div>
  `;
}

function _fragileSitesTable(fragile) {
  if (!fragile || !fragile.length) return '';
  return `
    <details style="margin-top:10px;">
      <summary style="cursor:pointer;font-family:'IBM Plex Mono',monospace;font-size:10.5px;font-weight:600;color:var(--muted);letter-spacing:0.4px;list-style:none;padding:6px 0;">
        <span style="color:var(--purple);">▸</span> FRAGILE SITES — top-2 merchants ≥ 75% of incoming  <span style="color:var(--muted);">(${fragile.length})</span>
      </summary>
      <div style="margin-top:6px;">
        <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
          <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
            <th style="padding:6px 8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">SITE</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">TOP-2 %</th>
            <th style="padding:6px 8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">TOP-2 COMPANIES</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">TOTAL CUBE</th>
            <th style="padding:6px 8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;"># MERCHANTS</th>
          </tr></thead>
          <tbody>
          ${fragile.map(r => `
            <tr style="border-bottom:1px solid rgba(255,255,255,0.04);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
              <td style="padding:6px 8px;color:var(--text);font-weight:500;">${(r.site||'').replace(/</g,'&lt;')}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--purple);font-weight:700;">${r.top2_share_pct.toFixed(1)}%</td>
              <td style="padding:6px 8px;color:var(--muted);">${(r.companies||[]).map(c=>c.replace(/</g,'&lt;')).join(' + ')}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--text);">${r.total_cube.toLocaleString()}</td>
              <td style="padding:6px 8px;text-align:right;color:var(--muted);">${r.merchant_count}</td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </details>
  `;
}

// ── PER-SITE TABLE ──────────────────────────────────────────────────────────
function _siteTable(d) {
  const horizon = _planSbxView;
  const horizonLabel = horizon === 'st' ? 'wk 13' : 'wk 26';

  const sites = Object.entries(d.sites || {}).map(([sn, sp]) => {
    const c = (sp.clean || {})[horizon] || {};
    return {
      name: sn,
      region: sp.region,
      cur: sp.current_pct,
      clean_pct:    c.clean_pct  ?? 0,
      worst_pct:    c.worst_pct  ?? 0,
      delta_pp:     c.phantom_delta_pp ?? 0,
      clean_status: c.clean_status,
      worst_status: c.worst_status,
      stuck:        sp.reconciliation?.verdict_counts?.['STUCK']            || 0,
      pending:      sp.reconciliation?.verdict_counts?.['PENDING']          || 0,
      live:         sp.reconciliation?.verdict_counts?.['LIVE']             || 0,
      was_live:     sp.reconciliation?.verdict_counts?.['WAS LIVE, ZEROED'] || 0,
      stuck_cube:   sp.reconciliation?.stuck_cube || 0,
      pending_cube: sp.reconciliation?.pending_cube || 0,
      phantom_cube: (sp.clean || {}).phantom_cube || 0,
      rows:         sp.reconciliation?.rows || [],
      top2_pct:     sp.concentration?.top2_share_pct  || 0,
      top2_companies: sp.concentration?.top2_companies || [],
      total_pipeline: sp.concentration?.total_pipeline_cube || 0,
      merchant_count: sp.concentration?.merchant_count || 0,
      deadwood_cube:    sp.deadwood?.cube           || 0,
      deadwood_pct:     sp.deadwood?.pct            || 0,
      deadwood_count:   sp.deadwood?.merchant_count || 0,
      deadwood_merchants: sp.deadwood?.merchants    || [],
    };
  });

  // Sort: phantom-cube desc (chase impact), then clean_pct desc (ops urgency)
  sites.sort((a, b) => (b.phantom_cube - a.phantom_cube) || (b.clean_pct - a.clean_pct));

  return `
    <div style="font-family:'IBM Plex Mono',monospace;font-size:11px;font-weight:700;color:var(--text);letter-spacing:0.4px;margin:8px 0 6px;">
      PER-SITE  <span style="color:var(--muted);font-weight:500;">(sorted: phantom cube → clean ${horizonLabel}%)</span>
    </div>
    <div style="background:var(--panel);border:1px solid var(--border);border-radius:4px;overflow:hidden;">
      <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
        <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);background:var(--panel2);">
          <th style="padding:8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">SITE</th>
          <th style="padding:8px;font-weight:500;font-size:9px;letter-spacing:0.4px;">REGION</th>
          <th style="padding:8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">CUR %</th>
          <th style="padding:8px;text-align:right;color:var(--green);font-weight:500;font-size:9px;letter-spacing:0.4px;" title="Clean projection — what to plan to">CLEAN ${horizonLabel.toUpperCase()}</th>
          <th style="padding:8px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;" title="Worst-case = current /api/planning value (incl. phantom)">WORST ${horizonLabel.toUpperCase()}</th>
          <th style="padding:8px;text-align:right;color:var(--amber);font-weight:500;font-size:9px;letter-spacing:0.4px;" title="Phantom cube inflating worst projection">PHANTOM Δ</th>
          <th style="padding:8px;text-align:right;color:var(--red);font-weight:500;font-size:9px;letter-spacing:0.4px;">STUCK</th>
          <th style="padding:8px;text-align:right;color:var(--blue);font-weight:500;font-size:9px;letter-spacing:0.4px;">PENDING</th>
          <th style="padding:8px;text-align:right;color:var(--purple);font-weight:500;font-size:9px;letter-spacing:0.4px;" title="Frozen on-site cube — tenured merchants with 0 outbound 90d">DEADWOOD %</th>
          <th style="padding:8px;text-align:right;color:var(--purple);font-weight:500;font-size:9px;letter-spacing:0.4px;">TOP-2 %</th>
          <th style="padding:8px;font-weight:500;font-size:9px;letter-spacing:0.4px;"></th>
        </tr></thead>
        <tbody>
        ${sites.map((s,i) => `
          <tr id="psbx-row-${i}" style="border-bottom:1px solid rgba(255,255,255,0.04);" onmouseover="this.style.background='var(--panel2)'" onmouseout="this.style.background=''">
            <td style="padding:7px 8px;color:var(--text);font-weight:500;">${(s.name||'').replace(/</g,'&lt;')}</td>
            <td style="padding:7px 8px;color:var(--muted);">${s.region||''}</td>
            <td style="padding:7px 8px;text-align:right;color:var(--muted);">${s.cur.toFixed(1)}%</td>
            <td style="padding:7px 8px;text-align:right;color:${_statusColor(s.clean_status)};font-weight:700;">${s.clean_pct.toFixed(1)}%</td>
            <td style="padding:7px 8px;text-align:right;color:${_statusColor(s.worst_status)};">${s.worst_pct.toFixed(1)}%</td>
            <td style="padding:7px 8px;text-align:right;color:${s.delta_pp>=5?'var(--amber)':'var(--muted)'};font-weight:${s.delta_pp>=5?'700':'400'};">${s.delta_pp>0?'+':''}${s.delta_pp.toFixed(1)}</td>
            <td style="padding:7px 8px;text-align:right;color:${s.stuck>0?'var(--red)':'var(--muted)'};font-weight:${s.stuck>0?'700':'400'};">${s.stuck||'—'}</td>
            <td style="padding:7px 8px;text-align:right;color:${s.pending>0?'var(--blue)':'var(--muted)'};font-weight:${s.pending>0?'700':'400'};">${s.pending||'—'}</td>
            <td style="padding:7px 8px;text-align:right;color:${s.deadwood_pct>=5?'var(--purple)':'var(--muted)'};font-weight:${s.deadwood_pct>=5?'700':'400'};" title="${s.deadwood_count} deadwood merchants · ${s.deadwood_cube.toLocaleString()} cu ft">${s.deadwood_count>0?s.deadwood_pct.toFixed(1)+'%':'—'}</td>
            <td style="padding:7px 8px;text-align:right;color:${s.top2_pct>=75?'var(--purple)':'var(--muted)'};font-weight:${s.top2_pct>=75?'700':'400'};">${s.merchant_count>0?s.top2_pct.toFixed(0)+'%':'—'}</td>
            <td style="padding:7px 8px;text-align:right;">
              ${s.rows.length||s.merchant_count||s.deadwood_count?`<button onclick="togglePsbxDetail(${i})" style="font-family:'IBM Plex Mono',monospace;font-size:9.5px;background:transparent;border:1px solid var(--border);color:var(--muted);padding:3px 9px;border-radius:2px;cursor:pointer;transition:all .15s;" onmouseover="this.style.color='var(--text)';this.style.borderColor='var(--text)'" onmouseout="this.style.color='var(--muted)';this.style.borderColor='var(--border)'">expand</button>`:''}
            </td>
          </tr>
          <tr id="psbx-detail-${i}" style="display:none;background:var(--panel2);">
            <td colspan="11" style="padding:14px 16px;border-bottom:1px solid var(--border);">
              ${_siteDetail(s, horizonLabel)}
            </td>
          </tr>
        `).join('')}
        </tbody>
      </table>
    </div>
  `;
}

function togglePsbxDetail(i) {
  const el = document.getElementById(`psbx-detail-${i}`);
  if (el) el.style.display = el.style.display === 'none' ? '' : 'none';
}

function _siteDetail(s, horizonLabel) {
  // Two-track detail — Sales (overdue) + Ops (clean vs worst, fragility)
  const opsBlock = `
    <div style="background:var(--panel);border:1px solid var(--border);border-left:3px solid var(--green);border-radius:3px;padding:10px 14px;">
      <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--green);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:8px;">OPS — what's coming @ ${horizonLabel}</div>
      <div style="display:flex;gap:14px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:var(--text);">
        <div><span style="color:var(--muted);">Clean</span> <span style="color:${_statusColor(s.clean_status)};font-weight:700;">${s.clean_pct.toFixed(1)}%</span> <span style="color:var(--muted);">(${s.clean_status})</span></div>
        <div style="color:var(--muted);">→</div>
        <div><span style="color:var(--muted);">Worst</span> <span style="color:${_statusColor(s.worst_status)};">${s.worst_pct.toFixed(1)}%</span> <span style="color:var(--muted);">(${s.worst_status})</span></div>
        <div style="margin-left:auto;"><span style="color:var(--muted);">Phantom Δ</span> <span style="color:${s.delta_pp>=5?'var(--amber)':'var(--muted)'};font-weight:700;">${s.delta_pp>0?'+':''}${s.delta_pp.toFixed(1)}pp</span></div>
      </div>
      ${s.merchant_count > 0 ? `
        <div style="margin-top:10px;font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--text);">
          <span style="color:var(--muted);">Pipeline concentration:</span>
          ${s.merchant_count} merchants · ${s.total_pipeline.toLocaleString()} cu ft total · top-2 (${s.top2_companies.map(c=>c.replace(/</g,'&lt;')).join(' + ') || '—'}) =
          <span style="color:${s.top2_pct>=75?'var(--purple)':'var(--text)'};font-weight:700;">${s.top2_pct.toFixed(1)}%</span>
          ${s.top2_pct >= 90 ? '<span style="color:var(--red);margin-left:8px;font-weight:600;">⚠ extreme — single-merchant fragility</span>' : ''}
        </div>` : ''}
    </div>
  `;

  const salesBlock = !s.rows.length ? `
    <div style="background:var(--panel);border:1px solid var(--border);border-left:3px solid var(--red);border-radius:3px;padding:10px 14px;">
      <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--red);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:8px;">SALES — overdue reconciliation</div>
      <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--muted);">No overdue pipeline rows for this site.</div>
    </div>
  ` : `
    <div style="background:var(--panel);border:1px solid var(--border);border-left:3px solid var(--red);border-radius:3px;padding:10px 14px;">
      <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--red);letter-spacing:0.5px;text-transform:uppercase;margin-bottom:8px;">SALES — overdue reconciliation (${s.rows.length})</div>
      <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
        <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
          <th style="padding:5px 7px;font-weight:500;font-size:9px;letter-spacing:0.4px;">VERDICT</th>
          <th style="padding:5px 7px;font-weight:500;font-size:9px;letter-spacing:0.4px;" title="Gastank V2 bucket — pipeline_only is clean phantom; deadwood means merchant has stuck inventory at the site">BUCKET</th>
          <th style="padding:5px 7px;font-weight:500;font-size:9px;letter-spacing:0.4px;">COMPANY</th>
          <th style="padding:5px 7px;font-weight:500;font-size:9px;letter-spacing:0.4px;">STAGE</th>
          <th style="padding:5px 7px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">ARRIVAL</th>
          <th style="padding:5px 7px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">DAYS OD</th>
          <th style="padding:5px 7px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">PES</th>
          <th style="padding:5px 7px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">CUBE</th>
        </tr></thead>
        <tbody>
        ${s.rows.map(r => `
          <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
            <td style="padding:5px 7px;"><span style="color:${VERDICT_COLOR_VAR[r.verdict]||'var(--muted)'};font-weight:700;">${r.verdict}</span></td>
            <td style="padding:5px 7px;">${_bucketBadge(r.bucket)}</td>
            <td style="padding:5px 7px;color:var(--text);">${(r.company||'').replace(/</g,'&lt;')}</td>
            <td style="padding:5px 7px;color:var(--muted);">${(r.stage||'').replace(/</g,'&lt;')}</td>
            <td style="padding:5px 7px;text-align:right;color:var(--muted);">${r.arrival}</td>
            <td style="padding:5px 7px;text-align:right;color:${r.days_overdue>=60?'var(--red)':'var(--muted)'};">${r.days_overdue}</td>
            <td style="padding:5px 7px;text-align:right;color:var(--muted);">${r.pipeline_pes}</td>
            <td style="padding:5px 7px;text-align:right;color:var(--text);">${r.pipeline_cube.toLocaleString()}</td>
          </tr>`).join('')}
        </tbody>
      </table>
    </div>
  `;

  const deadwoodBlock = s.deadwood_count > 0 ? `
    <div style="background:var(--panel);border:1px solid var(--border);border-left:3px solid var(--purple);border-radius:3px;padding:10px 14px;grid-column:1 / -1;">
      <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px;">
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;font-weight:700;color:var(--purple);letter-spacing:0.5px;text-transform:uppercase;">DEADWOOD — frozen on-site inventory</div>
        <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:var(--text);">
          ${s.deadwood_count} merchants ·
          <span style="color:var(--purple);font-weight:700;">${s.deadwood_cube.toLocaleString()} cu ft</span> ·
          <span style="color:${s.deadwood_pct>=5?'var(--purple)':'var(--muted)'};font-weight:700;">${s.deadwood_pct.toFixed(1)}% of site</span>
        </div>
      </div>
      <div style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:var(--muted);margin-bottom:6px;">
        Tenured merchants with 0 outbound across last 90d. Action: chase merchant to ship/exit (not pipeline cleanup).
      </div>
      <table style="width:100%;font-family:'IBM Plex Mono',monospace;font-size:10.5px;border-collapse:collapse;">
        <thead><tr style="color:var(--muted);text-align:left;border-bottom:1px solid var(--border);">
          <th style="padding:5px 7px;font-weight:500;font-size:9px;letter-spacing:0.4px;">MERCHANT</th>
          <th style="padding:5px 7px;font-weight:500;font-size:9px;letter-spacing:0.4px;">TENURE</th>
          <th style="padding:5px 7px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">UNITS</th>
          <th style="padding:5px 7px;text-align:right;font-weight:500;font-size:9px;letter-spacing:0.4px;">CUBE</th>
        </tr></thead>
        <tbody>
        ${(s.deadwood_merchants||[]).map(m => `
          <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
            <td style="padding:5px 7px;color:var(--text);">${(m.company||'').replace(/</g,'&lt;')}</td>
            <td style="padding:5px 7px;color:var(--muted);">${(m.tenure||'').replace(/</g,'&lt;')}</td>
            <td style="padding:5px 7px;text-align:right;color:var(--muted);">${(m.units||0).toLocaleString()}</td>
            <td style="padding:5px 7px;text-align:right;color:var(--purple);font-weight:700;">${(m.cube||0).toLocaleString()}</td>
          </tr>`).join('')}
        </tbody>
      </table>
    </div>
  ` : '';

  return `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
      ${opsBlock}
      ${salesBlock}
      ${deadwoodBlock}
    </div>
  `;
}
