"""#1548: point-in-time recovery for verdify-db stays read-only on the database volume,
isolated in its drill, and on one image with verdify-db."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import rendered_objects

ROOT = Path(__file__).resolve().parents[1]
DRILL = ROOT / "deploy/k8s/components/db-pitr-drill"


@pytest.fixture(scope="module")
def rendered():
    return rendered_objects()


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
    # The number the database begins at (after a recovery not 0): from another one the backup would copy old files.
    first = (_get(rendered, "StatefulSet", "verdify-db")["spec"].get("ordinals") or {}).get("start", 0)
    assert claims == {"db-data": {"claimName": f"db-data-verdify-db-{first}", "readOnly": True}}
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    assert mounts["db-data"]["readOnly"] is True
    assert _secret_refs(container) == {"verdify-db-base-backup-runtime-db", "verdify-db-archive-s3-writer"}
    script = container["command"][-1]
    assert "barman-cloud-backup " in script and "barman-cloud-backup-delete" in script
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["ARCHIVE_DESTINATION"].startswith("s3://verdify-db-archive/")
    assert env["ARCHIVE_RETENTION"].startswith("RECOVERY WINDOW OF ")


def test_the_server_its_backup_and_the_drill_name_the_same_archive(rendered):
    (server,) = _get(rendered, "StatefulSet", "verdify-db")["spec"]["template"]["spec"]["containers"]
    (command,) = [arg for arg in server["args"] if arg.startswith("archive_command=")]
    names = {command.split()[-2]}
    for cron in ("verdify-db-base-backup", "verdify-db-pitr-drill"):
        (container,) = _get(rendered, "CronJob", cron)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
        names |= {e["value"] for e in container["env"] if e["name"] == "ARCHIVE_SERVER_NAME"}
    assert len(names) == 1, names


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
    script = (DRILL / "src/run-pitr-drill.sh").read_text()
    assert "archive_mode=off" in script
    assert "listen_addresses=''" in script
    assert "timescaledb.max_background_workers=0" in script
    assert "recovery_target_time" in script
    assert "barman-cloud-wal-archive" not in script


STAND_INS = {
    "barman-cloud-backup-list": """case "$*" in *json*) echo '{"backups_list": [
        {"backup_id": "older", "status": "DONE", "end_time_iso": "2026-12-21T03:30:00+00:00"},
        {"backup_id": "newest", "status": "DONE", "end_time_iso": "2026-12-22T03:30:00+00:00"},
        {"backup_id": "after-the-target", "status": "DONE", "end_time_iso": "2026-12-22T06:00:00+00:00"}]}' ;; esac""",
    "barman-cloud-restore": "true",
    "postgres": 'echo $$ > "$2/postmaster.pid"; exec sleep 60',
    "pg_ctl": 'kill "$(cat "$2/postmaster.pid")"',
    "psql": """case "$*" in
      *pg_is_in_recovery*) while [ ! -s "$PGDATA/postmaster.pid" ]; do sleep 0.1; done; echo f ;;
      *"to_char(pg_last_xact"*) echo 2026-12-22T05:39:56.700000+00:00 ;;
      *pg_last_xact_replay_timestamp*) echo 1797917996 ;;
      *"max(ts)"*) echo 30 ;;
      *extversion*) echo 2.29.2 ;;
      *"-U $REFUSED_LOGIN "*) echo f ;;
      *attest_ordinary_login*) echo t ;;
    esac""",
}


def _run_drill(tmp_path, refused="nobody"):
    for name, body in STAND_INS.items():
        tool = tmp_path / "bin" / name
        tool.parent.mkdir(exist_ok=True)
        tool.write_text(f'#!/bin/bash\necho "{name} $*" >> "$CALLS"\n{body}\n')
        tool.chmod(0o755)
    (tmp_path / "dateutil").mkdir()
    (tmp_path / "dateutil/parser.py").write_text("import datetime\nparse = datetime.datetime.fromisoformat\n")
    cron = yaml.safe_load((DRILL / "pitr-drill-cronjob.yaml").read_text())
    (container,) = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e["value"] for e in container["env"] if "value" in e}
    env |= {
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "PYTHONPATH": str(tmp_path),
        "CALLS": str(tmp_path / "calls"),
        "PGDATA": str(tmp_path / "restore/pgdata"),
        "PITR_TARGET_TIME": "2026-12-22T05:40:00+00:00",
        "REFUSED_LOGIN": refused,
    }
    script = (DRILL / "src/run-pitr-drill.sh").read_text()
    script = script.replace("/tmp/postgres.log", str(tmp_path / "postgres.log"))  # noqa: S108 - the pod's emptyDir
    out = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)
    receipt = json.loads(next(line for line in out.stdout.splitlines() if "drill_receipt" in line))
    return out, receipt, (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""


def test_drill_logs_in_as_each_service_and_times_each_step(tmp_path):
    out, receipt, calls = _run_drill(tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    assert receipt["result"] == "pass" and receipt["backup"] == "newest" and receipt["rpo_seconds"] == 4
    assert receipt["logins"] == "api ingestor mcp"
    assert list(receipt["step_seconds"]) == ["base_backup", "wal_replay", "checks"]
    # The two jobs that delete readings after 365 days go before the server stops.
    assert calls.index("remove_retention_policy('public.climate'") < calls.index("pg_ctl ")
    assert "remove_retention_policy('public.energy'" in calls


def test_drill_fails_when_a_service_cannot_log_in(tmp_path):
    out, receipt, _ = _run_drill(tmp_path, refused="verdify_ingestor_runtime_login")
    assert out.returncode != 0 and "the login check of ingestor failed" in out.stdout
    assert receipt["result"] == "fail" and receipt["logins"] == "api"


def test_drill_never_writes_over_a_database(tmp_path):
    kept = tmp_path / "restore/pgdata/PG_VERSION"
    kept.parent.mkdir(parents=True)
    kept.write_text("16")
    out, receipt, calls = _run_drill(tmp_path)
    assert out.returncode == 1 and "a recovery needs an empty volume" in out.stdout
    assert receipt["result"] == "fail" and calls == "" and kept.read_text() == "16"


def test_database_archives_wal_with_the_writer_key(rendered):
    sts = _get(rendered, "StatefulSet", "verdify-db")
    pod = sts["spec"]["template"]["spec"]
    assert [s["name"] for s in pod["imagePullSecrets"]] == ["zot-origin-cluster-pull"]
    (container,) = pod["containers"]
    settings = dict(a.split("=", 1) for a in container["args"] if "=" in a)
    assert settings["archive_mode"] == "on"
    assert settings["archive_timeout"] == "300"
    assert settings["archive_command"].startswith("barman-cloud-wal-archive ")
    # A recovery gives the server the next free name (scripts/db-recover.py).
    assert re.search(r"s3://verdify-db-archive/barman verdify-db(-\d+)? %p$", settings["archive_command"])
    assert "verdify-db-archive-s3-writer" in _secret_refs(container)
    assert _get(rendered, "CronJob", "verdify-db-base-backup")["spec"]["suspend"] is False
