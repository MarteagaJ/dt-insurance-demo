# Collector mode: Dynatrace OTel Collector or BindPlane

By default the services export OTLP straight to Dynatrace (`OTEL_EXPORT_TARGET=auto` with `DT_ENV_URL` +
`DT_API_TOKEN`). In **collector mode** they send OTLP to an intermediary instead, which holds the Dynatrace
credentials, batches, enriches and can filter or redact. The switch is one variable
(docs/ARCHITECTURE.md §6.2):

| Variable | Value |
|---|---|
| `OTEL_COLLECTOR_ENDPOINT` | base OTLP endpoint, e.g. `http://otel-collector:4318` (`auto` then resolves to `collector`) |
| `OTEL_COLLECTOR_PROTOCOL` | `http/protobuf` (default, port 4318) or `grpc` (port 4317) |
| `OTEL_COLLECTOR_HEADERS` | optional `k=v,k2=v2` headers, e.g. a BindPlane or gateway auth key |
| `OTEL_COLLECTOR_METRICS_TEMPORALITY` | leave empty (delta). Set `cumulative` only if the collector converts with `cumulativetodelta` |

Flag-change events (`events.ingest`) always go directly to `DT_ENV_URL`, so keep `DT_ENV_URL` / `DT_API_TOKEN`
set on the services if you want them; that token then only needs that scope. (The services send no business
events: Dynatrace captures them from spans, logs and RUM user events.)

## Files

| File | Use |
|---|---|
| `config.yaml` | Docker / VM: OTLP gRPC+HTTP receivers -> memory_limiter -> cumulativetodelta (metrics) -> batch -> `otlp_http` to `${DT_ENV_URL}/api/v2/otlp` with `Authorization: ${DT_AUTH_SCHEME:-Api-Token} ${DT_API_TOKEN}` |
| `config-k8s.yaml` | Same plus `k8sattributes` (pod, namespace, node, deployment, `metadata.dynatrace.com/*` annotations) |
| `k8s/otel-collector.yaml` | ServiceAccount + ClusterRole/Binding (for k8sattributes) + ConfigMap (embeds `config-k8s.yaml`) + Deployment + Service |

Image: `ghcr.io/dynatrace/dynatrace-otel-collector/dynatrace-otel-collector:0.63.0` (pinned; check
[releases](https://github.com/Dynatrace/dynatrace-otel-collector/releases) when upgrading). The OTLP/HTTP exporter
is configured under its current component name `otlp_http` (older collector versions called it `otlphttp`).

Collector token scopes: `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`.

## Docker Compose

```bash
# .env
OTEL_COLLECTOR_ENDPOINT=http://otel-collector:4318
DT_ENV_URL=https://abc12345.live.dynatrace.com
DT_API_TOKEN=dt0c01....

docker compose --profile otel-collector up -d
docker compose logs -f otel-collector
```

## Kubernetes

```bash
kubectl apply -n lakeside-mutual -f deploy/otel-collector/k8s/otel-collector.yaml
helm upgrade lakeside deploy/helm/lakeside-mutual -n lakeside-mutual --reuse-values \
  --set otel.collectorEndpoint=http://otel-collector:4318
```

The Deployment reads `DT_ENV_URL` / `DT_API_TOKEN` from the chart's Secret `lakeside-mutual-dynatrace`.
Alternatively, use the operator-managed collector: enable `telemetryIngest` in the DynaKube
(`deploy/dynatrace/dynakube-cloudnative.yaml`) and point `otel.collectorEndpoint` at
`http://dynakube-telemetry-ingest.dynatrace.svc:4318`.

## BindPlane

[BindPlane](https://observiq.com/bindplane) manages fleets of OpenTelemetry collectors (BindPlane agents /
BDOT collectors) and their pipelines from a central UI. The services don't need anything BindPlane-specific:
they speak plain OTLP.

1. **Install a BindPlane agent or gateway collector** reachable from the services: a container on the
   compose network, a Deployment/DaemonSet in the cluster (BindPlane generates the install command or Helm values),
   or an agent on the VM.
2. **Create a configuration** in BindPlane for that agent:
   * **Source**: *OpenTelemetry (OTLP)*, gRPC 4317 and/or HTTP 4318, listening on `0.0.0.0`.
   * **Processors** (recommended): *Batch*; *Delta temporality* / cumulative-to-delta for metrics if you set
     `OTEL_COLLECTOR_METRICS_TEMPORALITY=cumulative`; optional masking/filtering (for example drop
     `/health` spans or redact card numbers in payment logs).
   * **Destination**: *Dynatrace*. Enter the environment URL (`https://<env-id>.live.dynatrace.com`) and an API
     token with `openTelemetryTrace.ingest`, `metrics.ingest`, `logs.ingest`. If your BindPlane version has no
     native Dynatrace destination for all three signals, use the generic *OTLP (HTTP)* destination with endpoint
     `https://<env-id>.live.dynatrace.com/api/v2/otlp`, header `Authorization: Api-Token <token>` (classic) or `Authorization: Bearer <token>` (platform token), and
     delta temporality for metrics.
3. **Roll out** the configuration to the agent.
4. **Point the services at it**:
   * Docker Compose: `OTEL_COLLECTOR_ENDPOINT=http://bindplane-agent:4318` in `.env`
     (attach the agent container to the `lakeside-mutual_default` network).
   * Helm: `--set otel.collectorEndpoint=http://bindplane-agent.bindplane.svc:4318`
     (and `--set otel.collectorHeaders=x-bindplane-key=...` if the receiver requires a header; stored in the Secret).
   * Local processes: export `OTEL_COLLECTOR_ENDPOINT=http://localhost:4318` before `scripts/run-local.sh`.
5. **Check**: every service logs its resolved OTel target and endpoint once at startup (§6.2); BindPlane shows
   throughput on the source; in Dynatrace look for `service.name` values from docs/ARCHITECTURE.md §1 under
   *Distributed Traces* and *Services*.

OneAgent is unaffected by collector mode: OneAgent data always goes through its own channel (ActiveGate or
direct), and W3C trace context still stitches OneAgent and OTel spans together.

**Token type:** the bundled configs send `${DT_AUTH_SCHEME:-Api-Token} ${DT_API_TOKEN}`. For a platform token (`dt0s16…`, scopes `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`) set `DT_AUTH_SCHEME=Bearer` on the collector.
