"""The light sum of a day (DLI) is served with its reason when there is none, never as the old proxy's number."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _dashboard_panels():
    for path in sorted((ROOT / "grafana").rglob("*.json")):
        data = json.loads(path.read_text())
        stack = list(data.get("panels", []))
        while stack:
            panel = stack.pop()
            stack.extend(panel.get("panels", []))
            yield path, panel


def test_mcp_uses_the_typed_unavailable_contract():
    mcp = (ROOT / "mcp/server.py").read_text()
    outcome = mcp.split("async def outcome_kpi", 1)[1].split("async def equipment_state", 1)[0]
    assert "FROM v_dli_daily" in outcome
    assert 'dli="unavailable"' in outcome
    assert "dli=dli_evidence" in outcome
    assert 'dli={"sensor_mol_m2_d"' not in outcome
    assert "dli_final" not in outcome


def test_firmware_publishes_unavailable_but_accumulates_real_elapsed_time():
    controls = (ROOT / "firmware/greenhouse/controls.yaml").read_text()
    dli_block = controls.split("/*** B5 — forensic DLI proxy accumulation", 1)[1].split("/*** B6", 1)[0]
    assert "dli_dt_s = raw_dt_ms > 0" in dli_block
    assert "(float)raw_dt_ms / 1000.0f" in dli_block
    assert "elapsed_intervals(now_ms, last_ms)" in controls
    logic = (ROOT / "firmware/lib/greenhouse_logic.h").read_text()
    assert "now_ms < previous_ms" in logic
    assert "? 0U" in logic
    assert "5.0f" not in dli_block

    sensors = (ROOT / "firmware/greenhouse/sensors.yaml").read_text()
    assert "interior_dli_evidence(id(dli_accumulator)).value_mol_m2_day" in sensors
    for entity in (
        "dli_availability",
        "dli_unavailable_reason",
        "dli_provenance",
        "dli_validity_revision",
        "dli_valid_from",
        "dli_valid_to",
    ):
        assert f"id: {entity}" in sensors


def test_all_dli_dashboard_queries_report_unavailable_without_proxy_laundering():
    found = 0
    forbidden = (
        "max(dli_today)",
        "dli_today as",
        "dli_final as",
        "estimated_plant_dli as",
        "sensor_dli as",
        "* 3.2",
        "* 3.5",
    )
    for path, panel in _dashboard_panels():
        title = str(panel.get("title", ""))
        if "dli" not in title.lower():
            continue
        found += 1
        assert "unavailable" in (title + " " + str(panel.get("description", ""))).lower(), path
        queries = "\n".join(
            str(target.get("rawSql", "")) for target in panel.get("targets", []) if isinstance(target, dict)
        ).lower()
        if panel["type"] == "timeseries":
            # A chart over time draws numbers only: a text leaves it with "Data is missing a number field".
            # mv_daily_kpi.dli is v_dli_daily's figure, and NULL on a day without one.
            assert "dli as " in queries and "from mv_daily_kpi" in queries and "dli is not null" in queries, path
            assert "::text" not in queries, (path, title)
        else:
            assert "v_dli_current" in queries or "v_dli_daily" in queries, (path, title)
            assert "unavailable_reason" in queries, (path, title)
        for token in forbidden:
            assert token not in queries, (path, title, token)
    assert found >= 6
