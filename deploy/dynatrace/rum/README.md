# Lakeside Mutual RUM frontends and detection rules

OneAgent's nginx module injects the RUM JavaScript into every page the `web-gateway` serves. Without detection
rules all of it lands in the environment's placeholder *My web application*. This folder splits it into one
frontend per Lakeside app.

| Frontend (display name) | Frontend name | App | Gateway port (k8s / compose) | RUM |
|---|---|---|---|---|
| Lakeside Mutual - Customer Portal | `lakeside-mutual-customer-portal` | customer-self-service-frontend | 80 / 8000 | on |
| Lakeside Mutual - Agent Console | `lakeside-mutual-agent-console` | customer-management-frontend | 8081 / 8001 | on |
| Lakeside Mutual - Underwriting Console | `lakeside-mutual-underwriting` | policy-management-frontend | 8082 / 8002 | on |
| Lakeside Mutual - Problem Control Panel | `lakeside-mutual-control-panel` | flag control panel | 8083 / 8003 | **off** |

The control panel is the demo operator's admin UI. It gets its own frontend with RUM disabled so operator clicks
do not show up in the app's Web Vitals and errors (flag changes are still visible as configuration events).

## Detection rules

Dynatrace evaluates application detection rules top-down, and a `DOMAIN_*` rule ignores the port. So the
console rules (URL contains `host:port`) come first and the portal's domain rule last. For every public host
(`--host`) plus the in-cluster name `web-gateway` (used by the Playwright browser traffic):

| # | Matcher | Pattern | Frontend |
|---|---|---|---|
| 1-3 | URL contains | `<host>:8083`, `web-gateway:8083`, `web-gateway:8003` | Problem Control Panel |
| 4-6 | URL contains | `<host>:8081`, `web-gateway:8081`, `web-gateway:8001` | Agent Console |
| 7-9 | URL contains | `<host>:8082`, `web-gateway:8082`, `web-gateway:8002` | Underwriting Console |
| 10-11 | Domain equals | `<host>`, `web-gateway` | Customer Portal |

Host-routed names on port 80 (see [web-gateway](../../../services/web-gateway/README.md)) get exact `Domain equals`
rules in each frontend's group: `control.<domain>` and `locust.<domain>` → Problem Control Panel, `agents.<domain>`
→ Agent Console, `underwriting.<domain>` → Underwriting Console, `portal.<domain>` and `<domain>` → Customer
Portal. `<domain>` is `<ip-with-dashes>.sslip.io` for an IP `--host` (`wildcardDnsSuffix` in the JSON), or the DNS
host itself. With one IP host that makes 17 rules.

The rules carry the description prefix `[lakeside-mutual]` and are appended after any other rules in the
environment. Rules owned by other applications are never changed; the script warns if one of them could catch
Lakeside traffic first.

## Apply

Files: [lakeside-rum.json](lakeside-rum.json) (the design) and [configure_rum.py](configure_rum.py) (applies it with
[dtctl](https://github.com/dynatrace-oss/dtctl); Python standard library only).

```bash
python3 deploy/dynatrace/rum/configure_rum.py --context <dtctl-context> --host <public-ip-or-dns> --dry-run
python3 deploy/dynatrace/rum/configure_rum.py --context <dtctl-context> --host <public-ip-or-dns>
```

* **Frontends**: reused when one with the same frontend name exists, otherwise created with
  `POST /platform/rum/v1/frontends`. That needs the `rum:frontends:write` scope, which dtctl's OAuth (browser) login
  does not request at any safety level. Either use a dtctl context backed by a platform token with
  `rum:frontends:write`, `settings:objects:read` and `settings:objects:write`, or create the four frontends in the
  Dynatrace UI first (exact frontend names above; they cannot be renamed later; RUM off for the control panel).
* **Detection rules** (`builtin:rum.web.app-detection`): need `settings:objects:write`, which the default dtctl
  OAuth login (`readwrite-all`) has. Rewritten only when they differ from the design, so re-running is a no-op.
* **UI placeholder rules**: the UI requires a detection rule when you create a frontend there. The script lists
  such rules (pointing at a Lakeside frontend, without the prefix) and deletes them with `--prune-unmanaged`.
* **New public host** (EKS load balancer, new Elastic IP, DNS name): re-run with the new `--host` values.

## Verify

Pages keep the application they were injected with until they reload, so allow a couple of minutes, then:

```
fetch user.events, from: now()-5m
| filter in(page.url.domain, array("web-gateway", "<public-host>")) or endsWith(page.url.domain, "<domain>")
| parse toString(page.url.full), "LD '//' LD:origin ('/' | EOS)"
| summarize events = count(), sessions = countDistinct(dt.rum.session.id), by: {origin, frontend.name}
```

Expected: `web-gateway`, `<host>`, `<domain>` and `portal.<domain>` → customer-portal; `:8081` and `agents.<domain>`
→ agent-console; `:8082` and `underwriting.<domain>` → underwriting; and no events for `:8083`, `control.<domain>`
or `locust.<domain>`.
