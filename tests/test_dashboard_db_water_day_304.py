"""A water day ends at the next America/Denver midnight (#1283), read as the dashboard reads it.

The test writes 5-minute meter samples for four local days and reads v_water_meter_daily in a UTC session, as
production runs.

  2026-11-01  25 hours (fall back), last hour missing: incomplete.
  2025-11-02  25 hours, every sample: complete.
  2026-03-08  23 hours (spring forward), every sample: complete.
  2026-10-31  24 hours, every sample: complete.
"""

import asyncio
from datetime import UTC, date, datetime, timedelta

import asyncpg
import pytest
from campaign_schema import OWNER

LOGIN = "verdify_dashboard_runtime_login"
STEP = timedelta(minutes=5)
# local day -> (its local midnight in UTC, the first instant with no sample)
DAYS = {
    date(2026, 11, 1): (datetime(2026, 11, 1, 6, tzinfo=UTC), datetime(2026, 11, 2, 6, tzinfo=UTC)),
    date(2025, 11, 2): (datetime(2025, 11, 2, 6, tzinfo=UTC), datetime(2025, 11, 3, 7, tzinfo=UTC)),
    date(2026, 3, 8): (datetime(2026, 3, 8, 7, tzinfo=UTC), datetime(2026, 3, 9, 6, tzinfo=UTC)),
    date(2026, 10, 31): (datetime(2026, 10, 31, 6, tzinfo=UTC), datetime(2026, 11, 1, 6, tzinfo=UTC)),
}
READ = """
SELECT (day AT TIME ZONE 'America/Denver')::date AS local_day, day, first_raw_ts, last_raw_ts, is_complete_day,
       quality, available_for_scoring
  FROM public.v_water_meter_daily
 ORDER BY day
"""


def samples() -> list[tuple[datetime]]:
    rows = []
    for start, stop in DAYS.values():
        ts = start
        while ts < stop:
            rows.append((ts,))
            ts += STEP
    return rows


async def read(dsn: str, timezone: str = "UTC") -> dict[date, asyncpg.Record]:
    conn = await asyncpg.connect(dsn, user=LOGIN, server_settings={"timezone": timezone})
    try:
        return {row["local_day"]: row for row in await conn.fetch(READ)}
    finally:
        await conn.close()


async def install(dsn: str) -> None:
    owner = await asyncpg.connect(dsn, user=OWNER)
    try:
        await owner.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
        await owner.executemany(
            "INSERT INTO public.climate (ts, greenhouse_id, water_total_gal) VALUES ($1, 'vallery', 100)", samples()
        )
        await owner.execute(
            "INSERT INTO public.water_meter_materializer_state (greenhouse_id, last_source_ts) VALUES ('vallery', now())"
        )
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def world(campaign_dsn):
    asyncio.run(install(campaign_dsn))
    return campaign_dsn, asyncio.run(read(campaign_dsn))


def test_the_25_hour_day_with_its_last_hour_missing_is_incomplete(world):
    _, after = world
    day = after[date(2026, 11, 1)]
    assert day["day"] == datetime(2026, 11, 1, 6, tzinfo=UTC)
    assert day["last_raw_ts"] == datetime(2026, 11, 2, 5, 55, tzinfo=UTC)  # an hour short of 07:00Z
    assert day["is_complete_day"] is False and day["available_for_scoring"] is False
    assert day["quality"] == "incomplete"


def test_complete_23_24_and_25_hour_days_read_complete(world):
    _, after = world
    assert set(after) == set(DAYS)
    for local_day in (date(2025, 11, 2), date(2026, 3, 8), date(2026, 10, 31)):
        day = after[local_day]
        assert day["day"] == DAYS[local_day][0], local_day
        assert day["is_complete_day"] is True, local_day
        assert day["quality"] == "ok", local_day
        assert day["available_for_scoring"] is True, local_day


def test_the_session_time_zone_changes_nothing(world):
    dsn, after = world
    for timezone in ("America/Denver", "Pacific/Kiritimati", "Pacific/Pago_Pago"):
        assert asyncio.run(read(dsn, timezone)) == after, timezone
