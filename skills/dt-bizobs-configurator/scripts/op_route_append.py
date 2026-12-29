#!/usr/bin/env python3
"""Safely append one routing entry to a Dynatrace OpenPipeline routing configuration.

OpenPipeline routing for a data type lives in a SINGLE settings object whose
value.routingEntries is an ordered array of every route in the environment. A naive
`dtctl apply` of a hand-built file therefore replaces every route in the tenant.

This script does the only safe thing: read the current object, back it up, append one entry,
write it back. It always appends and never inserts: an entry placed ahead of existing ones would
divert records away from the pipelines that receive them today. It warns when an existing enabled
entry looks like it may already claim the same records - routing is first-match-wins, so a
shadowed pipeline never runs.

Cross-platform port of op-route-append.ps1. Python 3.8+, standard library only, dtctl on PATH.

Usage:
  python3 op_route_append.py --data-type logs \\
    --description "Route acme order logs to the bizevent pipeline" \\
    --matcher 'matchesValue(k8s.namespace.name, "acme-orders") and matchesPhrase(content, "order submitted")' \\
    --pipeline-id '<objectId>' | --pipeline-file business-observability/<slug>/capture/pipeline-logs.json \\
    --backup-dir business-observability/<slug>/backup \\
    --context <ctx> [--dry-run]

Exit codes: 0 applied, already present, or dry run; 1 refused or failed.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

DATA_TYPES = ["logs", "spans", "user.events", "bizevents", "events", "metrics", "usersessions"]


def dtctl(args, stdin=None):
    proc = subprocess.run(["dtctl"] + args, input=stdin, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit("dtctl failed (exit %d): dtctl %s\n%s%s" % (
            proc.returncode, " ".join(args), proc.stdout, proc.stderr))
    return proc.stdout


def unwrap(raw):
    """dtctl -o json may return a bare list or an agent envelope {ok, result}."""
    data = json.loads(raw)
    if isinstance(data, dict) and "result" in data:
        data = data["result"]
    if isinstance(data, dict) and "items" in data:
        data = data["items"]
    return data if isinstance(data, list) else [data]


def resolve_pipeline_id(args):
    if args.pipeline_id:
        return args.pipeline_id
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import artifact_ids  # noqa: E402  (same folder)
    rec = artifact_ids.lookup(args.pipeline_file, args.ids)
    if not rec or not rec.get("id"):
        raise SystemExit("No object ID recorded for %s. Apply the pipeline first and record its ID "
                         "with artifact_ids.py record." % args.pipeline_file)
    return rec["id"]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data-type", required=True, choices=DATA_TYPES)
    ap.add_argument("--description", required=True)
    ap.add_argument("--matcher", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--pipeline-id", help="full objectId of the target pipeline (not its customId)")
    src.add_argument("--pipeline-file", help="artifact file of the pipeline; its ID is read from the ids file")
    ap.add_argument("--ids", help="ids file for --pipeline-file (default: applied.ids.json in the flow folder)")
    ap.add_argument("--backup-dir", required=True)
    ap.add_argument("--context", required=True,
                    help="dtctl context; required because routing is shared and environment-wide")
    ap.add_argument("--dry-run", action="store_true",
                    help="write backup and proposed payload locally, do not touch the tenant")
    args = ap.parse_args()

    pipeline_id = resolve_pipeline_id(args)
    schema_id = "builtin:openpipeline.%s.routing" % args.data_type
    ctx = ["--context", args.context]

    print("Reading %s ..." % schema_id)
    raw = dtctl(["get", "settings", "--schema", schema_id, "-o", "json", "--plain"] + ctx)
    objects = unwrap(raw)
    if not objects:
        raise SystemExit("No routing object found for %s. Routing must already exist; this script "
                         "appends, it does not create." % schema_id)
    if len(objects) > 1:
        raise SystemExit("Expected exactly 1 routing object for %s, found %d. Inspect manually."
                         % (schema_id, len(objects)))
    obj = objects[0]
    entries = list((obj.get("value") or {}).get("routingEntries") or [])
    print("Object:  %s" % obj["objectId"])
    print("Existing entries: %d" % len(entries))

    # --- guards ---------------------------------------------------------------
    if any(e.get("matcher") == args.matcher and e.get("pipelineId") == pipeline_id for e in entries):
        print("Identical entry already present (same matcher and pipelineId). Nothing to do.")
        return 0
    same = [e for e in entries if e.get("matcher") == args.matcher]
    if same:
        for e in same:
            print("  '%s' -> %s (enabled=%s)" % (e.get("description"), e.get("pipelineId"), e.get("enabled")),
                  file=sys.stderr)
        raise SystemExit("An entry with this exact matcher already routes to a different pipeline. First "
                         "match wins, so the new entry would never receive records. Not writing. Capture "
                         "this step another way - do not modify the existing entry or its pipeline.")

    literals = re.findall(r'"([^"]+)"', args.matcher)
    shadow = [e for e in entries
              if e.get("enabled") and e.get("matcher") and e.get("pipelineId") != pipeline_id
              and any(lit in e["matcher"] for lit in literals)]
    catch_all = [e for e in entries
                 if e.get("enabled") and e.get("matcher", "").strip() in ("true", "isNotNull(frontend.name)")]
    for e in shadow + [c for c in catch_all if c not in shadow]:
        print("WARNING: earlier enabled entry may claim your records first: '%s': %s"
              % (e.get("description"), e.get("matcher")), file=sys.stderr)
    if shadow or catch_all:
        print("WARNING: verify with a DQL filter before relying on this route. If one does shadow it, do "
              "not modify that entry or its pipeline - capture the step another way, or extend the "
              "pipeline only if the user owns it.", file=sys.stderr)

    # --- backup ---------------------------------------------------------------
    os.makedirs(args.backup_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    tag = args.data_type.replace(".", "-")
    backup_path = os.path.join(args.backup_dir, "routing-%s-%s.json" % (tag, stamp))
    backup_obj = {k: obj[k] for k in ("objectId", "schemaId", "scope", "value") if k in obj}
    with open(backup_path, "w", encoding="utf-8") as fh:
        json.dump(backup_obj, fh, indent=2)
    print("Backup:  %s" % backup_path)

    # --- build ----------------------------------------------------------------
    new_entry = {"description": args.description, "enabled": True, "matcher": args.matcher,
                 "pipelineId": pipeline_id, "pipelineType": "custom"}
    value = dict(obj.get("value") or {})
    value["routingEntries"] = entries + [new_entry]
    payload = {"objectId": obj["objectId"], "schemaId": obj.get("schemaId", schema_id),
               "scope": obj.get("scope", "environment"), "value": value}
    proposed = os.path.join(args.backup_dir, "routing-%s-%s.proposed.json" % (tag, stamp))
    with open(proposed, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    print("\nProposed change -> position %d (appended) of %d entries" % (len(entries) + 1, len(entries) + 1))
    print("  description: %s\n  matcher:     %s\n  pipelineId:  %s\n  payload:     %s\n"
          % (args.description, args.matcher, pipeline_id, proposed))

    if args.dry_run:
        print("--dry-run: the tenant was NOT modified. Review the proposed payload, then re-run without --dry-run.")
        return 0

    # Re-read right before writing: if the table changed since the first read, stop rather than
    # overwrite someone else's concurrent change.
    latest = unwrap(dtctl(["get", "settings", "--schema", schema_id, "-o", "json", "--plain"] + ctx))[0]
    if (latest.get("value") or {}).get("routingEntries") != entries:
        raise SystemExit("The routing table changed since it was read. Nothing written; re-run the script.")

    print("Applying ...")
    print(dtctl(["apply", "-f", proposed, "-o", "json"] + ctx))
    print("Applied. Verify with:\n  dtctl get settings %s --context %s -o json --plain "
          "--jq '.value.routingEntries[] | {description, matcher, enabled}'" % (obj["objectId"], args.context))
    print("Roll back with:\n  dtctl apply -f %s --context %s" % (backup_path, args.context))
    return 0


if __name__ == "__main__":
    sys.exit(main())
