"""The schema that every database test starts from (tests/campaign_schema.py), on a private TimescaleDB.

``campaign_dsn`` fails here, and in every other database test, when a new migration left the file behind. The dump of
the loaded database is the file again, so the file can be renewed from itself and the next migration. Each of its
fourteen direct grants on the two functions of a compressed chunk (325 and 327) is taken away once, and the loader has
to name it. test_dashboard_db_compressed_readers.py reads such a chunk as each login.
"""

import asyncio
import hashlib
import os
import shutil
from pathlib import Path

import asyncpg
import campaign_schema as campaign
import pytest


def test_each_of_the_fourteen_grants_is_missed(campaign_dsn):
    async def run():
        conn = await asyncpg.connect(campaign_dsn, user=campaign.OWNER)
        try:
            await campaign.check_grants(conn)
            for role in campaign.READERS:
                for function in campaign.FUNCTIONS:
                    transaction = conn.transaction()
                    await transaction.start()
                    # PUBLIC and the other function stay, and must not hide the missing one.
                    await conn.execute(f"GRANT EXECUTE ON FUNCTION {function} TO PUBLIC")
                    await conn.execute(f"REVOKE EXECUTE ON FUNCTION {function} FROM {role}")
                    with pytest.raises(ValueError) as error:
                        await campaign.check_grants(conn)
                    assert str(error.value) == f"missing direct EXECUTE grants: {[(role, function)]}"
                    await transaction.rollback()
        finally:
            await conn.close()

    asyncio.run(run())


def test_empty_takes_every_row_and_leaves_the_triggers_on(campaign_dsn):
    async def run():
        conn = await asyncpg.connect(campaign_dsn, user=campaign.OWNER)
        try:
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Test')")
            await campaign.empty(conn)
            assert await conn.fetchval("SELECT count(*) FROM greenhouses") == 0
            with pytest.raises(asyncpg.PostgresError, match="append-only"):
                await conn.execute("TRUNCATE crop_assignment_revisions")
        finally:
            await conn.close()

    asyncio.run(run())


@pytest.mark.parametrize("comment", ["NULL", "'another database'"])
def test_empty_refuses_a_database_that_load_did_not_make(campaign_dsn, comment):
    async def run():
        conn = await asyncpg.connect(campaign_dsn, user=campaign.OWNER)
        name = await conn.fetchval("SELECT quote_ident(current_database())")
        try:
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Test') ON CONFLICT DO NOTHING")
            await conn.execute(f"COMMENT ON DATABASE {name} IS {comment}")
            with pytest.raises(asyncpg.RaiseError, match="refused"):
                await campaign.empty(conn)
            assert await conn.fetchval("SELECT count(*) FROM greenhouses") == 1
            assert await conn.fetchval("SHOW session_replication_role") == "origin"
        finally:
            await conn.execute(f"COMMENT ON DATABASE {name} IS '{campaign.MARKER}'")
            await conn.close()

    asyncio.run(run())


def test_the_loaded_database_is_the_file_and_takes_the_next_migration(campaign_dsn, tmp_path):
    """``renew`` without a new migration returns both files as they are, and with one it adds what that one does."""
    binaries = Path(os.environ["SCORECARD_TEST_PG_BIN"])

    async def renewed(name: str, root: Path) -> tuple[str, str]:
        admin = await asyncpg.connect(campaign_dsn)
        try:
            version = await admin.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'")
            await admin.execute(f"CREATE DATABASE {name}")
        finally:
            await admin.close()
        dsn = f"{campaign_dsn.rpartition('/')[0]}/{name}"
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(f"CREATE EXTENSION timescaledb VERSION '{version}'")
        finally:
            await conn.close()
        return await campaign.renew(dsn, binaries, root=root)

    schema, roles = campaign.FIXTURE.read_text(), campaign.ROLES.read_text()
    assert asyncio.run(renewed("verdify_test_same", campaign.ROOT)) == (schema, roles)

    shutil.copytree(campaign.ROOT / "db/migrations", tmp_path / "db/migrations")
    added = tmp_path / "db/migrations/999-next.sql"
    added.write_text(
        "DO $predecessor$ BEGIN RAISE 'digests of production'; END $predecessor$;\n"
        "ALTER TABLE public.climate ADD COLUMN next_reading float8;\n"
        "DO $successor$ BEGIN RAISE 'digests of production'; END $successor$;\n"
    )
    after, roles_after = asyncio.run(renewed("verdify_test_next", tmp_path))
    stamp = f"-- Campaign schema: db/migrations/999-next.sql {hashlib.sha256(added.read_bytes()).hexdigest()}"
    assert after.partition("\n")[0] == stamp
    lines = set(after.splitlines()) - set(schema.splitlines())
    assert "    next_reading double precision" in lines and len(lines) <= 3, lines
    assert roles_after == roles
