"""v_energy_daily integrates the magnitude of both channels, never a negative day (#1362, data integrity).

The synthetic day has production's shape: the 1500 W heater reads -1,480 W on ch1, a 240 V load reads positive on both
channels, and one sample nets the two on ch1. The view integrates |ch0| + |ch1|, keeps the signed integral in
signed_kwh and counts the corrected samples. It is read as the ingestor reads it.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import asyncpg
from campaign_schema import OWNER

ENTITIES = (
    "sensor.shellyproem50_0123456789ab_energy_meter_0_power",
    "sensor.shellyproem50_0123456789ab_energy_meter_1_power",
)
DAY = date(2026, 10, 25)  # America/Denver (MDT): 06:00Z to 06:00Z next day
START = datetime(2026, 10, 25, 12, tzinfo=UTC)
STEP = timedelta(minutes=5)


def samples() -> list[tuple[datetime, float, float]]:
    rows = []
    at = START
    for _ in range(12):  # an hour of heater: ch1 reads it negative
        rows.append((at, 0.0, -1480.0))
        at += STEP
    for _ in range(12):  # an hour of a 240 V load, positive on both channels
        rows.append((at, 400.0, 390.0))
        at += STEP
    rows.append((at, 357.0, -1090.0))  # heater and the 390 W leg net on ch1
    at += STEP
    rows.append((at, 0.0, 10.0))  # the last sample holds nothing: no trailing extrapolation
    return rows


async def scenario(dsn: str) -> list[asyncpg.Record]:
    owner = await asyncpg.connect(dsn, user=OWNER)
    try:
        await owner.executemany(
            "INSERT INTO public.energy (ts, watts_total, ch0_power_w, ch1_power_w, ch0_source_ts, ch1_source_ts, "
            "ch0_entity_id, ch1_entity_id, ch0_quality, ch1_quality, measurement_revision) "
            "VALUES ($1, $2::float8 + $3::float8, $2, $3, $1, $1, $4, $5, 'ok', 'ok', 'shelly_modbus_source_v2')",
            [(at, a, b, *ENTITIES) for at, a, b in samples()],
        )
    finally:
        await owner.close()
    ingestor = await asyncpg.connect(dsn, user="verdify_ingestor_runtime_login")
    try:
        return await ingestor.fetch("SELECT * FROM v_energy_daily")
    finally:
        await ingestor.close()


def test_291_integrates_load_magnitude_and_backfills_the_window(campaign_dsn):
    [new] = asyncio.run(scenario(campaign_dsn))
    assert new["date"] == DAY
    # 12 x 300 s x 1480 W + 12 x 300 s x 790 W + 300 s x 1447 W = 2.390583 kWh; the last sample holds 0 s.
    assert new["measured_kwh"] == Decimal("2.391")
    assert new["signed_kwh"] == Decimal("-0.751")  # the signed integral of a heater-dominated day is negative
    assert new["peak_watts"] == Decimal("1480.0")
    assert new["avg_watts"] == Decimal("1147.5")  # 2.390583 kWh over 2.0833 observed hours
    assert new["sample_count"] == 25 and new["sign_corrected_samples"] == 13
    assert new["observed_hours"] == 2.083  # 25 x 300 s
    assert new["available_for_scoring"] is False and new["measured_scope"] == "partial_shelly_two_channels"
