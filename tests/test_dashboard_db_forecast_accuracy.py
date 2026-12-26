"""The forecast is compared with what the outdoor sensors measured, and each hour with the forecast that was known then.

It runs on production's schema with made-up rows, and reads the correction as Grafana does.
"""

import asyncio

import asyncpg
import campaign_schema
import pytest

# Four minutes of an hour two days ago: 77 F at 100 % humidity outdoors (so no VPD at all), 8 kPa indoors. The forecast
# for that hour came five hours before it, two hours before it, and once more an hour after it, which is too late.
ROWS = """
CREATE TEMP TABLE fixture AS SELECT date_trunc('hour', now(), 'UTC') - interval '48 hours' AS hour;
INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Test');
INSERT INTO climate (ts, outdoor_temp_f, outdoor_rh_pct, solar_irradiance_w_m2, vpd_avg)
    SELECT hour + n * interval '1 minute', 77, 100, 100, 8 FROM fixture CROSS JOIN generate_series(0, 3) n;
INSERT INTO weather_forecast (ts, fetched_at, temp_f, rh_pct, vpd_kpa, solar_w_m2)
    SELECT hour, hour - interval '5 hours', 77, 100, 0, 100 FROM fixture UNION ALL
    SELECT hour, hour - interval '2 hours', 77, 100, 0, 100 FROM fixture UNION ALL
    SELECT hour, hour + interval '1 hour', 120, 10, 9, 500 FROM fixture;
"""


@pytest.fixture
def on_rows(campaign_dsn):
    """Runs a test on ROWS in a session of the owner, which leaves nothing behind."""

    def run(test):
        async def body():
            conn = await asyncpg.connect(campaign_dsn, user=campaign_schema.OWNER)
            transaction = conn.transaction()
            await transaction.start()
            try:
                await conn.execute(ROWS)
                await test(conn)
            finally:
                await transaction.rollback()
                await conn.close()

        asyncio.run(body())

    return run


async def accuracy(conn):
    (row,) = await conn.fetch("SELECT * FROM v_forecast_accuracy")
    return row


async def samples(conn, parameter, lead_hours):
    await conn.execute("SET LOCAL ROLE verdify_grafana_runtime_login")
    row = await conn.fetchrow(
        "SELECT * FROM verdify_grafana_runtime.fn_forecast_correction($1, $2)", parameter, lead_hours
    )
    await conn.execute("RESET ROLE")
    return row["samples"], row["avg_error"]


def test_the_newest_forecast_before_the_hour_meets_the_outdoor_reading(on_rows):
    async def test(conn):
        row = await accuracy(conn)
        assert row["actual_temp"] == 77 and row["temp_error_f"] == 0
        assert row["actual_vpd"] == 0 and row["vpd_error_kpa"] == 0  # the indoor 8 kPa has no part in it
        assert row["vpd_minutes"] == 1
        # How far ahead the forecast was made, not how long ago the hour is.
        assert row["lead_hours"] == 2
        assert await samples(conn, "temp_f", 3) == (1, 0)
        assert (await samples(conn, "temp_f", 1))[0] == 0
        assert await samples(conn, "unsupported", 24) == (0, None)
        leads = "SELECT lead_hours FROM v_forecast_outdoor_pairs ORDER BY fetched_at"
        assert [r["lead_hours"] for r in await conn.fetch(leads)] == [5, 2]

    on_rows(test)


def test_a_missing_humidity_gives_no_vpd_error(on_rows):
    async def test(conn):
        await conn.execute("UPDATE climate SET outdoor_rh_pct = NULL")
        row = await accuracy(conn)
        assert row["actual_vpd"] is None and row["vpd_error_kpa"] is None

    on_rows(test)


def test_weather_is_the_instant_and_sunlight_the_hour_before_it(on_rows):
    async def test(conn):
        # The minutes after the hour are very different, and count for neither.
        await conn.execute("""
            UPDATE climate SET outdoor_temp_f = 100, outdoor_rh_pct = 10 WHERE ts > (SELECT hour FROM fixture);
            UPDATE climate SET solar_irradiance_w_m2 = 900;
            INSERT INTO climate (ts, outdoor_temp_f, outdoor_rh_pct, solar_irradiance_w_m2, vpd_avg)
                SELECT hour - n * interval '1 minute', 50, 40, 100, 9 FROM fixture CROSS JOIN generate_series(1, 60) n;
        """)
        row = await accuracy(conn)
        assert (row["actual_temp"], row["actual_vpd"]) == (77, 0)
        assert (row["actual_solar"], row["solar_error_w"], row["solar_minutes"]) == (100, 0, 60)
        # Made after the hour of sunlight began: good for the temperature, too late for the sunlight.
        await conn.execute("""INSERT INTO weather_forecast (ts, fetched_at, temp_f, rh_pct, vpd_kpa, solar_w_m2)
            SELECT hour, hour - interval '30 minutes', 77, 100, 0, 900 FROM fixture""")
        row = await accuracy(conn)
        assert (float(row["lead_hours"]), row["solar_lead_hours"]) == (0.5, 2)
        assert (row["forecast_solar"], row["solar_error_w"]) == (100, 0)
        assert await samples(conn, "solar_w_m2", 24) == (1, 0)
        # An hour with a minute missing has no measured sunlight.
        await conn.execute("DELETE FROM climate WHERE ts = (SELECT hour - interval '1 hour' FROM fixture)")
        row = await accuracy(conn)
        assert (row["actual_solar"], row["solar_error_w"], row["solar_minutes"]) == (None, None, 59)

    on_rows(test)
