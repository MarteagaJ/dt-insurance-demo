# Plain Kubernetes manifests

The Helm chart in [`../helm/lakeside-mutual`](../helm/lakeside-mutual) is the source of truth. If you
cannot run Helm in the target cluster (GitOps with plain YAML, restricted tooling), render the chart
once and apply the output with `kubectl` or commit it to your GitOps repo.

## Render with `helm template`

```bash
NS=lakeside-mutual
helm template lakeside deploy/helm/lakeside-mutual \
  --namespace "$NS" \
  -f deploy/helm/lakeside-mutual/values-k3s.yaml \
  --set dynatrace.existingSecret=lakeside-mutual-dynatrace \
  > deploy/k8s/lakeside-mutual.yaml

kubectl create namespace "$NS"
# Credentials stay out of the rendered file:
kubectl -n "$NS" create secret generic lakeside-mutual-dynatrace \
  --from-literal=DT_ENV_URL=https://<env-id>.live.dynatrace.com \
  --from-literal=DT_API_TOKEN=dt0c01....
kubectl -n "$NS" apply -f deploy/k8s/lakeside-mutual.yaml
```

Notes:

* Use `dynatrace.existingSecret` (and `database.existingSecret` if you change the DB password) so no
  token ends up in the rendered YAML. `deploy/**/secrets*.yaml` is git-ignored.
* `helm template` cannot look up cluster state, so rendering is deterministic. The external-database
  Job is named `db-init-<revision>`, which is always `db-init-1` with `helm template`. Delete the
  finished Job before re-applying if you change it.
* Add `-f values-otel-only.yaml` for clusters without OneAgent.

## Kustomize alternative

Wrap the rendered file to patch per environment without touching it:

```yaml
# deploy/k8s/overlays/demo/kustomization.yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: lakeside-mutual
resources:
  - ../../lakeside-mutual.yaml
images:
  - name: ghcr.io/marteagaj/dt-insurance-demo/claims-service
    newTag: 1a2b3c4
patches:
  - target: {kind: ConfigMap, name: load-generator-env}
    patch: |-
      - op: replace
        path: /data/MAX_USERS
        value: "50"
```

`kubectl apply -k deploy/k8s/overlays/demo`
