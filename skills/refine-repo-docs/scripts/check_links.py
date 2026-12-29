#!/usr/bin/env python3
"""Check relative links, image paths and heading anchors in a repository's Markdown files.

Usage:
  python3 check_links.py [--root DIR] [--exclude GLOB ...] [FILE ...]

With no FILE arguments it checks every Markdown file tracked by git under --root (default: the
current directory), or every *.md file when the directory is not a git checkout. External links
(http, https, mailto, ...) are not fetched. Prints "file:line: target -> reason" for each broken
link and exits 1 if any were found, 0 otherwise. Standard library only.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys
from urllib.parse import unquote

MD_EXT = (".md", ".mdx", ".markdown")
SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
INLINE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+[\"'(][^)]*)?\)")
REFDEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
HTML_SRC = re.compile(r"<(?:a|img)\b[^>]*?\b(?:href|src)=[\"']([^\"']+)[\"']", re.I)
HTML_ID = re.compile(r"<[a-z]+\b[^>]*?\b(?:id|name)=[\"']([^\"']+)[\"']", re.I)
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


def list_files(root, excludes):
    try:
        out = subprocess.check_output(["git", "-C", root, "ls-files"], stderr=subprocess.DEVNULL, text=True)
        files = [f for f in out.splitlines() if f.lower().endswith(MD_EXT)]
    except (subprocess.CalledProcessError, FileNotFoundError):
        files = []
        for d, dirs, names in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x != "node_modules"]
            files += [os.path.relpath(os.path.join(d, n), root) for n in names if n.lower().endswith(MD_EXT)]
    return [f for f in sorted(files) if not excluded(f, excludes)]


def excluded(path, excludes):
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(os.path.basename(path), g) for g in excludes)


def strip_inline_code(line):
    return re.sub(r"(`+).*?\1", "", line)


def slugify(text):
    """GitHub-style heading anchor."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)  # links -> their text
    text = re.sub(r"<[^>]+>", "", text)  # inline HTML
    text = text.replace("`", "").strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


_anchor_cache = {}


def anchors(path):
    if path in _anchor_cache:
        return _anchor_cache[path]
    found, seen, in_fence = set(), {}, None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = FENCE.match(line)
            if m:
                marker = m.group(1)[0]
                in_fence = None if in_fence == marker else (in_fence or marker)
                continue
            if in_fence:
                continue
            found.update(HTML_ID.findall(line))
            h = HEADING.match(line)
            if h:
                base = slugify(h.group(2))
                n = seen.get(base, 0)
                found.add(base if n == 0 else f"{base}-{n}")
                seen[base] = n + 1
    _anchor_cache[path] = found
    return found


def links(path):
    in_fence = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            m = FENCE.match(line)
            if m:
                marker = m.group(1)[0]
                in_fence = None if in_fence == marker else (in_fence or marker)
                continue
            if in_fence:
                continue
            text = strip_inline_code(line)
            targets = [t for t in INLINE.findall(text)] + HTML_SRC.findall(text)
            r = REFDEF.match(text)
            if r:
                targets.append(r.group(1))
            for t in targets:
                yield lineno, t.strip("<>")


def check(root, files):
    broken = []
    for rel in files:
        src = os.path.join(root, rel)
        for lineno, target in links(src):
            if not target or SCHEME.match(target) or target.startswith("//"):
                continue
            path_part, _, frag = target.partition("#")
            path_part = unquote(path_part.split("?", 1)[0])
            if path_part.startswith("/"):
                dest = os.path.normpath(os.path.join(root, path_part.lstrip("/")))
            elif path_part:
                dest = os.path.normpath(os.path.join(os.path.dirname(src), path_part))
            else:
                dest = src
            if not os.path.exists(dest):
                broken.append((rel, lineno, target, "missing file"))
                continue
            if frag and os.path.isfile(dest) and dest.lower().endswith(MD_EXT):
                if unquote(frag).lower() not in {a.lower() for a in anchors(dest)}:
                    broken.append((rel, lineno, target, "missing anchor"))
    return broken


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="Markdown files to check (default: all tracked Markdown files)")
    ap.add_argument("--root", default=".", help="repository root (default: current directory)")
    ap.add_argument("--exclude", action="append", default=[], help="glob to skip, repeatable (matched on path and file name)")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    files = [os.path.relpath(os.path.abspath(f), root) for f in args.files] or list_files(root, args.exclude)
    broken = check(root, files)
    for rel, lineno, target, reason in broken:
        print(f"{rel}:{lineno}: {target} -> {reason}")
    print(f"{len(files)} files checked, {len(broken)} broken link(s)", file=sys.stderr)
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
