"""The observation spool's payload keys equal what fn_record_observational_source_event admits, kind by kind.

The spool (VERDIFY_OBSERVATION_SPOOL_ENABLED, on in production) drains FIFO and acknowledges a row only after the
function accepts it, and the function refuses any key outside its pinned list for the kind. One unknown key, NULL
included, therefore stops every spooled observation (DISPATCHER-01). No database: the allowed lists are read from the
schema that production has, the payloads from the ingestor's source and the Diagnostics model.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from campaign_schema import FIXTURE

from verdify_schemas.telemetry import Diagnostics

ROOT = Path(__file__).resolve().parents[1]
DEFINITION = "CREATE FUNCTION public.fn_record_observational_source_event("
DIAGNOSTICS_EXCLUDED = {"ts", "greenhouse_id"}  # ingestor.py: diag.model_dump(mode="json", exclude=...)
# Readings of the old mode logic (#2188). The function still admits them, nobody sends them, and their columns stay NULL.
DIAGNOSTICS_RETIRED = {
    "relief_cycle_count",
    "vent_latch_timer_s",
    "sealed_timer_s",
    "vpd_watch_timer_s",
    "mist_backoff_timer_s",
    "vent_mist_assist_active",
}


def definition() -> str:
    return FIXTURE.read_text().split(DEFINITION, 1)[1].split("\nALTER FUNCTION ", 1)[0]


def allowed_by_kind() -> dict[str, set[str]]:
    kinds = re.findall(r"WHEN '([a-z0-9_]+)' THEN target_table:=.*?allowed:=ARRAY\[(.*?)\]", definition(), re.S)
    return {kind: set(re.findall(r"'([a-z0-9_]+)'", items)) for kind, items in kinds}


def spooled_literal_keys() -> dict[str, set[str]]:
    """Keys of every ("kind", {...}) payload literal in ingestor/ingestor.py."""
    tree = ast.parse((ROOT / "ingestor/ingestor.py").read_text())
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Tuple)
            and len(node.elts) == 2
            and isinstance(node.elts[0], ast.Constant)
            and isinstance(node.elts[0].value, str)
            and isinstance(node.elts[1], ast.Dict)
            and all(isinstance(key, ast.Constant) for key in node.elts[1].keys)
        ):
            found.setdefault(node.elts[0].value, set()).update(key.value for key in node.elts[1].keys)
    return found


def test_the_function_admits_the_five_kinds():
    assert set(allowed_by_kind()) == {"system_state", "override", "setpoint_observed", "esp32_log", "diagnostics"}


def test_diagnostics_spools_exactly_the_admitted_keys():
    """Every Diagnostics field is dumped, NULL included, so the model and the list must be equal, retired readings aside."""
    sent = set(Diagnostics.model_fields) - DIAGNOSTICS_EXCLUDED
    assert not sent & DIAGNOSTICS_RETIRED
    assert sent | DIAGNOSTICS_RETIRED == allowed_by_kind()["diagnostics"]
    # A row without the retired keys is accepted only while the function asks for no diagnostics key.
    assert re.search(r"WHEN 'diagnostics' THEN .*?required:=ARRAY\[(.*?)\]", definition(), re.S)[1] == ""
    source = (ROOT / "ingestor/ingestor.py").read_text()
    assert 'diag.model_dump(mode="json", exclude={"ts", "greenhouse_id"})' in source


def test_every_hand_built_payload_spools_exactly_the_admitted_keys():
    allowed = allowed_by_kind()
    literals = spooled_literal_keys()
    for kind in ("system_state", "override", "setpoint_observed", "esp32_log"):
        assert literals.get(kind) == allowed[kind], kind
