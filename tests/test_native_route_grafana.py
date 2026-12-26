"""The panels of the planning-quality dashboard."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "grafana/dashboards/site-evidence-planning-quality.json"


def test_the_measured_routes_never_show_a_missing_value_as_zero():
    panels = {p["id"]: p for p in json.loads(DASHBOARD.read_text())["panels"]}
    for panel in (panels[21], panels[22]):
        assert panel["fieldConfig"]["defaults"]["noValue"] == "Unavailable"
        assert "physical" in panel["description"] and "nulls are never zero" in panel["description"]


def test_decision_panels_do_not_overlap_and_use_the_dedicated_product_datasource():
    panels = json.loads(DASHBOARD.read_text())["panels"]
    for i, a in enumerate(panels):
        assert a["datasource"]["uid"] == "verdify-tsdb"
        x = a["gridPos"]
        for b in panels[i + 1 :]:
            y = b["gridPos"]
            assert (
                x["x"] + x["w"] <= y["x"]
                or y["x"] + y["w"] <= x["x"]
                or x["y"] + x["h"] <= y["y"]
                or y["y"] + y["h"] <= x["y"]
            ), f"overlapping panels {a['id']}/{b['id']}"
