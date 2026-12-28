"""The desired state and the activity log on production's schema, as the MCP and ingestor logins.

MCP appends to both tables and never writes setpoint_changes; the ingestor reads the desired state and appends to the
activity log. The tables are append-only, one insert statement sends one empty wake, a request id applies once for each
source, and only the dashboard can change a band anchor. Every check runs as the real login with
production's grants.
"""

import asyncio
import uuid

import asyncpg
import pytest
from campaign_schema import OWNER

INGESTOR = "verdify_ingestor_runtime_login"
MCP = "verdify_mcp_runtime_login"
DASHBOARD = "verdify_dashboard_runtime_login"
DENIED = asyncpg.exceptions.InsufficientPrivilegeError  # SQLSTATE 42501


async def connect(dsn: str, user: str | None = None) -> asyncpg.Connection:
    return await asyncpg.connect(dsn, user=user) if user else await asyncpg.connect(dsn)


async def add_greenhouse(dsn: str) -> None:
    """The row that the foreign keys of the alerts, the band anchors and the crops need."""
    owner = await connect(dsn, OWNER)
    try:
        await owner.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    asyncio.run(add_greenhouse(campaign_dsn))
    return campaign_dsn


def run(coroutine):
    return asyncio.run(coroutine)


async def denied(dsn: str, user: str, sql: str, *args) -> str:
    conn = await connect(dsn, user)
    try:
        with pytest.raises(DENIED) as raised:
            await conn.execute(sql, *args)
        return raised.value.sqlstate
    finally:
        await conn.close()


async def fetch(dsn: str, user: str | None, sql: str, *args):
    conn = await connect(dsn, user)
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def test_mcp_writes_desired_state_and_never_setpoint_changes(dsn):
    async def check():
        rows = await fetch(
            dsn,
            MCP,
            "INSERT INTO public.desired_state (param, value, manual, source, actor, reason) "
            "VALUES ('mister_engage_kpa', 1.55, true, 'agent:db-test', 'db-test', 'campaign') "
            "RETURNING id, greenhouse_id, created_at",
        )
        assert len(rows) == 1 and rows[0]["id"] > 0 and rows[0]["greenhouse_id"] == "vallery"
        insert = "INSERT INTO public.setpoint_changes (ts, parameter, value, source) VALUES (now(), $1, $2, 'manual')"
        for login in (MCP, INGESTOR):
            assert await denied(dsn, login, insert, "mister_engage_kpa", 1.55) == "42501"

    run(check())


def test_new_tables_are_append_only_with_the_exact_grants(dsn):
    async def check():
        privileges = await fetch(
            dsn,
            None,
            """SELECT l.login, r.relation, array_agg(p.privilege ORDER BY p.privilege) FILTER (
                       WHERE has_table_privilege(l.login, r.relation, p.privilege)) AS granted
                 FROM unnest($1::text[]) l(login)
                 CROSS JOIN unnest($2::text[]) r(relation)
                 CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER'])
                      p(privilege)
                GROUP BY l.login, r.relation""",
            [MCP, INGESTOR, "public"],
            ["public.desired_state", "public.v_desired_state_current", "public.activity_log"],
        )
        granted = {(row["login"], row["relation"]): set(row["granted"] or ()) for row in privileges}
        assert granted == {
            (MCP, "public.desired_state"): {"INSERT", "SELECT"},
            (MCP, "public.v_desired_state_current"): {"SELECT"},
            (MCP, "public.activity_log"): {"INSERT", "SELECT"},
            (INGESTOR, "public.desired_state"): {"SELECT"},
            (INGESTOR, "public.v_desired_state_current"): {"SELECT"},
            (INGESTOR, "public.activity_log"): {"INSERT"},
            ("public", "public.desired_state"): set(),
            ("public", "public.v_desired_state_current"): set(),
            ("public", "public.activity_log"): set(),
        }
        sequences = await fetch(
            dsn,
            None,
            """SELECT has_sequence_privilege($1, 'public.desired_state_id_seq', 'USAGE') AS mcp_desired,
                      has_sequence_privilege($1, 'public.activity_log_id_seq', 'USAGE') AS mcp_activity,
                      has_sequence_privilege($2, 'public.desired_state_id_seq', 'USAGE,SELECT,UPDATE') AS ing_desired,
                      has_sequence_privilege($2, 'public.activity_log_id_seq', 'USAGE') AS ing_activity,
                      has_sequence_privilege($2, 'public.activity_log_id_seq', 'SELECT,UPDATE') AS ing_activity_more,
                      has_function_privilege('public', 'public.fn_desired_state_notify()', 'EXECUTE') AS public_notify""",
            MCP,
            INGESTOR,
        )
        assert dict(sequences[0]) == {
            "mcp_desired": True,
            "mcp_activity": True,
            "ing_desired": False,
            "ing_activity": True,
            "ing_activity_more": False,
            "public_notify": False,
        }
        for table in ("public.desired_state", "public.activity_log"):
            for statement in (f"UPDATE {table} SET reason = 'x'", f"DELETE FROM {table}", f"TRUNCATE {table}"):
                for login in (MCP, INGESTOR):
                    assert await denied(dsn, login, statement) == "42501"
        assert (
            await denied(
                dsn,
                INGESTOR,
                "INSERT INTO public.desired_state (param, value, source, actor) VALUES ('x', 1, 'x', 'x')",
            )
            == "42501"
        )
        assert await denied(dsn, INGESTOR, "SELECT * FROM public.activity_log") == "42501"
        # The forecast-rule rows of #1178: the ingestor appends through the sequence default.
        await fetch(
            dsn,
            INGESTOR,
            "INSERT INTO public.activity_log (source, actor, action, target, reason) "
            "VALUES ('system', 'forecast-engine', 'plan.write', 'preemptive-db-test', 'high wind')",
        )
        for relation in ("public.desired_state", "public.v_desired_state_current"):
            await fetch(dsn, INGESTOR, f"SELECT count(*) FROM {relation}")  # the dispatcher's reads

    run(check())


def test_current_view_returns_the_newest_row_and_the_checks_hold(dsn):
    async def check():
        insert = "INSERT INTO public.desired_state (param, value, manual, source, actor) VALUES ($1, $2, $3, $4, $5)"
        mcp = await connect(dsn, MCP)
        try:
            await mcp.execute(insert, "view_test", 1.0, False, "iris", "iris")
            await mcp.execute(insert, "view_test", 2.0, True, "dashboard", "jason")
            await mcp.execute(insert, "view_test", None, False, "dashboard", "jason")
            # Rows from one statement share created_at; the larger id wins.
            await mcp.execute(
                "INSERT INTO public.desired_state (param, value, source, actor) "
                "VALUES ('tie_test', 5, 'agent:db-test', 'db-test'), ('tie_test', 6, 'agent:db-test', 'db-test')"
            )
            with pytest.raises(asyncpg.exceptions.CheckViolationError):
                await mcp.execute(insert, "manual_release", None, True, "dashboard", "jason")
            reason = (
                "INSERT INTO public.desired_state (param, value, source, actor, reason) VALUES ('r', 1, 'x', 'x', $1)"
            )
            await mcp.execute(reason, "r" * 500)
            with pytest.raises(asyncpg.exceptions.CheckViolationError):
                await mcp.execute(reason, "r" * 501)
        finally:
            await mcp.close()
        rows = await fetch(
            dsn,
            INGESTOR,
            "SELECT param, value, manual, source FROM public.v_desired_state_current "
            "WHERE param IN ('view_test', 'tie_test') ORDER BY param",
        )
        assert [tuple(row) for row in rows] == [
            ("tie_test", 6.0, False, "agent:db-test"),
            ("view_test", None, False, "dashboard"),
        ]

    run(check())


def test_one_insert_statement_sends_exactly_one_empty_wake(dsn):
    async def check():
        trigger = await fetch(
            dsn,
            None,
            "SELECT tgtype, tgenabled FROM pg_trigger WHERE tgname = 'trg_desired_state_notify' "
            "AND tgrelid = 'public.desired_state'::regclass",
        )
        # 4 = AFTER INSERT FOR EACH STATEMENT (no ROW, BEFORE or INSTEAD bits).
        # asyncpg returns the "char" type as bytes.
        assert [tuple(row) for row in trigger] == [(4, b"O")]
        received: list[tuple[str, str]] = []
        first = asyncio.Event()

        def wake(_connection, _pid, channel, payload):
            received.append((channel, payload))
            first.set()

        listener = await connect(dsn, INGESTOR)
        writer = await connect(dsn, MCP)
        try:
            await listener.add_listener("desired_state_changed", wake)
            await writer.execute(
                "INSERT INTO public.desired_state (param, value, source, actor) VALUES "
                "('wake_a', 1, 'agent:db-test', 'db-test'), ('wake_b', 2, 'agent:db-test', 'db-test'), "
                "('wake_c', 3, 'agent:db-test', 'db-test')"
            )
            await asyncio.wait_for(first.wait(), timeout=10)
            await asyncio.sleep(1.0)  # any second notification would arrive in this window
        finally:
            await writer.close()
            await listener.close()
        assert received == [("desired_state_changed", "")]

    run(check())


def test_request_id_applies_once_per_source(dsn):
    async def check():
        insert = (
            "INSERT INTO public.activity_log (source, actor, action, target, detail, request_id, request_sha256) "
            "VALUES ($1, 'db-test', 'setting.write', 'mister_engage_kpa', '{\"value\": 1.55}', $2, $3)"
        )
        request = uuid.uuid4()
        mcp = await connect(dsn, MCP)
        try:
            await mcp.execute(insert, "agent:db-test", request, b"\x01" * 32)
            with pytest.raises(asyncpg.exceptions.UniqueViolationError):
                await mcp.execute(insert, "agent:db-test", request, b"\x02" * 32)
            await mcp.execute(insert, "dashboard", request, b"\x01" * 32)  # another source may reuse it
            await mcp.execute(insert, "agent:db-test", None, None)
            await mcp.execute(insert, "agent:db-test", None, None)  # NULL request ids never collide
            rows = await mcp.fetch(
                "SELECT source, request_id, greenhouse_id FROM public.activity_log "
                "WHERE target = 'mister_engage_kpa' ORDER BY id"
            )
        finally:
            await mcp.close()
        assert [(row["source"], row["request_id"]) for row in rows] == [
            ("agent:db-test", request),
            ("dashboard", request),
            ("agent:db-test", None),
            ("agent:db-test", None),
        ]
        assert {row["greenhouse_id"] for row in rows} == {"vallery"}

    run(check())


def test_mcp_cannot_change_any_band_column_and_dashboard_can(dsn):
    async def check():
        owner = await connect(dsn, OWNER)
        try:
            anchor = await owner.fetchval(
                "INSERT INTO public.crop_band_anchors (crop_type, series, anchor, value, width_below, width_above, "
                "updated_at) VALUES ('orchid', 'vpd_target', 'sm', 0.8, 0.1, 0.1, now() - interval '1 day') "
                "RETURNING id"
            )
        finally:
            await owner.close()
        privileges = await fetch(
            dsn,
            None,
            "SELECT has_any_column_privilege($1, 'public.crop_band_anchors', 'UPDATE') AS mcp, "
            "has_any_column_privilege($2, 'public.crop_band_anchors', 'UPDATE') AS dashboard",
            MCP,
            DASHBOARD,
        )
        assert tuple(privileges[0]) == (False, True)
        columns = await fetch(
            dsn,
            None,
            "SELECT attname FROM pg_attribute WHERE attrelid = 'public.crop_band_anchors'::regclass "
            "AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
        )
        for (column,) in columns:
            # Every current column, including any added later, must reject even a no-op update.
            quoted = '"' + column.replace('"', '""') + '"'
            assert (
                await denied(dsn, MCP, f"UPDATE public.crop_band_anchors SET {quoted} = {quoted} WHERE id = $1", anchor)
                == "42501"
            )
        dashboard = await connect(dsn, DASHBOARD)
        try:
            status = await dashboard.execute(
                "UPDATE public.crop_band_anchors SET value = 0.85, width_below = 0.12, width_above = 0.13 "
                "WHERE id = $1",
                anchor,
            )
            assert status == "UPDATE 1"
            row = await dashboard.fetchrow(
                "SELECT value, width_below, width_above, updated_at > now() - interval '1 hour' AS touched "
                "FROM public.crop_band_anchors WHERE id = $1",
                anchor,
            )
        finally:
            await dashboard.close()
        assert tuple(row) == (0.85, 0.12, 0.13, True)  # the existing trigger sets updated_at
        readback = await fetch(
            dsn, MCP, "SELECT value, width_below, width_above FROM public.crop_band_anchors WHERE id = $1", anchor
        )
        assert tuple(readback[0]) == (0.85, 0.12, 0.13)
        for statement in (
            "INSERT INTO public.crop_band_anchors (crop_type, series, anchor, value) "
            "SELECT crop_type, series, anchor, value FROM public.crop_band_anchors WHERE id = $1",
            "DELETE FROM public.crop_band_anchors WHERE id = $1",
        ):
            assert await denied(dsn, MCP, statement, anchor) == "42501"
        assert await denied(dsn, MCP, "TRUNCATE public.crop_band_anchors") == "42501"
        assert await denied(dsn, INGESTOR, "UPDATE public.crop_band_anchors SET value = 1 WHERE id = $1", anchor) == (
            "42501"
        )

    run(check())
