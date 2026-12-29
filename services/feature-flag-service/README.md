# feature-flag-service

Feature flags and the presenter's **problem control panel** for the Lakeside Mutual Dynatrace demo.
Every backend polls this service (see `docs/ARCHITECTURE.md` §5.2) and switches its problem pattern on or off.
Each change is sent to Dynatrace as a `CUSTOM_CONFIGURATION` event on the affected service, so Davis can tie the
resulting problem to the flag change that caused it.

- Node.js 22 / Express, port **8200**
- Exposed to presenters through `web-gateway` port **8003** (UI + full API; Service port 8083 on Kubernetes, or `control.<domain>` on port 80); read-only `GET /api/flags` on 8000-8002

## Control panel

Open `http://localhost:8200/` (or `http://<gateway>:8003/`, `http://<lb>:8083/`, `http://control.<domain>/`). The panel:

- groups the 13 problem patterns by service, with a toggle, the problem type, a description and editable numeric params
- shows which flags are active (header badge and red highlight) and lets you restore default params
- has **Reset all** (with confirmation)
- refreshes every 5 s, so changes made by the API, another presenter or the chaos schedule appear automatically
- shows whether Dynatrace events are configured, and lists the most recent events with their result
  (`Sent`, `No entity matched` when the API accepted the event but the entity selector matched nothing, `Failed`, `Not sent`)

Plain HTML/CSS/vanilla JS in `public/`; no build step.

## API

| Method | Path | Notes |
|---|---|---|
| GET | `/api/flags` | `{"flags":[Flag,...], "updatedAt": iso8601}` |
| GET | `/api/flags/{key}` | One flag, or 404 |
| PUT | `/api/flags/{key}` | Body `{"enabled": bool, "params": {...}?}`. Params are merged; numeric params must be non-negative numbers. Either field may be omitted, but not both. Returns the updated flag. |
| POST | `/api/flags/reset` | Disables every flag (params are kept). Returns `{reset:[keys], flags, updatedAt}`. |
| GET | `/api/events/recent` | Ring buffer of recent Dynatrace events: `{dynatrace:{configured,...}, events:[{time,key,service,enabled,params,trigger,title,entitySelector,status,httpStatus,reportCount,error,durationMs}]}` |
| GET | `/api/status` | Panel helper (not part of the contract): Dynatrace config, persistence, chaos schedule, default params |
| GET | `/health` | `{"status":"ok"}` |
| GET | `/` | Control panel |

```json
{
  "key": "claims.errorRate",
  "enabled": false,
  "service": "claims-service",
  "problemType": "Failure rate increase",
  "description": "Claim submissions fail with HTTP 500 at the configured percentage.",
  "params": { "percent": 30 },
  "updatedAt": "2026-12-18T00:00:00Z"
}
```

```bash
curl -X PUT localhost:8200/api/flags/quote.cpuSpike -H 'content-type: application/json' \
     -d '{"enabled": true, "params": {"iterations": 50000000}}'
curl -X POST localhost:8200/api/flags/reset
```

## Flags

Seeded from `flags.json` (all off by default), per `docs/ARCHITECTURE.md` §5.3:

| Key | Service | Problem type | Default params |
|---|---|---|---|
| `quote.cpuSpike` | quote-rating-service | CPU saturation | `iterations: 50000000` |
| `policy.slowQuery` | policy-management-backend | Response time degradation | `delayMs: 1500` |
| `policy.messagingBacklog` | policy-management-backend | Queue backlog | `delayMs: 5000` |
| `customercore.connectionPoolExhaustion` | customer-core | Connection pool exhaustion | `holdMs: 10000` |
| `selfservice.memoryLeak` | customer-self-service-backend | Memory leak | `mbPerRequest: 1` |
| `claims.errorRate` | claims-service | Failure rate increase | `percent: 30` |
| `claims.slowDocumentProcessing` | claims-service | Response time degradation | `delayMs: 3000` |
| `fraud.slowScoring` | fraud-detection-service | Response time degradation | `delayMs: 2000` |
| `fraud.exceptionStorm` | fraud-detection-service | Exception storm | `percent: 25` |
| `billing.gatewayLatency` | payment-gateway-mock | Slow third-party dependency | `delayMs: 4000` |
| `billing.gatewayFailures` | payment-gateway-mock | Failure rate increase | `percent: 40` |
| `risk.processCrash` | risk-management-server | Process crash | `intervalSeconds: 60` |
| `frontend.jsErrors` | customer-self-service-frontend | JavaScript errors | `percent: 50` |

## Dynatrace events

When `DT_ENV_URL` and `DT_API_TOKEN` are set, every flag change (enable, disable, param change, reset, schedule) sends
`POST {DT_ENV_URL}/api/v2/events/ingest` with `Authorization: Bearer …` (platform token) or `Api-Token …` (classic) (scope `events.ingest`):

```json
{
  "eventType": "CUSTOM_CONFIGURATION",
  "title": "Feature flag claims.errorRate enabled",
  "entitySelector": "type(PROCESS_GROUP),tag(\"dt-insurance-demo-service:claims-service\")",
  "properties": {
    "feature_flag.key": "claims.errorRate",
    "feature_flag.enabled": "true",
    "feature_flag.params": "{\"percent\":30}",
    "dt-insurance-demo.service": "claims-service",
    "dt-insurance-demo.problem_type": "Failure rate increase",
    "dt-insurance-demo.trigger": "manual",
    "description": "Claim submissions fail with HTTP 500 at the configured percentage.",
    "source": "feature-flag-service"
  }
}
```

The call runs in the background with a 5 s timeout and never blocks or fails the flag update. The token is never logged
or returned by the API. The entity selector comes from `DT_EVENT_ENTITY_SELECTOR` with `{service}` replaced; it matches
the process groups tagged through `DT_TAGS=dt-insurance-demo-service=<service-name>`.

## Scheduled chaos (optional)

Set `CHAOS_SCHEDULE` to a JSON array to switch flags on and off automatically, so recent problems exist in Dynatrace even
when nobody is presenting. Off by default.

```bash
CHAOS_SCHEDULE='[{"key":"claims.errorRate","everyMinutes":240,"durationMinutes":15},
                 {"key":"quote.cpuSpike","everyMinutes":360,"durationMinutes":20,"offsetMinutes":90,"params":{"iterations":30000000}}]'
```

| Field | Required | Meaning |
|---|---|---|
| `key` | yes | Flag key |
| `everyMinutes` | yes | Period between runs |
| `durationMinutes` | yes | How long the flag stays on (must be shorter than `everyMinutes`) |
| `offsetMinutes` | no | Delay before the first run (default `everyMinutes`) |
| `params` | no | Params merged into the flag when the schedule enables it |

A run is skipped when the flag is already on, and the schedule only switches off flags it switched on itself (and nobody
changed since). Scheduled changes send Dynatrace events with `dt-insurance-demo.trigger=schedule`. The panel status line
shows the next run. Schedules restart with the process (they are not persisted).

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8200` | HTTP port |
| `DT_ENV_URL`, `DT_API_TOKEN` | unset | Enable Dynatrace events (and OTel export, see below) |
| `DT_EVENT_ENTITY_SELECTOR` | `type(PROCESS_GROUP),tag("dt-insurance-demo-service:{service}")` | Event entity selector template |
| `FLAG_STATE_FILE` | unset | Persist flag state to this JSON file (the image prepares `/data`, for example `/data/flag-state.json` on a volume) |
| `FLAG_SEED_FILE` | `./flags.json` | Alternative flag catalogue |
| `CHAOS_SCHEDULE` | unset | Scheduled chaos, see above |
| `EVENT_HISTORY_SIZE` | `50` | Size of the recent-events ring buffer |
| `LOG_FORMAT` | `json` | `json` or `text` |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warn`, `error` |
| `APP_VERSION`, `DEPLOYMENT_ENV` | `1.0.0`, `demo` | Reported in the panel and as OTel resource attributes |
| `OTEL_*` | see below | OpenTelemetry |

## OpenTelemetry

`otel.js` is preloaded (`node --require ./otel.js server.js`) and follows `docs/ARCHITECTURE.md` §6.2-6.4 (shared code in
`lib/otel-config.js` and `lib/otel-sdk.js`, duplicated in every Node service):

- Traces come from OneAgent by default. With `OTEL_AUTO_INSTRUMENTATION=true`, `@opentelemetry/auto-instrumentations-node`
  is loaded and spans go to the resolved target.
- The target is resolved from `OTEL_EXPORT_TARGET` (`auto`, `dynatrace`, `collector`, `none`), `DT_ENV_URL`/`DT_API_TOKEN`,
  `OTEL_COLLECTOR_ENDPOINT`/`_PROTOCOL`/`_HEADERS`; `OTEL_EXPORTER_OTLP_ENDPOINT` bypasses the rules.
- This service exports no custom metrics. The resolved target and endpoint are logged once at startup (never the token).

## Run locally

```bash
npm ci
LOG_FORMAT=text npm start        # http://localhost:8200
```

```bash
docker build -t feature-flag-service .
docker run -p 8200:8200 feature-flag-service
```
