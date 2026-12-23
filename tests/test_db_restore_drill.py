"""#1549: the scheduled verdify-db restore drill stays isolated and its script copies match scripts/."""

import ipaddress
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "deploy/k8s/components/db-restore-drill"
COPIES = (
    "run-scheduled-restore-drill.sh",
    "verify-backup-pair.sh",
    "restore-backup-pair.sh",
    "logical-restore-audit.sql",
    "check-timescale-ownership.sql",
    "test-timescale-parent-owner.sql",
    "test-restored-timescale-parent-owner.sql",
)


@pytest.mark.parametrize("name", COPIES)
def test_src_copy_matches_canonical_script(name):
    assert (COMPONENT / "src" / name).read_bytes() == (ROOT / "scripts" / name).read_bytes(), name


@pytest.fixture(scope="module")
def rendered():
    out = subprocess.check_output(["kustomize", "build", "deploy/k8s/overlays/prod"], cwd=ROOT, text=True)
    return [x for x in yaml.safe_load_all(out) if x]


def _get(rendered, kind, name):
    (obj,) = [x for x in rendered if x["kind"] == kind and x["metadata"]["name"] == name]
    return obj


def test_drill_cronjob_is_isolated(rendered):
    cron = _get(rendered, "CronJob", "verdify-db-restore-drill")
    assert cron["metadata"]["namespace"] == "verdify-prod"
    assert cron["spec"]["suspend"] is False
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    job = cron["spec"]["jobTemplate"]["spec"]
    assert job["activeDeadlineSeconds"] <= 3600
    pod = job["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    (container,) = pod["containers"]
    # No credential of any kind: every env value is a literal.
    assert all("valueFrom" not in env for env in container["env"])
    assert "envFrom" not in container
    env = {e["name"]: e["value"] for e in container["env"]}
    assert env["PGDATABASE"] == "verdify_rehearsal"
    assert env["PGHOST"].startswith("/")
    assert int(env["DRILL_MAX_RPO_SECONDS"]) > 0 and int(env["DRILL_MAX_RTO_SECONDS"]) > 0
    # #1830: the dump's TimescaleDB version is explicit, and the image is the
    # verdify-db image (it ships the libraries for both versions).
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", env["TIMESCALE_VERSION"])
    if "TIMESCALE_UPDATE_TO" in env:
        assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", env["TIMESCALE_UPDATE_TO"])
    statefulset = _get(rendered, "StatefulSet", "verdify-db")
    assert container["image"] == statefulset["spec"]["template"]["spec"]["containers"][0]["image"]
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    assert mounts["dumps"]["readOnly"] is True
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["dumps"]["persistentVolumeClaim"] == {"claimName": "verdify-db-dumps", "readOnly": True}
    assert "emptyDir" in volumes["restore-data"]
    # The production database claim is never mounted.
    claims = {v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"] if "persistentVolumeClaim" in v}
    assert claims == {"verdify-db-dumps"}
    assert job["template"]["metadata"]["labels"]["app.kubernetes.io/component"] == "db-restore-drill"


def test_drill_pod_is_denied_all_traffic(rendered):
    policy = _get(rendered, "NetworkPolicy", "verdify-db-restore-drill-deny-all")
    assert policy["spec"]["podSelector"] == {"matchLabels": {"app.kubernetes.io/component": "db-restore-drill"}}
    assert sorted(policy["spec"]["policyTypes"]) == ["Egress", "Ingress"]
    assert "ingress" not in policy["spec"] and "egress" not in policy["spec"]
    # The DB's restore ingress allow names component db-restore, never the drill.
    allow = _get(rendered, "NetworkPolicy", "allow-db-from-restore")
    peers = [p["podSelector"]["matchLabels"] for r in allow["spec"]["ingress"] for p in r["from"]]
    assert {"app.kubernetes.io/component": "db-restore-drill"} not in peers


def _gate(rendered):
    cron = _get(rendered, "CronJob", "verdify-db-restore-drill")
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return pod, pod["initContainers"][0]


def test_drill_waits_for_its_egress_policy(rendered):
    """#1922: the first init container holds the pod until deny-all egress is in force."""
    pod, gate = _gate(rendered)
    assert gate["name"] == "policy-ready"
    # An image the namespace already pins by digest, and no privileges.
    assert "@sha256:" in gate["image"]
    assert gate["image"] == pod["containers"][0]["image"]
    assert gate["securityContext"]["allowPrivilegeEscalation"] is False
    assert gate["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert "runAsUser" not in gate["securityContext"] and pod["securityContext"]["runAsNonRoot"] is True
    assert "volumeMounts" not in gate and "envFrom" not in gate
    env = {e["name"]: e["value"] for e in gate["env"]}
    assert env == {"POLICY_READY_PORT": "53", "POLICY_READY_SECONDS": "30"}


def _run_gate(rendered, tmp_path, nameserver, port, seconds):
    _, gate = _gate(rendered)
    resolv = tmp_path / "resolv.conf"
    resolv.write_text(f"search example\nnameserver {nameserver}\n")
    env = {
        "PATH": os.environ["PATH"],
        "RESOLV_CONF": str(resolv),
        "POLICY_READY_PORT": str(port),
        "POLICY_READY_SECONDS": str(seconds),
    }
    return subprocess.run(gate["command"], env=env, capture_output=True, text=True, timeout=60)


needs_timeout = pytest.mark.skipif(
    subprocess.run(["sh", "-c", "command -v timeout"], capture_output=True).returncode != 0,
    reason="no timeout(1) on this host",
)


@needs_timeout
def test_gate_passes_when_connect_fails(rendered, tmp_path):
    import socket

    with socket.socket() as s:  # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    out = _run_gate(rendered, tmp_path, "127.0.0.1", port, 30)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "failed" in out.stdout and "egress policy in force" in out.stdout


@needs_timeout
def test_gate_fails_closed_while_connects_open(rendered, tmp_path):
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(64)
        out = _run_gate(rendered, tmp_path, "127.0.0.1", s.getsockname()[1], 2)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "not in force" in out.stdout


def test_gate_refuses_a_lan_target(rendered, tmp_path):
    lan = str(ipaddress.ip_network("192.168.0.0/16")[-2])
    out = _run_gate(rendered, tmp_path, lan, 53, 2)
    assert out.returncode == 1 and "no in-cluster IPv4 target" in out.stdout


PORTABLE_SQL = (
    "check-timescale-ownership.sql",
    "test-timescale-parent-owner.sql",
    "test-restored-timescale-parent-owner.sql",
)


@pytest.mark.parametrize("name", PORTABLE_SQL)
def test_timescale_checks_name_no_version_specific_catalog_column(name):
    """#1830: valid on 2.25.2 and 2.29.2, which dropped chunk.dropped, schema_name and table_name."""
    sql = (ROOT / "scripts" / name).read_text()
    assert not re.search(r"\bchunk\.(dropped|schema_name|table_name|compressed_chunk_id)\b", sql)
    assert not re.search(r"\b[a-z_]+\.compressed_hypertable_id\b", sql)
    assert not re.search(r"'[0-9]+\.[0-9]+\.[0-9]+'", sql), "the version is a psql variable, not a literal"


def test_restore_takes_the_timescale_version_explicitly():
    restore = (ROOT / "scripts/restore-backup-pair.sh").read_text()
    assert ': "${TIMESCALE_VERSION:?}"' in restore
    assert "CREATE EXTENSION IF NOT EXISTS timescaledb VERSION '${TIMESCALE_VERSION}'" in restore
    assert restore.count('-v timescale_version="${TIMESCALE_VERSION}"') == 2
    # The update rehearsal is the only command of its own psql session.
    assert "-c \"ALTER EXTENSION timescaledb UPDATE TO '${TIMESCALE_UPDATE_TO}'\"" in restore
