# Phase 0.5: Overlap check

Run this immediately after Phase 0, as soon as the user has named the process and **before any
interview question**. Environments often already contain business-observability config for the
same application - flows, capture rules, pipelines, dashboards - built by other people, at other
times, for other purposes. The user must see what exists before deciding to build anything.

The phase always ends with exactly one of two outcomes, chosen by the user:

| Choice | Outcome |
|--------|---------|
| **Stop** | Write `overlap-report.md` so the user can investigate the existing resources themselves. Create nothing, apply nothing. The session ends. |
| **Build new** | Continue to Phase 1 in **isolated mode**: the new configuration is designed as if no existing business-observability resources were there. See "Isolated mode" below. |

There is no third option. Do not offer to extend, fix, reuse, re-enable, or merge with an existing
resource. If the user asks for that, explain that this skill only builds new configuration, and
that the Stop path exists for working on what is already there.

## 1. Derive the search keywords

Build a case-insensitive regex from:

- the process name the user gave: split on brackets, spaces, hyphens and underscores
- any application, service or product names the user mentioned

Drop generic words: `process`, `flow`, `journey`, `business`, `the`, `and`, `of`, `to`, `for`.
Keep tokens of 4+ characters. For `[acmebank][retail] deposit-and-trade` that gives
`acmebank|retail|deposit|trade`.

Do not ask the user to approve the keywords first. Run the search, then show the keywords
alongside the results, so the user can ask for a re-run with different terms.

## 2. Inventory the existing resources

All reads, all through dtctl, all with `--context <ctx>`. Substitute `<regex>`. Settings reads are
free - no Grail scan - so run all of them.

**Business Flows**

```bash
dtctl get settings --context <ctx> --schema app:dynatrace.biz.flow:biz-flow-settings -o json --plain \
  --jq '[.[] | select(([.value.name, .value.description, (.value.steps[].events[] | .name, .provider)] | map(. // "") | join(" ") | ascii_downcase) | test("<regex>")) | {objectId, name: .value.name, correlationID: .value.correlationID, steps: [.value.steps[].name], providers: ([.value.steps[].events[].provider] | unique)}]'
```

**OneAgent HTTP capture rules** - run for both `incoming` and `outgoing`. Listing a schema without
`--scope` returns every scope, including host and host-group rules.

```bash
dtctl get settings --context <ctx> --schema builtin:bizevents.http.incoming -o json --plain \
  --jq '[.[] | select(([.value.ruleName, .value.event.provider.source, .value.event.type.source] | map(. // "") | join(" ") | ascii_downcase) | test("<regex>")) | {objectId, scope, enabled: .value.enabled, ruleName: .value.ruleName, provider: .value.event.provider.source, type: .value.event.type.source}]'
```

**OpenPipeline bizevent processors** - run for `logs`, `spans` and `user.events`.

```bash
dtctl get settings --context <ctx> --schema builtin:openpipeline.logs.pipelines -o json --plain \
  --jq '[.[] | {objectId, pipeline: .value.displayName, customId: .value.customId, processors: [(.value.dataExtraction.processors // [])[] | select(.type == "bizevent") | {id, enabled, matcher, provider: (.bizevent.eventProvider.constant // .bizevent.eventProvider.field.sourceFieldName), type: (.bizevent.eventType.constant // .bizevent.eventType.field.sourceFieldName)}]} | select(.processors | length > 0) | select(([.pipeline, (.processors[] | .provider, .type, .matcher)] | map(. // "") | join(" ") | ascii_downcase) | test("<regex>"))]'
```

**Dashboards**

```bash
dtctl get dashboards --context <ctx> -o json --plain \
  --jq '[.[] | select(.name | ascii_downcase | test("<regex>")) | {id, name, owner}]'
```

**OpenPipeline routing for the user's frontends** - only when a step may come from RUM. It shows
whether the frontend's user events already route to a pipeline (usually yes), which decides between an
owned pipeline and a new one:

```bash
dtctl get settings --context <ctx> --schema builtin:openpipeline.user.events.routing -o json --plain \
  --jq '[.[0].value.routingEntries | to_entries[] | {position: (.key + 1), description: .value.description, enabled: .value.enabled, matcher: .value.matcher, pipelineId: .value.pipelineId}]'
```

**Live business events** - the only Grail query in this phase. It catches events from sources the
settings reads cannot see, such as the bizevent ingest API or RUM custom events. Events from those
sources were sent by code; report them like any other match, and never build on them. Keep it to a 2-hour
window. A full 24-hour scan of all bizevents can cost gigabytes for no extra insight.

```
fetch bizevents, from:-2h
| fields event.provider, event.type
| filter matchesValue(lower(event.provider), "*<keyword1>*")
    or matchesValue(lower(event.type), "*<keyword1>*")
    or matchesValue(lower(event.type), "*<keyword2>*")
| summarize {events2h = count()}, by:{event.provider, event.type}
| sort events2h desc
| limit 50
```

Save it as `queries/overlap-bizevents.dql`, then `dtctl verify query -f` and `dtctl query -f` it,
as `dql-with-dtctl.md` describes. Add one `or` line per keyword.

`|` inside the jq `test()` regex is alternation, not a pipe, so it is safe inside the single quotes.
An empty `[]` means no overlap for that resource type. These filters have been validated against
a live environment; an empty result is a real negative, not a broken filter.

## 3. Present what was found

Lead with a count per resource type, so the scale is visible at a glance:

```markdown
Searched for: `acmebank|retail|deposit|trade`

| Resource | Matches | Notes |
|----------|--------:|-------|
| Business Flows | 9 | e.g. "AcmeBank trading" (correlated on account_id, 4 steps) |
| HTTP capture rules (incoming) | 22 | 15 disabled; scopes: environment, 3 hosts |
| HTTP capture rules (outgoing) | 2 | |
| OpenPipeline bizevent processors | 0 | |
| Dashboards | 0 | |
| Live bizevent types (last 2h) | 11 | providers: www.acmebank.example, frontend-proxy-acmebank |
```

Then show the most relevant matches - at most ~10 rows in total - preferring enabled resources and
names that match several keywords. Put the complete inventory in the report file instead of in the
chat.

State plainly what the matches mean for *this* session: they are existing resources owned by
someone else, and this skill will not modify any of them.

**Stating facts is fine; diagnosing is not.** Describe what each matching resource is and what it
does. Do not assess whether it is "broken", "wrong" or "worth replacing" unless the user asks. The
user is deciding whether to stop and investigate - that investigation is theirs.

The one exception is sensitive data: if a match is visibly capturing passwords, card numbers, CVV,
national IDs or tokens, say so (design rule 6). See "Pre-existing sensitive data" below.

If every count is zero, say so in one line and move straight to Phase 1 - there is nothing to
decide. Record `Mode: build-new (no overlap found)` in `design.md`.

## 4. Ask: stop or build new

Use `AskUserQuestion` with exactly these two options:

- **Stop and review the existing resources** - "I'll write a report listing everything found, with
  the IDs and commands to inspect each one. Nothing will be created."
- **Build a brand-new configuration** - "I'll design new capture rules, a new Business Flow and a
  new dashboard from the raw telemetry, independently of everything listed above. Nothing existing
  will be changed."

Do not pre-select or recommend either. This is the user's call, and either answer is fine.

## Stop: the overlap report

Write `business-observability/<slug>/overlap-report.md`:

```markdown
# Overlap report - <process name>

- Environment: `<environment url>` (dtctl context `<ctx>`)
- Generated: <date>
- Keywords: `<regex>`

## Business Flows
| Name | Correlation | Steps | Object ID |
|------|-------------|-------|-----------|
Open: <environment url>/ui/apps/dynatrace.biz.flow

## HTTP capture rules
| Rule | Direction | Enabled | Scope | Provider / type | Object ID |
|------|-----------|---------|-------|-----------------|-----------|

## OpenPipeline bizevent processors
| Pipeline | Processor | Enabled | Provider / type | Pipeline object ID |
|----------|-----------|---------|-----------------|--------------------|

## Dashboards
| Name | Owner | Link |
|------|-------|------|
Link format: <environment url>/ui/apps/dynatrace.dashboards/dashboard/<id>

## Live business events (last 2h)
| Provider | Type | Events |
|----------|------|-------:|

## Inspecting any settings object
dtctl get settings <objectId> --context <ctx> -o yaml

## Sensitive data observed
<none | findings from "Pre-existing sensitive data">
```

Then tell the user where the report is, that nothing was created, and that they can start a new
session with this skill whenever they want to build. Do not write `design.md`, do not continue to
Phase 1, and do not offer further configuration work in this session.

## Isolated mode (build new)

Record this in `design.md` and follow it for the rest of the session:

```markdown
- Mode: build-new (isolated)
- Reviewed and excluded: 9 flows, 24 HTTP capture rules, 0 pipelines, 0 dashboards, 11 bizevent types
- Names in use (must not be reused): providers `www.acmebank.example`, `frontend-proxy-acmebank`, ...;
  flow names "AcmeBank trading", ...; event types `com.acmebank.*`
```

**1. Design only from raw telemetry.** Evidence for every step comes from spans, logs and traces,
discovered fresh in Phase 3. Existing business events, flows, capture rules and pipelines are never
used as evidence, as a template, or as a source of field names or matchers. The templates in
`assets/` and the contracts in `references/` are the only models.

**2. Everything gets a new, unique name.** The `event.provider`, every `event.type`, the flow name,
the dashboard name and the pipeline `customId` must not appear anywhere in the "names in use"
list. Namespace the provider to the process slug (`acmebank.retail.deposit-and-trade`) - that
makes collisions with anything else implausible, including sources the 2-hour bizevent sample could
have missed. Reusing a name would let existing events leak into the new flow and dashboard, which is
exactly the outside influence this mode exists to prevent.

**3. Only create; never touch what exists.** Every object in the Phase 5 apply plan must be a
**create**. Do not update, disable, enable, extend or delete any pre-existing resource - including
adding a processor to someone else's pipeline. There are two permitted touches of existing objects:
appending one routing entry per data type with `scripts/op_route_append.py` (never inserting it anywhere
else), and adding processors to an **owned pipeline** as described below.

An appended entry sits last, so every existing route keeps the records it has today. It does have
one side effect, and the user must hear about it before Phase 5: every record goes to exactly one
pipeline, and records that matched no route used to fall through to the **default pipeline**. The
records your matcher claims now go to the new pipeline instead, and no longer get the default
pipeline's processing. Keep that footprint minimal: match only the specific log lines that
represent business steps (`matchesPhrase(content, "...")` on the step's message), never a whole
service, namespace or container.

**4. Technical constraints still apply - flag them, never work around them.** Existing resources
cannot influence the design, but some constrain what the platform can do:

- **Routing shadowing.** If an earlier routing entry already claims the log, span or user-event
  records a step needs, the new pipeline will never receive them. Re-ordering routing would divert
  those records away from the existing pipeline, which breaks rule 3. Tell the user, and offer
  instead: capture that step from another source (`capture-methods.md`), extend the pipeline that
  receives them if the user owns it ("Owned pipelines" below), or drop the step.
- **Overlapping HTTP capture rules.** OneAgent applies only the **first** matching rule per request,
  and new rules are appended last. An existing earlier rule on the same endpoint, or a catch-all,
  silently shadows the new one. Run the pre-apply check in `capture-http.md` ("Rule order: the first
  matching rule wins") and stop if it reports anything. The skill does not reorder, disable or edit
  the existing rule. Only the user can decide to move the new rules above it, knowing that the
  existing rule then stops capturing those requests. Record that decision in `design.md`.

## Owned pipelines

Sometimes the records a step needs already route to a pipeline that belongs to the user: their
frontends' user-events pipeline, or a logs pipeline their team built for their application. A new
routing entry would sit behind that route and receive nothing, and capturing the step elsewhere may not
be possible. In that case, and only then, the skill may add processors to that pipeline.

Conditions, all required:

1. **The user confirms ownership explicitly.** Ask with `AskUserQuestion`, naming the pipeline by
   display name and `customId`, the routing entry that feeds it, and what will be added. "It is in the
   same tenant" or "my team uses it" is not ownership; "I (or my team) created and maintain it" is. When
   in doubt, it is not owned, and the step is captured another way or dropped.
2. **Back it up first.** `scripts/op_pipeline_extend.py` writes the full object to `backup/` before any
   write.
3. **Add only.** Add `dql` processors to `processing` and `bizevent` processors to `dataExtraction`,
   each with an `id` that starts with `processor_<slug>_`. Never change, reorder, disable or remove an
   existing processor, and never change the pipeline's other settings. The script enforces this.
4. **Record it in `design.md`:** pipeline display name, `customId`, data type, who confirmed ownership
   and when, the backup file, and the processor ids added.
5. **Pre-existing processors still take effect first.** Processors in earlier stages, or earlier in the
   same stage, may change or drop the fields your processors read. Read the pipeline (the backup) and
   check before designing matchers.

The overlap report still lists the owned pipeline like any other existing resource. Ownership changes
what the skill may do with it, not whether the user sees it.

## Pre-existing sensitive data

Design rule 6 governs what *this* session captures. But the overlap check, and later Phase 3
discovery, can reveal existing resources that already capture passwords, full card numbers, CVV,
national IDs or auth tokens.

When that happens:

- tell the user immediately, naming the resource (event type, rule or pipeline) and the field
  names - **never repeat the values**, not even partially
- add it to `overlap-report.md` or `design.md` under "Sensitive data observed"
- make clear it is outside this session's scope, and suggest it is raised with the owner of that
  resource
- do not modify, disable or delete the resource as part of this configuration session. If the user
  wants it remediated, treat that as a separate task outside this skill, and get an explicit
  confirmation before touching anything that exists

This is the only finding about an existing resource the skill volunteers. Everything else is
reported as fact, not judgement.
