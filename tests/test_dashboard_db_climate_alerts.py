"""The SQL of the setpoint delivery, clock and heater alerts on production's schema, as the ingestor's login.

Each query runs as ``alert_monitor`` runs it, and the rows go to the pure functions that tests/test_climate_alerts_1_3.py
covers without a database. Every row is placed relative to the server's now().
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import timedelta
from pathlib import Path

import campaign_schema as campaign
import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

from tasks import alerts  # noqa: E402

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

MIN = timedelta(minutes=1)
H = timedelta(hours=1)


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


async def request(conn, ts, parameter, value, *, source="band", confirmed_at=None, status="sent"):
    await conn.execute(
        "INSERT INTO setpoint_changes (ts, parameter, value, source, confirmed_at, delivery_status) "
        "VALUES ($1, $2, $3, $4, $5, $6)",
        ts,
        parameter,
        value,
        source,
        confirmed_at,
        "confirmed" if confirmed_at is not None and status == "sent" else status,
    )


async def readbacks(conn, parameter, points):
    await conn.executemany(
        "INSERT INTO setpoint_snapshot (ts, parameter, value) VALUES ($1, $2, $3)",
        [(ts, parameter, value) for ts, value in points],
    )


def every(t0, start, end, step=5 * MIN):
    """Times from t0 - start to t0 - end, every step."""
    out, ts = [], t0 - start
    while ts <= t0 - end:
        out.append(ts)
        ts += step
    return out


async def delivery(ingestor) -> dict[str, float]:
    rows = await ingestor.fetch(alerts._SETPOINT_DELIVERY_SQL, *alerts._setpoint_delivery_args())
    return {row["parameter"]: row["age_s"] for row in rows}


def test_delivery_reads_each_requested_value_against_its_readback(campaign_dsn):
    async def body(conn, ingestor, t0):
        # Not taken: confirmed at 62.4 two hours ago, asked for 67.4 50 minutes ago, still reads 62.4.
        await request(conn, t0 - 2 * H, "temp_low", 62.4, confirmed_at=t0 - 2 * H + MIN)
        await request(conn, t0 - 50 * MIN, "temp_low", 67.4)
        await readbacks(conn, "temp_low", [(ts, 62.4) for ts in every(t0, 2 * H, 1 * MIN)])
        # A moving target re-asked every 10 minutes and never taken: since the first unconfirmed request.
        await request(conn, t0 - 70 * MIN, "dry_cost_limit_kwh_per_kg", 0.9, confirmed_at=t0 - 69 * MIN)
        for minutes, value in ((40, 1.0), (30, 1.01), (20, 1.02), (10, 1.03)):
            await request(conn, t0 - minutes * MIN, "dry_cost_limit_kwh_per_kg", value)
        await readbacks(conn, "dry_cost_limit_kwh_per_kg", [(ts, 0.9) for ts in every(t0, 2 * H, 1 * MIN)])
        # Taken, then lost (a restart reverted it 46 minutes ago): since the first readback that differs.
        await request(conn, t0 - 3 * H, "gl_main_sunset_hour", 20.0, confirmed_at=t0 - 3 * H + MIN)
        await readbacks(
            conn,
            "gl_main_sunset_hour",
            [(ts, 20.0 if ts < t0 - 46 * MIN else 19.0) for ts in every(t0, 3 * H, 1 * MIN, step=MIN)],
        )
        # Matches by the confirmation's tolerances: a binary32 readback.
        await request(conn, t0 - 2 * H, "vpd_low", 0.8, confirmed_at=t0 - 2 * H + MIN)
        await readbacks(conn, "vpd_low", [(t0 - MIN, 0.800000011920929)])
        # A superseded newest request is not what the host asks for; an esp32 row is the controller's own.
        await request(conn, t0 - 2 * H, "gl_grow_sunset_hour", 21.0, status="superseded")
        await readbacks(conn, "gl_grow_sunset_hour", [(t0 - MIN, 20.0)])
        await request(conn, t0 - 2 * H, "temp_high", 79.3, confirmed_at=t0 - 2 * H + MIN)
        await request(conn, t0 - 30 * MIN, "temp_high", 95.0, source="esp32", status="observed")
        await readbacks(conn, "temp_high", [(t0 - 20 * MIN, 79.3)])
        # No readback in the last day: not judged here.
        await request(conn, t0 - 3 * H, "fog_escalation_kpa", 0.4)

        ages = await delivery(ingestor)
        assert set(ages) == {"temp_low", "dry_cost_limit_kwh_per_kg", "gl_main_sunset_hour"}
        assert 49 * 60 <= ages["temp_low"] <= 51 * 60
        assert 39 * 60 <= ages["dry_cost_limit_kwh_per_kg"] <= 41 * 60
        assert 44 * 60 <= ages["gl_main_sunset_hour"] <= 47 * 60

        env = alerts._setpoint_delivery_stuck_alert(
            await ingestor.fetch(alerts._SETPOINT_DELIVERY_SQL, *alerts._setpoint_delivery_args())
        )
        assert env["severity"] == "critical" and env["details"]["differing"] == 3

        # Taken now: the readback matches, and nothing differs any more.
        await readbacks(conn, "temp_low", [(t0, 67.4)])
        assert "temp_low" not in await delivery(ingestor)

    scenario(campaign_dsn, body)


def test_delivery_does_not_confirm_adjacent_setting_steps(campaign_dsn):
    async def body(conn, ingestor, t0):
        for name, desired, observed in (
            ("site_pressure_hpa", 840.0, 845.0),
            ("band_temp_low_sm", 72.5, 72.0),
            ("band_vpd_high_sm", 1.51, 1.5),
        ):
            await request(conn, t0 - 20 * MIN, name, desired)
            await readbacks(conn, name, [(t0 - MIN, observed)])
        assert set(await delivery(ingestor)) == {"site_pressure_hpa", "band_temp_low_sm", "band_vpd_high_sm"}
        await readbacks(conn, "site_pressure_hpa", [(t0, 840.0)])
        await readbacks(conn, "band_temp_low_sm", [(t0, 72.5)])
        await readbacks(conn, "band_vpd_high_sm", [(t0, 1.5099999904632568)])
        assert await delivery(ingestor) == {}

    scenario(campaign_dsn, body)


async def band_source(conn, ts, value):
    await conn.execute("INSERT INTO diagnostics (ts, band_source) VALUES ($1, $2)", ts, value)


def test_legacy_band_scalars_are_not_judged_while_the_controller_runs_its_own_band(campaign_dsn):
    """K1: after the 2026-11-07 restart temp_low/temp_high/vpd_high sat on boot values for 9 days, unused."""

    async def body(conn, ingestor, t0):
        for parameter, asked, boot in (("temp_low", 62.4, 45.0), ("temp_high", 79.3, 95.0), ("vpd_high", 1.4, 2.8)):
            await request(conn, t0 - 3 * H, parameter, asked, confirmed_at=t0 - 3 * H + MIN)
            await readbacks(conn, parameter, [(ts, asked if ts < t0 - 2 * H else boot) for ts in every(t0, 3 * H, MIN)])
        await request(conn, t0 - 3 * H, "gl_main_sunset_hour", 20.0, confirmed_at=t0 - 3 * H + MIN)
        await readbacks(
            conn, "gl_main_sunset_hour", [(ts, 20.0 if ts < t0 - 2 * H else 19.0) for ts in every(t0, 3 * H, MIN)]
        )
        # Legacy band (or no diagnostics): the scalars are the band, so they count.
        await band_source(conn, t0 - 2 * MIN, "dispatcher_legacy")
        assert set(await delivery(ingestor)) == {"temp_low", "temp_high", "vpd_high", "gl_main_sunset_hour"}
        for source in ("onchip_curve", "corridor"):
            await band_source(conn, t0 - MIN if source == "onchip_curve" else t0, source)
            assert set(await delivery(ingestor)) == {"gl_main_sunset_hour"}, source

    scenario(campaign_dsn, body)


def test_a_controller_restart_opens_nothing_for_values_the_dispatcher_re_pushes_within_15_minutes(campaign_dsn):
    """K1: the restart reverts held settings to boot values; the dispatcher re-pushes them 3 to 10 minutes later."""
    restart = 30 * MIN
    held = {
        "gl_main_sunset_hour": (20.0, 19.0),
        "gl_grow_sunset_hour": (21.0, 20.0),
        "outdoor_staleness_max_s": (660.0, 600.0),
    }
    repushed_after = {
        "gl_main_sunset_hour": 3 * MIN,
        "gl_grow_sunset_hour": 7 * MIN,
        "outdoor_staleness_max_s": 10 * MIN,
    }

    async def body(conn, ingestor, t0):
        for parameter, (asked, boot) in held.items():
            back = t0 - restart + repushed_after[parameter]
            await request(conn, t0 - 3 * H, parameter, asked, confirmed_at=t0 - 3 * H + MIN)
            await request(conn, back - MIN, parameter, asked, confirmed_at=back)
            await readbacks(
                conn,
                parameter,
                [(ts, boot if t0 - restart <= ts < back else asked) for ts in every(t0, 3 * H, 0 * MIN, step=MIN)],
            )
        await band_source(conn, t0 - MIN, "onchip_curve")
        assert await delivery(ingestor) == {}
        assert (
            alerts._setpoint_delivery_stuck_alert(
                await ingestor.fetch(alerts._SETPOINT_DELIVERY_SQL, *alerts._setpoint_delivery_args())
            )
            is None
        )

    async def mid_restart(conn, ingestor, t0):
        # 12 minutes after a restart, before the slowest re-push lands: differing, but under the 15-minute floor.
        for parameter, (asked, boot) in held.items():
            await request(conn, t0 - 3 * H, parameter, asked, confirmed_at=t0 - 3 * H + MIN)
            await readbacks(
                conn,
                parameter,
                [(ts, boot if ts >= t0 - 12 * MIN else asked) for ts in every(t0, 3 * H, 0 * MIN, step=MIN)],
            )
        ages = await delivery(ingestor)
        assert set(ages) == set(held) and max(ages.values()) < 13 * 60
        assert (
            alerts._setpoint_delivery_stuck_alert(
                await ingestor.fetch(alerts._SETPOINT_DELIVERY_SQL, *alerts._setpoint_delivery_args())
            )
            is None
        )

    scenario(campaign_dsn, body)
    scenario(campaign_dsn, mid_restart)


def test_an_open_stuck_row_stays_open_while_a_setting_aged_out_of_60_days_still_differs(campaign_dsn):
    """Review m2: the request ages out of the 60-day window; the row must not auto-resolve while it differs."""

    async def body(conn, ingestor, t0):
        await request(conn, t0 - 70 * 24 * H, "gl_grow_sunset_hour", 21.0, confirmed_at=t0 - 70 * 24 * H + MIN)
        await readbacks(conn, "gl_grow_sunset_hour", [(t0 - MIN, 20.0)])
        assert await delivery(ingestor) == {}
        # No open row: nothing to keep.
        assert await alerts._setpoint_delivery_cycle(ingestor) == (None, frozenset())
        await conn.execute(
            "INSERT INTO alert_log (id, alert_type, severity, message, details, disposition) VALUES "
            "(1, 'setpoint_delivery_stuck', 'critical', 'm', '{\"params\": [\"gl_grow_sunset_hour\"]}', 'open')"
        )
        assert await alerts._setpoint_delivery_cycle(ingestor) == (None, frozenset({"setpoint_delivery_stuck"}))
        # Taken: the row may resolve.
        await readbacks(conn, "gl_grow_sunset_hour", [(t0, 21.0)])
        assert await alerts._setpoint_delivery_cycle(ingestor) == (None, frozenset())

    scenario(campaign_dsn, body)


def test_deleted_settings_are_not_judged_and_an_open_row_naming_only_them_resolves(campaign_dsn):
    """Alert 14169 (2026-11-17): band requests for three settings the third flash deleted went out before the boot
    and stayed 'sent' against stale readbacks. Nothing pushes them again, so they are not judged; a live setting
    in the same state still raises."""
    retired = ("mister_all_kpa", "mister_engage_kpa", "vpd_target_south")
    assert not set(retired) & set(alerts._pushable_params())
    assert "mister_pulse_on_s" not in alerts._pushable_params()
    assert {"temp_low", "gl_main_sunset_hour", "dry_cost_limit_kwh_per_kg"} <= set(alerts._pushable_params())

    async def body(conn, ingestor, t0):
        for parameter, asked, stale in zip(retired, (1.6, 1.2, 0.9), (1.4, 1.0, 1.1), strict=True):
            await request(conn, t0 - 90 * MIN, parameter, asked)
            await readbacks(conn, parameter, [(ts, stale) for ts in every(t0, 2 * H, MIN)])
        # The mister_pulse_on_s shape: confirmed at 33.75, the controller reads back whole seconds (33), and the
        # 1 s tolerance no longer covers it once release 4 drops it from SECOND_READBACK_ABS_TOLERANCE_PARAMS.
        await request(conn, t0 - 2 * H, "mister_pulse_on_s", 33.75, confirmed_at=t0 - 2 * H + MIN)
        await readbacks(conn, "mister_pulse_on_s", [(ts, 33.0) for ts in every(t0, 2 * H, MIN)])
        assert await delivery(ingestor) == {}
        await conn.execute(
            "INSERT INTO alert_log (id, alert_type, severity, message, details, disposition) VALUES "
            "(1, 'setpoint_delivery_stuck', 'critical', 'm', $1, 'open')",
            '{"params": ["mister_all_kpa", "mister_engage_kpa", "vpd_target_south"]}',
        )
        # The open row names only deleted settings: nothing raises and nothing keeps it open.
        assert await alerts._setpoint_delivery_cycle(ingestor) == (None, frozenset())

        # A live setting in the same state still raises.
        await request(conn, t0 - 90 * MIN, "gl_main_sunset_hour", 20.0)
        await readbacks(conn, "gl_main_sunset_hour", [(ts, 19.0) for ts in every(t0, 2 * H, MIN)])
        assert set(await delivery(ingestor)) == {"gl_main_sunset_hour"}
        envelope, keep = await alerts._setpoint_delivery_cycle(ingestor)
        assert keep == frozenset() and envelope["details"]["params"] == ["gl_main_sunset_hour"]

    scenario(campaign_dsn, body)


async def diagnostics(conn, t0, *, minutes, offset_s, sntp_valid):
    await conn.executemany(
        "INSERT INTO diagnostics (ts, controller_time_epoch, sntp_valid) "
        "VALUES ($1, (EXTRACT(EPOCH FROM $1::timestamptz) + $2)::bigint, $3)",
        [(t0 - minute * MIN, offset_s, sntp_valid) for minute in range(minutes)],
    )


@pytest.mark.parametrize(
    ("minutes", "offset_s", "sntp_valid", "raised"),
    [(30, 690, 1, True), (30, -50, 1, False), (30, -30, 0, True), (10, -30, 0, False)],
)
def test_clock_offset_and_sync_from_diagnostics(campaign_dsn, minutes, offset_s, sntp_valid, raised):
    async def body(conn, ingestor, t0):
        await diagnostics(conn, t0, minutes=minutes, offset_s=offset_s, sntp_valid=sntp_valid)
        row = await ingestor.fetchrow(alerts._CLOCK_SQL)
        assert abs(row["offset_s"] - offset_s) < 1.5
        assert (alerts._clock_unconfirmed_alert(row) is not None) is raised

    scenario(campaign_dsn, body)


async def heater(conn, t0, *, heat1, heat2=None, watts, source_ts=None):
    await conn.execute("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'heat1', $2)", *heat1)
    if heat2 is not None:
        await conn.execute("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'heat2', $2)", *heat2)
    await conn.executemany(
        "INSERT INTO energy (ts, ch1_power_w, ch1_source_ts, ch1_quality) VALUES ($1, $2, $3, 'ok')",
        [(t0 - minute * MIN, watts, source_ts or t0 - minute * MIN) for minute in (2, 7, 12)],
    )


@pytest.mark.parametrize(
    ("heat1_on", "watts", "frozen", "raised"),
    [
        (True, -19.0, False, "heat_no_power"),  # the clamp reads reversed: abs()
        (True, -1450.0, False, None),
        (False, -1450.0, False, "heat_manual_override"),
        (True, -19.0, True, None),
        (False, -1450.0, True, None),
    ],
)
def test_heater_power_against_its_relay(campaign_dsn, heat1_on, watts, frozen, raised):
    async def body(conn, ingestor, t0):
        await heater(
            conn,
            t0,
            heat1=(t0 - 20 * MIN, heat1_on),
            heat2=(t0 - 3 * H, False),
            watts=watts,
            source_ts=t0 - 2 * H if frozen else None,
        )
        row = await ingestor.fetchrow(alerts._HEAT_SQL, alerts.HEAT_SETTLE)
        assert row["samples"] == (0 if frozen else 3)
        assert [alert["alert_type"] for alert in alerts._heat_power_alerts(row)] == ([raised] if raised else [])

    scenario(campaign_dsn, body)
