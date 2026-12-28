"""Exercise the solar migration on the campaign database with and without a trigger."""

import asyncio

import asyncpg
import pytest
from campaign_schema import OWNER, ROOT, body

from verdify_schemas.solar import GREENHOUSE_LAT_DEG, GREENHOUSE_LON_DEG, compute_solar_times


@pytest.mark.parametrize("missing", [True, False])
def test_solar_position(campaign_dsn, missing):
    async def check():
        db = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            await db.execute("BEGIN")  # Closing this test connection rolls back its DDL and rows.
            await db.execute("SET TIME ZONE 'UTC'")
            await db.execute("""
                INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Test'), ('other', 'Other');
                INSERT INTO climate (ts, solar_altitude_deg, solar_azimuth_deg)
                VALUES ('2026-06-20 19:00+00', 10, 20);
            """)
            if missing:
                await db.execute("""
                    DROP TRIGGER trg_climate_solar_position ON climate;
                    DROP FUNCTION compute_solar_position();
                """)
            migration = ROOT / "db/migrations/356-coarser-site-constants.sql"
            await db.execute(body(migration.read_text()))
            assert (
                await db.fetchval("""
                SELECT count(*) FROM pg_trigger
                WHERE tgrelid = 'climate'::regclass AND tgname = 'trg_climate_solar_position'
                  AND tgfoid = 'compute_solar_position()'::regprocedure
            """)
                == 1
            )
            assert tuple(await db.fetchrow("SELECT latitude, longitude FROM greenhouses WHERE id='vallery'")) == (
                GREENHOUSE_LAT_DEG,
                GREENHOUSE_LON_DEG,
            )
            assert await db.fetchval("SELECT latitude IS NULL AND longitude IS NULL FROM greenhouses WHERE id='other'")
            assert tuple(await db.fetchrow("SELECT solar_altitude_deg, solar_azimuth_deg FROM climate")) == (10, 20)
            angles = await db.fetchrow("""
                INSERT INTO climate (ts) VALUES ('2026-06-21 19:00+00')
                RETURNING solar_altitude_deg, solar_azimuth_deg
            """)
            assert tuple(angles) == pytest.approx((73.21, 178.25), abs=0.001)
            rows = await db.fetch("""
                SELECT extract(doy FROM d)::int, extract(epoch FROM (d - (ts AT TIME ZONE 'UTC')))::int / 60,
                       fn_solar_sunrise_hour(ts) * 60, fn_solar_sunset_hour(ts) * 60
                FROM generate_series(timestamp '2027-01-01 12:00', timestamp '2028-12-31 12:00', interval '1 day') g(d)
                CROSS JOIN LATERAL (SELECT d AT TIME ZONE 'America/Denver' AS ts) local_time
            """)
            for index, (day, offset, sunrise, sunset) in enumerate(rows):
                host = compute_solar_times(day, 2027 if index < 365 else 2028, utc_offset_min=offset)
                assert abs(sunrise - host.sunrise_min) <= 0.5
                assert abs(sunset - host.sunset_min) <= 0.5
        finally:
            await db.close()

    asyncio.run(check())
