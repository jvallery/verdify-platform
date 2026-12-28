"""The climate and energy readings are kept for ever: no retention policy of theirs is left on a private TimescaleDB.

The schema file holds tables, not the jobs of TimescaleDB. So the test makes hypertables of the campaign schema's
tables and repeats, in their order, the calls with which the migrations add and remove compression and retention
policies. A later migration that gives climate or energy a retention policy fails here. Then every retention job runs.
"""

import asyncio
import re
from pathlib import Path

import asyncpg
from campaign_schema import OWNER

MIGRATIONS = Path(__file__).resolve().parents[1] / "db/migrations"
POLICY = r"(?:add|remove)_(?:compression|retention)_policy"
CALL = re.compile(rf"^SELECT (?:public\.)?({POLICY}\('(?:public\.)?(\w+)'[^;]*\));", re.M)
KEPT = ("climate", "energy")
COMPRESSED = (*KEPT, "climate_action_log", "diagnostics", "setpoint_snapshot", "system_state")
TRIMMED = ("diagnostics", "esp32_logs", "fixed_panel_native_events", "setpoint_snapshot", "weather_forecast")
# The columns that a table wants besides its time, with their values.
MORE = {
    **dict.fromkeys(("climate", "energy", "diagnostics"), ("greenhouse_id", "'vallery'")),
    "esp32_logs": ("level, message", "'info', 'text'"),
    "setpoint_snapshot": ("parameter, value", "'temp_low', 60"),
    "weather_forecast": ("fetched_at", "now()"),
}


def calls() -> list[tuple[str, str]]:
    """Each call of a policy function in the migrations, with its table."""
    found = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        sql = re.sub(r"--[^\n]*", "", path.read_text())
        here = CALL.findall(sql)
        # 158 writes its calls in a loop. It repeats the policies of 050 and 060.
        assert len(here) == len(re.findall(POLICY, sql)) or path.name.startswith("158-"), path.name
        found += here
    return found


async def exercise(dsn: str) -> tuple[set, dict]:
    conn = await asyncpg.connect(dsn, user=OWNER)
    try:
        await conn.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
        exists = "SELECT to_regclass('public.' || $1) IS NOT NULL"
        live = [(call, table) for call, table in calls() if await conn.fetchval(exists, table)]
        tables = sorted({table for _, table in live})
        # Paused in the transaction that makes them: TimescaleDB's scheduler starts a new job at once, and could drop
        # the old rows below.
        async with conn.transaction():
            for table in tables:
                clock = "received_at" if table == "fixed_panel_native_events" else "ts"
                await conn.execute(f"SELECT public.create_hypertable('public.{table}', '{clock}')")
                await conn.execute(f"ALTER TABLE public.{table} SET (timescaledb.compress)")
            for call, _ in live:
                await conn.execute(f"SELECT public.{call}")
            await conn.execute(
                "SELECT public.alter_job(job_id, scheduled => false) FROM timescaledb_information.jobs "
                "WHERE proc_name IN ('policy_retention', 'policy_compression')"
            )
        for table, (columns, values) in MORE.items():
            await conn.execute(
                f"INSERT INTO public.{table} (ts, {columns}) "
                f"VALUES (now() - interval '400 days', {values}), (now(), {values})"
            )
        jobs = await conn.fetch(
            "SELECT proc_name::text, hypertable_name::text, job_id FROM timescaledb_information.jobs "
            "WHERE proc_name IN ('policy_retention', 'policy_compression')"
        )
        for proc, _, job_id in jobs:
            if proc == "policy_retention":
                await conn.execute(f"CALL public.run_job({job_id})")
        rows = {table: await conn.fetchval(f"SELECT count(*) FROM public.{table}") for table in MORE}
        return {(proc, table) for proc, table, _ in jobs}, rows
    finally:
        await conn.close()


def test_330_removes_the_climate_and_energy_retention_and_nothing_else(campaign_dsn):
    policies, rows = asyncio.run(exercise(campaign_dsn))
    assert policies == {("policy_compression", table) for table in COMPRESSED} | {
        ("policy_retention", table) for table in TRIMMED
    }
    # Every retention job has run: only climate and energy still hold their 400-day-old row.
    assert rows == {table: 2 if table in KEPT else 1 for table in MORE}
