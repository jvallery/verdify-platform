"""Static Grafana contract tests for band-to-firmware traceability."""

import json
import re
from collections import Counter
from pathlib import Path

import pytest

DASHBOARD_ROOTS = (
    Path("grafana/dashboards"),
    Path("grafana/provisioning/dashboards/json"),
)

LEGACY_BAND_LABELS = (
    "Firmware Actual/Forecast",
    "Band High (Actual/Forecast)",
    "Band Low (Actual/Forecast)",
    "Planned temp_low",
    "Planned temp_high",
    "Planned vpd_low",
    "Planned vpd_high",
)

# The only queries that may draw a band. The older one, fn_band_timeline, says in its names that it is reconstructed.
BAND_QUERIES = [
    query.format(axis=axis)
    for axis in ("temp", "vpd")
    for query in (
        'SELECT ts AS time, {axis}_low AS "Band Low", {axis}_high AS "Band High" '
        "FROM v_band_curve WHERE $__timeFilter(ts) ORDER BY ts",
        'SELECT ts AS time, projected_{axis}_low::float AS "Reconstructed Low", '
        'projected_{axis}_high::float AS "Reconstructed High" '
        "FROM fn_band_timeline($__timeFrom(), $__timeTo(), interval '30 minutes', 'vallery') ORDER BY ts",
    )
]
BAND_AREAS = {"Band High": "Band Low", "Reconstructed High": "Reconstructed Low"}
BAND_EDGES = {*BAND_AREAS, *BAND_AREAS.values()}
BAND_LOOK = {
    "color": {"fixedColor": "#73BF69", "mode": "fixed"},
    "custom.lineWidth": 0,
    "custom.gradientMode": "none",
}
# Areas between two lines that are no band of the climate.
OTHER_AREAS = {"Reference +1", "Main OFF Threshold", "Grow OFF Threshold", "Min", "Gusts"}
RECONSTRUCTION_NOTE = "Not frozen historical crop targets, crop-outcome compliance, or observed firmware consumption."

# The rows of one machine. docs/grafana-graph-authoring.md, "Machines", says why.
RELAY_ROWS = " ".join(
    """
    SELECT ts, state FROM equipment_state WHERE {machine} AND $__timeFilter(ts)
    UNION ALL
    SELECT edge, state FROM unnest(ARRAY[$__timeFrom()::timestamptz, LEAST($__timeTo()::timestamptz, now())]) edge, LATERAL (
    SELECT state FROM unnest(ARRAY[edge - interval '7 days', '-infinity']) since, LATERAL (
    SELECT state FROM equipment_state WHERE {machine} AND ts BETWEEN since AND edge ORDER BY ts DESC, state LIMIT 1) newest
    LIMIT 1) at_edge
    ) relay ORDER BY ts, state DESC
    """.split()
)


def _dashboard_paths() -> list[Path]:
    return [path for root in DASHBOARD_ROOTS for path in sorted(root.glob("*.json"))]


def _iter_panels(node: object):
    if not isinstance(node, dict):
        return
    if "targets" in node:
        yield node
    for child in node.get("panels") or ():
        yield from _iter_panels(child)
    for child in node.get("rows") or ():
        yield from _iter_panels(child)


def test_grafana_dashboards_do_not_use_legacy_band_labels():
    dashboards = "\n".join(path.read_text() for path in _dashboard_paths())
    missing = [label for label in LEGACY_BAND_LABELS if label in dashboards]

    assert not missing, f"legacy min/max-only band labels still present: {missing}"


def test_grafana_panels_have_unique_target_ref_ids():
    failures: list[str] = []

    for path in _dashboard_paths():
        data = json.loads(path.read_text())
        for panel in _iter_panels(data):
            refs = [target.get("refId") for target in panel.get("targets") or () if target.get("refId")]
            duplicates = sorted(ref for ref, count in Counter(refs).items() if count > 1)
            if duplicates:
                failures.append(f"{path}:{panel.get('title', '<untitled>')}: duplicate refIds {duplicates}")

    assert not failures, "\n".join(failures)


def _draws_state_from_start_to_now(panel: dict, sql: str) -> bool:
    """A row comes only with a change, so the rows inside the window miss a machine that has been on since before it."""
    sql = " ".join(sql.split())
    # A state timeline draws its last value on past now.
    if panel["type"] == "state-timeline" and "CASE WHEN ts >= now() THEN NULL" not in sql:
        return False
    window = re.search(r"FROM equipment_state WHERE (.+?) AND \$__timeFilter\(ts\)", sql)
    if window:
        return RELAY_ROWS.format(machine=window[1]) in sql
    start = re.search(r"ts <= \S+ ORDER BY (e\.)?ts DESC(, state)? LIMIT 1", sql)
    end = re.search(r"LEAST\((\$__timeTo\(\)::timestamptz|to_ts), now\(\)\)", sql)
    return bool(start and end)


def test_charts_of_machines_draw_the_state_from_the_start_of_the_window_to_now():
    failures: list[str] = []
    checked = 0

    for path in _dashboard_paths():
        for panel in _iter_panels(json.loads(path.read_text())):
            for target in panel["targets"] if panel["type"] != "stat" else ():
                sql = target.get("rawSql", "")
                if "equipment_state" not in sql:
                    continue
                checked += 1
                if not _draws_state_from_start_to_now(panel, sql):
                    failures.append(f"{path}: panel {panel['id']} {panel['title']}, query {target['refId']}")

    assert checked >= 100, "coverage of the machine charts unexpectedly disappeared"
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (RELAY_ROWS[RELAY_ROWS.index(" UNION ALL") : RELAY_ROWS.index(" ) relay")], ""),
        ("$__timeFrom()::timestamptz, LEAST(", "LEAST("),
        (", LEAST($__timeTo()::timestamptz, now())]", "]"),
        ("LEAST($__timeTo()::timestamptz, now())", "$__timeTo()::timestamptz"),
        (", '-infinity'", ""),
        ("ts DESC, state LIMIT 1", "ts DESC LIMIT 1"),
        ("ORDER BY ts, state DESC", "ORDER BY ts"),
        ("{machine} AND ts BETWEEN", "equipment='fan2' AND ts BETWEEN"),
        ("$__timeFilter(ts)", "ts BETWEEN $__timeFrom() AND $__timeTo()"),
        ("WHEN ts >= now() THEN NULL ", ""),
    ],
)
def test_a_machine_chart_without_the_state_at_both_ends_is_refused(old, new):
    sql = "SELECT $__time(ts), CASE WHEN ts >= now() THEN NULL WHEN state THEN 'ON' ELSE 'OFF' END AS \"Fan 1\" FROM ("
    sql += RELAY_ROWS
    machine, panel = "equipment='fan1'", {"type": "state-timeline"}
    assert old in sql
    assert _draws_state_from_start_to_now(panel, sql.format(machine=machine))
    assert not _draws_state_from_start_to_now(panel, sql.replace(old, new).format(machine=machine))


def _band_errors(panel: dict) -> list[str]:
    """What is wrong with the band of a chart: its source, its names, its look, or a line in the middle."""
    queries = [" ".join(target.get("rawSql", "").split()) for target in panel["targets"]]
    props = {
        override["matcher"].get("options"): {prop["id"]: prop.get("value") for prop in override["properties"]}
        for override in panel.get("fieldConfig", {}).get("overrides") or ()
    }
    errors, names = [], set()
    for query in queries:
        series = set(re.findall(r'AS "([^"]+)"', query))
        names |= series
        if series & BAND_EDGES or "fn_band_timeline" in query:
            if query not in BAND_QUERIES:
                errors.append(f"the band comes from another query: {query}")
            continue
        said, reads = {name for name in series if "Reconstructed" in name}, "v_band_curve" in query
        if (reads or said) and not (reads and said and said == series):
            errors.append(f"{sorted(series)} do not come from the band, or do not say that they are reconstructed")
    for name, values in props.items():
        low = values.get("custom.fillBelowTo")
        if low and low != f"{name} Base" and name not in OTHER_AREAS and BAND_AREAS.get(name) != low:
            errors.append(f"the area from {low} to {name} is no known band")
        if re.search("^Band (Low|High)$|Reconstructed|Reference", str(name)) and any(
            (values.get("custom.hideFrom") or {}).values()
        ):
            errors.append(f"{name} is hidden")
    for high, low in BAND_AREAS.items():
        if high not in names:
            continue
        area = props.get(high, {})
        if area.get("custom.fillBelowTo") != low or not area.get("custom.fillOpacity"):
            errors.append(f"no area from {low} to {high}")
        if not BAND_LOOK.items() <= area.items() or props.get(low, {}).get("custom.lineWidth") != 0:
            errors.append("the band has another color, a gradient or a line at its edge")
        if any("_target" in query for query in queries):
            errors.append("a target is drawn beside the band")
    reconstructed = any("Reconstructed" in name for name in names)
    if reconstructed or names & BAND_EDGES:
        if not panel["options"]["legend"].get("showLegend") or panel["options"]["tooltip"].get("mode") != "multi":
            errors.append("the legend or the tooltip does not name the band")
    description = panel.get("description", "")
    if reconstructed and ("Reconstructed" not in panel["title"] or RECONSTRUCTION_NOTE not in description):
        errors.append("the title or the description does not say that the band is reconstructed")
    if "Reference +1" in names and "NOT a measured band edge" not in description:
        errors.append("the description does not say that the reference is no edge of the band")
    return errors


def test_every_band_comes_from_the_served_band_and_says_so():
    failures: list[str] = []
    checked = 0

    for path in _dashboard_paths():
        for panel in _iter_panels(json.loads(path.read_text())):
            checked += any(
                re.search("fn_band_timeline|v_band_curve", target.get("rawSql", "")) for target in panel["targets"]
            )
            failures += [f"{path}: panel {panel.get('id')} {panel['title']}: {error}" for error in _band_errors(panel)]

    assert checked >= 29, "coverage of the band charts unexpectedly disappeared"
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize(
    ("board", "panel_id", "changes"),
    [
        ("site-climate", 30, {"fn_band_timeline(": "fn_other_band("}),
        ("site-climate", 30, {"projected_temp": "firmware_temp"}),
        ("site-climate", 30, {"projected_temp_high": "projected_vpd_high"}),
        ("site-climate", 30, {"fn_band_timeline(": "fn_other_band(", "Reconstructed": "Crop"}),
        ("site-climate", 30, {"Reconstructed Low": "Compliant Low"}),
        ("site-climate", 30, {"Temperature Reconstructed House Band": "Temperature Compliance Band"}),
        ("site-climate", 30, {RECONSTRUCTION_NOTE: ""}),
        ("site-climate", 30, {'"legend": false, "tooltip": false': '"legend": true, "tooltip": true'}),
        ("site-climate", 30, {'"showLegend": true': '"showLegend": false'}),
        ("site-climate", 30, {'"mode": "multi"': '"mode": "none"'}),
        ("site-climate", 30, {'"value": "Reconstructed Low"': '"value": "Outdoor"'}),
        ("site-climate", 30, {'"custom.fillOpacity", "value": 22': '"custom.fillOpacity", "value": 0'}),
        ("site-climate", 30, {"#73BF69": "#F44336"}),
        ("site-climate", 30, {'"custom.lineWidth", "value": 0': '"custom.lineWidth", "value": 4'}),
        ("site-climate", 31, {"projected_vpd": "projected_temp", "fn_band_timeline(": "fn_other_band("}),
        ("site-home", 30, {"v_band_curve": "setpoint_snapshot"}),
        (
            "site-home",
            30,
            {'"targets": [': '"targets": [{"rawSql": "SELECT ts, temp_target FROM setpoint_snapshot"}, '},
        ),
        ("site-home", 31, {"v_band_curve": "setpoint_snapshot"}),
        ("site-home", 40, {"temp_low AS": "temp_target AS middle, temp_low AS"}),
        ("site-home", 41, {"v_band_curve": "setpoint_snapshot"}),
        ("site-home", 41, {"Reconstructed Target": "Target"}),
        ("site-home", 41, {'\\"': ""}),
        ("site-home", 41, {"Zone VPD vs Reconstructed Zone Targets": "Zone VPD vs Per-Zone Targets"}),
        ("site-home", 41, {'"legend": false, "tooltip": false': '"legend": true, "tooltip": true'}),
        ("site-home", 42, {"NOT a measured band edge": "a band edge"}),
        ("site-home", 42, {RECONSTRUCTION_NOTE: "On-chip firmware arbitration."}),
    ],
)
def test_a_chart_with_another_band_is_refused(board, panel_id, changes):
    dashboard = json.loads(Path(f"grafana/dashboards/{board}.json").read_text())
    panel = next(panel for panel in _iter_panels(dashboard) if panel.get("id") == panel_id)
    assert not _band_errors(panel)
    text = json.dumps(panel, ensure_ascii=False)
    for old, new in changes.items():
        assert old in text
        text = text.replace(old, new)
    assert _band_errors(json.loads(text))
