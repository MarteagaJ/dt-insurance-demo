# Dynatrace on Kubernetes (Operator + DynaKube)

This folder installs the Dynatrace Operator and a DynaKube so OneAgent monitors the
`lakeside-mutual` namespace. It is used by the EKS and EC2/k3s scripts and works on any cluster.

| File | Purpose |
|---|---|
| `install-operator.sh` | Helm-installs the operator (`oci://public.ecr.aws/dynatrace/dynatrace-operator`, pinned 1.11.1), creates the `dynatrace/dynakube` token Secret, applies a DynaKube and waits for it |
| `dynakube-cloudnative.yaml` | `cloudNativeFullStack` + ActiveGate (recommended) |
| `dynakube-appmonitoring.yaml` | `applicationMonitoring` only, for clusters where host agents are not allowed |

Both DynaKubes use `dynatrace.com/v1beta6` (operator 1.11; `v1beta5` is still served) and scope injection with
`namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: lakeside-mutual}}`. That label exists on every
namespace automatically, so you don't need to label anything yourself.

## Install

```bash
export DT_ENV_URL=https://abc12345.live.dynatrace.com     # classic URL, no trailing slash
export DT_OPERATOR_TOKEN=dt0c01....                       # operator token
export DT_INGEST_TOKEN=dt0c01....                         # data ingest token
DYNAKUBE_MODE=cloudnative ./deploy/dynatrace/install-operator.sh   # or appmonitoring | none
```

Optional: `APP_NAMESPACE` (default `lakeside-mutual`), `CLUSTER_NAME` (default `lakeside-mutual-demo`,
also used as host group), `OPERATOR_VERSION`, `CSI_DRIVER`.

Install the operator **before** the app. Pods that started earlier are not instrumented until restarted:
`kubectl -n lakeside-mutual rollout restart deploy`.

## Tokens and scopes

Three kinds of credentials are involved. The operator and data-ingest tokens are classic access tokens (the
DynaKube secret format). The app token can be a platform token (recommended) or a classic token.

| Token | Where it goes | Scopes |
|---|---|---|
| **Operator token** (`apiToken` in Secret `dynatrace/dynakube`) | Dynatrace Operator: downloads OneAgent/ActiveGate, creates ActiveGate tokens, registers the cluster | `Create ActiveGate tokens` (`activeGateTokenManagement.create`), `Read entities` (`entities.read`), `Read settings` (`settings.read`), `Write settings` (`settings.write`), `Access problem and event feed, metrics, and topology` (`DataExport`), `PaaS integration - Installer download` (`InstallerDownload`). Use the **Kubernetes: Dynatrace Operator** token template in *Access tokens*. |
| **Data ingest token** (`dataIngestToken` in Secret `dynatrace/dynakube`) | Metric/log ingest through the ActiveGate and OneAgent, the operator's `telemetryIngest` collector | `Ingest metrics` (`metrics.ingest`), `Ingest logs` (`logs.ingest`), `Ingest OpenTelemetry traces` (`openTelemetryTrace.ingest`). Template: **Kubernetes: Data Ingest**. |
| **App token** (`DT_API_TOKEN`, Helm `dynatrace.apiToken`, docs/ARCHITECTURE.md §6.6) | The services: direct OTLP export, feature-flag change events, business events | **Platform token** (`dt0s16…`, recommended, sent as `Bearer`): `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`, `openpipeline:events.davis:ingest`, `openpipeline:bizevents:ingest`. Or a classic token (`dt0c01…`, sent as `Api-Token`): `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`, `events.ingest`, `bizevents.ingest`. The services detect the type from the prefix. |

How the OTel side fits in:

* **OneAgent mode (default)**: OneAgent traces Java/Node/.NET/Go/nginx. The Python and Go services
  also send OTel traces/metrics/logs with the app token (`OTEL_EXPORT_TARGET=auto` resolves to `dynatrace`).
  OneAgent and OTel spans join the same distributed traces through W3C trace context.
* **Collector mode**: set the chart's `otel.collectorEndpoint`. The app then needs no OTLP scopes (only
  `events.ingest` and `bizevents.ingest` for events), and the collector holds a token with the three ingest
  scopes: the Dynatrace OTel Collector (`deploy/otel-collector`), BindPlane, or the operator-managed
  `telemetryIngest` collector (commented block in `dynakube-cloudnative.yaml`, uses the data ingest token,
  endpoint `http://dynakube-telemetry-ingest.dynatrace.svc:4318`).
* **OTel-only mode** (no operator): `values-otel-only.yaml` turns on OTel auto-instrumentation and
  exports with the app token.

## What each mode instruments

| Capability | cloudNativeFullStack | applicationMonitoring | OTel-only (no operator) |
|---|---|---|---|
| Host, process, container, network metrics | Yes (OneAgent DaemonSet) | No | No (add the collector's hostmetrics/kubeletstats) |
| Java / Node.js / .NET / Go / nginx traces | Yes (code modules) | Yes (code modules) | Java/Node/.NET via OTel auto-instrumentation; Go/Python via SDK; nginx not traced |
| Python (claims-service) traces | OTel SDK (OneAgent sees the process) | OTel SDK | OTel SDK |
| RUM injection in nginx (web-gateway) | Automatic | Automatic | Manual: `gateway.rumSnippet` |
| Pod logs | OneAgent log monitoring (`logMonitoring`) | Optional standalone log module | OTel logs from Python/Go only |
| Kubernetes workloads, events, cluster health | ActiveGate `kubernetes-monitoring` | ActiveGate `kubernetes-monitoring` | No |
| Live Debugger | ActiveGate `debugging` | ActiveGate `debugging` | No |
| Process crash / OOM detection (`risk.processCrash`, `selfservice.memoryLeak`) | Full | Partial (k8s events only) | k8s restarts only |
| Metadata enrichment (`/var/lib/dynatrace/enrichment`) | Yes | Yes | No |

## RUM frontends

After the first sessions arrive, split the RUM data into one frontend per Lakeside app (customer portal, agent
console, underwriting console, control panel with RUM off): see [rum/README.md](rum/README.md).

## Troubleshooting

```bash
kubectl -n dynatrace get dynakube dynakube -o jsonpath='{.status.phase}{"\n"}'
kubectl -n dynatrace describe dynakube dynakube           # token / validation errors
kubectl -n dynatrace logs deploy/dynatrace-operator
kubectl -n lakeside-mutual get pod -l app.kubernetes.io/name=claims-service -o yaml | grep -i dynatrace   # injection annotations
```

* `apiUrl` must end in `/api` and use the classic `live` URL (the script adds `/api`).
* On k3s the CSI driver works with the default kubelet path; no extra values are needed.
* Uninstall: `kubectl delete dynakube -n dynatrace dynakube && helm uninstall dynatrace-operator -n dynatrace`.
