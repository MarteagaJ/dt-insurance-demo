# Monitoring Lakeside Mutual with Dynatrace

A companion to the [README](../README.md). It walks through every component of the application and covers four things for each:

1. **What Dynatrace auto-instruments**: OneAgent, the Dynatrace Operator, ActiveGate, extensions, cloud integrations.
2. **Where OpenTelemetry is required**, and what is already implemented in this repo.
3. **How data reaches Dynatrace**: directly, or through an intermediary collector such as BindPlane.
4. **How to verify it**, with DQL.

Everything is configured with environment variables or Helm values. No code changes are needed to light up any path described here.

---

## 1. Summary: what instruments what

| Component | OneAgent / Operator (automatic) | OpenTelemetry (implemented here) | Other Dynatrace capabilities |
|---|---|---|---|
| Java services (customer-core, customer-management, customer-self-service, policy-management) | ✅ **Primary.** Spring MVC, RestTemplate, JDBC (H2/Postgres), JMS/ActiveMQ, WebSocket, JVM metrics, memory and CPU profiling, exceptions | Optional: OTel Java agent bundled in the image (`OTEL_AUTO_INSTRUMENTATION=true`). OTel API used to tag `feature_flag.key` | Business events (from logs via OpenPipeline, or capture rules), log enrichment, release detection |
| Embedded ActiveMQ (in policy-management) | ✅ JMS producer/consumer spans, broker runs inside the monitored JVM | via OTel Java agent in OTel-only mode | JMX metrics via the ActiveMQ/JMX extension |
| risk-management-server (Node, gRPC, STOMP) | ✅ **Primary.** gRPC server, Node runtime metrics, crashes | Optional `@opentelemetry/auto-instrumentations-node` | Process crash detection (`risk.processCrash`) |
| quote-rating-service, feature-flag-service (Node) | ✅ **Primary.** Express, outbound HTTP, event-loop and CPU | ✅ Custom metrics `quotes.generated`, `quotes.premium`; optional auto-instrumentation; quote business fields on spans and logs | |
| fraud-detection-service (.NET 8) | ✅ **Primary.** ASP.NET Core, HttpClient, CLR metrics, exceptions | ✅ Custom metrics `fraud.score`, `fraud.decisions`; optional OTel tracing | |
| claims-service (Python / FastAPI) | ⚠️ Process and container metrics only; **no automatic code-level tracing for Python** | ✅ **Required and implemented**: traces (FastAPI, httpx, SQLAlchemy), metrics, logs (with claim business fields) | |
| billing-service, payment-gateway-mock (Go) | ⚠️ Possible (binaries are dynamically linked and unstripped so OneAgent can inject), but OTel is the designed primary source | ✅ **Implemented**: traces (`otelhttp`), metrics, logs (`otelslog`) with business fields | Third-party latency/failure analysis |
| Frontends (React/Vue served by nginx) and web-gateway (nginx) | ✅ nginx module: server-side spans and **automatic RUM JavaScript injection** | — (browser OTel not used) | RUM / Experience: user sessions, JS errors, Core Web Vitals, Session Replay |
| PostgreSQL | ⚠️ Process and container metrics; DB statements show up from the calling services' spans | — | **PostgreSQL extension** (via ActiveGate) for DB-side metrics |
| Kubernetes (EKS / k3s) | ✅ Operator + ActiveGate `kubernetes-monitoring`: workloads, pods, events, restarts, OOMKills | Optional Dynatrace OTel Collector with `k8sattributes` | KSPM, Kubernetes app |
| AWS (EC2, EKS, ELB, EBS) | ✅ OneAgent on nodes | — | **AWS cloud integration** (CloudWatch) for ELB, EBS, EKS control-plane and EC2 metrics |
| Load generators | Not part of the app; exclude them from monitoring | Optional | **Synthetic monitors** are the Dynatrace-native complement |
| Logs (all containers) | ✅ OneAgent log module (`logMonitoring` in DynaKube) | ✅ OTLP logs from claims, billing, payment-gateway | Log-trace correlation via `trace_id`/`span_id` |
| Feature-flag changes | — | — | **Events API** (`CUSTOM_CONFIGURATION`) sent by feature-flag-service so Davis can correlate them |

**Rule of thumb for this app:** OneAgent and the Operator cover Java, Node, .NET, nginx, the hosts, containers and Kubernetes automatically.
OpenTelemetry fills in where OneAgent stops (Python, and Go by design), plus custom business metrics. Both land in the same traces because every
component propagates W3C `traceparent`.

---

## 2. Connection settings (one set for everything)

| Variable | Used by | Notes |
|---|---|---|
| `DT_ENV_URL` | OTel export, events | `https://<env-id>.live.dynatrace.com`. Managed: `https://<host>/e/<env-id>`. Use the classic `live` URL, not `apps`, with no trailing slash |
| `DT_API_TOKEN` | OTel export, events | **Platform token** (`dt0s16…`, recommended): `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`, `openpipeline:events.davis:ingest`. **Classic token** (`dt0c01…`): `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`, `events.ingest`. The services pick `Bearer` or `Api-Token` from the prefix (override with `DT_API_TOKEN_TYPE=platform\|classic`) |
| `OTEL_EXPORT_TARGET` | OTel | `auto` (default), `dynatrace`, `collector`, `none` |
| `OTEL_COLLECTOR_ENDPOINT` | OTel | e.g. `http://bindplane-agent:4318` or `http://otel-collector:4317` |
| `OTEL_COLLECTOR_PROTOCOL` | OTel | `http/protobuf` (default) or `grpc` |
| `OTEL_COLLECTOR_HEADERS` | OTel | Optional `k=v,k2=v2` (for example a gateway key) |
| `OTEL_AUTO_INSTRUMENTATION` | Java, Node, .NET | `true` = OTel-only mode (load OTel auto-instrumentation in place of OneAgent) |
| `DT_OPERATOR_TOKEN`, `DT_INGEST_TOKEN` | `deploy/dynatrace/install-operator.sh` | Operator token and data-ingest token. Scopes are in [deploy/dynatrace/README.md](../deploy/dynatrace/README.md#tokens-and-scopes) |
| `DT_TAGS`, `DT_RELEASE_VERSION`, `DT_RELEASE_PRODUCT`, `DT_RELEASE_STAGE` | OneAgent | Already set by compose/Helm: tags each process group with `dt-insurance-demo-service:<name>` and enables release detection |

How OTel export is resolved (implemented identically in Python, Go, .NET, Node and the Java entrypoint):

```
OTEL_EXPORTER_OTLP_ENDPOINT set?  → use standard OTel env vars untouched (escape hatch)
OTEL_EXPORT_TARGET=auto           → collector if OTEL_COLLECTOR_ENDPOINT, else dynatrace if DT_ENV_URL+DT_API_TOKEN, else none
dynatrace                         → {DT_ENV_URL}/api/v2/otlp, http/protobuf, "Authorization: Bearer …" (platform token) or "Api-Token …" (classic), delta temporality
collector                         → OTEL_COLLECTOR_ENDPOINT, OTEL_COLLECTOR_PROTOCOL, OTEL_COLLECTOR_HEADERS, delta temporality
none                              → no exporters, logged once at startup
```

Each service logs its resolved target and endpoint at startup (never the token). Check it with `docker compose logs claims-service | grep -i otel`
or `kubectl logs deploy/claims-service | grep -i otel`.

---

## 3. Choose a OneAgent deployment model

### 3.1 Kubernetes (EKS or k3s): Dynatrace Operator (recommended)

`deploy/dynatrace/install-operator.sh` installs the Operator from `oci://public.ecr.aws/dynatrace/dynatrace-operator` and applies a DynaKube:

| DynaKube | File | Use when | Gives you |
|---|---|---|---|
| `cloudNativeFullStack` (default) | [dynakube-cloudnative.yaml](../deploy/dynatrace/dynakube-cloudnative.yaml) | EKS on EC2 nodes, k3s on EC2 | OneAgent DaemonSet (host, process, network, container metrics), code-module injection into app pods, log monitoring, ActiveGate (k8s monitoring, routing, metrics ingest, Live Debugger) |
| `applicationMonitoring` | [dynakube-appmonitoring.yaml](../deploy/dynatrace/dynakube-appmonitoring.yaml) (`DYNAKUBE_MODE=appmonitoring`) | EKS Fargate or locked-down clusters without host agents | Code-module injection only, plus ActiveGate k8s monitoring |

Both samples scope injection to the `lakeside-mutual` namespace with a `namespaceSelector` and enable **metadata enrichment**, which writes
`/var/lib/dynatrace/enrichment/*` into each pod. The OTel code in this repo reads those files, so OTel spans and metrics carry the same
k8s and Dynatrace entity context as OneAgent data.

Exclude the load generators from injection. They are traffic sources, not part of the app. The Helm chart already annotates the
`load-generator` and `browser-traffic` pods with `dynatrace.com/inject: "false"` (`loadGenerator.podAnnotations` / `browserTraffic.podAnnotations`).
With a host OneAgent on Docker, exclude the `locust` and `playwright`/Chromium processes with a process-monitoring rule if you want them out of the data.

Order matters: install the Operator **before** the app, or `kubectl -n lakeside-mutual rollout restart deploy` afterwards so pods get injected.

### 3.2 Docker Compose or a single VM: host OneAgent

Install OneAgent on the Docker host (Deploy Dynatrace → OneAgent → Linux; full-stack mode). It injects into every container automatically, with
no image changes, and monitors Postgres, nginx and all the runtimes. The `DT_TAGS`/`DT_RELEASE_*` variables in `docker-compose.yml` are picked up.

### 3.3 Local processes (`scripts/run-local.sh`)

Install OneAgent on the workstation, or skip OneAgent and run with `OTEL_AUTO_INSTRUMENTATION=true` plus `DT_ENV_URL`/`DT_API_TOKEN`
(OTel-only mode, §6).

---

## 4. Component by component

### 4.1 Java services (customer-core, customer-management-backend, customer-self-service-backend, policy-management-backend)

**OneAgent (automatic, nothing to add):**
- Spring MVC request handlers become services, and RestTemplate calls between services (and to quote-rating and billing) are traced end to end.
- JDBC statements to H2/Postgres are captured with SQL text and timing. This is how `policy.slowQuery` shows up as a slow `SELECT pg_sleep(?)`.
- JMS over the embedded ActiveMQ broker (self-service → policy-management quote requests, policy-created events) appears as messaging spans,
  so traces flow across the async hop.
- JVM metrics (heap, GC suspension, threads), memory and CPU profiling, exception analysis, and Hikari connection-pool behaviour (`customercore.connectionPoolExhaustion`).
- Log monitoring picks up the JSON stdout logs. Enable **Settings → Log Monitoring → Log enrichment** (on by default in new environments)
  so OneAgent injects `dt.trace_id`/`dt.span_id` into the logback output for log-trace correlation.

**OpenTelemetry (already in the code):** the services call `Span.current().setAttribute("feature_flag.key", …)` through the OTel API when a problem
pattern fires. OneAgent captures OTel API spans and attributes for Java, so the flag key appears on the PurePath. If you need it in
request attributes, allow-list `feature_flag.key` under *Settings → Server-side service monitoring → Span attributes*.

**OTel-only mode:** the image ships `/otel/opentelemetry-javaagent.jar`. With `OTEL_AUTO_INSTRUMENTATION=true` the entrypoint applies the
resolution rules from §2 and starts the JVM with `-javaagent`. Don't combine it with OneAgent injection on the same pod.

**Business events:** the three business flows (Quote-to-Policy, Claim-to-Payout, Premium collection) are captured by Dynatrace
from the services' log lines and spans, through OpenPipeline, plus one OneAgent HTTP capture rule. The Java services'
part of Quote-to-Policy comes from the capture rule on `POST /insurance-quote-requests` (the new request ID is in the
response body) and from their log lines (`Automatic quote: ... rated request N ...`, `The insurance quote for request N
has been accepted`, `Policy P issued for insurance quote request N ...`). The configuration, Business Flows and
dashboards are in [business-observability/](../business-observability/README.md).

**Release detection:** `DT_RELEASE_VERSION` (from `APP_VERSION`), `DT_RELEASE_PRODUCT=lakeside-mutual` and `DT_RELEASE_STAGE` are set by
compose and Helm, so *Releases* shows each version, and a version bump shows up as a deployment.

### 4.2 Embedded ActiveMQ broker (inside policy-management-backend)

- Messaging spans: automatic via OneAgent (JMS) in the Java services, plus STOMP in the Node risk server.
- Broker metrics (queue depth, enqueue/dequeue rates, useful for `policy.messagingBacklog`): JMX runs inside the monitored JVM.
  Activate the **Apache ActiveMQ** extension from the Dynatrace Hub, or define a JMX extension targeting `org.apache.activemq:type=Broker,*` on the
  `policy-management-backend` process group.

### 4.3 risk-management-server (Node.js, gRPC + STOMP)

- **OneAgent:** gRPC server calls, Node runtime metrics (event loop, GC, heap), and process crashes. `risk.processCrash` produces a
  *process crash* event plus Kubernetes container-restart events.
- **OTel (optional):** `otel.js` is a no-op unless `OTEL_AUTO_INSTRUMENTATION=true`, in which case it starts the Node SDK with auto-instrumentations.

### 4.4 quote-rating-service and feature-flag-service (Node.js)

- **OneAgent:** Express routes, outbound HTTP to customer-core and the flag service, and CPU profiling. `quote.cpuSpike` is a textbook
  CPU-hotspot demo: open the method-level hotspots during the spike.
- **OTel (implemented):** quote-rating exports `quotes.generated` (counter, by `product`) and `quotes.premium` (histogram) whenever the target ≠ `none`,
  even with OneAgent active (metrics don't duplicate). Traces come from OneAgent unless `OTEL_AUTO_INSTRUMENTATION=true`.
- **Business context:** every estimate and rating puts `quote.*` fields (product, premium, risk band, territory, …) on the span and the
  request log line. Dynatrace captures business events from those; the service sends none ([ARCHITECTURE §6.5](ARCHITECTURE.md#65-business-events)).
- **Flag events (implemented):** every toggle sends `CUSTOM_CONFIGURATION` to `/api/v2/events/ingest`, attached to the affected service's process
  group through `DT_EVENT_ENTITY_SELECTOR` (default `type(PROCESS_GROUP),tag("dt-insurance-demo-service:{service}")`, which matches the `DT_TAGS` every
  pod carries). Davis then lists the flag change as part of the problem's root-cause context. The control panel shows each event's delivery result.

### 4.5 claims-service (Python / FastAPI): OpenTelemetry required

OneAgent sees the Python process and container but does not auto-instrument Python code, so this service ships full OpenTelemetry instrumentation
(`services/claims-service/app/telemetry.py`):

| Signal | What |
|---|---|
| Traces | FastAPI server spans, httpx client spans to policy-management / fraud / billing (with `traceparent`, so they join the OneAgent PurePaths of the Java/.NET/Go services), SQLAlchemy DB spans. Attributes: `claim.id`, `claim.type`, `claim.amount`, `policy.id`, `customer.id`, `feature_flag.key` |
| Metrics | `claims.submitted` (by claim_type, decision), `claims.amount`, `claims.processing.duration`, all delta temporality |
| Logs | OTLP log export, plus JSON stdout with `trace_id`/`span_id` (OneAgent log monitoring also collects stdout; turn one off if you see duplicates) |
| Business context | `claim … received`, `claim … decided`, `claim … referred to an adjuster` and `claim … paid` log lines with `claim.*` fields (status, fraud score, decided by, payout); business events are captured from them in Dynatrace |

Set `DT_ENV_URL` and `DT_API_TOKEN` (or `OTEL_COLLECTOR_ENDPOINT`) and it works. The problem patterns `claims.errorRate` and
`claims.slowDocumentProcessing` are visible as failed spans with recorded exceptions and as a slow `claims.document_processing` child span.

### 4.6 fraud-detection-service (.NET 8)

- **OneAgent (primary):** ASP.NET Core requests, HttpClient calls, CLR metrics, exceptions and CPU profiling (`fraud.slowScoring`, `fraud.exceptionStorm`).
- **OTel (implemented):** meter `LakesideMutual.Fraud` → `fraud.score` histogram and `fraud.decisions` counter, exported whenever target ≠ `none`.
  ASP.NET Core and HttpClient tracing only with `OTEL_AUTO_INSTRUMENTATION=true`.

### 4.7 billing-service and payment-gateway-mock (Go): OpenTelemetry primary

- **OTel (implemented):** `otelhttp` server and client spans (billing → gateway is a clean "third-party" dependency), metrics `billing.payments`,
  `billing.payment.amount`, `billing.gateway.duration`, slog JSON logs with trace context plus the OTLP log bridge,
  including the business log lines `invoice created`, `payment completed`, `payment failed at the payment gateway`, `payment reminder sent`,
  `cover suspended for an unpaid invoice` and `payout completed`. Autopay collection runs are traced as `billing.collection_run` with one
  `billing.autopay_charge` span per invoice.
- **OneAgent:** the binaries are built with `CGO_ENABLED=1` and left unstripped, so OneAgent *can* auto-instrument them too. Pick one source
  of traces per service: either keep OTel (default) and disable OneAgent Go monitoring for these process groups
  (*Settings → Preferences → OneAgent features → Go*), or set `OTEL_EXPORT_TARGET=none` on them and let OneAgent trace them.
- `billing.gatewayLatency` and `billing.gatewayFailures` make the gateway slow or failing. Davis attributes the impact to the external dependency,
  and the failed payments in the Premium collection business flow quantify business impact (revenue not collected). Autopay
  charges that fail in every attempt turn into reminders, and later into suspended cover.

### 4.8 Frontends and web-gateway (nginx): Real User Monitoring

- **With OneAgent (Operator or host):** the nginx module traces the gateway and frontend containers and **auto-injects the RUM JavaScript**
  into HTML. Leave `DT_RUM_SNIPPET` empty. Split the RUM data into one frontend per app with
  [deploy/dynatrace/rum](../deploy/dynatrace/rum/README.md) (`configure_rum.py`, applied with dtctl):

  | Frontend | Frontend name | Routed by (k8s port / compose port) |
  |---|---|---|
  | Lakeside Mutual - Customer Portal | `lakeside-mutual-customer-portal` | domain of the gateway host (80 / 8000), `portal.<domain>` |
  | Lakeside Mutual - Agent Console | `lakeside-mutual-agent-console` | URL contains `host:8081` / `:8001`, domain `agents.<domain>` |
  | Lakeside Mutual - Underwriting Console | `lakeside-mutual-underwriting` | URL contains `host:8082` / `:8002`, domain `underwriting.<domain>` |
  | Lakeside Mutual - Problem Control Panel | `lakeside-mutual-control-panel` (RUM off) | URL contains `host:8083` / `:8003`, domains `control.` / `locust.<domain>` |

  The port rules sit above the portal's domain rule because domain rules ignore the port. The control panel has RUM
  disabled, so demo operator clicks stay out of the app's data.
- **User identifier:** the same script sets up `user.identifier` without the RUM JavaScript API: each app shows the
  signed-in customer or staff member in `#lm-signed-in-user` (`data-user-email`), a capture rule records it as
  `event_properties.user_email`, and a Lakeside OpenPipeline user-events pipeline copies it into `user.identifier`
  ([details](../deploy/dynatrace/rum/README.md#user-identifier)).
- **Without OneAgent (agentless RUM):** create an agentless web application in Dynatrace, copy its `<script …>` tag into `DT_RUM_SNIPPET`
  (compose) or `gateway.rumSnippet` (Helm), and the gateway injects it after `<head>` using `sub_filter`.
- **What you get:** user sessions from the Playwright browsers (`browser-traffic`) around the clock on the portal, agent console and underwriter console, from 50 customers, 8 agents and 5 underwriters who come back with the same browser (returning users), user actions for login, quote, claim and payment,
  Core Web Vitals, JS errors (`frontend.jsErrors` throws named errors like `ClaimFormValidationError`), and Session Replay if you enable it.
  The portal calls go through `/api/...` on the same origin, so RUM user actions link to the backend traces without extra CORS or
  correlation settings.
- Gateway logs are JSON with `$request_time`, `$upstream_response_time` and `$http_traceparent`. `stub_status` is at `/nginx_status`
  (private networks only), and the Dynatrace nginx extension can use it.

### 4.9 PostgreSQL

- From the app side, every service's DB calls (OneAgent JDBC for Java; OTel SQLAlchemy for Python; pgx calls under the Go request spans)
  show the statements and their latency.
- From the DB side, activate the **PostgreSQL** extension (Dynatrace Hub) on an ActiveGate that can reach the DB, either an environment
  ActiveGate in the VPC or the in-cluster ActiveGate with extension execution enabled. Create a monitoring user:
  ```sql
  CREATE USER dynatrace WITH PASSWORD '<password>';
  GRANT pg_monitor TO dynatrace;
  ```
  Endpoint: `postgres.lakeside-mutual.svc.cluster.local:5432` (k8s) or the RDS endpoint if you use `externalDatabase`.
  This adds connections, locks, cache hit ratio and top queries. `policy.slowQuery` and `customercore.connectionPoolExhaustion` are visible from both sides.

### 4.10 Kubernetes

The ActiveGate `kubernetes-monitoring` capability in the DynaKube connects the cluster automatically (named `lakeside-mutual-demo` via the
`automatic-kubernetes-api-monitoring` annotation). You get workloads, pods, nodes, k8s events (restarts from `risk.processCrash`, OOMKills
from `selfservice.memoryLeak`), resource requests vs usage, and the Kubernetes app. Optionally enable KSPM (security posture) in the DynaKube.

### 4.11 AWS

- **Option A (EKS):** connect the AWS account (*Settings → Cloud and virtualization → AWS*, or the AWS connection in the Clouds app) with a
  role-based connection. Enable EC2, EKS, ELB/NLB (the gateway's LoadBalancer), EBS (the Postgres PVC) and Auto Scaling.
- **Option B (EC2 + k3s):** the same AWS connection gives EC2 and EBS metrics. OneAgent (cloudNativeFullStack) covers the host itself.
- Tag the AWS resources (the eksctl and Terraform configs do) so Dynatrace can scope them to this demo.

### 4.12 Synthetic monitoring (complements the load generators)

- **HTTP monitors** on `http://<gateway>/health` and `http://<gateway>/api/quotes/estimate?product=auto&age=35&postalCode=8640`, every 5
  minutes from a public location. Where access is restricted (the gateway's `loadBalancerSourceRanges` on EKS; the EC2 + k3s security group,
  which admits only `allowed_cidrs` and, when enabled, the corporate VPN gateways), use a private Synthetic location in the VPC or allow the location's addresses.
- **Browser clickpath:** portal → Get a Quote → submit, using the same `data-testid` selectors the Playwright traffic uses.

---

## 5. Intermediary collector: Dynatrace OTel Collector or BindPlane

Set `OTEL_COLLECTOR_ENDPOINT` (Helm: `otel.collectorEndpoint`) and every OTel-instrumented service sends to the collector instead of Dynatrace:

```bash
# Dynatrace OTel Collector bundled in compose
docker compose --profile otel-collector up -d
OTEL_COLLECTOR_ENDPOINT=http://otel-collector:4318

# BindPlane: point at the BindPlane-managed agent/gateway OTLP receiver
OTEL_COLLECTOR_ENDPOINT=http://bindplane-agent.observability:4318
OTEL_COLLECTOR_PROTOCOL=http/protobuf          # or grpc with port 4317
OTEL_COLLECTOR_HEADERS=                        # only if your receiver requires a header
```

In BindPlane, create a configuration with an **OpenTelemetry (OTLP)** source and a **Dynatrace** destination
(`{DT_ENV_URL}/api/v2/otlp`, token with the ingest scopes above). Add a delta-temporality processor if you change `OTEL_COLLECTOR_METRICS_TEMPORALITY`.
[deploy/otel-collector/README.md](../deploy/otel-collector/README.md) has the bundled collector configs (including the `k8sattributes` variant) and BindPlane details.

On Kubernetes with the Operator, you can also enable the DynaKube **telemetryIngest** option (commented in `dynakube-cloudnative.yaml`),
which exposes an in-cluster OTLP endpoint. Point `OTEL_COLLECTOR_ENDPOINT` at that service.

---

## 6. OTel-only mode (no OneAgent anywhere)

For customers standardising on OpenTelemetry, or platforms where OneAgent can't run:

```bash
# compose
OTEL_AUTO_INSTRUMENTATION=true DT_ENV_URL=... DT_API_TOKEN=... docker compose up -d
# helm
helm upgrade --install lakeside deploy/helm/lakeside-mutual -f deploy/helm/lakeside-mutual/values-otel-only.yaml ...
```

| Runtime | OTel-only source |
|---|---|
| Java | OTel Java agent (bundled in each image) |
| Node | `@opentelemetry/auto-instrumentations-node` via `otel.js` |
| .NET | ASP.NET Core + HttpClient instrumentation |
| Python, Go | Already OTel (unchanged) |
| nginx / RUM | No server-side nginx spans; use `DT_RUM_SNIPPET` for agentless RUM |
| Hosts/k8s | Add the collector's `hostmetrics` / `kubeletstats` receivers (the ActiveGate `kubernetes-monitoring` capability can still be used for k8s without any OneAgent) |

This mode makes a good contrast demo: run one namespace with OneAgent and one in OTel-only mode to compare depth (code-level hotspots, memory
analysis and process crashes are OneAgent-only).

---

## 7. Avoiding duplicate data

| Situation | Do this |
|---|---|
| OneAgent injected **and** `OTEL_AUTO_INSTRUMENTATION=true` on Java/Node/.NET | Don't. Choose one per pod (the Helm `values-otel-only.yaml` assumes no OneAgent injection) |
| OneAgent injected into Go services with OTel exporting | Disable OneAgent Go monitoring for them, or set `OTEL_EXPORT_TARGET=none` on them |
| Python/Go logs via OTLP **and** OneAgent stdout log collection | Keep both for the demo (different `log.source`), or exclude those containers from OneAgent log ingest |
| Custom OTel metrics with OneAgent | No conflict. OneAgent does not produce these metrics |

---

## 8. Verify in Dynatrace (DQL)

```sql
// Traces from the OTel-instrumented services
fetch spans
| filter in(service.name, {"claims-service", "billing-service", "payment-gateway-mock"})
| summarize spans = count(), errors = countIf(otel.status_code == "ERROR"), by: {service.name, span.name}
| sort spans desc

// Custom insurance metrics
timeseries claims = sum(claims.submitted), by: {claim_type, decision}
timeseries p95_premium = percentile(quotes.premium, 95), by: {product}

// Logs from the app namespace, errors only, with the traces they belong to
fetch logs
| filter k8s.namespace.name == "lakeside-mutual" and loglevel == "ERROR"
| fields timestamp, k8s.workload.name, content, trace_id

// Business events per flow step (captured by Dynatrace, see business-observability/)
fetch bizevents
| filter startsWith(event.provider, "lakeside-mutual.")
| summarize count(), by: {event.provider, event.type}

// Feature-flag change events sent by the control panel
fetch events
| filter event.type == "CUSTOM_CONFIGURATION" and contains(event.name, "Feature flag")
| fields timestamp, event.name, feature_flag.key, feature_flag.enabled
```

---

## 9. Suggested demo storylines

| Story | Flag(s) | What to show |
|---|---|---|
| "Claims portal is failing" | `claims.errorRate` | Davis problem on an OTel-only Python service, the failed span with exception, the flag-change event as root-cause context, business impact on the Claim-to-Payout flow (claims submitted but not paid) |
| "Quotes are slow on Monday morning" | `quote.cpuSpike` | Response-time problem, CPU hotspot down to the function, RUM user actions affected on the portal |
| "Payments vendor is down" | `billing.gatewayFailures` / `billing.gatewayLatency` | Third-party dependency in the service flow, revenue impact in the Premium collection flow (`payment-failed` events, premium not collected), Go OTel traces joined to Python and Java |
| "Database meltdown" | `customercore.connectionPoolExhaustion` + `policy.slowQuery` | Cascading failures across the Java services, slow SQL, Postgres extension metrics |
| "Memory leak after release 1.1" | `selfservice.memoryLeak` (+ bump `APP_VERSION`) | Release detection, heap growth, GC suspension, OOMKill / restart events |
| "Underwriting queue backlog" | `policy.messagingBacklog` | Async JMS trace across services, growing quote turnaround |
| "Customers see errors in the browser" | `frontend.jsErrors` | RUM JS errors, affected sessions, Session Replay |
| "Risk engine keeps crashing" | `risk.processCrash` | Process crash events, k8s restarts, Davis grouping |

Reset everything with **Reset all** on the control panel (or `curl -X POST http://<gateway>:8003/api/flags/reset`; `:8083` on the k8s LoadBalancer, or `http://control.<domain>/api/flags/reset`), and Davis closes the problems.
