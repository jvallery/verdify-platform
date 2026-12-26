"""The sun's day, the soil targets and the moisture estimator's readings on production's schema.

The band curves hang on the sunrise and sunset that the database computes. A person or an agent edits the soil targets
through the service, and the ingestor pages on the edited wilting point. The estimator's view reads the action log of
every firmware that wrote one.
"""

import json
import os
from datetime import UTC, date, datetime, timedelta

import pytest
from test_dashboard_db_settings_reads import DASHBOARD, MCP, PERSON, STEWARD, scenario

from verdify_services import soil

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

# Published sunrise, solar noon and sunset, as minutes of the local day.
EVENTS = {
    date(2026, 3, 20): (7 * 60 + 5, 13 * 60 + 8, 19 * 60 + 12),
    date(2026, 6, 21): (5 * 60 + 31, 13 * 60 + 2, 20 * 60 + 33),
    date(2026, 9, 22): (6 * 60 + 47, 12 * 60 + 53, 18 * 60 + 59),
    date(2026, 12, 21): (7 * 60 + 19, 11 * 60 + 58, 16 * 60 + 38),
}


@pytest.mark.parametrize("day", EVENTS)
def test_the_suns_day_is_right_within_five_minutes(campaign_dsn, day):
    async def body(conn, _):
        found = await conn.fetchrow(
            "SELECT fn_solar_sunrise_hour(noon) * 60 AS rise, fn_solar_sunset_hour(noon) * 60 AS set"
            "  FROM (SELECT ($1::date + time '12:00') AT TIME ZONE 'America/Denver' AS noon) d",
            day,
        )
        rise, dusk = found
        assert (rise, (rise + dusk) / 2, dusk) == pytest.approx(EVENTS[day], abs=5)
        # The phase runs 0 at sunrise, 1 at noon, 2 at sunset, and starts again at 4.
        for phase, minutes in enumerate((rise, (rise + dusk) / 2, dusk)):
            at = "($1::date + make_interval(secs => $2)) AT TIME ZONE 'America/Denver'"
            value = await conn.fetchval(f"SELECT fn_solar_phase({at})", day, minutes * 60)
            assert (value - phase + 2) % 4 == pytest.approx(2, abs=0.01)

    scenario(campaign_dsn, body)


TARGETS = """
INSERT INTO soil_moisture_targets (zone, wilt_pct, min_pct, max_pct, saturation_pct, probe_column, sensor_id, occupancy_zone)
VALUES ('south_1', 18, 35, 55, 75, 'soil_moisture_south_1', 'soil.south_1', 'south'),
       ('west', 18, 35, 55, 75, 'soil_moisture_west', 'soil.west', 'west')
"""


def test_an_edited_wilting_point_reaches_the_ingestor(campaign_dsn, monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(os.path.dirname(__file__), "..", "ingestor"))
    from tasks import _common

    async def body(conn, _):
        await conn.execute(TARGETS)
        for login, actor, zone, wilt in ((DASHBOARD, PERSON, "west", 22), (MCP, STEWARD, "south_1", 19)):
            session = await asyncpg.connect(campaign_dsn, user=login)
            try:
                await soil.set_target(session, actor, zone, {"wilt_pct": wilt}, "a drier pot", None)
                # The table refuses a wrong order and a moved probe, also when the service does not.
                with pytest.raises(asyncpg.CheckViolationError):
                    await session.execute("UPDATE soil_moisture_targets SET wilt_pct = 60")
                for refused in (
                    "UPDATE soil_moisture_targets SET probe_column = 'soil_moisture_west'",
                    "DELETE FROM soil_moisture_targets",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await session.execute(refused)
            finally:
                await session.close()
        ingestor = await asyncpg.connect(campaign_dsn, user="verdify_ingestor_runtime_login")
        try:
            rows = await ingestor.fetch(_common.SOIL_DRYOUT_TARGETS_SQL)
        finally:
            await ingestor.close()
        probes = _common.soil_dryout_probes(rows)
        assert {(column, wilt) for column, _, _, _, wilt in probes} == {
            ("soil_moisture_west", 22),
            ("soil_moisture_south_1", 19),
        }

    scenario(campaign_dsn, body)


HELD = {
    "action": "vent_dehum",
    "reason": "vent_plus_heat_hold",
    "vent_vpd_gain_kpa": 0.030,
    "heat_vpd_gain_kpa": 0.020,
    "vent_held_vpd_gain_kpa": 0.055,
    "hold_required": True,
    "outdoor_fresh": True,
    "vent_overcools": True,
    "heat_assist_corun": True,
    "heat_assist_active": True,
    "heat_assist_timer_s": 300,
}
# The older firmware sent neither of the two fields of the hold.
VENT = {key: value for key, value in HELD.items() if key not in ("vent_held_vpd_gain_kpa", "hold_required")}
READINGS = [
    # estimator object in the log, whether it is one, expected gain
    (None, False, None),
    (json.dumps(HELD), False, None),  # the text that was never parsed
    ({"raw": "unparseable"}, True, None),
    (VENT | {"reason": "vent_plus_heat"}, True, 0.030),
    (VENT | {"action": "heat_assist", "reason": "heat_assist"}, True, 0.020),
    (HELD, True, 0.055),
    (VENT | {"action": "none", "reason": "no_effective_action"}, True, None),
]


def test_the_estimators_view_reads_the_log_of_every_firmware(campaign_dsn):
    start = datetime(2026, 1, 15, 9, tzinfo=UTC)

    async def body(conn, _):
        for i, (logged, _, _) in enumerate(READINGS):
            await conn.execute(
                "INSERT INTO climate_action_log (ts, greenhouse_id, climate_action, priority_axis, source_system_state)"
                " VALUES ($1, 'vallery', 'DEHUM_VENT', 'vpd', $2::jsonb)",
                start + timedelta(minutes=i),
                json.dumps({} if logged is None else {"climate_moisture_exchange": logged}),
            )
        rows = await conn.fetch("SELECT * FROM v_moisture_estimator_telemetry ORDER BY ts")
        assert [(row["mx_present"], row["expected_vpd_gain_kpa"]) for row in rows] == [r[1:] for r in READINGS]
        for (logged, present, _), row in zip(READINGS, rows, strict=True):
            sent = logged if present else {}
            assert (row["mx_action"], row["mx_reason"]) == (sent.get("action"), sent.get("reason"))
            for key in set(HELD) - {"action", "reason"}:
                assert row[key] == sent.get(key), key

    scenario(campaign_dsn, body)
