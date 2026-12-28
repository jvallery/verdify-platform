"""The MCP set_setting, settings, activity and alerts tools on production's schema.

The tools run through mcp/server.py under the FastMCP stub, on connections of the MCP's login, so a statement production
would refuse fails here too. A person's settings are written as the dashboard's login.

It covers an agent's write of an operator switch and its Activity row, the refusal of an agent's climate write (no agent
writes a climate value), the manual rule, replay and request_id_reused, the merged alert list against the one count, and
history's five reads.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import campaign_schema as campaign
import pytest
from test_dashboard_db_settings_reads import DASHBOARD, MCP, alert, as_login
from test_mcp_settings_tools import body, iris, run_as, server, steward  # noqa: F401

from verdify_schemas.tunable_registry import REGISTRY
from verdify_services import alerts as alerts_service
from verdify_services import reads, settings
from verdify_services.actor import Actor

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

PARAM = "outdoor_staleness_max_s"  # a climate setting: an agent may not write it (climate refactor 4.2)
SWITCH = "sw_occupancy_inhibit"  # an operator switch: the only settings an agent writes
PERSON = Actor.person("jason", "operator")


async def _as_owner(dsn_value, work):
    conn = await asyncpg.connect(dsn_value, user=campaign.OWNER)
    try:
        return await work(conn)
    finally:
        await conn.close()


def owner(dsn_value, work):
    """Fixture rows and readbacks, as the database owner."""
    return asyncio.run(_as_owner(dsn_value, work))


def rows(dsn_value, sql, *args) -> list[dict]:
    async def fetch(conn):
        return [dict(row) for row in await conn.fetch(sql, *args)]

    return owner(dsn_value, fetch)


@pytest.fixture(autouse=True)
def tools(server, campaign_dsn, monkeypatch):  # noqa: F811
    """Every tool connection is the MCP's login; each test starts on empty tables."""

    async def db():
        return await asyncpg.connect(campaign_dsn, user=MCP)

    monkeypatch.setattr(server, "_db", db)

    async def empty(conn):
        await campaign.empty(conn)
        await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")

    owner(campaign_dsn, empty)


def person_holds_manual(value: float = 120.0, param: str = PARAM) -> None:
    asyncio.run(as_login(DASHBOARD, settings.write, PERSON, param, value, True, "holding for the vanda", None))


def desired_rows(dsn_value) -> list[dict]:
    return rows(dsn_value, "SELECT value, manual, source, actor FROM desired_state ORDER BY id")


def activity_rows(dsn_value) -> list[dict]:
    fetched = rows(
        dsn_value,
        "SELECT source, actor, action, target, detail::text AS detail, reason FROM activity_log ORDER BY id",
    )
    return [{**row, "detail": json.loads(row["detail"])} for row in fetched]


# ── An agent's write ────────────────────────────────────────────────────────


def test_an_agents_switch_write_is_attributed_and_shows_in_activity(server, campaign_dsn):  # noqa: F811
    result = run_as(server, steward(server), server.set_setting(SWITCH, 0.0, reason="people in the house"))
    assert result.isError is False, body(result)
    stored = body(result)
    assert (stored["value"], stored["manual"], stored["state"]) == (0.0, False, "requested")
    assert stored["actor"] == {"source": "agent:steward", "name": "steward"}
    assert "replayed" not in stored
    assert desired_rows(campaign_dsn) == [
        {"value": 0.0, "manual": False, "source": "agent:steward", "actor": "steward"}
    ]
    # Desired state only: never the fast path, and never a plan.
    assert rows(campaign_dsn, "SELECT 1 FROM setpoint_changes UNION ALL SELECT 1 FROM setpoint_plan") == []

    page = body(asyncio.run(server.activity(source="agent", target=SWITCH)))
    ((entry),) = page["items"]
    assert (entry["action"], entry["actor"]["source"], entry["state"]) == (
        "setting.write",
        "agent:steward",
        "requested",
    )
    assert entry["detail"]["manual"] == {"before": False, "after": False}
    assert entry["reason"] == "people in the house"

    # API-17 is the same function over the same row.
    async def api_17(conn):
        return await reads.activity_page(conn, source="agent:steward")

    assert owner(campaign_dsn, api_17).model_dump(mode="json")["items"] == page["items"]


@pytest.mark.parametrize("arguments", [{"value": 150.0}, {"release": True}], ids=["write", "release"])
@pytest.mark.parametrize("who", ["steward", "iris"])
def test_an_agents_climate_write_or_release_is_forbidden_and_stores_nothing(server, campaign_dsn, arguments, who):  # noqa: F811
    person_holds_manual()
    before = (desired_rows(campaign_dsn), activity_rows(campaign_dsn))
    actor = steward(server) if who == "steward" else iris(server)
    result = run_as(server, actor, server.set_setting(PARAM, **arguments))
    assert result.isError is True and body(result)["code"] == "forbidden"
    assert (desired_rows(campaign_dsn), activity_rows(campaign_dsn)) == before


def test_settings_reads_the_catalog_and_history_as_the_mcp_login(server, campaign_dsn):  # noqa: F811
    person_holds_manual(150.0)
    answer = body(asyncio.run(server.settings(param=PARAM)))
    ((row),) = answer["items"]
    assert (row["applied_from"], row["min"], row["max"], row["step"]) == ("manual", 120.0, 1800.0, 30.0)
    assert row["desired"]["manual"] is True
    assert [item["param"] for item in body(asyncio.run(server.settings(manual_only=True)))["items"]] == [PARAM]
    in_band = body(asyncio.run(server.settings(group="band_in_force")))["items"]
    assert in_band and {item["group"] for item in in_band} == {"band_in_force"}

    start = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    end = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    history = body(asyncio.run(server.settings(param=PARAM, since=start, until=end)))
    assert [item["value"] for item in history["desired"]] == [150.0]
    assert {"from", "to", "readback"} <= set(history) and "plan" not in history

    bad = asyncio.run(server.settings(param="not_a_setting", since=start, until=end))
    assert bad.isError is True and body(bad)["code"] == "not_found"


def test_an_irrigation_site_value_is_the_owners_from_the_dashboard(server, campaign_dsn):  # noqa: F811
    """Climate refactor 4.2: an agent's set_setting reaches only the operator switches, so the irrigation site values
    (set from the dashboard) refuse it; the irrigation tools themselves are unchanged."""
    site_rows = [spec for spec in REGISTRY.values() if spec.control_class == "irrigation_site"]
    assert site_rows
    for spec in site_rows:
        result = run_as(server, steward(server), server.set_setting(spec.name, float(spec.default)))
        assert result.isError is True and body(result)["code"] == "forbidden", spec.name
    assert desired_rows(campaign_dsn) == [] and activity_rows(campaign_dsn) == []


@pytest.mark.parametrize(
    ("param", "value", "code"),
    [("not_a_setting", 1.0, "unknown_target"), ("temp_low", 60.0, "read_only"), (SWITCH, 2.0, "out_of_range")],
)
def test_a_refusal_stores_nothing(server, campaign_dsn, param, value, code):  # noqa: F811
    result = run_as(server, steward(server), server.set_setting(param, value))
    assert result.isError is True and body(result)["code"] == code
    assert desired_rows(campaign_dsn) == [] and activity_rows(campaign_dsn) == []


def test_a_reason_postgresql_cannot_store_is_refused_and_stores_nothing(server, campaign_dsn):  # noqa: F811
    result = run_as(server, steward(server), server.set_setting(SWITCH, 0.0, reason="a\x00b"))
    assert result.isError is True
    assert (body(result)["code"], body(result)["field"]) == ("invalid_request", "reason")
    assert desired_rows(campaign_dsn) == [] and activity_rows(campaign_dsn) == []


def test_out_of_range_says_min_and_max(server, campaign_dsn):  # noqa: F811
    answer = body(run_as(server, steward(server), server.set_setting(SWITCH, 9.0)))
    assert (answer["code"], answer["min"], answer["max"], answer["retryable"]) == ("out_of_range", 0, 1, False)


# ── The manual rule ─────────────────────────────────────────────────────────


def test_an_agents_write_clears_a_persons_manual_and_activity_says_so(server, campaign_dsn):  # noqa: F811
    person_holds_manual(1.0, SWITCH)
    stored = body(run_as(server, steward(server), server.set_setting(SWITCH, 0.0)))
    assert (stored["manual"], stored["manual_before"]) == (False, True)
    assert activity_rows(campaign_dsn)[-1]["detail"]["manual"] == {"before": True, "after": False}


def test_an_agent_releases_a_switch_a_person_holds(server, campaign_dsn):  # noqa: F811
    person_holds_manual(1.0, SWITCH)
    released = body(run_as(server, steward(server), server.set_setting(SWITCH, release=True, reason="thanks")))
    assert (released["value"], released["state"], released["manual"], released["manual_before"]) == (
        None,
        "released",
        False,
        True,
    )
    row = activity_rows(campaign_dsn)[-1]
    assert (row["action"], row["source"], row["detail"]["manual"]) == (
        "setting.release",
        "agent:steward",
        {"before": True, "after": False},
    )


# ── Replays ─────────────────────────────────────────────────────────────────


def test_a_repeat_returns_the_stored_json_and_appends_nothing(server, campaign_dsn):  # noqa: F811
    request_id = str(uuid.uuid4())
    first = body(run_as(server, steward(server), server.set_setting(SWITCH, 0.0, request_id=request_id)))
    again = run_as(server, steward(server), server.set_setting(SWITCH, 0.0, request_id=request_id))
    assert again.isError is False
    answer = body(again)
    assert answer.pop("replayed") is True
    assert answer == first
    assert len(desired_rows(campaign_dsn)) == len(activity_rows(campaign_dsn)) == 1

    other = run_as(server, steward(server), server.set_setting(SWITCH, 1.0, request_id=request_id))
    assert other.isError is True and body(other)["code"] == "request_id_reused"
    assert len(desired_rows(campaign_dsn)) == len(activity_rows(campaign_dsn)) == 1


# ── alerts: one merged list and one count ───────────────────────────────────


def test_alerts_merges_acts_on_every_repeat_and_matches_the_one_count(server, campaign_dsn):  # noqa: F811
    now = datetime.now(UTC)
    ids = {}

    async def fixture(conn):
        ids["first"] = await alert(conn, now - timedelta(hours=3), "relay_stuck", "mister_south")
        ids["second"] = await alert(conn, now - timedelta(hours=1), "relay_stuck", "mister_south")
        ids["other"] = await alert(conn, now - timedelta(hours=2), "sensor_offline", "rh_south")
        ids["done"] = await alert(conn, now - timedelta(hours=2), "vpd_high", "house")
        await conn.execute(
            "UPDATE alert_log SET resolved_at = now(), resolved_by = 'jason', disposition = 'resolved' WHERE id = $1",
            ids["done"],
        )

    owner(campaign_dsn, fixture)

    async def open_count(conn):
        return await alerts_service.open_count(conn)

    listed = json.loads(asyncio.run(server.alerts("list")))
    merged = {row["alert_type"]: row for row in listed}
    assert (merged["relay_stuck"]["id"], merged["relay_stuck"]["count"]) == (ids["first"], 2)
    assert (merged["vpd_high"]["resolved"], merged["vpd_high"]["acknowledged"]) == (True, False)
    still_open = [row for row in listed if row["disposition"] == "open"]
    assert len(still_open) == owner(campaign_dsn, open_count).open == 2

    reply = json.loads(run_as(server, steward(server), server.alerts("acknowledge", ids["first"])))
    assert reply == {"ok": True, "alert_id": ids["first"], "action": "acknowledged"}
    assert rows(
        campaign_dsn,
        "SELECT DISTINCT disposition, acknowledged_by FROM alert_log WHERE alert_type = 'relay_stuck'",
    ) == [{"disposition": "acknowledged", "acknowledged_by": "agent:steward"}]
    assert owner(campaign_dsn, open_count).open == 1

    already = json.loads(run_as(server, steward(server), server.alerts("acknowledge", ids["done"])))
    assert already == {"ok": True, "alert_id": ids["done"], "action": "already_resolved"}
    missing = json.loads(run_as(server, steward(server), server.alerts("acknowledge", 999_999)))
    assert missing == {"error": "alert_id 999999 not found"}

    resolved = json.loads(run_as(server, steward(server), server.alerts("resolve", ids["other"], "new probe fitted")))
    assert resolved == {"ok": True, "alert_id": ids["other"], "action": "resolved"}
    assert rows(campaign_dsn, "SELECT resolved_by, resolution FROM alert_log WHERE id = $1", ids["other"]) == [
        {"resolved_by": "agent:steward", "resolution": "new probe fitted"}
    ]
    assert [row["action"] for row in activity_rows(campaign_dsn)] == ["alert.ack", "alert.ack", "alert.resolve"]


# ── history ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("metric", ["climate", "energy", "outdoor", "equipment", "diagnostics"])
def test_history_reads_every_metric_as_the_mcp_login(server, metric):  # noqa: F811
    assert json.loads(asyncio.run(server.history(metric=metric))) == {"rows": [], "truncated": False, "note": None}


def test_history_counts_a_relays_share_of_time_not_of_its_rows(server, campaign_dsn):  # noqa: F811
    """fan1 was on from before the window until 45 min ago and then for 6 min from 30 min ago; fan2 never changed."""

    async def events(conn):
        await conn.executemany(
            "INSERT INTO equipment_state (ts, equipment, state, greenhouse_id) "
            "VALUES (now() - make_interval(mins => $1), $2, $3, 'vallery')",
            [(300, "fan1", True), (45, "fan1", False), (30, "fan1", True), (24, "fan1", False), (300, "fan2", False)],
        )

    owner(campaign_dsn, events)
    answer = json.loads(asyncio.run(server.history(metric="equipment", hours=2, resolution_min=1)))
    shares = {}
    for row in answer["rows"]:
        shares.setdefault(row["equipment"], []).append(row["on_pct"])
    assert set(shares) == {"fan1", "fan2"} and set(shares["fan2"]) == {0.0}
    # 75 min + 6 min of the 120: by rows it would read 1 of 3.
    assert sum(shares["fan1"]) / 100 == pytest.approx(81, abs=1.5)
    assert len(shares["fan1"]) in (120, 121)
