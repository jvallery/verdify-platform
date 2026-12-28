"""Climate refactor package 1.5: the host accepts and stores what the phase 2 firmware publishes, before the flash.

``relay_counters`` (one JSON object of lifetime counters) is validated and stored as a ``system_state`` row;
``outdoor_source`` and the new ``mode_reason`` values are stored as they come; ``band_source`` takes ``corridor``; and
the controller's SENSOR_FAULT state opens a critical ``sensor_fault`` alert after two minutes. Phase 3: the law's
state record (every receipt), drying meter and constants hash are validated and stored, and a constants hash other
than the host's opens an info alert. No database.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestor"))
for key, value in {
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_NAME": "test",
}.items():
    os.environ.setdefault(key, value)

import ingestor  # noqa: E402
from verdify_schemas.alerts import AlertEnvelope  # noqa: E402

LAW_STATE = {
    "v": 1,
    "l": 0x41,
    "o": 0x104,
    "dr": "none",
    "e": 0.412,
    "lim": 0.7,
    "br": 0,
    "b": [62.5, 72.5, 0.76, 1.19],
}
METER = {"v": 1, "s": 5400, "g": 1830, "wh": 2900, "rw": 600}
COUNTERS = {"v": 1, "h1": 120, "h2": 40, "f1": 300, "f2": 12, "fg": 900, "vt": 77, "f1s": 86400, "f2s": 3600}


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch):
    monkeypatch.setattr(ingestor.shared, "transport_generation", 0)
    monkeypatch.setattr(ingestor, "_observation_spool_enabled", lambda: False)
    monkeypatch.setattr(ingestor.state, "system", {})
    monkeypatch.setattr(ingestor.state, "climate", {})
    monkeypatch.setattr(ingestor.state, "diagnostics", {})
    monkeypatch.setattr(ingestor.state, "pending_states", [])
    monkeypatch.setattr(ingestor.state, "key_to_object_id", {})
    monkeypatch.setattr(ingestor.state, "key_to_type", {})
    monkeypatch.setattr(ingestor.shared, "payload_rejected_since", {})


def observe(object_id, value):
    ingestor.state.key_to_object_id[1] = object_id
    ingestor.state.key_to_type[1] = "text"
    ingestor.on_state_change(SimpleNamespace(key=1, state=value))


COUNTERS_V2 = {**COUNTERS, "v": 2, "h1s": 700000, "h2s": 9000, "fgs": 54000, "vts": 120000}


def test_both_versions_of_the_relay_counters_are_stored_as_they_were_sent():
    observe("relay_counters", json.dumps(COUNTERS))
    observe("relay_counters", json.dumps(COUNTERS_V2))
    assert [json.loads(value) for _, value in ingestor.state.pending_states] == [COUNTERS, COUNTERS_V2]


def test_relay_counters_are_stored_as_one_validated_system_state_row():
    observe("relay_counters", json.dumps(COUNTERS))
    assert len(ingestor.state.pending_states) == 1
    entity, value = ingestor.state.pending_states[0]
    assert entity == "relay_counters" and json.loads(value) == COUNTERS
    # The same counters again are no new row; a step back after a restart is stored as it comes.
    observe("relay_counters", json.dumps(COUNTERS, indent=1))
    observe("relay_counters", json.dumps({**COUNTERS, "h1": 119}))
    assert [json.loads(value)["h1"] for _, value in ingestor.state.pending_states] == [120, 119]


@pytest.mark.parametrize(
    "payload",
    [
        {**COUNTERS, "v": 2},  # version 2 without its four new fields
        {**COUNTERS_V2, "v": 1},  # version 1 with them
        {**COUNTERS_V2, "v": 3},
        {key: value for key, value in COUNTERS_V2.items() if key != "vts"},
        {key: value for key, value in COUNTERS.items() if key != "f2s"},
        {**COUNTERS, "h1": -1},
        {**COUNTERS, "h1": 1.5},
        {**COUNTERS, "vt": 2**32},
        {**COUNTERS, "extra": 1},
        [1, 2, 3],
    ],
)
def test_a_relay_counter_payload_outside_its_contract_is_dropped(payload):
    observe("relay_counters", json.dumps(payload))
    observe("relay_counters", "not json")
    assert ingestor.state.pending_states == []
    assert "relay_counters" not in ingestor.state.system


@pytest.mark.parametrize(
    ("object_id", "value", "entity"),
    [
        ("outdoor_source", "intake", "outdoor_source"),
        ("outdoor_source", "none", "outdoor_source"),
        ("mode_reason", "sensor_fault", "mode_reason"),
        ("greenhouse_state", "SENSOR_FAULT", "greenhouse_state"),
    ],
)
def test_the_phase_2_text_values_are_stored(object_id, value, entity):
    observe(object_id, value)
    assert ingestor.state.pending_states == [(entity, value)]


def test_band_source_takes_the_corridor():
    observe("band_source", "corridor")
    assert ingestor.state.diagnostics["band_source"] == "corridor"


@pytest.mark.parametrize(
    ("object_id", "kind", "value"),
    [
        *((timer, "sensor", 0.0) for timer in ("relief_cycle_count", "vent_latch_timer_s", "sealed_timer_s")),
        *((timer, "sensor", 0.0) for timer in ("vpd_watch_timer_s", "mist_backoff_timer_s", "vent_mist_assist_active")),
        ("policy_identity", "text", "none"),
        ("policy_engine_active", "binary", False),
        ("co___ppm_", "sensor", 3100.0),
        ("co__plausible", "sensor", 1.0),
    ],
)
def test_what_only_an_older_controller_publishes_is_dropped_without_a_word(object_id, kind, value, caplog):
    """The host changes before the controller (#2188, #2365), and the older firmware can come back."""
    ingestor.state.key_to_object_id[1] = object_id
    ingestor.state.key_to_type[1] = kind
    ingestor.on_state_change(SimpleNamespace(key=1, state=value))
    stored = (ingestor.state.climate, ingestor.state.diagnostics, ingestor.state.pending_states)
    assert (stored, caplog.records) == (({}, {}, []), [])


# ── phase 3: the law's state record, drying meter and constants hash ─────


def test_the_law_state_is_stored_on_every_receipt_as_its_heartbeat():
    for _ in range(3):
        observe("climate_law_state", json.dumps(LAW_STATE))
    assert len(ingestor.state.pending_states) == 3
    assert {entity for entity, _ in ingestor.state.pending_states} == {"climate_law_state"}
    assert json.loads(ingestor.state.pending_states[0][1]) == LAW_STATE


@pytest.mark.parametrize(
    "state",
    [
        {**LAW_STATE, "dr": "a_reason_this_host_does_not_know"},
        {**LAW_STATE, "e": None, "dr": "no_outdoor"},
        {**LAW_STATE, "e": 1000000000, "lim": 0, "br": 1},
    ],
)
def test_the_law_state_keeps_an_unknown_reason_and_a_missing_cost(state):
    observe("climate_law_state", json.dumps(state))
    assert json.loads(ingestor.state.pending_states[0][1]) == state


@pytest.mark.parametrize(
    "state",
    [
        {**LAW_STATE, "v": 2},
        {key: value for key, value in LAW_STATE.items() if key != "b"},
        {**LAW_STATE, "b": [62.5, 72.5, 0.76]},
        {**LAW_STATE, "br": 2},
        {**LAW_STATE, "l": -1},
        {**LAW_STATE, "e": -0.1},
        {**LAW_STATE, "dr": ""},
        {**LAW_STATE, "extra": 1},
    ],
)
def test_a_law_state_that_is_not_version_1_is_dropped(state):
    observe("climate_law_state", json.dumps(state))
    observe("climate_law_state", '{"v":1,"e":NaN}')
    assert ingestor.state.pending_states == []


def test_the_drying_meter_is_stored_on_change_and_a_bad_one_dropped():
    observe("climate_drying_meter", json.dumps(METER))
    observe("climate_drying_meter", json.dumps(METER))
    observe("climate_drying_meter", json.dumps({**METER, "v": 2}))
    observe("climate_drying_meter", json.dumps({**METER, "g": 1.5}))
    observe("climate_drying_meter", json.dumps({**METER, "s": 5100}))  # a restart stepped it back
    assert [json.loads(value)["s"] for _, value in ingestor.state.pending_states] == [5400, 5100]


def test_the_relay_chips_are_stored_on_every_receipt_and_a_bad_one_dropped():
    good = {"v": 1, "down": ["0x25"], "failed_passes": [0, 31]}
    observe("relay_chips", json.dumps(good))
    observe("relay_chips", json.dumps(good))
    observe("relay_chips", json.dumps({**good, "down": ["0x24"]}))
    observe("relay_chips", json.dumps({**good, "failed_passes": [0]}))
    assert [(entity, json.loads(value)) for entity, value in ingestor.state.pending_states] == [
        ("relay_chips", good)
    ] * 2


def test_the_constants_hash_is_stored_and_a_malformed_one_dropped():
    observe("climate_law_constants", "AB" * 32)
    observe("climate_law_constants", "ab" * 31)
    observe("climate_law_constants", " " + "ab" * 32 + "\n")
    assert ingestor.state.pending_states == [("climate_law_constants", "ab" * 32)]


# ── the sensor_fault alert ──────────────────────────────────────────────────

NAMES = {
    "_IRR_NEWEST_STATE_WINDOW",
    "SENSOR_FAULT_ALERT_AFTER_S",
    "_SENSOR_FAULT_RELAYS",
    "_SENSOR_FAULT_SQL",
    "_sensor_fault_alert",
    "_LAW_CONSTANTS_SQL",
    "_law_constants_alert",
    "PAYLOAD_REJECTED_ALERT_AFTER_S",
    "_payload_rejected_alerts",
}


def _alert_fn():
    source = ast.parse((ROOT / "ingestor/tasks/alerts.py").read_text())
    body = [
        node
        for node in source.body
        if (isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name in NAMES)
        or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in NAMES for t in node.targets))
    ]
    assert len(body) == len(NAMES)
    ns: dict = {"Mapping": Mapping, "datetime": datetime}
    exec(compile(ast.Module(body=body, type_ignores=[]), "owning-sensor-fault", "exec"), ns)  # noqa: S102
    return ns


class Conn:
    def __init__(self, row):
        self.row, self.calls = row, []

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return self.row


def test_sensor_fault_opens_a_critical_alert_naming_the_outdoor_source_and_the_relays():
    ns = _alert_fn()
    since = datetime(2026, 11, 16, 5, 0, tzinfo=UTC)
    row = {"since": since, "mode_reason": "sensor_fault", "outdoor_source": "station", "relays_on": ["heat1"]}
    conn = Conn(row)
    alert = asyncio.run(ns["_sensor_fault_alert"](conn))
    assert conn.calls[0][1] == (120, ["vent", "fan1", "fan2", "heat1", "heat2"])
    assert "'SENSOR_FAULT'" in conn.calls[0][0] and "make_interval(secs => $1)" in conn.calls[0][0]
    assert (alert["alert_type"], alert["severity"]) == ("sensor_fault", "critical")
    assert alert["message"].endswith("(outdoor source station; on: heat1)")
    assert alert["details"]["relays_on"] == ["heat1"] and alert["details"]["outdoor_source"] == "station"
    envelope = AlertEnvelope.model_validate(alert)
    assert envelope.alert_type == "sensor_fault"
    blind = asyncio.run(ns["_sensor_fault_alert"](Conn({**row, "outdoor_source": None, "relays_on": []})))
    assert blind["message"].endswith("(outdoor source unknown; on: nothing)")
    assert asyncio.run(ns["_sensor_fault_alert"](Conn(None))) is None


def test_a_constants_hash_other_than_the_host_s_opens_an_info_alert():
    ns = _alert_fn()
    at = datetime(2026, 11, 16, 5, 0, tzinfo=UTC)
    assert asyncio.run(ns["_law_constants_alert"](Conn(None), "b" * 64)) is None
    assert asyncio.run(ns["_law_constants_alert"](Conn({"value": "b" * 64, "ts": at}), "b" * 64)) is None
    alert = asyncio.run(ns["_law_constants_alert"](Conn({"value": "a" * 64, "ts": at}), "b" * 64))
    assert (alert["alert_type"], alert["severity"]) == ("law_constants_mismatch", "info")
    assert alert["details"] == {"reported": "a" * 64, "expected": "b" * 64, "reported_at": at.isoformat()}
    assert AlertEnvelope.model_validate(alert).alert_type == "law_constants_mismatch"


@pytest.mark.parametrize(("entity", "value"), [("outdoor_source", "station"), ("gl_light_source", "house")])
def test_a_source_is_stored_on_every_receipt_so_its_age_is_known(entity, value):
    for _ in range(2):
        observe(entity, value)
    assert ingestor.state.pending_states == [(entity, value)] * 2


def test_the_sensor_fault_run_starts_at_its_first_row_so_a_restart_does_not_reopen_it():
    sql = _alert_fn()["_SENSOR_FAULT_SQL"]
    assert "min(f.ts)" in sql and "o.value <> 'SENSOR_FAULT'" in sql
    assert "newest.value = 'SENSOR_FAULT' AND s.ts <= now() - make_interval(secs => $1)" in sql


def test_the_constants_hash_is_stored_on_every_receipt_and_read_only_while_recent():
    for _ in range(2):
        observe("climate_law_constants", "a" * 64)
    assert ingestor.state.pending_states == [("climate_law_constants", "a" * 64)] * 2
    assert "interval '2 hours'" in _alert_fn()["_LAW_CONSTANTS_SQL"]


def test_a_payload_rejected_for_ten_minutes_opens_a_warning_and_an_accepted_one_clears_it(caplog):
    with caplog.at_level("DEBUG", logger=ingestor.log.name):
        for _ in range(3):
            observe("climate_law_state", '{"v":1,"l":"nan"}')
    assert ingestor.state.pending_states == []
    assert [r.levelname for r in caplog.records if "payload rejected" in r.getMessage()] == [
        "WARNING",
        "DEBUG",
        "DEBUG",
    ]
    since, count = ingestor.shared.payload_rejected_since["climate_law_state"]
    assert count == 3
    alerts = _alert_fn()["_payload_rejected_alerts"]
    assert alerts(ingestor.shared.payload_rejected_since, since + timedelta(seconds=599)) == []
    (alert,) = alerts(ingestor.shared.payload_rejected_since, since + timedelta(seconds=600))
    assert (alert["alert_type"], alert["severity"], alert["details"]["rejections"]) == (
        "payload_rejected",
        "warning",
        3,
    )
    assert AlertEnvelope.model_validate(alert).alert_type == "payload_rejected"
    observe("climate_law_state", json.dumps(LAW_STATE))
    assert "climate_law_state" not in ingestor.shared.payload_rejected_since


# ── the law lane's real payloads (its native test's output, copied from the lane contract) ──────────

SAMPLES = ROOT / "tests/fixtures/climate_law_samples"


@pytest.mark.parametrize(
    "path",
    sorted(SAMPLES.glob("climate_law_state.*.json")) + [SAMPLES / "climate_drying_meter.json"],
    ids=lambda p: p.stem,
)
def test_every_sample_payload_of_the_law_is_validated_and_stored(path):
    entity = path.name.split(".")[0]
    raw = path.read_text().strip()
    observe(entity, raw)
    assert ingestor.state.pending_states and ingestor.state.pending_states[-1][0] == entity, path.name
    assert json.loads(ingestor.state.pending_states[-1][1]) == json.loads(raw)
    assert entity not in ingestor.shared.payload_rejected_since


def test_the_sample_constants_hash_is_stored():
    raw = (SAMPLES / "climate_law_constants.txt").read_text()
    observe("climate_law_constants", raw)
    assert ingestor.state.pending_states == [("climate_law_constants", raw.strip())]
