#!/usr/bin/env python3
"""Every link in a Markdown file of this repository leads somewhere (offline).

* In every tracked Markdown file, a relative link names a tracked file or folder, and its ``#anchor`` a heading of
  the Markdown file that it points to.
* A page of the lab site (``deploy/k8s/lab-content/pages/``) links to other pages by site path: ``/water`` is
  ``water.md`` and ``/start/contact`` is ``start__contact.md``.
* In the current guides (``CURRENT``), a path in backticks that begins with a folder of the repository also exists.
  Dated reviews, designs and research are history: only their links are checked.

Links to other sites are not fetched. Exit 1 with one line for each dead link or path.
"""

from __future__ import annotations

import posixpath
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB_PAGES = "deploy/k8s/lab-content/pages/"
CURRENT = ("AGENTS.md", "README.md", "OWNERSHIP.md", "docs/SERVICE_MAP.md", "docs/agents/", "docs/runbooks/")

# Folders that a build makes and Git ignores.
GENERATED = ("firmware/artifacts",)
# A recovery that lost this claim takes its file out of Git, and its pull request must still pass.
RECOVERY = re.compile(r"deploy/k8s/overlays/prod/db-data(-\d+)?-protected-pvc\.yaml")

FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,}).*?(?:^ {0,3}(?P=fence)[`~]*\s*$|\Z)", re.M | re.S)
CODE_SPAN = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
INLINE = re.compile(r"""\]\(\s*(?:<([^>\n]+)>|([^)\s]+))(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""")
REFERENCE = re.compile(r"^ {0,3}\[[^\]\n]+\]:\s*<?([^>\s]+)>?", re.M)
ELSEWHERE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:|//")
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.M)
HTML_ID = re.compile(r"""\b(?:id|name)=["']([^"']+)["']""")


def anchors(text: str) -> set[str]:
    """The heading anchors GitHub gives a Markdown text, and its explicit HTML ids."""
    text = FENCE.sub("", text)
    found: set[str] = set(HTML_ID.findall(text))
    seen: dict[str, int] = {}
    for heading in HEADING.findall(text):
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").replace("*", "")
        slug = re.sub(r"[^\w\- ]", "", plain.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(f"{slug}-{count}" if count else slug)
    return found


def links(text: str) -> list[str]:
    """Link targets outside code."""
    text = CODE_SPAN.sub("`code`", FENCE.sub("", text))
    return [a or b for a, b in INLINE.findall(text)] + REFERENCE.findall(text)


def named_paths(text: str, folders: set[str]) -> list[str]:
    """Paths in backticks that begin with a folder of the repository; patterns and placeholders are left out."""
    found = []
    for _, span in CODE_SPAN.findall(FENCE.sub("", text)):
        path = re.sub(r"(?:::.*|:\d[\d,-]*)$", "", span.strip())
        if re.fullmatch(r"[\w.@-]+(?:/[\w.@-]+)*/?", path) and "/" in path and path.split("/")[0] in folders:
            found.append(path.rstrip("/"))
    return found


def check(root: Path, tracked: list[str]) -> list[str]:
    files = {path for path in tracked if (root / path).exists()}
    known = set(files)
    for path in files:
        while path := posixpath.dirname(path):
            known.add(path)
    folders = {path.split("/")[0] for path in files if "/" in path}
    cache: dict[str, set[str]] = {}
    problems = []
    for source in sorted(path for path in files if path.endswith(".md")):
        text = (root / source).read_text(encoding="utf-8")
        for link in links(text):
            if ELSEWHERE.match(link):
                continue
            path, _, anchor = link.partition("#")
            path = path.partition("?")[0]
            if not path:
                target = source
            elif path.startswith("/"):
                if not source.startswith(LAB_PAGES):
                    problems.append(f"{source}: {link}: a link in the repository is relative")
                    continue
                target = LAB_PAGES + (path.strip("/").replace("/", "__") or "index") + ".md"
            else:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
            if target not in known and target != ".":
                problems.append(f"{source}: {link}: no such file")
            elif anchor and target.endswith(".md"):
                if target not in cache:
                    cache[target] = anchors((root / target).read_text(encoding="utf-8"))
                if anchor not in cache[target]:
                    problems.append(f"{source}: {link}: no such heading")
        if source.startswith(CURRENT):
            problems += [
                f"{source}: `{path}`: no such file"
                for path in named_paths(text, folders)
                if path not in known and not path.startswith(GENERATED) and not RECOVERY.fullmatch(path)
            ]
    return problems


def main() -> int:
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
    problems = check(ROOT, [path for path in tracked if path])
    for problem in problems:
        print(problem)
    print(f"{len(problems)} dead links or paths" if problems else "every Markdown link and named path exists")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
