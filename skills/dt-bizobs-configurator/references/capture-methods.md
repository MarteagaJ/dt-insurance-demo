# Choosing the capture method for each step

Phase 3 maps every step to evidence. This reference decides, per step, which of the four
Dynatrace-side capture methods turns that evidence into a business event. A flow may mix methods: the
quote can be captured from a span, the acceptance from a RUM click and the policy creation from a log
line, as long as every step emits the same correlation field (design rule 1).

Code-sent business events are not a method. See SKILL.md, "Business events are captured in Dynatrace,
never sent by code".

## The four methods at a glance

| | OneAgent HTTP capture rule | Logs extraction | Spans extraction | User events extraction |
|---|---|---|---|---|
| Source record | HTTP request/response seen by OneAgent | `logs` | `spans` | `user.events` (RUM) |
| Config | `builtin:bizevents.http.incoming` / `.outgoing` (scoped: environment, host group or host) | `builtin:openpipeline.logs.pipelines` + `.routing` | `builtin:openpipeline.spans.pipelines` + `.routing` | `builtin:openpipeline.user.events.pipelines` + `.routing` |
| Can read | Request and response **body** (JSON/XML/form), headers, URL, method, status | Every log attribute, `content`, and fields parsed from it in the `processing` stage | Every span attribute (`http.*`, `db.*`, custom OTel attributes) | Event fields (`page.url.*`, `interaction.*`, `frontend.name`, `user.identifier`, `characteristics.*`) and captured `event_properties.*` |
| Needs | OneAgent with deep monitoring on the process, a supported technology | The record reaching a pipeline you create (routing entry) or own | Same, for spans | Same, for user events; the RUM agent on the page; event properties configured to capture DOM values |
| Typical step | A request boundary: "quote requested", "order submitted" | A step only logged: "claim decided", "payment settled" | A step inside a request, or one with OTel business attributes: "quote rated" | A customer action in the browser: "quote accepted", "checkout clicked" |
| Watch out for | First matching rule wins per request (`capture-http.md`); bodies need body capture | First matching route wins; your route takes records off the default pipeline | Same; span volume is high, so matchers must be tight | Same; anonymous visitors have no `user.identifier`; only what the page renders can be captured |

## Discovery order for a step

Search the sources in this order and stop at the first that has the business key and the business
fields the step needs. Show the user the candidates you found, with volumes, and let them confirm.

1. **Spans and HTTP requests** (`interview.md`, "Discovery: find HTTP evidence" and "Discovery: find
   span evidence"). If the step is an HTTP call whose body carries the key, an HTTP capture rule is the
   simplest: no pipeline, no routing. If the key is a span **attribute** (often set by OpenTelemetry
   instrumentation, e.g. `claim.id`), use spans extraction.
2. **Logs** (`interview.md`, "Discovery: find log evidence"). Many services log each business step as
   one structured line. If `content` is JSON, the business fields are inside it: plan a `processing`
   stage `dql` processor that parses it (`capture-openpipeline.md`, "Parsing JSON log content").
3. **User events** (`interview.md`, "Discovery: find user-event evidence"). Use for steps the customer
   or employee performs in the browser that the backend does not see as a distinct request, and for
   frontend context (which app, which user, which page) on a step. The key must be on the page: in the
   URL, or in a DOM element captured as an event property.
4. **Nothing usable.** Tell the user which step has no evidence and propose the smallest code change
   that makes it visible: a structured log line with the key and the business fields (preferred: one
   line per step, stable message text, JSON fields), a span attribute, or a DOM element with a
   `data-*` attribute that RUM can capture. Then re-run discovery. Never propose sending the event
   from code.

## Tie-breakers when several sources have the step

- **Prefer the source closest to the business outcome.** "Payment completed" belongs to the service
  that settled it, not to the browser that clicked "pay".
- **Prefer fewer routing entries.** Several steps from the same data type and namespace share one
  pipeline and one route.
- **Prefer the source that already carries the KPI field** (amount, premium) over joining it later.
- **Prefer logs over spans when span volume is much higher** than log volume for the same step: the
  matcher evaluates every routed record, and a broad spans route also moves more records off the
  default pipeline.
- **Prefer a backend source over user events for a terminal step.** Browser events can be lost (tab
  closed, ad blocker) and anonymous sessions have no `user.identifier`; a backend log line or span is
  recorded every time.
- **Avoid two capture methods for one step.** Each would create its own event and double-count the
  step in the flow and the dashboard.

## Record the choice

The design table (`interview.md`, "End of Phase 3") has a `Mechanism` column. Fill it as
`http.incoming <METHOD> <path>`, `logs <container>: "<phrase>"`, `spans <service>: <span name>` or
`user.events <frontend>: <event type / selector>`. The isolated-mode record in `design.md` also lists,
per data type, whether the step's records reach a **new** pipeline (new routing entry) or an **owned**
pipeline (`overlap-check.md`, "Owned pipelines").
