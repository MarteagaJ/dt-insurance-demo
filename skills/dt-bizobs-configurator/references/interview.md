# Phases 1-3: The Interview

The quality of all three outputs is decided here. Everything after Phase 3 is mechanical.

**Interview style**

- Ask in small batches - use `AskUserQuestion` for structured choices, prose for open ones.
  Never present a 15-field form.
- **Discover before you ask.** Run the tenant queries in this file to propose candidates, then ask
  the user to confirm or correct. "I found these three log lines in the checkout service that look
  like order submission - is it the second one?" beats "what log line marks this step?".
- **Every query here runs through dtctl.** Substitute the placeholders, save the query to
  `business-observability/<slug>/queries/`, `dtctl verify query -f`, then `dtctl query -f`, always
  with `--context <ctx>`. See `dql-with-dtctl.md`. The saved files double as the evidence trail
  behind each step's mapping.
- Reflect the model back as a table before writing any artifact, and get an explicit yes.
- When a design rule from `SKILL.md` forces a decision, say which rule and why.

---

## Phase 1 - The process

Ask for these. Most users volunteer half of it unprompted; only ask for what is missing.

| Field | Ask | Maps to |
|-------|-----|---------|
| Process name | "What is the business process, in the words a business stakeholder would use?" | flow `name`, dashboard title |
| Slug | derive, confirm | artifact folder, `event.type` prefix |
| Description | "One sentence: what does this process accomplish?" | flow `description` |
| Business owner / audience | "Who reads the dashboard?" | dashboard framing, tile choice |
| Success definition | "When is one run of this process a success?" | terminal step, completion rate |
| Analysis type | see below | flow `analysisType` |
| KPI | see below | flow `kpi`, `kpiLabel`, `kpiUnit`, `kpiCalculation`, `kpiEvent` |
| Priority | "How critical is this to the business?" | flow `priority`: `critical` / `high` / `medium` / `low` |
| Expected SLA | "How long should one run take end to end?" | dashboard cycle-time thresholds, stuck-flow tile |

### Analysis type

`analysisType` changes how the Business Flow app frames the whole flow. Pick deliberately.

| Value | Use when | `analysisCustomLabel` example |
|-------|----------|-------------------------------|
| `conversion` | Users can abandon. You care about drop-off between steps. Shopping, signup, quote-to-order. | `Conversions` |
| `fulfillment` | Once started it should always finish. You care about completion and cycle time. Claims, onboarding, order-to-delivery. | `Fulfilled claims` |
| `other` | Neither framing fits. | free text |

Ask it as a behavioural question, not a jargon question: *"Once a customer starts this, are they
expected to always finish it, or is dropping out a normal outcome you want to measure?"*

### KPI

The KPI is the business value of one process run. It needs a field captured on at least one step.

- `kpi` - the bizevent field name holding the number (e.g. `totalAmountUSD`, `claimAmount`)
- `kpiLabel` - what stakeholders call it (`Revenue`, `Claim value`, `Units shipped`)
- `kpiUnit` - `USD`, `EUR`, `items`
- `kpiCalculation` - `sum` (add across the flow), `firstEvent`, or `lastEvent` (take the value from
  the first/last event that carries it). Use `firstEvent`/`lastEvent` when the same amount is
  repeated on several steps, otherwise you will double-count.
- `kpiEvent` - `{name, provider}` of the specific event that carries the KPI. Set this whenever
  only one step carries the value; it is the safest option.

If no monetary value exists, count completions: set the KPI to a field that is always present on
the terminal step and use `lastEvent`. Say that you are doing this and why.

---

## Phase 2 - The steps

Ask for the high-level steps in business language, in order. Target 4-8. More than ~10 and the
funnel stops being readable - offer to collapse the tail.

For each step capture:

- **Name** - stakeholder language, title case (`Order confirmed`, not `POST /api/orders`)
- **Terminal?** - is this the success end-state? Exactly one step should be.
- **Error variants** - "is there a distinct failure at this step you want to see?" Failure variants
  become additional events on the *same* step with `isError: true`, not separate steps.
- **Branching** - is the path strictly linear, or can it fork/rejoin? The flow's `connections` list
  supports arbitrary directed edges, so model real branches.

Then read the sequence back as an ordered list with the terminal step and error variants marked,
and confirm before Phase 3.

---

## Phase 3 - Evidence mapping

For each step, decide **where in the observability data that step is visible**, and **which capture
mechanism** to use.

| Evidence | Mechanism | Reference |
|----------|-----------|-----------|
| An inbound HTTP request to a OneAgent-monitored process | `builtin:bizevents.http.incoming` | `capture-http.md` |
| An outbound HTTP call from a OneAgent-monitored process | `builtin:bizevents.http.outgoing` | `capture-http.md` |
| A log line | OpenPipeline logs pipeline, `bizevent` processor | `capture-openpipeline.md` |
| A span attribute / non-HTTP trace event | OpenPipeline spans pipeline, `bizevent` processor | `capture-openpipeline.md` |
| A RUM user event (page view, interaction, request) and its event properties | OpenPipeline user-events pipeline, `bizevent` processor | `capture-openpipeline.md`, "User events" |

`capture-methods.md` has the discovery order across these four sources and the tie-breakers when more
than one has the step. Code-sent business events are never an option (SKILL.md).

Evidence is always **raw telemetry**: spans, logs, traces, user events. Existing business events are not
evidence, even when one looks like it already represents a step. Phase 0.5 put the session in
isolated mode, so every step gets new capture under the new provider (`overlap-check.md`, "Isolated
mode"). If you notice that a raw-telemetry candidate is also the source of an existing capture
rule, that's fine. It doesn't change the design.

Prefer HTTP capture when the step is a request boundary: it needs no pipeline, no routing entry,
and it can read the request/response body. Prefer OpenPipeline when the step is only visible in
application logs, as a span attribute, or in the browser, or when the business key only appears there.

### Discovery: find HTTP evidence for a step

Find candidate inbound endpoints on the services the user named. `endpoint.name` carries the
Dynatrace-detected request path, which is exactly what an `request.path` trigger matches on;
`span.kind == "server"` restricts to inbound:

```
fetch spans, from:-2h
| filter matchesValue(service.name, "<service>") and span.kind == "server" and isNotNull(http.request.method)
| summarize {calls = count(), errors = countIf(request.is_failed == true)}, by:{http.request.method, endpoint.name, dt.host_group.id, k8s.cluster.name}
| sort calls desc
| limit 30
```

If the same endpoint appears under more than one host group or cluster, the application is
deployed several times in this environment. Before mapping any step, ask the user which
deployment is theirs. The answer sets each capture rule's scope and the volume estimate. See
`capture-http.md`, "Choosing the scope: which deployment?". Ask it once for the whole process, not
once per step.

For an outgoing-call step, swap to `span.kind == "client"` and group by `http.url` instead.

Present the top candidates with their volumes. Volume matters twice: it identifies the right
endpoint, and it *is* the bizevent cost estimate for design rule 7. Note that `endpoint.name` is
sparse on static-content requests - if a candidate comes back null, fall back to `http.url`.

### Discovery: find span evidence for a step

Use when the business key or fields are span **attributes** (often from OpenTelemetry
instrumentation) rather than in an HTTP body. List the spans of the service that carry a candidate
attribute:

```
fetch spans, from:-2h
| filter matchesValue(service.name, "<service>") and isNotNull(<candidate.attribute>)
| summarize {spans = count(), keys = countDistinct(<candidate.attribute>)}, by:{span.name, span.kind}
| sort spans desc
| limit 20
```

`spans` close to `keys` means one span per business transaction, which is what a step wants. Many
spans per key (retries, child spans) means the matcher must also pin `span.name` or `span.kind`. OTLP
spans and OneAgent spans of the same service can be routed differently: add `dt.openpipeline.source`
to the `by:` list and check which source the routing entry must match (`capture-openpipeline.md`).

### Discovery: find user-event evidence for a step

Use for actions the user performs in the browser. Start from the frontend and look at what the events
already carry:

```
fetch user.events, from:-2h
| filter frontend.name == "<frontend>"
| summarize events = count(), by:{characteristics.classifier, page.url.path}
| sort events desc
| limit 30
```

Then look at the event properties and interaction names on the candidate page:

```
fetch user.events, from:-2h
| filter frontend.name == "<frontend>" and page.url.path == "<path>"
| fields timestamp, characteristics.classifier, interaction.name, event_properties.<name>, user.identifier
| limit 20
```

Event property names come from the frontend's capture configuration (`builtin:rum.web.capture-properties`
on the frontend's scope); the field is `event_properties.<name>`. dtctl compacts columns that are the
same in every row into `result.constant`, so a field missing from the records may be there.

If the business key is not on any event, it can usually be captured without a code change when the
page renders it: configure RUM to capture it as an **event property** from a DOM element (CSS selector
plus attribute or text). That is RUM configuration, not business-event code. If the page does not
render the key at all, propose adding a `data-*` attribute to an element on the page. `dt-obs-frontends`
has background on the `user.events` fields.

Note the route: user events of a frontend usually already route to a pipeline. If the user owns it,
the bizevent processors go there (`overlap-check.md`, "Owned pipelines"); otherwise a new pipeline and
an appended route are needed, and an earlier catch-all route may shadow it.

### Discovery: find log evidence for a step

```
fetch logs, from:-2h
| filter matchesValue(k8s.namespace.name, "<namespace>")
| filter matchesPhrase(content, "<business phrase the user described>")
| fields timestamp, k8s.container.name, content
| limit 20
```

If the user cannot name a phrase, extract the log taxonomy instead of guessing. Run the
`LogPatternExtractor` analyzer through `dtctl exec analyzer` (see `dql-with-dtctl.md`,
"Analyzers"; `dt-obs-logs` has background on log fields). Then show the patterns and ask which
one is the step.

Once a candidate matcher is chosen, verify its selectivity *before* it becomes a capture rule:

```
fetch logs, from:-2h
| filter <candidate matcher>
| summarize records = count(), by:{k8s.container.name}
| sort records desc
```

A matcher that returns far more records than there are business transactions is wrong. Say so.

### The correlation field - the most important decision

This is where flows fail. Work it explicitly, and do not let it be implicit.

1. Ask what identifies **one run** of the process end to end: order ID, claim number, application
   ID, session ID, policy number.
2. For **every** step, confirm the key is present in that step's evidence and note **the name it
   has there**. Query it - do not assume:

   ```
   fetch logs, from:-2h
   | filter <step matcher>
   | fields content, <candidate field>
   | limit 5
   ```

   For an HTTP step, request and response bodies are usually not on the span, so querying cannot
   show their shape. Ask the user for a sample payload, or apply the rule with a few candidate
   `event.data` paths, look at one captured event (`verification.md`, Step 4), and then narrow it.
   `dt-obs-tracing` covers the span fields you *can* query, such as headers and URL parts.
3. Choose **one normalized name** for the flow (`orderId`) and record, per step, the source field
   that maps to it. Every capture rule you generate must emit it under the normalized name
   (design rule 1).
4. If a step's evidence has no usable key:
   - is there an upstream field that carries it (trace ID, session ID) that can be captured instead?
   - can a different log line in the same step carry it?
   - if neither: that step cannot be a flow step. Tell the user, and offer to keep it as a
     dashboard-only counter rather than silently shipping a step that never correlates.

Session-scoped keys (`dt.rum.session.id`) work for front-end journeys but break as soon as the
process crosses into back-office systems. Say this if the user picks one for a back-end process.

### Is the key per run, or per customer?

A key that is present on every step can still be the **wrong grain**. A Business Flow treats each
correlation value as **one run** of the process. An order ID or claim number is per run. An account
ID, customer ID or user ID usually identifies a *customer*, and customers repeat the process, so
every repetition merges into one long "run".

Measure it before committing. Count how many first-step events each key value has over a short
window. If the key is in the URL path, parse it from `url.path` on the spans:

```
fetch spans, from:-2h
| filter span.kind == "server" and endpoint.name == "<FIRST_STEP_ENDPOINT>"
| parse url.path, "LD '/<segment-before-key>/' INT:key '/'"
| summarize {firstStepEvents = count(), distinctKeys = countDistinct(key)}
| fieldsAdd eventsPerKey = toDouble(firstStepEvents) / distinctKeys
```

If the key is in a log field, count the same thing on the logs. An `eventsPerKey` near 1 means
per-run, which is what a flow wants. Well above 1 (a fixed pool of 100 accounts making 646 deposits
in 2h gives 6.5) means per-customer, and it has consequences the user must hear before choosing:

| Flow metric | With a per-customer key |
|-------------|-------------------------|
| Completion / conversion | Nearly every customer reaches the end eventually, so the rate reads high and says little |
| Cycle time | Spans first-to-last activity in the window, not one run |
| "Stuck" / in-flight | A customer mid-cycle looks the same as a failed run |
| KPI totals with `sum` | Still meaningful: all of a customer's value adds up |

Then offer the user:

1. **Customer-level, analysed as conversion.** Keep the key, set `analysisType: conversion`, and
   frame it as "of the customers who started in the timeframe, how many reached the end". Drop the
   cycle-time, stuck-in-flight and slowest-instance tiles (`dashboard-blueprint.md` Tiles 6, 7, 10);
   they would mislead.
2. **Customer-level, fulfillment anyway.** Works mechanically. Label the affected tiles so nobody
   reads them as per-run.
3. **Pause for a per-run key.** The accurate fix is the application carrying a run or transaction ID
   through every step. That's an application change, outside this skill.

Record the measured `eventsPerKey` and the choice in `design.md`.

### Segmentation fields

For each step, ask what business dimensions stakeholders will want to slice by: region, channel,
product line, customer tier, payment method, store. These become extra captured fields and drive
the dashboard's breakdown tiles.

Keep cardinality sane. A field with thousands of distinct values belongs in a table tile, not a
`by:{}` grouping on a chart. Flag any candidate that is effectively an identifier.

---

## End of Phase 3: the design table

Complete `business-observability/<slug>/design.md` (created at Phase 0.5 with the isolated-mode record) and show the same content in chat. Get an explicit
confirmation before Phase 4.

```markdown
# <Process name> - Business Observability Design

- Slug: `<slug>`
- dtctl context: `<context name>` (pass as `--context` on every command)
- Mode: build-new (isolated) - see `overlap-check.md`
- Deployment: <host group name> / <cluster> -> rule scope `environment | <SCOPE>` (a host-group ID is recorded in
  `applied.ids.json`, never here)
  (other deployments seen and excluded: <list>)
- Reviewed and excluded: <counts per resource type from Phase 0.5>
- Names in use (must not be reused): <providers, event types, flow names, dashboard names>
- Sensitive data observed in existing resources: <none | resource + field names, never values>
- Default-pipeline side effect acknowledged: <n/a (no OpenPipeline steps) | yes, on <date>>
- Owned pipelines extended: <none | pipeline display name, data type, owner confirmed by the user on <date>, backup file>
- Environment: `<tenant url>`
- Event provider: `<provider constant>`
- Correlation field (normalized): `<name>`
- Analysis type: `<conversion|fulfillment|other>` / label `<analysisCustomLabel>`
- KPI: `<kpi>` as "<kpiLabel>" (<kpiUnit>), calculation `<sum|firstEvent|lastEvent>`,
  carried by `<kpiEvent.name>`
- Expected end-to-end duration: `<SLA>`
- Priority: `<priority>`

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source field | Captured fields |
|---|------|----------|-----------|------------|--------------------------|-----------------|
| 1 | Order submitted | no | http.incoming `POST /api/orders` | `acme.orders.submitted` | body `$.orderId` | orderId, totalAmountUSD, channel |
| 1a | Checkout clicked | no | user.events `acme-shop`: click `#checkout` | `acme.orders.checkout-clicked` | event property `order_id` | orderId, cartValue |
| 2 | Payment authorized | no | logs, `paymentservice` | `acme.orders.payment-authorized` | log field `order_id` | orderId, paymentMethod |
| 2e | Payment declined (isError) | no | logs, `paymentservice` | `acme.orders.payment-declined` | log field `order_id` | orderId, declineReason |
| 3 | Shipped | yes | logs, `shippingservice` | `acme.orders.shipped` | log field `orderId` | orderId, carrier, region |

## Review gates

- Sensitive fields: <none | list + user decision>
- Estimated bizevent volume: <N>/hour across all steps (from evidence queries)
- Steps that cannot correlate: <none | list>
- OpenPipeline routing shadowing check: <result>

## Applied

- [ ] Phase 5 capture config
- [ ] Phase 7 Business Flow
- [ ] Phase 8 dashboard
```

Keep the `Applied` checklist current - it is how an interrupted session resumes.
