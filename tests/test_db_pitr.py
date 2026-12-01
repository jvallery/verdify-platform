"""#1548: point-in-time recovery for verdify-db stays read-only on the database volume,
isolated in its drill, and on one image with verdify-db."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def rendered():
    out = subprocess.check_output(["kustomize", "build", "deploy/k8s/overlays/prod"], cwd=ROOT, text=True)
    return [x for x in yaml.safe_load_all(out) if x]


def _get(rendered, kind, name):
    (obj,) = [x for x in rendered if x["kind"] == kind and x["metadata"]["name"] == name]
    return obj


def _db_image(rendered):
    return _get(rendered, "StatefulSet", "verdify-db")["spec"]["template"]["spec"]["containers"][0]["image"]


def _secret_refs(container):
    return {
        e["valueFrom"]["secretKeyRef"]["name"]
        for e in container.get("env", [])
        if "secretKeyRef" in e.get("valueFrom", {})
    }


def test_base_backup_reads_the_database_volume_read_only(rendered):
    cron = _get(rendered, "CronJob", "verdify-db-base-backup")
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    job = cron["spec"]["jobTemplate"]["spec"]
    assert job["ttlSecondsAfterFinished"] > 0 and job["activeDeadlineSeconds"] > 0
    pod = job["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert "fsGroup" not in pod["securityContext"]  # never chown the database volume
    (term,) = pod["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert term["labelSelector"] == {"matchLabels": {"app.kubernetes.io/component": "db"}}
    assert term["topologyKey"] == "kubernetes.io/hostname"
    (container,) = pod["containers"]
    assert container["image"] == _db_image(rendered)
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    claims = {v["name"]: v["persistentVolumeClaim"] for v in pod["volumes"] if "persistentVolumeClaim" in v}
    assert claims == {"db-data": {"claimName": "db-data-verdify-db-0", "readOnly": True}}
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    assert mounts["db-data"]["readOnly"] is True
    assert _secret_refs(container) == {"verdify-app-secrets", "verdify-db-archive-s3-writer"}
    script = container["command"][-1]
    assert "barman-cloud-backup " in script and "barman-cloud-backup-delete" in script
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["ARCHIVE_DESTINATION"].startswith("s3://verdify-db-archive/")
    assert env["ARCHIVE_RETENTION"].startswith("RECOVERY WINDOW OF ")


def test_pitr_drill_is_isolated_and_reads_with_the_reader_key(rendered):
    cron = _get(rendered, "CronJob", "verdify-db-pitr-drill")
    assert cron["spec"]["suspend"] is True  # an on-demand template
    job = cron["spec"]["jobTemplate"]["spec"]
    assert job["ttlSecondsAfterFinished"] > 0 and job["backoffLimit"] == 0
    pod = job["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    (container,) = pod["containers"]
    assert container["image"] == _db_image(rendered)
    assert _secret_refs(container) == {"verdify-db-archive-s3-reader"}
    assert "envFrom" not in container
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["PGHOST"].startswith("/")
    assert "persistentVolumeClaim" not in str(pod["volumes"])
    assert job["template"]["metadata"]["labels"]["app.kubernetes.io/component"] == "db-pitr-drill"


def test_pitr_drill_reaches_only_dns_and_the_archive(rendered):
    egress = [x for x in rendered if x["kind"] == "NetworkPolicy" and "Egress" in x["spec"].get("policyTypes", [])]

    def selects(policy):
        sel = policy["spec"]["podSelector"]
        if "matchLabels" in sel:
            return sel["matchLabels"].get("app.kubernetes.io/component") == "db-pitr-drill"
        for expr in sel.get("matchExpressions", []):
            if expr["key"] != "app.kubernetes.io/component":
                return False
            inside = "db-pitr-drill" in expr["values"]
            return inside if expr["operator"] == "In" else not inside
        return not sel

    names = sorted(p["metadata"]["name"] for p in egress if selects(p))
    assert names == ["verdify-db-archive-egress", "verdify-db-pitr-drill"]
    own = _get(rendered, "NetworkPolicy", "verdify-db-pitr-drill")
    assert "ingress" not in own["spec"]
    assert {p["port"] for rule in own["spec"]["egress"] for p in rule["ports"]} == {53}
    archive = _get(rendered, "NetworkPolicy", "verdify-db-archive-egress")
    (rule,) = archive["spec"]["egress"]
    assert [p["port"] for p in rule["ports"]] == [3900]
    assert all("ipBlock" not in peer for peer in rule["to"])


def test_drill_script_is_shipped_and_never_archives():
    script = (ROOT / "deploy/k8s/components/db-pitr-drill/src/run-pitr-drill.sh").read_text()
    assert "archive_mode=off" in script
    assert "listen_addresses=''" in script
    assert "recovery_target_time" in script
    assert "barman-cloud-wal-archive" not in script


def test_database_archives_wal_with_the_writer_key(rendered):
    sts = _get(rendered, "StatefulSet", "verdify-db")
    pod = sts["spec"]["template"]["spec"]
    assert [s["name"] for s in pod["imagePullSecrets"]] == ["zot-origin-cluster-pull"]
    (container,) = pod["containers"]
    settings = dict(a.split("=", 1) for a in container["args"] if "=" in a)
    assert settings["archive_mode"] == "on"
    assert settings["archive_timeout"] == "300"
    assert settings["archive_command"].startswith("barman-cloud-wal-archive ")
    assert "s3://verdify-db-archive/barman verdify-db %p" in settings["archive_command"]
    assert "verdify-db-archive-s3-writer" in _secret_refs(container)
    assert _get(rendered, "CronJob", "verdify-db-base-backup")["spec"]["suspend"] is False
