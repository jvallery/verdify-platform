"""Every runtime login may read a compressed chunk, on a private TimescaleDB of production's version (#2295).

The CI campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. Its database has TimescaleDB in the version to which the
migrations move production.

A scan of a compressed chunk calls functions of the extension with the rights of the login that reads. In a fresh
database PUBLIC may execute all of them, so every other test passes when a grant is missing. In production PUBLIC may
not execute what an update of the extension adds: 217 changed the owner's default rights. TimescaleDB 2.29 added two
functions that such a scan needs, and 325 and 327 grant them to the runtime roles. So this test takes the rights from
PUBLIC, runs the grants of the migrations, and reads as each login. When a later version needs one more function, it
fails until a migration grants that function.

It does not run what a migration takes away (REVOKE, DROP OWNED BY). The qualification of a migration on a copy of
production sees that: db/qualification/compressed-chunk-readers.sql.
"""

import asyncio
import re
from pathlib import Path

import asyncpg
from irrigation_db_support import schema_sections
from test_dashboard_db_band_compliance import OWNER, PRODUCTION_ROLES, as_admin, connect, private_dsn

MIGRATIONS = Path(__file__).resolve().parents[1] / "db/migrations"
GRANTS = re.compile(r"^GRANT EXECUTE ON FUNCTION _timescaledb_functions\.[^;]*;", re.M)
# The runtime roles that read setpoint_snapshot when 327 came, each with the schema of the relation that it reads: the
# table itself, or a view in the role's own schema (268). 336, 337 and 338 have retired three of them as readers since:
# HA backfill, planner and API. Take those out here when a new version needs new grants.
READERS = {
    "verdify_api_runtime": "public",
    "verdify_dashboard_runtime": "public",
    "verdify_ingestor_runtime": "public",
    "verdify_mcp_runtime": "public",
    "verdify_grafana_runtime": "verdify_grafana_runtime",
    "verdify_ha_backfill_runtime": "verdify_ha_backfill_runtime",
    "verdify_lab_publisher_runtime": "verdify_lab_publisher_runtime",
    "verdify_planner_runtime": "verdify_planner_runtime",
}
ROWS = 500
# The two forms in which the services ask, with bound parameters.
READS = {"greenhouse_id = $1": "vallery", "greenhouse_id = ANY($1::text[])": ["vallery", "none"]}

# One compressed chunk with 158's settings. The index on greenhouse_id gives it a bloom filter for that column.
CHUNK = f"""
SELECT public.create_hypertable('public.setpoint_snapshot', 'ts');
ALTER TABLE public.setpoint_snapshot SET (timescaledb.compress = true,
    timescaledb.compress_segmentby = 'parameter', timescaledb.compress_orderby = 'ts DESC');
INSERT INTO public.setpoint_snapshot (ts, parameter, value)
    SELECT '2026-11-04 12:00+00'::timestamptz + n * interval '1 s', 'temp_low', n FROM generate_series(1, {ROWS}) n;
SELECT public.compress_chunk(chunk) FROM public.show_chunks('public.setpoint_snapshot') chunk;
"""


def reader(role: str, schema: str) -> str:
    """The role with its login, and the relation that it reads."""
    sql = f"CREATE ROLE {role} NOLOGIN; CREATE ROLE {role}_login LOGIN IN ROLE {role};"
    if schema != "public":
        sql += f"""
            CREATE SCHEMA {schema};
            GRANT USAGE ON SCHEMA {schema} TO {role};
            CREATE VIEW {schema}.setpoint_snapshot WITH (security_barrier = true) AS
                SELECT * FROM public.setpoint_snapshot;"""
    return f"{sql} GRANT SELECT ON {schema}.setpoint_snapshot TO {role};"


async def refused(dsn: str) -> dict[str, set[str]]:
    """What the database answers to each reader that may not read the chunk."""
    answers: dict[str, set[str]] = {}
    for role, schema in READERS.items():
        conn = await connect(dsn, f"{role}_login")
        try:
            for condition, value in READS.items():
                read = f"SELECT count(*) FROM {schema}.setpoint_snapshot WHERE {condition}"
                try:
                    assert await conn.fetchval(read, value) == ROWS, (role, read)
                except asyncpg.InsufficientPrivilegeError as error:
                    answers.setdefault(role, set()).add(str(error))
        finally:
            await conn.close()
    return answers


async def exercise(dsn: str) -> tuple[dict, dict]:
    await as_admin(dsn, PRODUCTION_ROLES)
    sections = schema_sections()
    owner = await connect(dsn, OWNER)
    try:
        await owner.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
        for name, kind in (("setpoint_snapshot", "TABLE"), ("idx_setpoint_snapshot_ghid_param_ts", "INDEX")):
            await owner.execute(sections[name, kind, "public"])
        await owner.execute(CHUNK)
        await owner.execute("REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA _timescaledb_functions FROM PUBLIC")
        for role, schema in READERS.items():
            await owner.execute(reader(role, schema))
        before = await refused(dsn)
        grants = [grant for path in sorted(MIGRATIONS.glob("*.sql")) for grant in GRANTS.findall(path.read_text())]
        # 325 and 327 also name the roles that READERS has lost, and a grant to a missing role fails.
        for role in set(re.findall(r"\bverdify_\w+", " ".join(grants))) - READERS.keys():
            await owner.execute(f"CREATE ROLE {role} NOLOGIN")
        for grant in grants:
            await owner.execute(grant)
        return before, await refused(dsn)
    finally:
        await owner.close()


def test_every_runtime_login_may_read_a_compressed_chunk():
    before, after = asyncio.run(exercise(private_dsn()))
    # Before the grants every reader is refused, so the reads do need them.
    assert set(before) == set(READERS), before
    assert after == {}
