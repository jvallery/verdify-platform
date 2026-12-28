"""The command status read through the real operator API, auth and service, with a stubbed database."""

from __future__ import annotations

import json
from datetime import UTC, datetime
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

from verdify_services.irrigation import reads

COMMAND_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
PATH = f"/v1/irrigation/commands/{COMMAND_ID}"
AT = datetime(2026, 11, 2, 18, tzinfo=UTC)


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

    def run(self, sql, args):
        if sql == reads._COMMAND_SQL:
            self.statements.append(sql)
            self.command_reads.append(args)
            assert len(args) == 2 and isinstance(args[0], UUID)
            assert args[1] == reads.GREENHOUSE_ID
            if args == (self.command["command_id"], self.command["greenhouse_id"]):
                return self.command
            return None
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
