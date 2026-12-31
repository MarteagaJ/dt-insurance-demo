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
`status` (`approved | review | rejected | paid | pending`), `statusReason`, `policyVerified`, `fraudScore`, `fraudDecision`,
`fraudReasons[]`, `payoutId`, `payoutStatus` (`scheduled`, `succeeded`, `failed`), `decidedBy` (`auto | adjuster`), `decidedAt`,
`reviewDueAt`, `payoutScheduledAt`, `paidAt`, `createdAt`, `updatedAt`.

## Flow

1. `GET {POLICYMANAGEMENT_BASEURL}/policies/{policyId}`. A `400` or `404` returns `422 policy_not_found`.
2. `claims.validate_coverage` span (where `claims.errorRate` injects failures).
3. `claims.document_processing` span (where `claims.slowDocumentProcessing` injects latency).
4. `POST {FRAUD_SERVICE_URL}/api/fraud/score`.
5. Decision: score above `FRAUD_REJECT_THRESHOLD` (0.9) → `rejected`; from `FRAUD_APPROVAL_THRESHOLD` (0.7) → `review`
   (fraud); amount above `ADJUSTER_REVIEW_AMOUNT` (5,000) → `review` (amount); otherwise `approved`.
6. The claim is stored and the request returns. An approved claim is scheduled for the next payment run
   (`payoutStatus: scheduled`, `payoutScheduledAt`); a claim in `review` gets an adjuster review date (`reviewDueAt`).

The rest of the lifecycle runs in a background task in the service (every `LIFECYCLE_INTERVAL_SECONDS`), on a realistic
clock:

* **Adjuster review**: a simulated adjuster decides each `review` claim 20 to 90 minutes after submission
  (`ADJUSTER_REVIEW_MIN_SECONDS`/`MAX_SECONDS`). It approves `ADJUSTER_APPROVAL_RATE` (85%) of high-value claims and
  `ADJUSTER_FRAUD_APPROVAL_RATE` (50%) of fraud referrals and rejects the rest. Approved claims join the next payment run.
* **Payment run**: every `PAYMENT_RUN_INTERVAL_SECONDS` (900, so at :00, :15, :30 and :45) the service pays all due
  claims with `POST {BILLING_SERVICE_URL}/api/payouts` (`PAYOUT_CONCURRENCY` at a time) in a `claims.payment_run` span.
  A paid claim becomes `paid`. A failed payout is retried in the next run, up to `PAYOUT_MAX_ATTEMPTS` (3); after that
  the claim is left `pending` with `payoutStatus: failed`.

With the default traffic about 10% of claims go to an adjuster, so a claim takes about 8 minutes from submission to
payout on the straight-through path and about an hour with a review. Work is taken with a conditional update, so several
replicas never review or pay the same claim, and claims left in progress by a stopped pod are released after 5 minutes.
The lifecycle columns are added to an existing `claims` table at startup.

If the policy or fraud service is down, the claim is stored with status `pending` and the reason in `statusReason`.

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
| `ADJUSTER_REVIEW_AMOUNT` | `5000` | claims above this amount go to the adjuster |
| `ADJUSTER_REVIEW_MIN_SECONDS` / `ADJUSTER_REVIEW_MAX_SECONDS` | `1200` / `5400` | adjuster review time, uniform |
| `ADJUSTER_APPROVAL_RATE` / `ADJUSTER_FRAUD_APPROVAL_RATE` | `0.85` / `0.5` | share of high-value / fraud referrals the adjuster approves |
| `PAYMENT_RUN_INTERVAL_SECONDS` | `900` | payment runs on the clock (Compose: `CLAIMS_PAYMENT_RUN_INTERVAL_SECONDS` in `.env`) |
| `PAYOUT_MAX_ATTEMPTS` / `PAYOUT_CONCURRENCY` | `3` / `4` | payout retries across runs / parallel payouts in a run |
| `LIFECYCLE_INTERVAL_SECONDS` | `15` | how often the background task looks for due reviews and payouts |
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
  `claims.validate_coverage` and `claims.document_processing`, and from the background task `claims.adjuster_review`,
  `claims.payment_run` and `claims.payout`. They carry the attributes `claim.id`, `claim.type`, `claim.amount`, `policy.id`,
  `customer.id`, `claim.status`, `fraud.score`, and `feature_flag.key` when a problem pattern runs.
* **Metrics**: `claims.submitted` (counter: `claim_type`, `decision`), `claims.amount` (histogram),
  `claims.processing.duration` (histogram, ms).
* **Logs**: JSON on stdout with `trace_id`/`span_id`. Log records are also exported via the OTel log bridge.
* **Business context**: one log line per business step, with `claim.*` fields plus `policy.id` and `customer.id` (the
  spans carry the subset listed above): `claim … received` (on arrival), `claim … decided: approved|rejected` (by the
  request or the adjuster: status, reason, fraud score, `claim.decided_by`, the payout date), `claim … referred to an
  adjuster` (`claim.review_kind`, `claim.review_due_at`), `claim … paid` and, after the last failed attempt,
  `claim … payout failed N times, left pending` (`claim.payout_error`). The service sends no business events: Dynatrace captures them from these logs and spans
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
