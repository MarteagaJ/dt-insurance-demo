# Business observability

Lakeside Mutual's business processes are modelled in Dynatrace as business events, Business Flows and dashboards.
The services **never send business events themselves**: no bizevents ingest API, no SDK call, no RUM
`sendBizEvent`. CI fails a change that adds one (`no-code-sent-bizevents` in
[validate.yml](../.github/workflows/validate.yml)).

Every business event is captured on the Dynatrace side, by one of four methods:

| Method | Source | Configured with |
|---|---|---|
| OneAgent capture rules | HTTP request/response bodies, headers and parameters of a monitored service | `builtin:bizevents.http.incoming` / `.outgoing` settings |
| Extraction from logs | Log records, here the JSON log lines the services write | OpenPipeline logs pipeline with a `bizevent` processor |
| Extraction from spans | OneAgent and OpenTelemetry spans and their attributes | OpenPipeline spans pipeline with a `bizevent` processor |
| Extraction from user events | RUM user events, including captured event properties | OpenPipeline user-events pipeline with a `bizevent` processor |

The services make each business step visible instead: a structured log line with business fields
(`quote.*`, `claim.*`, `payment.*`, `payout.*`), span attributes on the same request, and DOM elements the RUM event
property capture can read. See [ARCHITECTURE.md §6.5](../docs/ARCHITECTURE.md) for the fields per service.

The configuration is designed and applied with the
[dt-bizobs-configurator](../skills/dt-bizobs-configurator/SKILL.md) skill.

## Layout

One folder per business flow:

```text
business-observability/
  <flow-slug>/
    design.md          # steps, event types, capture method and evidence per step, KPIs
    capture/           # settings values (capture rules, pipelines, routing entries) as applied
    business-flow.json # Business Flow definition
    dashboard.json     # stakeholder dashboard
```

Files are committed with tenant object IDs, scopes and owners removed, so they can be applied to any tenant.
Backups of objects taken before a change, stamped copies with object IDs, and query results stay local
(git-ignored: `backup/`, `*.ids.json`, `results/`).
