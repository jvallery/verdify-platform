"""The SQL of the host release 2 coverage alerts on a private PostgreSQL (contracts/alert-coverage.md).

The campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. Tables come from db/schema.sql's DDL (energy with migration
248's channel columns); daily_record, daily_band_compliance and fn_crop_band_value are minimal stand-ins. Rows sit relative to now().
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

from tasks import coverage_alerts as cov  # noqa: E402

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

SCHEMA = "coverage_alerts_h2"
TABLES = ("equipment_state", "system_state", "climate", "diagnostics", "energy", "alert_log")
MIN = timedelta(minutes=1)


def extract(text: str, start: str, end: str) -> str:
    assert text.count(start) == 1, start
    begin = text.index(start)
    return text[begin : text.index(end, begin) + len(end)].replace("public.", f"{SCHEMA}.")


def ddl() -> list[str]:
    schema = (ROOT / "db/schema.sql").read_text()
    out = [extract(schema, f"CREATE TABLE public.{t} (", ");\n") for t in TABLES]
    out.append(
        extract(
            (ROOT / "db/migrations/248-shelly-source-interval-accounting.sql").read_text(),
            "ALTER TABLE public.energy\n",
            ";\n",
        )
    )
    out.append(f"CREATE TABLE {SCHEMA}.daily_band_compliance (date date NOT NULL)")
    out.append(f"CREATE TABLE {SCHEMA}.daily_record (date date NOT NULL)")  # migration 310's key column
    out.append(
        f"CREATE FUNCTION {SCHEMA}.fn_crop_band_value(text, text, timestamptz) RETURNS double precision "
        "LANGUAGE sql AS $$ SELECT CASE $2 WHEN 'temp_low' THEN 70.0 WHEN 'temp_high' THEN 83.0 END $$"
    )
    return out


@pytest.fixture(scope="module")
def dsn():
    from conftest import isolated_mutation_test_dsn

    value = isolated_mutation_test_dsn()

    async def run(statements):
        conn = await asyncpg.connect(value)
        try:
            for s in statements:
                await conn.execute(s)
        finally:
            await conn.close()

    asyncio.run(run([f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE", f"CREATE SCHEMA {SCHEMA}", *ddl()]))
    yield value
    asyncio.run(run([f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"]))


def scenario(dsn, body):
    async def run():
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(f"SET search_path = {SCHEMA}")
            await conn.execute(f"TRUNCATE {', '.join(TABLES)}, daily_band_compliance, daily_record")
            await body(conn, await conn.fetchval("SELECT now()"))
        finally:
            await conn.close()

    asyncio.run(run())


async def edge(conn, ts, equipment, state):
    await conn.execute("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, $2, $3)", ts, equipment, state)


async def state(conn, ts, entity, value):
    await conn.execute("INSERT INTO system_state (ts, entity, value) VALUES ($1, $2, $3)", ts, entity, value)


def test_forbidden_pair_reads_the_newest_edge_per_relay(dsn):
    async def body(conn, t0):
        await edge(conn, t0 - 60 * MIN, "vent", False)
        await edge(conn, t0 - 30 * MIN, "vent", True)
        await edge(conn, t0 - 20 * MIN, "heat2", True)
        await edge(conn, t0 - 40 * MIN, "fan1", True)
        await edge(conn, t0 - 35 * MIN, "fan1", False)
        env = cov.forbidden_pair_alert(await conn.fetch(cov.FORBIDDEN_PAIR_SQL, cov._PAIR_RELAYS))
        assert env["details"]["pairs"] == ["heat2+vent_open"] and 19 * 60 < env["details"]["held_s"] < 21 * 60
        await edge(conn, t0 - 3 * MIN, "heat2", False)
        assert cov.forbidden_pair_alert(await conn.fetch(cov.FORBIDDEN_PAIR_SQL, cov._PAIR_RELAYS)) is None

    scenario(dsn, body)


def test_outdoor_source_none_since_the_last_valid_source(dsn):
    async def body(conn, t0):
        await state(conn, t0 - 40 * MIN, "outdoor_source", "station")
        for m in (20, 15, 10, 5, 0):
            await state(conn, t0 - m * MIN, "outdoor_source", "none")
        row = await conn.fetchrow(cov.OUTDOOR_SOURCE_SQL)
        assert cov.outdoor_source_alert(row) is not None and 19 * 60 < row["none_age_s"] < 21 * 60
        await state(conn, t0 - 12 * MIN, "outdoor_source", "intake")
        assert cov.outdoor_source_alert(await conn.fetchrow(cov.OUTDOOR_SOURCE_SQL)) is None

    scenario(dsn, body)


def test_case_only_and_boot_stuck_read_climate_diagnostics_and_mode_reason(dsn):
    async def body(conn, t0):
        for m in range(10):
            await conn.execute("INSERT INTO climate (ts, temp_case) VALUES ($1, 71.0)", t0 - m * MIN)
        assert cov.case_only_alert(await conn.fetchrow(cov.CASE_ONLY_SQL)) is not None
        await conn.execute("INSERT INTO climate (ts, temp_north, temp_case) VALUES ($1, 70.0, 71.0)", t0 - 2 * MIN)
        assert cov.case_only_alert(await conn.fetchrow(cov.CASE_ONLY_SQL)) is None

        await state(conn, t0 - 8 * MIN, "mode_reason", "init")
        await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, 480)", t0 - MIN)
        assert cov.boot_stuck_alert(await conn.fetchrow(cov.BOOT_STUCK_SQL)) is not None
        await state(conn, t0 - 2 * MIN, "mode_reason", "law")
        assert cov.boot_stuck_alert(await conn.fetchrow(cov.BOOT_STUCK_SQL)) is None

    scenario(dsn, body)


def test_power_meter_liveness_counts_any_quality_but_unavailable(dsn):
    async def body(conn, t0):
        await conn.execute(
            "INSERT INTO energy (ts, ch0_source_ts, ch0_quality, ch1_source_ts, ch1_quality) VALUES "
            "($1, $1, 'future', $2, 'unavailable')",
            t0 - 2 * MIN,
            t0 - 2 * MIN,
        )
        await conn.execute("INSERT INTO energy (ts, ch1_source_ts, ch1_quality) VALUES ($1, $1, 'ok')", t0 - 50 * MIN)
        env = cov.power_meter_alert(await conn.fetchrow(cov.POWER_METER_SQL))
        assert env["details"]["channels"] == ["ch1"]

    scenario(dsn, body)


async def controller_rows(conn, start, end, gallons=0.0):
    await conn.execute(
        "INSERT INTO climate (ts, water_total_gal) SELECT ts, $3 FROM generate_series($1, $2, interval '1 minute') ts",
        start,
        end,
        gallons,
    )


def test_fan_power_counts_good_samples_between_controller_rows(dsn):
    async def judge(conn):
        return cov.fan_fog_power_alert(await conn.fetch(cov.FAN_FOG_SQL, list(cov.FAN_FOG_NAMES)))

    async def sample(conn, ts, watts, quality="ok"):
        await conn.execute("INSERT INTO energy (ts, ch0_power_w, ch0_quality) VALUES ($1, $2, $3)", ts, watts, quality)

    async def body(conn, t0):
        await controller_rows(conn, t0 - 60 * MIN, t0 - 31 * MIN)  # then the link is down for 11 minutes
        await controller_rows(conn, t0 - 20 * MIN, t0)
        await edge(conn, t0 - 55 * MIN, "fan1", True)
        await sample(conn, t0 - 50 * MIN, 0.2)
        await sample(conn, t0 - 45 * MIN, 0.0, "stale")
        await sample(conn, t0 - 30 * MIN, 0.0)
        await sample(conn, t0 - 21 * MIN, 0.0)
        assert await judge(conn) is None
        await sample(conn, t0 - 10 * MIN, -0.3)
        assert (await judge(conn))["details"]["watts"] == {"fan 1": [0.2, 0.3]}

    scenario(dsn, body)


async def judge_lamps(conn):
    names = [*cov.LAMP_NAMES, *(f"{lamp}_intent" for lamp in cov.LAMP_NAMES)]
    return cov.lamps_alert(await conn.fetch(cov.LAMPS_SQL, names))


def test_lamps_are_judged_against_the_command_that_stands(dsn):
    async def body(conn, t0):
        for lamp in cov.LAMP_NAMES:
            await edge(conn, t0 - 90 * MIN, f"{lamp}_intent", True)
            await edge(conn, t0 - 85 * MIN, lamp, True)
            await edge(conn, t0 - 25 * MIN, f"{lamp}_intent", False)
            await edge(conn, t0 - 21 * MIN, lamp, True)
        # The controller repeats its command after a reconnect: that is no new command.
        await edge(conn, t0 - 6 * MIN, "grow_light_main_intent", False)
        assert await judge_lamps(conn) is None
        await edge(conn, t0 - 5 * MIN, "grow_light_main", True)
        await edge(conn, t0 - 5 * MIN, "grow_light_grow", False)
        assert (await judge_lamps(conn))["details"] == {"still": {"main lights": "on"}, "unread": []}
        # It followed; what a person switches afterwards is no fault.
        await edge(conn, t0 - 4 * MIN, "grow_light_main", False)
        await edge(conn, t0 - 2 * MIN, "grow_light_main", True)
        assert await judge_lamps(conn) is None

    scenario(dsn, body)


def test_lamps_without_a_command_in_two_days_are_still_missed(dsn):
    async def body(conn, t0):
        for lamp in cov.LAMP_NAMES:
            await edge(conn, t0 - 240 * MIN, lamp, False)
        assert (await judge_lamps(conn))["details"] == {"still": {}, "unread": ["main lights", "grow lights"]}
        for lamp in cov.LAMP_NAMES:
            await edge(conn, t0 - MIN, lamp, False)
        assert await judge_lamps(conn) is None

    scenario(dsn, body)


async def relay_run(conn, start, minutes, equipment="fog"):
    await edge(conn, start, equipment, True)
    await edge(conn, start + minutes * MIN, equipment, False)


async def yesterday_noon(conn):
    return await conn.fetchval(
        "SELECT (date_trunc('day', now() AT TIME ZONE 'America/Denver') - interval '12 hours') "
        "AT TIME ZONE 'America/Denver'"
    )


async def judge_fog_water(conn):
    return cov.fog_without_water_alert(await conn.fetchrow(cov.FOG_WATER_SQL))


def test_fog_water_of_each_run_and_a_late_gallon(dsn):
    async def body(conn, t0):
        noon = await yesterday_noon(conn)
        before = noon - 24 * 60 * MIN
        await controller_rows(conn, before - 5 * MIN, before + 60 * MIN)
        await relay_run(conn, before, 2)
        assert await judge_fog_water(conn) is None
        await relay_run(conn, before + 20 * MIN, 5)
        env = await judge_fog_water(conn)
        assert env["details"]["minutes"] == 7.0 and env["details"]["gallons"] == 0.0

        # The next day the link goes down 2 minutes into a run. Its duration is unknown.
        await controller_rows(conn, noon - 5 * MIN, noon + 2 * MIN)
        await edge(conn, noon, "fog", True)
        assert (await judge_fog_water(conn))["details"]["gallons"] is None

        # The run was a long one, and its first gallon counts a minute after it.
        await controller_rows(conn, noon + 3 * MIN, noon + 12 * MIN)
        await controller_rows(conn, noon + 13 * MIN, noon + 15 * MIN, 1.0)
        await edge(conn, noon + 12 * MIN, "fog", False)
        assert (await judge_fog_water(conn)) is None
        # A later dry run cannot borrow the gallon.
        await controller_rows(conn, noon + 16 * MIN, noon + 35 * MIN, 1.0)
        await relay_run(conn, noon + 20 * MIN, 7)
        assert (await judge_fog_water(conn))["details"]["gallons"] == 0

    scenario(dsn, body)


def test_adjacent_water_and_a_counter_restart_do_not_hide_a_dry_fogger(dsn):
    async def body(conn, t0):
        noon = await yesterday_noon(conn)
        await relay_run(conn, noon - 2 * MIN, 1, "mister_center")
        await relay_run(conn, noon, 7)
        await controller_rows(conn, noon - MIN, noon + 7 * MIN, 500.0)
        assert (await judge_fog_water(conn))["details"]["gallons"] == 0
        await relay_run(conn, noon + 8 * MIN, 2)
        await controller_rows(conn, noon + 8 * MIN, noon + 8 * MIN, 500.0)
        await controller_rows(conn, noon + 9 * MIN, noon + 12 * MIN, 0.0)
        assert (await judge_fog_water(conn))["details"]["gallons"] is None

    scenario(dsn, body)


def test_fog_stalls_after_one_gallon_and_a_rise_shared_with_a_mister_is_normal(dsn):
    async def body(conn, t0):
        noon = await yesterday_noon(conn)
        await relay_run(conn, noon, 60)
        assert "cannot be measured" in (await judge_fog_water(conn))["message"]
        await controller_rows(conn, noon - MIN, noon)
        await controller_rows(conn, noon + MIN, noon + 62 * MIN, 1.0)
        assert (await judge_fog_water(conn))["details"]["gallons"] == 0
        await relay_run(conn, noon + 70 * MIN, 10)
        await controller_rows(conn, noon + 69 * MIN, noon + 74 * MIN, 1.0)
        await controller_rows(conn, noon + 75 * MIN, noon + 82 * MIN, 3.0)
        assert await judge_fog_water(conn) is None
        await relay_run(conn, noon + 73 * MIN, 1, "mister_center")
        assert await judge_fog_water(conn) is None
        # A counter that stays flat although a mister ran as well is a warning.
        await relay_run(conn, noon + 90 * MIN, 10)
        await relay_run(conn, noon + 93 * MIN, 1, "mister_center")
        await controller_rows(conn, noon + 89 * MIN, noon + 102 * MIN, 3.0)
        assert (await judge_fog_water(conn))["details"]["gallons"] == 0

    scenario(dsn, body)


def test_fog_replays_the_sixty_day_distribution_through_the_meter_query(dsn):
    # Synthetic edges and counter samples reconstructed from the 60-day histogram, not customer rows.
    groups = [
        # shared, minutes, counts by gallons (1, 2, ...)
        (False, 2, [46, 181, 6]),
        (False, 3, [0, 1, 5]),
        (True, 2, [16, 149, 51, 4]),
        (True, 3, [0, 2, 22, 5, 1]),
        (True, 4, [0, 0, 0, 4]),
    ]

    async def body(conn, t0):
        # Replay one specimen of each class through the real SQL and weight its result by frequency.
        at = await yesterday_noon(conn)
        checked = warnings = 0
        for shared, minutes, counts in [*groups, (False, 7, [1])]:
            for gallons, count in enumerate(counts, 1):
                if not count:
                    continue
                at += 20 * MIN
                await relay_run(conn, at, minutes)
                if shared:
                    await relay_run(conn, at - 2 * MIN, 1, "mister_center")
                await controller_rows(conn, at - MIN, at, 0.0)
                if minutes != 7:  # the single gap
                    await controller_rows(conn, at + MIN, at + (minutes + 2) * MIN, float(gallons))
                row = await conn.fetchrow(cov.FOG_WATER_SQL)
                assert row["minutes"] == minutes
                assert row["gallons"] == (None if minutes == 7 else gallons)
                checked += count
                if cov.fog_without_water_alert(row):
                    warnings += count
        assert (checked, warnings) == (494, 1)

    scenario(dsn, body)


def test_low_flow_quantization_and_flat_minutes_across_runs(dsn):
    async def body(conn, t0):
        start = await yesterday_noon(conn)
        for i in range(8):
            at = start + i * 10 * MIN
            await relay_run(conn, at, 2)
            # At 0.29 gpm the whole-gallon meter can legitimately miss a two-minute pulse.
            await controller_rows(conn, at - MIN, at, float(int(i * 0.58)))
            await controller_rows(conn, at + MIN, at + 4 * MIN, float(int((i + 1) * 0.58)))
            assert await judge_fog_water(conn) is None
        for i in range(4):
            at = start + (8 + i) * 10 * MIN
            await relay_run(conn, at, 2)
            await controller_rows(conn, at - MIN, at + 4 * MIN, 4.0)
            env = await judge_fog_water(conn)
            # The last run above moved the counter from 4.06 to 4.64 gallons, so it reads flat too and is the first of four.
            if i < 2:
                assert env is None
            else:
                assert env["details"]["gallons"] == 0 and env["details"]["minutes"] == 8

    scenario(dsn, body)


def test_daily_record_and_compliance_for_yesterday(dsn):
    async def body(conn, t0):
        row = await conn.fetchrow(cov.DAILY_RECORD_SQL)
        assert row["record"] is False and row["compliance"] is False
        await conn.execute(
            "INSERT INTO daily_band_compliance (date) VALUES ((now() AT TIME ZONE 'America/Denver')::date - 1)"
        )
        row = await conn.fetchrow(cov.DAILY_RECORD_SQL)
        assert row["compliance"] is True and row["record"] is False

    scenario(dsn, body)


def test_temp_band_and_relay_starts(dsn):
    async def body(conn, t0):
        for m in range(60):
            await conn.execute("INSERT INTO climate (ts, temp_avg) VALUES ($1, 64.0)", t0 - m * MIN)
        row = await conn.fetchrow(cov.TEMP_BAND_SQL, cov.TEMP_BAND_MARGIN_F)
        assert row["total"] == 60 and cov.temp_band_alert(row)["details"]["side"] == "cold"

        await edge(conn, t0 - 69 * MIN, "heat1", False)
        for i in range(13):
            await edge(conn, t0 - (58 - 4 * i) * MIN, "heat1", True)
            await edge(conn, t0 - (56 - 4 * i) * MIN, "heat1", False)
        rows = await conn.fetch(cov.RELAY_STARTS_SQL, sorted(cov.RELAY_START_LIMITS))
        assert {r["equipment"]: r["starts"] for r in rows} == {"heat1": 13}
        assert cov.relay_starts_alert(rows)["details"]["starts"] == {"heat1": 13}

    scenario(dsn, body)
