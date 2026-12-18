package telemetry

import (
	"bufio"
	"encoding/json"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"

	"go.opentelemetry.io/otel/attribute"
)

// EnrichmentDir is where OneAgent / the Dynatrace Operator writes metadata files.
const EnrichmentDir = "/var/lib/dynatrace/enrichment"

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

// serviceAttributes returns the base resource attributes from §6.3.
func serviceAttributes(serviceName string) []attribute.KeyValue {
	return []attribute.KeyValue{
		attribute.String("service.name", serviceName),
		attribute.String("service.version", envOr("APP_VERSION", "dev")),
		attribute.String("service.namespace", "lakeside-mutual"),
		attribute.String("deployment.environment", envOr("DEPLOYMENT_ENV", "demo")),
	}
}

// dynatraceEnrichment reads the Dynatrace enrichment files when present.
func dynatraceEnrichment(logger *slog.Logger) []attribute.KeyValue {
	values := map[string]string{}
	for _, name := range []string{"dt_metadata.properties", "dt_host_metadata.properties"} {
		readProperties(filepath.Join(EnrichmentDir, name), values)
	}
	readJSONMetadata(filepath.Join(EnrichmentDir, "dt_metadata.json"), values)
	if len(values) == 0 {
		return nil
	}

	keys := make([]string, 0, len(values))
	for k := range values {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	attrs := make([]attribute.KeyValue, 0, len(keys))
	for _, k := range keys {
		attrs = append(attrs, attribute.String(k, values[k]))
	}
	logger.Info("merged Dynatrace enrichment metadata into the OTel resource", "attributes", len(attrs))
	return attrs
}

func readProperties(path string, into map[string]string) {
	f, err := os.Open(path)
	if err != nil {
		return
	}
	defer f.Close()
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		key, value, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		key = strings.TrimSpace(key)
		if key != "" {
			into[key] = strings.TrimSpace(value)
		}
	}
}

func readJSONMetadata(path string, into map[string]string) {
	data, err := os.ReadFile(path)
	if err != nil {
		return
	}
	var raw map[string]any
	if err := json.Unmarshal(data, &raw); err != nil {
		return
	}
	for k, v := range raw {
		switch val := v.(type) {
		case string:
			into[k] = val
		case float64:
			into[k] = strconv.FormatFloat(val, 'f', -1, 64)
		case bool:
			into[k] = strconv.FormatBool(val)
		case nil:
			// skip
		default:
			if b, err := json.Marshal(val); err == nil {
				into[k] = string(b)
			} else {
				into[k] = fmt.Sprint(val)
			}
		}
	}
}
