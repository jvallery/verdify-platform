"""How many wall runs a week the pots need (#2193): the rule on what the probes and the meter recorded, no database.

The November runs are the recorded ones: the water never reached the probe, so the answer names the emitter and gives no
number. The runs after them are made up. tests/test_dashboard_db_irrigation_reads.py runs the SQL.
"""

from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import jsonschema
import pytest
import yaml

from verdify_schemas import watering_need as wn
from verdify_services.irrigation import need as service
from verdify_services.irrigation import runs

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = yaml.safe_load((ROOT / "docs/design/dashboard/openapi/dashboard-api.v1.yaml").read_text())
if str(ROOT / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "api"))
DENVER = ZoneInfo("America/Denver")
MIN = timedelta(minutes=1)
SOUTH, WEST = "soil_moisture_south_1", "soil_moisture_west"
# Start, gallons, and the probe's median before the run; the next run's is the one a day later.
RECORDED = (
    ("2026-11-07 06:46", 29, 19.5),
    ("2026-11-08 06:46", 31, 19.5),
    ("2026-11-09 06:46", 30, 19.5),
    ("2026-11-10 06:46", 30, 19.5),
    ("2026-11-11 06:46", 27, 19.4),
    ("2026-11-12 06:46", 26, 19.3),
    ("2026-11-13 06:46", 31, 19.2),
    ("2026-11-14 06:46", 27, 19.1),
)


def den(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=DENVER).astimezone(UTC)


class House:
    """An in-memory connection: wall runs, one meter delta each, and the probes' medians by the window's start."""

    def __init__(self, at: str, trusted=(SOUTH,)):
        self.at, self.trusted = den(at), trusted
        self.rows, self.deltas, self.levels = [], [], {}
        self.slots = [{"days": 85, "enabled": True, "updated_at": den("2026-10-01 08:00"), "planned_s": 600}]

    def run(self, start: str, gal, line_id="L01", minutes=10, klass="meter_attributed"):
        started = den(start)
        ended = started + minutes * MIN
        self.rows.append(
            {
                "id": len(self.rows),
                "line_id": line_id,
                "slot_id": 4,
                "cause": "schedule",
                "open_s": minutes * 60,
                "started_at": started,
                "ended_at": ended,
            }
        )
        if gal is not None:
            self.deltas.append(
                {
                    "water_event_id": len(self.deltas),
                    "ts": ended,
                    "prior_ts": started,
                    "delta_gal": gal,
                    "attribution_class": klass,
                }
            )

    def level(self, start: datetime, value, probe=SOUTH):
        self.levels[start, probe] = value

    def watered(self, start: str, before, after, gal=30, probe=SOUTH):
        """A run with the medians before it and a day later."""
        self.run(start, gal)
        self.level(den(start) - wn.WINDOW, before, probe)
        self.level(den(start) - wn.WINDOW + wn.DAY, after, probe)

    @asynccontextmanager
    async def transaction(self, **modes):
        assert modes == {"isolation": "repeatable_read", "readonly": True}
        yield

    async def fetchval(self, sql):
        assert sql == "SELECT now()"
        return self.at

    async def fetch(self, sql, *args):
        if sql == wn._TRUSTED_SQL:
            return [{"sensor_id": f"climate.{probe}"} for probe in self.trusted]
        if sql == wn._WATERINGS_SQL:
            _house, lines, at, lookback = args
            return [
                row
                for row in sorted(self.rows, key=lambda row: row["started_at"])
                if row["line_id"] in lines and row["started_at"] > at - lookback and row["ended_at"] <= at
            ]
        if sql == wn._DELTAS_SQL:
            return [row for row in self.deltas if args[1] < row["ts"] <= args[2]]
        if sql == wn._SCHEDULED_SQL:
            return self.slots
        assert sql == wn._MEDIANS_SQL
        return [{"at": at, **{probe: self.levels.get((at, probe)) for probe in wn.WALL_PROBES}} for at in args[0]]


def need(house: House) -> wn.WateringNeed:
    return asyncio.run(service.need(house))


def recorded(at: str) -> House:
    house = House(at)
    for start, gal, before in RECORDED:
        house.run(start, gal)
        house.level(den(start) - wn.WINDOW, before)
        house.level(den(start) + 55 * MIN, before)  # an hour after the end of a run of 10 minutes
    return house


def test_the_recorded_november_runs_did_not_reach_the_probe_so_there_is_no_number():
    house = recorded("2026-11-14 12:00")
    house.level(den("2026-11-14 06:00"), 19.1)
    answer = need(house)
    assert (answer.status, answer.runs_needed, answer.runs_scheduled) == ("check_emitter", None, 4)
    assert [(run.gal, run.readings[0].status) for run in answer.runs] == [
        (27, "not_measured"),  # a day has not passed
        (31, "check_emitter"),
        (26, "check_emitter"),
        (27, "check_emitter"),
    ]
    newest = answer.runs[1].readings[0]
    assert (newest.before_pct, newest.after_pct, newest.rise_pct) == (19.2, 19.1, -0.1)
    assert [probe.morning_pct for probe in answer.probes] == [19.1]


def test_two_runs_a_week_when_a_run_lifts_the_pot_and_it_falls_slowly():
    house = House("2026-12-05 12:00")
    house.watered("2026-12-01 07:00", 42.0, 46.0)
    house.level(den("2026-12-05 12:00") - wn.WINDOW, 43.0)
    answer = need(house)
    reading = answer.runs[0].readings[0]
    # 3.0 points in 3.2 days; 7 x 0.94 / (4 + 0.94) = 1.3, so two.
    assert (reading.status, reading.rise_pct, reading.fall_pct_per_day) == ("measured", 4.0, 0.94)
    assert (answer.status, answer.runs_needed) == ("needs", 2)
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/components/schemas/WateringNeed", "components": OPENAPI["components"]}
    )
    assert list(validator.iter_errors(answer.model_dump(mode="json"))) == []


def test_the_last_four_metered_runs_count_and_an_unmetered_run_still_ends_the_fall():
    house = House("2026-12-20 12:00")
    for day in (1, 4, 7, 10, 13):
        house.watered(f"2026-12-{day:02} 07:00", 42.0, 44.0)
    house.run("2026-12-16 07:00", None)
    house.level(den("2026-12-16 07:00") - wn.WINDOW, 43.0)
    answer = need(house)
    assert [run.started_at.astimezone(DENVER).day for run in answer.runs] == [13, 10, 7, 4]
    assert answer.runs[0].readings[0].fall_pct_per_day == 0.5  # to the unmetered run, not to today
    assert answer.runs_needed == 3  # rise 2, falls 0.5, 1, 1, 1


def test_a_run_followed_by_another_within_a_day_is_not_measured():
    house = House("2026-12-03 12:00")
    house.watered("2026-12-01 07:00", 42.0, 46.0)
    house.run("2026-12-01 18:00", 5)
    answer = need(house)
    assert [run.readings[0].status for run in answer.runs] == ["not_measured", "not_measured"]
    assert (answer.status, answer.runs_needed) == ("not_measured", None)


def test_a_short_test_by_hand_is_no_run_and_never_names_the_emitter():
    house = House("2026-12-09 12:00")
    house.watered("2026-12-01 07:00", 42.0, 46.0)
    house.level(den("2026-12-05 12:00") - wn.WINDOW, 43.0)
    house.run("2026-12-05 12:00", 4, minutes=1)
    for moment in (-wn.WINDOW, 46 * MIN, wn.DAY - wn.WINDOW):  # the pot did not notice the minute of water
        house.level(den("2026-12-05 12:00") + moment, 43.0)
    answer = need(house)
    assert [run.gal for run in answer.runs] == [30]
    assert answer.runs[0].readings[0].fall_pct_per_day == 0.94  # up to the test, which is still a watering
    assert (answer.status, answer.runs_needed) == ("needs", 2)


def test_a_run_counts_from_half_the_shortest_enabled_schedule():
    def slot(planned_s, enabled):
        return {"planned_s": planned_s, "enabled": enabled}

    assert wn.shortest_open_s([slot(600, True), slot(960, True), slot(60, False)]) == 300
    assert wn.shortest_open_s([slot(600, False)]) == 300
    assert wn.shortest_open_s([]) == 0


def test_a_probe_that_was_silent_says_not_measured_and_never_zero():
    house = House("2026-12-05 12:00")
    house.run("2026-12-01 07:00", 30)
    answer = need(house)
    reading = answer.runs[0].readings[0]
    assert (reading.status, reading.before_pct, reading.rise_pct) == ("not_measured", None, None)
    assert (answer.status, answer.runs_needed, answer.probes[0].morning_pct) == ("not_measured", None, None)


def test_the_driest_pot_decides():
    house = House("2026-12-05 12:00", trusted=(SOUTH, WEST))
    now = den("2026-12-05 12:00") - wn.WINDOW
    house.watered("2026-12-01 07:00", 42.0, 46.0)
    house.level(now, 43.0)
    before = den("2026-12-01 07:00") - wn.WINDOW
    for start, value in ((before, 40.0), (before + wn.DAY, 42.0), (now, 36.0)):
        house.level(start, value, WEST)
    answer = need(house)
    assert [(probe.probe, probe.runs_needed) for probe in answer.probes] == [(SOUTH, 2), (WEST, 4)]
    assert answer.runs_needed == 4


def test_an_untrusted_probe_is_left_out():
    house = House("2026-12-05 12:00")
    house.watered("2026-12-01 07:00", 42.0, 46.0)
    house.watered("2026-12-01 07:00", 100.0, 100.0, probe=WEST)
    house.level(den("2026-12-05 12:00") - wn.WINDOW, 43.0)
    assert [probe.probe for probe in need(house).probes] == [SOUTH]


def reading(before, hour, after, later=None, days=None):
    return wn.probe_reading(SOUTH, before, hour, after, later, days)


def test_a_repair_ends_the_emitter_message_at_the_first_run_that_reaches_the_pot():
    reached = reading(40.0, 46.0, 44.0, 42.0, 2.0)
    missed = reading(40.0, 40.5, 40.5, 40.0, 2.0)
    silent = reading(None, None, None)
    assert missed.status == "check_emitter"
    assert wn.probe_need([reached, missed]) == ("needs", 2)
    assert wn.probe_need([silent, missed, reached]) == ("check_emitter", None)
    # The first reading that reached the pot has no fall yet.
    assert wn.probe_need([reading(40.0, 46.0, 44.0, 43.9, 0.2), missed]) == ("not_measured", None)


def test_the_emitter_is_named_only_when_the_probe_did_not_move_in_the_hour_either():
    assert reading(40.0, 40.5, 40.5).status == "check_emitter"
    assert reading(40.0, 40.0, 40.6).status == "measured"
    assert reading(40.0, 43.0, 40.0).status == "measured"  # it took the water and lost it within the day
    assert reading(40.0, None, 40.0).status == "not_measured"
    assert wn.probe_need([reading(40.0, 43.0, 40.0, 37.0, 1.0)]) == ("needs", 7)
    assert wn.probe_need([reading(40.0, 43.0, 40.0, 39.8, 1.0)]) == ("not_measured", None)


def test_a_run_into_a_wet_pot_gives_its_fall_but_no_rise():
    assert (reading(49.9, 56.0, 55.0).status, reading(50.0, 57.0, 56.0).status) == ("measured", "still_wet")
    dry, wet = reading(45.0, 52.0, 51.0, 50.0, 1.0), reading(59.0, 60.0, 59.0, 56.0, 1.0)
    assert wn.probe_need([wet, dry]) == ("still_wet", None)
    assert wn.probe_need([dry, wet]) == ("needs", 2)  # rise 6, falls 1 and 3
    # The level before the run is enough: nobody has to wait a day for it.
    assert wn.probe_need([reading(55.0, None, None), dry]) == ("still_wet", None)


def potted(weekdays: tuple[int, ...], fall: float, level: float, weeks: int) -> House:
    """The pot by the wall (#2193): a run lifts it by 7 points, it holds 60 % at most and falls evenly."""
    start = den("2026-11-30 07:00")  # a Monday
    house = House("2026-11-30 07:00")
    house.at = at = start + weeks * 7 * wn.DAY - timedelta(hours=2)
    house.slots = [{"days": sum(1 << day for day in weekdays), "enabled": True, "updated_at": start, "planned_s": 600}]
    levels: list[tuple[datetime, float]] = [(start - wn.DAY, level + fall)]

    def pot(moment: datetime) -> float:
        since, value = [item for item in levels if item[0] <= moment][-1]
        return value - fall * ((moment - since) / wn.DAY)

    for day in range(weeks * 7):
        if day % 7 in weekdays:
            begins = start + day * wn.DAY
            house.run(begins.astimezone(DENVER).strftime("%Y-%m-%d %H:%M"), 30)
            levels.append((begins, min(pot(begins - MIN) + 7, 60.0)))
    for row in house.rows:
        for moment in (-wn.WINDOW, 55 * MIN, wn.DAY - wn.WINDOW):
            house.level(row["started_at"] + moment, round(pot(row["started_at"] + moment), 1))
    house.level(at - wn.WINDOW, round(pot(at - wn.WINDOW), 1))
    return house


@pytest.mark.parametrize("fall", [0.58, 0.85])
@pytest.mark.parametrize("weekdays", [(0,), (2, 6), (0, 2, 4, 6), tuple(range(7))])
def test_a_full_pot_never_confirms_its_own_schedule(weekdays, fall):
    answer = need(potted(weekdays, fall, 59.0, 6))
    assert answer.runs_scheduled == len(weekdays)
    assert (answer.status, answer.runs_needed) == ("still_wet", None)


@pytest.mark.parametrize("fall", [0.58, 0.85])
def test_the_same_pot_needs_one_run_a_week_once_it_has_dried(fall):
    answer = need(potted((0,), fall, 45.0, 2))
    assert (answer.status, answer.runs_needed, answer.runs_scheduled) == ("needs", 1, 1)
    assert need(potted((0, 3), fall, 40.0, 1)).runs_needed == 1


@pytest.mark.parametrize(
    ("rise", "fall", "runs"),
    [(4.0, 0.0, 0), (4.0, -0.3, 0), (3.0, 0.5, 1), (3.0, 3.0, 4), (-1.0, 2.0, 7), (0.0, 0.5, None)],
)
def test_runs_needed_rounds_up(rise, fall, runs):
    assert wn.runs_needed(rise, fall) == runs


def test_the_stages_of_a_fertilized_run_are_one_watering():
    house = House("2026-11-06 12:00")
    for start, line_id in (("2026-11-06 09:40", "L01"), ("2026-11-06 09:52", "L02"), ("2026-11-06 10:04", "L01")):
        house.run(start, 5, line_id)
    house.run("2026-11-06 14:00", 5)
    assert [len(item.rows) for item in wn.waterings(house.rows)] == [3, 1]


def test_the_gallons_are_the_ones_the_run_ledger_shows():
    house = House("2026-11-06 12:00")
    house.run("2026-11-06 06:45", 29.5)
    house.run("2026-11-06 09:40", 5, klass="ambiguous_overlap")
    house.run("2026-11-06 11:00", None)
    for row, gal in zip(house.rows, (30, None, None), strict=True):
        part = runs.AttributedRun(runs.RelayRun(row["line_id"], row["started_at"], row["ended_at"]), row["cause"])
        assert wn.watering_gallons(wn.Watering((row,)), house.deltas) == gal
        assert runs.run_gallons(runs.RunGroup("L01", (part,)), runs.Deltas(house.deltas), False) == gal
    assert wn.MAX_DELTA_SPAN == runs.MAX_DELTA_SPAN
    assert wn.GREENHOUSE_ID == runs.GREENHOUSE_ID


def lasting(house: House):
    return asyncio.run(wn.lasting_difference(house))


def test_the_review_hears_of_a_difference_only_after_two_weeks():
    house = House("2026-12-30 12:00")
    for day in range(1, 29, 3):
        house.watered(f"2026-12-{day:02} 07:00", 42.0, 46.0)
    for days in (0, 7, 14):
        house.level(house.at - timedelta(days=days) - wn.WINDOW, 43.0)
    difference = lasting(house)
    assert difference is not None
    assert (difference.runs_needed, difference.runs_scheduled) == (3, 4)

    house.slots = [{"days": 0b0010101, "enabled": True, "updated_at": den("2026-10-01 08:00"), "planned_s": 600}]
    assert lasting(house) is None  # three scheduled, three needed
    house.slots = [{"days": 85, "enabled": True, "updated_at": den("2026-10-01 08:00"), "planned_s": 600}]
    house.slots.append({"days": 42, "enabled": False, "updated_at": den("2026-12-20 08:00"), "planned_s": 600})
    assert lasting(house) is None  # someone switched a schedule off ten days ago
    assert lasting(recorded("2026-11-14 12:00")) is None  # no number, no proposal


def test_the_route_serves_the_need_and_takes_no_parameter(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from operator_routes import irrigation_reads as routes
    from operator_routes import reads as read_routes

    async def connection():
        yield recorded("2026-11-14 12:00")

    app = FastAPI()
    app.include_router(routes.router, prefix="/v1")
    app.dependency_overrides[read_routes.connection] = connection
    response = TestClient(app).get("/v1/irrigation/need")
    assert response.status_code == 200
    assert response.json()["status"] == "check_emitter"
