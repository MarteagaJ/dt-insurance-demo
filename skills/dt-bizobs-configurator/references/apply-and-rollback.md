# Applying and rolling back

Every write in this skill is **environment-scoped**: it affects all users of the tenant, not a
sandbox. Treat each apply as a change you will have to explain.

## The gate

Never apply anything until all of these hold:

1. The Phase 3 design table has an explicit "yes" from the user.
2. The sensitive-fields review (design rule 6) is done and recorded in `design.md`.
3. The volume estimate (design rule 7) has been stated to the user.
4. Every command in the batch carries `--context <ctx>`, using the context pinned in `design.md`. Never rely on the active context, which can change underneath the session.
5. **Isolated mode:** every object in the plan is a **create**, apart from one routing append per
   data type and processor additions to an owned pipeline the user confirmed (`overlap-check.md`,
   "Owned pipelines"). If `--dry-run` reports `updated` for anything else, stop: the apply carries an ID
   that belongs to a pre-existing object. Find out why before going further.
6. **HTTP rule-order check is clean** for every step (`capture-http.md`, "Rule order: the first
   matching rule wins"), or the user has decided, knowingly, how to handle each shadowing rule.
7. If the plan includes a routing entry, the user has heard about the default-pipeline side effect
   (`capture-openpipeline.md`, "Your route takes records away from the default pipeline").

Then present the apply plan - one line per object, what it is and whether it creates or updates -
and ask for confirmation once for the batch. Do not ask per file; do not proceed without the yes.

## Order

Order is not cosmetic. A routing entry pointing at a pipeline that does not exist yet fails, and a
flow referencing event types that were never captured renders empty.

| # | Object | Why here |
|---|--------|----------|
| 1 | Bucket, if the design creates one | Referenced by the pipeline's `storage` stage |
| 2 | OpenPipeline pipeline(s), and event-property capture for user-event steps | Must exist before routing can point at them; properties must be captured before a processor can read them |
| 3 | OpenPipeline routing entry | Needs the pipeline's `objectId` |
| 4 | HTTP capture rules | Independent; group them together |
| 5 | *Verify (Phase 6)* | Confirms the event types the flow will reference |
| 6 | Business Flow | Built from verified event types |
| 7 | Dashboard | Built from the flow's design and verified field names |

## Back up before any update

Creates need no backup. **Updates do**, and the routing object is always an update.

```bash
mkdir -p business-observability/<slug>/backup
dtctl get settings <objectId> -o json --plain \
  > business-observability/<slug>/backup/<schema-short>-<objectId-prefix>.json
```

Back up before you modify:

- `builtin:openpipeline.<data-type>.routing` - always (`op_route_append.py` and
  `op-route-append.ps1` do this automatically)
- an **owned pipeline** you add processors to - always (`op_pipeline_extend.py` does this
  automatically)
- any object **this session created** that you are now re-applying as an update

There is no fourth case. Other pre-existing pipelines, capture rules, flows and dashboards are never
updated, so they never need a backup from this skill. Backups hold tenant IDs and live in the
git-ignored `backup/` folder.

## Applying

```bash
# 1. server-side schema validation for a new settings object (writes nothing). It takes the bare value,
#    plus the schema and scope; it validates as a create, so an object that already exists fails on
#    unique fields such as a pipeline's customId - skip this step for updates
jq '.value' <file> | dtctl create settings -f - --schema <schemaId> --scope <scope> --context <ctx> --validate-only

# 2. parse + intent check (client-side only)
python3 scripts/artifact_ids.py stamp <file> | dtctl apply -f - --context <ctx> --dry-run --agent

# 3. apply
python3 scripts/artifact_ids.py stamp <file> | dtctl apply -f - --context <ctx> --agent
```

`artifact_ids.py stamp` prints the file with its recorded object ID and scope filled in (unchanged if
none is recorded yet, so the first apply is a create).

### Read the result: branch on `ok` first

In agent mode the envelope is `{ok, result, error}`. On failure `result` is **null** and
`error.message` holds the server's answer, including the `constraintViolations` path that names
the offending property (`triggers/3/caseSensitive: Must not be null`). Check `ok` before touching
`result`, or a parser crashes on the null and hides the error that explains the failure.

### Record the object ID, outside the committed file

The recorded ID is what makes the artifact folder idempotent: with it, a re-apply updates the
object; without it, a re-apply creates a duplicate. The artifact files themselves stay free of tenant
identifiers so they can be committed and replayed, so the ID goes into the git-ignored
`business-observability/<slug>/applied.ids.json` instead. After every successful create, take
`result.id` from the envelope and record it:

```bash
python3 scripts/artifact_ids.py record business-observability/<slug>/capture/pipeline-logs.json <objectId>
# for a non-environment scope (host group, frontend), keep the real scope out of the file too:
python3 scripts/artifact_ids.py record <file> <objectId> --scope <real scope>
```

In the committed file such a scope is a placeholder, `<SCOPE>`, and `stamp` fills it in. Settings
objects get a top-level `"objectId"` when stamped, dashboards a top-level `"id"`. Do not use dtctl's
`--write-id`: it writes the ID into the file (and does not stamp settings objects at all, observed with
dtctl 0.34).

Then prove it worked: `python3 scripts/artifact_ids.py stamp <file> | dtctl apply -f - --context <ctx>
--dry-run --agent` must now report `updated`, not `created`. Do this for every file, including
dashboards.

### An apply whose outcome you could not read

If a command's output is lost or unparseable (a crashed parser, a timeout, a shell redirect that
went nowhere), **do not re-run the apply**. A create that actually succeeded would be duplicated.
First check what exists:

```bash
dtctl get settings --context <ctx> --schema <schema> -o json --plain   --jq '[.[] | select(.value.event.provider.source == "<PROVIDER>") | {objectId, name: (.value.ruleName // .value.name)}]'
```

Then record the IDs of what landed, and re-apply only what is missing. Write captured output to
the scratchpad using a path that both the shell and any parser can open. Under Git Bash on
Windows, `/tmp` is not the same directory a Windows Python process sees.

Add `--show-diff` on updates so the change is visible in the transcript.

### What `--dry-run` does and does not do

It confirms the file parses and reports whether the action would be a create or an update. It does
**not** validate the payload against the settings schema - that happens server-side on the real
apply. So never treat a clean dry-run as proof the object is correct.

If you validate a file locally against the live schema (`dtctl get settings-schema <id>`), check
more than enum values. A property can be `nullable: false` only under a **precondition**. HTTP
triggers need `value` and `caseSensitive` unless `type` is `EXISTS` / `N_EXISTS`, and an enum-only
check passes right over that. Evaluate each property's `precondition` against the object, or expect
the first real apply to surface what was missed, and read its `constraintViolations`.

### Always read back and diff

Settings silently drops properties it does not recognize. A successful apply is not proof the
object matches your file.

```bash
dtctl get settings <objectId> -o json --plain --jq '.value' > <scratchpad>/applied.json
diff <(jq -S '.value' <file>) <(jq -S . <scratchpad>/applied.json)
```

If you save a read-back object into the artifact folder (for example, a dashboard edited in the UI),
pass it through `python3 scripts/artifact_ids.py strip <file>` first.

Report any difference. A dropped property usually means a misspelled key or a schema-version
mismatch, and it is the most common cause of a rule that "applied fine" but does nothing.

### Bulk apply

A file containing an array of settings objects is applied element by element. Partial failures do
**not** abort the batch, so always read the summary - some objects may have landed and others not.
Prefer one object per file for capture rules; it keeps failures unambiguous and rollback surgical.

## Rollback

| Object | Undo |
|--------|------|
| HTTP capture rule (created) | `dtctl delete settings <objectId>` |
| HTTP capture rule (panic stop) | Set `value.enabled = false` and re-apply - keeps the ID and design |
| OpenPipeline pipeline (created) | Remove the routing entry **first**, then `dtctl delete settings <pipelineObjectId>` |
| OpenPipeline routing | `dtctl apply -f business-observability/<slug>/backup/<routing-backup>.json --context <ctx>`, after re-reading the live table: if other entries changed since the backup, remove only your entry instead (edit a fresh read, then apply) |
| Owned pipeline (extended) | `python3 scripts/op_pipeline_extend.py ... --remove`, which removes only the `processor_<slug>_` processors; or re-apply the backup if the pipeline has not changed since |
| Business Flow (created) | `dtctl delete settings <objectId>` |
| Business Flow (updated) | Re-apply the backup |
| Dashboard | `dtctl delete dashboard <id>`, or `dtctl restore dashboard <id> --version <n>` |

Delete the routing entry before the pipeline. A routing entry pointing at a deleted pipeline is a
broken reference in a shared, environment-wide object.

Announce a rollback plan before the first apply of a session: *"if this goes wrong, here is what I
undo and in what order."* Then it is already agreed when it is needed.

## Replaying into another environment

This is why the artifact folder exists.

The committed files carry no IDs, so they apply to another environment as creates. Use a separate ids
file per environment so the source environment's IDs are never stamped into the target:

```bash
for f in business-observability/<slug>/capture/*.json business-observability/<slug>/business-flow.json; do
  python3 scripts/artifact_ids.py stamp "$f" --ids business-observability/<slug>/<target>.ids.json \
    | dtctl apply -f - --context <target-context> --agent
  # then: artifact_ids.py record "$f" <new id> --ids business-observability/<slug>/<target>.ids.json
done
```

Caveats to raise before replaying:

- host-group or frontend scoped objects have a `<SCOPE>` placeholder: record the target's scope with
  `artifact_ids.py record ... --scope` before the first apply
- `pipelineId` in a routing entry is environment-specific: create the pipeline in the target first
  and append routing with its new `objectId`
- a `bucketAssignment` needs its bucket to exist in the target
- dashboards carry no environment-specific IDs and replay cleanly
