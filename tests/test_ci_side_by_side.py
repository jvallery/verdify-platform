"""The CI job validate-tests runs its test lists as processes side by side and loses neither a test nor a failure.

scripts/ci-local.sh cuts the pure-logic list into shards, ci/gha/side_by_side.py runs them beside the part `rest`.
The real gate runs here with a stand-in for pytest, and the real runner with a stand-in for the gate.
"""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci/gha"))

import side_by_side  # noqa: E402
import verdify_path_impact  # noqa: E402

GATE = (ROOT / "scripts/ci-local.sh").read_text()

# In place of Python: notes the files that pytest is given; everything else runs.
PYTHON = f"""\
#!/bin/sh
[ "$1 $2" = "-m pytest" ] || exec {sys.executable} "$@"
for word; do case "$word" in tests/*) echo "$word" ;; esac; done > "$RAN"
exit "${{STATUS:-0}}"
"""
PROCESSES = len(side_by_side.PARTS)
# In place of the gate: ends only when all processes run at the same time, and shard 3 as the test wants.
STAND_IN = f"""\
name="${{PURE_LOGIC_SHARD:-rest}}"
echo "log of $name in $TMPDIR"
touch "$STARTED/${{name%/*}}"
until [ "$(ls "$STARTED" | wc -l)" -eq {PROCESSES} ]; do sleep 0.05; done
[ "$name" != 3/{side_by_side.SHARDS} ] || eval "$END"
"""


@pytest.fixture
def pure_logic(tmp_path, monkeypatch):
    """Runs the pure-logic part of the gate: its exit status and the files it gave to pytest."""
    ran, python = tmp_path / "ran", tmp_path / "python"
    python.write_text(PYTHON)
    python.chmod(0o755)
    monkeypatch.delenv("PURE_LOGIC_SHARD", raising=False)  # set where a shard runs this test

    def run(**variables: str) -> tuple[int, list[str]]:
        ran.write_text("")
        env = os.environ | {"PYTHON": str(python), "RAN": str(ran), "VALIDATE_PART": "pure-logic"} | variables
        gate = subprocess.run(["bash", str(ROOT / "scripts/ci-local.sh")], env=env, capture_output=True, text=True)
        return gate.returncode, ran.read_text().split()

    return run


def test_every_file_of_the_list_is_in_exactly_one_shard(pure_logic):
    listed = re.search(r"PURE_LOGIC_TESTS=\((.*?)\n  \)", GATE, re.S)[1].split()
    assert pure_logic() == (0, listed)
    runs = [pure_logic(**variables) for part, variables in side_by_side.PARTS.items() if part != "rest"]
    assert [status for status, _files in runs] == [0] * side_by_side.SHARDS
    assert all(files for _status, files in runs)
    assert sorted(file for _status, files in runs for file in files) == sorted(listed)


@pytest.mark.parametrize("shard", ["0/4", "5/4", "one"])
def test_an_invalid_shard_fails_and_runs_nothing(pure_logic, shard):
    status, files = pure_logic(PURE_LOGIC_SHARD=shard)
    assert status != 0 and files == []


def test_a_shard_in_which_pytest_runs_no_test_fails(pure_logic):
    assert pure_logic(PURE_LOGIC_SHARD="1/4", STATUS=str(int(pytest.ExitCode.NO_TESTS_COLLECTED)))[0] == 1


def test_every_part_of_the_gate_runs_in_ci():
    parts = {part for parts in re.findall(r"^if in_part ([\w -]+?)(?:;| &&)", GATE, re.M) for part in parts.split()}
    side = {variables["VALIDATE_PART"] for variables in side_by_side.PARTS.values()}
    assert parts == side | (set(verdify_path_impact.FULL_VALIDATE_PARTS) - {"tests"})
    # validate.sh runs steps of its own in some parts. Under a name that CI does not start they would run nowhere.
    validate = (ROOT / "ci/gha/validate.sh").read_text()
    cases = re.findall(r'case "\$\{VALIDATE_PART:-all\}" in(.*?)esac', validate, re.S)
    labels = [label for case in cases for label in re.findall(r"^[ \t]*([\w-]+(?: \| [\w-]+)*)\)", case, re.M)]
    labels += re.findall(r'"\$\{VALIDATE_PART:-all\}" = ([\w-]+)', validate)
    named = {name for label in labels for name in label.split(" | ")}
    assert "tests" in named and named <= {"all", *verdify_path_impact.FULL_VALIDATE_PARTS}


def test_the_clock_for_upper_bounds_runs_with_this_process(own_time):
    """The fixture of tests/conftest.py. A clock that stood still would let every bound on it pass."""
    started, own = time.monotonic(), own_time()
    while own_time() - own < 0.3:
        assert time.monotonic() - started < 60
        time.sleep(0.01)
    assert time.monotonic() - started > 0.25  # not faster than the wall clock
    own = own_time()
    ctypes.PyDLL(None).usleep(500_000)  # no thread of this process runs meanwhile, as when the machine stops it
    assert own_time() - own < 0.25


@pytest.fixture
def job(tmp_path, monkeypatch, capsys):
    """Runs the runner in a folder with the stand-in: its exit status and its log."""
    for name in ("scripts", "started"):
        (tmp_path / name).mkdir()
    (tmp_path / "scripts/ci-local.sh").write_text(STAND_IN)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STARTED", str(tmp_path / "started"))
    monkeypatch.delenv("PURE_LOGIC_SHARD", raising=False)

    def run(end: str) -> tuple[int, str]:
        monkeypatch.setenv("END", end)
        return side_by_side.main(), capsys.readouterr().out

    return run


def test_all_processes_run_at_the_same_time_each_with_its_own_folder(job):
    status, log = job("exit 0")
    assert status == 0, log
    folders = dict(re.findall(r"^log of (\S+) in (\S+)$", log, re.M))
    shards = [f"{i}/{side_by_side.SHARDS}" for i in range(1, side_by_side.SHARDS + 1)]
    assert sorted(folders) == [*shards, "rest"]
    assert len(set(folders.values())) == PROCESSES
    assert log.count(": passed, ") == 2 * PROCESSES  # above each log, and in the list at the end


@pytest.mark.parametrize(
    ("end", "ending"),
    [
        ("exit 1", "exit 1"),
        ("kill -9 $$", "killed by signal 9"),
        ("sleep 600", "hung, stopped after 5 s"),
    ],
)
def test_one_process_that_does_not_pass_fails_the_job(job, monkeypatch, end, ending):
    if "hung" in ending:
        monkeypatch.setattr(side_by_side, "LIMIT_S", 5)
    status, log = job(end)
    assert status == 1
    assert len(re.findall(rf"pure-logic 3/{side_by_side.SHARDS}: FAILED \({ending}\), \d+ s", log)) == 2
    # Five seconds may be too few to get that far.
    assert f"log of 3/{side_by_side.SHARDS} in" in log or "hung" in ending
