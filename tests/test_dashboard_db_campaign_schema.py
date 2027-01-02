"""The schema that every database test starts from (tests/campaign_schema.py), on a private TimescaleDB.

``campaign_dsn`` fails here, and in every other database test, when a new migration left the file behind. The dump of
the loaded database is the file again, so the file can be renewed from itself and the next migration. Each of its
fourteen direct grants on the two functions of a compressed chunk (325 and 327) is taken away once, and the loader has
to name it. test_dashboard_db_compressed_readers.py reads such a chunk as each login.
"""

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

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


def test_migrate_builds_the_campaign_schema_and_stamps_every_file(campaign_dsn, tmp_path):
    binaries = Path(os.environ["SCORECARD_TEST_PG_BIN"])
    db = campaign.ROOT / "db"
    schema = (db / "schema.sql").read_text()
    assert schema == campaign.FIXTURE.read_text()
    name = "verdify_test_snapshot"
    dsn = f"{campaign_dsn.rpartition('/')[0]}/{name}"
    server = urlsplit(campaign_dsn)
    env = {
        "PATH": f"{binaries}:{os.environ['PATH']}",
        "DB_HOST": server.hostname,
        "DB_PORT": str(server.port or 5432),
        "DB_NAME": name,
        "DB_USER": campaign.OWNER,
        "DB_PASS": "synthetic",
        "VERDIFY_MIGRATIONS_DIR": str(db / "migrations"),
    }

    def migrate(script, **options):
        return subprocess.run(["sh", script], env=env | options, capture_output=True, text=True, timeout=60)

    async def run():
        admin = await asyncpg.connect(campaign_dsn)
        try:
            version = await admin.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'")
            await admin.execute(f"CREATE DATABASE {name} OWNER verdify TEMPLATE template0")
        finally:
            await admin.close()
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        try:
            await conn.execute(f"CREATE EXTENSION timescaledb VERSION '{version}'")
            copy = tmp_path / "db"
            shutil.copytree(db / "migrations", copy / "migrations")
            shutil.copytree(db / "ledger", copy / "ledger")
            (tmp_path / "scripts").mkdir()
            for helper in ("migration-baseline.py", "migration-register.json"):
                shutil.copyfile(db.parent / "scripts" / helper, tmp_path / "scripts" / helper)
            script = copy / "migrate.sh"
            script.write_text(
                (db / "migrate.sh")
                .read_text()
                .replace("/usr/local/bin/apply-migrations.sh", str(db / "apply-migrations.sh"))
            )
            latest = max((copy / "migrations").glob("*.sql"))
            extra = latest.with_name(f"{int(latest.name[:3]) + 1}-next.sql")
            extra.write_text("SELECT 1;")
            register = tmp_path / "scripts/migration-register.json"
            registered = register.read_text()
            entry = {"file": extra.name, "sha256": hashlib.sha256(extra.read_bytes()).hexdigest()}
            register.write_text(json.dumps([*json.loads(registered), entry]))
            (copy / "schema.sql").write_text(schema)
            stale = migrate(script)
            assert stale.returncode and "renew the campaign schema" in stale.stderr
            extra.unlink()
            register.write_text(registered)
            (copy / "schema.sql").write_text(schema + "SELECT 1/0;\n")
            broken = migrate(script)
            assert broken.returncode and "division by zero" in broken.stderr, broken.stderr
            assert await conn.fetchval("SELECT to_regclass('public.climate') IS NULL")

            built = migrate(db / "migrate.sh")
            assert built.returncode == 0, built.stderr
            verified = migrate(db / "migrate.sh")
            assert verified.returncode == 0 and "verify OK" in verified.stdout
            delivery = migrate(script, VERDIFY_MIGRATE_LEDGER="1")
            assert delivery.returncode and "reviewed contract and independent hash pin" in delivery.stderr
            assert "verify-not-rebuild" not in delivery.stdout

            rows = await conn.fetch("SELECT filename, sha256 FROM public.schema_migrations")
            expected = {
                f"db/migrations/{p.name}": hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (db / "migrations").glob("*.sql")
            }
            manifest = json.loads((db / "ledger/baseline-manifest.json").read_text())
            for item in manifest["files"]:
                if item["file"] in manifest["not_carried"] + manifest["image_only"]:
                    expected[f"db/migrations/{item['file']}"] = item["sha256"]
            assert dict(rows) == expected
            dump = subprocess.check_output([binaries / "pg_dump", *campaign.DUMP, "--dbname", dsn], text=True)
            assert campaign.prepare(dump, campaign.migration_stamp(campaign.ROOT)) == schema
        finally:
            await conn.close()

    asyncio.run(run())
