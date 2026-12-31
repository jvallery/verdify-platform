#!/usr/bin/env python3
"""Check where the image digests that a pull request changes come from.

For each digest below deploy/ that differs from the base on main, of an image that this repository builds:

  origin  a successful image job of build.yml or weekly-rebuild.yml, on branch main and at a commit on main,
          has exactly this digest for exactly this image as its result in its log. A line
          "Estate-CI-Pin: <file> <image> <digest> <commit> <run>" in the pull request or its commits only says
          which run to read first. Without one, the newest runs are searched.
  age     its commit is not older than the commit of the digest that it replaces.

A pull request whose title begins with rollback (also after a prefix such as "deploy:") may go back to an older digest, also to one whose log GitHub has
deleted (after 90 days), if a commit on main pinned that digest for the same image before. The text does not count:
many a text says how to roll back. The migrate image is the exception: a rollback too may not move it to an older
build, because it has to hold every migration that the database has applied (docs/runbooks/prod-promotion.md).

Copies of upstream images (registry.vallery.net/jvallery/mirror-*) are not built here: they are listed and not
checked. Any other image fails, and so does a digest that belongs to no image name, or an image built here that is
named without a digest where main has none such. When GitHub or git does not answer, the check fails.

It trusts the build log and does not verify the signature of the image. It reads the files as text and does not render
them, so it finds mistakes, not a pin that somebody hides on purpose.

Needs GITHUB_TOKEN with actions: read, the full history of main and PyYAML.
"""

from __future__ import annotations

import functools
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import yaml

OURS = "registry.vallery.net/verdifyconsultancy/"
MIGRATE = OURS + "verdify-migrate"  # never goes back, whatever the title says
UPSTREAM_COPY = "registry.vallery.net/jvallery/mirror-"
WORKFLOWS = (".github/workflows/weekly-rebuild.yml", ".github/workflows/build.yml")  # searched in this order
EVENTS = ("push", "schedule", "workflow_dispatch")
MAIN = "origin/main"
DIGEST = r"sha256:[0-9a-f]{64}"
REFERENCE = re.compile(rf"([A-Za-z0-9][\w./:-]*)@({DIGEST})(?![0-9A-Za-z])")
ANY_DIGEST = re.compile(r"sha(?:256|512):[0-9A-Za-z]+")  # a malformed one too
RECORD = re.compile(rf"^[*\s]*Estate-CI-Pin: \S+ (\S+) ({DIGEST}) [0-9a-f]{{40}} (\d+)\s*$", re.M)
ROLLBACK = re.compile(r"\s*(?:[\w()/ -]+:\s*)?roll[ -]?back\b", re.I)
SEARCHED_PAGES = 2  # of 100 runs for each workflow
RETRY_AFTER = (2, 5, 15)


class NoAnswer(Exception):
    """GitHub did not answer, or not with what the check needs."""


def git(*args, check=True, **options):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True, **options).stdout


class GitHub:
    def __init__(self, repository, token, api):
        self.repository, self.token, self.root = repository, token, f"{api}/repos/{repository}/"

    def get(self, path):
        """The body of an answer, or None if GitHub says that it does not have it (any more)."""
        request = urllib.request.Request(self.root + path, headers={"Accept": "application/vnd.github+json"})
        # Not sent on to the store that a log is redirected to.
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        for wait in (*RETRY_AFTER, None):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return response.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as error:
                if error.code in (404, 410):
                    return None
                problem = f"HTTP {error.code}"
            except (OSError, http.client.HTTPException) as error:
                problem = type(error).__name__
            if wait is None:
                raise NoAnswer(f"GitHub did not answer {path.split('?')[0]}: {problem}")
            time.sleep(wait)

    def json(self, path):
        body = self.get(path)
        try:
            return None if body is None else json.loads(body)
        except ValueError:
            raise NoAnswer(f"GitHub gave no JSON for {path.split('?')[0]}") from None

    @functools.cache  # noqa: B019 - one short-lived object
    def run(self, number):
        return self.json(f"actions/runs/{number}")

    @functools.cache  # noqa: B019
    def jobs(self, number):
        found = []
        for page in range(1, 11):
            answer = self.json(f"actions/runs/{number}/jobs?filter=all&per_page=100&page={page}")
            found += (answer or {}).get("jobs", [])
            if len(found) >= (answer or {}).get("total_count", 0):
                break
        return found

    @functools.cache  # noqa: B019
    def log(self, job):
        return self.get(f"actions/jobs/{job}/logs")

    @functools.cache  # noqa: B019
    def runs(self, workflow, page, until):
        query = {"branch": "main", "per_page": 100, "page": page} | ({"created": f"<={until}"} if until else {})
        name = workflow.rsplit("/", 1)[1]
        answer = self.json(f"actions/workflows/{name}/runs?{urllib.parse.urlencode(query)}")
        if answer is None:
            raise NoAnswer(f"GitHub does not know the workflow {name}")
        return answer["workflow_runs"]


def on_main(commit):
    return is_ancestor(commit, MAIN)


@functools.cache
def is_ancestor(old, new):
    code = subprocess.run(["git", "merge-base", "--is-ancestor", old, new], capture_output=True).returncode
    return code == 0


# --- which digests a revision pins ---


def without_tag(name):
    folder, slash, last = name.rpartition("/")
    return folder + slash + last.split(":")[0]


def pins_of(path, text):
    """({(slot, image): [digest, ...]}, [what is wrong, ...]) of one file; comments do not count."""
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    pins, bare = {}, []
    for name, digest in REFERENCE.findall(code):
        pins.setdefault(("", without_tag(name)), []).append(digest)
    if path.rsplit("/", 1)[-1] in ("kustomization.yaml", "kustomization.yml", "Kustomization"):
        for entry in (yaml.safe_load(text) or {}).get("images") or []:
            image = without_tag(entry.get("newName") or entry["name"])
            if entry.get("digest"):
                pins.setdefault((entry["name"], image), []).append(entry["digest"])
            elif image.startswith(OURS):
                bare.append(image)
    # A name in an entry of the images list has its digest on a line of its own.
    for name in re.finditer(rf"^(?!\s*(?:- )?(?:newName|name):).*?({re.escape(OURS)}[\w./:-]+)", code, re.M):
        if not re.match(rf"@{DIGEST}(?![0-9A-Za-z])", code[name.end() :]):
            bare.append(name[1])
    loose = ANY_DIGEST.findall(re.sub(r"\s#.*", "", code))
    for digest in sum(pins.values(), []):
        if digest in loose:
            loose.remove(digest)
    return pins, [f"{d} belongs to no image name" for d in loose] + [f"{n} has no valid digest" for n in bare]


def blob(revision, path):
    """The text of a file, "" if the revision does not have it. A file that git cannot fetch is an error."""
    if not git("ls-tree", revision, "--", path):
        return ""
    result = subprocess.run(["git", "show", f"{revision}:{path}"], capture_output=True, check=True)
    return result.stdout.decode("utf-8", "replace")


def changes(base, head):
    """[(path, image, new digest, {(replaced digest, its path)})] and [(path, what is wrong)]."""
    moved, wrong, everywhere = [], [], None
    for path in git("diff", "--name-only", "--no-renames", "-z", base, head, "--", "deploy").split("\0"):
        if not path or path.endswith(".md"):
            continue
        (old, old_wrong), (new, new_wrong) = pins_of(path, blob(base, path)), pins_of(path, blob(head, path))
        wrong += [(path, what) for what in dict.fromkeys(new_wrong) if new_wrong.count(what) > old_wrong.count(what)]
        for (slot, image), digests in new.items():
            before = old.get((slot, image), [])
            if sorted(before) == sorted(digests):
                continue
            if len(before) == len(digests):
                pairs = [(n, {(o, path)}) for o, n in zip(before, digests, strict=True) if o != n]
            else:
                replaced = {(o, path) for o in before}
                if not before:  # a new place: compare with every place that main has for this image
                    everywhere = everywhere if everywhere is not None else all_pins(base)
                    replaced = everywhere.get(image, set())
                present = {o for o, _ in replaced}
                pairs = [(n, replaced) for n in digests if n not in present]
            moved += [(path, image, n, replaced) for n, replaced in pairs]
    return moved, wrong


def all_pins(revision):
    found = {}
    for path in git("ls-tree", "-r", "-z", "--name-only", revision, "--", "deploy").split("\0"):
        if path.endswith((".yaml", ".yml")):
            for (_, image), digests in pins_of(path, blob(revision, path))[0].items():
                found.setdefault(image, set()).update((digest, path) for digest in digests)
    return found


# --- where a digest comes from ---


def fetch_versions(path):
    """All versions of a file in one request: CI's clone has no file contents, and git would ask for them one by one."""
    raw = git("log", "--first-parent", "--format=", "--raw", "--no-abbrev", "--no-renames", MAIN, "--", path)
    wanted = {oid for line in raw.splitlines() for oid in line.split()[2:4] if set(oid) != {"0"}}
    options = ["--quiet", "--no-tags", "--no-write-fetch-head", "--filter=blob:none", "--stdin"]
    if wanted and git("config", "--get", "remote.origin.partialclonefilter", check=False).strip():
        subprocess.run(
            ["git", "-c", "fetch.negotiationAlgorithm=noop", "fetch", *options, "origin"],
            input="\n".join(sorted(wanted)) + "\n",
            text=True,
            capture_output=True,  # what it did not bring, git asks for later
        )


@functools.cache
def first_pin(image, digest, path):
    """The oldest commit on main found that pins the digest for this image in this file, or None."""
    log = ("log", "--first-parent", "--format=%H", MAIN)
    for step in ("message", "content"):
        if step == "message":  # a pin of the bot names its digests in full
            commits = git(*log[:-1], "-F", f"--grep={digest}", MAIN, "--", path).split()
        else:
            fetch_versions(path)
            commits = git(*log[:-1], f"-S{digest}", MAIN, "--", path).split()
        for commit in reversed(commits):
            pins, _ = pins_of(path, blob(commit, path))
            if any(name == image and digest in digests for (_, name), digests in pins.items()):
                return commit
    return None


class Builds:
    def __init__(self, github):
        self.github = github

    def rejected(self, run):
        """Why a run does not count, or None."""
        if run["path"].split("@")[0] not in WORKFLOWS:
            return f"it is not a run of {' or '.join(name.rsplit('/', 1)[1] for name in WORKFLOWS)}"
        if (run.get("head_repository") or {}).get("full_name") != self.github.repository:
            return "it ran for another repository"
        if run["head_branch"] != "main" or run["event"] not in EVENTS:
            return f"it ran for the branch {run['head_branch']} ({run['event']}), not for main"
        if not on_main(run["head_sha"]):
            return f"its commit {run['head_sha'][:12]} is not on main"
        return None

    def made(self, run, image, digest):
        """True if an image job of the run ended well and its log gives this digest as the result for this image."""
        short = image.split("/", 1)[1]
        for job in self.github.jobs(run["id"]):
            if job["conclusion"] != "success" or not re.search(rf"(^| )(re)?build {re.escape(short)}$", job["name"]):
                continue
            # The last lines count: a step of the image's own recipe can print such a line earlier.
            log = self.github.log(job["id"]) or ""
            results = re.findall(r"^\S+Z image-ref=(\S+)\s*$", log, re.M)
            digests = re.findall(rf"^\S+Z digest=({DIGEST})\s*$", log, re.M)
            if results[-1:] == [f"{image}@{digest}"] and digests[-1:] == [digest]:
                return True
        return False

    @functools.cache  # noqa: B019
    def find(self, image, digest, hints, until=None):
        """(built commit, run id, None), or (None, None, why not)."""
        why = "no image job on main has it as its result"
        for number in hints:
            run = self.github.run(number)
            if run is None:
                why = f"GitHub does not have run {number}"
            elif problem := self.rejected(run):
                why = f"run {number} does not count: {problem}"
            elif self.made(run, image, digest):
                return run["head_sha"], run["id"], None
            else:
                why = f"no image job of run {number} has it as its result"
        with ThreadPoolExecutor(8) as pool:
            for workflow in WORKFLOWS:
                for page in range(1, SEARCHED_PAGES + 1):
                    listed = self.github.runs(workflow, page, until)
                    runs = [run for run in listed if not self.rejected(run)]
                    for start in range(0, len(runs), 16):
                        some = runs[start : start + 16]
                        for run, made in zip(
                            some, pool.map(lambda run: self.made(run, image, digest), some), strict=True
                        ):
                            if made:
                                return run["head_sha"], run["id"], None
                    if len(listed) < 100:
                        break
        return None, None, why


def hints(text, image, digest):
    return tuple(dict.fromkeys(run for name, d, run in RECORD.findall(text) if (name, d) == (image, digest)))


def old_commit(builds, image, digest, path):
    """(commit that the pinned digest was built from, or one that is not older), or None."""
    pinned = first_pin(image, digest, path)
    message = git("log", "--first-parent", "-F", f"--grep={digest}", "--format=%B", MAIN)
    until = (
        git("show", "-s", "--date=format-local:%Y-%m-%dT%H:%M:%SZ", "--format=%cd", pinned, env=UTC) if pinned else ""
    )
    commit, _, _ = builds.find(image, digest, hints(message, image, digest), until.strip() or None)
    return commit or pinned


KEEP_MIGRATE = (
    "A rollback keeps the digest of verdify-migrate that main has now: an older image can lack a migration that the "
    "database has applied. Take that digest back into this pull request and roll back the other images only."
)
UTC = {**os.environ, "TZ": "UTC"}


def check(builds, moved, wrong, text, rollback):
    """The problems, one line each; prints what is right."""
    problems = [f"{path}: {what}" for path, what in wrong]
    checked = {}
    for path, image, digest, replaced in moved:
        checked.setdefault((image, digest), (path, set()))[1].update(replaced)
    for (image, digest), (path, replaced) in checked.items():
        name = f"{image.rsplit('/', 1)[-1]}@{digest[:19]} ({path})"
        if image.startswith(UPSTREAM_COPY):
            print(f"not checked: {name} is a copy of an upstream image")
            continue
        if not image.startswith(OURS):
            problems.append(f"{name}: {image} is neither built here nor a copy of an upstream image")
            continue
        commit, run, why = builds.find(image, digest, hints(text, image, digest))
        if commit is None:
            pinned = first_pin(image, digest, path)
            if rollback and pinned and image == MIGRATE:
                problems.append(f"{name}: main pinned it before, in {pinned[:12]}. {KEEP_MIGRATE}")
                continue
            if rollback and pinned:
                print(f"ok: {name} is a rollback to the digest that {pinned[:12]} pinned on main")
                continue
            problems.append(
                f"{name}: not proven to be built from main: {why}. GitHub keeps logs for 90 days, and the search reads "
                f"the newest {SEARCHED_PAGES * 100} runs; for an older build add the line 'Estate-CI-Pin: <file> <image> "
                "<digest> <commit> <run id>' to the text of the pull request."
                + (" main pinned it before: if this is a rollback, begin the title with Rollback." if pinned else "")
            )
            continue
        print(f"built from main: {name}, commit {commit[:12]}, run {run}")
        if rollback and image != MIGRATE:
            print("  rollback: its age is not compared")
            continue
        for old, old_path in sorted(replaced):
            old_from = old_commit(builds, image, old, old_path)
            if old_from is None:
                problems.append(f"{name}: cannot tell whether it is older than {old[:19]}, whose build is not found")
            elif not is_ancestor(old_from, commit):
                problems.append(
                    f"{name}: built from {commit[:12]}, older than {old_from[:12]} of {old[:19]}, which it replaces. "
                    + (
                        KEEP_MIGRATE
                        if image == MIGRATE
                        else "If this is a rollback, begin the title of the pull request with Rollback and run the "
                        "check again."
                    )
                )
            else:
                print(f"  not older than {old[:19]} ({old_from[:12]})")
    return problems


def pull_request(github, event):
    """Title and text of the pull request as they are now; an event keeps those of the push."""
    known = event.get("pull_request")
    if not known:
        return "", ""
    try:
        known = github.json(f"pulls/{known['number']}") or known
    except NoAnswer:
        print("GitHub did not give the current title and text of the pull request; reading those of the event")
    return known.get("title") or "", known.get("body") or ""


def main():
    head = git("rev-parse", "HEAD").strip()
    base = git("merge-base", MAIN, head).strip()
    if base == head:
        print("nothing to compare: this commit is on main")
        return 0
    moved, wrong = changes(base, head)
    if not moved and not wrong:
        print("no image digest changes")
        return 0
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("::error::pin-origin needs GITHUB_TOKEN with actions: read")
        return 1
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    github = GitHub(os.environ["GITHUB_REPOSITORY"], token, api)
    event = {}
    if path := os.environ.get("GITHUB_EVENT_PATH"):
        with open(path, encoding="utf-8") as file:
            event = json.load(file)
    title, body = pull_request(github, event)
    rollback = bool(ROLLBACK.match(title))
    records = body + "\n" + git("log", "--format=%B", f"{base}..{head}")
    try:
        problems = check(Builds(github), moved, wrong, records, rollback)
    except NoAnswer as error:
        problems = [f"{error}. Without its answer no digest is accepted; run the check again."]
    for problem in problems:
        print(f"::error title=pin-origin::{problem}")
    if not problems:
        print("PIN ORIGIN GREEN")
    return bool(problems)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as failed:
        print(f"::error title=pin-origin::git {failed.cmd[1]} failed, so no digest is accepted; run the check again.")
        print(failed.stderr)
        sys.exit(1)
