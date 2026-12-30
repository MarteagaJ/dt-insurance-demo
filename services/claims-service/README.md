# claims-service

Python 3.12 / FastAPI service that handles insurance claims (first notice of loss, then payout). It is the
**OpenTelemetry showcase** of the demo: OneAgent does not deep-instrument Python, so traces, metrics and logs come
from the OTel SDK and auto-instrumentation (FastAPI, httpx, SQLAlchemy). See `docs/ARCHITECTURE.md` for the contract.

## API (port 8220)

| Method | Path | Notes |
|---|---|---|
| POST | `/api/claims` | `{customerId, policyId, claimType: auto\|home\|life\|health, amount, description, incidentDate}` → `201` claim. `422` if the policy does not exist or the body is invalid. |
| GET | `/api/claims/{id}` | one claim or `404` |
| GET | `/api/claims?customerId=` | claims of a customer, newest first (all claims if omitted, `limit` default 100) |
| GET | `/health` | `{"status":"ok"}` |

Claim response fields: `id`, `customerId`, `policyId`, `claimType`, `amount`, `currency`, `description`, `incidentDate`,
`status` (`approved | review | rejected | pending`), `statusReason`, `policyVerified`, `fraudScore`, `fraudDecision`,
`fraudReasons[]`, `payoutId`, `payoutStatus`, `createdAt`, `updatedAt`.

## Flow

1. `GET {POLICYMANAGEMENT_BASEURL}/policies/{policyId}`. A `400` or `404` returns `422 policy_not_found`.
2. `claims.validate_coverage` span (where `claims.errorRate` injects failures).
3. `claims.document_processing` span (where `claims.slowDocumentProcessing` injects latency).
4. `POST {FRAUD_SERVICE_URL}/api/fraud/score`.
5. Decision: score `< FRAUD_APPROVAL_THRESHOLD` (0.7) → `approved`; up to `FRAUD_REJECT_THRESHOLD` (0.9) → `review`; above → `rejected`.
6. The claim is stored, and an approved claim triggers `POST {BILLING_SERVICE_URL}/api/payouts`.

If a downstream call fails (policy service down, fraud service down or payout failure), the claim is still stored with
status `pending` and the reason in `statusReason`.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `PORT` | `8220` | |
| `POLICYMANAGEMENT_BASEURL` | `http://policy-management-backend:8090` | |
| `FRAUD_SERVICE_URL` | `http://fraud-detection-service:8230` | |
| `BILLING_SERVICE_URL` | `http://billing-service:8240` | |
| `FLAG_SERVICE_URL` / `FLAG_POLL_INTERVAL_SECONDS` | `http://feature-flag-service:8200` / `5` | fail-open poller |
| `FRAUD_APPROVAL_THRESHOLD` / `FRAUD_REJECT_THRESHOLD` | `0.7` / `0.9` | |
| `DOWNSTREAM_TIMEOUT_SECONDS` | `10` | httpx timeout |
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` | unset, `5432`, `lakeside`, `lakeside`, `claims` | Postgres via psycopg 3 when `DB_HOST` is set. The database is created if missing. |
| `SQLITE_PATH` | `/tmp/claims.db` | SQLite fallback when `DB_HOST` is unset (`:memory:` for in-memory) |
| `DATABASE_URL` | unset | Full SQLAlchemy URL, overrides everything above |
| `CLAIMS_CURRENCY` | `CHF` | |
| `APP_VERSION`, `DEPLOYMENT_ENV` | `1.0.0`, `demo` | resource attributes |
| `LOG_FORMAT`, `LOG_LEVEL` | `json`, `INFO` | `text` for local development |
| `DT_ENV_URL`, `DT_API_TOKEN` | | the `dynatrace` OTel target |
| `OTEL_EXPORT_TARGET`, `OTEL_COLLECTOR_ENDPOINT`, `OTEL_COLLECTOR_PROTOCOL`, `OTEL_COLLECTOR_HEADERS`, `OTEL_COLLECTOR_METRICS_TEMPORALITY` | | see §6.2 |
| `OTEL_EXPORTER_OTLP_*`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_SERVICE_NAME` | | standard OTel escape hatch |

## Telemetry

* **Export target** (`app/telemetry.py`), following §6.2: if `OTEL_EXPORTER_OTLP_ENDPOINT` is set the standard OTel variables are used as they are.
  Otherwise the target is `collector` (`OTEL_COLLECTOR_ENDPOINT`, http/protobuf or grpc), `dynatrace`
  (`{DT_ENV_URL}/api/v2/otlp`, `Authorization: Bearer …` (platform token) or `Api-Token …` (classic), http/protobuf) or `none`. Metrics use delta temporality.
  The resolved target and endpoint are logged once at startup. The token is never logged.
* **Resource**: `service.name=claims-service`, `service.version`, `service.namespace=lakeside-mutual`,
  `deployment.environment`, the Dynatrace enrichment files under `/var/lib/dynatrace/enrichment/`, and `OTEL_RESOURCE_ATTRIBUTES`.
* **Spans**: FastAPI server spans, httpx client spans, SQLAlchemy spans, plus `claims.process`,
  `claims.validate_coverage` and `claims.document_processing`. They carry the attributes `claim.id`, `claim.type`, `claim.amount`, `policy.id`,
  `customer.id`, `claim.status`, `fraud.score`, and `feature_flag.key` when a problem pattern runs.
* **Metrics**: `claims.submitted` (counter: `claim_type`, `decision`), `claims.amount` (histogram),
  `claims.processing.duration` (histogram, ms).
* **Logs**: JSON on stdout with `trace_id`/`span_id`. Log records are also exported via the OTel log bridge.
* **Business context**: the `claim … received` and `claim … decided` log lines carry `claim.*` fields (the spans carry the subset listed above):
  id, type, amount, currency, status, reason, fraud score and decision, payout id and status, processing time, plus
  `policy.id` and `customer.id`. The service sends no business events: Dynatrace captures them from these logs and spans
  ([ARCHITECTURE §6.5](../../docs/ARCHITECTURE.md#65-business-events)).

## Problem patterns

| Flag | Effect |
|---|---|
| `claims.errorRate` (`percent`, 30) | `percent`% of submissions fail with HTTP 500. The exception is recorded on the spans. |
| `claims.slowDocumentProcessing` (`delayMs`, 3000) | Adds `delayMs` of async sleep inside the `claims.document_processing` child span. |

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
LOG_FORMAT=text .venv/bin/python -m app            # SQLite, no exporters, downstream calls degrade to "pending"
curl -XPOST localhost:8220/api/claims -H 'content-type: application/json' \
  -d '{"customerId":"rgpp0wkpec","policyId":"fvo5pkqerr","claimType":"auto","amount":800,"description":"Rear bumper","incidentDate":"2026-12-01"}'
```

Docker: `docker build -t claims-service . && docker run -p 8220:8220 claims-service`.
