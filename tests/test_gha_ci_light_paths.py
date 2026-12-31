"""CI light paths (CI audit 2026-11-16): docs-only and pin-only changes run a narrow
check set, and every required context still reports.

The classifier (ci/gha/verdify_path_impact.py) runs on a throwaway git repository;
the workflow shape is read from .github/workflows/ci.yml. Nothing here runs CI.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GHA = ROOT / "ci" / "gha"
spec = importlib.util.spec_from_file_location("verdify_path_impact_light", GHA / "verdify_path_impact.py")
IMPACT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(IMPACT)

# The main branch rule's required contexts (docs/ci/ci-contexts.md).
REQUIRED = {
    "ci / trusted-precheck",
    "ci / path-impact",
    "ci / validate",
    "ci / dashboard",
    "ci / campaign",
    "ci / lint",
    "ci / platform-static",
    "ci / platform-tests",
    "ci / firmware-logic",
    "ci / firmware-secretless-compile",
    "ci / campaign-qualification",
    "ci / buildcheck",
    "ci / secret-scan",
}
D1, D2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
KUSTOMIZATION = f"""# pins
images:
  - name: ghcr.io/verdifyconsultancy/verdify-api
    newName: registry.vallery.net/verdifyconsultancy/verdify-api
    digest: {D1}
"""
DATABASE_RUNBOOK = """# Database

Read:

    scripts/verdify-db.sh prod -c "SELECT 1"

Done.
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "ci")
    git(tmp_path, "config", "user.name", "ci")
    files = {
        "deploy/k8s/overlays/prod/kustomization.yaml": KUSTOMIZATION,
        "deploy/k8s/dashboard/kustomization.yaml": KUSTOMIZATION,
        "docs/notes/free.md": "# Free\n",
        "docs/notes/read-by-a-test.md": "# Read\n",
        "docs/runbooks/database.md": DATABASE_RUNBOOK,
        "tests/test_reader.py": 'PATH = "docs/notes/read-by-a-test.md"\n',
        "docs/design/dashboard/openapi/notes.md": "# API\n",
        "research/notes.md": "# Research\n",
        "README.md": "# Repo\n",
        "cortex_planner/static/system.md": "# Prompt\n",
        "firmware/DESIGN.md": "# Design\n",
        "firmware/lib/logic.h": "int x;\n",
        "api/main.py": "x = 1\n",
        ".dockerignore": "\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")

    def change(edits: dict[str, object], push: bool = False) -> dict:
        """Apply edits on base and classify: str writes, None deletes,
        ("symlink", target) replaces with a link, "+x" sets the executable bit."""
        git(tmp_path, "checkout", "-q", base)
        for name, edit in edits.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if edit is None:
                path.unlink()
            elif edit == "+x":
                path.chmod(0o755)
            elif isinstance(edit, tuple):
                path.unlink(missing_ok=True)
                path.symlink_to(edit[1])
            else:
                path.write_text(edit)
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "-qm", "change")
        head = git(tmp_path, "rev-parse", "HEAD")
        return (IMPACT.classify_push if push else IMPACT.classify)(tmp_path, base, head)

    return change


def test_digest_and_comment_changes_of_pin_files_are_the_pins_class(repo):
    result = repo(
        {
            "deploy/k8s/overlays/prod/kustomization.yaml": KUSTOMIZATION.replace(D1, D2).replace("# pins", "# Pins"),
            "deploy/k8s/dashboard/kustomization.yaml": KUSTOMIZATION.replace(D1, D2),
        }
    )
    assert result["light"] == "pins"
    assert result["checks"]["firmware-check"] is False


@pytest.mark.parametrize(
    "edit",
    [
        KUSTOMIZATION.replace(D1, D2).replace("verdify-api\n    newName", "verdify-mcp\n    newName"),
        KUSTOMIZATION.replace(D1, "sha256:" + "3" * 63),
        KUSTOMIZATION + "  - name: extra\n",
    ],
)
def test_any_non_digest_change_of_a_pin_file_runs_everything(repo, edit):
    assert repo({"deploy/k8s/overlays/prod/kustomization.yaml": edit})["light"] == "none"


def test_a_pin_change_with_any_other_path_runs_everything(repo):
    result = repo(
        {"deploy/k8s/overlays/prod/kustomization.yaml": KUSTOMIZATION.replace(D1, D2), "docs/notes/free.md": "# x\n"}
    )
    assert result["light"] == "none"


def test_unreferenced_markdown_is_the_docs_class(repo):
    assert repo({"docs/notes/free.md": "# Changed\n", "docs/notes/new.md": "# New\n"})["light"] == "docs"


def test_markdown_a_test_reads_runs_everything(repo):
    assert repo({"docs/notes/read-by-a-test.md": "# Changed\n"})["light"] == "none"


@pytest.mark.parametrize(
    ("path", "edit", "light"),
    [
        ("docs/runbooks/database.md", DATABASE_RUNBOOK.replace("Done.", "Finished."), "docs"),
        ("docs/runbooks/database.md", DATABASE_RUNBOOK.replace("SELECT 1", "DROP TABLE x"), "none"),
        ("docs/runbooks/database.md", None, "none"),
        ("docs/runbooks/new.md", DATABASE_RUNBOOK, "none"),
        ("docs/runbooks/new.md", "# New\n", "docs"),
        ("docs/notes/new.md", DATABASE_RUNBOOK, "docs"),  # the test reads the runbooks only
    ],
)
def test_a_changed_database_command_of_a_runbook_runs_everything(repo, path, edit, light):
    assert repo({path: edit})["light"] == light


@pytest.mark.parametrize(
    "path",
    ["README.md", "research/notes.md", "docs/notes/new.md", "research/new/deep.md"],
)
def test_documentation_roots_and_top_level_markdown_are_the_docs_class(repo, path):
    assert repo({path: "# Changed\n"})["light"] == "docs"


@pytest.mark.parametrize(
    "path",
    [
        "cortex_planner/static/system.md",  # an LLM prompt the planner loads
        "firmware/DESIGN.md",  # firmware Markdown a drift test scans
        "docs/design/dashboard/openapi/notes.md",
        "dashboard/NOTES.md",
        "deploy/k8s/NOTES.md",
        "site/docs/page.md",
    ],
)
def test_markdown_outside_the_documentation_roots_runs_everything(repo, path):
    assert repo({path: "# Changed\n" * 500})["light"] == "none"


def test_a_symlinked_or_executable_markdown_file_runs_everything(repo):
    assert repo({"docs/notes/link.md": ("symlink", "../../README.md")})["light"] == "none"
    assert repo({"docs/notes/free.md": "+x"})["light"] == "none"


def test_deleting_documentation_is_the_docs_class(repo):
    assert repo({"docs/notes/free.md": None})["light"] == "docs"


@pytest.mark.parametrize(
    "edit",
    [
        None,  # deleted
        ("symlink", "../../dashboard/kustomization.yaml"),
        "+x",  # mode only
        KUSTOMIZATION.replace("images:", "transformers:\n# - pins.yaml\nimages:"),
    ],
)
def test_a_pin_file_deleted_linked_mode_changed_or_reshaped_runs_everything(repo, edit):
    assert repo({"deploy/k8s/overlays/prod/kustomization.yaml": edit})["light"] == "none"


def test_an_added_pin_file_runs_everything(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "ci")
    git(tmp_path, "config", "user.name", "ci")
    (tmp_path / "README.md").write_text("# Repo\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    pins = tmp_path / "deploy/k8s/overlays/prod/kustomization.yaml"
    pins.parent.mkdir(parents=True)
    pins.write_text(KUSTOMIZATION)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "add")
    assert IMPACT.classify(tmp_path, base, git(tmp_path, "rev-parse", "HEAD"))["light"] == "none"


def test_main_push_classifies_a_pin_merge_as_skip_and_pins(repo):
    result = repo({"deploy/k8s/overlays/prod/kustomization.yaml": KUSTOMIZATION.replace(D1, D2)}, push=True)
    assert (result["mode"], result["light"]) == ("skip", "pins")
    result = repo({"docs/notes/free.md": "# Changed\n"}, push=True)
    assert (result["mode"], result["light"]) == ("validate", "docs")


def test_an_unknown_base_falls_back_to_the_full_run(repo, tmp_path):
    head = git(tmp_path, "rev-parse", "HEAD")
    result = IMPACT.classify(tmp_path, "f" * 40, head)
    assert result["light"] == "none" and "fallback" in result
    assert all(result["checks"].values()), result["checks"]


@pytest.mark.parametrize("path", ["api/main.py", "docs/notes/free.yaml", "README"])
def test_code_or_non_markdown_runs_everything(repo, path):
    assert repo({path: "changed\n"})["light"] == "none"


def test_firmware_check_follows_the_firmware_tree_and_ci_plumbing(repo):
    assert repo({"firmware/lib/logic.h": "int y;\n"})["checks"]["firmware-check"] is True
    assert repo({"ci/gha/anything.sh": "#\n"})["checks"]["firmware-check"] is True
    assert repo({"api/main.py": "x = 2\n"})["checks"]["firmware-check"] is False


def _repo_import_closure(script: Path) -> set[str]:
    """Repository files the script imports, transitively (package __init__ files included)."""
    import ast

    def module_file(name: str) -> Path | None:
        path = ROOT.joinpath(*name.split("."))
        if (path / "__init__.py").is_file():
            return path / "__init__.py"
        return path.with_suffix(".py") if path.with_suffix(".py").is_file() else None

    seen: set[Path] = set()
    pending = [(script, "")]
    while pending:
        path, package = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = package.split(".")[: len(package.split(".")) - node.level + 1] if node.level else []
                module = ".".join([*base, *([node.module] if node.module else [])])
                names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            else:
                continue
            for name in names:
                parts = name.split(".")
                for depth in range(1, len(parts) + 1):
                    found = module_file(".".join(parts[:depth]))
                    if found:
                        owner = parts[:depth] if found.name == "__init__.py" else parts[: depth - 1]
                        pending.append((found, ".".join(owner)))
    return {str(path.relative_to(ROOT)) for path in seen}


def test_the_dashboard_fixture_inputs_are_the_generator_import_closure():
    script = ROOT / "scripts" / "gen-dashboard-settings-fixture.py"
    assert set(IMPACT.DASHBOARD_FIXTURE_INPUTS) == _repo_import_closure(script)


def test_a_setting_help_change_selects_the_dashboard_job(repo):
    # #1722: setting_help text feeds the browser tests' settings fixture.
    receipt = repo({"verdify_schemas/setting_help/_planner.py": "x = 1\n"})
    assert receipt["checks"]["dashboard-check"] is True
    assert receipt["light"] == "none"
    assert IMPACT.checks_for(["verdify_schemas/tunable_registry.py"])["dashboard-check"] is True
    assert IMPACT.checks_for(["scripts/gen-dashboard-settings-fixture.py"])["dashboard-check"] is True


def test_the_dashboard_fixture_takes_its_packages_from_the_lock_and_a_new_lock_selects_the_dashboard_job():
    # #2217: no CI step picks package versions of its own, and the dashboard job tries the refreshed ones.
    command = json.loads((ROOT / "dashboard" / "package.json").read_text())["scripts"]["fixtures:settings"]
    assert " --frozen --only-group dashboard-fixture " in command and "--with" not in command
    for path in ("uv.lock", "pyproject.toml"):
        assert IMPACT.checks_for([path])["dashboard-check"] is True


def test_a_change_of_the_scripts_that_the_dashboard_jobs_run_selects_these_jobs():
    assert IMPACT.checks_for(["site/quartz/components/GrafanaEmbeds.tsx"])["dashboard-check"] is True
    # Without this, the pull request that breaks one of them is green, and the next change of the dashboard is red.
    for name in ("dashboard.sh", "dashboard-checks.sh", "lib.sh"):
        assert (GHA / name).is_file()
        assert IMPACT.checks_for([f"ci/gha/{name}"])["dashboard-check"] is True
    assert IMPACT.checks_for(["ci/gha/validate.sh", "ci/gha/campaign.sh"])["dashboard-check"] is False


def test_firmware_only_and_unrelated_schema_changes_skip_the_dashboard_job():
    assert IMPACT.checks_for(["firmware/greenhouse/controls.yaml", "firmware/lib/logic.h"])["dashboard-check"] is False
    assert IMPACT.checks_for(["verdify_schemas/review.py"])["dashboard-check"] is False
    assert IMPACT.checks_for(["verdify_schemas/tests/test_tunable_registry.py"])["dashboard-check"] is False


def test_missing_base_falls_back_to_the_full_run(tmp_path):
    git(tmp_path, "init", "-q")
    git(
        tmp_path,
        "-c",
        "user.email=ci",
        "-c",
        "user.name=ci",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )
    result = IMPACT.classify(tmp_path, "", git(tmp_path, "rev-parse", "HEAD"))
    assert result["light"] == "none"
    assert all(result["checks"].values()), result["checks"]


@pytest.mark.parametrize(
    ("light", "parts", "full"),
    [("none", IMPACT.FULL_VALIDATE_PARTS, "true"), ("pins", [], "false"), ("docs", [], "false")],
)
def test_outputs_select_the_validate_parts(tmp_path, monkeypatch, light, parts, full):
    receipt = {"mode": "validate", "profiles": [], "checks": dict.fromkeys(IMPACT.CHECKS, False), "light": light}
    monkeypatch.setattr(IMPACT, "classify", lambda *a: receipt)
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["x", "--root", ".", "--head", "a" * 40, "--output", str(out)])
    IMPACT.main()
    assert json.loads((out / "validate-parts").read_text()) == parts
    assert (out / "full").read_text() == full
    assert (out / "light").read_text() == light
    # path-impact.sh refuses any other list for the class.
    assert f"'{light}:{(out / 'validate-parts').read_text()}'" in (GHA / "path-impact.sh").read_text()


def _workflow_jobs() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]


def _context(job: dict) -> str | None:
    if "uses" in job:
        return f"{job.get('name')} / {(job.get('with') or {}).get('name')}"
    return job.get("name")


def test_every_required_context_comes_from_a_job_that_always_reports():
    """A skipped reusable caller reports no "ci / <check>" context and blocks the merge."""
    produced = {}
    for job_id, job in _workflow_jobs().items():
        context = _context(job)
        if context in REQUIRED:
            produced[context] = job_id
            assert job.get("if") in (None, "${{ !cancelled() }}"), f"{job_id} must not be skipped by an if:"
            assert "matrix" not in (job.get("strategy") or {}), f"{job_id}: a matrix context is per shard"
    # "ci / lint" is the estate-ci lint workflow's own context (job workflow-lint).
    assert set(produced) == REQUIRED - {"ci / lint"}
    assert "if" not in _workflow_jobs()["workflow-lint"]


def test_skippable_jobs_are_shards_whose_aggregates_check_path_impact():
    jobs = _workflow_jobs()
    for job_id, job in jobs.items():
        condition = str(job.get("if") or "")
        if "path-impact.outputs" not in condition:
            continue
        assert _context(job) not in REQUIRED, job_id
        aggregates = [j for j in jobs.values() if job_id in (j.get("needs") or []) and _context(j) in REQUIRED]
        assert aggregates, f"{job_id} has no required aggregate"
        for aggregate in aggregates:
            run = aggregate["with"]["run"]
            assert "path-impact=${{ needs.path-impact.result }}" in run, run
            assert f"needs.{job_id}.result" in run, run


def test_campaign_aggregates_the_qualification_shards_instead_of_running_them_again():
    jobs = _workflow_jobs()
    assert "campaign-shard" not in jobs
    assert jobs["campaign"]["with"]["run"] == jobs["campaign-qualification"]["with"]["run"]


@pytest.mark.parametrize("job_id", ["platform-static", "platform-tests", "firmware-logic"])
def test_duplicate_contexts_aggregate_the_validate_parts(job_id):
    """CI audit C2 (#1716): the three contexts keep their names and run no work of their own."""
    jobs = _workflow_jobs()
    assert jobs[job_id]["needs"] == jobs["validate"]["needs"]
    assert jobs[job_id]["with"]["run"] == jobs["validate"]["with"]["run"]
    assert jobs[job_id]["with"]["runner"] == "verdify-platform-ci-gate"
    assert job_id not in (GHA / "registry-step.sh").read_text().split('case "$step" in', 1)[1]


def test_the_validate_parts_carry_the_work_of_the_retired_registry_steps():
    text = (ROOT / "scripts" / "ci-local.sh").read_text()
    for target in ("test-greenhouse-logic", "test-running-alone", "test-gap-log", "test-climate-law"):
        assert target in text, target
    assert "climate-law-replay" in text
    assert "tests/test_gha_firmware_secretless_compile.py" in text


SCANNED = """#!/bin/sh
[ "$1" = version ] && exit 0
find . ! -type d ! -path './.git/*' | sort
exit "${LEAK:-0}"
"""


@pytest.fixture
def scan(tmp_path):
    """Merges a pull request as GitHub does and runs gitleaks.sh there. Gives its exit code and the files it read."""
    bin_, root = tmp_path / "bin", tmp_path / "repo"
    for name, text in {
        ".gitleaks.toml": "",
        "ci/gha/gitleaks.sh": "",
        "scripts/check-private-names.py": "import os; raise SystemExit(int(os.environ.get('PRIVATE', '0')))",
        "scripts/check-doc-links.py": "import os; raise SystemExit(int(os.environ.get('DEAD_LINK', '0')))",
        "kept.md": "kept",
        "moved.md": "moved",
        "gone.md": "gone",
        "on main.md": "before",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    bin_.mkdir()
    (bin_ / "gitleaks").write_text(SCANNED)
    (bin_ / "gitleaks").chmod(0o755)

    def commit():
        git(root, "add", "-A")
        git(root, "commit", "-qm", "x")

    git(root, "init", "-qb", "main")
    git(root, "config", "user.email", "ci")
    git(root, "config", "user.name", "ci")
    commit()

    def run(change, event="pull_request", **extra):
        git(root, "checkout", "-qb", "pr")
        change(root)
        commit()
        git(root, "checkout", "-q", "main")
        (root / "on main.md").write_text("after")
        commit()
        git(root, "merge", "-q", "--no-ff", "--no-edit", "pr")
        result = subprocess.run(
            ["bash", str(GHA / "gitleaks.sh")],
            cwd=root,
            capture_output=True,
            text=True,
            env={"PATH": f"{bin_}:{os.environ['PATH']}", "GITHUB_EVENT_NAME": event, "TMPDIR": str(tmp_path)} | extra,
        )
        assert not [path for path in tmp_path.iterdir() if path not in (bin_, root)], "the copy is removed"
        return result.returncode, {line[2:] for line in result.stdout.splitlines() if line.startswith("./")}

    return run


def _change_files(root):
    (root / "gone.md").unlink()
    (root / "a folder").mkdir()
    (root / "moved.md").rename(root / "a folder/moved.md")
    (root / "-new file\n.md").write_text("new")
    (root / "ci/gha/lib.sh").write_text("new")


def test_a_pull_request_scans_every_file_that_it_adds_or_changes(scan):
    code, files = scan(_change_files)
    assert code == 0
    # find prints the name with a line break on two lines.
    assert files == {"-new file", "a folder/moved.md", "ci/gha/lib.sh"}


def test_a_finding_in_a_changed_file_fails_the_scan(scan):
    assert scan(_change_files, LEAK="1")[0] == 1


@pytest.mark.parametrize("finding", ["PRIVATE", "DEAD_LINK"])
def test_a_private_name_or_a_dead_link_fails_the_scan_and_gitleaks_still_runs(scan, finding):
    code, files = scan(_change_files, **{finding: "1"})
    assert code == 1
    assert "ci/gha/lib.sh" in files


@pytest.mark.parametrize(
    ("changed", "event"),
    [
        ("kept.md", "schedule"),
        ("kept.md", "workflow_dispatch"),
        (".gitleaks.toml", "pull_request"),
        ("ci/gha/gitleaks.sh", "pull_request"),
    ],
)
def test_other_runs_and_new_rules_scan_every_file(scan, changed, event):
    code, files = scan(lambda root: (root / changed).write_text("new"), event)
    assert code == 0
    rules = {".gitleaks.toml", "ci/gha/gitleaks.sh", "scripts/check-private-names.py", "scripts/check-doc-links.py"}
    assert files == rules | {"gone.md", "kept.md", "moved.md", "on main.md"}


def test_the_nightly_run_is_always_full():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert workflow[True]["schedule"], "ci.yml keeps one scheduled full run"
    assert "push" not in workflow[True], "a pull request run already tested the merge with main"
    result = subprocess.run(
        ["bash", "-c", f". {GHA / 'lib.sh'}; ci_base"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "GITHUB_EVENT_NAME": "schedule", "HOME": "/nonexistent"},
    )
    assert result.returncode == 0 and result.stdout == "", result.stdout + result.stderr


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["path-impact=success", "parts=success"], 0),
        (["path-impact=success", "parts=not-impacted"], 0),
        (["path-impact=failure", "parts=not-impacted"], 1),
        (["path-impact=success", "parts=skipped"], 1),
        (["path-impact=success", "parts=cancelled"], 1),
    ],
)
def test_require_success_passes_only_success_or_not_impacted(args, code):
    result = subprocess.run(["bash", str(GHA / "require-success.sh"), *args], capture_output=True, text=True)
    assert result.returncode == code, result.stdout + result.stderr


@pytest.mark.parametrize(("value", "code"), [("false", 0), ("maybe", 2)])
def test_registry_step_not_impacted_passes_before_any_work(tmp_path, value, code):
    result = subprocess.run(
        ["bash", str(GHA / "registry-step.sh"), "firmware-secretless-compile"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "VERDIFY_IMPACTED": value, "HOME": str(tmp_path)},
    )
    assert result.returncode == code, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("render", "code"),
    [
        ("apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: a\n", 0),
        ("apiVersion: v1\nkind: ConfigMap\n---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: b\n", 1),
    ],
)
def test_the_pins_part_fails_on_a_rendered_secret(render, code):
    result = subprocess.run(["bash", str(GHA / "assert-no-secret.sh")], input=render, capture_output=True, text=True)
    assert result.returncode == code, result.stdout + result.stderr


def test_a_pins_change_runs_the_pin_check_on_the_small_set_in_place_of_the_validate_parts():
    jobs = _workflow_jobs()
    pins = jobs["validate-pins"]
    assert pins["if"] == "${{ needs.path-impact.outputs.light == 'pins' }}"
    assert pins["with"]["run"] == "ci/gha/pins-check.sh"
    assert pins["with"]["runner"] == "verdify-platform-ci-gate"
    # The class selects no validate part, so only this result keeps a failed pin check from merging.
    assert (
        " validate-pins=${{ needs.path-impact.outputs.light != 'pins' && 'not-impacted' || needs.validate-pins.result }} "
        in jobs["validate"]["with"]["run"]
    )


def test_pins_check_uses_the_secret_guard_and_the_non_zero_digest_tests():
    text = (GHA / "pins-check.sh").read_text()
    assert "assert-no-secret.sh" in text
    assert "tests/test_prod_release_pins.py" in text
    assert "tests/test_experiment_v2_orchestrator_manifests.py" in text


@pytest.mark.parametrize(("covers", "code"), [(True, 0), (False, 1)])
def test_campaign_shard_refuses_a_tool_whose_selection_lacks_dashboard_db_files(tmp_path, covers, code):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_dashboard_db_a.py").write_text("")
    selected = '["tests/test_dashboard_db_a.py"]' if covers else '["tests/test_other.py"]'
    tool = tmp_path / "tool.py"
    tool.write_text(
        f"def selection(select=None):\n    return {selected}, []\n\n"
        "def postgres_bin(workspace, timescale=False):\n    return workspace\n\ndef main():\n    return 0\n"
    )
    result = subprocess.run(
        [sys.executable, str(GHA / "campaign_shard.py"), str(tool)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode == code, result.stdout + result.stderr


def _campaign_shard_module():
    spec = importlib.util.spec_from_file_location("campaign_shard", GHA / "campaign_shard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_campaign_step_keeps_the_files_of_uv_out_of_tmp(tmp_path):
    """uv can link its cache into .venv only on the checkout's file system, and /tmp belongs to the test databases."""
    checkout = tmp_path / "work" / "checkout"
    shutil.copytree(GHA, checkout / "ci" / "gha")
    programs = tmp_path / "bin"
    programs.mkdir()
    for program in ("uv", "python3"):
        (programs / program).write_text('#!/bin/sh\necho "$UV_CACHE_DIR $UV_PYTHON_INSTALL_DIR"\n')
        (programs / program).chmod(0o755)
    result = subprocess.run(
        ["bash", str(checkout / "ci" / "gha" / "registry-step.sh"), "campaign-qualification"],
        capture_output=True,
        text=True,
        env={"PATH": f"{programs}:/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert set(result.stdout.splitlines()) == {f"{tmp_path}/work/uv-cache {tmp_path}/work/uv-python"}


def test_campaign_databases_never_flush_to_disk(tmp_path):
    """The tool's servers and the tests' own ones start from this initdb; without its flags a shard takes 15 minutes."""
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for program in ("initdb", "pg_ctl"):
        (binaries / program).write_text('#!/bin/sh\necho "$(basename "$0")" "$@"\n')
        (binaries / program).chmod(0o755)
    directory = _campaign_shard_module().without_flushes(binaries, tmp_path / "without-flushes")
    calls = {
        program: subprocess.run([directory / program, "-D", "data"], check=True, capture_output=True, text=True).stdout
        for program in ("initdb", "pg_ctl")
    }
    flags = "--no-sync --set fsync=off --set max_wal_size=64MB --set min_wal_size=32MB"
    assert calls == {"initdb": f"initdb {flags} -D data\n", "pg_ctl": "pg_ctl -D data\n"}


@pytest.mark.parametrize(
    ("line", "free", "code"),
    [("passed", 600, 0), ("ERROR:  could not extend file: No space left on device", 600, 1), ("passed", 20, 1)],
)
def test_a_campaign_run_without_space_fails_although_every_test_passed(tmp_path, monkeypatch, capsys, line, free, code):
    """A test that expects an error of the database passes on a full /tmp too."""
    (tmp_path / "tests").mkdir()
    for letter in "ab":
        (tmp_path / "tests" / f"test_dashboard_db_{letter}.py").write_text("")
    (tmp_path / "tool.py").write_text(f"""
import os, time

def selection(select=None):
    return ["tests/test_dashboard_db_a.py", "tests/test_dashboard_db_b.py"], []

def postgres_bin(workspace, timescale=False):
    return workspace

def main():
    for _ in range(6000):  # until the free space was read during the run
        if os.path.exists("read-again"):
            break
        time.sleep(0.01)
    print({line!r})
    return 0
""")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CAMPAIGN_PROCESSES", "2")
    monkeypatch.delenv("CAMPAIGN_SHARD", raising=False)
    module = _campaign_shard_module()
    monkeypatch.setattr(module, "NODE_TESTS", "true")
    readings = []

    def disk_usage(path):
        readings.append(1000 if not readings else free)
        if len(readings) > 1:
            (tmp_path / "read-again").touch()
        return SimpleNamespace(free=readings[-1] * 2**20)

    monkeypatch.setattr(module.shutil, "disk_usage", disk_usage)
    assert module.main(str(tmp_path / "tool.py")) == code
    output = capsys.readouterr().out
    assert "campaign shard 2/2: exit 0" in output
    assert f"the free space in /tmp fell by at most {1000 - free} MiB" in output
    assert ("::error::campaign: there was no space left" in output) is bool(code)


@pytest.mark.parametrize(
    ("ending", "node", "code"),
    [("return 0", 0, 0), ("return 3", 0, 1), ("os.kill(os.getpid(), 9)", 0, 1), ("return 0", 127, 1)],
)
def test_a_campaign_runner_runs_its_shards_side_by_side_on_one_toolchain(tmp_path, ending, node, code):
    """Two runners of three shards run every file once, and one shard that fails or is killed fails its runner.

    The first runner also runs the tests that need node, and fails when it has none.
    """
    programs = tmp_path / "bin"
    programs.mkdir()
    for program, line in {"node": f"exit {node}", "uv": 'echo "uv $*"'}.items():
        (programs / program).write_text(f"#!/bin/sh\n{line}\n")
        (programs / program).chmod(0o755)
    files = [f"tests/test_dashboard_db_{letter}.py" for letter in "abcdefghij"]
    (tmp_path / "tests").mkdir()
    for name in files:
        (tmp_path / name).write_text("")
    tool = tmp_path / "tool.py"
    tool.write_text(f"""
import os, tempfile
from pathlib import Path

def selection(select=None):
    return {files}, []

def postgres_bin(workspace, timescale=False):
    with open("toolchains", "a") as log:
        log.write("fetched\\n")
    (workspace / "bin").mkdir()
    (workspace / "bin" / "initdb").write_text("")
    return workspace / "bin"

def main():
    with tempfile.TemporaryDirectory() as workspace:
        assert (postgres_bin(Path(workspace), timescale=True) / "initdb").is_file()
    for name in selection()[0]:
        print("ran", name, flush=True)
    if "tests/test_dashboard_db_a.py" in selection()[0]:
        {ending}
    return 0
""")
    results = [
        subprocess.run(
            [sys.executable, str(GHA / "campaign_shard.py"), str(tool)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env=os.environ
            | {"CAMPAIGN_SHARD": f"{index}/2", "CAMPAIGN_PROCESSES": "3", "PATH": f"{programs}:{os.environ['PATH']}"},
        )
        for index in (1, 2)
    ]
    node_tests = [re.findall(r"^\[node\] (.*)$", result.stdout, re.MULTILINE) for result in results]
    assert node_tests == [[] if node else ["uv run pytest -q -m skipif tests/test_k3s_smoke_g10.py"], []]
    output = "".join(result.stdout for result in results)
    ran = re.findall(r"^\[(\d)/6\] ran (\S+)$", output, re.MULTILINE)
    assert sorted(name for _, name in ran) == files, output
    assert {shard for shard, _ in ran} == set("123456")
    assert (tmp_path / "toolchains").read_text() == "fetched\n" * 2
    assert sorted(result.returncode for result in results) == [0, code], output


def test_campaign_shards_partition_the_selection_by_measured_time():
    """#1984: every file runs in exactly one shard and the shards are near-equal in measured seconds."""
    module = _campaign_shard_module()
    weights = json.loads((GHA / "campaign-shard-weights.json").read_text())
    files = sorted(weights["seconds"]) + ["tests/test_dashboard_db_new_file.py"]
    job = _workflow_jobs()["campaign-qualification-shard"]
    runners, processes = map(
        int,
        re.search(
            r"CAMPAIGN_SHARD=\$\{\{ matrix.shard \}\}/(\d+) CAMPAIGN_PROCESSES=(\d+) ", job["with"]["run"]
        ).groups(),
    )
    assert job["strategy"]["matrix"]["shard"] == list(range(1, runners + 1))
    count = runners * processes
    groups = [module.group(index, runners, processes) for index in range(1, runners + 1)]
    assert sum(groups, []) == [f"{shard}/{count}" for shard in range(1, count + 1)]
    shards = module.partition(files, count, weights)
    assert sorted(f for shard in shards for f in shard) == sorted(files)
    assert module.partition(files, count, weights) == shards  # deterministic
    loads = [sum(weights["seconds"].get(f, weights["default_seconds"]) for f in shard) for shard in shards]
    assert max(loads) - min(loads) <= max(weights["seconds"].values())
    # About 8 minutes of tests a shard leaves room for setup and slower runs inside 15 minutes (STD-CI-03).
    assert max(loads) <= 600, loads


def test_dashboard_is_the_aggregate_of_its_parts():
    """#1984: "ci / dashboard" aggregates the checks part and the parts of the browser suite."""
    jobs = _workflow_jobs()
    parts = jobs["dashboard-part"]["strategy"]["matrix"]["part"]
    assert parts == ["checks", "browser-1of4", "browser-2of4", "browser-3of4", "browser-4of4"]
    assert "DASHBOARD_PART=${{ matrix.part }}" in jobs["dashboard-part"]["with"]["run"]
    # The parts start only when the dashboard is affected; the aggregate then passes as "not impacted".
    assert jobs["path-impact"]["outputs"]["dashboard-check"] == "${{ steps.impact.outputs.dashboard-check }}"
    assert jobs["dashboard-part"]["if"] == "${{ needs.path-impact.outputs.dashboard-check == 'true' }}"
    aggregate = jobs["dashboard"]
    assert aggregate["needs"] == ["trusted-precheck", "path-impact", "dashboard-part"]
    assert aggregate["with"]["run"] == (
        "bash ci/gha/require-success.sh path-impact=${{ needs.path-impact.result }} "
        "dashboard-parts=${{ needs.path-impact.outputs.dashboard-check == 'false' && 'not-impacted' || needs.dashboard-part.result }}"
    )
    assert aggregate["with"]["runner"] == "verdify-platform-ci-gate"
    assert "DASHBOARD_PART" in (GHA / "dashboard.sh").read_text()
    checks = (GHA / "dashboard-checks.sh").read_text()
    for part in parts:
        assert part.split("-")[0] in checks


def _dashboard_part(folder, part, pnpm):
    """Runs one part of dashboard-checks.sh, with `pnpm` in place of the real one."""
    script = GHA / "dashboard-checks.sh"
    pins = dict(re.findall(r'\[ "\$(\w+)_version" = (\S+) \]', script.read_text()))
    for name, version, answer in (("node", pins["node"], f"echo {pins['playwright']}"), ("pnpm", pins["pnpm"], pnpm)):
        stub = folder / name
        stub.write_text(f'#!/bin/sh\nif [ "$1" = --version ]; then echo {version}; else {answer}; fi\n')
        stub.chmod(0o755)
    environment = os.environ | {"DASHBOARD_PART": part, "PATH": f"{folder}:{os.environ['PATH']}"}
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, env=environment, timeout=120)


def test_the_browser_jobs_run_the_whole_suite_between_them(tmp_path):
    """Each browser job asks Playwright for its own part, 1/G to G/G once each: a part left out would fail no check.

    All jobs give Playwright the same weights, one for each part; it fails when their number is another."""
    parts = [part for part in _workflow_jobs()["dashboard-part"]["strategy"]["matrix"]["part"] if part != "checks"]
    runs = [_dashboard_part(tmp_path, part, 'echo "pnpm $* $PWTEST_SHARD_WEIGHTS"') for part in parts]
    output = "".join(run.stdout for run in runs)
    assert [run.returncode for run in runs] == [0] * len(parts), output
    found = re.findall(r"^pnpm run --if-present test:browser --shard=(\S+) (\S+)$", output, re.MULTILINE)
    assert [shard for shard, _ in found] == [f"{number}/{len(parts)}" for number in range(1, len(parts) + 1)], output
    (weights,) = {weights for _, weights in found}
    assert len([int(weight) for weight in weights.split(":") if int(weight) > 0]) == len(parts), weights


@pytest.mark.parametrize("broken", ["", "lint", "typecheck", "test", "run --if-present contract:check"])
def test_the_dashboard_checks_run_at_the_same_time_and_each_can_fail_the_job(tmp_path, broken):
    """Every check starts before one of them ends, prints its log under its name, and fails the job by itself."""
    checks = ["lint", "typecheck", "test", "run --if-present contract:check"]
    # A check waits until all four have started, then ends: the broken one with 3.
    pnpm = f"""case "$*" in install*) exit 0 ;; esac
        : > "{tmp_path}/started-$(echo "$*" | tr -cd a-z)"; echo "log of $*"
        for turn in $(seq 100); do set -- "$@"; [ "$(ls "{tmp_path}" | grep -c started-)" = {len(checks)} ] && break; sleep 0.1; done
        [ "$turn" -lt 100 ] || exit 9; [ "$*" != "{broken}" ] || exit 3"""
    run = _dashboard_part(tmp_path, "checks", pnpm)
    assert run.returncode == (1 if broken else 0), run.stdout + run.stderr
    logs = re.findall(r"^== dashboard: pnpm (.+) ==\nlog of (.+)$", run.stdout, re.MULTILINE)
    assert logs == [(name, name) for name in checks], run.stdout
    assert re.findall(r"^::error::dashboard: pnpm (.+) failed \((\d+)\)$", run.stdout, re.MULTILINE) == (
        [(broken, "3")] if broken else []
    )
