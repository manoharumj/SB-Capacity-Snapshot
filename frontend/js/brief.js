/**
 * brief.js
 * ─────────────────────────────────────────────────────────────────
 * Capacity Brief — sends selected regions to the backend, which
 * builds and returns a .docx using python-docx (no CDN dependency).
 * Entry: window.openBriefModal()
 */

(function () {

  // ── Modal ─────────────────────────────────────────────────────────────────
  function injectModal() {
    if (document.getElementById('briefModal')) return;
    const el = document.createElement('div');
    el.id = 'briefModal';
    el.style.cssText = 'display:none;position:fixed;inset:0;background:rgba(0,0,0,0.7);z-index:9999;align-items:center;justify-content:center;';
    el.innerHTML = `
      <div style="background:#1a1a18;border:1px solid #333;border-radius:6px;width:480px;max-width:94vw;font-family:'IBM Plex Mono',monospace;color:#e8e6e1;">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:16px 20px;border-bottom:1px solid #2a2a27;">
          <span style="font-size:13px;font-weight:600;letter-spacing:0.5px;">📄 GENERATE CAPACITY BRIEF</span>
          <button onclick="closeBriefModal()" style="background:none;border:none;color:#8a8880;font-size:18px;cursor:pointer;line-height:1;">✕</button>
        </div>
        <div style="padding:20px;">
          <div style="font-size:11px;color:#8a8880;margin-bottom:8px;letter-spacing:0.3px;">SELECT REGIONS</div>
          <div id="briefRegionList" style="display:flex;flex-direction:column;gap:6px;max-height:240px;overflow-y:auto;margin-bottom:16px;"></div>
          <div style="display:flex;gap:8px;margin-bottom:16px;">
            <button onclick="briefSelectAll(true)"  style="flex:1;background:#2a2a27;color:#8a8880;border:1px solid #333;border-radius:3px;padding:5px;font-family:'IBM Plex Mono',monospace;font-size:10px;cursor:pointer;">Select all</button>
            <button onclick="briefSelectAll(false)" style="flex:1;background:#2a2a27;color:#8a8880;border:1px solid #333;border-radius:3px;padding:5px;font-family:'IBM Plex Mono',monospace;font-size:10px;cursor:pointer;">Clear</button>
          </div>
          <div style="font-size:11px;color:#8a8880;margin-bottom:6px;letter-spacing:0.3px;">DATE</div>
          <div style="font-size:12px;color:#e8e6e1;margin-bottom:20px;" id="briefDateLabel">—</div>
          <button id="briefGenerateBtn" onclick="generateBrief()" style="width:100%;background:#6366f1;color:#fff;border:none;border-radius:4px;padding:10px;font-family:'IBM Plex Mono',monospace;font-size:12px;font-weight:600;cursor:pointer;letter-spacing:0.5px;">
            Generate Brief .docx
          </button>
          <div id="briefStatus" style="margin-top:12px;font-size:11px;color:#8a8880;text-align:center;min-height:16px;"></div>
        </div>
      </div>`;
    document.body.appendChild(el);
  }

  window.openBriefModal = function () {
    injectModal();
    const modal = document.getElementById('briefModal');
    modal.style.display = 'flex';

    const sites   = window.ALL_SITES || [];
    const regions = [...new Set(sites.map(s => s.regionname).filter(Boolean))].sort();
    const list    = document.getElementById('briefRegionList');
    list.innerHTML = regions.map(r => `
      <label style="display:flex;align-items:center;gap:8px;font-size:12px;cursor:pointer;padding:4px 0;">
        <input type="checkbox" value="${r}" checked
               style="accent-color:#6366f1;width:14px;height:14px;flex-shrink:0;">
        <span style="color:#e8e6e1;">${r}</span>
        <span style="margin-left:auto;color:#5a5953;font-size:10px;white-space:nowrap;">
          ${sites.filter(s => s.regionname === r).length} sites
        </span>
      </label>`).join('');

    const dates = (window.SITE_HISTORY || []).map(r => r.weekstart).filter(Boolean).sort();
    document.getElementById('briefDateLabel').textContent =
      'Data as of ' + (dates[dates.length - 1] || '—');
    document.getElementById('briefStatus').textContent = '';
    document.getElementById('briefStatus').style.color = '#8a8880';
  };

  window.closeBriefModal = function () {
    const m = document.getElementById('briefModal');
    if (m) m.style.display = 'none';
  };

  window.briefSelectAll = function (checked) {
    document.querySelectorAll('#briefRegionList input[type=checkbox]')
      .forEach(cb => cb.checked = checked);
  };

  document.addEventListener('click', e => {
    const m = document.getElementById('briefModal');
    if (m && e.target === m) window.closeBriefModal();
  });

  // ── Generate ──────────────────────────────────────────────────────────────
  window.generateBrief = async function () {
    const status = document.getElementById('briefStatus');
    const btn    = document.getElementById('briefGenerateBtn');

    const selectedRegions = [...document.querySelectorAll('#briefRegionList input:checked')]
      .map(cb => cb.value);

    if (!selectedRegions.length) {
      status.textContent = 'Select at least one region.';
      status.style.color = '#ef4444';
      return;
    }

    btn.disabled    = true;
    btn.textContent = 'Building…';
    status.style.color = '#8a8880';
    status.textContent = 'Sending to server…';

    try {
      const res = await fetch(
        `${typeof API_BASE !== 'undefined' ? API_BASE : ''}/api/generate-brief`,
        {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({ regions: selectedRegions }),
        }
      );

      if (!res.ok) {
        let detail = res.statusText;
        try { detail = (await res.json()).detail || detail; } catch (_) {}
        throw new Error(detail);
      }

      status.textContent = 'Downloading…';
      const blob = await res.blob();
      const url  = URL.createObjectURL(blob);
      const a    = document.createElement('a');
      const cd   = res.headers.get('Content-Disposition') || '';
      const match = cd.match(/filename="([^"]+)"/);
      a.download = match ? match[1]
        : `capacity_brief_${selectedRegions.length === 1
            ? selectedRegions[0].replace(/\s+/g, '_')
            : selectedRegions.length + '_regions'}_${new Date().toISOString().slice(0,10)}.docx`;
      a.href = url;
      a.click();
      URL.revokeObjectURL(url);

      status.style.color = '#22c55e';
      status.textContent = 'Downloaded successfully.';
    } catch (err) {
      console.error('Brief generation failed', err);
      status.style.color = '#ef4444';
      status.textContent = 'Error: ' + err.message;
    } finally {
      btn.disabled    = false;
      btn.textContent = 'Generate Brief .docx';
    }
  };

})();