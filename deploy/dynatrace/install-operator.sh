#!/usr/bin/env bash
# Installs the Dynatrace Operator (Helm OCI chart) and a DynaKube scoped to the demo namespace.
# Run it BEFORE installing the lakeside-mutual chart, so the app pods get OneAgent injected at start.
#
# Required env:
#   DT_ENV_URL         https://<env-id>.live.dynatrace.com (no trailing slash; not the .apps URL)
#   DT_OPERATOR_TOKEN  operator token ("Kubernetes: Dynatrace Operator" template, see README.md)
# Optional env:
#   DT_INGEST_TOKEN    data ingest token (metrics.ingest, logs.ingest, openTelemetryTrace.ingest)
#   DYNAKUBE_MODE      cloudnative (default) | appmonitoring | none (operator only)
#   APP_NAMESPACE      namespace to inject into (default lakeside-mutual; created if missing)
#   CLUSTER_NAME       name of the cluster in Dynatrace (default lakeside-mutual-demo)
#   OPERATOR_VERSION   Helm chart version (default 1.11.1)
#   CSI_DRIVER         true|false (default true; required for cloudnative)
#   WAIT_TIMEOUT       kubectl wait timeout (default 600s)
#
# Usage: DT_ENV_URL=... DT_OPERATOR_TOKEN=... DT_INGEST_TOKEN=... ./deploy/dynatrace/install-operator.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DT_NAMESPACE="dynatrace"
DYNAKUBE_MODE="${DYNAKUBE_MODE:-cloudnative}"
APP_NAMESPACE="${APP_NAMESPACE:-lakeside-mutual}"
CLUSTER_NAME="${CLUSTER_NAME:-lakeside-mutual-demo}"
OPERATOR_VERSION="${OPERATOR_VERSION:-1.11.1}"
CSI_DRIVER="${CSI_DRIVER:-true}"
WAIT_TIMEOUT="${WAIT_TIMEOUT:-600s}"
DT_INGEST_TOKEN="${DT_INGEST_TOKEN:-}"

log()  { printf '\033[1;34m[dynatrace]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[dynatrace] WARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[dynatrace] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

for bin in kubectl helm; do
  command -v "$bin" >/dev/null 2>&1 || die "'$bin' is required but not installed."
done

[[ -n "${DT_ENV_URL:-}" ]] || die "DT_ENV_URL is not set (https://<env-id>.live.dynatrace.com)."
[[ -n "${DT_OPERATOR_TOKEN:-}" ]] || die "DT_OPERATOR_TOKEN is not set (see deploy/dynatrace/README.md for scopes)."
DT_ENV_URL="${DT_ENV_URL%/}"
DT_ENV_URL="${DT_ENV_URL%/api}"
if [[ "$DT_ENV_URL" == *".apps.dynatrace.com"* ]]; then
  warn "DT_ENV_URL looks like a platform (.apps) URL. The operator needs the classic URL, e.g. https://<env-id>.live.dynatrace.com"
fi

case "$DYNAKUBE_MODE" in
  cloudnative)   DYNAKUBE_FILE="$SCRIPT_DIR/dynakube-cloudnative.yaml"; CSI_DRIVER=true ;;
  appmonitoring) DYNAKUBE_FILE="$SCRIPT_DIR/dynakube-appmonitoring.yaml" ;;
  none)          DYNAKUBE_FILE="" ;;
  *) die "DYNAKUBE_MODE must be cloudnative, appmonitoring or none (got '$DYNAKUBE_MODE')." ;;
esac

log "Installing Dynatrace Operator $OPERATOR_VERSION into namespace '$DT_NAMESPACE' (CSI driver: $CSI_DRIVER)"
helm upgrade --install dynatrace-operator oci://public.ecr.aws/dynatrace/dynatrace-operator \
  --version "$OPERATOR_VERSION" \
  --namespace "$DT_NAMESPACE" --create-namespace \
  --set installCRD=true \
  --set "csidriver.enabled=$CSI_DRIVER" \
  --atomic --timeout 10m

log "Creating/updating token Secret '$DT_NAMESPACE/dynakube'"
secret_args=(--from-literal=apiToken="$DT_OPERATOR_TOKEN")
if [[ -n "$DT_INGEST_TOKEN" ]]; then
  secret_args+=(--from-literal=dataIngestToken="$DT_INGEST_TOKEN")
else
  warn "DT_INGEST_TOKEN not set: metric/log ingest through the ActiveGate (and telemetryIngest) will not work."
fi
kubectl -n "$DT_NAMESPACE" create secret generic dynakube "${secret_args[@]}" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null

log "Waiting for the operator and its webhook"
kubectl -n "$DT_NAMESPACE" rollout status deployment/dynatrace-operator --timeout="$WAIT_TIMEOUT"
kubectl -n "$DT_NAMESPACE" rollout status deployment/dynatrace-webhook --timeout="$WAIT_TIMEOUT"

log "Ensuring app namespace '$APP_NAMESPACE' exists"
kubectl create namespace "$APP_NAMESPACE" --dry-run=client -o yaml | kubectl apply -f - >/dev/null

if [[ -z "$DYNAKUBE_FILE" ]]; then
  log "DYNAKUBE_MODE=none: operator installed, no DynaKube applied."
  exit 0
fi

log "Applying DynaKube ($DYNAKUBE_MODE) for $DT_ENV_URL, namespace '$APP_NAMESPACE', cluster '$CLUSTER_NAME'"
sed -e "s#https://ENVIRONMENTID.live.dynatrace.com/api#${DT_ENV_URL}/api#" \
    -e "s#kubernetes.io/metadata.name: lakeside-mutual\$#kubernetes.io/metadata.name: ${APP_NAMESPACE}#" \
    -e "s#\"lakeside-mutual-demo\"#\"${CLUSTER_NAME}\"#" \
    -e "s#hostGroup: lakeside-mutual-demo#hostGroup: ${CLUSTER_NAME}#" \
    "$DYNAKUBE_FILE" | kubectl apply -f -

log "Waiting for the DynaKube to reach phase Running (up to $WAIT_TIMEOUT)"
if ! kubectl -n "$DT_NAMESPACE" wait dynakube/dynakube --for=jsonpath='{.status.phase}'=Running --timeout="$WAIT_TIMEOUT"; then
  warn "DynaKube is not Running yet. Check: kubectl -n $DT_NAMESPACE describe dynakube dynakube; kubectl -n $DT_NAMESPACE get pods"
fi

kubectl -n "$DT_NAMESPACE" get pods
log "Done. Install the app now (pods started earlier need: kubectl -n $APP_NAMESPACE rollout restart deploy)."
