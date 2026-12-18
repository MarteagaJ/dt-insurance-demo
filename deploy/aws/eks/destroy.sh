#!/usr/bin/env bash
# Tears down the EKS demo. Deletes the Helm release first so Kubernetes removes the NLB and EBS
# volume it created (otherwise they block VPC deletion or keep costing money).
#   CLUSTER_NAME (lakeside-mutual-demo)  AWS_REGION (us-east-1)  NAMESPACE (lakeside-mutual)  RELEASE (lakeside)
#   KEEP_CLUSTER=true  only remove the app and Dynatrace, keep the cluster
set -euo pipefail

CLUSTER_NAME="${CLUSTER_NAME:-lakeside-mutual-demo}"
AWS_REGION="${AWS_REGION:-us-east-1}"
NAMESPACE="${NAMESPACE:-lakeside-mutual}"
RELEASE="${RELEASE:-lakeside}"
KEEP_CLUSTER="${KEEP_CLUSTER:-false}"

log() { printf '\033[1;32m[eks]\033[0m %s\n' "$*"; }
for bin in aws eksctl kubectl helm; do
  command -v "$bin" >/dev/null 2>&1 || { echo "'$bin' is required." >&2; exit 1; }
done

if aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" >/dev/null 2>&1; then
  aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" >/dev/null
  log "Removing Helm release $RELEASE"
  helm uninstall "$RELEASE" -n "$NAMESPACE" --wait --timeout 10m || true
  kubectl -n "$NAMESPACE" delete pvc --all --wait=true --timeout=5m || true
  log "Removing Dynatrace DynaKube and operator"
  kubectl -n dynatrace delete dynakube --all --wait=true --timeout=5m || true
  helm uninstall dynatrace-operator -n dynatrace --wait --timeout 10m || true
  kubectl delete namespace "$NAMESPACE" dynatrace --wait=true --timeout=5m || true
  # Give the cloud controller time to delete the NLB.
  sleep 30
else
  log "Cluster $CLUSTER_NAME not found in $AWS_REGION."
  exit 0
fi

if [[ "$KEEP_CLUSTER" == "true" ]]; then
  log "KEEP_CLUSTER=true: cluster kept."
  exit 0
fi

log "Deleting EKS cluster $CLUSTER_NAME (about 10-15 minutes)"
eksctl delete cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" --wait
log "Done. Check the EC2 console for leftover load balancers or volumes tagged with the cluster name."
