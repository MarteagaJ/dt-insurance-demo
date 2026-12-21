#!/usr/bin/env bash
# One-shot EKS deployment: cluster -> Dynatrace Operator + DynaKube -> lakeside-mutual Helm chart.
#
# Required env:
#   DT_ENV_URL          https://<env-id>.live.dynatrace.com
#   DT_OPERATOR_TOKEN   operator token  (deploy/dynatrace/README.md)
# Recommended:
#   DT_INGEST_TOKEN     data ingest token
#   DT_API_TOKEN        app token (OTel / events / bizevents)
#   DT_OWNER_EMAIL      tag dt_owner_email (Dynatrace tagging policy): your @dynatrace.com address
# Optional:
#   CLUSTER_NAME (lakeside-mutual-demo)  AWS_REGION (us-east-1)  NAMESPACE (lakeside-mutual)
#   RELEASE (lakeside)  IMAGE_TAG (latest)  DYNAKUBE_MODE (cloudnative|appmonitoring|none)
#   ALLOWED_CIDRS       comma-separated CIDRs allowed to reach the gateway LB (default: open)
#   HELM_EXTRA_ARGS     extra args for helm upgrade, e.g. "--set browserTraffic.enabled=false"
#   SKIP_CLUSTER=true   reuse the current kubectl context (any existing EKS cluster)
#   DT_OWNER_TEAM       tag dt_owner_team: R&D Dynamic Security Group (rd-sg-...), fallback owner
#   SHOULD_BE_RESERVED  tag ShouldBeReserved: TRUE if the cluster runs longer than 3 months (default FALSE)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
CHART="$REPO_ROOT/deploy/helm/lakeside-mutual"

CLUSTER_NAME="${CLUSTER_NAME:-lakeside-mutual-demo}"
AWS_REGION="${AWS_REGION:-us-east-1}"
NAMESPACE="${NAMESPACE:-lakeside-mutual}"
RELEASE="${RELEASE:-lakeside}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
DYNAKUBE_MODE="${DYNAKUBE_MODE:-cloudnative}"
ALLOWED_CIDRS="${ALLOWED_CIDRS:-}"
HELM_EXTRA_ARGS="${HELM_EXTRA_ARGS:-}"
SKIP_CLUSTER="${SKIP_CLUSTER:-false}"
DT_OWNER_EMAIL="${DT_OWNER_EMAIL:-}"
DT_OWNER_TEAM="${DT_OWNER_TEAM:-}"
SHOULD_BE_RESERVED="$(printf '%s' "${SHOULD_BE_RESERVED:-FALSE}" | tr '[:lower:]' '[:upper:]')"

log()  { printf '\033[1;32m[eks]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[eks] WARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[eks] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

for bin in aws eksctl kubectl helm; do
  command -v "$bin" >/dev/null 2>&1 || die "'$bin' is required (see deploy/aws/eks/README.md)."
done
[[ -n "${DT_ENV_URL:-}" ]] || die "DT_ENV_URL is not set."
if [[ "$DYNAKUBE_MODE" != "none" && -z "${DT_OPERATOR_TOKEN:-}" ]]; then
  die "DT_OPERATOR_TOKEN is not set (or use DYNAKUBE_MODE=none for OTel-only)."
fi
aws sts get-caller-identity --query Arn --output text >/dev/null || die "AWS credentials are not configured."
[[ "$DT_OWNER_EMAIL" =~ ^[^@[:space:]]+@dynatrace\.com$ ]] \
  || die "Set DT_OWNER_EMAIL to your @dynatrace.com address (mandatory tag dt_owner_email)."
[[ -z "$DT_OWNER_TEAM" || "$DT_OWNER_TEAM" == rd-sg-* ]] \
  || die "DT_OWNER_TEAM must be an R&D Dynamic Security Group name (rd-sg-...)."
[[ "$SHOULD_BE_RESERVED" == TRUE || "$SHOULD_BE_RESERVED" == FALSE ]] \
  || die "SHOULD_BE_RESERVED must be TRUE or FALSE."

log "AWS identity: $(aws sts get-caller-identity --query Arn --output text)"

# 1. Cluster ------------------------------------------------------------------
if [[ "$SKIP_CLUSTER" != "true" ]]; then
  if eksctl get cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" >/dev/null 2>&1; then
    log "Cluster $CLUSTER_NAME already exists in $AWS_REGION, reusing it."
  else
    log "Creating EKS cluster $CLUSTER_NAME in $AWS_REGION (about 15-20 minutes)"
    tmp_cfg="$(mktemp)"
    trap 'rm -f "$tmp_cfg"' EXIT
    sed -e "s/^  name: lakeside-mutual-demo$/  name: ${CLUSTER_NAME}/" \
        -e "s/^  region: us-east-1$/  region: ${AWS_REGION}/" \
        -e "s/REPLACE_SHOULD_BE_RESERVED/${SHOULD_BE_RESERVED}/" \
        "$SCRIPT_DIR/cluster.yaml" \
      | awk -v email="$DT_OWNER_EMAIL" -v team="$DT_OWNER_TEAM" '
          /dt_owner_email: REPLACE_OWNER_EMAIL$/ {
            indent = $0; sub(/dt_owner_email:.*/, "", indent)
            print indent "dt_owner_email: " email
            if (team != "") print indent "dt_owner_team: " team
            next
          }
          { print }' > "$tmp_cfg"
    eksctl create cluster -f "$tmp_cfg"
  fi
  aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" >/dev/null
fi
log "kubectl context: $(kubectl config current-context)"

# gp3 StorageClass for the postgres PVC (EBS CSI driver add-on). The volumes it creates carry the
# tagging-policy tags too.
team_tag=""
[[ -n "$DT_OWNER_TEAM" ]] && team_tag="  tagSpecification_4: \"dt_owner_team=${DT_OWNER_TEAM}\""
kubectl apply -f - >/dev/null <<YAML
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: gp3
provisioner: ebs.csi.aws.com
parameters:
  type: gp3
  encrypted: "true"
  tagSpecification_1: "dt_owner_email=${DT_OWNER_EMAIL}"
  tagSpecification_2: "ShouldBeReserved=${SHOULD_BE_RESERVED}"
  tagSpecification_3: "project=dt-insurance-demo"
${team_tag}
volumeBindingMode: WaitForFirstConsumer
allowVolumeExpansion: true
reclaimPolicy: Delete
YAML

# 2. Dynatrace ----------------------------------------------------------------
if [[ "$DYNAKUBE_MODE" != "none" ]]; then
  DYNAKUBE_MODE="$DYNAKUBE_MODE" APP_NAMESPACE="$NAMESPACE" CLUSTER_NAME="$CLUSTER_NAME" \
    "$REPO_ROOT/deploy/dynatrace/install-operator.sh"
else
  warn "DYNAKUBE_MODE=none: installing in OTel-only mode (values-otel-only.yaml)."
fi

# 3. App ----------------------------------------------------------------------
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
secret_args=(--from-literal=DT_ENV_URL="${DT_ENV_URL%/}")
[[ -n "${DT_API_TOKEN:-}" ]] && secret_args+=(--from-literal=DT_API_TOKEN="$DT_API_TOKEN")
[[ -z "${DT_API_TOKEN:-}" ]] && warn "DT_API_TOKEN not set: OTel export, flag events and bizevents stay off."
kubectl -n "$NAMESPACE" create secret generic lakeside-mutual-dynatrace "${secret_args[@]}" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null

helm_args=(
  upgrade --install "$RELEASE" "$CHART"
  --namespace "$NAMESPACE"
  -f "$CHART/values-eks.yaml"
  --set dynatrace.existingSecret=lakeside-mutual-dynatrace
  --set-string global.image.tag="$IMAGE_TAG"
)
[[ "$DYNAKUBE_MODE" == "none" ]] && helm_args+=(-f "$CHART/values-otel-only.yaml")
if [[ -n "$ALLOWED_CIDRS" ]]; then
  helm_args+=(--set "gateway.service.loadBalancerSourceRanges={${ALLOWED_CIDRS}}")
fi
# shellcheck disable=SC2206
[[ -n "$HELM_EXTRA_ARGS" ]] && helm_args+=($HELM_EXTRA_ARGS)

log "Installing Helm release $RELEASE (image tag $IMAGE_TAG)"
helm "${helm_args[@]}"

# 4. Gateway hostname ---------------------------------------------------------
log "Waiting for the gateway load balancer"
host=""
for _ in $(seq 1 60); do
  host="$(kubectl -n "$NAMESPACE" get svc web-gateway -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)"
  [[ -n "$host" ]] && break
  sleep 10
done
[[ -n "$host" ]] || die "No load balancer hostname after 10 minutes: kubectl -n $NAMESPACE describe svc web-gateway"

log "Waiting for the Java backends (up to 10 minutes)"
kubectl -n "$NAMESPACE" rollout status deploy/customer-self-service-backend --timeout=600s || warn "still starting"

cat <<INFO

Lakeside Mutual is deployed on EKS cluster $CLUSTER_NAME ($AWS_REGION).
DNS for the NLB can take 2-3 minutes to resolve.

  Customer portal        http://$host/
  Call-center console    http://$host:8081/
  Underwriter console    http://$host:8082/
  Problem control panel  http://$host:8083/
  Locust UI              kubectl -n $NAMESPACE port-forward svc/load-generator 8089:8089

Tear down with: CLUSTER_NAME=$CLUSTER_NAME AWS_REGION=$AWS_REGION $SCRIPT_DIR/destroy.sh
INFO
