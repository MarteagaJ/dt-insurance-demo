'use strict';

// Feature-flag client implementing docs/ARCHITECTURE.md §5.2.
// * Polls GET {FLAG_SERVICE_URL}/api/flags every FLAG_POLL_INTERVAL_SECONDS (default 5) and caches it.
// * Fails open: when the flag service is unreachable every flag is treated as disabled.
// * Logs one line whenever a flag's state changes.
// * markPatternActive() adds `feature_flag.key` to the active span and logs at WARN.

const api = require('@opentelemetry/api');
const log = require('./logger');

let suppressTracing = null;
try {
  ({ suppressTracing } = require('@opentelemetry/core'));
} catch {
  suppressTracing = null;
}

class FlagClient {
  constructor({
    baseUrl = process.env.FLAG_SERVICE_URL || 'http://feature-flag-service:8200',
    intervalSeconds = Number(process.env.FLAG_POLL_INTERVAL_SECONDS) || 5,
    timeoutMs = 2000,
  } = {}) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    this.intervalMs = Math.max(1, intervalSeconds) * 1000;
    this.timeoutMs = timeoutMs;
    this.flags = new Map(); // key -> { enabled, params }
    this.reachable = null; // null = unknown, then true/false
    this.lastSuccessAt = null;
    this.timer = null;
  }

  start() {
    if (this.timer) return;
    log.info('feature flag client started', { 'flags.url': this.baseUrl, 'flags.interval_ms': this.intervalMs });
    this.poll();
    this.timer = setInterval(() => this.poll(), this.intervalMs);
    this.timer.unref();
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  async poll() {
    // Keep the background poll out of traces when OTel auto-instrumentation is active.
    const ctx = suppressTracing ? suppressTracing(api.context.active()) : api.context.active();
    return api.context.with(ctx, () => this._poll());
  }

  async _poll() {
    try {
      const res = await fetch(`${this.baseUrl}/api/flags`, {
        signal: AbortSignal.timeout(this.timeoutMs),
        headers: { accept: 'application/json' },
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const body = await res.json();
      this._apply(Array.isArray(body.flags) ? body.flags : []);
      if (this.reachable === false) log.info('feature flag service reachable again', { 'flags.url': this.baseUrl });
      this.reachable = true;
      this.lastSuccessAt = new Date().toISOString();
    } catch (err) {
      if (this.reachable !== false) {
        log.warn('feature flag service unreachable; failing open (all flags disabled)', {
          'flags.url': this.baseUrl,
          error: err.message,
        });
      }
      this.reachable = false;
      this._apply([]); // fail open
    }
  }

  _apply(list) {
    const next = new Map();
    for (const f of list) {
      if (!f || typeof f.key !== 'string') continue;
      next.set(f.key, { enabled: f.enabled === true, params: f.params && typeof f.params === 'object' ? f.params : {} });
    }
    const keys = new Set([...this.flags.keys(), ...next.keys()]);
    for (const key of keys) {
      const known = this.flags.get(key);
      const after = next.get(key) || { enabled: false, params: known ? known.params : {} };
      // A flag seen for the first time only counts as a change when it is already enabled.
      const before = known || { enabled: false, params: after.params };
      if (before.enabled !== after.enabled || JSON.stringify(before.params) !== JSON.stringify(after.params)) {
        log.info(`feature flag ${key} changed: enabled=${after.enabled} params=${JSON.stringify(after.params)}`, {
          'feature_flag.key': key,
          'feature_flag.enabled': after.enabled,
        });
      }
    }
    // Keep the last known params of flags that disappeared (fail open) but mark them disabled.
    for (const [key, before] of this.flags) {
      if (!next.has(key)) next.set(key, { enabled: false, params: before.params });
    }
    this.flags = next;
  }

  isEnabled(key) {
    const f = this.flags.get(key);
    return Boolean(f && f.enabled);
  }

  /** Returns the params of an enabled flag, or null when the flag is disabled or unknown. */
  activeParams(key) {
    const f = this.flags.get(key);
    return f && f.enabled ? f.params : null;
  }

  /** Mark the current request as running a problem pattern (§5.2). */
  markPatternActive(key, fields = {}) {
    const span = api.trace.getActiveSpan();
    if (span) span.setAttribute('feature_flag.key', key);
    log.warn(`problem pattern ${key} active`, { 'feature_flag.key': key, ...fields });
  }

  snapshot() {
    return {
      url: this.baseUrl,
      reachable: this.reachable,
      lastSuccessAt: this.lastSuccessAt,
      enabled: [...this.flags].filter(([, f]) => f.enabled).map(([k, f]) => ({ key: k, params: f.params })),
    };
  }
}

module.exports = { FlagClient };
