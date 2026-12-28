"""The numbers of a day: relay runs, gas, drying, power, water and the band, worked out by hand for one seeded day.

The owner stores the day as the refresh job does, and each number is read by a login that reads it in production.
"""

import asyncio
import json
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from campaign_schema import OWNER

DENVER = ZoneInfo("America/Denver")
TODAY = datetime.now(DENVER).date()


def at(day, minute: float) -> datetime:
    return datetime.combine(day, time(), DENVER) + timedelta(minutes=minute)


def has_24_hours(day) -> bool:
    return at(day, 0).utcoffset() == at(day + timedelta(days=1), 0).utcoffset()


# The newest finished day that has 24 hours, as the day before it has: no change of the clock is in the numbers.
DAY = next(
    day
    for day in (TODAY - timedelta(days=n) for n in range(3, 9))
    if has_24_hours(day) and has_24_hours(day - timedelta(days=1))
)
BEFORE = DAY - timedelta(days=1)
TWO_METERS = DAY - timedelta(days=2)  # only the water is read for this day

# Relay, and the minutes of DAY at which it goes on and off.
RUNS = [
    ("heat1", 495, 615),  # 08:15 to 10:15
    ("fan1", 540, 720),  # 3 hours
    ("fan2", 540, 840),  # 5 hours
    ("heat2", 134, 144),  # 10 minutes after the drying ended at 124
    ("heat2", 154, 264),  # 30 minutes after it; both runs together are 2 hours
    ("mister_south", 1000, 1002),
    ("mister_west", 1010, 1012),
    ("mister_center", 1020, 1022),
    ("mister_center", 1030, 1032),
    ("drip_wall", 1100, 1120),  # the water stops at 1110: the OFF was late
]
RELAYS = sorted({relay for relay, _, _ in RUNS} | {"fog", "vent", "grow_light_main", "grow_light_grow"})
WATTS = {"heat1": (1400, 1500, 1600), "fan1": (100, 100, 100), "fan2": (100, 100, 100)}  # low, nominal, high
KINDS = {"heat1": "heater", "heat2": "heater", "fan1": "fan", "fan2": "fan", "vent": "vent", "fog": "fog"}
KINDS |= {"grow_light_main": "light", "grow_light_grow": "light"}
# The law's record at a minute: its bits (64: drying wanted, 32: something else) and why drying does not run.
LAW = [(1200, 64, "cost"), (1202, 32, "none"), (1203, 64, "none"), (1204, 0, "none")]
# The band of the crop, the same at every hour. No band was recorded as served.
BAND = {"temp_low": 60, "temp_high": 70, "vpd_low": 0.5, "vpd_high": 1.2}
# Minute, temperature, VPD, and the grade of each: below, in or above the band.
CLIMATE = [(1300, 59.9, 0.45, -1, -1), (1305, 69.9, 1.15, 0, 0), (1310, 70.1, 1.25, 1, 1)]


async def seed(conn) -> None:
    await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
    await conn.execute("INSERT INTO daily_summary (date, greenhouse_id) VALUES ($1, 'vallery')", DAY)
    await conn.executemany(
        "INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, $2, $3)",
        [(at(BEFORE, 0), relay, False) for relay in RELAYS]
        + [(at(DAY, on), relay, True) for relay, on, _ in RUNS]
        + [(at(DAY, off), relay, False) for relay, _, off in RUNS],
    )
    for number, (relay, kind) in enumerate(KINDS.items(), 1):
        await conn.execute(
            "INSERT INTO equipment (id, slug, kind, name) VALUES ($1, $2, $3, $2)",
            number,
            relay,
            kind,
        )
        gas = relay == "heat2"
        low, nominal, high = (50_000,) * 3 if gas else WATTS.get(relay, (0, 0, 0))
        await conn.execute(
            "INSERT INTO resource_coefficients (equipment_id, resource_kind, unit, lower_bound, nominal_value, "
            "upper_bound, coefficient_source, revision, evidence_ref, valid_from) "
            "VALUES ($1, $2, $3, $4, $5, $6, 'nameplate', 'test', 'test', $7)",
            number,
            "gas_btu_per_hour" if gas else "electric_watts",
            "BTU/h" if gas else "W",
            low,
            nominal,
            high,
            at(BEFORE, 0),
        )
    await conn.executemany(
        "INSERT INTO climate_action_log (ts, climate_action, priority_axis) VALUES ($1, $2, 'vpd')",
        [(at(DAY, 120), "DEHUM_VENT"), (at(DAY, 122), "DEHUM_VENT"), (at(DAY, 124), "IDLE")],
    )
    await conn.executemany(
        "INSERT INTO system_state (ts, entity, value) VALUES ($1, 'climate_law_state', $2)",
        [(at(DAY, m), json.dumps({"v": 1, "l": bits, "dr": why}, separators=(",", ":"))) for m, bits, why in LAW],
    )
    # The counter of heat1 comes once a minute; every 30 seconds is complete.
    await conn.executemany(
        "INSERT INTO equipment_counter_samples VALUES ($1, $2, 'vallery', 'controller', 'heat1', 0, 'minutes', 0, "
        "$1, 60, $1, 1, 'test', $2, repeat('0', 64))",
        [(uuid4(), at(DAY, minute)) for minute in range(1440)],
    )
    # 1000 W for 12 hours of DAY, and for 18 hours of the day before.
    await conn.executemany(
        "INSERT INTO energy (ts, watts_total, ch0_power_w, ch1_power_w, ch0_source_ts, ch1_source_ts, ch0_entity_id, "
        "ch1_entity_id, ch0_quality, ch1_quality, measurement_revision) VALUES ($1, 1000, 1000, 0, $1, $1, "
        "'sensor.shellyproem50_fixture_energy_meter_0_power', "
        "'sensor.shellyproem50_fixture_energy_meter_1_power', 'ok', 'ok', 'shelly_modbus_source_v2')",
        [(at(BEFORE, 5 * n),) for n in range(18 * 12)] + [(at(DAY, 5 * n),) for n in range(12 * 12 + 1)],
    )
    await conn.executemany(
        "INSERT INTO climate (ts, flow_gpm) VALUES ($1, $2)",
        [(at(DAY, minute), 1.0 if minute < 1110 else 0.0) for minute in range(1100, 1121)],
    )
    await conn.executemany(
        "INSERT INTO climate (ts, temp_avg, vpd_avg) VALUES ($1, $2, $3)",
        [(at(DAY, minute), temp, vpd) for minute, temp, vpd, _, _ in CLIMATE],
    )
    await conn.executemany(
        "INSERT INTO crop_band_anchors (crop_type, series, anchor, value) VALUES ('house', $1, $2, $3)",
        [(series, anchor, value) for series, value in BAND.items() for anchor in ("sr", "sm", "ss", "mid")],
    )
    await conn.executemany(
        "INSERT INTO water_meter_events (ts, event_type, meter_id, delta_gal) VALUES ($1, 'delta', $2, $3)",
        [(at(TWO_METERS, 700), "main_pulse", 4), (at(TWO_METERS, 710), "second", 3)],
    )


async def build(dsn: str) -> SimpleNamespace:
    async def read(login, sql, *args):
        conn = await asyncpg.connect(dsn, user=f"verdify_{login}_runtime_login")
        try:
            return await conn.fetch(sql, *args)
        finally:
            await conn.close()

    world = SimpleNamespace()
    conn = await asyncpg.connect(dsn, user=OWNER)
    try:
        await seed(conn)
        await conn.execute("REFRESH MATERIALIZED VIEW mv_equipment_runtime_daily")
        for day, dry in ((BEFORE, 235), (DAY, 240)):
            await conn.execute("SELECT fn_daily_record_store($1)", day)
            await conn.execute("SELECT fn_band_compliance_store($1)", day)
            await conn.execute(
                "UPDATE daily_band_compliance SET night_dryout_graded_min = 360, night_dryout_min = $2 WHERE date = $1",
                day,
                dry,
            )
        world.refusal = json.loads(await conn.fetchval("SELECT dry_refusal FROM daily_record WHERE date = $1", DAY))
        world.drip = await conn.fetchrow(
            "SELECT starts, run_s, event_run_s, repaired_runs FROM daily_relay_record "
            "WHERE date = $1 AND equipment = 'drip_wall'",
            DAY,
        )
        world.grades = await conn.fetch("SELECT * FROM fn_band_compliance_5m($1, $2)", at(DAY, 1300), at(DAY, 1315))
    finally:
        await conn.close()
    world.before, world.day = await read("ingestor", "SELECT * FROM v_daily_record ORDER BY date")
    [world.modeled] = await read("ingestor", "SELECT * FROM v_runtime_energy_daily WHERE date = $1", DAY)
    [world.estimate] = await read("mcp", "SELECT * FROM v_energy_estimate_reconciliation WHERE date = $1", DAY)
    world.power = await read(
        "grafana",
        "SELECT * FROM verdify_grafana_runtime.fn_runtime_power_30m($1, $2)",
        at(DAY, 480),
        at(DAY, 600),
    )
    world.water = await read(
        "lab_publisher", "SELECT gallons FROM verdify_lab_publisher_runtime.lab_water_day WHERE date = $1", TWO_METERS
    )
    return world


@pytest.fixture(scope="module")
def world(campaign_dsn):
    return asyncio.run(build(campaign_dsn))


def test_the_starts_and_hours_of_a_day_are_those_of_its_relays(world):
    day = world.day
    assert (day["mister_south_starts"], day["mister_west_starts"], day["mister_center_starts"]) == (1, 1, 2)
    assert day["starts_misters"] == 4
    assert (float(day["fan1_run_h"]), float(day["fan2_run_h"])) == (3, 5)


def test_a_wet_run_ends_when_the_water_stops(world):
    """The relay shows 20 minutes, and water flowed for the first 10."""
    assert tuple(world.drip) == (1, 600, 1200, 1)


def test_the_gas_is_the_hours_of_the_furnace_times_its_rate(world):
    assert float(world.day["therms_est"]) == 1.0  # 2 h x 50,000 BTU/h, and a therm is 100,000 BTU


def test_a_furnace_start_counts_as_after_drying_for_15_minutes(world):
    assert (world.day["heat2_starts"], world.day["furnace_starts_after_drying"]) == (2, 1)


def test_the_time_that_drying_was_wanted_and_refused(world):
    # The four records hold for 2, 1, 1 and 3 minutes. Drying was wanted in the first and the third, and ran in the third.
    assert world.refusal == {"covered_s": 420, "wanted_s": 180, "refused_s": {"cost": 120}}


def test_a_counter_reading_a_minute_is_half_of_what_should_come(world):
    assert float(world.day["counter_sample_pct"]) == 50.0


def test_a_day_is_scaled_to_24_hours_only_when_the_meter_covers_70_percent(world):
    def power(row):
        return row["meter_coverage_pct"], float(row["kwh_metered"]), row["kwh_metered_24h"]

    assert power(world.before) == (75.0, 18.0, 24)
    assert power(world.day) == (50.0, 12.0, None)


def test_a_night_is_dried_out_from_240_minutes_on(world):
    assert (world.before["night_dried_out"], world.day["night_dried_out"]) == (False, True)


def test_without_a_served_band_the_climate_is_graded_against_the_band_of_the_crop(world):
    assert [row["band_source"] for row in world.grades] == ["reconstructed"] * 3
    assert [(row["temp_grade"], row["vpd_grade"]) for row in world.grades] == [row[3:] for row in CLIMATE]


def test_the_modeled_energy_is_run_hours_times_watts(world):
    # heat1 2 h x 1500 W (1400 to 1600 W), fan1 3 h x 100 W and fan2 5 h x 100 W.
    row = world.modeled
    assert (row["modeled_kwh_low"], row["modeled_kwh"], row["modeled_kwh_high"]) == (3.6, 3.8, 4.0)
    assert world.estimate["kwh_estimated"] == 3.8


def test_the_modeled_power_is_the_mean_of_each_half_hour(world):
    # heat1 runs for half of the first and of the last half hour. Both fans start at 09:00.
    assert [(row["heat1_watts"], row["fans_watts"], row["total_watts"]) for row in world.power] == [
        (750, 0, 750),
        (1500, 0, 1500),
        (1500, 200, 1700),
        (1500, 200, 1700),
        (750, 200, 950),
    ]


def test_the_water_of_a_day_is_the_sum_of_its_meters(world):
    assert [row["gallons"] for row in world.water] == [7]


def test_a_day_that_fails_does_not_stop_the_refresh_of_the_other_days(campaign_dsn, world):
    async def body():
        owner = await asyncpg.connect(campaign_dsn, user=OWNER)
        refresher = await asyncpg.connect(campaign_dsn, user="verdify_matview_refresh_runtime_login")
        stored = "SELECT date, computed_at FROM daily_record WHERE date > $1 AND date <> $2"
        yesterday, recent = TODAY - timedelta(days=1), TODAY - timedelta(days=3)
        try:
            # A day with two water meters cannot be stored.
            await owner.executemany(
                "INSERT INTO water_meter_events (ts, event_type, meter_id, delta_gal) VALUES ($1, 'delta', $2, 1)",
                [(at(yesterday, 700), "main_pulse"), (at(yesterday, 710), "second")],
            )
            with pytest.raises(asyncpg.CardinalityViolationError):
                await owner.execute("SELECT fn_daily_record_store($1)", yesterday)
            runs = []
            for _ in range(2):
                await refresher.execute("SELECT verdify_matview_refresh_runtime.fn_refresh_daily_record()")
                runs.append(dict(await owner.fetch(stored, recent, yesterday)))
            assert set(runs[0]) == set(runs[1]) == {TODAY, TODAY - timedelta(days=2)}
            # Both are stored again each time.
            assert all(runs[1][day] > runs[0][day] for day in runs[0])
            assert not await owner.fetchval("SELECT count(*) FROM daily_record WHERE date = $1", yesterday)
        finally:
            await owner.close()
            await refresher.close()

    asyncio.run(body())


def test_a_day_stored_in_part_is_stored_again_also_after_it_failed(campaign_dsn, world):
    """358: a day only warns when it fails, so its partial row has to be tried again until it is whole."""

    async def body():
        owner = await asyncpg.connect(campaign_dsn, user=OWNER)
        refresher = await asyncpg.connect(campaign_dsn, user="verdify_matview_refresh_runtime_login")
        day, old = TODAY - timedelta(days=12), TODAY - timedelta(days=40)
        partial, late = at(day, 700), at(day + timedelta(days=1), 59)
        warnings = []
        refresher.add_log_listener(lambda _, message: warnings.append(message.message))

        async def refresh():
            warnings.clear()
            await refresher.execute("SELECT verdify_matview_refresh_runtime.fn_refresh_daily_record()")
            return await owner.fetchrow("SELECT complete, computed_at FROM daily_record WHERE date = $1", day)

        async def stop_at(moment):
            await owner.execute(
                "UPDATE daily_record SET complete = false, computed_at = $2 WHERE date = $1", day, moment
            )

        try:
            # Every other day is whole, so only this one is left to do. The days with two meters were for the tests above.
            await owner.execute("DELETE FROM water_meter_events WHERE meter_id = 'second'")
            for n in range(3, 33):
                await owner.execute("SELECT fn_daily_record_store($1)", TODAY - timedelta(days=n))
            await stop_at(partial)
            await owner.executemany(
                "INSERT INTO water_meter_events (ts, event_type, meter_id, delta_gal) VALUES ($1, 'delta', $2, 1)",
                [(at(day, 700), "main_pulse"), (at(day, 710), "second")],
            )
            row = await refresh()
            assert (row["complete"], row["computed_at"]) == (False, partial)
            assert [str(day) in text for text in warnings if "not stored" in text].count(True) == 1

            await owner.execute("DELETE FROM water_meter_events WHERE meter_id = 'second' AND ts = $1", at(day, 710))
            whole = await refresh()
            assert whole["complete"] and whole["computed_at"] > late
            assert (await refresh())["computed_at"] == whole["computed_at"]  # once is enough
            await stop_at(late)
            assert (await refresh())["complete"]

            # Its relay samples are gone, so it is not even tried and takes no place from another day.
            await owner.execute(
                "INSERT INTO daily_record SELECT (r).* FROM (SELECT jsonb_populate_record(d, "
                "jsonb_build_object('date', $2::date, 'computed_at', $3::timestamptz)) AS r FROM daily_record d "
                "WHERE d.date = $1) x",
                day,
                old,
                at(old, 700),
            )
            await refresh()
            assert not [text for text in warnings if str(old) in text]
        finally:
            await owner.close()
            await refresher.close()

    asyncio.run(body())
