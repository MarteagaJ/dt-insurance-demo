# Option A: Amazon EKS

A managed 3-node EKS cluster running the full demo with the Dynatrace Operator (cloudNativeFullStack)
and continuous load. The gateway is published through an internet-facing Network Load Balancer.

```
deploy.sh:  eksctl create cluster (cluster.yaml)  ->  gp3 StorageClass
            -> deploy/dynatrace/install-operator.sh (operator + DynaKube)
            -> helm upgrade --install lakeside deploy/helm/lakeside-mutual -f values-eks.yaml
            -> prints the NLB hostname
```

## Prerequisites

* AWS CLI v2 with credentials for the target account (`aws sts get-caller-identity` works)
* [`eksctl`](https://eksctl.io) 0.200+ (tested schema: 0.234), `kubectl` 1.33+, `helm` 3.14+
* Dynatrace tokens (scopes in [deploy/dynatrace/README.md](../../dynatrace/README.md)):
  operator token, data ingest token, app token (`DT_API_TOKEN`)
* The GHCR images must be pullable: make the packages public once, or set `global.image.pullSecrets`
  (see [deploy/README.md](../../README.md#images))

## Deploy

```bash
export DT_ENV_URL=https://abc12345.live.dynatrace.com
export DT_OPERATOR_TOKEN=dt0c01....
export DT_INGEST_TOKEN=dt0c01....
export DT_API_TOKEN=dt0c01....
export DT_OWNER_EMAIL=first.last@dynatrace.com   # mandatory tag dt_owner_email (Dynatrace tagging policy)
# optional
export DT_OWNER_TEAM=rd-sg-team-...           # fallback owner tag dt_owner_team
export SHOULD_BE_RESERVED=TRUE                # tag ShouldBeReserved, if it runs longer than 3 months
export AWS_REGION=us-east-1 CLUSTER_NAME=lakeside-mutual-demo IMAGE_TAG=latest
export ALLOWED_CIDRS=203.0.113.0/24        # restrict the NLB (comma-separated); default is open

./deploy/aws/eks/deploy.sh
```

The tagging-policy tags go on the cluster's CloudFormation stacks (and so the EKS cluster and VPC), the node
group (propagated to the node instances and their EBS volumes) and the `gp3` StorageClass, so the Postgres
volume is tagged too. EKS, EC2 and EBS are in the mandatory scope. If the owner leaves or is renamed, retag
these resources, or cleanup jobs stop or terminate them.

Takes 20-30 minutes, most of it cluster creation. The script is idempotent: re-run it to upgrade
the release (for example with a new `IMAGE_TAG`). `SKIP_CLUSTER=true` deploys onto whatever cluster the
current kubectl context points at. `DYNAKUBE_MODE=appmonitoring` or `none` (OTel-only) are also supported.

Endpoints (NLB hostname printed at the end):

| URL | What |
|---|---|
| `http://<nlb>/` | Customer portal (gateway 8000) |
| `http://<nlb>:8081/` | Call-center console (8001) |
| `http://<nlb>:8082/` | Underwriter console (8002) |
| `http://<nlb>:8083/` | Feature flags / problem control panel (8003) |
| `kubectl -n lakeside-mutual port-forward svc/load-generator 8089` | Locust UI |

Port 80 also routes by host name (`agents.`, `underwriting.`, `control.`, `locust.<domain>`) if you point a wildcard
DNS record (`*.<domain>`) at the NLB. That helps on networks that block 8081-8089, such as the corporate VPN.

## Tear down

```bash
CLUSTER_NAME=lakeside-mutual-demo AWS_REGION=us-east-1 ./deploy/aws/eks/destroy.sh
```

It uninstalls the release first so Kubernetes deletes the NLB and the EBS volume, then runs
`eksctl delete cluster`. `KEEP_CLUSTER=true` removes only the app and Dynatrace.

## Cost (rough, us-east-1 on-demand, always on)

| Item | Monthly |
|---|---|
| EKS control plane ($0.10/h) | ~$73 |
| 3 x m6i.large nodes ($0.096/h each) | ~$210 |
| EBS gp3: 3 x 50 GB node volumes + 20 GB postgres | ~$14 |
| NAT gateway ($0.045/h + data processing) | ~$35 |
| Network Load Balancer ($0.0225/h + LCUs) | ~$20 |
| Public IPv4 addresses (NAT, NLB) | ~$10-15 |
| Data transfer out to Dynatrace (~50 GB) | ~$5 |
| **Total** | **~$370/month** (about $12/day) |

Ways to cut it: scale to 2 nodes (`eksctl scale nodegroup --cluster lakeside-mutual-demo --name ng-demo --nodes 2`,
about -$70), use Spot instances for the node group (about -60%), or use the single EC2 + k3s option
([../ec2-k3s](../ec2-k3s/README.md), about $150/month). Dynatrace licensing (host units / DPS) is separate.

## Autoscaling

The node group has `minSize: 2`, `maxSize: 4` and the cluster-autoscaler discovery tags, but nothing scales it
automatically until you install an autoscaler. The demo's load is steady, so 3 fixed nodes are fine. To enable it:

```bash
helm repo add autoscaler https://kubernetes.github.io/autoscaler
helm install cluster-autoscaler autoscaler/cluster-autoscaler -n kube-system \
  --set autoDiscovery.clusterName=lakeside-mutual-demo --set awsRegion=us-east-1
```

(The node IAM role already has the autoscaler policy via `withAddonPolicies.autoScaler`.)

## IAM notes

* `eksctl create cluster` needs broad rights: CloudFormation, EC2 (VPC, subnets, NAT, security groups,
  launch templates), EKS, Auto Scaling, IAM (create roles, OIDC provider, instance profiles) and
  `ssm:GetParameter` for AMI lookup. An admin role is easiest; otherwise use the
  [eksctl minimum IAM policies](https://eksctl.io/usage/minimum-iam-policies/).
* The cluster creator gets cluster-admin through an EKS access entry. Grant teammates access with
  `eksctl create accessentry --cluster lakeside-mutual-demo --principal-arn <role-arn> --type STANDARD`
  plus an access policy such as `AmazonEKSClusterAdminPolicy`.
* The EBS CSI driver uses IRSA (`wellKnownPolicies.ebsCSIController`); no node-role changes are needed.
* The Dynatrace Operator needs no AWS IAM permissions. For AWS service metrics (EC2, ELB, EBS), set up the
  Dynatrace AWS integration separately.
* Tokens are stored only as Kubernetes Secrets (`dynatrace/dynakube`, `lakeside-mutual/lakeside-mutual-dynatrace`),
  never in the Helm release values.
