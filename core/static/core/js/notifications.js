(function () {
  'use strict';

  const menus = document.querySelectorAll('[data-notification-menu]');
  const POLL_INTERVAL = 15000;
  const RETRY_INTERVAL = 30000;

  function csrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : '';
  }

  function request(url, options) {
    const config = Object.assign({
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    }, options || {});
    config.headers = Object.assign({}, config.headers || {});
    if (config.method && config.method !== 'GET') {
      config.headers['X-CSRFToken'] = csrfToken();
    }
    return fetch(url, config).then(function (response) {
      if (!response.ok) {
        throw new Error('Notification request failed');
      }
      return response.json();
    });
  }

  function formatTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return date.toLocaleString([], {
      day: 'numeric',
      month: 'short',
      hour: 'numeric',
      minute: '2-digit',
    });
  }

  function renderNotifications(menu, data) {
    const list = menu.querySelector('[data-notification-list]');
    const empty = menu.querySelector('[data-notification-empty]');
    const count = menu.querySelector('[data-notification-count]');
    const summary = menu.querySelector('[data-notification-summary]');
    const markAll = menu.querySelector('[data-mark-all]');
    const error = menu.querySelector('[data-notification-error]');

    error.hidden = true;
    count.textContent = data.unread_count;
    count.hidden = data.unread_count === 0;
    summary.textContent = data.unread_count
      ? data.unread_count + (data.unread_count === 1 ? ' unread' : ' unread')
      : 'You are all caught up';
    markAll.disabled = data.unread_count === 0;

    if (!data.notifications.length) {
      list.innerHTML = '<div class="notification-empty" data-notification-empty><strong>No notifications yet</strong><span>Updates about bookings, payments, returns and inspections will appear here.</span></div>';
      return;
    }

    list.innerHTML = data.notifications.map(function (notification) {
      const readButton = notification.read
        ? ''
        : '<button type="button" class="notification-read-button" data-mark-read="' + escapeAttribute(notification.read_url) + '" aria-label="Mark ' + escapeHtml(notification.title) + ' as read">Mark read</button>';
      return '<article class="notification-item ' + (notification.read ? '' : 'unread') + '" data-notification-id="' + notification.id + '">' +
        '<a class="notification-link" href="' + escapeAttribute(notification.target_url || '#') + '" data-notification-link data-read-url="' + escapeAttribute(notification.read_url) + '">' +
        '<span class="notification-type">' + escapeHtml(notification.type) + '</span>' +
        '<strong>' + escapeHtml(notification.title) + '</strong>' +
        '<span>' + escapeHtml(notification.message) + '</span>' +
        '<time datetime="' + escapeAttribute(notification.created_at) + '">' + escapeHtml(formatTime(notification.created_at)) + '</time>' +
        '</a>' + readButton + '</article>';
    }).join('');
    if (empty) empty.remove();
  }

  function escapeHtml(value) {
    const element = document.createElement('div');
    element.textContent = value || '';
    return element.innerHTML;
  }

  function escapeAttribute(value) {
    return escapeHtml(value).replace(/"/g, '&quot;');
  }

  function updateUnread(menu, count) {
    const badge = menu.querySelector('[data-notification-count]');
    const summary = menu.querySelector('[data-notification-summary]');
    const markAll = menu.querySelector('[data-mark-all]');
    badge.textContent = count;
    badge.hidden = count === 0;
    summary.textContent = count ? count + ' unread' : 'You are all caught up';
    markAll.disabled = count === 0;
  }

  function showError(menu, message) {
    const error = menu.querySelector('[data-notification-error]');
    error.textContent = message;
    error.hidden = false;
  }

  function markRead(menu, url, item, navigate) {
    return request(url, { method: 'POST' })
      .then(function (data) {
        if (item) {
          item.classList.remove('unread');
          const button = item.querySelector('[data-mark-read]');
          if (button) button.remove();
        }
        updateUnread(menu, data.unread_count);
        if (navigate) window.location.assign(navigate);
      });
  }

  menus.forEach(function (menu) {
    const toggle = menu.querySelector('[data-notification-toggle]');
    const panel = menu.querySelector('[data-notification-panel]');
    const list = menu.querySelector('[data-notification-list]');
    const markAll = menu.querySelector('[data-mark-all]');
    const notificationsUrl = panel.dataset.notificationsUrl;
    const markAllUrl = panel.dataset.markAllUrl;
    let pollTimer = null;
    let pollInFlight = false;
    let notificationRevision = 0;

    function stopPolling() {
      if (pollTimer !== null) {
        window.clearTimeout(pollTimer);
        pollTimer = null;
      }
    }

    function schedulePolling(delay) {
      stopPolling();
      if (document.hidden) return;
      pollTimer = window.setTimeout(pollNotifications, delay);
    }

    function pollNotifications() {
      if (document.hidden) return;
      if (pollInFlight) {
        schedulePolling(POLL_INTERVAL);
        return;
      }
      pollInFlight = true;
      const revision = notificationRevision;
      request(notificationsUrl)
        .then(function (data) {
          if (revision === notificationRevision) {
            updateUnread(menu, data.unread_count);
            if (!panel.hidden) renderNotifications(menu, data);
          }
          schedulePolling(POLL_INTERVAL);
        })
        .catch(function () {
          schedulePolling(RETRY_INTERVAL);
        })
        .then(function () {
          pollInFlight = false;
        });
    }

    function closePanel() {
      panel.hidden = true;
      toggle.setAttribute('aria-expanded', 'false');
    }

    function openPanel() {
      panel.hidden = false;
      toggle.setAttribute('aria-expanded', 'true');
      menu.querySelector('[data-notification-error]').hidden = true;
      const revision = notificationRevision;
      request(notificationsUrl)
        .then(function (data) {
          if (revision !== notificationRevision) return;
          updateUnread(menu, data.unread_count);
          renderNotifications(menu, data);
          schedulePolling(POLL_INTERVAL);
        })
        .catch(function () {
          showError(menu, 'Notifications could not be loaded. Please try again.');
          schedulePolling(RETRY_INTERVAL);
        });
    }

    toggle.addEventListener('click', function () {
      if (panel.hidden) openPanel();
      else closePanel();
    });

    document.addEventListener('click', function (event) {
      if (!menu.contains(event.target)) closePanel();
    });

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        closePanel();
        toggle.focus();
      }
    });

    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        stopPolling();
        return;
      }
      pollNotifications();
    });

    markAll.addEventListener('click', function () {
      markAll.disabled = true;
      notificationRevision += 1;
      request(markAllUrl, { method: 'POST' })
        .then(function (data) {
          list.querySelectorAll('.notification-item').forEach(function (item) {
            item.classList.remove('unread');
            const button = item.querySelector('[data-mark-read]');
            if (button) button.remove();
          });
          updateUnread(menu, data.unread_count);
        })
        .catch(function () {
          markAll.disabled = false;
          showError(menu, 'Notifications could not be marked read. Please try again.');
        });
    });

    list.addEventListener('click', function (event) {
      const readButton = event.target.closest('[data-mark-read]');
      if (readButton) {
        event.preventDefault();
        const item = readButton.closest('[data-notification-id]');
        notificationRevision += 1;
        markRead(menu, readButton.dataset.markRead, item, null).catch(function () {
          showError(menu, 'This notification could not be marked read. Please try again.');
        });
        return;
      }

      const link = event.target.closest('[data-notification-link]');
      if (link) {
        event.preventDefault();
        const target = link.getAttribute('href');
        notificationRevision += 1;
        markRead(
          menu,
          link.dataset.readUrl,
          link.closest('[data-notification-id]'),
          target === '#' ? null : target,
        ).catch(function () {
          showError(menu, 'This notification could not be marked read. Please try again.');
        });
      }
    });

    if (!document.hidden) pollNotifications();
  });
})();
