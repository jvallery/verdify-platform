"""Every login that may read setpoint_snapshot may read its compressed chunks, on production's TimescaleDB (#2295).

A scan of a compressed chunk calls functions of the extension with the rights of the login that reads. TimescaleDB
2.29 added two that need a grant of their own (campaign_schema.FUNCTIONS), because in production PUBLIC may not execute
what an update of the extension adds. The roles and grants are production's. The logins come from the catalog, so a new
reader needs the grants too, and each reads the relation that its own search_path names: the table, or the view in its
own schema.

A new version of TimescaleDB makes its new functions open to PUBLIC in a fresh database, but not in production. So the
test takes the rights on all functions of the extension from PUBLIC, and fails when a scan needs one more of them.

The owner is a superuser, whom no missing grant stops: test_dashboard_db_campaign_schema.py checks its grants.
"""

import asyncio

import asyncpg
from campaign_schema import FUNCTIONS, OWNER

ROWS = 500
# The two forms in which the services ask, with bound parameters.
READS = {"greenhouse_id = $1": "vallery", "greenhouse_id = ANY($1::text[])": ["vallery", "none"]}

# One compressed chunk with production's settings. The index on greenhouse_id gives it a bloom filter for that column.
CHUNK = f"""
INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery');
SELECT public.create_hypertable('public.setpoint_snapshot', 'ts');
ALTER TABLE public.setpoint_snapshot SET (timescaledb.compress = true,
    timescaledb.compress_segmentby = 'parameter', timescaledb.compress_orderby = 'ts DESC');
INSERT INTO public.setpoint_snapshot (ts, parameter, value)
    SELECT '2026-11-04 12:00+00'::timestamptz + n * interval '1 s', 'temp_low', n FROM generate_series(1, {ROWS}) n;
SELECT public.compress_chunk(chunk) FROM public.show_chunks('public.setpoint_snapshot') chunk;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA _timescaledb_functions FROM PUBLIC;
"""
# The logins that may read the table, or a view that reads it at any depth.
READERS = """
WITH RECURSIVE relation(oid) AS (
    SELECT 'public.setpoint_snapshot'::regclass::oid
    UNION
    SELECT w.ev_class FROM relation r
      JOIN pg_depend d ON d.refobjid = r.oid AND d.refclassid = 'pg_class'::regclass AND d.classid = 'pg_rewrite'::regclass
      JOIN pg_rewrite w ON w.oid = d.objid
)
SELECT DISTINCT l.rolname::text FROM pg_roles l, relation JOIN pg_class c USING (oid)
 WHERE l.rolcanlogin AND NOT l.rolsuper AND c.relkind <> 'm'
   AND has_schema_privilege(l.oid, c.relnamespace, 'USAGE') AND has_any_column_privilege(l.oid, c.oid, 'SELECT')
"""
# The roles through which a login holds a right on a function: itself, or a role that it is in.
HOLDERS = """
SELECT g.rolname::text FROM pg_proc p, aclexplode(p.proacl) a JOIN pg_roles g ON g.oid = a.grantee
 WHERE p.oid = $1::text::regprocedure AND a.privilege_type = 'EXECUTE' AND pg_has_role($2::text, g.oid, 'USAGE')
"""


async def refused(dsn: str, login: str) -> dict[str, str]:
    """The reads that the database refuses to a login, with its answers."""
    answers = {}
    conn = await asyncpg.connect(dsn, user=login)
    try:
        for condition, value in READS.items():
            try:
                read = f"SELECT count(*) FROM setpoint_snapshot WHERE {condition}"
                assert await conn.fetchval(read, value) == ROWS, (login, read)
            except asyncpg.InsufficientPrivilegeError as error:
                answers[condition] = str(error)
    finally:
        await conn.close()
    return answers


async def exercise(dsn: str) -> tuple[dict, dict, dict]:
    owner = await asyncpg.connect(dsn, user=OWNER)
    try:
        await owner.execute(CHUNK)
        logins = [row[0] for row in await owner.fetch(READERS)]
        before = {login: await refused(dsn, login) for login in logins}
        without = {}
        for login in logins:
            for function in FUNCTIONS:
                holders = [row[0] for row in await owner.fetch(HOLDERS, function, login)]
                for holder in holders:
                    await owner.execute(f"REVOKE EXECUTE ON FUNCTION {function} FROM {holder}")
                without[login, function] = await refused(dsn, login)
                for holder in holders:
                    await owner.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {holder}")
        return before, without, {login: await refused(dsn, login) for login in logins}
    finally:
        await owner.close()


def test_every_runtime_login_may_read_a_compressed_chunk(campaign_dsn):
    before, without, after = asyncio.run(exercise(campaign_dsn))
    # One login reads through the view in its own schema, one by pg_read_all_data, the others by a grant on the table.
    assert {"verdify_grafana_runtime_login", "verdify_db_dump_runtime_login"} < set(before)
    assert before == after == dict.fromkeys(before, {})
    # Without either function a read of each of them fails, so the grants are what lets them read.
    for (login, function), answers in without.items():
        name = function.partition(".")[2].partition("(")[0]
        assert answers, (login, function)
        assert set(answers.values()) == {f"permission denied for function {name}"}, (login, function)
