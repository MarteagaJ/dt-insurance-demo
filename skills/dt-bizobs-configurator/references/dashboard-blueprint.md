# Phase 8: The stakeholder dashboard

Load `dt-app-dashboards` for the dashboard JSON contract, tile types and the deploy workflow, and
`dt-dql-essentials` before adapting any query. This file supplies only the **business-process tile
set** and its DQL.

The audience is the process owner, not an SRE. Every tile must answer a question a business
stakeholder would actually ask. If a tile needs an explanation, cut it.

## Placeholders

Substitute from the Phase 3 design table. Nothing here runs unsubstituted.

| Placeholder | Example |
|-------------|---------|
| `<PROVIDER>` | `acme.orders` |
| `<CORR>` | `orderId` |
| `<ALL_TYPES>` | `"acme.orders.submitted","acme.orders.payment-authorized","acme.orders.shipped"` |
| `<FIRST_TYPE>` / `<LAST_TYPE>` | first / terminal step `event.type` |
| `<KPI>` | `totalAmountUSD` |
| `<KPI_LABEL>` | `Order value` |
| `<STEP_ORDER_EXPR>` | the `if()` chain from Tile 3 |
| `<SLA>` | `duration(30, unit:"m")` |
| `<SEGMENT>` | `region`, `channel`, `productLine` |

**Do not put a timeframe in tile queries.** The dashboard timeframe selector supplies it. You don't
need one for testing either: `dtctl query` runs a query with no `from:` over the last 2 hours, so
validate the **exact** tile text you will deploy. Don't test an edited variant.

## Layout

24-unit grid. Row 1 is the headline; everything below is diagnosis.

```
Row 1 (h=4):  [ Started 6 ] [ Completion rate 6 ] [ KPI total 6 ] [ Errors 6 ]
Row 2 (h=8):  [ Funnel by step 12         ] [ Volume + completions over time 12 ]
Row 3 (h=8):  [ Cycle time p50/p90 8 ] [ Stuck in flight 8 ] [ Failures by reason 8 ]
Row 4 (h=8):  [ Breakdown by <SEGMENT> 12 ] [ Slowest in-flight instances 12 ]
```

Open with a `markdown` tile naming the process, its owner, and what one "instance" means. It is
what makes the dashboard self-describing when it is shared.

---

## Tile 1 - Process instances started

`singleValue`

```
fetch bizevents
| filter event.provider == "<PROVIDER>" and event.type == "<FIRST_TYPE>"
| filter isNotNull(<CORR>)
| summarize started = countDistinctExact(<CORR>)
```

Count **distinct correlation IDs**, never raw records. A retry, a duplicate log line, or an at-least-once
message delivery all inflate `count()` and none of them is a new business instance.

## Tile 2 - Completion rate

`singleValue`, percent, thresholds red/amber/green against the user's stated target.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>)
| summarize {reachedEnd = countIf(event.type == "<LAST_TYPE>") > 0}, by:{<CORR>}
| summarize {started = count(), completed = countIf(reachedEnd == true)}
| fieldsAdd completionRate = if(started > 0, 100.0 * completed / started, else: 0.0)
| fields completionRate
```

Instances started near the right edge of the window have not had time to finish, so a short
timeframe reads low. Say this in the markdown header.

Count only instances whose **first step** is in the timeframe. When the process runs longer than the
timeframe (invoices paid days later), instances that started before the window still show their last
step inside it and would push the rate up. Add `began = countIf(event.type == "<FIRST_TYPE>") > 0` to the
per-instance `summarize` and `| filter began == true` after it. Do the same in Tiles 6, 7, 9 and 10.

## Tile 3 - Funnel by step

`categoricalBarChart` (horizontal), x = `instances`, y = `stepName`.

`summarize by:{event.type}` returns steps in arbitrary order, so derive an explicit ordinal and
sort on it. Number the labels too - the chart's own sort may still reorder them.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>)
| fieldsAdd stepOrder = if(event.type == "<TYPE_1>", 1,
    else: if(event.type == "<TYPE_2>", 2,
    else: if(event.type == "<TYPE_3>", 3, else: 4))),
  stepName = if(event.type == "<TYPE_1>", "1. <Step 1 name>",
    else: if(event.type == "<TYPE_2>", "2. <Step 2 name>",
    else: if(event.type == "<TYPE_3>", "3. <Step 3 name>", else: "4. <Step 4 name>")))
| summarize instances = countDistinctExact(<CORR>), by:{stepOrder, stepName}
| sort stepOrder asc
| fields stepName, instances
```

Exclude `isError` event types from this tile - they belong in Tile 8. Reuse this exact `if()` chain
as `<STEP_ORDER_EXPR>` in Tiles 7 and 10.

## Tile 4 - KPI total

`singleValue`, `<KPI_LABEL>`, unit from the design.

```
fetch bizevents
| filter event.provider == "<PROVIDER>" and event.type == "<KPI_EVENT_TYPE>"
| filter isNotNull(<CORR>) and isNotNull(<KPI>)
| summarize {kpiPerInstance = takeFirst(toDouble(<KPI>))}, by:{<CORR>}
| summarize total = sum(kpiPerInstance)
```

Deduplicate to one value per instance *before* summing. Summing across raw events double-counts
whenever the amount rides on more than one step - the same trap `kpiCalculation` exists to avoid on
the flow itself. If the design chose `sum` because each step contributes a *different* amount, drop
the inner `summarize` and sum directly.

## Tile 5 - Volume and completions over time

`lineChart`, two series.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {"<FIRST_TYPE>", "<LAST_TYPE>"})
| filter isNotNull(<CORR>)
| makeTimeseries {
    started = countDistinctExact(if(event.type == "<FIRST_TYPE>", <CORR>)),
    completed = countDistinctExact(if(event.type == "<LAST_TYPE>", <CORR>))
  }
```

Split the series with `if()` inside the aggregation. `countDistinctExact` does **not** accept a
`filter:` parameter - that form fails with `UNKNOWN_PARAMETER_DEFINED`. The trailing bucket is
usually partial and reads as a dip; that is expected, not a data problem.

## Tile 6 - Cycle time

> **Skip this tile for a per-customer key** (`interview.md`, "Is the key per run, or per customer?").
> It measures account activity spans, not runs, and would mislead.

`singleValue` pair, or `lineChart` for the trend.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>)
| summarize {firstSeen = takeMin(timestamp), lastSeen = takeMax(timestamp),
             reachedEnd = countIf(event.type == "<LAST_TYPE>") > 0}, by:{<CORR>}
| filter reachedEnd == true
| fieldsAdd cycleTime = lastSeen - firstSeen
| summarize {p50 = percentile(cycleTime, 50), p90 = percentile(cycleTime, 90)}
```

`cycleTime` is a `duration`, so the tile formats it as time automatically. Restricting to
`reachedEnd == true` matters: including unfinished instances measures how long they have been
waiting, not how long the process takes.

## Tile 7 - Stuck in flight

> **Skip this tile for a per-customer key** (`interview.md`, "Is the key per run, or per customer?").
> It measures account activity spans, not runs, and would mislead.

`categoricalBarChart` - the tile process owners act on.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>)
| fieldsAdd <STEP_ORDER_EXPR>
| summarize {firstSeen = takeMin(timestamp), furthestStep = takeMax(stepOrder),
             furthestStepName = takeMax(stepName)}, by:{<CORR>}
| filter furthestStep < <LAST_STEP_ORDINAL>
| fieldsAdd age = now() - firstSeen
| filter age > <SLA>
| summarize stuck = count(), by:{furthestStepName}
| sort stuck desc
```

Use `takeMax(stepOrder)` for "how far did it get", not `takeLast(event.type)` - `takeLast` depends
on input order, which is not guaranteed to be chronological. Because the labels are numbered,
`takeMax(stepName)` picks the matching name.

## Tile 8 - Failures by reason

`categoricalBarChart` or `table`. Requires a captured reason field (`declineReason`,
`failureCode`) - if the design has none, say so and offer to add it to the capture rule rather than
shipping an empty tile.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ERROR_TYPES>})
| summarize failures = countDistinctExact(<CORR>), by:{event.type, <REASON_FIELD>}
| sort failures desc
| limit 20
```

## Tile 9 - Business breakdown

`table` or `categoricalBarChart`, one per segmentation dimension the user named.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>) and isNotNull(<SEGMENT>)
| summarize {segment = takeFirst(<SEGMENT>),
             reachedEnd = countIf(event.type == "<LAST_TYPE>") > 0,
             kpiPerInstance = takeFirst(toDouble(<KPI>))}, by:{<CORR>}
| summarize {instances = count(), completed = countIf(reachedEnd == true),
             kpiTotal = sum(kpiPerInstance)}, by:{segment}
| fieldsAdd completionRate = if(instances > 0, 100.0 * completed / instances, else: 0.0)
| sort kpiTotal desc
| limit 25
```

Take the KPI from the event type that carries it, `takeFirst(toDouble(if(event.type == "<KPI_EVENT_TYPE>",
<KPI>)))`, when the same field also appears on an earlier step (a quoted premium before the bound premium);
otherwise the segment total counts instances that never completed.

`takeFirst(<SEGMENT>)` inside the per-instance rollup is deliberate: it pins the segment to the
instance so an instance is counted once, even if the field appears on several steps.

## Tile 10 - Slowest in-flight instances

> **Skip this tile for a per-customer key** (`interview.md`, "Is the key per run, or per customer?").
> It measures account activity spans, not runs, and would mislead.

`table`. The operational drill-down: which specific instances to chase.

```
fetch bizevents
| filter event.provider == "<PROVIDER>"
| filter in(event.type, {<ALL_TYPES>})
| filter isNotNull(<CORR>)
| fieldsAdd <STEP_ORDER_EXPR>
| summarize {firstSeen = takeMin(timestamp), lastSeen = takeMax(timestamp),
             furthestStep = takeMax(stepOrder), furthestStepName = takeMax(stepName),
             kpiValue = takeFirst(toDouble(<KPI>))}, by:{<CORR>}
| filter furthestStep < <LAST_STEP_ORDINAL>
| fieldsAdd age = now() - firstSeen
| sort age desc
| limit 50
| fields <CORR>, furthestStepName, firstSeen, lastSeen, age, kpiValue
```

---

## Composite key across deployments

Use this when capture is environment-scoped across several deployments and correlation keys collide
(`capture-http.md`, "Environment scope across deployments: key collisions"). Start **every** tile
with this prefix, then use `account` wherever the tiles above use `<CORR>`:

```
fetch bizevents
| filter event.provider == "<PROVIDER>" and isNotNull(<CORR>)
| fieldsAdd deployment = coalesce(k8s.cluster.name, "unlabelled")
| filter in(deployment, array($Deployment))
| fieldsAdd account = concat(deployment, ":", toString(<CORR>))
```

`coalesce(..., "unlabelled")` keeps events from deployments that report no cluster name, and puts
them in their own picker bucket instead of silently dropping them. The Deployment variable:

```json
{ "version": 2, "key": "Deployment", "type": "query", "visible": true, "editable": true,
  "input": "fetch bizevents, from:-2h | filter event.provider == \"<PROVIDER>\" | fieldsAdd deployment = coalesce(k8s.cluster.name, \"unlabelled\") | dedup deployment | fields deployment | sort deployment asc",
  "multiple": true, "defaultValue": ["<user's deployment>"] }
```

A multi-select default is an **array of values**. `["tony-demo-cluster"]` preselects one value;
`["3420b2ac-f1cf-4b24-b62d-61ba1ba8ed05*"]` selects all. Add a "By deployment" table tile too. Say
in the header markdown tile that one account means deployment + key.

To validate a tile that uses `$Deployment`, substitute a real value first
(`array("tony-demo-cluster")`), as `dt-app-dashboards` requires.

## Variables

Add a `query` variable per segmentation dimension so stakeholders can slice without editing DQL.
See `dt-app-dashboards` `references/variables.md` for the contract.

```json
{ "version": 2, "key": "Segment", "type": "query", "visible": true, "editable": true,
  "input": "fetch bizevents, from:-2h | filter event.provider == \"<PROVIDER>\" | filter isNotNull(<SEGMENT>) | summarize count(), by:{<SEGMENT>} | fields <SEGMENT>",
  "multiple": true }
```

Then in tiles: `| filter in(<SEGMENT>, array($Segment))`.

The variable query runs on **every dashboard load**, so keep its window short. `from:-2h` is enough
to populate a picker for a bounded-cardinality field; a 24-hour scan of bizevents per load is real
cost for no benefit.

Only add a variable for a dimension with bounded cardinality. An identifier-like field makes the
picker unusable and the query expensive.

## Cost

Every tile scans `bizevents` over the dashboard timeframe. Keep cost down by:

- filtering on `event.provider` **first**, in every tile, always
- keeping `in(event.type, {...})` to this process's types rather than scanning all bizevents
- listing the process's bucket in the flow's `bizeventBuckets` and, if one exists, filtering tiles
  on it too
- projecting with `fields` before the tile renders

See `dt-dql-essentials` for the full cost-reduction checklist, and `dt-platform-costs` if the user
wants to measure what the dashboard actually consumes once live.

## Deploying

Follow the mandatory order in `dt-app-dashboards` `references/create-update.md`. In outline:

1. Validate **every** tile query through dtctl, never through another tool. Save each substituted
   query as `business-observability/<slug>/queries/tile-<n>-<name>.dql`, then:

   ```bash
   dtctl verify query -f business-observability/<slug>/queries/tile-<n>-<name>.dql --context <ctx> --fail-on-warn
   dtctl query        -f business-observability/<slug>/queries/tile-<n>-<name>.dql --context <ctx> --agent -o json \
     --metadata=scannedBytes,scannedRecords,executionTimeMilliseconds
   ```

   `verify` must exit `0`. The `query` run proves the tile returns the shape its visualization
   expects (see `dt-app-dashboards` `references/tiles.md`), and its `scannedBytes` is the per-render
   cost to check against the "Cost" section below. Drop or fix any tile whose query fails. Never
   deploy a broken tile. An empty result is acceptable only for a step Phase 6 already reported as
   having no data yet.
2. Assemble `business-observability/<slug>/dashboard.json` from
   `assets/dashboard.template.json`, keeping `tiles` and `layouts` keys in sync.
3. Deploy from a **scratch copy**, never from the artifact file itself:

   ```bash
   cp business-observability/<slug>/dashboard.json <scratchpad>/dashboard.deploy.json
   dtctl apply -f <scratchpad>/dashboard.deploy.json --context <ctx> --agent
   ```

   The `dt-app-dashboards` skill documents that a successful `dtctl apply` deletes the local
   dashboard file. That was not observed with dtctl 0.34, but if it happens to the artifact, the
   session's record of the dashboard is gone. The copy makes the behavior irrelevant. Add
   `--share-environment read` only if the user asks for it; the dashboard is private by default.
   Better still, deploy from stdin, which never touches the file and also fills in the recorded ID on a
   re-apply: `python3 scripts/artifact_ids.py stamp <dashboard.json> | dtctl apply -f - --context <ctx> --agent`.
   Record `result.id` with `artifact_ids.py record` (never in `dashboard.json`), and confirm a re-apply
   dry-run reports `updated` (`apply-and-rollback.md`, "Record the object ID, outside the committed file").
4. Report the URL, and state which tiles were empty at deploy time and why.
