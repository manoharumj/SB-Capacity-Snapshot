/**
 * table.js
 * ────────
 * Renders the site-level detail table.
 * Called by applyFilters() in filters.js whenever the dataset changes.
 */

function utilPill(v, threshHigh = 85, threshMed = 70) {
  if (v == null) return '<span class="pill pm">—</span>';
  const cls = v >= threshHigh ? "pr" : v >= threshMed ? "pa" : "pg";
  return `<span class="pill ${cls}">${v.toFixed(1)}%</span>`;
}

function mBar(v, color, max = 100) {
  const pct = Math.min(Math.max(v || 0, 0), max) / max * 100;
  return `<span class="mbar"><span class="mbar-fill" style="width:${pct}%;background:${color};"></span></span>`;
}

function capBadge(v) {
  if (!v || v === 'No' || v === '-' || v.toLowerCase() === 'no') 
    return '<td style="color:#d1d5db;font-size:10px;text-align:center;">—</td>';
  const color = v === 'Yes' ? '#1a7a4a' : '#b45309';
  return `<td style="text-align:center;"><span style="background:${color}18;color:${color};border:1px solid ${color}44;border-radius:3px;padding:1px 6px;font-size:9px;font-family:'IBM Plex Mono',monospace;font-weight:600;">${v}</span></td>`;
}

function updateTable(sites) {
  const tbody = document.getElementById("tBody");
  if (!tbody) return;

  if (!sites.length) {
    tbody.innerHTML = `<tr><td colspan="16" style="text-align:center;padding:24px;color:var(--muted);font-family:'IBM Plex Mono',monospace;">No sites match the current filters.</td></tr>`;
    return;
  }

  tbody.innerHTML = sites.map(s => {
    const dirEntry = typeof getSiteDirEntry === 'function' ? getSiteDirEntry(s.SiteName) : null;
    const dirStatus = dirEntry ? dirEntry.status : '';
    const closeDate = dirEntry ? (dirEntry.close_date || '') : '';
    const dirBadge = dirStatus === 'To be Closed'
      ? `<span style="display:inline-block;margin-left:5px;font-size:9px;padding:1px 5px;border-radius:3px;background:#FCEBEB;color:#C0392B;font-weight:600;vertical-align:middle;" title="Scheduled exit${closeDate ? ': ' + closeDate.slice(0,7) : ''}">EXITING</span>`
      : dirStatus === 'New Launch'
      ? `<span style="display:inline-block;margin-left:5px;font-size:9px;padding:1px 5px;border-radius:3px;background:#EAF3DE;color:#3B6D11;font-weight:600;vertical-align:middle;">NEW</span>`
      : dirStatus === 'Debate'
      ? `<span style="display:inline-block;margin-left:5px;font-size:9px;padding:1px 5px;border-radius:3px;background:#FAEEDA;color:#854F0B;font-weight:600;vertical-align:middle;">REVIEW</span>`
      : '';
    return `
    <tr>
      <td class="site-name">
        ${s.SiteName}${dirBadge}
        ${s.has_outside_map ? '<span class="om-dot" title="Outside-map product present"></span>' : ""}
      </td>
      <td><span class="pill pb">${s.regionname || "—"}</span></td>
      <td style="color:#6b7280;font-size:10px">${s.FulfillmentCenterTypeDesc || "—"}</td>
      <td style="color:#6b7280">${s.Country || "—"}</td>
      <td>
        ${utilPill(s.loc_cube_util_pct)}
        ${mBar(s.loc_cube_util_pct, s.loc_cube_util_pct >= 85 ? "#c0392b" : s.loc_cube_util_pct >= 70 ? "#b45309" : "#1a7a4a")}
      </td>
      <td>
        ${utilPill(s.loc_fill_pct)}
        ${mBar(s.loc_fill_pct, "#1d4ed8")}
      </td>
      <td>
        ${s.product_cube_pct > 100
          ? `<span class="pill pr">${s.product_cube_pct?.toFixed(1)}%</span>`
          : utilPill(s.product_cube_pct)}
      </td>
      <td>
        ${s.has_outside_map
          ? `<span class="pill pp">⚠ ${formatCube(s.Outside_map_cube)}</span>`
          : '<span class="pill pm">—</span>'}
      </td>
      <td style="font-family:'IBM Plex Mono',monospace;font-size:10px;color:#374151">
        ${formatCube(s.Sellable_product_cube)}
      </td>
      <td>${s.dist_SKUs_sum?.toLocaleString() ?? "—"}</td>
      <td>${s.Total_Sq_ft ? s.Total_Sq_ft.toLocaleString() : "—"}</td>
      <td style="font-family:'IBM Plex Mono',monospace;font-size:10px;" title="Product cube stored ÷ sq ft">
        ${s.Total_Sq_ft > 0 && s.Product_cube_stored != null
          ? ((() => { const r = s.Product_cube_stored / s.Total_Sq_ft; return '<span style="color:' + (r >= 4 ? '#7c3aed' : r >= 1.5 ? '#0891b2' : '#1a7a4a') + ';">' + r.toFixed(2) + ' cu/sf</span>'; })())
          : '—'}
      </td>
      <td style="color:#6b7280">${s.FMS_LiveDate || "—"}</td>
      <td style="font-size:10px;color:#6b7280;max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
        ${s.SC_status || "—"}
      </td>
      ${capBadge(s.WC_TempControl_flag)}
      ${capBadge(s.WC_DG_flag)}
      ${capBadge(s.WC_Haz_flag)}
    </tr>
  `; }).join("");
}

// ── Table expand/collapse ─────────────────────────────────────────
let _tableExpanded = false;
function toggleTable() {
  const wrap = document.getElementById("tblWrap");
  const btn  = document.getElementById("btnExpandTable");
  _tableExpanded = !_tableExpanded;
  wrap.style.maxHeight   = _tableExpanded ? "80vh" : "340px";
  btn.textContent        = _tableExpanded ? "⤡ Collapse" : "⤢ Expand";
  btn.style.background   = _tableExpanded ? "#e5e7eb" : "#f3f4f6";
}

// ── Export ────────────────────────────────────────────────────────
function exportToExcel() {
  const ts      = new Date().toISOString().slice(0, 10);
  const prevMap = {};
  (PREV_SITES || []).forEach(p => { prevMap[p.SiteName] = p; });

  // ── Tab 1: Latest Snapshot (all fields) ──────────────────────────
  const snapshotRows = ALL_SITES.map(s => {
    const prev    = prevMap[s.SiteName];
    const cubeDelta = prev ? ((s.loc_cube_util_pct || 0) - (prev.loc_cube_util_pct || 0)).toFixed(2) : "";
    const fillDelta = prev ? ((s.loc_fill_pct       || 0) - (prev.loc_fill_pct       || 0)).toFixed(2) : "";
    return {
      "Site":                       s.SiteName,
      "Region":                     s.regionname || "",
      "FC Type":                    s.FulfillmentCenterTypeDesc || "",
      "Country":                    s.Country || "",
      "Hub":                        s.Hub || "",
      "SC Status":                  s.SC_status || "",
      "Weekstart":                  s.weekstart || "",
      "Loc Cube Util %":            s.loc_cube_util_pct ?? "",
      "Loc Cube Util WoW Δ%":       cubeDelta,
      "Loc Fill Rate %":            s.loc_fill_pct ?? "",
      "Loc Fill Rate WoW Δ%":       fillDelta,
      "Product Cube %":             s.product_cube_pct ?? "",
      "Occ Cube (raw)":             s.Occ_loc_cube ?? "",
      "Total Cube Capacity":        s.Total_cube_capacity ?? "",
      "Occupied Reachable Locs":    s.Occupied_reachable_locs ?? "",
      "Total Reachable Locs":       s.Total_reachable_locs ?? "",
      "Outside Map":                s.has_outside_map ? "Yes" : "No",
      "Outside Map Cube":           s.Outside_map_cube ?? "",
      "Sellable Cube":              s.Sellable_product_cube ?? "",
      "Product Cube Stored":        s.Product_cube_stored ?? "",
      "SKUs (zonal)":               s.dist_SKUs_sum ?? "",
      "Total Sq Ft":                s.Total_Sq_ft ?? "",
      "Prod Density (cu/sf)":       s.Total_Sq_ft > 0 ? +(s.Product_cube_stored / s.Total_Sq_ft).toFixed(2) : "",
      "SB Sq Ft":                   s.SB_Sq_ft ?? "",
      "FMS Live Date":              s.FMS_LiveDate || "",
      "Contract End Date":          s.CloseOrContractEndDate ? String(s.CloseOrContractEndDate).split("T")[0] : "",
      "At Risk (≥85%)":             (s.loc_cube_util_pct ?? 0) >= 85 ? "Yes" : "No",
      "WC Temp Control":            s.WC_TempControl_flag || "",
      "WC DG":                      s.WC_DG_flag || "",
      "WC Haz":                     s.WC_Haz_flag || "",
    };
  });

  // ── Tab 2: Full Site History ─────────────────────────────────────
  const historyRows = (SITE_HISTORY || [])
    .sort((a, b) => a.SiteName > b.SiteName ? 1 : a.SiteName < b.SiteName ? -1 : a.weekstart > b.weekstart ? 1 : -1)
    .map(h => ({
      "Site":                 h.SiteName,
      "Weekstart":            String(h.weekstart).split("T")[0],
      "Region":               h.regionname || "",
      "Loc Cube Util %":      h.loc_cube_util_pct ?? "",
      "Loc Fill Rate %":      h.loc_fill_pct ?? "",
      "Product Cube %":       h.product_cube_pct ?? "",
      "Occ Cube (raw)":       h.Occ_loc_cube ?? "",
      "Total Cube Capacity":  h.Total_cube_capacity ?? "",
      "Occupied Locs":        h.Occupied_reachable_locs ?? "",
      "Total Locs":           h.Total_reachable_locs ?? "",
      "SKUs (zonal)":         h.dist_SKUs_sum ?? "",
      "Outside Map Cube":     h.Outside_map_cube ?? "",
    }));

  // ── CSV builder ───────────────────────────────────────────────────
  function toCSV(rows) {
    if (!rows.length) return "";
    const headers = Object.keys(rows[0]);
    return [
      headers.join(","),
      ...rows.map(r => headers.map(h => {
        const v = r[h];
        return typeof v === "string" && (v.includes(",") || v.includes('"') || v.includes("\n"))
          ? `"${v.replace(/"/g, '""')}"` : v ?? "";
      }).join(","))
    ].join("\n");
  }

  // ── Download both as separate files ──────────────────────────────
  function download(filename, csv) {
    const blob = new Blob([csv], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
  }

  download(`capacity_snapshot_${ts}.csv`,       toCSV(snapshotRows));
  if (historyRows.length) {
    setTimeout(() => download(`capacity_history_${ts}.csv`, toCSV(historyRows)), 400);
  }
}