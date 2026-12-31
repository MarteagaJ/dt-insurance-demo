# Lakeside Mutual for Dynatrace: architecture and service contract

This document is the single source of truth for how the services fit together: names, ports,
environment variables, the feature-flag API, problem patterns, and OpenTelemetry conventions.
Every service, deployment asset and guide in this repo follows it.

## 1. Services

| Service (k8s/compose name) | Language / framework | Port(s) | Origin | Role |
|---|---|---|---|---|
| `customer-core` | Java 21 / Spring Boot 3 | 8110 | upstream | Customer master data |
| `customer-management-backend` | Java 21 / Spring Boot 3 | 8100 | upstream | Call-center API + WebSocket chat |
| `customer-self-service-backend` | Java 21 / Spring Boot 3 | 8080 | upstream | Customer portal API, quote requests (ActiveMQ) |
| `policy-management-backend` | Java 21 / Spring Boot 3 | 8090, 61613 (STOMP), 61616 (OpenWire) | upstream | Policies, embedded ActiveMQ broker |
| `spring-boot-admin` | Java 21 / Spring Boot 3 | 9000 | upstream | Optional admin UI |
| `risk-management-server` | Node.js / gRPC | 50051 | upstream | Consumes policy events, risk reports |
| `customer-self-service-frontend` | React (CRA) / nginx | 80 (container) | upstream, extended | Customer portal |
| `customer-management-frontend` | React (CRA) / nginx | 80 (container) | upstream | Call-center agent console |
| `policy-management-frontend` | Vue / nginx | 80 (container) | upstream | Underwriter console |
| `feature-flag-service` | Node.js / Express | 8200 | **new** | Feature flags + problem-pattern control panel |
| `quote-rating-service` | Node.js / Express | 8210 | **new** | Premium rating engine (auto/home/life) |
| `claims-service` | Python 3.12 / FastAPI | 8220 | **new** | Claims (first notice of loss → payout) |
| `fraud-detection-service` | .NET 8 / ASP.NET Core minimal API | 8230 | **new** | Claim fraud scoring |
| `billing-service` | Go 1.23 / net/http | 8240 | **new** | Premium invoices, payments, claim payouts |
| `payment-gateway-mock` | Go 1.23 / net/http | 8250 | **new** | Simulated third-party card/ACH gateway |
| `web-gateway` | nginx | 8000-8003 | **new** | Edge entry point, RUM injection point |
| `postgres` | PostgreSQL 16 | 5432 | **new** | One instance, one database per service |
| `load-generator` | Python / Locust | 8089 (UI) | **new** | Always-on API traffic |
| `browser-traffic` | Python / Playwright | — | **new** | Always-on real-browser sessions (RUM) |

## 2. Edge routing (`web-gateway`)

Only the gateway is exposed outside the cluster or compose network.

| Gateway port | Default `/` | Audience |
|---|---|---|
| 8000 | `customer-self-service-frontend` | Customers (portal) |
| 8001 | `customer-management-frontend` | Call-center agents |
| 8002 | `policy-management-frontend` | Underwriters |
| 8003 | `feature-flag-service` (UI + full API) | Demo presenter (problem control panel) |

On Kubernetes the `web-gateway` Service maps these to ports 80, 8081, 8082 and 8083 (`gateway.service.ports`).

Port 8000 also routes by host name, for networks that only allow port 80 (the corporate VPN firewall resets
HTTP on 8081-8089). `<domain>` is any name that resolves to the gateway, for example `<ip-with-dashes>.sslip.io`.

| Host on port 8000 | Same as |
|---|---|
| `agents.<domain>` | port 8001 |
| `underwriting.<domain>` | port 8002 |
| `control.<domain>` | port 8003 |
| `locust.<domain>` | the Locust UI (`load-generator:8089`) |
| any other host | the portal |

On ports 8000-8002 the gateway also proxies these API prefixes.

Upstream Java backends: the prefix is **stripped**.

| Prefix | Upstream |
|---|---|
| `/api/self-service/` | `http://customer-self-service-backend:8080/` |
| `/api/policy/` | `http://policy-management-backend:8090/` |
| `/api/customer-management/` | `http://customer-management-backend:8100/` (WebSocket upgrade enabled) |

New services: the path is **passed through unchanged**.

| Path | Upstream |
|---|---|
| `/api/quotes/` | `http://quote-rating-service:8210` |
| `/api/claims` | `http://claims-service:8220` |
| `/api/invoices`, `/api/payments`, `/api/payouts` | `http://billing-service:8240` |
| `/api/flags` | `http://feature-flag-service:8200` (GET and HEAD only on 8000-8002; the full API is on 8003 / `control.<domain>`) |

The frontends use **relative** API base URLs (for example `REACT_APP_CUSTOMER_SELF_SERVICE_BACKEND=/api/self-service`),
so they work behind any hostname without rebuilding.

## 3. Service-to-service environment variables

| Variable | Default (compose/k8s) | Used by |
|---|---|---|
| `CUSTOMERCORE_BASEURL` | `http://customer-core:8110` | Java backends, quote-rating |
| `CUSTOMERCORE_APIKEY` | `b318ad736c6c844b` (upstream demo key) | callers of customer-core (sent as `Authorization: Bearer <key>`) |
| `POLICYMANAGEMENT_BASEURL` | `http://policy-management-backend:8090` | claims-service |
| `POLICYMANAGEMENT_TCPBROKERBINDADDRESS` | `tcp://policy-management-backend:61616` | self-service backend |
| `ACTIVEMQ_HOST` / `ACTIVEMQ_PORT` | `policy-management-backend` / `61613` | risk-management-server |
| `QUOTE_SERVICE_URL` | `http://quote-rating-service:8210` | policy-management-backend |
| `FRAUD_SERVICE_URL` | `http://fraud-detection-service:8230` | claims-service |
| `BILLING_SERVICE_URL` | `http://billing-service:8240` | claims-service, policy-management-backend |
| `PAYMENT_GATEWAY_URL` | `http://payment-gateway-mock:8250` | billing-service |
| `FLAG_SERVICE_URL` | `http://feature-flag-service:8200` | every backend |
| `FLAG_POLL_INTERVAL_SECONDS` | `5` | every backend |
| `AUTO_QUOTE_RESPONSE` | `true` | policy-management-backend: answer quote requests automatically using quote-rating-service |
| `QUOTE_VALIDITY_MINUTES` | `60` | policy-management-backend: how long an automatic quote stays valid (stands for 30 days) |
| `FRAUD_APPROVAL_THRESHOLD` | `0.7` | claims-service: fraud score below which a claim can be auto-approved |
| `PAYMENT_RUN_INTERVAL_SECONDS` | `900` | claims-service: claim payment run on the clock (Compose: `CLAIMS_PAYMENT_RUN_INTERVAL_SECONDS` in `.env`) |
| `INVOICE_DUE_SECONDS` / `AUTOPAY_SHARE` / `COLLECTION_RUN_INTERVAL_SECONDS` / `GRACE_PERIOD_SECONDS` | `900` / `0.6` / `300` / `900` | billing-service: invoice due date, share on autopay, autopay collection run, grace period before the cover is suspended |
| `SPRING_PROFILES_ACTIVE` | `postgres` in compose/k8s, unset (H2) locally | Java backends |
| `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` | `postgres` / `5432` / `lakeside` / `lakeside` | Java backends, claims, billing |
| `DB_NAME` | per service: `customercore`, `customermanagement`, `customerselfservice`, `policymanagement`, `claims`, `billing` | each DB-backed service |
| `APP_VERSION` | image tag, e.g. `1.0.0` | all (reported as `service.version` / `DT_RELEASE_VERSION`) |
| `DEPLOYMENT_ENV` | `demo` | all (reported as `deployment.environment`) |
| `LOG_FORMAT` | `json` | all new services (`text` for local dev) |
| `RATE_LIMIT_PER_MINUTE` | `100000` | customer-self-service-backend (upstream allowed 60/min per IP, which throttles everything behind the gateway) |
| `LAKESIDE_QUOTEREQUESTS_LISTLIMIT` | `200` | customer-self-service-backend and policy-management-backend: quote-request lists return the newest N (`?limit=0` returns all) |
| `LAKESIDE_POLICIES_LISTLIMIT` | `200` | policy-management-backend: `GET /customers/{id}/policies` returns the newest N (`?limit=0` returns all) |
| `JAVA_OPTS` | `-XX:MaxRAMPercentage=60.0 -XX:+ExitOnOutOfMemoryError` | Java services: JVM options (heap at 60% of the container limit) |

The Helm chart sets `FRAUD_APPROVAL_THRESHOLD` from `app.fraudApprovalThreshold`; it leaves the other timing settings above at
the code defaults. To change one on Kubernetes, set it in the service's `extraEnv` (for example
`billingService.extraEnv.INVOICE_DUE_SECONDS: "1800"`), which is merged over the chart's environment.

Every service exposes a health endpoint: Spring services use `/actuator/health`, new services use `GET /health` (returns 200 `{"status":"ok"}`).

## 4. Business flows

1. **Instant estimate**: portal → `GET /api/quotes/estimate?product=auto&age=35&postalCode=8640` → quote-rating-service. This is the highest-volume path.
2. **Quote to policy** (upstream flow, now automated): portal → self-service backend `POST /insurance-quote-requests` → ActiveMQ →
   policy-management-backend. When `AUTO_QUOTE_RESPONSE=true` it calls `POST {QUOTE_SERVICE_URL}/api/quotes/rate` and replies with the premium
   and an expiry `QUOTE_VALIDITY_MINUTES` (60) later → the customer decides on a later visit (the load generator: 65% accept, 15% decline,
   median 8 minutes after the request; the other 20% never come back and the quote expires) → policy created → `policy-created-event` →
   risk-management-server, and policy-management-backend calls `POST {BILLING_SERVICE_URL}/api/invoices` to open the first premium invoice.
   Time is compressed like in flow 3: 60 minutes stand for the usual 30-day quote validity.
3. **Claim**: portal → `POST /api/claims` → claims-service → `GET {POLICYMANAGEMENT_BASEURL}/policies/{policyId}` (verifies the policy) →
   `POST {FRAUD_SERVICE_URL}/api/fraud/score` → stores the claim and decides: auto-approved if the fraud score is below
   `FRAUD_APPROVAL_THRESHOLD` (0.7) and the amount is at most 5,000, otherwise referred to a simulated adjuster (decides after 20 to 90
   minutes) or rejected. Approved claims are paid in the next payment run (every 15 minutes): claims-service's background task calls
   `POST {BILLING_SERVICE_URL}/api/payouts` → payment-gateway-mock.
4. **Premium payment**: each invoice is due `INVOICE_DUE_SECONDS` (900, standing for 30 days) after it is issued and is paid by
   autopay (`AUTOPAY_SHARE`, 60%) or by the customer. billing-service charges due autopay invoices in a collection run every
   `COLLECTION_RUN_INTERVAL_SECONDS` (300) on the clock, retrying a failed charge in the next run (3 attempts). Customers pay the others
   through portal → `POST /api/payments` → billing-service → `POST {PAYMENT_GATEWAY_URL}/v1/charges` (the load generator: most before the
   due date, some after the reminder, 5% never). An unpaid manual invoice past its due date, or an autopay invoice whose last attempt
   failed, is marked overdue (reminder); `GRACE_PERIOD_SECONDS` (900) after the due date the cover is suspended.

### New-service API summary

| Service | Endpoints |
|---|---|
| quote-rating-service | `GET /api/quotes/estimate?product&age&postalCode&coverage`, `POST /api/quotes/rate` `{customerId?, product (auto|home|life|health), insuranceType?, coverageAmount, deductible, age?, postalCode?}` → `{quoteId, product, monthlyPremium, annualPremium, currency, riskScore, factors[]}`, `GET /health` |
| claims-service | `POST /api/claims` `{customerId, policyId, claimType: auto|home|life|health, amount, description, incidentDate}`, `GET /api/claims/{id}`, `GET /api/claims?customerId=`, `GET /health` |
| fraud-detection-service | `POST /api/fraud/score` `{claimId, customerId, policyId, claimType, amount, description}` → `{claimId, score (0-1), decision: approve|review|reject, reasons[]}`, `GET /health` |
| billing-service | `POST /api/invoices` `{customerId, policyId, amount, currency}` → invoice with `dueDate` and `collectionMethod` (autopay|manual), `GET /api/invoices?customerId=`, `POST /api/payments` `{invoiceId?, customerId, amount, method: card|ach}`, `POST /api/payouts` `{claimId, customerId, amount}`, `GET /health` |
| payment-gateway-mock | `POST /v1/charges`, `POST /v1/payouts` → `{id, status: succeeded|failed}`, `GET /health` |

## 5. Feature flags and problem patterns

### 5.1 Flag service API (`feature-flag-service`, port 8200)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/flags` | `{"flags":[Flag,...], "updatedAt": iso8601}` |
| GET | `/api/flags/{key}` | one flag, or 404 |
| PUT | `/api/flags/{key}` | body `{"enabled": bool, "params": {...}?}` (params merged); returns the updated flag |
| POST | `/api/flags/reset` | disables every flag |
| GET | `/health` | liveness |
| GET | `/` | control-panel web UI |

```json
Flag = {
  "key": "claims.errorRate",
  "enabled": false,
  "service": "claims-service",
  "problemType": "Failure rate increase",
  "description": "Claim submissions fail with HTTP 500 at the configured percentage.",
  "params": { "percent": 30 },
  "updatedAt": "2026-12-18T00:00:00Z"
}
```

Flags are seeded from `services/feature-flag-service/flags.json` and persisted to `FLAG_STATE_FILE` when it is set.
On every change the service (if `DT_ENV_URL` and `DT_API_TOKEN` are set) sends a Dynatrace event via
`POST {DT_ENV_URL}/api/v2/events/ingest` with `eventType: CUSTOM_CONFIGURATION`, the title `Feature flag <key> enabled|disabled`, properties
`feature_flag.key`, `feature_flag.enabled`, `feature_flag.params`, `dt-insurance-demo.service`, and the entity selector from
`DT_EVENT_ENTITY_SELECTOR` (default `type(PROCESS_GROUP),tag("dt-insurance-demo-service:{service}")`, where `{service}` is replaced).
Every deployment sets `DT_TAGS=dt-insurance-demo-service=<service-name>` so OneAgent tags the process group to match.
This lets Davis tie a problem to the flag change that caused it.

### 5.2 Client contract (every backend)

* Poll `GET {FLAG_SERVICE_URL}/api/flags` every `FLAG_POLL_INTERVAL_SECONDS` (default 5) in the background and cache the result.
* **Fail open**: if the flag service is unreachable, treat every flag as disabled and keep serving traffic.
* When a flag's state changes, log one line: `feature flag <key> changed: enabled=<bool> params=<json>`.
* When a request runs a problem pattern, add the span attribute `feature_flag.key=<key>` (OTel semantic convention). This works for OTel services and also through the OTel API that OneAgent picks up. Also log at WARN.

### 5.3 Problem catalogue

| Flag key | Service | Pattern | Params (defaults) | Davis/Dynatrace signal |
|---|---|---|---|---|
| `quote.cpuSpike` | quote-rating-service | Synchronous actuarial loop blocks the Node event loop | `iterations` (5e7) | CPU saturation, response-time degradation |
| `policy.slowQuery` | policy-management-backend | Slow DB query on policy reads (`pg_sleep` on Postgres, `Thread.sleep` on H2) | `delayMs` (1500) | Response time, DB statement hotspot |
| `policy.messagingBacklog` | policy-management-backend | Quote-request consumer sleeps per message → queue backlog | `delayMs` (5000) | Queue latency, async-flow slowdown |
| `customercore.connectionPoolExhaustion` | customer-core | Leaks or holds DB connections → pool exhaustion and timeouts | `holdMs` (10000) | Failure rate, connection-pool metrics |
| `selfservice.memoryLeak` | customer-self-service-backend | Retains about 1 MB per request in a static list | `mbPerRequest` (1) | Memory growth, GC suspension, OOM restarts |
| `claims.errorRate` | claims-service | HTTP 500 on N% of claim submissions | `percent` (30) | Failure-rate increase |
| `claims.slowDocumentProcessing` | claims-service | Slow simulated document/OCR step inside a child span | `delayMs` (3000) | Response-time increase with a clear child span |
| `fraud.slowScoring` | fraud-detection-service | CPU-bound "model" plus latency | `delayMs` (2000) | Response time, CPU |
| `fraud.exceptionStorm` | fraud-detection-service | Throws and catches exceptions; N% become 500s | `percent` (25) | Exceptions, failure rate |
| `billing.gatewayLatency` | payment-gateway-mock (read by billing-service and gateway) | Third-party gateway responds slowly | `delayMs` (4000) | Slow external dependency |
| `billing.gatewayFailures` | payment-gateway-mock | Gateway returns 503 for N% of calls | `percent` (40) | Failure-rate increase on a third-party call |
| `risk.processCrash` | risk-management-server | Process exits every N seconds → container restarts | `intervalSeconds` (60) | Process crash, k8s restart events |
| `frontend.jsErrors` | customer-self-service-frontend | Throws uncaught JS errors on the Claims and Quote pages | `percent` (50) | RUM JavaScript errors, user-experience impact |

All flags are off by default.

## 6. Dynatrace and OpenTelemetry configuration contract

### 6.1 Connection variables (shared by OneAgent context, OTel and events)

| Variable | Example | Meaning |
|---|---|---|
| `DT_ENV_URL` | `https://abc12345.live.dynatrace.com` | Dynatrace environment URL (SaaS; for Managed use `https://{domain}/e/{env-id}`). No trailing slash. Use the classic `live` URL, not `apps`. |
| `DT_API_TOKEN` | `dt0s16.…` or `dt0c01.…` | **Platform token** (`dt0s16…`, sent as `Authorization: Bearer`) with `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`, `openpipeline:events.davis:ingest`; or a **classic access token** (`dt0c01…`, sent as `Authorization: Api-Token`) with `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`, `events.ingest`. The scheme is detected from the prefix |
| `OTEL_EXPORT_TARGET` | `auto` (default) \| `dynatrace` \| `collector` \| `none` | Where OTel data goes |
| `OTEL_COLLECTOR_ENDPOINT` | `http://bindplane-agent:4318` or `http://otel-collector:4317` | Base OTLP endpoint of an intermediary collector (BindPlane, Dynatrace OTel Collector, any OTLP collector) |
| `OTEL_COLLECTOR_PROTOCOL` | `http/protobuf` (default) \| `grpc` | Protocol to the collector |
| `OTEL_COLLECTOR_HEADERS` | `x-bindplane-key=abc` | Optional extra headers, W3C `key=value,key2=value2` |
| `OTEL_AUTO_INSTRUMENTATION` | `false` (default) | Java/Node/.NET: load OTel auto-instrumentation (an "OTel-only" mode for environments without OneAgent) |
| `DT_API_TOKEN_TYPE` | `auto` (default) \| `platform` \| `classic` | Overrides the token-prefix detection for the Authorization scheme |

### 6.2 Resolution rules (identical in every language)

1. If `OTEL_EXPORTER_OTLP_ENDPOINT` is already set, respect the standard OTel variables untouched (escape hatch).
2. Otherwise resolve `target`: if `OTEL_EXPORT_TARGET=auto` (or unset), use `collector` when `OTEL_COLLECTOR_ENDPOINT` is set, else `dynatrace` when `DT_ENV_URL` **and** `DT_API_TOKEN` are set, else `none`.
3. `dynatrace`: endpoint `{DT_ENV_URL}/api/v2/otlp`, protocol `http/protobuf`, header `Authorization=Bearer {DT_API_TOKEN}` for platform tokens (`dt0s…`) or `Authorization=Api-Token {DT_API_TOKEN}` for classic tokens (see §6.6),
   signal paths `/v1/traces`, `/v1/metrics`, `/v1/logs`, metrics temporality **delta** (Dynatrace requires delta).
4. `collector`: endpoint `OTEL_COLLECTOR_ENDPOINT`, protocol `OTEL_COLLECTOR_PROTOCOL`, headers `OTEL_COLLECTOR_HEADERS`, metrics temporality delta
   (`OTEL_COLLECTOR_METRICS_TEMPORALITY=cumulative` overrides when the collector converts).
5. `none`: install no exporters (a no-op provider), log once that OTel export is disabled.
6. Log the resolved target and endpoint once at startup. **Never log the token.**

### 6.3 Resource attributes

`service.name` (= the service name from §1), `service.version` (`APP_VERSION`), `service.namespace=lakeside-mutual`,
`deployment.environment` (`DEPLOYMENT_ENV`). Merge `OTEL_RESOURCE_ATTRIBUTES` if set. If present, also merge the Dynatrace enrichment
files `/var/lib/dynatrace/enrichment/dt_metadata.properties` and `dt_host_metadata.properties` (key=value lines), and
`/var/lib/dynatrace/enrichment/dt_metadata.json`.

### 6.4 Signals per service

| Service | Traces | Metrics | Logs |
|---|---|---|---|
| claims-service (Python) | OTel SDK + auto-instrumentation (FastAPI, httpx, SQLAlchemy) | OTel: `claims.submitted`, `claims.amount`, `claims.processing.duration` | OTel log bridge + JSON stdout with trace_id/span_id |
| billing-service, payment-gateway-mock (Go) | OTel SDK + `otelhttp` (server and client) | OTel: `billing.payments`, `billing.payment.amount`, `billing.gateway.duration` | slog JSON stdout with trace_id/span_id + OTel log bridge |
| fraud-detection-service (.NET) | OneAgent by default. When `OTEL_AUTO_INSTRUMENTATION=true`: OTel ASP.NET Core + HttpClient instrumentation | OTel meter `fraud.score` histogram, `fraud.decisions` counter (exported whenever target ≠ none) | ILogger JSON console |
| quote-rating-service, feature-flag-service (Node) | OneAgent by default. When `OTEL_AUTO_INSTRUMENTATION=true`: `@opentelemetry/auto-instrumentations-node` | quote-rating: OTel `quotes.generated`, `quotes.premium` (exported whenever target ≠ none) | JSON stdout |
| Java services | OneAgent by default. When `OTEL_AUTO_INSTRUMENTATION=true`: OTel Java agent (bundled in the image at `/otel/opentelemetry-javaagent.jar`) | OneAgent (JMX, JVM) or OTel agent | logback JSON stdout |
| risk-management-server (Node) | OneAgent by default; same opt-in OTel as the other Node services | — | JSON stdout |
| load-generator, browser-traffic | — (not part of the app) | optional OTel metrics `loadgen.requests` | stdout |

### 6.5 Business events

**No service sends business events.** There is no bizevents SDK, no call to `/api/v2/bizevents/ingest` and no RUM
`sendBizEvent` anywhere in the code, and new code must not add one. Business events are created in Dynatrace only, by one
of four capture methods:

| Method | Where it is configured | Typical step |
|---|---|---|
| OneAgent business-event capture rules | `builtin:bizevents.http.incoming` / `.outgoing` | An HTTP request on a OneAgent-monitored process (request/response body fields) |
| Extraction from logs | OpenPipeline logs pipeline, `bizevent` processor | A structured log line (`claim … decided`, `payment completed`) |
| Extraction from spans | OpenPipeline spans pipeline, `bizevent` processor | A span with business attributes (`claim.id`, `quote.id`, …) |
| Extraction from user events | OpenPipeline user-events pipeline, `bizevent` processor | A RUM page or interaction, with captured event properties |

So the code's job is to make business steps **visible**: log each step as one structured line with its business fields,
and put business attributes on the span too. Log fields: `quote.*` and `customer.id` in quote-rating-service, `claim.*`,
`policy.id` and `customer.id` in claims-service, `payment.*` / `payout.*` / `invoice.*` / `collection.attempt` / `customer.id` in billing-service. The Java backends keep their plain-text
log lines; Quote-to-Policy reads the automatic quote, customer decision, expiry and `Policy … issued` lines from
customer-self-service-backend and policy-management-backend, and captures the quote request itself with a OneAgent
HTTP capture rule on `POST /insurance-quote-requests` (the new ID is in the response body).
Span attributes: `quote.*` in quote-rating-service, `claim.*` in claims-service, `billing.*` in billing-service. The three business flows use only log extraction and that one
HTTP capture rule (no span or user-event extraction); each log step also copies the trace and topology fields, so a step
opens its trace. The capture configuration lives in [business-observability/](../business-observability/README.md).

### 6.6 Token types (every service and the Java entrypoint implement the same rule)

Dynatrace accepts two token types on the same `{DT_ENV_URL}` (`*.live.dynatrace.com`) endpoints. Only the
Authorization scheme and the scope names differ:

| | Platform token (recommended) | Classic access token |
|---|---|---|
| Prefix | `dt0s16.` | `dt0c01.` |
| Header | `Authorization: Bearer <token>` | `Authorization: Api-Token <token>` |
| OTLP traces / metrics / logs | `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest` | `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest` |
| Flag-change events (`/api/v2/events/ingest`) | `openpipeline:events.davis:ingest` | `events.ingest` |

Rule: `DT_API_TOKEN_TYPE=platform` → `Bearer`, `classic` → `Api-Token`; otherwise a value that already starts
with `Bearer ` or `Api-Token ` is used as is, a `dt0s…` token gets `Bearer`, and anything else gets `Api-Token`.
A platform token only grants what its owner's IAM policies allow, so the token owner needs the matching
OpenPipeline ingest permissions. The Dynatrace OTel Collector configs read `DT_AUTH_SCHEME` (`Api-Token`
by default; set `Bearer` for a platform token). The Dynatrace Operator's own tokens are separate; see
deploy/dynatrace/README.md.

## 7. Images

`ghcr.io/marteagaj/dt-insurance-demo/<service-name>:<tag>` (built by `.github/workflows/build-images.yml`). The `latest` tag tracks `main`.
Every Dockerfile builds from its own service directory as the build context, uses multi-stage builds and runs as a non-root user where practical.
Go binaries are built with `CGO_ENABLED=1` (dynamically linked) so OneAgent can also instrument them.
