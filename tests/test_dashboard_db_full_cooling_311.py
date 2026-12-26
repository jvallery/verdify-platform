"""Heat that full cooling could not take away is counted beside the grade, and the scorecard shows it.

One day (2026-11-04, 07:00Z to 07:00Z) is at 80 F against a 60-70 F band, so every 5-minute bucket is above the band.
The relays, from the day's local midnight:

  vent  on from the day before, all day
  fan1  on from the day before, all day
  fan2  on from the day before; off at 06:02 local; on again at 12:00; off at 15:00
        -> full cooling 00:00-06:00 (06:00-06:05 is not whole) and 12:00-15:00: 360 + 180 = 540 minutes.

With one fan off nothing counts, and a day at the band counts nothing. The temperature moves by 0.1 F from row to row:
the grading leaves out rows that repeat unchanged.
"""

import asyncio
from datetime import UTC, date, datetime, timedelta

import asyncpg
import pytest
from test_dashboard_db_band_compliance import LOGIN, OWNER, connect, fetch, seed

ROLES = ("temp_low", "temp_high", "vpd_low", "vpd_high")
BAND = {"temp_low": 60.0, "temp_high": 70.0, "vpd_low": 0.5, "vpd_high": 1.5}
DAY = date(2026, 11, 4)
OPENS = datetime(2026, 11, 4, 7, tzinfo=UTC)  # 00:00 MST
CLOSES = OPENS + timedelta(days=1)
COOL_DAY = date(2026, 11, 5)  # same relays, the house at 65 F: nothing above the band


def readings() -> list[tuple[datetime, float, float]]:
    rows, ts = [], OPENS - timedelta(hours=1)
    while ts < CLOSES + timedelta(days=1):
        rows.append((ts, (80.0 if ts < CLOSES else 65.0) + len(rows) % 2 / 10, 1.0))
        ts += timedelta(seconds=20)
    return rows


def band_rows() -> list[tuple[datetime, str, float]]:
    rows, ts = [], OPENS - timedelta(minutes=10)
    while ts <= CLOSES + timedelta(days=1):
        rows.extend((ts + timedelta(seconds=17), role, BAND[role]) for role in ROLES)
        ts += timedelta(minutes=5)
    return rows


def relay_rows() -> list[tuple[datetime, str, bool]]:
    before = OPENS - timedelta(hours=3)
    return [
        (before, "vent", True),
        (before, "fan1", True),
        (before, "fan2", True),
        (OPENS + timedelta(hours=6, minutes=2), "fan2", False),
        (OPENS + timedelta(hours=12), "fan2", True),
        (OPENS + timedelta(hours=15), "fan2", False),
        # The next day fan1 is off: with one fan off nothing counts, whatever the temperature.
        (CLOSES, "fan1", False),
    ]


async def install(dsn: str) -> None:
    await seed(dsn, ("ts", "temp_avg", "vpd_avg"), readings(), band_rows(), (DAY, COOL_DAY))
    owner = await connect(dsn, OWNER)
    try:
        await owner.executemany(
            "INSERT INTO public.equipment_state (ts, equipment, state, greenhouse_id) VALUES ($1, $2, $3, 'vallery')",
            relay_rows(),
        )
        await owner.execute("SELECT public.fn_band_compliance_store($1)", DAY)
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    asyncio.run(install(campaign_dsn))
    return campaign_dsn


def run(coroutine):
    return asyncio.run(coroutine)


def stored(dsn: str, day: date) -> asyncpg.Record:
    [row] = run(fetch(dsn, "SELECT * FROM public.daily_band_compliance WHERE date = $1", day))
    return row


def test_only_whole_buckets_with_vent_and_both_fans_count(dsn):
    [row] = run(fetch(dsn, "SELECT public.fn_band_full_cooling_min($1) AS m", DAY))
    assert row["m"] == 540
    # With fan1 off all the next day nothing counts, and the house is inside the band anyway.
    [cool] = run(fetch(dsn, "SELECT public.fn_band_full_cooling_min($1) AS m", COOL_DAY))
    assert cool["m"] == 0


def test_with_one_fan_off_none_count(dsn):
    # The same hot day with fan1 off from its midnight: no bucket has full cooling.
    run(fetch(dsn, "INSERT INTO public.equipment_state (ts, equipment, state) VALUES ($1, 'fan1', false)", OPENS))
    try:
        [row] = run(fetch(dsn, "SELECT public.fn_band_full_cooling_min($1) AS m", DAY))
        assert row["m"] == 0
    finally:
        run(fetch(dsn, "DELETE FROM public.equipment_state WHERE ts = $1 AND equipment = 'fan1'", OPENS))


def test_the_store_writes_the_minutes_and_the_scorecard_shows_them(dsn):
    hot = stored(dsn, DAY)
    assert (hot["temp_above_min"], hot["temp_above_full_cooling_min"]) == (1440, 540)
    [again] = run(fetch(dsn, "SELECT * FROM public.fn_band_compliance_store($1)", COOL_DAY))
    assert again["temp_above_min"] == 0 and again["temp_above_full_cooling_min"] == 0
    rows = run(
        fetch(
            dsn,
            "SELECT date, temp_above_full_cooling_min, night_dryout_min FROM public.v_daily_scorecard "
            "WHERE date IN ($1, $2) ORDER BY date",
            DAY,
            COOL_DAY,
        )
    )
    assert [(r["date"], r["temp_above_full_cooling_min"]) for r in rows] == [(DAY, 540), (COOL_DAY, 0)]
    assert rows[0]["night_dryout_min"] == 360  # VPD 1.0 against a floor of max(0.5, 0.74) all night


def test_the_check_refuses_more_than_the_minutes_above(dsn):
    with pytest.raises(asyncpg.exceptions.CheckViolationError):
        run(
            fetch(
                dsn,
                "UPDATE public.daily_band_compliance SET temp_above_full_cooling_min = 1445 WHERE date = $1",
                DAY,
            )
        )


def test_the_refresh_duty_still_refreshes_and_cannot_call_the_function_directly(dsn):
    [row] = run(fetch(dsn, "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n", user=LOGIN))
    assert row["n"] >= 2
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        run(fetch(dsn, "SELECT public.fn_band_full_cooling_min($1)", DAY, user=LOGIN))
