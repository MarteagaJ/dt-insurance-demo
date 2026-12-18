/* Lakeside Mutual problem control center: vanilla JS, no build step. */
(function () {
  'use strict';

  var REFRESH_MS = 5000;

  // Presentation order follows the business flows: portal → backends → new services → third party.
  var SERVICES = {
    'customer-self-service-frontend': { name: 'Customer portal', tech: 'React · RUM', area: 'Customer experience' },
    'customer-self-service-backend': { name: 'Customer self-service API', tech: 'Java · Spring Boot', area: 'Customer portal backend' },
    'customer-core': { name: 'Customer core', tech: 'Java · Spring Boot', area: 'Customer master data' },
    'policy-management-backend': { name: 'Policy management', tech: 'Java · Spring Boot · ActiveMQ', area: 'Policies and quote requests' },
    'quote-rating-service': { name: 'Quote rating engine', tech: 'Node.js', area: 'Premium rating (auto, home, life)' },
    'claims-service': { name: 'Claims', tech: 'Python · FastAPI', area: 'First notice of loss to payout' },
    'fraud-detection-service': { name: 'Fraud detection', tech: '.NET 8', area: 'Claim fraud scoring' },
    'payment-gateway-mock': { name: 'Payment gateway (third party)', tech: 'Go', area: 'Card and ACH processing for billing' },
    'risk-management-server': { name: 'Risk management', tech: 'Node.js · gRPC', area: 'Risk reports from policy events' }
  };
  var ORDER = Object.keys(SERVICES);

  var state = { flags: [], defaults: {}, status: null, events: [], busy: {}, lastOk: null, firstLoad: true };
  var el = function (id) { return document.getElementById(id); };

  // ---------------------------------------------------------------- helpers
  function h(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === undefined || v === null || v === false) return;
        if (k === 'className') node.className = v;
        else if (k === 'text') node.textContent = v;
        else if (k.slice(0, 2) === 'on') node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? '' : v);
      });
    }
    (children || []).forEach(function (c) {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    });
    return node;
  }

  function api(method, path, body) {
    var opts = { method: method, headers: { accept: 'application/json' }, cache: 'no-store' };
    if (body !== undefined) {
      opts.headers['content-type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        return data;
      });
    });
  }

  function toast(message, isError) {
    var t = h('div', { className: 'toast' + (isError ? ' error' : ''), text: message });
    el('toasts').appendChild(t);
    setTimeout(function () { t.remove(); }, 3500);
  }

  function timeAgo(iso) {
    if (!iso) return '';
    var s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
    if (s < 5) return 'just now';
    if (s < 60) return s + ' s ago';
    if (s < 3600) return Math.round(s / 60) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago';
    return new Date(iso).toLocaleDateString();
  }

  function clock(iso) {
    return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function humanize(param) {
    var labels = { iterations: 'Iterations', delayMs: 'Delay (ms)', percent: 'Percent of requests', holdMs: 'Hold time (ms)', mbPerRequest: 'MB per request', intervalSeconds: 'Interval (s)' };
    return labels[param] || param.replace(/([A-Z])/g, ' $1').replace(/^./, function (c) { return c.toUpperCase(); });
  }

  function formatParams(params) {
    return Object.keys(params || {}).map(function (k) { return k + '=' + params[k]; }).join(', ') || 'no params';
  }

  // ---------------------------------------------------------------- actions
  function readParams(key) {
    var params = {};
    document.querySelectorAll('input[data-flag="' + CSS.escape(key) + '"][data-param]').forEach(function (input) {
      if (input.value !== '') params[input.dataset.param] = Number(input.value);
    });
    return params;
  }

  function setFlag(key, body, message) {
    state.busy[key] = true;
    return api('PUT', 'api/flags/' + encodeURIComponent(key), body)
      .then(function (flag) {
        state.flags = state.flags.map(function (f) { return f.key === key ? flag : f; });
        toast(message || ('Updated ' + key));
      })
      .catch(function (err) { toast('Could not update ' + key + ': ' + err.message, true); })
      .then(function () {
        delete state.busy[key];
        return refresh();
      });
  }

  function onToggle(flag, checked) {
    var body = { enabled: checked, params: readParams(flag.key) };
    setFlag(flag.key, body, (checked ? 'Enabled ' : 'Disabled ') + flag.key);
  }

  function onParamCommit(flag, input) {
    var value = input.value;
    if (value === '' || isNaN(Number(value)) || Number(value) < 0) {
      toast('Enter a non-negative number', true);
      input.value = flag.params[input.dataset.param];
      input.classList.remove('dirty');
      return;
    }
    if (Number(value) === flag.params[input.dataset.param]) {
      input.classList.remove('dirty');
      return;
    }
    var params = {};
    params[input.dataset.param] = Number(value);
    input.classList.remove('dirty');
    setFlag(flag.key, { params: params }, 'Saved ' + flag.key + ' ' + input.dataset.param + '=' + value).then(function () {
      var fresh = document.querySelector('input[data-flag="' + CSS.escape(flag.key) + '"][data-param="' + input.dataset.param + '"]');
      if (fresh) {
        fresh.classList.add('saved');
        setTimeout(function () { fresh.classList.remove('saved'); }, 1500);
      }
    });
  }

  function onRestoreDefaults(flag) {
    var defaults = state.defaults[flag.key];
    if (!defaults) return;
    setFlag(flag.key, { params: defaults }, 'Restored default params for ' + flag.key);
  }

  // ---------------------------------------------------------------- rendering
  function renderFlag(flag) {
    var active = flag.enabled;
    var paramKeys = Object.keys(flag.params || {});
    var defaults = state.defaults[flag.key] || {};
    var isDefault = paramKeys.every(function (k) { return defaults[k] === undefined || defaults[k] === flag.params[k]; });

    var toggle = h('label', { className: 'switch', title: active ? 'Switch off' : 'Switch on' }, [
      h('span', { className: 'switch-label', text: active ? 'ON' : 'OFF' }),
      h('input', {
        type: 'checkbox',
        role: 'switch',
        'aria-label': 'Toggle ' + flag.key,
        checked: active,
        disabled: state.busy[flag.key],
        onchange: function (e) { onToggle(flag, e.target.checked); }
      }),
      h('span', { className: 'track' })
    ]);

    var params = paramKeys.map(function (k) {
      var input = h('input', {
        type: 'number',
        min: '0',
        step: k === 'iterations' ? '1000000' : (k === 'mbPerRequest' ? '1' : 'any'),
        value: String(flag.params[k]),
        'data-flag': flag.key,
        'data-param': k,
        'aria-label': flag.key + ' ' + k,
        oninput: function (e) { e.target.classList.add('dirty'); },
        onchange: function (e) { onParamCommit(flag, e.target); },
        onkeydown: function (e) { if (e.key === 'Enter') e.target.blur(); }
      });
      return h('label', { className: 'param' }, [humanize(k), input]);
    });

    return h('article', { className: 'flag' + (active ? ' is-active' : ''), 'data-key': flag.key }, [
      h('div', { className: 'flag-row' }, [
        h('div', null, [
          h('div', { className: 'flag-key mono', text: flag.key }),
          h('div', { className: 'badges' }, [
            active ? h('span', { className: 'badge badge-active', text: 'ACTIVE' }) : null,
            h('span', { className: 'badge badge-problem', text: flag.problemType })
          ])
        ]),
        toggle
      ]),
      h('p', { className: 'flag-desc', text: flag.description }),
      h('div', { className: 'flag-footer' }, params.concat([
        isDefault ? null : h('button', { type: 'button', className: 'link-btn', text: 'Restore defaults', onclick: function () { onRestoreDefaults(flag); } }),
        h('span', { className: 'updated', text: updatedLabel(flag) })
      ]))
    ]);
  }

  function updatedLabel(flag) {
    if (flag.enabled) return 'Enabled ' + timeAgo(flag.updatedAt);
    var touched = state.events.some(function (e) { return e.key === flag.key; });
    return touched ? 'Disabled ' + timeAgo(flag.updatedAt) : '';
  }

  function renderFlags() {
    var container = el('services');
    // Do not re-render while the presenter is typing into a param field.
    var focused = document.activeElement;
    if (focused && focused.matches && focused.matches('input[data-param]') && container.contains(focused)) return;
    if (container.querySelector('input.dirty')) return;

    var activeOnly = el('activeOnly').checked;
    var groups = {};
    state.flags.forEach(function (f) {
      if (activeOnly && !f.enabled) return;
      (groups[f.service] = groups[f.service] || []).push(f);
    });
    var services = Object.keys(groups).sort(function (a, b) {
      var ia = ORDER.indexOf(a), ib = ORDER.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
    });

    container.replaceChildren();
    if (!services.length) {
      container.appendChild(h('div', { className: 'empty', text: activeOnly ? 'No problem patterns are active. The application is healthy.' : 'No flags found.' }));
      return;
    }
    services.forEach(function (svc) {
      var meta = SERVICES[svc] || { name: svc, tech: '', area: '' };
      var flags = groups[svc];
      var anyActive = flags.some(function (f) { return f.enabled; });
      container.appendChild(h('section', { className: 'service' + (anyActive ? ' has-active' : '') }, [
        h('header', { className: 'service-head' }, [
          h('div', null, [
            h('div', { className: 'service-title', text: meta.name }),
            h('div', { className: 'service-meta' }, [h('span', { className: 'mono', text: svc }), meta.area ? ' · ' + meta.area : ''])
          ]),
          meta.tech ? h('span', { className: 'tech', text: meta.tech }) : null
        ])
      ].concat(flags.map(renderFlag))));
    });
  }

  function renderSummary() {
    var active = state.flags.filter(function (f) { return f.enabled; });
    var s = el('activeSummary');
    s.textContent = active.length === 0 ? 'No problems active' : active.length + ' problem' + (active.length === 1 ? '' : 's') + ' active';
    s.classList.toggle('has-active', active.length > 0);
    document.title = (active.length ? '(' + active.length + ') ' : '') + 'Lakeside Mutual · Problem Control Center';
  }

  function renderStatus() {
    var st = state.status;
    var dt = el('dtStatus');
    dt.replaceChildren();
    if (!st) {
      dt.appendChild(h('span', { className: 'dot dot-unknown' }));
      dt.appendChild(h('span', { text: 'Dynatrace status unknown' }));
    } else if (st.dynatrace.configured) {
      var host = st.dynatrace.environment;
      try { host = new URL(st.dynatrace.environment).host; } catch (e) { /* keep raw */ }
      dt.appendChild(h('span', { className: 'dot dot-ok' }));
      dt.appendChild(h('span', null, ['Dynatrace events ', h('strong', { text: 'on' }), ' → ', h('span', { className: 'mono', text: host })]));
    } else {
      dt.appendChild(h('span', { className: 'dot dot-off' }));
      dt.appendChild(h('span', null, ['Dynatrace events ', h('strong', { text: 'off' }), ' (set DT_ENV_URL and DT_API_TOKEN)']));
    }

    var chaos = el('chaosStatus');
    if (st && st.chaosSchedule && st.chaosSchedule.length) {
      chaos.hidden = false;
      var running = st.chaosSchedule.filter(function (c) { return c.activeUntil; });
      var next = st.chaosSchedule.map(function (c) { return c.nextRunAt; }).filter(Boolean).sort()[0];
      chaos.replaceChildren(
        h('span', { className: 'dot ' + (running.length ? 'dot-warn' : 'dot-ok') }),
        h('span', null, [
          'Scheduled chaos ', h('strong', { text: st.chaosSchedule.length + ' rule' + (st.chaosSchedule.length === 1 ? '' : 's') }),
          running.length ? ' · running: ' + running.map(function (c) { return c.key; }).join(', ') : (next ? ' · next at ' + clock(next) : '')
        ])
      );
    } else {
      chaos.hidden = true;
    }

    if (st) {
      el('footerInfo').textContent = 'feature-flag-service ' + st.version + ' · environment ' + st.environment +
        (st.persistence ? ' · state persisted' : ' · state in memory');
    }
  }

  var STATUS_PILLS = {
    sent: ['pill-sent', 'Sent'],
    pending: ['pill-pending', 'Sending…'],
    failed: ['pill-failed', 'Failed'],
    'no-entities': ['pill-warn', 'No entity matched'],
    'not-configured': ['pill-off', 'Not sent']
  };

  function renderEvents() {
    var list = el('events');
    list.replaceChildren();
    el('eventsCount').textContent = state.events.length ? state.events.length + ' recent' : '';
    if (!state.events.length) {
      list.appendChild(h('li', { className: 'empty small', text: 'No flag changes yet. Toggle a pattern to see the event sent to Dynatrace.' }));
      return;
    }
    state.events.forEach(function (e) {
      var pill = STATUS_PILLS[e.status] || ['pill-off', e.status];
      var result = [];
      if (e.httpStatus) result.push('HTTP ' + e.httpStatus);
      if (e.reportCount !== null && e.reportCount !== undefined) result.push(e.reportCount + ' entit' + (e.reportCount === 1 ? 'y' : 'ies'));
      if (e.durationMs !== null && e.durationMs !== undefined) result.push(e.durationMs + ' ms');
      if (e.error) result.push(e.error);
      if (e.status === 'not-configured') result.push('Dynatrace not configured');
      list.appendChild(h('li', { className: 'event' }, [
        h('div', { className: 'event-top' }, [
          h('span', { className: 'event-title', text: e.title }),
          h('span', { className: 'pill ' + pill[0], text: pill[1] })
        ]),
        h('div', { className: 'event-meta' }, [
          clock(e.time) + ' · ' + e.trigger + ' · ' + formatParams(e.params),
          h('br'),
          h('span', { className: 'mono', text: e.entitySelector }),
          result.length ? h('br') : null,
          result.length ? result.join(' · ') : null
        ])
      ]));
    });
  }

  function renderLive(ok) {
    var dot = el('liveDot');
    dot.classList.toggle('stale', !ok);
    el('refreshStatus').textContent = ok
      ? 'Live · updated ' + clock(state.lastOk)
      : 'Connection lost' + (state.lastOk ? ' · last update ' + clock(state.lastOk) : '');
  }

  // ---------------------------------------------------------------- refresh loop
  var inflight = null;
  function refresh() {
    if (inflight) return inflight;
    inflight = Promise.all([api('GET', 'api/flags'), api('GET', 'api/events/recent'), api('GET', 'api/status')])
      .then(function (results) {
        state.flags = results[0].flags || [];
        state.events = results[1].events || [];
        state.status = results[2];
        state.defaults = results[2].defaults || {};
        state.lastOk = new Date().toISOString();
        renderFlags();
        renderSummary();
        renderStatus();
        renderEvents();
        renderLive(true);
      })
      .catch(function () { renderLive(false); })
      .then(function () { inflight = null; });
    return inflight;
  }

  el('activeOnly').addEventListener('change', renderFlags);
  el('resetAll').addEventListener('click', function () {
    var dialog = el('confirmReset');
    if (typeof dialog.showModal !== 'function') {
      if (window.confirm('Reset all problem patterns?')) doReset();
      return;
    }
    dialog.returnValue = '';
    dialog.showModal();
  });
  el('confirmReset').addEventListener('close', function () {
    if (el('confirmReset').returnValue === 'confirm') doReset();
  });

  function doReset() {
    api('POST', 'api/flags/reset')
      .then(function (res) {
        toast(res.reset && res.reset.length ? 'Reset ' + res.reset.length + ' flag' + (res.reset.length === 1 ? '' : 's') : 'All flags were already off');
      })
      .catch(function (err) { toast('Reset failed: ' + err.message, true); })
      .then(refresh);
  }

  refresh();
  setInterval(refresh, REFRESH_MS);
})();
