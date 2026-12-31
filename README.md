# ![Lakeside Mutual Logo](./resources/logo-32x32.png) Lakeside Mutual for Dynatrace

An always-on **insurance** demo application for showing Dynatrace in a setting insurance customers recognise: quotes, policies,
claims, fraud scoring, premium billing and payouts. It is built on the open-source
[Lakeside Mutual](https://github.com/Microservice-API-Patterns/LakesideMutual) sample (see [NOTICE.md](NOTICE.md)). This repo extends it
with polyglot services, toggleable problem patterns, OpenTelemetry instrumentation, continuous synthetic load and deployment paths
for a laptop, Kubernetes, and AWS (EKS or a single EC2 instance).

* **Always fresh data**: Locust drives API traffic on a 24-hour diurnal curve, and headless Playwright browsers drive real user sessions for RUM. Neither ever stops.
* **Problems on demand**: 13 feature-flagged problem patterns (CPU spikes, slow SQL, pool exhaustion, memory leaks, error storms, slow third parties, crash loops, JS errors). Each toggle sends a Dynatrace configuration event, so Davis can name the change that caused the problem.
* **Every observability path**: OneAgent/Dynatrace Operator auto-instrumentation where it applies, OpenTelemetry where it is needed (and an OTel-only mode everywhere), and direct-to-Dynatrace or via-collector (Dynatrace OTel Collector, BindPlane) export controlled only by environment variables.

> **Monitoring guide:** [docs/MONITORING.md](docs/MONITORING.md) explains how to instrument every component with Dynatrace.
> **Architecture contract:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) lists ports, env vars, flags and OTel rules.

## Architecture

```
                         ┌──────────────────────── web-gateway (nginx) ─────────────────────────┐
  Customers  ──:8000──▶  │ /  customer portal (React)      /api/self-service  /api/quotes ...   │
  Agents     ──:8001──▶  │ /  agent console (React)        /api/customer-management (WebSocket) │
  Underwriter──:8002──▶  │ /  underwriting console (Vue)   /api/policy                          │
  Presenter  ──:8003──▶  │ /  feature-flag control panel                                        │
                         └───────────────────────────────────────────────────────────────────────┘
        │                     │                         │                       │
        ▼                     ▼                         ▼                       ▼
 customer-self-service   customer-management     policy-management ──ActiveMQ──▶ risk-management-server
   backend (Java) ──JMS──────────────────────▶    backend (Java)                    (Node, gRPC)
        │                     │                   │        │
        └──────────▶ customer-core (Java) ◀───────┘        ├──▶ quote-rating-service (Node)
                                                           └──▶ billing-service (Go) ──▶ payment-gateway-mock (Go)
 claims-service (Python) ──▶ policy-management, fraud-detection-service (.NET), billing-service
 feature-flag-service (Node) ◀── polled by every backend        PostgreSQL (one DB per service)
 load-generator (Locust) + browser-traffic (Playwright) ──▶ web-gateway
```

| Component | Tech | Port | Origin |
|---|---|---|---|
| [customer-core](services/customer-core) | Java 21 / Spring Boot | 8110 | upstream |
| [customer-management-backend](services/customer-management-backend) | Java 21 / Spring Boot + WebSocket | 8100 | upstream |
| [customer-self-service-backend](services/customer-self-service-backend) | Java 21 / Spring Boot + JMS | 8080 | upstream |
| [policy-management-backend](services/policy-management-backend) | Java 21 / Spring Boot + embedded ActiveMQ | 8090, 61613, 61616 | upstream, extended |
| [risk-management-server](services/risk-management-server) | Node.js / gRPC / STOMP | 50051 | upstream |
| [customer-self-service-frontend](services/customer-self-service-frontend) | React (adds Quote, Claims, Billing pages) | 80 | upstream, extended |
| [customer-management-frontend](services/customer-management-frontend) | React | 80 | upstream |
| [policy-management-frontend](services/policy-management-frontend) | Vue | 80 | upstream |
| [feature-flag-service](services/feature-flag-service) | Node.js / Express + control panel | 8200 | new |
| [quote-rating-service](services/quote-rating-service) | Node.js / Express | 8210 | new |
| [claims-service](services/claims-service) | Python / FastAPI (OpenTelemetry) | 8220 | new |
| [fraud-detection-service](services/fraud-detection-service) | .NET 8 minimal API | 8230 | new |
| [billing-service](services/billing-service) | Go (OpenTelemetry) | 8240 | new |
| [payment-gateway-mock](services/payment-gateway-mock) | Go (simulated third party) | 8250 | new |
| [web-gateway](services/web-gateway) | nginx (single entry point, RUM injection) | 8000-8003 | new |
| [load-generator](load-generator/locust) | Locust | 8089 | new |
| [browser-traffic](load-generator/browser) | Playwright (Chromium) | — | new |
| PostgreSQL 16 | one instance, six databases | 5432 | new |
| [spring-boot-admin](services/spring-boot-admin) | optional admin UI | 9000 | upstream |

### Business flows (what the load exercises)

1. **Instant estimate** (anonymous, the highest-volume path): portal → quote-rating-service.
2. **Quote → policy**: the customer requests a quote → JMS → policy-management auto-prices it via quote-rating-service → the customer comes
   back minutes later and accepts (or declines, or never comes back and the quote expires after 60 minutes) → a policy is created → the
   risk server is notified over ActiveMQ → billing opens the first premium invoice, due 15 minutes later.
3. **Claim**: the customer files a claim → claims-service verifies the policy, gets a fraud score, stores the claim, and auto-approves low-risk claims → billing pays out through the payment gateway.
4. **Premium payment**: billing-service charges autopay invoices in a collection run on the due date, and customers pay the others
   themselves → payment gateway. Unpaid invoices get a reminder at the due date and the cover is suspended 15 minutes later.
5. **Call center and underwriting**: agents search customers and interaction logs, and underwriters browse policies.

Flows 2-4 are modelled in Dynatrace as the Quote-to-Policy, Claim-to-Payout and Premium collection business flows, with
business events captured on the Dynatrace side from the services' logs, spans and one OneAgent HTTP capture rule (the
code sends none). The capture
configuration, Business Flows and dashboards are in [business-observability/](business-observability/README.md).

## Quick start (Docker Compose)

Requirements: Docker with about 12 GB of memory available to it.

```bash
git clone https://github.com/MarteagaJ/dt-insurance-demo.git && cd dt-insurance-demo
cp .env.example .env        # optionally set DT_ENV_URL / DT_API_TOKEN now (see "Connecting to Dynatrace")
docker compose up -d        # pulls images from GHCR; add --build to build locally
```

| URL | What |
|---|---|
| http://localhost:8000 | Customer portal. Log in as `admin@example.com` / `1password` (or any of the 50 seeded customers in `mock_users_small.csv`), or sign up |
| http://localhost:8001 | Call-center agent console ("Sign in" picks an agent, no password) |
| http://localhost:8002 | Underwriter console ("Sign in" picks an underwriter, no password) |
| http://localhost:8003 | **Problem-pattern control panel** |
| http://localhost:8089 | Locust (load generator) UI |

Stop it with `docker compose down` (add `-v` to wipe the databases).

Check that everything works end to end (login, quote → policy → invoice, claim → fraud → payout, payment, flags, load):

```bash
python3 scripts/smoke_test.py      # against any deployment: GATEWAY=http://<host> FLAGS_URL=... LOCUST_URL=... python3 scripts/smoke_test.py
```

CI runs the same smoke test on a full Docker Compose stack after every image build (`.github/workflows/smoke-test.yml`).

## Deployment options

All options run the same images, configured through the same environment variables. Full details are in [deploy/README.md](deploy/README.md).

| Option | When to use it | How |
|---|---|---|
| **1. Local processes** (no containers) | Hacking on one service | `scripts/run-local.sh` (needs Java 21, Node 20+, Python 3.12, Go 1.23, .NET 8; uses H2/SQLite/in-memory) · `scripts/stop-local.sh` |
| **2. Docker Compose** | Laptop or one Docker host; quickest demo | `docker compose up -d` (above). For Dynatrace, install a host OneAgent on the Docker host |
| **3. Any Kubernetes (Helm)** | Existing cluster (EKS, AKS, GKE, OpenShift, k3s, kind) | `helm upgrade --install lakeside deploy/helm/lakeside-mutual -n lakeside-mutual --create-namespace` + [Dynatrace Operator](deploy/dynatrace/README.md) |
| **4. AWS option A: EKS** | Always-on, multi-node, production-like | [`deploy/aws/eks/deploy.sh`](deploy/aws/eks/README.md): eksctl cluster → Operator + DynaKube → Helm app (about $370/month) |
| **5. AWS option B: EC2 + k3s** | Always-on, lowest cost | [`terraform apply`](deploy/aws/ec2-k3s/README.md) in `deploy/aws/ec2-k3s` (or `bootstrap.sh` on any VM) (about $150/month) |
| **OTel-only mode** | Customers without OneAgent, or showing pure OpenTelemetry | `OTEL_AUTO_INSTRUMENTATION=true` / `-f values-otel-only.yaml` |
| **Collector / BindPlane mode** | Central telemetry pipeline | `OTEL_COLLECTOR_ENDPOINT=http://<collector>:4318` / [deploy/otel-collector](deploy/otel-collector/README.md) |

Kubernetes quick path:

```bash
export DT_ENV_URL=https://<env-id>.live.dynatrace.com
export DT_OPERATOR_TOKEN=<operator token>  DT_INGEST_TOKEN=<data ingest token>
deploy/dynatrace/install-operator.sh                      # Operator + DynaKube (cloudNativeFullStack)
kubectl create namespace lakeside-mutual
kubectl -n lakeside-mutual create secret generic lakeside-dynatrace \
  --from-literal=DT_ENV_URL="$DT_ENV_URL" --from-literal=DT_API_TOKEN=<app token>
helm upgrade --install lakeside deploy/helm/lakeside-mutual -n lakeside-mutual \
  --set dynatrace.existingSecret=lakeside-dynatrace
kubectl -n lakeside-mutual get svc web-gateway             # LoadBalancer: ports 80, 8081, 8082, 8083
```

Install the Operator **before** the app so the pods are injected at startup (otherwise run `kubectl rollout restart` afterwards).
Set `DYNAKUBE_MODE=appmonitoring` for clusters where host agents aren't allowed (for example Fargate).

### Images

CI builds all 18 images to `ghcr.io/marteagaj/dt-insurance-demo/<service>:latest` (plus the short SHA, and semver on `v*` tags) via
`.github/workflows/build-images.yml`. Packages are private on first push: set each to **public** once in GitHub (Package settings), or configure
`global.image.pullSecrets`. To use your own registry, set `IMAGE_REGISTRY` (compose) or `global.image.registry` (Helm).

## Connecting to Dynatrace

You only set environment variables (or Helm values); the code already contains the instrumentation.

| Variable | Purpose |
|---|---|
| `DT_ENV_URL` | `https://<env-id>.live.dynatrace.com` (Managed: `https://<host>/e/<env-id>`) |
| `DT_API_TOKEN` | **Platform token** (`dt0s16…`, recommended): `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`, `openpipeline:events.davis:ingest`. Or a classic token (`dt0c01…`): `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`, `events.ingest`. The `Bearer`/`Api-Token` scheme is picked from the prefix |
| `OTEL_EXPORT_TARGET` | `auto` (default) · `dynatrace` · `collector` · `none` |
| `OTEL_COLLECTOR_ENDPOINT` / `_PROTOCOL` / `_HEADERS` | Send OTLP to a collector (for example a BindPlane agent) instead of directly to Dynatrace |
| `OTEL_AUTO_INSTRUMENTATION` | `true` loads OTel auto-instrumentation into the Java/Node/.NET services (OTel-only mode) |
| `DT_RUM_SNIPPET` | Agentless RUM `<script>` tag injected by the gateway when no OneAgent is present |

With `auto`, data goes to the collector if `OTEL_COLLECTOR_ENDPOINT` is set, otherwise to Dynatrace if both DT variables are set, otherwise nowhere.
OneAgent (host install or Operator) needs no app changes: it reads `DT_TAGS`, `DT_RELEASE_*` and the k8s metadata the deployment files already set.
See [docs/MONITORING.md](docs/MONITORING.md) for what is captured where and why.

## Running a demo: problem patterns

Open the control panel (`:8003` in compose, `:8083` on the k8s LoadBalancer, or `http://control.<domain>/` on port 80), switch a pattern on, tune its parameter, and Davis raises a problem within minutes.
The panel shows whether each flag-change event reached Dynatrace.

| Flag | Service | What happens | Good for showing |
|---|---|---|---|
| `quote.cpuSpike` | quote-rating (Node) | Event loop blocked by an actuarial loop | CPU hotspots, method-level code analysis |
| `policy.slowQuery` | policy-management (Java) | `pg_sleep` on policy reads | Database statement analysis, response-time root cause |
| `policy.messagingBacklog` | policy-management (Java) | Slow JMS consumer | Async/queue tracing across ActiveMQ |
| `customercore.connectionPoolExhaustion` | customer-core (Java) | DB connections held → pool exhausted | Failure-rate problems spanning several services |
| `selfservice.memoryLeak` | customer-self-service (Java) | Heap retained per request | Memory analysis, GC suspension, OOM restarts |
| `claims.errorRate` | claims (Python, OTel) | HTTP 500 on N% of claims | Failure analysis on OTel-instrumented services |
| `claims.slowDocumentProcessing` | claims (Python, OTel) | Slow child span | Distributed-trace waterfalls with OTel |
| `fraud.slowScoring` | fraud-detection (.NET) | CPU-bound scoring | .NET CPU profiling |
| `fraud.exceptionStorm` | fraud-detection (.NET) | Exceptions, some fatal | Exception analysis |
| `billing.gatewayLatency` | payment gateway (Go) | Slow third-party gateway | Third-party dependency impact |
| `billing.gatewayFailures` | payment gateway (Go) | 503s from the gateway | Business impact (failed payments, Premium collection flow) |
| `risk.processCrash` | risk-management (Node) | Process exits periodically | Process crashes, k8s restart events |
| `frontend.jsErrors` | customer portal (React) | Uncaught JS errors | RUM error analysis, user impact |

Optional `CHAOS_SCHEDULE` (on feature-flag-service) switches patterns on and off on a timetable, so recent problems exist even when nobody is
presenting. See [services/feature-flag-service/README.md](services/feature-flag-service/README.md).

## Operating the always-on demo

* **Load shape**: `LOAD_SHAPE=diurnal` (default) moves between `MIN_USERS` and `MAX_USERS` over 24h. Use `constant` with `LOCUST_USERS` for flat load. `BROWSER_CONCURRENCY` sets the number of parallel real browsers.
* **Data growth**: the load signs up customers and creates policies, claims and invoices continuously, and nothing prunes old rows. Listing endpoints page in the database: per-customer quote requests and policies return the newest 200 (`LAKESIDE_QUOTEREQUESTS_LISTLIMIT`, `LAKESIDE_POLICIES_LISTLIMIT`), because the 50 returning demo customers (some far more often than others) collect thousands of them over time. To start fresh, delete the Postgres volume/PVC (`docker compose down -v`, or `kubectl delete pvc` and restart).
* **Upgrades**: push to `main` → CI publishes `latest` → `kubectl -n lakeside-mutual rollout restart deploy`. Set `APP_VERSION` and `global.appVersion` to show Dynatrace release detection.
* **Access**: on Kubernetes, port 80 also routes by host name (`agents.`, `underwriting.`, `control.`, `locust.<domain>`, with for example `<ip-with-dashes>.sslip.io` as the domain) for networks that block ports 8081-8089, such as the corporate VPN. The EC2 + k3s security group admits `allowed_cidrs` (`["0.0.0.0/0"]` opens it to any IP) and, when enabled, the corporate full-tunnel VPN gateways; see [who can reach the demo](deploy/aws/ec2-k3s/README.md#who-can-reach-the-demo).
* **Costs**: see the AWS READMEs. Stop the EC2 instance or scale the EKS nodegroup to 0 when not needed.

## Repository layout

```
services/            all application services (upstream + new), one Dockerfile each
load-generator/      locust/ (API load) and browser/ (Playwright RUM traffic)
deploy/              helm chart, dynatrace operator + dynakube, rum, otel-collector, aws/{eks,ec2-k3s}, postgres init
business-observability/  business event capture, Business Flows and dashboards for the three business flows
docs/                ARCHITECTURE.md (contract), MONITORING.md (Dynatrace guide), upstream/ (original Lakeside docs)
scripts/             run-local.sh / stop-local.sh, smoke_test.py (end-to-end check)
skills/              shareable agent skills: lakeside-ec2-k3s-deploy (deploy + operate on EC2/k3s), lakeside-rum-config (RUM setup), dt-bizobs-configurator (business event capture, flows, dashboards), refine-repo-docs (doc accuracy audit)
docker-compose.yml   full stack for Docker
```

The original Lakeside Mutual documentation (domain model, Microservice API Patterns, FAQ, IDE setup) is preserved in [docs/upstream](docs/upstream/README.md).

## License

Eclipse Public License 2.0, the same as upstream Lakeside Mutual. See [LICENSE.md](LICENSE.md) and [NOTICE.md](NOTICE.md).
