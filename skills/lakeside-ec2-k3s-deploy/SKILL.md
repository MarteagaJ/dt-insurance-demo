---
name: lakeside-ec2-k3s-deploy
description: Deploy and operate the Lakeside Mutual insurance demo (dt-insurance-demo) on a single AWS EC2 instance running k3s with full Dynatrace instrumentation (Dynatrace Operator cloudNativeFullStack + ActiveGate, OneAgent injection, OpenTelemetry export, business events, feature-flag change events, RUM frontends), using the Terraform in deploy/aws/ec2-k3s. Covers prerequisites, AWS credentials, Dynatrace tokens, VPN-restricted access, terraform plan/apply, bootstrap monitoring, verification in Dynatrace, and day-2 operations (pushing updates, refreshing expired AWS credentials, adding VPN gateways, rotating tokens, troubleshooting restarts/OOMKills/unreachable URLs, stopping and tearing down). Use whenever someone wants to stand up, redeploy, update, check, fix, move or remove the Lakeside demo on EC2/k3s, even if they just say "deploy the demo", "the demo is down", "my AWS creds expired", or "I can't reach the app". Not for the EKS option (deploy/aws/eks), Docker Compose, or RUM rule changes alone (use lakeside-rum-config).
---

# Lakeside Mutual on EC2 + k3s with Dynatrace

One `terraform apply` creates a security group, IAM role, SSM parameters (the tokens), an Elastic IP and an
Ubuntu EC2 instance. Its user data clones the repo and runs `deploy/aws/ec2-k3s/bootstrap.sh`, which installs
k3s (Traefik off, ServiceLB serves the gateway), Helm, the Dynatrace Operator + DynaKube, and the
`lakeside-mutual` chart with `values-k3s.yaml`. Continuous load (Locust + Playwright) starts by itself.

The repo is the source of truth. Read these before acting and trust them over this skill if they differ:
`deploy/aws/ec2-k3s/README.md` (deploy, access, sizing, cost), `deploy/dynatrace/README.md` (tokens and scopes),
`deploy/aws/ec2-k3s/variables.tf` and `outputs.tf`, `docs/MONITORING.md` (what Dynatrace captures where).

## Ground rules

These keep the user's credentials, AWS account and shared Dynatrace tenant safe; follow them even when it is
slower.

* **The user handles every secret.** AWS access keys, session tokens and Dynatrace tokens are typed by the user
  in their own terminal (`aws configure`, `export TF_VAR_...`, `read -rs`). Never ask for them in chat, never echo
  them, and don't read terminal output while they type. Never open `deploy/aws/ec2-k3s/dynatrace.auto.tfvars`,
  `terraform.tfstate*` or `.env`: they hold tokens.
* **Show the plan, then wait.** Run `terraform plan`, summarise what it adds, changes and destroys (call out
  replacements of `aws_instance`), and apply only after the user says yes. The same for stop, destroy, Helm
  upgrades, pod restarts and anything else that changes the running demo.
* **Internal data stays local.** VPN gateway hostnames, the user's IPs, the Elastic IP, account IDs and tenant
  URLs go only in git-ignored files (`*.tfvars`, `*.auto.tfvars`) and never in commits or docs. Use placeholders
  when writing anything tracked.
* **Shared tenant.** Dynatrace environments are often shared: change only Lakeside objects (the
  `[lakeside-mutual]` rules, the four Lakeside frontends). Pass dtctl contexts per call (`--context` /
  `DTCTL_CONTEXT=`) instead of switching the user's current context.

## Phase 1: Prerequisites

Check what is installed and offer to install the rest (macOS: `brew tap hashicorp/tap && brew install
hashicorp/tap/terraform awscli`, dtctl from https://github.com/dynatrace-oss/dtctl). Needed: Terraform >= 1.5,
AWS CLI v2, git, Python 3, ssh, dtctl (for RUM and verification). kubectl and helm are not needed locally: they
run on the instance. The optional Session Manager plugin (`brew install --cask session-manager-plugin`) asks for
the Mac password, so the user runs that one; SSH is enough without it.

**Own fork or upstream repo?** The instance clones `repo_url` at `repo_branch` and pulls the public images from
`ghcr.io/marteagaj/dt-insurance-demo`. Deploying unchanged code needs neither a fork nor image builds. A fork
with its own images needs `global.image.registry` (via `helm_extra_args`) and its GHCR packages made public once
(they are private when first pushed).

Gather, asking only for what is missing:

* **AWS**: account and region (default `us-east-1`), and how the user gets credentials. Corporate accounts
  usually hand out temporary keys for a role (access key + secret + **session token**) that expire after about an
  hour, from the AWS access portal's "Command line or programmatic access" view. The user runs `aws configure`
  (key ID, secret, region) and then `aws configure set aws_session_token "$(pbpaste)"` in their own terminal;
  verify with `aws sts get-caller-identity` (prints the role, no secrets). `export AWS_...` lines pasted into the
  user's terminal do not reach the agent's shell, so the credentials file is the reliable route. Plan and apply
  close together: an approval that comes an hour later needs fresh credentials.
* **Owner tag**: the Dynatrace cloud tagging policy needs `owner_email` (an active `@dynatrace.com` address);
  `owner_team` (`rd-sg-...`) is an optional fallback. Untagged or invalid-owner resources get stopped or
  terminated by cleanup jobs.
* **Dynatrace environment**: the classic URL `https://<env-id>.live.dynatrace.com` (not `.apps.`), no trailing
  slash.
* **SSH** (optional; SSM Session Manager always works): `ssh-keygen -t ed25519 -f ~/.ssh/lakeside-demo -C
  lakeside-demo` (the user picks the passphrase), then `ssh_public_key_path = "~/.ssh/lakeside-demo.pub"`.
  Terraform reads the key file at plan time, so create it before planning. On macOS, if ssh later says
  "Permission denied (publickey)", the agent lost the key: `ssh-add --apple-load-keychain` (or `ssh-add
  ~/.ssh/lakeside-demo`).

## Phase 2: Dynatrace tokens

Three tokens; scopes are in `deploy/dynatrace/README.md#tokens-and-scopes`. Walk the user through creating them
in *Access tokens* / *Platform tokens*; they keep the values.

| Token | Type | How |
|---|---|---|
| Operator token → `TF_VAR_dt_operator_token` | classic `dt0c01` | template **Kubernetes: Dynatrace Operator** |
| Data ingest token → `TF_VAR_dt_ingest_token` | classic `dt0c01` | template **Kubernetes: Data Ingest** |
| App token → `TF_VAR_dt_api_token` | platform `dt0s16` (recommended) or classic | `openpipeline:traces:ingest`, `openpipeline:metrics:ingest`, `openpipeline:logs:ingest`, `openpipeline:events.davis:ingest` (the owner's IAM policies must allow them) |

The user supplies them either as `export TF_VAR_...` in the shell that runs Terraform, or in a git-ignored
`deploy/aws/ec2-k3s/dynatrace.auto.tfvars` they write themselves. Terraform stores them in SSM (SecureString) and,
marked sensitive, in its state.

## Phase 3: Configure

In `deploy/aws/ec2-k3s`:

1. `cp terraform.tfvars.example terraform.tfvars`; set `owner_email`, `dt_env_url`, `aws_region`, SSH key,
   `dynakube_mode = "cloudnative"`, and `should_be_reserved = true` if it will run more than 3 months. Keep
   `instance_type = "m6i.xlarge"` (16 GiB; the images are amd64, so no Graviton unless arm64 images exist).
2. **Who may reach it.** The security group is the only filter (k3s ServiceLB ignores
   `loadBalancerSourceRanges`). Ask the user which model they want. **Open to any IP** (`allow_dynatrace_vpn = false`,
   `allowed_cidrs = ["0.0.0.0/0"]` in `terraform.tfvars`) works from every gateway and network; the control panel,
   Locust and the password-less console sign-in are then public, so say so. **VPN allowlist**: create
   `vpn.auto.tfvars` with **every** corporate full-tunnel VPN gateway hostname
   the audience may use: `dynatrace_vpn_gateways = ["<gw-1>", "<gw-2>", ...]`. Get the list from the user's VPN
   client (or the network team); a gateway missing from it is refused, which looks like "works from one VPN
   location, times out from another". Terraform resolves each name to a /32 and allows SSH and port 80 only
   (`vpn_ports`). Add the user's own IP or an office range to `allowed_cidrs` if needed (they get all ports).
   Split-tunnel VPN profiles do not work (traffic leaves from the user's ISP address). The allowlist assumes each
   gateway's outbound address equals its DNS address; when that is not true (seen on the Detroit gateway), the gateway
   is refused, and only the open model fixes it for every gateway.
3. Confirm the branch the instance will clone (`repo_url`, `repo_branch`) is pushed, and the GHCR images are
   public (or reachable) at `image_tag`.

## Phase 4: Apply

```bash
cd deploy/aws/ec2-k3s
terraform init
terraform plan -out tfplan        # summarise for the user; stop here until they approve
terraform apply tfplan
terraform output                  # portal_url, host_routed_urls, ssh_command, ssm_session_command, ...
```

The `dns` provider resolves the VPN gateways at plan time, so planning needs working DNS for them. Apply
takes about a minute (about 16 resources); the DynaKube is usually Running 5-6 minutes later and the URLs answer
after 10-15 minutes. Delete `tfplan` afterwards (it holds sensitive values; it is git-ignored). Keep the local
`terraform.tfstate`: it is the only record Terraform has for later changes and `destroy`. Org automation adds
`ACE:*` tags after creation; the provider ignores them, so they cause no drift.

## Phase 5: Watch the bootstrap

```bash
ssh -i ~/.ssh/lakeside-demo ubuntu@<public-ip> 'sudo tail -f /var/log/lakeside-bootstrap.log'
```

(or `aws ssm start-session --target <instance-id>`, or `aws ssm send-command` with `AWS-RunShellScript` to read
the log without a session). Done when the log prints the URL summary. Then on the instance:

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
sudo -E kubectl -n dynatrace get dynakube,pods          # DynaKube phase Running; oneagent, activegate, csi pods Ready
sudo -E kubectl -n lakeside-mutual get pods             # all Running, Java backends take 1-3 minutes
```

## Phase 6: Verify

1. **URLs.** From an allowed network open `terraform output host_routed_urls` (port 80 by host name:
   `portal.`, `agents.`, `underwriting.`, `control.`, `locust.<ip-with-dashes>.sslip.io`). On the corporate VPN
   the numbered ports (8081-8089) are reset by the firewall, so only the host-routed names work there.
2. **Dynatrace**, after 5-10 minutes:
   * the host and the Kubernetes cluster (named after `name`) appear; workloads in `lakeside-mutual`;
   * services for every backend (OneAgent for Java/Node/.NET/nginx, OTel for the Python claims and Go billing
     services) with distributed traces that cross both;
   * business events `lakeside-mutual.*` once the capture config in `business-observability/` is applied
     (`fetch bizevents | filter startsWith(event.provider, "lakeside-mutual.")`; the services send none themselves);
   * flip one problem flag in the control panel and confirm the panel shows the event as delivered; switch it off
     again.
   Query with dtctl where useful, e.g.
   `DTCTL_CONTEXT=<ctx> dtctl query 'fetch bizevents, from: now()-15m | summarize count(), by: {event.type}'`.
   If the user has to log in (`dtctl auth login --context <name> ...`), note their current context first
   (`dtctl config current-context`) and restore it afterwards: login switches the current context.
3. **End-to-end test (ask first).** `scripts/smoke_test.py` signs up users, files claims, **turns
   `claims.errorRate` on and then resets every flag**. On a fresh deploy that is fine; on a demo someone is
   presenting from, it cancels their problem scenario. Run it with the host-routed URLs:
   `GATEWAY=http://portal.<d> AGENT_URL=http://agents.<d> UNDERWRITER_URL=http://underwriting.<d>
   FLAGS_URL=http://control.<d> LOCUST_URL=http://locust.<d> python3 scripts/smoke_test.py` (`<d>` is
   `<ip-with-dashes>.sslip.io`). All checks should pass.
4. **No drift.** `terraform plan -detailed-exitcode` exits 0 when the deployed state matches the config.

## Phase 7: RUM frontends and detection rules

Hand off to the **lakeside-rum-config** skill with the Elastic IP as `--host`. It creates (or has the user
create) the four frontends and applies the `[lakeside-mutual]` detection rules, including the host-routed
names. Without it, all RUM data lands in the environment's default application.

## Phase 8: Report

Tell the user the URLs (host-routed and port), who can reach them (which gateways, any `allowed_cidrs`), what
was verified in Dynatrace and what was not, the monthly cost estimate (~$150, see the README), and how to stop it.

## Day-2 operations

Read `references/operations.md` for: pushing code or chart updates, refreshing expired AWS credentials, adding
or changing VPN gateways, rotating Dynatrace tokens, stop/start, sizing and restart troubleshooting, and
teardown. It also has the symptom → cause → fix table for problems seen on this deployment.
