'use strict';

// Dynatrace CUSTOM_CONFIGURATION events on every flag change (docs/ARCHITECTURE.md §5.1).
// Sent asynchronously with a 5 s timeout; never blocks or fails the flag update. Every attempt
// (including "not configured") is recorded in a ring buffer shown by the control panel.

const log = require('./logger');
const { dtAuthHeader } = require('./otel-config');

const DEFAULT_SELECTOR = 'type(PROCESS_GROUP),tag("dt-insurance-demo-service:{service}")';
const TIMEOUT_MS = 5000;
const RING_SIZE = Number(process.env.EVENT_HISTORY_SIZE) || 50;

class DynatraceEvents {
  constructor() {
    const url = (process.env.DT_ENV_URL || '').trim().replace(/\/+$/, '');
    const token = (process.env.DT_API_TOKEN || '').trim();
    this.configured = Boolean(url && token);
    this.endpoint = this.configured ? `${url}/api/v2/events/ingest` : null;
    this.envUrl = url || null;
    this.token = token; // never logged or returned
    this.selectorTemplate = (process.env.DT_EVENT_ENTITY_SELECTOR || '').trim() || DEFAULT_SELECTOR;
    this.recent = [];
    this.seq = 0;
    if (this.configured) {
      log.info('Dynatrace flag-change events enabled', { endpoint: this.endpoint, 'entity_selector': this.selectorTemplate });
    } else {
      log.info('Dynatrace flag-change events disabled (set DT_ENV_URL and DT_API_TOKEN to enable)');
    }
  }

  status() {
    return {
      configured: this.configured,
      environment: this.envUrl,
      endpoint: this.endpoint,
      entitySelectorTemplate: this.selectorTemplate,
    };
  }

  entitySelectorFor(service) {
    return this.selectorTemplate.split('{service}').join(service);
  }

  _remember(entry) {
    this.recent.unshift(entry);
    if (this.recent.length > RING_SIZE) this.recent.length = RING_SIZE;
  }

  /** Fire-and-forget: returns immediately, the HTTP call continues in the background. */
  flagChanged(flag, trigger) {
    const title = `Feature flag ${flag.key} ${flag.enabled ? 'enabled' : 'disabled'}`;
    const entitySelector = this.entitySelectorFor(flag.service);
    const entry = {
      id: ++this.seq,
      time: new Date().toISOString(),
      key: flag.key,
      service: flag.service,
      enabled: flag.enabled,
      params: { ...flag.params },
      trigger,
      title,
      entitySelector,
      status: this.configured ? 'pending' : 'not-configured',
      httpStatus: null,
      reportCount: null,
      error: null,
      durationMs: null,
    };
    this._remember(entry);
    if (!this.configured) return entry;

    const payload = {
      eventType: 'CUSTOM_CONFIGURATION',
      title,
      entitySelector,
      properties: {
        'feature_flag.key': flag.key,
        'feature_flag.enabled': String(flag.enabled),
        'feature_flag.params': JSON.stringify(flag.params),
        'dt-insurance-demo.service': flag.service,
        'dt-insurance-demo.problem_type': flag.problemType,
        'dt-insurance-demo.trigger': trigger,
        description: flag.description,
        source: 'feature-flag-service',
      },
    };
    const started = Date.now();
    this._send(payload)
      .then(async (res) => {
        entry.httpStatus = res.status;
        entry.durationMs = Date.now() - started;
        let body = null;
        try {
          body = await res.json();
        } catch {
          body = null;
        }
        if (res.ok) {
          entry.reportCount = typeof body?.reportCount === 'number' ? body.reportCount : null;
          entry.status = entry.reportCount === 0 ? 'no-entities' : 'sent';
          log.info('Dynatrace event sent', {
            'feature_flag.key': flag.key,
            'http.status_code': res.status,
            reportCount: entry.reportCount,
            entitySelector,
          });
        } else {
          entry.status = 'failed';
          entry.error = body?.error?.message || `HTTP ${res.status}`;
          log.warn('Dynatrace event rejected', { 'feature_flag.key': flag.key, 'http.status_code': res.status, error: entry.error });
        }
      })
      .catch((err) => {
        entry.status = 'failed';
        entry.durationMs = Date.now() - started;
        entry.error = err.name === 'TimeoutError' ? `timeout after ${TIMEOUT_MS} ms` : err.message;
        log.warn('Dynatrace event failed', { 'feature_flag.key': flag.key, error: entry.error });
      });
    return entry;
  }

  _send(payload) {
    return fetch(this.endpoint, {
      method: 'POST',
      headers: {
        'content-type': 'application/json; charset=utf-8',
        authorization: dtAuthHeader(this.token),
      },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  }

  list() {
    return this.recent.map((e) => ({ ...e, params: { ...e.params } }));
  }
}

module.exports = { DynatraceEvents };
