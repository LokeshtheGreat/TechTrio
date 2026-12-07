/* VolunteerConnect | Responsive Sidebar, Alerts, Confirmations, bfcache Guard, Auto-Filter & 5s Live Polling */
document.documentElement.classList.add('js-enabled');

window.addEventListener('pageshow', function (event) {
  if (!event.persisted) return;

  const body = document.body;
  if (!body || body.getAttribute('data-auth-protected') !== 'true') {
    return;
  }

  const reloadKey = 'vc_bfcache_reload_' + window.location.pathname;
  const now = Date.now();
  try {
    const lastReload = Number(window.sessionStorage.getItem(reloadKey) || '0');
    if (now - lastReload < 5000) {
      return;
    }
    window.sessionStorage.setItem(reloadKey, String(now));
  } catch (err) {
    // Proceed with fresh server navigation if sessionStorage is unavailable
  }
  window.location.replace(window.location.href);
});

/* ── Theme Switching (persisted, no pre-paint flash) ─────────────────── */
(function () {
  var THEME_STORAGE_KEY = 'vc-theme';

  function readTheme() {
    try {
      return window.localStorage.getItem(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light';
    } catch (err) {
      return 'light';
    }
  }

  function syncThemeControls(theme) {
    var isDark = theme === 'dark';
    document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
      btn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
      btn.setAttribute('aria-label', isDark ? 'Switch to light theme' : 'Switch to dark theme');
      btn.setAttribute('title', isDark ? 'Switch to light theme' : 'Switch to dark theme');
      var label = btn.querySelector('[data-theme-toggle-label]');
      if (label) label.textContent = isDark ? 'Light' : 'Dark';
    });
  }

  function applyTheme(theme) {
    var next = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', next);
    syncThemeControls(next);
  }

  function persistTheme(theme) {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch (err) {
      // Theme still applies for this page view when storage is unavailable.
    }
  }

  window.vcApplyTheme = applyTheme;

  document.addEventListener('DOMContentLoaded', function () {
    applyTheme(document.documentElement.getAttribute('data-theme') || readTheme());
    document.querySelectorAll('[data-theme-toggle]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        persistTheme(next);
        applyTheme(next);
      });
    });
  });

  window.addEventListener('storage', function (event) {
    if (event.key === THEME_STORAGE_KEY) {
      applyTheme(event.newValue === 'dark' ? 'dark' : 'light');
    }
  });
})();

/* ── Password visibility toggles ────────────────────────────────────── */
const PASSWORD_EYE_ICON = '<svg data-password-icon="eye" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle></svg>';
const PASSWORD_EYE_OFF_ICON = '<svg data-password-icon="eye-off" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"></path><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"></path><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"></path><path d="m2 2 20 20"></path></svg>';

function initPasswordToggles(root) {
  // Pages that already provide their own checkbox control keep that control only.
  if (document.querySelector('[data-password-visibility-toggle]')) return;
  const scope = root && root.querySelectorAll ? root : document;
  scope.querySelectorAll('input[type="password"]').forEach(function (input) {
    if (input.dataset.passwordToggleBound === 'true') return;
    if (input.closest('[data-password-no-toggle]')) return;
    if (!input.parentNode) return;
    input.dataset.passwordToggleBound = 'true';

    const wrapper = document.createElement('div');
    wrapper.className = 'password-field';
    input.parentNode.insertBefore(wrapper, input);
    wrapper.appendChild(input);

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'password-toggle';
    btn.setAttribute('aria-label', 'Show password');
    btn.setAttribute('title', 'Show password');
    btn.setAttribute('aria-pressed', 'false');
    btn.innerHTML = PASSWORD_EYE_ICON + PASSWORD_EYE_OFF_ICON;
    btn.addEventListener('click', function (event) {
      event.preventDefault();
      const reveal = input.type === 'password';
      input.type = reveal ? 'text' : 'password';
      btn.setAttribute('aria-pressed', reveal ? 'true' : 'false');
      btn.setAttribute('aria-label', reveal ? 'Hide password' : 'Show password');
      btn.setAttribute('title', reveal ? 'Hide password' : 'Show password');
      wrapper.classList.toggle('is-revealed', reveal);
    });
    wrapper.appendChild(btn);
  });
}

window.vcInitPasswordToggles = initPasswordToggles;

/* Initialize password toggles on DOM load */
document.addEventListener('DOMContentLoaded', function () {
  initPasswordToggles(document);

  /* ── Sidebar open/close (hamburger, close button, backdrop) ── */
  const sidebar = document.getElementById('app-sidebar');
  const openBtn = document.getElementById('mobile-menu-btn');
  const closeBtn = document.getElementById('sidebar-close-btn');
  const backdrop = document.getElementById('sidebar-backdrop');

  function openSidebar() {
    if (!sidebar) return;
    sidebar.classList.add('is-open');
    if (backdrop) backdrop.classList.add('is-visible');
  }

  function closeSidebar() {
    if (!sidebar) return;
    sidebar.classList.remove('is-open');
    if (backdrop) backdrop.classList.remove('is-visible');
  }

  if (openBtn) openBtn.addEventListener('click', openSidebar);
  if (closeBtn) closeBtn.addEventListener('click', closeSidebar);
  if (backdrop) backdrop.addEventListener('click', closeSidebar);

  /* ── Dismiss alerts ────────────────────────────────────── */
  document.querySelectorAll('[data-dismiss-alert]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      const alert = btn.closest('.alert');
      if (alert) alert.remove();
    });
  });

  /* ── Bind confirm forms ────────────────────────────────────── */
  function bindConfirmForms(root) {
    (root || document).querySelectorAll('form[data-confirm]').forEach(function (form) {
      if (form.dataset.confirmBound === 'true') return;
      form.dataset.confirmBound = 'true';
      form.addEventListener('submit', function (event) {
        const msg = form.getAttribute('data-confirm');
        if (msg && !window.confirm(msg)) {
          event.preventDefault();
        }
      });
    });
  }
  bindConfirmForms(document);

  /* ── Single-submit form protection ────────────────────────────────────── */
  document.querySelectorAll('form[data-single-submit-form]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
      if (form.dataset.submitted === 'true') {
        event.preventDefault();
        return;
      }
      form.dataset.submitted = 'true';
      const btn = form.querySelector('[data-submit-btn]');
      if (btn) {
        if (!btn.dataset.originalLabel) {
          btn.dataset.originalLabel = btn.textContent;
        }
        btn.disabled = true;
        btn.textContent = btn.getAttribute('data-submitting-label') || 'Processing Reset...';
      }
    });
  });

  /* A page restored from the back/forward cache keeps the disabled button and the
     submitted flag, which would leave the form permanently stuck. Re-enable it so
     a failed or abandoned submission can be retried. */
  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    document.querySelectorAll('form[data-single-submit-form]').forEach(function (form) {
      form.dataset.submitted = 'false';
      const btn = form.querySelector('[data-submit-btn]');
      if (!btn) return;
      btn.disabled = false;
      if (btn.dataset.originalLabel) {
        btn.textContent = btn.dataset.originalLabel;
      }
    });
  });

  /* Automatic Filtering & 5-Second AJAX Live Polling */
  const filterForm = document.querySelector('[data-live-filter-form]');
  const resultsContainer = document.getElementById('live-results-container');
  const livePill = document.getElementById('live-status-pill');
  const liveStatusText = livePill ? livePill.querySelector('[data-live-status-text]') : null;

  function formatTime(date) {
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function setLiveState(state, message) {
    if (!livePill || !liveStatusText) return;
    livePill.classList.remove('is-connected', 'is-updating', 'is-stale', 'is-reconnected');
    livePill.classList.add(state);
    liveStatusText.textContent = message;
  }

  if (resultsContainer) {
    const pollBaseUrl = resultsContainer.getAttribute('data-live-poll-url');
    const pollIntervalMs = Number(resultsContainer.getAttribute('data-poll-interval') || '5000');
    let lastAppliedQuery = '';
    let lastRenderedHtml = resultsContainer.innerHTML;
    let debounceTimer = null;
    let pollTimer = null;
    let filterAbortController = null;
    let pollAbortController = null;
    let isPolling = false;
    let wasDisconnected = false;
    let stopPolling = false;

    function buildQueryStringFromForm() {
      if (!filterForm) return '';
      const params = new URLSearchParams();
      new FormData(filterForm).forEach(function (value, key) {
        const trimmed = String(value).trim();
        if (trimmed && key !== 'page') {
          params.append(key, trimmed);
        }
      });
      return params.toString();
    }

    function syncResetVisibility(qs) {
      if (!filterForm) return;
      const resetBtn = filterForm.querySelector('[data-filter-reset]');
      if (resetBtn) {
        resetBtn.style.display = qs ? 'inline-flex' : 'none';
      }
    }

    function applyUrlQueryToForm() {
      if (!filterForm) return;
      const params = new URLSearchParams(window.location.search);
      filterForm.querySelectorAll('input[name], select[name]').forEach(function (field) {
        if (field.name === 'page') return;
        if (field.type === 'checkbox') {
          field.checked = params.has(field.name);
        } else {
          field.value = params.get(field.name) || '';
        }
      });
    }

    function buildEndpointUrl(baseUrl, queryString) {
      if (!queryString) return baseUrl;
      const separator = baseUrl.indexOf('?') === -1 ? '?' : '&';
      return baseUrl + separator + queryString;
    }

    function isUserInteractingInsideResults() {
      const active = document.activeElement;
      if (!active || !resultsContainer.contains(active)) return false;
      return ['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON', 'A'].indexOf(active.tagName) !== -1;
    }

    async function fetchAndUpdate(options) {
      const opts = options || {};
      const isUserFilter = Boolean(opts.isUserFilter);
      const queryString = filterForm ? buildQueryStringFromForm() : '';
      const endpoint = filterForm
        ? (filterForm.getAttribute('data-live-endpoint') || pollBaseUrl)
        : pollBaseUrl;
      if (!endpoint) return;

      if (isUserFilter && !opts.force && queryString === lastAppliedQuery) {
        return;
      }

      if (isUserFilter && filterAbortController) {
        filterAbortController.abort();
      }
      if (!isUserFilter && isPolling) {
        return;
      }

      const controller = new AbortController();
      if (isUserFilter) {
        filterAbortController = controller;
      } else {
        pollAbortController = controller;
        isPolling = true;
      }

      setLiveState('is-updating', isUserFilter ? 'Filtering...' : 'Updating...');

      try {
        const requestHeaders = { 'X-Requested-With': 'XMLHttpRequest' };
        if (isUserFilter) {
          requestHeaders['X-VC-Interaction'] = '1';
        }
        const response = await fetch(buildEndpointUrl(endpoint, queryString), {
          method: 'GET',
          headers: requestHeaders,
          credentials: 'same-origin',
          cache: 'no-store',
          signal: controller.signal,
        });

        if (response.status === 401 || response.status === 403) {
          stopPolling = true;
          setLiveState('is-stale', 'Session expired or access denied');
          return;
        }

        if (!response.ok) {
          throw new Error('HTTP ' + response.status);
        }

        const data = await response.json();
        lastAppliedQuery = queryString;
        syncResetVisibility(queryString);

        if (typeof data.unread_count === 'number') {
          updateGlobalNotificationBadges(data.unread_count);
        }

        if (typeof data.html === 'string' && data.html !== lastRenderedHtml) {
          if (isUserFilter || !isUserInteractingInsideResults()) {
            resultsContainer.innerHTML = data.html;
            lastRenderedHtml = data.html;
            bindConfirmForms(resultsContainer);
            initPasswordToggles(resultsContainer);
          }
        }

        const stamp = formatTime(new Date());
        if (wasDisconnected) {
          wasDisconnected = false;
          setLiveState('is-reconnected', 'Reconnected \u00b7 Updated ' + stamp);
        } else {
          setLiveState('is-connected', 'Live \u00b7 Updated ' + stamp);
        }
      } catch (err) {
        if (err && err.name === 'AbortError') {
          return;
        }
        wasDisconnected = true;
        setLiveState('is-stale', 'Disconnected \u00b7 Retrying...');
      } finally {
        if (isUserFilter && filterAbortController === controller) {
          filterAbortController = null;
        }
        if (!isUserFilter && pollAbortController === controller) {
          pollAbortController = null;
          isPolling = false;
        }
      }
    }

    function scheduleNextPoll() {
      if (pollTimer) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
      if (stopPolling || document.hidden || !pollBaseUrl) return;
      pollTimer = window.setTimeout(async function () {
        await fetchAndUpdate({ isUserFilter: false, force: true });
        scheduleNextPoll();
      }, pollIntervalMs);
    }

    function applyFilterAndPushUrl(force) {
      const qs = buildQueryStringFromForm();
      if (!force && qs === lastAppliedQuery) return;
      const targetUrl = qs ? window.location.pathname + '?' + qs : window.location.pathname;
      if (window.location.pathname + window.location.search !== targetUrl) {
        window.history.pushState(null, '', targetUrl);
      }
      fetchAndUpdate({ isUserFilter: true, force: Boolean(force) }).then(function () {
        scheduleNextPoll();
      });
    }

    if (filterForm) {
      lastAppliedQuery = buildQueryStringFromForm();
      syncResetVisibility(lastAppliedQuery);

      filterForm.querySelectorAll('select, input[type="date"], input[type="checkbox"]').forEach(function (el) {
        el.addEventListener('change', function () {
          if (debounceTimer) clearTimeout(debounceTimer);
          applyFilterAndPushUrl(false);
        });
      });

      filterForm.querySelectorAll('input[type="text"], input[type="search"]').forEach(function (inputEl) {
        inputEl.addEventListener('input', function () {
          if (debounceTimer) clearTimeout(debounceTimer);
          debounceTimer = window.setTimeout(function () {
            applyFilterAndPushUrl(false);
          }, 400);
        });
      });

      filterForm.addEventListener('submit', function (event) {
        event.preventDefault();
        if (debounceTimer) clearTimeout(debounceTimer);
        applyFilterAndPushUrl(true);
      });const resetBtn = filterForm.querySelector('[data-filter-reset]');
      if (resetBtn) {
        resetBtn.addEventListener('click', function (event) {
          event.preventDefault();
          if (debounceTimer) clearTimeout(debounceTimer);
          filterForm.querySelectorAll('input[name], select[name]').forEach(function (field) {
            if (field.type === 'checkbox') {
              field.checked = false;
            } else {
              field.value = '';
            }
          });
          applyFilterAndPushUrl(true);
        });
      }

      window.addEventListener('popstate', function () {
        if (debounceTimer) clearTimeout(debounceTimer);
        applyUrlQueryToForm();
        fetchAndUpdate({ isUserFilter: true, force: true }).then(function () {
          scheduleNextPoll();
        });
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
        fetchAndUpdate({ isUserFilter: false, force: true }).then(function () {
          scheduleNextPoll();
        });
      }
    });

    setLiveState('is-connected', 'Live \u00b7 Updated ' + formatTime(new Date()));
    scheduleNextPoll();
  }

  /* Global Header/Sidebar Unread Notification Badge Poller */
  const globalNotifTrigger = document.querySelector('[data-global-notif-poll-url]');
  const globalPollUrl = globalNotifTrigger ? globalNotifTrigger.getAttribute('data-global-notif-poll-url') : null;
  const pagePollUrl = resultsContainer ? (resultsContainer.getAttribute('data-live-poll-url') || '') : '';
  const alreadyPollingNotifications = Boolean(globalPollUrl && pagePollUrl.indexOf(globalPollUrl) === 0);

  if (globalPollUrl && !alreadyPollingNotifications) {
    let globalPollTimer = null;
    let globalAbortController = null;
    let isGlobalPolling = false;
    let stopGlobalPolling = false;
    const globalIntervalMs = 10000;

    async function pollGlobalNotifications() {
      if (stopGlobalPolling || document.hidden || isGlobalPolling) return;
      isGlobalPolling = true;
      globalAbortController = new AbortController();
      try {
        const response = await fetch(globalPollUrl, {
          method: 'GET',
          headers: { 'X-Requested-With': 'XMLHttpRequest' },
          credentials: 'same-origin',
          cache: 'no-store',
          signal: globalAbortController.signal,
        });
        if (response.status === 401 || response.status === 403) {
          stopGlobalPolling = true;
          return;
        }
        if (!response.ok) return;
        const data = await response.json();
        if (typeof data.unread_count === 'number') {
          updateGlobalNotificationBadges(data.unread_count);
        }
      } catch (err) {
        if (err && err.name === 'AbortError') return;
      } finally {
        isGlobalPolling = false;
        globalAbortController = null;
      }
    }

    function scheduleNextGlobalPoll() {
      if (globalPollTimer) {
        clearTimeout(globalPollTimer);
        globalPollTimer = null;
      }
      if (stopGlobalPolling || document.hidden) return;
      globalPollTimer = window.setTimeout(async function () {
        await pollGlobalNotifications();
        scheduleNextGlobalPoll();
      }, globalIntervalMs);
    }

    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        if (globalPollTimer) {
          clearTimeout(globalPollTimer);
          globalPollTimer = null;
        }
        if (globalAbortController) {
          globalAbortController.abort();
        }
      } else if (!stopGlobalPolling) {
        pollGlobalNotifications().then(function () {
          scheduleNextGlobalPoll();
        });
      }
    });

    scheduleNextGlobalPoll();
  }
});

document.querySelectorAll('[data-turnstile-retry]').forEach(function (btn) {
  btn.addEventListener('click', function () {
    var wrap = btn.closest('[data-turnstile-container]');
    var widget = wrap ? wrap.querySelector('.cf-turnstile') : null;
    window.vcTurnstileSetFeedback('Refreshing security check...', false, false);
    if (window.turnstile && typeof window.turnstile.reset === 'function') {
      try {
        if (widget) {
          window.turnstile.reset(widget);
        } else {
          window.turnstile.reset();
        }
        window.vcTurnstileSetFeedback('', false, false);
        return;
      } catch (err) {
        // Fall through to helpful user prompt if widget reset fails.
      }
    }
    window.vcTurnstileSetFeedback('Verification widget could not be reset automatically. Please reload the page and try again.', true, true);
  });
});

/* ── Cloudflare Turnstile Global Callbacks ─────────────────────────────── */
window.vcTurnstileSetFeedback = function (message, isError, showRetry) {
  var wraps = document.querySelectorAll('[data-turnstile-container]');
  wraps.forEach(function (wrap) {
    var feedback = wrap.querySelector('[data-turnstile-feedback]');
    var status = wrap.querySelector('[data-turnstile-status]');
    var retryBtn = wrap.querySelector('[data-turnstile-retry]');
    if (!feedback || !status) return;
    if (!message) {
      feedback.hidden = true;
      status.textContent = '';
      status.classList.remove('is-error');
    } else {
      feedback.hidden = false;
      status.textContent = message;
      status.classList.toggle('is-error', Boolean(isError));
    }
    if (retryBtn) {
      retryBtn.hidden = !showRetry;
    }
  });
};

window.vcTurnstileOnSuccess = function () {
  window.vcTurnstileSetFeedback('', false, false);
};

window.vcTurnstileOnExpired = function () {
  window.vcTurnstileSetFeedback('Verification check expired. Please retry the security check before submitting.', true, true);
};

window.vcTurnstileOnError = function () {
  window.vcTurnstileSetFeedback('Security check could not load or verify. Please retry below.', true, true);
};

function updateGlobalNotificationBadges(count) {
  if (typeof count !== 'number') return;
  document.querySelectorAll('[data-global-notif-badge]').forEach(function (badge) {
    badge.textContent = String(count);
    if (count > 0) {
      badge.hidden = false;
      badge.style.display = 'inline-flex';
    } else {
      badge.hidden = true;
      badge.style.display = 'none';
    }
  });
  const centreCountEl = document.querySelector('[data-centre-unread-count]');
  if (centreCountEl) {
    centreCountEl.textContent = String(count);
  }
  const markAllBtn = document.querySelector('[data-mark-all-btn]');
  if (markAllBtn) {
    markAllBtn.disabled = count <= 0;
  }
}