/*
Optional OpenTelemetry bootstrap, loaded with `node --require ./otel.js index.js`.

It does nothing unless OTEL_AUTO_INSTRUMENTATION=true (OneAgent instruments the process by default). When enabled it
resolves the export target with the rules from docs/ARCHITECTURE.md section 6.2 and starts the NodeSDK with
@opentelemetry/auto-instrumentations-node, OTLP exporters and delta metrics temporality.
The Dynatrace API token is never logged.
*/
const fs = require('fs')
const logger = require('./lib/logger')

// Classic access tokens (dt0c01...) use "Api-Token", platform tokens (dt0s16...) use "Bearer".
// DT_API_TOKEN_TYPE=platform|classic overrides the prefix detection.
function dtAuthHeader(token) {
  const t = String(token || '').trim()
  const mode = String(process.env.DT_API_TOKEN_TYPE || 'auto').trim().toLowerCase()
  if (mode === 'platform') return `Bearer ${t}`
  if (mode === 'classic') return `Api-Token ${t}`
  if (/^(bearer|api-token)\s/i.test(t)) return t
  return t.startsWith('dt0s') ? `Bearer ${t}` : `Api-Token ${t}`
}


const SERVICE_NAME = 'risk-management-server'
let sdk = null

function enabled() {
  return (process.env.OTEL_AUTO_INSTRUMENTATION || 'false').trim().toLowerCase() === 'true'
}

function trimSlash(url) {
  return (url || '').trim().replace(/\/+$/, '')
}

function parseHeaders(value) {
  const headers = {}
  for (const part of (value || '').split(',')) {
    const index = part.indexOf('=')
    if (index > 0) {
      const key = part.slice(0, index).trim()
      let headerValue = part.slice(index + 1).trim()
      try {
        headerValue = decodeURIComponent(headerValue)
      } catch (e) {
        // keep the raw value
      }
      if (key) {
        headers[key] = headerValue
      }
    }
  }
  return headers
}

/* Builds OTEL_RESOURCE_ATTRIBUTES (section 6.3); attributes that are already set take precedence. */
function prepareResourceAttributes() {
  const attributes = new Map()
  const add = (key, value) => {
    if (!key || value === undefined || value === null || value === '' || attributes.has(key)) {
      return
    }
    attributes.set(key, String(value))
  }

  for (const pair of (process.env.OTEL_RESOURCE_ATTRIBUTES || '').split(',')) {
    const index = pair.indexOf('=')
    if (index > 0) {
      add(pair.slice(0, index).trim(), pair.slice(index + 1).trim())
    }
  }
  add('service.version', process.env.APP_VERSION)
  add('service.namespace', 'lakeside-mutual')
  add('deployment.environment', process.env.DEPLOYMENT_ENV || 'demo')

  const dir = '/var/lib/dynatrace/enrichment'
  for (const file of ['dt_metadata.properties', 'dt_host_metadata.properties']) {
    try {
      const content = fs.readFileSync(`${dir}/${file}`, 'utf8')
      for (const line of content.split(/\r?\n/)) {
        const index = line.indexOf('=')
        if (index > 0 && !line.startsWith('#')) {
          add(line.slice(0, index).trim(), line.slice(index + 1).trim())
        }
      }
    } catch (e) {
      // file not present
    }
  }
  try {
    const json = JSON.parse(fs.readFileSync(`${dir}/dt_metadata.json`, 'utf8'))
    for (const [key, value] of Object.entries(json || {})) {
      if (typeof value !== 'object') {
        add(key, value)
      }
    }
  } catch (e) {
    // file not present
  }

  process.env.OTEL_SERVICE_NAME = process.env.OTEL_SERVICE_NAME || SERVICE_NAME
  process.env.OTEL_RESOURCE_ATTRIBUTES = Array.from(attributes.entries())
    .map(([key, value]) => `${key}=${value}`)
    .join(',')
}

/* Section 6.2: returns { target, protocol, endpoint, headers, temporality } */
function resolveTarget() {
  if (process.env.OTEL_EXPORTER_OTLP_ENDPOINT) {
    return { target: 'standard', endpoint: process.env.OTEL_EXPORTER_OTLP_ENDPOINT }
  }

  let target = (process.env.OTEL_EXPORT_TARGET || 'auto').trim().toLowerCase()
  if (target === '' || target === 'auto') {
    if (process.env.OTEL_COLLECTOR_ENDPOINT) {
      target = 'collector'
    } else if (process.env.DT_ENV_URL && process.env.DT_API_TOKEN) {
      target = 'dynatrace'
    } else {
      target = 'none'
    }
  }

  if (target === 'dynatrace') {
    if (!process.env.DT_ENV_URL || !process.env.DT_API_TOKEN) {
      logger.warn('OTEL_EXPORT_TARGET=dynatrace requires DT_ENV_URL and DT_API_TOKEN; falling back to none')
      return { target: 'none' }
    }
    return {
      target,
      protocol: 'http/protobuf',
      endpoint: `${trimSlash(process.env.DT_ENV_URL)}/api/v2/otlp`,
      headers: { Authorization: dtAuthHeader(process.env.DT_API_TOKEN) },
      temporality: 'delta',
    }
  }

  if (target === 'collector') {
    if (!process.env.OTEL_COLLECTOR_ENDPOINT) {
      logger.warn('OTEL_EXPORT_TARGET=collector requires OTEL_COLLECTOR_ENDPOINT; falling back to none')
      return { target: 'none' }
    }
    const cumulative = (process.env.OTEL_COLLECTOR_METRICS_TEMPORALITY || '').trim().toLowerCase() === 'cumulative'
    return {
      target,
      protocol: (process.env.OTEL_COLLECTOR_PROTOCOL || 'http/protobuf').trim().toLowerCase(),
      endpoint: trimSlash(process.env.OTEL_COLLECTOR_ENDPOINT),
      headers: parseHeaders(process.env.OTEL_COLLECTOR_HEADERS),
      temporality: cumulative ? 'cumulative' : 'delta',
    }
  }

  if (target !== 'none') {
    logger.warn(`Unknown OTEL_EXPORT_TARGET '${target}'; falling back to none`)
  }
  return { target: 'none' }
}

function createExporters(resolved) {
  const { AggregationTemporality, PeriodicExportingMetricReader } = require('@opentelemetry/sdk-metrics')

  if (resolved.target === 'standard') {
    // Escape hatch: the exporters read the standard OTEL_EXPORTER_OTLP_* variables themselves.
    const grpc = (process.env.OTEL_EXPORTER_OTLP_PROTOCOL || '').trim().toLowerCase() === 'grpc'
    const { OTLPTraceExporter } = require(grpc ? '@opentelemetry/exporter-trace-otlp-grpc' : '@opentelemetry/exporter-trace-otlp-proto')
    const { OTLPMetricExporter } = require(grpc ? '@opentelemetry/exporter-metrics-otlp-grpc' : '@opentelemetry/exporter-metrics-otlp-proto')
    return {
      traceExporter: new OTLPTraceExporter(),
      metricReader: new PeriodicExportingMetricReader({ exporter: new OTLPMetricExporter() }),
    }
  }

  const temporalityPreference =
    resolved.temporality === 'cumulative' ? AggregationTemporality.CUMULATIVE : AggregationTemporality.DELTA

  if (resolved.protocol === 'grpc') {
    const { OTLPTraceExporter } = require('@opentelemetry/exporter-trace-otlp-grpc')
    const { OTLPMetricExporter } = require('@opentelemetry/exporter-metrics-otlp-grpc')
    const headerString = Object.entries(resolved.headers || {})
      .map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
      .join(',')
    if (headerString) {
      process.env.OTEL_EXPORTER_OTLP_HEADERS = headerString
    }
    return {
      traceExporter: new OTLPTraceExporter({ url: resolved.endpoint }),
      metricReader: new PeriodicExportingMetricReader({
        exporter: new OTLPMetricExporter({ url: resolved.endpoint, temporalityPreference }),
      }),
    }
  }

  const { OTLPTraceExporter } = require('@opentelemetry/exporter-trace-otlp-proto')
  const { OTLPMetricExporter } = require('@opentelemetry/exporter-metrics-otlp-proto')
  return {
    traceExporter: new OTLPTraceExporter({ url: `${resolved.endpoint}/v1/traces`, headers: resolved.headers }),
    metricReader: new PeriodicExportingMetricReader({
      exporter: new OTLPMetricExporter({
        url: `${resolved.endpoint}/v1/metrics`,
        headers: resolved.headers,
        temporalityPreference,
      }),
    }),
  }
}

function start() {
  if (!enabled()) {
    return
  }

  try {
    prepareResourceAttributes()
    const resolved = resolveTarget()
    if (resolved.target === 'none') {
      logger.info(`OpenTelemetry auto-instrumentation requested for ${process.env.OTEL_SERVICE_NAME}, but OTel export is disabled (target=none)`)
      return
    }

    const { NodeSDK } = require('@opentelemetry/sdk-node')
    const { getNodeAutoInstrumentations } = require('@opentelemetry/auto-instrumentations-node')
    const { traceExporter, metricReader } = createExporters(resolved)

    sdk = new NodeSDK({
      traceExporter,
      metricReaders: [metricReader],
      // Logs are written as JSON to stdout (docs/ARCHITECTURE.md section 6.4), not exported via OTLP.
      logRecordProcessors: [],
      instrumentations: [
        getNodeAutoInstrumentations({
          '@opentelemetry/instrumentation-fs': { enabled: false },
        }),
      ],
    })
    sdk.start()
    logger.info(
      `OpenTelemetry started for ${process.env.OTEL_SERVICE_NAME}: target=${resolved.target} endpoint=${resolved.endpoint} protocol=${
        resolved.protocol || process.env.OTEL_EXPORTER_OTLP_PROTOCOL || 'default'
      }`
    )
  } catch (error) {
    logger.error(`Failed to start OpenTelemetry: ${error.message}`)
    sdk = null
  }
}

async function shutdown() {
  if (!sdk) {
    return
  }
  try {
    await sdk.shutdown()
  } catch (error) {
    logger.warn(`OpenTelemetry shutdown failed: ${error.message}`)
  }
}

start()

module.exports = { shutdown }
