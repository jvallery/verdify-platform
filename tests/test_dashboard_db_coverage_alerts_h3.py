"""The SQL of the coverage alerts on production's schema, as the ingestor's login: the law, the reviewer, utilities,
probes, the furnace, reboots and the relay counters, and the daily review's count of restarts.

Each query runs as the service runs it, and its rows go to the pure function that judges them. Every row is placed
relative to the server's now().
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import campaign_schema as campaign
import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

from tasks import coverage_alerts as cov  # noqa: E402
from tasks import heartbeat  # noqa: E402

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

MIN = timedelta(minutes=1)
YESTERDAY = "(now() AT TIME ZONE 'America/Denver')::date - 1"


def scenario(dsn, body):
    """Run ``body(conn, ingestor, t0)`` on emptied tables: the owner, the service's login and the server's now()."""

    async def run():
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        ingestor = await asyncpg.connect(dsn, user="verdify_ingestor_runtime_login")
        try:
            await campaign.empty(conn)
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            for series, value in {"temp_low": 58.0, "temp_high": 80.0, "vpd_low": 0.6, "vpd_high": 1.2}.items():
                await anchors(conn, series, value)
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


async def state(conn, ts, entity, value):
    await conn.execute("INSERT INTO system_state (ts, entity, value) VALUES ($1, $2, $3)", ts, entity, value)


async def change(conn, ts, parameter, value, source, confirmed_at=None):
    await conn.execute(
        "INSERT INTO setpoint_changes (ts, parameter, value, source, confirmed_at) VALUES ($1, $2, $3, $4, $5)",
        ts,
        parameter,
        value,
        source,
        confirmed_at,
    )


def test_reviewer_write_is_judged_after_the_first_counters_row_plus_the_grace_as_the_ingestor_role(campaign_dsn):
    """The cutover is release 3's first ingestor_counters row plus 10 min."""

    async def body(conn, ingestor, t0):
        await change(conn, t0 - 70 * MIN, "vpd_high", 1.1, "plan")  # the release 2 dispatcher
        row = await ingestor.fetchrow(cov.REVIEWER_WRITE_SQL)
        assert row["cutover"] is None and cov.reviewer_write_alert(row) is None  # before release 3: nothing
        await state(conn, t0 - 60 * MIN, "ingestor_counters", '{"v":1,"rc":0,"pr":0}')
        await state(conn, t0 - 59 * MIN, "ingestor_counters", '{"v":1,"rc":1,"pr":0}')
        await change(conn, t0 - 55 * MIN, "temp_high", 80.0, "plan")  # inside the 10 min grace
        await change(conn, t0 - 5 * MIN, "vpd_high", 1.2, "iris")
        await change(conn, t0 - 3 * MIN, "fan_stage", 2.0, "band")
        await change(conn, t0 - 2 * MIN, "outdoor_staleness_max_s", 660.0, "manual")
        row = await ingestor.fetchrow(cov.REVIEWER_WRITE_SQL)
        assert row["cutover"] == t0 - 50 * MIN
        env = cov.reviewer_write_alert(row)
        assert env["severity"] == "critical" and env["details"]["rows"] == 1
        assert env["details"]["sources"] == ["iris"] and env["details"]["parameters"] == ["vpd_high"]
        await conn.execute("DELETE FROM setpoint_changes WHERE source = 'iris'")
        assert cov.reviewer_write_alert(await ingestor.fetchrow(cov.REVIEWER_WRITE_SQL)) is None

    scenario(campaign_dsn, body)


def test_law_state_stale_needs_the_law_installed_and_the_controller_connected(campaign_dsn):
    async def body(conn, ingestor, t0):
        diag = "INSERT INTO diagnostics (ts, uptime_s, firmware_version) VALUES ($1, $2, $3)"
        await conn.execute(diag, t0 - 30 * MIN, 1800.0, "law-1")
        await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, 3600)", t0 - MIN)
        assert cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL)) is None  # law firmware never seen
        await state(conn, t0 - 5 * MIN, "climate_law_state", '{"v":1,"l":0}')
        env = cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL))
        assert env is not None and 290 < env["details"]["age_s"] < 310
        await conn.execute(diag, t0 - 40 * MIN, 9000.0, "pre-law")  # ran before the law build
        await conn.execute(diag, t0 - 2 * MIN, 400.0, "pre-law")  # rolled back to a build without the law
        assert cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL)) is None
        await conn.execute(diag, t0 - 90 * timedelta(seconds=1), 500.0, "law-1")
        assert cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL)) is not None  # the law build is back
        await state(conn, t0 - MIN, "climate_law_state", '{"v":1,"l":0}')
        assert cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL)) is None

    scenario(campaign_dsn, body)


def test_law_state_stale_raises_for_a_new_build_that_publishes_no_law_record(campaign_dsn):
    # #1734 C-2: a build first reported after the newest law record is judged once its uptime grace is over.
    async def body(conn, ingestor, t0):
        diag = "INSERT INTO diagnostics (ts, uptime_s, firmware_version) VALUES ($1, $2, $3)"
        await conn.execute(diag, t0 - 30 * MIN, 1800.0, "law-1")
        await state(conn, t0 - 20 * MIN, "climate_law_state", '{"v":1,"l":0}')
        await conn.execute(diag, t0 - 10 * MIN, 30.0, "law-2")  # flashed; it never publishes a law record
        await conn.execute(diag, t0 - MIN, 200.0, "law-2")
        assert cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL)) is None  # inside the 240 s uptime grace
        await conn.execute(diag, t0 - 30 * timedelta(seconds=1), 600.0, "law-2")
        env = cov.law_state_alert(await ingestor.fetchrow(cov.LAW_STATE_SQL))
        assert env is not None and env["alert_type"] == "law_state_stale" and env["details"]["uptime_s"] == 600.0

    scenario(campaign_dsn, body)


def test_wetting_below_the_band_reads_relays_held_and_every_vpd_row(campaign_dsn):
    async def body(conn, ingestor, t0):
        await conn.execute("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'fog', true)", t0 - 8 * MIN)
        for m in range(5):
            await conn.execute("INSERT INTO climate (ts, vpd_avg) VALUES ($1, 0.45)", t0 - m * MIN)
        row = await ingestor.fetchrow(cov.WETTING_SQL, cov.WETTING_RELAYS, cov.WETTING_HELD_S)
        assert cov.wetting_alert(row)["details"]["relays"] == ["fog"]
        await conn.execute("INSERT INTO climate (ts, vpd_avg) VALUES ($1, 0.7)", t0 - 30 * timedelta(seconds=1))
        assert (
            cov.wetting_alert(await ingestor.fetchrow(cov.WETTING_SQL, cov.WETTING_RELAYS, cov.WETTING_HELD_S)) is None
        )

    scenario(campaign_dsn, body)


def test_counter_reads_and_a_restart(campaign_dsn):
    async def body(conn, ingestor, t0):
        for m, h1 in ((20, 10), (15, 12), (10, 3)):
            await state(conn, t0 - m * MIN, "relay_counters", json.dumps({"v": 1, "h1": h1}))
        await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, 5000)", t0 - 9 * MIN)
        boots = await ingestor.fetch(cov._BOOTS_SQL)
        rows = await ingestor.fetch(cov.RELAY_COUNTERS_SQL)
        assert cov.relay_counters_alert(rows, boots)["details"]["backsteps"] == {"h1": [12, 3]}
        await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, 200)", t0 - 8 * MIN)
        assert cov.relay_counters_alert(rows, await ingestor.fetch(cov._BOOTS_SQL)) is None

        await state(conn, t0 - 4 * MIN, "climate_drying_meter", json.dumps({"v": 1, "s": 50}))
        rows = await ingestor.fetch(cov.DRYING_SQL)
        assert {r["entity"] for r in rows} == {"climate_drying_meter"}

    scenario(campaign_dsn, body)


def test_utilities_drying_refusal_probes_and_owner_held(campaign_dsn):
    async def body(conn, ingestor, t0):
        for d in range(2, 22):
            await conn.execute(
                f"INSERT INTO daily_record (date, complete, kwh_metered_24h, therms_est, water_gal, "
                f"meter_coverage_pct, drying_s, drying_runs, furnace_starts_after_drying) "
                f"VALUES ({YESTERDAY} - {d - 1}, true, 20, 2.0, 100, 99, 0, 0, 0)"
            )
        await conn.execute(
            "INSERT INTO daily_record (date, complete, kwh_metered_24h, therms_est, water_gal, meter_coverage_pct, "
            f"drying_s, drying_runs, furnace_starts_after_drying) VALUES ({YESTERDAY}, true, 21, 9.0, 90, 60, 0, 0, 0)"
        )
        rows = await ingestor.fetch(cov.UTILITY_SQL)
        assert len(rows) == 21 and rows[-1]["date"] == rows[-1]["yesterday"]
        # Exercise both sides of the Denver time gate regardless of the runner clock.
        assert cov.utility_alert([dict(row, after_six=False) for row in rows]) is None
        env = cov.utility_alert([dict(row, after_six=True) for row in rows])
        assert env["details"]["over"] == {"gas_therm": [9.0, 3.0]} and env["details"]["meter_coverage_pct"] == 60

        day_start = await conn.fetchval(f"SELECT ({YESTERDAY})::timestamp AT TIME ZONE 'America/Denver'")
        for i in range(61):
            await state(conn, day_start + i * MIN, "climate_law_state", '{"v":1,"l":64,"dr":"cost"}')
        await state(conn, day_start + 70 * MIN, "climate_law_state", '{"v":1,"l":0,"dr":"none"}')
        row = await ingestor.fetchrow(cov.DRYING_REFUSED_SQL)
        assert (row["wanted"], row["cost"]) == (61, 61) and cov.drying_refused_alert(row) is not None

        for m in range(90):
            await conn.execute(
                "INSERT INTO climate (ts, temp_north, temp_south, temp_east, temp_west) VALUES ($1, 70, 70.5, 71, 83)",
                t0 - m * MIN,
            )
        assert cov.probes_alert(await ingestor.fetch(cov.PROBES_SQL))["details"]["off_median"] == ["temp_west"]

        await change(conn, t0 - 3 * 24 * 60 * MIN, "outdoor_staleness_max_s", 660.0, "manual", t0 - 3 * 24 * 60 * MIN)
        await change(
            conn, t0 - 60 * MIN, "outdoor_staleness_max_s", 660.0, "esp32"
        )  # observations are not desired rows
        snap = "INSERT INTO setpoint_snapshot (ts, parameter, value) VALUES ($1, 'outdoor_staleness_max_s', $2)"
        # readbacks stored on change (ALERTS-3): the held value, then one differing readback 40 minutes ago
        await conn.execute(snap, t0 - 2 * 24 * 60 * MIN, 660.0)
        await conn.execute(snap, t0 - 10 * MIN, 660.0)
        await conn.execute(snap, t0 - 5 * MIN, 600.0)
        assert cov.owner_held_alert(await ingestor.fetch(cov.OWNER_HELD_SQL)) is None  # differing for 5 minutes only
        await conn.execute("DELETE FROM setpoint_snapshot WHERE ts > $1", t0 - 60 * MIN)
        await conn.execute(snap, t0 - 40 * MIN, 600.0)
        rows = await ingestor.fetch(cov.OWNER_HELD_SQL)
        assert cov.owner_held_alert(rows)["details"]["changed"] == {"outdoor_staleness_max_s": [660.0, 600.0]}
        await change(conn, t0 - 20 * MIN, "outdoor_staleness_max_s", 600.0, "band", t0 - 19 * MIN)
        assert (
            cov.owner_held_alert(await ingestor.fetch(cov.OWNER_HELD_SQL)) is None
        )  # newest desired is not the owner's

    scenario(campaign_dsn, body)


def test_safeguard_two_reads_outdoor_source_probe_count_and_wall_columns(campaign_dsn):
    async def body(conn, ingestor, t0):
        # Before the phase 2 flash: no outdoor_source row, so nothing opens.
        assert cov.outdoor_blind_alert(await ingestor.fetchrow(cov.OUTDOOR_BLIND_SQL)) is None
        for m in (25, 20, 15, 10, 5, 1):
            await state(conn, t0 - m * MIN, "outdoor_source", "intake" if m >= 20 else "none")
        for m in range(1, 10):
            await conn.execute("INSERT INTO diagnostics (ts, active_probe_count) VALUES ($1, 3)", t0 - m * MIN)
            await conn.execute("INSERT INTO climate (ts, temp_north, temp_case) VALUES ($1, 70, 71)", t0 - m * MIN)
        env = cov.outdoor_blind_alert(await ingestor.fetchrow(cov.OUTDOOR_BLIND_SQL))
        assert env["severity"] == "critical" and env["details"]["fewest_wall_probes"] == 3
        assert 890 < env["details"]["none_s"] < 960
        # One diagnostics row in the window with all four walls valid: not held, no page.
        await conn.execute(
            "INSERT INTO diagnostics (ts, active_probe_count) VALUES ($1, 4)", t0 - 30 * timedelta(seconds=1)
        )
        assert cov.outdoor_blind_alert(await ingestor.fetchrow(cov.OUTDOOR_BLIND_SQL)) is None
        # The intake leg: intake 25 and 20 minutes ago, then none, so no intake warning.
        assert cov.intake_only_alert(await ingestor.fetchrow(cov.INTAKE_ONLY_SQL)) is None

    scenario(campaign_dsn, body)


def test_intake_only_after_half_an_hour_and_not_on_a_stale_row(campaign_dsn):
    async def body(conn, ingestor, t0):
        for m in (40, 35, 30, 25, 20, 15, 10, 5):
            await state(conn, t0 - m * MIN, "outdoor_source", "intake")
        await state(conn, t0 - 45 * MIN, "outdoor_source", "station")
        env = cov.intake_only_alert(await ingestor.fetchrow(cov.INTAKE_ONLY_SQL))
        assert env["severity"] == "warning" and 2390 < env["details"]["intake_s"] < 2460
        await conn.execute("DELETE FROM system_state WHERE ts > $1", t0 - 12 * MIN)  # receipts stopped: a reconnect
        assert cov.intake_only_alert(await ingestor.fetchrow(cov.INTAKE_ONLY_SQL)) is None

    scenario(campaign_dsn, body)


def test_furnace_saturation_integrates_heat2_from_the_row_before_the_hour(campaign_dsn):
    async def body(conn, ingestor, t0):
        heat = "INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'heat2', $2)"
        for m in range(1, 10):
            await conn.execute("INSERT INTO climate (ts, temp_avg) VALUES ($1, 56.0)", t0 - m * MIN)
        await conn.execute(heat, t0 - 30 * MIN, True)  # no row before the hour: state unknown
        assert cov.furnace_alert(await ingestor.fetchrow(cov.FURNACE_SQL)) is None
        await conn.execute(heat, t0 - 90 * MIN, True)
        await conn.execute(heat, t0 - 40 * MIN, False)
        await conn.execute(heat, t0 - 37 * MIN, True)  # off 3 of 60 minutes
        row = await ingestor.fetchrow(cov.FURNACE_SQL)
        env = cov.furnace_alert(row)
        assert env["severity"] == "warning" and 0.94 < env["details"]["on_fraction"] < 0.96
        assert env["details"]["band_low_f"] == 58.0
        await conn.execute(heat, t0 - 20 * MIN, False)
        await conn.execute(heat, t0 - 10 * MIN, True)  # off 13 of 60 minutes
        assert cov.furnace_alert(await ingestor.fetchrow(cov.FURNACE_SQL)) is None

    scenario(campaign_dsn, body)


def test_furnace_on_for_a_whole_hour_reads_the_outdoor_mean(campaign_dsn):
    async def body(conn, ingestor, t0):
        sql = "INSERT INTO climate (ts, temp_avg, outdoor_temp_f) VALUES ($1, 60.5, $2)"
        for m in range(1, 60):
            await conn.execute(sql, t0 - m * MIN, 34.0 if m % 2 else 36.0)
        await conn.execute(
            "INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'heat2', true)", t0 - 90 * MIN
        )
        # Nobody has said where the outdoor temperature comes from: it does not count.
        assert cov.furnace_alert(await ingestor.fetchrow(cov.FURNACE_SQL)) is None
        await state(conn, t0 - 50 * MIN, "outdoor_source", "station")
        await state(conn, t0 - 5 * MIN, "outdoor_source", "station")
        env = cov.furnace_alert(await ingestor.fetchrow(cov.FURNACE_SQL))
        assert env["severity"] == "warning" and env["details"]["on_fraction"] == 1.0
        assert 34.9 < env["details"]["outdoor_f"] < 35.1
        # The station was silent for a part of the hour: the controller repeated an old value.
        await state(conn, t0 - 30 * MIN, "outdoor_source", "intake")
        assert cov.furnace_alert(await ingestor.fetchrow(cov.FURNACE_SQL)) is None

    scenario(campaign_dsn, body)


DIAGNOSTICS = """INSERT INTO diagnostics (ts, uptime_s, firmware_version, reset_reason, restart_count)
VALUES ($1, $2, $3, $4, $5)"""


def test_reboot_sql_finds_restarts_and_the_versions_around_them(campaign_dsn):
    async def body(conn, ingestor, t0):
        # running on v1 for hours, a flash to v2 70 minutes ago (outside the window)
        await conn.execute(DIAGNOSTICS, t0 - 100 * MIN, 50000.0, "v1", "Power-on", 4)
        await conn.execute(DIAGNOSTICS, t0 - 69 * MIN, 30.0, "v2", "Software reset", 5)
        await conn.execute(DIAGNOSTICS, t0 - 41 * MIN, 1700.0, "v2", None, 5)
        # a same-version restart 40 minutes ago (uptime 20 s), reported with its reason
        await conn.execute(DIAGNOSTICS, t0 - 40 * MIN, 20.0, None, None, 6)
        await conn.execute(DIAGNOSTICS, t0 - 39 * MIN, 80.0, "v2", "Task WDT", 6)
        # a new connection reports a running time before the count
        await conn.execute(DIAGNOSTICS, t0 - 3 * MIN, 2240.0, None, None, None)
        await conn.execute(DIAGNOSTICS, t0 - 2 * MIN, 2300.0, None, None, 6)
        rows = await ingestor.fetch(cov.REBOOT_SQL, cov.REBOOT_WINDOW_MIN)
        assert len(rows) == 1 and rows[0]["fw_before"] == "v2" and rows[0]["fw_after"] == "v2"
        env = cov.reboot_alert(rows)
        assert env["severity"] == "warning" and env["details"]["reset_reason"] == "Task WDT"

    scenario(campaign_dsn, body)


def test_reboot_sql_counts_every_step_of_the_count_however_long_the_silence(campaign_dsn):
    async def body(conn, ingestor, t0):
        async def alert(count, uptime=963.0, version="v2"):
            await conn.execute("DELETE FROM diagnostics WHERE ts > $1", t0 - 60 * MIN)
            await conn.execute(DIAGNOSTICS, t0 - 2 * MIN, uptime, version, "Power-on", count)
            return cov.reboot_alert(await ingestor.fetch(cov.REBOOT_SQL, cov.REBOOT_WINDOW_MIN))

        # as on 28 November 2026: silent for 11,924 s, and running for 963 s when it came back
        await conn.execute(DIAGNOSTICS, t0 - 2 * MIN - timedelta(seconds=11924), 50000.0, "v2", None, 5)
        assert (await alert(6))["details"] == {
            "uptime_s": 963.0,
            "reset_reason": "Power-on",
            "restarts_60m": 1,
            "firmware_version": "v2",
        }
        assert (await alert(8))["severity"] == "critical"  # three restarts behind one silence
        assert await alert(5, uptime=61924.0) is None  # silent, not restarted
        assert await alert(6, version="v3") is None  # a flash
        # the count starts again when its storage is erased and is 0 when it cannot be stored: one restart each
        assert (await alert(1))["details"]["restarts_60m"] == 1
        assert (await alert(0))["details"]["restarts_60m"] == 1
        await conn.execute("UPDATE diagnostics SET restart_count = 0 WHERE ts < $1", t0 - 60 * MIN)
        assert (await alert(6))["details"]["restarts_60m"] == 1

    scenario(campaign_dsn, body)


def test_reboot_sql_sees_the_restarts_that_the_count_does_not_show(campaign_dsn):
    async def body(conn, ingestor, t0):
        for minutes_ago, uptime in (
            (70, 50000.0),
            (50, 40.0),  # the running time fell
            (49, 35.0),  # and fell again, within a minute
            (30, 600.0),  # it rose, but the silence was longer
            (29, 660.0),  # running on
        ):
            await conn.execute(DIAGNOSTICS, t0 - minutes_ago * MIN, uptime, "v2", "Software reset", 0)
        for count in (0, 1):  # it cannot be stored, or its storage is erased at every start
            await conn.execute("UPDATE diagnostics SET restart_count = $1", count)
            env = cov.reboot_alert(await ingestor.fetch(cov.REBOOT_SQL, cov.REBOOT_WINDOW_MIN))
            assert env["severity"] == "critical" and env["details"]["restarts_60m"] == 3

    scenario(campaign_dsn, body)


def test_the_daily_review_counts_a_restart_in_a_silence_over_midnight_on_the_day_it_is_reported(campaign_dsn):
    async def body(conn, ingestor, t0):
        await conn.execute(
            "INSERT INTO daily_record (date, complete, drying_s, drying_runs, furnace_starts_after_drying) "
            "SELECT date '2026-12-07' + i, true, 0, 0, 0 FROM generate_series(0, 4) AS i"
        )
        for at, count in (
            ("2026-12-07 12:00", 5),  # the first count there is
            ("2026-12-08 12:00", 5),
            ("2026-12-08 13:00", 6),
            ("2026-12-08 23:30", 6),
            ("2026-12-09 00:30", 8),  # silent over midnight, two restarts
            ("2026-12-10 12:00", 1),  # the storage was erased: a restart, but the count gives 0; no report on the 11th
        ):
            await conn.execute(
                "INSERT INTO diagnostics (ts, restart_count) VALUES ($1::text::timestamp AT TIME ZONE 'America/Denver', $2)",
                at,
                count,
            )
        rows = await ingestor.fetch(heartbeat._REVIEW_RECORD_SQL, date(2026, 12, 7), date(2026, 12, 11))
        assert [row["controller_restarts"] for row in reversed(rows)] == [0, 1, 2, 0, None]

    scenario(campaign_dsn, body)


def test_law_band_sql_reads_the_newest_three_records_against_the_band_at_their_time(campaign_dsn):
    async def body(conn, ingestor, t0):
        assert cov.law_band_alert(await ingestor.fetch(cov.LAW_BAND_SQL)) == (None, False)
        # Two edges a quarter of a day apart, so at every hour at least one of them moves from minute to minute.
        await conn.execute("DELETE FROM crop_band_anchors WHERE series IN ('temp_low', 'temp_high')")
        await anchors(conn, "temp_low", 70.0, 60.0, 50.0, 60.0)
        await anchors(conn, "temp_high", 80.0, 90.0, 80.0, 70.0)

        async def law_record(age, temp_off=0.0):
            low, high, *vpd = await conn.fetchrow(
                "SELECT temp_low, temp_high, vpd_low, vpd_high FROM fn_band_setpoints($1)", t0 - age
            )
            await state(
                conn, t0 - age, "climate_law_state", json.dumps({"v": 1, "l": 0, "b": [low, high + temp_off, *vpd]})
            )
            return low, high

        expected = [await law_record(minutes * MIN) for minutes in (1, 2, 3, 20)]  # the last is outside the window
        rows = await ingestor.fetch(cov.LAW_BAND_SQL)
        assert [(r["temp_low"], r["temp_high"]) for r in rows] == expected[:3] and len(set(expected)) == 4
        assert cov.law_band_alert(rows) == (None, True)
        # the newest record alone is off: one record is not an alert
        newest = await law_record(10 * timedelta(seconds=1), temp_off=-1.5)
        rows = await ingestor.fetch(cov.LAW_BAND_SQL)
        assert len(rows) == 3 and (rows[0]["temp_low"], rows[0]["temp_high"]) == newest
        assert cov.law_band_alert(rows) == (None, True)

    scenario(campaign_dsn, body)


def test_counter_reconcile_sql_reads_yesterdays_complete_rows(campaign_dsn):
    async def body(conn, ingestor, t0):
        noon = await conn.fetchval(
            f"SELECT ({YESTERDAY})::timestamp AT TIME ZONE 'America/Denver' + interval '12 hours'"
        )
        # The counters run on: 9 starts of each relay a day.
        for days, starts in ((-1, 9), (-0.1, 12), (0, 18), (1, 27)):
            counters = dict.fromkeys(("h1", "h2", "f1", "f2", "fg", "vt"), starts) | {"v": 1, "f1s": 0, "f2s": 0}
            await state(conn, noon + timedelta(days=days), "relay_counters", json.dumps(counters))
        # Yesterday heat2 has no record; the day before is over, and today is not.
        await conn.execute(
            f"INSERT INTO daily_relay_record (date, equipment, starts, run_s, event_run_s, repaired_runs) "
            f"VALUES ({YESTERDAY}, 'heat1', 3, 0, 0, 0), ({YESTERDAY} - 1, 'fog', 3, 0, 0, 0), "
            f"({YESTERDAY} + 1, 'vent', 3, 0, 0, 0)"
        )
        states = await ingestor.fetch(
            "SELECT equipment, comparison FROM v_relay_counter_reconciliation_daily "
            "WHERE (date, equipment) IN (SELECT date, equipment FROM daily_relay_record) OR equipment = 'heat2' "
            f"AND date = {YESTERDAY} ORDER BY equipment"
        )
        assert [tuple(r) for r in states] == [
            ("fog", "complete"),
            ("heat1", "complete"),
            ("heat2", "no_record"),
            ("vent", "partial"),
        ]
        rows = await ingestor.fetch(cov.COUNTER_RECONCILE_SQL)
        assert [(r["equipment"], r["counter_starts"], r["record_starts"]) for r in rows] == [("heat1", 9, 3)]
        [alert] = cov.counter_mismatch_alerts(rows)
        assert alert["sensor_id"].split(".")[1] == "heat1"

    scenario(campaign_dsn, body)


def test_band_timeline_thresholds(campaign_dsn):
    from band_timeline import assert_thresholds

    async def check(conn, _ingestor, _t0):
        rows = await conn.fetch(
            "SELECT * FROM fn_band_timeline(now()-interval '1 hour', now()+interval '24 hours', interval '1 hour')"
        )
        assert len(rows) == 26
        for row in rows:
            assert_thresholds(row)
        with pytest.raises(AssertionError, match="vpd_dehum_on_below_kpa"):
            assert_thresholds(dict(rows[0], vpd_dehum_on_below_kpa=-1))

    scenario(campaign_dsn, check)
