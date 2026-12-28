"""scripts/prod-sync-paused.py restores the paused Deployments whatever the sync does (#2038).

Each case runs the script against the production render, from a disposable Git checkout of deploy/k8s, with a
stub kubectl that keeps the three Deployments' replica counts and the Application in a JSON file. Like the API
server, the stub moves the Application's resourceVersion when a Deployment is scaled (Argo CD rewrites the
status) and rejects a patch whose `test` names an older version. Cases: a sync that fails at its first wave, a
stalled sync, Ctrl-C, SIGTERM and a closed terminal during the wait, a Deployment whose read fails or hangs, a conflict on submit,
and a checkout that is not the release. The three end at their Git counts, or the script names the one it could
not restore.

PROD_SYNC_STUB_DELAY=1 makes every stub call take a second longer, as on a busy machine; all cases must pass then too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from conftest import rendered_objects

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "prod-sync-paused.py"
PAUSED = ("verdify-api", "verdify-mcp", "verdify-operator-api")

pytestmark = pytest.mark.skipif(
    shutil.which("kustomize") is None or shutil.which("git") is None,
    reason="kustomize renders the production overlay from a Git checkout",
)

STUB = r"""
import fcntl, json, sys, time
from pathlib import Path

state_path = Path(__file__).with_name("state.json")
time.sleep(json.loads(state_path.read_text())["delay"])
# An interrupt can leave a call behind that still runs beside the next one: only one at a time reads and saves the file.
lock = state_path.with_suffix(".lock").open("w")
fcntl.flock(lock, fcntl.LOCK_EX)
state = json.loads(state_path.read_text())
args = [arg for arg in sys.argv[1:] if not arg.startswith("--request-timeout=")]
assert len(args) == len(sys.argv) - 2, "every kubectl call carries --request-timeout"
state["calls"].append(args)

def save():
    # A test reads the file while the script runs: replace it whole, so that nobody sees it empty.
    fresh = state_path.with_suffix(".new")
    fresh.write_text(json.dumps(state))
    fresh.replace(state_path)
    fcntl.flock(lock, fcntl.LOCK_UN)

if args[:2] == ["get", "application"]:
    save()
    app = {
        "metadata": {"resourceVersion": str(state["rv"])},
        "spec": state["app_spec"],
        "operation": state["operation"],
        "status": state["app_status"],
    }
    print(json.dumps(app))
elif args[:2] == ["patch", "application"] and state["hang_patch"]:
    save()
    time.sleep(600)
elif args[:2] == ["patch", "application"]:
    patch = json.loads(args[args.index("-p") + 1])
    if state["conflicts"] > 0:
        state["conflicts"] -= 1
        state["rv"] += 1
        if state["spec_after_conflict"] is not None:
            state["app_spec"] = state["spec_after_conflict"]
    if patch[0] != {"op": "test", "path": "/metadata/resourceVersion", "value": str(state["rv"])}:
        state["rejected"] += 1
        save()
        sys.exit("The request is invalid: the server rejected our request due to an error in our request")
    state["app_status"] = state["after_submit"]
    # Argo CD copies the operation into operationState once it runs, and keeps it there when it is over.
    state["app_status"]["operationState"]["operation"] = {**patch[2]["value"], **state["runs_as"]}
    state["submitted"] = patch
    state["submits"] = state.get("submits", 0) + 1
    state["rv"] += 1
    if state["lose_patch_reply"]:
        # Applied, but the reply never reached the caller. A sync that fails at once is over before the next read.
        if not state["ends_at_once"]:
            state["operation"] = patch[2]["value"]
        save()
        sys.exit("Unable to connect to the server: net/http: request canceled")
    save()
elif args[:3] == ["-n", "verdify-prod", "scale"]:
    replicas = int(args[-1].split("=", 1)[1])
    for name in args[4:-1]:
        if name in state["fail_scale"]:
            save()
            sys.exit("scale refused")
        state["replicas"][name] = replicas
    state["rv"] += 1  # the Deployments go OutOfSync and Argo CD rewrites the Application's status
    if replicas == 0:
        state["operation"] = state["starts_meanwhile"]
    save()
    if replicas == 0 and state["hang_scale_zero"]:
        time.sleep(600)
elif args[:4] == ["-n", "verdify-prod", "get", "deploy"] and "-o" in args:
    name = args[4]
    save()
    if name in state["hang_get"]:
        time.sleep(600)
    if name in state["fail_get"] or state["fail_get_once"].pop(name, None):
        fcntl.flock(lock, fcntl.LOCK_EX)
        save()
        sys.exit("get refused")
    print(state["replicas"][name], end="")
elif args[:4] == ["-n", "verdify-prod", "get", "deploy"]:
    save()
    if state["hang_table"]:
        time.sleep(600)
    for name in args[4:]:
        print(name, state["replicas"][name])
else:
    save()
    sys.exit(f"unexpected kubectl {args}")
"""

# Local amtool stand-in. It shares the call log with kubectl so the ordering is observable.
SILENCE_STUB = r"""
import argparse, json, sys, time
from datetime import datetime, timezone
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("action", choices=["silence"])
parser.add_argument("verb", choices=["add"])
parser.add_argument("--author", required=True)
parser.add_argument("--comment", required=True)
parser.add_argument("--end", required=True)
parser.add_argument("matchers", nargs="+")
args = parser.parse_args()
path = Path(__file__).with_name("state.json")
state = json.loads(path.read_text())
time.sleep(state["delay"])
state["calls"].append(["silence", "add"])
state["silence"] = {
    "createdBy": args.author, "comment": args.comment,
    "startsAt": datetime.now(timezone.utc).isoformat(), "endsAt": args.end,
    "matchers": [{"name": k, "value": v, "isRegex": False, "isEqual": True}
                 for k, v in (m.split("=", 1) for m in args.matchers)],
}
path.write_text(json.dumps(state))
if state.get("silence_fault") == "hang":
    time.sleep(600)
sys.exit(1 if state.get("silence_fault") == "fail" else 0)
"""


def hook(name: str, phase: str) -> dict:
    return {"kind": "Job", "name": name, "hookType": "PreSync", "hookPhase": phase, "syncPhase": "PreSync"}


def operation(phase: str, *hooks: dict) -> dict:
    # The namespace comes first and is no hook, as in the releases of December 23, 2026.
    namespace = {"kind": "Namespace", "name": "verdify-prod", "hookPhase": "Succeeded", "syncPhase": "PreSync"}
    return {"operationState": {"phase": phase, "syncResult": {"resources": [namespace, *hooks]}}}


FAILED = operation("Failed", hook("verdify-migrate", "Failed"))
STALLED = operation("Running", hook("verdify-migrate", "Running"))
# Seconds after which a call that hangs (for 600 s) is given up. The calls that answer start a Python within the
# same limit, so it leaves them room on a busy machine.
CUT_OFF = "10"
STUB_DELAY = float(os.environ.get("PROD_SYNC_STUB_DELAY", "0"))
# Wait limits in seconds for a case that must reach its limit. The first keeps an idle machine fast; the next is for a
# machine so busy that the calls before the wait used the first one up.
LIMITS = (1, 8, 32)
NEVER_WAITED = "sync was not submitted|NOT KNOWN whether|phase not started"


def slowed(path: Path) -> float:
    """The seconds that the stubs of this run were told to add."""
    return STUB_DELAY * len(read(path)["calls"])


def run_to_the_limit(
    stub, own_time, after_submit: dict, too_slow: str, limits=LIMITS, **faults
) -> tuple[subprocess.CompletedProcess[str], dict]:
    """Run the script against its real wait limit. Only a run whose output matches too_slow, so that it did not get as
    far as the case under test, is repeated with the next limit. Every run ends close to its own limit."""
    for limit in limits:
        path, command = stub(after_submit, max_wait=str(limit), **faults)
        started = own_time()
        proc = subprocess.run(command, capture_output=True, text=True, check=False, timeout=150)
        assert own_time() - started < limit + 25 + slowed(path), proc.stderr
        if not re.search(too_slow, proc.stderr):
            break
    return proc, read(path)


def run_with_a_hung_call(path: Path, command: list[str], own_time) -> subprocess.CompletedProcess[str]:
    started = own_time()
    proc = subprocess.run(command, capture_output=True, text=True, check=False, timeout=100)
    assert own_time() - started < 25 + slowed(path)  # the script's other limits are 30 s and more
    assert f"did not answer within {CUT_OFF} s" in proc.stderr
    return proc


def git(checkout: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(scope="module")
def checkout(tmp_path_factory) -> tuple[Path, str]:
    """A disposable Git checkout holding this tree's deploy/k8s, and its commit."""
    root = tmp_path_factory.mktemp("checkout")
    shutil.copytree(ROOT / "deploy/k8s", root / "deploy/k8s")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-q", "-m", "release")
    return root, git(root, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def deployments() -> list[dict]:
    found = [doc for doc in rendered_objects() if doc["kind"] == "Deployment" and doc["metadata"]["name"] in PAUSED]
    assert sorted(doc["metadata"]["name"] for doc in found) == sorted(PAUSED)
    return found


@pytest.fixture(scope="module")
def git_counts(deployments) -> dict[str, int]:
    return {doc["metadata"]["name"]: doc["spec"].get("replicas", 1) for doc in deployments}


@pytest.fixture(scope="module")
def short_render(deployments, tmp_path_factory) -> Path:
    """Stands for Kustomize and prints only the three Deployments: the whole render costs seconds in every run."""
    program = tmp_path_factory.mktemp("render") / "kustomize"
    program.write_text(f"#!/bin/sh\ncat <<'END'\n{yaml.safe_dump_all(deployments)}END\n", encoding="utf-8")
    program.chmod(0o755)
    return program


@pytest.fixture
def stub(tmp_path, checkout, git_counts, short_render):
    root, revision = checkout

    def make(after_submit: dict, **faults) -> tuple[Path, list[str]]:
        (tmp_path / "kubectl.py").write_text(STUB, encoding="utf-8")
        state = {
            "calls": [],
            "delay": STUB_DELAY,
            "rv": 7,
            "rejected": 0,
            "conflicts": faults.get("conflicts", 0),
            "app_spec": faults.get("app_spec", {}),
            "spec_after_conflict": faults.get("spec_after_conflict"),
            "replicas": dict(git_counts),
            "app_status": {"operationState": {"phase": "Succeeded"}},
            "after_submit": after_submit,
            "fail_get": faults.get("fail_get", []),
            "hang_get": faults.get("hang_get", []),
            "fail_get_once": dict.fromkeys(faults.get("fail_get_once", []), True),
            "fail_scale": [],
            "starts_meanwhile": faults.get("starts_meanwhile"),
            "runs_as": faults.get("runs_as", {}),
            "ends_at_once": faults.get("ends_at_once", False),
            "operation": None,
            "lose_patch_reply": faults.get("lose_patch_reply", False),
            "hang_scale_zero": faults.get("hang_scale_zero", False),
            "hang_patch": faults.get("hang_patch", False),
            "hang_table": faults.get("hang_table", False),
        }
        (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
        command = [
            sys.executable,
            str(SCRIPT),
            "--revision",
            faults.get("revision", revision),
            "--operator",
            "test",
            "--overlay",
            str(root / "deploy/k8s/overlays/prod"),
            *([] if faults.get("real_render") else ["--kustomize", str(short_render)]),
            "--kubectl",
            f"{sys.executable} {tmp_path / 'kubectl.py'}",
            "--poll",
            "0.1",
            "--max-wait",
            faults.get("max_wait", "120"),
            "--call-timeout",
            faults.get("call_timeout", "20"),
            "--restore-for",
            faults.get("restore_for", "1"),
        ]
        return tmp_path / "state.json", command

    return make


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def assert_paused_then_restored(state: dict, git_counts: dict[str, int]) -> None:
    assert ["-n", "verdify-prod", "scale", "deploy", *PAUSED, "--replicas=0"] in state["calls"]
    assert state["replicas"] == git_counts


def test_a_sync_that_fails_at_its_first_wave_leaves_the_git_counts(stub, git_counts, checkout):
    path, command = stub(FAILED, real_render=True)  # as an operator starts it, without --kustomize
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "operation ended Failed" in proc.stderr
    state = read(path)
    assert_paused_then_restored(state, git_counts)
    assert state["submitted"][2]["value"]["sync"] == {"revision": checkout[1], "prune": False}


def test_the_submit_tests_the_version_read_after_the_scale(stub, git_counts):
    # The scale moves the resourceVersion; a version read before it would be rejected and nothing submitted.
    path, command = stub(FAILED)
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    state = read(path)
    assert state["rejected"] == 0
    assert state["submitted"][0]["value"] == "8"


def test_a_conflict_on_submit_is_retried_with_a_fresh_read(stub, git_counts):
    path, command = stub(FAILED, conflicts=2, max_wait="60")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    state = read(path)
    assert state["rejected"] == 2
    assert "submitted" in state
    assert_paused_then_restored(state, git_counts)


@pytest.mark.parametrize(
    "spec",
    [
        {},
        {"syncPolicy": None},
        {"syncPolicy": {}},
        {"syncPolicy": {"syncOptions": None}},
        {"syncPolicy": {"syncOptions": []}},
        {"syncPolicy": {"syncOptions": ["RespectIgnoreDifferences=true", "ServerSideApply=true"]}},
    ],
)
def test_submit_copies_live_options_in_order_or_omits_the_field(stub, checkout, spec):
    path, command = stub(FAILED, app_spec=spec)
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    expected = {"revision": checkout[1], "prune": False}
    options = (spec.get("syncPolicy") or {}).get("syncOptions")
    if options:
        expected["syncOptions"] = options
    assert read(path)["submitted"][2]["value"]["sync"] == expected


@pytest.mark.parametrize("latest", [["ServerSideApply=true", "RespectIgnoreDifferences=true"], []])
def test_submit_rereads_options_after_a_conflict(stub, git_counts, latest):
    original = ["ServerSideApply=false"]
    path, command = stub(
        FAILED,
        app_spec={"syncPolicy": {"syncOptions": original}},
        spec_after_conflict={"syncPolicy": {"syncOptions": latest}},
        conflicts=1,
        max_wait="60",
    )
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    state = read(path)
    attempts = [json.loads(call[call.index("-p") + 1]) for call in state["calls"] if call[0] == "patch"]
    assert len(attempts) == 2 and state["rejected"] == 1
    assert attempts[0][2]["value"]["sync"]["syncOptions"] == original
    sync = state["submitted"][2]["value"]["sync"]
    if latest:
        assert sync["syncOptions"] == latest
    else:
        assert "syncOptions" not in sync
    assert state["submitted"][0]["value"] == "9"
    assert_paused_then_restored(state, git_counts)


def test_changed_operation_options_do_not_end_the_wait(stub, git_counts, checkout):
    path, command = stub(
        operation("Running", hook("verdify-migrate", "Succeeded")),
        app_spec={"syncPolicy": {"syncOptions": ["ServerSideApply=true"]}},
        runs_as={"sync": {"revision": checkout[1], "prune": False, "syncOptions": ["ServerSideApply=false"]}},
    )
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "migrate hook done" in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


def test_a_submit_that_keeps_conflicting_restores_without_a_sync(stub, git_counts):
    path, command = stub(FAILED, conflicts=99, max_wait="60")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert "not submitted after 5 attempts" in proc.stderr
    state = read(path)
    assert "submitted" not in state
    assert_paused_then_restored(state, git_counts)


def test_a_stalled_sync_is_restored_at_the_wait_limit(stub, git_counts, own_time):
    proc, state = run_to_the_limit(stub, own_time, STALLED, NEVER_WAITED)
    assert proc.returncode == 0, proc.stderr
    assert "wait limit reached (phase Running)" in proc.stderr
    assert_paused_then_restored(state, git_counts)


def test_the_default_pause_limit_is_two_minutes():
    proc = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=True)
    assert "(default 120)" in " ".join(proc.stdout.split())


def test_restore_happens_once_the_migrations_are_done_while_the_other_hooks_still_run(stub, git_counts):
    others = hook("verdify-runtime-role-bootstrap", "Running")
    path, command = stub(operation("Running", hook("verdify-migrate", "Succeeded"), others), max_wait="120")
    started = time.monotonic()
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert time.monotonic() - started < 60
    assert "migrate hook done" in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


def with_silence(path: Path, command: list[str], fault: str = "") -> list[str]:
    program = path.with_name("amtool.py")
    program.write_text(SILENCE_STUB, encoding="utf-8")
    state = read(path)
    state["silence_fault"] = fault
    path.write_text(json.dumps(state), encoding="utf-8")
    return [*command, "--silence-command", f"{sys.executable} {program}"]


def muted(silence: dict, labels: dict[str, str], now: datetime) -> bool:
    """Alertmanager's exact-match, absolute-time suppression semantics, with a controllable clock."""
    return datetime.fromisoformat(silence["startsAt"]) <= now < datetime.fromisoformat(silence["endsAt"]) and all(
        labels.get(m["name"]) == m["value"] for m in silence["matchers"]
    )


def test_silence_is_narrow_precedes_pause_and_outlasts_restore_without_renewal(stub, git_counts, checkout):
    path, command = stub(FAILED, max_wait="120")
    before = datetime.now(UTC)
    proc = subprocess.run(with_silence(path, command), capture_output=True, text=True, check=False, timeout=100)
    after = datetime.now(UTC)
    assert proc.returncode == 0, proc.stderr
    state = read(path)
    assert_paused_then_restored(state, git_counts)
    silence = state["silence"]
    assert silence["createdBy"] == "test"
    assert "owner=test" in silence["comment"] and f"release={checkout[1]}" in silence["comment"]
    assert silence["matchers"] == [
        {"name": "alertname", "value": "NetworkWatchdogProbeDown", "isRegex": False, "isEqual": True},
        {"name": "check", "value": "probe-verdify-prod-api", "isRegex": False, "isEqual": True},
    ]
    end = datetime.fromisoformat(silence["endsAt"])
    assert before + timedelta(seconds=190) <= end <= after + timedelta(seconds=190)
    silence_index = state["calls"].index(["silence", "add"])
    pause_index = next(i for i, call in enumerate(state["calls"]) if "--replicas=0" in call)
    assert silence_index < pause_index
    assert [call for call in state["calls"] if call[0] == "silence"] == [["silence", "add"]]
    labels = {"alertname": "NetworkWatchdogProbeDown", "check": "probe-verdify-prod-api", "severity": "critical"}
    assert muted(silence, labels, after)  # restore does not cut short the watchdog's recovery
    assert not muted(silence, {**labels, "check": "another-api"}, after)
    assert not muted(silence, {**labels, "alertname": "AnotherAlert"}, after)


def test_an_overlong_pause_pages_after_the_fixed_silence_end(stub, git_counts):
    # The API cannot be restored. The watchdog keeps sending the firing alert; expiry must expose it again.
    path, command = stub(STALLED, max_wait="1", fail_get=["verdify-api"])
    proc = subprocess.run(with_silence(path, command), capture_output=True, text=True, check=False, timeout=100)
    assert proc.returncode == 1, proc.stderr
    state = read(path)
    assert state["replicas"]["verdify-api"] == 0
    assert "NOT RESTORED: verdify-api" in proc.stderr
    silence = state["silence"]
    start, end = (datetime.fromisoformat(silence[key]) for key in ("startsAt", "endsAt"))
    assert 60 < (end - start).total_seconds() <= 71
    alert = {"alertname": "NetworkWatchdogProbeDown", "check": "probe-verdify-prod-api"}
    # Two failed watchdog samples 30 s apart; still firing after the planned limit and recovery allowance.
    assert muted(silence, alert, start + timedelta(seconds=30))
    assert muted(silence, alert, end - timedelta(microseconds=1))
    assert not muted(silence, alert, end)
    assert not muted(silence, alert, end + timedelta(seconds=30))


@pytest.mark.parametrize("fault", ["fail", "hang", "missing", "malformed"])
def test_silence_failure_is_bounded_and_does_not_stop_release_or_restore(stub, git_counts, own_time, fault):
    path, command = stub(FAILED)
    command = with_silence(path, command, fault)
    if fault == "missing":
        command[-1] = str(path.with_name("no-such-command"))
    elif fault == "malformed":
        command[-1] = "'unterminated"
    started = own_time()
    proc = subprocess.run(command, capture_output=True, text=True, check=False, timeout=100)
    assert own_time() - started < 25 + slowed(path)
    assert proc.returncode == 0, proc.stderr
    assert "WARNING: silence command failed" in proc.stderr
    if fault == "hang":
        assert "TimeoutExpired" in proc.stderr
    state = read(path)
    assert "submitted" in state
    assert_paused_then_restored(state, git_counts)


def test_no_silence_command_warns_and_still_restores(stub, git_counts):
    path, command = stub(FAILED)
    proc = subprocess.run(command, capture_output=True, text=True, check=False, timeout=100)
    assert proc.returncode == 0, proc.stderr
    assert "--silence-command is missing" in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


@pytest.mark.parametrize("wait", ["nan", "inf", "-1", "0"])
def test_nonpositive_or_unbounded_pause_limit_is_refused_before_calls(stub, wait):
    path, command = stub(FAILED, max_wait=wait)
    proc = subprocess.run(with_silence(path, command), capture_output=True, text=True, check=False, timeout=100)
    assert proc.returncode == 2
    assert "--max-wait must be finite and greater than zero" in proc.stderr
    assert read(path)["calls"] == []


def test_the_account_that_is_named_like_the_hook_does_not_end_the_wait(stub, git_counts, own_time):
    """An armed sync makes a ServiceAccount verdify-migrate in the wave before the Job of the same name."""
    account = {**hook("verdify-migrate", "Succeeded"), "kind": "ServiceAccount"}
    after_submit = operation("Running", account, hook("verdify-migrate", "Running"))
    proc, state = run_to_the_limit(stub, own_time, after_submit, NEVER_WAITED)
    assert "migrate hook done" not in proc.stderr
    assert "wait limit reached (phase Running)" in proc.stderr
    assert_paused_then_restored(state, git_counts)


def started_and_paused(path: Path, command: list[str]) -> subprocess.Popen[str]:
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 60
    while "submitted" not in read(path):
        assert time.monotonic() < deadline and proc.poll() is None
        time.sleep(0.05)
    assert all(read(path)["replicas"][name] == 0 for name in PAUSED)
    return proc


def test_ctrl_c_that_also_ends_the_reader_of_its_lines_restores_all_three(stub, git_counts):
    """In `prod-sync-paused.py ... 2>&1 | tee log`, Ctrl-C ends tee first, and each line written after that fails."""
    path, command = stub(STALLED, max_wait="240")
    proc = started_and_paused(path, command)
    proc.stderr.close()
    os.kill(proc.pid, signal.SIGINT)
    assert proc.wait(timeout=60) == 130
    assert_paused_then_restored(read(path), git_counts)


@pytest.mark.parametrize(
    ("signum", "code"), [(signal.SIGINT, 130), *((s, 128 + s) for s in (signal.SIGTERM, signal.SIGHUP))]
)
def test_an_interrupted_wait_restores_before_it_stops(stub, git_counts, signum, code):
    path, command = stub(STALLED, max_wait="240")
    proc = started_and_paused(path, command)
    os.kill(proc.pid, signum)
    _, stderr = proc.communicate(timeout=60)
    assert proc.returncode == code, stderr
    assert_paused_then_restored(read(path), git_counts)


def test_ctrl_c_restores_a_run_that_a_shell_started_in_the_background(stub, git_counts):
    """A shell without job control starts `command &` with SIGINT ignored."""
    path, command = stub(STALLED, max_wait="240")
    proc = started_and_paused(path, ["bash", "-c", "trap '' INT; exec \"$@\"", "bash", *command])
    os.kill(proc.pid, signal.SIGINT)
    _, stderr = proc.communicate(timeout=60)
    assert proc.returncode == 130, stderr
    assert_paused_then_restored(read(path), git_counts)


def test_the_caller_can_name_the_run_to_find_its_operation(stub):
    path, command = stub(FAILED)
    proc = subprocess.run([*command, "--run-id", "saturday-1"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert read(path)["submitted"][2]["value"]["info"] == [{"name": "prod-sync-paused-run", "value": "saturday-1"}]


@pytest.mark.parametrize("same_commit", [True, False])
def test_an_id_that_was_used_before_is_refused_before_anything_is_scaled(stub, git_counts, checkout, same_commit):
    """The finished operation of the first run would be taken for the second one's, and nothing would be synced."""
    path, command = stub(FAILED)
    state = read(path)
    sync = {"revision": checkout[1] if same_commit else "0" * 40, "prune": False}
    info = [{"name": "prod-sync-paused-run", "value": "saturday-1"}]
    state["app_status"] = {"operationState": {"phase": "Succeeded", "operation": {"info": info, "sync": sync}}}
    path.write_text(json.dumps(state), encoding="utf-8")
    proc = subprocess.run([*command, "--run-id", "saturday-1"], capture_output=True, text=True, check=False)
    assert proc.returncode == 3, proc.stderr
    assert "the id saturday-1 was used before" in proc.stderr
    state = read(path)
    assert "submitted" not in state and not any("scale" in call for call in state["calls"])


def test_one_failing_deployment_does_not_stop_the_others(stub, git_counts):
    path, command = stub(FAILED, fail_get=["verdify-api"])
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert "NOT RESTORED: verdify-api" in proc.stderr
    state = read(path)
    assert state["replicas"]["verdify-api"] == 0
    assert {name: state["replicas"][name] for name in PAUSED[1:]} == {name: git_counts[name] for name in PAUSED[1:]}


def test_a_hung_kubectl_in_the_restore_is_a_miss_and_the_others_are_restored(stub, git_counts, own_time):
    path, command = stub(FAILED, hang_get=["verdify-api"], call_timeout=CUT_OFF)
    proc = run_with_a_hung_call(path, command, own_time)
    assert proc.returncode == 1
    assert "NOT RESTORED: verdify-api" in proc.stderr
    state = read(path)
    assert state["replicas"]["verdify-api"] == 0
    assert {name: state["replicas"][name] for name in PAUSED[1:]} == {name: git_counts[name] for name in PAUSED[1:]}


def test_a_running_operation_is_refused_before_anything_is_scaled(stub, git_counts):
    path, command = stub({})
    state = read(path)
    state["app_status"] = {"operationState": {"phase": "Running"}}
    path.write_text(json.dumps(state), encoding="utf-8")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 3  # so that a caller does not touch the three either
    assert not any("scale" in call for call in read(path)["calls"])
    assert read(path)["replicas"] == git_counts


def test_a_checkout_that_is_not_the_revision_is_refused_before_any_call(stub):
    path, command = stub(FAILED, revision="0" * 40)
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 2
    assert "not --revision" in proc.stderr
    assert read(path)["calls"] == []


def test_a_checkout_with_changes_under_deploy_is_refused_before_any_call(stub, checkout):
    root, _ = checkout
    changed = root / "deploy/k8s/overlays/prod/kustomization.yaml"
    original = changed.read_text(encoding="utf-8")
    changed.write_text(original + "# local edit\n", encoding="utf-8")
    try:
        path, command = stub(FAILED)
        proc = subprocess.run(command, capture_output=True, text=True, check=False)
    finally:
        changed.write_text(original, encoding="utf-8")
    assert proc.returncode == 2
    assert "changes under deploy/k8s" in proc.stderr
    assert read(path)["calls"] == []


def test_a_submit_whose_reply_was_lost_is_recognised_as_ours(stub, git_counts):
    path, command = stub(FAILED, lose_patch_reply=True)
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    state = read(path)
    assert len([call for call in state["calls"] if call[:2] == ["patch", "application"]]) == 1
    assert "operation ended Failed" in proc.stderr
    assert_paused_then_restored(state, git_counts)


def test_a_hung_scale_to_zero_restores_without_submitting(stub, git_counts, own_time):
    path, command = stub(FAILED, hang_scale_zero=True, call_timeout=CUT_OFF)
    proc = run_with_a_hung_call(path, command, own_time)
    assert proc.returncode == 1
    assert "did not answer" in proc.stderr
    state = read(path)
    assert "submitted" not in state
    assert_paused_then_restored(state, git_counts)


def test_a_hung_summary_still_ends_with_not_restored(stub, git_counts, own_time):
    path, command = stub(FAILED, fail_get=["verdify-api"], hang_table=True, call_timeout=CUT_OFF)
    proc = run_with_a_hung_call(path, command, own_time)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert proc.stderr.rstrip().splitlines()[-1].startswith("NOT RESTORED: verdify-api")


def test_a_restore_that_fails_once_is_tried_again(stub, git_counts):
    """The API server can be away for the one second in which a Deployment is given back."""
    path, command = stub(FAILED, fail_get_once=list(PAUSED), restore_for="60")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "NOT RESTORED" not in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


@pytest.mark.parametrize("conflicts", [0, 4])
def test_a_lost_reply_of_a_sync_that_is_over_already_is_not_sent_again(stub, git_counts, conflicts):
    """With four conflicts before it, the lost reply is that of the last attempt."""
    path, command = stub(FAILED, lose_patch_reply=True, ends_at_once=True, conflicts=conflicts, max_wait="60")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "operation ended Failed" in proc.stderr
    state = read(path)
    assert state["submits"] == 1
    assert_paused_then_restored(state, git_counts)


def test_a_sync_of_the_same_operator_and_commit_is_not_taken_for_ours(stub, git_counts, checkout):
    """Somebody else starts one between the check and the submit, and only for one object."""
    other = {
        "initiatedBy": {"username": "test"},
        "sync": {"revision": checkout[1], "resources": [{"kind": "ConfigMap", "name": "x"}]},
    }
    path, command = stub(FAILED, starts_meanwhile=other)
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert "an operation started on the Application meanwhile" in proc.stderr
    state = read(path)
    assert "submitted" not in state
    assert_paused_then_restored(state, git_counts)


def test_the_wait_limit_counts_from_the_moment_the_three_go_down(stub, git_counts, own_time):
    """Conflicts cost a second each. After the limit no sync starts: its migration would meet the running API."""
    proc, state = run_to_the_limit(stub, own_time, STALLED, "did not answer within", conflicts=4)
    assert proc.returncode == 1
    assert "too little of the wait limit is left, and the sync was not submitted" in proc.stderr
    assert "submitted" not in state
    assert_paused_then_restored(state, git_counts)


@pytest.mark.parametrize(
    ("runs_as", "reason"),
    [
        ({"sync": {"resources": [{"kind": "ConfigMap", "name": "x"}]}}, "not a full sync without prune"),
        ({"sync": {"prune": True}}, "not a full sync without prune"),
        ({"sync": {"revision": "0" * 40}}, "our operation is at the commit " + "0" * 40),
        ({"info": []}, "no longer the one submitted here"),
    ],
)
def test_an_operation_that_is_not_the_submitted_full_sync_ends_the_wait(stub, git_counts, runs_as, reason):
    """A sync of named objects runs no hook, so nothing of it is worth waiting for."""
    path, command = stub(STALLED, runs_as=runs_as, max_wait="60")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert reason in proc.stderr
    assert_paused_then_restored(read(path), git_counts)


def test_a_lost_reply_without_a_trace_is_never_sent_again(stub, git_counts):
    """Ours was accepted and is over, and what the Application shows now does not carry our id."""
    path, command = stub(FAILED, lose_patch_reply=True, ends_at_once=True, runs_as={"info": []}, max_wait="60")
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    assert proc.returncode == 1
    assert "NOT KNOWN whether the sync was submitted" in proc.stderr
    state = read(path)
    assert state["submits"] == 1
    assert_paused_then_restored(state, git_counts)


def test_a_submit_that_hangs_ends_with_the_wait_limit(stub, git_counts, own_time):
    """The calls of the submit get what is left of the limit, not their whole time."""
    faults = {"hang_patch": True, "call_timeout": "60"}
    proc, state = run_to_the_limit(stub, own_time, FAILED, "sync was not submitted", limits=(4, 16), **faults)
    assert proc.returncode == 1
    assert "NOT KNOWN whether the sync was submitted" in proc.stderr
    assert_paused_then_restored(state, git_counts)
