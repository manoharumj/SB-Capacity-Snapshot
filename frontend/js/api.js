/**
 * api.js
 * ──────
 * All communication with the FastAPI backend lives here.
 * The dashboard calls loadDashboard() once on startup.
 * Call refreshData() to force a re-fetch from the DB.
 */

const API_BASE = ""; // relative — works behind any reverse proxy or hostname

// Site directory: status flags loaded from Site_Forecast_Ramp_view.xlsx
// Keyed by airport code (e.g. "DFW-4") for fast lookup
window._siteDirectory    = [];
window._siteDirByCode    = {};

async function loadSiteDirectory() {
  try {
    const res = await fetch(`${API_BASE}/api/site-directory`);
    if (!res.ok) return;
    const data = await res.json();
    window._siteDirectory = data.sites || [];
    // Build lookup by airport code extracted from site name
    window._siteDirByCode = {};
    window._siteDirectory.forEach(entry => {
      const m = (entry.site_name || "").match(/\b([A-Z]{2,4}-\d+[A-Z]?)\b/);
      if (m) window._siteDirByCode[m[1].toUpperCase()] = entry;
    });
    console.log(`Site directory loaded: ${window._siteDirectory.length} entries`);
  } catch (e) {
    console.warn("Site directory fetch failed (non-fatal):", e);
  }
}

/** Helper: get directory entry for a site name */
function getSiteDirEntry(siteName) {
  const m = (siteName || "").match(/\b([A-Z]{2,4}-\d+[A-Z]?)\b/);
  return m ? (window._siteDirByCode[m[1].toUpperCase()] || null) : null;
}

/**
 * Fetches all dashboard data in a single round-trip (/api/all).
 * Returns { sites, trend, regions, refreshed_at }
 */
async function loadDashboard() {
  showLoadingState(true);
  try {
    const res = await fetch(`${API_BASE}/api/all`);
    if (!res.ok) throw new Error(`API error: ${res.status} ${res.statusText}`);
    const payload = await res.json();
    showLoadingState(false);
    updateRefreshedAt(payload.refreshed_at);
    updateDataSource(payload.data_source);
    return payload;
  } catch (err) {
    showLoadingState(false);
    showError(err.message);
    throw err;
  }
}

/**
 * Hits /api/refresh to bust the server cache and re-run SQL queries.
 * Then reloads the full dashboard.
 */
async function refreshData() {
  const btn = document.getElementById("btnRefresh");
  if (btn) { btn.textContent = "Refreshing…"; btn.disabled = true; }
  try {
    const res = await fetch(`${API_BASE}/api/refresh`);
    if (!res.ok) throw new Error(`Refresh failed: ${res.status}`);
    const data = await loadDashboard();
    if (btn) { btn.textContent = "↻ Refresh"; btn.disabled = false; }
    return data;
  } catch (err) {
    if (btn) { btn.textContent = "↻ Refresh"; btn.disabled = false; }
    showError(err.message);
    throw err;
  }
}

/** Show/hide the loading overlay */
function showLoadingState(loading) {
  const overlay = document.getElementById("loadingOverlay");
  if (overlay) overlay.style.display = loading ? "flex" : "none";
}

/** Show an error banner */
function showError(message) {
  const el = document.getElementById("errorBanner");
  if (!el) return;
  el.textContent = `⚠ ${message}`;
  el.style.display = "block";
  setTimeout(() => { el.style.display = "none"; }, 8000);
}

/** Update the "Last updated" timestamp in the header */
function updateRefreshedAt(ts) {
  const el = document.getElementById("refreshedAt");
  if (el && ts) el.textContent = `Last updated: ${ts}`;
}

/**
 * Poll /api/health every 30s.
 * When data_source flips to 'live', reload the full dashboard automatically.
 */
let _currentSource = null;
function startLivePoller() {
  console.log("Live poller started — checking every 30s for live data.");
  const interval = setInterval(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/health`);
      if (!res.ok) return;
      const health = await res.json();
      console.log("Poller: data_source =", health.data_source);
      if (health.data_source === "live" && _currentSource !== "live") {
        _currentSource = "live";
        console.log("Poller: live data ready — reloading dashboard.");
        clearInterval(interval); // stop polling once live
        const payload = await loadDashboard();
        updateDataSource(payload.data_source);
        setData(payload);
        initFilters();
        applyFilters();
        buildTrendChart();
        buildRegionChart();
        buildHistChart();
        buildContractChart();
        buildMerchantLeaderboard();
        buildForecastPanel();
        buildPipelinePanel();
        // Reset retry state before calling — live data is now available
        window._osRetryCount = 0;
        clearTimeout(window._osRetryTimer);
        buildOccupancyStory();
        buildGrowthPanel();
      }
    } catch (e) { console.warn("Poller error:", e); }
  }, 30000); // poll every 30 seconds
}

/** Update the LIVE/NOT LIVE badge and subtitle based on data source */
function updateDataSource(source) {
  const badge    = document.getElementById("liveBadge");
  const meta     = document.getElementById("headerMeta");
  const isLive   = source === "live";

  if (badge) {
    badge.textContent = isLive ? "LIVE" : "NOT LIVE";
    badge.style.background   = isLive ? "#6ee7b7" : "#f87171";
    badge.style.color        = isLive ? "#1a1a18" : "#1a1a18";
  }
  if (meta) {
    meta.textContent = isLive
      ? "Universe of Capacity + Historical Capacity · live from SQL Server"
      : "Universe of Capacity + Historical Capacity · loaded from Excel fallback";
  }
}