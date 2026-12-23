"""Migration 339 on a private PostgreSQL: the lighting reads take only the rows that decide, and the controller's score
needs no complete row (#2118 items D and F, #2235).

The campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets VERDIFY_ISOLATED_TEST_DSN;
without it this file skips. The world is a long history of the lamps' settings under the functions and views as they
were before 339. Then the statements between 339's $predecessor$ and $successor$ blocks run once. world.before and
world.after hold the same reads on both sides of that step.
"""

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
from test_dashboard_db_286 import jit_block
from test_dashboard_db_286 import migration_body as body_of_286
from test_dashboard_db_band_compliance import private_dsn

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = (ROOT / "db/schema.sql").read_text()
BODY = (ROOT / "db/migrations/339-fast-reads.sql").read_text()
BODY = BODY.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]

START = datetime(2026, 8, 1, tzinfo=UTC)
HOURS = 3000  # every hour a confirmed change of each setting, and a report of its value
SETTINGS = {
    "gl_dli_target": 10, "gl_sunrise_hour": 3, "gl_sunset_hour": 15, "gl_lux_threshold": 20000, "gl_lux_hysteresis": 5000,
    "sw_gl_auto_mode": 0,
    "gl_main_target_light_minutes": 700, "gl_main_dli_target": 11, "gl_main_sunrise_hour": 4, "gl_main_sunset_hour": 16,
    "gl_main_lux_threshold": 30000, "gl_main_lux_hysteresis": 6000, "gl_main_min_on_s": 100, "gl_main_min_off_s": 50,
    "sw_gl_main_auto_mode": 0,
    "gl_grow_target_light_minutes": 800, "gl_grow_dli_target": 20, "gl_grow_sunrise_hour": 5, "gl_grow_sunset_hour": 17,
    "gl_grow_lux_threshold": 40000, "gl_grow_lux_hysteresis": 7000, "gl_grow_min_on_s": 110, "gl_grow_min_off_s": 60,
    "sw_gl_grow_auto_mode": 0,
}  # fmt: skip
REPORTED_ONLY = {"gl_main_min_on_s", "gl_grow_min_off_s", "sw_gl_main_auto_mode"}
NO_TIME = "gl_main_dli_target"  # confirmed, but nothing says when
NEWEST = START + timedelta(hours=HOURS)
EARLIER = [START + timedelta(hours=hours, minutes=20) for hours in (13, 250, 999, 1901)]
LATE = START + timedelta(hours=1200)  # the changes of this hour were confirmed five minutes later


def value(setting: str, hour: int) -> float:
    """A setting goes round five values, a switch goes on and off."""
    return SETTINGS[setting] + hour % (2 if setting.startswith("sw_") else 5)


def part(start: str, end: str) -> str:
    assert SCHEMA.count(start) == 1, start
    begin = SCHEMA.index(start)
    return SCHEMA[begin : SCHEMA.index(end, begin) + len(end)]


def status_columns() -> str:
    """The columns that the panel's view takes from v_lighting_minutes_status_now."""
    view = part("CREATE VIEW public.v_lighting_traceability_now AS", ";\n")
    names = re.findall(r"v_lighting_minutes_status_now\.(\w+)", view)
    types = {"target_light_minutes": "integer", "lux_on_threshold": "float8", "lux_hysteresis": "float8"}
    return ", ".join(f"{name} {types.get(name, 'boolean' if name == 'auto_enabled' else 'text')}" for name in names)


def before_339() -> str:
    functions = ("fn_solar_altitude", "fn_lighting_policy", "fn_lighting_lux_threshold_recommendation")
    functions += ("fn_lighting_circuit_policy", "fn_lighting_minutes_policy")
    return "\n".join(
        [
            f"""
DO $$ BEGIN CREATE ROLE verdify_dashboard_runtime; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE TABLE public.crops (id int, name text, stage text, target_dli float8, is_active boolean, greenhouse_id text);
CREATE TABLE public.crop_target_profiles (greenhouse_id text, crop_type text, growth_stage text, dli_target_mol float8);
CREATE TABLE public.climate (ts timestamptz, greenhouse_id text, outdoor_lux float8, solar_irradiance_w_m2 float8);
CREATE TABLE public.system_state (ts timestamptz, entity text, value text);
CREATE TABLE public.v_lighting_minutes_status_now ({status_columns()});
CREATE TABLE public.v_sensor_staleness (is_stale boolean);
CREATE TABLE public.alert_log (severity text, disposition text);
CREATE TABLE public.diagnostics (ts timestamptz, wifi_rssi float8, uptime_s float8, heap_bytes float8);
CREATE FUNCTION public.fn_equipment_health() RETURNS integer LANGUAGE sql AS 'SELECT 80';
""",
            *(
                part(f"CREATE TABLE public.{name} (", ";\n")
                for name in (
                    "setpoint_changes",
                    "setpoint_snapshot",
                    "equipment_state",
                    "water_meter_materializer_state",
                )
            ),
            "CREATE INDEX ON public.setpoint_changes (parameter, ts DESC);",
            "CREATE INDEX ON public.setpoint_snapshot (parameter, ts DESC);",
            *(part(f"CREATE FUNCTION public.{name}(", "\n$$;\n") for name in functions),
            jit_block(),
            body_of_286(),
            part("CREATE VIEW public.v_lighting_traceability_now AS", ";\n"),
            part("CREATE VIEW public.v_system_health_score AS", ";\n"),
        ]
    )


async def fill(conn: asyncpg.Connection) -> None:
    changed = [name for name in SETTINGS if name not in REPORTED_ONLY]
    await conn.copy_records_to_table(
        "setpoint_changes",
        columns=["ts", "parameter", "value", "source", "greenhouse_id", "confirmed_at", "delivery_status"],
        records=[
            (ts, name, value(name, hour), "band", "vallery", confirmed, "confirmed")
            for hour in range(HOURS)
            for ts in [START + timedelta(hours=hour)]
            for name in changed
            for confirmed in [None if name == NO_TIME else ts + timedelta(minutes=5) if ts == LATE else ts]
        ]
        # None of these four decides: not confirmed yet, given up, set by hand, reported by the controller itself.
        + [
            (NEWEST - timedelta(minutes=30), "gl_main_target_light_minutes", 1.0, *row)
            for row in [
                ("band", "vallery", None, "pending"),
                ("band", "vallery", NEWEST, "superseded"),
                ("manual", "vallery", NEWEST, "confirmed"),
                ("esp32", "vallery", NEWEST, "confirmed"),
            ]
        ],
    )
    await conn.copy_records_to_table(
        "setpoint_snapshot",
        columns=["ts", "parameter", "value", "greenhouse_id"],
        records=[
            (START + timedelta(hours=hour), name, value(name, hour), "vallery")
            for hour in range(HOURS)
            for name in SETTINGS
        ],
    )
    await conn.execute(
        """
INSERT INTO public.v_lighting_minutes_status_now (light_key, target_light_minutes, lux_on_threshold, lux_hysteresis, auto_enabled)
VALUES ('main', 704, 30004, 6004, true), ('grow', 804, 1, 7004, true);
INSERT INTO public.system_state VALUES (now(), 'gl_main_decision_epoch', '1766500000'), (now(), 'gl_grow_decision_epoch', 'none');
INSERT INTO public.v_sensor_staleness VALUES (true), (false), (false);
INSERT INTO public.alert_log VALUES ('critical', 'open'), ('warning', 'open'), ('critical', 'resolved');
ANALYZE;
"""
    )


async def rows_read(conn: asyncpg.Connection, query: str, *args) -> dict[str, int]:
    """How many rows of the two histories a query reads."""
    counts = """SELECT relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) FROM pg_stat_xact_user_tables
                 WHERE relname IN ('setpoint_changes', 'setpoint_snapshot')"""
    async with conn.transaction():
        before = dict(await conn.fetch(counts))
        await conn.fetch(query, *args)
        return {table: rows - before.get(table, 0) for table, rows in await conn.fetch(counts)}


async def reads(conn: asyncpg.Connection) -> SimpleNamespace:
    policies = {}
    for name in ("fn_lighting_minutes_policy", "fn_lighting_circuit_policy"):
        for at in (NEWEST, LATE, *EARLIER):
            rows = await conn.fetch(f"SELECT to_jsonb(p)::text FROM {name}($1, 'vallery') p", at)
            policies[name, at] = {row["light_key"]: row for row in (json.loads(r[0]) for r in rows)}
    view = await conn.fetch("SELECT to_jsonb(v)::text FROM v_lighting_traceability_now v ORDER BY light_key")
    return SimpleNamespace(
        policies=policies,
        view=[json.loads(row[0]) for row in view],
        policy_rows=await rows_read(conn, "SELECT * FROM fn_lighting_minutes_policy($1, 'vallery')", NEWEST),
        view_rows=await rows_read(conn, "SELECT * FROM v_lighting_traceability_now"),
    )


@pytest.fixture(scope="module")
def world():
    dsn = private_dsn()

    async def build():
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute("SET search_path = pg_catalog, public, pg_temp")
            await conn.execute(before_339())
            await fill(conn)
            before = await reads(conn)
            await conn.execute(BODY)
            return SimpleNamespace(dsn=dsn, before=before, after=await reads(conn))
        finally:
            await conn.close()

    return asyncio.run(build())


def on(world, check) -> None:
    """Run ``check`` on a connection whose changes are undone."""

    async def run():
        conn = await asyncpg.connect(world.dsn)
        try:
            await conn.execute("SET search_path = pg_catalog, public, pg_temp")
            transaction = conn.transaction()
            await transaction.start()
            await check(conn)
            await transaction.rollback()
        finally:
            await conn.close()

    asyncio.run(run())


def expected(circuit: str, at: datetime) -> dict[str, float]:
    """The settings in force at ``at``, by the history that ``fill`` wrote."""
    hour = min((at - START) // timedelta(hours=1), HOURS - 1)

    def newest(setting: str) -> float:
        return value(setting, hour - (at == LATE and setting not in {*REPORTED_ONLY, NO_TIME}))

    return {
        "target_light_minutes": newest(f"gl_{circuit}_target_light_minutes"),
        "start_hour": newest(f"gl_{circuit}_sunrise_hour"),
        "cutoff_hour": newest(f"gl_{circuit}_sunset_hour"),
        "min_on_s": newest(f"gl_{circuit}_min_on_s"),
        "min_off_s": newest(f"gl_{circuit}_min_off_s"),
        "auto_enabled": newest(f"sw_gl_{circuit}_auto_mode") == 1,
        "legacy_dli_target": newest(f"gl_{circuit}_dli_target"),
        # A light threshold decides at once; it does not wait for the controller.
        "lux_on_threshold": value(f"gl_{circuit}_lux_threshold", hour),
        "lux_hysteresis": value(f"gl_{circuit}_lux_hysteresis", hour),
    }


def test_the_policy_of_now_and_the_panels_view_stay_as_they_were(world):
    for name in ("fn_lighting_minutes_policy", "fn_lighting_circuit_policy"):
        assert world.after.policies[name, NEWEST] == world.before.policies[name, NEWEST]
        assert set(world.after.policies[name, NEWEST]) == {"main", "grow"}
    assert world.after.view == world.before.view
    main, grow = world.after.view[1], world.after.view[0]
    assert (main["policy_matches_cfg"], grow["policy_matches_cfg"]) == (True, False)
    assert (main["firmware_decision_epoch"], grow["firmware_decision_epoch"]) == (1766500000, None)
    assert (main["desired_target_light_minutes"], main["cfg_target_light_minutes"]) == (1, 704)


@pytest.mark.parametrize("at", [*EARLIER, LATE])
@pytest.mark.parametrize("circuit", ["main", "grow"])
def test_an_earlier_time_gets_the_settings_of_that_time(world, circuit, at):
    row = world.after.policies["fn_lighting_minutes_policy", at][circuit]
    assert {key: row[key] for key in expected(circuit, at)} == expected(circuit, at)
    # Until 339 every time got the newest settings.
    before, today = (world.before.policies["fn_lighting_minutes_policy", ts][circuit] for ts in (at, NEWEST))
    assert {key: before[key] for key in before if key != "ts"} == {key: today[key] for key in today if key != "ts"}


def test_one_row_is_read_for_each_setting(world):
    assert min(*world.before.policy_rows.values(), *world.before.view_rows.values()) > 18 * HOURS
    # The minutes policy looks up 18 settings, the circuit policy 22 and the view 8. Four changes do not decide.
    policy, view = world.after.policy_rows, world.after.view_rows
    assert policy["setpoint_changes"] <= 18 + 22 + 4 and policy["setpoint_snapshot"] == len(REPORTED_ONLY)
    assert view["setpoint_changes"] <= 8 + 4 and view["setpoint_snapshot"] <= 8


def test_the_light_history_decides_only_while_no_threshold_was_ever_set(world):
    async def check(conn):
        minutes = "SELECT light_key, lux_on_threshold, lux_hysteresis FROM fn_lighting_minutes_policy($1, 'vallery')"
        before_any = START - timedelta(days=1, hours=5)  # noon at the greenhouse
        await conn.execute(
            """INSERT INTO climate SELECT ts, 'vallery', 12000, 100
                 FROM generate_series($1::timestamptz - interval '2 hours', $1, interval '1 minute') ts""",
            before_any,
        )
        estimate = await conn.fetchrow(
            "SELECT * FROM fn_lighting_lux_threshold_recommendation($1, 'vallery')", before_any
        )
        assert estimate["sample_count"] == 121
        assert estimate["current_gl_lux_threshold"] == estimate["recommended_gl_lux_threshold"] == 12000
        assert {tuple(row) for row in await conn.fetch(minutes, before_any)} == {
            (circuit, 12000, estimate["recommended_gl_lux_hysteresis"]) for circuit in ("main", "grow")
        }
        # A circuit without a threshold of its own takes the shared one, else the other circuit's, as before.
        await conn.execute(
            "DELETE FROM setpoint_changes WHERE parameter IN ('gl_lux_threshold', 'gl_grow_lux_threshold')"
        )
        own = value("gl_main_lux_threshold", HOURS - 1)
        assert [row["lux_on_threshold"] for row in await conn.fetch(minutes, NEWEST)] == [own, own]

    on(world, check)


def test_a_circuit_without_a_switch_of_its_own_follows_the_shared_one(world):
    async def check(conn):
        for table in ("setpoint_changes", "setpoint_snapshot"):
            await conn.execute(f"DELETE FROM {table} WHERE parameter = 'sw_gl_grow_auto_mode'")
        await conn.execute(
            "INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'gl_auto_mode', true), ($2, 'gl_auto_mode', false)",
            START + timedelta(hours=100, minutes=1),
            START + timedelta(hours=200),
        )
        for hours, enabled in ((100, False), (101, True), (201, False)):  # at 100 h the last change says off
            row = await conn.fetchrow(
                "SELECT * FROM fn_lighting_minutes_policy($1, 'vallery') WHERE light_key = 'grow'",
                START + timedelta(hours=hours),
            )
            assert row["auto_enabled"] is enabled

    on(world, check)


SCORE = "SELECT component, score_pct, details FROM v_system_health_score"


def test_the_score_takes_each_figure_from_the_newest_row_that_has_it(world):
    async def check(conn):
        await conn.execute(
            """
INSERT INTO diagnostics VALUES (now(), NULL, NULL, NULL), (now() - interval '15 seconds', NULL, 7200, NULL),
    (now() - interval '20 seconds', -55, NULL, 80), (now() - interval '1 minute', -79, 60, 10),
    (now() - interval '11 minutes', -50, 90, 90);
"""
        )
        rows = {row["component"]: row for row in await conn.fetch(SCORE)}
        assert {name: float(row["score_pct"]) for name, row in rows.items()} == {
            "sensor_health": 66.7,
            "alert_load": 87,
            "equipment_health": 80,
            "controller": 40 + 25 + 30,
        }
        assert json.loads(rows["controller"]["details"]) == {"wifi_rssi_dbm": -55, "uptime_s": 7200, "heap_bytes": 80}

    on(world, check)


def test_a_silent_controller_scores_zero_instead_of_vanishing(world):
    async def check(conn):
        await conn.execute("INSERT INTO diagnostics VALUES (now() - interval '11 minutes', -50, 7200, 90)")
        rows = {row["component"]: row["score_pct"] for row in await conn.fetch(SCORE)}
        assert rows["controller"] == 0
        assert len(rows) == 4

    on(world, check)


def test_the_dashboard_may_read_how_far_the_ledger_is_booked(world):
    async def check(conn):
        await conn.execute("SET LOCAL ROLE verdify_dashboard_runtime")
        assert await conn.fetchval("SELECT count(*) FROM water_meter_materializer_state") == 0
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM water_meter_materializer_state")

    on(world, check)
