"""API-CROP-12 and -13: a planting note and a weekly check through MCP annotate_planting's function, answered with the
planting.

The routes map REST onto ``crops.annotate`` (their id as ``op``, ``answer="planting"``); the service keeps MCP's
answer (the event) by default and writes the same ``planting.note`` activity row either way. The database write
itself is exercised by tests/test_dashboard_db_crops_writes.py on the campaign database.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import jsonschema
import pytest
import yaml
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from verdify_services import activity, crops
from verdify_services.actor import Actor
from verdify_services.problems import ServiceError

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = yaml.safe_load((ROOT / "docs/design/dashboard/openapi/dashboard-api.v1.yaml").read_text())
API = ROOT / "api"
if str(API) not in sys.path:
    sys.path.insert(0, str(API))

import operator_api  # noqa: E402
from operator_routes import crops as routes  # noqa: E402
from operator_routes import reads as read_routes  # noqa: E402

AT = datetime(2026, 11, 17, 16, 0, tzinfo=UTC)
PERSON = Actor.person("jason", "operator")
PLANTING = crops.Planting(id=7, crop="vanda", planted_date=date(2026, 3, 1), active=True, notes="Blue Vanda")
EVENT = crops.PlantingEvent(id=91, ts=AT, event_type="note", notes="Two new roots", source="dashboard")
CHECK = {"alive": 8, "new_growth": True, "trend": "better"}


def run(coro):
    return asyncio.run(coro)


def client() -> TestClient:
    app = FastAPI()
    app.state.pool = object()

    @app.middleware("http")
    async def signed_in(request: Request, call_next):
        request.state.actor = PERSON
        return await call_next(request)

    app.include_router(routes.router, prefix="/v1")

    async def fake_connection():
        yield object()

    app.dependency_overrides[read_routes.connection] = fake_connection
    app.add_exception_handler(ServiceError, operator_api.on_service_error)
    app.add_exception_handler(RequestValidationError, operator_api.on_invalid_request)
    return TestClient(app)


@pytest.mark.parametrize(
    ("path", "op", "schema"),
    [("notes", "API-CROP-12", "PlantingNote"), ("checks", "API-CROP-13", "PlantingCheck")],
)
def test_the_route_matches_the_committed_contract(path, op, schema):
    operation = OPENAPI["paths"][f"/v1/crops/plantings/{{planting_id}}/{path}"]["post"]
    assert operation["operationId"] == op
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body == {"$ref": f"#/components/schemas/{schema}"}
    answer = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert answer == {"$ref": "#/components/schemas/Planting"}
    route = next(r for r in routes.router.routes if getattr(r, "operation_id", None) == op)
    assert route.path == f"/crops/plantings/{{planting_id}}/{path}" and route.methods == {"POST"}


@pytest.mark.parametrize(
    ("path", "op", "facts"), [("notes", "API-CROP-12", {"note": "Two new roots"}), ("checks", "API-CROP-13", CHECK)]
)
def test_the_route_calls_annotate_with_its_op_and_answers_the_planting(monkeypatch, path, op, facts):
    calls = []

    async def fake(*args, **kwargs):
        calls.append((args, kwargs))
        return activity.WriteResult(value=PLANTING, replayed=len(calls) > 1, activity_id=5)

    monkeypatch.setattr(crops, "annotate", fake)
    key = uuid.UUID("3c0e8b1e-5f4a-4b8e-9a51-0d2f1c7a9e10")
    with client() as http:
        first = http.post(
            f"/v1/crops/plantings/7/{path}",
            json={**facts, "reason": "walk-through"},
            headers={"Idempotency-Key": str(key)},
        )
        again = http.post(f"/v1/crops/plantings/7/{path}", json=facts, headers={"Idempotency-Key": str(key)})
    assert first.status_code == 200 and "Idempotency-Replayed" not in first.headers
    assert again.status_code == 200 and again.headers["Idempotency-Replayed"] == "true"
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/components/schemas/Planting", "components": OPENAPI["components"]}
    )
    assert list(validator.iter_errors(first.json())) == []
    args, kwargs = calls[0]
    assert args[1] == PERSON and args[2] == 7
    assert args[3].model_dump() == {**facts, "reason": "walk-through"}
    assert kwargs == {"request_id": key, "op": op, "answer": "planting"}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("notes", {"note": ""}),
        ("notes", {"note": "x" * 2001}),
        ("notes", {"note": "ok", "extra": 1}),
        ("notes", {"note": "ok", "reason": "r" * 501}),
        ("notes", {}),
        ("checks", {**CHECK, "alive": -1}),
        ("checks", {**CHECK, "trend": "fine"}),
        ("checks", {**CHECK, "note": "ok"}),
        ("checks", {"alive": 8, "new_growth": True}),
    ],
)
def test_a_bad_body_is_400_and_nothing_is_called(monkeypatch, path, body):
    called = []

    async def fake(*args, **kwargs):
        called.append(args)

    monkeypatch.setattr(crops, "annotate", fake)
    with client() as http:
        answer = http.post(f"/v1/crops/plantings/7/{path}", json=body)
    assert answer.status_code == 400 and answer.json()["code"] == "invalid_request"
    assert called == []


class NoteConn:
    """Answers annotate's own two statements; everything else goes through the patched helpers."""

    async def fetchval(self, sql, *args):
        if "FROM public.crops" in sql:
            return True
        if sql.strip() == "SELECT now()":
            return AT
        raise AssertionError(sql)


def captured_write(monkeypatch):
    seen: dict = {}

    async def recorded_write(conn, actor, **kwargs):
        seen.update(kwargs)
        value, detail = await kwargs["perform"](conn)
        seen["detail"] = detail
        return activity.WriteResult(value=value, activity_id=1)

    async def event(conn, actor, key, kind, now, *, request_id, **fields):
        seen["event"] = (key, kind, fields)
        return 91

    async def load_event(conn, event_id):
        return EVENT

    async def read_planting(conn, key):
        return PLANTING if key == 7 else None

    monkeypatch.setattr(activity, "recorded_write", recorded_write)
    monkeypatch.setattr(crops, "_event", event)
    monkeypatch.setattr(crops, "_load_event", load_event)
    monkeypatch.setattr(crops, "_read_planting", read_planting)
    return seen


@pytest.mark.parametrize(
    ("kwargs", "op", "value"),
    [
        ({}, "MCP-annotate_planting", EVENT),
        ({"op": "API-CROP-12", "answer": "planting"}, "API-CROP-12", PLANTING),
    ],
)
def test_annotate_keeps_the_mcp_answer_and_the_route_gets_the_planting(monkeypatch, kwargs, op, value):
    seen = captured_write(monkeypatch)
    result = run(crops.annotate(NoteConn(), PERSON, 7, {"note": "Two new roots"}, **kwargs))
    assert result.value == value
    assert seen["op"] == op and seen["action"] == "planting.note"
    assert seen["event"] == (7, "note", {"notes": "Two new roots"})
    assert seen["detail"] == {"ref": {"table": "crop_events", "id": 91}, "planting_id": 7}


def test_a_weekly_check_puts_growth_and_trend_in_the_event_detail_only(monkeypatch):
    seen = captured_write(monkeypatch)
    run(crops.annotate(NoteConn(), PERSON, 7, CHECK, op="API-CROP-13", answer="planting"))
    assert seen["op"] == "API-CROP-13" and seen["action"] == "planting.note"
    assert seen["event"] == (7, "weekly_check", {"count": 8, "detail": {"new_growth": True, "trend": "better"}})
    assert seen["detail"] == {"ref": {"table": "crop_events", "id": 91}, "planting_id": 7}


def test_a_replay_loads_the_answer_the_write_gave(monkeypatch):
    seen = captured_write(monkeypatch)
    run(crops.annotate(NoteConn(), PERSON, 7, {"note": "Two new roots"}, op="API-CROP-12", answer="planting"))
    row = type("Row", (), {"detail": seen["detail"]})()
    assert run(seen["load"](NoteConn(), row)) == PLANTING
