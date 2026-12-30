"""/health stays fast under probe traffic (jvallery/verdify-platform#1611).

The API latency SLO counts every api.verdify.ai request, and /health is most of
them. It used to read max(ts) over the whole climate hypertable (~0.8 s) on every
call.
"""

from __future__ import annotations

import asyncio
import sqlite3
from importlib import util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = util.spec_from_file_location("verdify_api_main_health_1611", ROOT / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)


@pytest.fixture(autouse=True)
def cold_cache(monkeypatch):
    monkeypatch.setattr(main, "_health_cache", None)
    monkeypatch.setattr(main, "_health_lock", asyncio.Lock())  # a lock keeps the event loop that first waited on it


class _Conn:
    def __init__(self, log, recent_climate_age=4):
        self.log, self.recent_climate_age = log, recent_climate_age

    async def fetchval(self, sql, *args):
        self.log.append(sql)
        if sql == main.CLIMATE_AGE_RECENT_SQL:
            return self.recent_climate_age
        if sql == main.CLIMATE_AGE_SQL:
            return 90000
        if "climate_action_log" in sql and "max(ts)" in sql:
            return 5
        if "count(*)" in sql:
            return 0
        if "setpoint_changes" in sql:
            return 30
        if sql == main.LAW_STATE_AGE_SQL:
            return None  # no climate law state record: a build before the law, the action log is the proof
        if "system_state" in sql:
            return "normal"
        return None  # proof-missing: nothing missing


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def __init__(self, recent_climate_age=4):
        self.log = []
        self.recent_climate_age = recent_climate_age

    def acquire(self, **_options):
        return _Acquire(_Conn(self.log, self.recent_climate_age))


def test_climate_age_reads_the_last_day_only_and_never_the_whole_hypertable():
    main.pool = _Pool()
    body = asyncio.run(main.health())
    assert main.CLIMATE_AGE_RECENT_SQL in main.pool.log
    assert main.CLIMATE_AGE_SQL not in main.pool.log
    assert "interval '1 day'" in main.CLIMATE_AGE_RECENT_SQL
    assert body["checks"]["climate_age_seconds"] == 4


def test_a_stale_climate_feed_still_reports_its_true_age():
    main.pool = _Pool(recent_climate_age=None)
    body = asyncio.run(main.health())
    assert body["checks"]["climate_age_seconds"] == 90000
    assert body["status"] == "degraded"


def test_concurrent_probes_share_a_refresh_for_ten_seconds(monkeypatch):
    from types import SimpleNamespace

    now = 100
    monkeypatch.setattr(main, "time", SimpleNamespace(monotonic=lambda: now))
    calls = 0

    async def read():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return {"sample": calls}

    monkeypatch.setattr(main, "_read_health", read)

    async def probe():
        nonlocal now
        assert await asyncio.gather(*(main.health() for _ in range(12))) == [{"sample": 1}] * 12
        now += 9.99
        assert await main.health() == {"sample": 1}
        now = 110
        assert await main.health() == {"sample": 2}

    asyncio.run(probe())
    assert calls == 2


def test_old_open_alerts_still_count_but_resolved_and_suppressed_do_not(monkeypatch):
    main.pool = _Pool()
    fetch = _Conn.fetchval

    async def with_alerts(self, sql, *args):
        if "FROM alert_log" not in sql:
            return await fetch(self, sql, *args)
        db = sqlite3.connect(":memory:")
        try:
            db.executescript("""
                CREATE TABLE alert_log (ts, disposition, resolved_at);
                INSERT INTO alert_log VALUES
                    (datetime('now', '-2 days'), 'open', NULL),
                    (datetime('now', '-3 hours'), 'acknowledged', NULL),
                    (datetime('now'), 'resolved', datetime('now')),
                    (datetime('now'), 'suppressed', NULL);
            """)
            return db.execute(sql).fetchone()[0]
        finally:
            db.close()

    monkeypatch.setattr(_Conn, "fetchval", with_alerts)
    assert asyncio.run(main.health())["checks"]["active_alerts_1h"] == 2


@pytest.mark.parametrize("fault", ["no free connection", "a query without an answer"])
def test_health_gives_up_soon_and_waiting_callers_share_the_failure(monkeypatch, fault):
    reads = 0

    class Stuck:
        def __init__(self, **_options):
            nonlocal reads
            reads += 1

        async def __aenter__(self):
            if fault == "no free connection":
                await asyncio.Event().wait()
            return self

        async def __aexit__(self, *exc):
            return False

        async def fetchval(self, *_args):
            await asyncio.Event().wait()

    class Pool:
        acquire = Stuck

    monkeypatch.setattr(main, "HEALTH_TIMEOUT_S", 0.05, raising=False)
    monkeypatch.setattr(main, "pool", Pool())
    now = main.time.monotonic()

    async def probe():
        answers = await asyncio.wait_for(asyncio.gather(*(main.health() for _ in range(12)), return_exceptions=True), 5)
        assert all(isinstance(answer, OSError) for answer in answers)  # the handler makes a 503 of it
        assert reads == 1
        main._health_cache = (now - 1, None)  # the moment is over
        main.pool = _Pool()
        assert (await main.health())["checks"]["climate_age_seconds"] == 4

    asyncio.run(probe())
