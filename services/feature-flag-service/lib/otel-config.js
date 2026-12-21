'use strict';

// OpenTelemetry export resolution, implementing docs/ARCHITECTURE.md §6.2 and §6.3.
// This file is duplicated verbatim in every Node service (each Docker build context is its own
// service directory). Keep the copies in sync.

const fs = require('node:fs');

const DT_ENRICHMENT_DIR = '/var/lib/dynatrace/enrichment';

function env(name) {
  const v = process.env[name];
  return v === undefined || v.trim() === '' ? undefined : v.trim();
}

function stripTrailingSlash(url) {
  return url.replace(/\/+$/, '');
}

/** Parse W3C-style `key=value,key2=value2` (values may be URL-encoded). */
function parseKeyValueList(input) {
  const out = {};
  if (!input) return out;
  for (const part of input.split(',')) {
    const idx = part.indexOf('=');
    if (idx <= 0) continue;
    const key = part.slice(0, idx).trim();
    let value = part.slice(idx + 1).trim();
    try {
      value = decodeURIComponent(value);
    } catch {
      // keep raw value
    }
    if (key) out[key] = value;
  }
  return out;
}

/**
 * Resolve where OTel data goes (§6.2).
 * Returns { target, mode, endpoint, protocol, headers, temporality, signalUrl(signal) }.
 *   mode: 'standard-env' (OTEL_EXPORTER_OTLP_ENDPOINT escape hatch), 'dynatrace', 'collector', 'none'.
 */
function resolveExportConfig() {
  // Rule 1: escape hatch, respect the standard OTel variables untouched.
  if (env('OTEL_EXPORTER_OTLP_ENDPOINT')) {
    const protocol = env('OTEL_EXPORTER_OTLP_PROTOCOL') || 'http/protobuf';
    return {
      target: 'standard-env',
      endpoint: env('OTEL_EXPORTER_OTLP_ENDPOINT'),
      protocol: protocol === 'grpc' ? 'grpc' : 'http/protobuf',
      headers: null, // exporters read OTEL_EXPORTER_OTLP_HEADERS themselves
      temporality: null, // exporters read OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE themselves
      signalUrl: () => undefined, // let exporters derive URLs from the standard env vars
    };
  }

  // Rule 2: resolve the target.
  let target = (env('OTEL_EXPORT_TARGET') || 'auto').toLowerCase();
  const dtUrl = env('DT_ENV_URL');
  const dtToken = env('DT_API_TOKEN');
  const collectorEndpoint = env('OTEL_COLLECTOR_ENDPOINT');
  if (!['auto', 'dynatrace', 'collector', 'none'].includes(target)) {
    target = 'auto';
  }
  if (target === 'auto') {
    if (collectorEndpoint) target = 'collector';
    else if (dtUrl && dtToken) target = 'dynatrace';
    else target = 'none';
  }

  // Rule 3: Dynatrace OTLP API.
  if (target === 'dynatrace') {
    if (!dtUrl || !dtToken) {
      return { target: 'none', reason: 'OTEL_EXPORT_TARGET=dynatrace but DT_ENV_URL/DT_API_TOKEN not set' };
    }
    const endpoint = `${stripTrailingSlash(dtUrl)}/api/v2/otlp`;
    return {
      target,
      endpoint,
      protocol: 'http/protobuf',
      headers: { Authorization: dtAuthHeader(dtToken) },
      temporality: 'delta',
      signalUrl: (signal) => `${endpoint}/v1/${signal}`,
    };
  }

  // Rule 4: intermediary collector.
  if (target === 'collector') {
    if (!collectorEndpoint) {
      return { target: 'none', reason: 'OTEL_EXPORT_TARGET=collector but OTEL_COLLECTOR_ENDPOINT not set' };
    }
    const endpoint = stripTrailingSlash(collectorEndpoint);
    const protocol = (env('OTEL_COLLECTOR_PROTOCOL') || 'http/protobuf').toLowerCase() === 'grpc' ? 'grpc' : 'http/protobuf';
    const temporality =
      (env('OTEL_COLLECTOR_METRICS_TEMPORALITY') || 'delta').toLowerCase() === 'cumulative' ? 'cumulative' : 'delta';
    return {
      target,
      endpoint,
      protocol,
      headers: parseKeyValueList(env('OTEL_COLLECTOR_HEADERS')),
      temporality,
      // gRPC uses the base endpoint for every signal; HTTP appends the signal path.
      signalUrl: (signal) => (protocol === 'grpc' ? endpoint : `${endpoint}/v1/${signal}`),
    };
  }

  // Rule 5: none.
  return { target: 'none' };
}

/** Read `key=value` lines from a properties file, ignoring comments and missing files. */
function readPropertiesFile(file) {
  const out = {};
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch {
    return out;
  }
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith('#') || trimmed.startsWith('!')) continue;
    const idx = trimmed.indexOf('=');
    if (idx <= 0) continue;
    out[trimmed.slice(0, idx).trim()] = trimmed.slice(idx + 1).trim();
  }
  return out;
}

function readJsonFile(file) {
  try {
    const text = fs.readFileSync(file, 'utf8').trim();
    if (!text) return {};
    // OneAgent may write the path of the real file instead of the content.
    if (!text.startsWith('{') && fs.existsSync(text)) return readJsonFile(text);
    const parsed = JSON.parse(text);
    const out = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (v === null || v === undefined) continue;
      out[k] = typeof v === 'object' ? JSON.stringify(v) : v;
    }
    return out;
  } catch {
    return {};
  }
}

/** Resource attributes per §6.3. */
function buildResourceAttributes(serviceName) {
  const attrs = {
    'service.name': env('OTEL_SERVICE_NAME') || serviceName,
    'service.version': env('APP_VERSION') || require('../package.json').version,
    'service.namespace': 'lakeside-mutual',
    'deployment.environment': env('DEPLOYMENT_ENV') || 'demo',
  };
  Object.assign(attrs, parseKeyValueList(env('OTEL_RESOURCE_ATTRIBUTES')));
  Object.assign(
    attrs,
    readPropertiesFile(`${DT_ENRICHMENT_DIR}/dt_metadata.properties`),
    readPropertiesFile(`${DT_ENRICHMENT_DIR}/dt_host_metadata.properties`),
    readJsonFile(`${DT_ENRICHMENT_DIR}/dt_metadata.json`),
  );
  return attrs;
}

function isTrue(name, def = false) {
  const v = env(name);
  if (v === undefined) return def;
  return ['true', '1', 'yes', 'on'].includes(v.toLowerCase());
}

/**
 * Authorization header value for a Dynatrace token: classic access tokens (dt0c01...) use the
 * "Api-Token" scheme, platform tokens (dt0s16...) use "Bearer". DT_API_TOKEN_TYPE=platform|classic
 * overrides the prefix detection; a value that already carries a scheme is used as is.
 */
function dtAuthHeader(token, type = process.env.DT_API_TOKEN_TYPE) {
  const t = String(token || '').trim();
  const mode = String(type || 'auto').trim().toLowerCase();
  if (mode === 'platform') return `Bearer ${t}`;
  if (mode === 'classic') return `Api-Token ${t}`;
  if (/^(bearer|api-token)\s/i.test(t)) return t;
  return t.startsWith('dt0s') ? `Bearer ${t}` : `Api-Token ${t}`;
}

module.exports = {
  dtAuthHeader,
  resolveExportConfig,
  buildResourceAttributes,
  parseKeyValueList,
  isTrue,
  env,
};
