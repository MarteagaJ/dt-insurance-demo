#!/usr/bin/env python3
"""Create the Lakeside Mutual RUM frontends, application detection rules and user identifier setup with dtctl.

Idempotent: frontends that already exist (matched by frontendName) are reused, and the Lakeside detection rules
(matched by their description prefix) are only rewritten when they differ from the desired list. Rules owned by
other applications in the environment are never touched.

    python3 deploy/dynatrace/rum/configure_rum.py --context <dtctl-context> --host <public-ip-or-dns> [--dry-run]
        [--prune-unmanaged]

For every host, the host-routed names <prefix>.<domain> on port 80 (agents., underwriting., control., locust.,
portal.) are routed too: <domain> is <ip-with-dashes>.sslip.io for an IP host, or the DNS host itself.

Frontends created in the UI need a detection rule at creation time; those placeholder rules point at a Lakeside
frontend but are not managed here. They are reported, and removed with --prune-unmanaged.

User identifier (config section "userIdentifier", skip with --skip-user-identifier), as in the Dynatrace doc
"Enrich the user identifier from event properties":
  * every RUM frontend captures the signed-in user's email from the page (#lm-signed-in-user, data-user-email) as
    event_properties.user_email (schema builtin:rum.web.capture-properties; other captured properties are kept);
  * an OpenPipeline user-events pipeline "[lakeside-mutual] User identifier" sets
    user.identifier = event_properties.user_email (plus extraFields on every Lakeside event);
  * a user-events route for the Lakeside frontends to that pipeline, placed first (routes are first-match).
    Other teams' routes are kept as they are, in their order.

Needs dtctl logged in to the target environment with settings:objects:read/write and, to create frontends,
rum:frontends:write (a dtctl context at safety level dangerously-unrestricted, or a platform token with that scope).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DETECTION_SCHEMA = "builtin:rum.web.app-detection"
FRONTEND_NAME_SCHEMA = "builtin:rum.frontend.name"
CAPTURE_SCHEMA = "builtin:rum.web.capture-properties"
PIPELINES_SCHEMA = "builtin:openpipeline.user.events.pipelines"
ROUTING_SCHEMA = "builtin:openpipeline.user.events.routing"
CONFIG = Path(__file__).with_name("lakeside-rum.json")


def dtctl(args: list[str], context: str, stdin: str | None = None, check: bool = True) -> dict:
    env = dict(os.environ, DTCTL_CONTEXT=context)
    proc = subprocess.run(["dtctl", *args, "--plain", "-o", "json"], input=stdin, capture_output=True, text=True,
                          env=env)
    out = proc.stdout.strip() or proc.stderr.strip()
    try:
        data = json.loads(out) if out else {}
    except json.JSONDecodeError:
        data = {"ok": proc.returncode == 0, "raw": out}
    if check and (proc.returncode != 0 or (isinstance(data, dict) and data.get("ok") is False)):
        err = data.get("error", data) if isinstance(data, dict) else data
        sys.exit("dtctl %s failed: %s" % (" ".join(args[:3]), json.dumps(err)[:600]))
    return data


def result(data):
    return data.get("result", data) if isinstance(data, dict) else data


def list_settings(schema: str, context: str, scope: str | None = None) -> list[dict]:
    args = ["get", "settings", "--schema", schema, "--limit", "0"] + (["--scope", scope] if scope else [])
    return result(dtctl(args, context)) or []


def write_setting(schema: str, scope: str, value: dict, context: str, object_id: str | None = None) -> str:
    """Create a settings object, or replace the value of an existing one. Returns the object id."""
    if object_id is None:
        created = result(dtctl(["create", "settings", "-f", "-", "--schema", schema, "--scope", scope], context,
                               stdin=json.dumps(value)))
        if isinstance(created, list):
            created = created[0] if created else {}
        return created.get("objectId") or created.get("id") or ""
    doc = {"objectId": object_id, "schemaId": schema, "scope": scope, "value": value}
    dtctl(["apply", "-f", "-"], context, stdin=json.dumps(doc))
    return object_id


def subset(actual, wanted) -> bool:
    """True when every key in wanted is in actual with the same value (the API adds defaults to what it returns)."""
    if isinstance(wanted, dict):
        return isinstance(actual, dict) and all(subset(actual.get(k), v) for k, v in wanted.items())
    if isinstance(wanted, list):
        return isinstance(actual, list) and len(actual) == len(wanted) and all(map(subset, actual, wanted))
    return actual == wanted


def dql_string(value: str) -> str:
    return json.dumps(value)  # a JSON string literal is a valid DQL string literal


def vhost_domains(cfg: dict, hosts: list[str]) -> list[str]:
    """Base domains for host-based routing: an IPv4 host maps to its wildcard DNS name (1-2-3-4.sslip.io)."""
    suffix, out = cfg.get("wildcardDnsSuffix", "sslip.io"), []
    for h in hosts:
        parts = h.split(".")
        is_ip = len(parts) == 4 and all(p.isdigit() and int(p) < 256 for p in parts)
        out.append("%s.%s" % ("-".join(parts), suffix) if is_ip else h)
    return out


def desired_rules(cfg: dict, hosts: list[str], apps: dict[str, str]) -> list[dict]:
    internal, prefix, rules = cfg["internalHost"], cfg["rulePrefix"], []
    domains = vhost_domains(cfg, hosts)
    for fe in cfg["frontends"]:
        app = apps.get(fe["frontendName"], "<new %s>" % fe["frontendName"])
        # Host-routed names first: exact domains, so their position relative to the port rules does not matter.
        for d in domains:
            for hp in fe.get("hostPrefixes", []):
                rules.append({"applicationId": app, "matcher": "DOMAIN_EQUALS", "pattern": "%s.%s" % (hp, d),
                              "description": "%s %s (host-routed)" % (prefix, fe["displayName"])})
        if fe.get("domainRule"):
            for host in dict.fromkeys([*hosts, *domains, internal]):
                rules.append({"applicationId": app, "matcher": "DOMAIN_EQUALS", "pattern": host,
                              "description": "%s %s: any port not matched above" % (prefix, fe["displayName"])})
            continue
        patterns = ["%s:%d" % (h, fe["lbPort"]) for h in hosts]
        patterns += ["%s:%d" % (internal, fe["lbPort"]), "%s:%d" % (internal, fe["containerPort"])]
        for pattern in patterns:
            rules.append({"applicationId": app, "matcher": "URL_CONTAINS", "pattern": pattern,
                          "description": "%s %s" % (prefix, fe["displayName"])})
    return rules


def configure_user_identifier(cfg: dict, apps: dict[str, str], context: str, dry_run: bool) -> None:
    ui, prefix = cfg["userIdentifier"], cfg["rulePrefix"]
    prop = ui["eventProperty"]

    # 3. Capture the signed-in user on every RUM frontend ----------------------------------------------------
    rule = {"propertyKey": prop, "capturingSteps": ui["capturingSteps"]}
    for fe in cfg["frontends"]:
        if not fe["enableRum"]:
            continue
        scope = apps.get(fe["frontendName"])
        if scope is None:
            print("capture  %-34s would add event_properties.%s once the frontend exists" % (fe["frontendName"], prop))
            continue
        objs = list_settings(CAPTURE_SCHEMA, context, scope)
        obj = objs[0] if objs else None
        value = dict(obj["value"]) if obj else {"capturedEventProperties": [], "allowedApiReportedProperties": []}
        props = list(value.get("capturedEventProperties") or [])
        mine = [p for p in props if p.get("propertyKey") == prop]
        if len(mine) == 1 and subset(mine[0], rule):
            print("capture  %-34s event_properties.%s already as desired" % (fe["frontendName"], prop))
            continue
        value["capturedEventProperties"] = [p for p in props if p.get("propertyKey") != prop] + [rule]
        value.setdefault("allowedApiReportedProperties", [])
        steps = " -> ".join("%s %s" % (s["captureType"], s.get("captureValue", "")) for s in ui["capturingSteps"])
        print("capture  %-34s %s event_properties.%s: %s" % (
            fe["frontendName"], "would set" if dry_run else "setting", prop, steps))
        if not dry_run:
            write_setting(CAPTURE_SCHEMA, scope, value, context, obj["objectId"] if obj else None)

    # 4. Pipeline: event property -> user.identifier ---------------------------------------------------------
    processors = [{
        "id": "lakeside-user-identifier", "type": "dql", "enabled": True,
        "description": "Set user identifier from event_properties.%s" % prop,
        "matcher": "isNotNull(event_properties.%s)" % prop,
        "dql": {"script": "fieldsAdd user.identifier = event_properties.%s" % prop},
    }]
    extra = ui.get("extraFields") or {}
    if extra:
        processors.append({
            "id": "lakeside-extra-fields", "type": "dql", "enabled": True,
            "description": "Fields a catch-all user-events route would otherwise add",
            "matcher": "true",
            "dql": {"script": "fieldsAdd " + ", ".join("%s = %s" % (k, dql_string(v)) for k, v in extra.items())},
        })
    pipeline = {"customId": ui["pipeline"]["customId"], "displayName": ui["pipeline"]["displayName"],
                "processing": {"processors": processors}}
    existing = [o for o in list_settings(PIPELINES_SCHEMA, context)
                if o["value"].get("customId") == pipeline["customId"]]
    pipeline_id = existing[0]["objectId"] if existing else None
    if existing and subset(existing[0]["value"], pipeline):
        print("pipeline %-34s already as desired" % pipeline["displayName"])
    else:
        print("pipeline %-34s %s:" % (pipeline["displayName"], ("would " if dry_run else "") +
                                      ("update" if existing else "create")))
        for p in processors:
            print("  - when %s: %s" % (p["matcher"], p["dql"]["script"]))
        if not dry_run:
            pipeline_id = write_setting(PIPELINES_SCHEMA, "environment", pipeline, context, pipeline_id)
            if not pipeline_id:  # look it up if create did not echo the id
                pipeline_id = next((o["objectId"] for o in list_settings(PIPELINES_SCHEMA, context)
                                    if o["value"].get("customId") == pipeline["customId"]), None)
            if not pipeline_id:
                sys.exit("pipeline created but its object id was not found; re-run")

    # 5. Route the Lakeside frontends to it, ahead of every other route -------------------------------------
    names = [fe["frontendName"] for fe in cfg["frontends"]]
    entry = {"description": "%s Lakeside Mutual frontends: user identifier" % prefix, "enabled": True,
             "matcher": " or ".join("frontend.name == %s" % dql_string(n) for n in names),
             "pipelineType": "custom", "pipelineId": pipeline_id or "<new pipeline>"}
    routing = list_settings(ROUTING_SCHEMA, context, "environment")
    obj = routing[0] if routing else None
    entries = list((obj or {}).get("value", {}).get("routingEntries") or [])
    others = [e for e in entries if not (e.get("description") or "").startswith(prefix)]
    desired = [entry] + others if ui.get("routeFirst", True) else others + [entry]
    if len(entries) == len(desired) and all(subset(a, b) for a, b in zip(entries, desired)):
        print("route    %-34s already as desired (%d other route(s) after it)" % ("Lakeside frontends", len(others)))
        return
    print("route    %s user-events routing (first match wins):" % ("would set" if dry_run else "setting"))
    for i, e in enumerate(desired, 1):
        print("  %d. %-60s %s" % (i, (e.get("description") or "")[:60], e["matcher"][:90]))
    if dry_run:
        return
    # Re-read right before writing so another team's route added meanwhile is not lost.
    fresh = list_settings(ROUTING_SCHEMA, context, "environment")
    if [e.get("description") for e in ((fresh[0]["value"].get("routingEntries") or []) if fresh else [])] != \
            [e.get("description") for e in entries]:
        sys.exit("user-events routing changed while this ran; re-run")
    value = dict(obj["value"]) if obj else {}
    value["routingEntries"] = desired
    write_setting(ROUTING_SCHEMA, "environment", value, context, obj["objectId"] if obj else None)
    print("route    done")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--context", default=os.environ.get("DTCTL_CONTEXT"), help="dtctl context (or DTCTL_CONTEXT)")
    ap.add_argument("--host", action="append", default=[], help="public host of the demo (repeatable): "
                    "Elastic IP, load balancer DNS name, ...")
    ap.add_argument("--config", default=str(CONFIG))
    ap.add_argument("--dry-run", action="store_true", help="show the plan, change nothing")
    ap.add_argument("--skip-user-identifier", action="store_true",
                    help="leave the capture rules, user-events pipeline and route alone")
    ap.add_argument("--prune-unmanaged", action="store_true",
                    help="delete detection rules that point at a Lakeside frontend but are not managed by this script")
    args = ap.parse_args()
    if not args.context:
        ap.error("--context (or DTCTL_CONTEXT) is required")
    cfg = json.loads(Path(args.config).read_text())
    hosts = [h.strip().lower() for h in args.host if h.strip()]
    if not hosts:
        print("warning: no --host given; only the in-cluster host %r will be routed" % cfg["internalHost"])

    # 1. Frontends ------------------------------------------------------------------------------------------
    def frontend_apps() -> dict[str, str]:
        return {o["value"]["frontendName"]: o["scope"] for o in list_settings(FRONTEND_NAME_SCHEMA, args.context)}

    apps = frontend_apps()
    for fe in cfg["frontends"]:
        if fe["frontendName"] in apps:
            print("frontend %-34s exists      %s" % (fe["frontendName"], apps[fe["frontendName"]]))
            continue
        body = {k: fe[k] for k in ("displayName", "frontendName", "type", "enableRum")}
        if args.dry_run:
            print("frontend %-34s would create (RUM %s)" % (fe["frontendName"], "on" if fe["enableRum"] else "off"))
            continue
        created = result(dtctl(["exec", "api", "/platform/rum/v1/frontends", "-X", "POST", "-d", "@-"],
                               args.context, stdin=json.dumps(body)))
        print("frontend %-34s created     %s" % (fe["frontendName"], created.get("id", created)))
    if not args.dry_run:
        wanted = {fe["frontendName"] for fe in cfg["frontends"]}
        for _ in range(30):  # the APPLICATION id behind a new frontend shows up in settings after a moment
            apps = frontend_apps()
            if wanted <= set(apps):
                break
            time.sleep(2)
        missing = wanted - set(apps)
        if missing:
            sys.exit("frontends not visible in settings yet: %s; re-run in a minute" % ", ".join(sorted(missing)))

    # 2. Detection rules ------------------------------------------------------------------------------------
    desired = desired_rules(cfg, hosts, apps)
    existing = list_settings(DETECTION_SCHEMA, args.context)
    prefix = cfg["rulePrefix"]
    ours = [o for o in existing if (o["value"].get("description") or "").startswith(prefix)]
    foreign = [o for o in existing if o not in ours]

    lakeside_apps = {apps[fe["frontendName"]] for fe in cfg["frontends"] if fe["frontendName"] in apps}
    unmanaged = [o for o in foreign if o["value"]["applicationId"] in lakeside_apps]
    for o in unmanaged:  # e.g. the placeholder rule the UI requires when a frontend is created there
        v = o["value"]
        action = "would delete" if args.dry_run else "deleting"
        print("unmanaged rule %s %r -> %s (Lakeside frontend): %s" % (
            v["matcher"], v["pattern"], v["applicationId"],
            action if args.prune_unmanaged else "left in place; remove with --prune-unmanaged"))
        if args.prune_unmanaged and not args.dry_run:
            dtctl(["delete", "settings", o["objectId"], "-y"], args.context)
    for o in foreign:  # warn about other teams' rules that could catch Lakeside traffic first
        if o in unmanaged:
            continue
        p = o["value"]["pattern"].lower()
        if any(p in h or h in p for h in [*hosts, cfg["internalHost"]]):
            print("warning: rule %s %r -> %s may match Lakeside traffic before the Lakeside rules"
                  % (o["value"]["matcher"], o["value"]["pattern"], o["value"]["applicationId"]))

    def key(v: dict) -> tuple:
        return (v["applicationId"], v["matcher"], v["pattern"], v.get("description") or "")

    if [key(o["value"]) for o in ours] == [key(r) for r in desired]:
        print("detection rules: %d Lakeside rules already as desired" % len(ours))
    else:
        print("detection rules: replacing %d Lakeside rule(s) with %d, appended after %d other rule(s):"
              % (len(ours), len(desired), len(foreign)))
        for i, r in enumerate(desired, 1):
            print("  %2d. %-15s %-28s -> %s" % (i, r["matcher"], r["pattern"], r["applicationId"]))
        if not args.dry_run:
            for o in ours:
                dtctl(["delete", "settings", o["objectId"], "-y"], args.context)
            for r in desired:  # created in order; a new object without insertAfter goes to the end of the list
                dtctl(["create", "settings", "-f", "-", "--schema", DETECTION_SCHEMA, "--scope", "environment"],
                      args.context, stdin=json.dumps(r))
            print("detection rules: done")

    # 3-5. User identifier ----------------------------------------------------------------------------------
    if cfg.get("userIdentifier") and not args.skip_user_identifier:
        configure_user_identifier(cfg, apps, args.context, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
