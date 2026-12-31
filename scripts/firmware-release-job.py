#!/usr/bin/env python3
"""Prepare an exact-source firmware build or reviewed-artifact verification Job.

No resource is created without --submit. A build or flash Job is made only for a
commit on main. ``flash`` also takes a signed release that the reviewed list on
main (WAY_BACK_LIST) names as a way back; a build never does. ``flash --submit``
runs scripts/firmware-deploy-preflight.sh right before it creates the Job and
creates nothing when the preflight refuses. Without --submit the preflight does
not run: that Job is for reading, or for saving the way back before a flash.

Two steps of the signed release path are not Jobs. ``inspect`` prepares the
read-only Pod behind the value-blind pre-flash checks. ``pin`` writes an accepted
version to the file alert_monitor reads in the ingestor pod, only while the
controller reports that version, and reads it back. No other supported path
writes that file. docs/runbooks/firmware-signed-artifacts.md has the procedure.
"""

import argparse
import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/jvallery/verdify-platform"
MAIN = "refs/remotes/origin/main"
# Signed releases from outside main that may be sent back. Read from main, so an unmerged entry counts for nothing.
WAY_BACK_LIST = "deploy/k8s/components/firmware-builder/way-back-releases.json"
# The flasher's second network card, in the controller's network, and the nodes that have it. For a flash only.
NETWORKS = "k8s.v1.cni.cncf.io/networks"
NETWORK_READY = "verdify.io/firmware-network-ready"
PIN_PATH = "/srv/verdify/state/expected-firmware-version"
PIN_TMP = "/srv/verdify/state/.expected-firmware-version.tmp"
# The same read alert_monitor makes before it compares the pin.
LIVE_VERSION_SQL = (
    "SELECT firmware_version FROM diagnostics WHERE ts >= now() - interval '10 minutes' "
    "AND firmware_version IS NOT NULL ORDER BY ts DESC LIMIT 1"
)


def git(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )


def refresh_main() -> str:
    """Fetch main and say which main is used. Without GitHub it is the last one this clone fetched.

    main only moves forward, so a commit on an older main is on main. Only a list entry removed since then could still
    pass, and the WITHDRAWN marker stops such a release in the Job itself.
    """
    url = git("config", "--get", "remote.origin.url").stdout.strip()
    https = re.sub(r"^(ssh://)?git@github\.com[:/]", "https://github.com/", url)
    if https.removesuffix("/").removesuffix(".git") != REPOSITORY:
        raise ValueError(
            f"main cannot be checked: remote origin is not this repository. Run: git remote set-url origin {REPOSITORY}.git"
        )
    try:
        fetched = git("fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/main:{MAIN}", timeout=30).returncode == 0
    except subprocess.TimeoutExpired:
        fetched = False
    if git("rev-parse", "--verify", "--quiet", f"{MAIN}^{{commit}}").returncode:
        raise ValueError(
            "this clone has no main and GitHub does not answer: use the saved way back (runbook, Rollback)"
        )
    return "main" if fetched else "the last main this clone fetched (GitHub does not answer)"


def listed_way_back(revision: str, manifest: str) -> bool:
    """Does the list on main name exactly this commit with exactly this signed manifest?"""
    shown = git("show", f"{MAIN}:{WAY_BACK_LIST}")
    if shown.returncode:
        raise ValueError(f"{WAY_BACK_LIST} on main cannot be read in this clone: use the saved way back")
    return any(
        entry["source_revision"] == revision and entry["manifest_sha256"] == manifest
        for entry in json.loads(shown.stdout)["releases"]
    )


def require_reviewed_source(action: str, revision: str, expected: str) -> None:
    """Refuse a build or flash of a commit outside main. Only a flash may use the way-back list."""
    checked = refresh_main()
    if git("merge-base", "--is-ancestor", revision, MAIN).returncode == 0:
        print(f"source {revision} is on {checked}", file=sys.stderr)
    elif action == "flash" and listed_way_back(revision, expected):
        print(f"source {revision} is a listed way back on {checked}", file=sys.stderr)
    else:
        way_back = f" and {WAY_BACK_LIST} there does not name it with this manifest" if action == "flash" else ""
        raise ValueError(f"{revision} is not on {checked}{way_back}")


def require_preflight(kube: list[str]) -> None:
    """Run the preflight on the production database of this cluster, whatever backend the caller's shell names.

    Its override and rollback variables pass through unchanged.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if name == "VERDIFY_DB_STATEMENT_TIMEOUT_MS"
        or not name.startswith(("VERDIFY_DB_", "VERDIFY_PSQL_", "VERDIFY_KUBECTL", "DB_", "PG"))
    }
    env.update(VERDIFY_DB_BACKEND="kube", VERDIFY_KUBECTL=" ".join(kube))
    result = subprocess.run(["bash", "scripts/firmware-deploy-preflight.sh"], cwd=ROOT, env=env)
    if result.returncode:
        raise ValueError(f"the flash preflight refused (exit {result.returncode}): no Job was created")


def without_controller_network(pod_template: dict) -> None:
    """Take the second network card and its placement off a copy of the flasher's pod that contacts no device."""
    pod_template["metadata"].get("annotations", {}).pop(NETWORKS, None)
    pod_template["spec"].get("nodeSelector", {}).pop(NETWORK_READY, None)


def make_inspect_pod(template: dict, name: str) -> dict:
    """A read-only Pod on the artifacts PVC: no Secret, no token and the deny-all-egress label."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,61}[a-z0-9]", name):
        raise ValueError("explicit DNS-compatible Pod name required")
    template_spec = copy.deepcopy(template["spec"]["jobTemplate"]["spec"]["template"])
    without_controller_network(template_spec)
    pod = template_spec["spec"]
    tool = next(c for c in pod["containers"] if c["name"] == "flash-reviewed-artifact")
    tool.update(
        name="inspect",
        command=["sleep", "280"],
        args=[],
        env=[e for e in tool["env"] if e["name"] == "HOME"],
        volumeMounts=[m for m in tool["volumeMounts"] if m["name"] in ("release-tools", "tmp")]
        + [{"name": "artifacts", "mountPath": "/artifacts", "readOnly": True}],
    )
    pod.pop("initContainers", None)
    pod.update(
        containers=[tool],
        activeDeadlineSeconds=300,
        terminationGracePeriodSeconds=1,
        volumes=[v for v in pod["volumes"] if v["name"] in ("artifacts", "release-tools", "tmp")],
    )
    labels = template_spec["metadata"]["labels"]
    labels["app.kubernetes.io/component"] = "firmware-artifact-verifier"
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": "verdify-prod", "labels": labels},
        "spec": pod,
    }


def pin_expected_version(kube: list[str], version: str, submit: bool) -> dict:
    """Write the accepted version to the pod's pin. Refuses a version the controller does not report."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", version):
        raise ValueError("invalid firmware version")
    kube_exec = kube + ["-n", "verdify-prod", "exec"]
    psql = ["psql", "-U", "verdify", "-d", "verdify", "-XAtc", LIVE_VERSION_SQL]
    database = ["statefulset/verdify-db", "-c", "postgres", "--"]
    live = subprocess.check_output(kube_exec + database + psql, text=True).strip()
    if live != version:
        raise ValueError(f"controller reports {live or 'no version'}, not {version}: pin refused")
    ingestor = ["deploy/verdify-ingestor", "-c", "ingestor", "--"]
    if submit:
        # Same directory, so the rename is atomic for the 300 s alert cycle that reads the file.
        subprocess.run(
            kube_exec + ["-i"] + ingestor + ["sh", "-c", f"cat > {PIN_TMP} && mv {PIN_TMP} {PIN_PATH}"],
            input=version + "\n",
            text=True,
            check=True,
        )
        written = subprocess.check_output(kube_exec + ingestor + ["cat", PIN_PATH], text=True).strip()
        if written != version:
            raise ValueError(f"pin reads {written or 'empty'} after the write, not {version}")
    return {
        "pin_path": PIN_PATH,
        "live_firmware_version": live,
        "expected_firmware_version": version,
        "written": submit,
    }


OTA_KEYS = ("ota_password", "ota_password_next", "ota_password_previous")
# The fields of verdify-app-secrets a build may compile in. The ingestor reads the first one outside a key rotation.
API_KEYS = ("ESP32_API_KEY", "ESP32_API_KEY_NEXT")


def select_api_key(pod: dict, api_key: str) -> None:
    """Point the builder's API input at the staged field. Refuses a template that is not the one this helper knows."""
    inputs = [e for c in pod["initContainers"] for e in c["env"] if e["name"] == "API_ENCRYPTION_KEY"]
    fields = [e for c in pod["initContainers"] for e in c["env"] if e["name"] == "API_KEY_FIELD"]
    current = {"secretKeyRef": {"name": "verdify-app-secrets", "key": API_KEYS[0]}}
    if [e.get("valueFrom") for e in inputs] != [current] or [e.get("value") for e in fields] != [API_KEYS[0]]:
        raise ValueError("builder template cannot take a staged API key: sync release tooling before making Jobs")
    inputs[0]["valueFrom"]["secretKeyRef"]["key"] = api_key
    fields[0]["value"] = api_key


def make_job(
    template: dict,
    action: str,
    revision: str,
    expected: str,
    name: str,
    ota_key: str = "ota_password",
    api_key: str = API_KEYS[0],
) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("full source revision required")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,61}[a-z0-9]", name):
        raise ValueError("explicit DNS-compatible Job name required")
    if action not in ("build", "verify", "flash"):
        raise ValueError("invalid action")
    if action != "build" and not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("reviewed manifest SHA256 required")
    if ota_key not in OTA_KEYS:
        raise ValueError("invalid OTA key")
    if api_key not in API_KEYS:
        raise ValueError("invalid API key field")
    if action != "build" and api_key != API_KEYS[0]:
        raise ValueError("only a build selects the API key field")
    spec = copy.deepcopy(template["spec"]["jobTemplate"]["spec"])
    pod = spec["template"]["spec"]
    for container in pod.get("initContainers", []) + pod["containers"]:
        for env in container.get("env", []):
            if env["name"] == "FW_REVISION":
                env["value"] = revision
            elif env["name"] == "EXPECTED_MANIFEST_SHA256":
                env["value"] = expected
            elif env["name"] == "OTA_PASSWORD":
                # #1009 rotation: build with the next password, flash with the one the device runs.
                env["valueFrom"]["secretKeyRef"]["key"] = ota_key
    if api_key != API_KEYS[0]:
        select_api_key(pod, api_key)
    if action != "build":
        uploader = next(c for c in pod["containers"] if c["name"] == "flash-reviewed-artifact")
        if {"name": "artifacts", "mountPath": "/artifacts", "readOnly": True} not in uploader["volumeMounts"]:
            raise ValueError("flasher lacks live withdrawal check mount: sync release tooling before making Jobs")
        uploader["args"] = [action]
        if action == "flash":
            checked = [e for e in uploader["env"] if e["name"] == "SOURCE_CHECKED"]
            if not checked:
                raise ValueError("flasher template lacks SOURCE_CHECKED: sync release tooling before making Jobs")
            # main() refuses an unreviewed source before this Job is printed or created.
            checked[0]["value"] = revision
        if action == "verify":
            without_controller_network(spec["template"])
            spec["template"]["metadata"]["labels"]["app.kubernetes.io/component"] = "firmware-artifact-verifier"
            uploader["env"] = [e for e in uploader["env"] if e["name"] != "OTA_PASSWORD"]
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": name,
            "namespace": "verdify-prod",
            "annotations": {
                "verdify.io/firmware-source": revision,
                "verdify.io/firmware-action": action,
                "verdify.io/reviewed-manifest-sha256": expected,
                "verdify.io/ota-secret-key": ota_key if action != "verify" else "",
            },
        },
        "spec": spec,
    }
    if api_key != API_KEYS[0]:
        job["metadata"]["annotations"]["verdify.io/api-secret-key"] = api_key
    return job


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("build", "verify", "flash", "inspect", "pin"))
    p.add_argument("--revision", default="")
    p.add_argument("--expected", default="")
    p.add_argument("--name", default="")
    p.add_argument("--firmware-version", default="", help="pin: the accepted version, from the release receipt")
    p.add_argument(
        "--ota-key",
        choices=OTA_KEYS,
        default="ota_password",
        help="build/flash: the verdify-firmware-ota key (#1009 rotation: build with ota_password_next)",
    )
    p.add_argument(
        "--api-key",
        metavar="FIELD",
        # Not argparse choices: its message would print a value that somebody typed here by mistake.
        help=f"build only: the verdify-app-secrets field to compile in, {' or '.join(API_KEYS)} (default: the first)",
    )
    p.add_argument("--submit", action="store_true")
    args = p.parse_args()
    if args.api_key is not None and args.action != "build":
        raise ValueError("--api-key is for a build only")
    if args.api_key is not None and args.api_key not in API_KEYS:
        raise ValueError(f"--api-key takes the name of a field: {' or '.join(API_KEYS)}")
    kube = ["kubectl", "--context", "vallery", "--request-timeout=15s"]
    if args.action == "pin":
        print(json.dumps(pin_expected_version(kube, args.firmware_version, args.submit)))
        return
    cronjob = "verdify-firmware-builder" if args.action == "build" else "verdify-firmware-flasher"
    template = json.loads(
        subprocess.check_output(kube + ["-n", "verdify-prod", "get", "cronjob", cronjob, "-o", "json"])
    )
    if args.action == "inspect":
        job = make_inspect_pod(template, args.name)
    else:
        job = make_job(
            template, args.action, args.revision, args.expected, args.name, args.ota_key, args.api_key or API_KEYS[0]
        )
        if args.action in ("build", "flash"):
            require_reviewed_source(args.action, args.revision, args.expected)
    if args.submit:
        if args.action == "flash":
            require_preflight(kube)
        subprocess.run(kube + ["create", "-f", "-"], input=json.dumps(job), text=True, check=True)
    else:
        if args.action == "flash":
            print("the flash preflight did not run; only --submit runs it", file=sys.stderr)
        print(json.dumps(job, indent=2))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        print(f"firmware Job refused: {exc}", file=sys.stderr)
        raise SystemExit(64) from None
