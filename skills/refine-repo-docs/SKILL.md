---
name: refine-repo-docs
description: Audit and revise a repository's documentation for accuracy (READMEs, architecture and design docs, deploy and ops guides, CONTRIBUTING, per-service or per-package READMEs, config examples, Helm NOTES, CLI help text, docstrings that document behaviour) by checking every verifiable claim against the code, configuration, CI and, where safe, the live deployment, then fixing what is wrong, missing or stale. Use whenever the user asks to make docs "up to date", "accurate", "match the code", "reflect recent changes", to refresh or audit a README or architecture doc, to document what changed in a session or release, or before handing a repo to someone else, even if they only say "check the docs" or "clean up the READMEs". Works in any language or stack. Not for writing brand-new docs from nothing, for prose style edits alone, or for generated API reference sites.
---

# Refine repository docs

Make the repo's documentation true. The goal is not prettier prose: it is that a reader who follows the docs
gets the behaviour the docs promise. Docs drift because code changes in one place and the same fact is written
in five others, so the work is mostly **finding every place a fact is stated and checking it against the source
of truth**.

Treat the code, config, and observed runtime behaviour as authoritative and the docs as claims to verify. When
the two disagree, the docs usually change. Sometimes the docs describe the intended behaviour and the code is
wrong; then report it instead of quietly rewriting the doc to match a bug.

## 1. Establish scope and what changed

1. `git status`, `git log --oneline -20`, and the diff since the docs were last touched
   (`git log -1 --format=%h -- '*.md'` then `git diff <that>..HEAD --stat`). Recent changes to code, config, ports,
   env vars, defaults, limits, deploy scripts and CI are where docs are most likely stale. If the user did work in
   this conversation, list those changes explicitly: they are the first things to propagate.
2. Inventory the docs, largest and most central first:
   ```bash
   git ls-files | grep -iE '\.(md|mdx|markdown|rst|adoc|txt)$|(^|/)(NOTES|README|CONTRIBUTING|CHANGELOG)[^/]*$|\.example$|\.sample$' | xargs wc -l | sort -n
   ```
   Also consider: `.env.example`, `*.tfvars.example`, Helm `templates/NOTES.txt`, CLI `--help` strings, script
   header comments and printed summaries, OpenAPI descriptions, Makefile help targets, comments in example config.
3. Decide what is out of scope and say so in the report: vendored or upstream copies, `LICENSE`/`NOTICE`
   text, generated files, and historical records (`CHANGELOG` entries, ADRs, release notes describe the past and
   should not be rewritten to match the present).

## 2. Build a fact sheet from the sources of truth

Before reading docs closely, collect the facts they are likely to state, from where those facts actually live:
ports, service names, env var names and defaults, CLI flags, file paths, commands, versions, resource limits,
counts ("18 images", "13 patterns"), IaC variables and outputs, CI job names and what they run, URLs and
routing rules. `references/claim-checklist.md` lists claim types and where to verify each; read it on the first
pass through an unfamiliar repo.

Then grep the docs for each changed or risky fact, so every occurrence is found, not just the first:

```bash
git ls-files '*.md' | xargs grep -nE '<old-value>|<env-var>|<port>|<flag>'
```

Searching for the *old* value of something that changed is the fastest way to find stale text.

## 3. Read the central docs in full and check every claim

Read the top-level README, architecture/design docs, and deploy/ops guides line by line. For each concrete
claim, either confirm it against the source (open the file, grep the code, render the template, run the
`--help`) or mark it for a fix. Skim per-component READMEs with targeted greps unless they were touched by the
recent changes, in which case read them fully too.

Look especially for:

* **Wrong**: values, names, defaults, commands or paths that no longer match. A command that would silently do
  the wrong thing (for example an upgrade command that drops a config file) matters more than a typo.
* **Missing**: features, settings, outputs, endpoints or operational behaviour that exist but are undocumented,
  especially anything added recently or anything a user would trip over (limits, restarts, access rules).
* **Inconsistent**: the same fact stated differently in two docs. Pick the true one and fix all of them.
* **Structural**: broken links and anchors, section numbering out of order, tables whose columns no longer
  match, diagrams that show removed components.

Run the bundled link checker (relative links, image paths and heading anchors in Markdown):

```bash
python3 <this-skill-dir>/scripts/check_links.py --exclude 'docs/upstream/*' --exclude '**/LICENSE*'
```

It exits non-zero and prints `file:line: target -> reason` for each broken link. Fix the link target, not the
checker's exclusions, unless the file is truly out of scope.

## 4. Verify against the running system when it is safe

If the repo is deployed and you have read-only access (a cluster, an instance, a staging URL), check claims
that only runtime can confirm: restart counts, actual resource usage, which routes answer, what a command
prints. This is how drift between "configured" and "true" shows up, for example a component that the docs
call stable but that is restarting every few days. Stay read-only: no restarts, applies or writes without the
user's go-ahead. Never open files that hold secrets (tfvars with tokens, `.env`, credential files) to check
a claim.

## 5. Fix the docs

* Make the smallest edit that makes the statement true, in the document's existing voice and format. Do not
  restyle or reorganise docs that are correct.
* State facts precisely and with their source of truth where useful (the variable name, the file, the
  default), so the next reader can re-verify.
* Document actual behaviour, including the unflattering parts (known restarts, limits, caveats), when a user
  would otherwise be surprised by it.
* When a number came from one observation (a measured size, a timing), say so rather than presenting it as a
  constant.
* Use placeholders (`<host>`, `<ip-with-dashes>`, `203.0.113.10`, `example.com`) instead of real IPs,
  hostnames, account IDs, tenant URLs, emails or internal system names. Docs get published; the user's
  infrastructure details should not.
* Text printed by scripts or templates (usage strings, summaries, NOTES) counts as documentation and can be
  updated the same way. Changing behaviour, defaults or limits does not: report those as findings and let the
  user decide.

## 6. Re-check, scan, and report

1. Re-run the link checker and any doc linters the repo has (`markdownlint`, `vale`, `helm lint` for NOTES,
   `bash -n`/`shellcheck` for edited scripts).
2. Scan the diff for anything sensitive before it is committed: IPs (`grep -E '([0-9]{1,3}\.){3}[0-9]{1,3}'`),
   internal hostnames, account or tenant IDs, tokens, emails, and anything the repo's `.gitignore` or the user has
   said must stay local.
3. Do not commit or push unless the user asked. If they did, write a commit message that groups the fixes.
4. Report to the user:
   * the fixes that matter, grouped as **wrong** (would mislead), **missing** (now documented), and
     **structural** (links, order), each with the file;
   * **findings outside the docs**: bugs, risky defaults or runtime problems discovered while verifying, with
     evidence, offered as follow-ups rather than fixed silently;
   * what was **not verified** (no access to the live system, a platform not tested) and what was out of scope.

Keep the report about what changed and why it matters. The user can read the diff for the rest.
