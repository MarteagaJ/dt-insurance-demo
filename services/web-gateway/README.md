# web-gateway

The edge entry point of the Lakeside Mutual demo (see [docs/ARCHITECTURE.md §2](../../docs/ARCHITECTURE.md)). It is an `nginx:1.27-alpine` image and the main service exposed outside the cluster or compose network (the Locust UI on 8089 is the only other published app port). It is also where agentless Dynatrace RUM gets injected.

| Port | `/` goes to | API prefixes |
|---|---|---|
| 8000 | `customer-self-service-frontend` (customer portal) | yes |
| 8001 | `customer-management-frontend` (call-center console) | yes |
| 8002 | `policy-management-frontend` (underwriter console) | yes |
| 8003 | `feature-flag-service` (control panel UI and the full flag API) | — |

Port 8000 (Service port 80) also routes by host name, for networks that only allow port 80 (corporate VPN
firewalls reset HTTP on 8081-8089):

| Host on 8000 | Same as |
|---|---|
| `agents.<domain>` | port 8001 |
| `underwriting.<domain>` | port 8002 |
| `control.<domain>` | port 8003 |
| `locust.<domain>` | Locust UI (`UPSTREAM_LOCUST`) |
| anything else | the portal |

`<domain>` is any name that resolves to the gateway: a wildcard DNS name such as `<ip-with-dashes>.sslip.io`
(no setup) or a record in your own zone.

API prefixes on 8000-8002:

* The prefix is stripped for the Java backends: `/api/self-service/` → `customer-self-service-backend:8080/`, `/api/policy/` → `policy-management-backend:8090/`, and `/api/customer-management/` → `customer-management-backend:8100/`. The last one supports WebSocket upgrades and unbuffered SockJS fallbacks for the STOMP chat. The gateway sends `X-Forwarded-Prefix`.
* The path is passed through unchanged for the new services: `/api/quotes/` → quote-rating-service, `/api/claims` → claims-service, and `/api/invoices`, `/api/payments`, `/api/payouts` → billing-service.
* `/api/flags` → feature-flag-service accepts only GET and HEAD and answers other methods with 403. The full API is on port 8003 (and `control.<domain>` on 8000).
* Any other `/api/...` path gets a JSON 404 instead of the SPA page.

Every port also serves:

* `/health`: 200 `{"status":"ok"}` from the gateway itself.
* `/nginx_status`: `stub_status`, allowed only from loopback and private ranges (10/8, 172.16/12, 192.168/16, 100.64/10, fc00::/7).

## Files

| File | Purpose |
|---|---|
| `templates/gateway.conf.template` | Server blocks. The official image's envsubst step renders it into `/etc/nginx/conf.d/gateway.conf` at start. |
| `snippets/*.conf` | Static location and proxy snippets: API routes, proxy headers, status endpoints, frontend/RUM settings |
| `docker-entrypoint.d/05-gateway-env.envsh` | Sourced before envsubst. Picks the DNS resolver, qualifies upstream names and generates the RUM include file. |
| `nginx.conf` | Main config for running as non-root: JSON access log, gzip, WebSocket `map` |

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `UPSTREAM_SELF_SERVICE_FRONTEND` | `customer-self-service-frontend:80` | Port 8000 `/` |
| `UPSTREAM_CUSTOMER_MANAGEMENT_FRONTEND` | `customer-management-frontend:80` | Port 8001 `/` |
| `UPSTREAM_POLICY_MANAGEMENT_FRONTEND` | `policy-management-frontend:80` | Port 8002 `/` |
| `UPSTREAM_SELF_SERVICE` | `customer-self-service-backend:8080` | `/api/self-service/` |
| `UPSTREAM_POLICY` | `policy-management-backend:8090` | `/api/policy/` |
| `UPSTREAM_CUSTOMER_MANAGEMENT` | `customer-management-backend:8100` | `/api/customer-management/` |
| `UPSTREAM_QUOTES` | `quote-rating-service:8210` | `/api/quotes/` |
| `UPSTREAM_CLAIMS` | `claims-service:8220` | `/api/claims` |
| `UPSTREAM_BILLING` | `billing-service:8240` | `/api/invoices`, `/api/payments`, `/api/payouts` |
| `UPSTREAM_FLAGS` | `feature-flag-service:8200` | `/api/flags`, port 8003 |
| `UPSTREAM_LOCUST` | `load-generator:8089` | `locust.<domain>` on port 8000 |
| `NGINX_RESOLVER` | empty = auto | DNS server(s) for the upstreams. Auto uses the `nameserver` lines of `/etc/resolv.conf`: `127.0.0.11` in Docker compose, the kube-dns IP in Kubernetes. Falls back to `127.0.0.11`. |
| `NGINX_UPSTREAM_DOMAIN_SUFFIX` | `auto` | nginx's runtime resolver ignores resolv.conf `search` domains. `auto` appends the first search domain to dot-less upstream names when it looks like `<ns>.svc.<cluster-domain>` (Kubernetes). Set it to empty to never qualify, or to a domain to force one. |
| `PROXY_TIMEOUT` | `60s` | Connect, send and read timeout to upstreams |
| `DT_RUM_SNIPPET` | empty | Agentless RUM tag, see below |

Upstreams are nginx variables resolved per request (`resolver ... valid=10s`). An optional service that is missing (for example billing not deployed) therefore makes its routes return 502, and nginx still starts.

All proxied requests get `Host` (as sent by the client), `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto` (an incoming value is preserved), `X-Forwarded-Host`, `X-Forwarded-Port` and `X-Request-ID`. Client headers such as `traceparent` pass through unchanged.

## Dynatrace RUM

* **With OneAgent** on the gateway node or on the frontend nginx pods (the usual setup), OneAgent's nginx module injects the RUM JavaScript automatically. **Leave `DT_RUM_SNIPPET` empty** to avoid double injection.
* **Agentless RUM** (no OneAgent on the web tier): create an agentless application in Dynatrace (Web → Set up agentless monitoring), copy the full `<script ...></script>` tag, and set it as `DT_RUM_SNIPPET`. The gateway then inserts it right after `<head>` in HTML responses of the three frontends (`sub_filter`, `sub_filter_once on`, upstream `Accept-Encoding` cleared so the HTML is not compressed). Quotes, backslashes and `$` in the snippet are escaped automatically. When the variable is empty, nothing is injected. The control panel on 8003 is never modified.

```yaml
# docker compose example
web-gateway:
  environment:
    DT_RUM_SNIPPET: '<script type="text/javascript" src="https://js-cdn.dynatrace.com/jstag/.../..._complete.js" crossorigin="anonymous"></script>'
```

## Logs

Access logs go to stdout as one JSON object per request. The fields include `time`, `remote_addr`, `request_id`, `server_port`, `route` (the upstream service), `method`, `uri`, `status`, `request_time`, `upstream_addr`, `upstream_status`, `upstream_response_time` and `traceparent`. Error logs go to stderr.

## Running

The image runs as uid 101 (`nginx`) because all ports are above 1024.

```sh
docker build -t web-gateway services/web-gateway
docker run --rm -p 8000-8003:8000-8003 --network <compose-network> web-gateway
curl localhost:8000/health
```
