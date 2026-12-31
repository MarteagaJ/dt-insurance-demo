# Capture: business events from logs, spans and user events (OpenPipeline)

Use when a step is visible in application logs, in span attributes that an HTTP capture rule cannot
reach, or in RUM user events from the browser. The mechanism is identical for all three sources - only
the schema family, the record fields and the routing situation differ.

| | Logs | Spans | User events (RUM) |
|---|---|---|---|
| Pipeline schema | `builtin:openpipeline.logs.pipelines` | `builtin:openpipeline.spans.pipelines` | `builtin:openpipeline.user.events.pipelines` |
| Routing schema | `builtin:openpipeline.logs.routing` | `builtin:openpipeline.spans.routing` | `builtin:openpipeline.user.events.routing` |
| `op_route_append.py --data-type` | `logs` | `spans` | `user.events` |
| Scope | `environment` | `environment` | `environment` |
| Typical matcher fields | `k8s.namespace.name`, `k8s.container.name`, `content`, parsed fields | `service.name`, `span.name`, `span.kind`, span attributes | `frontend.name`, `characteristics.classifier`, `page.url.path`, `interaction.name`, `event_properties.*` |

Token scopes: `settings:objects:read` / `settings:objects:write`.

## How it fits together

```
ingested record
  → routing (ONE ordered object, first matching entry wins)
      → pipeline (customId + stages)
          → dataExtraction.processors[]  ← the bizevent processor lives here
```

Two writes are required, in this order:

1. **Create or update the pipeline** holding the `bizevent` processors. Capture its `objectId`.
2. **Append a routing entry** that points at that `objectId` so the records actually reach it.

Skipping step 2 is the most common failure: the pipeline exists, the processor is correct, and no
bizevents appear because nothing routes into it.

Prefer **one pipeline per business process** holding one `bizevent` processor per step. It keeps
the routing table small and makes the whole process removable in one delete.

## The `bizevent` processor

**Event time is the source record's time.** A business event extracted from a log line gets the line's timestamp
(millisecond precision); one extracted from a span gets the span's **end** time, not its start. Business Flow durations
subtract step times, so a step must come from a record written when that step happened. Capturing "order submitted"
from a span that wraps the whole processing puts it after every later step logged inside that span, and the flow shows
negative durations. Take a start step from a log line written on arrival (or an HTTP capture rule) instead, and check
that the application writes each step's record in business order (a decision logged after the payout it triggers is
out of order too). Verification Step 3b checks this.

Verified shape, from a working pipeline:

```json
{
  "type": "bizevent",
  "id": "processor_acme_orders_payment_authorized",
  "description": "acme.orders.payment-authorized",
  "enabled": true,
  "matcher": "matchesValue(k8s.container.name, \"paymentservice\") and matchesPhrase(content, \"authorization approved\")",
  "bizevent": {
    "eventProvider": { "type": "constant", "constant": "acme.orders" },
    "eventType":     { "type": "constant", "constant": "acme.orders.payment-authorized" },
    "fieldExtraction": {
      "type": "include",
      "include": [
        { "extractionType": "field", "sourceFieldName": "order_id",       "destinationFieldName": "orderId" },
        { "extractionType": "field", "sourceFieldName": "payment_method", "destinationFieldName": "paymentMethod" },
        { "extractionType": "constant", "constantFieldName": "processStep", "constantValue": "payment-authorized" }
      ]
    }
  }
}
```

### `eventProvider` / `eventType` assignment

`type` is one of `constant`, `field`, `multiValueConstant`.

```json
{ "type": "constant", "constant": "acme.orders" }
{ "type": "field", "field": { "sourceFieldName": "order.state", "defaultValue": "unknown" } }
```

Use `constant` for both in a business process design - the whole point of design rules 2 and 3 is
that provider and type are stable, predictable strings. `field` is for generic pipelines that
derive the type from the record, and it makes the Business Flow step list unpredictable.

### `fieldExtraction`

`type` is one of:

| Value | Behaviour |
|-------|-----------|
| `include` | Only the listed fields are copied. **Use this.** |
| `exclude` | Every field of the source record except those listed is copied |
| `includeAll` | Every field of the source record is copied |

`exclude` and `includeAll` are how a log-derived bizevent quietly acquires 40 Kubernetes and
process fields: unbounded cardinality, real cost, and PII you never chose to capture. They are
sometimes the pragmatic choice on an exploratory first pass - if you use one, say so, and narrow
to `include` before the design is signed off (design rule 4).

`include[]` entries, from the `FieldExtractionEntry` contract:

| `extractionType` | Required properties |
|------------------|---------------------|
| `field` | `sourceFieldName`, `destinationFieldName`, optional `defaultValue` |
| `constant` | `constantFieldName`, `constantValue` |

`destinationFieldName` is the normalization lever for design rule 1: map each system's own key name
onto the one flow-wide correlation field name.

An optional `strategy` (`equals` / `startsWith`) controls how `sourceFieldName` is matched. Leave
it unset for exact matching.

**Also include the topology fields**, same name in and out. A Business Flow set as a Smartscape entity links to
hosts and processes through its events' topology context; `include` drops it, so an entity flow built only from
log- or span-extracted events gets no edges (observed 2026-12-31: the `BIZ_FLOW` entity existed with no edges, while
events from a OneAgent HTTP capture rule carry the context automatically). OneAgent log records carry these; check the
source record with `fieldsKeep "dt.*", "host.*", "k8s.*"` and copy what is there:
`dt.entity.host`, `dt.entity.host_group`, `dt.entity.kubernetes_cluster`, `dt.entity.process_group`,
`dt.entity.process_group_instance`, `dt.entity.service`, `dt.host_group.id`, `dt.smartscape.host`,
`dt.smartscape.process`, `dt.smartscape.container`, `dt.smartscape.service`, `dt.smartscape_source.id`,
`dt.smartscape_source.type`, `host.name`, `k8s.cluster.name`, `k8s.namespace.name`, `k8s.pod.name`. These are bounded
(one value per process) and carry no personal data, so they don't break the `include` discipline above.

**And the trace fields**, so each business event opens the exact trace of its step. Events from a OneAgent HTTP capture
rule carry `trace_id`, `span_id`, `trace.id`, `span.id`, `trace_sampled` and `traceparent`; log- and span-extracted
events carry none of them unless you copy them. OneAgent log records have top-level `trace_id`, `span_id` and (for
some technologies) `trace_sampled`; copy `trace_id` and `span_id` to both their own names and the dotted
`trace.id` / `span.id`, plus `trace_sampled`. The span is the one that wrote the line: the request's server span for a
step logged during a request, the background job's span for one logged from a scheduled task. To check, join the
events' `span_id` to `fetch spans` on `toString(span.id)` (span and trace IDs are UIDs there, so compare as strings).

### The `matcher`

A DQL matcher expression evaluated per record, not a full query - no `fetch`, no pipe stages.
Verified patterns:

```
matchesValue(k8s.container.name, "paymentservice")
matchesPhrase(content, "authorization approved")
isNotNull(order_id)
matchesValue(k8s.namespace.name, "acme-shop") and isNull(future.timestamp)
```

Always test the matcher as a `filter` first (see `interview.md`, "verify its selectivity"). A
matcher that is too broad is a cost incident; one that is too narrow is an empty funnel.

If the business key needs parsing out of unstructured `content`, add a `dql` processor in the
**`processing`** stage *before* the extraction stage, so the field exists by the time the
`bizevent` processor runs:

```json
{
  "type": "dql",
  "id": "processor_parse_order_id",
  "description": "Extract order id from checkout log line",
  "enabled": true,
  "matcher": "matchesPhrase(content, \"sending order with id\")",
  "dql": { "script": "parse content, \"LD 'sending order with id ' LD:order_id\"" }
}
```

### Parsing JSON log content

Services that log JSON put the whole object in `content`; the business fields are not record
attributes until something parses them. Add one `processing` stage `dql` processor per step (or one for
the whole pipeline) that parses the JSON and copies the fields the `bizevent` processor needs onto the
record under flat names:

```json
{
  "type": "dql",
  "id": "processor_<slug>_parse_json",
  "description": "Parse JSON log content for business fields",
  "enabled": true,
  "matcher": "matchesValue(content, \"{*\")",
  "dql": { "script": "parse content, \"JSON:j\"\n| fieldsAdd claim.id = j[\"claim.id\"], claim.status = j[\"claim.status\"], claim.amount = toDouble(j[\"claim.amount\"])\n| fieldsRemove j" }
}
```

Keep the field list explicit (design rule 4) and remove the parsed object afterwards. Convert numeric
KPI fields with `toDouble()` so the dashboard can sum them, and identifiers with `toString()`. Validate the
whole pipeline before the first apply (`apply-and-rollback.md`, "Applying", step 1): matchers and processor
DQL are only checked server-side.

Matchers are a restricted DQL subset. `startsWith()` is not enabled in a matcher (the validation reports
"The function `startsWith()` isn't enabled"); use `matchesValue(content, "{*")` for a prefix test.
`matchesPhrase`, `matchesValue`, `==`, `in()`, `isNotNull()` and `and`/`or` work.

Validation does not run the DQL. Before applying, run each `processing` script and each `bizevent`
matcher as a query over recent records (`fetch logs | filter <route matcher> | filter <processor matcher>
| <script> | filter <bizevent matcher> | summarize count(), countDistinct(<key>)`), and expect one record per
business key for every step that has traffic. That catches a pattern that never matches, and a "missing"
field that is really an empty string (filter it with `<field> != ""`).

When the message text itself carries the key (a plain-text log line), parse it straight from `content`
with a per-step processor whose matcher pins the phrase, instead of parsing JSON:
`parse content, "LD 'rated request ' LONG:quote.request_id ' (' LD:quote.product ') at ' DOUBLE:quote.monthly_premium"`.
Use one processor per message shape: a `parse` whose pattern does not match sets its fields to null,
so two parses of the same field in one script overwrite each other.

Then the `bizevent` matcher can use the parsed fields (`claim.status == "approved"`) rather than a
phrase in `content`, which is both tighter and cheaper.

## User events

Everything above applies; these points are specific to RUM user events.

- **Records.** One record per page view, navigation, interaction (`characteristics.classifier`:
  `user_interaction`, `user_action`, `navigation`, `request`, `view_summary`, ...). Pick the one event that
  marks the step, usually an interaction on a specific element or a navigation to a confirmation page, and
  match it narrowly: `frontend.name == "<frontend>" and characteristics.classifier == "user_interaction"
  and interaction.name == "<button text>"` or `page.url.path == "/quotes/accepted"`.
- **The business key comes from the page.** RUM captures what the page renders as **event properties**:
  configure `builtin:rum.web.capture-properties` on the frontend (CSS selector, then attribute or text
  accessor; the property arrives as `event_properties.<name>`). If the key is only in the URL, parse it from
  `page.url.path` in a `processing` stage `dql` processor. Event-property capture is RUM configuration on the
  frontend, created by this skill like any other capture config; record its scope in `applied.ids.json`,
  not in a committed file (the scope is a frontend ID).
- **Routing is usually already taken.** Frontends often have a route that sends all their user events to
  one pipeline (for user identification, tagging or masking). The first matching route wins, so an appended
  route behind it never receives anything. If the user owns that pipeline, extend it
  (`overlap-check.md`, "Owned pipelines"); otherwise report the shadowing and capture the step from a
  backend source instead (`capture-methods.md`).
- **Volume.** A frontend emits many events per page; a matcher on `frontend.name` alone would create a
  business event for every click. Always pin the classifier and the element or page.
- **Identity.** `user.identifier` is only set for signed-in users. Do not use it as the correlation field
  unless the flow is per user; carry it as a segmentation field instead (it is personal data, so design
  rule 6 applies: get an explicit decision before capturing it).

## Pipeline object shape

A pipeline value has `customId`, `displayName`, `metadataList`, and one object per stage, each
holding a `processors` array. Stages present on logs, spans and user-events pipelines:

`processing`, `dataExtraction`, `metricExtraction`, `davis`, `storage`, `costAllocation`,
`productAllocation`, `securityContext`, `smartscapeNodeExtraction`, `smartscapeEdgeExtraction`

Send every stage you are not using as `{"processors": []}`. `customId` must be unique and stable -
use `pipeline_<slug>_bizevents`.

Optionally add a `storage` bucket assignment so this process's records land in a bucket with
retention chosen for business reporting rather than the log default:

```json
"storage": { "processors": [
  { "type": "bucketAssignment", "id": "bucket_<slug>", "description": "…",
    "enabled": true, "matcher": "true",
    "bucketAssignment": { "bucketName": "<existing_bucket>" } }
] }
```

Only reference a bucket that already exists.

## Routing - handle with care

The routing configuration is a **single settings object** whose `value.routingEntries` is an
ordered array of every route for that data type. Entry shape:

```json
{
  "description": "Route acme order logs to the bizevent pipeline",
  "enabled": true,
  "matcher": "matchesValue(k8s.namespace.name, \"acme-orders\") and (matchesPhrase(content, \"order submitted\") or matchesPhrase(content, \"payment authorized\"))",
  "pipelineId": "<objectId of the pipeline settings object>",
  "pipelineType": "custom"
}
```

`pipelineId` is the full base64 `objectId` returned when the pipeline was applied - not `customId`.

**First match wins.** Before appending, read the existing entries and check that none of them
already matches your records. If an earlier entry claims them, your pipeline will never receive
them. This skill runs in isolated mode (`overlap-check.md`), so it will not add a processor to the
pipeline that claims them, narrow someone else's matcher, or insert your entry ahead of theirs.
Each of those changes existing behavior. Report the shadowing to the user and offer the two
isolated-mode alternatives: capture that step with an HTTP rule instead, or drop the step.

**Your route takes records away from the default pipeline.** A record goes to exactly one
pipeline. Records that matched no route previously fell through to the default pipeline. Once your
entry claims them, they go only to your pipeline and skip the default processing. So the matcher
must claim only the log lines that represent business steps, for example
`matchesValue(k8s.container.name, "paymentservice") and matchesPhrase(content, "authorization approved")`,
and never a whole namespace or container. Tell the user about this side effect before Phase 5.

```bash
dtctl get settings --schema builtin:openpipeline.logs.routing -o json --plain \
  --jq '.[0].value.routingEntries[] | {description, matcher, enabled}'
```

Because the whole table lives in one object, a naive `apply` replaces every route in the
environment. **Always use `scripts/op_route_append.py`** (or `op-route-append.ps1` on a
PowerShell-only machine), which reads the current object, appends one entry, and writes it back with a
pre-write backup:

```bash
python3 scripts/op_route_append.py --data-type logs \
  --description "Route acme order logs to the bizevent pipeline" \
  --matcher 'matchesValue(k8s.namespace.name, "acme-orders") and (matchesPhrase(content, "order submitted") or matchesPhrase(content, "payment authorized"))' \
  --pipeline-id '<objectId>' \
  --backup-dir business-observability/<slug>/backup \
  --context <ctx> \
  --dry-run
```

`--pipeline-file business-observability/<slug>/capture/pipeline-logs.json` instead of `--pipeline-id`
takes the ID from `applied.ids.json`. Drop `--dry-run` to write. PowerShell equivalent:

```powershell
./scripts/op-route-append.ps1 -DataType logs `
  -Description "Route acme order logs to the bizevent pipeline" `
  -Matcher 'matchesValue(k8s.namespace.name, "acme-orders") and (matchesPhrase(content, "order submitted") or matchesPhrase(content, "payment authorized"))' `
  -PipelineId '<objectId>' `
  -BackupDir business-observability/<slug>/backup `
  -Context <ctx> `
  -WhatIf
```

Drop `-WhatIf` to write. The backup either script leaves behind is the rollback path in
`apply-and-rollback.md`.

## Extending an owned pipeline

When the step's records already route to a pipeline the user has confirmed they own
(`overlap-check.md`, "Owned pipelines"), there is no new pipeline and no routing entry. Put this
session's processors in a file - an object mapping stage name to a list of processors - and add them with:

```bash
python3 scripts/op_pipeline_extend.py \
  --pipeline-custom-id <customId of the owned pipeline> \
  --data-type user.events \
  --processors-file business-observability/<slug>/capture/pipeline-extension-user-events.json \
  --id-prefix processor_<slug>_ \
  --backup-dir business-observability/<slug>/backup \
  --context <ctx> --dry-run
```

It backs up the pipeline, adds each processor (or replaces one with the same `id` that this skill
added earlier), and refuses to change or remove any other processor. Every processor `id` this skill
adds starts with `processor_<slug>_`, which is how the script and a later rollback tell them apart.
`dql` processors go in `processing`, `bizevent` processors in `dataExtraction`. If whoever owns the
pipeline also manages it from code or a script, make sure that tool preserves processors it did not
create, or the next run removes the business events.

## Generating and applying

Write to the artifact folder:

- `business-observability/<slug>/capture/pipeline-logs.json` (from
  `assets/openpipeline-pipeline.template.json`, one `bizevent` processor per log-evidenced step)
- `business-observability/<slug>/capture/pipeline-spans.json` if any step is span-evidenced
- `business-observability/<slug>/capture/pipeline-user-events.json` for user-event steps routed to a new
  pipeline, or `pipeline-extension-user-events.json` for processors added to an owned pipeline
- `business-observability/<slug>/capture/routing-entry-<data-type>.json` (record of what was appended,
  with `pipelineId` as `<objectId of capture/pipeline-<data-type>.json>`, never the real ID)

Then follow `apply-and-rollback.md`.
