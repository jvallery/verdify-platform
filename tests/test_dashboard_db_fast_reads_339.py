"""The lighting reads take only the rows that decide, and the controller's score needs no complete row.

The world is a long history of the lamps' settings: 3000 hours of confirmed changes and of the controller's reports.
A policy gives the settings of the time it is asked for, and reads one row for each setting. The score takes each
figure from the newest diagnostics row that has it, and a silent controller scores zero.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import asyncpg
import pytest
from campaign_schema import OWNER

from verdify_schemas.tunable_registry import REGISTRY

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
# Both histories hold the controller's other settings too, and the planner chooses its index by how many there are.
OTHERS = sorted(set(REGISTRY) - set(SETTINGS))
REPORTED_ONLY = {"gl_main_min_on_s", "gl_grow_min_off_s", "sw_gl_main_auto_mode"}
NO_TIME = "gl_main_dli_target"  # confirmed, but nothing says when
NEWEST = START + timedelta(hours=HOURS)
EARLIER = [START + timedelta(hours=hours, minutes=20) for hours in (13, 250, 999, 1901)]
LATE = START + timedelta(hours=1200)  # the changes of this hour were confirmed five minutes later


def value(setting: str, hour: int) -> float:
    """A setting goes round five values, a switch goes on and off."""
    return SETTINGS[setting] + hour % (2 if setting.startswith("sw_") else 5)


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
        + [
            (START + timedelta(hours=hour), name, 1.0, "band", "vallery", START + timedelta(hours=hour), "confirmed")
            for hour in range(0, HOURS, 20)
            for name in OTHERS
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
        ]
        + [(START + timedelta(hours=hour), name, 1.0, "vallery") for hour in range(0, HOURS, 20) for name in OTHERS],
    )
    await conn.execute(
        """
INSERT INTO public.setpoint_snapshot (ts, parameter, value) VALUES (now(), 'gl_grow_lux_threshold', 1);
INSERT INTO public.system_state (ts, entity, value)
VALUES (now(), 'gl_main_decision_epoch', '1766500000'), (now(), 'gl_grow_decision_epoch', 'none');
INSERT INTO public.sensor_registry (sensor_id, type, source_table, source_column, expected_interval_s)
VALUES ('silent', 'relay', 'equipment_state', 'heat1', 3600), ('fan1', 'relay', 'equipment_state', 'fan1', 3600),
    ('fan2', 'relay', 'equipment_state', 'fan2', 3600);
INSERT INTO public.equipment_state (ts, equipment, state) VALUES (now(), 'fan1', true), (now(), 'fan2', false);
INSERT INTO public.alert_log (alert_type, message, severity, disposition)
VALUES ('a', 'a', 'critical', 'open'), ('b', 'b', 'warning', 'open'), ('c', 'c', 'critical', 'resolved');
ANALYZE public.setpoint_changes, public.setpoint_snapshot, public.equipment_state;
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
def world(campaign_dsn):
    async def build():
        conn = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            await conn.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            await fill(conn)
            return SimpleNamespace(dsn=campaign_dsn, **vars(await reads(conn)))
        finally:
            await conn.close()

    return asyncio.run(build())


def on(world, check, user: str = OWNER) -> None:
    """Run ``check`` on a connection whose changes are undone."""

    async def run():
        conn = await asyncpg.connect(world.dsn, user=user)
        try:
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
        assert set(world.policies[name, NEWEST]) == {"main", "grow"}
    for circuit, minutes in world.policies["fn_lighting_minutes_policy", NEWEST].items():
        assert {key: minutes[key] for key in expected(circuit, NEWEST)} == expected(circuit, NEWEST)
        # The circuit policy does not read the controller's reports: a setting without a change has its default, and
        # the circuit without a switch follows the shared one.
        want = expected(circuit, NEWEST)
        want["dli_target"] = want.pop("legacy_dli_target")
        del want["target_light_minutes"]
        want |= {"min_on_s": 120} if circuit == "main" else {"min_off_s": 60}
        row = world.policies["fn_lighting_circuit_policy", NEWEST][circuit]
        assert {key: row[key] for key in want} == want
    grow, main = world.view
    assert (main["light_key"], grow["light_key"]) == ("main", "grow")
    assert (main["policy_matches_cfg"], grow["policy_matches_cfg"]) == (True, False)
    assert (main["firmware_decision_epoch"], grow["firmware_decision_epoch"]) == (1766500000, None)
    assert (main["desired_target_light_minutes"], main["cfg_target_light_minutes"]) == (1, 704)


@pytest.mark.parametrize("at", [*EARLIER, LATE])
@pytest.mark.parametrize("circuit", ["main", "grow"])
def test_an_earlier_time_gets_the_settings_of_that_time(world, circuit, at):
    row = world.policies["fn_lighting_minutes_policy", at][circuit]
    assert {key: row[key] for key in expected(circuit, at)} == expected(circuit, at)


def test_one_row_is_read_for_each_setting(world):
    # The minutes policy looks up 18 settings, the circuit policy 22 and the view 8 more. Four changes do not decide.
    policy, view = world.policy_rows, world.view_rows
    assert 0 < policy["setpoint_changes"] <= 18 + 22 + 4 and policy["setpoint_snapshot"] == len(REPORTED_ONLY)
    assert 0 < view["setpoint_changes"] <= 18 + 22 + 4 + 8 + 4
    assert 0 < view["setpoint_snapshot"] <= len(REPORTED_ONLY) + 8


def test_the_light_history_decides_only_while_no_threshold_was_ever_set(world):
    async def check(conn):
        minutes = "SELECT light_key, lux_on_threshold, lux_hysteresis FROM fn_lighting_minutes_policy($1, 'vallery')"
        before_any = START - timedelta(days=1, hours=5)  # noon at the greenhouse
        await conn.execute(
            """INSERT INTO climate (ts, greenhouse_id, outdoor_lux, solar_irradiance_w_m2)
               SELECT ts, 'vallery', 12000, 100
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
INSERT INTO diagnostics (ts, wifi_rssi, uptime_s, heap_bytes, probe_health)
VALUES (now(), NULL, NULL, NULL, 'FAULT'), (now() - interval '15 seconds', NULL, 7200, NULL, 'OK'),
    (now() - interval '20 seconds', -55, NULL, 80, 'OK'), (now() - interval '1 minute', -79, 60, 10, 'OK'),
    (now() - interval '11 minutes', -50, 90, 90, 'OK');
"""
        )
        rows = {row["component"]: row for row in await conn.fetch(SCORE)}
        assert {name: float(row["score_pct"]) for name, row in rows.items()} == {
            "sensor_health": 66.7,
            "alert_load": 87,
            "equipment_health": 100 - 15,  # the newest row reports a faulty probe
            "controller": 40 + 25 + 30,
        }
        assert json.loads(rows["controller"]["details"]) == {"wifi_rssi_dbm": -55, "uptime_s": 7200, "heap_bytes": 80}

    on(world, check)


def test_a_silent_controller_scores_zero_instead_of_vanishing(world):
    async def check(conn):
        await conn.execute(
            "INSERT INTO diagnostics (ts, wifi_rssi, uptime_s, heap_bytes) "
            "VALUES (now() - interval '11 minutes', -50, 7200, 90)"
        )
        rows = {row["component"]: row["score_pct"] for row in await conn.fetch(SCORE)}
        assert rows["controller"] == 0
        assert len(rows) == 4

    on(world, check)


def test_the_dashboard_may_read_how_far_the_ledger_is_booked(world):
    async def check(conn):
        assert await conn.fetchval("SELECT count(*) FROM water_meter_materializer_state") == 0
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM water_meter_materializer_state")

    on(world, check, "verdify_dashboard_runtime_login")
