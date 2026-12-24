"""Offline security/caller contracts; these tests never connect to a database."""

import hashlib
import importlib.util
import json
import os
import re
import shlex
from pathlib import Path

import pytest
import yaml
from conftest import rendered_objects

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "db/migrations/276-ordinary-maintenance-runtime-boundaries.sql"
DASHBOARD_MIGRATION = ROOT / "db/migrations/282-dashboard-runtime-login.sql"
DASHBOARD_LOGIN = "verdify_dashboard_runtime_login"
EXPORTER_LOGIN = "verdify_db_exporter_runtime_login"
DASHBOARD_VALUE = "dashboard_fixture_".ljust(64, "d")
spec = importlib.util.spec_from_file_location(
    "maintenance_bootstrap", ROOT / "scripts/bootstrap-maintenance-runtime-roles.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
# Only the dashboard login's password may be missing.
REQUIRED = (*module.DUTIES, module.EXPORTER_DUTY, *module.BACKUP_DUTIES)

GONE_IN_346 = ("control_assignments", "effective_policy_vectors", "policy_delivery_outbox", "policy_exposures")


def without_the_tables_346_drops(body, tables):
    for gone in tables:
        body, found = re.subn(
            r" AND NOT has_\w+_privilege\(current_user,'public\." + gone + r"','[A-Z,]+'\)\n", "", body
        )
        assert found == 2, gone
    return body


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("DB_ADMIN_USER", "verdify")
    monkeypatch.setenv("DB_ADMIN_PASSWORD", "private-owner-fixture")
    monkeypatch.setenv("DB_NAME", "verdify")
    for i, duty in enumerate(REQUIRED):
        monkeypatch.setenv(duty.upper() + "_DB_PASSWORD", ("fixture_" + str(i)).ljust(64, "z"))
    monkeypatch.delenv("DASHBOARD_DB_PASSWORD", raising=False)
    return monkeypatch


def fake_psql(monkeypatch, *, nulls=None, refused=None):
    calls = []
    state = {"verdify_" + d + "_runtime_login": True for d in REQUIRED} if nulls is None else nulls

    def run(user, password, commands, **kwargs):
        calls.append((user, commands, kwargs))
        if user == refused:
            raise module.BootstrapError("fixture authentication refused")
        if "json_object_agg" in commands[0]:
            return json.dumps(state)
        return "t"

    monkeypatch.setattr(module, "psql", run)
    return calls


def test_initial_install_is_atomic_fixed_and_private(configured):
    calls = fake_psql(configured)
    module.bootstrap()
    [(user, commands, kwargs)] = [c for c in calls if c[2].get("transactional")]
    assert user == "verdify"
    assert commands[1:] == ["\\password verdify_" + d + "_runtime_login" for d in REQUIRED]
    assert "LOCK TABLE pg_catalog.pg_authid" in commands[0]
    assert "IS DISTINCT FROM TRUE" in commands[0]
    for protection in [
        "pg_stat_statements.track_utility=off",
        "pgaudit.log",
        "log_min_error_statement='panic'",
        "log_parameter_max_length_on_error=0",
        "password_encryption='scram-sha-256'",
    ]:
        assert protection in commands[0]
    for duty in REQUIRED:
        value = os.environ[duty.upper() + "_DB_PASSWORD"]
        assert value not in str(commands)
        assert kwargs["password_input"].count(value) == 2
    assert not any("\\password verdify_api_" in str(c) for c in calls)


def test_matching_existing_verifiers_are_never_reinstalled(configured):
    state = {"verdify_" + d + "_runtime_login": False for d in REQUIRED}
    calls = fake_psql(configured, nulls=state)
    module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)
    assert {c[0] for c in calls if c[0] != "verdify"} == set(state)


def test_wrong_existing_credential_blocks_missing_peer_install(configured):
    state = {**maintenance_states(True), "verdify_matview_refresh_runtime_login": False}
    calls = fake_psql(configured, nulls=state, refused="verdify_matview_refresh_runtime_login")
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)


def test_duplicate_credentials_have_no_database_effect(configured):
    configured.setenv("DASHBOARD_DB_PASSWORD", os.environ["MATVIEW_REFRESH_DB_PASSWORD"])
    calls = fake_psql(configured)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not calls


def test_ambiguous_install_transport_stops_without_replay(configured, capsys):
    calls = fake_psql(configured)
    original = module.psql
    installs = []

    def fail(user, password, commands, **kwargs):
        if kwargs.get("transactional"):
            installs.append(commands)
            raise module.BootstrapError("fixture transport stopped")
        return original(user, password, commands, **kwargs)

    configured.setattr(module, "psql", fail)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert len(installs) == 1
    assert all(c[0] == "verdify" for c in calls)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("answer", ["f", "", "NULL"])
def test_unknown_contract_cannot_reach_password_or_auth(configured, answer):
    calls = []
    configured.setattr(module, "psql", lambda *args, **kwargs: calls.append((args, kwargs)) or answer)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert len(calls) == 1 and not calls[0][1]
    assert "\\password" not in str(calls)


@pytest.mark.parametrize("bad", ["", "x" * 63, "x" * 65, "'" * 64, "\\" * 64])
def test_bad_custody_has_no_database_effect(configured, bad):
    configured.setenv("MATVIEW_REFRESH_DB_PASSWORD", bad)
    calls = fake_psql(configured)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not calls


@pytest.mark.parametrize(
    "state",
    [
        {},
        {"verdify_matview_refresh_runtime_login": True},
        {**{"verdify_" + d + "_runtime_login": True for d in REQUIRED}, EXPORTER_LOGIN: None},
        {**{"verdify_" + d + "_runtime_login": True for d in REQUIRED}, EXPORTER_LOGIN: 1},
    ],
)
def test_missing_null_or_nonboolean_metadata_never_grants_install(configured, state):
    calls = fake_psql(configured, nulls=state)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)


def maintenance_states(value=False):
    return {"verdify_" + d + "_runtime_login": value for d in REQUIRED}


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_or_empty_dashboard_value_skips_only_that_duty(configured, capsys, value):
    if value is not None:
        configured.setenv("DASHBOARD_DB_PASSWORD", value)
    calls = fake_psql(configured)
    module.bootstrap()
    assert DASHBOARD_LOGIN not in str(calls) and "verdify_dashboard_runtime" not in str(calls)
    assert calls[0][1] == ["SELECT " + module.contract_sql()]
    [(_, commands, _)] = [c for c in calls if c[2].get("transactional")]
    assert commands[1:] == ["\\password verdify_" + d + "_runtime_login" for d in REQUIRED]
    out = capsys.readouterr().out
    assert "4 exact logins attested" in out and "dashboard duty skipped" in out


def test_a_dashboard_value_is_set_only_while_null_then_attested_as_the_login(configured, capsys):
    configured.setenv("DASHBOARD_DB_PASSWORD", DASHBOARD_VALUE)
    calls = fake_psql(configured, nulls={**maintenance_states(), DASHBOARD_LOGIN: True})
    module.bootstrap()
    [(user, commands, kwargs)] = [c for c in calls if c[2].get("transactional")]
    assert user == "verdify" and commands[1:] == ["\\password " + DASHBOARD_LOGIN]
    assert kwargs["password_input"] == (DASHBOARD_VALUE + "\n") * 2
    # The guard binds 282's attestation body and every login's NULL state under the catalog lock.
    assert module.DASHBOARD_FUNCTION[1] in commands[0]
    assert "rolname='" + DASHBOARD_LOGIN + "') IS NOT DISTINCT FROM TRUE" in commands[0]
    install = next(i for i, c in enumerate(calls) if c[2].get("transactional"))
    attested = [i for i, c in enumerate(calls) if c[0] == DASHBOARD_LOGIN]
    assert len(attested) == 1 and attested[0] > install
    assert calls[attested[0]][1] == ["SELECT verdify_dashboard_runtime.fn_attest_login()"]
    assert DASHBOARD_VALUE not in str([c[1] for c in calls])
    out = capsys.readouterr().out
    assert "5 exact logins attested" in out and "skipped" not in out and DASHBOARD_VALUE not in out


def test_a_dashboard_value_with_a_set_password_is_attested_and_never_reinstalled(configured):
    configured.setenv("DASHBOARD_DB_PASSWORD", DASHBOARD_VALUE)
    calls = fake_psql(configured, nulls={**maintenance_states(), DASHBOARD_LOGIN: False})
    module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)
    assert sum(c[0] == DASHBOARD_LOGIN for c in calls) == 2  # before the install decision and at the end


def test_a_dashboard_value_that_mismatches_refuses_and_installs_nothing(configured):
    configured.setenv("DASHBOARD_DB_PASSWORD", DASHBOARD_VALUE)
    state = {**maintenance_states(True), DASHBOARD_LOGIN: False}
    calls = fake_psql(configured, nulls=state, refused=DASHBOARD_LOGIN)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)


@pytest.mark.parametrize(
    "bad", ["x" * 63, "x" * 65, "'" * 64, "\\" * 64, " " * 64, "x" * 64 + "\n", "x" * 63 + "!", " "]
)
def test_a_dashboard_value_of_any_other_shape_fails_closed_with_no_database_effect(configured, bad):
    configured.setenv("DASHBOARD_DB_PASSWORD", bad)
    calls = fake_psql(configured)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not calls


@pytest.mark.parametrize("twin", ["MATVIEW_REFRESH_DB_PASSWORD", "DB_ADMIN_PASSWORD"])
def test_a_dashboard_value_equal_to_another_credential_has_no_database_effect(configured, twin):
    value = os.environ["MATVIEW_REFRESH_DB_PASSWORD"]
    configured.setenv("DB_ADMIN_PASSWORD", value if twin == "DB_ADMIN_PASSWORD" else "private-owner-fixture")
    configured.setenv("MATVIEW_REFRESH_DB_PASSWORD", "other_".ljust(64, "m") if twin == "DB_ADMIN_PASSWORD" else value)
    configured.setenv("DASHBOARD_DB_PASSWORD", value)
    calls = fake_psql(configured)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not calls


def test_a_dashboard_value_needs_the_login_in_the_role_state(configured):
    configured.setenv("DASHBOARD_DB_PASSWORD", DASHBOARD_VALUE)
    calls = fake_psql(configured, nulls=maintenance_states(True))
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)


def test_a_dashboard_value_needs_the_contract_with_its_attestation_body(configured):
    configured.setenv("DASHBOARD_DB_PASSWORD", DASHBOARD_VALUE)
    calls = []

    def refuse_the_dashboard_contract(user, password, commands, **kwargs):
        calls.append(commands)
        return "f" if module.dashboard_contract_sql() in commands[0] else "t"

    configured.setattr(module, "psql", refuse_the_dashboard_contract)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert len(calls) == 1 and module.contract_sql() in calls[0][0]


def test_the_dashboard_contract_binds_the_body_of_282_as_346_leaves_it():
    sql = DASHBOARD_MIGRATION.read_text()
    (found,) = re.finditer(r"CREATE FUNCTION ([\w.]+)\(([^)]*)\)(.*?)AS (\$\w+\$)(.*?)\4;", sql, re.S)
    name, args, attrs, _, body = found.groups()
    signature, body_sha, definer = module.DASHBOARD_FUNCTION
    assert signature == name + "(" + args + ")"
    assert (
        body_sha
        == hashlib.sha256(
            without_the_tables_346_drops(body, ("control_experiments", *GONE_IN_346)).encode()
        ).hexdigest()
    )
    assert definer is ("SECURITY DEFINER" in attrs) and "SECURITY INVOKER" in attrs
    contract = module.dashboard_contract_sql()
    assert signature in contract and body_sha in contract and "rolname='" + DASHBOARD_LOGIN + "'" in contract
    assert DASHBOARD_LOGIN not in module.contract_sql()  # the two maintenance duties' contract is unchanged


def test_exact_new_profile_retains_275_body_and_bounds_function_drift():
    ordinary = module._ordinary
    profile = ordinary.sealed_sql_276()
    assert profile.replace(
        ordinary.seal_profile_sql(276, ordinary.SUCCESSOR_275), ordinary.seal_profile_sql(275, ordinary.SUCCESSOR_275)
    ).startswith("(" + ordinary.sealed_sql_275())
    assert ordinary.MAINTENANCE_MIGRATION[2] == hashlib.sha256(MIGRATION.read_bytes()).hexdigest()
    assert "max(seq)" in profile and ")=276" in profile and ")=277" not in profile
    sql = MIGRATION.read_text()
    found = {}
    for m in re.finditer(r"CREATE FUNCTION ([\w.]+)\(([^)]*)\)(.*?)AS (\$\w+\$)(.*?)\4;", sql, re.S):
        name, args, attrs, _, body = m.groups()
        signature = name + "(" + ",".join(a.strip().split()[-1] for a in args.split(",") if a.strip()) + ")"
        if signature == "verdify_matview_refresh_runtime.fn_attest_login()":
            body = without_the_tables_346_drops(body, GONE_IN_346)
        found[signature] = (hashlib.sha256(body.encode()).hexdigest(), "SECURITY DEFINER" in attrs)
    # 336 drops the writer watchdog's two functions with its roles (#2118).
    dropped = {signature for signature in found if signature.startswith("verdify_writer_watchdog_runtime.")}
    assert len(found) == 6 and len(dropped) == 2
    assert {signature: bound for signature, bound in found.items() if signature not in dropped} == module.FUNCTIONS
    for signature, (sha, _) in module.FUNCTIONS.items():
        assert signature in module.contract_sql() and sha in module.contract_sql(), signature
    assert "a.grantee NOT IN (p.proowner" in module.contract_sql()
    assert "count(*)=0 FROM pg_auth_members WHERE member=" in module.contract_sql()


def test_no_raw_or_cross_workload_grants_and_fixed_owner_objects():
    sql = MIGRATION.read_text()
    grants = re.findall(r"^\s*GRANT .*?;", sql, re.M)
    assert len(grants) == 10  # Two memberships, two schema USAGE, six EXECUTE.
    assert all(
        "PUBLIC" not in g and "verdify_ingestor_runtime" not in g and "verdify_api_runtime" not in g for g in grants
    )
    assert not any(re.search(r"GRANT (SELECT|INSERT|UPDATE|DELETE|TRUNCATE|CREATE|ALL)", g) for g in grants)
    assert "CREATE OR REPLACE" not in sql and "ALTER FUNCTION" not in sql
    assert "session_user <> 'verdify_writer_watchdog_runtime_login'" in sql
    assert sql.count("session_user <> 'verdify_matview_refresh_runtime_login'") == 3
    assert "source='writer_watchdog' AND resolved_at IS NULL" in sql
    assert "p_lease_state IS NULL" in sql and "p_lease_age_s<0" in sql
    assert "FROM public.climate" in sql and "p_climate" not in sql
    assert "EXECUTE " not in sql.replace("GRANT EXECUTE ", "")
    targets = re.findall(r"REFRESH MATERIALIZED VIEW(?: CONCURRENTLY)? public\.(\w+)", sql)
    assert sorted(targets) == sorted(["mv_band_curve", "mv_equipment_runtime_daily", "mv_daily_kpi"] * 2)
    assert "pg_temp.role643_maintenance_predecessors" in sql
    assert "276 changed an existing sealed runtime boundary" in sql


def test_only_the_refresh_and_the_initial_hook_receive_new_custody():
    refresh = yaml.safe_load((ROOT / "deploy/k8s/components/grafana/band-curve-refresh-cronjob.yaml").read_text())
    container = refresh["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e for e in container["env"]}
    assert env["PGUSER"]["value"] == "verdify_matview_refresh_runtime_login"
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"] == {
        "name": "verdify-matview-refresh-runtime-db",
        "key": "password",
    }
    command = container["command"][-1]
    assert "fn_attest_login()" in command and '[ "$attested" = t ]' in command
    assert "INSERT INTO" not in command and "REFRESH MATERIALIZED VIEW" not in command
    hook = yaml.safe_load(
        (ROOT / "deploy/k8s/components/runtime-role-boundary/maintenance-bootstrap-job.yaml").read_text()
    )
    assert hook["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "4"
    pod = hook["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["containers"][0]["command"] == ["python3", "/scripts/bootstrap-maintenance-runtime-roles.py"]
    refs = {
        e["name"]: e["valueFrom"]["secretKeyRef"]
        for e in pod["containers"][0]["env"]
        if "secretKeyRef" in e.get("valueFrom", {})
    }
    assert set(refs) == {
        "DB_ADMIN_PASSWORD",
        "MATVIEW_REFRESH_DB_PASSWORD",
        "DB_EXPORTER_DB_PASSWORD",
        "DB_DUMP_DB_PASSWORD",
        "DB_BASE_BACKUP_DB_PASSWORD",
        "DASHBOARD_DB_PASSWORD",
    }
    # Only the dashboard login's reference is optional: without its Secret the hook still runs and skips that duty.
    assert {name for name, ref in refs.items() if "optional" in ref} == {"DASHBOARD_DB_PASSWORD"}
    assert refs["DASHBOARD_DB_PASSWORD"] == {
        "name": "verdify-dashboard-runtime-db",
        "key": "password",
        "optional": True,
    }


def test_the_exporter_has_its_own_login_and_no_other_right(configured):
    calls = fake_psql(configured, nulls={**maintenance_states(), EXPORTER_LOGIN: True})
    module.bootstrap()
    [(_, commands, _)] = [c for c in calls if c[2].get("transactional")]
    assert commands[1:] == ["\\password " + EXPORTER_LOGIN]
    # It has no schema and no attestation function: it proves its own rights, which every release checks as well.
    assert [c[1] for c in calls if c[0] == EXPORTER_LOGIN] == [["SELECT " + module.exporter_sql()]]
    assert module.exporter_sql() in module.contract_sql()
    assert "count(*)=1 AND NOT bool_or(m.admin_option)" in module.exporter_sql()
    manifest = yaml.safe_load_all((ROOT / "deploy/k8s/base/db-exporter.yaml").read_text())
    [pod] = [d["spec"]["template"]["spec"] for d in manifest if d["kind"] == "Deployment"]
    [container] = pod["containers"]
    env = {e["name"]: e for e in container["env"]}
    assert env["DATA_SOURCE_USER"]["value"] == EXPORTER_LOGIN
    hook = yaml.safe_load(
        (ROOT / "deploy/k8s/components/runtime-role-boundary/maintenance-bootstrap-job.yaml").read_text()
    )
    [custody] = [
        e for e in hook["spec"]["template"]["spec"]["containers"][0]["env"] if e["name"] == "DB_EXPORTER_DB_PASSWORD"
    ]
    assert env["DATA_SOURCE_PASS"]["valueFrom"] == custody["valueFrom"]
    assert custody["valueFrom"] == {"secretKeyRef": {"name": "verdify-db-exporter-runtime-db", "key": "password"}}
    # Nothing in the exporter reads another credential, and it has no CPU limit.
    assert [name for name, e in env.items() if "valueFrom" in e] == ["DATA_SOURCE_PASS"]
    assert set(container["resources"]["limits"]) == {"memory"}


def test_the_exporter_does_not_measure_chunks():
    documents = list(yaml.safe_load_all((ROOT / "deploy/k8s/base/db-exporter.yaml").read_text()))
    [pod] = [d["spec"]["template"]["spec"] for d in documents if d["kind"] == "Deployment"]
    [container] = pod["containers"]
    assert container["args"] == ["--no-collector.stat_user_tables", "--no-collector.statio_user_tables"]
    [queries] = [d for d in documents if d["kind"] == "ConfigMap"]
    assert pod["volumes"] == [{"name": "queries", "configMap": {"name": queries["metadata"]["name"]}}]
    [mount] = container["volumeMounts"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["PG_EXPORTER_EXTEND_QUERY_PATH"] == mount["mountPath"] + "/queries.yaml"
    # The names under which the dashboards read them: the group and the column.
    [(group, query)] = yaml.safe_load(queries["data"]["queries.yaml"]).items()
    columns = {name: how["usage"] for metric in query["metrics"] for name, how in metric.items()}
    figures = {f"{group}_{name}" for name, usage in columns.items() if usage == "GAUGE"}
    assert {f"pg_stat_user_tables_{n}" for n in ("n_dead_tup", "table_size_bytes", "index_size_bytes")} <= figures
    assert {"datname", "schemaname", "relname"} == {name for name, usage in columns.items() if usage == "LABEL"}
    assert "WHERE schemaname !~ '^_timescaledb_'" in query["query"] and query["cache_seconds"] >= 300


@pytest.mark.parametrize(
    ("duty", "manifest", "user"),
    [("db_dump", "backup-cronjob.yaml", "DB_USER"), ("db_base_backup", "base-backup-cronjob.yaml", "PGUSER")],
)
def test_each_backup_job_has_its_own_login_and_never_the_owner(configured, duty, manifest, user):
    login = "verdify_" + duty + "_runtime_login"
    calls = fake_psql(configured, nulls={**maintenance_states(), login: True})
    module.bootstrap()
    [(_, commands, _)] = [c for c in calls if c[2].get("transactional")]
    assert commands[1:] == ["\\password " + login]
    assert [c[1] for c in calls if c[0] == login] == [["SELECT " + module.backup_sql(duty)]]
    assert module.backup_sql(duty) in module.contract_sql()
    documents = yaml.safe_load_all((ROOT / "deploy/k8s/components/db-backup" / manifest).read_text())
    [job] = [d for d in documents if d["kind"] == "CronJob"]
    [container] = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e for e in container["env"]}
    assert env[user] == {"name": user, "value": login}
    secret = {"name": login.removesuffix("_login").replace("_", "-") + "-db", "key": "password"}
    assert env["PGPASSWORD"]["valueFrom"] == {"secretKeyRef": secret}
    hook = yaml.safe_load(
        (ROOT / "deploy/k8s/components/runtime-role-boundary/maintenance-bootstrap-job.yaml").read_text()
    )
    custody = {e["name"]: e for e in hook["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert custody[duty.upper() + "_DB_PASSWORD"]["valueFrom"] == env["PGPASSWORD"]["valueFrom"]


def maintenance_image_scripts(dockerfile):
    copied = {}
    for line in dockerfile.splitlines():
        if line.startswith("COPY "):
            *sources, destination = shlex.split(line)[1:]
            if destination == "/scripts/":
                copied.update({"/scripts/" + Path(source).name: source for source in sources})
    return copied


def test_maintenance_hook_and_sibling_import_are_actual_migrate_copy_inputs():
    hook = yaml.safe_load(
        (ROOT / "deploy/k8s/components/runtime-role-boundary/maintenance-bootstrap-job.yaml").read_text()
    )
    container = hook["spec"]["template"]["spec"]["containers"][0]
    assert container["image"].endswith("/verdify-migrate")
    # #1397 step 5: .github/workflows/build.yml is the only image list; its builds use the
    # repository root as context.
    jobs = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())["jobs"]
    image = next(
        j["with"] for j in jobs.values() if j.get("with", {}).get("image") == "verdifyconsultancy/verdify-migrate"
    )
    assert "context" not in image
    copied = maintenance_image_scripts((ROOT / image["dockerfile"]).read_text())
    required = {
        container["command"][1]: "scripts/bootstrap-maintenance-runtime-roles.py",
        "/scripts/bootstrap-six-runtime-roles.py": "scripts/bootstrap-six-runtime-roles.py",
    }
    for destination, source in required.items():
        assert copied[destination] == source and (ROOT / source).is_file()
    assert 'with_name("bootstrap-six-runtime-roles.py")' in (ROOT / required[container["command"][1]]).read_text()


@pytest.mark.parametrize("missing", ["bootstrap-maintenance-runtime-roles.py", "bootstrap-six-runtime-roles.py"])
def test_maintenance_packaging_detects_missing_entrypoint_or_sibling(missing):
    raw = (ROOT / "db/Dockerfile.migrate").read_text()
    without_required = raw.replace("scripts/" + missing + " ", "")
    assert "/scripts/" + missing not in maintenance_image_scripts(without_required)


def test_retired_product_watchdog_objects_cannot_reenter_the_production_render():
    objects = {(d["kind"], d["metadata"]["name"]) for d in rendered_objects()}
    retired = {
        (kind, name)
        for kind in ["CronJob", "ServiceAccount", "Role", "RoleBinding"]
        for name in ["verdify-db-watchdog", "verdify-writer-watchdog"]
    }
    assert not objects & retired
    assert ("StatefulSet", "verdify-db") in objects
    assert ("PersistentVolumeClaim", "db-data-verdify-db-0") in objects


def test_the_hook_names_no_dropped_duty_so_it_passes_before_and_after_its_roles_go(configured):
    configured.setenv("WRITER_WATCHDOG_DB_PASSWORD", "dropped_fixture_".ljust(64, "w"))
    calls = fake_psql(configured)
    module.bootstrap()
    assert "fn_refresh_mv_band_curve()" in str(calls)
    assert "writer_watchdog" not in str(calls) and "ha_backfill" not in str(calls)


def test_the_contract_keeps_every_other_predicate_of_the_qualified_helper():
    spec = importlib.util.spec_from_file_location(
        "maintenance_bootstrap_qualified_329",
        ROOT / "tests/fixtures/runtime-bootstrap-329/bootstrap-maintenance-runtime-roles.py",
    )
    qualified = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qualified)
    before, after = qualified.contract_sql(), module.contract_sql()
    for check in module.duty_checks("matview_refresh"):
        assert check in before and check in after
    for signature, (sha, definer) in module.FUNCTIONS.items():
        check = module.function_check(signature, sha, definer)
        assert check in after, signature
        # 346 took the tables that it drops out of the attestation's body.
        old = qualified.FUNCTIONS[signature][0]
        assert (old != sha) == signature.endswith(".fn_attest_login()")
        assert module.function_check(signature, old, definer) in before, signature
