"""The public API (api/main.py): its routes with the model of each answer, and what it says when a source is missing."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
from pathlib import Path

import asyncpg
import httpx
import pytest

ROUTES = {
    "GET /": "ApiIndex",
    "GET /health": "Health",
    "GET /health/detailed": "DetailedHealth",
    "GET /api/v1/public/cameras/{camera_id}/latest.jpg": "image/jpeg",
    "POST /api/v1/public/contact": "ContactReceipt",
    "GET /api/public/dashboards/{token}": "SavedDashboard",
    "GET /render/d-solo/{uid}/{slug}": "image/png",
}
MESSAGE = {"name": "Visitor", "email": "visitor@example.org", "message": "A message long enough for the form."}


def load_api():
    spec = importlib.util.spec_from_file_location(
        "verdify_public_api_under_test", Path(__file__).resolve().parents[1] / "api" / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ask(api, method, path, **options):
    async def run():
        transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **options)

    return asyncio.run(run())


class Pool:
    """Stands in for the pool and its connection: every age and count is 5."""

    def __init__(self, away=None):
        self.away = away

    def acquire(self, **_options):
        return self

    async def __aenter__(self):
        if self.away:
            raise self.away
        return self

    async def __aexit__(self, *exc):
        return False

    async def fetchval(self, statement, *_args):
        return 5 if statement.startswith(("SELECT extract", "SELECT count")) else None


def test_openapi_lists_what_somebody_uses_and_names_every_answer():
    answers = {}
    for path, item in load_api().app.openapi()["paths"].items():
        for method, operation in item.items():
            success = next(value for code, value in operation["responses"].items() if code.startswith("2"))
            ((media, content),) = success["content"].items()
            answers[f"{method.upper()} {path}"] = (
                content["schema"]["$ref"].rpartition("/")[2] if media == "application/json" else media
            )
    assert answers == ROUTES


@pytest.mark.parametrize(
    "away", [ConnectionRefusedError(), asyncpg.InterfaceError("closing"), asyncpg.QueryCanceledError("timeout")]
)
def test_a_missing_database_is_said_plainly(monkeypatch, away):
    monkeypatch.delenv("VERDIFY_TURNSTILE_SECRET", raising=False)
    api = load_api()
    api.pool = Pool(away=away)
    for response in (ask(api, "GET", "/health"), ask(api, "POST", "/api/v1/public/contact", json=MESSAGE)):
        assert response.status_code == 503
        assert response.json() == {"detail": "Unavailable right now. Please try again in a few minutes."}


def test_a_login_that_the_database_does_not_attest_is_a_missing_database(monkeypatch):
    monkeypatch.setenv("VERDIFY_API_RUNTIME_DB_ROLE_REQUIRED", "1")
    api = load_api()
    with pytest.raises(Exception, match="role attestation failed") as refused:
        asyncio.run(api._init_db_connection(Pool()))
    api.pool = Pool(away=refused.value)
    assert ask(api, "GET", "/health").status_code == 503


def test_a_character_that_no_table_can_hold_is_refused_and_is_no_outage():
    api = load_api()
    for field in ("name", "email", "affiliation", "message"):
        message = MESSAGE | {field: MESSAGE.get(field, "") + "\x00"}
        response = ask(api, "POST", "/api/v1/public/contact", json=message)
        assert (response.status_code, response.json()["detail"]) == (
            422,
            "Message contains a character that cannot be stored",
        )


def test_health_answers_without_the_retired_score():
    api = load_api()
    api.pool = Pool()
    response = ask(api, "GET", "/health")
    assert response.status_code == 200
    checks = response.json()["checks"]
    assert checks["climate_age_seconds"] == 5
    assert not {"compliance_pct", "planner_score"} & checks.keys()


@pytest.mark.parametrize("age", [299, 300, 301, None])
def test_health_and_ingestor_agree_when_the_last_climate_reading_expires(age):
    api = load_api()

    class ClimatePool(Pool):
        async def fetchval(self, statement, *_args):
            if statement in (api.CLIMATE_AGE_RECENT_SQL, api.CLIMATE_AGE_SQL):
                return age
            if statement == api.LAW_STATE_AGE_SQL:
                return 5
            return await super().fetchval(statement, *_args)

    api.pool = ClimatePool()
    answer = ask(api, "GET", "/health").json()
    expected = ("ok", "ok") if age == 299 else ("degraded", "stale")
    assert (answer["status"], answer["checks"]["service_ingestor"]) == expected


def test_the_address_hash_is_the_same_in_every_pod_and_keyed_with_the_forms_own_secret(monkeypatch):
    monkeypatch.setenv("VERDIFY_TURNSTILE_SECRET", "one")
    pods = [load_api(), load_api()]
    stored = {api._contact_ip_hash("203.0.113.7") for api in pods}
    assert len(stored) == 1
    monkeypatch.setenv("DB_PASS", "changed")
    assert pods[0]._contact_ip_hash("203.0.113.7") in stored
    assert pods[0]._contact_ip_hash("203.0.113.8") not in stored
    monkeypatch.setenv("VERDIFY_TURNSTILE_SECRET", "two")
    assert pods[0]._contact_ip_hash("203.0.113.7") not in stored
    monkeypatch.delenv("VERDIFY_TURNSTILE_SECRET")
    assert len(pods[0]._contact_ip_hash("203.0.113.7")) == 64


@pytest.mark.parametrize(("document", "status"), [({"dashboard": {}, "meta": {}, "more": 1}, 200), ({"meta": {}}, 404)])
def test_a_saved_dashboard_passes_whole_and_half_of_one_is_unavailable(monkeypatch, document, status):
    api = load_api()
    monkeypatch.setattr(api.grafana_public, "fetch_metadata", lambda _token: document)
    response = ask(api, "GET", f"/api/public/dashboards/{next(iter(api.grafana_public.BY_TOKEN))}")
    assert response.status_code == status
    assert response.json() == (document if status == 200 else {"detail": "Saved public dashboard or panel unavailable"})


@pytest.mark.parametrize("reply", ["empty", "truncated", "timeout", "complete"])
def test_only_complete_panel_images_are_cacheable(monkeypatch, reply):
    api = load_api()
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    def render(request, timeout):
        if reply == "timeout":
            raise TimeoutError
        return io.BytesIO({"empty": b"", "truncated": png[:-1], "complete": png}[reply])

    monkeypatch.setenv("GRAFANA_RENDERER_TOKEN", "fixture")
    monkeypatch.setattr(api.grafana_public.urllib.request, "urlopen", render)
    uid, entry = next(iter(api.grafana_public.CATALOG.items()))
    panel = next(iter(entry["panels"]))
    response = ask(api, "GET", f"/render/d-solo/{uid}/chart?panelId={panel}")
    if reply == "complete":
        assert response.status_code == 200 and response.content == png
        assert response.headers["cache-control"] == "public, max-age=60"
    else:
        assert response.status_code == 502
        assert "public" not in response.headers.get("cache-control", "")
