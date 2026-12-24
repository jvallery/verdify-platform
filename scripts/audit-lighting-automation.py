#!/usr/bin/env python3
"""Audit lighting automation traceability from planner policy to public graphs.

It proves that the source tree still contains the expected per-circuit wiring.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

HOMEPAGE_LIGHTING_THRESHOLD_SERIES = (
    "Main Light Threshold",
    "Main Light Threshold Hold",
    "Grow Light Threshold",
    "Grow Light Threshold Hold",
)
HOMEPAGE_LIGHTING_THRESHOLD_OUTPUT_TOKENS = tuple(
    f"'{label}'::text" for label in HOMEPAGE_LIGHTING_THRESHOLD_SERIES
) + ("SELECT time, metric, value FROM thresholds",)

PER_CIRCUIT_PARAMS = (
    "gl_main_target_light_minutes",
    "gl_main_lux_threshold",
    "gl_main_lux_hysteresis",
    "gl_main_sunrise_hour",
    "gl_main_sunset_hour",
    "gl_main_min_on_s",
    "gl_main_min_off_s",
    "sw_gl_main_auto_mode",
    "gl_grow_target_light_minutes",
    "gl_grow_lux_threshold",
    "gl_grow_lux_hysteresis",
    "gl_grow_sunrise_hour",
    "gl_grow_sunset_hour",
    "gl_grow_min_on_s",
    "gl_grow_min_off_s",
    "sw_gl_grow_auto_mode",
)
CFG_READBACK_PARAMS = (
    "gl_main_target_light_minutes",
    "gl_main_lux_threshold",
    "gl_main_lux_hysteresis",
    "gl_main_sunrise_hour",
    "gl_main_sunset_hour",
    "gl_main_min_on_s",
    "gl_main_min_off_s",
    "sw_gl_main_auto_mode",
    "gl_grow_target_light_minutes",
    "gl_grow_lux_threshold",
    "gl_grow_lux_hysteresis",
    "gl_grow_sunrise_hour",
    "gl_grow_sunset_hour",
    "gl_grow_min_on_s",
    "gl_grow_min_off_s",
    "sw_gl_grow_auto_mode",
)


@dataclass
class Check:
    name: str
    status: str
    detail: str


class Audit:
    def __init__(self) -> None:
        self.checks: list[Check] = []

    def check(self, condition: bool, name: str, ok: str, fail: str) -> None:
        self.checks.append(Check(name, "PASS" if condition else "FAIL", ok if condition else fail))

    def exit_code(self) -> int:
        return int(any(c.status == "FAIL" for c in self.checks))

    def print_text(self) -> None:
        for check in self.checks:
            print(f"{check.status:7} {check.name}: {check.detail}")
        counts = {status: sum(c.status == status for c in self.checks) for status in ("PASS", "FAIL")}
        print("summary: " + ", ".join(f"{status.lower()}={count}" for status, count in counts.items() if count))

    def print_json(self) -> None:
        print(json.dumps([check.__dict__ for check in self.checks], indent=2))


def read(path: Path) -> str:
    # Issue #46 split ingestor/tasks.py into the ingestor/tasks/ package. Reading
    # the legacy single-file path returns the concatenated package source so the
    # source-string audits below keep matching wherever the code now lives.
    if path.name == "tasks.py" and path.parent.name == "ingestor" and not path.exists():
        pkg = path.parent / "tasks"
        if pkg.is_dir():
            return "\n".join(p.read_text(encoding="utf-8") for p in sorted(pkg.glob("*.py")))
    return path.read_text(encoding="utf-8")


def panel_by_id(dashboard: dict[str, Any], panel_id: int) -> dict[str, Any] | None:
    for panel in dashboard.get("panels", []):
        if panel.get("id") == panel_id:
            return panel
    return None


def panel_sql(panel: dict[str, Any] | None) -> str:
    if not panel:
        return ""
    return "\n".join(str(target.get("rawSql", "")) for target in panel.get("targets", []))


def static_checks(audit: Audit) -> None:
    from verdify_schemas.tunable_registry import PLANNER_PUSHABLE_REG, REGISTRY

    logic = read(REPO_ROOT / "firmware" / "lib" / "greenhouse_logic.h")
    types = read(REPO_ROOT / "firmware" / "lib" / "greenhouse_types.h")
    controls = read(REPO_ROOT / "firmware" / "greenhouse" / "controls.yaml")
    tunables = read(REPO_ROOT / "firmware" / "greenhouse" / "tunables.yaml")
    sensors = read(REPO_ROOT / "firmware" / "greenhouse" / "sensors.yaml")
    hardware = read(REPO_ROOT / "firmware" / "greenhouse" / "hardware.yaml")

    audit.check(
        all(token in types for token in ("LightingInputs", "LightingSetpoints", "LightingState"))
        and "evaluate_lighting" in logic,
        "firmware lighting state-machine types",
        "LightingInputs/Setpoints/State and evaluate_lighting are present",
        "missing lighting state-machine types or evaluator",
    )
    audit.check(
        all(token in controls for token in ("gl_main_state", "gl_grow_state", "grow_light_main", "grow_light_grow")),
        "firmware per-circuit state instances",
        "main and grow circuits are evaluated separately",
        "controls.yaml does not clearly evaluate both light circuits separately",
    )
    audit.check(
        all(
            token in (logic + types)
            for token in (
                "LampLight lamp_light(",
                "lux_known",
                "occupancy_task_light_demand",
                "plant_supplement_demand",
                "occupancy_lux_low",
                "occupancy_hysteresis_hold",
                "occupancy_lux_unavailable",
                "plant_lux_low",
                "plant_hysteresis_hold",
            )
        )
        and "&& in.occupied" in logic
        and "&& lux_known" in logic
        and "&& in_window" in logic,
        "firmware occupancy task-light contract",
        "occupancy is a demand gated on a known light and split from plant supplementation",
        "firmware still lacks explicit lux-gated occupancy and plant demand separation",
    )
    audit.check(
        "evaluate 5s; publish 60s/change" in controls
        and "lighting_dt_s" in controls
        and ">= 60000" in controls
        and "main_changed" in controls
        and "grow_changed" in controls
        and "lamp_light(lamp_light_in, house_light, lighting_dt_s)" in controls
        and ".roof_max_age_s = (uint32_t)id(outdoor_staleness_max_s)" in controls,
        "firmware lighting latency contract",
        "lighting evaluates every 5s while telemetry publishes on change or 60s heartbeat",
        "controls.yaml still appears to gate lighting decisions on a 60s-only loop or lacks the light of lamp_light()",
    )
    audit.check(
        all(
            param.replace("sw_", "").replace("_mode", "") in tunables or param in tunables
            for param in PER_CIRCUIT_PARAMS
        ),
        "firmware per-circuit tunables",
        "all per-circuit lighting params have ESPHome tunable surfaces",
        "one or more per-circuit lighting tunables are missing from firmware/greenhouse/tunables.yaml",
    )
    audit.check(
        all(
            f"cfg_{param}" in sensors or param.startswith("sw_") and f"cfg_{param[3:]}" in sensors
            for param in CFG_READBACK_PARAMS
        ),
        "firmware cfg readbacks",
        "all per-circuit lighting params have cfg_* readback sensors",
        "one or more per-circuit lighting cfg_* readbacks are missing",
    )
    # Per-circuit lighting is schedule-layer owned (the band/schedule writer drives
    # these from fn_lighting_minutes_policy; Iris pushes them 0x in the live DB).
    # They were reclassified out of the planner-pushable surface into
    # scheduled_policy (push_owner='schedule', planner_pushable=False) but keep
    # their Tier 2 standing and cfg_* readbacks for traceability.
    registry_missing = sorted(param for param in PER_CIRCUIT_PARAMS if param not in REGISTRY)
    registry_bad = sorted(
        param
        for param in PER_CIRCUIT_PARAMS
        if param in REGISTRY
        and (
            REGISTRY[param].push_owner != "schedule"
            or REGISTRY[param].planner_pushable
            or param in PLANNER_PUSHABLE_REG
            or REGISTRY[param].control_class != "scheduled_policy"
            or REGISTRY[param].tier != 2
            or not REGISTRY[param].cfg_readback_object_id
        )
    )
    audit.check(
        not registry_missing and not registry_bad,
        "tunable registry per-circuit lighting contract",
        "per-circuit lighting params are schedule-owned scheduled_policy Tier 2 tunables with cfg readbacks (not planner-pushable)",
        f"registry missing={registry_missing} bad={registry_bad}",
    )
    # #1477: the legacy shared lighting values and the per-circuit DLI targets
    # left the firmware and the registry; the per-circuit values above are the
    # whole lighting surface, and the DLI targets stay in the DB policy only.
    retired_lighting = (
        "gl_lux_threshold",
        "gl_lux_hysteresis",
        "gl_dli_target",
        "gl_sunrise_hour",
        "gl_sunset_hour",
        "sw_gl_auto_mode",
        "gl_main_dli_target",
        "gl_grow_dli_target",
    )
    still_present = sorted(
        param
        for param in retired_lighting
        if param in REGISTRY or f"id: num_{param}" in tunables or f"id: cfg_{param}" in sensors
    )
    audit.check(
        not still_present,
        "retired shared and DLI lighting params are gone",
        "the legacy shared gl_* values and the per-circuit DLI targets have no registry row or firmware entity",
        f"retired lighting params still present: {still_present}",
    )
    audit.check(
        all(
            token in hardware
            for token in (
                "gl_main_state_text",
                "gl_main_reason",
                "gl_grow_state_text",
                "gl_grow_reason",
                "gl_light_source",
            )
        ),
        "firmware lighting diagnostics",
        "state/reason text sensors exist for both circuits, and one for the light they go by",
        "missing lighting state, reason or light-source text sensors",
    )
    audit.check(
        "Full Unix epochs exceed ESPHome sensor float precision" in sensors
        and "return (float)now.timestamp" not in sensors
        and "publish_lighting_epoch(id(gl_main_decision_epoch), time.timestamp)" in controls
        and "publish_lighting_epoch(id(gl_grow_decision_epoch), time.timestamp)" in controls,
        "firmware exact epoch diagnostics",
        "full Unix epochs are published as text_sensor strings, not float sensors",
        "one or more full epoch diagnostics still use ESPHome float sensor publishing",
    )

    ingestor_path = str(REPO_ROOT / "ingestor")
    if ingestor_path not in sys.path:
        sys.path.insert(0, ingestor_path)
    from entity_map import CFG_READBACK_MAP, SETPOINT_MAP, STATE_MAP

    audit.check(
        all(param in set(SETPOINT_MAP.values()) for param in PER_CIRCUIT_PARAMS)
        and all(param in set(CFG_READBACK_MAP.values()) for param in CFG_READBACK_PARAMS)
        and {"gl_main_state", "gl_main_reason", "gl_grow_state", "gl_grow_reason", "gl_light_source"} <= set(STATE_MAP),
        "ingestor entity map",
        "setpoint, readback, and state routes are mapped",
        "entity_map runtime maps are missing per-circuit lighting routes",
    )
    setpoint_server = read(REPO_ROOT / "scripts" / "setpoint-server.py")
    # The ingestor's ha_sensor_sync is the only Lutron readback (the legacy
    # scripts/ha-sensor-sync.py was deleted with VD-48).
    tasks_src = read(REPO_ROOT / "ingestor" / "tasks.py")
    lutron_sources = (setpoint_server, tasks_src)
    audit.check(
        '"switch.greenhouse_main": "grow_light_main"' in tasks_src
        and '"switch.greenhouse_grow": "grow_light_grow"' in tasks_src
        and '"main": {"ha_entity": "switch.greenhouse_main", "equipment": "grow_light_main"}' in setpoint_server
        and '"grow": {"ha_entity": "switch.greenhouse_grow", "equipment": "grow_light_grow"}' in setpoint_server
        and all(
            '"light.greenhouse_main"' not in src and '"light.greenhouse_grow"' not in src for src in lutron_sources
        ),
        "Lutron switch enforcement path",
        "setpoint server and ha_sensor_sync use real switch.greenhouse_* Lutron entities and avoid stale light.* wrappers",
        "Lutron control/sync path is missing switch.greenhouse_* mappings or still references stale light.* wrappers",
    )

    audit.check(
        "fn_lighting_minutes_policy" in tasks_src,
        "ingestor/tasks.py policy source",
        "uses fn_lighting_minutes_policy",
        "does not use fn_lighting_minutes_policy",
    )

    migration = read(REPO_ROOT / "db" / "migrations" / "123-lighting-per-circuit-state-machines.sql")
    minutes_migration = read(REPO_ROOT / "db" / "migrations" / "126-lighting-qualified-minutes.sql")
    traceability_migration = read(REPO_ROOT / "db" / "migrations" / "128-lighting-traceability-confirmed-state.sql")
    live_fixes_migration = read(REPO_ROOT / "db" / "migrations" / "125-lighting-live-fixes.sql")
    timeline_migration = read(REPO_ROOT / "db" / "migrations" / "127-lighting-timeline-qualified-minutes.sql")
    occupancy_migration = read(REPO_ROOT / "db" / "migrations" / "135-lighting-occupancy-task-demand.sql")
    audit.check(
        all(
            token in (minutes_migration + traceability_migration + occupancy_migration)
            for token in (
                "fn_lighting_minutes_policy",
                "v_lighting_minutes_status_now",
                "v_lighting_traceability_now",
            )
        ),
        "database lighting traceability surfaces",
        "qualified-minutes policy and status DB surfaces are defined",
        "migration 126 is missing one or more qualified-minutes lighting surfaces",
    )
    recommendation_migration = read(REPO_ROOT / "db" / "migrations" / "122-lighting-lux-threshold-recommendation.sql")
    audit.check(
        "AND COALESCE(source, '') <> 'esp32'" in migration
        and "AND COALESCE(source, '') <> 'esp32'" in recommendation_migration
        and "per-circuit gl_main_*/gl_grow_* lux tunables" in recommendation_migration,
        "lighting policy source-of-truth guard",
        "planner/default rows feed policy; ESP32 readbacks are excluded from policy and recommendation current values",
        "lighting policy/recommendation can still treat ESP32 cfg readbacks as authoritative setpoints",
    )
    audit.check(
        "qualified minute = exterior/natural lux" in minutes_migration
        and "COALESCE(t.qualified_light_minutes, 0) < p.target_light_minutes" in occupancy_migration
        and "me.natural_qualified OR me.switch_on" in occupancy_migration
        and "plant_supplement_demand" in occupancy_migration
        and "occupancy_lux_demand" in occupancy_migration
        and "exterior_lux_fresh" in occupancy_migration
        and "expected_on" in occupancy_migration
        and "j.in_light_window" in occupancy_migration
        and "j.occupancy_active" in occupancy_migration
        and "CREATE OR REPLACE FUNCTION fn_lighting_timeline" in timeline_migration
        and "fn_lighting_minutes_policy((SELECT now_ts FROM bounds), p_greenhouse_id)" in timeline_migration
        and "main_pre_minutes < r.row_main_target_light_minutes" in timeline_migration
        and "grow_pre_minutes < r.row_grow_target_light_minutes" in timeline_migration
        and "main_natural_qualified OR main_on" in timeline_migration
        and "grow_natural_qualified OR grow_on" in timeline_migration
        and "legacy DLI target columns remain compatibility-only" in timeline_migration
        and "dli_today <" not in timeline_migration,
        "lighting graph hysteresis contract",
        "status values expose plant demand, lux-gated occupancy demand, qualified minutes, and ON/OFF hysteresis gates",
        "status/timeline expected-on values do not match firmware hysteresis semantics",
    )
    audit.check(
        "firmware_telemetry_fresh" in live_fixes_migration
        and "current_firmware_start" in live_fixes_migration
        and "state_row.ts >= COALESCE((SELECT ts FROM current_firmware_start)" in live_fixes_migration
        and "CASE WHEN j.firmware_telemetry_fresh THEN j.firmware_state_raw END AS firmware_state"
        in live_fixes_migration
        and "cycles count TRUE rising edges only" in live_fixes_migration,
        "lighting rollback freshness guard",
        "status views suppress stale firmware telemetry after rollback and runtime cycles count rising edges",
        "live lighting views can still present stale firmware text or duplicate TRUE rows as fresh evidence",
    )
    audit.check(
        "fn_lighting_minutes_policy((SELECT now_ts FROM bounds), p_greenhouse_id)" in timeline_migration
        and "fn_lighting_minutes_policy(t.ts" not in timeline_migration
        and "fn_lighting_circuit_policy(t.ts" not in timeline_migration,
        "lighting timeline performance guard",
        "timeline resolves lighting minutes policy once instead of once per graph bucket",
        "timeline performance migration may call policy once per bucket",
    )

    site_home = json.loads(read(REPO_ROOT / "grafana" / "dashboards" / "site-home.json"))
    site_climate_lighting = json.loads(read(REPO_ROOT / "grafana" / "dashboards" / "site-climate-lighting.json"))
    home_panel = panel_by_id(site_home, 36)
    policy_panel = panel_by_id(site_climate_lighting, 16)
    forecast_panel = panel_by_id(site_climate_lighting, 17)
    home_panel_sql = panel_sql(home_panel) if home_panel else ""
    audit.check(
        home_panel
        and home_panel.get("title") == "Lighting: Lux & Switch State"
        and "setpoint_snapshot" in home_panel_sql
        and "setpoint_changes" in home_panel_sql
        and "'Solar'::text AS metric" in home_panel_sql
        and "'Solar Forecast'::text AS metric" in home_panel_sql
        and "weather_forecast" in home_panel_sql
        and "equipment_state" in home_panel_sql
        and "fn_lighting_timeline" not in home_panel_sql
        and not any(token in home_panel_sql for token in HOMEPAGE_LIGHTING_THRESHOLD_OUTPUT_TOKENS),
        "home lighting state graph",
        "site-home panel 36 renders observed/forecast solar lux and readback-positioned switch ON fades without threshold output",
        "site-home panel 36 is missing, stale, renders threshold bands, or still uses the heavy lighting timeline",
    )
    audit.check(
        policy_panel
        and "v_lighting_traceability_now" in panel_sql(policy_panel)
        and "firmware_reason" in panel_sql(policy_panel)
        and "gl_light_source" in panel_sql(policy_panel)
        and "exterior_lux" not in panel_sql(policy_panel),
        "lighting policy table graph",
        "site-climate-lighting panel 16 shows the controller's own reason and light, not one worked out from the roof",
        "site-climate-lighting panel 16 is missing the per-circuit status view or the controller's light",
    )
    audit.check(
        forecast_panel and "fn_lighting_timeline" in panel_sql(forecast_panel),
        "lighting forecast-band graph",
        "site-climate-lighting panel 17 queries fn_lighting_timeline",
        "site-climate-lighting panel 17 is missing fn_lighting_timeline",
    )
    home_panel_contract = json.dumps(home_panel)
    forecast_panel_contract = json.dumps(forecast_panel)
    home_state_tokens = (
        "Solar",
        "Solar Forecast",
        "Main Light On",
        "Grow Light On",
        "setpoint_snapshot",
        "setpoint_changes",
        "equipment_state",
        "weather_forecast",
        "axisPlacement",
        "custom.gradientMode",
        "opacity",
    )
    forecast_label_tokens = (
        "Tempest/Forecast Lux",
        "Main ON Threshold",
        "Main OFF Threshold",
        "Grow ON Threshold",
        "Grow OFF Threshold",
        "Main Expected On",
        "Grow Expected On",
        "custom.fillBelowTo",
    )
    audit.check(
        home_panel
        and forecast_panel
        and all(token in home_panel_contract for token in home_state_tokens)
        and not any(label in home_panel_contract for label in HOMEPAGE_LIGHTING_THRESHOLD_SERIES)
        and all(token in forecast_panel_contract for token in forecast_label_tokens),
        "lighting state graph labels and fills",
        "home graph shows only observed/forecast solar and faded actual ON windows; detailed forecast graph retains hysteresis bands",
        "home state-only or detailed forecast-band graph contracts are missing or mixed together",
    )

    greenhouse_lighting = json.loads(
        read(REPO_ROOT / "grafana" / "provisioning" / "dashboards" / "json" / "lighting.json")
    )
    titles = {panel.get("title") for panel in greenhouse_lighting.get("panels", [])}
    audit.check(
        {"Main Light Circuit", "Lutron Circuit State", "Lighting Decision Context"} <= titles,
        "legacy lighting dashboard labels",
        "greenhouse-lighting dashboard labels are circuit-aware",
        "greenhouse-lighting still has stale single-light labels",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    args = parser.parse_args()

    audit = Audit()
    static_checks(audit)

    if args.json:
        audit.print_json()
    else:
        audit.print_text()
    return audit.exit_code()


if __name__ == "__main__":
    raise SystemExit(main())
