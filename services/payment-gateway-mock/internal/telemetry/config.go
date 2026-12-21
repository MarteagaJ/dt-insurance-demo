// Package telemetry implements the OpenTelemetry export contract from
// docs/ARCHITECTURE.md §6.2-6.3: target resolution, OTLP exporters for traces,
// metrics and logs, resource attributes and Dynatrace enrichment.
//
// This package is duplicated (on purpose) in billing-service and
// payment-gateway-mock so each service stays its own module and build context.
package telemetry

import (
	"net/url"
	"os"
	"strings"
)

// Export targets.
const (
	TargetDynatrace = "dynatrace"
	TargetCollector = "collector"
	TargetNone      = "none"
	// TargetEnv means OTEL_EXPORTER_OTLP_ENDPOINT was set and the standard
	// OTel environment variables are respected untouched (rule 1).
	TargetEnv = "env"
)

// OTLP protocols.
const (
	ProtocolHTTP = "http/protobuf"
	ProtocolGRPC = "grpc"
)

// Metrics temporality preferences.
const (
	TemporalityDelta      = "delta"
	TemporalityCumulative = "cumulative"
	TemporalityLowMemory  = "lowmemory"
)

// ExportConfig is the resolved OTLP export configuration.
type ExportConfig struct {
	Target string
	// Endpoint is the base OTLP endpoint without the signal path, for example
	// https://abc12345.live.dynatrace.com/api/v2/otlp or http://otel-collector:4317.
	Endpoint    string
	Protocol    string
	Headers     map[string]string
	Temporality string
	// Reason explains why the target is "none" (for the startup log line).
	Reason string
}

// ResolveExportConfig applies the resolution rules of ARCHITECTURE.md §6.2.
func ResolveExportConfig() ExportConfig {
	// Rule 1: escape hatch, the standard OTel variables win.
	if ep := strings.TrimSpace(os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT")); ep != "" {
		proto := strings.ToLower(strings.TrimSpace(os.Getenv("OTEL_EXPORTER_OTLP_PROTOCOL")))
		if proto != ProtocolGRPC {
			proto = ProtocolHTTP
		}
		temp := strings.ToLower(strings.TrimSpace(os.Getenv("OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE")))
		switch temp {
		case TemporalityDelta, TemporalityLowMemory:
		default:
			temp = TemporalityCumulative // OTel specification default
		}
		return ExportConfig{Target: TargetEnv, Endpoint: ep, Protocol: proto, Temporality: temp}
	}

	target := strings.ToLower(strings.TrimSpace(os.Getenv("OTEL_EXPORT_TARGET")))
	collectorEndpoint := strings.TrimSpace(os.Getenv("OTEL_COLLECTOR_ENDPOINT"))
	dtURL := strings.TrimRight(strings.TrimSpace(os.Getenv("DT_ENV_URL")), "/")
	dtToken := strings.TrimSpace(os.Getenv("DT_API_TOKEN"))

	// Rule 2: auto resolution.
	if target == "" || target == "auto" {
		switch {
		case collectorEndpoint != "":
			target = TargetCollector
		case dtURL != "" && dtToken != "":
			target = TargetDynatrace
		default:
			return ExportConfig{Target: TargetNone, Reason: "auto: neither OTEL_COLLECTOR_ENDPOINT nor DT_ENV_URL+DT_API_TOKEN is set"}
		}
	}

	switch target {
	case TargetDynatrace: // Rule 3
		if dtURL == "" || dtToken == "" {
			return ExportConfig{Target: TargetNone, Reason: "OTEL_EXPORT_TARGET=dynatrace but DT_ENV_URL or DT_API_TOKEN is missing"}
		}
		return ExportConfig{
			Target:      TargetDynatrace,
			Endpoint:    dtURL + "/api/v2/otlp",
			Protocol:    ProtocolHTTP,
			Headers:     map[string]string{"Authorization": DTAuthHeader(dtToken)},
			Temporality: TemporalityDelta,
		}
	case TargetCollector: // Rule 4
		if collectorEndpoint == "" {
			return ExportConfig{Target: TargetNone, Reason: "OTEL_EXPORT_TARGET=collector but OTEL_COLLECTOR_ENDPOINT is missing"}
		}
		if !strings.Contains(collectorEndpoint, "://") {
			collectorEndpoint = "http://" + collectorEndpoint
		}
		proto := strings.ToLower(strings.TrimSpace(os.Getenv("OTEL_COLLECTOR_PROTOCOL")))
		if proto != ProtocolGRPC {
			proto = ProtocolHTTP
		}
		temp := TemporalityDelta
		if strings.EqualFold(strings.TrimSpace(os.Getenv("OTEL_COLLECTOR_METRICS_TEMPORALITY")), TemporalityCumulative) {
			temp = TemporalityCumulative
		}
		return ExportConfig{
			Target:      TargetCollector,
			Endpoint:    strings.TrimRight(collectorEndpoint, "/"),
			Protocol:    proto,
			Headers:     ParseHeaders(os.Getenv("OTEL_COLLECTOR_HEADERS")),
			Temporality: temp,
		}
	case TargetNone: // Rule 5
		return ExportConfig{Target: TargetNone, Reason: "OTEL_EXPORT_TARGET=none"}
	default:
		return ExportConfig{Target: TargetNone, Reason: "unknown OTEL_EXPORT_TARGET value " + target}
	}
}

// ParseHeaders parses W3C-style "key=value,key2=value2" headers. Values may be
// percent-encoded, as in OTEL_EXPORTER_OTLP_HEADERS.
func ParseHeaders(raw string) map[string]string {
	headers := map[string]string{}
	for _, part := range strings.Split(raw, ",") {
		key, value, ok := strings.Cut(part, "=")
		if !ok {
			continue
		}
		key = strings.TrimSpace(key)
		value = strings.TrimSpace(value)
		if key == "" {
			continue
		}
		if decoded, err := url.PathUnescape(value); err == nil {
			value = decoded
		}
		headers[key] = value
	}
	return headers
}

// signalURL joins the base endpoint and an OTLP/HTTP signal path such as /v1/traces.
func signalURL(base, path string) string {
	return strings.TrimRight(base, "/") + path
}

// DTAuthHeader returns the Authorization value for a Dynatrace token: classic access tokens (dt0c01...)
// use the "Api-Token" scheme, platform tokens (dt0s16...) use "Bearer". DT_API_TOKEN_TYPE=platform|classic
// overrides the prefix detection; a value that already carries a scheme is used as is.
func DTAuthHeader(token string) string {
	t := strings.TrimSpace(token)
	switch strings.ToLower(strings.TrimSpace(os.Getenv("DT_API_TOKEN_TYPE"))) {
	case "platform":
		return "Bearer " + t
	case "classic":
		return "Api-Token " + t
	}
	lt := strings.ToLower(t)
	if strings.HasPrefix(lt, "bearer ") || strings.HasPrefix(lt, "api-token ") {
		return t
	}
	if strings.HasPrefix(t, "dt0s") {
		return "Bearer " + t
	}
	return "Api-Token " + t
}
