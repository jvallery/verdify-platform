"""The migrate hook's first-command arming (#1830) names one reviewed statement, a version and a mounted backup pair.

db/apply-migrations.sh refuses a first-command migration unless the hook's environment arms it for exactly its target
and scripts/first-command-guard.py verifies the named pair on a mounted backup volume. This checks the arming itself
is coherent, so a typo fails here and not in a PreSync hook.
"""

import importlib.util
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "deploy/k8s/overlays/prod/migration-ledger.patch.yaml"
spec = importlib.util.spec_from_file_location("hook_arming_guard", ROOT / "scripts/first-command-guard.py")
guard = importlib.util.module_from_spec(spec)
sys.modules["hook_arming_guard"] = guard
spec.loader.exec_module(guard)

POD = yaml.safe_load(PATCH.read_text())["spec"]["template"]["spec"]
CONTAINER = next(c for c in POD["containers"] if c["name"] == "migrate")
ENV = {e["name"]: e["value"] for e in CONTAINER["env"] if "value" in e}


def first_command_targets():
    found = {}
    for path in sorted((ROOT / "db/migrations").glob("*.sql")):
        declared = guard.first_command(path.read_text())
        if declared is not None:
            found[path.name] = declared
    return found


def test_arming_names_a_reviewed_statement_a_version_and_a_backup_pair():
    armed = ENV.get("VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE")
    if armed is None:
        assert not any(name.startswith("VERDIFY_MIGRATE_") and "BACKUP" in name for name in ENV)
        return
    statement = f"ALTER EXTENSION timescaledb UPDATE TO '{armed}'"
    target, expected_from = guard.require_arming(statement, armed, ENV.get("VERDIFY_MIGRATE_EXTENSION_FROM"))
    assert (target, expected_from) == ("2.29.2", "2.25.2")
    guard.stem_time(ENV["VERDIFY_MIGRATE_VERIFIED_BACKUP"])
    assert guard.SHA256.fullmatch(ENV["VERDIFY_MIGRATE_VERIFIED_BACKUP_SHA256"])
    targets = set(first_command_targets().values())
    assert targets <= {(statement, armed)}, "the hook is armed for a different first-command statement"


def test_the_backup_volume_is_mounted_read_only_where_the_runner_reads_it():
    if "VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE" not in ENV:
        return
    mount = next(m for m in CONTAINER["volumeMounts"] if m["mountPath"] == ENV["VERDIFY_MIGRATE_BACKUP_DIR"])
    assert mount["readOnly"] is True
    volume = next(v for v in POD["volumes"] if v["name"] == mount["name"])
    assert volume["persistentVolumeClaim"] == {"claimName": "verdify-db-dumps", "readOnly": True}
