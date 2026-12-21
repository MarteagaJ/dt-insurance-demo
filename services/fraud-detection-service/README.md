# fraud-detection-service

.NET 8 ASP.NET Core minimal API that scores insurance claims for fraud. claims-service calls it for every new claim
and auto-approves claims that score below `FRAUD_APPROVAL_THRESHOLD` (0.7). Port **8230**.
See [`docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md) for the full service contract.

## API

| Method | Path | Body | Result |
|---|---|---|---|
| `POST` | `/api/fraud/score` | `{claimId, customerId, policyId, claimType, amount, description}` | `200 {claimId, score, decision, reasons[]}` |
| `GET` | `/health` | | `200 {"status":"ok"}` |

`decision` is `approve` (score < 0.7), `review` (0.7-0.9) or `reject` (> 0.9). A negative `amount` returns `400`.

### Scoring heuristic

A deterministic-but-varied "model" (`Scoring/FraudScorer.cs`):

* **Amount vs. claim type**: thresholds `auto` 15,000, `home` 50,000, `life` 250,000, `health` 20,000, others 25,000.
  The contribution grows with the amount/threshold ratio (up to 0.55) and adds a reason when the threshold is exceeded.
* **Keywords** in the description (`stolen`, `cash only`, `no witnesses`, `total loss`, `urgent`, `abroad`, …), capped at 0.35.
* **Stable per-customer risk**: an FNV-1a hash of `customerId` adds 0-0.25, the same for every claim of that customer.
* **Small signals**: sparse descriptions and round amounts (+0.05 each).
* **Noise**: ±0.04, so identical claims do not always score the same.

Most everyday claims are approved; large claims with suspicious wording from "risky" customers go to review or are rejected.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `ASPNETCORE_URLS` | `http://+:8230` | Listen address (set in the Dockerfile; the app falls back to 8230 when nothing is set) |
| `FLAG_SERVICE_URL` / `FLAG_POLL_INTERVAL_SECONDS` | `http://feature-flag-service:8200` / `5` | Feature-flag client |
| `APP_VERSION` / `DEPLOYMENT_ENV` | `dev` / `demo` | `service.version` / `deployment.environment` |
| `LOG_FORMAT` | `json` | `json` (`AddJsonConsole`) or `text` (`AddSimpleConsole`) |
| `OTEL_AUTO_INSTRUMENTATION` | `false` | `true` enables OTel tracing (ASP.NET Core + HttpClient instrumentation) |
| `DT_ENV_URL`, `DT_API_TOKEN`, `OTEL_*` | | See [Observability](#observability) |

## Feature flags

A `BackgroundService` (`Flags/FlagClient.cs`) polls `GET {FLAG_SERVICE_URL}/api/flags` with `HttpClient` and fails open
(every flag off when the flag service is unreachable). Each state change is logged as
`feature flag <key> changed: enabled=<bool> params=<json>`.

| Flag | Params (default) | Effect |
|---|---|---|
| `fraud.slowScoring` | `delayMs` (2000) | A CPU-bound loop (`delayMs`/4, clamped to 100-1500 ms of CPU) followed by an extra `delayMs` delay |
| `fraud.exceptionStorm` | `percent` (25) | Throws and catches 5-12 `FraudModelException`s per request; `percent`% of requests let one escape unhandled, so ASP.NET Core answers `500` |

When a pattern runs, `feature_flag.key=<key>` is set on `Activity.Current` (and on the request activity when the current one is
the service's own `fraud.score.model` span), and a WARN line is logged.

## Observability

* **Export target** (`Telemetry/OtelExportConfig.cs`, ARCHITECTURE.md §6.2): when `OTEL_EXPORTER_OTLP_ENDPOINT` is set the OTLP
  exporter reads the standard `OTEL_EXPORTER_OTLP_*` variables untouched. Otherwise `OTEL_EXPORT_TARGET` = `auto` (default) |
  `dynatrace` | `collector` | `none`:
  * `dynatrace`: `{DT_ENV_URL}/api/v2/otlp/v1/{metrics,traces}`, `OtlpExportProtocol.HttpProtobuf`,
    header `Authorization=Bearer …` (platform token) or `Api-Token …` (classic), `MetricReaderOptions.TemporalityPreference = Delta`.
  * `collector`: `OTEL_COLLECTOR_ENDPOINT`, `OTEL_COLLECTOR_PROTOCOL` (`http/protobuf` or `grpc`), `OTEL_COLLECTOR_HEADERS`,
    delta temporality unless `OTEL_COLLECTOR_METRICS_TEMPORALITY=cumulative`.
  * `none`: no OpenTelemetry SDK is registered.
  * The target and endpoint are logged once at startup. The token is never logged.
* **Resource**: `service.name=fraud-detection-service`, `service.version`, `service.namespace=lakeside-mutual`,
  `deployment.environment`, `OTEL_RESOURCE_ATTRIBUTES`, and the Dynatrace enrichment files in `/var/lib/dynatrace/enrichment/`.
* **Metrics** (meter `LakesideMutual.Fraud`, exported whenever the target is not `none`):

  | Metric | Type | Attributes |
  |---|---|---|
  | `fraud.score` | histogram (buckets 0.1 … 1.0) | `claim_type`, `decision` |
  | `fraud.decisions` | counter | `claim_type`, `decision` |

  With `OTEL_AUTO_INSTRUMENTATION=true` the ASP.NET Core and HttpClient metrics are exported as well.
* **Traces**: OneAgent by default. With `OTEL_AUTO_INSTRUMENTATION=true` (and a target other than `none`), OTel exports
  ASP.NET Core and HttpClient spans plus the `fraud.score.model` span from the `LakesideMutual.Fraud` ActivitySource.
  `/health` and the flag polling are not traced.
* **Logs**: `ILogger` JSON console (`AddJsonConsole`) with scopes; scopes carry `TraceId`/`SpanId` when an activity is active,
  plus `claim.id`, `customer.id` and `policy.id` for scoring requests.

### OneAgent and OpenTelemetry

By default OneAgent instruments the process and produces the traces, while this service only exports its custom metrics
through OTel, so nothing is duplicated. Set `OTEL_AUTO_INSTRUMENTATION=true` only where OneAgent is not injected (an
"OTel-only" environment); with both active you would get two traces per request.

## Build and run

```bash
docker build -t fraud-detection-service .
docker run --rm -p 8230:8230 fraud-detection-service
curl -s localhost:8230/api/fraud/score -H 'Content-Type: application/json' \
  -d '{"claimId":"c-1","customerId":"rgpp0wkpec","policyId":"fvo5pkqerr","claimType":"auto","amount":4200,"description":"Rear-ended at a traffic light"}'
```

Locally: `dotnet run` (listens on http://localhost:8230).
