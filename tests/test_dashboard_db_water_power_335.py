"""Migration 335 on a private PostgreSQL: water and power are counted right, and the stored days with them (#2118 item B,
#2200, #2201, #2202, #2235).

The campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets VERDIFY_ISOLATED_TEST_DSN;
without it this file skips. The world is a few local days of meter readings a minute apart, relay edges and power
readings. 321's function books them, and the stored days follow from the views as they were before 335, by the rules of
their writers. Then the statements between 335's $predecessor$ and $successor$ blocks run once. world.before and
world.after hold the same reads on both sides of that step.
"""

import asyncio
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from test_dashboard_db_band_compliance import private_dsn

from verdify_services import reads

ROOT = Path(__file__).resolve().parents[1]
DENVER = ZoneInfo("America/Denver")
BODY = (ROOT / "db/migrations/335-water-and-power-counted-right.sql").read_text()
BODY = BODY.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]
STORED = datetime(2026, 12, 1, tzinfo=DENVER)
MODBUS = "shelly_modbus_source_v2"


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
NEWEST = datetime.now(DENVER) - timedelta(minutes=1)


def part(path: str, start: str, end: str = ";\n") -> str:
    text = (ROOT / path).read_text()
    assert text.count(start) == 1, start
    begin = text.index(start)
    return text[begin : text.index(end, begin) + len(end)]


def before_335() -> str:
    schema = "db/schema.sql"
    m248 = "db/migrations/248-shelly-source-interval-accounting.sql"
    return "\n".join(
        [
            """
CREATE TABLE public.greenhouses (id text);
INSERT INTO public.greenhouses VALUES ('vallery');
CREATE TABLE public.climate (ts timestamptz, greenhouse_id text DEFAULT 'vallery', water_total_gal float8);
CREATE TABLE public.equipment_state (ts timestamptz, equipment text, state boolean, greenhouse_id text DEFAULT 'vallery');
CREATE TABLE public.system_state (ts timestamptz, entity text, value text, greenhouse_id text DEFAULT 'vallery');
CREATE TABLE public.daily_record (date date PRIMARY KEY, greenhouse_id text DEFAULT 'vallery', kwh_metered float8,
    kwh_metered_24h float8, meter_coverage_pct float8, water_gal float8, wetting_gal float8, planning_water_gal float8,
    house_water_gal float8, water_complete boolean, computed_at timestamptz);
CREATE TABLE public.daily_summary (date date PRIMARY KEY, greenhouse_id text DEFAULT 'vallery', kwh_total float8,
    peak_kw float8, water_used_gal float8, mister_water_gal float8, irrigation_water_gal float8,
    fertigation_water_gal float8, kwh_estimated float8, cost_electric float8, cost_gas float8, cost_water float8,
    cost_total float8, captured_at timestamptz);
CREATE VIEW public.v_runtime_energy_daily AS
SELECT NULL::date AS date, NULL::text AS greenhouse_id, NULL::text AS model_quality, NULL::boolean AS available_for_scoring,
       NULL::numeric AS modeled_kwh, NULL::numeric AS modeled_kwh_low, NULL::numeric AS modeled_kwh_high,
       NULL::numeric AS runtime_coverage_pct, NULL::text AS modeled_scope, NULL::jsonb AS coefficient_revisions,
       NULL::jsonb AS runtime_evidence WHERE false;
""",
            *(
                part(schema, f"CREATE TABLE public.{name} (")
                for name in ("energy", "water_meter_events", "water_meter_materializer_state", "utility_cost")
            ),
            part(m248, "ALTER TABLE public.energy\n"),
            """
ALTER TABLE public.water_meter_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY,
    ADD UNIQUE (ts, source, meter_id, event_type);
ALTER TABLE public.water_meter_materializer_state ADD PRIMARY KEY (greenhouse_id, source, meter_id);
ALTER TABLE public.utility_cost ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY, ADD UNIQUE (month, category);
""",
            *(
                part(schema, f"CREATE VIEW public.{name} AS")
                for name in (
                    "v_water_event_attribution",
                    "v_water_relay_runs",
                    "v_water_run_accounting",
                    "v_water_ledger_health",
                )
            ),
            part("db/migrations/304-water-day-local-end.sql", "CREATE OR REPLACE VIEW public.v_water_meter_daily AS"),
            part(
                "db/migrations/309-one-band-retirement.sql",
                "CREATE OR REPLACE VIEW public.v_water_attribution_daily AS",
            ),
            part(
                "db/migrations/291-energy-daily-load-magnitude.sql",
                "CREATE OR REPLACE VIEW public.v_energy_daily AS",
                "ORDER BY local_date",
            )
            + ";",
            part(m248, "CREATE OR REPLACE VIEW public.v_resource_accounting_health AS").replace(
                "measurement_revision='ha_shelly_power_v1'",
                f"measurement_revision IN ('ha_shelly_power_v1', '{MODBUS}')",  # migration 279
            ),
            part(
                "db/migrations/321-ingestor-gap-and-compliance-reads-water-reset-delta.sql",
                "CREATE OR REPLACE FUNCTION public.materialize_water_meter_events(",
                "\n$$;",
            ),
        ]
    )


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
    m291 = (ROOT / "db/migrations/291-energy-daily-load-magnitude.sql").read_text()
    channels = re.findall(r"e\.ch[01]_entity_id = '([\w.]+)'", m291)

    def row(ts, revision, leads, labels, watts):
        clocks = [ts + timedelta(seconds=lead) for lead in leads]
        stored_sum = sum(watts) if labels == ("ok", "ok") else None
        return (ts, stored_sum, revision, *watts, *clocks, *channels, *labels)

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
    rows.append(row(NEWEST, MODBUS, (0.9, 0), ("future", "ok"), (1000.0, -500.0)))
    return rows


# The rules of the two writers: fn_daily_record_store, and ingestor/tasks/daily.py with ingestor/partial_energy.py.
RECORD_RULE = """
SELECT w.date, e.measured_kwh::float8 AS kwh_metered,
       CASE WHEN e.meter_coverage_pct >= 70 THEN e.avg_watts * 24 / 1000 END::float8 AS kwh_metered_24h,
       e.meter_coverage_pct, w.quality_filtered_meter_gal AS water_gal, w.climate_wetting_gal AS wetting_gal,
       w.planning_water_gal, w.house_water_gal, w.available_for_scoring AS water_complete
  FROM v_water_attribution_daily w LEFT JOIN v_energy_daily e USING (date)
 WHERE w.date >= '2026-10-17'"""
SUMMARY_RULE = """
SELECT date, kwh_metered AS kwh_total, e.peak_watts::float8 / 1000 AS peak_kw, water_gal AS water_used_gal,
       CASE WHEN water_complete THEN wetting_gal END AS mister_water_gal, w.wall_irrigation_gal AS irrigation_water_gal,
       CASE WHEN water_complete THEN w.wall_fertigation_gal END AS fertigation_water_gal,
       CASE WHEN water_complete THEN round((r.planning_water_gal * 0.00484)::numeric, 2) END::float8 AS cost_water
  FROM record_rule r JOIN v_water_attribution_daily w USING (date) LEFT JOIN v_energy_daily e USING (date)"""

STORE = f"""
-- The steps of the first months name no start, and the missing minutes of one gap came in later with the last value.
UPDATE water_meter_events SET prior_ts = NULL WHERE ts < '2026-03-01';
INSERT INTO climate (ts, water_total_gal)
SELECT missing, water_total_gal
  FROM climate, generate_series(ts + interval '1 minute', ts + interval '16 minutes', interval '1 minute') missing
 WHERE ts = '{at(FILLED_GAP, "13:00:00")}';
CREATE VIEW public.record_rule AS {RECORD_RULE};
CREATE VIEW public.summary_rule AS {SUMMARY_RULE};
INSERT INTO daily_record (date, kwh_metered, kwh_metered_24h, meter_coverage_pct, water_gal, wetting_gal,
    planning_water_gal, house_water_gal, water_complete, computed_at)
SELECT *, timestamptz '{STORED}' FROM record_rule;
INSERT INTO daily_summary (date, kwh_total, peak_kw, water_used_gal, mister_water_gal, irrigation_water_gal,
    fertigation_water_gal, cost_water, kwh_estimated, cost_electric, cost_gas, cost_total, captured_at)
SELECT *, 20, 2.22, 1, round((2.22 + 1 + cost_water)::numeric, 2), timestamptz '{STORED}' FROM summary_rule;
INSERT INTO daily_summary (date, water_used_gal, mister_water_gal, kwh_estimated, cost_electric, cost_gas, cost_water,
    cost_total, captured_at)
VALUES ('{LAST_YEAR}', 9, NULL, 40, 4.38, 1, 0.04, 5.42, '{STORED}'),
       ('{TWO_COUNTERS}', 285, 5, 40, 2.63, 2.89, 1.38, 6.9, '{STORED}'), -- modelled electricity, not 40 x 0.111
       ('{NO_ENERGY}', 4, 1, NULL, NULL, 0, NULL, NULL, '{STORED}'),
       ('{NO_WATER_PRICE}', 4, 1, 20, 2.21, 0, NULL, NULL, '{STORED}'),
       ('{NO_POWER_PRICE}', 4, 1, 20, NULL, 0, 0.02, NULL, '{STORED}'),
       ('{LONG_GAP}', 85, 60, 17.3, NULL, 0, NULL, NULL, '{STORED}'),
       ('{KEPT_PRICE}', 9, 2, 20, 2.22, 0.5, 0.01, 2.73, '{STORED}');
INSERT INTO utility_cost (month, category, amount_usd)
VALUES ('2026-10-01', 'propane', 3.10), ('2026-11-01', 'propane', 7.00), ('2026-11-01', 'electric', 66.60);
"""
READS = {
    "events": "SELECT * FROM water_meter_events ORDER BY ts, event_type",
    "checkpoint": "SELECT last_source_ts, last_total_ts, last_total_gal, last_event_quality, processed_samples "
    "FROM water_meter_materializer_state",
    "runs": "SELECT * FROM v_water_run_accounting ORDER BY run_start",
    "water": "SELECT * FROM v_water_attribution_daily",
    "energy": "SELECT * FROM v_energy_daily",
    "health": "SELECT * FROM v_resource_accounting_health",
    "record": "SELECT * FROM daily_record",
    "summary": "SELECT * FROM daily_summary",
    "utility": "SELECT month, category, amount_usd::float8 AS amount FROM utility_cost ORDER BY 1, 2",
}
COLUMNS = "SELECT column_name FROM information_schema.columns WHERE table_name = '{}' AND column_name <> 'date'"


@pytest.fixture(scope="module")
def world():
    dsn = private_dsn()

    async def build():
        conn = await asyncpg.connect(dsn)
        try:

            async def read():
                return SimpleNamespace(**{name: await conn.fetch(sql) for name, sql in READS.items()})

            await conn.execute(before_335())
            await conn.executemany("INSERT INTO climate (ts, water_total_gal) VALUES ($1, $2)", water_readings())
            await conn.executemany("INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, $2, $3)", EDGES)
            await conn.executemany(
                "INSERT INTO energy (ts, watts_total, measurement_revision, ch0_power_w, ch1_power_w, ch0_source_ts, "
                "ch1_source_ts, ch0_entity_id, ch1_entity_id, ch0_quality, ch1_quality) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)",
                power_readings(),
            )
            await conn.execute("SELECT * FROM materialize_water_meter_events('vallery', now())")
            await conn.execute(STORE)
            before = await read()
            async with conn.transaction():
                await conn.execute(BODY)
            return before, await read()
        finally:
            await conn.close()

    before, after = asyncio.run(build())
    return SimpleNamespace(dsn=dsn, before=before, after=after)


def on(rows, day):
    return next((dict(row) for row in rows if row["date"] == day), None)


def step(rows, ts):
    return next(dict(row) for row in rows if row["ts"] == ts and row["event_type"] == "delta")


def undone(world, *statements):
    """Run statements after 335 and return the last one's rows. Nothing is committed."""

    async def run():
        conn = await asyncpg.connect(world.dsn)
        try:
            await conn.execute("BEGIN")
            return [await conn.fetch(sql) for sql in statements][-1]
        finally:
            await conn.close()

    return asyncio.run(run())


def test_a_late_gallon_goes_to_the_relay_that_closed_last(world):
    for hour, (closed, relays) in enumerate(LATE_GALLONS):
        began = at(LATE, f"{hour:02d}:30:00")
        old, new = (step(side.events, began + timedelta(minutes=1)) for side in (world.before, world.after))
        assert (old["candidate_relays"], old["attribution_class"]) == ([], "manual_or_unattributed")
        assert (new["id"], new["delta_gal"], new["quality_flag"]) == (old["id"], 1, "ok")
        assert new["candidate_relays"] == relays, closed
        if relays:
            last = began - timedelta(seconds=min(closed.values()))
            assert new["prior_ts"] == last - timedelta(microseconds=1)
            assert new["attribution_class"] == ("meter_attributed" if len(relays) == 1 else "ambiguous_overlap")
            assert new["attributed_scope"] == ("wall_irrigation" if relays == ["drip_wall"] else "climate_wetting")
        else:
            assert (new["prior_ts"], new["attribution_class"]) == (began, "manual_or_unattributed")
    repeated_off, running = at(LATE, "10:31:00"), at(LATE, "11:31:00")
    assert step(world.after.events, repeated_off)["candidate_relays"] == []
    assert step(world.after.events, running) == step(world.before.events, running)
    # The day before the daily record begins keeps its steps as they were booked.
    assert step(world.after.events, at(KEPT_PRICE, "06:01:00")) == step(world.before.events, at(KEPT_PRICE, "06:01:00"))


def test_a_run_shows_its_last_gallon(world):
    def run(side):
        return next(r for r in side.runs if r["relay_slug"] == "mister_center" and r["run_end"] == at(LATE, "00:29:20"))

    assert run(world.before)["run_classification"] == "command_only"
    assert (run(world.after)["run_classification"], run(world.after)["meter_attributed_gal"]) == ("meter_attributed", 1)
    assert (on(world.before.water, LATE)["house_water_gal"], on(world.after.water, LATE)["house_water_gal"]) == (7, 3)
    assert on(world.after.water, LATE)["climate_wetting_gal"] == 3
    assert on(world.after.water, LATE)["wall_irrigation_gal"] == 2


def test_a_step_after_a_gap_counts_when_the_gap_is_long_enough_for_it(world):
    for ts, gallons in (
        (at(MOVED_GAP, "13:16:34"), 3),
        (at(TWO_STEPS, "08:10:00"), 50),
        (at(LONG_GAP, "20:21:00"), 621),
        (at(AFTER_MIDNIGHT, "00:10:00"), 4),
        (at(LAST_YEAR, "12:00:00"), 141),
    ):
        assert step(world.before.events, ts)["quality_flag"] in ("source_gap", "high_delta")
        new = step(world.after.events, ts)
        assert (new["delta_gal"], new["quality_flag"], new["candidate_relays"]) == (gallons, "ok", [])
    for ts, gallons in ((at(TWO_STEPS, "10:10:00"), 51), (at(LAST_YEAR, "10:04:00"), 36)):
        held = step(world.after.events, ts)
        assert (held["delta_gal"], held["quality_flag"]) == (0, "high_delta")
        assert json.loads(held["raw"])["held_delta_gal"] == gallons
    # A step that counts already stays as it is, and so does a refused one that can be the change to the other counter.
    for ts in (at(LAST_YEAR, "10:02:00"), at(TWO_COUNTERS, "10:20:00")):
        assert step(world.after.events, ts) == step(world.before.events, ts)
    water = {day: on(world.after.water, day)["quality_filtered_meter_gal"] for day in DAYS}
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
    def complete(side):
        return {row["date"] for row in side.water if row["available_for_scoring"] and row["date"] >= QUIET_GAP}

    assert complete(world.before) == {BEFORE_MIDNIGHT, PLAIN, LATE, POWER}
    assert complete(world.after) == {QUIET_GAP, BEFORE_MIDNIGHT, PLAIN, LATE, POWER}
    old, new = (on(side.summary, QUIET_GAP) for side in (world.before, world.after))
    assert (old["cost_water"], old["mister_water_gal"], old["cost_total"]) == (None, None, None)
    assert (new["cost_water"], new["mister_water_gal"], new["cost_total"]) == (0.01, 3, 3.23)
    filled = on(world.after.water, FILLED_GAP)
    assert (filled["ledger_quality"], filled["available_for_scoring"]) == ("discontinuous", False)


def test_the_dashboard_reads_the_same_days_from_their_own_rows(world):
    async def read(first):
        conn = await asyncpg.connect(world.dsn)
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
        for row in world.after.water
    }
    days = {row["date"]: tuple(row)[1:] for row in asyncio.run(read(min(view)))}
    assert days == view and {complete for *_, complete in days.values()} == {True, False}
    # The first day of a window knows the sample before its midnight: here one ends a gap, and there none is missing.
    assert [asyncio.run(read(first))[0]["complete"] for first in (AFTER_MIDNIGHT, PLAIN)] == [False, True]


def test_the_two_counter_day_gets_the_missing_gallons_in_one_row(world):
    booked = {row["id"] for row in world.before.events}
    [added] = [row for row in world.after.events if row["id"] not in booked]
    assert (added["ts"], added["delta_gal"]) == (at(TWO_COUNTERS, "23:59:59"), 988 - 14)
    day = on(world.after.water, TWO_COUNTERS)
    assert (day["quality_filtered_meter_gal"], day["conservation_error_gal"], day["available_for_scoring"]) == (
        988,
        0,
        False,
    )


def test_the_stored_steps_are_what_the_function_books_from_the_readings(world):
    assert world.after.checkpoint == world.before.checkpoint
    new = undone(
        world,
        "TRUNCATE water_meter_events, water_meter_materializer_state",
        "SELECT * FROM materialize_water_meter_events('vallery', now())",
        READS["events"],
    )

    def books(rows):
        skip = ("id", "raw", "created_at", "materializer_revision")
        rows = [r for r in rows if r["ts"] >= at(date(2026, 10, 17), "00:00:00")]
        return [{k: v for k, v in row.items() if k not in skip} for row in rows]

    assert len(books(new)) > 20
    assert books(world.after.events) == books(new)


def test_stored_days_follow_the_rules_of_their_writers(world):
    for table, rule in (("daily_record", "record_rule"), ("daily_summary", "summary_rule")):
        columns = [row["column_name"] for row in undone(world, COLUMNS.format(rule))]
        stored, ruled = (", ".join(f"{side}.{c}" for c in columns) for side in ("s", "r"))
        [counts] = undone(
            world,
            f"SELECT count(*) AS days, count(*) FILTER (WHERE ({stored}) IS DISTINCT FROM ({ruled})) AS wrong "
            f"FROM {rule} r LEFT JOIN {table} s USING (date)",
        )
        assert dict(counts) == {"days": 8, "wrong": 0}, table
    changed = {row["date"] for row in world.after.record if row["computed_at"] != STORED}
    assert changed == {QUIET_GAP, MOVED_GAP, TWO_STEPS, AFTER_MIDNIGHT, LATE, POWER}
    for day in (BEFORE_MIDNIGHT, PLAIN, KEPT_PRICE):
        assert on(world.after.record, day) == on(world.before.record, day)
        assert on(world.after.summary, day) == on(world.before.summary, day)


def test_an_older_day_gets_its_water_and_its_blank_prices_and_loses_nothing(world):
    def costs(day):
        row = on(world.after.summary, day)
        return tuple(row[c] for c in ("water_used_gal", "cost_electric", "cost_gas", "cost_water", "cost_total"))

    assert costs(LONG_GAP) == (706, 1.92, 0, 3.42, 5.34)
    assert costs(LAST_YEAR) == (150, 4.38, 1, 0.73, 6.11)
    assert costs(TWO_COUNTERS) == (988, 2.63, 2.89, 4.78, 10.3)
    assert costs(NO_ENERGY) == (4, None, 0, 0.02, None)
    assert costs(NO_WATER_PRICE) == (4, 2.21, 0, 0.02, 2.23)
    assert costs(NO_POWER_PRICE) == (4, 2.22, 0, 0.02, 2.24)
    for old in world.before.summary:
        new = on(world.after.summary, old["date"])
        assert [c for c in old.keys() if old[c] is not None and new[c] is None] == []
        if old["date"] < date(2026, 10, 17):
            for column in ("kwh_total", "peak_kw", "mister_water_gal", "irrigation_water_gal", "kwh_estimated"):
                assert new[column] == old[column]


def test_a_power_reading_whose_clock_leads_by_up_to_two_seconds_counts(world):
    counted_before = {day for day in READINGS if (on(world.before.energy, day) or {}).get("sample_count")}
    assert counted_before == {date(2026, 12, 1)}
    for day, (*_, counts) in READINGS.items():
        row = on(world.after.energy, day)
        if counts is None:
            assert row is None and on(world.before.energy, day)["measured_quality"] == "unverified_source"
        else:
            assert row["sample_count"] == counts, day
            assert row["measured_kwh"] == (Decimal("0.025") if counts else None)  # 1,500 W for a minute
            assert row["signed_kwh"] == (Decimal("0.008") if counts else None)
    assert on(world.after.energy, TWICE)["sample_count"] == 0


def test_the_power_of_a_day_is_whole_again(world):
    old, new = (on(side.energy, POWER) for side in (world.before, world.after))
    assert (old["meter_coverage_pct"], new["meter_coverage_pct"]) == (85.7, 100)
    assert (new["measured_kwh"], new["peak_watts"]) == (Decimal("36.042"), 4000)
    record, summary = on(world.after.record, POWER), on(world.after.summary, POWER)
    assert (record["kwh_metered"], record["meter_coverage_pct"]) == (36.042, 100)
    assert record["kwh_metered_24h"] == pytest.approx(36.04, abs=0.01)
    assert (summary["kwh_total"], summary["peak_kw"], summary["cost_electric"]) == (36.042, 4.0, 2.22)


def test_the_meter_health_reads_the_newest_reading(world):
    def meter(side):
        row = next(r for r in side.health if r["resource"] == "energy_partial_meter")
        return json.loads(row["detail"])["current_meter_status"], row["observed_through"]

    assert meter(world.before)[0] in ("stale", "unavailable")
    assert meter(world.after) == ("fresh", NEWEST)


def test_furnace_gas_is_filed_as_gas_and_the_old_writer_is_still_accepted(world):
    assert [(r["month"].month, r["category"], r["amount"]) for r in world.after.utility] == [
        (10, "gas", 3.1),
        (11, "electric", 66.6),
        (11, "gas", 7.0),
    ]
    daily = (ROOT / "ingestor/tasks/daily.py").read_text()
    [writer] = re.findall(
        r"INSERT INTO utility_cost \(month, category, amount_usd, notes\).*?updated_at = now\(\)", daily, re.S
    )
    writer = writer.replace("$1", "DATE '2026-11-01'").replace("$2", "8.20")
    rows = undone(world, writer, writer.replace("'gas'", "'propane'"), READS["utility"])
    assert [(r["category"], r["amount"]) for r in rows if r["month"].month == 11] == [
        ("electric", 66.6),
        ("gas", 8.2),
        ("propane", 8.2),
    ]
    with pytest.raises(asyncpg.CheckViolationError):
        undone(world, writer.replace("'gas'", "'coal'"))
