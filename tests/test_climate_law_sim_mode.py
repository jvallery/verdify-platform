"""The climate law simulation's full weather year runs whenever one of its inputs changes (#1984).

validate-containment-firmware runs firmware/test/climate_law_sim.py in its full mode only when path impact's
"climate-law-sim" check selects it (or on the nightly run and a full-run dispatch), and in its two-week quick mode
otherwise. These tests derive what the simulation reads from the code (the harness's repository imports, the C++
include closure it compiles, the files it opens) and fail when any of it falls outside the check's path set, so a
new input cannot be added without the full run following it. They also pin the wiring: the mode ci.yml passes, the
receipt validate.sh requires, and the release gate that refuses anything but a full receipt for the exact tree.
"""

from __future__ import annotations

import ast
import datetime
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_gha_ci_light_paths import IMPACT, _repo_import_closure

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "firmware" / "test" / "climate_law_sim.py"
SIM_INPUTS = IMPACT.CHECKS["climate-law-sim"]
INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)


def selected(path: str) -> bool:
    return IMPACT.checks_for([path])["climate-law-sim"] is True


def tracked(directory: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", str(directory.relative_to(ROOT))],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def load_harness():
    spec = importlib.util.spec_from_file_location("climate_law_sim_inputs", HARNESS)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT))
    spec.loader.exec_module(module)
    return module


def test_every_repository_module_the_harness_imports_selects_the_full_run():
    closure = _repo_import_closure(HARNESS)
    assert "verdify_schemas/climate_law_constants.py" in closure
    assert [path for path in sorted(closure) if not selected(path)] == []


def test_only_the_harness_climbs_out_of_its_own_directory():
    """A module of the closure may read siblings (covered with its directory), never a path above it."""
    for path in sorted(_repo_import_closure(HARNESS)):
        if path == str(HARNESS.relative_to(ROOT)):
            continue
        text = (ROOT / path).read_text()
        assert "parents[" not in text and ".parent.parent" not in text, path
        if "__file__" in text:
            assert selected(str(Path(path).parent / "any-sibling.yaml")), path


def test_the_harness_reads_only_its_named_inputs():
    """Every repository path the harness builds starts from one of four constants."""
    tree = ast.parse(HARNESS.read_text())
    readers = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id == "REPO" for n in ast.walk(node)):
            readers |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    assert readers == {"REPO", "SIM", "RESULTS", "FORCING", "LIB"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Path":
            assert not any(isinstance(arg, ast.Constant) for arg in node.args), ast.unparse(node)
    harness = load_harness()
    for directory in (harness.SIM, harness.LIB):
        files = tracked(directory)
        assert files, directory
        assert [path for path in files if not selected(path)] == []
    for path in (harness.RESULTS, harness.FORCING, HARNESS):
        assert selected(str(path.relative_to(ROOT))), path
    for sets in harness.SETS.values():
        for params, _scale in sets.values():
            assert (harness.SIM / params).is_file() and selected(str((harness.SIM / params).relative_to(ROOT)))


def test_the_compiled_include_closure_selects_the_full_run():
    harness = load_harness()
    roots = [harness.SIM / "closed_loop2.cpp", harness.SIM / "physics.h", harness.SIM / "band_edge_controller.h"]
    roots.append(harness.LIB / "climate_law.h")
    seen: set[Path] = set()
    pending = list(roots)
    while pending:
        source = pending.pop()
        if source in seen:
            continue
        seen.add(source)
        for name in INCLUDE.findall(source.read_text()):
            candidates = [source.parent / name, harness.LIB / name, harness.SIM / name]
            found = next((c.resolve() for c in candidates if c.is_file()), None)
            assert found is not None, f"{source.relative_to(ROOT)} includes {name}, found nowhere the build looks"
            pending.append(found)
    assert harness.LIB / "climate_law.h" in seen
    assert [str(p.relative_to(ROOT)) for p in sorted(seen) if not selected(str(p.relative_to(ROOT)))] == []


@pytest.mark.parametrize(
    "path",
    [
        "firmware/lib/climate_law.h",
        "firmware/test/climate_law_sim.py",
        "firmware/test/data/climate_law_forcing.f32.xz",
        "docs/reviews/control-review-2026-11-15/sim/closed_loop2.cpp",
        "docs/reviews/control-review-2026-11-15/results/plan_scenarios.csv",
        "verdify_schemas/climate_law.yaml",
        "verdify_schemas/climate_law_constants.py",
        "pyproject.toml",
        "ci/validate.Dockerfile",
        "ci/gha/validate.sh",
        "ci/gha/climate_law_sim_toolchain.py",
        "scripts/ci-local.sh",
        ".github/workflows/ci.yml",
        ".github/workflows/estate-checks.yml",
    ],
)
def test_an_input_change_selects_the_full_year(path):
    """Includes the plumbing: ci-local.sh turns the mode into --full or --quick and starts the harness, and the
    reusable checks workflow checks out, starts the job image and decides which environment (CXX among it) reaches
    the harness."""
    assert selected(path)


@pytest.mark.parametrize(
    "path",
    [
        "deploy/k8s/overlays/prod/kustomization.yaml",
        "tests/test_portable_stateful_placement.py",
        "scripts/prod-sync-paused.py",
        "api/main.py",
        ".github/workflows/build.yml",
        "docs/runbooks/dashboard.md",
        "docs/reviews/control-review-2026-11-15/README.md",
    ],
)
def test_other_changes_run_the_quick_mode(path):
    assert not selected(path)


def test_a_classifier_fallback_selects_the_full_year(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.email=ci",
            "-c",
            "user.name=ci",
            "commit",
            "-qm",
            "x",
            "--allow-empty",
        ],
        check=True,
    )
    head = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert IMPACT.classify(tmp_path, "", head.strip())["checks"]["climate-law-sim"] is True


def _jobs() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]


def test_ci_passes_quick_only_when_path_impact_says_false():
    jobs = _jobs()
    assert jobs["path-impact"]["outputs"]["climate-law-sim"] == "${{ steps.impact.outputs.climate-law-sim }}"
    run = jobs["validate-part"]["with"]["run"]
    assert "CLIMATE_LAW_SIM=${{ needs.path-impact.outputs.climate-law-sim == 'false' && 'quick' || 'full' }}" in run
    assert "VERDIFY_FULL_RUN=${{ inputs.full-run == true && 'true' || '' }}" in run
    dispatch = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())[True]["workflow_dispatch"]
    assert dispatch["inputs"]["full-run"] == {**dispatch["inputs"]["full-run"], "type": "boolean", "default": False}


def test_validate_runs_the_full_year_unless_asked_for_quick_and_requires_the_matching_receipt():
    text = (ROOT / "ci" / "gha" / "validate.sh").read_text()
    assert 'if [ "${CLIMATE_LAW_SIM:-}" != quick ]; then\n      CLIMATE_LAW_SIM=full' in text
    assert 'grep -q "^mode=${CLIMATE_LAW_SIM} " "$CLIMATE_LAW_SIM_RECEIPT"' in text
    assert 'toolchain="$(.venv/bin/python ci/gha/climate_law_sim_toolchain.py)"' in text
    assert "echo \"CLIMATE_LAW_SIM_RECEIPT tree=$(git rev-parse 'HEAD^{tree}') " in text
    assert '${toolchain%% *}"' in text
    local = (ROOT / "scripts" / "ci-local.sh").read_text()
    calls = [line for line in local.splitlines() if "firmware/test/climate_law_sim.py" in line and "$PY" in line]
    assert calls == [
        '    $PY firmware/test/climate_law_sim.py "--${CLIMATE_LAW_SIM:-quick}" '
        '${CLIMATE_LAW_SIM_RECEIPT:+--receipt "$CLIMATE_LAW_SIM_RECEIPT"}'
    ]


@pytest.mark.parametrize(("event", "full", "expected"), [("workflow_dispatch", "true", ""), ("schedule", "", "")])
def test_a_full_run_dispatch_has_no_base_like_the_nightly_run(event, full, expected):
    result = subprocess.run(
        ["bash", "-c", f". {ROOT / 'ci' / 'gha' / 'lib.sh'}; ci_base"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "GITHUB_EVENT_NAME": event, "VERDIFY_FULL_RUN": full, "HOME": "/nonexistent"},
    )
    assert result.returncode == 0 and result.stdout == expected, result.stdout + result.stderr


# The release gate (scripts/climate-law-sim-receipt.py) on a fake GitHub API.
spec = importlib.util.spec_from_file_location(
    "climate_law_sim_receipt", ROOT / "scripts" / "climate-law-sim-receipt.py"
)
GATE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(GATE)
SHA, HEAD, TREE, OTHER = "a" * 40, "b" * 40, "c" * 40, "d" * 40
T1, T2 = "1" * 16, "2" * 16
NOW = datetime.datetime(2026, 12, 8, 12, 0, tzinfo=datetime.UTC)


def receipt(tree: str, mode: str, toolchain: str = T1) -> str:
    return (
        f"2026-12-07T00:30:13Z CLIMATE_LAW_SIM_RECEIPT tree={tree} mode={mode} runs=36 months_checked=26 "
        f"toolchain={toolchain}\n"
    )


class FakeApi:
    """Runs by id: 1.. are the commit's own runs, 7 the merged pull request's, 9 the latest nightly."""

    def __init__(self, logs, *, done=None, conclusion="success", pulls=None, pr_runs=(), own_runs=(1,), nightly=()):
        self.logs, self.done, self.conclusion = logs, done or {}, conclusion
        self.pulls, self.pr_runs, self.own_runs, self.nightly = pulls or [], pr_runs, own_runs, nightly

    def json(self, path: str):
        if path.startswith("actions/workflows/ci.yml/runs?event=pull_request"):
            return {"workflow_runs": [{"id": i} for i in self.pr_runs]}
        if path.startswith("actions/workflows/ci.yml/runs?event=schedule"):
            return {"workflow_runs": [{"id": i} for i in self.nightly]}
        if path.startswith("actions/workflows/ci.yml/runs?head_sha="):
            return {"workflow_runs": [{"id": i} for i in self.own_runs]}
        if path.startswith("commits/"):
            return self.pulls
        run = int(path.split("/")[2])
        done = self.done.get(run, "2026-12-08T09:30:00Z")
        return {
            "jobs": [
                {"id": run * 10, "name": "ci (rest) / validate-rest", "conclusion": "success", "completed_at": done},
                {
                    "id": run * 10 + 1,
                    "name": "ci (containment-firmware) / validate-containment-firmware",
                    "conclusion": self.conclusion if run != 9 else "success",
                    "html_url": f"job/{run}",
                    "completed_at": done,
                },
            ]
        }

    def text(self, path: str) -> str:
        return self.logs.get(int(path.split("/")[2]) // 10, "")


def test_a_full_receipt_for_the_exact_tree_on_the_current_toolchain_passes():
    assert GATE.check(FakeApi({1: receipt(TREE, "full")}), SHA, TREE, NOW)[0] is True
    nightly = FakeApi({1: receipt(TREE, "full"), 9: receipt(OTHER, "full")}, nightly=(9,))
    assert GATE.check(nightly, SHA, TREE, NOW)[0] is True


@pytest.mark.parametrize(
    "api",
    [
        FakeApi({1: receipt(TREE, "quick")}),
        FakeApi({1: receipt(OTHER, "full")}),
        FakeApi({1: receipt(TREE, "full")}, conclusion="failure"),
        FakeApi({1: "no receipt line\n"}),
        FakeApi({1: receipt(TREE, "full").replace(f" toolchain={T1}", "")}),
        FakeApi({}, own_runs=()),
    ],
    ids=["quick", "other-tree", "failed-job", "no-line", "no-toolchain", "no-run"],
)
def test_anything_but_a_full_receipt_for_the_exact_tree_is_refused(api):
    assert GATE.check(api, SHA, TREE, NOW)[0] is False


def test_a_receipt_on_a_toolchain_ci_no_longer_runs_is_refused():
    """The nightly run saw a newer compiler or package set: the tree must pass the full year again on it."""
    api = FakeApi(
        {1: receipt(TREE, "full", T1), 9: receipt(OTHER, "full", T2)},
        done={1: "2026-12-07T09:30:00Z", 9: "2026-12-08T09:30:00Z"},
        nightly=(9,),
    )
    ok, message = GATE.check(api, SHA, TREE, NOW)
    assert ok is False and T2 in message
    rerun = FakeApi(
        {1: receipt(TREE, "full", T1), 2: receipt(TREE, "full", T2), 9: receipt(OTHER, "full", T2)},
        done={1: "2026-12-07T09:30:00Z", 2: "2026-12-08T10:00:00Z", 9: "2026-12-08T09:30:00Z"},
        own_runs=(1, 2),
        nightly=(9,),
    )
    assert GATE.check(rerun, SHA, TREE, NOW)[0] is True


def test_a_stale_observation_of_the_toolchain_is_refused():
    """With no full run for MAX_AGE_HOURS (the nightly run is daily) the toolchain CI uses now is unknown."""
    api = FakeApi({1: receipt(TREE, "full")}, done={1: "2026-12-06T09:00:00Z"})
    ok, message = GATE.check(api, SHA, TREE, NOW)
    assert ok is False and "stale" in message
    assert GATE.MAX_AGE_HOURS == 48


def test_the_merged_pull_requests_run_counts_when_it_tested_the_same_tree():
    pulls = [{"merge_commit_sha": SHA, "merged_at": "2026-12-07T00:00:00Z", "head": {"sha": HEAD}}]
    api = FakeApi({7: receipt(TREE, "full")}, pulls=pulls, pr_runs=(7,), own_runs=())
    assert GATE.check(api, SHA, TREE, NOW)[0] is True
    unmerged = [{"merge_commit_sha": OTHER, "merged_at": None, "head": {"sha": HEAD}}]
    api = FakeApi({7: receipt(TREE, "full")}, pulls=unmerged, pr_runs=(7,), own_runs=())
    assert GATE.check(api, SHA, TREE, NOW)[0] is False


def test_the_gate_refuses_when_the_api_fails(monkeypatch):
    class Broken:
        def json(self, path):
            raise OSError("network")

    monkeypatch.setattr(GATE.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, TREE + "\n", ""))
    assert GATE.main([SHA], api=Broken()) == 1


def test_the_toolchain_receipt_names_the_compiler_python_and_imported_packages():
    spec = importlib.util.spec_from_file_location("toolchain", ROOT / "ci" / "gha" / "climate_law_sim_toolchain.py")
    toolchain = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(toolchain)
    modules = toolchain.third_party_modules()
    assert "pydantic" in modules and "verdify_schemas" not in modules and "json" not in modules
    text = toolchain.describe()
    assert text.startswith("cxx=") and "; python=" in text and "pydantic==" in text
    line = subprocess.run(
        [sys.executable, str(ROOT / "ci" / "gha" / "climate_law_sim_toolchain.py")], capture_output=True, text=True
    ).stdout
    assert re.fullmatch(r"toolchain=[0-9a-f]{16} cxx=.+\n", line)
    assert GATE.RECEIPT.search(receipt(TREE, "full")).groups() == (TREE, "full", T1)


# The rollback exemption (scripts/firmware-release-job.py --rollback) rests on the controller's own record.
spec = importlib.util.spec_from_file_location("firmware_release_job_gate", ROOT / "scripts" / "firmware-release-job.py")
JOBS = importlib.util.module_from_spec(spec)
spec.loader.exec_module(JOBS)
REVISION = "ddeb6d5a05c8364b37842b41e1cb3aafaa327307"


@pytest.mark.parametrize(
    ("rows", "version"),
    [
        ("2026.11.25.2228.ddeb6d5a|962386\n", "2026.11.25.2228.ddeb6d5a"),
        ("2026.10.2.0637.ddeb6d5a-wifi-bound|90000\n", "2026.10.2.0637.ddeb6d5a-wifi-bound"),
        ("2026.11.16.1847.ddeb6d5a|3600\n", None),  # flashed, then rolled back within the hour
        ("2026.11.25.2228.ddeb6d5f|962386\n", None),  # another revision with the same 7-character prefix
        ("", None),
    ],
)
def test_a_rollback_is_accepted_only_to_a_build_the_controller_ran_for_a_day(rows, version):
    assert JOBS.rollback_record(rows, REVISION) == version


def test_the_rollback_record_is_read_from_diagnostics_and_a_missing_one_refuses(monkeypatch):
    sql = JOBS.rollback_versions_sql(REVISION)
    assert "FROM diagnostics" in sql and "LIKE '%.ddeb6d5%'" in sql
    with pytest.raises(ValueError):
        JOBS.rollback_versions_sql("ddeb6d5a'; DROP TABLE diagnostics; --")
    calls = []
    monkeypatch.setattr(JOBS.subprocess, "check_output", lambda cmd, **k: calls.append(cmd) or "")
    with pytest.raises(SystemExit, match="refused: no build of"):
        JOBS.require_rollback_record(["kubectl"], REVISION)
    assert calls and calls[0][-1] == sql
    monkeypatch.setattr(JOBS.subprocess, "check_output", lambda cmd, **k: "2026.11.25.2228.ddeb6d5a|962386\n")
    assert JOBS.require_rollback_record(["kubectl"], REVISION) == "2026.11.25.2228.ddeb6d5a"


def test_release_jobs_and_the_local_deploy_require_the_gate(monkeypatch):
    jobs = JOBS
    assert jobs.SIM_RECEIPT_ACTIONS == ("build", "flash")
    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    with pytest.raises(SystemExit, match="no full climate law simulation receipt"):
        jobs.require_full_sim_receipt(SHA)
    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    jobs.require_full_sim_receipt(SHA)
    source = (ROOT / "scripts" / "firmware-release-job.py").read_text()
    assert (
        "if args.action in SIM_RECEIPT_ACTIONS and not args.rollback:\n            require_full_sim_receipt(args.revision)"
        in source
    )
    assert 'p.error("--rollback applies to flash only")' in source
    assert "ran = require_rollback_record(kube, args.revision) if args.rollback else" in source
    makefile = (ROOT / "Makefile").read_text()
    recipe = makefile.split("\nfirmware-deploy:", 1)[1]
    gate = recipe.index('python3 scripts/climate-law-sim-receipt.py "$$(git rev-parse HEAD)"')
    assert recipe.index("git diff --quiet HEAD -- .") < gate < recipe.index("upload --device")
