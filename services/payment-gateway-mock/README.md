# payment-gateway-mock

Go 1.23 (`net/http`) simulation of a third-party card/ACH payment gateway, called by
[`billing-service`](../billing-service). Port **8250**. It is the "slow or failing external dependency" in the demo:
it enacts the `billing.gatewayLatency` and `billing.gatewayFailures` problem patterns.
See [`docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md) for the full service contract.

## API

| Method | Path | Body | Result |
|---|---|---|---|
| `POST` | `/v1/charges` | `{amount, currency?, method?, customerId?, reference?}` | `200 {id: "ch_…", status: "succeeded", amount, currency, processedAt}` |
| `POST` | `/v1/payouts` | `{amount, currency?, customerId?, reference?}` | `200 {id: "po_…", status: "succeeded", amount, currency, processedAt}` |
| `GET` | `/health` | | `200 {"status":"ok"}` |

* Every charge or payout waits a realistic **50-250 ms** (random jitter) before answering.
* Invalid JSON or a non-positive `amount` returns `400` with `status: "failed"` and an `error` message.
* An injected failure returns `503 {id, status: "failed", amount, currency, processedAt, error}`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8250` | Listen port |
| `FLAG_SERVICE_URL` / `FLAG_POLL_INTERVAL_SECONDS` | `http://feature-flag-service:8200` / `5` | Feature-flag client |
| `APP_VERSION` / `DEPLOYMENT_ENV` | `dev` / `demo` | `service.version` / `deployment.environment` |
| `LOG_FORMAT` | `json` | `json` or `text` |
| `DT_ENV_URL`, `DT_API_TOKEN`, `OTEL_*` | | See [Observability](#observability) |

## Feature flags

The client polls `GET {FLAG_SERVICE_URL}/api/flags` in the background and fails open (every flag off when the flag service
is unreachable). Each state change is logged as `feature flag <key> changed: enabled=<bool> params=<json>`.

| Flag | Params (default) | Effect |
|---|---|---|
| `billing.gatewayLatency` | `delayMs` (4000) | Adds `delayMs` to every charge and payout. billing-service's 10 s client timeout turns very large values into `502`s. |
| `billing.gatewayFailures` | `percent` (40) | Answers `503` for `percent`% of charges and payouts. billing-service returns `502` for them. |

When a pattern is active for a request, the server span gets `feature_flag.key=<key>` and a WARN log line is written.
If both flags are on, `feature_flag.key` holds the flag that decided the outcome (failures first) and `feature_flag.keys` lists both.

## Observability

Code lives in `internal/telemetry` (a copy of billing-service's package, so each service is its own module and build context).

* **Export target**: the ARCHITECTURE.md §6.2 rules: `OTEL_EXPORTER_OTLP_ENDPOINT` escape hatch, else `OTEL_EXPORT_TARGET` =
  `auto` | `dynatrace` | `collector` | `none`, Dynatrace `Bearer` (platform token) / `Api-Token` (classic) header, collector headers and protocol, delta temporality.
  The resolved target and endpoint are logged once at startup. The token is never logged.
* **Resource**: `service.name=payment-gateway-mock`, `service.version`, `service.namespace=lakeside-mutual`,
  `deployment.environment`, `OTEL_RESOURCE_ATTRIBUTES` and the Dynatrace enrichment files when present.
* **Traces**: `otelhttp.NewHandler` (span names `POST /v1/charges` and `POST /v1/payouts`, `/health` filtered out). Incoming
  W3C trace context from billing-service is continued, so one trace spans billing-service → payment-gateway-mock.
* **Metrics**: the standard `otelhttp` HTTP server metrics (no custom metrics).
* **Logs**: `log/slog` JSON on stdout with `trace_id` and `span_id`, plus the OTel log bridge (`otelslog`) when the target is not `none`.

### OneAgent and OpenTelemetry

OneAgent can auto-instrument this binary, because it is built with `CGO_ENABLED=1` (dynamically linked) and is not stripped.
This service, however, ships OpenTelemetry instrumentation as its primary signal source. To avoid duplicate traces when
OneAgent is injected, either set `OTEL_EXPORT_TARGET=none` or keep OTel and disable OneAgent's Go instrumentation for this
process group.

## Build and run

```bash
docker build -t payment-gateway-mock .
docker run --rm -p 8250:8250 payment-gateway-mock
curl -s localhost:8250/v1/charges -d '{"amount":129.5,"currency":"CHF","method":"card"}'
```

`go.sum` is not committed: the Dockerfile runs `go mod tidy` before `go build`. Locally, run `go mod tidy` once before `go run .`.
