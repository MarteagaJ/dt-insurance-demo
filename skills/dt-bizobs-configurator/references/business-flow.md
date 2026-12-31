# Phase 7: The Business Flow

| | |
|---|---|
| Schema | `app:dynatrace.biz.flow:biz-flow-settings` |
| Schema version | `0.10` |
| Scope | `environment` only |
| Multi-object | yes - one object per flow |
| Token scopes | `settings:objects:read` / `settings:objects:write` |

Build this **after** the capture config is applied and Phase 6 has reported, so the step list is
based on event types you have seen (or knowingly not seen) rather than on intent alone.

## Payload contract

Required (`nullable: false`) - omitting any of these fails the write:

`analysisCustomLabel`, `analysisType`, `bizeventBuckets`, `connections`,
`isDefaultQueryLimitIgnored`, `isSmartscapeTopologyEnabled`, `kpiLabel`, `steps`

Optional but effectively expected: `name`, `description`, `correlationID`, `kpi`, `kpiEvent`,
`kpiUnit`, `kpiCalculation`, `analysisUnit`, `priority`, `monitoringTimeframeInHours`,
`monitoringFrequencyInHours`, `smartscapeEntityId`, `anomalyDetectorIDs`, `version`

```json
{
  "schemaId": "app:dynatrace.biz.flow:biz-flow-settings",
  "scope": "environment",
  "value": {
    "name": "Order Fulfillment",
    "description": "Order submission through to carrier handoff.",
    "analysisType": "fulfillment",
    "analysisCustomLabel": "Fulfilled orders",
    "analysisUnit": "orders",
    "correlationID": "orderId",
    "kpi": "totalAmountUSD",
    "kpiLabel": "Order value",
    "kpiUnit": "USD",
    "kpiCalculation": "sum",
    "kpiEvent": { "name": "acme.orders.submitted", "provider": "acme.orders" },
    "priority": "high",
    "bizeventBuckets": [],
    "isSmartscapeTopologyEnabled": false,
    "isDefaultQueryLimitIgnored": false,
    "steps": [
      {
        "id": "b020ca4c-b4e5-4603-8d1f-dd04113f4a4a",
        "name": "Order submitted",
        "isRoot": true,
        "events": [
          {
            "id": "provider:acme.orders-event:acme.orders.submitted",
            "name": "acme.orders.submitted",
            "provider": "acme.orders",
            "isError": false,
            "isDisabled": false
          }
        ]
      },
      {
        "id": "38522ef7-e0dd-4926-8c83-ee8992ce0f68",
        "name": "Payment",
        "events": [
          { "id": "provider:acme.orders-event:acme.orders.payment-authorized",
            "name": "acme.orders.payment-authorized", "provider": "acme.orders",
            "isError": false, "isDisabled": false },
          { "id": "provider:acme.orders-event:acme.orders.payment-declined",
            "name": "acme.orders.payment-declined", "provider": "acme.orders",
            "isError": true, "isDisabled": false }
        ]
      }
    ],
    "connections": [
      {
        "id": "b020ca4c-b4e5-4603-8d1f-dd04113f4a4a__38522ef7-e0dd-4926-8c83-ee8992ce0f68",
        "source": "b020ca4c-b4e5-4603-8d1f-dd04113f4a4a",
        "target": "38522ef7-e0dd-4926-8c83-ee8992ce0f68"
      }
    ]
  }
}
```

## ID conventions - follow these exactly

The Business Flow app relies on these formats. Getting them wrong produces a flow that saves
cleanly and then renders wrong.

| ID | Format | Notes |
|----|--------|-------|
| `steps[].id` | a fresh UUIDv4 | Generate one per step. Never reuse across flows. |
| `steps[].events[].id` | `provider:<provider>-event:<event.type>` | Literal prefixes `provider:` and `-event:`. Must match the sibling `provider` and `name`. |
| `connections[].id` | `<sourceStepId>__<targetStepId>` | Double underscore. Must equal the entry's own `source` and `target`. |

`steps[].events[].name` is the bizevent `event.type`; `steps[].events[].provider` is the bizevent
`event.provider`. They must match the capture config character for character - the flow resolves
steps by exact string match, so a typo shows as a permanently empty step.

## Modelling rules

**`isRoot`** marks the entry step - set it on exactly one step, the first one.

**Error variants belong on the step, not beside it.** A declined payment is a second event on the
Payment step with `isError: true`, which is what lets the app attribute the failure to that step.
Adding it as its own step distorts the funnel.

**`connections` is a directed edge list**, so real branching and rejoining are expressible. For a
linear process, emit `n-1` edges in order. For a branch, emit one edge per path out of the fork.

**`bizeventBuckets`** scopes the flow's queries to specific Grail buckets. `[]` means all buckets,
which is correct unless you created a dedicated bucket for this process - then list it, because it
cuts both query cost and latency for every flow render.

**`isDefaultQueryLimitIgnored`** should stay `false`. Set it only if the flow legitimately exceeds
the default query limits, and tell the user it raises query cost.

**`version`** is an integer that the app increments on each UI save. Omit it on create.

## Anomaly detectors

`anomalyDetectorIDs` links detectors for errors, revenue, average duration, and completed flows.
Leave it out of the initial create - the flow has no baseline yet. Offer it as a Phase 9
follow-up and hand off to `dt-alerting`.

## Applying

```bash
jq '.value' business-observability/<slug>/business-flow.json \
  | dtctl create settings -f - --schema app:dynatrace.biz.flow:biz-flow-settings --scope environment --context <ctx> --validate-only
python3 scripts/artifact_ids.py stamp business-observability/<slug>/business-flow.json | dtctl apply -f - --context <ctx> --dry-run --agent
python3 scripts/artifact_ids.py stamp business-observability/<slug>/business-flow.json | dtctl apply -f - --context <ctx> --agent
# then record result.id - see apply-and-rollback.md, "Record the object ID, outside the committed file"
python3 scripts/artifact_ids.py record business-observability/<slug>/business-flow.json <objectId>
```

`--dry-run` is client-side only: it confirms the file parses and that the action would be a create,
not that the payload satisfies the schema. Real validation happens on apply. So always read the
object back and diff it against your file:

```bash
dtctl get settings <objectId> -o json --plain --jq '.value'
```

Settings drops properties it does not recognize without complaint, so a `200` is not proof that the
flow is what you wrote. Check in particular that every step and every event survived.

Then open it: `https://<env>.apps.dynatrace.com/ui/apps/dynatrace.biz.flow`

## Design from the contract, not from existing flows

Build the flow from the payload contract above and `assets/business-flow.template.json` only. Do
not read existing flows in the environment as a model. Isolated mode (`overlap-check.md`) keeps
existing configuration out of the design, and the contract here was derived and validated
independently. The flow `name` must not match any flow name recorded under "names in use" in
`design.md`.

## Smartscape entity (`isSmartscapeTopologyEnabled`)

Setting a flow as a Smartscape entity creates a `BIZ_FLOW` node that Davis can link to problems on the hosts and
processes behind its events. Observed on a live tenant (2026-12-31):

- Writing `isSmartscapeTopologyEnabled: true` through the Settings API sets the flag (the app lists the flow under
  "Business flows as entities") but does **not** create the entity or start its scheduled KPI queries. The entity
  appeared, and `smartscapeEntityId` was filled in, only when a user with `business-analytics:business-flows:write`
  saved the flow in the Business Flow app. Tell the user to do that save; don't report the entity as done until
  `smartscapeNodes "BIZ_FLOW"` returns it.
- `monitoringTimeframeInHours` must be one of the app's choices: 1, 2, 4, 6, 12, 24, 72, 168, 336, 672 or 1344
  (1 h to 8 weeks). The schema accepts any integer, but another value shows as "Select an option" in the app. The docs
  recommend at least three to four times the process's average duration; also cover the slowest normal instance.
  `monitoringFrequencyInHours` is a whole number of hours; 1 is the most frequent.
- Set `bizeventBuckets` explicitly (for example `["default_bizevents"]`); the docs advise against auto-selected
  buckets for entity flows.
- Saving in the app can change other fields (it set `analysisCustomLabel` to "Unique flows fulfilled" and removed
  `isRoot`). Read the live object back and sync the file.
- Once the entity exists, **re-apply on top of the live object**: read it, change only what you mean to, and keep
  `smartscapeEntityId` and `version`. Applying the file alone clears `smartscapeEntityId`. Keep the entity ID out of
  committed files.

## Known caveat

Dynatrace documents that editing Business Flow configurations through the Settings API can put the
app out of step with its own expectations. In practice a create that follows the contract above is
fine, and this is the only automatable path. Two precautions:

- back up the object before re-applying it as an **update**. This only ever applies to the flow
  this session created; pre-existing flows are never updated (`apply-and-rollback.md`)
- after creating, open the flow in the app once and confirm it renders before building the
  dashboard on top of it

If the user needs to hand-tune the flow afterwards, tell them to do it in the app UI and then
re-export it into the artifact folder, rather than editing the JSON and re-applying.
