# load-generator (Locust)

Always-on API traffic through the `web-gateway`, so Dynatrace has realistic baselines and every problem pattern
has traffic to act on. The web UI on port **8089** shows live statistics. The test starts automatically
(`--autostart`) and never ends.

## User classes

| Class | Weight | Behaviour |
|---|---|---|
| `CustomerPortalUser` | 6 | Instant estimates (highest volume), login as the demo user or sign up a fresh customer (signup, login, registration), view profile and policies, request an insurance quote and poll until it is answered, then accept it (85%) or reject it, file claims against their own policies, pay open invoices |
| `CallCenterAgent` | 2 | List and search customers, open customer details and interaction logs (sometimes acknowledging them), read notifications |
| `Underwriter` | 1 | List and view policies (with `expand=customer`), customers and their policies, and quote requests |

Each portal user ends its "visit" after 20-60 tasks and starts again as a new or returning customer.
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
| `LOCUST_USERS` / `LOCUST_SPAWN_RATE` | `10` / `2` | Used when `LOAD_SHAPE=constant` |
| `SUMMARY_INTERVAL_SECONDS` | `60` | Summary log line interval |
| `DEMO_USER_EMAIL` / `DEMO_USER_PASSWORD` | `admin@example.com` / `1password` | Upstream demo login |
| `SIGNUP_RATIO` | `0.4` | Share of portal visits that sign up a fresh customer |

## Run

```bash
docker build -t loadgen . && docker run -p 8089:8089 -e TARGET_BASE_URL=http://host.docker.internal:8000 loadgen
# or locally
pip install locust==2.32.4 && TARGET_BASE_URL=http://localhost:8000 locust -f locustfile.py --autostart
```

Note: the upstream self-service backend rate-limits each client IP (`rate.limit.perMinute=60`). Behind the gateway, all
traffic comes from one IP, so raise that limit (for example `RATE_LIMIT_PERMINUTE=100000`) or expect HTTP 429 failures.
