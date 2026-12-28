"""system_state and climate_action_log are compressed after 7 days (359), and every reader and writer still works.

The schema file holds ordinary tables. So the test makes hypertables of the two, runs what the migration does and lets
the two jobs run. It then reads the compressed chunk as each login that may read the tables, with two equality
conditions as well: with another index setting TimescaleDB 2.29.3 crashes when it plans such a read.
"""

import asyncio
from pathlib import Path

import asyncpg
import pytest
from campaign_schema import OWNER, body

MIGRATION = Path(__file__).resolve().parents[1] / "db/migrations/359-compress-state-and-action-log.sql"
INGESTOR = "verdify_ingestor_runtime_login"
TABLES = {"system_state": "entity", "climate_action_log": "greenhouse_id"}
# A row an hour for 40 days: some chunks are older than 7 days, and the newest is not.
ROWS = """
INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery');
SELECT public.create_hypertable('public.system_state', 'ts');
SELECT public.create_hypertable('public.climate_action_log', 'ts');
INSERT INTO public.system_state (ts, entity, value)
    SELECT now() - n * interval '1 hour', entity, 'v' || n % 7
      FROM generate_series(0, 960) n, unnest(ARRAY['greenhouse_state', 'occupancy']) entity;
INSERT INTO public.climate_action_log (ts, climate_action, priority_axis, temp_band_error_f, relay_truth)
    SELECT now() - n * interval '1 hour', CASE WHEN n % 2 = 0 THEN 'IDLE' ELSE 'HEAT' END, 'temp', n / 8.0,
           jsonb_build_object('heat1', n % 2 = 1)
      FROM generate_series(0, 960) n;
"""
JOBS = """
SELECT hypertable_name::text, job_id, config ->> 'compress_after' AS after, to_char(next_start AT TIME ZONE 'UTC', 'HH24:MI') AS at
  FROM timescaledb_information.jobs WHERE proc_name = 'policy_compression'
"""
CHUNKS = """
SELECT hypertable_name::text, bool_and(is_compressed) FILTER (WHERE range_end < now() - interval '7 days') AS old,
       bool_or(is_compressed) FILTER (WHERE range_end >= now() - interval '7 days') AS recent
  FROM timescaledb_information.chunks GROUP BY 1
"""
READS = {
    "SELECT count(*) FROM system_state WHERE entity = 'greenhouse_state' AND value = 'v3'": 137,
    "SELECT count(*) FROM climate_action_log WHERE climate_action = 'HEAT' AND priority_axis = 'temp'": 480,
    "SELECT count(*) FROM climate_action_log WHERE climate_action = ANY(ARRAY['HEAT', 'IDLE'])": 961,
}
READERS = """
SELECT l.rolname::text FROM pg_roles l WHERE l.rolcanlogin AND NOT l.rolsuper
   AND has_table_privilege(l.oid, $1::text::regclass, 'SELECT')
"""


async def stored(conn) -> dict[str, list]:
    """Every row of both tables, as text."""
    return {t: [r[0] for r in await conn.fetch(f"SELECT t::text FROM public.{t} t ORDER BY 1")] for t in TABLES}


async def exercise(dsn: str) -> dict:
    owner = await asyncpg.connect(dsn, user=OWNER)
    ingestor = await asyncpg.connect(dsn, user=INGESTOR)
    try:
        await owner.execute(ROWS)
        await owner.execute("REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA _timescaledb_functions FROM PUBLIC")
        before = await stored(owner)
        async with owner.transaction():
            await owner.execute(body(MIGRATION.read_text()))
        jobs = await owner.fetch(JOBS)
        for job in jobs:
            await owner.execute(f"CALL public.run_job({job['job_id']})")
        result = {
            "jobs": {(job["hypertable_name"], job["after"], job["at"]) for job in jobs},
            "chunks": {tuple(row) for row in await owner.fetch(CHUNKS)},
            "same": await stored(owner) == before,
            "refused": [],
        }
        logins = {read: [r[0] for r in await owner.fetch(READERS, "public." + read.split()[3])] for read in READS}
        result["logins"] = {login for names in logins.values() for login in names}
        for read, expected in READS.items():
            for login in logins[read]:
                reader = await asyncpg.connect(dsn, user=login)
                try:
                    await reader.execute("SET search_path = public")
                    assert await reader.fetchval(read) == expected, (login, read)
                except asyncpg.InsufficientPrivilegeError as error:
                    result["refused"].append((login, read, str(error)))
                finally:
                    await reader.close()
        # A reading that waited in the ingestor's queue through a long outage falls in a compressed chunk.
        await ingestor.execute(
            "INSERT INTO v_runtime_system_state_write (ts, entity, value) "
            "VALUES (now() - interval '30 days', 'greenhouse_state', 'late')"
        )
        await ingestor.execute(
            "INSERT INTO v_runtime_climate_action_log_write (ts, greenhouse_id, climate_action, priority_axis) "
            "VALUES (now() - interval '30 days', 'vallery', 'SENSOR_FAULT', 'safety')"
        )
        late = (
            "SELECT (SELECT count(*) FROM public.system_state WHERE entity = 'greenhouse_state' AND value = 'late'), "
            "(SELECT count(*) FROM public.climate_action_log WHERE climate_action = 'SENSOR_FAULT')"
        )
        result["late"] = [tuple(await owner.fetchrow(late))]
        for job in jobs:
            await owner.execute(f"CALL public.run_job({job['job_id']})")
        result["late"].append(tuple(await owner.fetchrow(late)))
        result["rows"] = {t: await owner.fetchval(f"SELECT count(*) FROM public.{t}") for t in TABLES}
        return result
    finally:
        await ingestor.close()
        await owner.close()


@pytest.fixture(scope="module")
def result(campaign_dsn):
    return asyncio.run(exercise(campaign_dsn))


def test_old_chunks_are_compressed_and_no_row_changes(result):
    assert result["jobs"] == {(table, "7 days", "05:00") for table in TABLES}
    assert result["chunks"] == {(table, True, False) for table in TABLES}
    assert result["same"]


def test_every_login_reads_the_compressed_chunks(result):
    assert {"verdify_api_runtime_login", INGESTOR, "verdify_mcp_runtime_login"} <= result["logins"]
    assert result["refused"] == []


def test_a_late_row_is_stored_and_kept(result):
    assert result["late"] == [(1, 1), (1, 1)]
    assert result["rows"] == {"system_state": 2 * 961 + 1, "climate_action_log": 962}
