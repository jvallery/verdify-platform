"""VD-60 (#1173) on a private PostgreSQL: the three irrigation read tools as the MCP login.

The CI campaign step runs each ``tests/test_dashboard_db_*.py`` file against a fresh loopback PostgreSQL
and hands it over in ``VERDIFY_ISOLATED_TEST_DSN``; without one this module skips. The database and its fixture rows are
tests/test_dashboard_db_irrigation_reads.py's, and the tools run through ``mcp/server.py`` under the FastMCP stub.
"""

from __future__ import annotations

import json

import irrigation_db_support as support
import pytest
from test_dashboard_db_irrigation_reads import (
    DSN,
    MCP,
    PERSON,
    H,
    as_login,
    connect,
    database,  # noqa: F401
    scenario,
)
from test_mcp_audience_auth import mcp_server, mcp_types  # noqa: F401

from verdify_schemas import irrigation as irr
from verdify_services.irrigation import reads as water

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(DSN is None, reason="needs VERDIFY_ISOLATED_TEST_DSN (campaign private PostgreSQL)")


@pytest.fixture()
def tools(mcp_server, mcp_types, monkeypatch):  # noqa: F811
    """The MCP tools on a connection as the MCP login."""

    async def db():
        return await connect(MCP)

    monkeypatch.setattr(mcp_server, "_db", db)
    return mcp_server


def tool_body(result) -> dict:
    assert result.isError is False, result.content[0].text
    return json.loads(result.content[0].text)


def test_the_tools_return_the_services_json(database, tools):  # noqa: F811
    async def body(f):
        await f.reporting(water_total_gal=100.0, flow_gpm=0.0, mister_water_today=12.0)
        await f.state("irr_engine", "false", f.at - H)
        started, ended = f.today_at(0.3), f.today_at(0.4)
        await f.run("drip_wall", started, ended)
        today = support.local_day(f.at)

        async def direct(conn):
            return (
                await water.agenda(conn, PERSON, days=7, past_days=0),
                await water.minutes(conn, PERSON, today, today, "line"),
                await water.runs(conn, PERSON, f.at - 24 * H, f.at),
            )

        agenda, minutes, runs = await as_login(MCP, direct)
        status = water.IrrigationStatus.model_validate(tool_body(await tools.irrigation_status()))
        assert [line.line_id for line in status.lines] == list(irr.LINE_IDS)
        schedule = tool_body(await tools.irrigation_schedule())
        assert schedule == agenda.model_dump(mode="json", by_alias=True)
        assert schedule["counts"]["max_schedules"] == 24
        assert set(schedule["bounds"]) == {"drip", "fert_drip", "mister", "fert_mister"}
        by_day = tool_body(
            await tools.irrigation_history("minutes", today.isoformat(), today.isoformat(), group_by="line")
        )
        assert by_day == minutes.model_dump(mode="json", by_alias=True)
        assert by_day["from"] == today.isoformat() and any(row["group"] == "L01" for row in by_day["rows"])
        page = tool_body(
            await tools.irrigation_history("runs", (f.at - 24 * H).isoformat(), f.at.isoformat(), line="L01")
        )
        assert page == runs.model_dump(mode="json", by_alias=True)
        assert [item["line_id"] for item in page["items"]] == ["L01"]

    scenario(database, body)


def test_the_tools_refuse_as_the_design_says(database, tools):  # noqa: F811
    async def body(f):
        await f.reporting()
        wide = await tools.irrigation_history("runs", (f.at - 40 * 24 * H).isoformat(), f.at.isoformat())
        assert wide.isError is True and json.loads(wide.content[0].text)["code"] == "window_too_large"
        foreign = await tools.irrigation_history("minutes", "2026-11-01", "2026-11-02", outcome="ok")
        problem_body = json.loads(foreign.content[0].text)
        assert foreign.isError is True and (problem_body["code"], problem_body["field"]) == (
            "invalid_request",
            "outcome",
        )

    scenario(database, body)
