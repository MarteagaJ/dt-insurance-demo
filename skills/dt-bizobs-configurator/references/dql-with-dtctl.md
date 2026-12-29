# Running DQL through dtctl

Every DQL query in this skill is verified and run through `dtctl`, and through nothing else. This
covers discovery queries, matcher tests, verification checks and dashboard tiles. Do not use a
Dynatrace MCP tool for DQL, even when one is connected: it can point at a different environment
from the pinned dtctl context.

For DQL *syntax*, load `dt-dql-essentials` and the `dtctl` skill's `references/DQL-reference.md`.
This file covers only how queries are executed.

## The contract

For every query:

1. **Write it to a file.** Substitute every placeholder first, then save it as
   `business-observability/<slug>/queries/<purpose>.dql`.
2. **Verify it.** `dtctl verify query -f <file> --context <ctx>` must exit `0` before the query is
   run, written into a capture rule, or placed in a dashboard tile.
3. **Run it.** `dtctl query -f <file> --context <ctx> --agent -o json`, then branch on `result.kind`.

```bash
dtctl verify query -f business-observability/<slug>/queries/step2-matcher.dql --context <ctx>
dtctl query        -f business-observability/<slug>/queries/step2-matcher.dql --context <ctx> --agent -o json
```

### Query files go in the artifact folder; query results never do

`business-observability/<slug>/queries/` holds `.dql` files and nothing else. Write captured
output (`dtctl query ... > file.json`, parsing intermediates, `wait query` results) to the
session's **scratchpad / temp directory**, never into `business-observability/`.

This matters for more than tidiness. Query results are raw telemetry, and raw telemetry can contain
exactly the data design rule 6 forbids capturing: a single sample-event query can return live card
numbers or emails from an existing capture. The artifact folder is meant to be committed to git, and
results saved there would publish that data.

Prefer not writing results to disk at all: read the `--agent -o json` envelope directly, or project
it with `--jq`. dtctl's own spill files (`result.kind: result-file`) live in dtctl's managed
location, outside the repository. Leave them there.

Before handing off (Phase 9), check that the artifact folder holds only the expected files:

```bash
find business-observability/<slug> -type f ! -name '*.dql' ! -name '*.md' ! -name '*.json' -print
find business-observability/<slug>/queries -type f ! -name '*.dql' -print
```

Both must print nothing. A `.json` file directly under `queries/` is a stray result, so delete it.
The `.json` files elsewhere in the folder are the applied payloads.

### Why files, not inline strings

DQL is full of double quotes (`matchesPhrase(content, "order placed")`), braces and pipes. Inline
`dtctl query "..."` strings break differently in bash, PowerShell and `cmd`, and a mangled quote
can produce a query that is *valid but different* from the one you meant. A file is identical in
every shell. It also leaves a record: the `queries/` folder shows exactly what evidence each design
decision was based on, which is useful at handoff and when the session resumes.

For a genuine one-off throwaway, a quoted heredoc on stdin is acceptable in bash:

```bash
dtctl verify query -f - --context <ctx> <<'EOF'
fetch bizevents
| filter event.provider == "acme.orders"
| summarize {events = count()}, by:{event.type}
EOF
```

The quoted `'EOF'` matters: it stops the shell from expanding `$` inside the query. In PowerShell,
write the file instead. Don't improvise stdin piping.

## `dtctl verify query`

Validates syntax and semantics **without scanning Grail**. It costs nothing, so verify freely.

| Exit | Meaning | Action |
|-----:|---------|--------|
| `0` | Valid | Proceed. Read any `INFO` / `WARN` lines anyway |
| `1` | Invalid (or a warning, with `--fail-on-warn`) | Fix the query. The output gives line, column and a caret under the offending span |
| `2` | Authentication / permission error | **Not a query problem.** Run `dtctl auth login --context <ctx>`, or check scopes |
| `3` | Network / server error | **Not a query problem.** Retry once, then report it |

Never "fix" a query in response to exit `2` or `3`: the query is fine and the connection isn't.

Use `--fail-on-warn` for dashboard tiles, where a warning usually means a tile that renders wrong.
`INFO`-level notices such as `PARAMETERS_SHOULD_BE_GROUPED` do not fail it. Adopt the suggested form
anyway, `summarize {a = ..., b = ...}, by:{...}`, so the queries you ship are canonical.

`--canonical` prints the normalized form of a query, which is useful when diffing a tile query
against the one you validated.

Verify catches the mistakes that matter here. For example, it rejects
`countDistinctExact(x, filter: {...})` with `UNKNOWN_PARAMETER_DEFINED`, so the error surfaces
before the query is baked into a dashboard.

## `dtctl query`

Run with `--agent -o json` and branch on `result.kind`, as the `dtctl` skill specifies:

| `result.kind` | Action |
|---------------|--------|
| `records` | Rows are inline under `result.records`. Use them directly |
| `result-file` | The result spilled to a local file. Read it with `dtctl inspect <path> --head N`. **Do not re-run the query** |
| `summary-only` | Rows could not be written. Use the stats, or follow `context.suggestions` |

### Timeframe

A query with no `from:` analyses the **last 2 hours**. This is what lets you smoke-test a dashboard
tile verbatim: tile queries must not contain a timeframe (the dashboard selector supplies it), and
running the exact tile text shows how it behaves over a recent window.

For discovery and verification queries, state the window explicitly (`fetch logs, from:-2h`) so the
saved `.dql` file means the same thing when it is re-run later.

### Cost visibility

Agent-mode output includes `result.metadata.scannedBytes`, `scannedRecords` and
`executionTimeMilliseconds`. Outside agent mode, request them:

```bash
dtctl query -f <file> --context <ctx> -o json --metadata=scannedBytes,scannedRecords,executionTimeMilliseconds
```

Use these numbers for two things:

- **Design rule 7.** The record counts from evidence queries are the basis of the bizevent volume
  estimate.
- **Dashboard cost.** Each tile scans roughly its `scannedBytes` per render, per viewer. A tile in
  the gigabytes over two hours deserves a tighter `event.provider` / `event.type` filter before it
  ships.

## `dtctl wait query` - bounded waiting

Phase 6 needs to wait for the first events after a capture rule goes live. Use `wait query` rather
than re-running queries by hand or sleeping:

```bash
dtctl wait query -f business-observability/<slug>/queries/verify-any-event.dql \
  --context <ctx> --for=any --timeout 5m
```

with a query such as:

```
fetch bizevents, from:-15m
| filter event.provider == "<PROVIDER>"
| limit 1
```

`--for` accepts `any`, `none`, `count=N`, `count-gte=N`, `count-gt=N`, `count-lte=N` and
`count-lt=N`. Always set `--timeout`.

| Exit | Meaning |
|-----:|---------|
| `0` | The condition was met: data is flowing |
| `1` | `Timeout reached`: no matching data within `--timeout` |

A timeout is a **finding to report**, not an error to retry. Verify the query file first, because
an invalid query would otherwise only show up as a wait that never succeeds. See `verification.md`,
"Timing".

## Analyzers

Log pattern extraction for discovery is a dtctl analyzer, not a separate tool:

```bash
dtctl exec analyzer dt.statistics.clustering.LogPatternExtractor --context <ctx> \
  --input '{"logQuery":"fetch logs, from:-2h | filter matchesValue(k8s.namespace.name, \"<ns>\")","numberOfExamples":2}'
```

The `logQuery` value is a plain DQL string, so verify it with `dtctl verify query` first. See the
`dtctl` skill for projecting the result with `--jq`.

## Quick reference

| Task | Command |
|------|---------|
| Validate, no scan | `dtctl verify query -f <file> --context <ctx>` |
| Validate a dashboard tile strictly | `dtctl verify query -f <file> --context <ctx> --fail-on-warn` |
| Run | `dtctl query -f <file> --context <ctx> --agent -o json` |
| Run with cost metadata | add `--metadata=scannedBytes,scannedRecords,executionTimeMilliseconds` |
| Read a spilled result | `dtctl inspect <path> --head 20` |
| Wait for first data | `dtctl wait query -f <file> --context <ctx> --for=any --timeout 5m` |
| Re-authenticate | `dtctl auth login --context <ctx>` |
