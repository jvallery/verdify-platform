"""Sprint 24.9 fidelity-hardening tests.

Covers the unit-testable subset of S24.9:
  - S24.9.1 (cfg_readback range validation): ranges table present + covers the
    expected safety/band/bias tunables; runtime rejection verified via live
    gate (on_state_change needs an aioesphomeapi state object).
  - S24.9.3 (status='plan_written' on resolve): UPDATE string contains the
    status column (static string check — query itself is integration).
  - S24.9.4 (context-gather sentinel): sentinel is a non-empty string;
    gather_context returns it on subprocess non-zero exit + timeout;
    _deliver_and_log skips actual send_to_iris call when context is the
    sentinel.
  - S24.9.5 (zero-variance rule): documented param list covers the four
    vpd_target zones (firmware sprint-13 flagged west zone specifically).

Not unit-testable here (verified live):
  - S24.9.2 dispatcher SetpointChange validation — requires asyncpg pool
  - S24.9.5 actual DB query over setpoint_snapshot

Run: `pytest tests/test_12_fidelity.py -v`
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import runpy
import sys
from pathlib import Path

import pytest  # noqa: F401  (used by @pytest.fixture in some runs)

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

REPO_ROOT = Path(__file__).resolve().parents[1]


def _tasks_src() -> str:
    """Full source of the tasks implementation.

    Issue #46 split ``ingestor/tasks.py`` into the ``ingestor/tasks/`` package.
    Source-string invariant checks read the whole package (every submodule) so
    the same literal assertions still hold wherever the code now lives.
    """
    pkg = REPO_ROOT / "ingestor" / "tasks"
    if pkg.is_dir():
        return "\n".join(p.read_text() for p in sorted(pkg.glob("*.py")))
    return (REPO_ROOT / "ingestor" / "tasks.py").read_text()


def _tasks_submodule_src(stem: str) -> str:
    """Source of one tasks-package submodule (e.g. 'alerts', 'forecast').

    Pre-#46 these tests sliced a region out of the single tasks.py by section
    marker. With the package split, each task entry-point lives in its own
    submodule, so reading that submodule's source preserves the same scope.
    """
    pkg = REPO_ROOT / "ingestor" / "tasks"
    if pkg.is_dir():
        return (pkg / f"{stem}.py").read_text()
    return (REPO_ROOT / "ingestor" / "tasks.py").read_text()


def _tasks_module_for(name: str) -> Path:
    """Return the package submodule (or legacy file) that defines ``name``.

    Used by AST-based assignment extraction (``_assigned_set``) so it parses the
    one module that owns a top-level assignment rather than the whole package.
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


def _assigned_set(path: Path, name: str) -> set[str]:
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


# ── S24.9.1 — _SETPOINT_RANGES coverage ────────────────────────────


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


# ── S24.9.4 — context-gather failure sentinel ──────────────────────


def test_mcp_alert_ack_does_not_unresolve_resolved_alerts():
    # verdify_services.alerts.ack touches only rows with resolved_at IS NULL; the adapter keeps the reply.
    service = Path("verdify_services/alerts.py").read_text()
    ack_sql = service[service.index("_ACK_SQL = ") : service.index("# Every unresolved repeat")]
    assert "resolved_at IS NULL" in ack_sql
    src = Path("mcp/server.py").read_text()
    start = src.index('elif action == "acknowledge"')
    block = src[start : src.index('elif action == "resolve"', start)]
    assert "alerts_service.ack" in block
    assert "already_resolved" in block


def test_public_health_forecast_outcomes_ignore_evaluated_ok_noops():
    src = Path("db/migrations/106-public-health-ledger-calibration.sql").read_text()
    start = src.index("SELECT 'forecast_action_outcomes_7d'")
    block = src[start : src.index("UNION ALL", start)]
    assert "action_taken <> 'evaluated_ok'" in block


def test_daily_summary_live_uses_scoring_eligible_meter_conservation_only():
    src = _tasks_src()
    start = src.index("async def _refresh_daily_summary_for_date")
    end = src.index("async def daily_summary_live", start)
    block = src[start:end]
    assert "FROM v_water_attribution_daily" in block
    assert 'water_evidence["available_for_scoring"]' in block
    assert 'water_evidence["quality_filtered_meter_gal"]' in block
    assert 'water_evidence["climate_wetting_gal"]' in block
    assert "MAX(water_total_gal) - MIN(water_total_gal)" not in block
    assert "water_gal = max(" not in block


# ── S24.9.5 — the zero-variance rule is gone ─────────────────────────────────


def test_the_zero_variance_rule_is_deleted():
    """It read the setpoint_snapshot band scalars, which nothing serves since the climate law (#1734 C-7)."""
    alerts_source = (REPO_ROOT / "ingestor" / "tasks" / "alerts.py").read_text()
    assert "zero_var_params" not in alerts_source and '"tunable_zero_variance"' not in alerts_source


def test_setpoint_confirmation_monitor_resolves_acknowledged_alerts():
    """Acknowledged setpoint_unconfirmed alerts still block deploy preflight;
    the monitor must resolve them once a confirmation or superseding setpoint
    lands.
    """

    src = _tasks_src()
    start = src.index("async def setpoint_confirmation_monitor")
    block = src[start:]
    assert "al.resolved_at IS NULL" in block
    assert "al.disposition IN ('open', 'acknowledged')" in block
    assert "AND resolved_at IS NULL" in block
    assert "newer.ts > now() - interval '2 hours'" not in block


def test_dispatcher_band_owned_contract_is_explicit():
    """Band params are dispatcher-owned; plans should not emit them as
    tactical knobs. Keep vpd_low explicit so dry-side compliance can't fall
    through a planner/schema ambiguity.
    """
    import tasks

    lighting_circuit_lux_params = frozenset(
        name
        for name in tasks.LIGHTING_CIRCUIT_DEFAULT_PARAMS
        if name.endswith("_lux_threshold") or name.endswith("_lux_hysteresis")
    )
    expected = tasks.CROP_BAND_REG | tasks.LIGHTING_POLICY_PARAMS | lighting_circuit_lux_params
    assert tasks.BAND_DRIVEN_PARAMS == expected
    assert {
        "temp_low",
        "temp_high",
        "vpd_low",
        "vpd_high",
        "band_temp_low_sr",
        "band_temp_target_mid",
        "band_vpd_high_ss",
        "zone_vpd_target_south_sr",
        "zone_vpd_width_below_east",
        "gl_main_lux_threshold",
        "gl_grow_lux_hysteresis",
    } <= set(tasks.BAND_DRIVEN_PARAMS)

    src = _tasks_src()
    assert "fn_band_setpoints(now())" in src
    assert "fn_house_vpd_control_band" not in src  # #1734 CTL-26: fn_band_setpoints is the one band source
    assert "fn_lighting_policy(now())" in src
    assert "fn_lighting_minutes_policy(now())" in src
    assert "LIGHTING_CIRCUIT_DEFAULT_PARAMS" in src
    assert "LIGHTING_POLICY_PARAMS" in src
    assert "param in BAND_DRIVEN_PARAMS" in src


def test_mcp_outcome_kpi_band_fallback_reads_the_band_function():
    """#1734 CTL-26 (release 5 review R5-TEST-2): all four edges come from fn_band_setpoints."""
    mcp_src = Path("mcp/server.py").read_text()
    kpi = mcp_src[mcp_src.index("async def outcome_kpi(") :]
    kpi = kpi[: kpi.index("\n@mcp.")] if "\n@mcp." in kpi else kpi[: kpi.index("\nasync def ", 1)]
    assert "fn_house_vpd_control_band" not in kpi
    assert "band.vpd_low" in kpi and "band.vpd_high" in kpi


def test_setpoint_server_controls_real_lutron_switch_entities_and_confirms_state():
    """The Lutron proxy must command the real switch entities and confirm HA
    state before recording success. The light.* wrappers accept service calls
    but do not reliably report state.
    """
    script = Path("scripts/setpoint-server.py").read_text()

    assert '"main": {"ha_entity": "switch.greenhouse_main", "equipment": "grow_light_main"}' in script
    assert '"grow": {"ha_entity": "switch.greenhouse_grow", "equipment": "grow_light_grow"}' in script
    assert "ha_confirm_state" in script
    assert "asyncio.run_coroutine_threadsafe" in script
    assert "asyncio.new_event_loop" not in script


def test_ha_light_sync_reads_real_lutron_switch_entities():
    """DB equipment_state should trace the same Lutron switch entities the
    proxy commands, not stale light.* wrappers. The ingestor's ha_sensor_sync
    is the only readback (VD-48 deleted the legacy scripts/ha-sensor-sync.py),
    and the controller's own switches record their intent under separate keys.
    """
    import entity_map

    tasks = _tasks_src()

    assert '"switch.greenhouse_main": "grow_light_main"' in tasks
    assert '"switch.greenhouse_grow": "grow_light_grow"' in tasks
    assert '"light.greenhouse_main": "grow_light_main"' not in tasks
    assert '"light.greenhouse_grow": "grow_light_grow"' not in tasks
    assert not Path("scripts/ha-sensor-sync.py").exists()
    assert entity_map.EQUIPMENT_SWITCH_MAP["grow_light_main"] == "grow_light_main_intent"
    assert entity_map.EQUIPMENT_SWITCH_MAP["grow_light_grow"] == "grow_light_grow_intent"


def test_lighting_policy_sql_excludes_esp32_readbacks_from_source_of_truth():
    """Planner/band/manual setpoints are policy; ESP32 rows are acknowledgements."""
    policy = Path("db/migrations/123-lighting-per-circuit-state-machines.sql").read_text()
    recommendation = Path("db/migrations/122-lighting-lux-threshold-recommendation.sql").read_text()

    assert "AND COALESCE(source, '') <> 'esp32'" in policy
    assert "AND COALESCE(source, '') <> 'esp32'" in recommendation
    assert "per-circuit gl_main_*/gl_grow_* lux tunables" in recommendation


def test_lighting_status_and_timeline_follow_firmware_hysteresis():
    """Graphs must show the same ON/OFF band behavior that firmware enforces."""
    status = Path("db/migrations/126-lighting-qualified-minutes.sql").read_text()
    occupancy_status = Path("db/migrations/135-lighting-occupancy-task-demand.sql").read_text()
    timeline = Path("db/migrations/127-lighting-timeline-qualified-minutes.sql").read_text()

    assert "v_lighting_minutes_status_now" in status
    assert "qualified minute = exterior/natural lux" in status
    assert "me.natural_qualified OR me.switch_on" in occupancy_status
    assert "target_light_minutes" in status
    assert "plant_supplement_demand" in occupancy_status
    assert "occupancy_lux_demand" in occupancy_status
    assert "exterior_lux_fresh" in occupancy_status
    assert "j.in_light_window" in occupancy_status
    assert "j.occupancy_active" in occupancy_status
    assert "CREATE OR REPLACE FUNCTION fn_lighting_timeline" in timeline
    assert "fn_lighting_minutes_policy((SELECT now_ts FROM bounds), p_greenhouse_id)" in timeline
    assert "main_pre_minutes < r.row_main_target_light_minutes" in timeline
    assert "grow_pre_minutes < r.row_grow_target_light_minutes" in timeline
    assert "main_natural_qualified OR main_on" in timeline
    assert "grow_natural_qualified OR grow_on" in timeline
    assert "legacy DLI target columns remain compatibility-only" in timeline
    assert "dli_today <" not in timeline
    assert "COALESCE(t.qualified_light_minutes, 0) < p.target_light_minutes" in occupancy_status


def test_band_trace_params_have_sensor_registry_readbacks():
    """The canonical band trace depends on cfg_* readbacks for all band params."""
    import entity_map

    from verdify_schemas.tunable_registry import REGISTRY

    for param in ("temp_low", "temp_high", "vpd_low", "vpd_high"):
        assert param in REGISTRY
        assert REGISTRY[param].push_owner == "band"
        assert param in set(entity_map.SETPOINT_MAP.values())
        assert param in set(entity_map.CFG_READBACK_MAP.values())


def test_alert_monitor_avoids_greenhouse_state_hot_path_scans():

    # alert_monitor is the sole entry point in the alerts submodule (#46 split),
    # so its module source is exactly the function body scope this test guards.
    body = _tasks_submodule_src("alerts")
    assert "async def alert_monitor" in body

    assert "FROM v_greenhouse_state" not in body
    assert "FROM climate" in body
    # No alert reads a threshold from the settings ledger (RULINGS AF2).
    assert "fn_setpoint_at(" not in body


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


def test_firmware_lighting_telemetry_fails_closed_when_time_invalid():
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    greenhouse = Path("firmware/greenhouse.yaml").read_text()
    hardware = Path("firmware/greenhouse/hardware.yaml").read_text()
    sensors = Path("firmware/greenhouse/sensors.yaml").read_text()

    time_block = greenhouse[greenhouse.index("time:") : greenhouse.index("# ───────────────────── BINARY SENSORS")]
    assert "platform: sntp" in time_block
    assert "id: sntp_time" in time_block
    assert "platform: homeassistant" not in time_block
    assert "!secret controller_ntp_1" in time_block
    assert 'name: "Controller Time Status"' in greenhouse
    assert 'name: "SNTP Status"' not in greenhouse
    assert 'ESP_LOGW("grow_light","main OFF: time_invalid")' in controls
    assert 'ESP_LOGW("grow_light","grow OFF: time_invalid")' in controls
    assert 'id(gl_main_reason).publish_state("time_invalid")' in controls
    assert 'id(gl_grow_reason).publish_state("time_invalid")' in controls
    assert "id(grow_light_main).turn_off()" in controls
    assert "id(grow_light_grow).turn_off()" in controls
    assert 'id(gl_main_decision_epoch).publish_state("invalid")' in controls
    assert 'id(gl_grow_decision_epoch).publish_state("invalid")' in controls
    lighting_text_block = hardware[hardware.index("id: gl_main_state_text") : hardware.index("id: ts_lead_fan")]
    assert lighting_text_block.count("update_interval: never") == 4
    assert 'id: controller_time_epoch\n    name: "Controller Time Epoch"' in sensors
    assert 'id: gl_main_decision_epoch\n    name: "GL Main Decision Epoch"' in sensors
    assert 'id: gl_grow_decision_epoch\n    name: "GL Grow Decision Epoch"' in sensors
    assert "return (float)now.timestamp" not in sensors
    assert "publish_lighting_epoch(id(gl_main_decision_epoch), time.timestamp)" in controls
    assert "publish_lighting_epoch(id(gl_grow_decision_epoch), time.timestamp)" in controls


def _inline_fn(source: str, signature: str) -> str:
    """One inline function of a firmware header, from its signature to its closing brace."""
    body = source[source.index(signature) :]
    return body[: body.index("\n}\n")]


def _relay_pass() -> str:
    """climate_law::relay_pass() (lib/climate_law_glue.h): the relay layer, then the override layer, then the
    interlocks over a press and the fog holds. Phase 3 (#1671) moved the phase 2 call sites of
    apply_manual_overrides() and the fog force-off here; the native suite (test_climate_law.cpp,
    glue_override_rails and protection_clears_overrides) drives it. contracts: fidelity-guards-phase3."""
    return _inline_fn(Path("firmware/lib/climate_law_glue.h").read_text(), "inline RelayPass relay_pass(")


def _climate_pulse_open(controls: str) -> str:
    """Section 12's only place that opens a climate mister: mister_step()'s open command, asked of the engine's
    grant (phase 3; phase 2's turn_on_zone lambda)."""
    start = controls.index("if (mister_cmd.open_zone >= 0) {")
    return controls[start : controls.index("mister_law_now = mister_law;", start)]


def test_controller_time_failure_is_final_fog_rail():
    """Phase 2 (running alone, #1638): the clock is no longer a fog or climate-mist term. Without a
    trusted clock the band is the corridor and fog follows it; the engine's climate-demand input
    keeps today's clock term (RULINGS C2) and lighting keeps its own time_invalid test. Phase 3: the
    rails are the relay layer's fog hold; the engine's fog demand is climate_law::climate_fog_wanted()
    (RULINGS T4), with the same clock term."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    sensors = Path("firmware/greenhouse/sensors.yaml").read_text()
    logic = Path("firmware/lib/greenhouse_logic.h").read_text()

    assert "const bool wall_clock_valid = sntp_now.is_valid() && !id(sntp_failed);" in controls
    assert "sntp_acquisition_valid(id(sntp_acquired), sntp_now.is_valid(), id(sntp_failed));" in controls
    assert "int local_hour = wall_clock_valid ? sntp_now.hour : 12;" in controls
    assert '"time_invalid"' not in controls[: controls.index("/**************** 10")]
    assert "controller_time_valid" not in controls

    rule = logic[logic.index("inline const char* fog_force_off_reason(") :]
    rule = rule[: rule.index("\n}\n")]
    assert "time_invalid" not in rule and "controller_time_valid" not in rule

    final_gate_start = controls.index("const FogForceOffInputs fog_rails{")
    final_gate_end = controls.index("/**************** 10", final_gate_start)
    final_gate = controls[final_gate_start:final_gate_end]
    assert "time_valid" not in final_gate[: final_gate.index("};")]
    # The relay's force-off: the rails alone, no clock term.
    assert "const bool fog_hold = fog_forced_off(mode, fog_rails);" in final_gate
    # The engine's climate fog demand keeps today's clock term (C2), after the override layer (T4).
    # AD1: a fogger press's demand is apart from the law's: its own holds but the drips.
    assert (
        "climate_law::climate_fog_wanted(\n"
        "              law_request.fog || pass_out.run_once, fog_forced_off(mode, fog_rails_but_drips),\n"
        "              manual_force.fog, manual_fog_hold_reason(fog_rails_but_drips)[0] != '\\0', wall_clock_valid);"
    ) in final_gate
    # RULINGS AG2: the law's own fog keeps the 8 F dew-point margin (outside SENSOR_FAULT), dropped from the request
    # before relay_pass(); the engine's demand above reads the same gated request. Native test: law_fog_wet_rails.
    dew_gate = "if (!climate_law::law_fog_dew_margin_ok(mode, Tin, indoor.dew_point_f)) law_request.fog = false;"
    assert final_gate.index(dew_gate) < final_gate.index("const climate_law::RelayPass pass_out")
    # #2185: the drying air, and ten minutes after it, drop the law's fog and mist from the same request, so neither the
    # relay nor the engine sees one; never through fog_hold, which would stop a fogger press too. The time left is RAM.
    # Native test: drying_holds_the_laws_wetting.
    drying_hold = "climate_law::drying_wet_hold(drying_wet_hold_ms, law_request, law_relays.drying_air, raw_dt_ms);"
    assert final_gate.index(drying_hold) < final_gate.index("const climate_law::RelayPass pass_out")
    assert "static uint32_t drying_wet_hold_ms = 0;" in final_gate
    assert "drying" not in final_gate[: final_gate.index("const bool fog_hold =")]
    assert "law, manual_force, fog_forced_off(" not in controls
    glue = Path("firmware/lib/climate_law_glue.h").read_text()
    margin = _inline_fn(glue, "inline bool law_fog_dew_margin_ok(")
    assert "return mode == SENSOR_FAULT || (temp_f - dew_point_f >= WET_DEW_MARGIN_F);" in margin
    fog_wanted = _inline_fn(glue, "inline bool climate_fog_wanted(")
    assert (
        "return ((law_or_run_once_fog && !law_rails_but_drips_force_off) || (press_fog && !press_holds_but_drips)) &&\n"
        "           wall_clock_valid;"
    ) in fog_wanted
    mist_wanted = controls[controls.index("const bool climate_mist_wanted =") :]
    mist_wanted = mist_wanted[: mist_wanted.index(";") + 1]
    assert "= law_request.mist && any_mister_wet_allowed" in mist_wanted and "&& wall_clock_valid;" in mist_wanted
    for retired in (
        "!fog_forced_off(mode, fog_rails_but_drips) && wall_clock_valid;",
        "if (fog_forced_off(mode, fog_rails)) {",
        "willFog = false;",
    ):
        assert retired not in controls, retired

    relay_apply = controls[controls.index("/**************** 11") : controls.index("/**************** 12")]
    assert "law_relay_in.fog_hold = fog_hold;" in relay_apply
    assert "wall_clock_valid" not in relay_apply[: relay_apply.index("const climate_law::RelayPass pass_out")]
    assert "if (in.fog_hold && !press_fogs) p.out.fog = false;" in _relay_pass()

    fog_start = controls.index("char fog_block_reason")
    fog_end = controls.index("static char last_fog_block_reason", fog_start)
    fog_block = controls[fog_start:fog_end]
    assert "fog_force_off_reason(mode, fog_rails)" in fog_block
    assert fog_block.index("fog_force_off_reason(mode, fog_rails)") < fog_block.index("id(fog_rly)->state")
    assert "if(!now.is_valid() || id(sntp_failed)) return NAN;" in sensors


def test_full_epoch_telemetry_uses_text_sensor_not_float():
    sensors = Path("firmware/greenhouse/sensors.yaml").read_text()
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    ingestor_src = Path("ingestor/ingestor.py").read_text()
    entity_map_src = Path("ingestor/entity_map.py").read_text()
    migration = Path("db/migrations/129-exact-time-text-epochs.sql").read_text()

    assert "Full Unix epochs exceed ESPHome sensor float precision" in sensors
    assert 'snprintf(buf, sizeof(buf), "%lld", (long long)now.timestamp)' in sensors
    assert 'snprintf(buf, sizeof(buf), "%lld", (long long)epoch)' in controls
    assert "INTEGER_DIAGNOSTIC_COLUMNS" in ingestor_src
    assert "Decimal(str(value).strip())" in ingestor_src
    assert '"controller_time_epoch": "controller_time_epoch",  # TextSensorInfo exact epoch string' in entity_map_src
    assert "DROP VIEW IF EXISTS v_lighting_traceability_now" in migration
    assert "round(decision.value::numeric)::bigint" in migration


def test_integer_diagnostic_parser_preserves_epoch_string_precision():
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "1779093872") == 1779093872
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "1779093872.0") == 1779093872
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "1779093872.5") is None
    assert ingestor._coerce_integer_diagnostic("controller_time_epoch", "invalid") is None


def test_firmware_omits_mqtt_and_uses_ingestor_occupancy_push():
    greenhouse = Path("firmware/greenhouse.yaml").read_text()
    hardware = Path("firmware/greenhouse/hardware.yaml").read_text()
    ingestor_src = Path("ingestor/ingestor.py").read_text()
    tasks_src = _tasks_src()
    push_src = Path("ingestor/esp32_push.py").read_text()
    occupancy_src = Path("ingestor/occupancy.py").read_text()
    entity_map_src = Path("ingestor/entity_map.py").read_text()

    api_block = greenhouse[greenhouse.index("\napi:\n") : greenhouse.index("\nota:\n")]
    assert "\nmqtt:" not in greenhouse
    assert "sentinel/occupancy/greenhouse_zone" not in greenhouse
    assert "id: sw_greenhouse_occupied" in hardware
    assert 'name: "Greenhouse Occupied"' in hardware
    assert '"greenhouse_occupied": "occupancy"' in entity_map_src
    # #1370: two occupancy inputs feed the one latch, ha_sensor_sync (fallback)
    # and the Frigate MQTT subscriber; the reconnect replay is the only other push.
    assert "sync_occupancy_state(" not in ingestor_src
    assert "occupancy_mqtt_loop(pool)" in ingestor_src
    assert "sync_occupancy_state(" in Path("ingestor/occupancy_mqtt.py").read_text()
    assert "refresh_latest_occupancy_state(pool" in ingestor_src
    assert "sync_occupancy_state(" in tasks_src
    assert "expire_occupancy_latch(pool" in tasks_src
    assert "OCCUPANCY_LATCH_MIN" in occupancy_src
    assert "OCCUPANCY_VISIT_MAX_MIN" in occupancy_src
    assert "recording_quiet_occupancy_active" not in occupancy_src
    assert "quiet mode held" not in occupancy_src
    # VD-47: no button lifts occupancy any more; the quiet override and its script are gone.
    assert "script.execute: occupancy_quiet_override" not in greenhouse
    assert "occupancy_override_until_ms" not in hardware
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    assert "Occupancy fail-safe expired without fresh API detection" in controls
    assert "occupancy_mist_inhibit" not in push_src
    assert "greenhouse_occupied API switch unavailable" in push_src
    assert 'push_to_esp32([("greenhouse_occupied"' in push_src
    assert "encryption:" in api_block


def test_firmware_heap_churn_sources_stay_removed():
    external = Path("firmware/greenhouse/external_sensors.yaml").read_text()
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    hardware = Path("firmware/greenhouse/hardware.yaml").read_text()
    sensors = Path("firmware/greenhouse/sensors.yaml").read_text()

    assert '"rapid_wind"' not in external
    assert "std::string payload(data.begin(), data.end());" in external
    assert "bool is_obs_st" in external
    assert "ctl_snapshot_json" not in hardware
    assert "ctl_snapshot_json" not in controls
    probe_block = sensors[
        sensors.index("id: probe_health") : sensors.rindex(
            "###############################################################################"
        )
    ]
    assert "char result[96]" in probe_block
    assert "result += " not in probe_block


def test_lighting_automation_audit_checks_state_graph_labels():
    """The lighting proof separates the simple home state fades from the
    detailed forecast panel's shaded hysteresis bands.
    """
    src = Path("scripts/audit-lighting-automation.py").read_text()

    assert "lighting state graph labels and fills" in src
    for token in (
        "Solar Forecast",
        "Tempest/Forecast Lux",
        "Main Light On",
        "Grow Light On",
        "Main ON Threshold",
        "Grow ON Threshold",
        "fn_lighting_minutes_policy",
        "equipment_state",
        "weather_forecast",
        "axisPlacement",
        "custom.gradientMode",
        "custom.fillBelowTo",
    ):
        assert token in src


def test_lighting_automation_audit_checks_policy_source_and_hysteresis_contracts():
    src = Path("scripts/audit-lighting-automation.py").read_text()

    assert "lighting policy source-of-truth guard" in src
    assert "lighting graph hysteresis contract" in src
    assert "lighting rollback freshness guard" in src
    assert "current_firmware_start" in src
    assert "ESP32 readbacks are excluded" in src
    assert "fn_lighting_minutes_policy((SELECT now_ts FROM bounds), p_greenhouse_id)" in src
    assert "main_pre_minutes < r.row_main_target_light_minutes" in src
    assert "grow_pre_minutes < r.row_grow_target_light_minutes" in src


def test_lighting_automation_audit_checks_tunable_and_lutron_contracts():
    """The proof gate should cover planner ownership of per-circuit tunables
    and the real Lutron switch path, because those are enforcement boundaries.
    """
    src = Path("scripts/audit-lighting-automation.py").read_text()

    assert "tunable registry per-circuit lighting contract" in src
    # Per-circuit lighting is schedule-layer owned, not planner-pushable: the
    # audit now enforces push_owner=='schedule' / control_class=='scheduled_policy'
    # and that the params are NOT in the planner-writable surface.
    assert 'REGISTRY[param].push_owner != "schedule"' in src
    assert 'REGISTRY[param].control_class != "scheduled_policy"' in src
    assert "param in PLANNER_PUSHABLE_REG" in src
    assert "REGISTRY[param].tier != 2" in src
    assert "retired shared and DLI lighting params are gone" in src
    assert "Lutron switch enforcement path" in src
    assert '"switch.greenhouse_main": "grow_light_main"' in src
    assert '"switch.greenhouse_grow": "grow_light_grow"' in src
    assert '"light.greenhouse_main"' in src
    assert '"light.greenhouse_grow"' in src


def test_grafana_dashboard_provider_poll_interval_avoids_sqlite_lock_churn():
    provider = Path("grafana/provisioning/dashboards/provider.yml").read_text()

    match = re.search(r"updateIntervalSeconds:\s*(\d+)", provider)
    assert match is not None
    assert int(match.group(1)) >= 300
    assert "path: /etc/grafana/provisioning/dashboards/json" in provider
    assert "allowUiUpdates: true" in provider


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


# ── S24.9.3 — status='plan_written' on resolve ─────────────────────


def test_dispatcher_coerces_registry_bounds_before_insert_and_push():
    import tasks

    high_value, high_reason = tasks._coerce_registry_value("mister_water_budget_gal", 320.0)
    assert high_value == 300.0
    assert high_reason is not None
    assert "nearest_safe=300" in high_reason

    low_value, low_reason = tasks._coerce_registry_value("mister_engage_delay_s", 0)
    assert low_value == 30.0
    assert low_reason is not None
    assert "nearest_safe=30" in low_reason

    switch_value, switch_reason = tasks._coerce_registry_value("sw_direct_wet_gate_enabled", 2.0)
    assert switch_value is None
    assert switch_reason is not None
    assert "outside registry switch values [0, 1]" in switch_reason


def test_dispatcher_direct_push_uses_dispatchable_changes_only():

    src = _tasks_src()
    start = src.index("async def setpoint_dispatcher")
    end = src.index("def _fetch_forecast", start)
    body = src[start:end]
    assert "dispatchable_changes: list[tuple[str, float, str]] = []" in body
    assert "dispatchable_changes.append((param, float(val), source))" in body
    assert "for param, val, _source in dispatchable_changes:" in body
    assert "for param, val in changes:" in body


def test_dispatcher_writes_guardrail_hold_audits_without_setpoint_push():

    src = _tasks_src()
    start = src.index("async def setpoint_dispatcher")
    end = src.index("def _fetch_forecast", start)
    body = src[start:end]
    assert "_write_clamp_audit_rows(conn, clamps_to_log, set())" in body
    assert "guardrail hold/audit row(s) with no ESP32 push" in body
    assert "plan_id" in body
    assert "plan_ts" in body


def test_plan_transition_audit_migration_penalizes_guardrail_dependence():
    migration = (REPO_ROOT / "db" / "migrations" / "120-plan-transition-guardrail-audit.sql").read_text()
    assert "fn_plan_transition_audit" in migration
    assert "v_plan_guardrail_scorecard" in migration
    assert "held_by_guardrail" in migration
    assert "v_anchor - COALESCE(v_penalty, 0)" in migration


def test_single_path_removes_runtime_shadow_surfaces():
    assert not (REPO_ROOT / "ingestor" / "planner_graph_shadow.py").exists()
    assert not (REPO_ROOT / "mcp" / "server_shadow.py").exists()
    assert not (REPO_ROOT / "hermes" / "iris-shadow" / "config.yaml").exists()
    assert not (REPO_ROOT / "hermes" / "iris-shadow" / "SOUL.md").exists()
    assert not (REPO_ROOT / "scripts" / "compare-shadow-plans.py").exists()
    assert not (REPO_ROOT / "scripts" / "planner-graph-shadow-smoke.py").exists()
    assert not (REPO_ROOT / "scripts" / "planner-graph-shadow-report.py").exists()

    # docker-compose.yml was removed with the VM-era stack on the k3s single-env
    # migration; the runtime-shadow-profile concern it guarded is now covered by
    # the shadow-file absence assertions above.

    schema = (REPO_ROOT / "db" / "schema.sql").read_text()
    assert "plan_delivery_log_shadow" not in schema
    assert "setpoint_plan_shadow" not in schema
    assert "plan_journal_shadow" not in schema


def test_single_path_policy_docs_do_not_reintroduce_alternate_rollout():
    policy_files = (
        "docs/firmware-climate-intent-controller-final-design-2026-05-24.md",
        "docs/BACKLOG.md",
        "docs/backlog/firmware.md",
        "firmware/greenhouse/tunables.yaml",
        "firmware/greenhouse/globals.yaml",
        "scripts/firmware-dwell-preview.sh",
    )
    forbidden_terms = ("shadow", "canary")
    hits = []
    existing = []
    for rel_path in policy_files:
        path = REPO_ROOT / rel_path
        if not path.exists():
            continue
        existing.append(rel_path)
        text = path.read_text().lower()
        for term in forbidden_terms:
            if term in text:
                hits.append(f"{rel_path}:{term}")
    assert existing
    assert not hits


def test_firmware_misters_have_no_standalone_zone_stress_path():
    """A climate mister pulse needs the house humidity request; a stressed zone only chooses where the pulse goes.
    Phase 3 (#1671, plan 4.8): the request is the law's (law_request.mist, which the drying hold drops, #2185), the
    pulse train climate_law::mister_step(), which asks for nothing without the request or an allowed zone; zone stress
    is read only in mister_choose_zone(). sw_mister_closes_vent is inert (RULINGS T7 item 4, decision 20)."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    law = Path("firmware/lib/climate_law.h").read_text()
    assert (
        "const bool mister_request = law_request.mist && !budget_block && !occupancy_blocks && !irrigation_block;"
        in controls
    )
    assert "mister_in.request = mister_request;" in controls
    assert "const climate_law::MisterCommand mister_cmd = climate_law::mister_step(mister_law, mister_in);" in controls
    step = _inline_fn(law, "inline MisterCommand mister_step(")
    no_request = step[step.index("if (!in.request || !any_allowed) {") :]
    no_request = no_request[: no_request.index("        return c;\n    }")]
    assert "c.open_zone" not in no_request  # no request, no allowed zone: nothing is asked for
    assert step.index("if (!in.request || !any_allowed) {") < step.index("c.open_zone = mister_choose_zone(in);")
    for retired in (
        "zone_mister_demand",
        "humidity_demand",
        "any_zone_stressed",
        "global_stressed",
        "mister_vent_ok",
    ):
        assert retired not in controls, retired


def test_site_content_populator_corpus_roots_are_post_vm_decommission():
    """#43/#400: the RAG corpus source of truth must never point at the dead
    iris-VM vault mount again. The always-live root is the in-repo docs tree
    (packaged into the ingestor image)."""
    script = Path("scripts/populate-site-content.py").read_text()
    assert "/mnt/iris" not in script  # grep proof, per the #400 acceptance
    assert '(REPO_ROOT / "docs", REPO_ROOT),' in script


def test_climate_action_scorecard_single_day_pushdown_contract():
    """#498: outcome_kpi's action scorecard reads the migration-202 single-day
    function, not the whole-window view. The function must keep the sargable
    day bounds intersected with the effectiveness 14-day window, the
    fn_equip_at tie-order dedup, and the once-per-channel carry lookup; its
    byte-equivalence to the view is pinned by the migration contract test."""
    migration = (REPO_ROOT / "db" / "migrations" / "202-climate-action-scorecard-date-pushdown.sql").read_text()
    contract_test = (
        REPO_ROOT / "db" / "migrations" / "tests" / "test-202-climate-action-scorecard-date-pushdown.sql"
    ).read_text()
    schema = (REPO_ROOT / "db" / "schema.sql").read_text()
    server = (REPO_ROOT / "mcp" / "server.py").read_text()

    for token in (
        "CREATE OR REPLACE FUNCTION public.fn_climate_action_daily_scorecard(target_date date)",
        # day bounds must stay intersected with the rolling window (GREATEST),
        # or a day at the window edge diverges from the view
        "GREATEST(",
        "now() - interval '14 days'",
        "(target_date::timestamp AT TIME ZONE 'America/Denver')",
        "((target_date + 1)::timestamp AT TIME ZONE 'America/Denver')",
        # fn_equip_at returns the smallest-ctid duplicate at equal timestamps
        "DISTINCT ON (es.equipment, es.ts)",
        # once-per-channel carry: without MATERIALIZED the planner re-executes
        # the lookup per grp=0 sample-channel row (measured 46k execs / 11.5 s)
        "carry AS MATERIALIZED",
    ):
        assert token in migration

    assert "CREATE FUNCTION public.fn_climate_action_daily_scorecard(target_date date)" in schema
    assert "FROM fn_climate_action_daily_scorecard($1::date)" in server
    assert "fn_climate_action_daily_scorecard" in server.split("source_tables=[")[1].split("]")[0]
    assert "FROM v_climate_action_daily_scorecard" not in server

    # the container contract test proves fn == view per date, both directions
    assert "fn/view divergence" in contract_test
    assert "EXCEPT" in contract_test

    # schema.sql must carry the migration's function body VERBATIM (pg_dump
    # prints prosrc as stored, so any drift here is drift from what prod
    # would dump after the migration applies)
    mig_body = migration.split("AS $$\n", 1)[1].split("\n$$;", 1)[0]
    schema_fn = schema.split(
        "CREATE FUNCTION public.fn_climate_action_daily_scorecard(target_date date) RETURNS TABLE",
        1,
    )[1]
    schema_body = schema_fn.split("    AS $$\n", 1)[1].split("\n$$;", 1)[0]
    assert schema_body == mig_body


def test_health_checks_require_climate_action_log_freshness():
    api = (REPO_ROOT / "api" / "main.py").read_text()

    assert "climate_action_log_age_seconds" in api
    assert "CLIMATE_ACTION_PROOF_MISSING_SQL" in api
    assert "climate_action_log_proof_missing" in api
    assert "FROM climate_action_log" in api
    assert "service_climate_action_log" in api
    # The age boundary and service status are exercised together through /health in test_public_api.py.
    assert 'checks["service_ingestor"]' in api
    assert "isinstance(action_age, (int, float))" in api
    assert 'checks["service_climate_action_log"] = (' in api
    assert "and action_age < 300 and not action_proof_missing else" in api

    preflight = (REPO_ROOT / "scripts" / "firmware-deploy-preflight.sh").read_text()
    assert "VERDIFY_DB_STATEMENT_TIMEOUT_MS" in preflight
    assert "statement_timeout=${DB_STATEMENT_TIMEOUT_MS}" in preflight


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


def test_climate_telemetry_uses_actual_mister_pulse_state():
    controls = (REPO_ROOT / "firmware" / "greenhouse" / "controls.yaml").read_text()
    start = controls.index("/*** ClimateIntent controller decision")
    end = controls.index("/*** OBS-1e", start)
    block = controls[start:end]

    # Phase 3 (RULINGS X1): the state comes from the mister relays as they are and the pulse train as
    # mister_step() left it (climate_law::moisture_assist(), native test law_decision_telemetry), not from the
    # decision; the S1/S2 stage machine and its engage_delay state are gone with section 12's old code.
    assert (
        "const bool mister_relay_on =\n"
        "              id(south_wall_mister).state\n"
        "              || id(west_wall_mister).state\n"
        "              || id(center_mister).state;"
    ) in block
    assert (
        "const climate_law::MoistureAssist assist = climate_law::moisture_assist(\n                law.mist, mister_relay_on,"
        in block
    )
    assert "                mister_law_now);" in block
    assert "const char* effective_moisture_state = assist.state;" in block
    assert "const char* effective_moisture_zone = assist.zone;" in block
    assert "const float effective_next_mist_s = assist.next_mist_s;" in block
    assert "mister_law_now = mister_law;" in controls
    assist = _inline_fn(Path("firmware/lib/climate_law_glue.h").read_text(), "inline MoistureAssist moisture_assist(")
    assert 'if (mister_on) return {"pulse_on", zone, 0.0f};' in assist
    assert (
        'if (law_mist && m.phase == MISTER_GAP) return {"pulse_gap", "none", float(m.timer_ms) / float(MS_PER_S)};'
        in assist
    )
    assert 'return {"inactive", "none", -1.0f};' in assist
    for retired in ("const bool selected_wet_action", "climate_zone_name(", '"engage_delay"'):
        assert retired not in block, retired
    assert "id(gh_climate_moisture_assist_state).publish_state(effective_moisture_state)" in block
    assert "id(gh_climate_moisture_zone).publish_state(effective_moisture_zone)" in block


def test_climate_action_log_persists_moisture_exchange_telemetry():
    controls = (REPO_ROOT / "firmware" / "greenhouse" / "controls.yaml").read_text()
    hardware = (REPO_ROOT / "firmware" / "greenhouse" / "hardware.yaml").read_text()
    ingestor_src = (REPO_ROOT / "ingestor" / "ingestor.py").read_text()
    entity_map = (REPO_ROOT / "ingestor" / "entity_map.py").read_text()
    types = (REPO_ROOT / "firmware" / "lib" / "greenhouse_types.h").read_text()

    assert "id: gh_climate_moisture_exchange" in hardware
    assert '"climate_moisture_exchange": "climate_moisture_exchange"' in entity_map
    assert '"climate_moisture_exchange",' in ingestor_src
    assert 'moisture_exchange = _parse_json_object(state.system.get("climate_moisture_exchange"))' in ingestor_src
    assert 'source_system_state["climate_moisture_exchange"] = moisture_exchange' in ingestor_src

    for token in (
        "moisture_exchange_action",
        "moisture_exchange_reason",
        "moisture_vent_vpd_gain_kpa",
        "moisture_heat_vpd_gain_kpa",
        "moisture_outdoor_fresh",
        "moisture_vent_overcools",
        "moisture_heat_assist_corun",
        "moisture_heat_assist_active",
        "moisture_heat_assist_timer_ms",
    ):
        assert token in types

    # Phase 3 (RULINGS T3, declared change 10): the action is the law's drying run and the reason its refusal;
    # the mode machine's projections publish their neutral values. Package 4.3: describe_law_decision()
    # (lib/climate_law_glue.h, native test law_decision_telemetry) builds the record from the law alone, the other
    # fields value-initialised (false, zero), with nothing from the mode machine's describe_climate_decision_for_action().
    decide = _inline_fn(
        Path("firmware/lib/climate_law_glue.h").read_text(), "inline ClimateActionDecision describe_law_decision("
    )
    for token in (
        "ClimateActionDecision d{};",
        'd.moisture_exchange_action = law.drying ? "vent_dehum" : "none";',
        "DRY_REFUSAL_NAMES[dr]",
        "d.moisture_outdoor_fresh = out_ok;",
    ):
        assert token in decide, token
    assert "describe_climate_decision_for_action" not in decide
    for field in ("moisture_vent_overcools", "moisture_heat_assist_active", "moisture_heat_assist_timer_ms"):
        assert field not in decide, field
    assert "ClimateActionDecision climate_decision = climate_law::describe_law_decision(" in controls
    assert "describe_effective_climate_decision(" not in controls

    # Compact keys fit Home Assistant's 255-character state; the ingestor expands them. The action alone goes to
    # gh_climate_moisture_exchange and the JSON to its _details entity.
    for token in (
        '\\"_mx\\":1,\\"a\\":\\"%s\\",\\"r\\":\\"%s\\",\\"vg\\":%.3f,',
        '\\"hg\\":%.3f,\\"of\\":%s,',
        '\\"vo\\":%s,\\"hc\\":%s,',
        '\\"ha\\":%s,\\"ht\\":%.0f}',
        "id(gh_climate_moisture_exchange).publish_state(climate_decision.moisture_exchange_action)",
        "id(gh_climate_moisture_exchange_details).publish_state(moisture_exchange)",
    ):
        assert token in controls
    assert "id: gh_climate_moisture_exchange_details" in hardware
    assert '"climate_moisture_exchange_details": "climate_moisture_exchange"' in entity_map


def test_climate_decision_surface_excludes_fert_and_drip_relays():
    types_src = (REPO_ROOT / "firmware" / "lib" / "greenhouse_types.h").read_text()
    relay_block = types_src[
        types_src.index("struct RelayOutputs") : types_src.index(
            "// ── ClimateIntent candidate-action controller contract"
        )
    ]
    for climate_relay in ("heat1", "heat2", "fan1", "fan2", "fog", "vent"):
        assert f"bool {climate_relay};" in relay_block
    for forbidden in ("fert", "drip", "fertilizer", "irrig"):
        assert forbidden not in relay_block.lower()

    logic_src = (REPO_ROOT / "firmware" / "lib" / "greenhouse_logic.h").read_text()
    decision_block = logic_src[
        logic_src.index("inline ClimateActionDecision evaluate_climate_decision") : logic_src.index(
            "inline Mode climate_action_to_mode"
        )
    ]
    for forbidden in ("fert", "drip", "fertilizer", "irrig"):
        assert forbidden not in decision_block.lower()

    # Phase 3: the climate decision is the law's Output and its relay layer; neither names a fertilizer or drip
    # relay (the irrigation engine owns them).
    law = (REPO_ROOT / "firmware" / "lib" / "climate_law.h").read_text()
    for struct in ("struct Output {", "struct RelayState {", "struct RelayInputs {"):
        block = law[law.index(struct) :]
        block = block[: block.index("};")]
        for forbidden in ("fert", "drip", "irrig"):
            assert forbidden not in block.lower(), (struct, forbidden)


def test_climate_wet_assist_is_separate_from_crop_direct_wet_windows():
    """#1161 (F6): ADR-0007's center-only routing is gone. Each mister zone takes climate VPD pulses
    by one rule, irr_vpd_zone_allowed(): the climate demand and its safety gate, an effective VPD
    member of the irrigation program, no watchdog back-off or latch, the zone's duty cap and SAF-4."""
    controls = (REPO_ROOT / "firmware" / "greenhouse" / "controls.yaml").read_text()
    engine = (REPO_ROOT / "firmware" / "lib" / "irrigation_program.h").read_text()
    greenhouse = (REPO_ROOT / "firmware" / "greenhouse.yaml").read_text()

    assert "const bool climate_wet_assist_safety_ok" in controls
    # Phase 3 (#1671, contract phase3-wiring section 6): the zone gate's safety term is
    # climate_law::zone_gate_safety_ok() with today's terms (occupancy, feed hold, house VPD above the band's high
    # edge, the dew margin) and the compiled 8 F wetting margin with no night test (RULINGS B3); the demand is the
    # law's mister request. Native test: engine_inputs.
    assert (
        "const bool climate_wet_assist_safety_ok = climate_law::zone_gate_safety_ok(\n"
        "              occupancy_moisture_block, feed_hold_active, VPD, law_band.vpd_high, wet_dew_margin_f);"
    ) in controls
    gate = _inline_fn(Path("firmware/lib/climate_law.h").read_text(), "inline bool zone_gate_safety_ok(")
    assert "return !occupied && !feed_hold && std::isfinite(house_vpd) && house_vpd > vpd_high" in gate
    assert "&& std::isfinite(dew_margin_f) && dew_margin_f >= WET_DEW_MARGIN_F;" in gate
    for gone in (
        "climate_wet_assist_permitted(sensor_in, setpts)",
        "climate_wet_assist_demand",
        "WetTopologyPolicy",
        "resolve_wet_request",
        "WetCommandOrigin",
        "WetRelay::CENTER_MISTER",
        "const bool south_wet_allowed = false;",
        "const bool west_wet_allowed = false;",
        "id(sw_arbiter_zone_enabled)",
    ):
        assert gone not in controls, gone
    assert not (REPO_ROOT / "firmware" / "lib" / "irrigation_policy.h").exists()
    assert "lib/irrigation_policy.h" not in greenhouse
    for zone, line in (("center", "kL04"), ("south", "kL07"), ("west", "kL09")):
        assert (
            f"const bool {zone}_wet_allowed = irr_climate_zone_allowed(\n"
            f"              verdify_irr::{line}, law.mist, climate_wet_assist_safety_ok, "
            "mister_volume_hard_block);"
        ) in controls
    rule = engine[engine.index("inline bool irr_vpd_zone_allowed(") :]
    rule = rule[: rule.index("\n}\n")]
    for term in (
        "!g.demand",
        "!g.safety_ok",
        "g.saf4_tripped",
        "!irr_effective_vpd_member(p, idx)",
        "(g.backoff_mask | g.latch_mask) & detail::zone_lines(idx)",
        "rtc.zone_pulse_s[kMistZone[idx]] < cap_s",
    ):
        assert term in rule, term
    member = engine[engine.index("inline bool irr_effective_vpd_member(") :]
    member = member[: member.index("\n}\n")]
    assert "(p.enabled_mask & irr_bit(idx)) != 0" in member
    assert "(p.vpd_member_mask & (1u << kMisterMaskBit[idx])) != 0" in member
    assert "auto crop_direct_wet_allowed" not in controls
    assert "direct_wet_window_open" not in controls

    watchdog = controls[
        controls.index("auto direct_wet_relay_watchdog") : controls.index("direct_wet_relay_watchdog();")
    ]
    # #1161 (F10): the D-IRP-19 watchdog runs first; the climate path then closes only its own VPD
    # pulse on a zone that may not mist (irr_climate_close() never closes an engine-held relay).
    assert "const uint16_t faulted = irr_mister_watchdog();" in watchdog
    for forced_off in (
        "if(!south_wet_allowed) irr_climate_close(id(south_wall_mister), verdify_irr::kL07);",
        "if(!west_wet_allowed) irr_climate_close(id(west_wall_mister), verdify_irr::kL09);",
        "if(!center_wet_allowed) irr_climate_close(id(center_mister), verdify_irr::kL04);",
    ):
        assert forced_off in watchdog
    assert "_fertilized" not in watchdog


def test_fert_master_valve_is_wired_and_interlocked_with_fert_relays():
    """#1160 (F5): L03 and every fertilizer relay open only with the irrigation engine's grant; the
    engine opens L03 with each feed, first, and closes it last; the fertilizer relays' on_turn_off
    still closes L03 with the last of them; L03's manual-off correction is gone."""
    hardware = Path("firmware/greenhouse/hardware.yaml").read_text()
    globals_yaml = Path("firmware/greenhouse/globals.yaml").read_text()
    entity_map = Path("ingestor/entity_map.py").read_text()
    engine = Path("firmware/lib/irrigation_program.h").read_text()
    glue = Path("firmware/lib/irrigation_engine_esphome.h").read_text()

    def block(relay_id):
        start = hardware.index(f"    id: {relay_id}\n")
        end = hardware.find("\n  - platform:", start)
        return hardware[start : end if end != -1 else len(hardware)]

    assert "id: fertilizer_master_valve" in hardware
    assert 'name: "Valve • Fert. Master"' in hardware
    assert "- id: irr_grant_mask" in globals_yaml
    assert "fert_controller_actuating" not in globals_yaml
    fert_master_block = block("fertilizer_master_valve")
    assert "pcf8574: pcf_out_2" in fert_master_block
    assert "number: 1" in fert_master_block
    assert "if(!(id(irr_grant_mask) & verdify_irr::irr_bit(verdify_irr::kL03))) {" in fert_master_block
    assert "Blocked ungranted fertilizer_master_valve ON" in fert_master_block
    assert "on_turn_off:" not in fert_master_block
    assert "manual-off corrected" not in hardware
    assert '"valve___fert__master": "fert_master_valve"' in entity_map

    for relay_id, line in (
        ("west_wall_mister_fertilized", "L10"),
        ("south_wall_mister_fertilized", "L08"),
        ("center_drips_fertilized", "L06"),
        ("wall_drips_fertilized", "L02"),
    ):
        relay_block = block(relay_id)
        guard, closes = relay_block.split("on_turn_on:", 1)[1].split("on_turn_off:", 1)
        assert f"if(!(id(irr_grant_mask) & verdify_irr::irr_bit(verdify_irr::k{line}))) {{" in guard
        assert f"Blocked ungranted {relay_id} ON" in guard
        assert "Blocked disabled" not in relay_block
        assert "turn_on();" not in relay_block  # the engine opens L03 itself, with the feed
        assert "id(fertilizer_master_valve).turn_off();" in closes

    # The engine holds L03 open only during a feed (with each feed pulse on L08 and L10), and the
    # device opens it before the feed relay and closes it after (irr_apply_plan, esp_apply).
    assert "if (r.open || r.pulse_open) m |= irr_bit(r.line) | irr_bit(kL03);" in engine
    apply = glue[glue.index("inline void esp_apply(") :]
    apply = apply[: apply.index("\n}\n")]
    assert apply.index("// L03 closes last") < apply.index("// L03 opens first")
    assert apply.index("grant = a.grant_before;") < apply.index("->turn_on();") < apply.index("grant = a.grant_after;")


def test_clean_water_relays_reject_direct_on_and_keep_controller_paths():
    """#1160 (F5): one engine grant replaces the per-origin tokens. A clean relay opens only with its
    bit; the climate path opens a VPD zone's mister (center, and since #1161 south and west, F6) only
    after irr_vpd_grant(); nothing in controls.yaml opens a drip, and the RUN CLEAN buttons and their
    queue are gone (VD-47, HA-01)."""
    hardware = Path("firmware/greenhouse/hardware.yaml").read_text()
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    globals_yaml = Path("firmware/greenhouse/globals.yaml").read_text()
    tunables_yaml = Path("firmware/greenhouse/tunables.yaml").read_text()

    assert "- id: irr_grant_mask" in globals_yaml
    for token in ("water_controller_actuating", "climate_wet_controller_actuating", "fert_controller_actuating"):
        assert token not in globals_yaml
        assert token not in hardware
        assert token not in controls

    for relay_id, line in (
        ("west_wall_mister", "L09"),
        ("south_wall_mister", "L07"),
        ("wall_drips", "L01"),
        ("center_drips", "L05"),
    ):
        relay_start = hardware.index(f"\n    id: {relay_id}\n")
        relay_end = hardware.find("\n  - platform: gpio", relay_start + 1)
        relay_block = hardware[relay_start : relay_end if relay_end != -1 else len(hardware)]
        assert f"if(!(id(irr_grant_mask) & verdify_irr::irr_bit(verdify_irr::k{line}))) {{" in relay_block
        assert f"id({relay_id}).turn_off();" in relay_block
        assert f"Blocked ungranted {relay_id} ON" in relay_block

    center_start = hardware.index("id: center_mister")
    center_end = hardware.index("id: center_drips_fertilized", center_start)
    center_block = hardware[center_start:center_end]
    assert "if(!(id(irr_grant_mask) & verdify_irr::irr_bit(verdify_irr::kL04))) {" in center_block
    assert "if(id(fertilizer_master_valve).state) {" in center_block
    assert "Blocked ungranted center_mister ON" in center_block

    climate_on = _climate_pulse_open(controls)
    grant = climate_on.index("if (irr_vpd_grant(zone_line, mister_cmd.pulse_ms)) {")
    refused = climate_on.index("} else {", grant)
    for relay in ("center_mister", "south_wall_mister", "west_wall_mister"):
        assert grant < climate_on.index(f"id({relay}).turn_on();") < refused
        assert controls.count(f"id({relay}).turn_on();") == 1  # only the granted climate pulse
    assert "auto turn_on_zone =" not in controls
    for relay in (
        "wall_drips",
        "center_drips",
        "wall_drips_fertilized",
        "center_drips_fertilized",
        "south_wall_mister_fertilized",
        "west_wall_mister_fertilized",
    ):
        assert f"id({relay}).turn_on();" not in controls

    assert "\nbutton:" not in tunables_yaml
    for gone in ("btn_wall_clean", "btn_center_clean", "irrig_queue"):
        assert gone not in tunables_yaml and gone not in globals_yaml


def test_visible_gpio_relays_are_internal_or_controller_guarded():
    """Every visible GPIO relay is a wet relay whose guard checks the irrigation engine's grant (F5)."""
    hardware = Path("firmware/greenhouse/hardware.yaml").read_text()

    for raw_block in hardware.split("\n  - platform: gpio")[1:]:
        block = "\n  - platform: gpio" + raw_block
        id_line = next((line.strip() for line in block.splitlines() if line.strip().startswith("id: ")), "")
        if "internal: true" in block:
            continue
        if "name: " not in block:
            continue
        assert "on_turn_on:" in block, f"{id_line} is visible but has no turn-on guard"
        assert "Blocked " in block, f"{id_line} is visible but does not block direct ON"
        assert ".turn_off();" in block, f"{id_line} guard does not force relay OFF"
        assert "id(irr_grant_mask)" in block.split("on_turn_on:", 1)[1], f"{id_line} guard skips the engine grant"


def test_retired_irrigation_schedule_globals_are_gone_with_their_readbacks():
    """#1160 (F1) made the legacy schedule globals inert; VD-47 (F13) deleted them with their cfg
    readbacks, entities and registry rows. The two run-now durations and the irrigation enables
    left the firmware too, and #1165's follow-up retired the rows the pre-engine L01 bridge kept
    (irrigation §6.5)."""
    firmware = "\n".join(
        Path(path).read_text()
        for path in (
            "firmware/greenhouse.yaml",
            "firmware/greenhouse/globals.yaml",
            "firmware/greenhouse/tunables.yaml",
            "firmware/greenhouse/sensors.yaml",
            "firmware/greenhouse/controls.yaml",
        )
    )

    retired = {
        "irrig_wall_start_hour": "cfg_irrig_wall_start_hour",
        "irrig_wall_start_minute": "cfg_irrig_wall_start_min",
        "irrig_wall_fert_duration_min": "cfg_irrig_wall_fert_duration_min",
        "irrig_wall_fert_every_n": "cfg_irrig_wall_fert_every_n",
        "irrig_wall_days_mask": "cfg_irrig_wall_days_mask",
        "irrig_wall_fert_days_mask": "cfg_irrig_wall_fert_days_mask",
        "irrig_wall_flush_min": "cfg_irrig_wall_flush_min",
        "irrig_wall_interval_days": "cfg_irrig_wall_interval_days",
        "irrig_center_start_hour": "cfg_irrig_center_start_hour",
        "irrig_center_start_minute": "cfg_irrig_center_start_min",
        "irrig_center_fert_duration_min": "cfg_irrig_center_fert_duration_min",
        "irrig_center_fert_every_n": "cfg_irrig_center_fert_every_n",
        "irrig_center_days_mask": "cfg_irrig_center_days_mask",
        "irrig_center_fert_days_mask": "cfg_irrig_center_fert_days_mask",
        "irrig_center_flush_min": "cfg_irrig_center_flush_min",
        "irrig_center_interval_days": "cfg_irrig_center_interval_days",
    }
    for global_id, cfg_id in retired.items():
        registry_name = global_id.removesuffix("ute") if global_id.endswith("_minute") else global_id
        assert registry_name not in REGISTRY
        assert f"id({global_id})" not in firmware and f"- id: {global_id}\n" not in firmware
        assert f"id: {cfg_id}\n" not in firmware
        assert f"id: num_{global_id.removesuffix('ute')}" not in firmware

    for global_id, entity_id, cfg_id in (
        ("irrig_wall_duration_min", "num_irrig_wall_duration", "cfg_irrig_wall_duration_min"),
        ("irrig_center_duration_min", "num_irrig_center_duration", "cfg_irrig_center_duration_min"),
    ):
        assert f"id({global_id})" not in firmware and f"id: {entity_id}\n" not in firmware
        assert f"id: {cfg_id}\n" not in firmware
        assert global_id not in REGISTRY
    for enable in ("irrig_enabled", "irrig_wall_enabled", "irrig_center_enabled", "irrig_south_enabled"):
        assert f"id({enable})" not in firmware and f"id: sw_{enable}\n" not in firmware
        assert f"sw_{enable}" not in REGISTRY


def test_center_mist_has_no_deliberate_dawn_or_midday_watering_surface():
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    tunables = Path("firmware/greenhouse/tunables.yaml").read_text()
    globals_yaml = Path("firmware/greenhouse/globals.yaml").read_text()

    assert "center_burst_decision(" not in controls
    assert "CENTER_PULSE" not in controls
    # Phase 3 (#1671; RULINGS B3, B4): every climate pulse, centre included, is mister_step()'s one cadence: the
    # compiled pulse (times the compiled factor above 1.2 x the band's VPD high edge) and gap; there is no dawn or
    # midday substitution and no per-zone pulse length. Native test: mister_request.
    law = Path("firmware/lib/climate_law.h").read_text()
    pulse = _inline_fn(law, "inline uint32_t mister_pulse_ms(")
    assert "const double base = double(MISTER_PULSE_S * MS_PER_S);" in pulse
    assert "zone_vpd > MISTER_LONG_PULSE_VPD_RATIO * vpd_high" in pulse
    step = _inline_fn(law, "inline MisterCommand mister_step(")
    assert step.count("s.timer_ms = MISTER_GAP_S * MS_PER_S;") == 3
    assert "c.pulse_ms = c.open_zone >= 0 ? mister_pulse_ms(in.zone_vpd[c.open_zone], in.vpd_high)" in step
    assert "if (irr_vpd_grant(zone_line, mister_cmd.pulse_ms)) {" in _climate_pulse_open(controls)
    for retired in ("ctl_state.center_burst", "PULSE_ON_MS", "PULSE_GAP_MS", "pulse_on_ms_for", "pulse_gap_ms_for"):
        assert retired not in controls, retired
    assert "10:30" not in controls
    for entity_id in (
        "num_dawn_rehydrate_window_min",
        "num_dawn_rehydrate_on_s",
        "num_dawn_rehydrate_gap_s",
        "num_midday_drench_window_min",
        "num_midday_drench_on_s",
        "num_midday_drench_gap_s",
        "num_dawn_boost_offset_min",
        "num_midday_boost_offset_min",
        "sw_dawn_rehydrate_enabled_switch",
        "sw_midday_drench_enabled_switch",
    ):
        assert f"id: {entity_id}" not in tunables
    for global_id in (
        "sw_dawn_rehydrate_enabled",
        "sw_midday_drench_enabled",
        "dawn_rehydrate_window_min",
        "midday_drench_window_min",
    ):
        # Package 4.3 (A3) deleted the inert globals; one that is still declared must stay off.
        block = re.search(rf"- id: {global_id}\n(?P<body>.*?)(?=\n  - id:|\Z)", globals_yaml, re.S)
        if block:
            assert "initial_value: 'false'" in block.group("body") or "initial_value: '0'" in block.group("body")


def test_irrigation_engine_holds_the_water_for_its_drip_runs():
    """#1160 (F1): the engine's 5 s loop runs one run at a time (firmware/lib/irrigation_program.h,
    covered by the native tests); the job machine, its queue and its weekly-feed owner are gone, and
    a drip run of the engine is what holds climate mist and fog (irr_drip_active())."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    package = Path("firmware/greenhouse/irrigation_engine.yaml").read_text()
    for gone in (
        "id(irrig_state)",
        "id(irrig_queue)",
        "WetZone::WALL_DRIP",
        "return;  // weekly owner excludes every explicit clean writer",
        "EXPLICIT CLEAN START",
    ):
        assert gone not in controls
    assert "const bool irrigation_water_conflict = irr_drip_active();" in controls
    assert "const bool irrigation_block = irrigation_water_conflict;" in controls
    # Phase 3: the hold is a term of mister_step()'s request (mist) and of the fog rails (fog).
    assert (
        "const bool mister_request = law_request.mist && !budget_block && !occupancy_blocks && !irrigation_block;"
        in controls
    )
    rails = controls[controls.index("const FogForceOffInputs fog_rails{") :]
    assert "              irrigation_water_conflict,\n" in rails[: rails.index("};")]
    assert "|| irrigation_block" not in controls  # phase 2's mister_blocked
    assert "- interval: 5s" in package
    assert "irr_esp_tick(b, clock_valid, epoch, utc_offset_min);" in package


def test_mister_budget_emergency_uses_house_average_vpd():
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    start = controls.index("// FW-9: VPD emergency override")
    end = controls.index("static bool occupancy_water_interlock_prev", start)
    block = controls[start:end]

    # Phase 3: the house VPD and the three zone probes through climate_law::vpd_emergency(); the level is compiled,
    # VPD_EMERGENCY_KPA (RULINGS B3: 2.5 kPa, the value safety_vpd_max_kpa held). #2184: of the zone probes the
    # second-highest counts, so one alone raises nothing. Native test: engine_inputs.
    assert (
        "const double emergency_zone_vpd[ZONE_COUNT] = {\n"
        "              NAN, id(vpd_south).state, id(vpd_west).state, id(vpd_east).state};"
    ) in block
    assert "const bool climate_vpd_emergency = climate_law::vpd_emergency(VPD, emergency_zone_vpd);" in block
    emergency = _inline_fn(Path("firmware/lib/climate_law.h").read_text(), "inline bool vpd_emergency(")
    assert "return std::isfinite(v) && v > VPD_EMERGENCY_KPA;" in emergency
    assert "if (z != ZONE_CENTER && above(zone_vpd[z])) ++zones;" in emergency
    assert "return above(house_vpd) || zones >= 2;" in emergency
    assert "const bool climate_water_budget_block =" in block
    assert "&& !climate_vpd_emergency;" in block
    assert "const bool budget_block = climate_water_budget_block;" in controls
    for retired in ("budget_vpd_max", "merge_budget_vpd"):
        assert retired not in controls, retired
    assert "safety_vpd_max_kpa" not in block  # the emergency reads the compiled level, not the setting


def test_leak_detected_locks_water_actuators():
    """Q-05 (#1161, F14): leak_detected locks nothing any more. The one site meter also counts the
    hose, sink and hydro, so the signal raises the leak alert and does nothing else: no fog, mister
    or drip force-off and no irrigation cancel reads it, survival fog included. (The name is the
    issue's pin; the test now asserts the reverse of what it used to.)"""
    greenhouse_yaml = Path("firmware/greenhouse.yaml").read_text()
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    logic = Path("firmware/lib/greenhouse_logic.h").read_text()

    assert "id: bs_leak_detected" in greenhouse_yaml  # the leak alert's input stays
    for gone in (
        "leak_block",
        "bs_leak_detected",
        "leak_water_interlock_prev",
        "Leak detected: forcing fog, misters, and irrigation off",
        '"leak_detected"',
    ):
        assert gone not in controls, gone
    relay_apply = controls[controls.index("/**************** 11") : controls.index("/**************** 12")]
    # Phase 3: the fog relay's force-off is the relay layer's fog hold, the same rails (no leak term).
    assert "law_relay_in.fog_hold = fog_hold;" in relay_apply
    assert "set_relay(R[4], ov_out.fog);" in relay_apply
    assert "leak" not in relay_apply
    assert "const bool fog_hold = fog_forced_off(mode, fog_rails);" in controls

    rails = logic[logic.index("struct FogForceOffInputs {") :]
    rails = rails[: rails.index("};")]
    assert "leak" not in rails
    for term in (
        "sensor_fault_relay_lock",
        "occupancy_block",
        "fert_master_on",
        "drip_relay_open",
        "irrigation_water_conflict",
        "climate_water_budget_block",
        "mister_volume_hard_block",
    ):
        assert f"bool {term};" in rails, term

    # Phase 3: VPD misting is section 12's mister_step() glue, from its request to the engine inputs.
    mister_start = controls.index("const bool budget_block = climate_water_budget_block;")
    mister_end = controls.index("// Water tracking (F6, #1161)", mister_start)
    mister_block = controls[mister_start:mister_end]
    assert "mister_in.request = mister_request;" in mister_block
    assert "leak" not in mister_block
    assert "bool mister_blocked =" not in controls

    fog_start = controls.index("char fog_block_reason")
    fog_end = controls.index("static char last_fog_block_reason", fog_start)
    fog_block = controls[fog_start:fog_end]
    assert "leak" not in fog_block

    # The irrigation engine has no leak cancel and reads no leak (#1160); neither does the mist path.
    assert 'cancel_all("leak")' not in controls
    for path in (
        "firmware/greenhouse/irrigation_engine.yaml",
        "firmware/lib/irrigation_engine_esphome.h",
        "firmware/lib/irrigation_program.h",
    ):
        source = Path(path).read_text()
        assert "bs_leak_detected" not in source and "leak_block" not in source


def test_irrigation_disable_cannot_suppress_climate_center_mist():
    """#1160: no legacy irrigation enable reaches the climate path. Center VPD mist asks the engine for
    the mist manifold; only the program's own L04 enable and VPD membership refuse it (the ROM default
    keeps L04 a VPD member), and the climate path never closes a relay the engine's run holds."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    engine = Path("firmware/lib/irrigation_program.h").read_text()
    glue = Path("firmware/lib/irrigation_engine_esphome.h").read_text()

    assert "id(irrig_enabled)" not in controls
    climate_on = _climate_pulse_open(controls)
    # #1161 (F6): every VPD zone asks the engine for the manifold before its relay turns on (phase 3: the open
    # command of mister_step(), asked of irr_vpd_grant()).
    grant = climate_on.index("if (irr_vpd_grant(zone_line, mister_cmd.pulse_ms)) {")
    for relay in ("south_wall_mister", "west_wall_mister", "center_mister"):
        assert grant < climate_on.index(f"id({relay}).turn_on();")
    # The climate path closes only its own pulse: every close goes through irr_climate_close().
    closer = controls[controls.index("auto close_climate_misters = [&]() {") :]
    closer = closer[: closer.index("};")]
    assert closer.count("irr_climate_close(id(") == 5 and ".turn_off()" not in closer
    assert "} else if (!line_enabled(e, idx)) {\n    res.reason = IrrReason::kDis;" in engine
    assert "p.vpd_member_mask = uint8_t(1u << kMisterMaskBit[kL04]);" in engine
    close = glue[glue.index("inline void irr_climate_close(") :]
    close = close[: close.index("\n}\n")]
    assert close.index("irr_engine_holds(idx)) return;") < close.index("sw->turn_off();")


def test_engine_relay_boundaries_require_a_durable_claim():
    """#1160 (§4.7 exactly once): the engine claims each occurrence and journals each fertilizer stage
    in NVS (saved, then synced) before the relay opens; the device applies the engine's relays only
    after that call returns. A committed program push is saved and synced before it runs."""
    engine = Path("firmware/lib/irrigation_program.h").read_text()
    glue = Path("firmware/lib/irrigation_engine_esphome.h").read_text()

    commit_claims = engine[engine.index("inline bool irr_commit_claims(") :]
    commit_claims = commit_claims[: commit_claims.index("\n}\n")]
    assert commit_claims.index("!save(") < commit_claims.index("!sync()") < commit_claims.index("claims = candidate;")
    start_run = engine[engine.index("inline bool start_run(") :]
    start_run = start_run[: start_run.index("\n}\n")]
    assert start_run.index("commit_fert(e, r.stage, r, true)") < start_run.index("advance_run(e, now_ms, 0);")
    assert start_run.index("commit_claim(e, r.slot_id, r.occ_day)") < start_run.index("advance_run(e, now_ms, 0);")

    tick = glue[glue.index("inline void irr_esp_tick(") :]
    tick = tick[: tick.index("\n}\n")]
    assert tick.index("verdify_irr::irr_tick(g.eng, in, g.out);") < tick.index("esp_apply(g, 0);")
    commit = glue[glue.index("inline void irr_esp_program_commit()") :]
    commit = commit[: commit.index("\n}\n")]
    assert (
        commit.index("g.program_pref.save(&g.staging.record)")
        < commit.index("esphome::global_preferences->sync()")
        < commit.index("irr_stage_program(")
    )


def test_occupancy_inhibit_is_final_fog_force_off():
    """F7/F9 (#1161): confirmed occupancy is one rule for every kind of mist and fog. It is a term of
    the fog force-off in every mode (survival fog too), holds VPD mist in mister_blocked, and reaches
    scheduled, run-now and fertilizer mist as the engine's `occupied` input; drips never read it."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    logic = Path("firmware/lib/greenhouse_logic.h").read_text()

    occupancy_gate = "const bool occupancy_moisture_block = id(occupancy_inhibit_enabled) && id(greenhouse_occupied);"
    assert occupancy_gate in controls

    final_gate_start = controls.index(occupancy_gate)
    final_gate_end = controls.index("/**************** 10", final_gate_start)
    final_gate = controls[final_gate_start:final_gate_end]
    assert "              occupancy_moisture_block,\n" in final_gate
    assert "Occupancy confirmed: holding fog and every mist (drips run)" in final_gate
    # Phase 3: the rails are the relay layer's fog hold. It is final over a HUMID press because relay_pass() applies
    # it after the override layer (phase 2: the gate stood after manual_fog_force in the loop). Native test:
    # glue_override_rails.
    assert "const bool fog_hold = fog_forced_off(mode, fog_rails);" in final_gate
    assert "law_relay_in.fog_hold = fog_hold;" in final_gate
    relay_pass = _relay_pass()
    assert relay_pass.index("p.force = apply_manual_overrides(p.out, ov, mode);") < relay_pass.index(
        "if (in.fog_hold && !press_fogs) p.out.fog = false;"
    )
    assert "if (fog_forced_off(mode, fog_rails)) {\n              willFog = false;" not in controls
    # AD1 (f): it holds the law's fog, the misters and the run-once, not a fogger press (the owner's default; the
    # line to restore is named in manual_fog_hold_reason()'s comment).
    press_holds = _inline_fn(logic, "inline const char* manual_fog_hold_reason(")
    assert "occupancy" not in press_holds
    # VPD mist: the request and the zone gate both read it.
    assert (
        "const bool mister_request = law_request.mist && !budget_block && !occupancy_blocks && !irrigation_block;"
        in controls
    )
    assert "climate_law::zone_gate_safety_ok(\n              occupancy_moisture_block," in controls

    rule = logic[logic.index("inline const char* fog_force_off_reason(") :]
    rule = rule[: rule.index("\n}\n")]
    assert rule.index('if (in.occupancy_block) return "occupancy";') < rule.index("if (mode != SAFETY_COOL)")

    relay_apply = controls[controls.index("/**************** 11") : controls.index("/**************** 12")]
    assert "law_relay_in.fog_hold = fog_hold;" in relay_apply
    assert "const bool occupancy_blocks = occupancy_moisture_block;" in controls
    assert "irr_in.occupied = occupancy_moisture_block;" in controls

    fog_start = controls.index("char fog_block_reason")
    fog_end = controls.index("static char last_fog_block_reason", fog_start)
    fog_block = controls[fog_start:fog_end]
    assert fog_block.index("fog_force_off_reason(mode, fog_rails)") < fog_block.index("id(fog_rly)->state")


def test_manual_fog_cannot_bypass_final_fog_safety_rails():
    """AD1 (b), (e), (f): a fogger press reads no climate setting and no humidity. Only the holds that protect
    equipment and the water stand above it (manual_fog_hold_reason(): SAF-5, an open drip or an engine drip run,
    SAF-4); occupancy, the soft budget and SENSOR_FAULT's lock do not. A fog run-once of the irrigation engine is
    apart from the latch, under every fog hold of the law. Native tests: glue_override_rails, glue_fog_demand_and_sync."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    logic = Path("firmware/lib/greenhouse_logic.h").read_text()

    manual_start = controls.index("const bool manual_fans_latched =")
    manual_end = controls.index("/**************** 11a", manual_start)
    manual_block = controls[manual_start:manual_end]

    assert "const char* manual_fog_hold = manual_fog_hold_reason(fog_rails);" in manual_block
    holds = _inline_fn(logic, "inline const char* manual_fog_hold_reason(")
    assert re.findall(r'return "(\w*)";', holds) == ["fert_master", "irrigation", "irrigation", "water_ceiling", ""]
    for absent in ("occupancy", "resource_budget", "climate_water_budget_block", "sensor_fault"):
        assert absent not in holds, absent
    for retired in ("humid_press_block", "manual_fog_safety_block", "manual_fog_requested"):
        assert retired not in controls, retired
    assert "humid_press_block" not in Path("firmware/lib/climate_law_glue.h").read_text()

    # The override layer runs inside climate_law::relay_pass() (lib/climate_law_glue.h); the run-once goes in apart
    # from the latch, and the law's fog hold is applied after the press, except over a press its own holds allow.
    overrides = controls[manual_end : controls.index("/**************** 10", manual_end)]
    assert "const ManualOverrides manual_ov = {" in overrides
    assert "manual_fog_latched,                  // fog" in overrides
    assert "manual_fog_hold[0] != '\\0',          // fog_held" in overrides
    assert "manual_ov, irr_fog_run(), mode);" in overrides
    assert "const ManualForce manual_force = pass_out.force;" in overrides
    relay_pass = _relay_pass()
    assert "const bool press_fogs = p.force.fog && !ov.fog_held;" in relay_pass
    assert relay_pass.index("p.force = apply_manual_overrides(p.out, ov, mode);") < relay_pass.index(
        "if (in.fog_hold && !press_fogs) p.out.fog = false;"
    )
    press = _inline_fn(logic, "inline ManualForce apply_manual_overrides(")
    assert "if (!ov.fog_held) out.fog = true;" in press

    fog_start = controls.index("char fog_block_reason")
    fog_end = controls.index("static char last_fog_block_reason", fog_start)
    fog_block = controls[fog_start:fog_end]
    ladder = "manual_force.fog ? manual_fog_hold : fog_force_off_reason(mode, fog_rails);"
    assert ladder in fog_block
    assert fog_block.index(ladder) < fog_block.index("id(fog_rly)->state")


def test_manual_fan_cannot_open_vent_during_safety_heat():
    controls = Path("firmware/greenhouse/controls.yaml").read_text()

    manual_start = controls.index("const bool manual_fans_latched =")
    manual_end = controls.index("/**************** 11a", manual_start)
    # Phase 3: the override layer is a no-op at the protection limits, and RULINGS T1 also clears the FANS and
    # fogger latches there (climate_law::clear_latches_at_protection(), before the latch booleans). At 40 F
    # no fan runs at all (decision 12, RULINGS AB1: the furnace has its own blower), so phase 2's SAFETY_HEAT
    # fan-with-the-vent-shut carve-out is gone with the mode machine. Native tests: protection_clears_overrides,
    # glue_override_rails.
    clear = controls.index(
        "if (climate_law::clear_latches_at_protection(law, id(manual_fans_until_ms), id(manual_fog_until_ms))) {"
    )
    assert clear < controls.index("const bool manual_fans_latched =")
    assert "Mode mode = boot_wait ? IDLE" in controls[:clear]
    assert ": law.hot ? SAFETY_COOL\n              : law.cold ? SAFETY_HEAT" in controls[:clear]
    press = _inline_fn(
        Path("firmware/lib/greenhouse_logic.h").read_text(), "inline ManualForce apply_manual_overrides("
    )
    assert press.index("if (mode == SAFETY_COOL || mode == SAFETY_HEAT) {\n        return f;") < press.index(
        "out.fan1 = true;"
    )
    interlock_block = controls[manual_end : controls.index("/**************** 10", manual_end)]
    assert "id(manual_fans_vent_closed),         // vent_closed" in interlock_block
    assert "manual_ov, irr_fog_run(), mode);" in interlock_block
    assert "const ManualForce manual_force = pass_out.force;" in interlock_block
    # A fan only with the vent open, the vent held open while a fan runs (RULINGS G1): the relay layer.
    step = _inline_fn(Path("firmware/lib/climate_law.h").read_text(), "inline RelayStarts relay_step(")
    assert "st.fan1 = detail::relay_set(r.fan1, want_f1 && vent_was_open, false, false, fan_on, fan_off);" in step
    assert "want_vent || want_f1 || want_f2 || r.fan1.on || r.fan2.on" in step
    assert "st.fan1 = detail::relay_set(r.fan1, want_f1 && r.vent.on, true, true, fan_on, fan_off);" in step
    for retired in ("arbitrate_relay_conflicts(", "fan_requires_vent", "apply_manual_overrides(ov_out", "vent_bypass"):
        assert retired not in controls, retired


def test_manual_climate_buttons_are_flag_only_controller_path():
    """VD-47 (F12): the Home Assistant burst buttons are gone; manual_override sets only the manual
    latches and the fan latch's vent flag and drives no relay (the control loop stays the only relay actuator path)."""
    greenhouse = Path("firmware/greenhouse.yaml").read_text()
    engine = Path("firmware/greenhouse/irrigation_engine.yaml").read_text()

    assert "DASHBOARD BUTTONS" not in greenhouse and "\nbutton:" not in greenhouse
    override_start = engine.index("- service: manual_override")
    override_end = engine.index("\ntext_sensor:", override_start)
    override = engine[override_start:override_end]

    # AB12/AD1: fans and vent_bypass set the one fan latch with its vent flag; humidify the fogger latch.
    assert "id(manual_fans_until_ms) = manual_override_deadline_ms(now_ms, minutes);" in override
    assert 'id(manual_fans_vent_closed) = kind == "vent_bypass";' in override
    assert "id(manual_fog_until_ms) = manual_override_deadline_ms(now_ms, minutes);" in override
    assert set(re.findall(r"id\((\w+)\)\s*=(?!=)", override)) == {
        "manual_fans_until_ms",
        "manual_fans_vent_closed",
        "manual_fog_until_ms",
        # #1335: the per-circuit manual light holds (deadline and held state), never a relay.
        "gl_main_hold_until_ms",
        "gl_main_hold_on",
        "gl_grow_hold_until_ms",
        "gl_grow_hold_on",
    }
    dashboard = override

    for forbidden in (
        "switch.turn_off: fan1_rly",
        "switch.turn_off: fan2_rly",
        "switch.turn_off: fog_rly",
        "switch.turn_off: vent_rly",
        "id(fan1_rly).turn_on()",
        "id(fan2_rly).turn_on()",
        "id(fog_rly).turn_on()",
        "id(vent_rly).turn_off()",
        "id(fan1_rly).turn_off()",
        "id(fan2_rly).turn_off()",
        "id(fog_rly).turn_off()",
    ):
        assert forbidden not in dashboard


def test_fog_respects_conflict_and_budget_before_reporting_served():
    """F9 (#1161): outside SAFETY_COOL an engine drip, the soft budget and SAF-4 hold fog before the
    ladder can report `served`; in SAFETY_COOL survival fog runs past all three (its water still
    counts), while a drip relay that reads ON still holds it. F6: the flow meter counts every mister
    relay and fog, whatever opened it, outside the mister_blocked branch."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    logic = Path("firmware/lib/greenhouse_logic.h").read_text()

    rule = logic[logic.index("inline const char* fog_force_off_reason(") :]
    rule = rule[: rule.index("\n}\n")]
    survival = rule[rule.index("if (mode != SAFETY_COOL) {") :]
    survival = survival[: survival.index("    }\n")]
    for term, word in (
        ("irrigation_water_conflict", "irrigation"),
        ("climate_water_budget_block", "resource_budget"),
        ("mister_volume_hard_block", "water_ceiling"),
    ):
        assert f'if (in.{term}) return "{word}";' in survival
    assert 'if (in.drip_relay_open) return "irrigation";' in rule
    assert "drip_relay_open" not in survival

    final_gate_start = controls.index("const FogForceOffInputs fog_rails{")
    final_gate_end = controls.index("/**************** 10", final_gate_start)
    final_gate = controls[final_gate_start:final_gate_end]
    for term in (
        "drip_relay_open",
        "irrigation_water_conflict",
        "climate_water_budget_block",
        "mister_volume_hard_block",
        "fert_master_on",
    ):
        assert f"              {term},\n" in final_gate, term
    # Phase 3: the rule is the relay layer's fog hold, in force before the fogger can run or report served.
    assert "const bool fog_hold = fog_forced_off(mode, fog_rails);" in final_gate

    relay_apply = controls[controls.index("/**************** 11") : controls.index("/**************** 12")]
    assert "law_relay_in.fog_hold = fog_hold;" in relay_apply
    step = _inline_fn(Path("firmware/lib/climate_law.h").read_text(), "inline RelayStarts relay_step(")
    assert "st.fog = detail::relay_set(r.fog, e.fog && !in.fog_hold, false, in.fog_hold, fog_on, fog_off);" in step
    assert "if (in.fog_hold && !press_fogs) p.out.fog = false;" in _relay_pass()

    fog_start = controls.index("char fog_block_reason")
    fog_end = controls.index("static char last_fog_block_reason", fog_start)
    fog_block = controls[fog_start:fog_end]
    # AD1 (f): the soft budget does not hold a press; while one is latched the ladder names the press's own hold.
    assert "manual_force.fog ? manual_fog_hold : fog_force_off_reason(mode, fog_rails);" in fog_block
    assert 'snprintf(fog_block_reason, sizeof(fog_block_reason), "%s", fog_forced_reason);' in fog_block
    assert fog_block.index("fog_force_off_reason(mode, fog_rails)") < fog_block.index("id(fog_rly)->state")

    water_tracking_start = controls.index("            // Water tracking (F6, #1161)")
    water_tracking_end = controls.index("}", controls.index("irr_add_water(gpm, dt_ms);", water_tracking_start)) + 1
    water_tracking = controls[water_tracking_start:water_tracking_end]
    assert (
        "const bool mister_flow_active = id(center_mister).state\n"
        "                  || id(south_wall_mister).state || id(south_wall_mister_fertilized).state\n"
        "                  || id(west_wall_mister).state || id(west_wall_mister_fertilized).state;"
    ) in water_tracking
    assert "const bool fog_flow_active = id(fog_rly)->state;" in water_tracking
    assert "if(mister_flow_active || fog_flow_active)" in water_tracking
    # Outside the VPD pulse branches (phase 3: mister_step()'s close and open commands and the
    # moisture_block_reason ladder), so blocked or idle VPD misting never stops the count.
    pulse_open = controls.index("if (mister_cmd.open_zone >= 0) {")
    ladder_end = controls.index('"pulse_gap");\n            }\n', pulse_open)
    assert controls.index("const bool mister_flow_active", pulse_open) > ladder_end
    assert "if(!mister_blocked){" not in controls
    assert "climate_mister_flow_active" not in controls


def test_sensor_fault_is_final_relay_lock_above_manual_overrides():
    """Phase 2 (decision 7, RULINGS B1): SENSOR_FAULT is no longer an all-off lock. Its request is the
    outdoor rule (no_indoor_relays()), the manual overrides stay effective, the fogger stays locked
    unless an operator latched HUMID, and relays the table drops are cut on the entry tick only. Phase 3:
    the table is a request to climate_law::relay_pass(), the relay layer's cut_unwanted is the entry-tick cut.
    Native tests: glue_override_rails, the no-indoor entry cut in test_climate_law.cpp."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()

    # G7, AD1: the law's rails start with SENSOR_FAULT's fog lock; a fogger press is never held by it (its holds are
    # manual_fog_hold_reason()'s), an engine run-once is (relay_pass() applies the law's hold to it).
    assert "const FogForceOffInputs fog_rails{\n              mode == SENSOR_FAULT," in controls
    assert "sensor_fault" not in _inline_fn(
        Path("firmware/lib/greenhouse_logic.h").read_text(), "inline const char* manual_fog_hold_reason("
    )
    assert "sensor_fault_fog_lock" not in controls
    # X8: the table is a request (a fan count; relay_step() picks the lead).
    assert "law_request = climate_law::no_indoor_request(no_indoor);" in controls
    # T6 S4: the corridor's low edge, else (non-finite) the checked band's low edge.
    assert (
        "const float no_indoor_low = std::isfinite(corridor.temp_low) ? corridor.temp_low : float(law_band.low);"
        in controls
    )
    assert "outdoorT, outdoor_age, no_indoor_low, no_indoor_entry ? NoIndoorBranch::kOff : no_indoor_last" in controls
    # Phase 3: the decision-7 table goes through the same relay layer, then the override layer, as a request.
    assert controls.index("law_request = climate_law::no_indoor_request(") < controls.index(
        "const climate_law::RelayPass pass_out = climate_law::relay_pass("
    )
    assert "law_relays, law_request, law_relay_in," in controls
    assert "const ManualForce manual_force = pass_out.force;" in controls
    # The overrides stay effective in SENSOR_FAULT (B1): only the protection limits make them a no-op.
    press = _inline_fn(
        Path("firmware/lib/greenhouse_logic.h").read_text(), "inline ManualForce apply_manual_overrides("
    )
    assert "if (mode == SAFETY_COOL || mode == SAFETY_HEAT) {" in press and "mode == SENSOR_FAULT" not in press
    # The relay layer has no SENSOR_FAULT rule of its own; the entry tick cuts what the table drops (cut_unwanted).
    step = _inline_fn(Path("firmware/lib/climate_law.h").read_text(), "inline RelayStarts relay_step(")
    assert "sensor_fault" not in step.lower()
    assert "if (in.cut_unwanted) {" in step
    for relay, want in (("heat1", "!e.heat1"), ("heat2", "!e.heat2"), ("fan1", "!want_f1"), ("fan2", "!want_f2")):
        assert f"if ({want}) detail::relay_set(r.{relay}, false, false, true," in step
    assert "if (!want_vent && !want_f1 && !want_f2) detail::relay_set(r.vent, false, false, true," in step
    # The furnace never with the air (G1), also over a press (T7 item 5).
    assert "st.heat2 = detail::relay_set(r.heat2, e.heat2 && !air_on, false, false, heat_on, heat_off);" in step
    relay_pass = _relay_pass()
    assert "if (p.out.heat2 && air) p.out.heat2 = false;" in relay_pass
    # RULINGS AG3: the electric heater does not start into, and is cut at once by, an open vent or a running fan,
    # except the law's own drying and the 40 F protection; a held start is undone (no switch time, counter or
    # physical edge). Native test: glue_heater_air_interlock.
    assert "const bool air = p.out.vent || p.out.fan1 || p.out.fan2;" in relay_pass
    heat1_cut = (
        "if (p.out.heat1 && (air || (!physical.heat1 && air_phys)) && !request.drying && !request.cold && !r.drying_air)\n"
        "        p.out.heat1 = false;"
    )
    # AG3-1: a start also waits for the physical air (the drivers switch heat1 before the vent).
    assert "const bool air_phys = physical.vent || physical.fan1 || physical.fan2;" in relay_pass
    # AG3a: the drying run's own air tail keeps heat1 (set while drying asks for the air, cleared when the air is
    # off, a press, or another request takes the air). Native test: glue_drying_tail.
    assert "if (request.drying && air) r.drying_air = true;" in relay_pass
    assert relay_pass.index("p.force = apply_manual_overrides(p.out, ov, mode);") < relay_pass.index(heat1_cut)
    for relay in ("heat1", "heat2"):
        undo = f"detail::undo_held_start(r.{relay}, {relay}_before, physical.{relay}, p.out.{relay}, in.dt_ms);"
        assert relay_pass.index(heat1_cut) < relay_pass.index(undo)
    # RULINGS AE10: a manual fan run (FANS or VENT-BYPASS) stops the electric heater as well as the furnace, after
    # the override layer (a no-op at 40 F, where T1 has cleared the latch and the protection heats). The law's own
    # requests keep the rule in step(): heat1 only when not cooling, the vent only to cool or dry. Native test:
    # glue_override_rails.
    forced = relay_pass.index("p.force = apply_manual_overrides(p.out, ov, mode);")
    assert forced < relay_pass.index("if (p.force.fans) p.out.heat1 = p.out.heat2 = false;")
    law_step = _inline_fn(Path("firmware/lib/climate_law.h").read_text(), "inline Output step(")
    assert "q.heat1 = (s.h1 && !q.cooling) || cold;" in law_step
    assert "q.vent = q.cooling || q.drying;" in law_step

    relay_apply = controls[controls.index("/**************** 11") : controls.index("/**************** 12")]
    assert "law_relay_in.cut_unwanted = no_indoor_entry;" in relay_apply
    # The drivers switch to the pass's result; the timing is the relay layer's.
    for n, relay in ((0, "heat1"), (1, "heat2"), (5, "vent"), (2, "fan1"), (3, "fan2"), (4, "fog")):
        assert f"set_relay(R[{n}], ov_out.{relay});" in relay_apply
    for retired in ("arbitrate_relay_conflicts(", "force_heat_off", "force_heat2_off", "set_relay(R[0], willHeat1"):
        assert retired not in controls, retired


def test_law_humidity_rules_hold_on_the_case_sensor():
    """RULINGS AG1 (plan 4.2): the law's humidity rules (fog, misters, drying) run on the wall probes only; on the
    case sensor (a wall-probe fault) they hold, 100 F included, while the HUMID press keeps the case dew point. Native
    test: law_case_sensor_holds_humidity_rules (through select_indoor_reading())."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    glue = Path("firmware/lib/climate_law_glue.h").read_text()
    assert "law_in.humidity_valid = climate_law::law_humidity_valid(law_temp_valid, indoor);" in controls
    valid = _inline_fn(glue, "inline bool law_humidity_valid(")
    assert "return law_temp_valid && indoor.humidity_valid && !indoor_reading_degraded(indoor);" in valid
    assert "law_in.humidity_valid = law_temp_valid && indoor.humidity_valid;" not in controls
    # The press and the centre bursts keep indoor.humidity_valid; nothing else reads the law's validity (the gap log
    # records it, `law_in.humidity_valid ?`).
    assert len(re.findall(r"law_in\.humidity_valid(?! \?)", controls)) == 1
    # The log says so on the case sensor (review AG1-1).
    assert '"Wall averages missing: case probe alone (less %.1f°F); humidity control held (AG1)"' in controls


def test_the_holds_of_the_laws_fog_are_named_in_the_telemetry():
    """RULINGS AG2 (review finding AG2-telemetry): a dew-margin hold of the law's fog is named `dew_margin` in
    fog_block_reason, as phase 2 did, and the drying hold `vent_interlock` (#2185), there and in
    moisture_block_reason; the vent-assist status and its reason selector read the gated request. Native tests:
    law_fog_wet_rails, drying_holds_the_laws_wetting."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    glue = Path("firmware/lib/climate_law_glue.h").read_text()
    fog_start = controls.index("char fog_block_reason")
    fog_block = controls[fog_start : controls.index("static char last_fog_block_reason", fog_start)]
    assert "climate_law::law_fog_wait_word(law.fog, law_request.fog, drying_wet_hold));" in fog_block
    assert fog_block.index('"served"') < fog_block.index("law_fog_wait_word")
    word = _inline_fn(glue, "inline const char* law_fog_wait_word(")
    words = (
        '(request_fog) return "relay_min_off";',
        '(law_fog && drying_hold) return "vent_interlock";',
        '(law_fog) return "dew_margin";',
    )
    assert sorted(words, key=word.index) == list(words)
    # The misters' ladder has the same order: the rails, the drying hold, the zone gate with its dew margin.
    ladder = controls[controls.index("} else if (!law.mist) {") : controls.index("// Water tracking (F6, #1161)")]
    rungs = (
        "(irrigation_block)",
        "(drying_wet_hold) {\n              snprintf(moisture_block_reason, "
        'sizeof(moisture_block_reason), "vent_interlock");',
        "(!any_mister_wet_allowed)",
    )
    assert sorted(rungs, key=ladder.index) == list(rungs)
    assert "climate_law::vent_assist_status(legacy, id(vent_rly)->state, law_request, wet_on);" in controls
    assert "law_request.fog && !law_request.mist ? fog_block_reason : moisture_block_reason);" in controls
    for retired in ("vent_assist_status(legacy, id(vent_rly)->state, law, wet_on)", "law.fog && !law.mist ?"):
        assert retired not in controls, retired


def test_the_drying_meter_and_the_label_count_the_whole_run():
    """#2189: the meter, its publish condition and the published label (the daily record's drying_h) read the relay
    layer's drying air, not the law's request, so the vent's minimum on time after the request counts in all three.
    Native test: drying_meter_counts_the_tail."""
    controls = Path("firmware/greenhouse/controls.yaml").read_text()
    for line in (
        "legacy_in.drying = law_relays.drying_air;",
        "climate_law::drying_meter_step(drying_meter, law_state, law_relays.drying_air, id(vent_rly)->state,",
        "const bool meter_running_now = law_relays.drying_air && id(vent_rly)->state;",
    ):
        assert line in controls, line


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


def test_writable_entity_states_refresh_generation_fenced_cfg_snapshot_path():
    ingestor_src = Path("ingestor/ingestor.py").read_text()

    assert "def _mirror_irrigation_number_readback" in ingestor_src
    assert "param not in _RECONCILABLE_CFG_PARAMS" in ingestor_src
    assert "state.cfg_readback[param] = val" in ingestor_src
    assert "shared.note_cfg_readback_observed(param, val, generation)" in ingestor_src
    assert ingestor_src.count("_mirror_irrigation_number_readback(param, val)") >= 2
    assert "_mirror_irrigation_number_readback(param, 1.0 if val else 0.0)" in ingestor_src


def test_ingestor_has_no_mqtt_feedback_path():
    """VD-48 (HA-11): the ingestor no longer subscribes to the HAOS broker."""
    import entity_map

    ingestor_src = Path("ingestor/ingestor.py").read_text()

    assert "MQTT_FEEDBACK_MAP" not in ingestor_src
    assert "_record_mqtt_feedback" not in ingestor_src
    assert not hasattr(entity_map, "MQTT_FEEDBACK_MAP")
    assert not hasattr(entity_map, "MQTT_FEEDBACK_CANDIDATES")
    assert not hasattr(ingestor, "_record_mqtt_feedback")
    assert "def _record_climate_sensor" in ingestor_src
    assert "ESPHome feedback rejected invalid value" in ingestor_src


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


def test_schema_contract_marks_legacy_irrigation_as_retired():
    operations = Path("verdify_schemas/operations.py").read_text()
    relationships = Path("verdify_schemas/RELATIONSHIPS.md").read_text()
    migration = Path("db/migrations/134-irrigation-fertigation-canonical.sql").read_text()
    schema = Path("db/schema.sql").read_text()

    assert "Retired compatibility row." in operations
    assert "v_irrigation_schedule_current" in operations
    assert "v_irrigation_fertigation_runs" in operations
    assert "IrrigationLog / IrrigationSchedule: water events + recurring rules" not in operations
    assert "retired compatibility; canonical schedule is" in relationships
    assert "v_irrigation_fertigation_runs" in relationships
    assert "| `v_water_budget` | `irrigation_log`, `equipment_state`" not in relationships
    assert "Retired compatibility table. Canonical irrigation/fertigation events" in schema
    assert "Retired compatibility table. Canonical current schedule is v_irrigation_schedule_current" in schema
    assert "Retired compatibility view reconstructed from v_irrigation_fertigation_runs" in schema
    assert "Retired compatibility view reconstructed from v_irrigation_fertigation_runs" in migration
    assert "DROP VIEW IF EXISTS v_irrigation_log" in migration
    assert "FROM v_irrigation_fertigation_runs" in migration
    assert "CREATE OR REPLACE VIEW v_data_trust_ledger AS" in migration
    assert "fertigation starts in equipment_state without canonical run rows" in migration
    assert (
        "FROM v_irrigation_fertigation_runs"
        in migration[migration.index("CREATE OR REPLACE VIEW v_data_trust_ledger AS") :]
    )
    assert "CREATE OR REPLACE FUNCTION prevent_retired_irrigation_compat_write()" in migration
    assert "verdify.allow_retired_irrigation_compat_write" in migration
    assert "CREATE TRIGGER block_retired_irrigation_schedule_write" in migration
    assert "CREATE TRIGGER block_retired_irrigation_log_write" in migration
    assert "retired irrigation compatibility table % is read-only" in migration
    assert "CREATE FUNCTION public.prevent_retired_irrigation_compat_write() RETURNS trigger" in schema
    assert "CREATE TRIGGER block_retired_irrigation_schedule_write" in schema
    assert "CREATE TRIGGER block_retired_irrigation_log_write" in schema
    irrigation_log_view = schema[
        schema.index("CREATE VIEW public.v_irrigation_log AS") : schema.index(
            "ALTER VIEW public.v_irrigation_log OWNER TO",
            schema.index("CREATE VIEW public.v_irrigation_log AS"),
        )
    ]
    assert "FROM public.v_irrigation_fertigation_runs" in irrigation_log_view
    assert "FROM public.irrigation_log" not in irrigation_log_view
    assert "runtime_drip_wall_fert_h double precision" in schema
    assert "runtime_fert_master_h double precision" in schema
    assert "runtime_irrigation_clean_h double precision" in schema
    assert "fertigation_water_gal double precision" in schema
    assert "COMMENT ON COLUMN public.daily_summary.fertigation_water_gal" in schema
    assert "CREATE VIEW public.v_irrigation_schedule_current AS" in schema
    assert "CREATE VIEW public.v_irrigation_fertigation_runs AS" in schema
    assert "CREATE VIEW public.v_irrigation_program_daily AS" in schema
    assert "CREATE VIEW public.v_irrigation_accountability AS" in schema
    assert "CREATE VIEW public.v_irrigation_sensor_feedback_status AS" in schema
    assert "south_1_moisture_last_positive_ts" in schema
    assert "soil_ec_south_1_last_positive_ts" in schema
    assert "south_2_reference_last_positive_ts" in schema
    assert "CREATE VIEW public.v_water_budget AS" in schema
    assert "Meter-conserving daily water decomposition" in schema
    assert "Relay runtime remains runtime; it is never converted to delivered gallons" in schema
    assert "After repair, run make irrigation-feedback-discover and make irrigation-feedback-check" in migration
    assert "sensor_registry targets are ready" in migration
    assert "Actual irrigation events. Linked to schedule" not in schema
    assert "Programmed irrigation schedules per zone" not in schema
    assert "Daily water decomposition: mister vs drip vs unaccounted." not in schema


def test_daily_summary_runtime_includes_fertigation_relays():

    src = _tasks_src()
    runtime_block = src[
        src.index("_RT_EQUIP = (") : src.index("rt_rows = await conn.fetch", src.index("_RT_EQUIP = ("))
    ]
    for relay in (
        "drip_wall_fert",
        "drip_center_fert",
        "mister_south_fert",
        "mister_west_fert",
        "fert_master_valve",
    ):
        assert relay in runtime_block

    summary_update = src[
        src.index("runtime_drip_wall_fert_h") : src.index("WHERE date = $1", src.index("runtime_drip_wall_fert_h"))
    ]
    for column in (
        "runtime_irrigation_clean_h",
        "runtime_irrigation_fert_h",
        "runtime_irrigation_total_h",
        "irrigation_water_gal",
        "fertigation_water_gal",
    ):
        assert column in summary_update

    assert "FROM v_equipment_runtime_daily" in src
    assert "is_deploy_gate_eligible" in src
    assert "rt_eligible" in src


def test_alert_monitor_tracks_irrigation_feedback_gaps():

    src = _tasks_src()

    assert "v_irrigation_sensor_feedback_status" in src
    assert '"alert_type": "irrigation_feedback_gap"' in src
    assert "status <> 'ok'" in src
    assert "irrigation.feedback." in src
    assert "last_sample_ts" in src


def test_irrigation_relay_state_panel_draws_every_relay():
    # The provisioning/json/ site-* shadow copies were retired (L1 Phase 0); the
    # live source is grafana/dashboards/ (preferred by gen-grafana-dashboard-cms.py).
    dashboard_path = Path("grafana/dashboards/site-irrigation.json")
    dashboard = json.loads(dashboard_path.read_text())

    relay_panel = next(panel for panel in dashboard["panels"] if panel["title"] == "Relay State")
    relay_panel_json = json.dumps(relay_panel)
    queries = [target["rawSql"] for target in relay_panel["targets"]]

    assert relay_panel["type"] == "state-timeline"
    assert relay_panel["fieldConfig"]["defaults"]["unit"] == "none"
    assert relay_panel["options"]["showValue"] == "never"
    assert relay_panel["options"]["mergeValues"] is True
    mapping_options = relay_panel["fieldConfig"]["defaults"]["mappings"][0]["options"]
    assert mapping_options["0"]["text"] == ""
    assert mapping_options["1"]["text"] == ""
    assert "bool_on_off" not in relay_panel_json

    relays = (
        "drip_center",
        "drip_center_fert",
        "drip_wall",
        "drip_wall_fert",
        "fert_master_valve",
        "mister_south",
        "mister_south_fert",
        "mister_west",
        "mister_west_fert",
        "water_flowing",
    )
    assert len(queries) == len(relays)
    for relay, sql in zip(relays, queries, strict=True):
        assert f"equipment='{relay}'" in sql
        assert f'WHEN state THEN 1 ELSE 0 END AS "{relay.replace("_", " ").title()}"' in sql


# ── S24.9.7 — _deliver_and_log sentinel skip (integration-shape) ───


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


def test_greenhouse_state_exposes_graphable_target_deltas():
    migration = (REPO_ROOT / "db" / "migrations" / "141-greenhouse-state-target-deltas.sql").read_text()
    schema = (REPO_ROOT / "db" / "schema.sql").read_text()

    for column in (
        "sp_temp_target",
        "sp_vpd_target",
        "temp_target_delta_f",
        "vpd_target_delta_kpa",
        "temp_band_error_f",
        "vpd_band_error_kpa",
    ):
        assert column in migration
        assert column in schema
    assert "ClimateIntent does" in migration
    assert "signed target deltas" in schema


def test_climate_authority_action_log_contract_is_tracked():
    migration = (REPO_ROOT / "db" / "migrations" / "142-climate-action-log.sql").read_text()
    schema = (REPO_ROOT / "db" / "schema.sql").read_text()
    ingestor = (REPO_ROOT / "ingestor" / "ingestor.py").read_text()

    for token in (
        "CREATE TABLE IF NOT EXISTS public.climate_action_log",
        "wet_assist_allowed",
        "wet_assist_block_reason",
        "relay_truth jsonb",
        "CREATE OR REPLACE FUNCTION public.fn_climate_action_effectiveness",
        "CREATE OR REPLACE VIEW public.v_climate_action_effectiveness_5m",
        "CREATE OR REPLACE VIEW public.v_climate_action_effectiveness_15m",
        "CREATE OR REPLACE VIEW public.v_climate_action_daily_scorecard",
    ):
        assert token in migration

    for token in (
        "CREATE TABLE public.climate_action_log",
        "wet_assist_allowed",
        "wet_assist_block_reason",
        "relay_truth jsonb",
        "CREATE FUNCTION public.fn_climate_action_effectiveness",
        "CREATE VIEW public.v_climate_action_effectiveness_5m",
        "CREATE VIEW public.v_climate_action_effectiveness_15m",
        "CREATE VIEW public.v_climate_action_daily_scorecard",
    ):
        assert token in schema

    assert "CLIMATE_ACTION_LOG_ENTITIES" in ingestor
    assert "CLIMATE_ACTION_LOG_INTERVAL = 60" in ingestor
    assert "async def write_climate_action_log" in ingestor
    assert "-> bool" in ingestor[ingestor.index("async def write_climate_action_log") :].splitlines()[0]
    assert "last_climate_action_log = 0.0" in ingestor
    assert "if now - last_climate_action_log >= CLIMATE_ACTION_LOG_INTERVAL" in ingestor
    assert "changed_entities & CLIMATE_ACTION_LOG_ENTITIES" in ingestor
    assert "last_climate_action_log != now" in ingestor
    assert "last_climate_action_log = now" in ingestor
    assert "'latest_climate_ts', lc.ts" in ingestor
    assert "'latest_climate_age_s'" in ingestor
    assert "'temp_avg_present', lc.temp_avg IS NOT NULL" in ingestor
    assert "'vpd_avg_present', lc.vpd_avg IS NOT NULL" in ingestor
    assert "'band_context_complete'" in ingestor
    assert "ClimateActionLogRow(" in ingestor
