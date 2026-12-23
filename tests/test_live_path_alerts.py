"""Gap 17 (contracts/alert-coverage.md): CI tests for four live-path alerts that had none.

temp_safety, safety_invalid, heat_staging_inversion and lighting_cfg_threshold_drift are written inline in
``alert_monitor``, and so are house_cold and the zones soil_dryout takes for planted. Each test runs the real monitor
pass against a scripted connection: every read returns nothing except the one the alert needs, and the pass's envelopes
are taken from ``_sync_monitor_alerts``. Every envelope is validated as ``AlertEnvelope``. The thresholds and severities
pinned here are the ones the owner relies on.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alert_lifecycle_harness import AlertLog, load_alert_lifecycle

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

from tasks import alerts  # noqa: E402

from verdify_schemas.alerts import AlertEnvelope  # noqa: E402

NOW = datetime(2026, 11, 16, 18, 0, tzinfo=UTC)


class Conn:
    """fetch/fetchrow answer the first scripted SQL fragment found in the statement; everything else is empty."""

    def __init__(self, rows=None, row=None):
        self.rows, self.row = rows or {}, row or {}

    async def fetch(self, sql, *args):
        return next((v for k, v in self.rows.items() if k in sql), [])

    async def fetchrow(self, sql, *args):
        return next((v for k, v in self.row.items() if k in sql), None)

    async def fetchval(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        return "OK"

    def transaction(self):
        return contextlib.nullcontext()


def monitor_pass(monkeypatch, conn: Conn) -> dict[str, list[dict]]:
    captured: list[dict] = []

    async def sync(_conn, envelopes, *args, **kwargs):
        captured.extend(envelopes)
        conn.preserved = kwargs["preserve_open_types"]

    class Pool:
        @contextlib.asynccontextmanager
        async def acquire(self):
            yield conn

    monkeypatch.setattr(alerts, "_sync_monitor_alerts", sync)
    asyncio.run(alerts.alert_monitor(Pool()))
    by_type: dict[str, list[dict]] = {}
    for envelope in captured:
        AlertEnvelope.model_validate(envelope)
        by_type.setdefault(envelope["alert_type"], []).append(envelope)
    return by_type


TEMP_SQL = "SELECT ts, temp_avg FROM climate WHERE temp_avg IS NOT NULL AND ts >= now() - interval '10 minutes'"


@pytest.mark.parametrize(
    ("temp_f", "expected"),
    [(39.5, "FREEZE WARNING"), (100.5, "OVERHEAT WARNING"), (40.0, None), (100.0, None), (70.0, None)],
)
def test_temp_safety_pages_below_40_and_above_100(monkeypatch, temp_f, expected):
    got = monitor_pass(monkeypatch, Conn(row={TEMP_SQL: {"ts": NOW, "temp_avg": temp_f}}))
    if expected is None:
        assert "temp_safety" not in got
        return
    (envelope,) = got["temp_safety"]
    assert envelope["severity"] == "critical" and envelope["sensor_id"] == "climate.temp_avg"
    assert envelope["message"].startswith(expected) and envelope["metric_value"] == temp_f


HOUSE_SQL = "ts >= now() - interval '20 minutes'"


def house(*temps_f: float, at: datetime | None = None) -> list[dict]:
    """The house average, a reading a minute, newest first."""
    at = at or datetime.now(UTC)
    return [{"ts": at - timedelta(minutes=age), "temp_avg": temp_f} for age, temp_f in enumerate(temps_f)]


@pytest.mark.parametrize(("minutes", "raised"), [(14, False), (15, True)])
def test_house_cold_pages_after_15_minutes_under_55(monkeypatch, minutes, raised):
    conn = Conn(rows={HOUSE_SQL: house(*[54.9] * (minutes + 1), *[55.0] * 5)})
    got = monitor_pass(monkeypatch, conn)
    assert ("house_cold" in got) is raised
    assert ("house_cold" in conn.preserved) is not raised  # not yet judged: an open row stays as it is
    if raised:
        (envelope,) = got["house_cold"]
        assert envelope["severity"] == "critical" and envelope["sensor_id"] == "climate.temp_avg"
        assert envelope["metric_value"] == 54.9 and envelope["threshold_value"] == 55.0


@pytest.mark.parametrize(
    ("readings", "cold"),
    [
        (house(*[50.0] * 20, at=NOW), True),
        (house(*[55.0] * 20, at=NOW), False),  # at 55 for 15 minutes: closes
        (house(*[55.0] * 15, *[54.9] * 5, at=NOW), None),  # at 55 for 14 minutes: does not close
        (house(*[50.0] * 8, 55.0, *[50.0] * 11, at=NOW), None),  # one warm reading starts the 15 minutes again
        ([], None),  # the readings stopped, or the ingestor was away: neither raised nor closed
        (house(*[50.0] * 20, at=NOW - timedelta(minutes=6)), None),
        ([row for row in house(*[50.0] * 20, at=NOW) if not NOW - timedelta(minutes=10) < row["ts"] < NOW], None),
        (house(*[50.0] * 9, at=NOW), None),
        # The newest reading is 5 minutes old: the silence after it is neither cold nor warm.
        (house(*[50.0] * 11, at=NOW - timedelta(minutes=5)), None),
        (house(*[55.0] * 11, at=NOW - timedelta(minutes=5)), None),
        (house(*[50.0] * 16, at=NOW - timedelta(minutes=5)), True),
    ],
)
def test_house_cold_needs_15_unbroken_minutes_either_way(readings, cold):
    assert alerts._house_cold(readings, NOW) is cold


def test_an_acknowledged_cold_house_does_not_stop_the_40_degree_page(monkeypatch):
    conn = Conn(rows={HOUSE_SQL: house(*[39.5] * 20)}, row={TEMP_SQL: {"ts": NOW, "temp_avg": 39.5}})
    got = monitor_pass(monkeypatch, conn)
    sync_alerts, log = load_alert_lifecycle()["_sync_monitor_alerts"], AlertLog(NOW)
    asyncio.run(sync_alerts(log, got["house_cold"], now=NOW))
    log.acknowledge(log.rows[0]["id"])
    asyncio.run(sync_alerts(log, got["house_cold"] + got["temp_safety"], now=NOW))
    assert {row["alert_type"]: row["disposition"] for row in log.open_view()} == {
        "house_cold": "acknowledged",
        "temp_safety": "open",
    }


def test_soil_dryout_takes_a_zone_an_enabled_schedule_waters_for_planted(monkeypatch):
    class Morning(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(alerts, "datetime", Morning)
    probe = {"probe_column": "soil_moisture_south_1", "sensor_id": "soil.south_1", "occupancy_zone": "south"}
    window = {"samples": 150, "min_pct": 14.0, "max_pct": 16.0, "latest_pct": 14.0, "oldest_sample_age_h": 2.4}

    def dryout(scheduled: list[dict]) -> list[dict]:
        rows = {"FROM soil_moisture_targets": [{**probe, "zone": "south", "wilt_pct": 20.0}]}
        rows["JOIN irrigation_slot"] = scheduled
        return monitor_pass(monkeypatch, Conn(rows=rows, row={"oldest_sample_age_h": window})).get("soil_dryout", [])

    # The crop register is empty throughout, as it was from 5 November to 22 December 2026.
    assert dryout([]) == []
    assert dryout([{"line_id": "L04", "zone": "center"}]) == []
    (envelope,) = dryout([{"line_id": "L01", "zone": "south"}])
    assert envelope["severity"] == "critical" and envelope["zone"] == "south"


def test_the_safety_rail_check_left_with_the_rails(monkeypatch):
    """Release 4 deleted the four rails' rows (the law compiles 40 F and 100 F): nothing reads them for an alert."""
    from verdify_schemas.tunable_registry import REGISTRY

    assert not {"safety_min", "safety_max"} & set(REGISTRY)
    assert "safety_invalid" not in monitor_pass(monkeypatch, Conn())


def test_heat_staging_inversion_is_a_warning_from_its_function(monkeypatch):
    row = {
        "heat2_on_since": NOW - timedelta(seconds=90),
        "duration_s": 90.0,
        "temp_avg": 61.2,
        "temp_low": 62.0,
        "d_heat_stage_2": 3.0,
    }
    got = monitor_pass(monkeypatch, Conn(row={"SELECT * FROM fn_heat_staging_inversion()": row}))
    (envelope,) = got["heat_staging_inversion"]
    assert envelope["severity"] == "warning" and envelope["sensor_id"] == "equipment.heat2"
    assert envelope["metric_value"] == 90.0 and envelope["threshold_value"] == 60.0
    assert "heat_staging_inversion" not in monitor_pass(monkeypatch, Conn())


def test_lighting_threshold_drift_pages_a_device_lux_cfg_off_the_policy(monkeypatch):
    rows = [
        {
            "parameter": "gl_main_lux_threshold",
            "light_key": "main",
            "desired": 500.0,
            "observed": 800.0,
            "observed_ts": NOW,
        }
    ]
    got = monitor_pass(monkeypatch, Conn(rows={"FROM fn_lighting_circuit_policy(now(), 'vallery')": rows}))
    (envelope,) = got["lighting_cfg_threshold_drift"]
    # RULINGS Q4: stays critical while lighting thresholds are host-pushed.
    assert envelope["severity"] == "critical" and envelope["sensor_id"] == "system.lighting_lux_threshold"
    assert "lighting_cfg_threshold_drift" not in monitor_pass(monkeypatch, Conn())


def test_the_engine_judging_alerts_are_retired(monkeypatch):
    # RULINGS Q4: vpd_stress, vent_vpd_moisture_gap and vent_moisture_capacity_limit retire with the law; no producer
    # is left, so their open rows (source 'system') resolve on the next pass.
    import inspect

    source = inspect.getsource(alerts.alert_monitor)
    for retired in ("vpd_stress", "vent_vpd_moisture_gap", "vent_moisture_capacity_limit"):
        assert f'"alert_type": "{retired}"' not in source
