# Phase 6: Verification

Verification is **non-blocking**: report what is and is not flowing, then continue to Phases 7
and 8 regardless. An empty step in a flow is recoverable; an abandoned session is not.

Its real job is to catch the errors that silently poison everything downstream:

- an `event.type` that differs from the design by one character
- a correlation field that is present on four steps out of five
- a matcher that fires on 50x the expected volume

Run every query below through dtctl, against the context pinned in `design.md`: save it to
`business-observability/<slug>/queries/verify-*.dql`, `dtctl verify query -f`, then
`dtctl query -f --agent -o json`. See `dql-with-dtctl.md`.

## Timing

Capture config does not take effect instantly.

| Mechanism | Typical delay |
|-----------|---------------|
| OpenPipeline (logs, spans) | under a minute for newly ingested records |
| OneAgent HTTP capture | a few minutes - the rule has to reach every OneAgent |

Neither applies retroactively: only traffic **after** the rule went live produces events. If the
process runs infrequently, verification will legitimately find nothing. Say so, and tell the user
which query to re-run later - do not present it as a failure.

Wait for first data with a bounded `dtctl wait query`, rather than re-running queries by hand or
polling in a loop:

```bash
# queries/verify-any-event.dql:
#   fetch bizevents, from:-15m
#   | filter event.provider == "<PROVIDER>"
#   | limit 1
dtctl verify query -f business-observability/<slug>/queries/verify-any-event.dql --context <ctx>
dtctl wait query   -f business-observability/<slug>/queries/verify-any-event.dql --context <ctx> \
  --for=any --timeout 5m
```

Exit `0` means events are flowing, so continue to Step 1. Exit `1` (`Timeout reached`) means nothing
arrived within 5 minutes. Record it, run Steps 1-5 anyway to see what *did* arrive, and continue.
Five minutes covers OneAgent rule propagation. Do not extend the timeout repeatedly to wait out a
process that simply has not run.

## Step 1 - Did anything arrive under this provider?

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>"
| summarize {events = count(), instances = countDistinctExact(<CORR>)}, by:{event.type}
| sort events desc
```

Compare against the design table. Any designed `event.type` missing from this result is the
headline finding.

## Step 2 - Is the correlation field present on every step?

The single most important check. A step whose events lack the correlation field is invisible to the
flow even though the events exist.

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| summarize {events = count(),
             withCorr = countIf(isNotNull(<CORR>)),
             instances = countDistinctExact(<CORR>)}, by:{event.type}
| fieldsAdd corrCoverage = if(events > 0, 100.0 * withCorr / events, else: 0.0)
| sort event.type asc
```

`corrCoverage` must be at or near 100 for every step. Anything below that means the extraction path
is wrong for the records that missed - usually a `sourceFieldName` that only exists on some records
(add a `defaultValue`, or widen the parse), or a JSONPath that only matches some response shapes.

## Step 3 - Do instances actually span the steps?

Events arriving per step is not the same as one instance reaching several steps. This is the check
that predicts whether the funnel will render.

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>)
| summarize {stepsReached = countDistinctExact(event.type)}, by:{<CORR>}
| summarize instances = count(), by:{stepsReached}
| sort stepsReached asc
```

Healthy: a distribution with mass at the higher step counts. If **every** instance reached exactly
one step, the correlation values do not match across systems - same field name, different value
format. Check for prefixes, padding, casing, or `ORD-1234` vs `1234`.

## Step 3b - Are the steps in order in time?

The Business Flow measures each transition as the next step's timestamp minus the previous one. If a step's record is
written after a later step's (a span's end time, a log line written after the downstream call it reports), the flow
shows negative or near-zero durations. Check every adjacent pair of steps:

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>"
| summarize {t1 = takeMin(if(event.type == "<STEP_1_TYPE>", timestamp)), t2 = takeMin(if(event.type == "<STEP_2_TYPE>", timestamp))}, by:{<CORR>}
| filter isNotNull(t1) and isNotNull(t2)
| fieldsAdd gapMs = toLong(t2 - t1) / 1000000.0
| summarize {instances = count(), outOfOrder = countIf(gapMs < 0), p50GapMs = percentile(gapMs, 50)}
```

Healthy: `outOfOrder` is 0 and the median gap is plausible for the business process. If every gap is a few
milliseconds, the process runs inside one request and the flow's durations won't mean anything to a business
audience; say so to the user, and offer a realistic lifecycle (scheduled or human steps) if the demo needs one.

## Step 4 - Eyeball one real event per step

Worth the tokens once per step. It is how you catch a field that captured the literal JSONPath, an
amount that arrived as a string, or a field you never intended to capture.

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>" and event.type == "<TYPE>"
| sort timestamp desc
| limit 1
```

Check: correlation value looks right; the KPI field is numeric-parseable; segmentation fields are
populated; **no sensitive field slipped in** (design rule 6). If one did, disable the rule
immediately, tell the user, and fix the capture config before continuing.

## Step 5 - Volume sanity

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>"
| summarize events = count(), by:{event.type}
| fieldsAdd perHour = events * 2
| sort perHour desc
```

Compare `perHour` against the estimate from the Phase 3 evidence queries. An order of magnitude
over estimate means a matcher is too broad - that is a cost issue, so raise it immediately and
offer to narrow or disable the rule. Do not let it ride until Phase 9.

## The verification matrix

Report this table, and copy it into `design.md`:

| Step | event.type | Events/30m | Corr coverage | Verdict |
|------|-----------|-----------:|--------------:|---------|
| Order submitted | `acme.orders.submitted` | 412 | 100% | OK |
| Payment authorized | `acme.orders.payment-authorized` | 388 | 100% | OK |
| Payment declined | `acme.orders.payment-declined` | 12 | 100% | OK |
| Shipped | `acme.orders.shipped` | 0 | - | **No data** - no shipments in window; re-check after next batch run |

State explicitly which steps will render empty in the flow and dashboard, and why. Then continue.

## Troubleshooting

| Symptom | Likely cause | Check |
|---------|-------------|-------|
| No events at all, OpenPipeline | No routing entry, or an earlier entry claims the records first | `capture-openpipeline.md`, "Routing - handle with care" |
| No events at all, OpenPipeline | Matcher never matches | Save `fetch logs, from:-30m \| filter <matcher> \| limit 5` as a `.dql` file, then `dtctl verify query -f` and `dtctl query -f` it |
| Any query fails with exit `2` / `3` | Expired token, missing scope, or network | Not a data problem. `dtctl auth login --context <ctx>`, then retry |
| No events at all, HTTP, though the endpoint has traffic | **Shadowed**: an earlier enabled rule (often an `EXISTS` catch-all) matches first | Re-run the rule-order check in `capture-http.md` and show the user the rule's position vs the shadowing rules |
| No events at all, HTTP | Rule `enabled: false`, or wrong scope | Re-read the object; confirm the host group |
| No events at all, HTTP | No traffic since the rule went live | Confirm the endpoint has current traffic |
| No events at all, HTTP | Trigger too narrow (all triggers AND) | Remove triggers one at a time |
| Events arrive, correlation field null | Wrong `sourceFieldName` / JSONPath | Step 4; inspect the real record shape |
| Events arrive with `requestPath` but the key is null | The key is in the URL path, and the bizevents parse pipeline isn't routed, or its pattern doesn't match | `capture-http.md`, "Keys that only appear in the URL path"; test the pattern against the real `requestPath` values |
| Events arrive, correlation field null, HTTP body | Content type not covered by a capturing variant | `dtctl get settings --schema builtin:bizevents.http.capturing-variants` |
| Correlation populated but instances never span steps | Value format differs per system | Step 3; compare raw values side by side |
| Way too many events | Matcher or trigger too broad | Step 5; tighten, then re-verify |
| Events have dozens of unexpected fields | `fieldExtraction` is `exclude` / `includeAll` | Switch to `include` (design rule 4) |
| Flow renders but every step is empty | `event.type` or `provider` in the flow does not match the capture config exactly | Diff the flow's step events against Step 1 output |
| KPI totals look doubled | Amount carried on multiple steps and summed per event | Per-instance rollup first (`dashboard-blueprint.md` Tile 4); or `kpiCalculation: firstEvent`/`lastEvent` |

When a rule needs to be turned off fast, disable rather than delete - it preserves the design and
the object ID:

```bash
dtctl get settings <objectId> -o json --plain > /tmp/rule.json
# set value.enabled = false
dtctl apply -f /tmp/rule.json
```
