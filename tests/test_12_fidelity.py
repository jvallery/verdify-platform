"""Exercise the ingestor, registry, and lighting audit without a running stack."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

_INGESTOR_PATH = str(Path(__file__).resolve().parent.parent / "ingestor")
if _INGESTOR_PATH not in sys.path:
    sys.path.insert(0, _INGESTOR_PATH)

# ingestor.py loads the DSN from env at import time. Provide harmless
# defaults so the module imports in a test-only context without a real DB.
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_PASSWORD", "test")
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test")

import ingestor  # noqa: E402
from verdify_schemas.tunable_registry import (  # noqa: E402
    PLANNER_PUSHABLE_REG,
    REGISTRY,
    SCHEDULED_POLICY_REG,
)


def test_setpoint_ranges_covers_the_band_limits():
    """The cfg_readback range-check applies the same _SETPOINT_RANGES the
    setpoint_changes path uses. The safety rails left with the third flash
    (release 4 deleted their rows); the band limits stay in the table."""
    expected = {
        "temp_high",
        "temp_low",
        "vpd_high",
        "vpd_low",
    }
    assert expected <= set(ingestor._SETPOINT_RANGES.keys()), (
        f"_SETPOINT_RANGES missing: {expected - set(ingestor._SETPOINT_RANGES.keys())}"
    )


def test_setpoint_ranges_reject_zero_for_temp_low():
    """Concrete check: temp_low=0 is out of range. on_state_change's
    cfg_readback path (Sprint 24.9) drops this instead of storing it."""
    lo, hi = ingestor._SETPOINT_RANGES["temp_low"]
    assert not (lo <= 0.0 <= hi), "0 must fall OUTSIDE temp_low range"
    # Valid operational value is inside
    assert lo <= 60.0 <= hi


def test_setpoint_ranges_accepts_realistic_values():
    """Valid operational values must NOT be rejected."""
    r = ingestor._SETPOINT_RANGES
    assert r["temp_low"][0] <= 65.0 <= r["temp_low"][1]
    assert r["temp_high"][0] <= 78.0 <= r["temp_high"][1]
    assert r["vpd_low"][0] <= 0.8 <= r["vpd_low"][1]
    assert r["vpd_high"][0] <= 1.5 <= r["vpd_high"][1]


def test_band_trace_params_have_sensor_registry_readbacks():
    """The canonical band trace depends on cfg_* readbacks for all band params."""
    import entity_map

    from verdify_schemas.tunable_registry import REGISTRY

    for param in ("temp_low", "temp_high", "vpd_low", "vpd_high"):
        assert param in REGISTRY
        assert REGISTRY[param].push_owner == "band"
        assert param in set(entity_map.SETPOINT_MAP.values())
        assert param in set(entity_map.CFG_READBACK_MAP.values())


def test_per_circuit_lighting_thresholds_are_schedule_owned_scheduled_policy():
    """Per-circuit lighting knobs are schedule-layer owned, not planner-pushable.

    The live DB shows Iris pushes the gl_main_*/gl_grow_*/sw_gl_*_auto_mode
    cluster 0x; the band/schedule writer drives them from
    fn_lighting_minutes_policy. They were reclassified out of the
    planner-pushable surface into scheduled_policy (push_owner='schedule',
    planner_pushable=False) while keeping Tier 2 standing + cfg_* readbacks.
    #1477 retired the legacy shared gl_* values and the per-circuit DLI targets
    with their firmware entities.
    """
    for param in ("gl_lux_threshold", "gl_lux_hysteresis", "gl_main_dli_target", "gl_grow_dli_target"):
        assert param not in REGISTRY
    for param in (
        "gl_main_target_light_minutes",
        "gl_main_lux_threshold",
        "gl_main_lux_hysteresis",
        "gl_main_sunrise_hour",
        "gl_main_sunset_hour",
        "gl_main_min_on_s",
        "gl_main_min_off_s",
        "gl_grow_target_light_minutes",
        "gl_grow_lux_threshold",
        "gl_grow_lux_hysteresis",
        "gl_grow_sunrise_hour",
        "gl_grow_sunset_hour",
        "gl_grow_min_on_s",
        "gl_grow_min_off_s",
        "sw_gl_main_auto_mode",
        "sw_gl_grow_auto_mode",
    ):
        assert param in REGISTRY
        assert not REGISTRY[param].planner_pushable
        assert REGISTRY[param].push_owner == "schedule"
        assert REGISTRY[param].control_class == "scheduled_policy"
        assert REGISTRY[param].tier == 2
        assert param not in PLANNER_PUSHABLE_REG
        assert param in SCHEDULED_POLICY_REG


def test_lighting_automation_audit_static_passes():
    """The lighting audit is the prompt-to-artifact guard for the per-circuit
    lighting control story.
    """
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "scripts/audit-lighting-automation.py"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_integer_diagnostic_parser_preserves_epoch_string_precision():
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "1779093872") == 1779093872
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "1779093872.0") == 1779093872
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "1779093872.5") is None
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "invalid") is None


def test_grafana_render_cache_warmer_is_retired():
    """The Grafana render-cache-warm timer/service and its warmer script were
    retired (issue #60): the timer had been dead since 2026-05-25 emitting HTTP
    500s from the headless-Chromium `/render/d-solo/...` path, and the whole web
    tier (grafana + renderer + proxy) is migrating to k3s where observability is
    handed to nexus. The warmer was a pure cache-priming optimization — removing
    it warms nothing on a schedule but breaks no dashboard (PNG/iframe embeds
    still render on first request). This test locks in the retirement so the
    dead units/script do not silently return.
    """
    assert not Path("scripts/warm-grafana-render-cache.py").exists()
    assert not Path("systemd/verdify-grafana-render-cache-warm.service").exists()
    assert not Path("systemd/verdify-grafana-render-cache-warm.timer").exists()


def test_dispatcher_coerces_registry_bounds_before_insert_and_push():
    import tasks

    high_value, high_reason = tasks._coerce_registry_value("mister_water_budget_gal", 320.0)
    assert high_value == 300.0
    assert high_reason is not None
    assert "nearest_safe=300" in high_reason

    low_value, low_reason = tasks._coerce_registry_value("outdoor_staleness_max_s", 0)
    assert low_value == 120.0
    assert low_reason is not None
    assert "nearest_safe=120" in low_reason

    switch_value, switch_reason = tasks._coerce_registry_value("sw_occupancy_inhibit", 2.0)
    assert switch_value is None
    assert switch_reason is not None
    assert "outside registry switch values [0, 1]" in switch_reason


def test_climate_action_log_treats_served_wet_assist_as_allowed():
    original_system = dict(ingestor.state.system)
    try:
        ingestor.state.system["vent_mist_assist_status"] = "blocked:pulse_gap"

        assert ingestor._climate_wet_assist_status("VENT_COOL_MIST_ASSIST", "served", False) == (True, None)
        assert ingestor._climate_wet_assist_status("VENT_COOL_MIST_ASSIST", "pulse_gap", False) == (True, None)

        ingestor.state.system["vent_mist_assist_status"] = "blocked:dew_margin"
        assert ingestor._climate_wet_assist_status("VENT_COOL_MIST_ASSIST", "pulse_gap", False) == (
            False,
            "dew_margin",
        )
    finally:
        ingestor.state.system.clear()
        ingestor.state.system.update(original_system)


def test_climate_action_log_prefers_final_fog_block_reason():
    assert ingestor._climate_fog_assist_status("VENT_COOL_FOG_ASSIST", "none", "resource_budget") == (
        False,
        "resource_budget",
    )
    assert ingestor._climate_fog_assist_status("VENT_COOL_FOG_ASSIST", "none", "vent_interlock") == (
        False,
        "vent_interlock",
    )
    assert ingestor._climate_fog_assist_status("VENT_COOL_FOG_ASSIST", "time_window", "none") == (
        False,
        "time_window",
    )
    assert ingestor._climate_fog_assist_status("VENT_COOL_FOG_ASSIST", "none", "served") == (
        True,
        "served",
    )
    assert ingestor._climate_fog_assist_status("VENT_COOL", "none", "served") == (False, "served")


def test_heap_guard_is_all_or_nothing_for_dispatcher_snapshot():
    import tasks

    assert not hasattr(tasks, "HEAP_RECOVERY_PRIORITY_PARAMS")
    assert not hasattr(tasks, "_heap_push_recovery_limited")
    assert tasks._heap_push_defer_active(False, 78.0, 58.0) is False
    assert tasks._heap_push_defer_active(True, 78.0, 58.0) is False
    assert tasks._heap_push_defer_active(True, None, None) is True
    assert tasks._heap_push_defer_active(False, 29.9, 58.0) is True
    assert tasks._heap_push_defer_active(False, 78.0, 17.9) is True

    required = {
        "irrig_wall_start_hour",
        "irrig_wall_start_min",
        "irrig_wall_fert_duration_min",
        "irrig_wall_fert_days_mask",
        "irrig_center_start_hour",
        "irrig_center_start_min",
        "irrig_center_fert_duration_min",
        "irrig_center_fert_days_mask",
    }
    assert required <= tasks.IRRIGATION_SCHEDULE_PARAMS


def test_center_root_zone_runoff_mapping_is_ready_for_instrumentation():
    import entity_map
    import tasks

    assert entity_map.ESPHOME_FEEDBACK_MAP["center_soil_moisture____"] == "moisture_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_root_zone_moisture____"] == "moisture_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_root_zone_soil_moisture____"] == "moisture_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["middle_substrate_vwc"] == "moisture_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["middle_substrate_moisture"] == "moisture_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["middle_substrate_moisture____"] == "moisture_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_ph"] == "ph_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_drain_ph"] == "ph_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_leachate_ph"] == "ph_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_ec"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_ec_ms_cm"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_ec_u_s_cm"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_ec___s_cm_"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_ec____s___cm_"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_drain_ec_us_cm"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_drain_ec___s_cm_"] == "ec_runoff_center"
    assert entity_map.ESPHOME_FEEDBACK_MAP["center_runoff_conductivity"] == "ec_runoff_center"
    assert "center_root_zone_moisture____" not in entity_map.CLIMATE_MAP
    assert "drain_tds" not in entity_map.ESPHOME_FEEDBACK_MAP
    assert entity_map.FEEDBACK_VALUE_RANGES["moisture_center"] == (0.0, 100.0)
    assert entity_map.FEEDBACK_VALUE_RANGES["ph_runoff_center"] == (0.0, 14.0)
    assert entity_map.FEEDBACK_VALUE_RANGES["ec_runoff_center"] == (0.0, None)
    assert entity_map.normalize_feedback_value("moisture_center", "100.0") == 100.0
    assert entity_map.normalize_feedback_value("moisture_center", "100.1") is None
    assert entity_map.normalize_feedback_value("ph_runoff_center", "14.1") is None
    assert entity_map.normalize_feedback_value("ec_runoff_center", "-1") is None
    # VD-48 (HA-06): center feedback joins the ESP32 Modbus bus; the Home
    # Assistant alias map and the legacy sync script are gone.
    assert not hasattr(tasks, "_CENTER_FEEDBACK_MAP")
    assert not Path("scripts/ha-sensor-sync.py").exists()


def test_ingestor_records_esphome_feedback_with_value_ranges():
    original_climate = ingestor.state.climate.copy()
    try:
        ingestor.state.climate.clear()

        assert ingestor._record_climate_sensor("center_root_zone_moisture____", 42.0) is True
        assert ingestor.state.climate["moisture_center"] == 42.0

        assert ingestor._record_climate_sensor("center_root_zone_moisture____", 101.0) is True
        assert ingestor.state.climate["moisture_center"] == 42.0

        assert ingestor._record_climate_sensor("center_runoff_ph", 14.1) is True
        assert "ph_runoff_center" not in ingestor.state.climate

        assert ingestor._record_climate_sensor("avg_temp___f_", 65.5) is True
        assert ingestor.state.climate["temp_avg"] == 65.5

        assert ingestor._record_climate_sensor("unmapped_feedback", 1.0) is False
    finally:
        ingestor.state.climate.clear()
        ingestor.state.climate.update(original_climate)


def test_write_clamp_audit_rows_marks_unchanged_guardrail_holds():
    import tasks

    class FakeConn:
        def __init__(self):
            self.calls = []

        async def execute(self, sql, *args):
            self.calls.append((sql, args))

    conn = FakeConn()
    rows = [
        {
            "parameter": "fog_escalation_kpa",
            "requested": 0.9,
            "applied": 0.2,
            "band_lo": 0.0,
            "band_hi": 0.2,
            "reason": "forced_on_guardrail",
            "plan_id": "iris-test",
            "plan_ts": None,
            "trigger_id": None,
            "planner_instance": "opus",
        }
    ]

    written = asyncio.run(tasks._write_clamp_audit_rows(conn, rows, set()))

    assert written == 1
    assert len(conn.calls) == 1
    args = conn.calls[0][1]
    assert args[0] == "fog_escalation_kpa"
    assert args[6] == "held_by_guardrail"
    assert args[7] == "iris-test"
    assert args[10] == "opus"
