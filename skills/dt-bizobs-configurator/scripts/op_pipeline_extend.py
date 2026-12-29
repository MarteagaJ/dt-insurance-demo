#!/usr/bin/env python3
"""Add this session's processors to an OpenPipeline pipeline the user owns, and nothing else.

Use only for an "owned pipeline" (overlap-check.md): the user has confirmed they own it, and the
step's records already route to it. The script reads the pipeline, backs it up, and for each
processor in --processors-file either adds it at the end of its stage or replaces the processor
with the same id that an earlier run added. Every processor it manages must have an id starting
with --id-prefix (processor_<slug>_). Processors without that prefix are never changed, reordered
or removed, and the pipeline's other settings are left as they are. --remove takes the prefixed
processors out again.

--processors-file holds an object mapping stage name to a list of processors:
  {"processing": [ {dql processor}, ... ], "dataExtraction": [ {bizevent processor}, ... ]}

Usage:
  python3 op_pipeline_extend.py --data-type user.events \\
    --pipeline-custom-id <customId> \\
    --processors-file business-observability/<slug>/capture/pipeline-extension-user-events.json \\
    --id-prefix processor_<slug>_ \\
    --backup-dir business-observability/<slug>/backup \\
    --context <ctx> [--dry-run] [--remove]

Python 3.8+, standard library only, dtctl on PATH.
"""
import argparse
import copy
import datetime
import json
import os
import subprocess
import sys

DATA_TYPES = ["logs", "spans", "user.events", "bizevents", "events", "metrics", "usersessions"]
STAGES = ["processing", "dataExtraction", "metricExtraction", "davis", "storage", "securityContext",
          "costAllocation", "productAllocation", "smartscapeNodeExtraction", "smartscapeEdgeExtraction"]


def dtctl(args):
    proc = subprocess.run(["dtctl"] + args, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit("dtctl failed (exit %d): dtctl %s\n%s%s" % (
            proc.returncode, " ".join(args), proc.stdout, proc.stderr))
    return proc.stdout


def unwrap(raw):
    data = json.loads(raw)
    if isinstance(data, dict) and "result" in data:
        data = data["result"]
    if isinstance(data, dict) and "items" in data:
        data = data["items"]
    return data if isinstance(data, list) else [data]


def read_pipeline(schema_id, args):
    objs = unwrap(dtctl(["get", "settings", "--schema", schema_id, "-o", "json", "--plain",
                         "--context", args.context]))
    if args.pipeline_object_id:
        found = [o for o in objs if o.get("objectId") == args.pipeline_object_id]
    else:
        found = [o for o in objs if (o.get("value") or {}).get("customId") == args.pipeline_custom_id]
    if len(found) != 1:
        raise SystemExit("Expected exactly one pipeline matching %s in %s, found %d."
                         % (args.pipeline_object_id or args.pipeline_custom_id, schema_id, len(found)))
    return found[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data-type", required=True, choices=DATA_TYPES)
    sel = ap.add_mutually_exclusive_group(required=True)
    sel.add_argument("--pipeline-custom-id")
    sel.add_argument("--pipeline-object-id")
    ap.add_argument("--processors-file", required=True)
    ap.add_argument("--id-prefix", required=True, help="e.g. processor_<slug>_")
    ap.add_argument("--backup-dir", required=True)
    ap.add_argument("--context", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--remove", action="store_true", help="remove the prefixed processors instead of adding")
    args = ap.parse_args()

    if not args.id_prefix.startswith("processor_") or len(args.id_prefix) < 14:
        raise SystemExit("--id-prefix must be specific to this flow, e.g. processor_<slug>_")

    with open(args.processors_file, encoding="utf-8") as fh:
        wanted = json.load(fh)
    if not isinstance(wanted, dict):
        raise SystemExit("--processors-file must map stage name to a list of processors")
    for stage, procs in wanted.items():
        for p in procs:
            pid = p.get("id", "")
            if not pid.startswith(args.id_prefix):
                raise SystemExit("processor %r in stage %s does not start with %s" % (pid, stage, args.id_prefix))
            if "_comment" in json.dumps(p):
                raise SystemExit("processor %r still has a _comment key" % pid)

    schema_id = "builtin:openpipeline.%s.pipelines" % args.data_type
    obj = read_pipeline(schema_id, args)
    value = obj["value"]
    print("Pipeline: %s (customId %s, objectId %s)" % (value.get("displayName"), value.get("customId"), obj["objectId"]))

    new_value = copy.deepcopy(value)
    changes = []
    stages = set(wanted) if not args.remove else {k for k, v in value.items()
                                                   if isinstance(v, dict) and "processors" in v}
    for stage in sorted(stages):
        block = new_value.get(stage)
        if block is None and stage in STAGES and not args.remove:
            # A pipeline created without this stage: adding the stage with only our processors
            # changes nothing that exists.
            block = new_value[stage] = {"processors": []}
            changes.append("stage   %s (added, was absent)" % stage)
        if not isinstance(block, dict) or "processors" not in block:
            raise SystemExit("stage %r is not a pipeline stage" % stage)
        current = block["processors"] or []
        foreign_ids = {p.get("id") for p in current if not p.get("id", "").startswith(args.id_prefix)}
        if args.remove:
            kept = [p for p in current if not p.get("id", "").startswith(args.id_prefix)]
            for p in current:
                if p not in kept:
                    changes.append("remove  %s/%s" % (stage, p.get("id")))
            block["processors"] = kept
            continue
        for p in wanted[stage]:
            if p["id"] in foreign_ids:
                raise SystemExit("an existing processor not managed by this flow already has id %r" % p["id"])
            idx = next((i for i, q in enumerate(current) if q.get("id") == p["id"]), None)
            if idx is None:
                current.append(p)
                changes.append("add     %s/%s" % (stage, p["id"]))
            elif current[idx] != p:
                current[idx] = p
                changes.append("replace %s/%s" % (stage, p["id"]))
        block["processors"] = current

    # The invariant: every processor without the prefix is identical, and in the same order.
    for stage, block in value.items():
        if isinstance(block, dict) and "processors" in block:
            before = [p for p in block["processors"] or [] if not p.get("id", "").startswith(args.id_prefix)]
            after = [p for p in new_value[stage]["processors"] or [] if not p.get("id", "").startswith(args.id_prefix)]
            if before != after:
                raise SystemExit("internal check failed: stage %s would change a processor this flow does not own" % stage)
    for k in value:
        if not (isinstance(value[k], dict) and "processors" in value[k]) and value[k] != new_value[k]:
            raise SystemExit("internal check failed: pipeline setting %s would change" % k)

    if not changes:
        print("Nothing to do: the pipeline already holds exactly these processors.")
        return 0

    os.makedirs(args.backup_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    tag = "pipeline-%s-%s" % (args.data_type.replace(".", "-"), value.get("customId", "unknown"))
    backup = os.path.join(args.backup_dir, "%s-%s.json" % (tag, stamp))
    with open(backup, "w", encoding="utf-8") as fh:
        json.dump({k: obj[k] for k in ("objectId", "schemaId", "scope", "value") if k in obj}, fh, indent=2)
    proposed = os.path.join(args.backup_dir, "%s-%s.proposed.json" % (tag, stamp))
    with open(proposed, "w", encoding="utf-8") as fh:
        json.dump({"objectId": obj["objectId"], "schemaId": obj.get("schemaId", schema_id),
                   "scope": obj.get("scope", "environment"), "value": new_value}, fh, indent=2)

    print("Backup:   %s\nProposed: %s" % (backup, proposed))
    for c in changes:
        print("  " + c)
    if args.dry_run:
        print("--dry-run: the tenant was NOT modified.")
        return 0

    latest = read_pipeline(schema_id, args)
    if latest.get("value") != value:
        raise SystemExit("The pipeline changed since it was read. Nothing written; re-run the script.")
    print(dtctl(["apply", "-f", proposed, "-o", "json", "--context", args.context]))
    print("Applied. Roll back with:\n  python3 %s ... --remove   (removes only %s* processors)\n"
          "or, if nothing else changed since:\n  dtctl apply -f %s --context %s"
          % (os.path.basename(__file__), args.id_prefix, backup, args.context))
    return 0


if __name__ == "__main__":
    sys.exit(main())
