/**
 * filters.js
 * ──────────
 * Filter state, dropdown population, and the main applyFilters()
 * function that drives chart + table updates.
 */

// ── Shared mutable state ──────────────────────────────────────────
let ALL_SITES        = [];
let PREV_SITES       = [];
let ALL_TREND        = [];
let ALL_REGIONS      = [];
let SITE_HISTORY     = [];
let USER_SITE_HISTORY = [];
let MERCHANT_DIM     = [];
let _merchantMap     = {};
let filtered         = [];
let sortKey     = "loc_cube_util_pct";
let sortDir     = -1;   // -1 = descending, 1 = ascending

// ── Load data from the API payload ───────────────────────────────
function setData(payload) {
  ALL_SITES         = payload.sites             || [];
  PREV_SITES        = payload.prev_sites        || [];
  ALL_TREND         = payload.trend             || [];
  ALL_REGIONS       = payload.regions           || [];
  SITE_HISTORY      = payload.site_history      || [];
  USER_SITE_HISTORY = payload.user_site_history || [];
  MERCHANT_DIM      = payload.merchant_dim      || [];
  // Expose on window so alerts.js and other modules can read them
  window.ALL_SITES         = ALL_SITES;
  window.PREV_SITES        = PREV_SITES;
  window.SITE_HISTORY      = SITE_HISTORY;
  window.USER_SITE_HISTORY = USER_SITE_HISTORY;
  window.MERCHANT_DIM      = MERCHANT_DIM;
  // Pre-seed forecast lazy caches from payload — avoids separate fetch calls
  // during bootstrap and eliminates the race where forecast panel renders before data arrives
  if (payload.unit_forecast && payload.unit_forecast.length) {
    window._unitForecastData = payload.unit_forecast;
  }

  // Cache Excel diagnostics from payload so the panel doesn't need a separate fetch
  if (payload.excel_diagnostics) {
    window._lastExcelDiag = payload.excel_diagnostics;
    // If the diagnostics panel is already open, refresh it
    if (typeof _excelDiagOpen !== "undefined" && _excelDiagOpen) {
      renderExcelDiag(payload.excel_diagnostics);
    }
  }

  // Build fast lookup map UserId → merchant metadata
  _merchantMap = {};
  MERCHANT_DIM.forEach(m => { _merchantMap[m.UserId] = m; });
  // Init leaderboard multi-select filters once data is ready
  setTimeout(() => { if (typeof initMlFilters === "function") initMlFilters(); }, 50);
}

// ── Merchant lookup helper ────────────────────────────────────────
function getMerchant(userId) {
  return _merchantMap[userId] || { CompanyName: `User ${userId}`, Fin_segment: "—", Ipp_flag: "—" };
}

// ── Populate dropdown options ─────────────────────────────────────
function initFilters() {
  populateSelect("fRegion",       ALL_SITES.map(s => s.regionname));
  populateSelect("osRegion",      ALL_SITES.map(s => s.regionname));
  populateSelect("mlRegionFilter",ALL_SITES.map(s => s.regionname));
  populateSelect("fType",         ALL_SITES.map(s => s.FulfillmentCenterTypeDesc));
  populateSelect("fCountry",      ALL_SITES.map(s => s.Country));
}

function populateSelect(id, values) {
  const sel = document.getElementById(id);
  if (!sel) return;
  const unique = [...new Set(values.filter(Boolean))].sort();
  // Keep existing blank "All" option, remove old dynamic ones
  sel.querySelectorAll("option:not([value=''])").forEach(o => o.remove());
  unique.forEach(v => {
    const opt = document.createElement("option");
    opt.value = v;
    opt.textContent = v;
    sel.appendChild(opt);
  });
}

// ── Apply all active filters and re-render ────────────────────────
function applyFilters() {
  const region  = val("fRegion");
  const type    = val("fType");
  const country = val("fCountry");
  const outside = val("fOutside");

  filtered = ALL_SITES.filter(x => {
    if (region  && x.regionname !== region)                 return false;
    if (type    && x.FulfillmentCenterTypeDesc !== type)    return false;
    if (country && x.Country !== country)                   return false;
    if (outside === "yes" && !x.has_outside_map)            return false;
    if (outside === "no"  &&  x.has_outside_map)            return false;
    return true;
  }).map(x => ({
    ...x,
    cap_density:  x.Total_Sq_ft > 0 ? +(x.Total_cube_capacity / x.Total_Sq_ft).toFixed(2) : 0,
    occ_density:  x.Total_Sq_ft > 0 ? +(x.Occ_loc_cube        / x.Total_Sq_ft).toFixed(2) : 0,
    prod_density: x.Total_Sq_ft > 0 ? +(x.Product_cube_stored / x.Total_Sq_ft).toFixed(2) : 0,
  }));

  sortFiltered();
  updateKPIs(filtered);
  updateBarChart(filtered);
  updateScatterChart(filtered);
  updateTable(filtered);
  if (typeof buildContractChart === "function") buildContractChart();
}

// ── Sorting ───────────────────────────────────────────────────────
function sortFiltered() {
  filtered.sort((a, b) => sortDir * ((b[sortKey] ?? -Infinity) - (a[sortKey] ?? -Infinity)));
}

function onSortChange(key) {
  if (sortKey === key) {
    sortDir *= -1;
  } else {
    sortKey = key;
    sortDir = -1;
  }
  // Highlight active column header
  document.querySelectorAll("thead th").forEach(th => th.classList.remove("sorted"));
  const th = document.querySelector(`thead th[data-sort="${key}"]`);
  if (th) th.classList.add("sorted");

  applyFilters();
}

// ── Helpers ───────────────────────────────────────────────────────
function val(id) {
  const el = document.getElementById(id);
  return el ? el.value : "";
}

function median(arr) {
  const a = arr.filter(v => v != null && !isNaN(v)).sort((a, b) => a - b);
  if (!a.length) return 0;
  const m = Math.floor(a.length / 2);
  return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
}