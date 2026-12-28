"""Offline observability and data contract checks."""

import ast
import runpy
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "ingestor"))


def _tasks_source() -> str:
    """Full source of the tasks implementation.

    Issue #46 split the former single-file ``ingestor/tasks.py`` into the
    ``ingestor/tasks/`` package. These source-string contract tests read every
    submodule (concatenated) so the same literal assertions still enforce the
    same invariant wherever the code now lives. Falls back to the legacy single
    file if it is ever present.
    """
    pkg = REPO_ROOT / "ingestor" / "tasks"
    if pkg.is_dir():
        return "\n".join(p.read_text() for p in sorted(pkg.glob("*.py")))
    return (REPO_ROOT / "ingestor/tasks.py").read_text()


def _tasks_assign_path(name: str) -> Path:
    """Path to the tasks submodule (or legacy file) that defines ``name``.

    Used by AST assignment extraction so it parses the one module that owns a
    top-level assignment instead of the whole package.
    """
    pkg = REPO_ROOT / "ingestor" / "tasks"
    if not pkg.is_dir():
        return REPO_ROOT / "ingestor" / "tasks.py"
    for p in sorted(pkg.glob("*.py")):
        tree = ast.parse(p.read_text())
        for node in tree.body:
            targets = []
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets = [node.target.id]
            if name in targets:
                return p
    raise AssertionError(f"{name} assignment not found in tasks package")


def _assigned_frozenset(path: Path, name: str) -> set[str]:
    tree = ast.parse(path.read_text())
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset":
            value = value.args[0]
        try:
            return set(ast.literal_eval(value))
        except (TypeError, ValueError):
            module = runpy.run_path(str(path), run_name=f"_test_{path.stem.replace('-', '_')}")
            return set(module[name])
    raise AssertionError(f"{name} assignment not found in {path}")


def _repo_entity_map():
    import entity_map

    return entity_map


class TestDispatcherWiring:
    """Dispatcher code must contain the Tier 1 audit hooks."""

    TASKS_PATH = REPO_ROOT / "ingestor" / "tasks.py"

    def _read(self) -> str:
        # #46: tasks.py is now the ingestor/tasks/ package — read it as a whole.
        return _tasks_source()

    def test_dispatcher_inserts_clamp_rows(self):
        body = self._read()
        assert "INSERT INTO v_runtime_setpoint_clamps_write" in body, (
            "setpoint_dispatcher must INSERT through the setpoint_clamps runtime facade when planner values "
            "are clamped (Tier 1 #2)"
        )
        assert "INSERT INTO setpoint_clamps" not in body
        assert "_write_clamp_audit_rows" in body
        assert "held_by_guardrail" in body
        assert "dispatched_params" in body

    def test_dispatcher_retries_esp32_push(self):
        body = self._read()
        assert "if delivery_failure_retryable(outcome) and attempt < max_attempts:" in body

    def test_dispatcher_heap_skip_marks_deferred_without_realtime_bypass(self):
        body = self._read()
        assert "HEAP_DEFER_FREE_KB = 30.0" in body
        assert "HEAP_DEFER_LARGEST_BLOCK_KB = 18.0" in body
        assert "HEAP_CRITICAL_RECOVERY_FREE_KB = 25.0" in body
        assert "HEAP_CRITICAL_RECOVERY_LARGEST_BLOCK_KB = 20.0" in body
        assert "HEAP_CRITICAL_RECOVERY_SAMPLES = 2" in body
        assert "_heap_push_defer_active" in body
        assert "return heap_alert_open" in body
        assert "HEAP_RECOVERY_LIMIT_FREE_KB" not in body
        assert "HEAP_RECOVERY_LIMIT_MIN_FREE_KB" not in body
        assert "HEAP_RECOVERY_MAX_CHANGES" not in body
        assert "HEAP_RECOVERY_PRIORITY_PARAMS" not in body
        assert "_heap_push_recovery_limited" not in body
        assert "alert_type IN ('heap_pressure_warning', 'heap_pressure_critical')" in body
        assert "heap_defer_active" in body
        assert "heap_recovery_limited" not in body
        assert "held full %d-row setpoint snapshot during active heap pressure" in body
        assert "limited heap-recovery push" not in body
        assert "_last_pushed.pop(param, None)" in body
        assert "delivery_status = 'deferred_heap_pressure'" in body
        assert "COALESCE(sc.delivery_status, 'pending') IN ('pending', 'deferred_heap_pressure')" in body
        assert "Keep shared.recently_pushed" in body
        assert "shared.recently_pushed.pop(param, None)" not in body
        assert "shared.recently_pushed_values.pop(param, None)" not in body

    def test_reconnect_waits_for_current_readbacks_and_limits_unobserved_restore(self):
        # #433 startup correctness: every routed field is compared against the
        # exact current socket generation. Native Number/Switch state covers
        # legacy fields without cfg_* diagnostics, and a hard ceiling prevents
        # a broad reconnect wave from escaping if that contract ever drifts.
        body = self._read()
        ingestor = (REPO_ROOT / "ingestor" / "ingestor.py").read_text()
        assert "forcing %d band setpoint(s)" not in body
        assert "RECONNECT_UNOBSERVED_RESTORE_PARAMS" in body
        assert "MAX_RECONNECT_COMMANDS = 12" in body
        # VD-62 plain convergence: a broad delta is paced, never blocked or staged.
        assert "action=blocked_broad_restore" not in body
        assert "action=blocked_stage" not in body
        assert "_pace_ordinary_changes(" in body
        assert "shared.current_cfg_readbacks(reconnect_generation)" in body
        assert "shared.transport_readbacks_ready(reconnect_generation)" in body
        assert "action=awaiting_readbacks" in ingestor
        assert "action=readbacks_complete" in ingestor
        assert "and not _readback_drift(param, val)" in body
        assert "setpoint_changes ignored dispatcher-owned ESP32 echo" in ingestor
        assert "BAND_DRIVEN_PARAMS" in ingestor

    def test_reconnect_unobserved_restore_params_have_no_current_readback_route(self):
        from entity_map import CFG_READBACK_MAP, SETPOINT_MAP
        from tasks.dispatcher import _RECONNECT_SAFETY_CANDIDATES, RECONNECT_UNOBSERVED_RESTORE_PARAMS

        readback_params = frozenset(CFG_READBACK_MAP.values()) | frozenset(SETPOINT_MAP.values())
        assert _RECONNECT_SAFETY_CANDIDATES <= readback_params
        assert RECONNECT_UNOBSERVED_RESTORE_PARAMS.isdisjoint(readback_params)

    def test_dispatcher_escalates_push_failure(self):
        body = self._read()
        assert "'esp32_push_failed'" in body, (
            "Exhausted ESP32 push retries must INSERT alert_log alert_type='esp32_push_failed' (Tier 1 #4)"
        )


class TestHeapPressureObservability:
    """Heap-pressure firmware sensors must become live DB alerts."""

    def test_firmware_declares_heap_pressure_problem_sensors(self):
        body = (REPO_ROOT / "firmware/greenhouse.yaml").read_text()
        sensors = (REPO_ROOT / "firmware/greenhouse/sensors.yaml").read_text()
        assert "id: bs_heap_pressure_warning" in body
        assert 'name: "Heap Pressure Warning"' in body
        assert "id: bs_heap_pressure_critical" in body
        assert 'name: "Heap Pressure Critical"' in body
        assert "Heap pressure WARNING" in body
        assert "Heap pressure CRITICAL" in body
        assert "largest=%.1f kB" in body
        assert "id: heap_min_free" in sensors
        assert "id: heap_largest_free_block" in sensors

    def test_firmware_logger_defaults_to_warn_for_heap_protection(self):
        body = (REPO_ROOT / "firmware/greenhouse.yaml").read_text()
        assert "level: WARN" in body
        assert "lambda: WARN" in body
        assert "protect ESP32 heap" in body
        assert "warning/error logs remain available for alerting" in body

    def test_firmware_removes_heap_expensive_http_fallback(self):
        for rel in (
            "firmware/greenhouse.yaml",
            "firmware/greenhouse/hardware.yaml",
            "firmware/greenhouse/controls.yaml",
        ):
            body = (REPO_ROOT / rel).read_text()
            assert "http_request" not in body

    def test_direct_band_pushes_unlock_cfg_readbacks_without_http_pull(self):
        body = (REPO_ROOT / "firmware/greenhouse/tunables.yaml").read_text()
        for marker in (
            "id(target_temp_low_f) = x;",
            "id(target_temp_high_f) = x;",
            "id(target_vpd_low_kpa) = x;",
            "id(target_vpd_high_kpa) = x;",
        ):
            idx = body.index(marker)
            assert "id(cfg_first_pull_ok) = true;" in body[max(0, idx - 80) : idx]

    def test_entity_map_routes_heap_pressure_binary_sensors(self):
        body = (REPO_ROOT / "ingestor/entity_map.py").read_text()
        assert '"heap_pressure_warning": "heap_pressure_warning"' in body
        assert '"heap_pressure_critical": "heap_pressure_critical"' in body

    def test_entity_map_routes_heap_fragmentation_diagnostics(self):
        body = (REPO_ROOT / "ingestor/entity_map.py").read_text()
        assert '"minimum_free_heap": "heap_min_free_kb"' in body
        assert '"largest_free_heap_block": "heap_largest_free_block_kb"' in body

    def test_ingestor_persists_heap_fragmentation_diagnostics(self):
        body = (REPO_ROOT / "ingestor/ingestor.py").read_text()
        assert "heap_min_free_kb" in body
        assert "heap_largest_free_block_kb" in body

    def test_ingestor_defaults_esp32_log_subscription_to_disabled(self):
        body = (REPO_ROOT / "ingestor/ingestor.py").read_text()
        assert 'os.environ.get("ESP32_LOG_LEVEL", "NONE")' in body
        assert '"NONE": LogLevel.LOG_LEVEL_NONE' in body
        assert "ESP32_LOG_LEVEL != LogLevel.LOG_LEVEL_NONE" in body
        assert "_generation_log_callback(client, connection_generation), log_level=ESP32_LOG_LEVEL" in body
        assert "ESP32 log subscription disabled" in body

    def test_heap_fragmentation_migration_exists(self):
        body = (REPO_ROOT / "db/migrations/105-heap-fragmentation-diagnostics.sql").read_text()
        assert "ADD COLUMN IF NOT EXISTS heap_min_free_kb" in body
        assert "ADD COLUMN IF NOT EXISTS heap_largest_free_block_kb" in body

    def test_alert_monitor_checks_heap_pressure_state(self):
        body = _tasks_source()
        assert "'heap_pressure_warning', 'heap_pressure_critical'" in body
        assert "recent_true" in body
        assert "latest_state" in body
        assert "last_critical_event_ts" in body
        assert "healthy_after_critical" in body
        assert "healthy_heap_samples_after_event" in body
        assert "heap_event_floor" in body
        assert "resolved_at IS NOT NULL" in body
        assert "ts > COALESCE($1, '-infinity'::timestamptz)" in body
        assert "critical_logs_30m" in body
        assert "SELECT heap_bytes," in body
        assert "heap_min_free_kb" in body
        assert "heap_largest_free_block_kb" in body
        assert "heap_largest_free_block_kb >= $3" in body
        assert "largest_block_recovered" in body
        assert "HEAP_CRITICAL_RECOVERY_SAMPLES" in body
        assert "low_watermark_warning" in body
        assert "fragmentation_warning" in body
        assert "startup_heap_grace" in body
        assert "age_after_boot_s <= 180" in body
        assert '"alert_type": "heap_pressure_warning"' in body
        assert '"alert_type": "heap_pressure_critical"' in body
        assert '"sensor_id": "equipment.heap_pressure_critical"' in body

    def test_firmware_artifact_archive_captures_dirty_source_provenance(self):
        script = (REPO_ROOT / "scripts" / "archive-firmware-artifacts.sh").read_text()
        assert "git-status.txt" in script
        assert "git-diff.patch" in script
        assert "git-diff-cached.patch" in script
        assert "source-snapshot" in script
        assert "generated-src" in script
        assert "untracked-source-files.z" in script
        assert "SOURCE_SHA256SUMS" in script

    def test_alert_monitor_refreshes_existing_alert_payloads(self):
        body = _tasks_source()
        # 2026-07-11 audit: validation failures must degrade to a fallback
        # envelope (fail-loud), never silently skip the refresh/insert.
        assert "alert refresh failed validation" in body
        assert "build_validation_failed_envelope" in body
        assert "threshold_value=$5" in body
        assert "disposition IN ('open', 'acknowledged')" in body

    def test_retired_vpd_checks_have_no_producer(self):
        # RULINGS Q4 / AF2(c): vpd_stress, vent_vpd_moisture_gap and vent_moisture_capacity_limit retired with the
        # climate law; the alert monitor no longer produces them (their open rows resolve with no producer).
        body = _tasks_source()
        for retired in ("vpd_stress", "vent_vpd_moisture_gap", "vent_moisture_capacity_limit"):
            assert f'"alert_type": "{retired}"' not in body


class TestBandFirstControlDiagnostics:
    """The controller's own control diagnostics, and the columns that keep the history of the retired ones."""

    def test_controls_publishes_assist_override(self):
        body = (REPO_ROOT / "firmware/greenhouse/controls.yaml").read_text()
        assert 'add("vent_mist_assist")' in body
        # C-m6 (package 4.3): the fog heat assist tag went with the old mode machine.
        assert 'add("fog_heat_assist")' not in body

    def test_effective_control_diagnostic_sensor_routes(self):
        """Package 4.3 (A3) deleted the old mode machine's four ctl_effective_* sensors; their routes go with them."""
        body = (REPO_ROOT / "firmware/greenhouse/sensors.yaml").read_text()
        entity_map = _repo_entity_map()
        for sensor_id, object_id in {
            "ctl_effective_heat_target_f": "effective_heat_target___f_",
            "ctl_effective_cool_stage2_delta_f": "effective_cool_stage_2_delta___f_",
            "ctl_effective_vpd_hysteresis_kpa": "effective_vpd_hysteresis__kpa_",
            "ctl_effective_dehum_aggressive_kpa": "effective_dehum_aggressive__kpa_",
        }.items():
            assert f"id: {sensor_id}" not in body
            assert object_id not in entity_map.DIAGNOSTIC_MAP


class TestContractDriftGuardrails:
    """Static checks for firmware/planner contracts that have drifted before."""

    def test_dispatcher_declares_vpd_low_band_owned(self):
        band_params = _assigned_frozenset(_tasks_assign_path("BAND_DRIVEN_PARAMS"), "BAND_DRIVEN_PARAMS")
        assert {"temp_low", "temp_high", "vpd_low", "vpd_high"} <= band_params

        tasks_source = _tasks_source()
        assert "fn_band_setpoints(now())" in tasks_source
        assert "param in BAND_DRIVEN_PARAMS" in tasks_source

    def test_alert_monitor_checks_expected_firmware_pin(self):
        config_source = (REPO_ROOT / "ingestor" / "config.py").read_text()
        tasks_source = _tasks_source()
        makefile = (REPO_ROOT / "Makefile").read_text()

        assert "EXPECTED_FIRMWARE_VERSION" in config_source
        assert "EXPECTED_FIRMWARE_VERSION_FILE" in config_source
        assert "firmware_version_mismatch" in tasks_source
        assert '"severity": "high"' not in tasks_source
        assert 'else "high"' not in tasks_source
        assert "diag.firmware_version" in tasks_source
        assert "/srv/verdify/state/expected-firmware-version" in config_source
        assert "/srv/verdify/state/expected-firmware-version" in makefile
        assert "pending-fw-version.txt" in makefile

    def test_sw_mister_closes_vent_routes_end_to_end(self):
        """AD1 (g): the third flash deleted the switch and its readback. The firmware names it nowhere, so no
        equipment or readback route may claim it; its wire slot stays inert until host release 4 (RULINGS AE7a)."""
        from verdify_schemas.tunable_registry import RESERVED_WIRE_SLOTS

        entity_map = _repo_entity_map()
        assert "sw_mister_closes_vent" in RESERVED_WIRE_SLOTS
        assert "mister_closes_vent" not in entity_map.EQUIPMENT_SWITCH_MAP
        assert "sw_mister_closes_vent" not in entity_map.CFG_READBACK_MAP
        for name in ("tunables.yaml", "sensors.yaml", "controls.yaml", "globals.yaml"):
            assert "mister_closes_vent" not in (REPO_ROOT / "firmware" / "greenhouse" / name).read_text(), name

    def test_post_boot_readback_repair_covers_static_and_planner_paths(self):
        ingestor_source = (REPO_ROOT / "ingestor" / "ingestor.py").read_text()
        tasks_source = _tasks_source()
        shared_source = (REPO_ROOT / "ingestor" / "shared.py").read_text()
        assert "force_setpoint_push.set()" in shared_source
        assert "transport_expected_cfg_readbacks <= transport_observed_cfg_readbacks" in shared_source
        assert "shared.force_setpoint_push.set()" not in ingestor_source
        assert "prev_generation == generation" in ingestor_source
        assert "if shared.force_setpoint_push.is_set():" in tasks_source
        assert "for param in RECONNECT_UNOBSERVED_RESTORE_PARAMS:" in tasks_source
        assert "def _readback_drift(param: str, desired: float) -> bool:" in tasks_source
        assert 'for param in ("temp_low", "temp_high", "vpd_low", "vpd_high"):' in tasks_source
        # The zone VPD targets and the safety limits are no longer dispatched (the third flash deleted their
        # entities, RULINGS AE7a).
        assert "safety_defaults" not in tasks_source
        assert "mister_defaults" not in tasks_source  # #1967
        assert "and not _readback_drift(param, val)" in tasks_source

    def test_alert_monitor_tracks_climate_action_proof_freshness(self):
        tasks_source = _tasks_source()
        alerts_source = (REPO_ROOT / "verdify_schemas" / "alerts.py").read_text()
        assert '"climate_action_proof_stale"' in alerts_source
        assert "class ClimateActionProofStaleDetails" in alerts_source
        assert "class ClimateActionProofStaleAlert" in alerts_source
        assert '"alert_type": "climate_action_proof_stale"' in tasks_source
        assert '"sensor_id": "system.climate_action_log"' in tasks_source
        assert "proof_missing" in tasks_source
        assert 'threshold_value": 300.0' in tasks_source
        assert "to_regclass('public.climate_action_log')" in tasks_source

        from verdify_schemas import AlertEnvelope

        AlertEnvelope.model_validate(
            {
                "alert_type": "climate_action_proof_stale",
                "severity": "warning",
                "category": "system",
                "sensor_id": "system.climate_action_log",
                "message": "Climate action proof is stale 360s",
                "details": {
                    "age_s": 360,
                    "latest_ts": "2026-05-25T16:00:00+00:00",
                    "proof_missing": None,
                },
                "metric_value": 360.0,
                "threshold_value": 300.0,
            }
        )

    def test_climate_action_proof_checks_share_required_fields(self):
        required_fields = (
            "climate_action",
            "priority_axis",
            "climate_intent_version",
            "temp_low_f",
            "temp_target_f",
            "temp_high_f",
            "vpd_low_kpa",
            "vpd_target_kpa",
            "vpd_high_kpa",
            "temp_target_delta_f",
            "vpd_target_delta_kpa",
            "temp_band_error_f",
            "vpd_band_error_kpa",
            "relay_truth",
            "sensor_status",
            "sensor_status.latest_climate_ts",
            "sensor_status.latest_climate_age_s",
            "sensor_status.temp_avg_present",
            "sensor_status.vpd_avg_present",
            "sensor_status.band_context_complete",
        )
        proof_surfaces = {
            "api": REPO_ROOT / "api" / "main.py",
            # #46: alert_monitor lives in the ingestor/tasks/ package (alerts submodule).
            "alert_monitor": REPO_ROOT / "ingestor" / "tasks" / "alerts.py",
            "firmware_preflight": REPO_ROOT / "scripts" / "firmware-deploy-preflight.sh",
        }
        for label, path in proof_surfaces.items():
            body = path.read_text()
            missing = [field for field in required_fields if field not in body]
            assert not missing, f"{label} climate-action proof check is missing fields: {missing}"
            assert "jsonb_typeof(relay_truth)" in body, f"{label} must reject non-object relay_truth"
            assert "'{}'::jsonb" in body, f"{label} must reject empty relay_truth"
            assert "jsonb_typeof(sensor_status)" in body, f"{label} must reject non-object sensor_status"
            assert "latest_climate_age_s' ~ '^[0-9]+$'" in body, f"{label} must reject nonnumeric climate age"
            assert "sensor_status->>'temp_avg_present' IS DISTINCT FROM 'true'" in body
            assert "sensor_status->>'vpd_avg_present' IS DISTINCT FROM 'true'" in body
            assert "sensor_status->>'band_context_complete' IS DISTINCT FROM 'true'" in body

    def test_site_publish_has_a_traffic_backpressure_guard(self):
        rebuild_source = (REPO_ROOT / "scripts" / "rebuild-site.sh").read_text()
        # rsync (and its --timeout backpressure) was replaced by the bounded
        # public-output guard + atomic descriptor promotion (PR #458). The
        # backpressure guard is now the clamped guard timeout around the
        # scan-and-promote step; pin that mechanism instead.
        assert '--timeout="$RSYNC_IO_TIMEOUT"' not in rebuild_source
        assert 'timeout --kill-after=10s "${PUBLIC_OUTPUT_GUARD_TIMEOUT}s"' in rebuild_source
        assert "PUBLIC_OUTPUT_GUARD_TIMEOUT < 30 || PUBLIC_OUTPUT_GUARD_TIMEOUT > 600" in rebuild_source
        assert "set -euo pipefail" in rebuild_source

    def test_firmware_deploy_refuses_dirty_worktree_without_explicit_override(self):
        makefile = (REPO_ROOT / "Makefile").read_text()
        preflight = (REPO_ROOT / "scripts" / "firmware-deploy-preflight.sh").read_text()
        assert "ALLOW_DIRTY_FIRMWARE_DEPLOY" in makefile
        assert "Dirty firmware OTA refused" in makefile
        assert "FW_VERSION=" in makefile
        assert ".dirty" in makefile
        assert "firmware-promote-last-good" in makefile
        assert "Rollback target unchanged until make firmware-promote-last-good" in makefile
        assert makefile.index("bash scripts/firmware-deploy-preflight.sh") < makefile.index("upload --device")
        assert "ALLOW_FIRMWARE_DEPLOY_GUARD_OVERRIDE" in preflight
        assert "FIRMWARE_DEPLOY_OVERRIDE_REASON" in preflight
        assert "No last-good rollback artifact" in preflight
        assert "Climate telemetry stale or missing" in preflight
        assert "fresh controller inputs" in preflight
        assert "to_regclass('public.climate_action_log')" in preflight
        assert "Climate action log table missing" in preflight
        assert "Climate action log stale or missing" in preflight
        assert "fresh controller-decision proof" in preflight
        assert "Climate action log proof incomplete" in preflight
        assert "temp_target_delta_f" in preflight
        assert "vpd_target_delta_kpa" in preflight
        assert "relay_truth" in preflight
        assert "graphable target deltas and relay truth" in preflight
        assert "FIRMWARE_OTA_FREEZE_OVERRIDE_REASON" in preflight
        assert 'require_override_reason "provisional rollback candidate"' in preflight
        assert "Last-good rollback artifact present" in preflight
        # Jason, 2026-11-05: no release timing gate, so no bake age and no weekly limit.
        for timing_gate in ("48-hour bake", "Weekly OTA limit", "mtime", "date_trunc('week'"):
            assert timing_gate not in preflight, timing_gate


class TestFirmwareCheckTargets:
    """Firmware validation should compile from the active git worktree."""

    def test_makefile_has_worktree_firmware_compile_target(self):
        body = (REPO_ROOT / "Makefile").read_text()
        assert "firmware-check-worktree:" in body
        assert "FIRMWARE_ESPHOME := scripts/firmware-esphome-worktree.sh" in body
        assert "$(FIRMWARE_ESPHOME) compile" in body
        assert "cd /srv/greenhouse/esphome" not in body


class TestSprint18Wiring:
    """Sprint 18: deterministic dispatch — DI-1, PL-5, FW-2, FW-3, OBS-3."""

    TASKS_PATH = REPO_ROOT / "ingestor" / "tasks.py"

    @staticmethod
    def _read(path: Path) -> str:
        # #46: the tasks.py path now resolves to the ingestor/tasks/ package.
        if str(path).endswith("ingestor/tasks.py"):
            return _tasks_source()
        return path.read_text()

    # ── DI-1: proportional dead-bands ──
    def test_di1_proportional_dead_band_helper_defined(self):
        body = self._read(self.TASKS_PATH)
        assert "_should_skip" in body, "DI-1 _should_skip() helper must be defined in tasks.py"
        # VD-29: the rule's one copy is verdify_schemas.setting_values.within_relative_deadband.
        assert "within_relative_deadband(last, val, rel, abs_floor)" in body, (
            "DI-1 _should_skip() must delegate to the shared relative dead-band"
        )
        shared_rule = (REPO_ROOT / "verdify_schemas" / "setting_values.py").read_text()
        assert "abs(last - val) / max(abs(val), abs_floor)" in shared_rule, (
            "DI-1 helper must compute a relative dead-band (abs(delta)/max(|val|, floor))"
        )

    def test_di1_absolute_dead_bands_removed(self):
        body = self._read(self.TASKS_PATH)
        # None of the old magic numbers should survive as standalone dead-band checks.
        for stale in ["abs(last - val) < 0.1", "abs(last - val) < 0.05", "abs(last - val) < 0.02"]:
            assert stale not in body, f"DI-1 left behind an old absolute dead-band check: {stale}"

    # ── FW-3: physics invariants ──
    def test_fw3_invariants_table_defined(self):
        body = self._read(self.TASKS_PATH)
        assert "_PHYSICS_INVARIANTS" in body, "FW-3 invariants table must be defined"
        assert "REGISTRY.items()" in body, "FW-3 invariants must derive from tunable_registry"
        assert "spec.fw_clamp_lo" in body, "FW-3 lower bounds must derive from registry fw_clamp_lo"
        assert "spec.fw_clamp_hi" in body, "FW-3 upper bounds must derive from registry fw_clamp_hi"

    def test_fw3_validator_invoked_in_dispatcher(self):
        body = self._read(self.TASKS_PATH)
        assert "_validate_physics" in body, "FW-3 _validate_physics() helper must exist"
        assert "invariant_violation" in body, "FW-3 must tag violations with invariant_violation prefix"

    def test_outdoor_staleness_invariants_match_firmware_registry_bounds(self):
        import tasks

        from verdify_schemas.tunable_registry import REGISTRY

        for param in ("outdoor_staleness_max_s",):
            spec = REGISTRY[param]
            assert tasks._PHYSICS_INVARIANTS[param] == (spec.fw_clamp_lo, spec.fw_clamp_hi)

    # ── OBS-3: relief-cycle state to DB ──


class TestProbeStalenessWiring:
    """FW-10 (Sprint 17): active_probe_count column + ingestor routing."""

    SENSORS_PATH = REPO_ROOT / "firmware" / "greenhouse" / "sensors.yaml"
    ENTITY_MAP_PATH = REPO_ROOT / "ingestor" / "entity_map.py"
    INGESTOR_PATH = REPO_ROOT / "ingestor" / "ingestor.py"

    @staticmethod
    def _read(path: Path) -> str:
        # #46: the tasks.py path now resolves to the ingestor/tasks/ package.
        if str(path).endswith("ingestor/tasks.py"):
            return _tasks_source()
        return path.read_text()

    def test_averaging_lambdas_check_probe_staleness(self):
        body = self._read(self.SENSORS_PATH)
        # All three averages must now gate on the per-probe last_*_ms
        # timestamps to avoid stale-cached-value contamination.
        assert (
            "last_north_ms" in body and "last_south_ms" in body and "last_east_ms" in body and "last_west_ms" in body
        ), "averaging lambdas must reference the per-probe last_*_ms timestamps"
        # Count how many averaging contexts the staleness threshold appears in — expect >= 4 (3 averages + active_probe_count sensor)
        count = body.count("STALE = 300000")
        assert count >= 4, f"expected >= 4 stale-guard constants in sensors.yaml, found {count}"

    def test_active_probe_count_sensor_declared(self):
        body = self._read(self.SENSORS_PATH)
        assert "id: active_probe_count" in body, "active_probe_count template sensor missing from sensors.yaml"

    def test_entity_map_routes_active_probe_count(self):
        body = self._read(self.ENTITY_MAP_PATH)
        assert '"active_probe_count": "active_probe_count"' in body, (
            "DIAGNOSTIC_MAP must route active_probe_count to the diagnostics column"
        )

    def test_sensor_health_allows_startup_probe_settling(self):
        body = (REPO_ROOT / "scripts" / "sensor-health-sweep.sh").read_text()
        assert "uptime_s::text" in body
        assert "STARTUP_SETTLING" in body
        assert "startup settling" in body

    def test_sensor_health_warns_on_stale_wdt_reset_reason(self):
        body = (REPO_ROOT / "scripts" / "sensor-health-sweep.sh").read_text()
        assert "no recent Task WDT resets" in body
        assert "u + 0 >= 21600" in body
        assert "sticky reset cause, not a recent reboot" in body
        assert "recent watchdog-induced reboot" in body
        assert "vent_mist_assist and summer_vent" in body
        assert "expected during hot/dry VENTILATE windows" in body

    def test_firmware_deploy_waits_for_expected_version(self):
        makefile = (REPO_ROOT / "Makefile").read_text()
        sweep = (REPO_ROOT / "scripts" / "sensor-health-sweep.sh").read_text()
        wait_script = (REPO_ROOT / "scripts" / "wait-for-firmware-version.sh").read_text()
        assert "scripts/wait-for-firmware-version.sh" in makefile
        assert "EXPECTED_FW_VERSION" in makefile
        assert "--expected-fw" in sweep
        assert "'heap_pressure_critical'" in sweep
        assert "diagnostics.firmware_version" in wait_script
        assert "Timed out waiting for firmware_version" in wait_script

    def test_ingestor_writes_active_probe_count(self):
        body = self._read(self.INGESTOR_PATH)
        assert "active_probe_count" in body, "ingestor diagnostics INSERT must include active_probe_count"


class TestOverrideEventsWiring:
    """OBS-1e (Sprint 16): firmware override event emission end-to-end wiring."""

    TYPES_PATH = REPO_ROOT / "firmware/lib/greenhouse_types.h"
    LOGIC_PATH = REPO_ROOT / "firmware/lib/greenhouse_logic.h"
    HARDWARE_PATH = REPO_ROOT / "firmware/greenhouse/hardware.yaml"
    CONTROLS_PATH = REPO_ROOT / "firmware/greenhouse/controls.yaml"
    ENTITY_MAP_PATH = REPO_ROOT / "ingestor/entity_map.py"
    INGESTOR_PATH = REPO_ROOT / "ingestor/ingestor.py"

    @staticmethod
    def _read(path: Path) -> str:
        with open(path) as f:
            return f.read()

    def test_gh_overrides_text_sensor_declared(self):
        body = self._read(self.HARDWARE_PATH)
        assert "gh_overrides" in body, "gh_overrides text_sensor missing from hardware.yaml"
        assert "Active Overrides" in body, "gh_overrides name must be 'Active Overrides'"

    def test_controls_publishes_override_state(self):
        body = self._read(self.CONTROLS_PATH)
        # C-m6 (package 4.3): Active Overrides publishes only the tags that act under the law.
        assert "evaluate_overrides(" not in body
        assert "id(gh_overrides).publish_state(" in body, "controls.yaml must publish to gh_overrides text_sensor"
        assert 'add("occupancy_blocks_equipment")' in body and 'add("vent_mist_assist")' in body

    def test_entity_map_routes_active_overrides(self):
        body = self._read(self.ENTITY_MAP_PATH)
        assert '"active_overrides"' in body, 'STATE_MAP must include "active_overrides" entity'

    def test_ingestor_writes_override_events(self):
        body = self._read(self.INGESTOR_PATH)
        assert "INSERT INTO v_runtime_override_events_write" in body, (
            "ingestor must INSERT rows through the override_events runtime facade on override start"
        )
        assert "INSERT INTO override_events" not in body
        assert "_parse_override_set" in body, "ingestor needs a parser for the comma-separated override payload"
        assert "pending_override_events" in body, "ingestor State must track pending override events for flush"


class TestSetpointConfirmation:
    """FW-4 + FB-1 (Sprint 20): setpoint_changes.confirmed_at wiring."""

    def test_confirmation_monitor_task_wired(self):
        # #46: setpoint_confirmation_monitor lives in the ingestor/tasks/ package
        # (confirmation submodule). Assert the function still exists in the source.
        assert "async def setpoint_confirmation_monitor" in _tasks_source(), (
            "tasks package missing setpoint_confirmation_monitor function"
        )

        result2 = subprocess.run(
            ["grep", "-c", "setpoint_confirmation", str(REPO_ROOT / "ingestor" / "ingestor.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert int(result2.stdout.strip() or "0") >= 1, (
            "ingestor.py must register setpoint_confirmation_monitor in TASKS list"
        )

    def test_late_phase_tunables_have_cfg_readbacks(self):
        entity_map = _repo_entity_map()
        sensors_source = (REPO_ROOT / "firmware" / "greenhouse" / "sensors.yaml").read_text()
        # Package 4.3 (A3) deleted the dwell gate, the all-zone delay and the fog minimum times (the relay layer's
        # compiled constants now); #1967 deleted the engage delay.
        expected = {"outdoor_staleness_max_s"}
        assert expected <= set(entity_map.CFG_READBACK_MAP.values())
        for param in expected:
            assert param in sensors_source
        for param in ("mister_all_delay_s", "min_fog_on_s", "min_fog_off_s", "sw_dwell_gate_enabled", "dwell_gate_ms"):
            assert f"id: cfg_{param}" not in sensors_source, param

    def test_outdoor_cfg_readbacks_use_station_with_intake_fallback(self):
        sensors = (REPO_ROOT / "firmware/greenhouse/sensors.yaml").read_text()
        for sensor, field in (("cfg_outdoor_temp_f", "temp_f"), ("cfg_outdoor_dewpoint_f", "dew_point_f")):
            block = sensors.split(f"id: {sensor}", 1)[1].split("- platform:", 1)[0]
            assert "return select_outdoor_reading(" in block
            assert "id(ha_outdoor_temp).state" in block
            assert "id(exterior_intake_temperature).state" in block
            assert f"id(last_intake_ms)).{field};" in block

    def test_confirmation_monitor_ignores_superseded_rows(self):
        body = _tasks_source()
        assert "auto-resolved: superseded by newer setpoint" in body
        assert "marked %d stale pending row(s) superseded" in body
        assert "delivery_status = 'superseded'" in body
        assert "superseded_by_ts =" in body
        assert "newer.ts > COALESCE(NULLIF(al.details->>'pushed_at', '')::timestamptz, al.ts)" in body
        assert "AND NOT EXISTS (" in body
        assert "newer.ts > sc.ts" in body
        assert "AND COALESCE(newer.source, '') <> 'esp32'" in body

    def test_confirmation_loop_backfills_new_readback_history(self):
        ingestor = (REPO_ROOT / "ingestor" / "ingestor.py").read_text()
        migration = (REPO_ROOT / "db" / "migrations" / "099-backfill-readback-confirmations.sql").read_text()
        assert "interval '7 days'" in ingestor
        assert "delivery_status = 'confirmed'" in ingestor
        assert "newer.value" in ingestor
        assert "AND COALESCE(newer.source, '') <> 'esp32'" in ingestor
        assert "latest_readback" in migration
        assert "confirmed_at = latest_readback.ts" in migration
        assert "newer.ts <= latest_readback.ts" in migration


class TestEntityMapCoverage:
    """TE-1 (Sprint 19): every dispatcher-emitted param must have an ESP32 route.

    Would've caught silent drops — if the dispatcher adds a tunable that has no
    PARAM_TO_ENTITY entry, the value never reaches the ESP32 and no error fires.
    """

    # Every non-switch param the dispatcher emits from static code paths. The
    # planner-driven tactical knobs come from setpoint_plan and are too dynamic
    # to fully enumerate here — but ANY new static addition should extend this
    # set AND be cross-checked against PARAM_TO_ENTITY.
    STATIC_PARAMS = frozenset(
        {
            # Band-driven outer envelope
            "temp_low",
            "temp_high",
            "vpd_low",
            "vpd_high",
            # (The per-zone VPD targets and the safety rails are no longer dispatched: the third flash deleted their
            # entities, RULINGS AE7a.)
            # Mister defaults
        }
    )

    def test_every_static_param_has_entity_mapping(self):
        from entity_map import PARAM_TO_ENTITY

        missing = sorted(p for p in self.STATIC_PARAMS if p not in PARAM_TO_ENTITY)
        assert not missing, (
            f"Dispatcher emits these params but PARAM_TO_ENTITY has no route: {missing}. "
            "ESP32 would silently drop them."
        )

    def test_dispatcher_still_emits_the_static_set(self):
        """If the dispatcher renames/removes a param, force re-review of this list."""
        # #46: dispatcher source now lives in the ingestor/tasks/ package.
        body = _tasks_source()
        stale = sorted(p for p in self.STATIC_PARAMS if f'"{p}"' not in body)
        assert not stale, (
            f"TE-1 claims these are dispatched but they're not in tasks.py: {stale}. "
            "Either the dispatcher dropped them (silent drop!) or this test list is stale."
        )

    def test_switches_all_routed(self):
        """Every sw_* param in SETPOINT_MAP must land in SWITCH_TO_ENTITY."""
        from entity_map import SETPOINT_MAP, SWITCH_TO_ENTITY

        sw_params = {v for v in SETPOINT_MAP.values() if v.startswith("sw_")}
        missing = sorted(p for p in sw_params if p not in SWITCH_TO_ENTITY)
        assert not missing, f"sw_* params missing from SWITCH_TO_ENTITY: {missing}"

    def test_setpoint_map_has_no_duplicate_params(self):
        """Two entity object_ids mapping to same DB param = one silently overwrites the other."""
        from entity_map import SETPOINT_MAP

        values = list(SETPOINT_MAP.values())
        dupes = sorted({v for v in values if values.count(v) > 1})
        assert not dupes, f"Duplicate param names in SETPOINT_MAP (silent-overwrite risk): {dupes}"


def test_readback_drift_uses_current_observations(monkeypatch):
    from tasks import dispatcher

    monkeypatch.setattr(dispatcher.shared, "current_cfg_readbacks", lambda: {"temp_low": 62.0})
    assert not dispatcher._readback_drift("temp_low", 62.0)
    assert dispatcher._readback_drift("temp_low", 66.0)


class TestClimateIntentControllerObservability:
    """ClimateIntent must be the live controller surface, not a parallel path."""

    CLIMATE_KEYS = {
        "climate_action",
        "climate_priority_axis",
        "climate_candidate_summary",
        "climate_moisture_assist_state",
        "climate_moisture_zone",
        "climate_temp_error_f",
        "climate_vpd_error_kpa",
        "climate_fog_margin_kpa",
        "climate_fog_block_reason",
        "climate_resource_cost_estimate",
        "climate_next_mist_eligible_s",
    }

    def test_firmware_uses_climate_decision_in_live_mode_path(self):
        controls = (REPO_ROOT / "firmware/greenhouse/controls.yaml").read_text()
        assert "climate_law::step_checked(law_state, law_in" in controls
        assert "climate_law::relay_pass(" in controls

    def test_controls_publish_primary_climate_fields(self):
        controls = (REPO_ROOT / "firmware/greenhouse/controls.yaml").read_text()
        hardware = (REPO_ROOT / "firmware/greenhouse/hardware.yaml").read_text()
        assert "climate_law::describe_law_decision(" in controls
        assert "evaluate_climate_decision(sensor_in, setpts, ctl_state)" not in controls
        legacy_prefix = "climate_" + "s" + "hadow"
        assert legacy_prefix not in controls
        assert legacy_prefix not in hardware
        assert "climate_diag_republish" not in controls
        assert "climate_continuous_diag_due" in controls
        assert ">= 60000UL" in controls
        assert "climate_band_diag_due" in controls
        assert ">= 300000UL" in controls
        # Discrete action/axis/state/reason fields publish immediately on
        # transitions; continuously changing numeric/JSON strings are capped.
        for last_value in (
            "last_climate_action",
            "last_climate_priority_axis",
            "last_climate_candidate_summary",
            "last_climate_moisture_state",
            "last_climate_moisture_zone",
            "last_climate_fog_block",
        ):
            assert f"if(strcmp({last_value}" in controls
        for last_value in (
            "last_climate_temp_error",
            "last_climate_vpd_error",
            "last_climate_fog_margin",
            "last_climate_resource_cost",
            "last_climate_next_mist",
            "last_climate_moisture_exchange",
        ):
            assert f"if(climate_continuous_diag_due && strcmp({last_value}" in controls
        for key in self.CLIMATE_KEYS:
            assert f"id: gh_{key}" in hardware
            assert f"id(gh_{key}).publish_state(" in controls

    def test_ingestor_routes_primary_climate_fields(self):
        entity_map = (REPO_ROOT / "ingestor/entity_map.py").read_text()
        assert "climate_" + "s" + "hadow" not in entity_map
        for key in self.CLIMATE_KEYS:
            assert f'"{key}": "{key}"' in entity_map


class TestEvidenceContractSources:
    """Static guards for the serialized #293/#389/#410/#419/#424 contract."""

    @staticmethod
    def migration(number: int) -> str:
        matches = sorted((REPO_ROOT / "db" / "migrations").glob(f"{number}-*.sql"))
        assert len(matches) == 1, f"expected one migration {number}, found {matches}"
        return matches[0].read_text()

    def test_migration_sequence_is_reserved_and_unambiguous(self):
        expected = {
            189: "189-served-vpd-divergence-parity.sql",
            190: "190-transition-derived-equipment-runtime.sql",
            191: "191-realized-solar-night-dryout-episodes.sql",
            192: "192-replay-outdoor-freshness-provenance.sql",
        }
        for number, filename in expected.items():
            matches = sorted((REPO_ROOT / "db" / "migrations").glob(f"{number}-*.sql"))
            assert [path.name for path in matches] == [filename]

    def test_divergence_compares_vpd_to_the_served_control_envelope(self):
        source = self.migration(189)
        assert "FROM public.fn_house_vpd_control_band(now())" in source
        assert "FROM public.fn_band_setpoints(now())" in source
        assert "dev.vpd_low - db.vpd_low" in source
        assert "dev_tgt.vpd_target - db.vpd_target" in source

    def test_cycle_truth_is_raw_transition_derived_and_quality_gated(self):
        source = self.migration(190)
        for token in (
            "same_timestamp_duplicate_rows",
            "conflicting_timestamp_count",
            "conflicting_carry_state",
            "start_state_known",
            "open_pulses_at_cutoff",
            "short_cycles_under_5m",
            "peak_transitions_per_hour",
            "grow_light_main",
            "grow_light_grow",
            "is_deploy_gate_eligible",
        ):
            assert token in source
        assert "FROM public.equipment_state" in source
        assert "daily_summary" not in source

    def test_dryout_surface_is_realized_solar_night_evidence(self):
        source = self.migration(191)
        for disposition in (
            "'effective'",
            "'ineffective'",
            "'blocked'",
            "'insufficient_evidence'",
        ):
            assert disposition in source
        assert "WHERE is_solar_night" in source
        assert "solar_phase < 2.0" in source
        assert "relay_truth" in source
        assert "classified_action_rows" in source
        assert "bool_or(dry_action_admitted)" in source
        assert "hold_action_admitted" in source
        assert "daytime_hold_admission" in source
        assert "heat2_forbidden" in source
        assert "temperature_floor_breach" in source
        assert "min(temp_f - served_temp_low)" in source
        assert "AND NOT a.heat2_on" not in source
        assert "relay_evidence_complete" in source
        assert "r.max_climate_gap_s > 90" in source
        assert "simultaneous_wetting" in source
        assert "no_positive_outdoor_ah_advantage" in source
        assert "observed_indoor_ah_delta_10_20m_g_m3" in source
        assert "r.indoor_ah_after_g_m3 - r.indoor_ah_before_g_m3 <= -0.05" in source
        assert "FROM public.setpoint_snapshot" in source
        assert "COALESCE(vpd_readback.value, h.house_vpd_low)" in source
        assert "observed_vpd_delta_10_20m_kpa" in source
        assert "expected_vpd_gain" not in source

    def test_replay_freshness_requires_persisted_observation_provenance(self):
        source = self.migration(192)
        assert "outdoor_observation_ts" in source
        assert "ts - outdoor_observation_ts" in source
        assert "conservative_change_observation" in source
        assert "outdoor_observation_ts IS NOT NULL AS observation_backed" in source
        assert "extract(epoch FROM (ts - outdoor_observation_ts)) < 600" in source
        assert "row_number() OVER" in source
        assert "WHERE duplicate_rank = 1" in source
        assert "max(c.outdoor_temp_f)" not in source

    def test_schema_snapshot_mirrors_evidence_contracts(self):
        schema = (REPO_ROOT / "db" / "schema.sql").read_text()
        for token in (
            "fn_house_vpd_control_band(now())",
            "is_deploy_gate_eligible",
            "fn_realized_solar_night_dryout",
        ):
            assert token in schema
        # Migration 341 retired the replay view introduced by 192.
        assert "v_replay_outdoor_freshness" not in schema


class TestResourceAccountingContractSources:
    """Static guards for issue #437's no-fabrication resource contract."""

    def test_migration_sequence_and_contract_tokens(self):
        migration_193 = (REPO_ROOT / "db/migrations/193-canonical-resource-coefficients.sql").read_text()
        migration_194 = (REPO_ROOT / "db/migrations/194-scope-aware-resource-accounting.sql").read_text()
        for token in (
            "equipment_aliases",
            "resource_coefficients",
            "coefficient_source",
            "lower_bound",
            "upper_bound",
            "alternative_revisions",
            "grow_light_main",
            "grow_light_grow",
        ):
            assert token in migration_193
        for token in (
            "materialize_water_meter_events",
            "v_water_ledger_health",
            "manual_or_unattributed",
            "ambiguous_overlap",
            "command_only",
            "conservation_error_gal",
            "partial_shelly_two_channels",
            "whole_controlled_equipment_runtime",
            "available_for_scoring",
        ):
            assert token in migration_194
        assert "equipment_assets" not in migration_194
        assert "drip_runtime_gal" not in migration_194

    def test_consumers_do_not_restore_raw_or_legacy_fallbacks(self):
        daily = (REPO_ROOT / "ingestor/tasks/daily.py").read_text()
        ha = (REPO_ROOT / "ingestor/tasks/ha.py").read_text()
        ingestor = (REPO_ROOT / "ingestor/ingestor.py").read_text()
        mcp = (REPO_ROOT / "mcp/server.py").read_text()
        assert "FROM equipment_assets" not in daily
        assert "MAX(water_total_gal) - MIN(water_total_gal)" not in daily
        assert "water_gal = max(" not in daily
        assert "resource_coefficients" in daily
        assert "rc.valid_from" in daily and "rc.valid_to" in daily
        assert "v_water_attribution_daily" in daily
        assert "resource_evidence" in mcp
        assert "modeled_available_for_scoring" in mcp
        assert "measured_available_for_scoring" in mcp
        assert "async def water_meter_materialize" in ha
        assert "fn_runtime_materialize_water_meter_events('vallery', now())" in ha
        assert '("water_meter_materialize", 60, water_meter_materialize)' in ingestor
