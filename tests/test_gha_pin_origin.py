"""ci/gha/pin_origin.py: a pull request may only pin digests that were built here from main, and no older ones.

A throwaway git repository stands for the clone, and answers in the form that GitHub gives stand for its API.
"""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WEB = "registry.vallery.net/verdifyconsultancy/verdify-dashboard-web"
MIGRATE = "registry.vallery.net/verdifyconsultancy/verdify-migrate"
DB = "registry.vallery.net/verdifyconsultancy/verdify-timescaledb"
COPY = "registry.vallery.net/jvallery/mirror-docker-io-library-nginx"
PINS = "deploy/k8s/dashboard/kustomization.yaml"
OLD, NEW, NEXT, STRAY, LOST = ("sha256:" + c * 64 for c in "12345")
REPO = "jvallery/verdify-platform"


def kustomization(digest):
    return f"# the web\nimages:\n  - name: verdify-dashboard-web\n    newName: {WEB}\n    digest: {digest}\n"


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


class World:
    """main with three builds of the web, the first and then the second one pinned, and a branch with a build of its own."""

    def __init__(self, path, module):
        self.path, self.module, self.answers, self.logs = path, module, {}, {}
        git(path, "init", "-q", "-b", "main")
        git(path, "config", "user.email", "ci")
        git(path, "config", "user.name", "ci")
        self.lost = self.commit("start", {PINS: kustomization(LOST), "deploy/db.yaml": f"image: {DB}@{LOST}\n"})
        self.first = self.commit("first", {"a": "1"})
        self.pinned = self.commit("pin", {PINS: kustomization(OLD)})
        self.second = self.commit("second", {"a": "2"})
        self.commit("pin", {PINS: kustomization(NEW)})
        self.third = self.commit("third", {"a": "3"})
        self.main()
        git(path, "checkout", "-q", "-b", "side")
        self.side = self.commit("side", {"a": "4"})
        self.run(1, self.first, OLD)
        self.run(2, self.second, NEW)
        self.run(3, self.third, NEXT)
        self.run(4, self.side, STRAY, head_branch="side", event="workflow_dispatch")

    def main(self):
        git(self.path, "update-ref", "refs/remotes/origin/main", "main")

    def commit(self, message, files):
        for name, text in files.items():
            (self.path / name).parent.mkdir(parents=True, exist_ok=True)
            (self.path / name).write_text(text)
        git(self.path, "add", "-A")
        git(self.path, "commit", "-qm", message)
        return git(self.path, "rev-parse", "HEAD")

    def run(self, number, commit, digest, image=WEB, workflow="build", conclusion="success", log=None, **other):
        short = image.split("/", 1)[1]
        self.answers[f"actions/runs/{number}"] = {
            "id": number,
            "path": f".github/workflows/{workflow}.yml",
            "event": "push",
            "head_branch": "main",
            "head_sha": commit,
            "head_repository": {"full_name": REPO},
        } | other
        step = "weekly / rebuild" if workflow == "weekly-rebuild" else "dashboard-web / build"
        jobs = [
            {"id": number * 10, "name": "impact", "conclusion": "success"},
            {"id": number * 10 + 1, "name": f"{step} {short}", "conclusion": conclusion},
        ]
        self.answers[f"actions/runs/{number}/jobs"] = {"total_count": 2, "jobs": jobs}
        at = "2026-12-26T10:46:35.6732600Z "
        self.logs[number * 10 + 1] = (
            log
            if log is not None
            else f"\ufeff{at}pushing\r\n{at}digest={digest}\r\n{at}image-ref={image}@{digest}\r\n"
        )

    def get(self, _github, path):
        """GitHub's answer to one request."""
        name = path.split("?")[0]
        if name.endswith("/logs"):
            return self.logs.get(int(name.split("/")[2]))
        if name.startswith("actions/workflows/"):
            wanted = ".github/workflows/" + name.split("/")[2]
            runs = [run for key, run in self.answers.items() if "path" in run and run["path"] == wanted]
            return json.dumps({"workflow_runs": [run for run in reversed(runs) if run["head_branch"] == "main"]})
        return json.dumps(self.answers[name]) if name in self.answers else None

    def check(self, files, title="Pin the web", body="", message="change"):
        """Exit code of the check on a pull request with these files."""
        git(self.path, "checkout", "-q", "-B", "change", "main")
        self.commit(message, files)
        self.answers["pulls/7"] = {"title": title, "body": body}
        event = self.path / ".git" / "event.json"
        event.write_text(json.dumps({"pull_request": {"number": 7, "title": "as pushed", "body": None}}))
        self.monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
        return self.module.main()


@pytest.fixture
def world(tmp_path, monkeypatch):
    # A module of its own for each test: it keeps what it has read.
    spec = importlib.util.spec_from_file_location("pin_origin_under_test", ROOT / "ci/gha/pin_origin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    made = World(tmp_path, module)
    made.monkeypatch = monkeypatch
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "none")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(module.GitHub, "get", lambda github, path: made.get(github, path))
    return made


def record(digest, run, image=WEB):
    return f"Estate-CI-Pin: {PINS} {image} {digest} {'0' * 40} {run}"


def test_the_pull_request_of_the_pin_bot_passes(world, capsys):
    assert world.check({PINS: kustomization(NEXT)}, message="deploy: pin\n\n" + record(NEXT, 3)) == 0
    out = capsys.readouterr().out
    assert f"commit {world.third[:12]}, run 3" in out and "not older than" in out


def test_a_digest_without_a_record_is_searched(world):
    assert world.check({PINS: kustomization(NEXT)}) == 0


def test_a_weekly_rebuild_of_main_passes(world):
    fresh = "sha256:" + "6" * 64
    world.run(5, world.third, fresh, workflow="weekly-rebuild", event="schedule")
    assert world.check({PINS: kustomization(fresh)}) == 0


@pytest.mark.parametrize("title", ["Pin the web", "Rollback of the web"])
def test_a_digest_from_a_branch_fails_whatever_the_title_says(world, capsys, title):
    assert world.check({PINS: kustomization(STRAY)}, title=title, body=record(STRAY, 4)) == 1
    assert "it ran for the branch side" in capsys.readouterr().out


@pytest.mark.parametrize(
    "other",
    [
        {"head_branch": "main"},  # a commit that is not on main
        {"head_branch": "main", "head_repository": {"full_name": "someone/verdify-platform"}},
        {"head_branch": "main", "event": "pull_request"},
        {"head_branch": "main", "path": ".github/workflows/ci.yml"},
    ],
)
def test_a_run_that_only_looks_like_a_build_of_main_does_not_count(world, other):
    commit = world.side if other == {"head_branch": "main"} else world.third
    world.run(4, commit, STRAY, **other)
    assert world.check({PINS: kustomization(STRAY)}, body=record(STRAY, 4)) == 1


def test_an_unknown_digest_fails_and_a_record_proves_nothing(world, capsys):
    unknown = "sha256:" + "a" * 64
    assert world.check({PINS: kustomization(unknown)}, body=record(unknown, 3)) == 1
    assert "no image job of run 3 has it as its result" in capsys.readouterr().out


def test_the_digest_of_another_image_a_failed_job_and_an_earlier_line_of_the_log_do_not_count(world):
    fake = "sha256:" + "b" * 64
    world.run(5, world.third, fake, image=DB)
    assert world.check({PINS: kustomization(fake)}) == 1
    world.run(5, world.third, fake, conclusion="failure")
    assert world.check({PINS: kustomization(fake)}) == 1
    at = "2026-12-26T10:46:35.67Z "
    lines = [f"{at}digest={d}\n{at}image-ref={WEB}@{d}\n" for d in (fake, NEXT)]
    world.run(5, world.third, fake, log="".join(lines))
    assert world.check({PINS: kustomization(fake)}) == 1


@pytest.mark.parametrize(
    ("title", "body", "code"),
    [
        ("Pin the web", "", 1),
        ("Pin the web", "Rollback: revert this merge.", 1),  # the text of many a pull request says that
        ('Revert "deploy: pin the web"', "", 1),
        ("Rollback: the web of yesterday", "", 0),
        ("Roll back the web", "", 0),
        ("deploy: rollback of the web", "", 0),
        ("Fix the rollback runbook", "", 1),
        ("No rollback: pin the web", "", 1),
    ],
)
def test_an_older_digest_needs_a_title_that_begins_with_rollback(world, capsys, title, body, code):
    assert world.check({PINS: kustomization(OLD)}, title=title, body=body) == code
    out = capsys.readouterr().out
    assert ("begin the title of the pull request with Rollback" in out) is bool(code)


@pytest.mark.parametrize("back_to", [OLD, LOST])
def test_a_rollback_keeps_the_migrate_image(world, capsys, back_to):
    """The database has the migrations of the newer image; the older one lacks them."""
    pins = "deploy/k8s/overlays/prod/kustomization.yaml"

    def pinned(web, migrate):
        return kustomization(web) + kustomization(migrate).partition("images:\n")[2].replace(WEB, MIGRATE)

    git(world.path, "checkout", "-q", "main")
    for number, commit, digest in ((5, world.first, OLD), (6, world.second, NEW)):
        world.run(number, commit, digest, image=MIGRATE)
    for digest in (LOST, OLD, NEW):
        world.commit("pin", {pins: pinned(digest, digest)})
    world.main()
    title = "deploy: rollback of the release"
    assert world.check({pins: pinned(OLD, back_to)}, title) == 1
    assert "keeps the digest of verdify-migrate" in capsys.readouterr().out
    assert world.check({pins: pinned(OLD, NEW)}, title) == 0


def test_a_rollback_to_a_digest_without_a_log_needs_a_pin_on_main(world, capsys):
    del world.logs[11]
    assert world.check({PINS: kustomization(OLD)}, title="Rollback") == 0
    assert f"{world.pinned[:12]} pinned on main" in capsys.readouterr().out
    assert world.check({PINS: kustomization(OLD)}) == 1
    # Pinned on main, but for another image.
    assert world.check({"deploy/db.yaml": f"image: {DB}@{OLD}\n"}, title="Rollback") == 1


def test_a_pinned_digest_whose_build_is_gone_is_as_old_as_its_pin(world):
    world.run(5, world.third, NEXT, image=DB)
    assert world.check({"deploy/db.yaml": f"image: {DB}@{NEXT}\n"}) == 0


def test_a_pin_inside_a_larger_change_and_in_another_file_is_checked(world):
    assert world.check({PINS: kustomization(STRAY), "a": "5", "docs/x.md": "x"}) == 1
    assert world.check({"deploy/k8s/new.yaml": f"image: {WEB}:v1@{OLD}\n"}) == 1  # older than main's
    assert world.check({"deploy/k8s/new.yaml": f"image: {WEB}:v1@{NEW}\n"}) == 0  # what main has
    assert world.check({"a": "5"}) == 0


def test_copies_are_listed_other_images_and_loose_digests_fail(world, capsys):
    assert world.check({"deploy/web.yaml": f"image: {COPY}:1.3@{STRAY}\n"}) == 0
    assert "not checked: mirror-docker-io-library-nginx" in capsys.readouterr().out
    assert world.check({"deploy/web.yaml": f"image: docker.io/library/nginx@{STRAY}\n"}) == 1
    assert world.check({"deploy/web.yaml": f"value: {STRAY}\n"}) == 1
    assert world.check({"deploy/web.yaml": f"# once {STRAY}\nkind: X\n"}) == 0


@pytest.mark.parametrize(
    "image",
    [
        f"{WEB}@sha256:{'3' * 63}",
        f"{WEB}@sha256:{'3' * 65}",
        f"{WEB}@sha256:{'A' * 64}",
        f"{WEB}@sha512:{'3' * 128}",
        f"{WEB}@",
        f"{WEB}:gha-0123456789ab",
        WEB,
    ],
)
def test_an_image_built_here_without_a_valid_digest_fails(world, image):
    assert world.check({"deploy/web.yaml": f"image: {image}\n"}) == 1
    entry = kustomization(NEW).replace(f"digest: {NEW}", "newTag: v1")
    assert world.check({PINS: entry}) == 1


def test_an_old_digest_in_a_comment_and_another_order_change_nothing(world):
    assert world.check({PINS: kustomization(f"{NEXT}  # was {OLD}")}) == 0
    pins = world.module.pins_of
    two = [f"a: {WEB}@{NEW}", f"b: {WEB}@{NEXT}"]
    assert pins("deploy/x.yaml", "\n".join(two))[0] != pins("deploy/x.yaml", "\n".join(two[::-1]))[0]
    git(world.path, "checkout", "-q", "main")
    world.commit("two", {"deploy/x.yaml": "\n".join(two)})
    world.main()
    assert world.check({"deploy/x.yaml": "\n".join(two[::-1])}) == 0


def test_a_file_of_main_that_git_cannot_read_is_not_an_empty_file(world):
    # In CI the clone has no file contents, and git fetches them when they are read.
    oid = git(world.path, "rev-parse", f"main:{PINS}")
    git(world.path, "checkout", "-q", "-B", "change", "main")
    world.commit("older", {PINS: kustomization(OLD)})
    (world.path / ".git/objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(subprocess.CalledProcessError):
        world.module.main()


@pytest.mark.parametrize(
    "problem",
    [
        urllib.error.URLError("no route"),
        TimeoutError(),
        http.client.IncompleteRead(b""),
        urllib.error.HTTPError("u", 403, "", {}, io.BytesIO()),
        urllib.error.HTTPError("u", 502, "", {}, io.BytesIO()),
    ],
)
def test_without_an_answer_from_github_the_check_fails(world, monkeypatch, capsys, problem):
    monkeypatch.undo()
    monkeypatch.chdir(world.path)
    monkeypatch.setenv("GITHUB_TOKEN", "none")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    asked = []

    def no_answer(request, timeout):
        # The token must not follow the redirect to the store of the logs.
        assert not request.has_header("Authorization") or request.unredirected_hdrs["Authorization"]
        assert "Authorization" not in request.headers
        asked.append(request)
        raise problem

    monkeypatch.setattr(world.module.urllib.request, "urlopen", no_answer)
    monkeypatch.setattr(world.module.time, "sleep", lambda _: None)
    world.monkeypatch = monkeypatch
    assert world.check({PINS: kustomization(NEXT)}, body=record(NEXT, 3)) == 1
    assert len(asked) >= 4  # it tried again
    assert "Without its answer no digest is accepted" in capsys.readouterr().out


def test_every_digest_on_main_belongs_to_an_image_that_the_check_can_name():
    spec = importlib.util.spec_from_file_location("pin_origin_tree", ROOT / "ci/gha/pin_origin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    built = {
        f"registry.vallery.net/{job['with']['image']}"
        for job in yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())["jobs"].values()
        if "image" in (job.get("with") or {})
    }
    for path in (ROOT / "deploy").rglob("*"):
        if path.is_file() and path.suffix != ".md":
            pins, loose = module.pins_of(str(path.relative_to(ROOT)), path.read_text(errors="replace"))
            assert not loose, path
            for _, image in pins:
                assert image in built or image.startswith(module.UPSTREAM_COPY), f"{path}: {image}"


def test_the_job_runs_on_both_paths_and_alone_may_read_the_build_logs():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    jobs = workflow["jobs"]
    job = jobs["pin-origin"]
    assert job["if"] == "${{ needs.path-impact.outputs.pin-origin == 'true' }}"
    assert job["steps"][-1]["run"] == "ci/gha/pin-origin.sh"
    assert workflow["permissions"] == {"contents": "read"}
    assert {name for name, other in jobs.items() if "permissions" in other} == {"pin-origin"}
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert (
        "pin-origin=${{ needs.path-impact.outputs.pin-origin == 'false' && 'not-impacted'"
        in (jobs["validate"]["with"]["run"])
    )
    spec = importlib.util.spec_from_file_location("path_impact_pin_origin", ROOT / "ci/gha/verdify_path_impact.py")
    impact = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(impact)
    for paths in ([PINS], [PINS, "api/main.py"], ["deploy/k8s/base/db-statefulset.yaml"], ["ci/gha/pin_origin.py"]):
        assert impact.checks_for(paths)["pin-origin"] is True
    assert impact.checks_for(["api/main.py", "docs/x.md"])["pin-origin"] is False
