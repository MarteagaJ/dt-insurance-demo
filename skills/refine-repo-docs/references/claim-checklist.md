# Claim checklist: what docs state and where to verify it

Use this as a prompt list, not a script: skip rows that do not apply to the repo.

| Claim in the docs | Verify against |
|---|---|
| Ports, listen addresses | App config (`application.properties`/`.yml`, `server.listen`, `PORT` defaults in code), Dockerfile `EXPOSE`, compose `ports:`, k8s/Helm Service and container ports, reverse-proxy configs (nginx, Envoy, Traefik), IaC security groups/firewalls |
| Routing, URL paths, host names | Proxy/gateway config (server blocks, `location`, `server_name`, ingress rules), router definitions in code, API specs |
| Env var names and defaults | Grep the code for the name (`getenv`, `process.env`, `os.environ`, `@Value("${...}")`, `envconfig`), entrypoint scripts (`${VAR:-default}`), compose/Helm env blocks, `.env.example`. Mind framework name mapping (Spring relaxed binding: `a.b-c.d-e` ↔ `A_BC_DE`) |
| Config keys and defaults | Config schema/structs, `values.yaml`, defaults in code, IaC `variable` blocks |
| CLI commands and flags | The script or binary itself (`--help`, argument parser), Makefile targets, `package.json` scripts. Check that every file a command references exists and that flags are still accepted |
| Deploy/upgrade procedures | The actual scripts (bootstrap, deploy, CI), what values files they pass, required privileges (`sudo`, ownership), ordering requirements. Compare the documented manual command to what the automated script runs |
| Resource limits, sizing, JVM/runtime options | Helm values and overlays, compose `deploy.resources`, k8s manifests, entrypoint defaults (`JAVA_OPTS`, `NODE_OPTIONS`, `GOMEMLIMIT`), and live usage if available |
| API behaviour, list sizes, pagination, limits | Controller/handler code, repository queries, request parameter defaults |
| Versions (language, runtime, base images, tools) | Dockerfiles, lockfiles, `go.mod`, `pom.xml`/`build.gradle`, `package.json` `engines`, `.tool-versions`, CI setup actions |
| Counts ("N services", "N images", "N patterns") | Count the real list: CI matrix, compose services, directories, the flags file |
| IaC inputs and outputs | `variables.tf`/`outputs.tf` (names, defaults, validation), Pulumi/CDK config, example tfvars |
| CI behaviour | `.github/workflows/*`, `.gitlab-ci.yml`, etc.: triggers, job steps, what is linted or tested |
| Access and security rules | Security groups, network policies, `loadBalancerSourceRanges`, auth middleware, CORS config. Note controls a platform ignores |
| Monitoring/observability setup | Agent/operator manifests, exporter config, detection or alerting rules kept in the repo, script that applies them |
| Diagrams (ASCII, Mermaid, images) | Component list and connections in compose/Helm/code. Removed or renamed components are the usual drift |
| Links and anchors | `scripts/check_links.py`; for external links, only spot-check ones the recent changes touched |
| Runtime claims ("stable", "restarts", "takes N minutes", "page is N MB") | Live system, read-only: pod restart counts and last-terminated reasons, resource usage, timing a request |

## Common drift patterns

* A default changed in code, but the README table and every component README still show the old value.
* A new feature added to the code and one doc, missing from the overview, the architecture contract and the
  deploy guide.
* A manual command in a guide that predates a script change (missing flag, missing file, missing `sudo`).
* Links that broke when files moved (upstream code imported into subdirectories, docs folders renamed).
* Numbered sections reordered by later edits.
* Examples that use the old token, key or ID format.
* Docs that describe access from "anywhere" after access was restricted, or the reverse.
