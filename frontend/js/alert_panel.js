// ── Alert Panel Renderer ──────────────────────────────────────────
function buildAlertPanel() {
  const panel = document.getElementById('alertPanel');
  if (!panel) return;

  const { space, consol } = computeAlerts();
  window._lastAlerts = { space, consol, ts: new Date().toISOString() };

  const sevIcon = s => s >= 3 ? '🔴' : s >= 2 ? '🟠' : '🟡';
  const sevClass = s => s >= 3 ? 'alert-crit' : s >= 2 ? 'alert-warn' : 'alert-info';

  const totalAlerts = space.length + consol.length;

  // Update badge on nav/header
  const badge = document.getElementById('alertBadge');
  if (badge) {
    badge.textContent = totalAlerts;
    badge.style.display = totalAlerts ? 'inline-flex' : 'none';
    badge.style.background = space.some(a => a.severity >= 3) ? '#dc2626' :
                             space.length ? '#b45309' : '#0891b2';
  }

  if (!totalAlerts) {
    panel.innerHTML = `
      <div style="padding:32px;text-align:center;color:#9ca3af;font-family:'IBM Plex Mono',monospace;font-size:12px;">
        <div style="font-size:28px;margin-bottom:8px;">✅</div>
        No active alerts — all sites within normal parameters
      </div>`;
    return;
  }

  // Recommended action sentence per alert
  const recommendAction = (a) => {
    const u = a.util;
    const labels = a.reasons.map(r => r.label.toLowerCase());
    const isConsol = a.type === "consol";
    const hasTrend = labels.some(l => l.includes("trend") || l.includes("fill"));
    const hasOutside = labels.some(l => l.includes("outside"));
    if (isConsol)              return "→ Review for consolidation or rebalance to a filling site";
    if (u >= 92)               return "→ Halt new merchant onboarding · explore emergency rebalance";
    if (u >= 88 && hasOutside) return "→ Reclaim outside-map product · review pallet positioning";
    if (u >= 85 && hasTrend)   return "→ Restrict new inbound · identify top merchants for relocation";
    if (u >= 85)               return "→ Stop new merchant approvals · escalate to ops leadership";
    return "→ Monitor weekly · escalate if trend continues";
  };

  const renderAlert = (a) => {
    const sc = sevClass(a.severity);
    const reasonsHtml = a.reasons.map(r => `
      <div class="alert-reason ${sevClass(r.severity)}">
        ${sevIcon(r.severity)} ${r.label}
      </div>`).join('');

    const closingBadge = (a.daysToClose != null && a.daysToClose < 365)
      ? `<span style="background:#7f1d1d;color:#fca5a5;border-radius:2px;padding:1px 6px;font-size:9px;
          font-weight:700;margin-left:4px;font-family:'IBM Plex Mono',monospace;white-space:nowrap;">
          CLOSING ${a.daysToClose < 0 ? 'PAST DATE' : a.daysToClose+'d'}</span>` : '';

    return `
    <div class="alert-row ${sc}" onclick="openSiteModal('${a.site.replace(/'/g,"\\'")}')">
      <div class="alert-site">
        <span class="alert-site-name">${a.site}</span>${closingBadge}
        <span class="pill pb" style="font-size:9px;">${a.region}</span>
        <div style="font-size:10px;font-style:italic;color:#6b7280;margin-top:3px;font-family:IBM Plex Mono,monospace;">
          ${a.daysToClose != null && a.daysToClose < 365 ? '→ Consolidate inventory out — site is closing' : recommendAction(a)}
        </div>
      </div>
      <div class="alert-util">
        <div style="font-size:18px;font-weight:700;font-family:'IBM Plex Mono',monospace;color:${a.util>=90?'#dc2626':a.util>=80?'#b45309':'#0891b2'}">
          ${a.util.toFixed(1)}%
        </div>
        <div style="font-size:9px;color:#9ca3af;font-family:'IBM Plex Mono',monospace;">fill rate</div>
      </div>
      <div class="alert-reasons">${reasonsHtml}</div>
    </div>`;
  };

  panel.innerHTML = `
    <div class="alert-section">
      <div class="alert-section-hdr alert-section-space">
        🔴 Space Alerts <span class="alert-count">${space.length}</span>
        <span style="font-size:10px;font-weight:400;opacity:.7;">sites approaching or at capacity</span>
      </div>
      ${space.length ? space.map(renderAlert).join('') :
        '<div style="padding:12px 16px;color:#9ca3af;font-family:IBM Plex Mono,monospace;font-size:11px;">No space alerts</div>'}
    </div>
    <div class="alert-section" style="margin-top:12px;">
      <div class="alert-section-hdr alert-section-consol">
        🔵 Consolidation Alerts <span class="alert-count">${consol.length}</span>
        <span style="font-size:10px;font-weight:400;opacity:.7;">underutilised · dominated · rebalance ops</span>
      </div>
      ${consol.length ? consol.map(renderAlert).join('') :
        '<div style="padding:12px 16px;color:#9ca3af;font-family:IBM Plex Mono,monospace;font-size:11px;">No consolidation alerts</div>'}
    </div>
    <div style="padding:10px 16px;display:flex;justify-content:space-between;align-items:center;border-top:1px solid var(--border);margin-top:12px;">
      <span style="font-size:10px;color:#9ca3af;font-family:'IBM Plex Mono',monospace;">
        ${totalAlerts} alert(s) · computed ${new Date().toLocaleTimeString()}
      </span>
      <button onclick="sendAlertEmail()" style="background:#1a7a4a;color:#fff;border:none;padding:5px 14px;border-radius:3px;font-family:'IBM Plex Mono',monospace;font-size:11px;font-weight:600;cursor:pointer;">
        ✉ Send Email Digest
      </button>
    </div>`;
}

// ── Email Digest ──────────────────────────────────────────────────
function buildEmailHtml(alerts) {
  const { space, consol } = alerts;
  const ts = new Date().toLocaleDateString('en-US', { weekday:'long', year:'numeric', month:'long', day:'numeric' });
  const sevIcon = s => s >= 3 ? '🔴' : s >= 2 ? '🟠' : '🟡';

  const alertRows = (list) => list.map(a => `
    <tr style="border-bottom:1px solid #f0ede8;">
      <td style="padding:10px 12px;font-family:'IBM Plex Mono',monospace;font-size:12px;font-weight:600;">${a.site}</td>
      <td style="padding:10px 12px;font-family:'IBM Plex Mono',monospace;font-size:12px;color:#6b7280;">${a.region}</td>
      <td style="padding:10px 12px;font-family:'IBM Plex Mono',monospace;font-size:12px;font-weight:700;color:${a.util>=90?'#dc2626':a.util>=80?'#b45309':'#0891b2'}">${a.util.toFixed(1)}%</td>
      <td style="padding:10px 12px;font-family:'IBM Plex Mono',monospace;font-size:11px;color:#374151;">
        ${a.reasons.map(r => `${sevIcon(r.severity)} ${r.label}`).join('<br>')}
      </td>
    </tr>`).join('');

  return `<!DOCTYPE html>
<html><body style="font-family:sans-serif;background:#f9f9f7;margin:0;padding:0;">
<div style="max-width:720px;margin:24px auto;background:#fff;border-radius:6px;box-shadow:0 2px 12px rgba(0,0,0,.08);overflow:hidden;">
  <div style="background:#1a1a18;padding:20px 28px;display:flex;align-items:center;gap:12px;">
    <span style="color:#1a7a4a;font-weight:900;font-size:14px;letter-spacing:2px;font-family:'IBM Plex Mono',monospace;">FULFILLMENT NETWORK</span>
    <span style="color:#fff;font-size:14px;font-family:'IBM Plex Mono',monospace;">· CAPACITY ALERTS</span>
  </div>
  <div style="padding:20px 28px;border-bottom:1px solid #f0ede8;">
    <div style="font-size:12px;color:#9ca3af;font-family:'IBM Plex Mono',monospace;">${ts}</div>
    <div style="font-size:20px;font-weight:700;margin-top:4px;">
      ${space.length + consol.length} Active Alerts
      <span style="font-size:13px;font-weight:400;color:#6b7280;"> — ${space.length} space · ${consol.length} consolidation</span>
    </div>
  </div>

  ${space.length ? `
  <div style="padding:16px 28px 8px;">
    <div style="font-size:13px;font-weight:700;color:#dc2626;font-family:'IBM Plex Mono',monospace;margin-bottom:8px;">🔴 SPACE ALERTS (${space.length})</div>
    <table width="100%" cellspacing="0" style="border-collapse:collapse;border:1px solid #f0ede8;border-radius:4px;">
      <thead><tr style="background:#fef2f2;">
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">SITE</th>
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">REGION</th>
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">UTIL</th>
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">REASON</th>
      </tr></thead>
      <tbody>${alertRows(space)}</tbody>
    </table>
  </div>` : ''}

  ${consol.length ? `
  <div style="padding:16px 28px 8px;">
    <div style="font-size:13px;font-weight:700;color:#0891b2;font-family:'IBM Plex Mono',monospace;margin-bottom:8px;">🔵 CONSOLIDATION ALERTS (${consol.length})</div>
    <table width="100%" cellspacing="0" style="border-collapse:collapse;border:1px solid #f0ede8;border-radius:4px;">
      <thead><tr style="background:#f0f9ff;">
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">SITE</th>
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">REGION</th>
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">UTIL</th>
        <th style="padding:8px 12px;text-align:left;font-size:10px;font-family:'IBM Plex Mono',monospace;color:#9ca3af;font-weight:600;">REASON</th>
      </tr></thead>
      <tbody>${alertRows(consol)}</tbody>
    </table>
  </div>` : ''}

  <div style="padding:16px 28px;background:#f9f9f7;font-size:10px;color:#9ca3af;font-family:'IBM Plex Mono',monospace;">
    Capacity Intelligence Dashboard · Auto-generated alert digest · Do not reply
  </div>
</div></body></html>`;
}

async function sendAlertEmail() {
  const alerts = window._lastAlerts;
  if (!alerts) { alert('No alert data — refresh first.'); return; }

  const btn = document.querySelector('[onclick="sendAlertEmail()"]');
  const origText = btn ? btn.textContent : '';
  if (btn) { btn.textContent = '⏳ Sending…'; btn.disabled = true; }

  const totalCount = alerts.space.length + alerts.consol.length;
  const subject = `Capacity Alerts — ${totalCount} active · ${new Date().toLocaleDateString('en-US', { weekday:'short', month:'short', day:'numeric' })}`;
  const html_body = buildEmailHtml(alerts);

  try {
    const res  = await fetch('/api/send-alert-email', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ subject, html_body }),
    });
    const data = await res.json();

    if (res.ok) {
      const recipients = (data.sent || []).join(', ');
      showEmailToast(`✅ Email sent to ${recipients}`, 'success');
    } else {
      const errs = (data.errors || []).map(e => e.recipient).join(', ');
      showEmailToast(`❌ Failed: ${errs}`, 'error');
    }
  } catch (err) {
    showEmailToast(`❌ Network error: ${err.message}`, 'error');
  } finally {
    if (btn) { btn.textContent = origText; btn.disabled = false; }
  }
}

function showEmailToast(msg, type) {
  let toast = document.getElementById('emailToast');
  if (!toast) {
    toast = document.createElement('div');
    toast.id = 'emailToast';
    toast.style.cssText = `
      position:fixed; bottom:24px; right:24px; z-index:9999;
      padding:10px 18px; border-radius:5px; font-family:'IBM Plex Mono',monospace;
      font-size:12px; font-weight:600; box-shadow:0 4px 16px rgba(0,0,0,.15);
      transition:opacity .3s; pointer-events:none;
    `;
    document.body.appendChild(toast);
  }
  toast.textContent = msg;
  toast.style.background = type === 'success' ? '#1a7a4a' : '#dc2626';
  toast.style.color = '#fff';
  toast.style.opacity = '1';
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { toast.style.opacity = '0'; }, 4000);
}