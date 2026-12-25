"""The dashboard login on production's schema: its roles, guardrails, attestation and sessions.

The login has exactly its settings and one membership, takes at most eight connections, and attests only while every
part of its boundary holds. It keeps the sign-in sessions, and it cannot write a setpoint or make a table.
tests/test_dashboard_db_284.py has the list of what it reads and writes.
"""

import asyncio
import hashlib

import asyncpg
import pytest
from campaign_schema import OWNER
from test_dashboard_db_280 import connect, denied

DUTY = "verdify_dashboard_runtime"
LOGIN = "verdify_dashboard_runtime_login"
MCP = "verdify_mcp_runtime_login"
DENIED = asyncpg.exceptions.InsufficientPrivilegeError  # SQLSTATE 42501
ATTEST = f"SELECT {DUTY}.fn_attest_login()"
SETTINGS = {
    f"search_path={DUTY}, pg_catalog, public, pg_temp",
    "statement_timeout=10s",
    "idle_in_transaction_session_timeout=15s",
}

# Each statement breaks one property the attestation must hold.
BROKEN = (
    f"GRANT INSERT ON public.setpoint_changes TO {DUTY}",
    f"GRANT DELETE ON public.setpoint_changes TO {LOGIN}",
    f"GRANT UPDATE (value) ON public.setpoint_plan TO {DUTY}",
    f"GRANT CREATE ON SCHEMA {DUTY} TO {DUTY}",
    f"GRANT CREATE ON SCHEMA public TO {LOGIN}",
    f"GRANT verdify_mcp_runtime TO {LOGIN}",
    f"GRANT {DUTY} TO {MCP}",
    f"ALTER ROLE {DUTY} INHERIT",
    f"ALTER ROLE {LOGIN} CREATEDB",
    f"ALTER ROLE {LOGIN} CONNECTION LIMIT 20",
    f"ALTER ROLE {LOGIN} RESET statement_timeout",
    f"ALTER ROLE {LOGIN} SET idle_in_transaction_session_timeout = '1h'",
    f"ALTER ROLE {LOGIN} RESET ALL",  # no role settings left: false, not NULL
)


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    return campaign_dsn


def run(coroutine):
    return asyncio.run(coroutine)


async def attest_as_login_after(dsn: str, statement: str | None) -> bool:
    """fn_attest_login() under SET SESSION AUTHORIZATION, as the native qualification calls
    it, after one uncommitted change by the owner; the rollback undoes both."""
    owner = await connect(dsn, OWNER)
    transaction = owner.transaction()
    await transaction.start()
    try:
        if statement:
            await owner.execute(statement)
        await owner.execute(f"SET SESSION AUTHORIZATION {LOGIN}")
        return await owner.fetchval(ATTEST)
    finally:
        await transaction.rollback()
        await owner.close()


async def no_login_sessions(dsn: str) -> None:
    """Wait for earlier login backends to exit; they count against the connection limit."""
    admin = await connect(dsn)
    try:
        for _ in range(100):
            if not await admin.fetchval("SELECT count(*) FROM pg_stat_activity WHERE usename = $1", LOGIN):
                return
            await asyncio.sleep(0.1)
        pytest.fail("earlier dashboard login sessions did not end")
    finally:
        await admin.close()


def test_roles_settings_and_membership_are_exact(dsn):
    async def check():
        admin = await connect(dsn)
        try:
            roles = {
                row["rolname"]: row
                for row in await admin.fetch(
                    "SELECT r.rolname, r.rolcanlogin, r.rolinherit, r.rolsuper, r.rolcreatedb, r.rolcreaterole, "
                    "r.rolreplication, r.rolbypassrls, r.rolconnlimit, r.rolconfig "
                    "FROM pg_roles r WHERE r.rolname IN ($1, $2)",
                    DUTY,
                    LOGIN,
                )
            }
            members = await admin.fetch(
                "SELECT g.rolname AS role, m.rolname AS member, a.admin_option, a.inherit_option, a.set_option "
                "FROM pg_auth_members a JOIN pg_roles g ON g.oid = a.roleid JOIN pg_roles m ON m.oid = a.member "
                "WHERE g.rolname IN ($1, $2) OR m.rolname IN ($1, $2)",
                DUTY,
                LOGIN,
            )
        finally:
            await admin.close()
        flags = ("rolcanlogin", "rolinherit", "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication")
        assert [roles[DUTY][flag] for flag in (*flags, "rolbypassrls")] == [False] * 7
        assert [roles[LOGIN][flag] for flag in (*flags, "rolbypassrls")] == [True, True] + [False] * 5
        assert (roles[DUTY]["rolconnlimit"], roles[LOGIN]["rolconnlimit"]) == (-1, 8)
        assert roles[DUTY]["rolconfig"] is None and set(roles[LOGIN]["rolconfig"]) == SETTINGS
        assert len(roles[LOGIN]["rolconfig"]) == 3
        assert [tuple(row) for row in members] == [(DUTY, LOGIN, False, True, True)]

    run(check())


def test_the_login_session_carries_the_guardrails(dsn):
    async def check():
        conn = await connect(dsn, LOGIN)
        try:
            row = await conn.fetchrow(
                "SELECT current_user::text, session_user::text, current_setting('statement_timeout'), "
                "current_setting('idle_in_transaction_session_timeout'), current_setting('search_path')"
            )
        finally:
            await conn.close()
        assert tuple(row) == (LOGIN, LOGIN, "10s", "15s", f"{DUTY}, pg_catalog, public, pg_temp")

    run(check())


def test_the_ninth_concurrent_login_connection_is_refused(dsn):
    async def check():
        await no_login_sessions(dsn)
        held = []
        try:
            for _ in range(8):
                held.append(await connect(dsn, LOGIN))
            with pytest.raises(asyncpg.exceptions.TooManyConnectionsError):  # SQLSTATE 53300
                held.append(await connect(dsn, LOGIN))
        finally:
            for conn in held:
                await conn.close()

    run(check())


def test_the_login_attests_and_no_other_login_can_call_its_attestor(dsn):
    async def check():
        conn = await connect(dsn, LOGIN)
        try:
            assert await conn.fetchval(ATTEST) is True
        finally:
            await conn.close()
        assert await attest_as_login_after(dsn, None) is True
        assert await denied(dsn, MCP, ATTEST) == "42501"
        owner = await connect(dsn, OWNER)
        try:
            await owner.execute(f"SET ROLE {LOGIN}")  # current_user is the login, session_user is not
            assert await owner.fetchval(ATTEST) is False
        finally:
            await owner.close()

    run(check())


@pytest.mark.parametrize("statement", BROKEN)
def test_each_broken_boundary_fails_attestation(dsn, statement):
    assert run(attest_as_login_after(dsn, statement)) is False


def test_the_login_keeps_its_sessions(dsn):
    async def check():
        insert = (
            "INSERT INTO public.dashboard_session (token_sha256, username, display_name, role, expires_at) "
            "VALUES ($1, $2, $3, $4, now() + make_interval(hours => $5))"
        )
        token, other = hashlib.sha256(b"vd-66 session").digest(), hashlib.sha256(b"vd-66 other").digest()
        conn = await connect(dsn, LOGIN)
        transaction = conn.transaction()
        await transaction.start()
        try:
            await conn.execute(insert, token, "jason", "Jason", "operator", 12)
            await conn.execute(insert, other, "caretaker", None, "viewer", -1)
            row = await conn.fetchrow(
                "SELECT username, display_name, role, created_at <= now() AS stamped, expires_at > now() AS live "
                "FROM public.dashboard_session WHERE token_sha256 = $1",
                token,
            )
            assert tuple(row) == ("jason", "Jason", "operator", True, True)
            # The operator API's hourly sweep deletes only expired rows.
            assert await conn.execute("DELETE FROM public.dashboard_session WHERE expires_at <= now()") == "DELETE 1"
            assert await conn.fetchval("SELECT array_agg(username) FROM public.dashboard_session") == ["jason"]
            for statement, args, error in (
                (insert, (other, "jason", None, "admin", 12), asyncpg.exceptions.CheckViolationError),
                (insert, (token, "jason", None, "viewer", 12), asyncpg.exceptions.UniqueViolationError),
                (insert, (other, None, None, "viewer", 12), asyncpg.exceptions.NotNullViolationError),
                ("UPDATE public.dashboard_session SET expires_at = now()", (), DENIED),  # a session is never extended
                ("TRUNCATE public.dashboard_session", (), DENIED),
            ):
                with pytest.raises(error):
                    async with conn.transaction():  # a savepoint keeps the outer transaction usable
                        await conn.execute(statement, *args)
        finally:
            await transaction.rollback()
            await conn.close()

    run(check())


def test_the_login_cannot_write_setpoints_or_make_a_table(dsn):
    async def check():
        insert = "INSERT INTO public.setpoint_changes (ts, parameter, value, source) VALUES (now(), $1, $2, 'manual')"
        assert await denied(dsn, LOGIN, insert, "mister_engage_kpa", 1.55) == "42501"
        for statement in ("CREATE TABLE public.vd66_probe (id int)", f"CREATE TABLE {DUTY}.vd66_probe (id int)"):
            assert await denied(dsn, LOGIN, statement) == "42501", statement

    run(check())


def test_the_login_creates_nothing_and_the_owner_holds_its_schema(dsn):
    async def check():
        admin = await connect(dsn)
        try:
            schemas = await admin.fetch(
                """SELECT n.nspname::text, has_schema_privilege($1, n.oid, 'CREATE') FROM pg_namespace n
                    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                      AND (has_schema_privilege($1, n.oid, 'CREATE')
                           OR (has_schema_privilege($1, n.oid, 'USAGE')
                               AND NOT has_schema_privilege('public', n.oid, 'USAGE')))""",
                LOGIN,
            )
            database_create = await admin.fetchval(
                "SELECT has_database_privilege($1, current_database(), 'CREATE')", LOGIN
            )
            owners = await admin.fetchrow(
                f"""SELECT (SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = '{DUTY}'),
                           (SELECT pg_get_userbyid(relowner) FROM pg_class
                             WHERE oid = 'public.dashboard_session'::regclass),
                           pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig
                      FROM pg_proc p WHERE p.oid = '{DUTY}.fn_attest_login()'::regprocedure"""
            )
        finally:
            await admin.close()
        assert [tuple(row) for row in schemas] == [(DUTY, False)] and database_create is False
        assert tuple(owners) == (OWNER, OWNER, OWNER, False, ["search_path=pg_catalog, public, pg_temp"])

    run(check())
