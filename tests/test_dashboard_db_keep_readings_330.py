"""Migration 330 on a private TimescaleDB: only the climate and energy retention policies go.

The CI campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. The test makes the five hypertables of migration 158, runs 158
for their policies, then runs the statements between 330's $predecessor$ and $successor$ blocks: once with the climate
and energy retention jobs, paused as production's are, and once more without them.
"""

import asyncio
from pathlib import Path

from test_dashboard_db_band_compliance import OWNER, PRODUCTION_ROLES, as_admin, connect, private_dsn

MIGRATIONS = Path(__file__).resolve().parents[1] / "db/migrations"
KEPT = ("climate", "energy")
TABLES = (*KEPT, "diagnostics", "esp32_logs", "setpoint_snapshot")


def migration_body() -> str:
    sql = (MIGRATIONS / "330-keep-climate-and-energy-readings.sql").read_text()
    assert sql.count("END $predecessor$;") == 1 and sql.count("DO $successor$") == 1
    return sql.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]


async def policies(conn) -> dict[tuple[str, str], tuple[int, bool, str]]:
    rows = await conn.fetch(
        "SELECT proc_name, hypertable_name, job_id, scheduled, config::text FROM timescaledb_information.jobs "
        "WHERE proc_name IN ('policy_retention', 'policy_compression')"
    )
    return {tuple(row)[:2]: tuple(row)[2:] for row in rows}


async def exercise(dsn: str) -> tuple[dict, dict, dict, dict]:
    await as_admin(dsn, PRODUCTION_ROLES)
    conn = await connect(dsn, OWNER)
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
        for table in TABLES:
            await conn.execute(f"CREATE TABLE public.{table} (ts timestamptz NOT NULL, parameter text)")
            await conn.execute(f"SELECT public.create_hypertable('public.{table}', 'ts')")
        # Paused in the transaction that makes them: TimescaleDB's scheduler starts a new job at once, and could drop
        # the old rows below.
        async with conn.transaction():
            await conn.execute((MIGRATIONS / "158-compression-retention-policies.sql").read_text())
            await conn.execute(
                "SELECT public.alter_job(job_id, scheduled => false) FROM timescaledb_information.jobs "
                "WHERE proc_name IN ('policy_retention', 'policy_compression')"
            )
        for table in TABLES:
            await conn.execute(
                f"INSERT INTO public.{table} VALUES (now() - interval '400 days', 'old'), (now(), 'new')"
            )
        before = await policies(conn)
        await conn.execute(migration_body())
        after = await policies(conn)
        await conn.execute(migration_body())
        again = await policies(conn)
        for (proc, _), (job_id, _, _) in again.items():
            if proc == "policy_retention":
                await conn.execute(f"CALL public.run_job({job_id})")
        rows = {table: await conn.fetchval(f"SELECT count(*) FROM public.{table}") for table in TABLES}
        return before, after, again, rows
    finally:
        await conn.close()


def test_330_removes_the_climate_and_energy_retention_and_nothing_else():
    before, after, again, rows = asyncio.run(exercise(private_dsn()))
    gone = {("policy_retention", table) for table in KEPT}
    assert len(before) == 9 and not any(scheduled for _, scheduled, _ in before.values())
    assert after == {key: job for key, job in before.items() if key not in gone}
    assert again == after
    # Every retention job that is left has run: only climate and energy still hold their 400-day-old row.
    assert rows == {table: 2 if table in KEPT else 1 for table in TABLES}
