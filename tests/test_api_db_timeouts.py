from importlib import util
from pathlib import Path

import asyncpg
import pytest
from fastapi.testclient import TestClient

_SPEC = util.spec_from_file_location("verdify_api_main", Path(__file__).parents[1] / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)


class _Connection:
    def __init__(self):
        self.executed: list[str] = []

    async def execute(self, statement: str):
        self.executed.append(statement)


@pytest.mark.asyncio
async def test_api_pool_checkout_reapplies_query_safety_settings():
    conn = _Connection()

    await main._setup_db_connection(conn)

    assert conn.executed == [
        "SET application_name = 'verdify-api'",
        "SET statement_timeout = '15000ms'",
    ]


LOGIN_CHECK = """
SELECT current_user = session_user
   AND pg_catalog.current_setting('search_path') =
       'pg_catalog, public, pg_temp'
   AND public.fn_runtime_attest_ordinary_login()
"""


class _LoginConnection(_Connection):
    def __init__(self, attested):
        super().__init__()
        self.attested = attested

    async def fetchval(self, statement: str):
        self.executed.append(statement)
        return self.attested


@pytest.mark.asyncio
async def test_a_new_connection_is_refused_unless_the_database_attests_its_login(monkeypatch):
    # The ingestor starts with the same check. CI never runs this SQL on a database, so try a new text on one first.
    ingestor = (Path(__file__).parents[1] / "ingestor" / "ingestor.py").read_text()
    assert f'_ORDINARY_RUNTIME_ROLE_ATTESTATION_SQL = """{LOGIN_CHECK}"""' in ingestor

    monkeypatch.setenv(main.API_RUNTIME_DB_ROLE_REQUIRED_ENV, "1")
    conn = _LoginConnection(True)
    await main._init_db_connection(conn)
    assert conn.executed == [LOGIN_CHECK, "SET jit = off"]
    for answer in (False, None):
        with pytest.raises(asyncpg.InterfaceError, match="role attestation failed"):
            await main._init_db_connection(_LoginConnection(answer))


def test_detailed_health_answers_with_a_general_message_and_logs_the_database_error(monkeypatch, caplog):
    class _DownPool:
        def acquire(self):
            raise asyncpg.CannotConnectNowError("the database system is starting up")

    monkeypatch.setattr(main, "pool", _DownPool())
    answer = TestClient(main.app).get("/health/detailed")

    assert answer.status_code == 200
    assert answer.json()["status"] == "not_ready"
    assert answer.json()["checks"] == {"db_reachable": False, "db_error": "database unavailable"}
    assert set(answer.json()) == {"status", "git_sha", "git_ref", "build_time", "checks"}
    details = "CannotConnectNowError('the database system is starting up')"
    assert f"detailed health: the database could not be read: {details}" in caplog.messages
