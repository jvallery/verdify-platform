"""TimescaleDB's own scheduler runs its jobs with success, on a private server of production's versions (#2390).

The CI campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. Its database has TimescaleDB in the version to which the
migrations move production.

PostgreSQL and TimescaleDB must fit in their last number too: PostgreSQL 16.16 ends every scheduled job of a TimescaleDB
before 2.29.3 with an error. CALL run_job(), which the other tests use, does not show it, because it runs a job in the
session of the caller. So this test leaves both of its jobs to the scheduler, as production does: a compression policy
and a procedure of our own.
"""

import asyncio
import time

import asyncpg
from test_dashboard_db_band_compliance import connect, private_dsn

NAMES = ("policy_compression", "note_the_time")
JOBS = """
CREATE TABLE public.sample (ts timestamptz NOT NULL, value float8);
SELECT public.create_hypertable('public.sample', 'ts', chunk_time_interval => interval '1 day');
INSERT INTO public.sample SELECT now() - n * interval '1 hour', n FROM generate_series(1, 240) n;
ALTER TABLE public.sample SET (timescaledb.compress);
SELECT public.add_compression_policy('public.sample', interval '2 days', initial_start => now());
CREATE TABLE public.noted (at timestamptz NOT NULL);
CREATE PROCEDURE public.note_the_time(job_id int, config jsonb) LANGUAGE sql AS
    'INSERT INTO public.noted VALUES (clock_timestamp())';
SELECT public.add_job('public.note_the_time', interval '1 hour', initial_start => now());
"""
RESULTS = """
SELECT j.proc_name, s.last_run_status FROM timescaledb_information.jobs j
  JOIN timescaledb_information.job_stats s USING (job_id) WHERE j.proc_name = ANY($1::text[])
"""
ERRORS = "SELECT proc_name, err_message FROM timescaledb_information.job_errors WHERE proc_name = ANY($1::text[])"


async def results(conn: asyncpg.Connection) -> dict[str, str | None]:
    return {row["proc_name"]: row["last_run_status"] for row in await conn.fetch(RESULTS, list(NAMES))}


async def exercise(dsn: str) -> tuple[dict, list, int, int]:
    conn = await connect(dsn)
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
        # An older server would pass with any TimescaleDB and prove nothing.
        assert int(await conn.fetchval("SHOW server_version_num")) >= 160016
        await conn.execute(JOBS)
        # The scheduler looks for new jobs every five seconds.
        end = time.monotonic() + 120
        found = await results(conn)
        while len(found) < len(NAMES) or None in found.values():
            assert time.monotonic() < end, f"the scheduler has not run both jobs: {found}"
            await asyncio.sleep(0.5)
            found = await results(conn)
        errors = [tuple(row) for row in await conn.fetch(ERRORS, list(NAMES))]
        noted = await conn.fetchval("SELECT count(*) FROM public.noted")
        compressed = await conn.fetchval(
            "SELECT count(*) FROM timescaledb_information.chunks WHERE hypertable_name = 'sample' AND is_compressed"
        )
        return found, errors, noted, compressed
    finally:
        await conn.close()


def test_the_scheduler_runs_its_jobs_with_success():
    found, errors, noted, compressed = asyncio.run(exercise(private_dsn()))
    assert found == dict.fromkeys(NAMES, "Success"), errors
    assert errors == []
    # Both jobs also did their work.
    assert noted == 1 and compressed > 0
