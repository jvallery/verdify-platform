"""Alert coverage, host release 2 (contracts/alert-coverage.md): the pure judgements and the guarded cycle.

The SQL runs on a private PostgreSQL in tests/test_dashboard_db_coverage_alerts.py.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

from tasks import alerts  # noqa: E402
from tasks import coverage_alerts as cov  # noqa: E402

from verdify_schemas.alerts import AlertEnvelope  # noqa: E402


def valid(envelope: dict, severity: str = "warning") -> AlertEnvelope:
    env = AlertEnvelope.model_validate(envelope)
    assert env.severity == severity
    return env


T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def relay(equipment, state, age_s):
    return {"equipment": equipment, "state": state, "age_s": age_s}


def test_furnace_with_the_vent_open_for_5_minutes_raises_a_forbidden_pair():
    env = valid(cov.forbidden_pair_alert([relay("heat2", True, 400), relay("vent", True, 310)]))
    assert env.alert_type == "relay_pair_forbidden" and env.details["pairs"] == ["heat2+vent_open"]


def test_a_fan_with_the_vent_closed_raises_and_a_short_overlap_does_not():
    env = valid(cov.forbidden_pair_alert([relay("fan2", True, 320), relay("vent", False, 4000)]))
    assert env.details["pairs"] == ["fan2+vent_closed"]
    # 2026-11-05: fan2 ran 3 min before the vent opened; under the 5-minute hold.
    assert cov.forbidden_pair_alert([relay("fan2", True, 182), relay("vent", False, 4000)]) is None
    assert cov.forbidden_pair_alert([relay("fan1", True, 900), relay("vent", True, 900)]) is None
    assert cov.forbidden_pair_alert([relay("heat2", True, 900), relay("vent", False, 900)]) is None


def test_a_relay_chip_that_does_not_answer_raises():
    def chips(down, age_s=30.0):
        return {"value": json.dumps({"v": 1, "down": down, "failed_passes": [0, 31]}), "age_s": age_s}

    env = valid(cov.relay_chip_alert(chips(["0x25"])), "critical")
    assert env.alert_type == "relay_chip_down" and env.details == {"down": ["0x25"], "failed_passes": [0, 31]}
    assert "heaters" in env.message and "watering" not in env.message
    assert cov.relay_chip_alert(chips([])) is None  # commands that were lost for a moment were sent again
    assert cov.relay_chip_alert(chips(["0x25"], 900.0)) is None  # the controller silent: its own alerts speak
    assert cov.relay_chip_alert(None) is None  # a build without the entity
    assert cov.relay_chip_alert({"value": "unknown", "age_s": 1.0}) is None


def test_no_outdoor_source_for_15_minutes_raises():
    env = valid(cov.outdoor_source_alert({"current": "none", "newest_age_s": 30.0, "none_age_s": 960.0}))
    assert env.alert_type == "outdoor_source_none"
    assert cov.outdoor_source_alert({"current": "none", "newest_age_s": 30.0, "none_age_s": 600.0}) is None
    assert cov.outdoor_source_alert({"current": "station", "newest_age_s": 30.0, "none_age_s": None}) is None
    # The controller silent: its own alerts speak; a stale 'none' is not judged.
    assert cov.outdoor_source_alert({"current": "none", "newest_age_s": 1800.0, "none_age_s": 3600.0}) is None


def test_every_wall_probe_silent_with_the_case_sensor_reporting_raises():
    env = valid(cov.case_only_alert({"rows": 10, "wall_rows": 0, "case_rows": 10}), "critical")
    assert env.alert_type == "case_sensor_only"
    assert cov.case_only_alert({"rows": 10, "wall_rows": 1, "case_rows": 10}) is None
    assert cov.case_only_alert({"rows": 10, "wall_rows": 0, "case_rows": 0}) is None  # sensor_fault's case
    assert cov.case_only_alert({"rows": 2, "wall_rows": 0, "case_rows": 2}) is None


def test_init_past_300_seconds_of_uptime_is_a_stuck_boot():
    env = valid(cov.boot_stuck_alert({"mode_reason": "init", "uptime_s": 420.0}))
    assert env.alert_type == "boot_stuck"
    assert cov.boot_stuck_alert({"mode_reason": "init", "uptime_s": 60.0}) is None
    assert cov.boot_stuck_alert({"mode_reason": "law", "uptime_s": 4200.0}) is None
    assert cov.boot_stuck_alert({"mode_reason": "init", "uptime_s": None}) is None


def test_a_meter_channel_silent_for_30_minutes_raises():
    env = valid(cov.power_meter_alert({"ch0_age_s": 40.0, "ch1_age_s": 2000.0}))
    assert env.details["channels"] == ["ch1"]
    env = valid(cov.power_meter_alert({"ch0_age_s": None, "ch1_age_s": None}))
    assert env.details["channels"] == ["ch0", "ch1"]
    assert cov.power_meter_alert({"ch0_age_s": 1700.0, "ch1_age_s": 20.0}) is None


def switch(minute, equipment, state):
    return {"ts": T0 + timedelta(minutes=minute), "equipment": equipment, "state": state, "watts": None}


def meter(minute, watts):
    return {"ts": T0 + timedelta(minutes=minute), "equipment": None, "state": None, "watts": watts}


def test_a_fan_without_power_or_power_with_all_off_raises_after_two_readings():
    on = [switch(0, "fan1", True), meter(5, 0.0)]
    env = valid(cov.fan_fog_power_alert([*on, meter(10, 0.0)]))
    assert env.alert_type == "fan_fog_power_mismatch" and env.details["watts"] == {"fan 1": [0.0, 0.0]}
    assert "0 W and then 0 W with fan 1 on" in env.message
    assert cov.fan_fog_power_alert(on) is None
    assert cov.fan_fog_power_alert([switch(0, "fan1", True), meter(5, 105.0), meter(10, 105.0)]) is None
    assert cov.fan_fog_power_alert([*on, meter(10, 0.0), meter(15, 105.0)]) is None  # it turns again

    off = [switch(0, "fog", True), switch(2, "fog", False)]
    env = valid(cov.fan_fog_power_alert([*off, meter(5, 105.0), meter(10, 105.0)]))
    assert env.details["watts"] == {"nothing": [105.0, 105.0]}
    assert cov.fan_fog_power_alert([*off, meter(5, 0.0), meter(10, 0.0)]) is None


def test_a_reading_counts_30_seconds_after_the_last_change_and_the_good_fan_does_not_hide_the_dead_one():
    early = [switch(0, "fan2", True), meter(0.4, 0.0), meter(0.6, 0.0)]
    assert cov.fan_fog_power_alert(early) is None
    # The same state again, as after a reconnect, is no change.
    assert cov.fan_fog_power_alert([*early, switch(4.8, "fan2", True), meter(5, 0.0)]) is not None
    turns = []
    for start, fan, watts in ((0, "fan1", 0.0), (20, "fan2", 105.0), (40, "fan1", 0.0), (60, "fan2", 105.0)):
        turns += [switch(start, fan, True), meter(start + 3, watts), switch(start + 5, fan, False)]
    assert valid(cov.fan_fog_power_alert(turns)).details["watts"] == {"fan 1": [0.0, 0.0]}


def test_fog_warning_distinguishes_a_flat_counter_from_an_unknown_amount():
    row = {"day": date(2026, 2, 12), "minutes": 10.0, "gallons": 0.0}
    env = valid(cov.fog_without_water_alert(row))
    assert env.alert_type == "fog_without_water"
    assert env.details == {"day": "2026-02-12", "minutes": 10.0, "gallons": 0.0}
    unknown = valid(cov.fog_without_water_alert({**row, "gallons": None}))
    assert "cannot be measured" in unknown.message and unknown.details["gallons"] is None
    assert cov.fog_without_water_alert({**row, "gallons": 1.0}) is None
    assert cov.fog_without_water_alert(None) is None


def circuit(lamp="grow_light_main", **seen):
    row = {"wanted_on": False, "told_at": "20:00", "read_at": "Sun 20:16", "waited_min": 16.0, "read_age_min": 1.0}
    return {"lamp": lamp, **row, "followed": False, **seen}


def test_lamps_that_do_not_follow_or_do_not_answer_raise_one_warning():
    env = valid(cov.lamps_alert([circuit(), circuit("grow_light_grow", wanted_on=True)]))
    assert env.alert_type == "lamps_not_following"
    assert env.details == {"still": {"main lights": "on", "grow lights": "off"}, "unread": []}
    assert "main lights: told off at 20:00, still on; grow lights: told on at 20:00, still off" in env.message
    assert cov.lamps_alert([circuit(followed=True), circuit(waited_min=14.0)]) is None
    # 116 minutes without a reading, as on 29 November 2026, is not enough; 3 hours are.
    assert cov.lamps_alert([circuit(waited_min=-5.0, read_age_min=116.0)]) is None
    env = valid(
        cov.lamps_alert([circuit(read_age_min=181.0), circuit("grow_light_grow", read_at=None, read_age_min=None)])
    )
    assert env.details == {"still": {}, "unread": ["main lights", "grow lights"]}
    assert env.message == (
        "Lamps do not report (main lights: no reading since Sun 20:16; grow lights: no reading for two days)"
    )
    # No command in two days: nothing to follow, but the readings are still expected.
    quiet = {"wanted_on": None, "told_at": None, "waited_min": None, "followed": None}
    assert cov.lamps_alert([circuit(**quiet)]) is None
    assert cov.lamps_alert([circuit(**quiet, read_age_min=181.0)])["details"]["unread"] == ["main lights"]


def record_row(**over):
    whole = {"record": True, "record_partial": False, "compliance": True, "compliance_partial": False}
    return {"after_six": True, "day": date(2026, 11, 15), **whole, **over}


def test_yesterdays_record_missing_after_six_raises():
    row = record_row(record=False)
    env = valid(cov.daily_record_alert(row))
    assert env.details == {"day": "2026-11-15", "missing": ["record"]}
    assert env.message == "Yesterday's (2026-11-15) daily record not written"
    assert cov.daily_record_alert({**row, "after_six": False}) is None
    assert cov.daily_record_alert(record_row()) is None


@pytest.mark.parametrize("name", ["record", "compliance"])
def test_yesterdays_partial_row_after_six_raises_and_is_named(name):
    row = record_row(**{f"{name}_partial": True})
    env = valid(cov.daily_record_alert(row))
    assert env.details == {"day": "2026-11-15", "missing": [name]}
    assert env.message == f"Yesterday's (2026-11-15) daily {name} stored before the day was over and not renewed"
    assert cov.daily_record_alert({**row, "after_six": False}) is None


def test_an_absent_and_a_partial_row_are_told_apart():
    env = valid(cov.daily_record_alert(record_row(record_partial=True, compliance=False)))
    assert env.details["missing"] == ["record", "compliance"]
    assert env.message == (
        "Yesterday's (2026-11-15) daily compliance not written; "
        "daily record stored before the day was over and not renewed"
    )


def test_an_hour_mostly_3_degrees_below_the_band_raises_and_a_mixed_hour_does_not():
    row = {"lo": 70.0, "hi": 83.0, "total": 60, "cold": 58, "hot": 0, "mean_f": 64.2}
    env = valid(cov.temp_band_alert(row))
    assert env.details["side"] == "cold" and env.details["fraction"] == 0.97
    assert cov.temp_band_alert({**row, "cold": 40}) is None
    assert cov.temp_band_alert({**row, "total": 20, "cold": 20}) is None
    assert cov.temp_band_alert({**row, "lo": None}) is None


def test_relay_starts_above_the_rollback_criteria_raise():
    env = valid(cov.relay_starts_alert([{"equipment": "heat1", "starts": 13}, {"equipment": "fog", "starts": 15}]))
    assert env.details["starts"] == {"heat1": 13}
    assert cov.relay_starts_alert([{"equipment": "fog", "starts": 15}, {"equipment": "vent", "starts": 12}]) is None
    assert cov.relay_starts_alert([{"equipment": "fog", "starts": 16}])["details"]["starts"] == {"fog": 16}


def test_one_failing_read_skips_its_alert_keeps_its_type_and_the_rest_still_run():
    class Conn:
        async def fetchrow(self, sql, *args):
            if sql is cov.CASE_ONLY_SQL:
                raise RuntimeError("relation does not exist")
            if sql is cov.BOOT_STUCK_SQL:
                return {"mode_reason": "init", "uptime_s": 900.0}
            return None

        async def fetch(self, sql, *args):
            return []

    found, kept, _unproven = asyncio.run(cov.coverage_cycle(Conn()))
    assert kept == frozenset({"case_sensor_only"})
    assert [a["alert_type"] for a in found] == ["boot_stuck"]


def test_the_cycle_is_registered_in_the_monitor_and_its_failed_types_kept_open():
    import inspect

    monitor = inspect.getsource(alerts.alert_monitor)
    assert "coverage_alerts, failed, unproven = await coverage_cycle(conn)" in monitor
    assert set(cov.COVERAGE_TYPES) == {check[0] for check in cov._CHECKS}


def test_change_only_entities_raise_no_sensor_offline():
    rows = [
        {"sensor_id": "equipment.sntp_status", "type": "equipment", "staleness_ratio": 9.0},
        {"sensor_id": "state.lead_fan", "type": "system_state", "staleness_ratio": 9.0},
        {"sensor_id": "climate.temp_north", "type": "temperature", "staleness_ratio": 3.0},
    ]
    assert [a["sensor_id"] for a in alerts._sensor_offline_alerts(rows)] == ["climate.temp_north"]


def test_soil_dryout_skips_an_offline_probe_and_holds_until_one_point_above_wilt():
    open_rows = [
        {"alert_type": "soil_sensor_offline", "sensor_id": "soil.west"},
        {"alert_type": "soil_dryout", "sensor_id": "soil.south_1.soil_moisture_south_1"},
    ]
    assert cov.soil_probe_offline(open_rows, "soil.west", "soil_moisture_west")
    assert not cov.soil_probe_offline(open_rows, "soil.south_1", "soil_moisture_south_1")
    key = "soil.south_1.soil_moisture_south_1"
    assert cov.soil_dryout_hold(open_rows, key, 20.4, 20.0)  # the 2026-11-02..04 flaps hovered here
    assert not cov.soil_dryout_hold(open_rows, key, 21.0, 20.0)
    assert not cov.soil_dryout_hold(open_rows, "soil.west.soil_moisture_west", 10.0, 20.0)
    assert not cov.soil_dryout_hold(open_rows, key, None, 20.0)
