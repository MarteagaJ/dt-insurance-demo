#!/usr/bin/env python3
"""Keep tenant identifiers out of committed business-observability artifacts.

The files in business-observability/<slug>/ are meant to be committed and replayed into other
environments, so they carry no object IDs and no host-group or frontend scopes. The IDs of
applied objects live next to them in applied.ids.json, which is git-ignored.

Commands:
  record <file> <objectId> [--scope S]  remember the ID (and real scope) of an applied artifact
  stamp <file>                          print the file with its recorded ID and scope filled in,
                                        ready for `| dtctl apply -f -`
  strip <file>                          remove IDs, owners and tenant metadata from a read-back
                                        payload in place, replacing a non-environment scope with <SCOPE>
  check <folder>                        fail if any committable file holds an ID, scope, tenant URL or IP
  show <folder>                         list the recorded IDs

All commands take --ids PATH to use another ids file (e.g. one per target environment). The default
is applied.ids.json in the flow folder: the first ancestor of the file whose parent folder is
named business-observability (or the file's own folder if there is none).

Python 3.8+, standard library only.
"""
import argparse
import json
import os
import re
import sys

PLACEHOLDER_SCOPE = "<SCOPE>"
ID_REF = re.compile(r"<objectId of ([^>]+)>")
IGNORED_DIRS = {"backup", "results"}

SENSITIVE = [
    (re.compile(r"\b[a-z]{3}\d{5}\.(?:live|apps|sprint|dev)\.(?:dynatrace|dynatracelabs)\.com\b"), "tenant URL"),
    (re.compile(r"\b[a-z0-9]{8,}\.(?:live|apps)\.dynatrace\.com\b"), "tenant URL"),
    (re.compile(r"\b(?:HOST_GROUP|HOST|APPLICATION|PROCESS_GROUP|SERVICE|KUBERNETES_CLUSTER|MOBILE_APPLICATION)-[0-9A-F]{16}\b"), "entity ID"),
    (re.compile(r"\bvu9U3hXa3q0[A-Za-z0-9_-]{20,}\b"), "settings object ID"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "IPv4 address"),
    (re.compile(r"\b(?:\d{1,3}-){3}\d{1,3}\b"), "IPv4 address (dashed)"),
    (re.compile(r"\bdt0[cs]\d{2}\.[A-Z0-9]{24}\b"), "Dynatrace token"),
]
METADATA_KEYS = ("objectId", "owner", "modificationInfo", "author", "createdAt", "updatedAt",
                 "modifiedBy", "createdBy", "lastModifiedBy", "updateToken", "externalId", "searchSummary")


def flow_dir(path):
    d = os.path.dirname(os.path.abspath(path))
    probe = d
    while True:
        parent = os.path.dirname(probe)
        if os.path.basename(parent) == "business-observability":
            return probe
        if parent == probe:
            return d
        probe = parent


def ids_path(path, override=None):
    return os.path.abspath(override) if override else os.path.join(flow_dir(path), "applied.ids.json")


def load_ids(p):
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def key_for(path, ids_file):
    return os.path.relpath(os.path.abspath(path), os.path.dirname(ids_file)).replace(os.sep, "/")


def lookup(path, override=None):
    p = ids_path(path, override)
    return load_ids(p).get(key_for(path, p))


def cmd_record(a):
    p = ids_path(a.file, a.ids)
    ids = load_ids(p)
    rec = {"id": a.object_id}
    if a.scope:
        rec["scope"] = a.scope
    ids[key_for(a.file, p)] = rec
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(ids, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print("recorded %s -> %s in %s" % (key_for(a.file, p), a.object_id, p))


def cmd_stamp(a):
    p = ids_path(a.file, a.ids)
    ids = load_ids(p)
    with open(a.file, encoding="utf-8") as fh:
        text = fh.read()

    def ref(m):
        target = os.path.join(os.path.dirname(p), m.group(1))
        rec = ids.get(key_for(target, p))
        if not rec:
            raise SystemExit("no ID recorded for %s (referenced from %s)" % (m.group(1), a.file))
        return rec["id"]

    doc = json.loads(ID_REF.sub(ref, text))
    rec = ids.get(key_for(a.file, p))
    docs = doc if isinstance(doc, list) else [doc]
    if rec:
        if len(docs) != 1:
            raise SystemExit("%s holds %d objects; record and stamp one object per file" % (a.file, len(docs)))
        d = docs[0]
        if "schemaId" in d:
            d["objectId"] = rec["id"]
        else:
            d["id"] = rec["id"]
        if rec.get("scope"):
            d["scope"] = rec["scope"]
    for d in docs:
        if d.get("scope") == PLACEHOLDER_SCOPE:
            raise SystemExit("%s has scope %s and no recorded scope: record it with --scope first"
                             % (a.file, PLACEHOLDER_SCOPE))
    json.dump(doc, sys.stdout, indent=2)
    sys.stdout.write("\n")


def strip_obj(d, removed):
    for k in METADATA_KEYS:
        if k in d:
            removed.append(k)
            del d[k]
    if "schemaId" not in d and "id" in d and ("content" in d or "type" in d):
        removed.append("id")
        del d["id"]
    if "version" in d and "schemaId" not in d and "content" in d:
        removed.append("version")
        del d["version"]
    scope = d.get("scope")
    if scope and scope not in ("environment", PLACEHOLDER_SCOPE):
        removed.append("scope")
        d["scope"] = PLACEHOLDER_SCOPE


def cmd_strip(a):
    with open(a.file, encoding="utf-8") as fh:
        doc = json.load(fh)
    removed = []
    for d in (doc if isinstance(doc, list) else [doc]):
        strip_obj(d, removed)
    with open(a.file, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    print("stripped %s: %s" % (a.file, ", ".join(sorted(set(removed))) or "nothing to strip"))


def committable(folder):
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for f in files:
            if f.endswith(".ids.json"):
                continue
            yield os.path.join(root, f)


def cmd_check(a):
    problems = []
    for path in committable(a.folder):
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except UnicodeDecodeError:
            continue
        for rx, what in SENSITIVE:
            for m in rx.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                problems.append("%s:%d: %s" % (path, line, what))
        if path.endswith(".json"):
            try:
                doc = json.loads(text)
            except ValueError as exc:
                problems.append("%s: invalid JSON (%s)" % (path, exc))
                continue
            for d in (doc if isinstance(doc, list) else [doc]):
                if not isinstance(d, dict):
                    continue
                for k in ("objectId", "owner", "modificationInfo"):
                    if k in d:
                        problems.append("%s: top-level %s" % (path, k))
                if "id" in d and "schemaId" not in d and ("content" in d or "type" in d):
                    problems.append("%s: top-level dashboard id" % path)
                scope = d.get("scope")
                if scope and scope not in ("environment", PLACEHOLDER_SCOPE):
                    problems.append("%s: scope %s (use %s and record the real scope)" % (path, "<redacted>", PLACEHOLDER_SCOPE))
    for p in problems:
        print(p)
    if problems:
        print("%d problem(s). Strip them (artifact_ids.py strip) before committing." % len(problems))
        return 1
    print("clean: no IDs, scopes, tenant URLs, IPs or tokens in committable files under %s" % a.folder)
    return 0


def cmd_show(a):
    p = os.path.abspath(a.ids) if a.ids else os.path.join(os.path.abspath(a.folder), "applied.ids.json")
    for k, v in sorted(load_ids(p).items()):
        print("%-60s %s%s" % (k, v["id"], ("  scope=" + v["scope"]) if v.get("scope") else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record"); r.add_argument("file"); r.add_argument("object_id"); r.add_argument("--scope")
    s = sub.add_parser("stamp"); s.add_argument("file")
    t = sub.add_parser("strip"); t.add_argument("file")
    c = sub.add_parser("check"); c.add_argument("folder")
    w = sub.add_parser("show"); w.add_argument("folder")
    for p in (r, s, t, c, w):
        p.add_argument("--ids")
    a = ap.parse_args()
    return {"record": cmd_record, "stamp": cmd_stamp, "strip": cmd_strip,
            "check": cmd_check, "show": cmd_show}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
