# billing-service

Go 1.23 (`net/http`) service for Lakeside Mutual premium invoices, premium payments and claim payouts.
Payments and payouts are sent to the simulated third-party gateway
[`payment-gateway-mock`](../payment-gateway-mock). Port **8240**.
See [`docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md) for the full service contract.

## API

| Method | Path | Body / query | Result |
|---|---|---|---|
| `POST` | `/api/invoices` | `{customerId, policyId, amount, currency}` (`currency` defaults to `CHF`) | `201` invoice `{id, customerId, policyId, amount, currency, status: open, createdAt, dueDate, collectionMethod: autopay\|manual, collectionAttempts}` |
| `GET` | `/api/invoices?customerId=` | optional `customerId` | `200` list of invoices, newest first (at most 200) |
| `POST` | `/api/payments` | `{invoiceId?, customerId, amount, method: card\|ach}` | `201` payment `{id, invoiceId, customerId, amount, currency, method, status: succeeded, gatewayTransactionId, createdAt}`; marks the invoice `paid` |
| `POST` | `/api/payouts` | `{claimId, customerId, amount}` | `201` payout `{id, claimId, customerId, amount, currency, status: succeeded, gatewayTransactionId, createdAt}` |
| `GET` | `/health` | | `200 {"status":"ok"}` |

Payment rules:

* With `invoiceId`, the invoice must exist (`404`) and be `open` or `overdue` (`409` when it is paid, being collected by autopay, or
  suspended). `amount` and `customerId` default to the invoice's values. Customers may pay an autopay invoice early.
* `method` defaults to `card`. Other values return `400`.
* Payments call `POST {PAYMENT_GATEWAY_URL}/v1/charges`, payouts call `POST {PAYMENT_GATEWAY_URL}/v1/payouts`, through an `otelhttp`
  client with a 10 s timeout. A transport error, a timeout, a non-2xx answer or `status: failed` returns **`502`**
  `{error, detail, paymentId|payoutId, status: failed}`; the failed attempt is still stored.

## Invoice lifecycle

Time is compressed like the rest of the demo (15 minutes stand for 30 days). A background task ([lifecycle.go](lifecycle.go)):

* **Due date and collection method**: every invoice is due `INVOICE_DUE_SECONDS` after it is issued; `AUTOPAY_SHARE` of the
  invoices are on autopay (direct debit or a card on file), the rest are paid by the customer.
* **Collection runs**: every `COLLECTION_RUN_INTERVAL_SECONDS` on the clock (:00, :05, ... by default) it charges the autopay
  invoices that are due (span `billing.collection_run`, one child span `billing.autopay_charge` per invoice; method `card` or `ach`).
  A failed charge is retried in the next run, up to `COLLECTION_MAX_ATTEMPTS`.
* **Reminder**: an unpaid manual invoice past its due date, or an autopay invoice whose last attempt failed, becomes `overdue` and
  `payment reminder sent` is logged.
* **Suspension**: `GRACE_PERIOD_SECONDS` after the due date an overdue invoice becomes `suspended` and
  `cover suspended for an unpaid invoice` is logged.

Invoice statuses: `open`, `collecting`, `overdue`, `paid`, `suspended`. Invoices created before due dates existed have no
`dueDate` or `collectionMethod` and are left out of collection, reminders and suspension.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8240` | Listen port |
| `PAYMENT_GATEWAY_URL` | `http://payment-gateway-mock:8250` | Gateway base URL |
| `DB_HOST` | unset | When set, use Postgres; otherwise in-memory storage |
| `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME` | `5432` / `lakeside` / `lakeside` / `billing` | Postgres connection |
| `DB_SSLMODE` | `disable` | Postgres `sslmode` |
| `FLAG_SERVICE_URL` / `FLAG_POLL_INTERVAL_SECONDS` | `http://feature-flag-service:8200` / `5` | Feature-flag client |
| `APP_VERSION` / `DEPLOYMENT_ENV` | `dev` / `demo` | `service.version` / `deployment.environment` |
| `LOG_FORMAT` | `json` | `json` or `text` |
| `INVOICE_DUE_SECONDS` | `900` | Invoice due date after issue (stands for 30 days) |
| `AUTOPAY_SHARE` | `0.6` | Share of invoices on autopay |
| `COLLECTION_RUN_INTERVAL_SECONDS` | `300` | Autopay collection run interval, aligned to the clock |
| `COLLECTION_MAX_ATTEMPTS` | `3` | Autopay attempts before the customer is reminded |
| `GRACE_PERIOD_SECONDS` | `900` | Time after the due date before the cover is suspended |
| `LIFECYCLE_INTERVAL_SECONDS` | `15` | How often reminders, suspensions and due collection runs are checked |
| `DT_ENV_URL`, `DT_API_TOKEN`, `OTEL_*` | | See [Observability](#observability) |

With Postgres the service waits up to two minutes for the database, creates the `billing` database if it is missing,
and creates the `invoices`, `payments` and `payouts` tables (`CREATE TABLE IF NOT EXISTS`). The invoice lifecycle columns
(`due_at`, `collection_method`, `collection_attempts`, `reminded_at`, `suspended_at`) are added to an existing table at startup
(`ADD COLUMN IF NOT EXISTS`).

## Feature flags

The client polls `GET {FLAG_SERVICE_URL}/api/flags` in the background and fails open (every flag off when the flag service
is unreachable). Each state change is logged as `feature flag <key> changed: enabled=<bool> params=<json>`.

| Flag | Who enacts it | What billing-service does |
|---|---|---|
| `billing.gatewayLatency` | payment-gateway-mock (adds `delayMs`) | Adds `feature_flag.key` to the payment or payout span and logs at WARN |
| `billing.gatewayFailures` | payment-gateway-mock (`503` for `percent`% of calls) | Same, so Davis can relate the `502`s to the flag change |

When both flags are on, `feature_flag.key` holds `billing.gatewayFailures` and `feature_flag.keys` lists both.

## Observability

Code lives in `internal/telemetry` (duplicated in payment-gateway-mock, so each service is its own module and build context).

* **Export target** (ARCHITECTURE.md §6.2): `OTEL_EXPORTER_OTLP_ENDPOINT` set → standard OTel variables untouched
  (protocol from `OTEL_EXPORTER_OTLP_PROTOCOL`, temporality from `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`).
  Otherwise `OTEL_EXPORT_TARGET` = `auto` (default) | `dynatrace` | `collector` | `none`:
  * `dynatrace`: `{DT_ENV_URL}/api/v2/otlp/v1/{traces,metrics,logs}`, `http/protobuf`, `Authorization: Bearer …` (platform token) or `Api-Token …` (classic), delta temporality.
  * `collector`: `OTEL_COLLECTOR_ENDPOINT` with `OTEL_COLLECTOR_PROTOCOL` (`http/protobuf` or `grpc`), `OTEL_COLLECTOR_HEADERS`,
    delta temporality unless `OTEL_COLLECTOR_METRICS_TEMPORALITY=cumulative`.
  * `none`: no exporters (no-op providers). Logs still go to stdout.
  * The resolved target and endpoint are logged once at startup. The token is never logged.
* **Resource**: `service.name=billing-service`, `service.version`, `service.namespace=lakeside-mutual`, `deployment.environment`,
  plus `OTEL_RESOURCE_ATTRIBUTES` and the Dynatrace enrichment files in `/var/lib/dynatrace/enrichment/` when present.
* **Traces**: `otelhttp.NewHandler` on the server (span names such as `POST /api/payments`, `/health` filtered out) and an
  `otelhttp` transport on the gateway client, so the trace continues into payment-gateway-mock (W3C trace context).
* **Metrics**:

  | Metric | Type | Attributes |
  |---|---|---|
  | `billing.payments` | counter | `method` (`card`, `ach`, `payout`), `status` (`succeeded`, `failed`) |
  | `billing.payment.amount` | histogram | `method`, `currency` (successful payments and payouts) |
  | `billing.gateway.duration` | histogram, ms | `gateway.operation` (`charge`, `payout`), `outcome` (`success`, `failure`, `error`), `http.response.status_code` |

  `otelhttp` also records the standard HTTP server and client metrics.
* **Logs**: `log/slog` JSON on stdout with `trace_id` and `span_id`, plus the OTel log bridge (`otelslog`) when the target is not `none`.
* **Business context** (§6.5): every business log line carries `customer.id`, `amount` and `currency`, plus:

  | Log line | Extra fields |
  |---|---|
  | `invoice created` | `invoice.id`, `policy.id`, `invoice.due_at`, `invoice.collection_method` |
  | `payment completed` | `payment.id`, `invoice.id` (empty for ad-hoc payments), `method`, `payment.status`, `payment.channel` (`customer`, `autopay`), `invoice.collection_method`, `collection.attempt`, `gateway.transaction.id` |
  | `payment failed at the payment gateway` | `payment.id`, `invoice.id`, `method`, `payment.status`, `payment.channel`, `invoice.collection_method`, `collection.attempt`, `error` |
  | `payment reminder sent` (WARN) | `invoice.id`, `policy.id`, `invoice.collection_method`, `invoice.due_at`, `invoice.suspend_at`, `reminder.reason` |
  | `cover suspended for an unpaid invoice` (WARN) | `invoice.id`, `policy.id`, `invoice.collection_method`, `invoice.due_at`, `collection.attempts` |
  | `payout completed` | `payout.id`, `claim.id`, `payout.status`, `gateway.transaction.id` |
  | `payout failed at the payment gateway` | `payout.id`, `claim.id`, `payout.status`, `error` |

  The service sends no business events: Dynatrace captures them
  from these logs and spans ([ARCHITECTURE §6.5](../../docs/ARCHITECTURE.md#65-business-events)).

### OneAgent and OpenTelemetry

OneAgent can auto-instrument this binary, because it is built with `CGO_ENABLED=1` (dynamically linked) and is not stripped.
This service, however, ships OpenTelemetry instrumentation as its primary signal source. To avoid duplicate traces when
OneAgent is injected, either set `OTEL_EXPORT_TARGET=none` (OneAgent provides the traces, slog still writes JSON to stdout)
or keep OTel and disable OneAgent's Go instrumentation for this process group.

Database calls are not traced by OTel (no pgx instrumentation, to keep dependencies minimal).

## Build and run

```bash
docker build -t billing-service .
docker run --rm -p 8240:8240 -e PAYMENT_GATEWAY_URL=http://host.docker.internal:8250 billing-service
curl -s localhost:8240/api/invoices -d '{"customerId":"rgpp0wkpec","policyId":"fvo5pkqerr","amount":129.5,"currency":"CHF"}'
```

`go.sum` is not committed: the Dockerfile runs `go mod tidy` before `go build`. Locally, run `go mod tidy` once before `go run .`.
