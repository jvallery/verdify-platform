"""TimescaleDB's own scheduler runs its jobs with success, on a private server of production's versions (#2390).

PostgreSQL and TimescaleDB must fit in their last number too: PostgreSQL 16.16 ends every scheduled job of a TimescaleDB
before 2.29.3 with an error. CALL run_job(), which the other tests use, does not show it, because it runs a job in the
session of the caller. So this test leaves both of its jobs to the scheduler, as production does: a compression policy
and the procedure that trims the source ledgers.
"""

import asyncio
import time

import asyncpg
from campaign_schema import OWNER

NAMES = ("policy_compression", "trim_source_ledgers_job")
JOBS = """
INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery');
SELECT public.create_hypertable('public.energy', 'ts', chunk_time_interval => interval '1 day');
INSERT INTO public.energy (ts, watts_total) SELECT now() - n * interval '1 hour', n FROM generate_series(1, 240) n;
ALTER TABLE public.energy SET (timescaledb.compress);
INSERT INTO public.climate_source_events (event_id, source_ts, greenhouse_id, source_runtime_instance_id,
    source_connection_generation, climate_payload, sample_provenance, event_sha256, accepted_at)
SELECT gen_random_uuid(), at, 'vallery', gen_random_uuid(), 1, '{}', '{}', sha256(''), at
  FROM (VALUES (now() - interval '36 days'), (now() - interval '34 days')) AS event(at);
SELECT public.add_compression_policy('public.energy', interval '2 days', initial_start => now());
SELECT public.add_job('public.trim_source_ledgers_job', interval '1 day', initial_start => now());
"""
RESULTS = """
SELECT j.proc_name, s.last_run_status FROM timescaledb_information.jobs j
  JOIN timescaledb_information.job_stats s USING (job_id) WHERE j.proc_name = ANY($1::text[])
"""
ERRORS = "SELECT proc_name, err_message FROM timescaledb_information.job_errors WHERE proc_name = ANY($1::text[])"


async def results(conn: asyncpg.Connection) -> dict[str, str | None]:
    return {row["proc_name"]: row["last_run_status"] for row in await conn.fetch(RESULTS, list(NAMES))}


async def exercise(dsn: str) -> tuple[dict, list, list, int]:
    conn = await asyncpg.connect(dsn, user=OWNER)
    try:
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
        ages = [row[0] for row in await conn.fetch("SELECT (now() - accepted_at) FROM public.climate_source_events")]
        compressed = await conn.fetchval(
            "SELECT count(*) FROM timescaledb_information.chunks WHERE hypertable_name = 'energy' AND is_compressed"
        )
        return found, errors, [age.days for age in ages], compressed
    finally:
        await conn.close()


def test_the_scheduler_runs_its_jobs_with_success(campaign_dsn):
    found, errors, days, compressed = asyncio.run(exercise(campaign_dsn))
    assert found == dict.fromkeys(NAMES, "Success"), errors
    assert errors == []
    # Both jobs also did their work.
    assert days == [34] and compressed > 0
