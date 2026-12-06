#!/usr/bin/env python3
"""Run a full production sync with the API, MCP and the operator API paused, and always restore them (#2038).

The exclusive-lock procedure in docs/runbooks/laptop-operator.md scales verdify-api, verdify-mcp and
verdify-operator-api to 0 so that the migrate hook meets no login attestation. Before #2038 the sync's later waves
were what brought them back, so a sync that stopped at an early wave left them at 0. This script:

1. reads each Deployment's replica count from the production render (the counts in Git);
2. refuses unless no operation is running on the Application;
3. scales the three to 0 and submits the full sync at the exact revision (the atomic patch of section 2);
4. waits until every PreSync hook is done (the first non-hook resource result appears) or the operation ends, at
   most --max-wait seconds;
5. restores each of the three to its Git count, whatever the outcome.

Step 5 also runs on any exit after step 3 begins: an error, Ctrl-C (SIGINT), SIGTERM or the wait limit. A restore
never stops at one failing Deployment: it tries all three and exits non-zero naming each one it could not restore.

Usage, from a checkout at the release commit:
    .venv/bin/python scripts/prod-sync-paused.py --revision <exact-main-sha> --operator <name>
"""

from __future__ import annotations

import argparse
import json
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
TERMINAL = {"Succeeded", "Failed", "Error"}
ROOT = Path(__file__).resolve().parents[1]


class GuardError(RuntimeError):
    pass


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


class Guard:
    def __init__(self, kubectl: list[str], counts: dict[str, int]) -> None:
        self.kubectl = kubectl
        self.counts = counts
        self.armed = False

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run([*self.kubectl, *args], capture_output=True, text=True, check=False)
        if check and result.returncode != 0:
            raise GuardError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
        return result

    def application(self) -> dict:
        return json.loads(self.run("get", "application", APPLICATION, "-n", ARGO_NAMESPACE, "-o", "json").stdout)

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
                    print(f"restored {name} to {want} (was {live})", file=sys.stderr)
            except (GuardError, ValueError) as error:
                print(f"could not restore {name} to {want}: {error}", file=sys.stderr)
                failed.append(name)
        return failed

    def restore_or_report(self) -> int:
        if not self.armed:
            return 0
        failed = self.restore()
        table = self.run("-n", NAMESPACE, "get", "deploy", *PAUSED, check=False)
        print(table.stdout.rstrip() or table.stderr.rstrip(), file=sys.stderr)
        if failed:
            print(f"NOT RESTORED: {', '.join(failed)}; scale them by hand to {self.counts}", file=sys.stderr)
            return 1
        return 0

    def precheck(self) -> str:
        app = self.application()
        state = (app.get("status") or {}).get("operationState")
        if app.get("operation") is not None or (state is not None and state.get("phase") not in TERMINAL):
            raise GuardError("an operation is running on the Application; inspect it before submitting another")
        return app["metadata"]["resourceVersion"]

    def submit(self, resource_version: str, revision: str, operator: str) -> None:
        patch = [
            {"op": "test", "path": "/metadata/resourceVersion", "value": resource_version},
            {"op": "add", "path": "/status/operationState", "value": None},
            {
                "op": "add",
                "path": "/operation",
                "value": {"initiatedBy": {"username": operator}, "sync": {"revision": revision, "prune": False}},
            },
        ]
        self.run("patch", "application", APPLICATION, "-n", ARGO_NAMESPACE, "--type", "json", "-p", json.dumps(patch))

    def wait_past_presync(self, max_wait: float, poll: float) -> str:
        deadline = time.monotonic() + max_wait
        while True:
            state = (self.application().get("status") or {}).get("operationState") or {}
            phase = state.get("phase") or ""
            resources = (state.get("syncResult") or {}).get("resources") or []
            if phase in TERMINAL:
                return f"operation ended {phase}"
            if any(not resource.get("hookType") for resource in resources):
                return "PreSync hooks done"
            if time.monotonic() >= deadline:
                return f"wait limit of {max_wait:g} s reached (phase {phase or 'not started'})"
            time.sleep(poll)


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--revision", required=True, help="the exact 40-character main commit to sync")
    parser.add_argument("--operator", required=True, help="recorded as the operation's initiatedBy")
    parser.add_argument("--kubectl", default="kubectl", help="kubectl command, for example 'kubectl --context X'")
    parser.add_argument("--kustomize", default="kustomize")
    parser.add_argument("--overlay", default=str(ROOT / "deploy/k8s/overlays/prod"))
    parser.add_argument("--max-wait", type=float, default=1800.0)
    parser.add_argument("--poll", type=float, default=10.0)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("--revision must be a full 40-character commit")

    try:
        render = subprocess.run([args.kustomize, "build", args.overlay], capture_output=True, text=True, check=True)
        guard = Guard(shlex.split(args.kubectl), git_counts(render.stdout))
    except (GuardError, subprocess.CalledProcessError) as error:
        print(f"refused before any change: {error}", file=sys.stderr)
        return 2
    print(f"Git counts: {guard.counts}", file=sys.stderr)

    signal.signal(signal.SIGTERM, _terminate)
    status = 0
    try:
        resource_version = guard.precheck()
        guard.armed = True
        guard.run("-n", NAMESPACE, "scale", "deploy", *PAUSED, "--replicas=0")
        guard.submit(resource_version, args.revision, args.operator)
        print("sync submitted; waiting for the PreSync hooks", file=sys.stderr)
        print(guard.wait_past_presync(args.max_wait, args.poll), file=sys.stderr)
    except GuardError as error:
        print(f"stopped: {error}", file=sys.stderr)
        status = 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        status = 130
    except SystemExit as stop:
        print("terminated", file=sys.stderr)
        status = int(stop.code or 1)
    finally:
        # SIGINT and SIGTERM must not cut the restore short.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        restore_status = guard.restore_or_report()
    return status or restore_status


if __name__ == "__main__":
    sys.exit(main())
