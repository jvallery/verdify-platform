"""The alert lifecycle on production's schema, with the owning alert code writing as the ingestor's login.

It replays a month of a flapping soil probe, a long-offline probe and its return, the per-column rows of an older
release, the leak lifecycle and a missed watering whose line is switched off and on, and then reads the open rows. The
reservoir alert's query and the daily review's two queries run too. A write outside the ingestor's grants fails here.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timedelta

import campaign_schema as campaign
import pytest
from alert_lifecycle_harness import (
    DENVER,
    ROOT,
    load_alert_lifecycle,
    local,
    soil_counts,
    stale_sensor,
)

from verdify_schemas.alerts import RESERVOIR_CRITICAL_RANGE, RESERVOIR_RANGE
from verdify_services.alerts import OPEN_PREDICATE

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

WEST = ("soil_moisture_west", "soil_temp_west")
SOUTH = ("soil_moisture_south_1", "soil_temp_south_1")
ONE_COUNT = f"""
    SELECT count(*) FROM (
        SELECT alert_type, zone FROM alert_log WHERE {OPEN_PREDICATE}
         GROUP BY alert_type, zone HAVING bool_or(disposition = 'open')
    ) groups
"""


async def soil_cycle(ns, ingestor, when, *, silent=(), zones=("south", "west"), extra=()):
    alerts, keep_open, unpotted = ns["_soil_probe_offline_scan"](
        soil_counts(ns, silent), set(zones), when.astimezone(DENVER).hour
    )
    return await ns["_sync_monitor_alerts"](
        ingestor,
        [*alerts, *extra],
        keep_open_keys=keep_open,
        unpotted_keys=unpotted,
        now=when,
    )


async def leak_cycle(ns, ingestor):
    leak, refresh_only = await ns["_leak_cycle_alert"](ingestor)
    return await ns["_sync_monitor_alerts"](ingestor, [leak] if leak else [], refresh_only_keys=refresh_only)


async def rows(conn, sensor_id):
    found = await conn.fetch("SELECT * FROM alert_log WHERE sensor_id = $1 ORDER BY id", sensor_id)
    return [{**row, "details": json.loads(row["details"]) if row["details"] else None} for row in found]


def seen(row) -> datetime:
    return datetime.fromisoformat(row["details"]["last_seen_at"])


async def flap_replay(ns, conn, ingestor) -> None:
    """A month of a flapping west probe: one row, count 30, one in the one count."""
    for day in range(30):
        await soil_cycle(ns, ingestor, local(day, 8), silent=WEST)
        await soil_cycle(ns, ingestor, local(day, 14), silent=WEST)
        await soil_cycle(ns, ingestor, local(day, 23), silent=WEST)
        if day < 29:
            await soil_cycle(ns, ingestor, local(day + 1, 3))
    [row] = await rows(conn, "soil.west")
    assert row["resolved_at"] is None and row["disposition"] == "open" and row["zone"] == "west"
    assert row["details"]["count"] == 30 and seen(row) == local(29, 8)
    assert row["updated_at"] > row["created_at"]  # trg_alert_log_updated_at on the re-opens
    open_rows = await conn.fetch(
        f"SELECT alert_type, sensor_id, zone, disposition FROM alert_log WHERE {OPEN_PREDICATE}"
    )
    assert [(r["alert_type"], r["sensor_id"], r["disposition"]) for r in open_rows] == [
        ("soil_sensor_offline", "soil.west", "open")
    ]
    assert await conn.fetchval(ONE_COUNT) == 1


async def long_offline_and_return(ns, conn, ingestor) -> None:
    await soil_cycle(ns, ingestor, local(0, 8), silent=SOUTH)
    for day in range(1, 8):
        await soil_cycle(ns, ingestor, local(day, 8, 5), silent=SOUTH)
    [row] = await rows(conn, "soil.south_1")
    assert row["resolution"] == "auto-resolved: probe offline longer than 7 days" and row["resolved_by"] == "system"
    assert row["details"]["long_offline"] is True
    assert await conn.fetchval(f"SELECT count(*) FROM alert_log WHERE {OPEN_PREDICATE}") == 0
    await soil_cycle(ns, ingestor, local(9, 8), silent=SOUTH)
    assert await rows(conn, "soil.south_1") == [row]  # still offline: untouched
    await soil_cycle(ns, ingestor, local(10, 12))
    [returned] = await rows(conn, "soil.south_1")
    assert returned["details"]["long_offline"] is False and returned["resolved_at"] is not None
    await soil_cycle(ns, ingestor, local(11, 12), silent=SOUTH)
    [reopened] = await rows(conn, "soil.south_1")
    assert reopened["id"] == row["id"] and reopened["ts"] == row["ts"] and reopened["zone"] == "south"
    assert reopened["resolved_at"] is None and reopened["resolved_by"] is None and reopened["resolution"] is None
    assert reopened["details"]["count"] == 2 and seen(reopened) == local(11, 12)


async def deploy_cycle(ns, conn, ingestor) -> None:
    now = local(0, 7)
    await conn.execute(
        """
        INSERT INTO alert_log (ts, alert_type, severity, category, sensor_id, message, details, source, disposition)
        VALUES ($1, 'soil_sensor_offline', 'warning', 'sensor', 'soil.west.soil_moisture_west',
                'Soil sensor `soil_moisture_west` has no data for 30 min',
                '{"column": "soil_moisture_west", "sensor": "soil.west", "occupancy": "occupied"}', 'system', 'open'),
               ($2, 'sensor_offline', 'warning', 'sensor', 'climate.rh_south', 'Sensor `climate.rh_south` offline',
                '{"type": "humidity", "staleness_ratio": null}', 'system', 'open')
        """,
        now - timedelta(hours=1),
        now - timedelta(days=90),
    )
    raised = [stale_sensor("climate.rh_south", "humidity")]
    await soil_cycle(ns, ingestor, now, silent=WEST, extra=raised)
    [column] = await rows(conn, "soil.west.soil_moisture_west")
    assert column["resolution"] == "auto-resolved: replaced by the per-probe alert"
    [old] = await rows(conn, "climate.rh_south")
    assert old["resolution"] == "auto-resolved: probe offline longer than 7 days" and old["details"]["long_offline"]
    await soil_cycle(ns, ingestor, now + timedelta(minutes=5), silent=WEST, extra=raised)
    assert len(await rows(conn, "climate.rh_south")) == 1
    open_rows = await conn.fetch(f"SELECT sensor_id FROM alert_log WHERE {OPEN_PREDICATE}")
    assert [r["sensor_id"] for r in open_rows] == ["soil.west"]


async def soil_read(ns, conn, ingestor) -> None:
    await conn.execute(
        "INSERT INTO climate (ts, soil_moisture_south_1, soil_temp_south_1, soil_ec_south_1, soil_moisture_west) "
        "VALUES (now() - interval '5 minutes', 41.0, 68.0, 1.2, 38.0)"
    )
    alerts, keep_open, unpotted = await ns["_soil_probe_offline_cycle"](ingestor, {"south", "west"}, 12)
    assert {a["sensor_id"]: a["details"]["columns"] for a in alerts} == {
        "soil.south_1": ["soil_ph_south_1", "soil_salinity_south_1", "soil_tds_south_1"],
        "soil.west": ["soil_temp_west", "soil_ec_west", "soil_ph_west", "soil_salinity_west", "soil_tds_west"],
    }
    assert not keep_open and not unpotted


async def leak_lifecycle(ns, conn, ingestor) -> None:
    await conn.execute("INSERT INTO equipment_state (ts, equipment, state) VALUES (now(), 'leak_detected', true)")
    await leak_cycle(ns, ingestor)
    [row] = await rows(conn, "equipment.leak_detected")
    assert row["message"].startswith("Water flowing with every Verdify valve closed since ")
    raised_at = row["ts"]
    await conn.execute(
        """
        INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'leak_detected', false);
        """.strip(),
        raised_at + timedelta(minutes=1),
    )
    await conn.executemany(
        "INSERT INTO climate (ts, flow_gpm) VALUES ($1, $2)",
        [(raised_at + timedelta(minutes=minute), gpm) for minute, gpm in ((1, 1.1), (2, 0.0), (3, 0.0))],
    )
    await leak_cycle(ns, ingestor)
    [row] = await rows(conn, "equipment.leak_detected")
    stopped = raised_at + timedelta(minutes=3)
    assert row["resolved_at"] is None and datetime.fromisoformat(row["details"]["stopped_at"]) == stopped
    assert row["message"] == f"Flow stopped at {stopped.astimezone(DENVER):%H:%M}"
    await conn.execute("INSERT INTO climate (ts, flow_gpm) VALUES ($1, 0.6)", raised_at + timedelta(minutes=4))
    await leak_cycle(ns, ingestor)  # flow starts again: the same row, flowing text, stopped_at cleared
    [row] = await rows(conn, "equipment.leak_detected")
    assert row["details"]["stopped_at"] is None and row["message"].startswith("Water flowing with every Verdify")
    await conn.executemany(
        "INSERT INTO climate (ts, flow_gpm) VALUES ($1, $2)",
        [(raised_at + timedelta(minutes=minute), gpm) for minute, gpm in ((5, 0.0), (6, None), (7, 0.05), (8, 0.0))],
    )
    await leak_cycle(ns, ingestor)  # the second quiet reading after the last flow, a null skipped
    [row] = await rows(conn, "equipment.leak_detected")
    stopped = raised_at + timedelta(minutes=7)
    assert datetime.fromisoformat(row["details"]["stopped_at"]) == stopped
    assert row["message"] == f"Flow stopped at {stopped.astimezone(DENVER):%H:%M}"
    await conn.execute(
        "UPDATE alert_log SET acknowledged_at = now(), acknowledged_by = 'jason', disposition = 'acknowledged' "
        "WHERE id = $1 AND resolved_at IS NULL",
        row["id"],
    )
    await leak_cycle(ns, ingestor)
    [row] = await rows(conn, "equipment.leak_detected")
    assert row["resolved_at"] is None and row["disposition"] == "acknowledged"
    await conn.execute(
        "UPDATE alert_log SET resolved_at = now(), resolved_by = 'jason', resolution = 'hose', "
        "disposition = 'resolved' WHERE id = $1",
        row["id"],
    )
    await leak_cycle(ns, ingestor)
    [row] = await rows(conn, "equipment.leak_detected")
    assert row["resolved_at"] is not None


async def missed_run_on_a_line_switched_off_and_on(ns, conn, ingestor) -> None:
    """The row follows the line: a warning frees the firmware preflight, a critical blocks it and pages again."""
    preflight = (ROOT / "scripts/firmware-deploy-preflight.sh").read_text()
    [blocking] = re.findall(r'"(SELECT count\(\*\) FROM alert_log WHERE [^"]+)"', preflight)

    async def sync(severity):
        details = {"line_id": "L02", "slot_id": 5, "local_day": "2026-12-22", "planned_start": local(0, 11).isoformat()}
        envelope = {
            "alert_type": "irrigation_run_missed",
            "severity": severity,
            "category": "water",
            "sensor_id": "irrigation.L02",
            "zone": "wall",
            "message": "missed",
            "details": {**details, "rule": "reported_missed", "reason": "man", "consecutive_misses": 15},
        }
        await ns["_sync_monitor_alerts"](ingestor, [envelope])
        [row] = await rows(conn, "irrigation.L02")
        assert row["resolved_at"] is None
        return row["severity"], row["disposition"], await conn.fetchval(blocking)

    assert await sync("critical") == ("critical", "open", 1)
    assert await sync("warning") == ("warning", "open", 0)
    assert await sync("critical") == ("critical", "open", 1)
    await conn.execute("UPDATE alert_log SET acknowledged_at = now(), disposition = 'acknowledged'")
    assert await sync("critical") == ("critical", "acknowledged", 1)
    assert await sync("warning") == ("warning", "acknowledged", 0)
    assert await sync("critical") == ("critical", "open", 1)
    # The same open critical as a reservoir alert does not block: the reservoir has nothing to do with the controller.
    await conn.execute("UPDATE alert_log SET alert_type = 'reservoir_out_of_range'")
    assert await conn.fetchval(blocking) == 0


async def reservoir_read(ns, conn, ingestor) -> None:
    """More than a day of samples, oldest first, and none that lacks a value."""
    await conn.execute(
        "INSERT INTO climate (ts, hydro_ph, hydro_ec_us_cm) SELECT now() - n * interval '1 hour', 6.0, "
        "CASE WHEN n % 5 > 0 THEN 3700 END FROM generate_series(0, 60) n"
    )
    samples = await ingestor.fetch(ns["_RESERVOIR_SQL"])
    assert (samples[-1]["ph"], samples[-1]["ec_us_cm"]) == (6.0, 3700.0)
    assert ns["_reservoir_out"](samples, RESERVOIR_CRITICAL_RANGE) is True


async def the_reviews_reservoir(ns, conn, ingestor) -> None:
    """The daily review's last day in range: a day's mean counts, not one good sample on a day outside."""
    [query] = re.findall(
        r'_RESERVOIR_IN_RANGE_SQL = """(.+?)"""', (ROOT / "ingestor/tasks/heartbeat.py").read_text(), re.DOTALL
    )
    await conn.execute(
        """
        INSERT INTO climate (ts, hydro_ph, hydro_ec_us_cm)
        SELECT date_trunc('day', now(), 'America/Denver') + interval '6 hours' - make_interval(days => day, mins => n),
               6.0, CASE WHEN day >= 3 OR (day = 1 AND n = 0) THEN 1900 ELSE 3700 END
          FROM generate_series(1, 5) AS day, generate_series(0, 9) AS n
        """
    )
    limits = (*RESERVOIR_RANGE["ph"], *RESERVOIR_RANGE["ec_us_cm"])
    row = await ingestor.fetchrow(query, *limits)
    assert row["days"] == 3 and row["last_day"] == datetime.now(DENVER).date() - timedelta(days=3)


async def the_reviews_open_items(ns, conn, ingestor) -> None:
    """The daily review's query: every row nobody has closed, its age, its days of the last seven and who has seen it."""
    [query] = re.findall(
        r'_OPEN_ALERTS_SQL = """(.+?)"""', (ROOT / "ingestor/tasks/heartbeat.py").read_text(), re.DOTALL
    )
    await conn.execute(
        """
        INSERT INTO alert_log (ts, resolved_at, alert_type, severity, category, sensor_id, message, details, source,
                               disposition, acknowledged_by)
        SELECT noon - make_interval(days => opened), noon - make_interval(days => closed), kind, severity, 'system',
               subject, 'message', CASE WHEN count IS NOT NULL
                                        THEN jsonb_build_object('count', count, 'last_seen_at', noon) END,
               'system', disposition, acknowledged_by
          FROM (SELECT date_trunc('day', now(), 'America/Denver') + interval '12 hours' AS noon) AS today,
               (VALUES ('irrigation_run_missed', 'irrigation.L01', 'critical', 1, NULL::int, 'open', NULL::int, NULL),
                       ('irrigation_run_missed', 'irrigation.L01', 'warning', 3, 2, 'resolved', NULL, NULL),
                       ('irrigation_run_missed', 'irrigation.L01', 'warning', 9, 8, 'resolved', NULL, NULL),
                       ('irrigation_run_missed', 'irrigation.L02', 'warning', 1, 0, 'resolved', NULL, NULL),
                       ('sensor_offline', 'climate.temp_intake', 'warning', 40, NULL, 'open', 51, NULL),
                       ('house_cold', 'climate.house', 'warning', 2, NULL, 'acknowledged', NULL, 'operator'),
                       ('water_leak', 'water.site', 'warning', 1, NULL, 'acknowledged', NULL, 'agent:steward'),
                       ('deploy_override', NULL, 'info', 5, NULL, 'open', NULL, NULL),
                       ('vpd_stress', 'climate.south', 'warning', 1, NULL, 'suppressed', NULL, NULL))
               AS v (kind, subject, severity, opened, closed, disposition, count, acknowledged_by)
        """
    )
    found = await ingestor.fetch(query)
    assert [tuple(row[c] for c in ("severity", "subject", "acknowledged", "days", "times")) for row in found] == [
        ("critical", "irrigation.L01", False, 1, None),
        ("warning", "climate.temp_intake", False, 0, 51),  # opened again today in its old row
        ("warning", "climate.house", True, 2, None),
        ("warning", "water.site", False, 1, None),  # seen by an agent, by no person
        ("info", "deploy_override", False, 5, None),
    ]
    assert [row["days_of_7"] for row in found] == [4, 7, 3, 2, 6]


def test_alert_lifecycle_on_postgres(campaign_dsn):
    ns = load_alert_lifecycle()

    async def scenario():
        conn = await asyncpg.connect(campaign_dsn, user=campaign.OWNER)
        ingestor = await asyncpg.connect(campaign_dsn, user="verdify_ingestor_runtime_login")
        try:
            for step in (
                flap_replay,
                long_offline_and_return,
                deploy_cycle,
                soil_read,
                leak_lifecycle,
                missed_run_on_a_line_switched_off_and_on,
                reservoir_read,
                the_reviews_reservoir,
                the_reviews_open_items,
            ):
                await campaign.empty(conn)
                await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
                await step(ns, conn, ingestor)
        finally:
            await ingestor.close()
            await conn.close()

    asyncio.run(scenario())
