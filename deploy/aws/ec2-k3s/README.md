# Option B: single EC2 instance with k3s

The cheapest always-on setup: one `m6i.xlarge` (4 vCPU / 16 GiB) running k3s, the Dynatrace Operator
(cloudNativeFullStack by default), the whole app and continuous load. k3s ServiceLB binds the gateway
ports straight on the instance, so there is no load balancer to pay for.

```
terraform apply
  -> security group (22, 80, 8081-8083, 8089 from allowed_cidrs; optionally 22 + 80 from the VPN gateways), IAM role (SSM), EIP
  -> SSM SecureString parameters with the Dynatrace tokens
  -> EC2 Ubuntu 24.04 + user data (cloud-init.sh.tftpl):
       read tokens from SSM -> git clone repo_url@repo_branch -> bootstrap.sh:
       k3s (Traefik disabled) -> helm -> install-operator.sh (operator + DynaKube)
       -> helm upgrade --install lakeside ... -f values-k3s.yaml
```

## Prerequisites

* Terraform 1.5+ and AWS credentials (EC2, VPC, IAM role/instance profile, SSM parameters)
* Dynatrace tokens (scopes: [deploy/dynatrace/README.md](../../dynatrace/README.md))
* The repo branch you deploy must be pushed to `repo_url` (the instance clones it), and the GHCR images
  must be public or reachable (see [deploy/README.md](../../README.md#images))
* Your `@dynatrace.com` address for the mandatory `dt_owner_email` tag (see [Tagging](#tagging))
* Optional: an SSH key. Set `ssh_public_key_path` (e.g. `~/.ssh/lakeside-demo.pub`, created with
  `ssh-keygen -t ed25519 -f ~/.ssh/lakeside-demo`) to import it as a new key pair, or `key_name` to reuse an
  existing one. SSM Session Manager works either way (`aws ssm start-session`, needs the Session Manager plugin)

## Deploy

```bash
cd deploy/aws/ec2-k3s
cp terraform.tfvars.example terraform.tfvars        # set dt_env_url, owner_email, ... (allowed_cidrs optional)
# Choose who can reach it (open to any IP, or a VPN gateway allowlist): see "Who can reach the demo"
export TF_VAR_dt_operator_token=dt0c01....
export TF_VAR_dt_ingest_token=dt0c01....
export TF_VAR_dt_api_token=dt0s16....          # platform token (recommended) or a classic dt0c01 token
terraform init
terraform apply
```

`terraform apply` returns in about a minute; the instance then needs 5-15 minutes to install everything.
Follow it with the `ssh_command` (or `ssm_session_command`) output and `sudo tail -f /var/log/lakeside-bootstrap.log`.

Outputs: `portal_url` (port 80), `agents_url` (8081), `underwriters_url` (8082), `control_panel_url` (8083),
`locust_url` (8089), `host_routed_urls` (the same apps by host name on port 80, for the VPN), `ingress_sources`
(who the security group admits), `public_ip`, `instance_id`, `ssm_session_command`, `ssh_command`, `bootstrap_log`.

On the instance:

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml     # also set in /etc/profile.d/k3s.sh
kubectl -n lakeside-mutual get pods
kubectl -n dynatrace get dynakube
```

### Updating

* New images on the same tag: `kubectl -n lakeside-mutual rollout restart deploy` (the k3s overlay pulls `Always`).
* Chart changes only:
  ```bash
  cd /opt/dt-insurance-demo && sudo git pull
  export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
  sudo -E helm upgrade lakeside deploy/helm/lakeside-mutual -n lakeside-mutual \
    --reset-then-reuse-values -f deploy/helm/lakeside-mutual/values-k3s.yaml
  ```
  Use `--reset-then-reuse-values`, not `--reuse-values`, which keeps the old chart defaults. Pass `values-k3s.yaml`
  again so changes to the overlay apply: the reused values are the copy from the last install. The checkout belongs
  to root, so run `git` with `sudo` (plain `git` stops with a "dubious ownership" error).
* New chart/scripts: `cd /opt/dt-insurance-demo && sudo git pull && sudo -E bash deploy/aws/ec2-k3s/bootstrap.sh`
  (re-export the tokens first, or read them with `aws ssm get-parameter --with-decryption --name /lakeside-mutual-demo/dt_api_token`).
* Changing user-data inputs in Terraform (`repo_branch`, `image_tag`, `dynakube_mode`, `dt_env_url`, ...) **replaces the instance**
  (`user_data_replace_on_change`). Changing a token only updates its SSM parameter; re-run `bootstrap.sh` on the instance to apply it.

## bootstrap.sh on any Linux VM (no Terraform)

Ubuntu 22.04/24.04, Debian 12, RHEL 9 or Amazon Linux 2023 with 4 vCPU / 16 GiB (8 GiB works with `SMALL_HOST=true`):

```bash
git clone https://github.com/MarteagaJ/dt-insurance-demo && cd dt-insurance-demo
sudo DT_ENV_URL=https://abc12345.live.dynatrace.com \
     DT_OPERATOR_TOKEN=dt0c01... DT_INGEST_TOKEN=dt0c01... DT_API_TOKEN=dt0c01... \
     bash deploy/aws/ec2-k3s/bootstrap.sh
```

Without `DT_OPERATOR_TOKEN` it installs in OTel-only mode (`values-otel-only.yaml`). Open ports
80, 8081-8083 and 8089 in the VM's firewall for your network only (port 80 alone is enough with the host-routed
names, see below).

## Cost (rough, us-east-1 on-demand, always on)

| Item | Monthly |
|---|---|
| m6i.xlarge ($0.192/h) | ~$140 |
| 60 GB gp3 root volume | ~$5 |
| Elastic IP / public IPv4 ($0.005/h) | ~$4 |
| Data transfer out to Dynatrace (~30-50 GB) | ~$3-5 |
| SSM parameters (standard) | $0 |
| **Total** | **~$150/month** (about $5/day) |

Stopping the instance (`aws ec2 stop-instances`) drops it to about $9/month (volume + EIP); k3s and the demo come back on
start. A 1-year Savings Plan cuts the instance price by about 30-40%. Dynatrace licensing is separate.

## Tear down

```bash
terraform destroy
```

Removes the instance, EIP, security group, IAM role and the SSM parameters. Then delete the host in
Dynatrace if you don't want it to linger (it disappears from views after 72 hours anyway).

## Tagging

Every resource carries the Dynatrace cloud tagging policy tags through the provider's `default_tags`; the root
EBS volume gets them explicitly, since default tags do not reach it. EC2 and EBS are in the mandatory scope.

| Tag | Variable | Notes |
|---|---|---|
| `dt_owner_email` | `owner_email` (required) | Active `@dynatrace.com` address. Retag if the owner leaves or is renamed, or cleanup jobs stop or terminate the instance. |
| `dt_owner_team` | `owner_team` | Optional fallback owner: R&D Dynamic Security Group (`rd-sg-...`). |
| `dt_owner_capability` | `owner_capability` | Optional. |
| `ShouldBeReserved` | `should_be_reserved` | `TRUE` if it will run longer than 3 months, so FinOps can reserve capacity. |
| `dt_purpose` | `purpose` | Only mandatory for AI services; this stack uses none. |

Changing a tag value is an in-place update (`terraform apply`), not a replacement.

## Who can reach the demo

The security group is the only filter (ServiceLB ignores `loadBalancerSourceRanges`). Pick one of two models in the
git-ignored `terraform.tfvars`:

**Open to any IP** (works from every network, every VPN gateway, and off the VPN):

```hcl
allow_dynatrace_vpn = false
allowed_cidrs       = ["0.0.0.0/0"]
```

SSH (22, key only), the portal and host-routed apps (80), the consoles (8081-8083) and Locust (8089) are then
reachable by anyone who knows the address. That includes the control panel (feature flags), Locust (start/stop load)
and the consoles' password-less staff sign-in, so use it for a demo with nothing to protect, and remember the address
is public. Admin access can also go through SSM Session Manager, which needs no inbound rule.

**VPN gateway allowlist** (restricted, but fragile):

* **Anyone on a corporate full-tunnel VPN gateway**, on SSH (22) and port 80 only (`vpn_ports`). List **every**
  full-tunnel gateway hostname in a git-ignored `vpn.auto.tfvars` (`dynatrace_vpn_gateways = [...]`; never commit
  them): a gateway missing from the list is simply refused. Take the current set from your VPN client's gateway
  list (or the network team) and re-check it when gateways are added. Terraform resolves each hostname at plan time
  and allows its public IP as /32. That only works while each gateway's **outbound** address equals its DNS address
  and stays the same: a gateway that sends traffic out from another address, or changes it, is refused until someone
  notices and re-applies. That is why "works on one gateway, times out on another" happens with this model. Port 80 serves the consoles and Locust by host name,
  and the corporate firewall resets 8081-8089 anyway; keeping VPN sources to two port groups also stays under the
  security group's 60-rule quota (Terraform checks it).
* **`allowed_cidrs`**: optional extra ranges such as an office network or your own IP (also in git-ignored tfvars).

The corporate VPN firewall resets HTTP on non-standard ports (8081-8083, 8089) even when the security group allows
them, so on the VPN use the host-routed names on port 80 (`terraform output host_routed_urls`):
`http://agents.<ip-with-dashes>.sslip.io/`, `underwriting.`, `control.`, `locust.` (and `portal.`). The web-gateway
routes them by host name; the port URLs keep working where those ports are open.

Split-tunnel VPN profiles only tunnel internal traffic: the demo then sees your own ISP address and refuses it.
Connect to a full-tunnel gateway, or add your IP to `allowed_cidrs`. To check which address the demo will see:
`curl -s https://checkip.amazonaws.com` while connected. `terraform output ingress_sources` lists what is allowed.
SSM Session Manager works from anywhere.

## Sizing and restarts

The k3s overlay (`values-k3s.yaml`) gives each Java backend a 1280Mi limit (576Mi request). The JVM heap is 60% of
the limit (`JAVA_OPTS`, the entrypoint default), so metaspace, threads and the injected OneAgent fit in the rest.
`browser-traffic` gets 2560Mi for its two Chromium sessions. The per-customer list caps keep the busiest demo
customers' quote requests and policies from filling the heap (`LAKESIDE_QUOTEREQUESTS_LISTLIMIT`,
`LAKESIDE_POLICIES_LISTLIMIT`, default 200). Check restarts with `kubectl -n lakeside-mutual get pods` and the last
reason with `kubectl -n lakeside-mutual describe pod <pod> | grep -A3 'Last State'`. Data is never pruned; to start
fresh, delete the Postgres PVC and restart.

Locust keeps its whole statistics history in memory and in the UI page, so both grow the longer it runs: the page
reached about 20 MB (slow over the VPN), and at the 512Mi limit the pod is OOMKilled and restarts every 4-5 days,
which also resets the history. The load pauses for a few seconds when that happens. To reset it on purpose:
`kubectl -n lakeside-mutual rollout restart deploy/load-generator`.

## Security notes

* Every inbound port is limited to `allowed_cidrs` plus, when enabled, the VPN gateways (see [Who can reach the
  demo](#who-can-reach-the-demo)). With `allowed_cidrs = ["0.0.0.0/0"]` the demo is public. ServiceLB ignores
  `loadBalancerSourceRanges`, so the security group is the only filter.
* Tokens live in SSM Parameter Store (SecureString, AWS-managed KMS key) and in Kubernetes Secrets on the instance.
  They are **also in the Terraform state** (marked sensitive, not printed): use an encrypted remote backend for shared use.
* IMDSv2 is enforced; the instance role can read only `/<name>/*` parameters plus the SSM agent permissions.
