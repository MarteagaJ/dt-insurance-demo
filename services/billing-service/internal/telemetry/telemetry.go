package telemetry

import (
	"context"
	"errors"
	"fmt"
	"log/slog"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/exporters/otlp/otlplog/otlploggrpc"
	"go.opentelemetry.io/otel/exporters/otlp/otlplog/otlploghttp"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetricgrpc"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetrichttp"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/log/global"
	"go.opentelemetry.io/otel/propagation"
	sdklog "go.opentelemetry.io/otel/sdk/log"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// Telemetry holds the configured providers.
type Telemetry struct {
	Config ExportConfig
	// LoggerProvider is nil when export is disabled.
	LoggerProvider *sdklog.LoggerProvider
	shutdown       []func(context.Context) error
}

// Setup resolves the export target and installs global tracer, meter and
// logger providers. With target "none" nothing is installed, so the global
// no-op providers stay in place. logger must write to stdout only (it is also
// used as the OTel error handler, so it must not feed back into the OTel log
// pipeline). The returned *Telemetry is never nil.
func Setup(ctx context.Context, serviceName string, logger *slog.Logger) (*Telemetry, error) {
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(
		propagation.TraceContext{}, propagation.Baggage{}))

	cfg := ResolveExportConfig()
	t := &Telemetry{Config: cfg}

	if cfg.Target == TargetNone {
		logger.Info("OpenTelemetry export disabled, using no-op providers",
			"otel.target", cfg.Target, "reason", cfg.Reason)
		return t, nil
	}

	otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) {
		logger.Warn("OpenTelemetry export error", "error", err.Error())
	}))

	res := buildResource(ctx, serviceName, logger)

	traceExporter, err := newTraceExporter(ctx, cfg)
	if err != nil {
		return t, fmt.Errorf("create OTLP trace exporter: %w", err)
	}
	tp := sdktrace.NewTracerProvider(
		sdktrace.WithBatcher(traceExporter),
		sdktrace.WithResource(res),
	)
	otel.SetTracerProvider(tp)
	t.shutdown = append(t.shutdown, tp.Shutdown)

	metricExporter, err := newMetricExporter(ctx, cfg)
	if err != nil {
		return t, fmt.Errorf("create OTLP metric exporter: %w", err)
	}
	mp := sdkmetric.NewMeterProvider(
		sdkmetric.WithReader(sdkmetric.NewPeriodicReader(metricExporter)),
		sdkmetric.WithResource(res),
	)
	otel.SetMeterProvider(mp)
	t.shutdown = append(t.shutdown, mp.Shutdown)

	logExporter, err := newLogExporter(ctx, cfg)
	if err != nil {
		return t, fmt.Errorf("create OTLP log exporter: %w", err)
	}
	lp := sdklog.NewLoggerProvider(
		sdklog.WithProcessor(sdklog.NewBatchProcessor(logExporter)),
		sdklog.WithResource(res),
	)
	global.SetLoggerProvider(lp)
	t.LoggerProvider = lp
	t.shutdown = append(t.shutdown, lp.Shutdown)

	// Rule 6: log target and endpoint once. Headers (the token) are never logged.
	logger.Info("OpenTelemetry export configured",
		"otel.target", cfg.Target,
		"otel.endpoint", cfg.Endpoint,
		"otel.protocol", cfg.Protocol,
		"otel.metrics.temporality", cfg.Temporality)
	return t, nil
}

// Shutdown flushes and stops all providers.
func (t *Telemetry) Shutdown(ctx context.Context) error {
	if t == nil {
		return nil
	}
	var errs []error
	for i := len(t.shutdown) - 1; i >= 0; i-- {
		if err := t.shutdown[i](ctx); err != nil {
			errs = append(errs, err)
		}
	}
	return errors.Join(errs...)
}

func newTraceExporter(ctx context.Context, cfg ExportConfig) (sdktrace.SpanExporter, error) {
	if cfg.Protocol == ProtocolGRPC {
		var opts []otlptracegrpc.Option
		if cfg.Target != TargetEnv {
			opts = append(opts, otlptracegrpc.WithEndpointURL(cfg.Endpoint))
			if len(cfg.Headers) > 0 {
				opts = append(opts, otlptracegrpc.WithHeaders(cfg.Headers))
			}
		}
		return otlptracegrpc.New(ctx, opts...)
	}
	var opts []otlptracehttp.Option
	if cfg.Target != TargetEnv {
		opts = append(opts, otlptracehttp.WithEndpointURL(signalURL(cfg.Endpoint, "/v1/traces")))
		if len(cfg.Headers) > 0 {
			opts = append(opts, otlptracehttp.WithHeaders(cfg.Headers))
		}
	}
	return otlptracehttp.New(ctx, opts...)
}

func newMetricExporter(ctx context.Context, cfg ExportConfig) (sdkmetric.Exporter, error) {
	selector := temporalitySelector(cfg.Temporality)
	if cfg.Protocol == ProtocolGRPC {
		opts := []otlpmetricgrpc.Option{otlpmetricgrpc.WithTemporalitySelector(selector)}
		if cfg.Target != TargetEnv {
			opts = append(opts, otlpmetricgrpc.WithEndpointURL(cfg.Endpoint))
			if len(cfg.Headers) > 0 {
				opts = append(opts, otlpmetricgrpc.WithHeaders(cfg.Headers))
			}
		}
		return otlpmetricgrpc.New(ctx, opts...)
	}
	opts := []otlpmetrichttp.Option{otlpmetrichttp.WithTemporalitySelector(selector)}
	if cfg.Target != TargetEnv {
		opts = append(opts, otlpmetrichttp.WithEndpointURL(signalURL(cfg.Endpoint, "/v1/metrics")))
		if len(cfg.Headers) > 0 {
			opts = append(opts, otlpmetrichttp.WithHeaders(cfg.Headers))
		}
	}
	return otlpmetrichttp.New(ctx, opts...)
}

func newLogExporter(ctx context.Context, cfg ExportConfig) (sdklog.Exporter, error) {
	if cfg.Protocol == ProtocolGRPC {
		var opts []otlploggrpc.Option
		if cfg.Target != TargetEnv {
			opts = append(opts, otlploggrpc.WithEndpointURL(cfg.Endpoint))
			if len(cfg.Headers) > 0 {
				opts = append(opts, otlploggrpc.WithHeaders(cfg.Headers))
			}
		}
		return otlploggrpc.New(ctx, opts...)
	}
	var opts []otlploghttp.Option
	if cfg.Target != TargetEnv {
		opts = append(opts, otlploghttp.WithEndpointURL(signalURL(cfg.Endpoint, "/v1/logs")))
		if len(cfg.Headers) > 0 {
			opts = append(opts, otlploghttp.WithHeaders(cfg.Headers))
		}
	}
	return otlploghttp.New(ctx, opts...)
}

// temporalitySelector maps a preference to a selector. "delta" follows the
// OTel specification's delta preference: counters and histograms are delta,
// up-down counters stay cumulative (Dynatrace requires delta for monotonic
// sums and histograms).
func temporalitySelector(pref string) sdkmetric.TemporalitySelector {
	switch pref {
	case TemporalityDelta:
		return func(kind sdkmetric.InstrumentKind) metricdata.Temporality {
			switch kind {
			case sdkmetric.InstrumentKindUpDownCounter, sdkmetric.InstrumentKindObservableUpDownCounter:
				return metricdata.CumulativeTemporality
			default:
				return metricdata.DeltaTemporality
			}
		}
	case TemporalityLowMemory:
		return func(kind sdkmetric.InstrumentKind) metricdata.Temporality {
			switch kind {
			case sdkmetric.InstrumentKindCounter, sdkmetric.InstrumentKindHistogram:
				return metricdata.DeltaTemporality
			default:
				return metricdata.CumulativeTemporality
			}
		}
	default:
		return sdkmetric.DefaultTemporalitySelector
	}
}

// buildResource creates the resource described in ARCHITECTURE.md §6.3.
// Later detectors override earlier ones.
func buildResource(ctx context.Context, serviceName string, logger *slog.Logger) *resource.Resource {
	base := serviceAttributes(serviceName)
	res, err := resource.New(ctx,
		resource.WithTelemetrySDK(),
		resource.WithHost(),
		resource.WithProcessPID(),
		resource.WithProcessRuntimeName(),
		resource.WithProcessRuntimeVersion(),
		resource.WithAttributes(base...),
		resource.WithFromEnv(), // OTEL_RESOURCE_ATTRIBUTES and OTEL_SERVICE_NAME
		resource.WithAttributes(dynatraceEnrichment(logger)...),
	)
	if err != nil {
		logger.Warn("OpenTelemetry resource detection was partial", "error", err.Error())
	}
	if res == nil {
		res = resource.NewSchemaless(base...)
	}
	return res
}
