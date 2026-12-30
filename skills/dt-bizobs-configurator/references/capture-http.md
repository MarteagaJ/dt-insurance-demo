# Capture: OneAgent HTTP business events

Use when a process step is an HTTP request boundary on a OneAgent-monitored process. No pipeline
and no routing entry is needed - OneAgent evaluates the rule inline.

| | |
|---|---|
| Schema (inbound) | `builtin:bizevents.http.incoming` |
| Schema (outbound) | `builtin:bizevents.http.outgoing` |
| Schema version | `1.0.4` |
| Allowed scopes | `environment`, `HOST_GROUP-<id>`, `HOST-<id>` |
| Max objects | 100 per scope, **ordered** |
| Token scopes | `settings:objects:read` / `settings:objects:write` |

## Choosing the scope: which deployment?

The same application is often deployed more than once in one environment: several clusters, a
developer laptop, a demo copy. An `environment`-scoped rule captures the endpoint in **every**
deployment. That mixes other people's traffic into the flow and dashboard, and multiplies the
ingest cost. The Business Flow cannot filter by deployment afterwards; only `bizeventBuckets`
narrows it.

For each candidate endpoint, find every deployment serving it:

```
fetch spans, from:-30m
| filter span.kind == "server" and endpoint.name == "<ENDPOINT>"
| summarize {calls = count()}, by:{dt.entity.host_group, dt.host_group.id, k8s.cluster.name, k8s.namespace.name}
| sort calls desc
```

`dt.entity.host_group` is the scope ID itself (`HOST_GROUP-` followed by 16 hex digits).
`dt.host_group.id` is the human-readable group name, which is the one to show the user.

| Result | Scope |
|--------|-------|
| One deployment | `HOST_GROUP-<id>` if it has one, so a deployment added later is not captured by surprise. Otherwise `environment` |
| Several, and the user's has a host group | `HOST_GROUP-<id>` of that deployment. If the process spans several groups, create one copy of the rule per group: a settings object has exactly one scope. The committed rule file says `<SCOPE>`; the ID goes in `applied.ids.json` (`artifact_ids.py record --scope`) |
| Several, and the user's has **no** host group | No clean option. Present both and let the user decide: `environment` (captures every deployment listed; state which ones and their combined volume), or `HOST-<id>` per host (breaks whenever Kubernetes reschedules pods onto other nodes, so avoid it for Kubernetes). The durable fix is assigning that deployment a OneAgent host group, which is outside this skill |

When several deployments exist, show the user the table (group name, cluster, namespace,
calls/30m) and ask which one is theirs. Never guess from names. Base the design rule 7 volume
estimate on the chosen deployment's calls only.

Discovery queries that group only by service or workload hide this. A row whose
`k8s.workload.name` is null is usually a *different* deployment, not the same service with a
missing field. Add `dt.entity.host_group` and `k8s.cluster.name` to the grouping, as above.

### When the user names a cluster that isn't in the table

Spans don't always carry `k8s.cluster.name`. Some deployments report it as null even though
Dynatrace knows the cluster. So a cluster missing from the table above may still be there. Look it
up as an entity, then match spans by entity ID:

```
smartscapeNodes K8S_CLUSTER
| filter matchesValue(name, "*<cluster>*")
| fields name, id
```

```
fetch spans, from:-24h
| filter dt.smartscape.k8s_cluster == toSmartscapeId("<K8S_CLUSTER-id>")
| filter span.kind == "server" and isNotNull(http.request.method)
| summarize {calls24h = count(), hostGroups = collectDistinct(dt.entity.host_group)}, by:{endpoint.name}
| sort calls24h desc
```

Comparing an ID to a plain string needs `toSmartscapeId()`. Without it the filter silently matches
nothing, and `verify --fail-on-warn` flags it as `SMARTSCAPEID_TO_STRING_COMPARISON`. Check the
answer before mapping steps: the cluster may be monitored but serve none of the process's
endpoints. That's a finding to report, not a reason to scope a rule to it.

### Environment scope across deployments: key collisions

Under `environment` scope, every deployment's events share one provider. Separate deployments
usually have **separate data stores**, so the same key value can belong to different customers:
account `90` in one cluster is not account `90` in another. The Business Flow correlates on one
field and merges them, which overstates its funnel. Measure it once events flow:

```
fetch bizevents, from:-30m
| filter event.provider == "<PROVIDER>" and isNotNull(<CORR>)
| fieldsAdd deployment = coalesce(k8s.cluster.name, "unlabelled")
| summarize {deployments = countDistinct(deployment)}, by:{<CORR>}
| summarize {keys = count(), keysInMultipleDeployments = countIf(deployments > 1)}
```

If any keys collide, tell the user, and record the share in `design.md`.

- **The dashboard can correct for it.** Key on deployment + correlation field, with a Deployment
  picker (`dashboard-blueprint.md`, "Composite key across deployments").
- **The flow cannot.** Its only fix is a narrower scope.

This is a different problem from "other deployments' traffic is mixed in", and a worse one. Raise
it even if the user already accepted environment scope.

## Payload contract

```json
{
  "enabled": true,
  "ruleName": "<process> - <step>",
  "triggers": [
    {
      "source": { "dataSource": "request.path" },
      "type": "EQUALS",
      "value": "/api/orders",
      "caseSensitive": true
    },
    {
      "source": { "dataSource": "request.method" },
      "type": "EQUALS",
      "value": "POST",
      "caseSensitive": true
    }
  ],
  "event": {
    "provider": { "sourceType": "constant.string", "source": "acme.orders" },
    "type":     { "sourceType": "constant.string", "source": "acme.orders.submitted" },
    "category": { "sourceType": "request.path" },
    "data": [
      { "name": "orderId",        "source": { "sourceType": "response.body", "path": "order.id" } },
      { "name": "totalAmountUSD", "source": { "sourceType": "request.body",  "path": "totals.grandTotal" } },
      { "name": "channel",        "source": { "sourceType": "request.headers", "path": "X-Channel" } }
    ]
  }
}
```

**`value` and `caseSensitive` are required on every trigger except `EXISTS` / `N_EXISTS`.** The schema
marks both non-nullable under a precondition on `type`, so an enum-only check passes, `--dry-run`
passes (it is client-side), and the server then rejects the rule with
`triggers/<n>/caseSensitive: Must not be null`. Status-code triggers are the usual casualty: set
`"caseSensitive": false` on them.

**All `triggers` are ANDed.** Multiple conditions narrow; they never widen. To capture two
different paths as the same step you need two rules, or one `STARTS_WITH` / `CONTAINS` trigger -
prefer two explicit rules over one loose matcher.

### `dataSource` / `sourceType` values

`request.path`, `request.url`, `request.method`, `request.headers`, `request.parameters`,
`request.body`, `response.body`, `response.headers`, `response.statusCode`

`event.provider` / `event.type` / `event.category` / `event.data[].source` additionally accept
`constant.string`, which takes its literal value from `source`.

### `triggers[].type` comparison values

`EQUALS`, `N_EQUALS`, `STARTS_WITH`, `N_STARTS_WITH`, `ENDS_WITH`, `N_ENDS_WITH`, `CONTAINS`,
`N_CONTAINS`, `EXISTS`, `N_EXISTS`

`EXISTS` / `N_EXISTS` take no `value`.

### The `path` property

- `request.body` / `response.body` - JSONPath relative to the body root, written **without** the
  leading `$.` (`order.id`, not `$.order.id`)
- `request.headers` / `response.headers` - the header name
- `request.parameters` - the query-parameter name
- `request.path` / `request.method` / `response.statusCode` - omit `path` entirely

## Keys that only appear in the URL path

**An HTTP rule cannot extract part of the URL path.** The schema only allows `path` on
`request.body`, `request.headers`, `request.parameters`, `response.body` and `response.headers`.
`request.path` and `request.url` can only be captured whole. So on an endpoint like
`POST /v1/balance/{accountId}/deposit`, no rule can emit `accountId` on its own. Discovery queries
make this easy to miss, because `endpoint.name` shows the templated path with the key visibly in it.

Work through these in order:

1. **Find the key somewhere extractable.** It is often also in the request body (the client sends
   it), the response body (the server echoes it), a header, or a query parameter. Ask the user for a
   sample payload (`interview.md`, the correlation field). Use this whenever it works: it keeps
   the step to one capture rule.
2. **Otherwise capture the whole path, then parse it after ingest.** The rule emits the full path
   as a data field:

   ```json
   { "name": "requestPath", "source": { "sourceType": "request.path" } }
   ```

   A **bizevents** OpenPipeline pipeline then parses the key out of it with a `dql` processor in its
   `processing` stage, before the event is stored:

   ```json
   {
     "type": "dql",
     "id": "processor_<slug>_parse_path_key",
     "description": "Extract <CORRELATION_FIELD> from the request path",
     "enabled": true,
     "matcher": "isNotNull(requestPath)",
     "dql": { "script": "parse requestPath, \"'/v1/balance/' INT:accountId '/' LD:action\"" }
   }
   ```

   | | |
   |---|---|
   | Pipeline schema | `builtin:openpipeline.bizevents.pipelines` |
   | Routing schema | `builtin:openpipeline.bizevents.routing` |
   | Routing matcher | `matchesValue(event.provider, "<PROVIDER>")` |

   The rest of the pipeline object has the same shape as `assets/openpipeline-pipeline.template.json`.
   The difference is that `processing` carries the `dql` processor and `dataExtraction` stays empty,
   because the events are already bizevents. Append the route with
   `scripts/op_route_append.py --data-type bizevents` (or `op-route-append.ps1 -DataType bizevents`).

   Matching on the session's own provider is what keeps this inside isolated mode. The provider is
   unique (`overlap-check.md`), so the route claims only events this session creates, and nobody
   else's bizevents change pipeline.

Verify the parse pattern before using it. Run it against sample paths through dtctl, including one
path it must *not* match, and check that it returns `null` rather than a wrong value:

```
data record(requestPath = "/v1/balance/93/deposit"), record(requestPath = "/v1/trade/buy")
| parse requestPath, "'/v1/balance/' INT:accountId '/' LD:action"
```

**Keep the key's type identical across steps.** `INT:` produces a number. If other steps capture
the same key from a JSON body as a string, the values will not correlate even though they look
equal. Choose one type for the correlation field, and parse or cast every step to it.
`verification.md` Step 3 catches a mismatch.

**A JSON number from a body arrives as a `double`.** A rule reading `"id": 60227` from a response body stores
`quoteRequestId` as `60227.0` (double), while log steps that parse the same ID with `LONG:` store a long; the flow and
any `by:{<key>}` grouping then treat them as different keys. Check `type(<key>)` per event type on the first events.
To fix it without touching the other steps, cast it in a **bizevents** pipeline (`builtin:openpipeline.bizevents.pipelines`,
a `processing` `dql` processor `fieldsAdd <key> = toLong(<key>)` matched on the step's `event.type`), routed with
`scripts/op_route_append.py --data-type bizevents` and a matcher on the session's own provider and event type.

## Rule order: the first matching rule wins

Capture rules in a scope form an **ordered** list, and in practice OneAgent emits an event only for
the **first enabled rule that matches** a request. Rules below it never fire for that request. This
was observed directly: four new rules appended at positions 31-34 produced nothing for 20 minutes
with traffic flowing, because an `EXISTS` catch-all sat at position 12. Moved to positions 1-4,
they produced events within seconds, and every rule still below the catch-all stayed silent.

New rules are **appended to the end** of the list, so any enabled earlier rule that matches the same
requests shadows them. Check for this **before applying** (Phase 4), once per step. Run it with a
real concrete path from the evidence query (`url.path`, e.g. `/v1/balance/29/deposit`, not the
templated `endpoint.name`) and the step's method:

```bash
dtctl get settings --context <ctx> --schema builtin:bizevents.http.incoming --scope environment -o json --plain \
  --jq '"<CONCRETE_PATH>" as $p | "<METHOD>" as $m | to_entries | map(.value.value as $v | {pos: (.key+1), enabled: $v.enabled, ruleName: $v.ruleName, provider: $v.event.provider.source, trig: $v.triggers}) | map(select(.enabled and .provider != "<PROVIDER>")) | map(select([.trig[] | select(.source.dataSource == "request.method" and .type == "EQUALS" and ((.value // "") | ascii_upcase) != $m)] | length == 0)) | map(. + {catchAll: ([.trig[] | select(.type | test("^(EXISTS|N_EXISTS|N_EQUALS|N_STARTS_WITH|N_ENDS_WITH|N_CONTAINS)$") | not)] | length == 0), pathHit: ([.trig[] | (.value // "") as $tv | select((.source.dataSource == "request.path" or .source.dataSource == "request.url") and ((.type == "EQUALS" and $tv == $p) or (.type == "STARTS_WITH" and ($p | startswith($tv))) or (.type == "ENDS_WITH" and ($p | endswith($tv))) or (.type == "CONTAINS" and ($p | contains($tv)))))] | length > 0)}) | map(select(.catchAll or .pathHit)) | .[] | {pos, kind: (if .catchAll then "catch-all" else "path-match" end), provider, ruleName}'
```

It reports enabled rules that would match the request first:

- `catch-all`: every trigger is `EXISTS` or a negation, so the rule matches nearly every request
- `path-match`: a path or URL trigger matches the concrete path, and no method trigger excludes it

It is a heuristic. It does not evaluate header, body or status triggers, so treat a hit as "likely
shadows" and an empty result as "probably clear". Phase 6 verification is the confirmation. If the
rules will be host-group or host scoped, run it against `environment` as well: how rules in
different scopes take precedence over each other has not been verified.

**If anything shadows a step, stop before applying and tell the user**, listing each shadowing
rule's position, kind and name. In isolated mode the skill does not reorder, disable or edit those
rules: whichever rule wins a request decides what the other one captures. Offer:

1. **The user moves the new rules above the shadowing ones** (in the Settings UI, after this
   session applies them). Say plainly what that changes: the shadowing rules stop capturing these
   requests. It is the user's decision to make knowingly, and it is recorded in `design.md` as a
   deliberate change made outside isolated mode.
2. **Stop**: don't apply. Point the user to the shadowing rules' owners.

Only offer "apply anyway and see" if the user explicitly wants to test. A shadowed rule applies
cleanly, reads back perfectly, and then captures nothing, which is the worst failure to debug later.

**Re-check after any reorder.** Moving rules only changes order. Re-run the check from the new
position, and confirm that a later update to a rule's fields leaves its position alone. In the run
above it did: updating a rule's `value` kept it at positions 1-4.

## Rules that matter

**Correlation field naming.** `event.data[].name` is the bizevent field name, and it is what the
Business Flow's `correlationID` points at. Set it to the normalized name from the design table,
never to the source system's name. `{ "name": "orderId", "source": { "sourceType": "response.body",
"path": "order_number" } }` is correct and intentional.

**Prefer the response body for the business key.** On a create-style endpoint the ID often only
exists in the response. If the request carries a client-generated key and the response carries the
server key, capture the one that every *other* step will also have.

**A success trigger is not automatic.** A rule with only a path trigger fires on failures too, so
a declined payment will look like an authorized one. Add a status trigger:

```json
{ "source": { "dataSource": "response.statusCode" }, "type": "EQUALS", "value": "200", "caseSensitive": false }
```

For the `isError` variant of a step, make a second rule with the failure status and a distinct
`event.type`.

**Body extraction needs a recognized content type.** `builtin:bizevents.http.capturing-variants`
maps content types to parsers (JSON, XML, URL-encoded, text, raw). If body extraction yields nulls
but the path trigger clearly matches, inspect that schema before changing the JSONPath:

```bash
dtctl get settings --schema builtin:bizevents.http.capturing-variants -o json --plain
```

**Sensitive data.** Body and header extraction will happily capture a password, a full card number
or a bearer token - your tenant may already have a rule doing exactly that. Enumerate every
`event.data[]` entry against design rule 6 before applying, and do not add a field the user has
not seen in the design table.

**100-object, ordered limit.** Check headroom before generating a rule per step:

```bash
dtctl get settings --schema builtin:bizevents.http.incoming -o json --plain --jq 'length'
```

## Generating and applying

Copy `assets/http-incoming-rule.template.json` into
`business-observability/<slug>/capture/http-<step-slug>.json`, one file per step (and one per
error variant). Then follow `apply-and-rollback.md`.

Verify a rule round-trips before trusting it: after applying, re-read the object and diff the
`value` against your file. Settings silently drops properties it does not recognize, so a
successful POST is not proof the rule is what you wrote.
