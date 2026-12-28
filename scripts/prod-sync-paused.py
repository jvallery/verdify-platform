#!/usr/bin/env python3
"""Run a full production sync with the API, MCP and the operator API paused, and always restore them (#2038).

The exclusive-lock procedure in docs/runbooks/laptop-operator.md scales verdify-api, verdify-mcp and
verdify-operator-api to 0 so that the migrate hook meets no login attestation. Before #2038 the sync's later waves
were what brought them back, so a sync that stopped at an early wave left them at 0. This script:

1. reads each Deployment's replica count from the production render (the counts in Git);
2. refuses unless no operation is running on the Application;
3. scales the three to 0 and submits the full sync at the exact revision (the atomic patch of section 2). The
   operation carries an id of this run, so that a sync whose reply was lost is found again, running or over, and
   nobody else's is taken for it;
4. waits until the migrate hook has succeeded or the operation ends, at most --max-wait seconds from the scale to 0.
   An ordinary sync runs the hooks after it with the three up, so the pause does not wait for them. When the limit
   is reached before the sync is submitted, it is not submitted: its migration would meet the running API;
5. restores each of the three to its Git count, whatever the outcome.

It refuses before any change unless the checkout is at --revision with no change under deploy/k8s, so the counts
are the release's. Every kubectl call has a request timeout and a process timeout; a call that does not answer in
the restore counts as a miss for that Deployment, and the restore goes on to the next.

Step 5 also runs on any exit after step 3 begins: an error, Ctrl-C (SIGINT), SIGTERM, a closed terminal (SIGHUP) or
the wait limit. A restore never stops at one failing Deployment: it tries all three, tries those that
failed again for --restore-for seconds, and exits non-zero naming each one it could not restore. Status 2 or 3 says that it stopped before the scale to 0.

Usage, from a checkout at the release commit:
    .venv/bin/python scripts/prod-sync-paused.py --revision <exact-main-sha> --operator <name>
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

NAMESPACE = "verdify-prod"
APPLICATION = "verdify-prod-dark"
ARGO_NAMESPACE = "argocd"
PAUSED = ("verdify-api", "verdify-mcp", "verdify-operator-api")
MIGRATE_HOOK = "verdify-migrate"
TERMINAL = {"Succeeded", "Failed", "Error"}
ROOT = Path(__file__).resolve().parents[1]


class GuardError(RuntimeError):
    pass


def say(text: str) -> None:
    """One line for whoever reads. A reader that is gone must not stop the restore: Ctrl-C ends a `| tee` as well."""
    try:
        print(text, file=sys.stderr, flush=True)
    except OSError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stderr.fileno())


def git_counts(render: str) -> dict[str, int]:
    """Replica counts of the three paused Deployments in a production render; refuses anything incomplete."""
    counts: dict[str, int] = {}
    for document in yaml.safe_load_all(render):
        if not document or document.get("kind") != "Deployment":
            continue
        name = document.get("metadata", {}).get("name")
        if name in PAUSED:
            if name in counts:
                raise GuardError(f"the render has {name} twice")
            replicas = document.get("spec", {}).get("replicas", 1)
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas < 1:
                raise GuardError(f"the render gives {name} replicas={replicas!r}; expected an integer of at least 1")
            counts[name] = replicas
    missing = [name for name in PAUSED if name not in counts]
    if missing:
        raise GuardError(f"the render has no Deployment {', '.join(missing)}")
    return counts


RUN_ID = "prod-sync-paused-run"  # names the id of one run in the operation's info
SUBMIT_ATTEMPTS = 5
MIGRATION_SECONDS = (
    60.0  # no sync starts with less of the wait limit left than this, or than half of what the scale left
)
REFUSED = "The request is invalid"  # the API server's answer (422) to a patch whose test failed
UNKNOWN = "NOT KNOWN whether the sync was submitted; read the Application before you repeat"
NOTHING_SCALED = 3  # exit status: stopped before the scale to 0, so there is nothing to give back
RESTORE_PAUSE = 2.0  # seconds between two rounds of the restore
SILENCE_TIMEOUT = 10.0
API_RECOVERY_SECONDS = 40.0
SILENCE_MARGIN_SECONDS = 30.0  # includes the bounded silence call


def silence_pause(command: str, operator: str, revision: str, max_wait: float) -> None:
    """Best effort, before the pause. The absolute end is never renewed or shortened by the restore."""
    if not command:
        say("WARNING: --silence-command is missing; the planned API pause may page")
        return
    try:
        end = datetime.now(UTC) + timedelta(seconds=max_wait + API_RECOVERY_SECONDS + SILENCE_MARGIN_SECONDS)
        args = [
            *shlex.split(command),
            "silence",
            "add",
            f"--author={operator}",
            f"--comment=Planned API pause; owner={operator}; release={revision}",
            f"--end={end.isoformat()}",
            "alertname=NetworkWatchdogProbeDown",
            "check=probe-verdify-prod-api",
        ]
        # No shell and no inherited pipes: even a wrapper's hung child cannot hold up the restore.
        with subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
        ) as proc:
            try:
                code = proc.wait(timeout=SILENCE_TIMEOUT)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
            if code:
                say(f"WARNING: silence command failed (exit {code}); continuing; the planned API pause may page")
                return
        say(f"planned API pause silence set; expires at {end.isoformat()} (not ended at restore)")
    except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired) as error:
        # Do not echo the private command or its output into the release log.
        say(
            f"WARNING: silence command failed or timed out ({type(error).__name__}); continuing; the planned API pause may page"
        )


def check_checkout(overlay: Path, revision: str) -> None:
    """Refuse unless the checkout that renders the counts is at --revision with no change under deploy/k8s."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(overlay), *args], capture_output=True, text=True, check=True, timeout=30
        ).stdout.strip()

    head = git("rev-parse", "HEAD")
    if head != revision:
        raise GuardError(f"the checkout is at {head}, not --revision {revision}; the counts would not be the release's")
    top = Path(git("rev-parse", "--show-toplevel"))
    dirty = git("-C", str(top), "status", "--porcelain", "--untracked-files=all", "--", "deploy/k8s")
    if dirty:
        raise GuardError(f"the checkout has changes under deploy/k8s: {dirty.splitlines()[:5]}")


class Guard:
    def __init__(
        self, kubectl: list[str], counts: dict[str, int], call_timeout: float = 20.0, run_id: str = ""
    ) -> None:
        self.kubectl = kubectl
        self.counts = counts
        self.call_timeout = call_timeout
        self.armed = False
        self.run_id = run_id or uuid.uuid4().hex

    def run(self, *args: str, check: bool = True, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        """One kubectl call, bounded twice: the API request and the process itself."""
        limit = max(1.0, min(self.call_timeout, timeout if timeout is not None else self.call_timeout))
        command = [*self.kubectl, f"--request-timeout={max(1, int(limit) - 1)}s", *args]
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=limit)
        except subprocess.TimeoutExpired as error:
            raise GuardError(f"kubectl {' '.join(args)} did not answer within {limit:g} s") from error
        if check and result.returncode != 0:
            raise GuardError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
        return result

    def application(self, timeout: float | None = None) -> dict:
        result = self.run("get", "application", APPLICATION, "-n", ARGO_NAMESPACE, "-o", "json", timeout=timeout)
        return json.loads(result.stdout)

    def restore(self, restore_for: float) -> list[str]:
        """Raise each paused Deployment to its Git count: all three once, then the failed ones again until the time is up.

        Returns the ones not restored.
        """
        deadline = time.monotonic() + restore_for
        failed = [name for name in PAUSED if not self.restore_one(name)]
        while failed and time.monotonic() < deadline:
            time.sleep(min(RESTORE_PAUSE, max(0.0, deadline - time.monotonic())))
            say(f"trying again: {', '.join(failed)}")
            failed = [name for name in failed if not self.restore_one(name)]
        return failed

    def restore_one(self, name: str) -> bool:
        want = self.counts[name]
        try:
            live_text = self.run(
                "-n", NAMESPACE, "get", "deploy", name, "-o", "jsonpath={.spec.replicas}"
            ).stdout.strip()
            live = int(live_text) if live_text else 0
            if live < want:
                self.run("-n", NAMESPACE, "scale", "deploy", name, f"--replicas={want}")
                say(f"restored {name} to {want} (was {live})")
        except (GuardError, ValueError) as error:
            say(f"could not restore {name} to {want}: {error}")
            return False
        return True

    def restore_or_report(self, restore_for: float) -> int:
        if not self.armed:
            return 0
        failed = self.restore(restore_for)
        try:
            table = self.run("-n", NAMESPACE, "get", "deploy", *PAUSED, check=False)
            say(table.stdout.rstrip() or table.stderr.rstrip())
        except GuardError as error:
            say(f"could not print the Deployments: {error}")
        if failed:
            say(f"NOT RESTORED: {', '.join(failed)}; scale them by hand to {self.counts}")
            return 1
        return 0

    @staticmethod
    def running(app: dict) -> bool:
        state = (app.get("status") or {}).get("operationState")
        return app.get("operation") is not None or (state is not None and state.get("phase") not in TERMINAL)

    def with_our_id(self, app: dict) -> dict | None:
        """The Application's operation, requested, running or over, if it carries the id of this run."""
        state = (app.get("status") or {}).get("operationState") or {}
        operation = app.get("operation") or state.get("operation") or {}
        return operation if {"name": RUN_ID, "value": self.run_id} in (operation.get("info") or []) else None

    def ours(self, app: dict, revision: str) -> bool:
        """Whether this run submitted the Application's operation.

        Raises when it is ours and not the full sync without prune, at this commit, that was submitted.
        """
        operation = self.with_our_id(app)
        if operation is None:
            return False
        sync = operation.get("sync") or {}
        if sync.get("resources") or sync.get("prune"):
            raise GuardError(f"our operation is not a full sync without prune: {json.dumps(sync)}")
        if sync.get("revision") != revision:
            raise GuardError(f"our operation is at the commit {sync.get('revision')}, not at {revision}")
        return True

    def precheck(self) -> None:
        app = self.application()
        if self.running(app):
            raise GuardError("an operation is running on the Application; inspect it before submitting another")
        if self.with_our_id(app) is not None:
            raise GuardError(
                f"the id {self.run_id} was used before: its sync would be taken for this one. Give a new id"
            )

    def submit(self, revision: str, operator: str, deadline: float) -> None:
        """Read the Application after the scale and patch against that resourceVersion; retry on a conflict.

        Scaling the three makes them OutOfSync, so Argo CD rewrites the Application's status and its resourceVersion
        moves: a version read before the scale fails the patch's test. Only an attempt that the API server itself has
        refused is made again. After any other failure it may have arrived: then the operation with our id is ours, and
        without one nobody knows, so nothing is sent a second time. Every call and pause ends before the deadline.
        """
        last = ""
        unclear = False
        started = time.monotonic()
        enough = min(MIGRATION_SECONDS, (deadline - started) / 2)
        for attempt in range(SUBMIT_ATTEMPTS + 1):
            try:
                app = self.application(timeout=self.left(deadline))
            except (GuardError, ValueError) as error:
                raise GuardError(f"{UNKNOWN if unclear else 'the sync was not submitted'}: {error}") from error
            if self.ours(app, revision):
                return
            if unclear:
                raise GuardError(f"{UNKNOWN}: {last}")
            if self.running(app):
                raise GuardError("an operation started on the Application meanwhile; not submitting")
            if attempt == SUBMIT_ATTEMPTS:
                break
            if deadline - time.monotonic() < enough:
                raise GuardError(f"too little of the wait limit is left, and the sync was not submitted: {last}")
            value = {
                "info": [{"name": RUN_ID, "value": self.run_id}],
                "initiatedBy": {"username": operator},
                "sync": {"revision": revision, "prune": False},
            }
            options = ((app.get("spec") or {}).get("syncPolicy") or {}).get("syncOptions")
            if options:
                value["sync"]["syncOptions"] = options
            patch = [
                {"op": "test", "path": "/metadata/resourceVersion", "value": app["metadata"]["resourceVersion"]},
                {"op": "add", "path": "/status/operationState", "value": None},
                {"op": "add", "path": "/operation", "value": value},
            ]
            try:
                self.run(
                    "patch",
                    "application",
                    APPLICATION,
                    "-n",
                    ARGO_NAMESPACE,
                    "--type",
                    "json",
                    "-p",
                    json.dumps(patch),
                    timeout=self.left(deadline),
                )
                return
            except GuardError as error:
                last = str(error)
                say(f"submit attempt failed, reading the Application again: {last}")
                unclear = REFUSED not in last
                time.sleep(min(1.0, self.left(deadline)))
        raise GuardError(f"the sync was not submitted after {SUBMIT_ATTEMPTS} attempts: {last}")

    @staticmethod
    def left(deadline: float) -> float:
        return max(0.0, deadline - time.monotonic())

    def wait_for_migrations(self, revision: str, deadline: float, poll: float) -> str:
        phase = ""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return f"wait limit reached (phase {phase or 'not started'})"
            try:
                app = self.application(timeout=remaining)
            except (GuardError, ValueError) as error:
                say(f"could not read the Application, still waiting: {error}")
                time.sleep(min(poll, max(0.0, deadline - time.monotonic())))
                continue
            if not self.ours(app, revision):
                raise GuardError("the operation on the Application is no longer the one submitted here")
            state = (app.get("status") or {}).get("operationState") or {}
            phase = state.get("phase") or ""
            resources = (state.get("syncResult") or {}).get("resources") or []
            if phase in TERMINAL:
                return f"operation ended {phase}"
            # An armed sync has a ServiceAccount hook of the same name, which is done before the Job begins.
            job = {"kind": "Job", "name": MIGRATE_HOOK, "hookType": "PreSync", "hookPhase": "Succeeded"}
            if any(job.items() <= r.items() for r in resources):
                return "migrate hook done"
            time.sleep(min(poll, max(0.0, deadline - time.monotonic())))


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--revision", required=True, help="the exact 40-character main commit to sync")
    parser.add_argument("--operator", required=True, help="recorded as the operation's initiatedBy")
    parser.add_argument("--kubectl", default="kubectl", help="kubectl command, for example 'kubectl --context X'")
    parser.add_argument("--kustomize", default="kustomize")
    parser.add_argument(
        "--silence-command",
        default="",
        help="command prefix for amtool; silence add, owner, release, absolute end and exact matchers are appended. "
        "No shell expansion. Failure or a 10 s timeout warns and continues",
    )
    parser.add_argument("--overlay", default=str(ROOT / "deploy/k8s/overlays/prod"))
    parser.add_argument(
        "--max-wait",
        type=float,
        default=120.0,
        help="seconds from the scale to 0 to the restore, if the migrate hook is not done before (default %(default)g). The API needs about 40 s more to answer "
        "again; the optional silence ends after this limit plus 40 s recovery and 30 s margin",
    )
    parser.add_argument(
        "--run-id", default="", help="the id that the operation carries, a new one for each run (default: a random one)"
    )
    parser.add_argument("--poll", type=float, default=10.0)
    parser.add_argument("--call-timeout", type=float, default=20.0, help="seconds allowed for each kubectl call")
    parser.add_argument(
        "--restore-for",
        type=float,
        default=180.0,
        help="seconds in which a Deployment that could not be restored is tried again (default %(default)g)",
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("--revision must be a full 40-character commit")
    if not math.isfinite(args.max_wait) or args.max_wait <= 0:
        parser.error("--max-wait must be finite and greater than zero")

    try:
        check_checkout(Path(args.overlay), args.revision)
        render = subprocess.run(
            [args.kustomize, "build", args.overlay], capture_output=True, text=True, check=True, timeout=120
        )
        guard = Guard(shlex.split(args.kubectl), git_counts(render.stdout), args.call_timeout, args.run_id)
    except (GuardError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        say(f"refused before any change: {error}")
        return 2
    say(f"Git counts: {guard.counts}")

    # A shell starts a command in the background with SIGINT ignored, and Python then leaves it so.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, _terminate)
    status = 0
    try:
        guard.precheck()
        silence_pause(args.silence_command, args.operator, args.revision, args.max_wait)
        guard.armed = True
        deadline = time.monotonic() + args.max_wait
        guard.run("-n", NAMESPACE, "scale", "deploy", *PAUSED, "--replicas=0")
        guard.submit(args.revision, args.operator, deadline)
        say("sync submitted; waiting for the migrate hook")
        say(guard.wait_for_migrations(args.revision, deadline, args.poll))
    except GuardError as error:
        say(f"stopped: {error}")
        status = 1 if guard.armed else NOTHING_SCALED
    except KeyboardInterrupt:
        say("interrupted")
        status = 130
    except SystemExit as stop:
        say("terminated")
        status = int(stop.code or 1)
    finally:
        # No signal may cut the restore short; every kubectl call in it is time-bounded instead.
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(signum, signal.SIG_IGN)
        restore_status = guard.restore_or_report(args.restore_for)
    return status or restore_status


if __name__ == "__main__":
    sys.exit(main())
