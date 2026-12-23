"""/health stays fast under probe traffic (jvallery/verdify-platform#1611).

The API latency SLO counts every api.verdify.ai request, and /health is most of
them. It used to read max(ts) over the whole climate hypertable (~0.8 s) on every
call.
"""

from __future__ import annotations

import asyncio
from importlib import util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = util.spec_from_file_location("verdify_api_main_health_1611", ROOT / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)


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

    def acquire(self):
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
