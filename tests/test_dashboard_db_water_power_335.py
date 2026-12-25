"""Water and power are counted right (#2118 item B, #2200, #2201, #2202, #2235).

The world is a few local days of meter readings a minute apart, relay edges and power readings. The function of the
ingestor books them, and the views count them: a late gallon goes to the relay that closed last, a step after a gap
counts when the gap is long enough for it, a gap spoils a day only when the counter moved across it, and a source clock
may lead by up to two seconds.
"""

import asyncio
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from campaign_schema import OWNER

from verdify_services import reads

DENVER = ZoneInfo("America/Denver")
MODBUS = "shelly_modbus_source_v2"
CHANNELS = [f"sensor.shellyproem50_0123456789ab_energy_meter_{channel}_power" for channel in (0, 1)]
BOOK = "SELECT * FROM public.fn_runtime_materialize_water_meter_events('vallery', $1)"


def at(day: date, clock: str) -> datetime:
    return datetime.fromisoformat(f"{day} {clock}").replace(tzinfo=DENVER)


# Local days with water readings.
LAST_YEAR, TWO_COUNTERS = date(2025, 9, 9), date(2026, 2, 17)
LONG_GAP, KEPT_PRICE = date(2026, 8, 10), date(2026, 10, 16)
NO_ENERGY, NO_WATER_PRICE, NO_POWER_PRICE, FILLED_GAP = (date(2026, 7, day) for day in range(10, 14))
QUIET_GAP, MOVED_GAP, TWO_STEPS, BEFORE_MIDNIGHT, AFTER_MIDNIGHT, PLAIN, LATE, POWER = (
    date(2026, 11, day) for day in range(14, 22)
)
DAYS = (NO_ENERGY, NO_WATER_PRICE, NO_POWER_PRICE, FILLED_GAP, LONG_GAP, KEPT_PRICE)
DAYS += (QUIET_GAP, MOVED_GAP, TWO_STEPS, BEFORE_MIDNIGHT, AFTER_MIDNIGHT, PLAIN, LATE, POWER)

# No reading between these two moments. The counter shows what ran in between at the second one.
GAPS = [
    (at(FILLED_GAP, "13:00:00"), at(FILLED_GAP, "13:16:34")),
    (at(LONG_GAP, "08:21:00"), at(LONG_GAP, "20:21:00")),
    (at(QUIET_GAP, "13:00:00"), at(QUIET_GAP, "13:16:34")),
    (at(MOVED_GAP, "13:00:00"), at(MOVED_GAP, "13:16:34")),
    (at(TWO_STEPS, "08:00:00"), at(TWO_STEPS, "08:10:00")),
    (at(TWO_STEPS, "10:00:00"), at(TWO_STEPS, "10:10:00")),
    (at(BEFORE_MIDNIGHT, "23:50:00"), at(AFTER_MIDNIGHT, "00:10:00")),
]
# The gallons that the counter is higher at a reading than at the one before.
GALLONS = {
    **{at(day, "06:00:00"): 4 for day in (NO_ENERGY, NO_WATER_PRICE, NO_POWER_PRICE)},
    at(FILLED_GAP, "13:16:34"): 26,
    **{at(LONG_GAP, f"06:{minute}:00"): 17 for minute in (10, 20, 30, 40, 50)},
    at(LONG_GAP, "20:21:00"): 621,
    at(KEPT_PRICE, "06:01:00"): 9,
    at(QUIET_GAP, "06:01:00"): 3,
    at(QUIET_GAP, "09:00:00"): 2,
    at(MOVED_GAP, "13:16:34"): 3,
    at(TWO_STEPS, "08:10:00"): 50,  # ten minutes allow 50 gallons
    at(TWO_STEPS, "10:10:00"): 51,
    at(AFTER_MIDNIGHT, "00:10:00"): 4,
    at(PLAIN, "06:01:00"): 3,
    at(PLAIN, "07:05:00"): 5,
    at(PLAIN, "09:00:00"): 25,  # as many as one step may have
}
RUNS = [
    ("fog", at(KEPT_PRICE, "05:59:00"), at(KEPT_PRICE, "05:59:20")),  # 40 s before the minute with the 9 gallons
    ("fog", at(QUIET_GAP, "06:00:10"), at(QUIET_GAP, "06:00:50")),
    ("fog", at(MOVED_GAP, "12:59:00"), at(MOVED_GAP, "12:59:30")),
    ("fog", at(PLAIN, "06:00:10"), at(PLAIN, "06:00:50")),
    ("drip_wall", at(PLAIN, "07:00:10"), at(PLAIN, "07:10:10")),
]
# On LATE one gallon completes in a minute without a relay, some seconds after these valves closed. Who gets it?
LATE_GALLONS = [
    ({"mister_center": 40}, ["mister_center"]),
    ({"fog": 75}, ["fog"]),
    ({"fog": 76}, []),
    ({"mister_center": 90}, []),
    ({"mister_center": 60, "drip_wall": 30}, ["drip_wall"]),
    ({"mister_south": 20, "mister_west": 20}, ["mister_south", "mister_west"]),
]
for hour, (closed, _) in enumerate(LATE_GALLONS):
    minute = at(LATE, f"{hour:02d}:30:00")
    GALLONS[minute + timedelta(minutes=1)] = 1
    RUNS += [(relay, minute - timedelta(seconds=s + 60), minute - timedelta(seconds=s)) for relay, s in closed.items()]
# An OFF that repeats the state is no close, and a relay that is on takes the gallon from one that closed.
GALLONS[at(LATE, "10:31:00")] = GALLONS[at(LATE, "11:31:00")] = 1
RUNS += [
    ("fog", at(LATE, "11:29:00"), at(LATE, "11:29:50")),
    ("drip_wall", at(LATE, "11:30:10"), at(LATE, "11:30:40")),
]
EDGES = [(ts, relay, state) for relay, on, off in RUNS for ts, state in ((on, True), (off, False))]
EDGES.append((at(LATE, "10:29:50"), "fog", False))

# One power reading a day at noon and one a minute later that ends its interval:
# revision, seconds that the clocks of the two channels lead, their labels, and whether the reading counts.
READINGS = {
    date(2026, 12, 1): (MODBUS, (-1, -1), ("ok", "ok"), True),
    date(2026, 12, 2): (MODBUS, (0.9, -1), ("future", "ok"), True),
    date(2026, 12, 3): (MODBUS, (-1, 0.9), ("ok", "future"), True),
    date(2026, 12, 4): (MODBUS, (2, 2), ("future", "future"), True),
    date(2026, 12, 5): (MODBUS, (2.1, 0), ("future", "ok"), False),
    date(2026, 12, 6): (MODBUS, (0, 3600), ("ok", "future"), False),
    date(2026, 12, 7): (MODBUS, (-300, 0), ("ok", "ok"), False),
    date(2026, 12, 8): (MODBUS, (0.9, 0.9), ("missing", "future"), False),
    date(2026, 12, 9): ("another_meter", (0, 0), ("ok", "ok"), False),
    date(2026, 12, 10): (None, (0, 0), (None, None), None),
}
TWICE = date(2026, 12, 11)  # two readings at one moment


def water_readings() -> list[tuple[datetime, float]]:
    rows = [
        (at(LAST_YEAR, clock), total)
        for clock, total in (("10:00:00", 100.0), ("10:02:00", 109.0), ("10:04:00", 145.0), ("12:00:00", 286.0))
    ]
    # On 17 February two counters take turns, a minute apart.
    rows += [
        (at(TWO_COUNTERS, f"10:0{minute}:00"), float(total))
        for minute, total in enumerate((286, 287, 289, 0, 4, 292, 7, 296))
    ]
    rows.append((at(TWO_COUNTERS, "10:20:00"), 336.0))
    total = rows[-1][1]
    grid = {at(day, f"{m // 60:02d}:{m % 60:02d}:00") for day in DAYS for m in range(1440)}
    grid = {ts for ts in grid if not any(start < ts < end for start, end in GAPS)} | {end for _, end in GAPS}
    assert grid >= GALLONS.keys()
    for ts in sorted(grid):
        total += GALLONS.get(ts, 0)
        rows.append((ts, total))
    return rows


def power_readings() -> list[tuple]:
    def row(ts, revision, leads, labels, watts):
        clocks = [ts + timedelta(seconds=lead) for lead in leads]
        stored_sum = sum(watts) if labels == ("ok", "ok") else None
        return (ts, stored_sum, revision, *watts, *clocks, *CHANNELS, *labels)

    rows = []
    for minute in range(1440):  # the heater reads negative on the second channel; one reading in seven leads by 0.9 s
        labels = ("ok", "ok") if minute % 7 else ("ok", "future")
        watts = (3500.0, -500.0) if minute == 700 else (1000.0, -500.0)
        ts = at(POWER, f"{minute // 60:02d}:{minute % 60:02d}:00")
        rows.append(row(ts, MODBUS, (-0.1, -0.1 if minute % 7 else 0.9), labels, watts))
    for day, (revision, leads, labels, _) in READINGS.items():
        rows.append(row(at(day, "12:00:00"), revision, leads, labels, (1000.0, -500.0)))
        rows.append(row(at(day, "12:01:00"), revision, (0, 0), ("missing", "missing"), (0.0, 0.0)))
    rows += [row(at(TWICE, "12:00:00"), MODBUS, (0, 0), ("ok", "ok"), (1000.0, -500.0))] * 2
    rows.append(row(at(TWICE, "12:01:00"), MODBUS, (0, 0), ("missing", "missing"), (0.0, 0.0)))
    return rows


# The missing minutes of one gap came in later, with the last value.
FILL = f"""
INSERT INTO climate (ts, water_total_gal)
SELECT missing, water_total_gal
  FROM climate, generate_series(ts + interval '1 minute', ts + interval '16 minutes', interval '1 minute') missing
 WHERE ts = '{at(FILLED_GAP, "13:00:00")}'
"""
READS = {
    "events": "SELECT * FROM water_meter_events ORDER BY ts, event_type",
    "runs": "SELECT * FROM v_water_run_accounting ORDER BY run_start",
    "water": "SELECT * FROM v_water_attribution_daily",
    "energy": "SELECT * FROM v_energy_daily",
}


async def book(dsn, *throughs: datetime) -> None:
    """The ingestor books the readings up to each of these moments."""
    conn = await asyncpg.connect(dsn, user="verdify_ingestor_runtime_login")
    try:
        for through in throughs:
            await conn.fetch(BOOK, through)
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def world(campaign_dsn):
    async def build():
        conn = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            await conn.executemany("INSERT INTO climate (ts, water_total_gal) VALUES ($1, $2)", water_readings())
            await conn.executemany("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, $2, $3)", EDGES)
            await conn.executemany(
                "INSERT INTO energy (ts, watts_total, measurement_revision, ch0_power_w, ch1_power_w, ch0_source_ts, "
                "ch1_source_ts, ch0_entity_id, ch1_entity_id, ch0_quality, ch1_quality) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)",
                power_readings(),
            )
            await book(campaign_dsn, datetime.now(DENVER))
            await conn.execute(FILL)
            return {name: await conn.fetch(sql) for name, sql in READS.items()}
        finally:
            await conn.close()

    return SimpleNamespace(dsn=campaign_dsn, **asyncio.run(build()))


def on(rows, day):
    return next((dict(row) for row in rows if row["date"] == day), None)


def step(rows, ts):
    return next(dict(row) for row in rows if row["ts"] == ts and row["event_type"] == "delta")


def test_a_late_gallon_goes_to_the_relay_that_closed_last(world):
    for hour, (closed, relays) in enumerate(LATE_GALLONS):
        began = at(LATE, f"{hour:02d}:30:00")
        new = step(world.events, began + timedelta(minutes=1))
        assert (new["delta_gal"], new["quality_flag"]) == (1, "ok")
        assert new["candidate_relays"] == relays, closed
        if relays:
            last = began - timedelta(seconds=min(closed.values()))
            assert new["prior_ts"] == last - timedelta(microseconds=1)
            assert new["attribution_class"] == ("meter_attributed" if len(relays) == 1 else "ambiguous_overlap")
            assert new["attributed_scope"] == ("wall_irrigation" if relays == ["drip_wall"] else "climate_wetting")
        else:
            assert (new["prior_ts"], new["attribution_class"]) == (began, "manual_or_unattributed")
    assert step(world.events, at(LATE, "10:31:00"))["candidate_relays"] == []  # a repeated OFF
    running = step(world.events, at(LATE, "11:31:00"))
    assert (running["candidate_relays"], running["prior_ts"]) == (["drip_wall"], at(LATE, "11:30:00"))
    assert step(world.events, at(KEPT_PRICE, "06:01:00"))["candidate_relays"] == ["fog"]


def test_a_run_shows_its_last_gallon(world):
    [run] = [r for r in world.runs if r["relay_slug"] == "mister_center" and r["run_end"] == at(LATE, "00:29:20")]
    assert (run["run_classification"], run["meter_attributed_gal"]) == ("meter_attributed", 1)
    day = on(world.water, LATE)
    assert (day["house_water_gal"], day["climate_wetting_gal"], day["wall_irrigation_gal"]) == (3, 3, 2)


def test_a_step_after_a_gap_counts_when_the_gap_is_long_enough_for_it(world):
    for ts, gallons in (
        (at(MOVED_GAP, "13:16:34"), 3),
        (at(TWO_STEPS, "08:10:00"), 50),
        (at(LONG_GAP, "20:21:00"), 621),
        (at(AFTER_MIDNIGHT, "00:10:00"), 4),
        (at(LAST_YEAR, "12:00:00"), 141),
        (at(LAST_YEAR, "10:02:00"), 9),
        (at(TWO_COUNTERS, "10:20:00"), 40),
    ):
        new = step(world.events, ts)
        assert (new["delta_gal"], new["quality_flag"], new["candidate_relays"]) == (gallons, "ok", []), ts
    for ts, gallons in ((at(TWO_STEPS, "10:10:00"), 51), (at(LAST_YEAR, "10:04:00"), 36)):
        held = step(world.events, ts)
        assert (held["delta_gal"], held["quality_flag"]) == (0, "high_delta")
        assert json.loads(held["raw"])["held_delta_gal"] == gallons
    water = {day: on(world.water, day)["quality_filtered_meter_gal"] for day in DAYS}
    assert water == {
        NO_ENERGY: 4,
        NO_WATER_PRICE: 4,
        NO_POWER_PRICE: 4,
        FILLED_GAP: 26,
        LONG_GAP: 706,
        KEPT_PRICE: 9,
        QUIET_GAP: 5,
        MOVED_GAP: 3,
        TWO_STEPS: 50,
        BEFORE_MIDNIGHT: 0,
        AFTER_MIDNIGHT: 4,
        PLAIN: 33,
        LATE: 8,
        POWER: 0,
    }


def test_a_gap_spoils_the_day_only_when_the_counter_moved_across_it(world):
    complete = {row["date"] for row in world.water if row["available_for_scoring"] and row["date"] >= QUIET_GAP}
    assert complete == {QUIET_GAP, BEFORE_MIDNIGHT, PLAIN, LATE, POWER}
    quiet = on(world.water, QUIET_GAP)
    assert (quiet["climate_wetting_gal"], quiet["planning_water_gal"]) == (3, 3)
    filled = on(world.water, FILLED_GAP)
    assert (filled["ledger_quality"], filled["available_for_scoring"]) == ("discontinuous", False)


def test_the_dashboard_reads_the_same_days_from_their_own_rows(world):
    async def read(first):
        conn = await asyncpg.connect(world.dsn, user="verdify_dashboard_runtime_login")
        try:
            midnights = reads._midnights(first, (max(READINGS) - first).days + 1)
            return await conn.fetch(reads._WATER_DAYS_SQL, "vallery", first, max(READINGS), midnights)
        finally:
            await conn.close()

    view = {
        row["date"]: (
            row["quality_filtered_meter_gal"],
            row["manual_or_unattributed_gal"],
            row["available_for_scoring"],
        )
        for row in world.water
    }
    days = {row["date"]: tuple(row)[1:] for row in asyncio.run(read(min(view)))}
    assert days == view and {complete for *_, complete in days.values()} == {True, False}
    # The first day of a window knows the sample before its midnight: here one ends a gap, and there none is missing.
    assert [asyncio.run(read(first))[0]["complete"] for first in (AFTER_MIDNIGHT, PLAIN)] == [False, True]


def test_the_stored_steps_are_what_the_function_books_from_the_readings(world):
    """The ingestor books every few minutes. The steps are the same as when all readings are booked at once."""

    async def again():
        conn = await asyncpg.connect(world.dsn, user=OWNER)
        try:
            await conn.execute("TRUNCATE water_meter_events, water_meter_materializer_state")
            cuts = [at(day, clock) for day in DAYS for clock in ("06:00:30", "08:05:00", "13:00:00", "23:55:00")]
            cuts += [at(LATE, f"{hour:02d}:{minute}:00") for hour in range(12) for minute in (30, 31)]
            await book(world.dsn, *sorted(cuts), datetime.now(DENVER))
            return await conn.fetch(READS["events"])
        finally:
            await conn.close()

    def books(rows):
        skip = ("id", "created_at")
        rows = [r for r in rows if r["ts"] >= at(date(2026, 10, 17), "00:00:00")]
        return [{k: v for k, v in row.items() if k not in skip} for row in rows]

    new = asyncio.run(again())
    assert len(books(new)) > 20
    assert books(world.events) == books(new)


def test_a_power_reading_whose_clock_leads_by_up_to_two_seconds_counts(world):
    for day, (*_, counts) in READINGS.items():
        row = on(world.energy, day)
        if counts is None:
            assert row is None
        else:
            assert row["sample_count"] == counts, day
            assert row["measured_kwh"] == (Decimal("0.025") if counts else None)  # 1,500 W for a minute
            assert row["signed_kwh"] == (Decimal("0.008") if counts else None)
    assert on(world.energy, TWICE)["sample_count"] == 0


def test_the_power_of_a_day_is_whole_again(world):
    day = on(world.energy, POWER)
    assert (day["meter_coverage_pct"], day["measured_kwh"], day["peak_watts"]) == (100, Decimal("36.042"), 4000)
    assert float(day["avg_watts"]) * 24 / 1000 == pytest.approx(36.04, abs=0.01)
