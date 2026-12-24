#!/usr/bin/env python3
"""Run a full production sync with the API, MCP and the operator API paused, and always restore them (#2038).

The exclusive-lock procedure in docs/runbooks/laptop-operator.md scales verdify-api, verdify-mcp and
verdify-operator-api to 0 so that the migrate hook meets no login attestation. Before #2038 the sync's later waves
were what brought them back, so a sync that stopped at an early wave left them at 0. This script:

1. reads each Deployment's replica count from the production render (the counts in Git);
2. refuses unless no operation is running on the Application;
3. scales the three to 0 and submits the full sync at the exact revision (the atomic patch of section 2);
4. waits until the migrate hook has succeeded or the operation ends, at most --max-wait seconds. An ordinary sync
   runs the hooks after it with the three up, so the pause does not wait for them;
5. restores each of the three to its Git count, whatever the outcome.

It refuses before any change unless the checkout is at --revision with no change under deploy/k8s, so the counts
are the release's. Every kubectl call has a request timeout and a process timeout; a call that does not answer in
the restore counts as a miss for that Deployment, and the restore goes on to the next.

Step 5 also runs on any exit after step 3 begins: an error, Ctrl-C (SIGINT), SIGTERM, a closed terminal (SIGHUP) or
the wait limit. A restore never stops at one failing Deployment: it tries all three and exits non-zero naming each one
it could not restore.

Usage, from a checkout at the release commit:
    .venv/bin/python scripts/prod-sync-paused.py --revision <exact-main-sha> --operator <name>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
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


SUBMIT_ATTEMPTS = 5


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
    def __init__(self, kubectl: list[str], counts: dict[str, int], call_timeout: float = 20.0) -> None:
        self.kubectl = kubectl
        self.counts = counts
        self.call_timeout = call_timeout
        self.armed = False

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

    def restore(self) -> list[str]:
        """Raise each paused Deployment to its Git count; try all three; return the ones not restored."""
        failed: list[str] = []
        for name in PAUSED:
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
                failed.append(name)
        return failed

    def restore_or_report(self) -> int:
        if not self.armed:
            return 0
        failed = self.restore()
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

    @staticmethod
    def ours(app: dict, revision: str, operator: str) -> bool:
        operation = (
            app.get("operation") or ((app.get("status") or {}).get("operationState") or {}).get("operation") or {}
        )
        return (operation.get("sync") or {}).get("revision") == revision and (operation.get("initiatedBy") or {}).get(
            "username"
        ) == operator

    def precheck(self) -> None:
        if self.running(self.application()):
            raise GuardError("an operation is running on the Application; inspect it before submitting another")

    def submit(self, revision: str, operator: str) -> None:
        """Read the Application after the scale and patch against that resourceVersion; retry on a conflict.

        Scaling the three makes them OutOfSync, so Argo CD rewrites the Application's status and its resourceVersion
        moves: a version read before the scale fails the patch's test.
        """
        last = ""
        for _ in range(SUBMIT_ATTEMPTS):
            app = self.application()
            if self.running(app):
                if self.ours(app, revision, operator):
                    return  # an earlier attempt reached the API server although its kubectl call failed
                raise GuardError("an operation started on the Application meanwhile; not submitting")
            patch = [
                {"op": "test", "path": "/metadata/resourceVersion", "value": app["metadata"]["resourceVersion"]},
                {"op": "add", "path": "/status/operationState", "value": None},
                {
                    "op": "add",
                    "path": "/operation",
                    "value": {"initiatedBy": {"username": operator}, "sync": {"revision": revision, "prune": False}},
                },
            ]
            try:
                self.run(
                    "patch", "application", APPLICATION, "-n", ARGO_NAMESPACE, "--type", "json", "-p", json.dumps(patch)
                )
                return
            except GuardError as error:
                last = str(error)
                say(f"submit attempt failed, reading the Application again: {last}")
                time.sleep(1)
        raise GuardError(f"the sync was not submitted after {SUBMIT_ATTEMPTS} attempts: {last}")

    def wait_for_migrations(self, max_wait: float, poll: float) -> str:
        deadline = time.monotonic() + max_wait
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return f"wait limit of {max_wait:g} s reached"
            try:
                app = self.application(timeout=remaining)
            except (GuardError, ValueError) as error:
                say(f"could not read the Application, still waiting: {error}")
                time.sleep(min(poll, max(0.0, deadline - time.monotonic())))
                continue
            state = (app.get("status") or {}).get("operationState") or {}
            phase = state.get("phase") or ""
            resources = (state.get("syncResult") or {}).get("resources") or []
            if phase in TERMINAL:
                return f"operation ended {phase}"
            if any(r.get("name") == MIGRATE_HOOK and r.get("hookPhase") == "Succeeded" for r in resources):
                return "migrate hook done"
            if time.monotonic() >= deadline:
                return f"wait limit of {max_wait:g} s reached (phase {phase or 'not started'})"
            time.sleep(min(poll, max(0.0, deadline - time.monotonic())))


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--revision", required=True, help="the exact 40-character main commit to sync")
    parser.add_argument("--operator", required=True, help="recorded as the operation's initiatedBy")
    parser.add_argument("--kubectl", default="kubectl", help="kubectl command, for example 'kubectl --context X'")
    parser.add_argument("--kustomize", default="kustomize")
    parser.add_argument("--overlay", default=str(ROOT / "deploy/k8s/overlays/prod"))
    parser.add_argument(
        "--max-wait",
        type=float,
        default=120.0,
        help="seconds to wait for the migrate hook (default %(default)g). The API needs about 40 s more to answer "
        "again, and the alert for a dead route rings after 3 minutes",
    )
    parser.add_argument("--poll", type=float, default=10.0)
    parser.add_argument("--call-timeout", type=float, default=20.0, help="seconds allowed for each kubectl call")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("--revision must be a full 40-character commit")

    try:
        check_checkout(Path(args.overlay), args.revision)
        render = subprocess.run(
            [args.kustomize, "build", args.overlay], capture_output=True, text=True, check=True, timeout=120
        )
        guard = Guard(shlex.split(args.kubectl), git_counts(render.stdout), args.call_timeout)
    except (GuardError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        say(f"refused before any change: {error}")
        return 2
    say(f"Git counts: {guard.counts}")

    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, _terminate)
    status = 0
    try:
        guard.precheck()
        guard.armed = True
        guard.run("-n", NAMESPACE, "scale", "deploy", *PAUSED, "--replicas=0")
        guard.submit(args.revision, args.operator)
        say("sync submitted; waiting for the migrate hook")
        say(guard.wait_for_migrations(args.max_wait, args.poll))
    except GuardError as error:
        say(f"stopped: {error}")
        status = 1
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
        restore_status = guard.restore_or_report()
    return status or restore_status


if __name__ == "__main__":
    sys.exit(main())
