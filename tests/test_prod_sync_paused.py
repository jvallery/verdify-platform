"""scripts/prod-sync-paused.py restores the paused Deployments whatever the sync does (#2038).

Each case runs the script against the real production render with a stub kubectl that keeps the three
Deployments' replica counts and the Application's operation state in a JSON file: a sync that fails at its
first wave, a sync that stalls, Ctrl-C during the wait, SIGTERM during the wait, and a Deployment whose read
fails. In every case the three end at their counts in Git, or the script names the one it could not restore.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "prod-sync-paused.py"
PROD = ROOT / "deploy/k8s/overlays/prod"
PAUSED = ("verdify-api", "verdify-mcp", "verdify-operator-api")
REVISION = "0123456789abcdef0123456789abcdef01234567"

pytestmark = pytest.mark.skipif(shutil.which("kustomize") is None, reason="kustomize renders the production overlay")

STUB = r"""
import json, sys
from pathlib import Path

state_path = Path(__file__).with_name("state.json")
state = json.loads(state_path.read_text())
args = sys.argv[1:]
state["calls"].append(args)

def save():
    state_path.write_text(json.dumps(state))

def application():
    return {"metadata": {"resourceVersion": "7"}, "operation": None, "status": state["app_status"]}

if args[:2] == ["get", "application"]:
    save()
    print(json.dumps(application()))
elif args[:2] == ["patch", "application"]:
    state["app_status"] = state["after_submit"]
    state["submitted"] = json.loads(args[args.index("-p") + 1])
    save()
elif args[:3] == ["-n", "verdify-prod", "scale"]:
    replicas = int(args[-1].split("=", 1)[1])
    for name in args[4:-1]:
        if name in state["fail_scale"]:
            save()
            sys.exit("scale refused")
        state["replicas"][name] = replicas
    save()
elif args[:4] == ["-n", "verdify-prod", "get", "deploy"] and "-o" in args:
    name = args[4]
    save()
    if name in state["fail_get"]:
        sys.exit("get refused")
    print(state["replicas"][name], end="")
elif args[:4] == ["-n", "verdify-prod", "get", "deploy"]:
    save()
    for name in args[4:]:
        print(name, state["replicas"][name])
else:
    save()
    sys.exit(f"unexpected kubectl {args}")
"""

HOOKS_ONLY = [{"kind": "Job", "name": "verdify-migrate", "hookType": "PreSync", "hookPhase": "Succeeded"}]


@pytest.fixture(scope="module")
def git_counts() -> dict[str, int]:
    render = subprocess.run(["kustomize", "build", str(PROD)], check=True, capture_output=True, text=True).stdout
    counts = {
        doc["metadata"]["name"]: doc["spec"].get("replicas", 1)
        for doc in yaml.safe_load_all(render)
        if doc and doc["kind"] == "Deployment" and doc["metadata"]["name"] in PAUSED
    }
    assert sorted(counts) == sorted(PAUSED)
    return counts


def stub(tmp_path: Path, git_counts: dict[str, int], after_submit: dict, **faults) -> tuple[Path, list[str]]:
    (tmp_path / "kubectl.py").write_text(STUB, encoding="utf-8")
    state = {
        "calls": [],
        "replicas": dict(git_counts),
        "app_status": {"operationState": {"phase": "Succeeded"}},
        "after_submit": after_submit,
        "fail_get": faults.get("fail_get", []),
        "fail_scale": faults.get("fail_scale", []),
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    command = [
        sys.executable,
        str(SCRIPT),
        "--revision",
        REVISION,
        "--operator",
        "test",
        "--kubectl",
        f"{sys.executable} {tmp_path / 'kubectl.py'}",
        "--poll",
        "0.1",
        "--max-wait",
        faults.get("max_wait", "5"),
    ]
    return tmp_path / "state.json", command


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def assert_paused_then_restored(state: dict, git_counts: dict[str, int]) -> None:
    assert ["-n", "verdify-prod", "scale", "deploy", *PAUSED, "--replicas=0"] in state["calls"]
    assert state["replicas"] == git_counts


def test_a_sync_that_fails_at_its_first_wave_leaves_the_git_counts(tmp_path, git_counts):
    failed = {"operationState": {"phase": "Failed", "syncResult": {"resources": HOOKS_ONLY}}}
    path, command = stub(tmp_path, git_counts, failed)
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "operation ended Failed" in proc.stderr
    state = read(path)
    assert_paused_then_restored(state, git_counts)
    assert state["submitted"][2]["value"]["sync"] == {"revision": REVISION, "prune": False}


def test_a_stalled_sync_is_restored_at_the_wait_limit(tmp_path, git_counts):
    stalled = {"operationState": {"phase": "Running", "syncResult": {"resources": HOOKS_ONLY}}}
    path, command = stub(tmp_path, git_counts, stalled, max_wait="1")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "wait limit" in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


def test_restore_happens_once_presync_is_done_while_the_sync_still_runs(tmp_path, git_counts):
    running = {
        "operationState": {
            "phase": "Running",
            "syncResult": {"resources": [*HOOKS_ONLY, {"kind": "Deployment", "name": "verdify-api"}]},
        }
    }
    path, command = stub(tmp_path, git_counts, running, max_wait="60")
    started = time.monotonic()
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert time.monotonic() - started < 30
    assert "PreSync hooks done" in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


@pytest.mark.parametrize(("signum", "code"), [(signal.SIGINT, 130), (signal.SIGTERM, 128 + signal.SIGTERM)])
def test_an_interrupted_wait_restores_before_it_stops(tmp_path, git_counts, signum, code):
    stalled = {"operationState": {"phase": "Running", "syncResult": {"resources": HOOKS_ONLY}}}
    path, command = stub(tmp_path, git_counts, stalled, max_wait="60")
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 30
    while "submitted" not in read(path):
        assert time.monotonic() < deadline and proc.poll() is None
        time.sleep(0.05)
    assert all(read(path)["replicas"][name] == 0 for name in PAUSED)
    os.kill(proc.pid, signum)
    _, stderr = proc.communicate(timeout=30)
    assert proc.returncode == code, stderr
    assert_paused_then_restored(read(path), git_counts)


def test_one_failing_deployment_does_not_stop_the_others(tmp_path, git_counts):
    failed = {"operationState": {"phase": "Failed", "syncResult": {"resources": HOOKS_ONLY}}}
    path, command = stub(tmp_path, git_counts, failed, fail_get=["verdify-api"])
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert "NOT RESTORED: verdify-api" in proc.stderr
    state = read(path)
    assert state["replicas"]["verdify-api"] == 0
    assert {name: state["replicas"][name] for name in PAUSED[1:]} == {name: git_counts[name] for name in PAUSED[1:]}


def test_a_running_operation_is_refused_before_anything_is_scaled(tmp_path, git_counts):
    path, command = stub(tmp_path, git_counts, {})
    state = read(path)
    state["app_status"] = {"operationState": {"phase": "Running"}}
    path.write_text(json.dumps(state), encoding="utf-8")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert not any("scale" in call for call in read(path)["calls"])
    assert read(path)["replicas"] == git_counts
