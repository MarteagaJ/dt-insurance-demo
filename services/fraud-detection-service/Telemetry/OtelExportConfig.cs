using OpenTelemetry.Exporter;
using OpenTelemetry.Metrics;

namespace LakesideMutual.Fraud.Telemetry;

/// <summary>OTLP signal, used to pick the OTLP/HTTP path.</summary>
public enum OtlpSignal
{
    Traces,
    Metrics,
}

/// <summary>
/// Resolved OTLP export configuration, following the rules in docs/ARCHITECTURE.md §6.2.
/// </summary>
public sealed class OtelExportConfig
{
    public const string TargetDynatrace = "dynatrace";
    public const string TargetCollector = "collector";
    public const string TargetNone = "none";

    /// <summary>OTEL_EXPORTER_OTLP_ENDPOINT is set: the standard OTel variables are used untouched.</summary>
    public const string TargetEnv = "env";

    public string Target { get; private init; } = TargetNone;

    /// <summary>Base endpoint without the signal path.</summary>
    public string? Endpoint { get; private init; }

    public OtlpExportProtocol Protocol { get; private init; } = OtlpExportProtocol.HttpProtobuf;

    /// <summary>W3C-style "key=value,key2=value2" headers. Never logged.</summary>
    public string? Headers { get; private init; }

    /// <summary>Null means "leave the SDK default / environment variable in charge".</summary>
    public MetricReaderTemporalityPreference? Temporality { get; private init; }

    /// <summary>Why the target is "none" (startup log only).</summary>
    public string? Reason { get; private init; }

    public bool Enabled => Target != TargetNone;

    public string ProtocolName => Protocol == OtlpExportProtocol.Grpc ? "grpc" : "http/protobuf";

    public static OtelExportConfig Resolve()
    {
        // Rule 1: escape hatch. The OTLP exporter reads OTEL_EXPORTER_OTLP_* itself
        // (endpoint, protocol, headers, temporality preference).
        var standardEndpoint = Env("OTEL_EXPORTER_OTLP_ENDPOINT");
        if (standardEndpoint is not null)
        {
            var protocol = string.Equals(Env("OTEL_EXPORTER_OTLP_PROTOCOL"), "grpc", StringComparison.OrdinalIgnoreCase)
                ? OtlpExportProtocol.Grpc
                : OtlpExportProtocol.HttpProtobuf;
            return new OtelExportConfig { Target = TargetEnv, Endpoint = standardEndpoint, Protocol = protocol };
        }

        var target = Env("OTEL_EXPORT_TARGET")?.ToLowerInvariant();
        var collectorEndpoint = Env("OTEL_COLLECTOR_ENDPOINT");
        var dtUrl = Env("DT_ENV_URL")?.TrimEnd('/');
        var dtToken = Env("DT_API_TOKEN");

        // Rule 2: auto resolution.
        if (target is null or "auto")
        {
            if (collectorEndpoint is not null)
            {
                target = TargetCollector;
            }
            else if (dtUrl is not null && dtToken is not null)
            {
                target = TargetDynatrace;
            }
            else
            {
                return None("auto: neither OTEL_COLLECTOR_ENDPOINT nor DT_ENV_URL+DT_API_TOKEN is set");
            }
        }

        switch (target)
        {
            case TargetDynatrace: // Rule 3
                if (dtUrl is null || dtToken is null)
                {
                    return None("OTEL_EXPORT_TARGET=dynatrace but DT_ENV_URL or DT_API_TOKEN is missing");
                }

                return new OtelExportConfig
                {
                    Target = TargetDynatrace,
                    Endpoint = dtUrl + "/api/v2/otlp",
                    Protocol = OtlpExportProtocol.HttpProtobuf,
                    Headers = "Authorization=" + DtAuthHeader(dtToken),
                    Temporality = MetricReaderTemporalityPreference.Delta,
                };

            case TargetCollector: // Rule 4
                if (collectorEndpoint is null)
                {
                    return None("OTEL_EXPORT_TARGET=collector but OTEL_COLLECTOR_ENDPOINT is missing");
                }

                if (!collectorEndpoint.Contains("://", StringComparison.Ordinal))
                {
                    collectorEndpoint = "http://" + collectorEndpoint;
                }

                var collectorProtocol = string.Equals(Env("OTEL_COLLECTOR_PROTOCOL"), "grpc", StringComparison.OrdinalIgnoreCase)
                    ? OtlpExportProtocol.Grpc
                    : OtlpExportProtocol.HttpProtobuf;
                var temporality = string.Equals(Env("OTEL_COLLECTOR_METRICS_TEMPORALITY"), "cumulative", StringComparison.OrdinalIgnoreCase)
                    ? MetricReaderTemporalityPreference.Cumulative
                    : MetricReaderTemporalityPreference.Delta;

                return new OtelExportConfig
                {
                    Target = TargetCollector,
                    Endpoint = collectorEndpoint.TrimEnd('/'),
                    Protocol = collectorProtocol,
                    Headers = Env("OTEL_COLLECTOR_HEADERS"),
                    Temporality = temporality,
                };

            case TargetNone: // Rule 5
                return None("OTEL_EXPORT_TARGET=none");

            default:
                return None($"unknown OTEL_EXPORT_TARGET value '{target}'");
        }
    }

    /// <summary>Applies the resolved endpoint, protocol and headers to an OTLP exporter.</summary>
    public void Apply(OtlpExporterOptions options, OtlpSignal signal)
    {
        if (Target == TargetEnv || Endpoint is null)
        {
            return; // the exporter reads the standard environment variables itself
        }

        options.Protocol = Protocol;
        // OTLP/HTTP: an explicitly set endpoint is used as-is, so the signal path must be appended.
        // gRPC: the base endpoint (scheme://host:port) is used.
        options.Endpoint = Protocol == OtlpExportProtocol.Grpc
            ? new Uri(Endpoint)
            : new Uri(Endpoint + (signal == OtlpSignal.Traces ? "/v1/traces" : "/v1/metrics"));
        if (!string.IsNullOrEmpty(Headers))
        {
            options.Headers = Headers;
        }
    }

    /// <summary>
    /// Authorization value for a Dynatrace token: classic access tokens (dt0c01...) use the "Api-Token"
    /// scheme, platform tokens (dt0s16...) use "Bearer". DT_API_TOKEN_TYPE=platform|classic overrides
    /// the prefix detection; a value that already carries a scheme is used as is.
    /// </summary>
    public static string DtAuthHeader(string token)
    {
        var t = (token ?? string.Empty).Trim();
        var mode = (Environment.GetEnvironmentVariable("DT_API_TOKEN_TYPE") ?? "auto").Trim().ToLowerInvariant();
        if (mode == "platform") return "Bearer " + t;
        if (mode == "classic") return "Api-Token " + t;
        if (t.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase) ||
            t.StartsWith("Api-Token ", StringComparison.OrdinalIgnoreCase)) return t;
        return (t.StartsWith("dt0s", StringComparison.Ordinal) ? "Bearer " : "Api-Token ") + t;
    }

    private static OtelExportConfig None(string reason) => new() { Target = TargetNone, Reason = reason };

    private static string? Env(string name)
    {
        var value = Environment.GetEnvironmentVariable(name);
        return string.IsNullOrWhiteSpace(value) ? null : value.Trim();
    }
}
