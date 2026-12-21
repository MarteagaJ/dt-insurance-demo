# quote-rating-service

Premium rating engine for Lakeside Mutual. It serves the customer portal's **instant estimate** (the highest-volume
path in the demo) and the full **rating** that policy-management-backend calls when it answers quote requests
automatically (`docs/ARCHITECTURE.md` §4).

- Node.js 22 / Express, port **8210**
- Reached through `web-gateway` at `/api/quotes/` (path passed through unchanged)
- Problem pattern: `quote.cpuSpike`

## API

### `GET /api/quotes/estimate`

Query: `product` (`auto|home|life|health`, or `insuranceType`), `age`, `postalCode`, `coverage` (alias `coverageAmount`),
optional `deductible`, `existingPolicies`.

```bash
curl 'localhost:8210/api/quotes/estimate?product=auto&age=35&postalCode=8640'
```

### `POST /api/quotes/rate`

```json
{ "customerId": "rgpp0wkpec", "product": "home", "insuranceType": "Home Insurance",
  "coverageAmount": 400000, "deductible": 1000, "age": 42, "postalCode": "8640", "existingPolicies": 1 }
```

All fields are optional except a product: give `product` or a Lakeside `insuranceType`. When `customerId` is given and
`age` or `postalCode` is missing, the service looks the customer up in customer-core (see below).

### Response (both endpoints)

```json
{
  "quoteId": "Q-0b6f…",
  "product": "auto",
  "insuranceType": "Car Insurance",
  "monthlyPremium": 61.0,
  "annualPremium": 717.6,
  "currency": "CHF",
  "riskScore": 0.4792,
  "riskBand": "medium",
  "coverageAmount": 50000, "deductible": 500, "age": 35, "ageBand": "30-44", "territory": "T8",
  "factors": [
    { "name": "baseRate", "value": 780, "factor": 1, "description": "Annual base rate for Car Insurance at CHF 50,000 coverage" },
    { "name": "coverageAmount", "value": 50000, "factor": 1, "description": "…" },
    { "name": "ageBand", "value": "30-44", "factor": 1, "description": "Applicant age 35 (band 30-44)" },
    { "name": "territory", "value": "T8 Small towns", "factor": 0.92, "description": "Postal code 8640 is in territory T8 (Small towns)" },
    { "name": "deductibleCredit", "value": 500, "factor": 1, "description": "…" },
    { "name": "multiPolicyDiscount", "value": 0, "factor": 1, "description": "No other Lakeside policies" }
  ],
  "createdAt": "2026-12-18T22:33:09.790Z"
}
```

Invalid input returns 400 `{"error": "..."}`.

### `GET /health`

`{"status":"ok"}`

## Rating model

`annualPremium = baseRate × coverageFactor × ageFactor × territoryFactor × deductibleCredit × multiPolicyDiscount`,
with a minimum premium per product. `monthlyPremium = annual / 12 × 1.02` (instalment loading).

| Product | Lakeside `insuranceType` | Base rate | Reference coverage | Default deductible |
|---|---|---|---|---|
| `auto` | `Car Insurance` | 780 | 50,000 | 500 |
| `home` | `Home Insurance` | 520 | 300,000 | 1,000 |
| `life` | `Life Insurance` | 310 | 250,000 | — |
| `health` | `Health Insurance` | 3,600 | 100,000 | 1,500 |

- **Coverage**: `(coverage / reference) ^ elasticity` (auto 0.55, home 0.85, life 1.0, health 0.35).
- **Age band**: a table per product (young drivers cost more on auto; life rises steeply with age).
- **Territory**: the postal code is hashed (FNV-1a) into one of eight territories (urban core, lakeside, alpine, …), each with
  a factor per product. The mapping is deterministic.
- **Deductible credit**: `(deductible / reference) ^ -elasticity`, limited to 0.7–1.2 (none for life).
- **Multi-policy discount**: 7% for one other Lakeside policy, 12% for two or more (`existingPolicies`).
- **riskScore** (0–1): `r / (1 + r)` with `r = ageFactor × territoryFactor × (coverage/reference)^0.1`; 0.5 is the reference
  risk. `riskBand` is `low` (< 0.45), `medium` or `high` (≥ 0.6).

Product codes and `insuranceType` strings are matched case-insensitively (`car`, `motor`, `property`, … also work).
Unknown age is rated as 40, unknown postal code in the reference territory.

## customer-core lookup

With `customerId` and no `age`/`postalCode`, the service calls
`GET {CUSTOMERCORE_BASEURL}/customers/{id}?fields=birthday,postalCode` with `Authorization: Bearer {CUSTOMERCORE_APIKEY}`
(customer-core's `APIKeyAuthenticationManager` requires the `Bearer ` prefix; it is added unless the variable already has it).
Timeout 1.5 s, results cached for 5 minutes, and any failure is ignored (the quote is rated with defaults).

## Problem pattern: `quote.cpuSpike`

When the flag is on, every estimate and rating request runs `runActuarialSimulation(iterations)`: a synchronous loop of
`Math.sqrt`/`Math.sin`/`Math.log` that blocks the Node.js event loop (default `iterations` = 5e7, about 2 s on a laptop core;
capped at 2e9). Under the always-on load this saturates the CPU and response times climb for every endpoint.
The request's active span gets `feature_flag.key=quote.cpuSpike` and a WARN log line is written.

Flags are polled from `GET {FLAG_SERVICE_URL}/api/flags` every `FLAG_POLL_INTERVAL_SECONDS` (§5.2). If the flag service is
unreachable the service fails open (all flags off) and keeps serving.

## Telemetry

### Metrics (OpenTelemetry)

Exported whenever the resolved target is not `none`, with delta temporality:

| Metric | Type | Attributes |
|---|---|---|
| `quotes.generated` | counter | `product`, `quote.channel` (`estimate`, `rate`) |
| `quotes.premium` | histogram (annual premium) | `product`, `quote.channel` |

### Traces

OneAgent by default. `OTEL_AUTO_INSTRUMENTATION=true` loads `@opentelemetry/auto-instrumentations-node` (HTTP, Express,
undici, …) and exports spans to the resolved target. The background flag poll is excluded from traces.

### Export target (§6.2)

| `OTEL_EXPORT_TARGET` | Result |
|---|---|
| `auto` (default) | `collector` if `OTEL_COLLECTOR_ENDPOINT` is set, else `dynatrace` if `DT_ENV_URL` and `DT_API_TOKEN` are set, else `none` |
| `dynatrace` | `{DT_ENV_URL}/api/v2/otlp/v1/{traces,metrics}`, http/protobuf, `Authorization: Bearer …` (platform token) or `Api-Token …` (classic), delta |
| `collector` | `OTEL_COLLECTOR_ENDPOINT` with `OTEL_COLLECTOR_PROTOCOL` (`http/protobuf` or `grpc`) and `OTEL_COLLECTOR_HEADERS`; delta unless `OTEL_COLLECTOR_METRICS_TEMPORALITY=cumulative` |
| `none` | No exporters; logged once |

If `OTEL_EXPORTER_OTLP_ENDPOINT` is set, the standard OTel variables are used untouched. Resource attributes:
`service.name`, `service.version` (`APP_VERSION`), `service.namespace=lakeside-mutual`, `deployment.environment`
(`DEPLOYMENT_ENV`), plus `OTEL_RESOURCE_ATTRIBUTES` and the OneAgent enrichment files in `/var/lib/dynatrace/enrichment/`.
The resolved target and endpoint are logged at startup; the token never is.

### Business events

With `BIZEVENTS_ENABLED=true` and DT credentials, `com.lakesidemutual.quote.generated` CloudEvents are sent to
`{DT_ENV_URL}/api/v2/bizevents/ingest` (source `lakeside-mutual/quote-rating-service`): for every `/rate` and for a 10%
sample of estimates (`data.channel` tells them apart, `data.sampleRate` is set on estimates). Events are batched every 2 s
in the background; failures are logged (at most every 30 s) and never affect the request.

`data`: `quoteId, channel, product, insuranceType, monthlyPremium, annualPremium, currency, riskScore, riskBand,
coverageAmount, deductible, age, ageBand, territory`, plus `customerId` and `customerData` on `/rate`.

### Logs

JSON lines on stdout (`LOG_FORMAT=json`, default) with `trace_id`/`span_id` when a span is active; `LOG_FORMAT=text` for
local development.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8210` | HTTP port |
| `FLAG_SERVICE_URL` | `http://feature-flag-service:8200` | Flag service |
| `FLAG_POLL_INTERVAL_SECONDS` | `5` | Flag poll interval |
| `CUSTOMERCORE_BASEURL` | `http://customer-core:8110` | customer-core |
| `CUSTOMERCORE_APIKEY` | `b318ad736c6c844b` | customer-core API key (bare key; `Bearer ` is added) |
| `CUSTOMERCORE_TIMEOUT_MS` | `1500` | customer-core lookup timeout |
| `QUOTE_CURRENCY` | `CHF` | Currency code on quotes |
| `ESTIMATE_BIZEVENT_SAMPLE_RATE` | `0.1` | Share of estimates that send a bizevent |
| `DT_ENV_URL`, `DT_API_TOKEN` | unset | Dynatrace environment and token |
| `BIZEVENTS_ENABLED` | unset (off) | `true` to send business events |
| `OTEL_EXPORT_TARGET`, `OTEL_COLLECTOR_*`, `OTEL_AUTO_INSTRUMENTATION` | see above | OpenTelemetry |
| `OTEL_METRIC_EXPORT_INTERVAL` | `30000` | Metric export interval (ms) |
| `APP_VERSION`, `DEPLOYMENT_ENV` | `1.0.0`, `demo` | Resource attributes |
| `LOG_FORMAT`, `LOG_LEVEL` | `json`, `info` | Logging |

## Run locally

```bash
npm ci
LOG_FORMAT=text FLAG_SERVICE_URL=http://localhost:8200 npm start
```

```bash
docker build -t quote-rating-service .
docker run -p 8210:8210 -e FLAG_SERVICE_URL=http://host.docker.internal:8200 quote-rating-service
```
