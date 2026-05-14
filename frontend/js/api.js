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
    updateDataSource(payload.data_source, false);
    return payload;
  } catch (err) {
    showLoadingState(false);
    showError(err.message);
    throw err;
  }
}

/**
 * Lazy-fetches the per-merchant grain (user_site_history) and re-renders
 * the panels that depend on it. /api/all ships an empty user_site_history
 * so the dashboard paints fast; this fills it in once the heavy payload
 * lands. Safe to call multiple times — it just refreshes window state.
 */
async function loadUserHistory() {
  try {
    const res = await fetch(`${API_BASE}/api/user-history`);
    if (!res.ok) return;
    const j = await res.json();
    const rows = j.user_site_history || [];
    if (typeof USER_SITE_HISTORY !== "undefined") USER_SITE_HISTORY = rows;
    window.USER_SITE_HISTORY = rows;
    // Re-run the consumers that rendered with empty data on initial paint.
    if (typeof buildAlertPanel === "function") buildAlertPanel();
    if (typeof buildMerchantLeaderboard === "function") buildMerchantLeaderboard();
  } catch (e) {
    console.warn("loadUserHistory failed (non-fatal):", e);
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
 * Poll /api/health every 15s.
 * Updates the status badge on every tick so users see loading progress in real time.
 * When data_source flips to 'live', reloads the full dashboard automatically.
 */
let _currentSource = null;
let _pollFailCount = 0;
function startLivePoller() {
  const interval = setInterval(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/health`);
      if (!res.ok) { _pollFailCount++; _updateBadgeUnreachable(); return; }
      _pollFailCount = 0;
      const health = await res.json();
      // Update badge on every tick — shows LOADING… state in real time
      if (health.data_source !== "live") {
        updateDataSource(health.data_source, health.bg_loading);
      }
      if (health.data_source === "live" && _currentSource !== "live") {
        _currentSource = "live";
        // Keep polling — don't clearInterval — so we can detect server restarts
        const payload = await loadDashboard();
        updateDataSource(payload.data_source, false);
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
        window._osRetryCount = 0;
        clearTimeout(window._osRetryTimer);
        buildOccupancyStory();
        buildGrowthPanel();
        loadUserHistory();
        // Rebuild MBR if it's currently open (was showing spinner while data loaded)
        if (typeof buildMbrPage === 'function') {
          window._mbrRetryCount = 0;
          clearTimeout(window._mbrRetryTimer);
          buildMbrPage();
        }
      } else if (health.data_source !== "live" && _currentSource === "live") {
        // Server regressed (restart, refresh in progress, or DB connection lost)
        _currentSource = health.data_source;
        updateDataSource(health.data_source, health.bg_loading);
      } else if (health.data_source === "live" && _currentSource === "partial_live") {
        // Historical finished loading — promote to full LIVE and reload dashboard
        _currentSource = "live";
        const payload = await loadDashboard();
        updateDataSource(payload.data_source, false);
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
        window._osRetryCount = 0;
        clearTimeout(window._osRetryTimer);
        buildOccupancyStory();
        buildGrowthPanel();
        loadUserHistory();
      }
    } catch (e) { _pollFailCount++; _updateBadgeUnreachable(); }
  }, 15000); // poll every 15 seconds
}

function _updateBadgeUnreachable() {
  const badge = document.getElementById("liveBadge");
  const meta  = document.getElementById("headerMeta");
  if (badge) {
    badge.textContent        = "OFFLINE";
    badge.style.background   = "#6b7280";
    badge.style.color        = "#fff";
    badge.style.animation    = "none";
    badge.title = `Backend unreachable — ${_pollFailCount} consecutive failure(s). Check if uvicorn is running.`;
  }
  if (meta) meta.textContent = "Cannot reach backend server — data shown is from last cached load";
}

/** Update the status badge: 3 states — LIVE / LOADING… / NOT LIVE */
function updateDataSource(source, bgLoading) {
  const badge = document.getElementById("liveBadge");
  const meta  = document.getElementById("headerMeta");

  if (badge) {
    if (source === "live") {
      badge.textContent      = "LIVE";
      badge.style.background = "#6ee7b7";
      badge.style.color      = "#1a1a18";
      badge.style.animation  = "none";
      badge.title = "Connected to Azure Synapse DB — all data current";
    } else if (source === "partial_live" || bgLoading) {
      badge.textContent      = "LOADING…";
      badge.style.background = "#f59e0b";
      badge.style.color      = "#1a1a18";
      badge.style.animation  = "_badge-pulse 1.2s ease-in-out infinite";
      badge.title = source === "partial_live"
        ? "Universe live — fetching historical capacity from Synapse (stage 2)…"
        : "Background DB load in progress — dashboard will auto-refresh when ready";
    } else {
      badge.textContent      = "NOT LIVE";
      badge.style.background = "#f87171";
      badge.style.color      = "#1a1a18";
      badge.style.animation  = "none";
      badge.title = "Showing Excel fallback data — DB load did not complete. Click Refresh to retry.";
    }
  }

  if (meta) {
    if (source === "live") {
      meta.textContent = "Universe of Capacity + Historical Capacity · live from SQL Server";
    } else if (source === "partial_live") {
      meta.textContent = "Universe + forecasts live · historical capacity loading from Synapse…";
    } else if (bgLoading) {
      meta.textContent = "Connecting to Azure Synapse in background · showing Excel cache · will auto-refresh when DB responds";
    } else {
      meta.textContent = "Showing Excel fallback — DB load stopped or timed out · click ↻ Refresh to retry";
    }
  }
}