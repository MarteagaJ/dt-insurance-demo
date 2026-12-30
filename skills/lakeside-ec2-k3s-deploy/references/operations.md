# Day-2 operations: Lakeside Mutual on EC2 + k3s

Every change to the running demo or the AWS account needs the user's go-ahead first. On the instance, set
`export KUBECONFIG=/etc/rancher/k3s/k3s.yaml` and use `sudo -E` for kubectl/helm. The repo checkout at
`/opt/dt-insurance-demo` belongs to root: run `git` there with `sudo` (plain `git` fails with "dubious
ownership", which also stops any `&&` chain after it).

## Contents

1. Pushing updates
2. AWS credentials expired
3. Access: adding gateways, changing who can reach it
4. Rotating Dynatrace tokens
5. Stop, start, cost
6. Troubleshooting table
7. Teardown

## 1. Pushing updates

| What changed | Do this |
|---|---|
| Service code (new images on `latest`) | Push to `main` and wait for the `build-images` workflow, then `sudo -E kubectl -n lakeside-mutual rollout restart deploy/<name>` (the k3s overlay pulls `Always`). Restart only what changed. |
| Helm chart or `values-k3s.yaml` | `cd /opt/dt-insurance-demo && sudo git pull`, then `sudo -E helm upgrade lakeside deploy/helm/lakeside-mutual -n lakeside-mutual --reset-then-reuse-values -f deploy/helm/lakeside-mutual/values-k3s.yaml`. Keep `-f values-k3s.yaml`: the reused values are the copy from the last install, so overlay changes are otherwise skipped. Don't use `--reuse-values` (it keeps old chart defaults). |
| `bootstrap.sh`, operator version, DynaKube | `sudo git pull`, then re-run `sudo -E bash deploy/aws/ec2-k3s/bootstrap.sh` with the `DT_*` tokens exported (read them on the instance from SSM: `aws ssm get-parameter --with-decryption --name /<name>/dt_api_token --query Parameter.Value --output text`). |
| Terraform user-data inputs (`repo_branch`, `image_tag`, `dynakube_mode`, `dt_env_url`, `k3s_version`, `helm_extra_args`) | **Replaces the instance** (`user_data_replace_on_change`): new instance, fresh database, same Elastic IP. Say so in the plan summary. |
| Tags, security group rules, tokens | In-place `terraform apply`. |

After a rollout, check `kubectl get pods` until everything is Ready and the Java backends pass their probes.

## 2. AWS credentials expired

Symptoms: `ExpiredToken`, `RequestExpired`, `InvalidClientTokenId` or "security token included in the request
is expired" (or `AuthFailure`) from Terraform or the AWS CLI. Temporary role credentials last about an hour. The
user gets new keys from the AWS access portal and refreshes them in their own terminal: `aws configure`, then
`aws configure set aws_session_token "$(pbpaste)"`, then `aws sts get-caller-identity` to confirm. Don't hand
them a command with a literal `<token>` placeholder: zsh reads `<` as a redirect (`parse error near \n`). Re-run the failed command; Terraform resumes from
state. The running demo is not affected by expired local credentials.

## 3. Access

* **Open model**: `allow_dynatrace_vpn = false` and `allowed_cidrs = ["0.0.0.0/0"]` (4 rules: 22, 80, 8081-8083,
  8089). Nothing to maintain when gateways change. The items below apply only to the VPN allowlist model.
* **Which gateways exist**: take the list from the VPN client itself (its gateway list or its logs), not from
  old chat posts or wikis, which go stale. Only full-tunnel gateways can work.
* **New or missing VPN gateway**: add its hostname to `vpn.auto.tfvars`, `terraform plan` (expect two new rules
  per gateway: 22 and 80), apply. A gateway's IP can change; a re-apply picks up the new address.
* **Rule quota**: a security group allows 60 inbound rules by default; Terraform checks it. Each gateway costs
  `len(vpn_ports)` rules and each `allowed_cidrs` entry costs one per port (22, 80, 8081-8083, 8089 = 4 port
  rules). Keep VPN sources to `["ssh", "portal"]`.
* **Diagnosing "it doesn't load"**: from the user's machine, `curl -s https://checkip.amazonaws.com` shows the
  address AWS will see. On a full-tunnel VPN that is often, but not always, the gateway's DNS A record: one gateway's
  traffic has been seen leaving from an unrelated address, which the allowlist then refuses (only the open model or
  adding that address helps). Some VPN clients also route IP-check sites outside the tunnel, so the home address can
  show up. The reliable check is from
  the instance side: once SSH works, `echo $SSH_CLIENT` shows the source address; otherwise watch with
  `sudo tcpdump -ni any port 80` on the instance while the user loads the page. Compare with
  `terraform output ingress_sources`. A refused connection or a timeout on port
  80 means the source is not allowed; a reset on 8081-8089 while 80 works means the corporate firewall: use the
  host-routed names.
* **New Elastic IP or host**: re-run the lakeside-rum-config skill with the new `--host`.

## 4. Rotating Dynatrace tokens

Set the new value (user-entered `TF_VAR_...`), `terraform apply` (updates the SSM parameter only), then on the
instance re-run `bootstrap.sh` so the Kubernetes Secrets (`dynatrace/dynakube`,
`lakeside-mutual/lakeside-mutual-dynatrace`) pick it up, and restart the app pods for the app token.

## 5. Stop, start, cost

`aws ec2 stop-instances --instance-ids <id>` drops the cost to roughly the volume and Elastic IP (about $9/month);
`start-instances` brings k3s and the demo back by itself (allow 5 minutes). Always-on is about $150/month for
m6i.xlarge in us-east-1. Set `should_be_reserved = true` if it runs longer than 3 months.

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Pods restart repeatedly, `Last State: OOMKilled` (`kubectl describe pod`) | Container limit too small for heap + metaspace + OneAgent, or unbounded data | Java: limits 1280Mi with `JAVA_OPTS` heap at 60% (the defaults in `values-k3s.yaml`); per-customer list caps `LAKESIDE_QUOTEREQUESTS_LISTLIMIT` / `LAKESIDE_POLICIES_LISTLIMIT` (200). Davis shows these as response-time degradation, failed DB connects and restarts. Check `kubectl top pod` before raising limits; 16 GiB is shared with OneAgent and ActiveGate. |
| `browser-traffic` OOMKilled | ~1 GiB per busy Chromium session | 2560Mi for 2 sessions (`values-k3s.yaml`), or lower `browserTraffic.concurrency`. |
| `load-generator` restarts every 4-5 days, Locust UI page is huge | Locust keeps its whole stats history in memory and in the page | Expected at the 512Mi limit; the restart resets it. `rollout restart deploy/load-generator` resets it on purpose. |
| App pods not instrumented (no OneAgent services) | Pods started before the operator/DynaKube | `rollout restart deploy` in `lakeside-mutual`. Check the DynaKube is Running and its `namespaceSelector` matches. |
| No OTel traces or flag events | App token missing, wrong type or scopes, or the owner's IAM policy lacks OpenPipeline ingest | Check the app pods' logs for the resolved OTel target and HTTP 401/403; verify the token scopes. If only the flag-change events get 403 with a platform token, add `openpipeline:events:ingest` next to `openpipeline:events.davis:ingest`. |
| Debug commands inside `browser-traffic` get it OOMKilled | The pod runs close to its limit | Run checks from a temporary pod (`kubectl run tmp --rm -it --image=curlimages/curl -- sh`), not with `exec` into busy pods. |
| ~10% HTTP 401 right after a backend restart | The self-service backend generates a new JWT key on start | Expected for a moment; the load generator logs in again by itself. |
| Images fail to pull (`ImagePullBackOff`) | GHCR packages private, or tag missing | Make the packages public, or set `global.image.pullSecrets`; check the `build-images` run for the tag. |
| Bootstrap never finishes | SSM unreachable, repo branch not pushed, Dynatrace URL wrong (must be the classic `live` URL) | Read `/var/log/lakeside-bootstrap.log` and `/var/log/cloud-init-output.log`. |
| URL works from one VPN location, not another | That gateway is not in `vpn.auto.tfvars`, or a split-tunnel profile | Add the gateway and apply; use a full-tunnel profile. |
| Port 80 works on the VPN, 8081-8089 reset | Corporate firewall resets non-standard HTTP ports | Use the host-routed names (`terraform output host_routed_urls`). |
| `ssh: Permission denied (publickey)` | Key not loaded in the agent | `ssh-add --apple-load-keychain` (macOS) or `ssh-add ~/.ssh/lakeside-demo`. |
| `ssh` times out | Source not allowed, or VPN reconnecting | Check the address as above; SSM Session Manager works from anywhere. |
| `git pull` fails on the instance with "dubious ownership" | Checkout owned by root | `sudo git pull`. |
| RUM data in the default "My web application" | Detection rules missing or the host changed | Run the lakeside-rum-config skill. |
| Database keeps growing | Nothing prunes demo data | Expected; to start fresh delete the Postgres PVC and restart Postgres and the backends (ask first: it wipes all demo data). |

## 7. Teardown

`terraform destroy` (show the plan first: it removes the instance, Elastic IP, security group, IAM role and SSM
parameters). Afterwards the host disappears from Dynatrace views within 72 hours; the RUM frontends and
`[lakeside-mutual]` detection rules stay until removed (ask before deleting them in a shared tenant). Delete the
local `terraform.tfstate*` only once the user confirms nothing is left in AWS.
