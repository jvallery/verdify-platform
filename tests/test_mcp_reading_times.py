"""MCP answers about the greenhouse carry full times and an age, so an old reading does not look like today's."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal

from test_mcp_audience_auth import clean_auth_env, mcp_server  # noqa: F401

THEN = datetime(2026, 12, 25, 21, 0, 5, 400000, tzinfo=UTC)
LOCAL = "2026-12-25T14:00:05-07:00"


class Conn:
    def __init__(self, rows, age=None):
        self.rows, self.age = rows, age

    async def fetch(self, sql, *args):
        return self.rows

    async def fetchval(self, sql, *args):
        assert "FROM climate ORDER BY ts DESC" in sql
        return self.age

    async def close(self):
        pass


def ask(server, monkeypatch, tool, rows, age=None):
    async def db():
        return Conn(rows, age)

    monkeypatch.setattr(server, "_db", db)
    return json.loads(asyncio.run(getattr(server, tool)()))


def test_a_relay_state_has_its_date_and_the_age_of_the_newest_climate_row(mcp_server, monkeypatch):  # noqa: F811
    rows = [{"equipment": "fan1", "state": True, "ts": THEN}]
    [row] = ask(mcp_server, monkeypatch, "equipment_state", rows, age=518400)
    assert row == {"equipment": "fan1", "state": True, "since": LOCAL, "climate_age_seconds": 518400}
    [row] = ask(mcp_server, monkeypatch, "equipment_state", rows)  # no climate row at all
    assert row["climate_age_seconds"] is None


def test_a_forecast_hour_has_its_date_and_when_it_was_fetched(mcp_server, monkeypatch):  # noqa: F811
    hour = datetime(2026, 7, 1, 20, tzinfo=UTC)
    [row] = ask(mcp_server, monkeypatch, "forecast", [{"ts": hour, "fetched_at": THEN, "temp": Decimal(41)}])
    assert (row["time"], row["fetched_at"], row["temp"]) == ("2026-07-01T14:00:00-06:00", LOCAL, "41")


def test_a_setting_has_the_date_of_its_value(mcp_server, monkeypatch):  # noqa: F811
    stored = {"parameter": "gl_main_lux_threshold", "value": Decimal("40000.000"), "source": "operator", "ts": THEN}
    [row] = ask(mcp_server, monkeypatch, "get_setpoints", [stored])
    assert row == {"parameter": stored["parameter"], "value": "40000.000", "source": "operator", "updated": LOCAL}
