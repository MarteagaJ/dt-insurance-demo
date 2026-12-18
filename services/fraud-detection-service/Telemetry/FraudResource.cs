using System.Text.Json;
using OpenTelemetry.Resources;

namespace LakesideMutual.Fraud.Telemetry;

/// <summary>Resource attributes from docs/ARCHITECTURE.md §6.3.</summary>
public static class FraudResource
{
    public const string ServiceName = "fraud-detection-service";
    private const string EnrichmentDir = "/var/lib/dynatrace/enrichment";

    public static string ServiceVersion => Env("APP_VERSION") ?? "dev";

    public static void Configure(ResourceBuilder resource)
    {
        resource
            .AddService(serviceName: ServiceName, serviceNamespace: "lakeside-mutual", serviceVersion: ServiceVersion)
            .AddAttributes(new Dictionary<string, object>
            {
                ["deployment.environment"] = Env("DEPLOYMENT_ENV") ?? "demo",
            })
            // OTEL_RESOURCE_ATTRIBUTES is merged last so it can override the defaults above.
            .AddEnvironmentVariableDetector()
            .AddAttributes(ReadDynatraceEnrichment());
    }

    /// <summary>Reads the Dynatrace enrichment files when they exist.</summary>
    public static Dictionary<string, object> ReadDynatraceEnrichment()
    {
        var values = new Dictionary<string, object>(StringComparer.Ordinal);

        foreach (var name in new[] { "dt_metadata.properties", "dt_host_metadata.properties" })
        {
            var path = Path.Combine(EnrichmentDir, name);
            try
            {
                if (!File.Exists(path))
                {
                    continue;
                }

                foreach (var raw in File.ReadAllLines(path))
                {
                    var line = raw.Trim();
                    if (line.Length == 0 || line.StartsWith('#'))
                    {
                        continue;
                    }

                    var idx = line.IndexOf('=');
                    if (idx <= 0)
                    {
                        continue;
                    }

                    values[line[..idx].Trim()] = line[(idx + 1)..].Trim();
                }
            }
            catch (Exception)
            {
                // Enrichment is best effort.
            }
        }

        var jsonPath = Path.Combine(EnrichmentDir, "dt_metadata.json");
        try
        {
            if (File.Exists(jsonPath))
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(jsonPath));
                if (doc.RootElement.ValueKind == JsonValueKind.Object)
                {
                    foreach (var prop in doc.RootElement.EnumerateObject())
                    {
                        switch (prop.Value.ValueKind)
                        {
                            case JsonValueKind.String:
                                values[prop.Name] = prop.Value.GetString() ?? string.Empty;
                                break;
                            case JsonValueKind.True:
                                values[prop.Name] = true;
                                break;
                            case JsonValueKind.False:
                                values[prop.Name] = false;
                                break;
                            case JsonValueKind.Null:
                            case JsonValueKind.Undefined:
                                break;
                            default:
                                values[prop.Name] = prop.Value.GetRawText();
                                break;
                        }
                    }
                }
            }
        }
        catch (Exception)
        {
            // Enrichment is best effort.
        }

        return values;
    }

    private static string? Env(string name)
    {
        var value = Environment.GetEnvironmentVariable(name);
        return string.IsNullOrWhiteSpace(value) ? null : value.Trim();
    }
}
