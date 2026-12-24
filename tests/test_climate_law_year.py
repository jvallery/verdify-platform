"""The climate law simulation runs its full weather year unless no changed file can reach it (#2216).

firmware/test/climate_law_sim.py proves that the firmware's law is the simulated law. A pull request runs two
weeks of each season in place of the year only when OUTSIDE_SIMULATION (ci/gha/verdify_path_impact.py) lists every
changed path. The first two tests find the files behind the simulation again and fail when the list holds one of
them: they run the real harness with every file it uses recorded, and follow the scripts that start it. The others
run the real shell lines that pick the form and check its receipt.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GHA = ROOT / "ci" / "gha"
HARNESS = "firmware/test/climate_law_sim.py"
REVIEW = "docs/reviews/control-review-2026-11-15"


def load(path: str):
    spec = importlib.util.spec_from_file_location(Path(path).stem + "_under_test", ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


IMPACT = load("ci/gha/verdify_path_impact.py")

# Runs the harness in its full form and lists every file it opens and every word of the commands it starts.
RECORDER = """\
import re, runpy, sys
harness, used = sys.argv[1:]
names = set()
def record(event, args):
    if event == "open":
        names.add(str(args[0]))
    elif event == "subprocess.Popen":
        names.update(re.split(r"[\\s=]+", args[1] if isinstance(args[1], str) else " ".join(map(str, args[1]))))
sys.addaudithook(record)
sys.argv = [harness, "--full"]
try:
    runpy.run_path(harness, run_name="__main__")
finally:
    text = "\\n".join(names) + "\\n"
    with open(used, "a") as f:
        f.write(text)
"""
# In place of the compiler: lists the files of the build and leaves the stand-in below as the program.
COMPILER = """\
#!/bin/sh
for word; do [ "$previous" = -o ] && program="$word"; previous="$word"; done
g++ -MM "$@" && tr -s ' \\\\' '\\n' < "$program" >> "$USED" && cp "$SIMULATOR" "$program" && chmod +x "$program"
"""
# In place of the simulator, which opens no file but those its arguments name.
SIMULATOR = """\
#!/bin/sh
for word; do case "$word" in trace=*) printf 'minute\\n0\\n' > "${word#trace=}" ;; esac; done
echo period,temp_min_f,temp_max_f,days,fan1_h_day,fan2_h_day,both_in_pct,starts_day,heat2_starts_day,therms_day
for period in 2025-12 2026-06 ALL; do echo "$period,60,80,30,1,1,50,10,5,1"; done
"""


def runs_no_year(paths) -> list[str]:
    """The paths whose change alone would not run the weather year: listed as outside, or of a light class."""
    return sorted(
        path
        for path in paths
        if IMPACT.outside_simulation(path) or IMPACT._doc_path(path) or path in IMPACT.LIGHT_PIN_PATHS
    )


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ is not installed (the CI image has it)")
def test_a_change_of_any_file_the_simulation_uses_runs_the_full_year(tmp_path):
    for name, text in {"recorder": RECORDER, "compiler": COMPILER, "simulator": SIMULATOR}.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    # No byte code lies in that last folder, so Python opens every source itself, in a used checkout as in a new one.
    stand_ins = {"CXX": "compiler", "SIMULATOR": "simulator", "USED": "used", "PYTHONPYCACHEPREFIX": "bytecode"}
    result = subprocess.run(
        [sys.executable, str(tmp_path / "recorder"), str(ROOT / HARNESS), str(tmp_path / "used")],
        cwd=ROOT,
        env={**os.environ, **{name: str(tmp_path / file) for name, file in stand_ins.items()}},
        capture_output=True,
        text=True,
    )
    # It ran to the last check of the full form (and fails there: the stand-in's figures are not the published ones).
    assert "monthly law rows: 4 months checked" in result.stdout, result.stdout + result.stderr
    python = Path(sys.prefix).resolve()  # in CI a folder of the checkout
    used = set()
    for name in (tmp_path / "used").read_text().splitlines():
        path = (ROOT / name).resolve()
        if path.is_file() and path.is_relative_to(ROOT) and not path.is_relative_to(python):
            used.add(str(path.relative_to(ROOT)))
    # One file of each kind: a kind that is no longer recorded fails here.
    assert {
        HARNESS,
        "verdify_schemas/climate_law_constants.py",  # imported
        "firmware/test/data/climate_law_forcing.f32.xz",  # read
        f"{REVIEW}/results/plan_scenarios.csv",  # read in the full form only
        f"{REVIEW}/sim/params_S1.json",  # an argument of the simulator
        f"{REVIEW}/sim/band_edge_controller.h",  # compiled
        "firmware/lib/climate_law.h",
        "firmware/lib/climate_law_constants_generated.h",  # included by climate_law.h
    } <= used
    firmware = {str(path.relative_to(ROOT)) for path in (ROOT / "firmware").rglob("*") if path.is_file()}
    assert runs_no_year(used | firmware) == []


def test_a_change_of_any_script_that_starts_the_simulation_runs_the_full_year():
    """The job in ci.yml, the scripts it runs up to the simulation and every file that a command in them names."""
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["validate-part"]
    gate = (ROOT / IMPACT.GATE_PATH).read_text()
    gate = gate[: gate.rindex(HARNESS) + len(HARNESS)]
    gate = re.sub(r"(?ms)^if in_part (?![^\n]*containment-firmware)[^\n]*\n.*?^fi$", "", gate)  # the other parts
    scripts = [".github/workflows/estate-checks.yml", "ci/gha/validate.sh", "ci/gha/lib.sh"]
    texts = [job["uses"], job["with"]["run"], gate, *((ROOT / script).read_text() for script in scripts)]
    commands = re.sub(r"(?m)^\s*#.*$", "", "\n".join(texts))
    words = {os.path.normpath(word) for word in re.findall(r"[\w./+-]+", commands)}
    named = {word for word in words if not os.path.isabs(word) and (ROOT / word).is_file()}
    assert {HARNESS, IMPACT.GATE_PATH, *scripts[:2], "ci/gha/verdify_path_impact.py"} <= named
    assert "ci/gha/uv-requirements.txt" in named
    unnamed = {".github/workflows/ci.yml", "ci/gha/lib.sh", "ci/gha/optimized/g++", "ci/validate.Dockerfile"}
    unnamed |= {"pyproject.toml", "uv.lock"}  # `uv sync` reads them
    assert runs_no_year(named | unnamed) == []


def test_the_receipt_of_the_quick_form_says_quick(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", [*sys.path])
    harness = load(HARNESS)
    monkeypatch.setattr(harness, "expand_forcing", lambda dest: None)
    monkeypatch.setattr(harness, "build", lambda work: (None, None, None))
    monkeypatch.setattr(harness, "compare", lambda *args, full: ([], 0, 1, ""))
    monkeypatch.setattr(sys, "argv", [HARNESS, "--quick", "--receipt", str(tmp_path / "receipt")])
    assert harness.main() == 0
    assert (tmp_path / "receipt").read_text() == "mode=quick runs=36 months_checked=0\n"


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), "-c", "user.email=ci", "-c", "user.name=ci", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


# In place of the gate: notes the form it was asked for and leaves the receipt of the form that "ran".
GATE = """\
echo "$CLIMATE_LAW_SIM" > asked
[ -z "$RAN" ] || echo "mode=$RAN runs=36 months_checked=0" > "$CLIMATE_LAW_SIM_RECEIPT"
"""


@pytest.fixture
def checkout(tmp_path):
    """Commits one change on top of main in a small repository with the real lib.sh and classifier."""
    for name in ("ci/gha/lib.sh", "ci/gha/verdify_path_impact.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    (tmp_path / "scripts").mkdir()
    (tmp_path / IMPACT.GATE_PATH).write_text(GATE)
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "main")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")

    def change(name: str, text: str = "x\n") -> Path:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "-qm", "change")
        return tmp_path

    return change


def shell(repo: Path, event: str, lines: str, **env: str) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ["PATH"], "HOME": str(repo), "GITHUB_EVENT_NAME": event, **env}
    return subprocess.run(
        ["bash", "-c", f". ci/gha/lib.sh\n{lines}"], cwd=repo, env=env, capture_output=True, text=True
    )


def asked_and_accepted(repo: Path, event: str) -> tuple[str, list[str]]:
    """The form validate.sh asks for, and the receipts it accepts: its own lines from "# G10:" on."""
    lines = 'impact="$(mktemp -d)"\nci_classify "$impact"\n#' + (GHA / "validate.sh").read_text().partition("# G10:")[2]
    runs = {
        ran: shell(repo, event, lines, VALIDATE_PART="containment-firmware", RAN=ran) for ran in ("full", "quick", "")
    }
    return (repo / "asked").read_text().strip(), [ran for ran, run in runs.items() if run.returncode == 0]


@pytest.mark.parametrize(
    ("event", "path", "form"),
    [
        ("pull_request", "dashboard/app/routes/now.tsx", "quick"),
        ("pull_request", "firmware/lib/climate_law.h", "full"),
        ("pull_request", "new-directory/file.py", "full"),
        ("pull_request", "docs/.gitattributes", "full"),  # can change how the reference simulator is checked out
        ("schedule", "dashboard/app/routes/now.tsx", "full"),
        ("workflow_dispatch", "dashboard/app/routes/now.tsx", "full"),
        ("push", "dashboard/app/routes/now.tsx", "full"),
    ],
)
def test_validate_asks_for_the_form_that_is_due_and_accepts_no_other_receipt(checkout, event, path, form):
    assert asked_and_accepted(checkout(path), event) == (form, [form])


def test_a_pull_request_without_a_known_base_runs_the_full_year(checkout):
    repo = checkout("dashboard/app/routes/now.tsx")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert asked_and_accepted(repo, "pull_request") == ("full", ["full"])


@pytest.mark.parametrize(
    ("event", "args", "outputs"),
    [
        ("pull_request", "", ["docs", "false", "false"]),
        ("workflow_dispatch", "", ["none", "true", "true"]),
        ("workflow_dispatch", "--push", ["docs", "false", "false"]),  # build.yml builds what changed
    ],
)
def test_a_run_started_by_hand_runs_everything_whatever_changed_last(checkout, event, args, outputs):
    repo = checkout("docs/notes.md")
    assert shell(repo, event, f"ci_classify out {args}").returncode == 0
    assert [(repo / "out" / name).read_text() for name in ("light", "full", "climate-law-year")] == outputs


@pytest.mark.parametrize(
    ("line", "year"),
    [
        ("    tests/test_new.py\n", False),
        ("    tests/test_new.py \\\n", False),
        ("    tests/test_new.py; CLIMATE_LAW_SIM=quick\n", True),
        ("export CLIMATE_LAW_SIM=quick\n", True),
    ],
)
def test_only_a_line_of_the_gate_that_names_one_test_file_is_outside_the_simulation(checkout, line, year):
    repo = checkout(IMPACT.GATE_PATH, line + GATE)
    base, head = git(repo, "rev-parse", "HEAD^"), git(repo, "rev-parse", "HEAD")
    result = IMPACT.classify(repo, base, head)
    assert (result["checks"]["climate-law-year"], result["light"]) == (year, "none")
    assert IMPACT.climate_law_year(repo, base, head, []) is True  # an empty difference is no proof
