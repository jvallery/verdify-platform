"""Home Assistant keeps only occupancy and Lutron readback.

Covers the platform-side trim of irrigation design §7 (HA-04, HA-06 to HA-09,
HA-11, HA-12) without live services:

- ``ha_sensor_sync`` requests only the Lutron lights and
  the Frigate occupancy sensor;
- the occupancy latch on a fake clock: every ON poll re-extends it, the visit is
  capped 60 min after the ON edge, OFF and an unavailable HA both end the hold
  15 min after the last ON poll (#1370);
- the controller's grow-light switches record ``grow_light_*_intent`` beside the
  Lutron readback, outside the durable receipt function's stream list;
- source guards: the only HAOS MQTT client is the #1370 Frigate occupancy
  subscriber (no feedback topics), no HA/MQTT discovery flags in the Makefile,
  the completion audit calls ``build_report`` with arguments it still takes, and
  nothing reads the deleted legacy scripts.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import io
import json
import os
import re
import sys
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INGESTOR = REPO_ROOT / "ingestor"
if str(INGESTOR) not in sys.path:
    sys.path.insert(0, str(INGESTOR))
for key, value in {
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "test",
}.items():
    os.environ.setdefault(key, value)

import entity_map  # noqa: E402
import occupancy  # noqa: E402
from tasks import _common as tasks_common  # noqa: E402
from tasks import ha  # noqa: E402

import ingestor  # noqa: E402

OCCUPANCY_SENSOR = "binary_sensor.greenhouse_zone_person_occupancy"
T0 = datetime(2026, 11, 2, 15, 0, tzinfo=UTC)


# ── Fake clock, database and Home Assistant ─────────────────────────────────


class _Clock:
    now = T0


class _FakeDatetime(datetime):
    """``datetime.now()`` reads the shared fake clock."""

    @classmethod
    def now(cls, tz=None):
        return _Clock.now if tz is None else _Clock.now.astimezone(tz)


class _Conn:
    def __init__(self, store: _Store):
        self.store = store

    async def execute(self, sql, *args):
        if "v_runtime_system_state_write" in sql:
            entity, value = args
            self.store.system_state.append((_Clock.now, entity, value))
        elif "v_runtime_equipment_state_write" in sql:
            self.store.equipment.append(tuple(args))
        elif sql.startswith("UPDATE v_runtime_climate_write"):
            self.store.climate_updates.append((sql, args))
        elif "INSERT INTO alert_log" in sql:
            assert "WHERE NOT EXISTS" in sql
            if not any(row["open"] for row in self.store.alerts):
                self.store.alerts.append({"type": args[0], "severity": args[1], "details": args[6], "open": True})
        elif "UPDATE alert_log" in sql:
            assert "alert_type = 'home_assistant_refused'" in sql and args == (ha.HA_REFUSED_SENSOR,)
            for row in self.store.alerts:
                row["open"] = False
        else:
            raise AssertionError(f"unexpected write: {sql}")
        return "INSERT 0 1"

    async def executemany(self, sql, rows):
        assert "INSERT INTO v_runtime_equipment_state_write" in sql
        self.store.equipment.extend(tuple(row) for row in rows)

    async def fetch(self, sql, *args):
        assert "FROM system_state" in sql
        wanted = set(args[0])
        latest: dict[str, str] = {}
        for _ts, entity, value in self.store.system_state:
            if entity in wanted:
                latest[entity] = value
        return [{"entity": entity, "value": value} for entity, value in latest.items()]

    async def fetchval(self, sql, *args):
        assert "FROM climate" in sql
        return _Clock.now


class _Store:
    def __init__(self):
        self.system_state: list[tuple[datetime, str, str]] = []
        self.equipment: list[tuple] = []
        self.climate_updates: list[tuple] = []
        self.alerts: list[dict] = []
        self.conn = _Conn(self)

    def acquire(self):
        return self

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False

    def effective_at(self, at: datetime) -> bool:
        state: dict[str, str] = {}
        for ts, entity, value in self.system_state:
            if ts <= at:
                state[entity] = value
        return occupancy._effective_occupancy_from_state(state, at)


class _HomeAssistant:
    def __init__(self):
        self.states: dict[str, dict] = {}
        self.requests: list[list[str]] = []

    def fetch(self, _token, entity_ids):
        self.requests.append(list(entity_ids))
        return {eid: payload for eid, payload in self.states.items() if eid in entity_ids}


def _occupancy_payload(state: str, last_changed: datetime | None) -> dict:
    payload = {"entity_id": OCCUPANCY_SENSOR, "state": state, "attributes": {}}
    if last_changed is not None:
        payload["last_changed"] = last_changed.isoformat()
    return payload


@pytest.fixture
def env(monkeypatch, tmp_path):
    store = _Store()
    home_assistant = _HomeAssistant()
    pushes: list[tuple[datetime, bool]] = []

    async def fake_push(occupied, _source):
        pushes.append((_Clock.now, occupied))
        return 1

    _Clock.now = T0
    monkeypatch.setattr(ha, "_load_token", lambda _path: "token")
    monkeypatch.setattr(ha, "_fetch_ha_batch", home_assistant.fetch)
    monkeypatch.setattr(ha, "_HA_STATE_FILE", tmp_path / "ha-sensor-sync-state.json")
    monkeypatch.setattr(ha, "_ha_prev_state", {})
    monkeypatch.setattr(ha, "_ha_refused", None)
    monkeypatch.setattr(ha, "_ha_token_tries", 0)
    monkeypatch.setattr(ha, "_ha_alert_maybe_open", True)
    monkeypatch.setattr(ha, "datetime", _FakeDatetime)
    monkeypatch.setattr(occupancy, "datetime", _FakeDatetime)
    monkeypatch.setattr(occupancy, "push_occupancy_to_esp32", fake_push)
    return SimpleNamespace(store=store, ha=home_assistant, pushes=pushes)


def _poll(env, minute: int, occupancy_payload: dict | None) -> None:
    _Clock.now = T0 + timedelta(minutes=minute)
    env.ha.states = {} if occupancy_payload is None else {OCCUPANCY_SENSOR: occupancy_payload}
    asyncio.run(ha.ha_sensor_sync(env.store))


def _occupied_minutes(env, until_minute: int) -> list[int]:
    return [m for m in range(until_minute + 1) if env.store.effective_at(T0 + timedelta(minutes=m))]


# ── Polled entities ─────────────────────────────────────────────────────────


def test_ha_sensor_sync_requests_only_lights_and_occupancy(env):
    _poll(env, 0, None)

    (requested,) = env.ha.requests
    assert requested == [
        "switch.greenhouse_main",
        "switch.greenhouse_grow",
        OCCUPANCY_SENSOR,
    ]
    assert set(requested) == set(ha._LIGHT_ENTITIES) | set(ha._OCCUPANCY_ENTITIES)
    for removed in ("_TEMPEST_MAP", "_CENTER_FEEDBACK_MAP", "_HA_SWITCHES", "tempest_sync"):
        assert not hasattr(ha, removed), removed


def test_cached_ha_hydro_read_cannot_overwrite_direct_meter_data(env):
    env.ha.states = {
        "sensor.greenhouse_hydroponic_ph_corrected": {"entity_id": "x", "state": "5.9"},
        "switch.greenhouse_main": {"entity_id": "switch.greenhouse_main", "state": "off"},
    }
    asyncio.run(ha.ha_sensor_sync(env.store))

    assert env.store.climate_updates == []
    assert env.store.equipment == [(T0, "grow_light_main", False)]
    assert "sensor.greenhouse_hydroponic_ph_corrected" not in env.ha.requests[0]


@pytest.mark.parametrize("contents", [b'{"occupancy_', b"[]", b"\xff"])
def test_unreadable_state_cache_recovers_lights_and_occupancy(env, contents, caplog):
    ha._HA_STATE_FILE.write_bytes(contents)
    env.ha.states = {
        OCCUPANCY_SENSOR: _occupancy_payload("on", T0),
        "switch.greenhouse_main": {"entity_id": "switch.greenhouse_main", "state": "on"},
    }

    asyncio.run(ha.ha_sensor_sync(env.store))

    assert env.store.equipment == [(T0, "grow_light_main", True)]
    assert env.store.effective_at(T0)
    assert "HA state cache unreadable" in caplog.text
    assert json.loads(ha._HA_STATE_FILE.read_text()) == {
        "occupancy_occupancy": "occupied",
        "switch.greenhouse_main": True,
    }


def test_state_cache_replacement_failure_preserves_previous_file(env, monkeypatch):
    previous = {"switch.greenhouse_main": False}
    new = {"switch.greenhouse_main": True}
    ha._HA_STATE_FILE.write_text(json.dumps(previous))

    def fail_replace(source, destination):
        assert source.parent == destination.parent
        assert json.loads(source.read_text()) == new
        assert json.loads(destination.read_text()) == previous
        raise OSError("replacement failed")

    with monkeypatch.context() as patch:
        patch.setattr(ha.os, "replace", fail_replace)
        with pytest.raises(OSError, match="replacement failed"):
            ha._save_ha_state(new)

    assert json.loads(ha._HA_STATE_FILE.read_text()) == previous
    assert list(ha._HA_STATE_FILE.parent.iterdir()) == [ha._HA_STATE_FILE]
    ha._save_ha_state(new)
    assert json.loads(ha._HA_STATE_FILE.read_text()) == new


@pytest.mark.parametrize("age_seconds", [None, 3600, 301, -60])
@pytest.mark.parametrize("flow", [0.0, 1.0])
def test_stale_or_missing_flow_changes_neither_equipment_nor_leak_dwell(env, monkeypatch, age_seconds, flow):
    sample = None if age_seconds is None else {"ts": T0 - timedelta(seconds=age_seconds), "flow_gpm": flow}
    monkeypatch.setattr(env.store.conn, "fetchrow", AsyncMock(return_value=sample), raising=False)
    execute = AsyncMock()
    fetchval = AsyncMock()
    monkeypatch.setattr(env.store.conn, "execute", execute)
    monkeypatch.setattr(env.store.conn, "fetchval", fetchval)
    monkeypatch.setattr(ha, "_leak_counter", 7)
    monkeypatch.setattr(ha, "_leak_state", True)

    asyncio.run(ha.water_flowing_sync(env.store))

    execute.assert_not_awaited()
    fetchval.assert_not_awaited()
    assert ha._leak_counter == 7
    assert ha._leak_state is True


@pytest.mark.parametrize("flow", [0.0, 1.0])
def test_fresh_flow_still_updates_equipment_and_leak_dwell(env, monkeypatch, flow):
    sample = {"ts": T0 - timedelta(seconds=30), "flow_gpm": flow}
    monkeypatch.setattr(env.store.conn, "fetchrow", AsyncMock(return_value=sample), raising=False)
    monkeypatch.setattr(env.store.conn, "fetchval", AsyncMock(return_value=None))
    execute = AsyncMock()
    monkeypatch.setattr(env.store.conn, "execute", execute)
    monkeypatch.setattr(ha, "_leak_counter", ha.LEAK_DWELL_TICKS - 1)
    monkeypatch.setattr(ha, "_leak_state", False)

    asyncio.run(ha.water_flowing_sync(env.store))

    assert execute.await_count == 2
    assert "'water_flowing'" in execute.await_args_list[0].args[0]
    assert "'leak_detected'" in execute.await_args_list[1].args[0]
    assert [call.args[1] for call in execute.await_args_list] == [bool(flow), bool(flow)]
    assert ha._leak_counter == (ha.LEAK_DWELL_TICKS if flow else 0)
    assert ha._leak_state is bool(flow)


# ── Occupancy on a fake clock ───────────────────────────────────────────────


def test_forty_minute_visit_stays_occupied_until_fifteen_minutes_after_the_last_on_poll(env):
    for minute in range(0, 41, 5):
        _poll(env, minute, _occupancy_payload("on", T0))
    # #1370: OFF no longer cuts the latch short; it runs 15 min past the last
    # sighting (the ON poll at minute 40), so the lights go back at minute 55.
    for minute in (45, 50, 55):
        _poll(env, minute, _occupancy_payload("off", T0 + timedelta(minutes=44)))

    assert _occupied_minutes(env, 60) == list(range(55))
    assert env.pushes[-1] == (T0 + timedelta(minutes=55), False)
    # Every ON poll is an observation (re-extends the latch), not only the edge.
    assert [occupied for _ts, occupied in env.pushes] == [True] * 11 + [False]
    sources = {value for _ts, entity, value in env.store.system_state if entity == "occupancy_source"}
    assert sources == {"ha_sensor_sync"}


def test_visit_hold_ends_sixty_minutes_after_the_on_edge(env):
    for minute in range(0, 76, 5):
        _poll(env, minute, _occupancy_payload("on", T0))

    assert _occupied_minutes(env, 80) == list(range(60))
    assert (T0 + timedelta(minutes=60), False) in env.pushes
    reasons = [value for ts, entity, value in env.store.system_state if entity == "occupancy_timeout_reason"]
    assert reasons and set(reasons) == {"stale_detection:ha_sensor_sync"}


@pytest.mark.parametrize("outage", ["request_failed", "entity_unavailable"])
def test_unavailable_home_assistant_ends_the_hold_fifteen_minutes_after_the_last_on_poll(env, outage):
    for minute in (0, 5, 10):
        _poll(env, minute, _occupancy_payload("on", T0))
    unavailable = None if outage == "request_failed" else _occupancy_payload("unavailable", T0 + timedelta(minutes=12))
    for minute in (15, 20, 25, 30):
        _poll(env, minute, unavailable)

    assert _occupied_minutes(env, 35) == list(range(25))
    assert env.pushes[-1] == (T0 + timedelta(minutes=25), False)
    assert ("occupancy_timeout_reason", "expired:ha_sensor_sync") in {
        (entity, value) for _ts, entity, value in env.store.system_state
    }


class _Web:
    """Home Assistant behind ``urlopen``: ``status`` 200 gives every entity as "on"."""

    def __init__(self):
        self.status: int | None = 200
        self.tokens: list[str] = []

    def urlopen(self, request, timeout):
        self.tokens.append(request.get_header("Authorization"))
        if self.status is None:
            raise TimeoutError
        if self.status != 200:
            raise urllib.error.HTTPError(request.full_url, self.status, "refused", {}, io.BytesIO(b""))
        entity_id = request.full_url.rsplit("/", 1)[1]
        payload = {"entity_id": entity_id, "state": "on", "attributes": {}, "last_changed": T0.isoformat()}
        return io.BytesIO(json.dumps(payload).encode())


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_sign_in_is_reported_and_not_repeated_until_the_address_is_blocked(env, monkeypatch, caplog, status):
    web = _Web()
    token = {"value": "first-token"}
    monkeypatch.setattr(ha, "_fetch_ha_batch", tasks_common._fetch_ha_batch)
    monkeypatch.setattr(tasks_common, "HA_URL", "http://home-assistant.invalid")
    monkeypatch.setattr(tasks_common.urllib.request, "urlopen", web.urlopen)
    monkeypatch.setattr(ha, "_load_token", lambda _path: token["value"])
    everything = len(ha._LIGHT_ENTITIES) + len(ha._OCCUPANCY_ENTITIES)

    def poll(minute: int) -> int:
        before = len(web.tokens)
        _poll(env, minute, None)
        return len(web.tokens) - before

    caplog.set_level("DEBUG")
    assert poll(0) == everything and env.store.alerts == []
    web.status = status
    assert poll(5) == 1  # the first refusal ends the round
    assert [poll(minute) for minute in range(10, 65, 5)] == [0] * 11
    (row,) = env.store.alerts
    assert row == {
        "type": "home_assistant_refused",
        "severity": "warning",
        "details": json.dumps({"status_code": status}),
        "open": True,
    }
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and "refused" in r.getMessage()]
    assert len(warnings) == 1 and str(status) in warnings[0]
    # The rounds without a request still end the hold of "occupied", 15 minutes after the last sighting.
    assert _occupied_minutes(env, 60) == list(range(15))

    # Home Assistant blocks an address at the fifth 401: a refused token goes out twice. A blocked address (403) does
    # not count further, so one try an hour finds the end of the block.
    a_day = [poll(minute) for minute in range(65, 1505, 5)]
    assert sum(a_day) == (1 if status == 401 else 24) and len(env.store.alerts) == 1
    web.status, token["value"] = None, "second-token"
    assert poll(1505) == everything and row["open"]  # another token is tried at once; no answer proves nothing
    web.status = 200
    assert poll(1510) == everything and not row["open"]
    # A later refusal of the token that worked counts from the start, and is a new row.
    web.status = status
    assert poll(1515) == 1 and poll(1575) == 1 and len(env.store.alerts) == 2
    assert "first-token" not in caplog.text and "second-token" not in caplog.text


def test_a_round_without_an_answer_leaves_a_line_in_the_log(env, caplog):
    _poll(env, 0, None)
    assert "Home Assistant gave no answer" in caplog.text and env.store.alerts == []
    caplog.clear()
    _poll(env, 5, _occupancy_payload("off", T0))
    assert "Home Assistant gave no answer" not in caplog.text


def test_a_warning_that_cannot_be_stored_does_not_keep_the_house_occupied(env, monkeypatch):
    _poll(env, 0, _occupancy_payload("on", T0))

    def refuse(_token, _entity_ids):
        raise tasks_common.HARefused(401)

    async def fail(_conn, _status):
        raise RuntimeError("no database")

    monkeypatch.setattr(ha, "_fetch_ha_batch", refuse)
    monkeypatch.setattr(ha, "_open_ha_refused_alert", fail)
    for minute in (5, 10, 15):
        _poll(env, minute, None)
    assert _occupied_minutes(env, 30) == list(range(15))


def test_missing_on_edge_latches_once_and_never_holds_indefinitely(env):
    for minute in range(0, 31, 5):
        _poll(env, minute, _occupancy_payload("on", None))

    assert _occupied_minutes(env, 35) == list(range(15))


def test_record_observation_caps_the_latch_at_the_visit_maximum():
    class Conn:
        def __init__(self):
            self.rows = []

        async def execute(self, _sql, *args):
            self.rows.append(args)

    assert occupancy.OCCUPANCY_VISIT_MAX_MIN == 60
    edge = datetime.now(UTC) - timedelta(minutes=50)
    conn = Conn()
    effective, until = asyncio.run(
        occupancy._record_occupancy_observation(conn, True, "test", datetime.now(UTC), visit_started_at=edge)
    )
    assert effective is True
    assert until == edge + timedelta(minutes=60)

    conn = Conn()
    effective, until = asyncio.run(
        occupancy._record_occupancy_observation(
            conn, True, "test", datetime.now(UTC), visit_started_at=datetime.now(UTC) - timedelta(minutes=61)
        )
    )
    assert effective is False
    assert (occupancy.OCCUPANCY_ENTITY, "empty") in conn.rows


# ── Grow lights: controller intent beside the Lutron readback (Q-09) ────────


def test_controller_intent_on_and_lutron_off_store_separate_keys(env, monkeypatch):
    observed_at = T0 + timedelta(seconds=30)
    monkeypatch.setattr(ingestor, "state", ingestor.State())
    monkeypatch.setattr(ingestor.shared, "transport_generation", 3)
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: observed_at)
    monkeypatch.setattr(ingestor, "_fanout_publish", lambda *args: None)
    ingestor.state.key_to_object_id[11] = "grow_light_main"
    ingestor.state.key_to_type[11] = "switch"

    # The ESP32's own grow_light_main switch reports ON (intent), twice.
    ingestor.on_state_change(SimpleNamespace(key=11, state=True))
    ingestor.on_state_change(SimpleNamespace(key=11, state=True))
    # The intent stream never enters the durable receipt queue.
    assert ingestor.state.pending_equipment == []
    assert ingestor.state.pending_ordinary_equipment == [(observed_at, "grow_light_main_intent", True)]
    asyncio.run(ingestor.write_ordinary_equipment_events(env.store))
    assert ingestor.state.pending_ordinary_equipment == []

    # Home Assistant reports the Lutron switch OFF.
    env.ha.states = {"switch.greenhouse_main": {"entity_id": "switch.greenhouse_main", "state": "off"}}
    asyncio.run(ha.ha_sensor_sync(env.store))

    assert env.store.equipment == [
        (observed_at, "grow_light_main_intent", True),
        (T0, "grow_light_main", False),
    ]
    # A switch that does not answer is not a lamp that is off: nothing is stored.
    env.ha.states = {"switch.greenhouse_main": {"entity_id": "switch.greenhouse_main", "state": "unavailable"}}
    asyncio.run(ha.ha_sensor_sync(env.store))
    assert len(env.store.equipment) == 2
    assert entity_map.EQUIPMENT_SWITCH_MAP["grow_light_main"] == "grow_light_main_intent"
    assert entity_map.EQUIPMENT_SWITCH_MAP["grow_light_grow"] == "grow_light_grow_intent"
    assert ha._LIGHT_ENTITIES == {
        "switch.greenhouse_main": "grow_light_main",
        "switch.greenhouse_grow": "grow_light_grow",
    }


_RECEIPT_FUNCTION_DEFINITION = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+public\.fn_record_equipment_state_source_receipt\s*\(",
    re.IGNORECASE,
)


def _migration_order(path: Path) -> tuple[int, str]:
    number, suffix = re.match(r"(\d+)([a-z]*)-", path.name).groups()
    return int(number), suffix


def test_every_mapped_equipment_stream_is_admitted_by_its_write_path():
    """A stream outside the receipt function's list would stall the receipt queue.

    public.fn_record_equipment_state_source_receipt raises on any stream it does
    not list, so every other ESP32 stream must be in that list, and the intent
    streams must go through the ordinary view instead. Only migrations that
    (re)define the function count; a later GRANT or REVOKE on it does not.
    """
    definitions = sorted(
        (
            path
            for path in (REPO_ROOT / "db" / "migrations").glob("*.sql")
            if _RECEIPT_FUNCTION_DEFINITION.search(path.read_text())
        ),
        key=_migration_order,
    )
    assert definitions, "no migration defines public.fn_record_equipment_state_source_receipt"
    sql = definitions[-1].read_text()
    *_, latest = _RECEIPT_FUNCTION_DEFINITION.finditer(sql)
    block = sql[sql.index("IF v_equipment NOT IN (", latest.start()) :]
    admitted = set(re.findall(r"'([a-z0-9_]+)'", block[: block.index(") THEN")]))
    streams = set(entity_map.EQUIPMENT_BINARY_MAP.values()) | set(entity_map.EQUIPMENT_SWITCH_MAP.values())

    assert ingestor._ORDINARY_EQUIPMENT_STREAMS == {"grow_light_main_intent", "grow_light_grow_intent"}
    assert not ingestor._ORDINARY_EQUIPMENT_STREAMS & admitted
    assert streams - ingestor._ORDINARY_EQUIPMENT_STREAMS <= admitted
    # The intent rows reach the database only through this flush, on the
    # ordinary pool: the equipment-source collector login cannot insert them.
    assert "await write_ordinary_equipment_events(pool)" in inspect.getsource(ingestor._flush_loop)


# ── Source guards ───────────────────────────────────────────────────────────


def test_the_only_home_assistant_mqtt_client_is_the_frigate_occupancy_subscriber():
    # #1370 (Jason, 2026-11-05) brings back one HAOS broker client: the Frigate
    # occupancy subscriber in occupancy_mqtt.py. VD-48's feedback path stays gone.
    src = (INGESTOR / "ingestor.py").read_text()
    functions = {
        node.name for node in ast.walk(ast.parse(src)) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    assert "mqtt_loop" not in functions
    assert "_record_mqtt_feedback" not in functions
    assert "verdify-ingestor-occupancy" not in src
    readers = sorted(
        path.relative_to(INGESTOR).as_posix()
        for path in INGESTOR.rglob("*.py")
        if re.search(r"\bos\.environ\.get\(\"MQTT_(HOST|USER|PASS)\"", path.read_text())
    )
    assert readers == ["occupancy_mqtt.py"]
    subscriber = (INGESTOR / "occupancy_mqtt.py").read_text()
    assert ".publish(" not in subscriber
    for path in sorted(INGESTOR.rglob("*.py")):
        assert "sentinel/occupancy" not in path.read_text(), path
    assert not re.search(r"^MQTT_(HOST|PORT|USER|PASS)\s*=", (INGESTOR / "config.py").read_text(), re.M)
    assert not hasattr(entity_map, "MQTT_FEEDBACK_MAP")
    assert not hasattr(entity_map, "MQTT_FEEDBACK_CANDIDATES")


DELETED_SCRIPTS = ("ha-sensor-sync.py", "tempest-sync.py", "clear-irrigation-stale-retained.py")


def _absence_only(node: ast.stmt) -> bool:
    """Asserts and loops of asserts may name a deleted script; nothing else may."""
    if isinstance(node, ast.Assert):
        return True
    return isinstance(node, ast.For) and all(isinstance(stmt, ast.Assert) for stmt in node.body)


def test_nothing_reads_the_deleted_legacy_scripts():
    for name in DELETED_SCRIPTS:
        assert not (REPO_ROOT / "scripts" / name).exists(), name

    offenders: list[str] = []
    python_files = [
        path
        for root in ("scripts", "tests", "ingestor", "api", "mcp", "verdify_schemas")
        for path in sorted((REPO_ROOT / root).rglob("*.py"))
        if path != Path(__file__).resolve()
    ]
    for path in python_files:
        text = path.read_text()
        # Reading a whole tree is slow. A literal split over two lines still holds every word of the name.
        if not any(all(word in text for word in name.split("-")) for name in DELETED_SCRIPTS):
            continue
        tree = ast.parse(text)
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        }
        for statement in ast.walk(tree):
            if not isinstance(statement, ast.stmt) or _absence_only(statement):
                continue
            for node in ast.iter_child_nodes(statement):
                for leaf in ast.walk(node):
                    if (
                        isinstance(leaf, ast.Constant)
                        and isinstance(leaf.value, str)
                        and id(leaf) not in docstrings
                        and any(name in leaf.value for name in DELETED_SCRIPTS)
                        and not isinstance(node, ast.stmt)
                    ):
                        offenders.append(f"{path.relative_to(REPO_ROOT)}:{leaf.lineno}")

    shell_like = [REPO_ROOT / "Makefile", *sorted((REPO_ROOT / "scripts").glob("*.sh"))]
    shell_like += sorted((REPO_ROOT / "deploy").rglob("*.yaml"))
    for path in shell_like:
        text = path.read_text()
        offenders.extend(f"{path.relative_to(REPO_ROOT)}:{name}" for name in DELETED_SCRIPTS if name in text)

    assert sorted(set(offenders)) == []
