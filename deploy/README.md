# Deploying Lakeside Mutual for Dynatrace

Every path runs the same services (docs/ARCHITECTURE.md §1) with the same variables (§3, §6). Pick one:

| Path | Best for | Dynatrace | Entry point | Guide |
|---|---|---|---|---|
| Local processes (no containers) | Developing one service | Host OneAgent (optional) + OTel direct | `scripts/run-local.sh` / `scripts/stop-local.sh` | [below](#local-processes) |
| Docker Compose | Laptop or a single Docker host | Host OneAgent + OTel direct | `docker compose up -d --build` | [below](#docker-compose) |
| Any Kubernetes via Helm | Existing clusters (AKS, GKE, OpenShift, kind, ...) | Dynatrace Operator (cloudNativeFullStack / applicationMonitoring) | `helm upgrade --install lakeside helm/lakeside-mutual` | [helm/lakeside-mutual/values.yaml](helm/lakeside-mutual/values.yaml), [dynatrace/](dynatrace/README.md) |
| Plain manifests | GitOps without Helm | as above | `helm template` output / kustomize | [k8s/](k8s/README.md) |
| **AWS option A: EKS** | Always-on, multi-node, production-like | Operator, cloudNativeFullStack + ActiveGate | `aws/eks/deploy.sh` | [aws/eks/](aws/eks/README.md) (~$370/month) |
| **AWS option B: EC2 + k3s** | Always-on, cheapest | Operator, cloudNativeFullStack + ActiveGate | `terraform apply` in `aws/ec2-k3s` (or `bootstrap.sh` on any VM) | [aws/ec2-k3s/](aws/ec2-k3s/README.md) (~$150/month) |
| OTel-only mode | Clusters/hosts without OneAgent | OTel auto-instrumentation (Java/Node/.NET) + SDKs, direct to Dynatrace | `-f values-otel-only.yaml` or `OTEL_AUTO_INSTRUMENTATION=true` | [helm/lakeside-mutual/values-otel-only.yaml](helm/lakeside-mutual/values-otel-only.yaml) |
| Collector / BindPlane mode | Central pipeline, filtering, fan-out | OTLP to a collector that forwards to Dynatrace | `OTEL_COLLECTOR_ENDPOINT=...` / `otel.collectorEndpoint` | [otel-collector/](otel-collector/README.md) |

All paths include continuous load: Locust (`load-generator`, diurnal shape, 5-25 users) and Playwright
(`browser-traffic`, real browser sessions for RUM). Only the gateway (and the Locust UI) is exposed:

| Gateway port (compose) | Service port (k8s LB) | Host name on port 80 (k8s) | What |
|---|---|---|---|
| 8000 | 80 | any other host | Customer portal |
| 8001 | 8081 | `agents.<domain>` | Call-center agent console |
| 8002 | 8082 | `underwriting.<domain>` | Underwriter console |
| 8003 | 8083 | `control.<domain>` | Feature flags / problem control panel |
| 8089 | 8089 (k3s) / port-forward | `locust.<domain>` | Locust UI |

The host names need a name that resolves to the gateway: `<ip-with-dashes>.sslip.io` for an IP (no setup), or a
wildcard record in your own zone. Use them where only port 80 gets through, such as the corporate VPN, whose
firewall resets HTTP on 8081-8089. The gateway serves the same routes on its compose port 8000.

## Folder map

```
docker-compose.yml, .env.example       Docker Compose (repo root)
deploy/postgres/init.sql               creates the six service databases
deploy/otel-collector/                 Dynatrace OTel Collector configs + k8s manifest, BindPlane guide
deploy/helm/lakeside-mutual/           Helm chart (+ values-eks / values-k3s / values-otel-only)
deploy/k8s/                            plain-manifest option (helm template / kustomize)
deploy/dynatrace/                      Dynatrace Operator install script + DynaKube samples, token scopes
deploy/aws/eks/                        eksctl cluster + deploy/destroy scripts
deploy/aws/ec2-k3s/                    Terraform (EC2 + k3s) + bootstrap.sh for any VM
scripts/run-local.sh, stop-local.sh    no-container local run
scripts/smoke_test.py                  end-to-end check against any deployment
.github/workflows/build-images.yml     builds and pushes all images to GHCR
.github/workflows/validate.yml         helm lint/template + kubeconform, compose config, terraform fmt/validate, shellcheck,
                                       demo user lists in sync, no business events sent from code
.github/workflows/smoke-test.yml       smoke test on a full compose stack after each image build
```

## Dynatrace credentials at a glance

| Credential | Used by | Scopes |
|---|---|---|
| `DT_ENV_URL` | everything | `https://<env-id>.live.dynatrace.com` (classic URL, no trailing slash) |
| `DT_API_TOKEN` (app token) | services: OTel direct export, flag-change events | Platform token (`dt0s16…`): `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`, `openpipeline:events.davis:ingest`. Classic token (`dt0c01…`): `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`, `events.ingest` |
| Operator token | Dynatrace Operator (k8s) | see [dynatrace/README.md](dynatrace/README.md#tokens-and-scopes) |
| Data ingest token | Operator / ActiveGate / telemetryIngest | `metrics.ingest`, `logs.ingest`, `openTelemetryTrace.ingest` |

Everything works without credentials too (OTel export resolves to `none`), which is handy for a first local run.

## Images

Images are `ghcr.io/marteagaj/dt-insurance-demo/<service-name>:<tag>` (§7), built by
[`.github/workflows/build-images.yml`](../.github/workflows/build-images.yml) for all 18 images (16 services from
§1 plus `load-generator` and `browser-traffic`): `latest` + short SHA on every push to `main`, semver on `v*` tags,
build-only on pull requests, optional `linux/arm64` via *Run workflow*.

**GHCR packages are private when first pushed.** Make each package public once
(GitHub > your profile/org > Packages > `<package>` > Package settings > Change visibility > Public) so clusters
can pull without credentials. Or keep them private and give the cluster a pull secret:

```bash
kubectl -n lakeside-mutual create secret docker-registry ghcr-pull \
  --docker-server=ghcr.io --docker-username=<github-user> --docker-password=<PAT with read:packages>
helm upgrade --install lakeside deploy/helm/lakeside-mutual -n lakeside-mutual --set 'global.image.pullSecrets[0].name=ghcr-pull'
```

For Docker Compose, `docker login ghcr.io` once, or build locally with `--build`.

Pin `IMAGE_TAG` / `global.image.tag` to a short SHA or semver tag when you want Dynatrace release tracking to show
real versions (`APP_VERSION` / `DT_RELEASE_VERSION` follow the tag).

## Local processes

```bash
scripts/run-local.sh                       # all services whose toolchain is installed
scripts/run-local.sh customer-core claims-service
scripts/stop-local.sh                      # or --clean to also delete logs and local data
```

Needs Java 21, Node 20+, Python 3.11+, Go 1.23+ and the .NET 8 SDK (missing toolchains are reported and those
services skipped). Java uses H2, claims SQLite, billing in-memory. Logs in `.local-logs/`. There is no gateway
locally: the frontends call the backends on their direct ports (portal http://localhost:3000, agents :3020,
underwriters :3010, control panel :8200). The new-service portal features need the gateway paths, so use Docker
Compose (http://localhost:8000) for the full demo.

## Docker Compose

```bash
cp .env.example .env            # optional: DT_ENV_URL, DT_API_TOKEN, ...
docker compose up -d --build    # or: docker compose pull && docker compose up -d
docker compose ps
```

Portal http://localhost:8000, agents :8001, underwriters :8002, control panel :8003, Locust :8089.
Profiles: `--profile otel-collector` (Dynatrace OTel Collector), `--profile admin` (spring-boot-admin on
127.0.0.1:9000). Memory limits total about 9 GB, sized for a 16 GB machine; Java services take 1-3 minutes to
become healthy. Reset everything with `docker compose down -v`.

### OneAgent on Docker hosts

Compose has no operator, so use a **host OneAgent** on the Docker host (Linux VM, EC2, or a Linux server; Docker
Desktop on macOS/Windows is not supported by OneAgent):

1. Dynatrace > *Deploy OneAgent* > Linux > download and run the installer on the host
   (`sudo /bin/sh Dynatrace-OneAgent-Linux.sh --set-monitoring-mode=fullstack --set-app-log-content-access=true`).
   Use the installer from your environment; it carries the right tenant and token.
2. Restart the containers (`docker compose up -d --force-recreate`) so OneAgent injects into processes started
   after the install.
3. OneAgent reads each container's `DT_TAGS` (`dt-insurance-demo-service=<service>`), which is how flag-change events
   attach to the right process groups (§5.1), and `DT_RELEASE_VERSION` / `DT_RELEASE_PRODUCT` / `DT_RELEASE_STAGE`
   for release detection.
4. Keep `OTEL_AUTO_INSTRUMENTATION=false` (the default) to avoid double instrumentation. The Python and Go OTel SDK
   data still flows when `DT_ENV_URL` / `DT_API_TOKEN` are set.
5. RUM: OneAgent injects the RUM tag into the nginx gateway automatically; leave `DT_RUM_SNIPPET` empty. Without
   OneAgent, paste the agentless snippet into `DT_RUM_SNIPPET`.

Without OneAgent, set `OTEL_AUTO_INSTRUMENTATION=true` for the OTel-only mode.

## Always-on checklist

* Images public (or pull secret set), tag pinned for releases.
* `DT_API_TOKEN` includes `events.ingest` (flag events -> Davis root cause).
* Operator + DynaKube installed **before** the app (or `kubectl rollout restart deploy` afterwards).
* Decide who can reach the exposed ports (`ALLOWED_CIDRS` on EKS; on EC2 `allowed_cidrs`, plus `dynatrace_vpn_gateways`
  while `allow_dynatrace_vpn` is true). `["0.0.0.0/0"]` makes the control panel and Locust public.
* Problem patterns are all off by default; drive them from the control panel (gateway port 8003 / service port 8083 /
  `control.<domain>` on port 80), or schedule them with `CHAOS_SCHEDULE`.
* Data is never pruned. Per-customer lists are capped at the newest 200 so the busiest demo customers stay loadable;
  wipe the Postgres volume/PVC to start fresh.
