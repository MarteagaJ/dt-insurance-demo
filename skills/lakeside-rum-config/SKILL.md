---
name: lakeside-rum-config
description: Create or update the Dynatrace RUM configuration for the Lakeside Mutual demo (dt-insurance-demo) — the four web frontends (customer portal, agent console, underwriting console, problem control panel with RUM off), the ordered application detection rules that route web-gateway traffic to them, and the session user identifier (event-property capture rules plus an OpenPipeline user-events pipeline and route) — using dtctl and deploy/dynatrace/rum/configure_rum.py, then verify routing with DQL. Use whenever the user wants to set up, fix, re-point or check Lakeside Mutual RUM frontends, detection rules or "app detection", wants Lakeside traffic out of "My web application", deploys the demo to a new host / Elastic IP / load balancer / Dynatrace environment, asks why Lakeside RUM data lands in the wrong frontend, or asks why Lakeside sessions show no or the wrong user identifier. Not for generic RUM analysis (use dt-obs-frontends) or for non-Lakeside apps.
---

# Lakeside Mutual RUM configuration

Routes the demo's RUM data (OneAgent's nginx module injects the RUM JavaScript into every page `web-gateway`
serves) into one frontend per Lakeside app. The design lives in the repo, not in this skill:

* `deploy/dynatrace/rum/lakeside-rum.json` — frontends, ports, rule prefix (source of truth)
* `deploy/dynatrace/rum/configure_rum.py` — idempotent apply script (stdlib Python, shells out to dtctl)
* `deploy/dynatrace/rum/README.md` — human docs; `docs/MONITORING.md` §4.8 links to it

Read `lakeside-rum.json` first; if it changed, trust it over the tables below.

| Frontend name (permanent) | Display name | App | Port k8s / compose | RUM |
|---|---|---|---|---|
| `lakeside-mutual-customer-portal` | Lakeside Mutual - Customer Portal | customer-self-service-frontend | 80 / 8000 | on |
| `lakeside-mutual-agent-console` | Lakeside Mutual - Agent Console | customer-management-frontend | 8081 / 8001 | on |
| `lakeside-mutual-underwriting` | Lakeside Mutual - Underwriting Console | policy-management-frontend | 8082 / 8002 | on |
| `lakeside-mutual-control-panel` | Lakeside Mutual - Problem Control Panel | flag control panel | 8083 / 8003 | off |

Rules (schema `builtin:rum.web.app-detection`, ordered, top-down): per console `URL_CONTAINS <host>:<lbPort>`,
`web-gateway:<lbPort>`, `web-gateway:<containerPort>` (control panel, agent, underwriting), then the portal's
`DOMAIN_EQUALS <host>` and `DOMAIN_EQUALS web-gateway` **last** — domain rules ignore the port, so they would
swallow the consoles if placed above. Every Lakeside rule's description starts with `[lakeside-mutual]`; that
prefix is how the script finds its own rules. It never edits other teams' rules.
Host-routed names on port 80 (the web-gateway routes `agents.`, `underwriting.`, `control.`, `locust.` and
`portal.<domain>` by Host header, for VPNs that block 8081-8089) get exact `DOMAIN_EQUALS <prefix>.<domain>` rules
from each frontend's `hostPrefixes`; `<domain>` is `<ip-with-dashes>.sslip.io` for an IP host. One IP host → 17 rules.

## Workflow

### 1. Gather inputs (ask only for what is missing)

* **Dynatrace environment** — the one the demo sends to (`dt_env_url` in `deploy/aws/ec2-k3s/terraform.tfvars`,
  `DT_ENV_URL` for compose, `dynatrace.envUrl` for Helm). Platform URL = same env id on `.apps.dynatrace.com`.
* **dtctl context** for it: `dtctl config get-contexts --plain` (match the Environment column). If none:
  `dtctl auth login --context <name> --environment https://<env-id>.apps.dynatrace.com` (the user completes the
  browser sign-in). Pass the context per call (`--context` / `DTCTL_CONTEXT`); do not switch the user's current
  context — `dtctl auth login` activates the new context, so restore the previous one afterwards with
  `dtctl config use-context <previous>`.
* **Public host(s)** of the demo: EC2+k3s → `terraform -chdir=deploy/aws/ec2-k3s output -raw public_ip`;
  EKS → the `web-gateway` LoadBalancer hostname
  (`kubectl -n lakeside-mutual get svc web-gateway -o jsonpath='{.status.loadBalancer.ingress[0].hostname}'`);
  compose-only → none (the in-cluster `web-gateway` rules still apply). Pass each with `--host`.

### 2. Dry run

```bash
python3 deploy/dynatrace/rum/configure_rum.py --context <ctx> --host <host> [--host <host2>] --dry-run
```

Read the plan back to the user: which frontends exist or would be created, the ordered rule list, any
`warning:` (another app's rule that could catch Lakeside traffic first) and any `unmanaged rule` lines.

### 3. Frontends

The script reuses frontends that exist (matched by frontend name) and otherwise calls
`POST /platform/rum/v1/frontends` via `dtctl exec api`. That needs **`rum:frontends:write`**, and dtctl's OAuth
(browser) login does not request it at any safety level — `dangerously-unrestricted` included (verified). Check
first instead of failing midway:

```bash
echo '{"displayName":"x","frontendName":"x","type":"WEB_AUTO_INJECTED"}' > /tmp/fe.json
DTCTL_CONTEXT=<ctx> dtctl exec api /platform/rum/v1/frontends -X POST -d @/tmp/fe.json --check-scopes --plain
```

If the scope is missing, offer the user two options (their choice):

1. **Create the four frontends in the Dynatrace UI** with the exact frontend names and display names above
   (type: automatic injection; RUM off for the control panel). Frontend names cannot be changed later.
2. **Platform-token context**: the user creates a platform token with `rum:frontends:write`,
   `settings:objects:read`, `settings:objects:write` and stores it themselves (never ask for or handle the token):
   `read -rs "T?Platform token: " && dtctl config set-credentials <ref> --token "$T" && unset T && dtctl config set-context <ctx>-rum --environment https://<env-id>.apps.dynatrace.com --token-ref <ref> --safety-level readwrite-all`

Do not raise a context's safety level for this: it does not help, and it widens delete rights.

After the frontends exist, confirm them (name, RUM on/off) before writing rules:

```bash
DTCTL_CONTEXT=<ctx> dtctl get settings --schema builtin:rum.frontend.name -o json --plain      # frontendName -> APPLICATION id (scope)
DTCTL_CONTEXT=<ctx> dtctl get settings --schema builtin:rum.web.enablement --scope <APPLICATION-id> -o json --plain
```

Note: `builtin:rum.web.name` only renames an existing application; creating one through it fails with
"No write access for scope class tenant".

### 4. Apply the rules

```bash
python3 deploy/dynatrace/rum/configure_rum.py --context <ctx> --host <host>
python3 deploy/dynatrace/rum/configure_rum.py --context <ctx> --host <host>   # second run must print "already as desired"
```

Detection rules need only `settings:objects:write` (the default `readwrite-all` OAuth login has it). New rules
are appended after existing ones, in order.

The same run sets up the **user identifier** (README section "User identifier"): a capture rule per RUM frontend
(`builtin:rum.web.capture-properties`: CSS selector `#lm-signed-in-user` → DOM attribute `data-user-email` →
`event_properties.user_email`), the user-events pipeline `[lakeside-mutual] User identifier` (`fieldsAdd
user.identifier = event_properties.user_email`, plus `extraFields`), and a `[lakeside-mutual]` user-events route
put **first**. Routes are first-match: read back the dry run's route list to the user, because Lakeside events stop
reaching any catch-all route below it (e.g. `isNotNull(frontend.name)` owned by another team). If that route's
pipeline adds fields Lakeside should keep, add them to `userIdentifier.extraFields` (other teams' pipelines are
often not readable: compare the fields on Lakeside events before and after instead). `--skip-user-identifier`
leaves all of this alone. Creating frontends in the UI leaves a placeholder rule per frontend
(e.g. `DOMAIN_CONTAINS lake`); the script lists them as `unmanaged rule`. Ask the user before removing them, then
re-run with `--prune-unmanaged`.

### 5. Verify with live traffic

Pages keep the application they were injected with until they reload: wait 2-5 minutes after applying.
The always-on Playwright `browser-traffic` covers `web-gateway`, `:8081` and `:8082`. To exercise the public-host
rules, open `http://<host>/`, `:8081/`, `:8082/` and `:8083/` (on the corporate VPN only port 80 works: use
`http://agents.<ip-with-dashes>.sslip.io/` etc.) (the in-app browser works when the user's IP is
allowed by the security group), then:

```bash
DTCTL_CONTEXT=<ctx> dtctl query -o csv -f - <<'EOF'
fetch user.events, from: now()-5m
| filter in(page.url.domain, array("web-gateway", "<host>")) or endsWith(page.url.domain, "<domain>")
| parse toString(page.url.full), "LD '//' LD:origin ('/' | EOS)"
| summarize events = count(), sessions = countDistinct(dt.rum.session.id), by: {origin, frontend.name}
| sort origin
EOF
```

Expected: `web-gateway`, `<host>`, `<domain>` and `portal.<domain>` → `lakeside-mutual-customer-portal`; `:8081` and
`agents.<domain>` → `lakeside-mutual-agent-console`; `:8082` and `underwriting.<domain>` → `lakeside-mutual-underwriting`;
**no rows** for `:8083`, `control.<domain>` or `locust.<domain>` (control panel RUM off). Rows still under
`My_web_application` right after applying are usually pages loaded before the rules; re-query on a fresh window.

Then check the user identifier (needs `storage:fieldsets:read` for `builtin-sensitive-user-events-and-sessions`):

```bash
DTCTL_CONTEXT=<ctx> dtctl query -o csv -f - <<'EOF'
fetch user.events, from: now()-30m
| filter startsWith(frontend.name, "lakeside-mutual-")
| summarize events = count(), with_property = countIf(isNotNull(event_properties.user_email)),
    with_identifier = countIf(isNotNull(user.identifier)), users = countDistinct(user.identifier),
    by: {frontend.name, dt.openpipeline.pipelines}
EOF
```

Expected: the Lakeside pipeline in `dt.openpipeline.pipelines`, `with_identifier` equal to `with_property`, dozens of
portal users and up to 8 agents / 5 underwriters. The property only appears once the app images with
`#lm-signed-in-user` run.

### 6. Report

Tell the user: frontends (created / reused, APPLICATION ids), the final rule order, the verification result per
origin, anything left unmanaged, and anything not verified (for example a public host nobody opened).

## Gotchas

* Hosts change → re-run with the new `--host`; only `[lakeside-mutual]` rules are rewritten.
* EKS uses the same Service ports (80/8081/8082/8083) as k3s; compose publishes 8000-8003 directly.
* The demo's browser traffic is flagged `browser.is_webdriver = true` but counted as `real_user`.
* Shared environments: other teams' frontends and rules must stay untouched.
* Never read or print tokens; `deploy/aws/ec2-k3s/dynatrace.auto.tfvars` holds tokens and must not be opened.
