"""The migrate hook's first-command arming (#1830) names one reviewed statement, a version and a mounted backup pair.

db/apply-migrations.sh refuses a first-command migration unless the hook's environment arms it for exactly its target
and scripts/first-command-guard.py verifies the named pair on a mounted backup volume. This checks the arming itself
is coherent, so a typo fails here and not in a PreSync hook.
"""

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "deploy/k8s/overlays/prod/migration-ledger.patch.yaml"
spec = importlib.util.spec_from_file_location("hook_arming_guard", ROOT / "scripts/first-command-guard.py")
guard = importlib.util.module_from_spec(spec)
sys.modules["hook_arming_guard"] = guard
spec.loader.exec_module(guard)

POD = yaml.safe_load(PATCH.read_text())["spec"]["template"]["spec"]
CONTAINER = next(c for c in POD["containers"] if c["name"] == "migrate")
HOOK_ENV = {e["name"]: e["value"] for e in CONTAINER["env"] if "value" in e}

# The arming 323 ran under (2026-11-30, #1830), kept as the reference for the guard's limits. The hook no longer
# carries it: an armed hook in Git would keep the update path open after the update is stamped.
ENV = {
    "VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE": "2.29.2",
    "VERDIFY_MIGRATE_EXTENSION_FROM": "2.25.2",
    "VERDIFY_MIGRATE_LOCK_TIMEOUT": "8s",
    "VERDIFY_MIGRATE_STATEMENT_TIMEOUT": "2min",
    "VERDIFY_MIGRATE_MAX_CLIENT_SESSIONS": "14",
    "VERDIFY_MIGRATE_PAUSED_LOGINS": "verdify_api_runtime_login,verdify_mcp_runtime_login",
    "VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS": "verdify-api,verdify-mcp,verdify-operator-api",
}


def first_command_targets():
    found = {}
    for path in sorted((ROOT / "db/migrations").glob("*.sql")):
        declared = guard.first_command(path.read_text())
        if declared is not None:
            found[path.name] = declared
    return found


def test_arming_names_a_reviewed_statement_a_version_and_a_backup_pair():
    armed = HOOK_ENV.get("VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE")
    if armed is None:
        assert not any(name.startswith("VERDIFY_MIGRATE_") and "BACKUP" in name for name in HOOK_ENV)
        return
    statement = f"ALTER EXTENSION timescaledb UPDATE TO '{armed}'"
    target, expected_from = guard.require_arming(statement, armed, HOOK_ENV.get("VERDIFY_MIGRATE_EXTENSION_FROM"))
    guard.stem_time(HOOK_ENV["VERDIFY_MIGRATE_VERIFIED_BACKUP"])
    assert guard.SHA256.fullmatch(HOOK_ENV["VERDIFY_MIGRATE_VERIFIED_BACKUP_SHA256"])
    targets = set(first_command_targets().values())
    assert targets <= {(statement, armed)}, "the hook is armed for a different first-command statement"


def test_the_backup_volume_is_mounted_read_only_where_the_runner_reads_it():
    if "VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE" not in HOOK_ENV:
        return
    mount = next(m for m in CONTAINER["volumeMounts"] if m["mountPath"] == HOOK_ENV["VERDIFY_MIGRATE_BACKUP_DIR"])
    assert mount["readOnly"] is True
    volume = next(v for v in POD["volumes"] if v["name"] == mount["name"])
    assert volume["persistentVolumeClaim"] == {"claimName": "verdify-db-dumps", "readOnly": True}


# Live counts read 2026-11-30 (pg_stat_activity, client backends other than the reader's own): 17 with every client
# up (4 of them the API's), 12 with verdify-api, verdify-mcp and verdify-operator-api scaled to 0 (the qualification's
# precondition read). MCP holds no session while idle, so a count alone cannot tell paused from running.
WITH_CLIENTS = {
    "verdify_api_runtime_login": 4,
    "verdify_ingestor_runtime_login": 9,
    "verdify_dashboard_runtime_login": 1,
}
PAUSED = {"verdify_ingestor_runtime_login": 9, "verdify_dashboard_runtime_login": 1}


def state(sessions, by_login, lock="8s", statement="2min"):
    return {
        "first_command_preconditions": True,
        "extversion": "2.25.2",
        "lock_timeout": lock,
        "statement_timeout": statement,
        "replicas": 0,
        "replicas_not_streaming": 0,
        "max_replica_lag_seconds": 0,
        "longest_other_transaction_seconds": 0.5,
        "lock_waits": 0,
        "other_client_sessions": sessions,
        "sessions_by_login": by_login,
    }


def check(preconditions):
    guard.check_preconditions(preconditions, expected_from="2.25.2", **guard.runner_limits(ENV))


def test_the_armed_hook_runs_under_the_qualified_timeouts():
    limits = guard.runner_limits(ENV)
    assert (limits["lock_timeout"], limits["statement_timeout"]) == ("8s", "2min")
    assert guard._duration_ms(limits["statement_timeout"]) == 120_000 and guard._duration_ms("8s") == 8_000
    with pytest.raises(guard.GuardError, match="lock_timeout is '30s'"):
        check(state(12, PAUSED, lock="30s", statement="15min"))


def test_the_guard_refuses_at_the_live_count_with_clients_up():
    with pytest.raises(guard.GuardError) as refused:
        check(state(17, WITH_CLIENTS))
    assert "17 other client sessions (limit 14)" in str(refused.value)
    assert "4 sessions of verdify_api_runtime_login, which must be paused" in str(refused.value)


@pytest.mark.parametrize("login", ["verdify_api_runtime_login", "verdify_mcp_runtime_login"])
def test_one_session_of_a_paused_client_refuses_even_under_the_count(login):
    with pytest.raises(guard.GuardError, match=f"1 sessions of {login}, which must be paused"):
        check(state(13, {**PAUSED, login: 1}))


def test_the_guard_admits_the_live_count_with_the_three_paused():
    check(state(12, PAUSED))
    with pytest.raises(guard.GuardError, match="no per-login session count"):
        check({k: v for k, v in state(12, PAUSED).items() if k != "sessions_by_login"})


# --- The first check: the three client Deployments are at 0 (read with the hook's own, namespaced service account).

PAUSED_DEPLOYMENTS = ["verdify-api", "verdify-mcp", "verdify-operator-api"]


def replicas(**up):
    return lambda name, env: {n: up.get(name, 0) for n in ("spec", "replicas", "ready", "terminating")}


def test_the_disarmed_hook_runs_without_a_token_or_the_backup_volume():
    # 323 is stamped (#1830), so the hook is back to the plain runner: no arming, no API token, no dumps mount.
    assert not any(name.startswith("VERDIFY_MIGRATE_") and name != "VERDIFY_MIGRATE_LEDGER" for name in HOOK_ENV)
    assert "serviceAccountName" not in POD and "automountServiceAccountToken" not in POD
    assert all(v["name"] != "dumps" for v in POD["volumes"])
    assert not (ROOT / "deploy/k8s/overlays/prod/migrate-pause-check.yaml").exists()


def test_the_guard_admits_only_when_all_three_are_at_zero():
    assert guard.check_deployments_paused(ENV, replicas()) == PAUSED_DEPLOYMENTS


@pytest.mark.parametrize("name", PAUSED_DEPLOYMENTS)
@pytest.mark.parametrize(
    "field,value", [("spec", 1), ("replicas", 1), ("ready", 1), ("terminating", 1), ("terminating", None)]
)
def test_the_guard_refuses_when_any_of_the_three_is_above_zero(name, field, value):
    # terminating: status.replicas leaves out pods in their grace period, which can still hold a session;
    # None: the API server did not report the count, so it is unknown.
    def read(deployment, env):
        found = {"spec": 0, "replicas": 0, "ready": 0, "terminating": 0}
        if deployment == name:
            found[field] = value
        return found

    with pytest.raises(guard.GuardError, match=f"Deployment {name} is not paused"):
        guard.check_deployments_paused(ENV, read)


def test_the_guard_refuses_when_it_cannot_read_a_deployment():
    def read(name, env):
        raise guard.GuardError(f"cannot read Deployment {name}: HTTP 403")

    with pytest.raises(guard.GuardError, match="cannot read Deployment verdify-api"):
        guard.check_deployments_paused(ENV, read)
    with pytest.raises(guard.GuardError, match="https only"):
        guard.deployment_replicas("verdify-api", {"VERDIFY_MIGRATE_KUBE_API": "http://10.43.0.1"})
