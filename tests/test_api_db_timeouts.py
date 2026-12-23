import asyncio
import time
from datetime import date
from importlib import util
from pathlib import Path

import asyncpg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

_SPEC = util.spec_from_file_location("verdify_api_main", Path(__file__).parents[1] / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class _Connection:
    def __init__(self, *, cancel_fetch: bool = False):
        self.cancel_fetch = cancel_fetch
        self.executed: list[str] = []

    async def execute(self, statement: str):
        self.executed.append(statement)

    def transaction(self):
        return _Transaction()

    async def fetch(self, statement: str, *args):
        if self.cancel_fetch:
            raise asyncpg.QueryCanceledError("canceling statement due to statement timeout")
        return [{"metric": "planner_score", "value": 91.0}]

    async def fetchrow(self, statement: str, *args):
        if self.cancel_fetch:
            raise asyncpg.QueryCanceledError("canceling statement due to statement timeout")
        return {"available_for_scoring": True}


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
        with pytest.raises(RuntimeError, match="role attestation failed"):
            await main._init_db_connection(_LoginConnection(answer))


@pytest.mark.asyncio
async def test_scorecard_statement_timeout_degrades_to_empty_metrics(caplog):
    conn = _Connection(cancel_fetch=True)

    rows = await main._fetch_planner_scorecard(conn)

    assert rows == []
    assert conn.executed == ["SET LOCAL statement_timeout = '6000ms'"]
    assert caplog.messages == ["planner scorecard read cancelled after 6000 ms"]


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


class _Pool:
    def __init__(self, conn):
        self.conn = conn
        self.acquired = 0

    def acquire(self):
        pool = self

        class _Acquire:
            async def __aenter__(self):
                pool.acquired += 1
                return pool.conn

            async def __aexit__(self, *exc):
                return False

        return _Acquire()


@pytest.fixture
def ledger(monkeypatch):
    monkeypatch.setattr(main, "_trust_ledger", {"rows": None, "at": None, "ok_at": None, "task": None})
    return main._trust_ledger


@pytest.mark.asyncio
async def test_the_trust_ledger_is_read_in_the_background_with_its_own_timeout(monkeypatch, ledger):
    """v_data_trust_ledger takes about 23 s (#1633 release 4): a request returns the cached rows at once and starts one
    refresh, which runs with the ledger's own timeout; until it ends the request sees no rows."""
    conn = _Connection()
    pool = _Pool(conn)
    monkeypatch.setattr(main, "pool", pool)

    assert main.trust_ledger_rows() == []
    assert main.trust_ledger_rows() == []  # a refresh already runs: no second one
    await ledger["task"]
    assert pool.acquired == 1
    assert conn.executed == ["SET LOCAL jit = off", f"SET LOCAL statement_timeout = '{main.TRUST_LEDGER_TIMEOUT_MS}ms'"]
    assert main.trust_ledger_rows() == [{"metric": "planner_score", "value": 91.0}]
    assert ledger["task"].done() and pool.acquired == 1  # fresh: no refresh until the TTL passes


@pytest.mark.asyncio
async def test_a_failed_trust_ledger_refresh_keeps_the_previous_rows_until_the_next_ttl(monkeypatch, ledger):
    ledger.update(rows=[{"check_name": "climate_freshness", "status": "ok"}], at=0.0, ok_at=time.monotonic() - 400)
    pool = _Pool(_Connection(cancel_fetch=True))
    monkeypatch.setattr(main, "pool", pool)

    assert main.trust_ledger_rows() == [{"check_name": "climate_freshness", "status": "ok"}]
    await ledger["task"]
    assert main.trust_ledger_rows() == [{"check_name": "climate_freshness", "status": "ok"}]
    assert pool.acquired == 1  # the failure stamps the time, so the next try waits for the TTL


@pytest.mark.asyncio
async def test_rows_from_a_refresh_older_than_15_minutes_are_not_served(monkeypatch, ledger):
    # #1734 C-10: while refreshes fail, the routes read no rows rather than an old "ok".
    ledger.update(rows=[{"check_name": "climate_freshness", "status": "ok"}], at=0.0, ok_at=time.monotonic() - 901)
    pool = _Pool(_Connection(cancel_fetch=True))
    monkeypatch.setattr(main, "pool", pool)

    assert main.trust_ledger_rows() == []
    await ledger["task"]
    assert main.trust_ledger_rows() == [] and ledger["rows"] == [{"check_name": "climate_freshness", "status": "ok"}]


@pytest.mark.asyncio
async def test_a_stale_trust_ledger_never_reads_ok(monkeypatch, ledger):
    # Review TEL-1: the evidence snapshot rates the ledger rows directly; rows older than 15 minutes are not served,
    # and no rows is "warn", never "ok".
    ledger.update(rows=[{"check_name": "climate_freshness", "status": "fail"}], at=0.0, ok_at=time.monotonic() - 901)
    monkeypatch.setattr(main, "pool", _Pool(_Connection(cancel_fetch=True)))
    rows = main.trust_ledger_rows()
    await ledger["task"]
    assert rows == [] and main._overall_data_health(rows) == "warn"
    assert main._overall_data_health([{"status": "ok"}]) == "ok"


def test_the_public_routes_never_query_the_trust_ledger_inline():
    source = (Path(__file__).parents[1] / "api" / "main.py").read_text()
    assert source.count("FROM v_data_trust_ledger") == 1  # TRUST_LEDGER_SQL only
    for route in ("async def public_data_health(", "async def public_evidence_snapshot("):
        body = source[source.index(route) :]
        body = body[: body.index("\n@app.")]
        assert "trust_ledger_rows()" in body, route


DAY = date(2026, 12, 21)


@pytest.fixture
def resource_rows(monkeypatch):
    # The routes' own object, with no answers yet and a lock of this test's event loop.
    old = main._resource_rows
    rows = main.SlowRead(old.name, old.read, ttl_s=old.ttl_s, max_age_s=old.max_age_s, wait_s=old.wait_s)
    monkeypatch.setattr(main, "_resource_rows", rows)
    return rows


@pytest.mark.asyncio
async def test_water_and_energy_are_read_once_with_their_own_timeout(monkeypatch, resource_rows):
    """The energy of a day takes 5 to 6 s: the 3 s every route used to give it left the field empty on every day."""
    conn = _Connection()
    pool = _Pool(conn)
    monkeypatch.setattr(main, "pool", pool)

    assert await main._resource_evidence(DAY, "vallery") == ({"available_for_scoring": True},) * 2
    assert await main._resource_evidence(DAY, "vallery") == ({"available_for_scoring": True},) * 2
    assert pool.acquired == 2  # one for each row, none for the second call
    assert conn.executed == ["SET LOCAL statement_timeout = '30000ms'"] * 2


@pytest.mark.asyncio
async def test_a_cancelled_resource_read_is_none_and_leaves_a_log_line(monkeypatch, resource_rows, caplog):
    pool = _Pool(_Connection(cancel_fetch=True))
    monkeypatch.setattr(main, "pool", pool)

    assert await main._resource_evidence(DAY, "vallery\nfake") == (None, None)
    assert (
        "slow public read failed: resource row 'energy 2026-12-21 vallery\\nfake': QueryCanceledError"
        in caplog.messages
    )
    assert "slow public read has no answer: resource row 'energy 2026-12-21 vallery\\nfake'" in caplog.messages
    assert await main._resource_evidence(DAY, "vallery\nfake") == (None, None)
    assert pool.acquired == 2  # the next try waits for retry_s


class _Source:
    """A slow read under the test's control: each call waits for ``release`` and gives the next number."""

    def __init__(self):
        self.calls = 0
        self.error: Exception | None = None
        self.release = asyncio.Event()

    async def __call__(self, *key):
        self.calls += 1
        await self.release.wait()
        if self.error:
            raise self.error
        return self.calls


@pytest.mark.asyncio
async def test_a_slow_read_serves_its_last_good_answer_until_it_is_too_old():
    now = [1000.0]
    source = _Source()
    slow = main.SlowRead("test", source, ttl_s=300, max_age_s=900, wait_s=0.05, retry_s=60, clock=lambda: now[0])

    assert await slow.get("a") is None  # nothing yet: the call waited wait_s, the read goes on
    source.release.set()
    assert await asyncio.gather(slow.get("a"), slow.get("a")) == [1, 1]
    assert source.calls == 1

    now[0] += 301  # past the TTL: the old answer at once, and one refresh in the background
    source.release.clear()
    assert [await slow.get("a"), await slow.get("a")] == [1, 1]
    source.error = asyncpg.QueryCanceledError("canceling statement due to statement timeout")
    source.release.set()
    await slow._answers[("a",)].task
    assert source.calls == 2 and await slow.get("a") == 1  # the refresh failed: still the last good answer

    now[0] += 600  # 901 s after the last good read
    assert await slow.get("a") is None and source.calls == 3
    source.error = None
    now[0] += 60
    assert await slow.get("a") == 4


@pytest.mark.asyncio
async def test_a_read_that_hangs_does_not_block_the_reads_after_it(caplog, own_time):
    async def read(key):
        if key == "hangs":  # a database that went away without closing the connection
            await asyncio.Event().wait()
        return key

    slow = main.SlowRead("test", read, ttl_s=300, max_age_s=900, wait_s=60, limit_s=0.05)
    started = own_time()
    assert await asyncio.gather(slow.get("hangs"), slow.get("next")) == [None, "next"]
    assert own_time() - started < 1
    assert "slow public read failed: test 'hangs': TimeoutError" in caplog.messages


@pytest.mark.asyncio
async def test_a_slow_read_holds_a_bounded_number_of_answers_and_stops_with_the_pod():
    source = _Source()
    slow = main.SlowRead("test", source, ttl_s=300, max_age_s=900, wait_s=0.01, max_answers=2)

    assert [await slow.get(key) for key in ("a", "b", "c")] == [None] * 3
    assert set(slow._answers) == {("a",), ("b",)}  # both are being read: no room for a third
    source.release.set()
    await asyncio.gather(*(answer.task for answer in slow._answers.values()))
    assert await slow.get("a") is not None and await slow.get("c") is not None
    assert set(slow._answers) == {("a",), ("c",)}  # the least recently used one left

    source.release.clear()
    await slow.get("d")
    await slow.close()
    assert not any(answer.running for answer in slow._answers.values())


@pytest.mark.asyncio
async def test_the_band_trace_answers_503_until_it_has_an_answer_and_then_keeps_the_last_good_one(monkeypatch):
    now = [1000.0]
    error: list[Exception | None] = [asyncpg.QueryCanceledError("canceling statement due to statement timeout")]

    async def trace(hours, greenhouse_id):
        if error[0]:
            raise error[0]
        return main.PublicBandTraceResponse.model_construct(generated_at=now[0], greenhouse_id=greenhouse_id)

    slow = main.SlowRead("band trace", trace, ttl_s=300, max_age_s=3_600, wait_s=60, retry_s=60, clock=lambda: now[0])
    monkeypatch.setattr(main, "_band_traces", slow)

    with pytest.raises(HTTPException) as failure:
        await main.public_band_trace(hours=24)
    assert (failure.value.status_code, failure.value.headers) == (503, {"Retry-After": "60"})

    now[0] += 60
    error[0] = None
    assert (await main.public_band_trace(hours=24)).generated_at == 1060.0
    now[0] += 301
    error[0] = asyncpg.QueryCanceledError("canceling statement due to statement timeout")
    for _ in range(2):  # while the refresh runs, and after it failed: the last good answer with its own time
        assert (await main.public_band_trace(hours=24)).generated_at == 1060.0
        await slow._answers[(24, "vallery")].task
