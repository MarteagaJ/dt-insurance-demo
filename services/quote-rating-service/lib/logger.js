'use strict';

// Minimal structured logger.
// LOG_FORMAT=json (default) writes one JSON object per line to stdout; LOG_FORMAT=text writes a
// human-readable line for local development. When an OTel span is active, trace_id/span_id are
// added so log lines can be correlated with traces.

const SERVICE_NAME = process.env.OTEL_SERVICE_NAME || require('../package.json').name;
const LEVELS = { debug: 10, info: 20, warn: 30, error: 40 };
const minLevel = LEVELS[(process.env.LOG_LEVEL || 'info').toLowerCase()] || LEVELS.info;
const jsonFormat = (process.env.LOG_FORMAT || 'json').toLowerCase() !== 'text';

let otelApi = null;
try {
  otelApi = require('@opentelemetry/api');
} catch {
  otelApi = null;
}

function traceContext() {
  if (!otelApi) return {};
  try {
    const span = otelApi.trace.getActiveSpan();
    if (!span) return {};
    const ctx = span.spanContext();
    if (!ctx || !otelApi.isSpanContextValid(ctx)) return {};
    return { trace_id: ctx.traceId, span_id: ctx.spanId };
  } catch {
    return {};
  }
}

function serializeError(err) {
  if (!(err instanceof Error)) return err;
  return { name: err.name, message: err.message, code: err.code, stack: err.stack };
}

function write(level, message, fields) {
  if (LEVELS[level] < minLevel) return;
  const extra = {};
  if (fields) {
    for (const [k, v] of Object.entries(fields)) {
      extra[k] = v instanceof Error ? serializeError(v) : v;
    }
  }
  const stream = process.stdout; // contract §6.4: JSON on stdout
  if (jsonFormat) {
    const entry = {
      timestamp: new Date().toISOString(),
      level: level.toUpperCase(),
      'service.name': SERVICE_NAME,
      message,
      ...traceContext(),
      ...extra,
    };
    stream.write(JSON.stringify(entry) + '\n');
  } else {
    const suffix = Object.keys(extra).length ? ' ' + JSON.stringify(extra) : '';
    stream.write(`${new Date().toISOString()} ${level.toUpperCase().padEnd(5)} [${SERVICE_NAME}] ${message}${suffix}\n`);
  }
}

module.exports = {
  debug: (msg, fields) => write('debug', msg, fields),
  info: (msg, fields) => write('info', msg, fields),
  warn: (msg, fields) => write('warn', msg, fields),
  error: (msg, fields) => write('error', msg, fields),
};
