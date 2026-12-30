"""Independent checks survive failures; absence of evidence cannot resolve an alert."""

import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from alert_lifecycle_harness import AlertLog, load_alert_lifecycle

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))

from task_health import TaskRun, current_run
from tasks import coverage_alerts as cov
from test_climate_alerts_1_3 import heat_row
from test_live_path_alerts import NOW, TEMP_SQL, Conn, alerts, monitor_pass


class Scripted(Conn):
    async def fetch(self, sql, *args):
        return self.answer(await super().fetch(sql, *args))

    async def fetchrow(self, sql, *args):
        return self.answer(await super().fetchrow(sql, *args))

    async def fetchval(self, sql, *args):
        return self.answer(await super().fetchval(sql, *args))

    @staticmethod
    def answer(value):
        if isinstance(value, BaseException):
            raise value
        return value


@pytest.fixture(autouse=True)
def clock_and_firmware(monkeypatch):
    class Clock(type(NOW)):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(alerts, "datetime", Clock)
    monkeypatch.setattr(alerts, "_expected_firmware_version", lambda: "expected-build")


def run_pass(monkeypatch, conn):
    run = TaskRun()
    token = current_run.set(run)
    try:
        found = monitor_pass(monkeypatch, conn)
    finally:
        current_run.reset(token)
    return found, run.failed


VPD_SQL = "SELECT vpd_avg FROM climate WHERE vpd_avg IS NOT NULL AND ts >= now() - interval '10 minutes'"
BAND_SQL = "AS band_low"
FIRMWARE_SQL = "SELECT firmware_version, ts"


@pytest.mark.parametrize(
    ("alert_type", "sql", "missing", "good"),
    [
        ("clock_unconfirmed", alerts._CLOCK_SQL, None, {"offset_s": 0.0, "sntp_invalid_30m": False}),
        (
            "clock_unconfirmed",
            alerts._CLOCK_SQL,
            {"offset_s": None, "sntp_invalid_30m": False},
            {"offset_s": -5.0, "sntp_invalid_30m": False},
        ),
        ("heat_no_power", alerts._HEAT_SQL, None, heat_row(heat1_on=True, max_w=1400.0, min_w=1400.0)),
        ("heat_manual_override", alerts._HEAT_SQL, None, heat_row(heat1_on=False, max_w=0.0, min_w=0.0)),
        *[
            (kind, alerts._HEAT_SQL, heat_row(heat1_on=False, samples=n), heat_row(heat1_on=False))
            for kind in ("heat_no_power", "heat_manual_override")
            for n in (0, 1)
        ],
        ("vpd_extreme", VPD_SQL, None, {"vpd_avg": 1.0}),
        ("vpd_extreme", VPD_SQL, {"vpd_avg": None}, {"vpd_avg": 1.0}),
        *[
            (
                "house_band_drift",
                BAND_SQL,
                missing,
                {"band_low": 0.8, "band_high": 1.5, "actual_vpd": 1.0, "total": 30, "rows_wet": 0, "rows_dry": 0},
            )
            for missing in (
                None,
                {"band_low": 0.8, "band_high": 1.5, "actual_vpd": None, "total": 0},
                {"band_low": None, "band_high": 1.5, "actual_vpd": 1.0, "total": 30},
                {"band_low": 0.8, "band_high": None, "actual_vpd": 1.0, "total": 30},
                {"band_low": 0.8, "band_high": 1.5, "actual_vpd": 1.0, "total": 14},
            )
        ],
        ("firmware_version_mismatch", FIRMWARE_SQL, None, {"firmware_version": "expected-build", "ts": NOW}),
        (
            "firmware_version_mismatch",
            FIRMWARE_SQL,
            {"firmware_version": "", "ts": NOW},
            {"firmware_version": "expected-build", "ts": NOW},
        ),
    ],
)
def test_missing_data_keeps_the_same_open_row_until_good_data(monkeypatch, alert_type, sql, missing, good):
    sync = load_alert_lifecycle()["_sync_monitor_alerts"]
    log = AlertLog(NOW)
    row = log.seed(alert_type=alert_type, sensor_id="test", message="still unresolved")
    log.acknowledge(row["id"])
    for reading, stays in ((missing, True), (good, False)):
        conn = Scripted(row={sql: reading})
        found, failed = run_pass(monkeypatch, conn)
        assert not failed
        assert alert_type not in found
        assert (alert_type in conn.preserved) is stays
        asyncio.run(sync(log, [], preserve_open_types=conn.preserved, now=NOW))
        assert (row["resolved_at"] is None) is stays
        assert row["disposition"] == ("acknowledged" if stays else "resolved")


def chips(down, age_s):
    return {"value": json.dumps({"v": 1, "down": down, "failed_passes": [31, 0]}), "age_s": age_s}


def outdoor(source, age_s=30.0, none_age_s=None):
    walls = {"diag_rows": 10, "diag_unknown": 0, "diag_short": 10, "fewest": 3, "rows": 10, "wall_rows": 10}
    source_ages = {"none_age_s": none_age_s, "intake_age_s": 60.0 if source == "intake" else None}
    return {"current": source, "newest_age_s": age_s, **source_ages, **walls, "case_rows": 10}


LAW = {"law_age_s": 900.0, "diag_age_s": 30.0, "uptime_s": 9000.0, "fw_now": "a", "fw_law": "a"}
LAW = {**LAW, "fw_now_before_law": None}
WET = {"vlo": 0.8, "total": 5, "below": 0, "vpd_max": 1.0, "running": ["fog"]}
FURNACE = {"known": True, "on_fraction": 0.2, "lo": 60.0, "house": 65.0, "house_rows": 10, "outdoor": 40.0}
BAND = {"lo": 60.0, "hi": 80.0, "total": 60, "cold": 0, "hot": 0, "mean_f": 70.0}
WALLS = {"temp_north": 70, "temp_south": 70, "temp_east": 71, "temp_west": 70, "solar_altitude_deg": -20.0}


@pytest.mark.parametrize(
    ("alert_type", "sql", "stale", "good"),
    [
        ("relay_chip_down", cov.RELAY_CHIPS_SQL, [None, chips(["0x25"], 601.0), chips([], 601.0)], chips([], 30.0)),
        ("relay_chip_down", cov.RELAY_CHIPS_SQL, [{"value": "unknown", "age_s": 1.0}], chips([], 30.0)),
        (
            "outdoor_source_none",
            cov.OUTDOOR_SOURCE_SQL,
            # Back from a silence of hours: "none" for a minute is no outdoor reading either.
            [None, outdoor("none", 1800.0, 3600.0), outdoor("station", 1800.0), outdoor("none", 30.0, 60.0)],
            outdoor("station"),
        ),
        (
            "outdoor_intake_only",
            cov.INTAKE_ONLY_SQL,
            [None, outdoor(None, None), outdoor("intake", 1800.0), outdoor("intake")],
            outdoor("station"),
        ),
        (
            "outdoor_none_indoor_degraded",
            cov.OUTDOOR_BLIND_SQL,
            [
                None,
                outdoor("none", 1800.0, 3600.0),
                {**outdoor("none", 30.0, 900.0), "diag_rows": 0, "diag_short": 0, "fewest": None, "wall_rows": 0}
                | {"rows": 0, "case_rows": 0},
            ],
            outdoor("station"),
        ),
        (
            "outdoor_none_indoor_degraded",
            cov.OUTDOOR_BLIND_SQL,
            [outdoor("none", 1800.0, 3600.0)],
            {**outdoor("none", 30.0, 900.0), "diag_short": 0, "fewest": 4},  # the walls are back
        ),
        (
            "case_sensor_only",
            cov.CASE_ONLY_SQL,
            [None, {"rows": 0, "wall_rows": 0, "case_rows": 0}, {"rows": 10, "wall_rows": 0, "case_rows": 0}],
            {"rows": 10, "wall_rows": 10, "case_rows": 10},
        ),
        (
            "boot_stuck",
            cov.BOOT_STUCK_SQL,
            [None, {"mode_reason": "init", "uptime_s": None}, {"mode_reason": None, "uptime_s": 900.0}],
            {"mode_reason": "law", "uptime_s": 900.0},
        ),
        ("house_temp_band_drift", cov.TEMP_BAND_SQL, [None, {**BAND, "total": 29}, {**BAND, "lo": None}], BAND),
        (
            "law_state_stale",
            cov.LAW_STATE_SQL,
            [
                None,
                {**LAW, "diag_age_s": None, "uptime_s": None},
                {**LAW, "diag_age_s": 300.0},
                {**LAW, "fw_now": None},
            ],
            {**LAW, "law_age_s": 60.0},
        ),
        # A rollback to a build without the law: nothing is missing.
        ("law_state_stale", cov.LAW_STATE_SQL, [None], {**LAW, "fw_now": "old", "fw_now_before_law": True}),
        ("wetting_below_vpd_band", cov.WETTING_SQL, [None, {**WET, "total": 0}], WET),
        ("wetting_below_vpd_band", cov.WETTING_SQL, [{**WET, "vlo": None}], {**WET, "total": 0, "running": None}),
        (
            "furnace_saturated",
            cov.FURNACE_SQL,
            [None, {**FURNACE, "house_rows": 0, "house": None}, {**FURNACE, "on_fraction": 1.0, "outdoor": None}],
            FURNACE,
        ),
        ("relay_pair_forbidden", cov.FORBIDDEN_PAIR_SQL, [[]], [{"equipment": "vent", "state": False, "age_s": 60.0}]),
        (
            "probes_disagree",
            cov.PROBES_SQL,
            # The south probe was far off for most of the time and is silent now.
            [[], [WALLS] * 79, [{**WALLS, "temp_south": 90}] * 100 + [{**WALLS, "temp_south": None}] * 20]
            + [[{**WALLS, "temp_south": None}] * 120],
            [WALLS] * 80,
        ),
        (
            "fan_fog_power_mismatch",
            cov.FAN_FOG_SQL,
            [[], [{"ts": NOW, "equipment": "fan1", "state": True, "watts": None}]],
            [{"ts": NOW, "equipment": None, "state": None, "watts": 0.0}],
        ),
        (
            "fog_without_water",
            cov.FOG_WATER_SQL,
            [None, {"day": NOW.date(), "minutes": 2.0, "gallons": 0.0}],  # too short a run to tell
            {"day": NOW.date(), "minutes": 2.0, "gallons": 1.0},
        ),
        (
            "drying_meter_fault",
            cov.DRYING_SQL,
            [[], [{"entity": "climate_law_state", "ts": NOW, "value": '{"v":1,"l":0}'}]],
            [
                {"entity": "climate_law_state", "ts": NOW, "value": '{"v":1,"l":0}'},
                {"entity": "climate_drying_meter", "ts": NOW, "value": '{"v":1,"s":1}'},
            ],
        ),
        (
            "relay_starts_high",
            cov.RELAY_STARTS_SQL,
            [[], [{"equipment": "climate_rows", "starts": 20}]],
            [{"equipment": "climate_rows", "starts": 60}, {"equipment": "fog", "starts": 3}],
        ),
    ],
)
def test_stale_coverage_evidence_keeps_the_open_row_until_good_evidence(monkeypatch, alert_type, sql, stale, good):
    sync = load_alert_lifecycle()["_sync_monitor_alerts"]
    log = AlertLog(NOW)
    row = log.seed(alert_type=alert_type, sensor_id="test", message="still unresolved")
    for reading, stays in (*((r, True) for r in stale), (good, False)):
        conn = Scripted(**{"rows" if isinstance(reading, list) else "row": {sql: reading}})
        found, failed = run_pass(monkeypatch, conn)
        assert not failed  # old evidence is no failed pass
        assert alert_type not in found
        asyncio.run(sync(log, [], preserve_open_types=conn.preserved, now=NOW))
        assert (row["resolved_at"] is None) is stays, reading


def test_a_report_that_was_rejected_is_not_one_the_build_lacks(monkeypatch):
    conn = Scripted(row={cov.NOT_PUBLISHED_SQL: {"not_published": True}})
    run_pass(monkeypatch, conn)
    assert "relay_chip_down" not in conn.preserved
    monkeypatch.setattr(cov.shared, "payload_rejected_since", {"relay_chips": (NOW, 1)})
    run_pass(monkeypatch, conn)
    assert "relay_chip_down" in conn.preserved


def test_missing_expected_firmware_pin_is_not_recovery(monkeypatch):
    monkeypatch.setattr(alerts, "_expected_firmware_version", lambda: "")
    conn = Scripted(row={FIRMWARE_SQL: {"firmware_version": "a-build", "ts": NOW}})
    found, failed = run_pass(monkeypatch, conn)
    assert not failed and "firmware_version_mismatch" not in found
    assert "firmware_version_mismatch" in conn.preserved


@pytest.mark.parametrize(
    ("method", "sql", "preserved"),
    [
        ("rows", "FROM v_sensor_staleness", "sensor_offline"),
        ("row", "FROM weather_forecast", "sensor_offline"),
        ("row", BAND_SQL, "house_band_drift"),
        ("row", "FROM v_band_device_divergence", "band_device_db_divergence"),
        ("rows", alerts.LAW_BAND_SQL, "band_device_db_divergence"),
        ("row", alerts._CLOCK_SQL, "clock_unconfirmed"),
        ("rows", alerts._IRR_NEWEST_STATES_SQL, "irrigation_run_missed"),
        ("rows", "'irrigation_center_enabled'", "irrigation_fence_breach"),
        ("row", TEMP_SQL, "temp_safety"),
        ("rows", "interval '20 minutes'", "house_cold"),
        ("val", alerts._HYDRO_PLANTING_SQL, "reservoir_out_of_range"),
        ("rows", alerts._RESERVOIR_SQL, "reservoir_out_of_range"),
        ("row", alerts._SENSOR_FAULT_SQL, "sensor_fault"),
        ("row", alerts._LAW_CONSTANTS_SQL, "law_constants_mismatch"),
        ("row", VPD_SQL, "vpd_extreme"),
        ("row", "equipment = 'leak_detected'", "leak_detected"),
        ("val", "to_regclass('public.climate_action_log')", "climate_action_proof_stale"),
        ("row", "FROM climate_action_log", "climate_action_proof_stale"),
        ("val", alerts.LAW_STATE_AGE_SQL, "climate_action_proof_stale"),
        ("rows", "FROM fn_lighting_circuit_policy", "lighting_cfg_threshold_drift"),
        ("row", alerts._HEAT_SQL, "heat_no_power"),
        ("rows", alerts.ACTIVE_PLANTING_ZONES_SQL, "soil_sensor_offline"),
        ("row", "count(soil_moisture_south_1)", "soil_sensor_offline"),
        ("rows", alerts.SOIL_DRYOUT_TARGETS_SQL, "soil_dryout"),
        ("rows", alerts._IRR_SCHEDULED_SQL, "soil_dryout"),
        ("rows", alerts.SOIL_OPEN_ROWS_SQL, "soil_dryout"),
        ("row", "oldest_sample_age_h", "soil_dryout"),
        ("rows", "FROM v_irrigation_sensor_feedback_status", "irrigation_feedback_gap"),
        ("row", "fn_heat_staging_inversion", "heat_staging_inversion"),
        ("row", FIRMWARE_SQL, "firmware_version_mismatch"),
        ("rows", "SELECT sensor_id, max(resolved_at)", "heap_pressure_critical"),
        ("rows", "equipment IN ('heap_pressure_warning'", "heap_pressure_critical"),
        ("row", "FROM esp32_logs", "heap_pressure_critical"),
        ("row", "SELECT heap_bytes,", "heap_pressure_critical"),
        ("rows", "SELECT ts, heap_bytes, heap_min_free_kb", "heap_pressure_critical"),
        ("rows", alerts._SETPOINT_DELIVERY_SQL, "setpoint_delivery_stuck"),
        ("row", alerts._DELIVERY_STILL_DIFFERS_SQL, "setpoint_delivery_stuck"),
    ],
)
def test_failed_read_keeps_affected_alert_and_other_checks_fire_with_failed_task_health(
    monkeypatch, method, sql, preserved
):
    conn = Scripted(
        rows={
            alerts.SOIL_DRYOUT_TARGETS_SQL: [
                {
                    "probe_column": "soil_moisture_south_1",
                    "sensor_id": "soil.south_1",
                    "occupancy_zone": "south",
                    "zone": "south",
                    "wilt_pct": 20.0,
                }
            ],
        },
        row={
            "FROM weather_forecast": {
                "latest_fetched_at": NOW,
                "age_s": 0,
                "current_horizon_hours": 2,
                "future_24h_hours": 24,
            },
            TEMP_SQL: {"ts": NOW, "temp_avg": 39.0},
            VPD_SQL: {"vpd_avg": 0.1},
            "oldest_sample_age_h": {
                "samples": 30,
                "min_pct": 50.0,
                "max_pct": 50.0,
                "latest_pct": 50.0,
                "oldest_sample_age_h": 2.4,
            },
        },
        val={alerts._HYDRO_PLANTING_SQL: True, "to_regclass('public.climate_action_log')": True},
    )
    getattr(conn, method)[sql] = OSError("read unavailable")
    found, failed = run_pass(monkeypatch, conn)
    assert failed
    assert preserved in conn.preserved
    assert preserved not in found
    assert ("vpd_extreme" if preserved == "temp_safety" else "temp_safety") in found
    # Check the real lifecycle, including old offline rows which otherwise age out.
    log = AlertLog(NOW)
    row = log.seed(alert_type=preserved, sensor_id="test", ts=NOW - timedelta(days=30), message="keep this")
    asyncio.run(load_alert_lifecycle()["_sync_monitor_alerts"](log, [], preserve_open_types=conn.preserved, now=NOW))
    assert row["resolved_at"] is None and row["message"] == "keep this"


def test_failed_evaluation_discards_partial_envelopes_and_continues(monkeypatch):
    async def broken_check(_conn, envelopes):
        envelopes.append({"alert_type": "heap_pressure_critical"})
        raise ValueError("unusable reading")

    monkeypatch.setattr(alerts, "_heap_check", broken_check)
    conn = Scripted(
        rows={
            alerts._SETPOINT_DELIVERY_SQL: [
                {
                    "parameter": "temp_low",
                    "since": NOW - timedelta(hours=1),
                    "age_s": 3600.0,
                }
            ]
        }
    )
    found, failed = run_pass(monkeypatch, conn)
    assert failed and "setpoint_delivery_stuck" in found
    assert "heap_pressure_critical" not in found
    assert {"heap_pressure_warning", "heap_pressure_critical"} <= conn.preserved


def test_cancellation_propagates_without_syncing_or_marking_failure(monkeypatch):
    conn = Scripted(row={alerts._CLOCK_SQL: asyncio.CancelledError()})
    run = TaskRun()
    token = current_run.set(run)
    try:
        with pytest.raises(asyncio.CancelledError):
            monitor_pass(monkeypatch, conn)
    finally:
        current_run.reset(token)
    assert not run.failed
    assert not hasattr(conn, "preserved")


def test_one_failed_soil_probe_does_not_hide_another_probes_dryout(monkeypatch):
    targets = [
        {
            "probe_column": column,
            "sensor_id": sensor,
            "occupancy_zone": zone,
            "zone": zone,
            "wilt_pct": 20.0,
        }
        for column, sensor, zone in (
            ("soil_moisture_south_1", "soil.south_1", "south"),
            ("soil_moisture_west", "soil.west", "west"),
        )
    ]
    conn = Scripted(
        rows={
            alerts.SOIL_DRYOUT_TARGETS_SQL: targets,
            alerts.ACTIVE_PLANTING_ZONES_SQL: [{"zone": "south"}, {"zone": "west"}],
        },
        row={
            "SELECT COUNT(soil_moisture_south_1)": OSError("probe read unavailable"),
            "SELECT COUNT(soil_moisture_west)": {
                "samples": 150,
                "min_pct": 14.0,
                "max_pct": 16.0,
                "latest_pct": 14.0,
                "oldest_sample_age_h": 2.4,
            },
        },
    )
    found, failed = run_pass(monkeypatch, conn)
    assert failed and "soil_dryout" in conn.preserved
    assert [a["sensor_id"] for a in found["soil_dryout"]] == ["soil.west.soil_moisture_west"]


def test_failed_silence_read_keeps_existing_fail_open_policy_and_failed_health(monkeypatch):
    conn = Scripted(
        rows={"FROM alert_silence": OSError("silences unavailable")},
        row={TEMP_SQL: {"ts": NOW, "temp_avg": 39.0}},
    )
    found, failed = run_pass(monkeypatch, conn)
    assert failed and "temp_safety" in found


@pytest.mark.parametrize("failure", ["coverage", "h3", "reconcile_evaluation", "reconcile_read"])
def test_one_coverage_evaluation_failure_keeps_completed_and_later_alerts(monkeypatch, failure):
    def broken(*_args):
        raise ValueError("unusable coverage reading")

    if failure == "coverage":
        failed_type = "power_meter_stale"
        monkeypatch.setattr(
            cov,
            "_CHECKS",
            tuple(
                (kind, sql, args, many, broken if kind == failed_type else judge)
                for kind, sql, args, many, judge in cov._CHECKS
            ),
        )
    elif failure == "h3":
        failed_type = "law_state_stale"
        monkeypatch.setattr(cov, "law_state_alert", broken)
    elif failure == "reconcile_evaluation":
        failed_type = "relay_counter_mismatch"
        monkeypatch.setattr(cov, "counter_mismatch_alerts", broken)
    else:
        failed_type = "relay_counter_mismatch"

        async def broken_read(_conn):
            raise ValueError("reconciliation unavailable")

        monkeypatch.setattr(cov, "_yesterdays_counters", broken_read)

    conn = Scripted(
        rows={
            cov.FORBIDDEN_PAIR_SQL: [
                {"equipment": "heat2", "state": True, "age_s": 400.0},
                {"equipment": "vent", "state": True, "age_s": 310.0},
            ],
            cov.RELAY_STARTS_SQL: [{"equipment": "heat2", "starts": 1000}],
        },
        row={
            cov.REVIEWER_WRITE_SQL: {
                "cutover": NOW - timedelta(hours=1),
                "n": 2,
                "newest": NOW,
                "parameters": ["vpd_high"],
                "sources": ["plan"],
            },
            cov.FURNACE_SQL: {
                "known": True,
                "lo": 65.0,
                "house": 55.0,
                "house_rows": 30,
                "on_fraction": 1.0,
                "outdoor": 20.0,
            },
        },
    )
    found, failed = run_pass(monkeypatch, conn)
    assert failed
    assert {"relay_pair_forbidden", "relay_starts_high", "reviewer_wrote_climate", "furnace_saturated"} <= found.keys()
    assert failed_type not in found
    # Beside it only checks without evidence in this pass, which say nothing about their open rows.
    kept = conn.preserved & set((*cov.COVERAGE_TYPES, *cov.H3_TYPES))
    assert failed_type in kept and kept - {failed_type} <= cov._UNPROVEN.keys()


@pytest.mark.parametrize("h3", [False, True])
def test_coverage_evaluation_cancellation_propagates(monkeypatch, h3):
    def cancelled(*_args):
        raise asyncio.CancelledError()

    if h3:
        monkeypatch.setattr(cov, "law_state_alert", cancelled)
    else:
        monkeypatch.setattr(cov, "_CHECKS", (("power_meter_stale", cov.POWER_METER_SQL, (), False, cancelled),))
    conn = Scripted()
    with pytest.raises(asyncio.CancelledError):
        run_pass(monkeypatch, conn)
    assert not hasattr(conn, "preserved")


@pytest.mark.parametrize("law_read_fails", [False, True])
def test_unknown_authoritative_band_does_not_fall_back_to_legacy_difference(monkeypatch, law_read_fails):
    conn = Scripted(
        rows={alerts.LAW_BAND_SQL: OSError("law read unavailable") if law_read_fails else []},
        row={
            "FROM v_band_device_divergence": {
                "max_temp_abs_diff": 5.0,
                "max_vpd_abs_diff": 0.0,
                "device_age_s": 30.0,
                "temp_target_abs_diff": None,
                "target_age_s": None,
            },
            TEMP_SQL: {"ts": NOW, "temp_avg": 39.0},
        },
    )
    found, failed = run_pass(monkeypatch, conn)
    assert failed is law_read_fails
    assert "temp_safety" in found
    assert ("band_device_db_divergence" in found) is not law_read_fails
    assert ("band_device_db_divergence" in conn.preserved) is law_read_fails
