/**
 * admin_notes.js — Admin-controlled site/region/network annotations.
 * Notes persist server-side in data/admin_notes.json.
 * UI groups by priority tier: Actions → Warnings → Info → Exit.
 */

(function () {
  'use strict';

  let _notes  = [];
  let _editId = null;

  const TIERS = [
    { type: 'action',  label: 'ACTION REQUIRED', icon: '⚡', color: '#60a5fa', bg: 'rgba(96,165,250,.08)',  border: 'rgba(96,165,250,.25)' },
    { type: 'warning', label: 'WATCH / WARNING',  icon: '⚠',  color: '#fbbf24', bg: 'rgba(251,191,36,.07)', border: 'rgba(251,191,36,.22)' },
    { type: 'exit',    label: 'EXIT / TRANSITION',icon: '↘',  color: '#f87171', bg: 'rgba(248,113,113,.07)',border: 'rgba(248,113,113,.22)' },
    { type: 'info',    label: 'CONTEXT / INFO',   icon: '◎',  color: '#4ade80', bg: 'rgba(74,222,128,.06)', border: 'rgba(74,222,128,.18)' },
  ];
  const TIER_MAP = Object.fromEntries(TIERS.map(t => [t.type, t]));

  // ── Public: open modal ──────────────────────────────────────────────────
  window.openAdminNotes = async function () {
    const modal = document.getElementById('adminNotesModal');
    if (!modal) return;
    modal.style.display = 'flex';
    window._anPopulateSiteList && window._anPopulateSiteList();
    await _loadNotes();
    _renderNotes();
    _resetForm();
  };

  // ── Public: open modal pre-filled for a specific site/region ───────────────
  window.openAdminNotesFor = async function (target, type, text) {
    const modal = document.getElementById('adminNotesModal');
    if (!modal) return;
    modal.style.display = 'flex';
    window._anPopulateSiteList && window._anPopulateSiteList();
    await _loadNotes();
    _renderNotes();
    // Pre-fill form
    _editId = null;
    _setField('anScope', 'site');
    _setField('anTarget', target || '');
    _setField('anType', type || 'action');
    _setField('anAuthor', '');
    _setField('anText', text || '');
    _anUpdateScopeUI();
    const btn = document.getElementById('anSubmitBtn');
    if (btn) { btn.textContent = '+ Add Note'; btn.style.background = ''; }
    const cancelBtn = document.getElementById('anCancelEdit');
    if (cancelBtn) cancelBtn.style.display = 'none';
    // Scroll form into view
    document.getElementById('anFormSection')?.scrollIntoView({ behavior: 'smooth' });
    document.getElementById('anText')?.focus();
  };

  window.closeAdminNotes = function () {
    const modal = document.getElementById('adminNotesModal');
    if (modal) modal.style.display = 'none';
    _editId = null;
  };

  window.adminNotesBackdropClick = function (e) {
    if (e.target.id === 'adminNotesModal') closeAdminNotes();
  };

  // ── Load ────────────────────────────────────────────────────────────────
  async function _loadNotes() {
    try {
      const res = await fetch('/api/admin/notes');
      _notes = (await res.json()).notes || [];
    } catch (e) { console.error('Failed to load notes', e); }
  }

  // ── Render (categorical by priority tier) ──────────────────────────────
  function _renderNotes() {
    const list = document.getElementById('anNoteList');
    if (!list) return;

    if (!_notes.length) {
      list.innerHTML = `<div style="padding:32px;text-align:center;font-family:'IBM Plex Mono',monospace;font-size:11px;color:#3a3830;">No annotations yet. Add one below.</div>`;
      return;
    }

    let html = '';

    for (const tier of TIERS) {
      const tierNotes = _notes.filter(n => n.type === tier.type);
      if (!tierNotes.length) continue;

      // Sort: region/network first, then site; within each, alphabetical by target
      tierNotes.sort((a, b) => {
        const scopeOrder = { network: 0, region: 1, site: 2 };
        const sd = (scopeOrder[a.scope] || 2) - (scopeOrder[b.scope] || 2);
        return sd !== 0 ? sd : (a.target || '').localeCompare(b.target || '');
      });

      html += `
      <div style="margin-bottom:18px;">
        <div style="display:flex;align-items:center;gap:8px;padding:6px 0;margin-bottom:8px;border-bottom:1px solid ${tier.border};">
          <span style="font-size:12px;color:${tier.color};">${tier.icon}</span>
          <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;font-weight:700;color:${tier.color};letter-spacing:.6px;">${tier.label}</span>
          <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:#3a3830;margin-left:2px;">${tierNotes.length}</span>
        </div>
        ${tierNotes.map(n => _noteCard(n, tier)).join('')}
      </div>`;
    }

    list.innerHTML = html;
  }

  function _noteCard(n, tier) {
    const scopeTag = n.scope === 'network'
      ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(139,92,246,.15);color:#a78bfa;font-family:'IBM Plex Mono',monospace;">NETWORK</span>`
      : n.scope === 'region'
      ? `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(59,130,246,.12);color:#6ab7ff;font-family:'IBM Plex Mono',monospace;">REGION</span>`
      : `<span style="font-size:8px;padding:1px 6px;border-radius:2px;background:rgba(255,255,255,.06);color:#8a8880;font-family:'IBM Plex Mono',monospace;">SITE</span>`;

    const age = _ageLabel(n.updated_at || n.created_at);

    return `
    <div style="border:1px solid ${tier.border};border-left:3px solid ${tier.color};background:${tier.bg};border-radius:3px;padding:10px 14px;margin-bottom:6px;">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:6px;">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;">
          ${scopeTag}
          <span style="font-family:'IBM Plex Mono',monospace;font-size:11px;font-weight:600;color:#e8e6e1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${_esc(n.target)}</span>
        </div>
        <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
          <span style="font-family:'IBM Plex Mono',monospace;font-size:9px;color:#3a3830;">${_esc(n.author)} · ${age}</span>
          <button onclick="anEdit('${n.id}')" title="Edit" style="background:none;border:1px solid #2a2a27;color:#5a5953;font-size:11px;cursor:pointer;border-radius:2px;padding:1px 7px;font-family:'IBM Plex Mono',monospace;" onmouseover="this.style.borderColor='#5a5953'" onmouseout="this.style.borderColor='#2a2a27'">edit</button>
          <button onclick="anDelete('${n.id}')" title="Delete" style="background:none;border:1px solid #2a2a27;color:#5a5953;font-size:11px;cursor:pointer;border-radius:2px;padding:1px 7px;font-family:'IBM Plex Mono',monospace;" onmouseover="this.style.borderColor='var(--red)';this.style.color='var(--red)'" onmouseout="this.style.borderColor='#2a2a27';this.style.color='#5a5953'">✕</button>
        </div>
      </div>
      <div style="font-family:'IBM Plex Mono',monospace;font-size:11px;color:#c8c6c1;line-height:1.55;">${_esc(n.text)}</div>
    </div>`;
  }

  function _ageLabel(iso) {
    if (!iso) return '';
    const diff = Date.now() - new Date(iso).getTime();
    const days = Math.floor(diff / 86400000);
    if (days === 0) return 'today';
    if (days === 1) return '1d ago';
    if (days < 7)  return `${days}d ago`;
    const wks = Math.floor(days / 7);
    return `${wks}w ago`;
  }

  // ── Form ────────────────────────────────────────────────────────────────
  function _resetForm() {
    _editId = null;
    _setField('anScope', 'site');
    _setField('anTarget', '');
    _setField('anType', 'action');
    _setField('anAuthor', '');
    _setField('anText', '');
    _anUpdateScopeUI();
    const btn = document.getElementById('anSubmitBtn');
    if (btn) { btn.textContent = '+ Add Note'; btn.style.background = ''; }
    const cancelBtn = document.getElementById('anCancelEdit');
    if (cancelBtn) cancelBtn.style.display = 'none';
  }

  window.anEdit = function (id) {
    const n = _notes.find(x => x.id === id);
    if (!n) return;
    _editId = id;
    _setField('anScope', n.scope);
    _setField('anTarget', n.target);
    _setField('anType', n.type);
    _setField('anAuthor', n.author);
    _setField('anText', n.text);
    _anUpdateScopeUI();
    const btn = document.getElementById('anSubmitBtn');
    if (btn) { btn.textContent = 'Save Changes'; }
    const cancelBtn = document.getElementById('anCancelEdit');
    if (cancelBtn) cancelBtn.style.display = 'inline-block';
    document.getElementById('anText')?.focus();
    // Scroll form into view
    document.getElementById('anFormSection')?.scrollIntoView({ behavior: 'smooth' });
  };

  window.anCancelEdit = function () { _resetForm(); };

  window.anDelete = async function (id) {
    if (!confirm('Delete this note?')) return;
    try {
      await fetch(`/api/admin/notes/${id}`, { method: 'DELETE' });
      _notes = _notes.filter(n => n.id !== id);
      _renderNotes();
    } catch (e) { alert('Failed to delete: ' + e.message); }
  };

  window.anSubmit = async function () {
    const scope  = _getField('anScope');
    const target = scope === 'network' ? 'network' : _getField('anTarget').trim();
    const type   = _getField('anType');
    const author = _getField('anAuthor').trim() || 'Admin';
    const text   = _getField('anText').trim();

    if (!text) { alert('Note text is required.'); return; }
    if (scope !== 'network' && !target) { alert('Target site or region is required.'); return; }

    try {
      if (_editId) {
        const res  = await fetch(`/api/admin/notes/${_editId}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ scope, target, type, author, text }),
        });
        const data = await res.json();
        const idx  = _notes.findIndex(n => n.id === _editId);
        if (idx >= 0) _notes[idx] = data.note;
      } else {
        const res  = await fetch('/api/admin/notes', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ scope, target, type, author, text }),
        });
        const data = await res.json();
        _notes.push(data.note);
      }
      _renderNotes();
      _resetForm();
    } catch (e) { alert('Failed to save: ' + e.message); }
  };

  window.anUpdateScopeUI = _anUpdateScopeUI;
  function _anUpdateScopeUI() {
    const scope    = _getField('anScope');
    const targetEl = document.getElementById('anTargetWrap');
    const label    = document.getElementById('anTargetLabel');
    if (!targetEl) return;
    if (scope === 'network') {
      targetEl.style.display = 'none';
    } else {
      targetEl.style.display = '';
      if (label) label.textContent = scope === 'site' ? 'Site Name' : 'Region Name';
    }
  }

  // ── Public: badges for other panels ────────────────────────────────────
  window.getAdminNotes = function (scope, target) {
    return _notes.filter(n =>
      n.scope === 'network' ||
      (n.scope === scope && n.target.toLowerCase() === (target || '').toLowerCase())
    );
  };

  window.getAdminNoteBadgeHtml = function (scope, target) {
    const matches = window.getAdminNotes(scope, target);
    if (!matches.length) return '';
    const order   = { action: 0, warning: 1, exit: 2, info: 3 };
    const highest = matches.reduce((best, n) => (order[n.type] ?? 3) < (order[best.type] ?? 3) ? n : best);
    const t = TIER_MAP[highest.type] || TIER_MAP.info;
    const title = matches.map(n => `[${n.type.toUpperCase()}] ${n.text}`).join('\n');
    return `<span style="display:inline-flex;align-items:center;gap:3px;font-family:'IBM Plex Mono',monospace;font-size:8px;padding:1px 6px;border-radius:2px;border:1px solid ${t.border};color:${t.color};cursor:pointer;" title="${_esc(title)}" onclick="openAdminNotes()">${t.icon} ${matches.length > 1 ? matches.length + ' notes' : t.label.split(' ')[0]}</span>`;
  };

  // ── Init ────────────────────────────────────────────────────────────────
  document.addEventListener('DOMContentLoaded', function () { _loadNotes(); });

  window._anPopulateSiteList = function () {
    const dl = document.getElementById('anSiteList');
    if (!dl) return;
    const siteNames    = [...new Set((typeof SITE_HISTORY !== 'undefined' ? SITE_HISTORY : []).map(d => d.SiteName).filter(Boolean))].sort();
    const regionNames  = (typeof ALL_REGIONS !== 'undefined' ? ALL_REGIONS : []).map(r => r.regionname).filter(Boolean).sort();
    dl.innerHTML = [...siteNames, ...regionNames].map(n => `<option value="${_esc(n)}">`).join('');
  };

  function _getField(id) { const el = document.getElementById(id); return el ? el.value : ''; }
  function _setField(id, val) { const el = document.getElementById(id); if (el) el.value = val; }
  function _esc(s) {
    return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

})();
