"""Keep numeric Grafana stat mappings aligned with controller publications."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_controller_state_mappings():
    header = (ROOT / "firmware/lib/greenhouse_types.h").read_text()

    def names(array):
        body = header.split(f"{array}[] = {{", 1)[1].split("}", 1)[0]
        return set(re.findall(r'"([A-Z0-9_]+)"', body))

    modes = names("MODE_NAMES")
    # controls.yaml publishes the stage suffix while SEALED_MIST is active.
    stages = {f"SEALED_MIST_{stage}" for stage in names("MIST_NAMES")}
    for dashboard, panel_id in (
        ("dashboards/site-home", 118),
        ("dashboards/site-evidence-operations", 4),
        ("dashboards/site-intelligence-data", 102),
        ("provisioning/dashboards/json/hydroponics", 903),
    ):
        panels = json.loads((ROOT / f"grafana/{dashboard}.json").read_text())["panels"]
        panel = next(p for p in panels if p.get("id") == panel_id)
        sql = panel["targets"][0]["rawSql"]
        rows = re.findall(r"\('([A-Z0-9_]+)', (\d+)\)", sql)
        assert {name for name, _ in rows} == modes | stages, dashboard
        assert len(rows) == len({code for _, code in rows}) == len(modes | stages)
        options = panel["fieldConfig"]["defaults"]["mappings"][0]["options"]
        assert {key: value["text"] for key, value in options.items()} == {
            "-1": "STALE",
            "0": "UNKNOWN",
            **{code: name for name, code in rows},
        }, dashboard
