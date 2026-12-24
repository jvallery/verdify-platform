"""Carried inputs: a main push publishes no image for files an image copies but never runs.

The classifier (ci/gha/verdify_path_impact.py) runs on a throwaway git repository
that holds this repository's real Dockerfiles and .dockerignore, so the test
follows the real COPY lines. Two directions are checked: a documentation or test
merge selects no image, so build.yml opens no pin pull request; and a change to
anything an image runs still selects it. Nothing here builds an image.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GHA = ROOT / "ci" / "gha"
spec = importlib.util.spec_from_file_location("verdify_path_impact_carried", GHA / "verdify_path_impact.py")
IMPACT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(IMPACT)

# One file per kind of input. The Dockerfiles and .dockerignore are the real ones.
SOURCES = {
    "ingestor/ingestor.py": "x = 1\n",
    "uv.lock": "version = 1\n",
    "verdify_schemas/__init__.py": "x = 1\n",
    "verdify_schemas/tests/test_schema.py": "def test_x():\n    assert True\n",
    "scripts/populate-site-content.py": "x = 1\n",
    "scripts/other-tool.py": "x = 1\n",
    "scripts/lab-numbers.py": "x = 1\n",
    "docs/notes/guide.md": "# Guide\n",
    "docs/reviews/sim/model.cpp": "int x;\n",
    "tests/test_something.py": "def test_x():\n    assert True\n",
    "mcp/server.py": "x = 1\n",
    "api/main.py": "x = 1\n",
    "deploy/k8s/base/api-deployment.yaml": "kind: Deployment\n",
    "README.md": "# Repo\n",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "ci")
    git(tmp_path, "config", "user.name", "ci")
    files = dict(SOURCES)
    files[".dockerignore"] = (ROOT / ".dockerignore").read_text()
    for dockerfile in IMPACT.PROFILES.values():
        files[dockerfile] = (ROOT / dockerfile).read_text()
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    git(tmp_path, "add", "-A", "-f")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")

    def change(paths: list[str], *, push: bool = True, include_carried: bool = False, edit="# changed\n") -> dict:
        git(tmp_path, "checkout", "-q", base)
        for name in paths:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text((path.read_text() if path.exists() else "") + edit)
        git(tmp_path, "add", "-A", "-f")
        git(tmp_path, "commit", "-qm", "change")
        head = git(tmp_path, "rev-parse", "HEAD")
        if push:
            return IMPACT.classify_push(tmp_path, base, head, include_carried=include_carried)
        return IMPACT.buildcheck(tmp_path, base, head)

    return change


@pytest.mark.parametrize(
    "paths",
    [
        ["docs/notes/guide.md"],
        ["docs/notes/new-page.md", "docs/reviews/sim/model.cpp"],
        ["tests/test_something.py"],
        ["verdify_schemas/tests/test_schema.py"],
        ["README.md", "deploy/k8s/base/api-deployment.yaml"],
        ["docs/notes/guide.md", "tests/test_something.py", "verdify_schemas/tests/test_schema.py"],
    ],
)
def test_a_documentation_or_test_merge_publishes_no_image(repo, paths):
    result = repo(paths)
    assert "fallback" not in result
    assert (result["mode"], result["profiles"]) == ("validate", [])


def test_the_receipt_names_the_images_that_held_carried_inputs(repo):
    result = repo(["docs/notes/guide.md", "verdify_schemas/tests/test_schema.py"])
    assert result["carried"]["ingestor"] == 2
    assert set(result["carried"]) >= {"api", "mcp", "ingestor", "setpoint-server"}


@pytest.mark.parametrize(
    "path",
    [
        "ingestor/ingestor.py",
        "uv.lock",
        "ingestor/Dockerfile",
        "verdify_schemas/__init__.py",
        "scripts/populate-site-content.py",
    ],
)
def test_a_change_to_what_the_ingestor_runs_still_publishes_it(repo, path):
    result = repo([path])
    assert result["mode"] == "build"
    assert "ingestor" in result["profiles"]
    assert path in result["reasons"]["ingestor"]


def test_a_source_change_beside_documentation_publishes_and_lists_both(repo):
    result = repo(["ingestor/ingestor.py", "docs/notes/guide.md"])
    assert "ingestor" in result["profiles"]
    assert result["reasons"]["ingestor"] == ["docs/notes/guide.md", "ingestor/ingestor.py"]
    assert "carried" not in result or "ingestor" not in result["carried"]


def test_other_images_follow_their_own_inputs(repo):
    assert repo(["mcp/server.py"])["profiles"] == ["mcp"]
    assert repo(["scripts/other-tool.py"])["profiles"] == []
    assert repo(["scripts/lab-numbers.py"])["profiles"] == ["lab-publisher"]
    assert repo(["api/main.py"])["profiles"] == ["api"]
    assert repo(["uv.lock"])["profiles"] == ["api", "mcp", "ingestor"]


def test_publisher_follows_changes_to_visible_inputs(repo):
    assert "lab-publisher" not in repo([".dockerignore"], edit="\napi/main.py\n")["profiles"]
    assert "lab-publisher" not in repo(["site/new-page.ts"])["profiles"]
    assert "lab-publisher" in repo(["site/quartz/new-page.ts"])["profiles"]


def test_the_ignore_file_publishes_only_images_that_copy_from_the_repository(repo):
    profiles = repo([".dockerignore"], edit="\nscripts/lab-numbers.py\n")["profiles"]
    assert set(IMPACT.PROFILES) - set(profiles) == {"esphome-ci", "grafana-image-renderer", "timescaledb"}


def test_esphome_push_requires_a_recipe_change_even_across_a_mixed_push(repo):
    # This image bakes its own toolchain. Firmware sources and ignore rules
    # are not inputs, even when the same push publishes another image.
    unrelated = [".dockerignore", "firmware/example.yaml", "api/main.py"]
    result = repo(unrelated)
    assert "api" in result["profiles"]
    assert "esphome-ci" not in result["profiles"]
    recipe = "ci/esphome-ci.Dockerfile"
    assert repo([*unrelated, recipe])["reasons"]["esphome-ci"] == [recipe]


def test_a_pull_request_builds_no_image_for_carried_inputs(repo):
    assert repo(["docs/notes/guide.md", "verdify_schemas/tests/test_schema.py"], push=False) == {}


def test_a_manual_dispatch_publishes_carried_inputs(repo):
    result = repo(["docs/notes/guide.md"], include_carried=True)
    assert (result["mode"], result["profiles"]) == ("build", ["ingestor"])


def test_build_workflow_counts_carried_inputs_only_on_dispatch():
    workflow = (ROOT / ".github/workflows/build.yml").read_text()
    assert workflow.count("ci/gha/path-impact.sh --push --include-carried") == 1
    assert workflow.count("ci/gha/path-impact.sh --push\n") == 1
    assert '"${GITHUB_EVENT_NAME}" = workflow_dispatch' in workflow


def test_only_documentation_and_schema_tests_are_carried():
    assert IMPACT.carried("docs/notes/guide.md")
    assert IMPACT.carried("verdify_schemas/tests/fixtures/vectors.json")
    assert not IMPACT.carried("verdify_schemas/setpoint.py")
    assert not IMPACT.carried("ingestor/docs/readme.md")
