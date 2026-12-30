"""Gap 17 (contracts/alert-coverage.md): CI tests for four live-path alerts that had none.

temp_safety, safety_invalid, heat_staging_inversion and lighting_cfg_threshold_drift are written inline in
``alert_monitor``, and so are house_cold, reservoir_out_of_range and the zones soil_dryout takes for planted. Each test
runs the real monitor pass against a scripted connection: every read returns nothing except the one the alert needs, and
the pass's envelopes are taken from ``_sync_monitor_alerts``. Every envelope is validated as ``AlertEnvelope``. The
thresholds and severities pinned here are the ones the owner relies on.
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
    """Each read answers the first scripted SQL fragment found in the statement; everything else is empty."""

    def __init__(self, rows=None, row=None, val=None):
        self.rows, self.row, self.val = rows or {}, row or {}, val or {}

    async def fetch(self, sql, *args):
        return next((v for k, v in self.rows.items() if k in sql), [])

    async def fetchrow(self, sql, *args):
        return next((v for k, v in self.row.items() if k in sql), None)

    async def fetchval(self, sql, *args):
        return next((v for k, v in self.val.items() if k in sql), None)

    async def execute(self, sql, *args):
        return "OK"

    def transaction(self):
        return contextlib.nullcontext()


def monitor_pass(monkeypatch, conn: Conn) -> dict[str, list[dict]]:
    captured: list[dict] = []

    async def sync(_conn, envelopes, *args, **kwargs):
        captured.extend(envelopes)
        conn.preserved = kwargs["preserve_open_types"]
        conn.kept = kwargs["keep_open_keys"]
        conn.refresh_only = kwargs["refresh_only_keys"]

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


@pytest.mark.parametrize(("minutes", "opens"), [(9, False), (11, True)])
def test_nothing_opens_as_offline_for_10_minutes_after_a_start(monkeypatch, minutes, opens):
    monkeypatch.setattr(alerts, "_STARTED_AT", datetime.now(UTC) - timedelta(minutes=minutes))
    stale = {"sensor_id": "climate.vpd_avg", "type": "humidity", "staleness_ratio": 2.4}
    conn = Conn(rows={"FROM v_sensor_staleness": [stale]})
    offline = {(a["alert_type"], a["sensor_id"]) for a in monitor_pass(monkeypatch, conn)["sensor_offline"]}
    assert offline == {("sensor_offline", "climate.vpd_avg"), ("sensor_offline", "system.weather_forecast")}
    assert conn.refresh_only == (set() if opens else offline)


@pytest.mark.parametrize("just_started", [True, False])
def test_nothing_opens_as_offline_while_the_database_has_just_come_back(monkeypatch, just_started):
    """The ingestor runs on, and the readings it buffered are not stored yet; what stays silent opens afterwards."""
    monkeypatch.setattr(alerts, "_STARTED_AT", datetime.now(UTC) - timedelta(days=3))
    stale = {"sensor_id": "climate.vpd_avg", "type": "humidity", "staleness_ratio": 2.4}
    conn = Conn(rows={"FROM v_sensor_staleness": [stale]}, val={"pg_postmaster_start_time()": just_started})
    offline = {(a["alert_type"], a["sensor_id"]) for a in monitor_pass(monkeypatch, conn)["sensor_offline"]}
    assert ("sensor_offline", "climate.vpd_avg") in offline
    assert conn.refresh_only == (offline if just_started else set())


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


@pytest.mark.parametrize(("reading", "stays"), [(None, True), ({"ts": NOW, "temp_avg": 60.0}, False)])
def test_an_open_temp_safety_alert_closes_on_a_reading_and_not_on_silence(monkeypatch, reading, stays):
    conn = Conn(row={TEMP_SQL: reading} if reading else None)
    assert "temp_safety" not in monitor_pass(monkeypatch, conn)
    assert ("temp_safety" in conn.preserved) is stays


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


RESERVOIR_SQL = "hydro_ec_us_cm AS ec_us_cm"
PLANTED = {"FROM crops WHERE is_active": True}
GOOD, LOW, SILENT = (6.0, 1400.0), (5.4, 1400.0), None


def reservoir(hours: float, *changes) -> list[dict]:
    """The probe's samples, one every five minutes for ``hours``, oldest first. Each change is (from hour, (pH, EC))."""
    samples = []
    for minute in range(0, round(hours * 60) + 1, 5):
        values = [values for since, values in changes if since * 60 <= minute][-1]
        if values is not SILENT:
            samples.append({"ts": NOW + timedelta(minutes=minute), "ph": values[0], "ec_us_cm": values[1]})
    return samples


@pytest.mark.parametrize(
    ("hours", "ph", "ec", "severity"),
    [
        (23, 4.5, 3700.0, None),
        (24, 5.4, 1400.0, "warning"),
        (24, 6.6, 1400.0, "warning"),
        (24, 6.0, 790.0, "warning"),
        (24, 6.0, 2010.0, "warning"),
        (24, 4.9, 1400.0, "critical"),
        (24, 7.6, 1400.0, "critical"),
        (24, 6.0, 3010.0, "critical"),
    ],
)
def test_the_reservoir_alert_opens_after_24_hours_out_of_range(monkeypatch, hours, ph, ec, severity):
    conn = Conn(rows={RESERVOIR_SQL: reservoir(hours, (0, (ph, ec)))}, val=PLANTED)
    found = monitor_pass(monkeypatch, conn).get("reservoir_out_of_range", [])
    assert [envelope["severity"] for envelope in found] == [severity] * (severity is not None)
    assert ("reservoir_out_of_range" in conn.preserved) is (severity is None)  # an open row stays as it is


@pytest.mark.parametrize(
    ("samples", "out"),
    [
        (reservoir(24, (0, LOW)), True),
        (reservoir(24, (0, LOW), *[(h + at, v) for h in range(23) for at, v in ((0.5, GOOD), (0.75, LOW))]), True),
        (reservoir(24, (0, LOW), (12, GOOD), (13.5, LOW)), None),  # an hour in range starts the 24 hours again
        (reservoir(24.9, (0, LOW), (24.1, GOOD)), True),
        (reservoir(26, (0, LOW), (24.1, GOOD)), False),  # and closes an open alert
        (reservoir(24, (0, (5.5, 800.0)), (12, (6.5, 2000.0))), False),  # the edges are in range
        (reservoir(30, (0, LOW), (12, SILENT)), None),  # a silent probe opens nothing
        (reservoir(30, (0, LOW), (12, SILENT), (24, LOW)), True),  # nor does its silence end the time outside
        (reservoir(30, (0, SILENT), (29.5, GOOD)), None),  # nor does it close an open alert, back for half an hour
        ([], None),
    ],
)
def test_what_24_hours_out_of_range_means_for_a_probe_that_can_be_noisy_or_silent(samples, out):
    assert alerts._reservoir_out(samples, alerts.RESERVOIR_RANGE) is out


@pytest.mark.parametrize(
    ("hours", "changed", "severity", "stays"),
    [
        (24.5, GOOD, None, True),
        (24.5, (5.3, 2500.0), None, True),  # out of range still, but not critical any more
        (25.5, (5.3, 2500.0), "warning", False),
        (25.5, GOOD, None, False),
    ],
)
def test_the_reservoir_alert_opens_nothing_in_the_first_hour_after_a_water_change(
    monkeypatch, hours, changed, severity, stays
):
    samples = reservoir(hours, (0, (4.5, 3700.0)), (24.1, changed))
    conn = Conn(rows={RESERVOIR_SQL: samples}, val=PLANTED)
    found = monitor_pass(monkeypatch, conn).get("reservoir_out_of_range", [])
    assert [envelope["severity"] for envelope in found] == [severity] * (severity is not None)
    assert ("reservoir_out_of_range" in conn.preserved) is stays


def test_the_reservoir_alert_needs_a_registered_hydroponic_planting(monkeypatch):
    conn = Conn(rows={RESERVOIR_SQL: reservoir(24, (0, (4.5, 3700.0)))})
    assert "reservoir_out_of_range" not in monitor_pass(monkeypatch, conn)
    assert "reservoir_out_of_range" not in conn.preserved  # an open row closes


def test_an_acknowledged_reservoir_warning_opens_again_when_it_turns_critical(monkeypatch):
    sync_alerts, log = load_alert_lifecycle()["_sync_monitor_alerts"], AlertLog(NOW)

    def row_after(ph: float, ec: float) -> tuple[str, str]:
        conn = Conn(rows={RESERVOIR_SQL: reservoir(24, (0, (ph, ec)))}, val=PLANTED)
        asyncio.run(sync_alerts(log, monitor_pass(monkeypatch, conn)["reservoir_out_of_range"], now=NOW))
        [row] = log.open_view()
        return row["severity"], row["disposition"]

    assert row_after(5.4, 1400.0) == ("warning", "open")
    log.acknowledge(log.rows[0]["id"])
    assert row_after(5.2, 2500.0) == ("warning", "acknowledged")
    assert row_after(4.52, 3705.0) == ("critical", "open")
    assert log.rows[0]["message"] == (
        "The reservoir was out of range for 24 hours or more. Last reading: pH 4.52 (range 5.5 to 6.5), EC 3,705 µS/cm"
        " (range 800 to 2,000). Check pH and EC with a hand meter first, then change the water."
    )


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


@pytest.mark.parametrize(("hours", "kept"), [(0, False), (12, True)])  # 11:00 and 23:00 MST
def test_an_open_soil_dryout_row_stays_open_at_night(monkeypatch, hours, kept):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (NOW + timedelta(hours=hours)).astimezone(tz)

    monkeypatch.setattr(alerts, "datetime", Clock)
    key = ("soil_dryout", "soil.south_1.soil_moisture_south_1")
    conn = Conn(rows={"alert_type IN ('soil_dryout'": [{"alert_type": key[0], "sensor_id": key[1]}]})
    assert "soil_dryout" not in monitor_pass(monkeypatch, conn)
    assert (key in conn.kept) is kept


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
            "settling": False,
        }
    ]
    got = monitor_pass(monkeypatch, Conn(rows={"FROM fn_lighting_circuit_policy(now(), 'vallery')": rows}))
    (envelope,) = got["lighting_cfg_threshold_drift"]
    # RULINGS Q4: stays critical while lighting thresholds are host-pushed.
    assert envelope["severity"] == "critical" and envelope["sensor_id"] == "system.lighting_lux_threshold"
    assert "lighting_cfg_threshold_drift" not in monitor_pass(monkeypatch, Conn())
    # A value held a moment ago is still on its way: nothing opens, and an open row stays.
    rows[0]["settling"] = True
    conn = Conn(rows={"FROM fn_lighting_circuit_policy(now(), 'vallery')": rows})
    assert "lighting_cfg_threshold_drift" not in monitor_pass(monkeypatch, conn)
    assert "lighting_cfg_threshold_drift" in conn.preserved
    rows[0]["observed"] = 500.0
    monitor_pass(monkeypatch, conn)
    assert "lighting_cfg_threshold_drift" not in conn.preserved


def test_the_engine_judging_alerts_are_retired(monkeypatch):
    # RULINGS Q4: vpd_stress, vent_vpd_moisture_gap and vent_moisture_capacity_limit retire with the law; no producer
    # is left, so their open rows (source 'system') resolve on the next pass.
    import inspect

    source = inspect.getsource(alerts.alert_monitor)
    for retired in ("vpd_stress", "vent_vpd_moisture_gap", "vent_moisture_capacity_limit"):
        assert f'"alert_type": "{retired}"' not in source
