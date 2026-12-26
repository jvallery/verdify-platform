"""The conditions of the role hooks hold on production's schema, and each forbidden right breaks them.

Before a role hook (scripts/bootstrap-*-runtime-roles.py) gives a login its password, it asks the database whether the
login and what it may reach are exactly as agreed. This runs those questions, not their text: a condition that is left
out, or that no longer looks at what it names, lets a break here pass. The seals cannot match in this database, because
they also cover the chunks of production, so tests/test_six_runtime_role_bootstrap.py checks that part.
"""

import asyncio
import importlib.util
import re
from pathlib import Path

import asyncpg
import pytest
from campaign_schema import OWNER

ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"scripts/bootstrap-{name}-runtime-roles.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


six, maintenance = script("six"), script("maintenance")
ROLES, NATIVE, PHYSICAL = six.admin_role_contract_sql(), six.native_reader_scope_sql(), six.physical_reader_scope_sql()
# Without the seals, see above.
MAINTENANCE = maintenance.contract_sql().replace(six.sealed_sql(), "TRUE")
DASHBOARD = maintenance.dashboard_contract_sql()
LOGIN, DUTY = "verdify_vision_runtime_login", "verdify_vision_runtime"
NATIVE_READER = "public.fn_fixed_panel_native_route_measurement(date, text)"
PUBLISH = "public.fn_publish_physical_crop_band_evidence(jsonb, jsonb)"
BANDS = "public.physical_crop_band_revisions"
BREAKS = [
    # the login itself
    *(
        (ROLES, f"ALTER ROLE {LOGIN} {flag}")
        for flag in ("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS", "NOLOGIN", "NOINHERIT")
    ),
    (ROLES, f"ALTER ROLE {LOGIN} SET search_path = public"),
    (ROLES, f"ALTER ROLE {LOGIN} RESET search_path"),
    (ROLES, f"GRANT CREATE ON SCHEMA public TO {LOGIN}"),
    (ROLES, "DO $$ BEGIN EXECUTE format('GRANT CREATE ON DATABASE %I TO " + LOGIN + "', current_database()); END $$"),
    # its one duty
    (ROLES, f"GRANT verdify_mcp_runtime TO {LOGIN}"),
    (ROLES, f"REVOKE {DUTY} FROM {LOGIN}"),
    (ROLES, f"GRANT {DUTY} TO {LOGIN} WITH ADMIN OPTION"),
    (ROLES, f"GRANT {DUTY} TO {LOGIN} WITH INHERIT FALSE"),
    (ROLES, f"GRANT {DUTY} TO {LOGIN} WITH SET FALSE"),
    *(
        (ROLES, f"ALTER ROLE {DUTY} {flag}")
        for flag in ("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS", "LOGIN", "INHERIT")
    ),
    # the two readers of evidence, and what lies behind them
    *(
        (scope, change.format(f=function))
        for scope, function in ((NATIVE, NATIVE_READER), (PHYSICAL, PUBLISH))
        for change in (
            "ALTER FUNCTION {f} OWNER TO verdify_mcp_runtime",
            "ALTER FUNCTION {f} RESET search_path",
            "GRANT EXECUTE ON FUNCTION {f} TO PUBLIC",
            "GRANT EXECUTE ON FUNCTION {f} TO verdify_vision_runtime",
        )
    ),
    (NATIVE, f"ALTER FUNCTION {NATIVE_READER} SECURITY INVOKER"),
    (NATIVE, f"REVOKE EXECUTE ON FUNCTION {NATIVE_READER} FROM verdify_mcp_runtime"),
    (NATIVE, "GRANT SELECT ON public.fixed_panel_native_events TO verdify_api_runtime"),
    (PHYSICAL, f"ALTER FUNCTION {PUBLISH} SECURITY DEFINER"),
    *(
        (PHYSICAL, f"GRANT {right} ON {BANDS} TO {DUTY}")
        for right in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    ),
    (PHYSICAL, f"GRANT USAGE ON SEQUENCE {BANDS}_revision_id_seq TO {DUTY}"),
    (PHYSICAL, f"ALTER TABLE {BANDS} OWNER TO verdify_mcp_runtime"),
    # the logins of maintenance, of the backups and of the dashboard
    *(
        (condition, change.format(d=f"verdify_{duty}_runtime"))
        for condition, duty in ((MAINTENANCE, "matview_refresh"), (DASHBOARD, "dashboard"))
        for change in (
            "ALTER ROLE {d}_login CREATEROLE",
            "ALTER ROLE {d}_login RESET search_path",
            "GRANT CREATE ON SCHEMA {d} TO {d}",
            "GRANT verdify_mcp_runtime TO {d}",
            "GRANT {d} TO verdify_mcp_runtime",
            "ALTER SCHEMA {d} OWNER TO {d}",
            "ALTER TABLE public.climate OWNER TO {d}",
            "ALTER FUNCTION {d}.fn_attest_login() OWNER TO {d}",
            "GRANT EXECUTE ON FUNCTION {d}.fn_attest_login() TO PUBLIC",
            "ALTER FUNCTION {d}.fn_attest_login() RESET search_path",
        )
    ),
    (MAINTENANCE, "GRANT SELECT ON public.climate TO verdify_matview_refresh_runtime"),
    (MAINTENANCE, "GRANT SELECT (ts) ON public.alert_log TO verdify_matview_refresh_runtime"),
    (MAINTENANCE, "GRANT SELECT ON public.climate TO verdify_db_exporter_runtime_login"),
    (MAINTENANCE, "GRANT pg_read_all_data TO verdify_db_exporter_runtime_login"),
    *(
        (MAINTENANCE, change)
        for duty in maintenance.BACKUP_DUTIES
        for change in (
            f"ALTER ROLE verdify_{duty}_runtime_login CREATEDB",
            f"GRANT verdify_mcp_runtime TO verdify_{duty}_runtime_login",
        )
    ),
]


def test_the_agreed_state_passes_and_each_break_of_it_does_not(campaign_dsn):
    async def body():
        owner = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            for condition in (ROLES, NATIVE, PHYSICAL, MAINTENANCE, DASHBOARD):
                assert await owner.fetchval(f"SELECT {condition}") is True, condition[:80]
            passed = []
            for condition, change in BREAKS:
                transaction = owner.transaction()
                await transaction.start()
                await owner.execute(change)
                if await owner.fetchval(f"SELECT {condition}"):
                    passed.append(change)
                await transaction.rollback()
            assert not passed
        finally:
            await owner.close()

    asyncio.run(body())


@pytest.mark.parametrize("duty", six.DUTIES)
def test_each_login_attests_itself_and_not_another_duty(campaign_dsn, duty):
    async def body():
        role = f"verdify_{duty}_runtime"
        login = await asyncpg.connect(campaign_dsn, user=f"{role}_login")
        try:
            question = "SELECT {} FROM pg_roles r WHERE r.rolname = current_user"
            assert await login.fetchval(question.format(six.identity_sql(f"{role}_login", role))) is True
            assert not await login.fetchval(question.format(six.identity_sql(f"{role}_login", "verdify_mcp_runtime")))
            assert not await login.fetchval(question.format(six.identity_sql("verdify_mcp_runtime_login", role)))
            await login.execute("SET search_path = public")
            assert not await login.fetchval(question.format(six.identity_sql(f"{role}_login", role)))
        finally:
            await login.close()

    asyncio.run(body())


def test_each_login_reads_every_view_that_it_may_read(campaign_dsn):
    """A view that calls a function its reader may not call fails only when that login reads it."""
    start_up, views, check = (ROOT / "db/qualification/runtime-logins.sql").read_text().partition("DO $views$")
    check = views + check

    async def body():
        owner = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            # The seals of the first login cannot match here (see above), and the check says so.
            with pytest.raises(asyncpg.RaiseError, match="verdify_api_runtime_login fails its start-up check"):
                await owner.execute(start_up)
            await owner.execute(check)
            await owner.execute(
                """BEGIN;
                CREATE FUNCTION public.fn_closed() RETURNS int LANGUAGE sql VOLATILE AS 'SELECT 1';
                REVOKE ALL ON FUNCTION public.fn_closed() FROM PUBLIC;
                CREATE VIEW verdify_grafana_runtime.v_broken AS SELECT public.fn_closed();
                GRANT SELECT ON verdify_grafana_runtime.v_broken TO verdify_grafana_runtime"""
            )
            with pytest.raises(asyncpg.RaiseError, match="verdify_grafana_runtime_login cannot read .*v_broken"):
                await owner.execute(check)
        finally:
            await owner.close()

    asyncio.run(body())


def test_the_ingestor_starts_with_the_rights_that_its_second_login_has(campaign_dsn, monkeypatch):
    """The ingestor and the hook of this login refuse a function on neither of their lists, and the ingestor then stops."""
    for name in ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_PORT", "DB_NAME"):
        monkeypatch.setenv(name, "1")  # wanted at the import; nothing connects with them
    monkeypatch.syspath_prepend(str(ROOT / "ingestor"))
    import ingestor

    required = list(ingestor._EQUIPMENT_SOURCE_COLLECTOR_FUNCTIONS)
    tolerated = list(ingestor._EQUIPMENT_SOURCE_COLLECTOR_TOLERATED_FUNCTIONS)
    login, duty = ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN, ingestor._EQUIPMENT_SOURCE_COLLECTOR_DUTY

    async def body():
        conn = await asyncpg.connect(campaign_dsn, user=login)
        try:
            answers = []
            for lists in ((required, tolerated), (required, []), (required[:1], tolerated)):
                row = await conn.fetchrow(ingestor._EQUIPMENT_SOURCE_ROLE_ATTESTATION_SQL, duty, *lists)
                answers.append(ingestor._equipment_source_role_attestation_passes(row, login))
            assert answers == [True, False, False]
        finally:
            await conn.close()

    asyncio.run(body())
    hook = (ROOT / "deploy/k8s/components/experiment-v2-credential-bootstrap/bootstrap-job.yaml").read_text()
    listed = re.findall(rf"\('{duty}', '(public\.[^']+)', '(\w+)'\)", hook)
    assert sorted(listed) == sorted([(f, "required") for f in required] + [(f, "tolerated") for f in tolerated])
