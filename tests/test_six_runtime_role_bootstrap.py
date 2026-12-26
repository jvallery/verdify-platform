"""Initial-only password lifecycle; execution never grants rotation authority."""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("six_bootstrap", ROOT / "scripts/bootstrap-six-runtime-roles.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("DB_ADMIN_USER", "verdify")
    monkeypatch.setenv("DB_ADMIN_PASSWORD", "owner-private-fixture")
    for index, duty in enumerate(module.DUTIES):
        monkeypatch.setenv(duty.upper() + "_DB_PASSWORD", ("A_" + str(index) + "-").ljust(64, "z"))
    return monkeypatch


def executor(monkeypatch, *, absent=True, denied=None):
    calls = []
    state = {"verdify_" + d + "_runtime_login": absent for d in module.DUTIES}

    def run(user, password, commands, **kwargs):
        calls.append((user, commands, kwargs))
        if "json_object_agg" in commands[0]:
            return json.dumps(state)
        if user == denied:
            raise module.BootstrapError("authentication refused")
        return "t"

    monkeypatch.setattr(module, "psql", run)
    return calls


def test_initial_only_transaction_and_exact_six_targets(configured):
    calls = executor(configured)
    module.bootstrap()
    installs = [c for c in calls if c[2].get("transactional")]
    assert len(installs) == 1
    _, commands, kwargs = installs[0]
    assert "LOCK TABLE pg_catalog.pg_authid" in commands[0]
    assert "IS DISTINCT FROM TRUE" in commands[0]
    assert "admin_option" in commands[0]
    assert commands[1:] == ["\\password verdify_" + d + "_runtime_login" for d in module.DUTIES]
    assert all(
        "api_runtime_login" not in c and "ingestor_runtime_login" not in c and "mcp_runtime_login" not in c
        for c in commands[1:]
    )
    for duty in module.DUTIES:
        secret = module.os.environ[duty.upper() + "_DB_PASSWORD"]
        assert secret not in str(commands)
        assert kwargs["password_input"].count(secret) == 2


def test_existing_verifiers_authenticate_without_reinstallation(configured):
    calls = executor(configured, absent=False)
    module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)
    assert {c[0] for c in calls if c[0] != "verdify"} == {"verdify_" + d + "_runtime_login" for d in module.DUTIES}


def test_mismatched_existing_secret_cannot_rotate(configured):
    calls = executor(configured, absent=False, denied="verdify_vision_runtime_login")
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert not any(c[2].get("transactional") for c in calls)


@pytest.mark.parametrize("bad", ["", "x" * 63, "x" * 65, "'" * 64, "\\" * 64])
def test_unsafe_password_shape_has_no_database_effect(configured, bad):
    configured.setenv("VISION_DB_PASSWORD", bad)
    calls = executor(configured)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert calls == []


def test_duplicate_credentials_have_no_database_effect(configured):
    configured.setenv("VISION_DB_PASSWORD", module.os.environ["GRAFANA_DB_PASSWORD"])
    calls = executor(configured)
    with pytest.raises(module.BootstrapError):
        module.bootstrap()
    assert calls == []


def test_real_psql_boundary_keeps_values_out_of_argv_and_errors(configured):
    for name, value in {"DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "fixture"}.items():
        configured.setenv(name, value)
    secret = "private-password-fixture"
    observed = {}

    def run(args, **kwargs):
        observed.update(args=args, kwargs=kwargs)
        return type("Result", (), {"returncode": 1, "stdout": secret})()

    configured.setattr(module.subprocess, "run", run)
    with pytest.raises(module.BootstrapError, match="database bootstrap operation refused") as error:
        module.psql("verdify", secret, ["\\password verdify_vision_runtime_login"], password_input=secret)
    assert secret not in str(observed["args"])
    assert observed["kwargs"]["env"]["PGPASSWORD"] == secret
    assert observed["kwargs"]["stderr"] == module.subprocess.DEVNULL
    assert secret not in str(error.value)


def test_long_sql_stays_out_of_argv_and_keeps_command_order(configured):
    # Linux MAX_ARG_STRLEN: a longer argv string fails exec with E2BIG before psql
    # starts, which the bootstrap reports only as fail-closed.
    max_arg_strlen = 128 * 1024
    for name, value in {"DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "fixture"}.items():
        configured.setenv(name, value)
    sealed = "SELECT '" + "x" * max_arg_strlen + "'"
    observed = {}

    def run(args, **kwargs):
        observed["args"] = list(args)
        observed["files"] = [
            Path(args[index + 1]).read_text(encoding="utf-8") for index, arg in enumerate(args) if arg == "--file"
        ]
        return type("Result", (), {"returncode": 0, "stdout": "t\n"})()

    configured.setattr(module.subprocess, "run", run)
    password_command = "\\password verdify_vision_runtime_login"
    assert module.psql("verdify", "fixture", ["SET a=1", sealed, password_command], transactional=True) == "t"
    args = observed["args"]
    assert max(len(arg.encode()) for arg in args) < max_arg_strlen
    assert observed["files"] == [sealed]
    actions = [arg for arg in args if arg in ("--command", "--file")]
    assert actions == ["--command", "--file", "--command"]
    assert args[args.index("--command") + 1] == "SET a=1"
    assert args[-2:] == ["--command", password_command]
    assert "--single-transaction" in args


def test_mixed_existing_and_missing_never_reinstalls_existing(configured):
    calls = executor(configured)
    original = module.psql

    def partial(user, password, commands, **kwargs):
        if "json_object_agg" in commands[0]:
            return json.dumps({"verdify_" + d + "_runtime_login": d != "grafana" for d in module.DUTIES})
        return original(user, password, commands, **kwargs)

    configured.setattr(module, "psql", partial)
    module.bootstrap()
    ((_, commands, kwargs),) = [c for c in calls if c[2].get("transactional")]
    assert "\\password verdify_grafana_runtime_login" not in commands
    assert module.os.environ["GRAFANA_DB_PASSWORD"] not in kwargs["password_input"]


def test_native_hook_order_and_exact_secret_custody_contract():
    import yaml

    job = yaml.safe_load(
        (ROOT / "deploy/k8s/components/runtime-role-boundary/six-workload-bootstrap-job.yaml").read_text()
    )
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PreSync"
    assert job["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "3"
    pod = job["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    container = pod["containers"][0]
    assert container["command"] == ["python3", "/scripts/bootstrap-six-runtime-roles.py"]
    assert container["image"] == "ghcr.io/verdifyconsultancy/verdify-migrate"
    refs = {
        e["name"]: e["valueFrom"]["secretKeyRef"]
        for e in container["env"]
        if e.get("valueFrom", {}).get("secretKeyRef")
    }
    for duty in module.DUTIES:
        assert refs[duty.upper() + "_DB_PASSWORD"] == {
            "name": "verdify-" + duty.replace("_", "-") + "-runtime-db",
            "key": "password",
        }
    assert set(refs) == {"DB_ADMIN_PASSWORD", *(d.upper() + "_DB_PASSWORD" for d in module.DUTIES)}


@pytest.mark.parametrize("answer", ["f", "", "NULL"])
def test_missing_or_unknown_prerequisite_cannot_reach_any_password_command(configured, answer):
    calls = []

    def refuse(user, password, commands, **kwargs):
        calls.append((commands, kwargs))
        return answer

    configured.setattr(module, "psql", refuse)
    with pytest.raises(module.BootstrapError, match="immutable migration/seal prerequisite"):
        module.bootstrap()
    assert len(calls) == 1
    assert not calls[0][1].get("transactional")
    assert not any("\\password" in c for c in calls[0][0])


def test_the_check_reads_the_state_after_the_newest_migration_and_no_other():
    files = {p.name: p for p in (ROOT / "db/migrations").glob("[0-9][0-9][0-9]-*.sql")}
    newest = max(files)
    assert module.LEDGER[-1][1] == newest, "register the newest migration in LEDGER"
    assert [row[0] for row in module.LEDGER] == sorted({row[0] for row in module.LEDGER})
    sql = module.sealed_sql()
    for seq, name, sha in module.LEDGER:
        assert name.startswith(f"{seq}-") and hashlib.sha256(files[name].read_bytes()).hexdigest() == sha, name
        assert sql.count(module.ledger_row_sql(seq, name, sha)) == 1, name
    assert {name for name in files if name >= "270"} <= {row[1] for row in module.LEDGER}
    assert re.findall(
        r"\(SELECT max\(seq\) FROM public.schema_migrations WHERE source='db/migrations'\)=(\d+)", sql
    ) == [newest[:3]]
    assert " OR " not in sql and sql.count("(") == sql.count(")")


def test_the_check_binds_each_seal_as_computed_now_and_as_its_receipt():
    sql = module.sealed_sql()
    assert set(re.findall(r"'([0-9a-f]{64})'", sql)) == {
        *module.SEALS.values(),
        *(sha for _, _, sha in module.LEDGER),
    }
    for duty in ("api", "ingestor"):
        login, seal = f"verdify_{duty}_runtime_login", module.SEALS[duty]
        assert f"fn_runtime_ordinary_boundary_digest('{login}'),'hex')='{seal}'" in sql
        assert f"r.login_name='{login}' AND r.boundary_sha256=decode('{seal}','hex')" in sql
    assert f"fn_mcp_runtime_boundary_digest(),'hex')='{module.SEALS['mcp']}'" in sql
    assert f"WHERE singleton AND r.boundary_sha256=decode('{module.SEALS['mcp']}','hex')" in sql


def test_the_check_asks_for_every_receipt_and_compares_each_with_the_digest_of_now():
    sql = module.sealed_sql()
    for condition in (
        "(SELECT count(*)=2 FROM public.runtime_ordinary_login_attestation_receipts)",
        "(SELECT count(*)=1 FROM public.mcp_runtime_boundary_receipt)",
        "NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r"
        " WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))",
        "WHERE singleton AND r.boundary_sha256=public.fn_mcp_runtime_boundary_digest())",
    ):
        assert condition in sql, condition


@pytest.mark.parametrize("absent", [True, False])
def test_a_seal_that_changes_during_the_run_fails_it(configured, absent):
    calls = executor(configured, absent=absent)
    answer = module.psql

    def changed(user, password, commands, **kwargs):
        asked = sum("schema_migrations" in c[1][0] and not c[2].get("transactional") for c in calls)
        seen = answer(user, password, commands, **kwargs)
        return "f" if asked and "schema_migrations" in commands[0] and not kwargs.get("transactional") else seen

    configured.setattr(module, "psql", changed)
    with pytest.raises(module.BootstrapError, match="seals changed"):
        module.bootstrap()


def test_the_seals_are_those_that_the_migration_runner_expects(monkeypatch):
    spec = importlib.util.spec_from_file_location("six_bootstrap_delivery", ROOT / "scripts/c0-migration-delivery.py")
    delivery = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, delivery)  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(delivery)
    newest, name, sha = module.LEDGER[-1]
    assert (name, sha) == (
        getattr(delivery, f"SUCCESSOR_{newest}"),
        getattr(delivery, f"SUCCESSOR_{newest}_SHA256"),
    )
    digests = getattr(delivery, f"SUCCESSOR_{newest}_DIGESTS")
    assert module.SEALS == {
        "api": digests["verdify_api_runtime_login"],
        "ingestor": digests["verdify_ingestor_runtime_login"],
        "mcp": getattr(delivery, f"SUCCESSOR_{newest}_MCP_DIGEST"),
    }


def test_only_the_named_logins_may_call_the_two_evidence_readers():
    rule = r"has_function_privilege\('verdify_(\w+)_runtime_login',to_regprocedure\('public\.(\w+)\([^']*'\),'EXECUTE'\) IS NOT DISTINCT FROM (\w+)"
    rules = re.findall(rule, module.sealed_sql())
    logins = {"api", "mcp", "ingestor", *module.DUTIES}
    allowed = {
        "fn_fixed_panel_native_route_measurement": {"mcp", "grafana"},
        "fn_physical_crop_band_evidence": {"mcp"},
        "fn_publish_physical_crop_band_evidence": set(),
        "fn_validate_physical_crop_band_diagnostic": set(),
        "fn_physical_crop_band_revision_immutable": set(),
    }
    assert len(rules) == len(allowed) * len(logins)
    assert set(rules) == {
        (login, function, str(login in readers).upper()) for function, readers in allowed.items() for login in logins
    }
    for login in logins:
        assert (
            f"NOT has_table_privilege('verdify_{login}_runtime_login','public.fixed_panel_native_events','SELECT')"
            in module.sealed_sql()
        )


def test_the_role_contract_names_every_duty_and_fails_closed_without_a_value():
    sql = module.admin_role_contract_sql()
    names = ",".join(f"'verdify_{duty}_runtime_login'" for duty in module.DUTIES)
    assert sql.startswith(f"(SELECT count(*)={len(module.DUTIES)} AND bool_and(COALESCE((")
    assert sql.endswith(f"),FALSE)) FROM pg_roles r WHERE r.rolname IN ({names}))")
    assert re.findall(r"\(r\.rolname='verdify_(\w+)_runtime_login'", sql) == list(module.DUTIES)
    for duty in module.DUTIES:
        assert f"'search_path=verdify_{duty}_runtime, pg_catalog, public, pg_temp'=ANY(r.rolconfig)" in sql


def test_the_hook_names_no_dropped_duty_so_it_passes_before_and_after_its_roles_go(configured):
    configured.setenv("HA_BACKFILL_DB_PASSWORD", "dropped_fixture_".ljust(64, "h"))
    configured.setenv("PLANNER_DB_PASSWORD", "dropped_fixture_".ljust(64, "p"))
    calls = executor(configured)
    module.bootstrap()
    assert "admin_option" in str(calls)
    assert "ha_backfill" not in str(calls) and "verdify_planner_runtime" not in str(calls)
