from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _dashboard(path: str) -> dict:
    return json.loads((REPO_ROOT / path).read_text(encoding="utf-8"))


def _site_dashboard_paths() -> list[Path]:
    return sorted((REPO_ROOT / "grafana" / "dashboards").glob("site-*.json"))


def _panel(dashboard: dict, panel_id: int) -> dict:
    for panel in dashboard["panels"]:
        if panel.get("id") == panel_id:
            return panel
    raise AssertionError(f"panel {panel_id} not found")


def _override_props(panel: dict, label: str) -> dict:
    for override in panel.get("fieldConfig", {}).get("overrides", []):
        matcher = override.get("matcher", {})
        if matcher.get("id") == "byName" and matcher.get("options") == label:
            return {prop.get("id"): prop.get("value") for prop in override.get("properties", [])}
    return {}


def _mapped_color(panel: dict, label: str, value: str) -> str | None:
    mappings = _override_props(panel, label).get("mappings")
    if not isinstance(mappings, list):
        return None
    for mapping in mappings:
        options = mapping.get("options") if isinstance(mapping, dict) else None
        if not isinstance(options, dict):
            continue
        option = options.get(value)
        if isinstance(option, dict):
            return option.get("color")
    return None


def test_homepage_lighting_state_is_on_only_policy_placed_fill():
    home = _dashboard("grafana/dashboards/site-home.json")
    lighting = _panel(home, 36)
    solar_sql = next(target["rawSql"] for target in lighting["targets"] if target.get("refId") == "A")
    state_sql = next(target["rawSql"] for target in lighting["targets"] if target.get("refId") == "B")

    assert lighting["title"] == "Lighting: Lux & Switch State"
    assert "opacity fades render only while each circuit is on" in lighting["description"]
    assert "Solar Forecast" in solar_sql
    assert "Threshold" not in solar_sql
    assert "fn_lighting_circuit_policy" not in solar_sql
    assert "setpoint_snapshot" in state_sql
    assert "setpoint_changes" in state_sql
    assert "gl_main_lux_threshold" in state_sql
    assert "gl_grow_lux_threshold" in state_sql
    assert ") THEN m.value_when_on ELSE NULL::double precision END AS value" in state_sql
    assert "Base" not in state_sql
    assert "thresholds AS MATERIALIZED" not in state_sql
    assert "SELECT time, metric, value FROM thresholds" not in state_sql
    assert "Main Light On" in state_sql
    assert "Grow Light On" in state_sql
    assert "fillBelowTo" not in _override_props(lighting, "Main Light On")
    assert "fillBelowTo" not in _override_props(lighting, "Grow Light On")
    for label in (
        "Main Light Threshold",
        "Main Light Threshold Hold",
        "Grow Light Threshold",
        "Grow Light Threshold Hold",
    ):
        assert f"'{label}'::text" not in state_sql
        assert not _override_props(lighting, label)
    for label in ("Main Light On", "Grow Light On"):
        props = _override_props(lighting, label)
        assert props["custom.lineWidth"] == 0
        assert props["custom.fillOpacity"] == 90
        assert props["custom.gradientMode"] == "opacity"
        assert props["custom.spanNulls"] is False


def test_resource_use_cost_panels_use_canonical_runtime_cost_fields():
    economics = _dashboard("grafana/dashboards/site-evidence-economics.json")
    daily_cost = _panel(economics, 312)
    monthly_cost = _panel(economics, 10)
    solar_load = _panel(economics, 310)
    daily_sql = daily_cost["targets"][0]["rawSql"]

    assert "Runtime Electric ($)" in daily_sql
    assert "cost_electric_est::numeric" in daily_sql
    assert "kwh_estimated * 0.111" not in daily_sql
    assert "fn_runtime_power_30m" in solar_load["targets"][0]["rawSql"]
    assert "fn_equip_at" not in solar_load["targets"][0]["rawSql"]
    assert "Runtime Load (W)" in solar_load["targets"][0]["rawSql"]
    assert "energy e" not in solar_load["targets"][0]["rawSql"]
    assert monthly_cost["options"]["showValue"] == "never"


def test_lighting_dashboard_visual_contract():
    lighting = _dashboard("grafana/provisioning/dashboards/json/lighting.json")
    lux_panel = _panel(lighting, 9)
    altitude_panel = _panel(lighting, 14)
    decision_panel = _panel(lighting, 16)

    assert _override_props(lux_panel, "Indoor Lux")["custom.fillOpacity"] == 85
    assert _override_props(lux_panel, "Outdoor Lux")["custom.fillOpacity"] == 55
    altitude = _override_props(lux_panel, "Sun Altitude")
    assert altitude["custom.fillOpacity"] == 0
    assert altitude["custom.lineWidth"] == 2
    assert altitude["custom.lineStyle"] == {"fill": "dash", "dash": [6, 4]}
    assert _override_props(altitude_panel, "Sun Altitude")["custom.fillOpacity"] == 0
    assert _mapped_color(decision_panel, "Occupancy", "occupied") == "#2196F3"
    assert _mapped_color(decision_panel, "Occupancy", "empty") == "rgba(253,216,53,0.30)"
    assert _mapped_color(decision_panel, "Sun", "Day") == "#FDD835"
    assert _mapped_color(decision_panel, "Sun", "Night") == "#112231"


def test_site_grafana_panels_use_transparent_chrome():
    for path in _site_dashboard_paths():
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        for panel in dashboard.get("panels", []):
            if panel.get("type") != "row":
                assert panel.get("transparent") is True, f"{path.name} panel {panel.get('id')} is not transparent"


def test_site_grafana_stat_panels_do_not_use_background_color_mode():
    for path in _site_dashboard_paths():
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        for panel in dashboard.get("panels", []):
            if panel.get("type") == "stat":
                options = panel.get("options", {})
                assert options.get("colorMode") == "value", f"{path.name} panel {panel.get('id')} uses {options}"
                assert options.get("graphMode") in {None, "none"}, f"{path.name} panel {panel.get('id')} uses {options}"


def test_site_grafana_k3s_configmaps_match_source_dashboards():
    source_roots = [
        REPO_ROOT / "grafana" / "dashboards",
        REPO_ROOT / "grafana" / "provisioning" / "dashboards" / "json",
    ]
    generated = sorted(
        (REPO_ROOT / "deploy" / "k8s" / "components" / "grafana" / "generated").glob("dashboards-cm-*.yaml")
    )
    assert generated

    for cm_path in generated:
        doc = yaml.safe_load(cm_path.read_text(encoding="utf-8"))
        for name, raw in (doc.get("data") or {}).items():
            if not name.endswith(".json"):
                continue
            source = next((root / name for root in source_roots if (root / name).exists()), None)
            assert source is not None, f"{cm_path.name} data key {name} has no source dashboard"
            assert json.loads(raw) == json.loads(source.read_text(encoding="utf-8"))


def test_resource_dashboards_label_scope_quality_and_no_legacy_catalog():
    climate = _dashboard("grafana/dashboards/site-climate.json")
    water = _dashboard("grafana/dashboards/site-climate-water.json")
    equipment = _dashboard("grafana/dashboards/site-greenhouse-equipment.json")

    climate_text = json.dumps(climate)
    water_text = json.dumps(water)
    equipment_text = json.dumps(equipment)

    assert "equipment_assets" not in climate_text
    assert "Runtime-Modeled" in climate_text
    assert "coefficient_revision" in climate_text
    assert "Modeled kWh low" in climate_text
    assert "partial Shelly" in climate_text
    assert "v_daily_kpi" in climate_text
    assert "AVG(cost_total)::numeric, 2) AS v FROM daily_summary" not in climate_text
    assert "AVG(cost_total_est)::numeric, 2) AS v FROM mv_daily_kpi" in climate_text

    assert "v_water_attribution_daily" in water_text
    assert "Meter-Conserving Water Attribution" in water_text
    assert "Ambiguous overlap" in water_text
    assert "Manual / unattributed" in water_text
    assert "command-only relay runs are never gallons" in water_text
    assert "COALESCE(SUM(quality_filtered_meter_gal), 0)" not in water_text
    assert water_text.count("available_for_scoring") >= 4

    assert "Wet-relay runtime is never delivered gallons" in equipment_text
    assert "partial Shelly measurement" in equipment_text


def _panels(node: dict):
    for panel in node.get("panels") or ():
        yield panel
        yield from _panels(panel)


def _resource_errors(panel: dict) -> list[str]:
    """Energy, gas, water and money come from the daily figures, which leave out a day that has no sound record."""
    errors = []
    for sql in [target.get("rawSql", "") for target in panel.get("targets") or ()]:
        if "daily_summary" in sql and re.search("runtime_|cost_|kwh|therm|water_used_gal|mister_water_gal", sql):
            errors.append(f"reads the raw daily record: {sql}")
        if re.search(r"\w_(est|modeled)\b", sql) and "(est)" not in panel["title"]:
            errors.append(f"shows an estimate, and the title does not say (est): {sql}")
        if "quality_filtered_meter_gal" in sql and "available_for_scoring" not in sql:
            errors.append(f"counts days without a sound water record: {sql}")
        if re.search(r"COALESCE\([^,]*(cost_|kwh|therm|_gal)[^,]*,\s*0", sql) and "_daily" in sql:
            errors.append(f"draws a day without a record as zero: {sql}")
    return errors


def test_resource_charts_keep_their_gates():
    failures = []
    estimates = 0
    for path in _site_dashboard_paths():
        for panel in _panels(_dashboard(path)):
            estimates += "(est)" in panel.get("title", "")
            failures += [f"{path.name} panel {panel.get('id')}: {error}" for error in _resource_errors(panel)]
    assert estimates >= 40, "coverage of the resource charts unexpectedly disappeared"
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize(
    ("board", "panel_id", "old", "new"),
    [
        ("site-evidence-economics", 312, "mv_daily_kpi", "daily_summary"),
        ("site-evidence-economics", 312, " (est)", ""),
        ("site-evidence-economics", 10, "SUM(cost_gas_est)", "SUM(COALESCE(cost_gas_est, 0))"),
        ("site-home", 115, " (est)", ""),
        ("site-climate-water", 7, "available_for_scoring", "true"),
        ("site-climate", 107, "available_for_scoring", "true"),
    ],
)
def test_a_resource_chart_without_its_gate_is_refused(board, panel_id, old, new):
    dashboard = _dashboard(f"grafana/dashboards/{board}.json")
    panel = next(panel for panel in _panels(dashboard) if panel.get("id") == panel_id)
    text = json.dumps(panel)
    assert old in text
    assert not _resource_errors(panel)
    assert _resource_errors(json.loads(text.replace(old, new)))


def test_quartz_dark_mode_contract_is_user_theme_driven():
    config = (REPO_ROOT / "site/quartz.config.ts").read_text(encoding="utf-8")
    head = (REPO_ROOT / "site/quartz/components/Head.tsx").read_text(encoding="utf-8")
    darkmode = (REPO_ROOT / "site/quartz/components/scripts/darkmode.inline.ts").read_text(encoding="utf-8")
    embeds = (REPO_ROOT / "site/quartz/components/GrafanaEmbeds.tsx").read_text(encoding="utf-8")

    assert 'light: "#071512"' in config
    assert "__verdifyLightThemeOnly" not in head
    assert 'localStorage.getItem("theme")' in darkmode
    assert "prefers-color-scheme: dark" in darkmode
    assert 'new CustomEvent("themechange"' in darkmode
    assert "function themedUrl" in embeds
    assert "themechange" in embeds


def test_quartz_graphs_and_cameras_autoload_interactively_on_every_browser():
    embeds = (REPO_ROOT / "site/quartz/components/GrafanaEmbeds.tsx").read_text(encoding="utf-8")

    # Every browser takes the interactive path automatically. The cached image
    # path remains available only as an automatic timeout/error fallback.
    assert "shouldUseStaticImages" not in embeds
    assert "var staticImages" not in embeds
    assert "if (iframeSrc) {" in embeds
    assert "Load interactive panel" not in embeds
    assert "Retry interactive panel" in embeds
    assert "IMG_MAX_INFLIGHT = 2" in embeds
    assert "function deactivate(el)" in embeds
    assert "rootMargin: '600px 0px'" in embeds
    assert "if (!loaded.has(el)) return" in embeds
    assert "unavailable.parentNode.replaceChild(img, unavailable)" in embeds
    assert "var renderGenerations = new WeakMap()" in embeds
    assert "if (job.el === el && job.generation !== generation) job.cancel(false)" in embeds
    assert "job.img.removeEventListener('load', onLoad)" in embeds
    assert "job.img.removeEventListener('error', onError)" in embeds

    # There are only two current camera snapshots, so native lazy-loading is
    # deliberately overridden to avoid Safari/Chrome viewport heuristics. A
    # refresh is swapped in only after a detached Image proves it loaded.
    assert "img.camera-snapshot[data-camera-src]" in embeds
    assert "img.loading = 'eager'" in embeds
    assert "if (!img.getAttribute('src'))" in embeds
    assert "var probe = new Image()" in embeds
    assert "probe.naturalWidth > 0" in embeds
    assert "probe.decode().then(commitProbe, releaseProbe)" in embeds
    assert "state.inFlight" in embeds
    assert "img.removeAttribute('data-camera-src')" in embeds
