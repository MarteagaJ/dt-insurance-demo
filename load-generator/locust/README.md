# load-generator (Locust)

Always-on API traffic through the `web-gateway`, so Dynatrace has realistic baselines and every problem pattern
has traffic to act on. The web UI on port **8089** shows live statistics (on Kubernetes also through the gateway
as `http://locust.<domain>/` on port 80). The test starts automatically (`--autostart`) and never ends.

Locust keeps the whole statistics history in memory and in the UI page, so both grow while it runs. On the
always-on demo the page reached about 20 MB, and at the chart's 512Mi limit the pod is OOMKilled and restarts every
4-5 days, which resets the history.

## User classes

| Class | Weight | Behaviour |
|---|---|---|
| `CustomerPortalUser` | 6 | Instant estimates (highest volume), login as one of the seeded customers ([demo_users.py](demo_users.py), skewed like the browser traffic) or sign up a fresh customer (signup, login, registration), view profile and policies, request insurance quotes, file claims against their own policies, look at their invoices (and sometimes make an ad-hoc payment). Return visits: a customer comes back to accept (65%) or decline (15%) a quote after a log-normal delay (median `QUOTE_DECISION_MEDIAN_SECONDS`, 8 minutes, at most 45), or never (20%, the quote expires); after accepting, they pay the new invoice by hand unless it is on autopay (median `INVOICE_PAY_MEDIAN_SECONDS`, 8 minutes after acceptance, at most 28; 5% never pay) |
| `CallCenterAgent` | 2 | List and search customers, open customer details and interaction logs (sometimes acknowledging them), read notifications |
| `Underwriter` | 1 | List and view policies (with `expand=customer`), customers and their policies, and quote requests |

Each portal user ends its "visit" after 20-60 tasks and starts again as a new or returning customer. Return visits outlive
the visit that planned them: they are kept in time order per Locust process and carried out by whichever portal user is
free when they are due (task `return_visits`). A Locust restart loses the planned visits, so those quotes expire and those
invoices end in reminders and suspension. The summary log line shows how many visits are planned.
Every request uses `catch_response`: unexpected status codes are failures with the HTTP status and a body snippet,
so problem patterns show up in the statistics. Errors never stop a user. Request names are templated
(for example `/api/claims/[id]`).

## Upstream API calls

Self-service (`/api/self-service`, `X-Auth-Token` header after login): `POST /auth`, `POST /auth/signup`, `GET /user`,
`POST /customers` (complete registration), `GET /customers/{id}`, `GET /cities/{postalCode}`,
`GET /customers/{id}/insurance-quote-requests`, `POST /insurance-quote-requests`, `GET /insurance-quote-requests/{id}`,
`PATCH /insurance-quote-requests/{id}` `{"status":"QUOTE_ACCEPTED"|"QUOTE_REJECTED"}`.

Policy management (`/api/policy`): `GET /customers/{id}/policies`, `GET /policies?limit&offset&expand`,
`GET /policies/{id}`, `GET /customers?filter&limit&offset`, `GET /customers/{id}`, `GET /insurance-quote-requests[/{id}]`.

Customer management (`/api/customer-management`): `GET /customers?filter&limit&offset`, `GET /customers/{id}`,
`GET /interaction-logs/{id}`, `PATCH /interaction-logs/{id}` `{"lastAcknowledgedInteractionId"}`, `GET /notifications`.

New services: `GET /api/quotes/estimate?product&age&postalCode&coverage`, `POST /api/claims`, `GET /api/claims/{id}`,
`GET /api/claims?customerId=`, `GET /api/invoices?customerId=`, `POST /api/payments`.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `TARGET_BASE_URL` | `http://web-gateway:8000` | Gateway portal port; all prefixes are served there |
| `LOAD_SHAPE` | `diurnal` | `diurnal` or `constant` |
| `MIN_USERS` / `MAX_USERS` | `5` / `25` | Diurnal range |
| `DIURNAL_PEAK_HOUR_UTC` / `DIURNAL_PERIOD_HOURS` | `15` / `24` | Peak time and period of the sine wave (shorten the period to demo the shape) |
| `JITTER_PCT` | `10` | Random jitter as a percentage of the range, re-rolled every minute |
| `LOCUST_USERS` / `LOCUST_SPAWN_RATE` | `10` / `2` | Used when `LOAD_SHAPE=constant` (compose and Helm set the spawn rate to `1`) |
| `SUMMARY_INTERVAL_SECONDS` | `60` | Summary log line interval |
| `DEMO_USERS` / `DEMO_USER_SKEW` / `DEMO_USER_SEED` | `50` / `0.8` / `7` | Seeded customers to log in as, and how skewed the picks are (see [browser README](../browser/README.md#users-and-returning-visitors)) |
| `DEMO_USER_EMAIL` / `DEMO_USER_PASSWORD` | unset | Pin every portal login to this one user instead |
| `SIGNUP_RATIO` | `0.4` | Share of portal visits that sign up a fresh customer |
| `SIGNUP_PASSWORD` | `loadgen-Passw0rd` | Password of the customers the load signs up |
| `QUOTE_ACCEPT_SHARE` / `QUOTE_DECLINE_SHARE` | `0.65` / `0.15` | Customers who come back to accept or decline a quote; the rest never come back |
| `QUOTE_DECISION_MEDIAN_SECONDS` / `QUOTE_DECISION_MAX_SECONDS` | `480` / `2700` | Delay from the quote request to the decision (log-normal, at least 60 s) |
| `INVOICE_NEVER_PAY_SHARE` | `0.05` | Customers who never pay their manual invoice (cover suspended) |
| `INVOICE_PAY_MEDIAN_SECONDS` / `INVOICE_PAY_MAX_SECONDS` | `480` / `1680` | Delay from acceptance to paying a manual invoice (log-normal, at least 60 s) |
| `READY_TIMEOUT_SECONDS` | `600` | How long Locust waits for a demo login through the gateway to work before it starts the load anyway |

## Run

```bash
docker build -t loadgen . && docker run -p 8089:8089 -e TARGET_BASE_URL=http://host.docker.internal:8000 loadgen
# or locally
pip install locust==2.32.4 && TARGET_BASE_URL=http://localhost:8000 locust -f locustfile.py --autostart
```

Note: the upstream self-service backend rate-limits each client IP (60 requests/minute). Behind the gateway all
traffic comes from one IP, so this repo raises the default to 100000 (`RATE_LIMIT_PER_MINUTE`). If you lower it,
expect HTTP 429 failures.
