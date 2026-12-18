'use strict';

// OpenTelemetry SDK bootstrap shared by the Node services (duplicated per service directory).
//
// * Metrics: a MeterProvider with an OTLP exporter whenever the resolved target is not `none`
//   (only when the service asks for it via enableMetrics).
// * Traces: only when OTEL_AUTO_INSTRUMENTATION=true (OneAgent covers traces otherwise). In that
//   mode a TracerProvider, context manager, W3C propagators and
//   @opentelemetry/auto-instrumentations-node are installed.
// * Without a registered SDK, calls through @opentelemetry/api are no-ops or are picked up by
//   OneAgent's OpenTelemetry support.

const api = require('@opentelemetry/api');
const log = require('./logger');
const { resolveExportConfig, buildResourceAttributes, isTrue, env } = require('./otel-config');

let started = null;

function diagText(value) {
  if (value instanceof Error) return value.message;
  if (typeof value === 'string') {
    // Some SDK components pass a JSON-serialized error; keep only its message.
    if (value.startsWith('{')) {
      try {
        const parsed = JSON.parse(value);
        if (parsed && parsed.message) return parsed.message;
      } catch {
        // not JSON
      }
    }
    return value;
  }
  if (value && typeof value === 'object' && value.message) return String(value.message);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function installDiagLogger() {
  const forward = (msg, ...args) =>
    log.warn(`otel: ${diagText(msg)}`, args.length ? { detail: args.map(diagText).join(' ') } : undefined);
  api.diag.setLogger(
    { error: forward, warn: forward, info: () => {}, debug: () => {}, verbose: () => {} },
    api.DiagLogLevel.WARN,
  );
}

function grpcMetadata(headers) {
  const { Metadata } = require('@grpc/grpc-js');
  const md = new Metadata();
  for (const [k, v] of Object.entries(headers || {})) md.set(k.toLowerCase(), v);
  return md;
}

function exporterOptions(cfg, signal) {
  if (cfg.target === 'standard-env') return {}; // exporters read OTEL_EXPORTER_OTLP_* themselves
  const opts = { url: cfg.signalUrl(signal), timeoutMillis: 10000 };
  if (cfg.protocol === 'grpc') opts.metadata = grpcMetadata(cfg.headers);
  else opts.headers = { ...(cfg.headers || {}) };
  return opts;
}

function createMetricExporter(cfg) {
  const { AggregationTemporalityPreference } = require('@opentelemetry/exporter-metrics-otlp-http');
  const opts = exporterOptions(cfg, 'metrics');
  if (cfg.temporality) {
    opts.temporalityPreference =
      cfg.temporality === 'cumulative'
        ? AggregationTemporalityPreference.CUMULATIVE
        : AggregationTemporalityPreference.DELTA;
  }
  const { OTLPMetricExporter } =
    cfg.protocol === 'grpc'
      ? require('@opentelemetry/exporter-metrics-otlp-grpc')
      : require('@opentelemetry/exporter-metrics-otlp-proto');
  return new OTLPMetricExporter(opts);
}

function createTraceExporter(cfg) {
  const { OTLPTraceExporter } =
    cfg.protocol === 'grpc'
      ? require('@opentelemetry/exporter-trace-otlp-grpc')
      : require('@opentelemetry/exporter-trace-otlp-proto');
  return new OTLPTraceExporter(exporterOptions(cfg, 'traces'));
}

/**
 * Start OTel for this process. Safe to call once; later calls return the first result.
 * @param {{serviceName: string, enableMetrics?: boolean}} options
 */
function startOtel({ serviceName, enableMetrics = false }) {
  if (started) return started;

  const cfg = resolveExportConfig();
  const autoInstrumentation = isTrue('OTEL_AUTO_INSTRUMENTATION', false);
  const shutdownHooks = [];
  started = { target: cfg.target, autoInstrumentation: false, metrics: false, shutdown: async () => {} };

  if (cfg.target === 'none') {
    log.info('OTel export disabled (target=none): no exporters installed', {
      'otel.target': 'none',
      ...(cfg.reason ? { reason: cfg.reason } : {}),
      'otel.auto_instrumentation': autoInstrumentation,
    });
    return started;
  }

  installDiagLogger();
  const { resourceFromAttributes } = require('@opentelemetry/resources');
  const resource = resourceFromAttributes(buildResourceAttributes(serviceName));

  log.info('OTel export configured', {
    'otel.target': cfg.target,
    'otel.endpoint': cfg.endpoint,
    'otel.protocol': cfg.protocol,
    'otel.metrics_temporality': cfg.temporality || env('OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE') || 'sdk default',
    'otel.header_keys': cfg.headers ? Object.keys(cfg.headers) : 'from OTEL_EXPORTER_OTLP_HEADERS',
    'otel.metrics': enableMetrics,
    'otel.auto_instrumentation': autoInstrumentation,
  });

  if (enableMetrics) {
    try {
      const { MeterProvider, PeriodicExportingMetricReader } = require('@opentelemetry/sdk-metrics');
      const reader = new PeriodicExportingMetricReader({
        exporter: createMetricExporter(cfg),
        exportIntervalMillis: Number(env('OTEL_METRIC_EXPORT_INTERVAL')) || 30000,
      });
      const meterProvider = new MeterProvider({ resource, readers: [reader] });
      api.metrics.setGlobalMeterProvider(meterProvider);
      shutdownHooks.push(() => meterProvider.shutdown());
      started.metrics = true;
    } catch (err) {
      log.error('OTel metrics setup failed; continuing without metrics', { error: err });
    }
  }

  if (autoInstrumentation) {
    try {
      const { TracerProvider, BatchSpanProcessor } = require('@opentelemetry/sdk-trace');
      const { AsyncLocalStorageContextManager } = require('@opentelemetry/context-async-hooks');
      const { CompositePropagator, W3CTraceContextPropagator, W3CBaggagePropagator } = require('@opentelemetry/core');
      const { registerInstrumentations } = require('@opentelemetry/instrumentation');
      const { getNodeAutoInstrumentations } = require('@opentelemetry/auto-instrumentations-node');

      api.context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
      api.propagation.setGlobalPropagator(
        new CompositePropagator({ propagators: [new W3CTraceContextPropagator(), new W3CBaggagePropagator()] }),
      );
      const tracerProvider = new TracerProvider({
        resource,
        spanProcessors: [new BatchSpanProcessor({ exporter: createTraceExporter(cfg) })],
      });
      api.trace.setGlobalTracerProvider(tracerProvider);
      registerInstrumentations({
        tracerProvider,
        instrumentations: [
          getNodeAutoInstrumentations({
            '@opentelemetry/instrumentation-fs': { enabled: false },
            '@opentelemetry/instrumentation-dns': { enabled: false },
            '@opentelemetry/instrumentation-net': { enabled: false },
            '@opentelemetry/instrumentation-http': {
              ignoreIncomingRequestHook: (req) => req.url === '/health',
            },
          }),
        ],
      });
      shutdownHooks.push(() => tracerProvider.shutdown());
      started.autoInstrumentation = true;
    } catch (err) {
      log.error('OTel auto-instrumentation setup failed; continuing without traces', { error: err });
    }
  }

  started.shutdown = async () => {
    await Promise.allSettled(shutdownHooks.map((fn) => fn()));
  };
  return started;
}

module.exports = { startOtel };
