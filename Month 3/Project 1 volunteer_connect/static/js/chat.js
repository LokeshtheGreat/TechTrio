/* VolunteerConnect | Stage A7.3 Event & Shift Chat Incremental Cursor Poller */
document.addEventListener('DOMContentLoaded', function () {
  const shell = document.getElementById('chat-room-shell');
  if (!shell) return;

  const messagesUrl = shell.getAttribute('data-messages-url');
  const sendUrl = shell.getAttribute('data-send-url');
  const cursorUrl = shell.getAttribute('data-cursor-url');
  const pollIntervalMs = Number(shell.getAttribute('data-poll-interval') || '4000');

  const container = document.getElementById('chat-messages-container');
  const composerForm = document.getElementById('chat-composer-form');
  const inputEl = document.getElementById('chat-message-input');
  const sendBtn = document.getElementById('chat-send-btn');
  const charCountEl = document.getElementById('chat-char-count');
  const closedBanner = document.getElementById('chat-closed-banner');
  const errorBanner = document.getElementById('chat-error-banner');
  const errorText = errorBanner ? errorBanner.querySelector('[data-chat-error-text]') : null;
  const stateBadge = shell.querySelector('[data-chat-state-badge]');
  const livePill = document.getElementById('live-status-pill');
  const liveStatusText = livePill ? livePill.querySelector('[data-live-status-text]') : null;

  let latestId = Number(shell.getAttribute('data-latest-id') || '0');
  let lastSentCursorId = Number(shell.getAttribute('data-cursor-id') || '0');
  let isOpen = shell.getAttribute('data-is-open') === 'true';
  let pollTimer = null;
  let pollAbortController = null;
  let isPolling = false;
  let isSending = false;
  let wasDisconnected = false;
  let stopPolling = false;

  function getCsrfToken() {
    const tokenInput = composerForm ? composerForm.querySelector('input[name="csrfmiddlewaretoken"]') : null;
    if (tokenInput && tokenInput.value) return tokenInput.value;
    const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : '';
  }

  function formatLocalClock(date) {
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function setLiveState(state, message) {
    if (!livePill || !liveStatusText) return;
    livePill.classList.remove('is-connected', 'is-updating', 'is-stale', 'is-reconnected');
    livePill.classList.add(state);
    liveStatusText.textContent = message;
  }

  function showError(msg) {
    if (!errorBanner || !errorText) return;
    errorText.textContent = msg;
    errorBanner.hidden = false;
    errorBanner.style.display = 'flex';
  }

  function clearError() {
    if (!errorBanner) return;
    errorBanner.hidden = true;
    errorBanner.style.display = 'none';
  }

  function scrollToBottom() {
    if (!container) return;
    container.scrollTop = container.scrollHeight;
  }

  function setRoomClosed() {
    isOpen = false;
    shell.setAttribute('data-is-open', 'false');
    if (closedBanner) {
      closedBanner.hidden = false;
      closedBanner.style.display = 'flex';
    }
    if (composerForm) {
      composerForm.hidden = true;
      composerForm.style.display = 'none';
    }
    if (stateBadge) {
      stateBadge.textContent = 'Read-Only';
      stateBadge.classList.remove('badge-published');
      stateBadge.classList.add('badge-cancelled');
    }
  }

  function renderMessageNode(msg) {
    const article = document.createElement('article');
    article.className = 'chat-message ' + (msg.is_self ? 'is-self' : 'is-other');
    article.setAttribute('data-message-id', String(msg.id));

    const meta = document.createElement('div');
    meta.className = 'chat-message-meta';

    const sender = document.createElement('strong');
    sender.className = 'chat-message-sender';
    // The backend sends a privacy-safe attribution string: the active sender's display
    // name, or 'Deleted User (<Role>)' once the account is anonymized. Assigned through
    // textContent so neither the name nor the message body can inject markup.
    sender.textContent = msg.sender_name
      || (msg.sender_role_label ? 'Deleted User (' + msg.sender_role_label + ')' : 'Deleted User');

    const roleBadge = document.createElement('span');
    roleBadge.className = 'badge badge-secondary';
    roleBadge.textContent = msg.sender_role_label || msg.sender_role || '';

    const time = document.createElement('time');
    time.className = 'chat-message-time';
    time.setAttribute('datetime', msg.created_at || '');
    // ``created_at_display`` is pre-formatted in IST by the backend, so the
    // browser never re-interprets the instant and the suffix follows the value.
    time.textContent = msg.created_at_display ? msg.created_at_display + ' IST' : '';

    meta.appendChild(sender);
    meta.appendChild(roleBadge);
    meta.appendChild(time);

    const body = document.createElement('div');
    body.className = 'chat-message-body';
    body.textContent = msg.body || '';

    article.appendChild(meta);
    article.appendChild(body);
    return article;
  }

  function appendMessages(messages) {
    if (!container || !Array.isArray(messages) || messages.length === 0) return;
    const emptyState = document.getElementById('chat-empty-state');
    if (emptyState) emptyState.remove();

    let added = false;
    messages.forEach(function (msg) {
      if (!msg || typeof msg.id !== 'number') return;
      if (container.querySelector('[data-message-id="' + msg.id + '"]')) {
        if (msg.id > latestId) latestId = msg.id;
        return;
      }
      container.appendChild(renderMessageNode(msg));
      if (msg.id > latestId) latestId = msg.id;
      added = true;
    });
    if (added) {
      scrollToBottom();
    }
  }

  async function maybeAdvanceReadCursor() {
    if (!cursorUrl || latestId <= 0 || latestId <= lastSentCursorId || document.hidden) return;
    const targetId = latestId;
    try {
      const resp = await fetch(cursorUrl, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCsrfToken(),
          'X-Requested-With': 'XMLHttpRequest',
        },
        credentials: 'same-origin',
        body: JSON.stringify({ message_id: targetId }),
      });
      if (resp.ok) {
        const data = await resp.json();
        if (typeof data.last_read_message_id === 'number' && data.last_read_message_id > lastSentCursorId) {
          lastSentCursorId = data.last_read_message_id;
        }
      }
    } catch (err) {
      // Non-fatal cursor sync retry on next new message
    }
  }

  async function pollMessages() {
    if (!messagesUrl || isPolling || stopPolling || document.hidden) return;
    isPolling = true;
    const controller = new AbortController();
    pollAbortController = controller;
    setLiveState('is-updating', 'Updating...');

    try {
      const separator = messagesUrl.indexOf('?') === -1 ? '?' : '&';
      const resp = await fetch(messagesUrl + separator + 'after_id=' + encodeURIComponent(String(latestId)), {
        method: 'GET',
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller.signal,
      });

      if (resp.status === 401 || resp.status === 403) {
        stopPolling = true;
        showError('Your chat access was revoked or your session expired.');
        if (composerForm) {
          composerForm.hidden = true;
          composerForm.style.display = 'none';
        }
        setLiveState('is-stale', 'Session expired or access denied');
        return;
      }
      if (!resp.ok) {
        throw new Error('HTTP ' + resp.status);
      }

      const data = await resp.json();
      if (data.is_open === false && isOpen) {
        setRoomClosed();
      }
      if (Array.isArray(data.messages) && data.messages.length > 0) {
        appendMessages(data.messages);
        await maybeAdvanceReadCursor();
      }

      const stamp = formatLocalClock(new Date());
      if (wasDisconnected) {
        wasDisconnected = false;
        setLiveState('is-reconnected', 'Reconnected · Updated ' + stamp);
      } else {
        setLiveState('is-connected', 'Live · Updated ' + stamp);
      }
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      wasDisconnected = true;
      setLiveState('is-stale', 'Disconnected · Retrying...');
    } finally {
      if (pollAbortController === controller) {
        pollAbortController = null;
      }
      isPolling = false;
    }
  }

  function scheduleNextPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (stopPolling || document.hidden || !messagesUrl) return;
    pollTimer = window.setTimeout(async function () {
      await pollMessages();
      scheduleNextPoll();
    }, pollIntervalMs);
  }

  async function submitMessage() {
    if (!composerForm || !inputEl || !sendUrl || isSending || !isOpen) return;
    const trimmed = inputEl.value.trim();
    if (!trimmed) {
      showError('Message body cannot be empty.');
      return;
    }
    if (trimmed.length > 2000) {
      showError('Message body cannot exceed 2,000 characters.');
      return;
    }

    clearError();
    isSending = true;
    if (sendBtn) sendBtn.disabled = true;

    try {
      const resp = await fetch(sendUrl, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCsrfToken(),
          'X-Requested-With': 'XMLHttpRequest',
        },
        credentials: 'same-origin',
        body: JSON.stringify({ body: trimmed }),
      });

      const data = await resp.json().catch(function () { return {}; });
      if (resp.status === 401 || resp.status === 403) {
        stopPolling = true;
        showError(data.error || 'You do not have permission to post in this room.');
        setLiveState('is-stale', 'Access denied');
        return;
      }
      if (!resp.ok) {
        showError(data.error || 'Unable to send message.');
        if (data.error && data.error.toLowerCase().indexOf('closed') !== -1) {
          setRoomClosed();
        }
        return;
      }

      if (data.message) {
        appendMessages([data.message]);
        await maybeAdvanceReadCursor();
      }
      inputEl.value = '';
      if (charCountEl) charCountEl.textContent = '0 / 2000';
      inputEl.focus();
    } catch (err) {
      showError('Network error while sending message. Please retry.');
    } finally {
      isSending = false;
      if (sendBtn && isOpen) sendBtn.disabled = false;
    }
  }

  if (composerForm && inputEl) {
    inputEl.addEventListener('input', function () {
      if (charCountEl) {
        charCountEl.textContent = inputEl.value.length + ' / 2000';
      }
      clearError();
    });

    inputEl.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        submitMessage();
      }
    });

    composerForm.addEventListener('submit', function (event) {
      event.preventDefault();
      submitMessage();
    });
  }

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) {
      if (pollTimer) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
      if (pollAbortController) {
        pollAbortController.abort();
      }
    } else if (!stopPolling) {
      pollMessages().then(scheduleNextPoll);
    }
  });

  window.addEventListener('pagehide', function () {
    stopPolling = true;
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (pollAbortController) {
      pollAbortController.abort();
    }
  });

  scrollToBottom();
  maybeAdvanceReadCursor();
  if (!document.hidden) {
    scheduleNextPoll();
  }
});
