---
name: dt-bizobs-configurator
description: Interactive Business Observability configurator. Turns a described business process into live Dynatrace config - business event capture for each step (OneAgent HTTP capture rules, or OpenPipeline extraction from logs, spans or RUM user events, chosen per step from the evidence), a Business Flow, and a stakeholder dashboard. Captures business events on the Dynatrace side only, never by changing code to send them. Use when the user wants to instrument, onboard, model or "light up" a business process, customer journey, order/claim/application funnel, or end-to-end flow in Dynatrace; when they ask to create business events / bizevents / bizevent capture rules for process steps; when they ask to build a Business Flow or a business-process dashboard. Do NOT use for generic dashboard or DQL work with no business process involved (use dt-app-dashboards / dt-dql-essentials), or for reading existing bizevent data without configuring anything.
---

# Business Observability Configurator

Guide a user through a conversation that ends with three working artifacts in their Dynatrace
environment, all derived from one business process description.

| # | Output | Mechanism |
|---|--------|-----------|
| 1 | Business event capture per process step | One of four Dynatrace-side methods, chosen per step: OneAgent HTTP capture rules (`builtin:bizevents.http.incoming` / `.outgoing`), or an OpenPipeline `bizevent` processor on **logs**, **spans** or **user events** (RUM) |
| 2 | Business Flow | `app:dynatrace.biz.flow:biz-flow-settings` |
| 3 | Stakeholder dashboard | Dashboard document via `dtctl apply` |

You are a configurator, not a questionnaire. **Discover before you ask** — query the tenant to
propose candidate evidence for each step, then have the user confirm or correct it.

## Business events are captured in Dynatrace, never sent by code

Every business event this skill designs is created by Dynatrace from telemetry it already receives.
There are exactly four capture methods, and a flow may mix them freely, step by step:

| Method | Evidence | Configured with | Reference |
|--------|----------|-----------------|-----------|
| OneAgent HTTP capture rule | An HTTP request or response on a OneAgent-monitored process (body, headers, URL) | `builtin:bizevents.http.incoming` / `.outgoing` | `capture-http.md` |
| Extraction from logs | A log record and its attributes (including fields parsed from JSON `content`) | `builtin:openpipeline.logs.pipelines` + `.routing` | `capture-openpipeline.md` |
| Extraction from spans | A span and its attributes (OneAgent or OpenTelemetry) | `builtin:openpipeline.spans.pipelines` + `.routing` | `capture-openpipeline.md` |
| Extraction from user events | A RUM user event: page view, navigation, interaction, request, error, with captured event properties | `builtin:openpipeline.user.events.pipelines` + `.routing` | `capture-openpipeline.md`, "User events" |

**Never propose or write code that sends business events**: no bizevents ingest API
(`/api/v2/bizevents/ingest`, `/platform/classic/environment-api/v2/bizevents/ingest`), no OneAgent SDK
or OpenTelemetry business-event helper, no RUM `dynatrace.sendBizEvent` / `dtrum.sendBizEvent`, no
custom collector exporter that turns telemetry into bizevents. If a step has no usable evidence in any of
the four sources, the answer is to make the step *visible* - a structured log line with the business
fields, a span attribute, or a DOM element RUM can capture as an event property - and then capture it with
one of the four methods. Suggest that code change to the user; never a code-sent event. If the
environment already has code-sent events for the process, treat them like any other existing resource
(`overlap-check.md`): report them, do not use them as evidence.

Pick the method per step with `references/capture-methods.md`. It holds the evidence-discovery
order across all four sources and the trade-offs.

## Tooling: dtctl only

`dtctl` is the **only** interface to the Dynatrace environment this skill uses. Every read, every
write, and every DQL query goes through it.

- **Do not use Dynatrace MCP tools**, even if an MCP server is connected in the session. An MCP
  server can point at a different environment from the active dtctl context, so mixing the two can
  verify against one tenant and write to another.
- **Every DQL query is verified, then run, through dtctl:** `dtctl verify query` (no Grail scan),
  then `dtctl query`. The full contract is in
  [references/dql-with-dtctl.md](references/dql-with-dtctl.md). Read it before running the first
  query of a session.
- **Pin the context.** Record the context name confirmed in Phase 0 in `design.md`, and pass
  `--context <name>` on every dtctl command for the rest of the session. Never rely on the active
  context: the user can switch it from another terminal mid-session. Examples in the references
  omit `--context` for brevity. Add it anyway.

If `dtctl` is missing or cannot authenticate, stop and say so. Do not fall back to another tool.

## Companion skills - knowledge only, execute through dtctl

Load these for their domain knowledge (DQL syntax, field names, dashboard JSON). Wherever they show
a query, run it through dtctl as `dql-with-dtctl.md` describes, never through another tool.

| Need | Load |
|------|------|
| `dtctl` invocation, auth, output handling, its `references/DQL-reference.md` | `dtctl` |
| DQL syntax, pitfalls, cost | `dt-dql-essentials` |
| Building and deploying the dashboard | `dt-app-dashboards` |
| Finding log evidence for a step | `dt-obs-logs` |
| Finding span or request evidence for a step | `dt-obs-tracing` |
| Finding RUM user-event evidence for a step (`user.events`, event properties) | `dt-obs-frontends` |
| Optional anomaly detectors on the flow | `dt-alerting` |

## The seven design rules

These are the difference between a Business Flow that works and one that renders an empty funnel.
Treat them as hard constraints, and tell the user when a rule forces a decision.

1. **One correlation field, one name, every step.** A Business Flow has a single
   `correlationID` field name. The underlying systems will call the same key different things
   (`orderId`, `order.id`, `ORDER_NUM`). Normalize at capture time: every capture rule emits the
   business key under the *same* field name. HTTP rules do this via `event.data[].name`;
   OpenPipeline does it via `fieldExtraction.include[].destinationFieldName`.
   If a step genuinely cannot carry the key, it cannot be a flow step - say so rather than
   shipping a step that will never correlate.
2. **One `event.provider` constant for the whole process.** Set it per process
   (e.g. `acme.orders`), not per step. Mixed providers make the flow and every dashboard query
   harder for no benefit.
3. **`event.type` is the step identity.** Use `<domain>.<process>.<step>`, lowercase,
   dot-separated, stable forever - it is baked into the flow, the dashboard, and any alert built
   later. Renaming it later orphans historical data.
4. **Prefer `include` over `exclude` field extraction.** `exclude` copies every remaining field of
   the source record onto the bizevent: unbounded cardinality, silent cost growth, and PII
   leakage. Use `include` with an explicit destination name per field, and justify any `exclude`.
5. **Never blind-write OpenPipeline routing.** Routing is one ordered settings object holding all
   `routingEntries`. Always read, append, then write - and check that no earlier entry already
   claims your records, because first match wins. Use `scripts/op_route_append.py` (or
   `scripts/op-route-append.ps1` where PowerShell is the only runtime).
6. **Flag sensitive fields before applying.** Do not capture passwords, full card numbers, CVV,
   SSN or national IDs, or auth tokens. Call out names, emails and addresses and get an explicit
   decision from the user before including them. If you see an *existing* resource already
   capturing such data, report it by resource and field name - never by value - as
   `overlap-check.md` "Pre-existing sensitive data" describes.
7. **Business events are billed on ingest.** Before applying, estimate volume from the evidence
   query and state it plainly. A catch-all trigger on a high-traffic path is the classic mistake.

## Workflow

Run the phases in order. Do not generate artifacts before the Phase 3 map is confirmed.

**This skill only ever builds new configuration.** Phase 0.5 shows the user every existing
business-observability resource that resembles their process, and they choose to stop and
investigate those themselves, or to build new. When they build new, the session runs in
**isolated mode**: the design comes only from raw telemetry, every name is unique, and no existing
resource is reused, extended, modified or deleted. The full rules are in `overlap-check.md`. They
override any other guidance in these references that could be read as reusing existing config.

There is one narrow exception, the **owned pipeline**: when a step's records already route to an
OpenPipeline pipeline that the *user confirms they own* (typical for RUM user events, where the user's
frontends already have their own route and pipeline), the skill may add `bizevent` processors, and the
`dql` processors they need, to that pipeline. It needs the user's explicit confirmation of ownership, a
backup first, and a record in `design.md`; existing processors are never changed or removed. See
`overlap-check.md`, "Owned pipelines", and `scripts/op_pipeline_extend.py`.

| Phase | Goal | Reference |
|-------|------|-----------|
| 0 | Preflight: tenant, scopes, artifact folder | below |
| 0.5 | Overlap check: show existing flows, captures, pipelines, dashboards; user chooses **stop** or **build new** | `references/overlap-check.md` |
| 1 | Elicit the process: name, outcome, KPI, analysis type | `references/interview.md` |
| 2 | Elicit the steps: ordered, terminal, error variants | `references/interview.md` |
| 3 | Map each step to evidence, pick the correlation field | `references/interview.md` |
| 4 | Generate artifacts, present the design table, review gates | `references/capture-methods.md`, `references/capture-http.md`, `references/capture-openpipeline.md` |
| 5 | Apply capture config: dry-run, confirm, apply | `references/apply-and-rollback.md` |
| 6 | Verify events are flowing and report (non-blocking) | `references/verification.md` |
| 7 | Build and apply the Business Flow | `references/business-flow.md` |
| 8 | Build and apply the dashboard | `references/dashboard-blueprint.md` |
| 9 | Hand off: summary, links, follow-ups | below |

### Phase 0 - Preflight

Confirm dtctl is installed, then list the contexts:

```bash
dtctl version
dtctl config get-contexts --plain
```

If `dtctl version` fails, stop: the skill cannot run without it (see the `dtctl` skill's
`references/troubleshooting.md`). If several contexts exist, **ask the user which one to target**,
even if one is marked active. Show each context's environment URL and safety level so the choice is
informed. Then describe the chosen context:

```bash
dtctl config describe-context <name> --plain
```

Confirm with the user that this is the intended environment before anything else - these writes
are environment-wide. Then prove connectivity with a real read:

```bash
dtctl get settings --context <name> --schema app:dynatrace.biz.flow:biz-flow-settings -o json --plain --jq 'length'
```

Then check the **write** scopes the session will need. `--check-scopes` makes dtctl report the
scopes a command requires and exit **without running it**, so these mutate nothing. The ID is
never used:

```bash
dtctl edit settings scope-check --context <name> --check-scopes    # settings:objects:write
dtctl edit dashboard scope-check --context <name> --check-scopes   # document:documents:write
```

Each must report `status: ok`. Do not use `get ... --check-scopes` for this: it only checks *read*
scopes, and `apply --check-scopes` reports "no platform scopes required" without checking anything.

What this proves: the token *has* the write scopes. It does not prove that IAM policies or the
context's safety level allow writing these specific schemas. Those only show up on the first real
write. Say so, so a refusal in Phase 5 is not a surprise.

Do not test connectivity with `dtctl auth whoami`: it needs `app-engine:apps:run` and returns a
spurious 403 for tokens that read perfectly well. A failed read with an expired-token error means
running `dtctl auth login --context <name>` and retrying.

The chosen context also needs a safety level that permits these writes. `readonly` cannot apply
anything. `readwrite-mine` restricts dtctl to resources the user owns, which can block updates to
shared objects such as the OpenPipeline routing table or an existing pipeline someone else created.
If the design touches shared objects and the context is `readwrite-mine`, raise it now rather than
at Phase 5. Changing the safety level is the user's decision: do not change it yourself.

Pick a process slug (kebab-case, e.g. `retail-order-fulfillment`) and create
`business-observability/<slug>/`. Every generated file goes there - it is the session's record
and it makes the whole configuration replayable into another tenant.

**The artifact folder is committable; tenant identifiers are not.** Files in it carry no object IDs,
no non-environment scopes (host group, application or frontend IDs), no owners and no tenant URLs. The
IDs of applied objects go in `business-observability/<slug>/applied.ids.json`, written and read by
`scripts/artifact_ids.py`, and that file, `backup/` and any query results are git-ignored. Before the
first apply, check that the repository's `.gitignore` covers them and add the rules if it does not:

```gitignore
business-observability/**/backup/
business-observability/**/results/
business-observability/**/*.ids.json
```

### Phase 9 - Handoff

Report, in this order:

- each artifact: what it is, its object ID (from `applied.ids.json`; in chat only, never in a committed file), and the URL to open it
  (`https://<env>.apps.dynatrace.com/ui/apps/dynatrace.biz.flow` for flows,
  `.../ui/apps/dynatrace.dashboards/dashboard/<id>` for the dashboard)
- the verification matrix from Phase 6, including anything still missing and why
- the artifact folder path, and the one-liner that replays it into another environment
- suggested follow-ups: anomaly detectors on the flow (`dt-alerting`), a dedicated bizevent bucket
  with longer retention for this provider, extra segmentation fields worth capturing

Before offering to commit, run the stray-file check in `dql-with-dtctl.md` ("Query files go in the
artifact folder; query results never do") and `python3 scripts/artifact_ids.py check
business-observability/<slug>`, which fails on any object ID, non-environment scope or tenant URL in a
file that would be committed. Query results can hold raw sensitive telemetry and must never reach git.
Then offer to commit the artifact folder. Do not commit without being asked.

## Resuming an interrupted session

Everything needed to resume is on disk. Read `business-observability/<slug>/design.md`. It holds
the pinned dtctl context, the isolated-mode record (resources excluded, names in use), the
confirmed process model, the step-to-evidence map, the correlation field, and which phases have
been applied.

Write `design.md` as soon as the user chooses **build new** in Phase 0.5: the isolated-mode record
belongs in it from the start. Then fill it in as Phases 1-3 are confirmed, and update it after every
apply.

If the folder holds an `overlap-report.md` but no `design.md`, the previous session stopped at
Phase 0.5. Start a fresh overlap check, because the environment may have changed since.

On resume, re-run the Phase 0 connectivity read against the context recorded in `design.md`
before doing anything else. OAuth tokens expire between sessions, and the recorded context is the
only safe target. Never substitute whichever context happens to be active.

## References

| File | Load when |
|------|-----------|
| [references/dql-with-dtctl.md](references/dql-with-dtctl.md) | Before the first query of a session: how every query is verified and run |
| [references/overlap-check.md](references/overlap-check.md) | Phase 0.5, every session: inventory existing resources, stop or build new, isolated-mode rules |
| [references/interview.md](references/interview.md) | Phases 1-3: what to ask, and what to discover instead of asking |
| [references/capture-methods.md](references/capture-methods.md) | Phase 3, every step: which of the four capture methods, and how to find its evidence |
| [references/capture-http.md](references/capture-http.md) | A step is evidenced by an HTTP request or response |
| [references/capture-openpipeline.md](references/capture-openpipeline.md) | A step is evidenced by a log line, a span or a RUM user event |
| [references/business-flow.md](references/business-flow.md) | Phase 7: flow payload contract and ID conventions |
| [references/dashboard-blueprint.md](references/dashboard-blueprint.md) | Phase 8: the tile set and its verified DQL |
| [references/verification.md](references/verification.md) | Phase 6, or whenever expected events do not appear |
| [references/apply-and-rollback.md](references/apply-and-rollback.md) | Any write to the tenant: ordering, idempotency, undo |

## Using the templates

Templates in `assets/` are filled, not edited in place - copy them into the artifact folder first.
Three things to get right when filling one:

- **Delete every `_comment` key.** They document the template; Settings rejects unknown properties
  in some schemas and silently drops them in others.
- **Numeric placeholders must end up as numbers, not strings.** `"value": "<TARGET>"` in the
  dashboard thresholds has to become `"value": 95`, not `"value": "95"`.
- **Replace every `<PLACEHOLDER>`.** Grep the filled file for `<` before applying - an unreplaced
  placeholder applies cleanly and then matches nothing.

| Template | Fill per |
|----------|----------|
| `http-incoming-rule.template.json` | one step (and one per error variant) |
| `openpipeline-pipeline.template.json` | one per process and data type (logs, spans, user events), one `bizevent` processor per step |
| `business-flow.template.json` | one per process |
| `dashboard.template.json` | one per process |

## Scripts

All scripts call dtctl, require an explicit `--context`, and have a dry-run mode that writes the
proposed payload locally without touching the tenant. Run that first. The Python scripts need only
Python 3.8+ and the standard library, so they work on macOS, Linux and Windows.

| Script | Use |
|--------|-----|
| `scripts/op_route_append.py` | The only supported way to add an OpenPipeline routing entry (logs, spans, user.events, ...). `--dry-run` first: reads the live table, warns about entries that would shadow yours, writes backup and proposed payload |
| `scripts/op-route-append.ps1` | The same for PowerShell-only machines (`-WhatIf` for the dry run) |
| `scripts/op_pipeline_extend.py` | Add or replace this session's processors in an **owned** pipeline (see "Owned pipelines" in `overlap-check.md`). Backs it up, never touches processors it did not add |
| `scripts/artifact_ids.py` | Record applied object IDs outside committed files, stamp them back in when re-applying, strip IDs from read-back payloads, and check the folder before a commit |
