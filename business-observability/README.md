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
(`quote.*`, `claim.*`, `payment.*`, `payout.*`) or, for the Java backends, a fixed log message the pipeline parses, span attributes on the same request, and DOM elements the RUM event
property capture can read. See [ARCHITECTURE.md §6.5](../docs/ARCHITECTURE.md) for the fields per service.

The configuration is designed and applied with the
[dt-bizobs-configurator](../skills/dt-bizobs-configurator/SKILL.md) skill.

## Flows

| Flow | Correlation | Steps (capture method) | KPI | Dashboard |
|---|---|---|---|---|
| [Quote-to-Policy](quote-to-policy/design.md) | `quoteRequestId` | quote requested, quote offered, quote accepted / rejected / expired, policy issued (HTTP capture rule and logs: customer-self-service-backend, policy-management-backend) | Premium bound (CHF per month) | `[lakeside-mutual] Quote-to-Policy - Business Observability` |
| [Claim-to-Payout](claim-to-payout/design.md) | `claimId` | claim submitted, claim referred to an adjuster, claim approved / rejected (logs: claims-service), payout completed (logs: billing-service), payout failed (logs: claims-service, after the last retry) | Claims paid (CHF) | `[lakeside-mutual] Claim-to-Payout - Business Observability` |
| [Premium collection](premium-collection/design.md) | `invoiceId` | invoice issued, payment reminder (overdue), payment completed / failed, cover suspended (logs: billing-service) | Premium collected (CHF) | `[lakeside-mutual] Premium collection - Business Observability` |

`executive-overview/dashboard.json` is the **`[lakeside-mutual] Business overview`** dashboard: premium bound, claims paid and
premium collected side by side, with quote conversion, claims approval and gateway failures.

Event providers are `lakeside-mutual.<flow>` and event types `lakeside-mutual.<flow>.<step>`. The Business Flows are named
`[lakeside-mutual] <Flow>`. Each flow has its own OpenPipeline pipeline per data type (`[lakeside-mutual] <Flow> business
events`) and a routing entry appended at the end of the logs routing table that claims only the step
log lines, so other records keep their routes. (Claim-to-Payout also had a spans pipeline until 2026-12-31; it was deleted
because the log steps carry the same fields and the trace.)

None of the flows uses RUM user events yet: every step is a backend action, and the Locust load generator calls the APIs without
a browser, so a browser step would undercount. The skill supports user-event steps when a flow needs one.

To check what arrives:

```text
fetch bizevents
| filter startsWith(event.provider, "lakeside-mutual.")
| summarize count(), by:{event.provider, event.type}
```

## Applying to another tenant

Run the [dt-bizobs-configurator](../skills/dt-bizobs-configurator/SKILL.md) skill's apply steps against the files here, in order:
HTTP capture rules (`capture/http-*.json`, scoped to the OneAgent host group of the deployment), pipelines
(`capture/pipeline-*.json`), routing entries (`capture/routing-entry-*.json`, appended with
`skills/dt-bizobs-configurator/scripts/op_route_append.py`), Business Flows (`business-flow.json`), dashboards (`dashboard.json`). Each `design.md` holds
the reasoning, the evidence and the checks.

The flows are set as Smartscape entities (`isSmartscapeTopologyEnabled` in `business-flow.json`, at most five per
tenant); all three have their `BIZ_FLOW` entity (Claim-to-Payout since 2026-12-31 21:10 UTC, the other two since
23:12 UTC), each with `uses` edges to the demo host and the flow's processes. An entity picks up host and process edges
when the flow is saved in the app after its events carry those fields. The entity is created when a user with `business-analytics:business-flows:write` saves
the flow in the app (writing the setting through the API is not enough), and the monitoring timeframe must be one of
the app's choices (see claim-to-payout/design.md). Re-apply an entity flow on top of the live object so its
`smartscapeEntityId` is kept. That lets the Problems app list a flow as affected when an IT problem touches the hosts or processes behind its
business events; seeing that needs the `business-analytics:business-flows:read` permission, and creating the entity
needs `business-analytics:business-flows:write`. KPI alerts on a flow are the other link to problems; none are set up here.

## Layout

One folder per business flow:

```text
business-observability/
  <flow-slug>/
    design.md          # steps, event types, capture method and evidence per step, KPIs
    capture/           # settings values (capture rules, pipelines, routing entries) as applied
    queries/           # the DQL behind each dashboard tile, as validated
    business-flow.json # Business Flow definition
    dashboard.json     # stakeholder dashboard
  executive-overview/  # cross-flow dashboard
```

Files are committed with tenant object IDs, scopes and owners removed, so they can be applied to any tenant.
Backups of objects taken before a change, stamped copies with object IDs, and query results stay local
(git-ignored: `backup/`, `*.ids.json`, `results/`).
