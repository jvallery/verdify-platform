"""The drying meter's day in fn_daily_record_store, on production's schema.

The base of a day is the last meter row before it, however old: a quiet day stores 0, not NULL and not the whole
since-boot total. A boot instant computed from a stale uptime does not mark an ordinary boot as a lower bound.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import campaign_schema as campaign
import pytest

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

DENVER = ZoneInfo("America/Denver")
S = timedelta(seconds=1)
H = timedelta(hours=1)
DAY = datetime.now(DENVER).date() - timedelta(days=5)  # a day older than 33 days is not stored again
DAY_START = datetime.combine(DAY, time(), DENVER)


def run(dsn, body):
    async def go():
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        try:
            await campaign.empty(conn)
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            await body(conn)
        finally:
            await conn.close()

    asyncio.run(go())


async def meter(conn, ts, g, wh, s=0, rw=0):
    value = json.dumps({"v": 1, "g": g, "wh": wh, "s": s, "rw": rw}, separators=(",", ":"))
    await conn.execute(
        "INSERT INTO system_state (ts, entity, value) VALUES ($1, 'climate_drying_meter', $2)", ts, value
    )


async def law(conn, ts, bits):
    await conn.execute(
        "INSERT INTO system_state (ts, entity, value) VALUES ($1, 'climate_law_state', $2)",
        ts,
        json.dumps({"v": 1, "l": bits}, separators=(",", ":")),
    )


async def uptime(conn, ts, uptime_s):
    await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, $2)", ts, uptime_s)


async def day(conn):
    return tuple(
        await conn.fetchrow(
            "SELECT drying_water_g, drying_heat_wh, drying_meter_lower_bound FROM fn_daily_record_store($1)", DAY
        )
    )


def test_no_meter_row_ever_is_null_and_a_quiet_day_after_one_is_zero(campaign_dsn):
    async def body(conn):
        assert await day(conn) == (None, None, None)
        # The last row is 9 days before the day (a quiet stretch): the day stores 0, not NULL.
        await meter(conn, DAY_START - 9 * 24 * H, 40000, 9000)
        assert await day(conn) == (0.0, 0.0, False)

    run(campaign_dsn, body)


def test_the_day_after_a_quiet_day_counts_its_steps_not_the_since_boot_total(campaign_dsn):
    async def body(conn):
        await meter(conn, DAY_START - 9 * 24 * H, 40000, 9000)
        await meter(conn, DAY_START + 10 * H, 40150, 9050)
        assert await day(conn) == (150.0, 50.0, False)

    run(campaign_dsn, body)


def test_an_ordinary_boot_with_a_late_uptime_is_counted_and_not_a_lower_bound(campaign_dsn):
    """2026-11-17: the first post-boot meter row came 155 ms before the diagnostics row whose uptime puts the boot."""

    async def body(conn):
        boot = DAY_START + 10 * H
        await meter(conn, DAY_START + 2 * H, 1000, 300)
        await meter(conn, boot - 36 * 60 * S, 1800, 566)  # no run since: the law shows no run bit before the boot
        for minutes in range(36, 0, -6):
            await law(conn, boot - minutes * 60 * S, 128)
        for ts, up in ((boot - 120 * S, 30000.0), (boot - 60 * S, 30060.0)):
            await uptime(conn, ts, up)
        first = boot + 30 * S  # the first post-boot meter row, totals since the boot
        await meter(conn, first, 0, 0)
        await law(conn, first - 0.01 * S, 449)  # post-boot law record with the run bit
        await uptime(conn, first + 0.155 * S, 2.896)  # stale uptime: computed boot 27 s after the true one
        await meter(conn, boot + H, 200, 60)
        water, heat, lower = await day(conn)
        # 1000 (the day's first row, no base: whole), +800, the post-boot row 0 (totals fell: whole), +200.
        assert (water, heat) == (2000.0, 626.0)
        assert lower is False

    run(campaign_dsn, body)


def test_a_drying_run_lost_to_a_boot_marks_the_day_a_lower_bound(campaign_dsn):
    async def body(conn):
        boot = DAY_START + 10 * H
        await meter(conn, DAY_START + 2 * H, 1000, 300)
        await law(conn, boot - 5 * 60 * S, 256)  # a run after the last meter row, before the boot
        await uptime(conn, boot - 600 * S, 30000.0)
        await meter(conn, boot + 12 * S, 0, 0)
        await uptime(conn, boot + 20 * S, 15.0)
        await meter(conn, boot + H, 100, 30)
        water, heat, lower = await day(conn)
        assert (water, heat) == (1100.0, 330.0)
        assert lower is True

    run(campaign_dsn, body)


def test_a_boot_hidden_in_a_long_gap_with_higher_totals_is_found_from_diagnostics(campaign_dsn):
    async def body(conn):
        await meter(conn, DAY_START + 1 * H, 500, 100)
        await uptime(conn, DAY_START + 1 * H, 50000.0)
        await uptime(conn, DAY_START + 6 * H, 3600.0)  # a boot at 05:00 local; the host was away until 06:00
        await meter(conn, DAY_START + 6 * H, 700, 150)  # since the boot, above the pre-boot totals
        water, heat, _ = await day(conn)
        assert (water, heat) == (500.0 + 700, 100.0 + 150)

    run(campaign_dsn, body)
