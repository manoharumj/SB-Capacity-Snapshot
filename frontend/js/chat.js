/**
 * chat.js — Claude-powered capacity intelligence chat agent
 * Grounded in live dashboard data via POST /api/chat (streaming).
 */

(function () {
  'use strict';

  // ── State ──────────────────────────────────────────────────────────────────
  let _open      = false;
  let _messages  = [];   // [{role, content}]
  let _streaming = false;

  // ── DOM helpers ────────────────────────────────────────────────────────────
  function $(id) { return document.getElementById(id); }

  // ── Panel toggle ───────────────────────────────────────────────────────────
  window.toggleChat = function () {
    _open = !_open;
    const panel = $('chatPanel');
    const fab   = $('chatFab');
    if (!panel) return;
    panel.style.display = _open ? 'flex' : 'none';
    if (fab) fab.style.display = _open ? 'none' : 'flex';
    if (_open) {
      $('chatInput').focus();
      _scrollToBottom();
    }
  };

  window.closeChat = function () {
    _open = false;
    const panel = $('chatPanel');
    const fab   = $('chatFab');
    if (panel) panel.style.display = 'none';
    if (fab)   fab.style.display   = 'flex';
  };

  // ── Send message ───────────────────────────────────────────────────────────
  window.chatSend = function () {
    if (_streaming) return;
    const input = $('chatInput');
    const text  = (input.value || '').trim();
    if (!text) return;
    input.value = '';
    _autoResize(input);

    _messages.push({ role: 'user', content: text });
    _renderMessages();
    _streamAssistant();
  };

  window.chatKeydown = function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      chatSend();
    }
  };

  window.chatClear = function () {
    _messages = [];
    _renderMessages();
    $('chatInput').focus();
  };

  // ── Streaming response ────────────────────────────────────────────────────
  async function _streamAssistant() {
    _streaming = true;
    _setSendEnabled(false);

    // Add placeholder for assistant reply
    _messages.push({ role: 'assistant', content: '' });
    _renderMessages();

    const idx = _messages.length - 1;

    try {
      const resp = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: _messages.slice(0, -1) }),  // send without empty placeholder
      });

      if (!resp.ok) {
        const err = await resp.text();
        _messages[idx].content = `[Error ${resp.status}: ${err}]`;
        _renderMessages();
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        const chunk = decoder.decode(value, { stream: true });
        _messages[idx].content += chunk;
        // Update last message div in-place (avoid full re-render during stream)
        const body = $('chatBody');
        if (body) {
          const divs = body.querySelectorAll('.chat-msg-ai, .chat-msg-user');
          const last = divs[divs.length - 1];
          if (last && last.classList.contains('chat-msg-ai')) {
            last.innerHTML = '<span class="chat-label">AI</span>' + _renderMarkdown(_messages[idx].content);
          }
        }
        _scrollToBottom();
      }

    } catch (err) {
      _messages[idx].content = `[Network error: ${err.message}]`;
      _renderMessages();
    } finally {
      _streaming = false;
      _setSendEnabled(true);
      // Focus input after response lands
      const input = $('chatInput');
      if (input && _open) input.focus();
    }
  }

  // ── Render ─────────────────────────────────────────────────────────────────
  function _renderMessages(scrollOnly) {
    const body = $('chatBody');
    if (!body) return;

    // Toggle empty placeholder visibility
    const empty = $('chatEmpty');
    if (empty) empty.style.display = _messages.length ? 'none' : '';

    if (!scrollOnly) {
      // Remove old message nodes (keep #chatEmpty in place)
      Array.from(body.children).forEach(el => {
        if (el.id !== 'chatEmpty') el.remove();
      });
      // Append message nodes
      _messages.forEach((m, i) => {
        const isUser  = m.role === 'user';
        const cls     = isUser ? 'chat-msg-user' : 'chat-msg-ai';
        const label   = isUser ? 'YOU' : 'AI';
        const html    = isUser ? _escapeHtml(m.content).replace(/\n/g, '<br>') : _renderMarkdown(m.content);
        const spinner = (!isUser && i === _messages.length - 1 && _streaming && !m.content)
          ? '<span class="chat-spinner"></span>' : '';
        const div = document.createElement('div');
        div.className = cls;
        div.innerHTML = `<span class="chat-label">${label}</span>${spinner}${html}`;
        body.appendChild(div);
      });
    }

    _scrollToBottom();
  }

  function _scrollToBottom() {
    const body = $('chatBody');
    if (body) body.scrollTop = body.scrollHeight;
  }

  function _escapeHtml(s) {
    return (s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function _renderMarkdown(s) {
    // Escape HTML first, then apply lightweight formatting
    let h = _escapeHtml(s);
    // Bold: **text**
    h = h.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    // Bullet lines starting with • or - or *
    h = h.replace(/^([•\-\*]) (.+)$/gm, '<span class="chat-bullet">$1</span> $2');
    // Line breaks
    h = h.replace(/\n/g, '<br>');
    return h;
  }

  function _setSendEnabled(enabled) {
    const btn = $('chatSendBtn');
    if (btn) {
      btn.disabled = !enabled;
      btn.style.opacity = enabled ? '1' : '0.4';
    }
  }

  function _autoResize(el) {
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 120) + 'px';
  }

  // ── Suggested prompts ──────────────────────────────────────────────────────
  window.chatPrompt = function (text) {
    const input = $('chatInput');
    if (input) {
      input.value = text;
      _autoResize(input);
      input.focus();
    }
  };

  // ── Init ───────────────────────────────────────────────────────────────────
  document.addEventListener('DOMContentLoaded', function () {
    const input = $('chatInput');
    if (input) {
      input.addEventListener('input', function () { _autoResize(this); });
    }
  });

})();
