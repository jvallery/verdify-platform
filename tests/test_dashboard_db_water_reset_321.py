"""The water materializer: a counter reset keeps the gallons used since boot.

The pulse counter restarts from zero at controller boot. The materializer keeps the reset row and books the counter's
value as a delta from zero over the interval since the last sample, under the same quality rules as any other step:
up to 25 gallons, or 25 for every five minutes when the interval is longer. The ingestor's login runs it here, through
the function that the ingestor calls.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import asyncpg
import pytest
from campaign_schema import OWNER

TABLES = ("climate", "equipment_state", "system_state", "water_meter_events", "water_meter_materializer_state")


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    async def run():
        conn = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
        finally:
            await conn.close()

    asyncio.run(run())
    return campaign_dsn


def materialize(dsn, samples: list[tuple[int, float]], relays: list[tuple[int, str, bool]] = ()):
    """Load samples (seconds after t0, counter gallons) and relay edges (seconds, relay, state), run the materializer,
    return its events."""

    async def run():
        conn = await asyncpg.connect(dsn, user=OWNER)
        ingestor = await asyncpg.connect(dsn, user="verdify_ingestor_runtime_login")
        try:
            await conn.execute(f"TRUNCATE {', '.join(TABLES)}")
            t0 = await conn.fetchval("SELECT date_trunc('minute', now()) - interval '2 hours'")
            await conn.executemany(
                "INSERT INTO climate (ts, greenhouse_id, water_total_gal) VALUES ($1, 'vallery', $2)",
                [(t0 + timedelta(seconds=s), gal) for s, gal in samples],
            )
            await conn.executemany(
                "INSERT INTO equipment_state (ts, greenhouse_id, equipment, state) VALUES ($1, 'vallery', $2, $3)",
                [(t0 + timedelta(seconds=s), relay, state) for s, relay, state in relays],
            )
            await ingestor.fetchrow("SELECT * FROM public.fn_runtime_materialize_water_meter_events('vallery', now())")
            rows = await conn.fetch(
                "SELECT ts, event_type, delta_gal, quality_flag, prior_ts, prior_total_gal, raw, materializer_revision, "
                "attribution_class, attributed_scope "
                "FROM water_meter_events ORDER BY ts, event_type"
            )
            return t0, rows
        finally:
            await conn.close()
            await ingestor.close()

    return asyncio.run(run())


def accepted(rows) -> float:
    """What the daily water total counts (v_water_meter_daily): delta events of quality ok."""
    return round(sum(r["delta_gal"] for r in rows if r["event_type"] == "delta" and r["quality_flag"] == "ok"), 3)


# 500 then 501 gal; the controller reboots, reads 0, then 0.6 and 1.0 gal since boot. All samples 60 s apart.
BOOT = [(0, 500.0), (60, 501.0), (120, 0.0), (180, 0.6), (240, 1.0)]


def test_a_short_reboot_keeps_the_gallons_used_since_boot(dsn):
    t0, rows = materialize(dsn, BOOT)
    kinds = [(r["event_type"], r["quality_flag"]) for r in rows]
    assert kinds == [
        ("initial", "ok"),
        ("delta", "ok"),
        ("phantom_zero", "phantom_zero"),
        ("delta", "ok"),
        ("reset", "counter_reset"),
        ("delta", "ok"),
    ]
    after_reset = rows[3]
    assert after_reset["ts"] == t0 + timedelta(seconds=180)
    # The interval starts at the counter's zero reading after the boot, not at the last sample before it.
    assert (after_reset["prior_ts"], after_reset["prior_total_gal"]) == (t0 + timedelta(seconds=120), 0.0)
    assert after_reset["delta_gal"] == pytest.approx(0.6)
    assert '"after_counter_reset": true' in after_reset["raw"]
    assert rows[4]["delta_gal"] == 0  # the reset row itself still carries no volume
    assert {r["materializer_revision"] for r in rows} == {"migration_335"}
    assert accepted(rows) == 2.0  # 1 before the reboot, 0.6 + 0.4 after it


def test_a_reboot_after_a_silence_counts_from_the_zero_readings(dsn):
    # 11-17 17:16Z (iso-2): silent 30 minutes, then the rebooted counter reads 0 for 25 minutes and 1 gal a minute
    # later. That gallon is an ok delta from the newest zero reading.
    zeros = [(1860 + 60 * i, 0.0) for i in range(25)]
    t0, rows = materialize(dsn, [(0, 4.0), (60, 4.0), *zeros, (3360, 1.0), (3420, 2.0)])
    deltas = [(r["prior_ts"], r["delta_gal"], r["quality_flag"]) for r in rows if r["event_type"] == "delta"]
    assert deltas == [(t0 + timedelta(seconds=3300), 1.0, "ok"), (t0 + timedelta(seconds=3360), 1.0, "ok")]
    assert accepted(rows) == 2.0


def test_a_long_outage_keeps_the_volume_out_of_ok_delivery(dsn):
    # The counter was silent for 30 minutes across the reboot and never read zero. In that time at most 150 gallons
    # (25 for every five minutes) can have run: 3 count, and 200 are held out.
    _, rows = materialize(dsn, [(0, 500.0), (60, 501.0), (1860, 3.0), (1920, 3.5)])
    deltas = [(r["delta_gal"], r["quality_flag"]) for r in rows if r["event_type"] == "delta"]
    assert deltas == [(1.0, "ok"), (pytest.approx(3.0), "ok"), (pytest.approx(0.5), "ok")]
    assert accepted(rows) == 4.5
    _, rows = materialize(dsn, [(0, 500.0), (60, 501.0), (1860, 200.0), (1920, 200.5)])
    deltas = [(r["delta_gal"], r["quality_flag"]) for r in rows if r["event_type"] == "delta"]
    assert deltas == [(1.0, "ok"), (0.0, "high_delta"), (pytest.approx(0.5), "ok")]
    assert accepted(rows) == 1.5


def test_a_drop_that_is_not_a_reboot_is_held_out_as_a_high_delta(dsn):
    # A glitch reading of 470 after 501 is booked as a reset; its 470 gal exceed 25 and stay out of ok delivery.
    # #1668 item 2: the high_delta row stores 0 and keeps the 470 gal in raw, so an unfiltered sum is safe.
    _, rows = materialize(dsn, [(0, 500.0), (60, 501.0), (120, 470.0), (180, 470.5)])
    deltas = [(r["delta_gal"], r["quality_flag"]) for r in rows if r["event_type"] == "delta"]
    assert deltas == [(1.0, "ok"), (0.0, "high_delta"), (0.5, "ok")]
    assert json.loads(rows[[r["quality_flag"] for r in rows].index("high_delta")]["raw"])["held_delta_gal"] == 470.0
    assert accepted(rows) == 1.5
    assert round(sum(r["delta_gal"] for r in rows), 3) == 1.5


def test_an_overlap_of_wetting_relays_only_is_climate_wetting(dsn):
    # #1668 item 3: fog and a mister both start inside one meter interval; the class stays ambiguous_overlap and the
    # scope is climate_wetting. A drip in the overlap keeps the scope empty.
    wet = [(70, "fog", True), (80, "mister_south", True), (110, "fog", False), (115, "mister_south", False)]
    _, rows = materialize(dsn, [(0, 10.0), (60, 10.0), (120, 12.0)], wet)
    delta = [r for r in rows if r["event_type"] == "delta"][-1]
    assert (delta["attribution_class"], delta["attributed_scope"]) == ("ambiguous_overlap", "climate_wetting")
    mixed = [(70, "fog", True), (80, "drip_wall", True), (110, "fog", False), (115, "drip_wall", False)]
    _, rows = materialize(dsn, [(0, 10.0), (60, 10.0), (120, 12.0)], mixed)
    delta = [r for r in rows if r["event_type"] == "delta"][-1]
    assert (delta["attribution_class"], delta["attributed_scope"]) == ("ambiguous_overlap", None)
