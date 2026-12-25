"""The operator API's compliance and utilities metrics, read with the dashboard's own login.

The login reads both metric groups with the grants it has in production, and the table energy itself stays unreadable
to it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import asyncpg
import pytest

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
if str(API) not in sys.path:
    sys.path.insert(0, str(API))

import product_metrics as pm  # noqa: E402
from campaign_schema import OWNER  # noqa: E402

LOGIN = "verdify_dashboard_runtime_login"


TODAY = "(now() AT TIME ZONE 'America/Denver')::date"
ROWS = f"""
INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery');
INSERT INTO public.daily_band_compliance (date, definition, graded_min, reconstructed_min,
    temp_graded_min, temp_in_min, temp_below_min, temp_above_min,
    vpd_graded_min, vpd_in_min, vpd_below_min, vpd_above_min, both_graded_min, both_in_min,
    day_temp_graded_min, day_temp_in_min, night_temp_graded_min, night_temp_in_min,
    day_vpd_graded_min, day_vpd_in_min, night_vpd_graded_min, night_vpd_in_min,
    day_both_graded_min, day_both_in_min, night_both_graded_min, night_both_in_min)
VALUES ({TODAY} - 1, 'served', 1440, 0, 1440, 1080, 180, 180, 1440, 720, 360, 360, 1440, 576,
        720, 540, 720, 540, 720, 360, 720, 360, 720, 288, 720, 288),
       ({TODAY}, 'served', 600, 0, 600, 600, 0, 0, 600, 300, 300, 0, 600, 300,
        300, 300, 300, 300, 300, 150, 300, 150, 300, 150, 300, 150),
       ({TODAY} - 2, 'served', 1440, 0, 1440, 0, 1440, 0, 1440, 0, 1440, 0, 1440, 0,
        720, 0, 720, 0, 720, 0, 720, 0, 720, 0, 720, 0);
INSERT INTO public.daily_record (date, complete, kwh_metered, meter_coverage_pct, therms_est, water_gal,
    drying_s, drying_runs, furnace_starts_after_drying)
VALUES ({TODAY} - 1, true, 21.5, 96.0, 1.25, 140.0, 3600, 4, 1),
       ({TODAY} - 2, true, 99.0, 50.0, 9.0, 9.0, 0, 0, 0);
INSERT INTO public.energy (ts, kwh_today, ch0_source_ts, ch1_source_ts, ch0_quality, ch1_quality)
VALUES (now() - interval '2 hours', 1.0, now() - interval '2 hours', now() - interval '2 hours', 'ok', 'ok'),
       (now() - interval '30 seconds', 7.25, now() - interval '40 seconds', now() - interval '20 minutes',
        'ok', 'surprise');
"""


async def scenario(dsn: str) -> tuple[list, list, bool]:
    owner = await asyncpg.connect(dsn, user=OWNER)
    try:
        await owner.execute(ROWS)
    finally:
        await owner.close()
    conn = await asyncpg.connect(dsn, user=LOGIN)
    try:
        compliance = await pm._collect_compliance(conn, None)
        utilities = await pm._collect_utilities(conn, None)
        try:
            await conn.fetchval("SELECT count(*) FROM public.energy")
            reads_energy = True
        except asyncpg.InsufficientPrivilegeError:
            reads_energy = False
        return compliance, utilities, reads_energy
    finally:
        await conn.close()


def values(samples: list) -> dict:
    return {(name, labels): value for name, labels, value in samples}


def test_the_duty_reads_both_groups_through_312s_grants_and_never_energy(campaign_dsn):
    compliance, utilities, reads_energy = asyncio.run(scenario(campaign_dsn))
    assert reads_energy is False

    got = values(compliance)
    ratio = "verdify_band_compliance_ratio"
    assert got[(ratio, (("axis", "temp"), ("window", "yesterday")))] == pytest.approx(0.75)
    assert got[(ratio, (("axis", "vpd"), ("window", "yesterday")))] == pytest.approx(0.5)
    assert got[(ratio, (("axis", "both"), ("window", "yesterday")))] == pytest.approx(0.4)
    assert got[(ratio, (("axis", "temp"), ("window", "today")))] == pytest.approx(1.0)
    assert got[("verdify_band_compliance_graded_minutes", (("axis", "both"), ("window", "today")))] == 600
    # Two days, three axes, two families: the day before yesterday is not read.
    assert len(compliance) == 12

    got = values(utilities)
    assert got[("verdify_utility_yesterday", (("utility", "electric_kwh"),))] == 21.5
    assert got[("verdify_utility_yesterday", (("utility", "gas_therm"),))] == 1.25
    assert got[("verdify_utility_yesterday", (("utility", "water_gal"),))] == 140.0
    assert got[("verdify_meter_coverage_ratio", ())] == pytest.approx(0.96)
    assert got[("verdify_daily_record_complete", ())] == 1.0
    # kwh_today is NULL by design (no verified daily-reset counter), so no family reads it.
    assert not any(name == "verdify_utility_today" for name, _ in got)
    assert 30 <= got[("verdify_meter_age_seconds", (("meter", "ch0"),))] < 120
    assert 1150 <= got[("verdify_meter_age_seconds", (("meter", "ch1"),))] < 1300
    assert got[("verdify_meter_quality", (("meter", "ch0"), ("quality", "ok")))] == 1
    # An unknown quality maps to other.
    assert got[("verdify_meter_quality", (("meter", "ch1"), ("quality", "other")))] == 1
