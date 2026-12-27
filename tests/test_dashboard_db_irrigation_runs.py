"""Relay-run observation bounds on the campaign database, with both reader grants."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import irrigation_db_support as support
import pytest
from campaign_schema import OWNER
from conftest import isolated_mutation_test_dsn

from verdify_services.irrigation import runs

asyncpg = pytest.importorskip("asyncpg")

try:
    DSN = isolated_mutation_test_dsn()
except ValueError:
    DSN = None

pytestmark = pytest.mark.skipif(DSN is None, reason="needs VERDIFY_ISOLATED_TEST_DSN (campaign private PostgreSQL)")


@pytest.mark.parametrize("login", ["verdify_dashboard_runtime_login", "verdify_mcp_runtime_login"])
@pytest.mark.parametrize("climate_present", [False, True])
def test_open_seed_stops_at_last_report_and_keeps_true_start(campaign_dsn, login, climate_present):
    async def scenario():
        owner = await asyncpg.connect(DSN, user=OWNER)
        reader = await asyncpg.connect(DSN, user=login)
        try:
            await support.seed_program(owner)
            at = await owner.fetchval("SELECT now()")
            start = at - timedelta(days=4)
            seed_at = at - timedelta(days=3)
            report_at = at - timedelta(days=2)
            await owner.executemany(
                "INSERT INTO equipment_state (ts, equipment, state, greenhouse_id) VALUES ($1, 'drip_wall', $2, 'vallery')",
                [(start - timedelta(seconds=1), False), (start, True), (seed_at, True)],
            )
            # A fresh ingestor heartbeat cannot stand in for a silent controller.
            await owner.execute(
                "INSERT INTO system_state (ts, entity, value, greenhouse_id) "
                "VALUES ($1, 'ingestor_heartbeat', 'alive', 'vallery')",
                at,
            )
            if climate_present:
                await owner.execute("INSERT INTO climate (ts, greenhouse_id) VALUES ($1, 'vallery')", report_at)
            expected_end = report_at if climate_present else seed_at
            windows = {"L01": (at - timedelta(days=1), at)}
            expected = [runs.RelayRun("L01", start, expected_end, open=True)]
            assert await runs.relay_runs(reader, windows, at) == expected
            assert await runs.relay_runs(reader, windows, at + timedelta(hours=1)) == expected

            # Real reporting resumes: even the old ON edge may now accrue to the query time.
            await owner.execute("INSERT INTO climate (ts, greenhouse_id) VALUES ($1, 'vallery')", at)
            assert await runs.relay_runs(reader, windows, at) == [runs.RelayRun("L01", start, at, open=True)]
        finally:
            await reader.close()
            await owner.close()

    asyncio.run(scenario())
