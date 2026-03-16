// ── MBR Scorecard ─────────────────────────────────────────────────────────────
const MBR_YEAR         = new Date().getFullYear();
const MBR_MONTHS       = ["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"];
const MBR_CURRENT_MONTH = new Date().getMonth(); // 0-indexed
const US_REGIONS       = ['Northeast','Southeast','Southwest','Midwest','West Coast'];

// ── Per-month metrics from SITE_HISTORY ──────────────────────────────────────
function computeMonthlyHistory() {
  const universe    = window.ALL_SITES    || [];
  const siteHistory = window.SITE_HISTORY || [];
  if (!siteHistory.length) return {};

  // Dedup universe — keep the row with the latest FMS_LiveDate per site
  const univMap = {};
  universe.forEach(u => {
    const existing = univMap[u.SiteName];
    if (!existing || (u.FMS_LiveDate||'') >= (existing.FMS_LiveDate||''))
      univMap[u.SiteName] = u;
  });

  // Group to last snapshot per site per month
  const byMonth = {};
  siteHistory.forEach(r => {
    const mo = r.weekstart ? r.weekstart.slice(0,7) : null;
    if (!mo) return;
    if (!byMonth[mo]) byMonth[mo] = {};
    if (!byMonth[mo][r.SiteName] || r.weekstart > byMonth[mo][r.SiteName].weekstart)
      byMonth[mo][r.SiteName] = r;
  });

  const result = {};
  Object.entries(byMonth).forEach(([mo, siteMap]) => {
    const sites = Object.values(siteMap).map(r => ({
      ...r, ...(univMap[r.SiteName] || {}),
      _region: r.regionname || (univMap[r.SiteName]||{}).RegionName || '',
      loc_fill_pct: r.Total_reachable_locs > 0
        ? r.Occupied_reachable_locs / r.Total_reachable_locs * 100 : 0,
    }));

    const total_occ   = sites.reduce((a,s) => a + (s.Occupied_reachable_locs||0), 0);
    const total_reach = sites.reduce((a,s) => a + (s.Total_reachable_locs||0), 0);
    const net_fill    = total_reach > 0 ? total_occ / total_reach * 100 : 0;

    const mo_end_str = mo + '-31'; // conservative month end for string compare
    const us_sites = sites.filter(s => {
      const liveDate = s.FMS_LiveDate ? String(s.FMS_LiveDate).slice(0,10) : null;
      return US_REGIONS.includes(s._region)
        && (+s.SB_Sq_ft||0) > 0
        && liveDate && liveDate <= mo_end_str;
    });
    const avg_sqft = us_sites.length
      ? Math.round(us_sites.reduce((a,s) => a + (+s.SB_Sq_ft||0), 0) / us_sites.length) : 0;

    const tot_cube_occ = sites.reduce((a,s) => a + (s.Occ_loc_cube||0), 0);
    const tot_cube_cap = sites.reduce((a,s) => a + (s.Total_cube_capacity||0), 0);
    const net_cube_util_h = tot_cube_cap > 0 ? (tot_cube_occ/tot_cube_cap*100).toFixed(1)+'%' : '—';
    // Sites opened/closed vs previous month
    const prevMoKey = (() => {
      const [y, m] = mo.split('-').map(Number);
      return m === 1 ? `${y-1}-12` : `${y}-${String(m-1).padStart(2,'0')}`;
    })();
    const prevSites = result[prevMoKey] ? result[prevMoKey]._siteNames : new Set();
    const currNames = new Set(sites.map(s => s.SiteName));
    const opened = [...currNames].filter(n => !prevSites.has(n));
    const closed  = [...prevSites].filter(n => !currNames.has(n));

    result[mo] = {
      site_count:         sites.length,
      net_fill_pct:       net_fill.toFixed(1) + '%',
      sites_over80:       sites.filter(s => s.loc_fill_pct >= 80).length,
      sites_under60:      sites.filter(s => s.loc_fill_pct  < 60).length,
      avg_us_sqft:        avg_sqft > 0 ? avg_sqft.toLocaleString() : '—',
      net_cube_util_pct:  net_cube_util_h,
      sites_cube_over85:  sites.filter(s => (s.loc_cube_util_pct||0) >= 85).length,
      sites_cube_under70: sites.filter(s => (s.loc_cube_util_pct||0) <  70).length,
      sites_fill_over80:  sites.filter(s => s.loc_fill_pct >= 80).length,
      sites_fill_under60: sites.filter(s => s.loc_fill_pct  < 60).length,
      _siteNames: currNames,
      opened,
      closed,
    };
  });
  return result;
}

// ── Build MBR page ────────────────────────────────────────────────────────────
function buildMbrPage() {
  const container = document.getElementById('mbrPage');
  if (!container) return;

  const universe    = window.ALL_SITES    || [];
  const siteHistory = window.SITE_HISTORY || [];

  if (!siteHistory.length || !universe.length) {
    container.innerHTML = `<div style="padding:40px;text-align:center;font-family:'IBM Plex Mono',monospace;color:#9ca3af;">
      No data — hit Refresh first<br><small>ALL_SITES: ${universe.length}, SITE_HISTORY: ${siteHistory.length}</small></div>`;
    return;
  }
  try {

  const univMap = {};
  universe.forEach(u => { univMap[u.SiteName] = u; });

  // Latest snapshot per site
  const latestMap = {};
  siteHistory.forEach(r => {
    if (!latestMap[r.SiteName] || r.weekstart > latestMap[r.SiteName].weekstart)
      latestMap[r.SiteName] = r;
  });
  const latestSites = Object.values(latestMap).map(r => ({
    ...r, ...(univMap[r.SiteName]||{}),
    _region: r.regionname || (univMap[r.SiteName]||{}).RegionName || '',
    loc_fill_pct: r.Total_reachable_locs > 0
      ? r.Occupied_reachable_locs / r.Total_reachable_locs * 100 : 0,
  }));

  const as_of = Object.values(latestMap)[0]?.weekstart || '—';

  // Current month metrics
  const total_occ   = latestSites.reduce((a,s) => a + (s.Occupied_reachable_locs||0), 0);
  const total_reach = latestSites.reduce((a,s) => a + (s.Total_reachable_locs||0), 0);
  const net_fill    = total_reach > 0 ? (total_occ / total_reach * 100).toFixed(1) : '—';
  const sites_over80  = latestSites.filter(s => s.loc_fill_pct >= 80).length;
  const sites_under60 = latestSites.filter(s => s.loc_fill_pct  < 60).length;

  // Cube util metrics
  const total_cube_occ = latestSites.reduce((a,s) => a + (s.Occ_loc_cube||0), 0);
  const total_cube_cap = latestSites.reduce((a,s) => a + (s.Total_cube_capacity||0), 0);
  const net_cube_util  = total_cube_cap > 0 ? (total_cube_occ / total_cube_cap * 100).toFixed(1) : '—';
  const sites_cube_over85  = latestSites.filter(s => (s.loc_cube_util_pct||0) >= 85).length;
  const sites_cube_under70 = latestSites.filter(s => (s.loc_cube_util_pct||0) <  70).length;
  const sites_fill_over80  = sites_over80;
  const sites_fill_under60 = sites_under60;
  // Sqft: use SB_Sq_ft (ShipBob's leased portion) — matches OKR definition
  // Filter: US region, has SB_Sq_ft, FMS_LiveDate <= snapshot date
  const as_of_date = as_of || '9999-12-31';
  const us_sites = latestSites.filter(s => {
    const liveDate = s.FMS_LiveDate ? String(s.FMS_LiveDate).slice(0,10) : null;
    return US_REGIONS.includes(s._region)
      && (+s.SB_Sq_ft||0) > 0
      && liveDate && liveDate <= as_of_date;
  });
  const avg_sqft = us_sites.length
    ? Math.round(us_sites.reduce((a,s) => a + (+s.SB_Sq_ft||0), 0) / us_sites.length) : 0;

  const hist = computeMonthlyHistory();

  // ── Compliance auto-values ────────────────────────────────────────────────
  const CERT_FLAGS = ['GMP','AIB','SQF','GFSI+'];
  const GMP_FLAGS  = ['GMP','AIB'];
  const GFSI_FLAGS = ['SQF','GFSI+'];

  // Avg cube util % at non-certified sites (proxy for GMP+ inventory in non-cert)
  const nonCertSites = latestSites.filter(s => !CERT_FLAGS.includes(String(s.GMP_GFSI_flag||'').trim()));
  const noncertCubeVals = nonCertSites.map(s => s.loc_cube_util_pct||0).filter(v => v > 0);
  const noncertCubeUtil = noncertCubeVals.length
    ? (noncertCubeVals.reduce((a,b)=>a+b,0)/noncertCubeVals.length).toFixed(1)+'%' : '—';

  // # of US regions where certified sites meet availability target
  const US_REGION_LIST = ['Northeast','Southeast','Southwest','Midwest','West Coast'];
  const totalUSRegions = US_REGION_LIST.length;
  function regionsMetTarget(flagList, targetPct) {
    return US_REGION_LIST.filter(region => {
      const rSites = latestSites.filter(s =>
        s._region === region && flagList.includes(String(s.GMP_GFSI_flag||'').trim())
      );
      if (!rSites.length) return false;
      const total = rSites.reduce((a,s) => a + (s.Total_reachable_locs||0), 0);
      const occ   = rSites.reduce((a,s) => a + (s.Occupied_reachable_locs||0), 0);
      return total > 0 && (total - occ) / total * 100 >= targetPct;
    }).length;
  }
  const gmpRegionsMeetingTarget  = regionsMetTarget(GMP_FLAGS,  20);
  const gfsiRegionsMeetingTarget = regionsMetTarget(GFSI_FLAGS, 25);

  const mono = "font-family:'IBM Plex Mono',monospace;";

  // ── Month cell builder ──────────────────────────────────────────────────────
  function cell(i, autoVal, editable, key, target, higherIsBad, tooltip='') {
    const isPast    = i < MBR_CURRENT_MONTH;
    const isCurrent = i === MBR_CURRENT_MONTH;
    const isFuture  = i > MBR_CURRENT_MONTH;

    if (autoVal != null && autoVal !== '—') {
      const v = parseFloat(String(autoVal).replace(/,/g,''));
      let color = '#374151';
      if (target != null && !isNaN(v))
        color = (higherIsBad ? v <= target : v >= target) ? '#059669' : '#c0392b';
      return `<td style="padding:5px 6px;text-align:center;${mono}font-size:11px;font-weight:600;color:${color};
        background:${isCurrent?'#f0fdf4':isPast?'#fafafa':''};cursor:${tooltip?'help':'default'};"
        title="${tooltip}">${autoVal}</td>`;
    }
    if (editable && !isFuture) {
      const stored = getMbrCell(key, i);
      return `<td style="padding:0;background:${isCurrent?'#fffbeb':isPast?'#fafafa':''};">
        <input type="text" value="${stored}" placeholder="—"
          onchange="saveMbrCell('${key}',${i},this.value)"
          style="width:100%;border:none;background:transparent;text-align:center;
            ${mono}font-size:11px;padding:5px;outline:none;color:#374151;box-sizing:border-box;"/>
      </td>`;
    }
    return `<td style="padding:5px 6px;text-align:center;color:#e5e7eb;font-size:10px;">—</td>`;
  }

  // ── Row builder ─────────────────────────────────────────────────────────────
  // autoVal: value for current month
  // histKey: key into hist[monthKey] for past months
  // editable: show input for past + current if no auto value
  function row(label, autoVal, histKey, editable, key, target, higherIsBad=true, indent=false) {
    const cells = MBR_MONTHS.map((mo, i) => {
      const monthKey = `${MBR_YEAR}-${String(i+1).padStart(2,'0')}`;
      let val = null;
      if (i === MBR_CURRENT_MONTH) val = autoVal;
      else if (i < MBR_CURRENT_MONTH && histKey) val = hist[monthKey]?.[histKey] ?? null;
      // Build site change tooltip for this month
      let tooltip = '';
      if (i <= MBR_CURRENT_MONTH) {
        const h = hist[monthKey];
        if (h) {
          const parts = [];
          if (h.opened?.length) parts.push('▲ Opened:\n' + h.opened.map(s=>'  + '+s).join('\n'));
          if (h.closed?.length)  parts.push('▼ Closed:\n'  + h.closed.map(s=>'  - '+s).join('\n'));
          tooltip = parts.join('\n\n');
        }
      }
      return cell(i, val, editable, key, target, higherIsBad, tooltip);
    }).join('');
    return `<tr style="border-bottom:1px solid #f3f4f6;">
      <td style="padding:5px 10px;${mono}font-size:11px;color:#374151;
        ${indent?'padding-left:22px;color:#6b7280;':''}">${label}</td>
      ${cells}
    </tr>`;
  }

  // ── Section header ───────────────────────────────────────────────────────────
  function section(num, title) {
    return `<tr style="background:#1a1a18;">
      <td colspan="${MBR_MONTHS.length+1}" style="padding:6px 10px;${mono}font-size:11px;
        font-weight:700;color:#fff;letter-spacing:0.4px;">${num} ${title}</td>
    </tr>`;
  }

  // ── Sub-header (orange = manual entry notice) ────────────────────────────────
  function subheader(label) {
    return `<tr style="background:#fff8f0;">
      <td colspan="${MBR_MONTHS.length+1}" style="padding:4px 10px;${mono}font-size:10px;
        font-weight:500;color:#b45309;">${label}</td>
    </tr>`;
  }

  // Month headers
  const monthHeaders = MBR_MONTHS.map((mo,i) =>
    `<th style="padding:5px 4px;text-align:center;${mono}font-size:10px;font-weight:600;
      color:${i===MBR_CURRENT_MONTH?'#059669':'#6b7280'};border-bottom:2px solid #e5e7eb;
      min-width:52px;white-space:nowrap;">${mo}${i===MBR_CURRENT_MONTH?' ◉':''}</th>`
  ).join('');

  container.innerHTML = `
  <div style="padding:20px 20px 60px;">

    <!-- Header -->
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:20px;">
      <div>
        <div style="${mono}font-size:16px;font-weight:700;color:#1a1a18;letter-spacing:0.3px;">
          CAPACITY &amp; NETWORK PLANNING · OKRs &amp; MBR ${MBR_YEAR}
        </div>
        <div style="${mono}font-size:10px;color:#9ca3af;margin-top:3px;">
          Auto-populated from live data · white/amber cells = manual entry · as of ${as_of}
        </div>
      </div>
      <button onclick="exportMbrCsv()"
        style="background:#1a1a18;color:#fff;border:none;border-radius:4px;
          padding:8px 16px;${mono}font-size:11px;cursor:pointer;">↓ Export CSV</button>
    </div>

    <!-- OKR Table -->
    <div style="background:#fff;border:1px solid #e5e7eb;border-radius:6px;overflow:hidden;">
      <div style="padding:10px 14px;border-bottom:1px solid #e5e7eb;display:flex;justify-content:space-between;">
        <span style="${mono}font-size:12px;font-weight:700;color:#1a1a18;">OKR MONTHLY TRACKER</span>
        <span style="font-size:10px;color:#9ca3af;${mono}">◉ = current month · shaded = auto · white/amber = manual entry</span>
      </div>
      <div style="overflow-x:auto;">
      <table style="width:100%;border-collapse:collapse;min-width:900px;">
        <thead>
          <tr style="background:#f9fafb;">
            <th style="padding:5px 10px;text-align:left;${mono}font-size:10px;font-weight:600;
              color:#6b7280;border-bottom:2px solid #e5e7eb;min-width:280px;">METRIC</th>
            ${monthHeaders}
          </tr>
        </thead>
        <tbody>

          ${section('①', 'NETWORK SIZE & GROWTH')}
          ${(() => {
            const cells = MBR_MONTHS.map((mo, i) => {
              const monthKey = `${MBR_YEAR}-${String(i+1).padStart(2,'0')}`;
              const val = i === MBR_CURRENT_MONTH ? latestSites.length : (hist[monthKey]?.site_count ?? null);
              const h   = hist[monthKey];
              const parts = [];
              if (h?.opened?.length) parts.push('▲ Opened:\n' + h.opened.map(s => '  + ' + s).join('\n'));
              if (h?.closed?.length)  parts.push('▼ Closed:\n'  + h.closed.map(s  => '  - ' + s).join('\n'));
              const tooltip = parts.join('\n\n');
              const isPast = i < MBR_CURRENT_MONTH, isCurrent = i === MBR_CURRENT_MONTH;
              if (val == null) return `<td style="padding:5px 6px;text-align:center;color:#e5e7eb;font-size:10px;">—</td>`;
              const color = val >= 69 ? '#059669' : '#c0392b';
              return `<td style="padding:5px 6px;text-align:center;${mono}font-size:11px;font-weight:600;color:${color};
                background:${isCurrent?'#f0fdf4':isPast?'#fafafa':''};${tooltip?'cursor:help;':''}"
                title="${tooltip}">${val}</td>`;
            }).join('');
            return `<tr style="border-bottom:1px solid #f3f4f6;">
              <td style="padding:5px 10px;${mono}font-size:11px;color:#374151;">End of Year, Site Plan Global Total Site (SIC+SFN) Count</td>
              ${cells}
            </tr>`;
          })()}
          ${row('Increase US Average FC Square Footage per Site (SB Sq Ft)',
                avg_sqft > 0 ? avg_sqft.toLocaleString() : '—', 'avg_us_sqft', false, 'avg_sqft', null)}

          ${subheader('SICs >650 OtPP/yr (Adj. Orders per Total Pallet Avail.) · manual entry — needs order data')}
          ${row('ABE-1', null, null, true, 'otpp_abe1', 650, false, true)}
          ${row('ARR-1', null, null, true, 'otpp_arr1', 650, false, true)}
          ${row('FTW-1', null, null, true, 'otpp_ftw1', 650, false, true)}
          ${row('ONT-1', null, null, true, 'otpp_ont1', 650, false, true)}

          ${section('②', 'NETWORK FULLNESS · Target: <80% FC Fullness & <85% Reachable Q1–Q3')}

          ${subheader('CUBE UTILISATION % · Total_cube_capacity_occupied ÷ Total_cube_capacity')}
          ${row('Network Cube Util Actual (%)', net_cube_util + '%', 'net_cube_util_pct', false, 'net_cube_util', null, true, false, 'net_cube_util_pct')}
          ${row('# Sites ≥85% Cube Util', sites_cube_over85, 'sites_cube_over85', false, 'c_over85', null, true, false, 'sites_cube_over85')}
          ${row('# Sites <70% Cube Util', sites_cube_under70, 'sites_cube_under70', false, 'c_under70', null, true, false, 'sites_cube_under70')}

          ${subheader('LOC FILL RATE % · Occupied_reachable_locs ÷ Total_reachable_locs')}
          ${row('Network Loc Fill Rate Actual (%)', net_fill + '%', 'net_fill_pct', false, 'net_fill', null, true, false, 'net_fill_pct')}
          ${row('# Sites ≥80% Loc Fill', sites_fill_over80, 'sites_fill_over80', false, 'f_over80', null, true, false, 'sites_fill_over80')}
          ${row('# Sites <60% Loc Fill', sites_fill_under60, 'sites_fill_under60', false, 'f_under60', null, true, false, 'sites_fill_under60')}

          ${section('③', 'HAZMAT & GMP+ STORAGE COMPLIANCE')}
          ${subheader('# Non-Haz Sites >10k lbs Flammable Hazmat On-Hand · manual entry — needs inventory weight data')}
          ${row('# Non-Haz Sites with Flammable Hazmat On-Hand', null, null, true, 'haz_onhand', 0, true)}
          ${subheader('% GMP+ Inventory in non-GMP+ Cert. Sites — avg Cube Util % across non-certified sites (auto)')}
          ${row('% GMP+ Inventory in non-GMP+ Cert. Sites (Cube Util %)',
                noncertCubeUtil, 'noncert_cube_util', false, 'gmp_cube', null, false)}
          ${subheader('>20% GMP/AIB Capacity Available in Each Region — # of US regions meeting target (auto)')}
          ${row('# Regions with >20% GMP/AIB Capacity Available',
                gmpRegionsMeetingTarget + ' / ' + totalUSRegions, 'gmp_regions_ok', false, 'gmp_regions', null, false)}
          ${subheader('>25% GFSI/SQF Capacity Available in Each Region — # of US regions meeting target (auto)')}
          ${row('# Regions with >25% GFSI/SQF Capacity Available',
                gfsiRegionsMeetingTarget + ' / ' + totalUSRegions, 'gfsi_regions_ok', false, 'gfsi_regions', null, false)}

          ${section('④', 'FC INVENTORY HEALTH MANAGEMENT')}
          ${subheader('manual entry — needs location status flags')}
          ${row('<0.5% of Network Locations in LIQN-Pending Removal', null, null, true, 'liqn_pct', 0.5, true)}
          ${row('<5% of Network Locations in Consolidation Potential', null, null, true, 'consol_pct', 5, true)}

        </tbody>
      </table>
      </div>
    </div>

  </div>`;
  } catch(err) {
    const container2 = document.getElementById('mbrPage');
    if (container2) container2.innerHTML = `<div style="padding:40px;font-family:monospace;color:#c0392b;background:#fff5f5;border:1px solid #fca5a5;border-radius:6px;margin:20px;">
      <b>MBR Error:</b> ${err.message}<br><pre style="font-size:10px;margin-top:8px;">${err.stack||''}</pre></div>`;
    console.error('buildMbrPage error:', err);
  }
}

// ── Persistence ───────────────────────────────────────────────────────────────
function getMbrCell(key, i) {
  try { return localStorage.getItem(`mbr_${MBR_YEAR}_${key}_${i}`) || ''; } catch(e) { return ''; }
}
function saveMbrCell(key, i, val) {
  try { localStorage.setItem(`mbr_${MBR_YEAR}_${key}_${i}`, val); } catch(e) {}
}

// ── CSV export ────────────────────────────────────────────────────────────────
function exportMbrCsv() {
  const hist = computeMonthlyHistory();
  const rows = [['Metric', ...MBR_MONTHS]];
  const universe = window.ALL_SITES || [];
  const siteHistory = window.SITE_HISTORY || [];
  if (!siteHistory.length) return;
  const latestMap = {};
  siteHistory.forEach(r => {
    if (!latestMap[r.SiteName] || r.weekstart > latestMap[r.SiteName].weekstart)
      latestMap[r.SiteName] = r;
  });
  const n = Object.keys(latestMap).length;
  rows.push(['Site Count', ...MBR_MONTHS.map((_,i) => {
    const mk = `${MBR_YEAR}-${String(i+1).padStart(2,'0')}`;
    return i === MBR_CURRENT_MONTH ? n : (hist[mk]?.site_count ?? '');
  })]);
  rows.push(['Network Fill %', ...MBR_MONTHS.map((_,i) => {
    const mk = `${MBR_YEAR}-${String(i+1).padStart(2,'0')}`;
    return hist[mk]?.net_fill_pct ?? '';
  })]);
  const csv = rows.map(r => r.join(',')).join('\n');
  const a = document.createElement('a');
  a.href = 'data:text/csv;charset=utf-8,' + encodeURIComponent(csv);
  a.download = `mbr_${MBR_YEAR}.csv`;
  a.click();
}