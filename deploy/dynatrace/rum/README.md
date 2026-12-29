# Lakeside Mutual RUM frontends, detection rules and user identifier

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

## User identifier

Sessions get a `user.identifier` (the signed-in person's email) without the RUM JavaScript API: the apps show the
signed-in user in the page, RUM captures it as an event property, and OpenPipeline copies it into
`user.identifier`, as in the Dynatrace doc
[Enrich the user identifier from event properties](https://docs.dynatrace.com/latest/observe/digital-experience/web-frontends/event-and-session-properties#enrich-the-user-identifier-from-event-properties).

**1. In the apps.** All three RUM-enabled apps render the same element in the menu bar while someone is signed in:

```html
<… id="lm-signed-in-user" data-user-email="rdavenhall0@example.com">…</…>
```

| Frontend | Who signs in | Where |
|---|---|---|
| Customer Portal | one of the 50 seeded customers (or a new sign-up), with a password | `customer-self-service-frontend/src/components/MenuBar.js` |
| Agent Console | a call-center agent, picked on `/signin` (demo sign-in, no password, kept in localStorage) | `customer-management-frontend/src/staff.js`, `components/MenuBar.js`, `pages/SignIn.js` |
| Underwriting Console | an underwriter, picked on `/signin` (same) | `policy-management-frontend/src/staff.js`, `components/Menu.vue`, `components/SignIn.vue` |

Signed-out pages have no such element, so those events carry no property and the session stays *Anonymous*.

**2. Capture rule** (schema `builtin:rum.web.capture-properties`, per frontend, RUM JavaScript 1.341+): event
property key `user_email` (stored as `event_properties.user_email`), processing steps
*CSS selector* `#lm-signed-in-user`, then *DOM attribute* `data-user-email`. In the UI: Experience Vitals > the
frontend > Settings > Capture properties > Captured event properties. Other captured properties are kept.

**3. Pipeline** (`builtin:openpipeline.user.events.pipelines`, custom ID `lakeside-mutual-user-identifier`, display
name `[lakeside-mutual] User identifier`), stage *Processing*:

| Processor | Matching condition | DQL |
|---|---|---|
| Set user identifier from event_properties.user_email | `isNotNull(event_properties.user_email)` | `fieldsAdd user.identifier = event_properties.user_email` |
| Fields a catch-all user-events route would otherwise add | `true` | `fieldsAdd primary_tags.env = "prod"` (from `extraFields`) |

**4. Route** (`builtin:openpipeline.user.events.routing`): a dynamic route `[lakeside-mutual] Lakeside Mutual
frontends: user identifier` with the matcher `frontend.name == "lakeside-mutual-…" or …` (all four frontends) to
that pipeline. Routes are first-match, so the script puts it **first** and keeps every other route in its order.
Lakeside events then no longer reach a catch-all route such as `isNotNull(frontend.name)`; put whatever that
route's pipeline adds and Lakeside should keep into `userIdentifier.extraFields` in the JSON. In an environment
without other user-events routes, nothing else changes.

`user.identifier` is in the `builtin-sensitive-user-events-and-sessions` fieldset: to see it in queries you need
`storage:fieldsets:read` for that fieldset ([RUM permissions](https://docs.dynatrace.com/latest/observe/digital-experience/permissions)).
The OpenPipeline UI warns about the field for the same reason; the enrichment still works.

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
* **User identifier** (capture rules, pipeline, route): need `settings:objects:write` as well. Each is written only
  when it differs, so re-running is a no-op. `--skip-user-identifier` leaves all three alone.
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

User identifiers (needs the sensitive fieldset permission above). New events carry the property as soon as the
new app images run; sessions show the identifier once they end:

```
fetch user.events, from: now()-30m
| filter startsWith(frontend.name, "lakeside-mutual-")
| summarize events = count(), with_property = countIf(isNotNull(event_properties.user_email)),
    with_identifier = countIf(isNotNull(user.identifier)), by: {frontend.name, dt.openpipeline.pipelines}

fetch user.sessions, from: now()-2h
| expand frontend.name
| filter startsWith(frontend.name, "lakeside-mutual-")
| summarize sessions = count(), identified = countIf(isNotNull(user.identifier)),
    users = countDistinct(user.identifier), by: {frontend.name}
```

Expected: `dt.openpipeline.pipelines` is the Lakeside pipeline; every event with the property has
`user.identifier`; the portal shows dozens of distinct users, the consoles up to 8 agents and 5 underwriters.
`frontend.name` is an array on `user.sessions` (hence `expand`), and a session only appears there once it has
ended, about 30 minutes after its last event. Anonymous portal visits stay unidentified.
