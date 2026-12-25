"""The controller and device metrics of api/product_metrics.py on production's schema, as the operator API's login.

They cover each reading's newest non-null value, an absent reading, and the lead fan.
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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api import product_metrics as pm  # noqa: E402

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

LOGIN = "verdify_dashboard_runtime_login"  # the operator API and the dashboard share it
MIN = timedelta(minutes=1)
READINGS = (
    "heap_min_free_minute_kb",
    "heap_largest_block_minute_low_kb",
    "loop_worst_ms",
    "nvs_write_worst_ms",
    "restart_count",
    "nvs_used_entries",
    "nvs_free_entries",
    "sensor_degraded_active",
    "gap_log_state",
    "loop_stack_high_water_b",
    "wifi_disconnect_count",
    "api_client_count",
)


def scenario(dsn, body):
    """Run ``body(conn, reader, t0)`` on emptied tables: the owner, the service's login and the server's now()."""

    async def run():
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        reader = await asyncpg.connect(dsn, user=LOGIN)
        try:
            await campaign.empty(conn)
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            await body(conn, reader, await conn.fetchval("SELECT now()"))
        finally:
            await reader.close()
            await conn.close()

    asyncio.run(run())


def test_rows_before_the_third_flash_give_no_sample(campaign_dsn):
    async def body(conn, reader, t0):
        for m in range(1, 6):
            await conn.execute("INSERT INTO diagnostics (ts, uptime_s, heap_bytes) VALUES ($1, 100, 70)", t0 - m * MIN)
        row = await reader.fetchrow(pm.HEALTH_SQL)
        assert all(row[name] is None for name in READINGS)
        assert pm.health_samples(row) == []

    scenario(campaign_dsn, body)


def test_each_reading_is_its_newest_non_null_value_in_15_minutes(campaign_dsn):
    async def body(conn, reader, t0):
        insert = (
            "INSERT INTO diagnostics (ts, heap_min_free_minute_kb, loop_worst_ms, restart_count, nvs_used_entries,"
            " nvs_free_entries, nvs_write_worst_ms, gap_log_state, sensor_degraded_active,"
            " heap_largest_block_minute_low_kb) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)"
        )
        await conn.execute(insert, t0 - 20 * MIN, 5.0, 900.0, 1, 1, 1, 900.0, "off: nvs_full", 1, 5.0)  # too old
        await conn.execute(insert, t0 - 3 * MIN, 22.0, 140.0, 6, 800, 2600, 12.0, "armed", 0, 31.0)
        await conn.execute(insert, t0 - 1 * MIN, 18.0, None, 7, None, None, 0.0, None, None, None)  # partial flush
        counters = "INSERT INTO diagnostics (ts, loop_stack_high_water_b, wifi_disconnect_count, api_client_count) "
        await conn.execute(counters + "VALUES ($1, 2900, 4, 2)", t0 - 2 * MIN)
        await conn.execute(counters + "VALUES ($1, NULL, 5, NULL)", t0 - 30 * timedelta(seconds=1))
        row = await reader.fetchrow(pm.HEALTH_SQL)
        got = {(n, labels): v for n, labels, v in pm.health_samples(row)}
        assert got[("verdify_controller_heap_min_free_window_bytes", ())] == 18.0 * 1024
        assert got[("verdify_controller_heap_largest_free_block_window_bytes", ())] == 31.0 * 1024
        assert got[("verdify_controller_loop_worst_seconds", ())] == pytest.approx(0.14)
        assert got[("verdify_controller_restarts_total", ())] == 7
        assert got[("verdify_controller_nvs_entries", (("state", "free"),))] == 2600
        assert got[("verdify_controller_nvs_write_worst_seconds", ())] == 0.0
        assert got[("verdify_controller_gap_log_armed", ())] == 1
        assert got[("verdify_controller_sensor_degraded_active", ())] == 0
        assert got[("verdify_controller_loop_stack_free_min_bytes", ())] == 2900
        assert got[("verdify_controller_wifi_disconnects_total", ())] == 5
        assert got[("verdify_controller_api_clients", ())] == 2

    scenario(campaign_dsn, body)


def test_device_reads_take_the_newest_state_and_the_lead_from_a_one_fan_start(campaign_dsn):
    async def body(conn, reader, t0):
        eq = "INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, $2, $3)"
        await conn.execute(eq, t0 - 60 * MIN, "fan2", True)  # fan2 alone: the lead
        await conn.execute(eq, t0 - 50 * MIN, "fan1", True)  # second fan joins
        await conn.execute(eq, t0 - 40 * MIN, "fan1", False)
        await conn.execute(eq, t0 - 40 * MIN, "fan2", False)
        await conn.execute(eq, t0 - 10 * MIN, "drip_wall", True)
        await conn.execute(eq, t0 - 5 * MIN, "drip_wall", False)
        rows = await reader.fetch(pm.DEVICES_SQL, [*pm.IRRIGATION_ZONES, *pm.LIGHT_CIRCUITS])
        assert [(r["equipment"], r["state"]) for r in rows] == [("drip_wall", False)]
        assert (await reader.fetchrow(pm.LEAD_FAN_SQL))["fan"] == "fan2"
        await conn.execute(
            "INSERT INTO system_state (ts, entity, value) VALUES ($1, 'lead_fan', 'Fan 1')", t0 - 3 * MIN
        )
        assert (await reader.fetchrow(pm.LEAD_FAN_SQL))["fan"] == "Fan 1"  # the entity wins once it reports
        await conn.execute("INSERT INTO system_state (ts, entity, value) VALUES ($1, 'irr_engine', 'true')", t0)
        assert (await reader.fetchrow(pm.ENGINE_SQL))["value"] == "true"

    scenario(campaign_dsn, body)


def test_controller_read_takes_each_reading_from_its_newest_non_null_row(campaign_dsn):
    # Release 3 review ALERTS-5: the newest diagnostics row often carries only the readings that changed.
    async def body(conn, reader, t0):
        await conn.execute(
            "INSERT INTO diagnostics (ts, heap_bytes, wifi_rssi, firmware_version) VALUES ($1, 70, -61, 'v9')",
            t0 - 3 * MIN,
        )
        await conn.execute("INSERT INTO diagnostics (ts, uptime_s) VALUES ($1, 5000)", t0 - MIN)
        row = await reader.fetchrow(pm.CONTROLLER_SQL)
        got = {(n, labels): v for n, labels, v in pm.controller_samples(row)}
        assert got[("verdify_controller_wifi_rssi_dbm", ())] == -61
        assert got[("verdify_controller_uptime_seconds", ())] == 5000
        assert got[("verdify_controller_heap_free_bytes", ())] == 70 * 1024
        assert 50 < got[("verdify_controller_sample_age_seconds", ())] < 70

    scenario(campaign_dsn, body)
