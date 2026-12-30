"""The command status read through the real operator API, auth and service, with a stubbed database."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from test_operator_api_auth import (
    SETTINGS,
    FakeDb,
    FakePool,
    add_session,
    assert_problem,
    operator_api,
    signed_in,
    with_bearer,
)

from verdify_schemas import irrigation as irr
from verdify_services import reads as core
from verdify_services.irrigation import reads
from verdify_services.labels import EQUIPMENT_LINE_IDS

COMMAND_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
PATH = f"/v1/irrigation/commands/{COMMAND_ID}"
AT = datetime(2026, 11, 2, 18, tzinfo=UTC)
S = timedelta(seconds=1)
VALVES = tuple(EQUIPMENT_LINE_IDS)
BEFORE = AT - timedelta(days=3)


class CommandDb(FakeDb):
    def __init__(self):
        super().__init__()
        self.command = {
            "command_id": COMMAND_ID,
            "greenhouse_id": reads.GREENHOUSE_ID,
            "kind": "stop",
            "line_id": None,
            "args": "{}",
            "status": "pending",
            "fail_reason": None,
            "source": "dashboard",
            "actor": "caretaker",
            "reason": None,
            "created_at": AT,
            "sent_at": None,
        }
        self.command_reads = []
        self.newest = {}
        self.reported_at = AT + 10 * S

    def run(self, sql, args):
        if sql == reads._COMMAND_SQL:
            self.statements.append(sql)
            self.command_reads.append(args)
            assert len(args) == 2 and isinstance(args[0], UUID)
            assert args[1] == reads.GREENHOUSE_ID
            if args == (self.command["command_id"], self.command["greenhouse_id"]):
                return self.command
            return None
        if sql == core._EQUIPMENT_NEWEST_SQL:
            return [{"key": key, "ts": ts, "state": on} for key, (ts, on) in self.newest.items() if key in args[0]]
        if sql == core._REPORTING_SQL:
            return {"at": AT + 15 * S, "heartbeat_at": self.reported_at, "climate_at": self.reported_at}
        return super().run(sql, args)


@pytest.fixture(scope="module")
def shared_app():
    pool = FakePool(CommandDb())
    return operator_api.create_app(settings=SETTINGS, pool=pool), pool


@pytest.fixture
def client_db(shared_app):
    app, pool = shared_app
    db = pool.db = CommandDb()
    with TestClient(app) as client:
        yield client, db


@pytest.mark.parametrize("role", ["viewer", "operator"])
@pytest.mark.parametrize("kind", ["run", "stop", "clear_fault", "override"])
@pytest.mark.parametrize(
    ("status", "sent_at", "fail_reason"),
    [("pending", None, None), ("sent", AT, None), ("failed", None, "too old"), ("failed", AT, "not connected")],
)
def test_read_preserves_dispatch_status_without_claiming_confirmation(
    client_db, role, kind, status, sent_at, fail_reason
):
    client, db = client_db
    db.command.update(kind=kind, status=status, sent_at=sent_at, fail_reason=fail_reason)
    response = client.get(PATH, headers=signed_in(add_session(db, role=role)))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["command_id"] == str(COMMAND_ID)
    assert body["kind"] == kind
    assert body["status"] == status
    assert body["sent_at"] == (None if sent_at is None else "2026-11-02T18:00:00Z")
    assert body["fail_reason"] == fail_reason
    assert body["delivered_at"] is None
    assert body["line_id"] is None
    assert body["args"] == {}
    assert body["actor"] == {"source": "dashboard", "name": "caretaker"}
    assert db.command_reads == [(COMMAND_ID, reads.GREENHOUSE_ID)]
    assert db.command["status"] == status


@pytest.mark.parametrize(
    ("marker", "expected"),
    [
        ("2026-11-02T18:00:01Z", "2026-11-02T18:00:01Z"),
        ("2026-11-02T11:00:01-07:00", "2026-11-02T11:00:01-07:00"),
        (None, None),
        ("not a date", None),
        ("2026-11-02T18:00:01", None),
        ("1793642401", None),
        (1793642401, None),
        (True, None),
        ({"at": "2026-11-02T18:00:01Z"}, None),
    ],
)
def test_delivery_marker_is_typed_and_invalid_markers_fail_closed(client_db, marker, expected):
    client, db = client_db
    db.command.update(status="sent", sent_at=AT, args=json.dumps({"delivered_at": marker}))
    response = client.get(PATH, headers=signed_in(add_session(db)))
    assert response.status_code == 200, response.text
    assert response.json()["delivered_at"] == expected


@pytest.mark.parametrize("other_greenhouse", [False, True])
def test_unknown_or_other_greenhouse_command_is_not_found(client_db, other_greenhouse):
    client, db = client_db
    if other_greenhouse:
        db.command["greenhouse_id"] = "other"
    else:
        db.command["command_id"] = OTHER_ID
    response = client.get(PATH, headers=signed_in(add_session(db)))
    body = assert_problem(response, 404, "not_found")
    assert body["field"] == "command_id"
    assert body["retryable"] is False


def test_invalid_uuid_is_rejected_before_read(client_db):
    client, db = client_db
    response = client.get("/v1/irrigation/commands/not-a-uuid", headers=signed_in(add_session(db)))
    assert_problem(response, 400, "invalid_request")
    assert db.command_reads == []


@pytest.mark.parametrize("headers", [{}, with_bearer()])
def test_command_status_requires_bearer_and_session(client_db, headers):
    client, db = client_db
    assert_problem(client.get(PATH, headers=headers), 401, "unauthenticated")
    assert db.command_reads == []


# ── What a Stop's valves read (stop_readings) ───────────────────────────────

ALL_CLOSED = {name: (BEFORE, False) for name in VALVES}
RUNS_OFF = {name: (BEFORE, False) for name in core.BURSTS}


def stop_command(kind="stop", line_id=None, **args):
    return irr.Command(
        command_id=COMMAND_ID,
        kind=kind,
        line_id=line_id,
        args=args,
        status="sent",
        actor={"source": "dashboard", "name": "caretaker"},
        created_at=AT,
        sent_at=AT,
    )


def read_states(command, newest, *, reporting=True, at=AT + 15 * S):
    rep = core.Reporting(at, at, reporting, reporting, at)
    return {item.equipment: item.state for item in reads.stop_readings(command, newest, rep)}


def not_off(states):
    return {name for name, state in states.items() if state != "off"}


def test_a_stop_is_off_once_each_valve_that_was_open_has_read_off_since_it_was_sent():
    stop = stop_command(relays_on=["drip_wall", "mister_center"])
    # The controller closes the valves inside the call, so an OFF can be stored before the receipt.
    newest = ALL_CLOSED | {"drip_wall": (AT, False), "mister_center": (AT + 2 * S, False)}
    states = read_states(stop, newest)
    assert tuple(states) == VALVES and len(states) == 11
    assert not_off(states) == set()


def test_an_old_off_of_a_valve_that_was_open_is_unknown():
    """The equipment write is late or failed: the newest stored row is still the OFF from before the run."""
    stop = stop_command(relays_on=["drip_wall"])
    states = read_states(stop, ALL_CLOSED)
    assert not_off(states) == {"drip_wall"} and states["drip_wall"] == "unknown"
    assert read_states(stop, ALL_CLOSED | {"drip_wall": (AT - S, True)})["drip_wall"] == "on"
    assert read_states(stop, ALL_CLOSED | {"drip_wall": (AT - S, False)})["drip_wall"] == "unknown"


def test_a_valve_that_opened_again_after_its_off_reads_on():
    stop = stop_command(relays_on=[])
    assert read_states(stop, ALL_CLOSED | {"mister_west": (AT + 9 * S, True)})["mister_west"] == "on"


@pytest.mark.parametrize("name", VALVES)
def test_a_valve_with_no_row_is_unknown_and_never_left_out(name):
    newest = {key: value for key, value in ALL_CLOSED.items() if key != name}
    states = read_states(stop_command(relays_on=[]), newest)
    assert len(states) == 11 and not_off(states) == {name} and states[name] == "unknown"


def test_no_live_reading_a_future_row_and_a_silent_controller_are_unknown():
    for args in ({}, {"relays_on": None}, {"relays_on": "none"}):
        assert not_off(read_states(stop_command(**args), ALL_CLOSED)) == set(VALVES) - {"fog"}
    future = ALL_CLOSED | {"drip_wall": (AT + 60 * S, False)}
    assert not_off(read_states(stop_command(relays_on=["drip_wall"]), future)) == {"drip_wall"}
    assert not_off(read_states(stop_command(relays_on=[]), ALL_CLOSED, reporting=False)) == set(VALVES)


def test_a_stop_of_one_line_reads_that_valve_alone():
    stop = stop_command(line_id="L04", relays_on=["mister_center"])
    assert read_states(stop, ALL_CLOSED | {"mister_center": (AT + S, False)}) == {"mister_center": "off"}
    assert read_states(stop, ALL_CLOSED) == {"mister_center": "unknown"}
    # A Stop of fog ends its run only, so the ingestor never names its relay: an OFF since the Stop is the one proof.
    fog = stop_command(line_id="L11", relays_on=[])
    assert read_states(fog, ALL_CLOSED) == {"fog": "unknown"}
    assert read_states(fog, ALL_CLOSED | {"fog": (AT + S, False)}) == {"fog": "off"}


def test_fog_running_or_unknown_is_never_off_in_a_stop_of_every_line():
    stop = stop_command(relays_on=[])
    assert not_off(read_states(stop, ALL_CLOSED | {"fog": (BEFORE, True)})) == {"fog"}


def test_the_runs_by_hand_are_off_once_the_clear_is_received_and_no_flag_reads_on():
    def clear(delivered_at=AT + S):
        sent = stop_command(kind="override")
        return sent.model_copy(update={"args": {"kind": "clear"}, "delivered_at": delivered_at})

    ended = RUNS_OFF | {"fan_burst_active": (AT + S, False)}
    assert not_off(read_states(clear(), ended)) == set()
    # A second Stop, or a run that ended just before the press: no flag has a newer row to give.
    assert not_off(read_states(clear(), RUNS_OFF)) == set()
    assert not_off(read_states(clear(None), ended)) == set(core.BURSTS)
    # The OFF of the run that was stopped is late: its newest row is still the ON.
    assert read_states(clear(), RUNS_OFF | {"fan_burst_active": (AT - S, True)})["fan_burst_active"] == "on"
    assert not_off(read_states(clear(), {k: v for k, v in ended.items() if k != "vent_bypass_active"})) == {
        "vent_bypass_active"
    }


def test_the_read_serves_the_readings_of_a_sent_stop_and_of_nothing_else(client_db):
    client, db = client_db
    db.newest = ALL_CLOSED | RUNS_OFF | {"drip_wall": (AT + S, False)}
    headers = signed_in(add_session(db))

    def served(**row):
        db.command.update({"kind": "stop", "status": "sent", "sent_at": AT, "line_id": None} | row)
        return client.get(PATH, headers=headers).json()["stop_readings"]

    found = served(args=json.dumps({"relays_on": ["drip_wall"]}))
    assert found[0] == {
        "equipment": "drip_wall",
        "line_id": "L01",
        "state": "off",
        "observed_at": "2026-11-02T18:00:01Z",
    }
    assert [item["line_id"] for item in found] == list(EQUIPMENT_LINE_IDS.values())
    assert {item["state"] for item in found} == {"off"}
    db.reported_at = AT - timedelta(hours=1)
    assert {item["state"] for item in served(args='{"relays_on": []}')} == {"unknown"}
    assert len(served(kind="override", args='{"kind": "clear"}')) == 3
    assert served(kind="override", args='{"kind": "fans", "minutes": 5}') is None
    assert served(kind="run", line_id="L01", args="{}") is None
    assert served(status="pending", sent_at=None) is None
    assert served(status="failed", fail_reason="too old") is None
