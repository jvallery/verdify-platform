"""MCP history: a cut answer keeps the newest rows and says so (the SQL is tested on production's schema in
tests/test_dashboard_db_mcp_settings.py)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from test_mcp_audience_auth import clean_auth_env, mcp_server  # noqa: F401

START = datetime(2026, 11, 2, tzinfo=UTC)


class Conn:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self.rows[: int(sql.rsplit(" ", 1)[1])]

    async def close(self):
        pass


@pytest.fixture()
def ask(mcp_server, monkeypatch):  # noqa: F811
    def run(rows, **arguments):
        conn = Conn(rows)

        async def db():
            return conn

        monkeypatch.setattr(mcp_server, "_db", db)
        return json.loads(asyncio.run(mcp_server.history(**arguments))), conn

    return run


def newest_first(count, **columns):
    return [{"time": START + timedelta(minutes=15 * i), **columns} for i in reversed(range(count))]


def test_a_cut_answer_has_the_newest_rows_and_a_note(ask):
    answer, conn = ask(newest_first(600, temp_f=70.0), hours=150)
    times = [row["time"] for row in answer["rows"]]
    assert len(times) == 500 and times == sorted(times)
    assert times[-1] == (START + timedelta(minutes=15 * 599)).isoformat()
    assert answer["truncated"] is True
    assert times[0] in answer["note"] and "newest" in answer["note"] and "150 h" in answer["note"]
    assert conn.calls[0][1] == (timedelta(minutes=15), timedelta(hours=150))


def test_a_cut_leaves_out_the_bucket_it_would_split(ask):
    relays = ("fan1", "fan2", "fog")
    rows = [{**row, "equipment": name} for row in newest_first(200) for name in relays]
    answer, _ = ask(rows, metric="equipment", hours=50)
    assert len(answer["rows"]) == 498  # 166 whole buckets
    assert [row["equipment"] for row in answer["rows"][:3]] == list(relays)


def test_a_whole_answer_says_that_it_is_whole(ask):
    answer, _ = ask(newest_first(96, temp_f=70.0))
    assert len(answer["rows"]) == 96 and answer["truncated"] is False and answer["note"] is None


@pytest.mark.parametrize("arguments", [{"metric": "nope"}, {"hours": 0}, {"resolution_min": 0}, {"hours": 10**12}])
def test_a_request_it_cannot_answer_reads_nothing(ask, arguments):
    answer, conn = ask([], **arguments)
    assert "error" in answer and conn.calls == []
