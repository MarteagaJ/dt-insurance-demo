'use strict';

// Dynatrace business events (docs/ARCHITECTURE.md §6.5).
// Sends CloudEvents batches to {DT_ENV_URL}/api/v2/bizevents/ingest when BIZEVENTS_ENABLED=true and
// DT_ENV_URL / DT_API_TOKEN are set. Events are queued and flushed asynchronously (every 2 s or at
// 50 events); failures are logged and never affect the request that produced the event.

const crypto = require('node:crypto');
const api = require('@opentelemetry/api');
const log = require('./logger');
const { dtAuthHeader } = require('./otel-config');

const FLUSH_INTERVAL_MS = 2000;
const MAX_BATCH = 50;
const MAX_QUEUE = 1000;
const TIMEOUT_MS = 5000;

class BizEventSender {
  constructor({ source }) {
    this.source = source;
    const enabled = (process.env.BIZEVENTS_ENABLED || '').trim().toLowerCase() === 'true';
    const url = (process.env.DT_ENV_URL || '').trim().replace(/\/+$/, '');
    const token = (process.env.DT_API_TOKEN || '').trim();
    this.enabled = Boolean(enabled && url && token);
    this.endpoint = this.enabled ? `${url}/api/v2/bizevents/ingest` : null;
    this.token = token; // never logged
    this.queue = [];
    this.timer = null;
    this.dropped = 0;
    this.lastWarnAt = 0;
    if (this.enabled) {
      log.info('business events enabled', { 'bizevents.endpoint': this.endpoint });
      this.timer = setInterval(() => this.flush(), FLUSH_INTERVAL_MS);
      this.timer.unref();
    } else {
      log.info('business events disabled (set BIZEVENTS_ENABLED=true with DT_ENV_URL and DT_API_TOKEN to enable)');
    }
  }

  /** Queue one event. Never throws. */
  send(type, data) {
    if (!this.enabled) return;
    try {
      const event = {
        specversion: '1.0',
        source: this.source,
        type,
        id: crypto.randomUUID(),
        time: new Date().toISOString(),
        datacontenttype: 'application/json',
        data,
      };
      const spanCtx = api.trace.getActiveSpan()?.spanContext();
      if (spanCtx && api.isSpanContextValid(spanCtx)) {
        event.traceparent = `00-${spanCtx.traceId}-${spanCtx.spanId}-0${spanCtx.traceFlags & 1}`;
      }
      if (this.queue.length >= MAX_QUEUE) {
        this.queue.shift();
        this.dropped += 1;
      }
      this.queue.push(event);
      if (this.queue.length >= MAX_BATCH) setImmediate(() => this.flush());
    } catch (err) {
      log.warn('failed to queue business event', { error: err.message, 'event.type': type });
    }
  }

  async flush() {
    if (!this.enabled || this.queue.length === 0) return;
    const batch = this.queue.splice(0, MAX_BATCH);
    try {
      const res = await fetch(this.endpoint, {
        method: 'POST',
        headers: {
          'content-type': 'application/cloudevents-batch+json',
          authorization: dtAuthHeader(this.token),
        },
        body: JSON.stringify(batch),
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
      if (!res.ok) {
        const text = (await res.text().catch(() => '')).slice(0, 300);
        this._warn(`business event ingest returned HTTP ${res.status}`, { 'http.status_code': res.status, body: text, count: batch.length });
      } else {
        log.debug('business events sent', { count: batch.length });
      }
    } catch (err) {
      this._warn('business event ingest failed', { error: err.message, count: batch.length });
    }
  }

  // Avoid flooding logs when Dynatrace is unreachable: at most one warning per 30 s.
  _warn(message, fields) {
    const now = Date.now();
    if (now - this.lastWarnAt < 30000) return;
    this.lastWarnAt = now;
    log.warn(message, { ...fields, dropped: this.dropped });
  }

  async shutdown() {
    if (this.timer) clearInterval(this.timer);
    await this.flush();
  }
}

module.exports = { BizEventSender };
