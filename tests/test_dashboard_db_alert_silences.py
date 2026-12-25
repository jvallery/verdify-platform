"""Alert silences on production's schema, with the owning alert code reading and writing as the ingestor's login.

It covers the checks that refuse a leak_detected silence and an empty reason, the login's read-only grant, the monitor's
read (unexpired rows only), _like against PostgreSQL's LIKE, and a silenced soil_dryout that closes as suppressed, raises
nothing while the silence holds and raises again once it has ended.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta

import campaign_schema as campaign
import pytest
from alert_lifecycle_harness import load_alert_lifecycle
from test_alert_silences import DRYOUT, dryout_alert

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

LIKE_CASES = (
    ("soil.%", "soil.west"),
    ("soil.%", "soil"),
    ("%", ""),
    ("", "x"),
    ("soil._est", "soil.west"),
    ("soil._est", "soil.wwest"),
    ("soil.south\\_1", "soil.south_1"),
    ("soil.south\\_1", "soil.southX1"),
    ("100\\%", "100%"),
    ("100\\%", "1000"),
    ("Soil.%", "soil.west"),
    ("a%b%c", "aXXbYYc"),
    ("a%b%c", "aXXcYYb"),
    ("%south_1%", "soil.south_1.soil_moisture_south_1"),
)


async def constraints_and_grant(ns, conn, ingestor) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "INSERT INTO alert_silence (alert_type, until, reason, actor) VALUES ('leak_detected', now() + interval "
            "'1 day', 'never', 'test')"
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "INSERT INTO alert_silence (alert_type, until, reason, actor) VALUES ('soil_dryout', now(), '', 'test')"
        )
    for write in (
        "INSERT INTO alert_silence (alert_type, until, reason, actor) VALUES ('x', now(), 'r', 'a')",
        "UPDATE alert_silence SET until = now()",
        "DELETE FROM alert_silence",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await ingestor.execute(write)


async def read_and_like(ns, conn, ingestor) -> None:
    await conn.execute(
        "INSERT INTO alert_silence (alert_type, sensor_pattern, until, reason, actor) VALUES "
        "('sensor_offline', NULL, now() + interval '1 day', 'shorter', 'test'), "
        "('sensor_offline', 'climate.%', now() + interval '2 days', 'longest', 'test'), "
        "('sensor_offline', NULL, now() - interval '1 second', 'ended', 'test')"
    )
    silences = await ns["_active_alert_silences"](ingestor)
    assert [s["reason"] for s in silences] == ["longest", "shorter"]  # unexpired only, the longest first
    assert set(silences[0].keys()) == {"id", "alert_type", "sensor_pattern", "until", "reason"}
    for pattern, value in LIKE_CASES:
        assert ns["_like"](pattern, value) is await conn.fetchval("SELECT $2::text LIKE $1::text", pattern, value)


async def silenced_dryout(ns, conn, ingestor) -> None:
    await conn.execute(
        "INSERT INTO alert_silence (alert_type, sensor_pattern, until, reason, actor) "
        "VALUES ('soil_dryout', 'soil.south\\_1.%', now() + interval '1 hour', 'reorganizing', 'jason')"
    )
    [row] = await conn.fetch(
        "INSERT INTO alert_log (ts, alert_type, severity, category, sensor_id, zone, message, source, disposition) "
        "VALUES (now() - interval '1 hour', $1, 'critical', 'sensor', $2, 'south', 'SOIL DRYOUT', 'system', 'open') "
        "RETURNING id",
        *DRYOUT,
    )

    async def cycle(when):
        silences = await ns["_active_alert_silences"](ingestor)
        return await ns["_sync_monitor_alerts"](
            ingestor,
            [dryout_alert()],
            silences=silences,
            now=when,
        )

    now = datetime.now(UTC)
    assert await cycle(now) == {"new": 0, "escalated": 0, "resolved": 0, "suppressed": 1}
    closed = await conn.fetchrow("SELECT * FROM alert_log WHERE id = $1", row["id"])
    silence_id = await conn.fetchval("SELECT id FROM alert_silence WHERE reason = 'reorganizing'")
    assert closed["disposition"] == "suppressed" and closed["resolved_by"] == "system"
    assert closed["resolved_at"] is not None and closed["resolution"].startswith(
        f"suppressed: alert_silence {silence_id} until "
    )
    assert closed["resolution"].endswith(" UTC (reorganizing)")
    assert await cycle(now) == {"new": 0, "escalated": 0, "resolved": 0, "suppressed": 0}
    assert await conn.fetchval("SELECT count(*) FROM alert_log") == 1
    # The silence ends: the rule applies again with no further action.
    await conn.execute("UPDATE alert_silence SET until = now() - interval '1 second' WHERE id = $1", silence_id)
    assert (await cycle(now + timedelta(seconds=1)))["new"] == 1
    assert await conn.fetchval("SELECT count(*) FROM alert_log WHERE resolved_at IS NULL") == 1


def test_alert_silences_on_postgres(campaign_dsn):
    ns = load_alert_lifecycle()

    async def scenario():
        conn = await asyncpg.connect(campaign_dsn, user=campaign.OWNER)
        ingestor = await asyncpg.connect(campaign_dsn, user="verdify_ingestor_runtime_login")
        try:
            for step in (constraints_and_grant, read_and_like, silenced_dryout):
                await campaign.empty(conn)
                await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
                await step(ns, conn, ingestor)
        finally:
            await ingestor.close()
            await conn.close()

    asyncio.run(scenario())
