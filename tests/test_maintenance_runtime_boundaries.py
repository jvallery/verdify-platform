"""Offline security/caller contracts; these tests never connect to a database."""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "db/migrations/276-ordinary-maintenance-runtime-boundaries.sql"
DASHBOARD_MIGRATION = ROOT / "db/migrations/282-dashboard-runtime-login.sql"
DASHBOARD_LOGIN = "verdify_dashboard_runtime_login"
DASHBOARD_VALUE = "dashboard_fixture_".ljust(64, "d")
spec = importlib.util.spec_from_file_location(
    "maintenance_bootstrap", ROOT / "scripts/bootstrap-maintenance-runtime-roles.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def watchdog():
    # Historical migration-276 caller contract; never rendered or deployed.
    docs = yaml.safe_load_all((ROOT / "tests/fixtures/retired-watchdogs/writer-watchdog.yaml").read_text())
    job = next(d for d in docs if d["kind"] == "CronJob")
    return job, job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("DB_ADMIN_USER", "verdify")
    monkeypatch.setenv("DB_ADMIN_PASSWORD", "private-owner-fixture")
    monkeypatch.setenv("DB_NAME", "verdify")
    for i, duty in enumerate(module.ACTIVE_DUTIES):
        monkeypatch.setenv(duty.upper() + "_DB_PASSWORD", ("fixture_" + str(i)).ljust(64, "z"))
    monkeypatch.delenv("DASHBOARD_DB_PASSWORD", raising=False)
    return monkeypatch


def fake_psql(monkeypatch, *, nulls=None, refused=None):
    calls = []
    state = {"verdify_" + d + "_runtime_login": True for d in module.ACTIVE_DUTIES} if nulls is None else nulls

    def run(user, password, commands, **kwargs):
        calls.append((user, commands, kwargs))
        if user == refused:
            raise module.BootstrapError("fixture authentication refused")
        if "json_object_agg" in commands[0]:
            return json.dumps(state)
        return "t"

    monkeypatch.setattr(module, "psql", run)
    return calls


def test_initial_install_is_atomic_fixed_two_and_private(configured):
    calls = fake_psql(configured)
    module.bootstrap()
    [(user, commands, kwargs)] = [c for c in calls if c[2].get("transactional")]
    assert user == "verdify"
    assert commands[1:] == ["\\password verdify_" + d + "_runtime_login" for d in module.ACTIVE_DUTIES]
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
    for duty in module.ACTIVE_DUTIES:
        value = os.environ[duty.upper() + "_DB_PASSWORD"]
        assert value not in str(commands)
        assert kwargs["password_input"].count(value) == 2
    assert not any("\\password verdify_api_" in str(c) for c in calls)


def test_matching_existing_verifiers_are_never_reinstalled(configured):
    state = {"verdify_" + d + "_runtime_login": False for d in module.ACTIVE_DUTIES}
    calls = fake_psql(configured, nulls=state)
    module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)
    assert {c[0] for c in calls if c[0] != "verdify"} == set(state)


def test_wrong_existing_credential_blocks_missing_peer_install(configured):
    configured.setenv("DASHBOARD_DB_PASSWORD", DASHBOARD_VALUE)
    state = {"verdify_matview_refresh_runtime_login": False, DASHBOARD_LOGIN: True}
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
        {"verdify_matview_refresh_runtime_login": None},
        {"verdify_matview_refresh_runtime_login": 1, "verdify_writer_watchdog_runtime_login": True},
    ],
)
def test_missing_null_or_nonboolean_metadata_never_grants_install(configured, state):
    calls = fake_psql(configured, nulls=state)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)


def maintenance_states(value=False):
    return {"verdify_" + d + "_runtime_login": value for d in module.ACTIVE_DUTIES}


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_or_empty_dashboard_value_skips_only_that_duty(configured, capsys, value):
    if value is not None:
        configured.setenv("DASHBOARD_DB_PASSWORD", value)
    calls = fake_psql(configured)
    module.bootstrap()
    assert DASHBOARD_LOGIN not in str(calls) and "verdify_dashboard_runtime" not in str(calls)
    assert calls[0][1] == ["SELECT " + module.contract_sql()]
    [(_, commands, _)] = [c for c in calls if c[2].get("transactional")]
    assert commands[1:] == ["\\password verdify_" + d + "_runtime_login" for d in module.ACTIVE_DUTIES]
    out = capsys.readouterr().out
    assert "one exact login attested" in out and "dashboard duty skipped" in out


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
    assert "two exact logins attested" in out and "skipped" not in out and DASHBOARD_VALUE not in out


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


def test_the_dashboard_contract_binds_the_body_migration_282_creates():
    sql = DASHBOARD_MIGRATION.read_text()
    (found,) = re.finditer(r"CREATE FUNCTION ([\w.]+)\(([^)]*)\)(.*?)AS (\$\w+\$)(.*?)\4;", sql, re.S)
    name, args, attrs, _, body = found.groups()
    signature, body_sha, definer = module.DASHBOARD_FUNCTION
    assert signature == name + "(" + args + ")"
    assert body_sha == hashlib.sha256(body.encode()).hexdigest()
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
        found[signature] = (hashlib.sha256(body.encode()).hexdigest(), "SECURITY DEFINER" in attrs)
    assert found == module.FUNCTIONS and len(found) == 6
    for signature, (sha, _) in found.items():
        # A retired duty's functions are no longer bound (#2073), so a migration can drop them with its roles.
        bound = not module.retired_function(signature)
        assert (signature in module.contract_sql()) is bound and (sha in module.contract_sql()) is bound, signature
    assert sorted(s for s in found if module.retired_function(s)) == [
        "verdify_writer_watchdog_runtime.fn_attest_login()",
        "verdify_writer_watchdog_runtime.fn_sweep(text,bigint)",
    ]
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


def test_only_two_callers_and_initial_hook_receive_new_custody():
    _, watch = watchdog()
    refresh = yaml.safe_load((ROOT / "deploy/k8s/components/grafana/band-curve-refresh-cronjob.yaml").read_text())
    refresh = refresh["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    for duty, container in [("writer_watchdog", watch), ("matview_refresh", refresh)]:
        env = {e["name"]: e for e in container["env"]}
        assert env["PGUSER"]["value"] == "verdify_" + duty + "_runtime_login"
        assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"] == {
            "name": "verdify-" + duty.replace("_", "-") + "-runtime-db",
            "key": "password",
        }
        command = container["command"][-1]
        assert "fn_attest_login()" in command and '[ "$attested" = t ]' in command
        assert (
            "INSERT INTO" not in command
            and "UPDATE alert_log" not in command
            and "REFRESH MATERIALIZED VIEW" not in command
        )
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
    # The retired writer watchdog login (RULINGS R2) receives no custody any more.
    assert set(refs) == {
        "DB_ADMIN_PASSWORD",
        "MATVIEW_REFRESH_DB_PASSWORD",
        "DASHBOARD_DB_PASSWORD",
    }
    # Only the dashboard login's reference is optional: without its Secret the hook still runs and skips that duty.
    assert {name for name, ref in refs.items() if "optional" in ref} == {"DASHBOARD_DB_PASSWORD"}
    assert refs["DASHBOARD_DB_PASSWORD"] == {
        "name": "verdify-dashboard-runtime-db",
        "key": "password",
        "optional": True,
    }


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


@pytest.mark.parametrize("lease", ["ok 1');SELECT pg_sleep(99);--", "ok -1", "ok ", "ok 1\n2"])
def test_malicious_or_malformed_lease_never_reaches_psql(tmp_path, lease):
    _, container = watchdog()
    script = container["command"][-1]
    state = tmp_path / "lease"
    state.write_text(lease)
    script = script.replace("/shared/lease_state", str(state))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    called = tmp_path / "psql-called"
    for name, body in [("pg_isready", "exit 0"), ("psql", "touch " + shlex.quote(str(called)))]:
        p = bin_dir / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o700)
    result = subprocess.run(
        ["/bin/sh", "-ceu", script], env={"PATH": str(bin_dir) + ":/usr/bin:/bin"}, capture_output=True, text=True
    )
    assert result.returncode != 0 and not called.exists()
    assert lease not in result.stdout + result.stderr


def test_valid_lease_uses_psql_stdin_quoting(tmp_path):
    _, container = watchdog()
    script = container["command"][-1]
    assert ":'lease_state'" in script and ":'lease_age'" in script
    assert '--set=lease_state="$LEASE_KIND"' in script
    assert "<<'SQL'" in script
    assert "${LEASE_AGE_S}" not in script.split("SELECT * FROM", 1)[1]


def test_retired_product_watchdog_objects_cannot_reenter_the_production_render():
    rendered = subprocess.run(
        ["kustomize", "build", "deploy/k8s/overlays/prod"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    objects = {(d["kind"], d["metadata"]["name"]) for d in yaml.safe_load_all(rendered) if d}
    retired = {
        (kind, name)
        for kind in ["CronJob", "ServiceAccount", "Role", "RoleBinding"]
        for name in ["verdify-db-watchdog", "verdify-writer-watchdog"]
    }
    assert not objects & retired
    assert ("StatefulSet", "verdify-db") in objects
    assert ("PersistentVolumeClaim", "db-data-verdify-db-0") in objects


def test_retired_watchdog_duty_stays_in_the_contract_without_custody(configured):
    assert module.RETIRED_DUTIES == ("writer_watchdog",) and module.ACTIVE_DUTIES == ("matview_refresh",)
    # Checked only for no verifier and no session, or absence (#2073).
    assert module._ordinary.retired_login_sql("writer_watchdog") in module.contract_sql()
    configured.setenv("WRITER_WATCHDOG_DB_PASSWORD", "retired_fixture_".ljust(64, "w"))
    calls = fake_psql(configured)
    module.bootstrap()
    assert not any(c[0] == "verdify_writer_watchdog_runtime_login" for c in calls)
    assert "\\password verdify_writer_watchdog_runtime_login" not in str(calls)


# ── #2073: the retired writer watchdog's roles can be dropped without failing this hook ─────────────────────────────

QUALIFIED = ROOT / "tests/fixtures/runtime-bootstrap-329/bootstrap-maintenance-runtime-roles.py"


def qualified_module():
    spec = importlib.util.spec_from_file_location("maintenance_bootstrap_qualified_329", QUALIFIED)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def test_the_contract_drops_only_the_retired_duty_and_keeps_every_active_predicate():
    before = qualified_module().contract_sql()
    after = module.contract_sql()
    ordinary = module._ordinary
    # The seal chain moves only by the guarded retired-login predicates of the six-role helper.
    old_chain, new_chain = qualified_module()._ordinary, ordinary
    for helper in ("native_reader_scope_sql", "physical_reader_scope_sql"):
        before = before.replace(getattr(old_chain, helper)(), getattr(new_chain, helper)())
    # Every active duty's checks and every active function binding are unchanged and present.
    for duty in module.ACTIVE_DUTIES:
        for check in module.duty_checks(duty):
            assert check in before and check in after, duty
    for signature, (sha, definer) in module.FUNCTIONS.items():
        check = module.function_check(signature, sha, definer)
        assert check in before
        assert (check in after) is (not module.retired_function(signature)), signature
    for duty in module.RETIRED_DUTIES:
        for check in module.duty_checks(duty):
            assert check in before and check not in after, duty
        assert ordinary.retired_login_sql(duty) in after


def test_a_catalog_without_the_watchdog_roles_reaches_nothing_by_their_names():
    """Acceptance (#2073): with verdify_writer_watchdog_runtime(_login) and the HA backfill roles dropped, the contract
    names them only in guards that read true for a missing role and in pg_authid / pg_stat_activity comparisons."""
    sql = module.contract_sql()
    ordinary = module._ordinary
    for duty in (*module.RETIRED_DUTIES, *ordinary.RETIRED_DUTIES):
        sql = sql.replace(ordinary.retired_login_sql(duty), "TRUE")
        login = "verdify_" + duty + "_runtime_login"
        prefix = "(CASE WHEN to_regrole('" + login + "') IS NULL THEN TRUE ELSE ("
        while prefix in sql:
            start = sql.index(prefix)
            sql = sql[:start] + "TRUE" + sql[sql.index(") END)", start) + len(") END)") :]
    for duty in (*module.RETIRED_DUTIES, *ordinary.RETIRED_DUTIES):
        assert "verdify_" + duty + "_runtime" not in sql, duty


def test_the_hook_runs_with_the_watchdog_roles_absent(configured):
    calls = fake_psql(configured)
    module.bootstrap()
    reads = [c for c in calls if "json_object_agg" in c[1][0]]
    assert reads and "writer_watchdog" not in reads[0][1][0]
