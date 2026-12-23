"""Drift guards for typed alert detail payloads."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from verdify_schemas.alerts import (
    ALERT_ENVELOPE_ADAPTER,
    ALERT_TYPES,
    AlertEnvelope,
    AlertValidationFailedAlert,
    BandAnchorDbReadFailedAlert,
    BandDeviceDbDivergenceAlert,
    BandFnNullAlert,
    BootStuckAlert,
    CaseSensorOnlyAlert,
    ClimateActionProofStaleAlert,
    ClockUnconfirmedAlert,
    ComponentExperimentIntegrityAlert,
    DailyRecordMissingAlert,
    DailyReviewMissedAlert,
    DeployOverrideAlert,
    DryingMeterFaultAlert,
    DryingRefusedAllDayAlert,
    ESP32PushFailedAlert,
    ESP32RebootAlert,
    FanFogPowerMismatchAlert,
    FirmwareReliefCeilingAlert,
    FirmwareVentLatchedAlert,
    FirmwareVersionMismatchAlert,
    FogWithoutWaterAlert,
    ForecastActionAlert,
    ForecastDeviationAlert,
    FurnaceSaturatedAlert,
    HeapPressureCriticalAlert,
    HeapPressureWarningAlert,
    HeatManualOverrideAlert,
    HeatNoPowerAlert,
    HeatStagingInversionAlert,
    HouseBandDriftAlert,
    HouseColdAlert,
    HouseTempBandDriftAlert,
    IrrigationFeedbackGapAlert,
    IrrigationFenceBreachAlert,
    IrrigationLineFaultedAlert,
    IrrigationRunMissedAlert,
    LawConstantsMismatchAlert,
    LawStateStaleAlert,
    LeakDetectedAlert,
    LightingCfgThresholdDriftAlert,
    McpUnreachableAlert,
    OutdoorIntakeOnlyAlert,
    OutdoorNoneIndoorDegradedAlert,
    OutdoorSourceNoneAlert,
    OwnerValueChangedAlert,
    PayloadRejectedAlert,
    PlanContextFailedAlert,
    PlannerBandOwnershipDriftAlert,
    PlannerEvaluationMissedAlert,
    PlannerGatewayDeliveryFailedAlert,
    PlannerPlanHorizonMissingAlert,
    PlannerRequiredPlanMissedAlert,
    PlannerStaleAlert,
    PlannerToolDependencyFailedAlert,
    PlannerTriggerSlaTimeoutAlert,
    PlannerTunableRangeDriftAlert,
    PlanNotDeliveredAlert,
    PowerMeterStaleAlert,
    ProbesDisagreeAlert,
    RelayCounterMismatchAlert,
    RelayCountersBackstepAlert,
    RelayPairForbiddenAlert,
    RelayStartsHighAlert,
    RelayStuckAlert,
    ReservoirOutOfRangeAlert,
    ReviewerWroteClimateAlert,
    SafetyInvalidAlert,
    SensorFaultAlert,
    SensorOfflineAlert,
    SetpointDeliveryStuckAlert,
    SetpointUnconfirmedAlert,
    SiteContentStaleAlert,
    SoilDryoutAlert,
    SoilSensorOfflineAlert,
    TelemetryStallAlert,
    TempSafetyAlert,
    TunableZeroVarianceAlert,
    UtilityOutOfBaselineAlert,
    VentMoistureCapacityLimitAlert,
    VentVpdMoistureGapAlert,
    VpdExtremeAlert,
    VpdStressAlert,
    WettingBelowVpdBandAlert,
    WriterAbsentAlert,
)

NOW = "2026-05-01T12:00:00+00:00"

CASES = {
    "component_experiment_integrity": (
        ComponentExperimentIntegrityAlert,
        {
            "experiment_id": "11111111-1111-4111-8111-111111111111",
            "lifecycle_status": "running",
            "execution_phase": "randomized",
            "admission_state": "baseline_recovery",
            "safety_state": "baseline_recovery",
            "reason": "baseline_recovery_in_progress",
            "operation_kind": "baseline_recovery",
            "observation_truth": "exact",
            "observation_age_seconds": 12,
            "open_exposure_count": 0,
            "writer_generation": 4,
            "connection_generation": 9,
            "outcomes_complete": False,
            "rollback_ready": True,
        },
    ),
    "writer_absent": (
        WriterAbsentAlert,
        {"lease_found": True, "lease_age_s": 421.5, "threshold_s": 180.0},
    ),
    "telemetry_stall": (
        TelemetryStallAlert,
        {"climate_age_s": 1240.0, "threshold_s": 600.0},
    ),
    "deploy_override": (
        DeployOverrideAlert,
        {"gate": "48h-bake", "reason": "attended active-dev deploy, Jason on site", "sha": "09ee886"},
    ),
    "irrigation_fence_breach": (
        IrrigationFenceBreachAlert,
        {
            "rule": "blocked_fert_path_on",
            "equipment": "mister_south_fert",
            "observed_at": NOW,
            "context": {"state": True},
        },
    ),
    "irrigation_run_missed": (
        IrrigationRunMissedAlert,
        {
            "line_id": "L01",
            "slot_id": 4,
            "local_day": "2026-11-02",
            "planned_start": NOW,
            "rule": "reported_missed",
            "reason": "sf",
        },
    ),
    "irrigation_line_faulted": (
        IrrigationLineFaultedAlert,
        {"line_id": "L07", "fault_until": NOW},
    ),
    "planner_tool_dependency_failed": (
        PlannerToolDependencyFailedAlert,
        {
            "tool": "lessons_search",
            "reason": "embedding_credential_missing",
            "embedding_model": "embed.main",
            "embedding_dimensions": 2560,
        },
    ),
    "alert_validation_failed": (
        AlertValidationFailedAlert,
        {
            "original_alert_type": "planner_required_plan_missed",
            "original_severity": "critical",
            "validation_error": "2 validation errors for AlertEnvelope ...",
            "producer": "alert_monitor",
        },
    ),
    "band_anchor_db_read_failed": (
        BandAnchorDbReadFailedAlert,
        {"origin": "defaults(table-error)"},
    ),
    "band_device_db_divergence": (
        BandDeviceDbDivergenceAlert,
        {"max_temp_abs_diff": 4.1, "max_vpd_abs_diff": 0.52, "device_age_s": 35.0},
    ),
    "band_fn_null": (
        BandFnNullAlert,
        {"band_row_null": True, "zone_row_null": False, "house_row_null": True},
    ),
    "climate_action_proof_stale": (
        ClimateActionProofStaleAlert,
        {"age_s": 360, "latest_ts": NOW, "proof_missing": "relay_truth"},
    ),
    "site_content_stale": (
        SiteContentStaleAlert,
        {
            "age_s": 2592000,
            "max_updated_at": NOW,
            "rows_refreshed": 0,
            "window_s": 108000,
            "corpus_roots": ["/app/docs"],
        },
    ),
    "esp32_push_failed": (
        ESP32PushFailedAlert,
        {"error": "timeout", "change_count": 3},
    ),
    "setpoint_delivery_stuck": (
        SetpointDeliveryStuckAlert,
        {
            "differing": 2,
            "params": ["mister_engage_kpa", "temp_low"],
            "oldest_since": NOW,
        },
    ),
    # NOTE: the dispatcher's terminal-failure shape (failure_reasons/parameters,
    # no `error`) is round-tripped in test_alert_producer_payloads.py.
    "esp32_reboot": (
        ESP32RebootAlert,
        {"uptime_s": 42.0, "reset_reason": "Task WDT", "restarts_60m": 1, "firmware_version": "2026.11.16.a"},
    ),
    "firmware_relief_ceiling": (
        FirmwareReliefCeilingAlert,
        {"relief_cycle_count": 3, "ceiling_default": 3},
    ),
    "firmware_vent_latched": (
        FirmwareVentLatchedAlert,
        {"vent_latch_timer_s": 1200},
    ),
    "firmware_version_mismatch": (
        FirmwareVersionMismatchAlert,
        {
            "expected_firmware_version": "2026.4.27.2040.c1a6403",
            "live_firmware_version": "2026.4.27.2009.2b5f2a5",
            "diagnostics_ts": NOW,
            "pin_source": "state/expected-firmware-version",
        },
    ),
    "forecast_deviation": (
        ForecastDeviationAlert,
        {
            "deviations": [
                {
                    "parameter": "solar_w_m2",
                    "observed": 190.0,
                    "forecasted": 720.0,
                    "delta": 530.0,
                    "threshold": 180.0,
                    "unit": "W/m2",
                    "cooldown_min": 45,
                    "triggered": True,
                    "normalized_excess": 1.944,
                    "recent_cycles": 2,
                }
            ],
            "reason": "Forecast deviation: solar_w_m2",
            "max_abs_deviation": 1.944,
            "consecutive_cycles": 2,
            "planner_event_type": "FORECAST_DEVIATION",
            "source": "forecast_deviation_check",
        },
    ),
    "heap_pressure_critical": (
        HeapPressureCriticalAlert,
        {
            "equipment": "heap_pressure_critical",
            "equipment_ts": NOW,
            "last_true_ts": NOW,
            "heap_free_kb": 12.5,
            "heap_min_free_kb": 3.0,
            "heap_largest_free_block_kb": 18.0,
            "heap_low_watermark_warning": True,
            "heap_fragmentation_warning": True,
            "heap_diag_ts": NOW,
            "critical_logs_30m": 1,
            "healthy_heap_samples_after_event": 0,
            "last_critical_log_ts": NOW,
            "last_critical_log_message": "Heap pressure CRITICAL",
        },
    ),
    "heap_pressure_warning": (
        HeapPressureWarningAlert,
        {
            "equipment": "heap_pressure_warning",
            "equipment_ts": NOW,
            "last_true_ts": NOW,
            "heap_free_kb": 28.5,
            "heap_min_free_kb": 3.0,
            "heap_largest_free_block_kb": 29.0,
            "heap_low_watermark_warning": True,
            "heap_fragmentation_warning": False,
            "heap_diag_ts": NOW,
            "warning_logs_30m": 1,
            "healthy_heap_samples_after_event": 2,
            "last_warning_log_ts": NOW,
            "last_warning_log_message": "Heap pressure WARNING",
        },
    ),
    "heat_manual_override": (
        HeatManualOverrideAlert,
        {"watts": 1200, "samples": 3},
    ),
    "heat_no_power": (
        HeatNoPowerAlert,
        {"on_since": NOW, "samples": 3, "max_watts": 19.0},
    ),
    "relay_pair_forbidden": (RelayPairForbiddenAlert, {"pairs": ["heat2+vent_open"], "held_s": 130.0}),
    "outdoor_source_none": (OutdoorSourceNoneAlert, {"none_s": 960.0}),
    "case_sensor_only": (CaseSensorOnlyAlert, {"rows": 10, "case_rows": 10}),
    "boot_stuck": (BootStuckAlert, {"uptime_s": 420.0}),
    "power_meter_stale": (PowerMeterStaleAlert, {"channels": ["ch1"], "age_s": {"ch1": None}}),
    "fan_fog_power_mismatch": (FanFogPowerMismatchAlert, {"watts": {"fan 1": [0.0, 0.0]}}),
    "fog_without_water": (FogWithoutWaterAlert, {"day": "2026-02-12", "minutes": 14.3, "gallons": 0.0}),
    "daily_record_missing": (DailyRecordMissingAlert, {"day": "2026-11-15", "missing": ["record"]}),
    "house_temp_band_drift": (
        HouseTempBandDriftAlert,
        {"side": "cold", "fraction": 0.95, "band_low": 70.0, "band_high": 83.0},
    ),
    "relay_starts_high": (RelayStartsHighAlert, {"starts": {"heat1": 14}}),
    "reviewer_wrote_climate": (
        ReviewerWroteClimateAlert,
        {"rows": 1, "sources": ["iris"], "parameters": ["vpd_high"], "newest": NOW, "cutover": NOW},
    ),
    "law_state_stale": (LawStateStaleAlert, {"age_s": 240.0, "uptime_s": 3600.0}),
    "wetting_below_vpd_band": (
        WettingBelowVpdBandAlert,
        {"relays": ["fog"], "vpd_max": 0.5, "vpd_low": 0.6},
    ),
    "drying_meter_fault": (DryingMeterFaultAlert, {"backsteps": {"s": [100, 40]}, "stalled_s": None}),
    "relay_counters_backstep": (RelayCountersBackstepAlert, {"backsteps": {"h1": [12, 3]}}),
    "utility_out_of_baseline": (
        UtilityOutOfBaselineAlert,
        {"day": "2026-11-15", "over": {"gas_therm": [9.0, 3.2]}, "meter_coverage_pct": 95.0},
    ),
    "drying_refused_all_day": (DryingRefusedAllDayAlert, {"day": "2026-11-15", "wanted": 300, "cost": 300}),
    "probes_disagree": (
        ProbesDisagreeAlert,
        {"rows": 30, "disagreeing": 29, "max_spread_f": 7.5, "off_median": ["temp_west"]},
    ),
    "owner_value_changed": (OwnerValueChangedAlert, {"changed": {"mister_engage_delay_s": [30.0, 45.0]}}),
    "outdoor_none_indoor_degraded": (
        OutdoorNoneIndoorDegradedAlert,
        {"none_s": 720.0, "fewest_wall_probes": 3, "case_only": False},
    ),
    "outdoor_intake_only": (OutdoorIntakeOnlyAlert, {"intake_s": 1900.0}),
    "furnace_saturated": (FurnaceSaturatedAlert, {"on_fraction": 0.95, "house_f": 55.2, "band_low_f": 58.0}),
    "relay_counter_mismatch": (
        RelayCounterMismatchAlert,
        {
            "day": "2026-11-17",
            "equipment": "fan1",
            "counter_starts": 40,
            "record_starts": 31,
            "counter_run_s": 9000,
            "record_run_s": 8100.0,
        },
    ),
    "plan_not_delivered": (
        PlanNotDeliveredAlert,
        {"plan_created_at": NOW, "last_confirmed_at": None},
    ),
    "clock_unconfirmed": (
        ClockUnconfirmedAlert,
        {"offset_s": 690.0, "sntp_invalid_30m": False},
    ),
    "heat_staging_inversion": (
        HeatStagingInversionAlert,
        {
            "heat2_on_since": NOW,
            "duration_s": 90.0,
            "temp_avg": 61.2,
            "temp_low": 62.0,
            "d_heat_stage_2": 3.0,
        },
    ),
    "house_band_drift": (
        HouseBandDriftAlert,
        {
            "actual_vpd": 0.74,
            "actual_rh": 86.0,
            "band_low": 0.9,
            "band_high": 1.25,
            "band_target": 1.05,
            "wet_frac": 0.84,
            "dry_frac": 0.0,
        },
    ),
    "irrigation_feedback_gap": (
        IrrigationFeedbackGapAlert,
        {
            "feedback_key": "south_soil_probe_1",
            "signal": "soil_moisture_south_1",
            "status": "stuck_zero",
            "latest_value": 0.0,
            "last_sample_ts": NOW,
            "required_action": "Repair or replace south soil probe 1.",
            "view_details": {"samples_24h": 1434, "positive_samples_24h": 0},
        },
    ),
    "leak_detected": (
        LeakDetectedAlert,
        {"since": NOW},
    ),
    "plan_context_failed": (
        PlanContextFailedAlert,
        {"reason": "timeout", "stderr": "planner context failed", "exit_code": 124},
    ),
    "planner_band_ownership_drift": (
        PlannerBandOwnershipDriftAlert,
        {
            "band_owned_params": ["temp_low", "temp_high", "vpd_low", "vpd_high"],
            "offenders": [{"parameter": "temp_low", "plan_id": "p1", "source": "iris", "rows": 1}],
        },
    ),
    "mcp_unreachable": (
        McpUnreachableAlert,
        {"url": "http://verdify-mcp:8000/mcp", "consecutive_failures": 3},
    ),
    "forecast_action_alert": (
        ForecastActionAlert,
        {
            "rule_id": 7,
            "rule_name": "frost_warning",
            "metric": "temp_f",
            "operator": "<",
            "threshold": 35.0,
            "forecast_value": 31.5,
            "forecast_at": NOW,
            "window": "24 hours",
        },
    ),
    "planner_gateway_delivery_failed": (
        PlannerGatewayDeliveryFailedAlert,
        {
            "failures": [
                {
                    "id": 42,
                    "event_type": "SUNRISE",
                    "event_label": "sunrise",
                    "instance": "opus",
                    "gateway_status": 500,
                    "delivered_at": NOW,
                    "gateway_body": "bad gateway",
                }
            ]
        },
    ),
    "planner_trigger_sla_timeout": (
        PlannerTriggerSlaTimeoutAlert,
        {
            "timeouts": [
                {
                    "id": 43,
                    "event_type": "SUNSET",
                    "event_label": "sunset",
                    "instance": "opus",
                    "gateway_status": 200,
                    "delivered_at": NOW,
                    "gateway_body": "accepted",
                    "trigger_id": "00000000-0000-0000-0000-000000000043",
                    "elapsed_seconds": 1800,
                    "hermes_run_id": "run_123",
                }
            ]
        },
    ),
    "planner_plan_horizon_missing": (
        PlannerPlanHorizonMissingAlert,
        {
            "active_plan_id": "iris-20260510-2058",
            "active_plan_created_at": NOW,
            "latest_waypoint_ts": NOW,
            "future_waypoints": 0,
            "next_required_event_type": "SUNRISE",
            "next_required_due_at": NOW,
        },
    ),
    "planner_required_plan_missed": (
        PlannerRequiredPlanMissedAlert,
        {
            "misses": [
                {
                    "id": 42,
                    "event_type": "SUNRISE",
                    "event_label": "sunrise",
                    "instance": "opus",
                    "status": "delivery_failed",
                    "gateway_status": 500,
                    "delivered_at": NOW,
                    "gateway_body": "bad gateway",
                }
            ]
        },
    ),
    "planner_stale": (
        PlannerStaleAlert,
        {"age_s": 50_500, "age_h": 14.0},
    ),
    "planner_evaluation_missed": (
        PlannerEvaluationMissedAlert,
        {"plan_id": "iris-20260509-0551", "age_hours": 27},
    ),
    "payload_rejected": (
        PayloadRejectedAlert,
        {"entity": "climate_law_state", "since": "2026-11-16T05:00:00+00:00", "rejections": 11},
    ),
    "daily_review_missed": (
        DailyReviewMissedAlert,
        {"review_date": "2026-11-16", "status": "failed", "attempts": 6, "failure": "attempts_exhausted"},
    ),
    "law_constants_mismatch": (
        LawConstantsMismatchAlert,
        {"reported": "a" * 64, "expected": "b" * 64, "reported_at": "2026-11-16T05:00:00+00:00"},
    ),
    "lighting_cfg_threshold_drift": (
        LightingCfgThresholdDriftAlert,
        {
            "offenders": [
                {
                    "parameter": "gl_main_lux_threshold",
                    "light_key": "main",
                    "desired": 40000.0,
                    "device_cfg": 3000.0,
                    "observed_ts": "2026-06-16T12:03:14-06:00",
                }
            ]
        },
    ),
    "planner_tunable_range_drift": (
        PlannerTunableRangeDriftAlert,
        {
            "violations": [
                {
                    "parameter": "sw_fsm_controller_enabled",
                    "value": 0.0,
                    "plan_id": "iris-20260508-0700",
                    "source": "iris",
                    "ts": NOW,
                    "reason": "legacy fallback",
                    "error": "controller_locked_on",
                }
            ]
        },
    ),
    "relay_stuck": (
        RelayStuckAlert,
        {
            "hours_on": 3.5,
            "threshold_hours": 3.0,
            "state_source": "commanded_equipment_state",
            "temp_avg": 72.0,
            "sp_temp_high": 74.0,
            "greenhouse_mode": "HEAT",
            "context_ts": NOW,
        },
    ),
    "safety_invalid": (
        SafetyInvalidAlert,
        {"parameter": "temp_low", "value": 0.0},
    ),
    "sensor_offline": (
        SensorOfflineAlert,
        {"type": "climate", "staleness_ratio": 8.5},
    ),
    "setpoint_unconfirmed": (
        SetpointUnconfirmedAlert,
        {
            "parameter": "vpd_high",
            "requested_value": 1.3,
            "last_cfg_readback": 1.2,
            "age_s": 360,
            "pushed_at": NOW,
        },
    ),
    "soil_dryout": (
        SoilDryoutAlert,
        {
            "column": "soil_moisture_west",
            "sensor": "soil.west",
            "zone": "west",
            "wilt_pct": 18.0,
            "latest_pct": 12.4,
            "min_pct": 11.0,
            "max_pct": 14.9,
            "duration_h": 2.4,
            "samples": 1700,
            "occupancy": "occupied",
        },
    ),
    "sensor_fault": (
        SensorFaultAlert,
        {
            "since": "2026-11-16T05:00:00+00:00",
            "mode_reason": "sensor_fault",
            "outdoor_source": "none",
            "relays_on": [],
        },
    ),
    "soil_sensor_offline": (
        SoilSensorOfflineAlert,
        {"column": "soil_moisture_south_1", "sensor": "soil.south_1"},
    ),
    "house_cold": (HouseColdAlert, {"temp_f": 54.2}),
    "reservoir_out_of_range": (ReservoirOutOfRangeAlert, {"ph": 4.52, "ec_us_cm": 3705}),
    "temp_safety": (
        TempSafetyAlert,
        {"temp_f": 101.5},
    ),
    "tunable_zero_variance": (
        TunableZeroVarianceAlert,
        {"parameter": "vpd_low", "sample_count": 33_000, "pinned_value": 1.2},
    ),
    "vent_moisture_capacity_limit": (
        VentMoistureCapacityLimitAlert,
        {
            "recent_minutes": 30,
            "samples": 30,
            "vent_samples": 30,
            "moisture_samples": 24,
            "capacity_limited_samples": 21,
            "capacity_limited_fraction": 0.70,
            "moisture_fraction": 0.80,
            "avg_temp_excess_f": 3.2,
            "max_temp_excess_f": 6.1,
            "avg_vpd_excess_kpa": 0.18,
            "max_vpd_excess_kpa": 0.42,
            "avg_outdoor_temp_f": 87.2,
            "avg_outdoor_rh_pct": 17.1,
            "avg_solar_w_m2": 760.0,
        },
    ),
    "vent_vpd_moisture_gap": (
        VentVpdMoistureGapAlert,
        {
            "recent_minutes": 15,
            "samples": 15,
            "vent_samples": 15,
            "high_no_moisture_samples": 10,
            "high_no_moisture_fraction": 0.67,
            "moisture_fraction": 0.20,
            "avg_vpd": 1.35,
            "avg_vpd_high": 1.07,
            "avg_temp": 76.2,
            "avg_temp_high": 72.9,
            "avg_outdoor_temp_f": 86.5,
            "avg_outdoor_rh_pct": 18.0,
        },
    ),
    "vpd_extreme": (
        VpdExtremeAlert,
        {"vpd_kpa": 3.2},
    ),
    "vpd_stress": (
        VpdStressAlert,
        {
            "vpd_stress_hours": 2.4,
            "recent_samples": 12,
            "recent_high_samples": 9,
            "recent_high_fraction": 0.75,
            "avg_vpd_15m": 2.4,
            "avg_vpd_high_15m": 1.8,
        },
    ),
}


def _envelope(alert_type: str, details: dict) -> dict:
    return {
        "alert_type": alert_type,
        "severity": "warning",
        "category": "system",
        "message": f"{alert_type} fired",
        "details": details,
    }


@pytest.mark.parametrize("alert_type", ALERT_TYPES)
def test_envelope_dispatches_per_type(alert_type: str):
    expected_cls, details = CASES[alert_type]

    typed = ALERT_ENVELOPE_ADAPTER.validate_python(_envelope(alert_type, details))

    assert isinstance(typed, expected_cls)


@pytest.mark.parametrize("alert_type", ALERT_TYPES)
def test_alert_envelope_keeps_legacy_model_validate_api(alert_type: str):
    _, details = CASES[alert_type]

    env = AlertEnvelope.model_validate(_envelope(alert_type, details))

    assert env.alert_type == alert_type
    assert isinstance(env.details, dict)


@pytest.mark.parametrize("alert_type", ALERT_TYPES)
def test_envelope_rejects_extra_detail_fields(alert_type: str):
    _, details = CASES[alert_type]

    with pytest.raises(ValidationError):
        AlertEnvelope.model_validate(_envelope(alert_type, {**details, "typo_field": "bad"}))


def test_every_alert_type_has_a_case():
    assert set(CASES) == set(ALERT_TYPES)


def test_schema_covers_alert_types_in_write_paths():
    root = Path(__file__).resolve().parents[2]
    # Issue #46 split ingestor/tasks.py into the ingestor/tasks/ package; expand
    # it to every submodule so the alert-type write-path scan still covers it.
    tasks_pkg = root / "ingestor" / "tasks"
    tasks_sources = sorted(tasks_pkg.glob("*.py")) if tasks_pkg.is_dir() else [root / "ingestor" / "tasks.py"]
    sources = [
        *tasks_sources,
        root / "api" / "main.py",
    ]
    found: set[str] = set()
    patterns = [
        re.compile(r'"alert_type"\s*:\s*"([^"]+)"'),
        re.compile(r"alert_type\s*=\s*'([^']+)'"),
        # Positional `INSERT INTO alert_log VALUES (alert_type, severity, ...)`.
        # The 2nd field MUST be a valid AlertSeverity — without that constraint
        # the pattern also matched unrelated inserts into other tables whose 2nd
        # column happens to be a quoted string (e.g. a notification-audit insert
        # VALUES ('ingestor', 'operator_brief', ...)), a false alert_type.
        re.compile(r"VALUES\s*\('([^']+)',\s*'(?:info|warning|critical)',\s*'\w+'", re.MULTILINE),
    ]
    for source in sources:
        text = source.read_text()
        for pattern in patterns:
            found.update(pattern.findall(text))

    assert found <= set(ALERT_TYPES)
