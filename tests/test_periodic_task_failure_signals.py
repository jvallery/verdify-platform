"""Caught task failures remain unhealthy without stopping independent work."""

import asyncio
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))

import shared
from task_health import TaskRun, current_run
from tasks import alerts, dispatcher, forecast, ha, heartbeat, hydro, irrigation
from tasks.coverage_alerts import LAW_STATE_SQL, REBOOT_SQL
from test_live_path_alerts import NOW, TEMP_SQL, Conn, monitor_pass


@pytest.fixture
def run_status():
    run = TaskRun()
    token = current_run.set(run)
    try:
        yield run
    finally:
        current_run.reset(token)


def pool_for(conn):
    return SimpleNamespace(acquire=lambda: nullcontext(conn))


@pytest.mark.parametrize("recovers", [False, True])
def test_forecast_only_marks_failure_after_retries_are_exhausted(monkeypatch, run_status, recovers):
    rows = [{"ts": NOW, "temp_f": 60.0}]
    fetch = Mock(side_effect=[None, rows if recovers else None])
    sleep = AsyncMock()
    conn = SimpleNamespace(execute=AsyncMock(), executemany=AsyncMock())
    monkeypatch.setattr(forecast, "FORECAST_RETRY_DELAYS_S", (0.0,))
    monkeypatch.setattr(forecast, "_fetch_forecast", fetch)
    monkeypatch.setattr(forecast.asyncio, "sleep", sleep)

    asyncio.run(forecast.forecast_sync(pool_for(conn)))

    assert fetch.call_count == 2
    sleep.assert_awaited_once_with(0.0)
    assert run_status.failed is (not recovers)
    assert conn.executemany.await_count == int(recovers)


def test_failed_daily_review_still_checks_mcp(monkeypatch, run_status):
    monkeypatch.setattr(heartbeat, "_retired_alerts_resolved", True)
    monkeypatch.setattr(heartbeat, "_ensure_daily_row", AsyncMock(side_effect=RuntimeError("read failed")))
    probe = AsyncMock()
    monkeypatch.setattr(heartbeat, "_mcp_health_check", probe)
    pool = pool_for(object())

    asyncio.run(heartbeat.daily_review(pool))

    assert run_status.failed
    probe.assert_awaited_once_with(pool)


def test_mcp_alert_persistence_failure_marks_pass(monkeypatch, run_status):
    monkeypatch.setattr(heartbeat, "_mcp_alert_maybe_open", True)
    monkeypatch.setattr(heartbeat.urllib.request, "urlopen", Mock(return_value=object()))
    monkeypatch.setattr(heartbeat, "_resolve_mcp_unreachable_alert", AsyncMock(side_effect=OSError("unavailable")))
    asyncio.run(heartbeat._mcp_health_check(pool_for(object())))
    assert run_status.failed
    assert heartbeat._mcp_alert_maybe_open


def test_ha_alert_persistence_failure_preserves_readings(monkeypatch, run_status):
    monkeypatch.setattr(ha, "_ha_alert_maybe_open", True)
    monkeypatch.setattr(ha, "_ha_refused", None)
    monkeypatch.setattr(ha, "_load_token", lambda *_: "test-value")
    states = {"sensor.test": {"state": "on"}}
    monkeypatch.setattr(ha, "_fetch_ha_batch", lambda *_: states)
    monkeypatch.setattr(ha, "_resolve_ha_refused_alert", AsyncMock(side_effect=OSError("unavailable")))
    assert asyncio.run(ha._read_home_assistant(pool_for(object()), [])) == states
    assert run_status.failed
    assert ha._ha_alert_maybe_open


@pytest.mark.parametrize(
    "error", [dispatcher.asyncpg.UndefinedTableError, dispatcher.asyncpg.InsufficientPrivilegeError]
)
def test_unreadable_desired_state_marks_failure_without_changing_fallback(run_status, error):
    conn = SimpleNamespace(fetch=AsyncMock(side_effect=error("unavailable")))
    assert asyncio.run(dispatcher._fetch_desired_state(conn)) == {}
    assert run_status.failed


@pytest.mark.parametrize("shadow", [False, True])
def test_missing_water_materializer_status_fails_except_in_shadow(monkeypatch, run_status, shadow):
    monkeypatch.setattr(shared, "is_shadow_mode", lambda: shadow)
    conn = SimpleNamespace(fetchrow=AsyncMock(return_value=None))

    asyncio.run(ha.water_meter_materialize(pool_for(conn)))

    assert run_status.failed is (not shadow)
    conn.fetchrow.assert_awaited_once()


@pytest.mark.parametrize("quality", ["ok", "stale", "unavailable"])
def test_water_source_quality_is_a_valid_materializer_pass(run_status, quality):
    conn = SimpleNamespace(
        fetchrow=AsyncMock(
            return_value={
                "ledger_status": quality,
                "processed_sample_count": 0,
                "event_rows_upserted": 0,
                "materialized_through": None,
            }
        )
    )

    asyncio.run(ha.water_meter_materialize(pool_for(conn)))

    assert not run_status.failed


def test_missing_ha_refresh_expires_occupancy_before_reporting_failure(monkeypatch, run_status):
    monkeypatch.setattr(ha, "_read_home_assistant", AsyncMock(return_value={}))

    async def expire(pool, source):
        assert source == "ha_sensor_sync"
        assert not run_status.failed

    expire_latch = AsyncMock(side_effect=expire)
    monkeypatch.setattr(ha, "expire_occupancy_latch", expire_latch)
    pool = object()

    asyncio.run(ha.ha_sensor_sync(pool))

    assert run_status.failed
    expire_latch.assert_awaited_once_with(pool, "ha_sensor_sync")


def test_unconfigured_optional_hydro_reader_is_successful(monkeypatch, run_status):
    monkeypatch.setattr(hydro.hydro_probe, "load_config", lambda: None)
    read = Mock()
    monkeypatch.setattr(hydro.hydro_probe, "read_status", read)

    asyncio.run(hydro.hydro_probe_sync(object()))

    assert not run_status.failed
    read.assert_not_called()


@pytest.mark.parametrize("failure", ["read", "decode", "validation"])
def test_failed_configured_hydro_read_marks_failure(monkeypatch, run_status, failure):
    monkeypatch.setattr(hydro.hydro_probe, "load_config", object)
    monkeypatch.setattr(hydro, "RETRY_WINDOW_S", 0)
    read = Mock(side_effect=OSError("offline")) if failure == "read" else Mock(return_value={})
    decode = Mock(side_effect=ValueError("bad sample")) if failure == "decode" else Mock(return_value={"hydro_ph": 99})
    monkeypatch.setattr(hydro.hydro_probe, "read_status", read)
    monkeypatch.setattr(hydro.hydro_probe, "decode", decode)
    store = AsyncMock()
    monkeypatch.setattr(hydro.history_spool, "write", store)

    asyncio.run(hydro.hydro_probe_sync(object()))

    assert run_status.failed
    read.assert_called_once()
    store.assert_not_awaited()


def test_recovered_hydro_retry_is_successful(monkeypatch, run_status):
    monkeypatch.setattr(hydro.hydro_probe, "load_config", object)
    read = Mock(side_effect=[OSError("offline"), {"10": 621}])
    monkeypatch.setattr(hydro.hydro_probe, "read_status", read)
    monkeypatch.setattr(hydro, "_sleep", AsyncMock())
    store = AsyncMock()
    monkeypatch.setattr(hydro.history_spool, "write", store)

    asyncio.run(hydro.hydro_probe_sync(object()))

    assert not run_status.failed
    assert read.call_count == 2
    store.assert_awaited_once()


def test_failed_irrigation_ledger_keeps_commands_and_program_steps(monkeypatch, run_status):
    store = SimpleNamespace(expire=AsyncMock(return_value=[]))
    program, ledger, memory = object(), object(), irrigation.EngineMemory()
    monkeypatch.setattr(irrigation.esp32_push, "bridge_preflight_failure", lambda: None)
    monkeypatch.setattr(shared, "irrigation_readback", {shared.IRR_PROGRAM_ID: "present"})
    events = []

    async def commands(*args):
        events.append("commands")

    async def sync_ledger(*args):
        events.append("ledger")
        raise RuntimeError("ledger read failed")

    async def steps(*args):
        assert run_status.failed
        events.append("program")

    monkeypatch.setattr(irrigation, "_send_engine_commands", commands)
    monkeypatch.setattr(irrigation, "_sync_ledger", sync_ledger)
    monkeypatch.setattr(irrigation, "_program_steps", steps)

    asyncio.run(irrigation._engine_pass(store, program, ledger, memory))

    assert run_status.failed
    assert events == ["commands", "ledger", "program"]


@pytest.mark.parametrize(
    "failed_read",
    [
        "v_band_device_divergence",
        alerts.LAW_BAND_SQL,
        alerts._SETPOINT_DELIVERY_SQL,
        alerts.SOIL_OPEN_ROWS_SQL,
        REBOOT_SQL,
        LAW_STATE_SQL,
        "FROM alert_silence ",
    ],
)
def test_failed_alert_read_still_persists_independent_alerts(monkeypatch, run_status, failed_read):
    class FailingRead(Conn):
        failures = 0

        def check(self, sql):
            if failed_read in sql:
                self.failures += 1
                raise RuntimeError("read failed")

        async def fetch(self, sql, *args):
            self.check(sql)
            return await super().fetch(sql, *args)

        async def fetchrow(self, sql, *args):
            self.check(sql)
            return await super().fetchrow(sql, *args)

    conn = FailingRead(row={TEMP_SQL: {"ts": NOW, "temp_avg": 39.0}})

    result = monitor_pass(monkeypatch, conn)

    assert conn.failures > 0
    assert run_status.failed
    assert result["temp_safety"][0]["severity"] == "critical"


@pytest.mark.parametrize("step", ["_irrigation_view", "_resolve_recovered_push_failures"])
def test_failed_alert_step_still_persists_independent_alerts(monkeypatch, run_status, step):
    monkeypatch.setattr(alerts, step, AsyncMock(side_effect=RuntimeError("read failed")))

    result = monitor_pass(monkeypatch, Conn(row={TEMP_SQL: {"ts": NOW, "temp_avg": 39.0}}))

    assert run_status.failed
    assert result["temp_safety"][0]["severity"] == "critical"


def test_alert_monitor_missing_evidence_is_not_a_failed_read(monkeypatch, run_status):
    result = monitor_pass(monkeypatch, Conn())

    assert result["sensor_offline"]
    assert not run_status.failed
