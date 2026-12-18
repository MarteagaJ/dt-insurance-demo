/*
Minimal logger. LOG_FORMAT=json writes one JSON object per line to stdout (with trace_id/span_id when an
OpenTelemetry span is active); anything else writes plain text lines.
*/
const SERVICE_NAME = 'risk-management-server'
const jsonFormat = (process.env.LOG_FORMAT || 'text').trim().toLowerCase() === 'json'

let otelApi = null
try {
  otelApi = require('@opentelemetry/api')
} catch (e) {
  otelApi = null
}

function traceContext() {
  if (!otelApi) {
    return {}
  }
  try {
    const span = otelApi.trace.getActiveSpan()
    if (!span) {
      return {}
    }
    const ctx = span.spanContext()
    if (!ctx || !otelApi.isSpanContextValid(ctx)) {
      return {}
    }
    return { trace_id: ctx.traceId, span_id: ctx.spanId }
  } catch (e) {
    return {}
  }
}

function formatArg(arg) {
  if (arg instanceof Error) {
    return arg.stack || arg.message
  }
  if (typeof arg === 'string') {
    return arg
  }
  try {
    return JSON.stringify(arg)
  } catch (e) {
    return String(arg)
  }
}

function write(level, args) {
  const message = args.map(formatArg).join(' ')
  const timestamp = new Date().toISOString()
  const stream = process.stdout
  if (jsonFormat) {
    const entry = Object.assign(
      {
        timestamp,
        level,
        'service.name': SERVICE_NAME,
        'service.version': process.env.APP_VERSION || 'unknown',
        'deployment.environment': process.env.DEPLOYMENT_ENV || 'demo',
        message,
      },
      traceContext()
    )
    stream.write(JSON.stringify(entry) + '\n')
  } else {
    stream.write(`[${timestamp}] ${level} ${message}\n`)
  }
}

module.exports = {
  debug: (...args) => {
    if ((process.env.LOG_LEVEL || '').toLowerCase() === 'debug') {
      write('DEBUG', args)
    }
  },
  info: (...args) => write('INFO', args),
  warn: (...args) => write('WARN', args),
  error: (...args) => write('ERROR', args),
}
