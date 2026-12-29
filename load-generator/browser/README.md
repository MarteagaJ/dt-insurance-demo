# browser-traffic (Playwright)

Always-on real-browser sessions (headless Chromium) that create Dynatrace **RUM** sessions, user actions, JavaScript
errors (with the `frontend.jsErrors` flag) and session replays against the customer portal and the call-center
console and the underwriter console behind the `web-gateway`.

Each worker loops forever. Every session runs in a **new browser context** (a new RUM session) and runs one weighted
journey with randomized think times:

| Journey | Weight | Steps |
|---|---|---|
| `portal` | 5 | home → login as one of the seeded customers → policies → quote estimate → file a claim (skipped while the customer has no policy) → billing (pay an invoice) → profile → home. Most steps are randomly skipped. |
| `anonymous` | 3 | landing page → 1-3 instant estimates → sometimes the login page, then leaves |
| `agent_console` | 2 | call-center console → sign in as one of the agents (unless still signed in) → search customers → open customer rows → back → sometimes sign out |
| `underwriter` | 1.5 | underwriter console → sign in as one of the underwriters (unless still signed in) → read-only: 2-3 of policies (open details), quote requests (open one), customers (search, "Manage Policy" on one), in random order → sometimes sign out |

### Users and returning visitors

Who signs in comes from [demo_users.py](demo_users.py) (an identical copy lives in `../locust`; CI checks both copies
and the console rosters): the 50 customers the backends seed from `mock_users_small.csv`, 8 agents and 5
underwriters. Picks are skewed (Zipf, `DEMO_USER_SKEW`) over a fixed, seeded ranking, so a few people come back many
times a day and most now and then.

Each person keeps "their" browser: the same desktop or mobile profile, locale and time zone every time, and their
cookies and localStorage from the previous session (in memory; a restart of the container makes everyone a new
visitor once). So Dynatrace sees returning users, and a console user's browser is often still signed in.
Anonymous visitors get a fresh random profile each time (30% mobile).

The apps show the signed-in user in `#lm-signed-in-user` (`data-user-email`). Dynatrace captures it from there and
OpenPipeline turns it into the session's user identifier ([RUM setup](../../deploy/dynatrace/rum/README.md#user-identifier));
the load generator does not call the RUM JavaScript API.

Selectors prefer the `data-testid` attributes of the frontends (`nav-home`, `nav-policies`, `nav-quote`, `nav-claims`,
`nav-billing`, `nav-profile`, `login-*`, `quote-*`, `claim-*`, `billing-*`, `customer-search`, `customer-row`, `signed-in-user`,
`nav-signin`, `staff-select`, `staff-signin`, `staff-signout`) and fall back
to text, role and CSS selectors, or to direct URLs (`/login`, `/policies`, `/quote`, `/claims`, `/billing`, `/profile`).
The underwriter console has test ids only for sign-in: otherwise that journey uses its menu items, the "Show Details" and "Manage Policy" buttons and the search box.
Inputs, native `<select>` elements and Semantic-UI style dropdowns are all handled.

Resilience: a failed step is logged and the journey continues. A failed journey is logged and the worker moves on.
If Chromium crashes it is relaunched, and a watchdog restarts the browser when no session has succeeded for
`WATCHDOG_SECONDS`. A heartbeat line with per-journey success and failure counts is logged every `HEARTBEAT_SECONDS`.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `TARGET_BASE_URL` | `http://web-gateway:8000` | Customer portal |
| `AGENT_CONSOLE_URL` | `http://web-gateway:8001` | Call-center console |
| `UNDERWRITER_CONSOLE_URL` | `http://web-gateway:8002` | Underwriter console |
| `BROWSER_CONCURRENCY` | `2` | Parallel sessions (one Chromium, one context per session) |
| `BROWSER_PAUSE_SECONDS` | `5` | Average pause between sessions per worker (randomized from 0.5x to 1.5x) |
| `BROWSER_HEADLESS` | `true` | |
| `BROWSER_CHANNEL` | unset | `chrome` uses a locally installed Chrome (local development) |
| `JOURNEY_WEIGHT_PORTAL` / `_ANONYMOUS` / `_AGENT` / `_UNDERWRITER` | `5` / `3` / `2` / `1.5` | `0` disables a journey |
| `THINK_MIN_SECONDS` / `THINK_MAX_SECONDS` | `1` / `5` | Think time between actions |
| `DEMO_USERS` | `50` | How many of the seeded customers to use (1-50) |
| `DEMO_USER_SKEW` | `0.8` | Zipf exponent of the user picks: `0` = uniform; at 0.8 the top customer gets about 15% of portal sessions |
| `DEMO_USER_SEED` | `7` | Seed of the ranking (who the frequent users are) |
| `DEMO_USER_EMAIL` / `DEMO_USER_PASSWORD` | unset | Pin every portal session to this one login instead |
| `PERSIST_BROWSER_STATE` | `true` | `false`: a fresh browser for every session (everyone is a new visitor) |
| `SIGN_OUT_PROBABILITY` | `0.15` | Share of console sessions that end with a sign-out |
| `HEARTBEAT_SECONDS`, `WATCHDOG_SECONDS`, `JOURNEY_TIMEOUT_SECONDS` | `60`, `600`, `240` | |
| `NAV_TIMEOUT_MS`, `ELEMENT_TIMEOUT_MS`, `LOG_LEVEL` | `30000`, `8000`, `INFO` | |

## Run

```bash
docker build -t browser-traffic . && docker run --shm-size=1g \
  -e TARGET_BASE_URL=http://host.docker.internal:8000 -e AGENT_CONSOLE_URL=http://host.docker.internal:8001 \
  -e UNDERWRITER_CONSOLE_URL=http://host.docker.internal:8002 browser-traffic
# locally, with an installed Chrome
pip install playwright==1.49.1 && BROWSER_CHANNEL=chrome BROWSER_HEADLESS=false python browser_traffic.py
```

Give the container about 1 GiB of memory per busy session (the portal journey peaks there; the k3s overlay gives
two sessions 2560Mi, since 1.5 GiB was OOMKilled), plus `--shm-size=1g` (Docker) or an
`emptyDir` with `medium: Memory` mounted at `/dev/shm` (Kubernetes).
