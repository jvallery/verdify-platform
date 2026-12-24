"""Fail-closed delivery contract for the oversized Grafana dashboard ConfigMaps."""

import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GENERATED = ROOT / "deploy/k8s/components/grafana/generated"


def _sync_option(bucket: int) -> str:
    document = yaml.safe_load((GENERATED / f"dashboards-cm-{bucket}.yaml").read_text())
    return document["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]


def test_changed_oversized_buckets_use_in_place_replace_without_force():
    # These ConfigMaps exceed the client-side last-applied annotation limit and
    # their changed data keys conflict under SSA. Argo's Replace option uses
    # kubectl replace for an existing object; Force must remain absent so the
    # ConfigMap is updated in place rather than deleted and recreated.
    assert _sync_option(0) == "Replace=true"
    assert _sync_option(1) == "Replace=true"


def test_the_older_dashboards_keep_the_ssa_contract():
    assert _sync_option(3) == "ServerSideApply=true"


def _panels(panels):
    for panel in panels:
        yield panel
        yield from _panels(panel.get("panels", []))


@pytest.mark.parametrize("path", sorted((ROOT / "grafana").rglob("*.json")), ids=lambda path: path.name)
def test_no_panel_number_is_used_twice(path):
    # A link to one panel and a render of it name the number: with two of them Grafana takes either.
    board = json.loads(path.read_text())
    if not isinstance(board, dict) or "panels" not in board:
        pytest.skip("not a dashboard")
    numbers = [panel["id"] for panel in _panels(board["panels"]) if "id" in panel]
    assert sorted(numbers) == sorted(set(numbers))
