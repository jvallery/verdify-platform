"""Run the compressed reader check before and after granting a view dependency."""

import asyncio
import json
from pathlib import Path

import asyncpg
from campaign_schema import OWNER


def test_qualifier_exercises_view_only_logins_and_rejects_empty_runs(campaign_dsn):
    sql = (Path(__file__).resolve().parents[1] / "db/qualification/compressed-chunk-readers.sql").read_text()

    async def report(conn):
        await conn.execute(sql)
        return json.loads(await conn.fetchval("SELECT current_setting('verdify_qualify.compressed_readers')"))

    async def check():
        conn = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            async with conn.transaction():
                # Only a read through the nested view calls the restricted function.
                await conn.execute("""
                    CREATE ROLE verdify_probe_login LOGIN;
                    CREATE SCHEMA probe_private;
                    CREATE TABLE probe_private.probe_samples (ts timestamptz NOT NULL, sample int);
                    SELECT public.create_hypertable('probe_private.probe_samples', 'ts');
                    ALTER TABLE probe_private.probe_samples SET (timescaledb.compress = true);
                    INSERT INTO probe_private.probe_samples VALUES (now(), 1);
                    CREATE FUNCTION probe_value(integer) RETURNS integer LANGUAGE plpgsql
                        AS $$ BEGIN RETURN $1; END $$;
                    REVOKE EXECUTE ON FUNCTION probe_value(integer) FROM PUBLIC;
                    CREATE VIEW probe_inner AS SELECT ts, probe_value(sample) AS sample FROM probe_private.probe_samples;
                    CREATE VIEW probe_outer AS SELECT * FROM probe_inner;
                    GRANT USAGE ON SCHEMA public TO verdify_probe_login;
                    GRANT SELECT ON probe_outer TO verdify_probe_login;
                """)
                empty = await report(conn)
                assert empty["reads"] == 0 and not empty["all_passed"]
                await conn.execute(
                    "SELECT public.compress_chunk(chunk) FROM public.show_chunks('probe_private.probe_samples') chunk"
                )
                denied = await report(conn)
                assert not denied["all_passed"]
                assert any(
                    f["login"] == "verdify_probe_login" and f["via"] == "public.probe_outer" for f in denied["failures"]
                )
                await conn.execute("GRANT EXECUTE ON FUNCTION probe_value(integer) TO verdify_probe_login")
                allowed = await report(conn)
                assert allowed["reads"] == denied["reads"] + 1
                assert allowed["all_passed"], allowed["failures"]
                # A direct grant without schema access must still report the denied read.
                await conn.execute("""
                    CREATE ROLE verdify_direct_login LOGIN;
                    GRANT SELECT ON probe_private.probe_samples TO verdify_direct_login;
                """)
                inaccessible = await report(conn)
                assert not inaccessible["all_passed"]
                assert any(f["login"] == "verdify_direct_login" for f in inaccessible["failures"])
        finally:
            await conn.close()

    asyncio.run(check())
