// ── Alert Engine ─────────────────────────────────────────────────
// Computes space + consolidation alerts from live site + history data
// Called after setData() — exports window.ALERTS

(function() {

  // ─── Config ────────────────────────────────────────────────────
  const CFG = {
    space: {
      criticalUtil:   85,    // % — immediate critical
      velocityWoW:     2,    // % per week — sustained rise trigger
      velocityWeeks:   6,    // weeks to measure slope over
      projDays:       30,    // project forward N days
      projTarget:     90,    // target util % for projection alert
    },
    consol: {
      dominanceShare: 0.60,  // single merchant fraction
      lowUtil:        40,    // % — low utilisation threshold
      flatSlope:      0.30,  // %/wk — "flat" ceiling
      flatWeeks:       4,
      rebalUtil:      50,    // site util below which rebalance is considered
      hotUtil:        80,    // region peer util above which it's "hot"
    },
  };
  
  // ─── Helpers ───────────────────────────────────────────────────
  // Returns days until close (negative = already past), or null if no close date
  function _daysToClose(s) {
    const v = s.CloseOrContractEndDate;
    if (!v || String(v) === 'None' || String(v) === 'null' || String(v) === '') return null;
    const d = new Date(String(v).split('T')[0]);
    if (isNaN(d.getTime())) return null;
    return Math.round((d - new Date()) / 86400000);
  }

  function linSlope(arr) {
    if (!arr || arr.length < 3) return 0;
    const n = arr.length;
    const xm = (n - 1) / 2;
    const ym = arr.reduce((a, b) => a + b, 0) / n;
    let num = 0, den = 0;
    arr.forEach((y, i) => { num += (i - xm) * (y - ym); den += (i - xm) ** 2; });
    return den === 0 ? 0 : num / den;
  }
  
  function getSiteHistory(site, weeks) {
    if (!window.SITE_HISTORY) return [];
    return window.SITE_HISTORY
      .filter(r => r.SiteName === site)
      .sort((a, b) => a.weekstart.localeCompare(b.weekstart))
      .slice(-weeks)
      .map(r => r.loc_fill_pct);
  }
  
  // ─── Space Alerts ──────────────────────────────────────────────
  function computeSpaceAlerts(sites) {
    return sites.flatMap(s => {
      const dtc = _daysToClose(s);
      // Skip space alerts for sites winding down in < 90 days — they are intentionally
      // releasing inventory and space pressure is expected, not actionable.
      if (dtc !== null && dtc < 90) return [];

      const util   = s.loc_fill_pct || 0;
      const hist6  = getSiteHistory(s.SiteName, CFG.space.velocityWeeks);
      const slope  = linSlope(hist6);                                    // %/week
      const daysTo = slope > 0.1
        ? Math.round((CFG.space.projTarget - util) / slope * 7)
        : null;
  
      const reasons = [];
      if (util >= CFG.space.criticalUtil)
        reasons.push({ type: 'critical', label: `${util.toFixed(1)}% fill rate — at capacity`, severity: util >= 93 ? 3 : util >= 90 ? 2 : 1 });
      if (slope >= CFG.space.velocityWoW)
        reasons.push({ type: 'velocity', label: `Rising +${slope.toFixed(1)}%/wk over ${CFG.space.velocityWeeks} wks`, severity: slope >= 4 ? 3 : 2 });
      if (daysTo !== null && daysTo > 0 && daysTo <= CFG.space.projDays)
        reasons.push({ type: 'projection', label: `Projected to hit 90% fill in ${daysTo}d`, severity: daysTo <= 14 ? 3 : 2 });
  
      if (!reasons.length) return [];
      const maxSev = Math.max(...reasons.map(r => r.severity));
      return [{ kind: 'space', site: s.SiteName, region: s.regionname, util,
                 slope, daysTo, reasons, severity: maxSev,
                 sqft: s.Total_Sq_ft, outside: s.has_outside_map,
                 daysToClose: dtc }];
    }).sort((a, b) => b.severity - a.severity || b.util - a.util);
  }
  
  // ─── Consolidation Alerts ──────────────────────────────────────
  function computeConsolAlerts(sites, userSiteHistory, merchantDim) {
    // Latest week merchant cube per site
    const dates   = [...new Set(userSiteHistory.map(r => r.weekstart))].sort();
    const latest  = dates[dates.length - 1];
    const latest7 = userSiteHistory.filter(r => r.weekstart === latest);
  
    const siteCube = {};
    const merchantCube = {};
    latest7.forEach(r => {
      const cube = r.Product_cube_stored || 0;
      siteCube[r.SiteName]   = (siteCube[r.SiteName]   || 0) + cube;
      const key = `${r.SiteName}||${r.UserId}`;
      merchantCube[key] = (merchantCube[key] || 0) + cube;
    });
  
    const midToName = {};
    merchantDim.forEach(m => { midToName[m.UserId] = m.CompanyName || `User ${m.UserId}`; });
  
    // Dominant merchant per site
    const dominantBySite = {};
    Object.entries(merchantCube).forEach(([key, cube]) => {
      const [site, uid] = key.split('||');
      const total = siteCube[site] || 1;
      const share = cube / total;
      if (!dominantBySite[site] || share > dominantBySite[site].share)
        dominantBySite[site] = { uid: +uid, share, cube };
    });
  
    return sites.flatMap(s => {
      const util   = s.loc_fill_pct || 0;
      const hist4  = getSiteHistory(s.SiteName, CFG.consol.flatWeeks);
      const slope  = linSlope(hist4);
      const reasons = [];
  
      // Dominant merchant
      const dom = dominantBySite[s.SiteName];
      if (dom && dom.share >= CFG.consol.dominanceShare) {
        const name = midToName[dom.uid] || `User ${dom.uid}`;
        reasons.push({ type: 'dominant', label: `${name} holds ${(dom.share*100).toFixed(0)}% of cube — concentration risk`, severity: dom.share >= 0.90 ? 3 : dom.share >= 0.75 ? 2 : 1, merchant: name, share: dom.share });
      }
  
      // Low util + flat/down trend
      if (util < CFG.consol.lowUtil && slope <= CFG.consol.flatSlope && hist4.length >= CFG.consol.flatWeeks)
        reasons.push({ type: 'low_flat', label: `${util.toFixed(1)}% fill rate, flat/declining ${CFG.consol.flatWeeks}wks`, severity: util < 15 ? 3 : util < 30 ? 2 : 1 });
  
      // Rebalance opportunity
      if (util < CFG.consol.rebalUtil) {
        const hotPeers = sites.filter(p => {
          const dtcP = _daysToClose(p);
          return p.SiteName !== s.SiteName &&
            p.regionname === s.regionname &&
            (p.loc_fill_pct || 0) >= CFG.consol.hotUtil &&
            // Don't suggest rebalancing TO a site that is closing within 12 months
            !(dtcP !== null && dtcP < 365);
        });
        if (hotPeers.length)
          reasons.push({ type: 'rebalance', label: `${hotPeers.length} site(s) ≥80% in ${s.regionname} — rebalance opportunity`, severity: 1, hotPeers: hotPeers.map(p => p.SiteName) });
      }
  
      if (!reasons.length) return [];
      const maxSev = Math.max(...reasons.map(r => r.severity));
      const dtcConsol = _daysToClose(s);
      return [{ kind: 'consol', site: s.SiteName, region: s.regionname, util,
                 slope, reasons, severity: maxSev, sqft: s.Total_Sq_ft,
                 daysToClose: dtcConsol }];
    }).sort((a, b) => b.severity - a.severity || a.util - b.util);
  }
  
  // ─── Public API ────────────────────────────────────────────────
  window.computeAlerts = function() {
    if (!window.ALL_SITES || !window.ALL_SITES.length) return { space: [], consol: [] };
    return {
      space:  computeSpaceAlerts(window.ALL_SITES),
      consol: computeConsolAlerts(window.ALL_SITES, window.USER_SITE_HISTORY || [], window.MERCHANT_DIM || []),
    };
  };
  
  window.ALERT_CFG = CFG;
  
  })();