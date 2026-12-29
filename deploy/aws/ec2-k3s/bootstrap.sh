#!/usr/bin/env bash
# Installs the whole demo on one Linux VM (any cloud or on-prem): k3s + helm + Dynatrace Operator/DynaKube
# + the lakeside-mutual Helm chart (values-k3s.yaml). Used by the Terraform user data, and works on its own:
#
#   sudo DT_ENV_URL=https://abc12345.live.dynatrace.com \
#        DT_OPERATOR_TOKEN=dt0c01... DT_INGEST_TOKEN=dt0c01... DT_API_TOKEN=dt0c01... \
#        bash deploy/aws/ec2-k3s/bootstrap.sh
#
# Or without a checkout:
#   curl -fsSL https://raw.githubusercontent.com/MarteagaJ/dt-insurance-demo/main/deploy/aws/ec2-k3s/bootstrap.sh -o bootstrap.sh
#   sudo DT_ENV_URL=... bash bootstrap.sh
#
# Env (all optional except DT_ENV_URL when you want Dynatrace):
#   DT_ENV_URL, DT_OPERATOR_TOKEN, DT_INGEST_TOKEN, DT_API_TOKEN
#   DYNAKUBE_MODE   cloudnative (default) | appmonitoring | none. Without DT_OPERATOR_TOKEN: none.
#   OTEL_ONLY       true adds values-otel-only.yaml (default: true when DYNAKUBE_MODE=none)
#   CLUSTER_NAME    Dynatrace cluster name / host group (default lakeside-mutual-<hostname>)
#   IMAGE_TAG       (latest)   NAMESPACE (lakeside-mutual)   RELEASE (lakeside)
#   K3S_VERSION     e.g. v1.34.3+k3s1 (default: stable channel)
#   REPO_URL / REPO_BRANCH / REPO_DIR   used when the script does not run from a checkout
#   HELM_EXTRA_ARGS extra helm arguments
#   SMALL_HOST=true for 8 GB machines: disables browser traffic and lowers requests
set -euo pipefail

log()  { printf '\033[1;32m[bootstrap]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[bootstrap] WARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[bootstrap] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[[ "$(id -u)" -eq 0 ]] || die "Run as root (sudo)."
[[ "$(uname -s)" == "Linux" ]] || die "Linux only (use docker compose on macOS/Windows)."

NAMESPACE="${NAMESPACE:-lakeside-mutual}"
RELEASE="${RELEASE:-lakeside}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
K3S_VERSION="${K3S_VERSION:-}"
REPO_URL="${REPO_URL:-https://github.com/MarteagaJ/dt-insurance-demo}"
REPO_BRANCH="${REPO_BRANCH:-main}"
REPO_DIR="${REPO_DIR:-/opt/dt-insurance-demo}"
HELM_EXTRA_ARGS="${HELM_EXTRA_ARGS:-}"
SMALL_HOST="${SMALL_HOST:-false}"
CLUSTER_NAME="${CLUSTER_NAME:-lakeside-mutual-$(hostname -s)}"
DT_ENV_URL="${DT_ENV_URL:-}"
DT_ENV_URL="${DT_ENV_URL%/}"
DT_OPERATOR_TOKEN="${DT_OPERATOR_TOKEN:-}"
DT_INGEST_TOKEN="${DT_INGEST_TOKEN:-}"
DT_API_TOKEN="${DT_API_TOKEN:-}"
DYNAKUBE_MODE="${DYNAKUBE_MODE:-cloudnative}"
if [[ -z "$DT_OPERATOR_TOKEN" || -z "$DT_ENV_URL" ]]; then
  [[ "$DYNAKUBE_MODE" != "none" ]] && warn "DT_ENV_URL/DT_OPERATOR_TOKEN missing: skipping the Dynatrace Operator."
  DYNAKUBE_MODE=none
fi
if [[ "$DYNAKUBE_MODE" == "none" ]]; then OTEL_ONLY="${OTEL_ONLY:-true}"; else OTEL_ONLY="${OTEL_ONLY:-false}"; fi
export DT_ENV_URL DT_OPERATOR_TOKEN DT_INGEST_TOKEN

command -v curl >/dev/null 2>&1 || die "curl is required."

# Kernel limits for many containers + Chromium.
cat > /etc/sysctl.d/90-lakeside.conf <<'SYSCTL'
fs.inotify.max_user_instances = 1024
fs.inotify.max_user_watches = 524288
vm.max_map_count = 262144
SYSCTL
sysctl --system >/dev/null

# 1. k3s ----------------------------------------------------------------------
if ! command -v k3s >/dev/null 2>&1; then
  log "Installing k3s ${K3S_VERSION:-(stable)} with Traefik disabled (ServiceLB publishes the gateway)"
  curl -sfL https://get.k3s.io | \
    INSTALL_K3S_VERSION="$K3S_VERSION" \
    INSTALL_K3S_EXEC="server --disable traefik --write-kubeconfig-mode 0644" sh -
else
  log "k3s already installed"
fi
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
grep -q 'KUBECONFIG=/etc/rancher/k3s/k3s.yaml' /etc/profile.d/k3s.sh 2>/dev/null || \
  echo 'export KUBECONFIG=/etc/rancher/k3s/k3s.yaml' > /etc/profile.d/k3s.sh

log "Waiting for the node to be Ready"
for _ in $(seq 1 60); do
  kubectl get nodes 2>/dev/null | grep -q ' Ready' && break
  sleep 5
done
kubectl wait --for=condition=Ready node --all --timeout=300s

# 2. helm ---------------------------------------------------------------------
if ! command -v helm >/dev/null 2>&1; then
  log "Installing helm 3"
  curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
fi

# 3. Repo (chart + scripts) ---------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d "$SCRIPT_DIR/../../helm/lakeside-mutual" ]]; then
  REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
else
  command -v git >/dev/null 2>&1 || { apt-get update -y && apt-get install -y git; } || die "git is required."
  if [[ ! -d "$REPO_DIR/.git" ]]; then
    log "Cloning $REPO_URL ($REPO_BRANCH) to $REPO_DIR"
    git clone --depth 1 --branch "$REPO_BRANCH" "$REPO_URL" "$REPO_DIR"
  fi
  REPO_ROOT="$REPO_DIR"
fi
CHART="$REPO_ROOT/deploy/helm/lakeside-mutual"
log "Using chart $CHART"

# 4. Dynatrace ----------------------------------------------------------------
if [[ "$DYNAKUBE_MODE" != "none" ]]; then
  DYNAKUBE_MODE="$DYNAKUBE_MODE" APP_NAMESPACE="$NAMESPACE" CLUSTER_NAME="$CLUSTER_NAME" \
    bash "$REPO_ROOT/deploy/dynatrace/install-operator.sh"
fi

# 5. App ----------------------------------------------------------------------
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
secret_args=()
[[ -n "$DT_ENV_URL" ]] && secret_args+=(--from-literal=DT_ENV_URL="$DT_ENV_URL")
[[ -n "$DT_API_TOKEN" ]] && secret_args+=(--from-literal=DT_API_TOKEN="$DT_API_TOKEN")
kubectl -n "$NAMESPACE" create secret generic lakeside-mutual-dynatrace ${secret_args[@]+"${secret_args[@]}"} \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null

helm_args=(
  upgrade --install "$RELEASE" "$CHART"
  --namespace "$NAMESPACE"
  -f "$CHART/values-k3s.yaml"
  --set dynatrace.existingSecret=lakeside-mutual-dynatrace
  --set-string global.image.tag="$IMAGE_TAG"
  --set-string global.deploymentEnv=demo-k3s
)
[[ "$OTEL_ONLY" == "true" ]] && helm_args+=(-f "$CHART/values-otel-only.yaml")
if [[ "$SMALL_HOST" == "true" ]]; then
  helm_args+=(--set browserTraffic.enabled=false --set loadGenerator.maxUsers=10)
fi
# shellcheck disable=SC2206
[[ -n "$HELM_EXTRA_ARGS" ]] && helm_args+=($HELM_EXTRA_ARGS)

log "Installing Helm release $RELEASE (image tag $IMAGE_TAG, OTel-only: $OTEL_ONLY)"
helm "${helm_args[@]}"

log "Waiting for the Java backends (up to 10 minutes)"
kubectl -n "$NAMESPACE" rollout status deploy/customer-self-service-backend --timeout=600s || warn "still starting; check kubectl -n $NAMESPACE get pods"

# 6. Summary ------------------------------------------------------------------
ip=""
if token="$(curl -fsS -m 2 -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' 2>/dev/null)"; then
  ip="$(curl -fsS -m 2 -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4 2>/dev/null || true)"
fi
[[ -n "$ip" ]] || ip="$(hostname -I | awk '{print $1}')"

cat <<INFO

Lakeside Mutual is running on k3s (namespace $NAMESPACE).
  Customer portal        http://$ip/
  Call-center console    http://$ip:8081/
  Underwriter console    http://$ip:8082/
  Problem control panel  http://$ip:8083/
  Locust UI              http://$ip:8089/
  By host name, port 80  http://agents.${ip//./-}.sslip.io/  (also underwriting., control., locust.)
                         for networks that block 8081-8089, such as the corporate VPN
  kubectl                export KUBECONFIG=/etc/rancher/k3s/k3s.yaml; kubectl -n $NAMESPACE get pods
INFO
