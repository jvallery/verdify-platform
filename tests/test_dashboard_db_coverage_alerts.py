"""The SQL of the coverage alerts on production's schema, as the ingestor's login: relays, meters, lamps, fog and band.

Each query runs as ``coverage_alerts`` runs it, and its rows go to the pure function that judges them. Every row is
placed relative to the server's now().
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import campaign_schema as campaign
import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

from tasks import alerts  # noqa: E402
from tasks import coverage_alerts as cov  # noqa: E402

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

MIN = timedelta(minutes=1)


def scenario(dsn, body):
    """Run ``body(conn, ingestor, t0)`` on emptied tables: the owner, the service's login and the server's now()."""

    async def run():
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        ingestor = await asyncpg.connect(dsn, user="verdify_ingestor_runtime_login")
        try:
            await campaign.empty(conn)
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            await body(conn, ingestor, await conn.fetchval("SELECT now()"))
        finally:
            await ingestor.close()
            await conn.close()

    asyncio.run(run())


async def anchors(conn, series, sr, sm=None, ss=None, mid=None):
    """The house band's four anchors of one series; one value alone is a band that is flat all day."""
    values = (sr, sr, sr, sr) if sm is None else (sr, sm, ss, mid)
    await conn.executemany(
        "INSERT INTO crop_band_anchors (crop_type, series, anchor, value) VALUES ('house', $1, $2, $3)",
        [(series, anchor, value) for anchor, value in zip(("sr", "sm", "ss", "mid"), values, strict=True)],
    )


async def edge(conn, ts, equipment, state):
    await conn.execute("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, $2, $3)", ts, equipment, state)


async def state(conn, ts, entity, value):
    await conn.execute("INSERT INTO system_state (ts, entity, value) VALUES ($1, $2, $3)", ts, entity, value)


def test_forbidden_pair_reads_the_newest_edge_per_relay(campaign_dsn):
    async def body(conn, ingestor, t0):
        await edge(conn, t0 - 60 * MIN, "vent", False)
        await edge(conn, t0 - 30 * MIN, "vent", True)
        await edge(conn, t0 - 20 * MIN, "heat2", True)
        await edge(conn, t0 - 40 * MIN, "fan1", True)
        await edge(conn, t0 - 35 * MIN, "fan1", False)
        env = cov.forbidden_pair_alert(await ingestor.fetch(cov.FORBIDDEN_PAIR_SQL, cov._PAIR_RELAYS))
        assert env["details"]["pairs"] == ["heat2+vent_open"] and 19 * 60 < env["details"]["held_s"] < 21 * 60
        await edge(conn, t0 - 3 * MIN, "heat2", False)
        assert cov.forbidden_pair_alert(await ingestor.fetch(cov.FORBIDDEN_PAIR_SQL, cov._PAIR_RELAYS)) is None

    scenario(campaign_dsn, body)


def test_relay_chip_down_reads_the_newest_report_and_none_without_one(campaign_dsn):
    async def body(conn, ingestor, t0):
        assert cov.relay_chip_alert(await ingestor.fetchrow(cov.RELAY_CHIPS_SQL)) is None
        await state(conn, t0 - 4 * MIN, "relay_chips", '{"v":1,"down":["0x21"],"failed_passes":[31,0]}')
        env = cov.relay_chip_alert(await ingestor.fetchrow(cov.RELAY_CHIPS_SQL))
        assert env["details"]["down"] == ["0x21"]
        await state(conn, t0 - 1 * MIN, "relay_chips", '{"v":1,"down":[],"failed_passes":[31,0]}')
        assert cov.relay_chip_alert(await ingestor.fetchrow(cov.RELAY_CHIPS_SQL)) is None

    scenario(campaign_dsn, body)


def test_outdoor_source_none_since_the_last_valid_source(campaign_dsn):
    async def body(conn, ingestor, t0):
        await state(conn, t0 - 40 * MIN, "outdoor_source", "station")
        for m in (20, 15, 10, 5, 0):
            await state(conn, t0 - m * MIN, "outdoor_source", "none")
        row = await ingestor.fetchrow(cov.OUTDOOR_SOURCE_SQL)
        assert cov.outdoor_source_alert(row) is not None and 19 * 60 < row["none_age_s"] < 21 * 60
        await state(conn, t0 - 12 * MIN, "outdoor_source", "intake")
        assert cov.outdoor_source_alert(await ingestor.fetchrow(cov.OUTDOOR_SOURCE_SQL)) is None

    scenario(campaign_dsn, body)


def test_case_only_and_boot_stuck_read_climate_diagnostics_and_mode_reason(campaign_dsn):
    async def body(conn, ingestor, t0):
        for m in range(10):
            await conn.execute("INSERT INTO climate (ts, temp_case) VALUES ($1, 71.0)", t0 - m * MIN)
        assert cov.case_only_alert(await ingestor.fetchrow(cov.CASE_ONLY_SQL)) is not None
        await conn.execute("INSERT INTO climate (ts, temp_north, temp_case) VALUES ($1, 70.0, 71.0)", t0 - 2 * MIN)
        assert cov.case_only_alert(await ingestor.fetchrow(cov.CASE_ONLY_SQL)) is None

        await state(conn, t0 - 8 * MIN, "mode_reason", "init")
        await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, 480)", t0 - MIN)
        assert cov.boot_stuck_alert(await ingestor.fetchrow(cov.BOOT_STUCK_SQL)) is not None
        await state(conn, t0 - 2 * MIN, "mode_reason", "law")
        assert cov.boot_stuck_alert(await ingestor.fetchrow(cov.BOOT_STUCK_SQL)) is None

    scenario(campaign_dsn, body)


def test_power_meter_liveness_counts_any_quality_but_unavailable(campaign_dsn):
    async def body(conn, ingestor, t0):
        await conn.execute(
            "INSERT INTO energy (ts, ch0_source_ts, ch0_quality, ch1_source_ts, ch1_quality) VALUES "
            "($1, $1, 'future', $2, 'unavailable')",
            t0 - 2 * MIN,
            t0 - 2 * MIN,
        )
        await conn.execute("INSERT INTO energy (ts, ch1_source_ts, ch1_quality) VALUES ($1, $1, 'ok')", t0 - 50 * MIN)
        env = cov.power_meter_alert(await ingestor.fetchrow(cov.POWER_METER_SQL))
        assert env["details"]["channels"] == ["ch1"]

    scenario(campaign_dsn, body)


async def controller_rows(conn, start, end, gallons=0.0):
    await conn.execute(
        "INSERT INTO climate (ts, water_total_gal) SELECT ts, $3 FROM generate_series($1, $2, interval '1 minute') ts",
        start,
        end,
        gallons,
    )


def test_fan_power_counts_good_samples_between_controller_rows(campaign_dsn):
    async def judge(ingestor):
        return cov.fan_fog_power_alert(await ingestor.fetch(cov.FAN_FOG_SQL, list(cov.FAN_FOG_NAMES)))

    async def sample(conn, ts, watts, quality="ok"):
        await conn.execute("INSERT INTO energy (ts, ch0_power_w, ch0_quality) VALUES ($1, $2, $3)", ts, watts, quality)

    async def body(conn, ingestor, t0):
        await controller_rows(conn, t0 - 60 * MIN, t0 - 31 * MIN)  # then the link is down for 11 minutes
        await controller_rows(conn, t0 - 20 * MIN, t0)
        await edge(conn, t0 - 55 * MIN, "fan1", True)
        await sample(conn, t0 - 50 * MIN, 0.2)
        await sample(conn, t0 - 45 * MIN, 0.0, "stale")
        await sample(conn, t0 - 30 * MIN, 0.0)
        await sample(conn, t0 - 21 * MIN, 0.0)
        assert await judge(ingestor) is None
        await sample(conn, t0 - 10 * MIN, -0.3)
        assert (await judge(ingestor))["details"]["watts"] == {"fan 1": [0.2, 0.3]}

    scenario(campaign_dsn, body)


async def judge_lamps(ingestor):
    names = [*cov.LAMP_NAMES, *(f"{lamp}_intent" for lamp in cov.LAMP_NAMES)]
    return cov.lamps_alert(await ingestor.fetch(cov.LAMPS_SQL, names))


def test_lamps_are_judged_against_the_command_that_stands(campaign_dsn):
    async def body(conn, ingestor, t0):
        for lamp in cov.LAMP_NAMES:
            await edge(conn, t0 - 90 * MIN, f"{lamp}_intent", True)
            await edge(conn, t0 - 85 * MIN, lamp, True)
            await edge(conn, t0 - 25 * MIN, f"{lamp}_intent", False)
            await edge(conn, t0 - 21 * MIN, lamp, True)
        # The controller repeats its command after a reconnect: that is no new command.
        await edge(conn, t0 - 6 * MIN, "grow_light_main_intent", False)
        assert await judge_lamps(ingestor) is None
        await edge(conn, t0 - 5 * MIN, "grow_light_main", True)
        await edge(conn, t0 - 5 * MIN, "grow_light_grow", False)
        assert (await judge_lamps(ingestor))["details"] == {"still": {"main lights": "on"}, "unread": []}
        # It followed; what a person switches afterwards is no fault.
        await edge(conn, t0 - 4 * MIN, "grow_light_main", False)
        await edge(conn, t0 - 2 * MIN, "grow_light_main", True)
        assert await judge_lamps(ingestor) is None

    scenario(campaign_dsn, body)


def test_lamps_without_a_command_in_two_days_are_still_missed(campaign_dsn):
    async def body(conn, ingestor, t0):
        for lamp in cov.LAMP_NAMES:
            await edge(conn, t0 - 240 * MIN, lamp, False)
        assert (await judge_lamps(ingestor))["details"] == {"still": {}, "unread": ["main lights", "grow lights"]}
        for lamp in cov.LAMP_NAMES:
            await edge(conn, t0 - MIN, lamp, False)
        assert await judge_lamps(ingestor) is None

    scenario(campaign_dsn, body)


async def relay_run(conn, start, minutes, equipment="fog"):
    await edge(conn, start, equipment, True)
    await edge(conn, start + minutes * MIN, equipment, False)


async def yesterday_noon(conn):
    return await conn.fetchval(
        "SELECT (date_trunc('day', now() AT TIME ZONE 'America/Denver') - interval '12 hours') "
        "AT TIME ZONE 'America/Denver'"
    )


async def judge_fog_water(ingestor):
    return cov.fog_without_water_alert(await ingestor.fetchrow(cov.FOG_WATER_SQL))


def test_fog_water_of_each_run_and_a_late_gallon(campaign_dsn):
    async def body(conn, ingestor, t0):
        noon = await yesterday_noon(conn)
        before = noon - 24 * 60 * MIN
        await controller_rows(conn, before - 5 * MIN, before + 60 * MIN)
        await relay_run(conn, before, 2)
        assert await judge_fog_water(ingestor) is None
        await relay_run(conn, before + 20 * MIN, 5)
        env = await judge_fog_water(ingestor)
        assert env["details"]["minutes"] == 7.0 and env["details"]["gallons"] == 0.0

        # The next day the link goes down 2 minutes into a run. Its duration is unknown.
        await controller_rows(conn, noon - 5 * MIN, noon + 2 * MIN)
        await edge(conn, noon, "fog", True)
        assert (await judge_fog_water(ingestor))["details"]["gallons"] is None

        # The run was a long one, and its first gallon counts a minute after it.
        await controller_rows(conn, noon + 3 * MIN, noon + 12 * MIN)
        await controller_rows(conn, noon + 13 * MIN, noon + 15 * MIN, 1.0)
        await edge(conn, noon + 12 * MIN, "fog", False)
        assert (await judge_fog_water(ingestor)) is None
        # A later dry run cannot borrow the gallon.
        await controller_rows(conn, noon + 16 * MIN, noon + 35 * MIN, 1.0)
        await relay_run(conn, noon + 20 * MIN, 7)
        assert (await judge_fog_water(ingestor))["details"]["gallons"] == 0

    scenario(campaign_dsn, body)


def test_adjacent_water_and_a_counter_restart_do_not_hide_a_dry_fogger(campaign_dsn):
    async def body(conn, ingestor, t0):
        noon = await yesterday_noon(conn)
        await relay_run(conn, noon - 2 * MIN, 1, "mister_center")
        await relay_run(conn, noon, 7)
        await controller_rows(conn, noon - MIN, noon + 7 * MIN, 500.0)
        assert (await judge_fog_water(ingestor))["details"]["gallons"] == 0
        await relay_run(conn, noon + 8 * MIN, 2)
        await controller_rows(conn, noon + 8 * MIN, noon + 8 * MIN, 500.0)
        await controller_rows(conn, noon + 9 * MIN, noon + 12 * MIN, 0.0)
        assert (await judge_fog_water(ingestor))["details"]["gallons"] is None

    scenario(campaign_dsn, body)


def test_fog_stalls_after_one_gallon_and_a_rise_shared_with_a_mister_is_normal(campaign_dsn):
    async def body(conn, ingestor, t0):
        noon = await yesterday_noon(conn)
        await relay_run(conn, noon, 60)
        assert "cannot be measured" in (await judge_fog_water(ingestor))["message"]
        await controller_rows(conn, noon - MIN, noon)
        await controller_rows(conn, noon + MIN, noon + 62 * MIN, 1.0)
        assert (await judge_fog_water(ingestor))["details"]["gallons"] == 0
        await relay_run(conn, noon + 70 * MIN, 10)
        await controller_rows(conn, noon + 69 * MIN, noon + 74 * MIN, 1.0)
        await controller_rows(conn, noon + 75 * MIN, noon + 82 * MIN, 3.0)
        assert await judge_fog_water(ingestor) is None
        await relay_run(conn, noon + 73 * MIN, 1, "mister_center")
        assert await judge_fog_water(ingestor) is None
        # A counter that stays flat although a mister ran as well is a warning.
        await relay_run(conn, noon + 90 * MIN, 10)
        await relay_run(conn, noon + 93 * MIN, 1, "mister_center")
        await controller_rows(conn, noon + 89 * MIN, noon + 102 * MIN, 3.0)
        assert (await judge_fog_water(ingestor))["details"]["gallons"] == 0

    scenario(campaign_dsn, body)


def test_fog_replays_the_sixty_day_distribution_through_the_meter_query(campaign_dsn):
    # Synthetic edges and counter samples reconstructed from the 60-day histogram, not customer rows.
    groups = [
        # shared, minutes, counts by gallons (1, 2, ...)
        (False, 2, [46, 181, 6]),
        (False, 3, [0, 1, 5]),
        (True, 2, [16, 149, 51, 4]),
        (True, 3, [0, 2, 22, 5, 1]),
        (True, 4, [0, 0, 0, 4]),
    ]

    async def body(conn, ingestor, t0):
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
                row = await ingestor.fetchrow(cov.FOG_WATER_SQL)
                assert row["minutes"] == minutes
                assert row["gallons"] == (None if minutes == 7 else gallons)
                checked += count
                if cov.fog_without_water_alert(row):
                    warnings += count
        assert (checked, warnings) == (494, 1)

    scenario(campaign_dsn, body)


def test_low_flow_quantization_and_flat_minutes_across_runs(campaign_dsn):
    async def body(conn, ingestor, t0):
        start = await yesterday_noon(conn)
        for i in range(8):
            at = start + i * 10 * MIN
            await relay_run(conn, at, 2)
            # At 0.29 gpm the whole-gallon meter can legitimately miss a two-minute pulse.
            await controller_rows(conn, at - MIN, at, float(int(i * 0.58)))
            await controller_rows(conn, at + MIN, at + 4 * MIN, float(int((i + 1) * 0.58)))
            assert await judge_fog_water(ingestor) is None
        for i in range(4):
            at = start + (8 + i) * 10 * MIN
            await relay_run(conn, at, 2)
            await controller_rows(conn, at - MIN, at + 4 * MIN, 4.0)
            env = await judge_fog_water(ingestor)
            # The last run above moved the counter from 4.06 to 4.64 gallons, so it reads flat too and is the first of four.
            if i < 2:
                assert env is None
            else:
                assert env["details"]["gallons"] == 0 and env["details"]["minutes"] == 8

    scenario(campaign_dsn, body)


DENVER = ZoneInfo("America/Denver")


def test_daily_record_and_compliance_for_yesterday(campaign_dsn):
    # The query as it runs, but at a chosen time instead of the server's now().
    sql = cov.DAILY_RECORD_SQL.replace("now()", "$1::timestamptz")

    async def store(conn, table, day, computed_at):
        # Zero or false in every other column that must have a value.
        columns = await conn.fetch(
            "SELECT attname, atttypid::regtype::text AS type FROM pg_attribute WHERE attrelid = $1::regclass "
            "AND attnum > 0 AND NOT attisdropped AND attnotnull AND NOT atthasdef "
            "AND attname NOT IN ('date', 'definition')",
            table,
        )
        values = {c["attname"]: "false" if c["type"] == "boolean" else "0" for c in columns}
        if table == "daily_band_compliance":
            values["definition"] = "'served-band-5m-v1'"
        await conn.execute(f"DELETE FROM {table} WHERE date = $1", day)
        await conn.execute(
            f"INSERT INTO {table} (date, computed_at, {', '.join(values)}) VALUES ($1, $2, {', '.join(values.values())})",
            day,
            computed_at,
        )

    async def body(conn, ingestor, t0):
        row = await ingestor.fetchrow(cov.DAILY_RECORD_SQL)
        assert row["record"] is False and row["compliance"] is False

        # A usual day, and the two on which Denver's offset changes: the day ends at local midnight on each.
        for today in (date(2026, 11, 16), date(2026, 11, 2), date(2026, 3, 9)):
            yesterday, day_end = today - timedelta(days=1), datetime.combine(today, time(0), DENVER)

            async def missing(clock, today=today):
                env = cov.daily_record_alert(await ingestor.fetchrow(sql, datetime.combine(today, clock, DENVER)))
                return env and (env["details"]["missing"], "before the day was over" in env["message"])

            assert await missing(time(5, 59, 59)) is None
            assert await missing(time(6)) == (["record", "compliance"], False)
            for table in ("daily_record", "daily_band_compliance"):
                await store(conn, table, yesterday, day_end)
            assert await missing(time(6)) is None
            for table, name in (("daily_record", "record"), ("daily_band_compliance", "compliance")):
                await store(conn, table, yesterday, day_end - timedelta(seconds=1))
                assert await missing(time(5, 59, 59)) is None
                assert await missing(time(6)) == ([name], True)
                assert await missing(time(23, 59)) == ([name], True)
                await store(conn, table, yesterday, day_end + timedelta(minutes=10))
                assert await missing(time(6)) is None

    scenario(campaign_dsn, body)


def test_temp_band_and_relay_starts(campaign_dsn):
    async def body(conn, ingestor, t0):
        await anchors(conn, "temp_low", 70.0)
        await anchors(conn, "temp_high", 83.0)
        for m in range(60):
            await conn.execute("INSERT INTO climate (ts, temp_avg) VALUES ($1, 64.0)", t0 - m * MIN)
        row = await ingestor.fetchrow(cov.TEMP_BAND_SQL, cov.TEMP_BAND_MARGIN_F)
        assert row["total"] == 60 and cov.temp_band_alert(row)["details"]["side"] == "cold"

        await edge(conn, t0 - 69 * MIN, "heat1", False)
        for i in range(13):
            await edge(conn, t0 - (58 - 4 * i) * MIN, "heat1", True)
            await edge(conn, t0 - (56 - 4 * i) * MIN, "heat1", False)
        rows = await ingestor.fetch(cov.RELAY_STARTS_SQL, sorted(cov.RELAY_START_LIMITS))
        assert {r["equipment"]: r["starts"] for r in rows} == {"heat1": 13}
        assert cov.relay_starts_alert(rows)["details"]["starts"] == {"heat1": 13}

    scenario(campaign_dsn, body)


async def monitor_pass(ingestor):
    """One whole pass of the alert monitor, which writes alert_log as the ingestor's login."""

    class Pool:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield ingestor

    await alerts.alert_monitor(Pool())


async def alert_rows(conn, alert_type):
    return await conn.fetch(
        "SELECT id, severity, disposition, details::jsonb AS details, resolved_at IS NULL AS open FROM alert_log "
        "WHERE alert_type = $1 ORDER BY id",
        alert_type,
    )


CHIP_DOWN = '{"v":1,"down":["0x25"],"failed_passes":[0,31]}'
CHIPS_WELL = '{"v":1,"down":[],"failed_passes":[0,31]}'


def test_stale_relay_evidence_keeps_alert_open(campaign_dsn):
    async def body(conn, ingestor, t0):
        async def open_after_a_pass():
            await monitor_pass(ingestor)
            return [r["open"] for r in await alert_rows(conn, "relay_chip_down")]

        await state(conn, t0 - MIN, "relay_chips", CHIP_DOWN)
        assert await open_after_a_pass() == [True]
        [row] = await alert_rows(conn, "relay_chip_down")
        assert row["severity"] == "critical"
        # The controller goes silent: the last report gets old, and then leaves the hour that is read.
        for age in (15, 90):
            await conn.execute("UPDATE system_state SET ts = $1 WHERE entity = 'relay_chips'", t0 - age * MIN)
            assert await open_after_a_pass() == [True]
        # An old report that all is well proves nothing about now.
        await state(conn, t0 - 15 * MIN, "relay_chips", CHIPS_WELL)
        assert await open_after_a_pass() == [True]
        # Back, and the chip still does not answer: the same row, not a second page.
        await state(conn, t0 - MIN, "relay_chips", CHIP_DOWN)
        assert await open_after_a_pass() == [True]
        assert [r["id"] for r in await alert_rows(conn, "relay_chip_down")] == [row["id"]]
        await state(conn, t0, "relay_chips", CHIPS_WELL)
        assert await open_after_a_pass() == [False]

    scenario(campaign_dsn, body)


def test_a_build_without_the_relay_report_closes_the_alert(campaign_dsn):
    async def body(conn, ingestor, t0):
        async def reports(version, first, last):
            """A diagnostics row a minute from ``first`` to ``last`` minutes ago; the build started 5 minutes earlier."""
            for m in range(first, last - 1, -1):
                await conn.execute(
                    "INSERT INTO diagnostics (ts, uptime_s, firmware_version) VALUES ($1, $2, $3)",
                    t0 - m * MIN,
                    (first + 5 - m) * 60.0,
                    version,
                )

        async def is_open():
            await monitor_pass(ingestor)
            [row] = await alert_rows(conn, "relay_chip_down")
            return row["open"]

        await state(conn, t0 - MIN, "relay_chips", CHIP_DOWN)
        assert await is_open()
        await conn.execute("UPDATE system_state SET ts = $1 WHERE entity = 'relay_chips'", t0 - 60 * MIN)
        # The same build is connected and does not report: nobody knows how the chip is.
        await reports("with", 100, 60)
        await reports("with", 20, 0)
        assert await is_open()
        # Another build that started a moment ago may still report.
        await conn.execute("DELETE FROM diagnostics WHERE ts > $1", t0 - 30 * MIN)
        await reports("without", 4, 0)
        assert await is_open()
        await conn.execute("DELETE FROM diagnostics WHERE ts > $1", t0 - 30 * MIN)
        await reports("without", 20, 0)
        assert not await is_open()

    scenario(campaign_dsn, body)


def test_a_held_light_level_is_judged_against_itself(campaign_dsn):
    async def body(conn, ingestor, t0):
        levels = {"gl_main_lux_threshold": 30000.0, "gl_main_lux_hysteresis": 5000.0}

        async def hold(value_of, ts):
            await conn.executemany(
                "INSERT INTO desired_state (param, value, manual, source, actor, created_at) "
                "VALUES ($1, $2::double precision, $2::double precision IS NOT NULL, 'test', 'test', $3)",
                [(param, value_of(value), ts) for param, value in levels.items()],
            )

        async def device(values, ts):
            await conn.executemany(
                "INSERT INTO setpoint_snapshot (ts, parameter, value) VALUES ($1, $2, $3)",
                [(ts, param, value) for param, value in values.items()],
            )

        async def drift():
            await monitor_pass(ingestor)
            return await alert_rows(conn, "lighting_cfg_threshold_drift")

        policy = {
            "gl_main_lux_threshold": 40000.0,
            "gl_main_lux_hysteresis": 8000.0,
        }
        assert dict(
            await ingestor.fetchrow(
                "SELECT lux_on_threshold::float8 AS on, lux_hysteresis::float8 AS hyst "
                "FROM fn_lighting_circuit_policy(now(), 'vallery') WHERE light_key = 'main'"
            )
        ) == {"on": 40000.0, "hyst": 8000.0}
        await hold(lambda value: value, t0 - 60 * MIN)
        await device(levels, t0 - 50 * MIN)
        assert await drift() == []  # held, and the controller confirms it

        await device(policy, t0 - 40 * MIN)
        [row] = await drift()  # the controller lost the held values
        assert row["open"] and row["severity"] == "critical" and '"desired": 30000.0' in row["details"]
        await device(levels, t0 - 30 * MIN)
        [row] = await drift()
        assert not row["open"]

        # Released a moment ago: the dispatcher is about to send the policy, so nothing opens yet.
        await hold(lambda value: None, t0)
        assert len(await drift()) == 1
        await conn.execute("UPDATE desired_state SET created_at = $1 WHERE value IS NULL", t0 - 20 * MIN)
        assert [r["open"] for r in await drift()] == [False, True]  # it was never sent
        await device(policy, t0)
        assert [r["open"] for r in await drift()] == [False, False]

    scenario(campaign_dsn, body)
