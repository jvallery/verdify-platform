"""The schema that production has, for every database test: tests/fixtures/campaign-schema.sql and campaign-roles.sql.

A test calls ``load(dsn)`` (or takes the fixture ``campaign_dsn``) and has all objects, owners, roles and grants of
production in its private database, and no row. The tables are ordinary ones: a test that is about chunks makes its
hypertable with ``create_hypertable`` itself.

The first line of the schema names the newest migration, so a new migration fails every database test until the file
is renewed. ``renew`` does that without production (docs/agents/contracts.md, "The schema of the database tests").
"""

import asyncio
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/campaign-schema.sql"
# Roles belong to the server and not to a database, so they have a file of their own.
ROLES = ROOT / "tests/fixtures/campaign-roles.sql"
OWNER = "verdify"
DUMP = (
    "--schema-only",
    "--no-comments",
    "--no-security-labels",
    "--no-subscriptions",
    "--no-publications",
    "--exclude-schema=_timescaledb_internal",
)
# Direct ACL entries at 349. Migrations 336, 338 and 349 removed HA backfill,
# API and planner access respectively. The owner and dump login also have entries.
READERS = (
    "verdify",
    "verdify_dashboard_runtime",
    "verdify_db_dump_runtime_login",
    "verdify_grafana_runtime",
    "verdify_ingestor_runtime",
    "verdify_lab_publisher_runtime",
    "verdify_mcp_runtime",
)
FUNCTIONS = (
    "_timescaledb_functions.bloom1_hash(anyelement)",
    "_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])",
)
# load() leaves it as the comment of the database that it filled, and empty() works in no other. A dump has no comments.
MARKER = "made by tests/campaign_schema.py: every row may go"

# A site constant in a function's declarations, up to its second decimal, and the decimals after that.
SITE_CONSTANT = re.compile(r"(?im)^(\s*(?:lat|lon)\w*\s[^;\n]*:=[^;\n]*?)(-?\d+\.\d{3,})")


async def load(dsn: str, path: Path = FIXTURE, root: Path = ROOT) -> None:
    """Production's roles and schema in the empty private database of ``dsn``, which names a superuser."""
    import asyncpg

    admin = await asyncpg.connect(dsn)
    try:
        if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", OWNER):
            await admin.execute(ROLES.read_text())
        version = await admin.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'")
        if version and not await admin.fetchval("SELECT to_regclass('public.schema_migrations') IS NOT NULL"):
            # In production the owner owns the extension too, and that decides who may execute its functions.
            await admin.execute("DROP EXTENSION timescaledb")
    finally:
        await admin.close()
    # The dump sets the search_path and more for its session, so it gets sessions of its own.
    owner = await asyncpg.connect(dsn, user=OWNER)
    try:
        if version:
            await owner.execute(f"SET client_min_messages = error; CREATE EXTENSION timescaledb VERSION '{version}'")
        await install(owner, path, root)
        await owner.execute(
            f"DO $$ BEGIN EXECUTE format('COMMENT ON DATABASE %I IS %L', current_database(), '{MARKER}'); END $$"
        )
        # The dump leaves them without data, and then a read fails. In production each has been refreshed. One reads
        # another, so one that comes too early waits for the next turn.
        await owner.execute("RESET ALL")
        views = "SELECT oid::regclass::text FROM pg_class WHERE relkind = 'm' AND NOT relispopulated"
        waiting = [view for (view,) in await owner.fetch(views)]
        for view in waiting:
            try:
                await owner.execute(f"REFRESH MATERIALIZED VIEW {view}")
            except asyncpg.ObjectNotInPrerequisiteStateError:
                if len(waiting) > 20:
                    raise
                waiting.append(view)
    finally:
        await owner.close()


async def empty(conn) -> None:
    """Take the rows of every table in public, and start the sequences again. ``conn`` is a session of the owner.

    It refuses a database that load() did not make.
    """
    tables = await conn.fetchval(
        "SELECT string_agg(format('public.%I', relname), ', ') FROM pg_class "
        "WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace"
    )
    # The append-only tables have triggers that refuse a TRUNCATE. One request: without the mark nothing after the check
    # runs, and an error undoes the setting as well.
    await conn.execute(
        f"""DO $$ BEGIN
            IF shobj_description((SELECT oid FROM pg_database WHERE datname = current_database()), 'pg_database')
                IS DISTINCT FROM '{MARKER}' THEN
                RAISE EXCEPTION 'refused: this database was not made by tests/campaign_schema.py';
            END IF;
        END $$; """
        f"SET session_replication_role = replica; TRUNCATE {tables} RESTART IDENTITY CASCADE; "
        "RESET session_replication_role"
    )


async def install(conn, path: Path = FIXTURE, root: Path = ROOT) -> None:
    """Restore only in an empty campaign database and check the direct grants on the bloom helpers."""
    sql = schema_script(path, root)
    if await conn.fetchval("SELECT to_regclass('public.schema_migrations') IS NOT NULL"):
        raise ValueError("campaign database already initialized")
    await conn.execute(sql)
    await check_grants(conn)


async def check_grants(conn) -> None:
    # PUBLIC or inherited EXECUTE must not hide a missing direct grant.
    rows = await conn.fetch(
        """SELECT r.rolname, f.signature
           FROM unnest($1::text[]) AS f(signature)
           JOIN pg_catalog.pg_proc p ON p.oid = f.signature::regprocedure
           CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
           JOIN pg_catalog.pg_roles r ON r.oid = a.grantee
           WHERE a.privilege_type = 'EXECUTE'""",
        list(FUNCTIONS),
    )
    required = {(role, fn) for role in READERS for fn in FUNCTIONS}
    missing = required.difference(map(tuple, rows))
    if missing:
        raise ValueError(f"missing direct EXECUTE grants: {sorted(missing)}")


def migration_stamp(root: Path) -> str:
    # 340a-… comes after 340-…, as in the ledger (scripts/c0-migration-delivery.py).
    names = re.compile(r"[0-9]{3}[a-zA-Z]?-[a-zA-Z0-9._-]+\.sql")
    last = max(p for p in (root / "db/migrations").iterdir() if names.fullmatch(p.name))
    return f"{last.relative_to(root)} {hashlib.sha256(last.read_bytes()).hexdigest()}"


def prepare(dump: str, ledger: str, root: Path = ROOT) -> str:
    if ledger.strip() != migration_stamp(root):
        raise ValueError("source database does not match the newest migration")
    # asyncpg accepts SQL, not psql's random session guard. Reject other commands.
    sql = re.sub(r"(?m)^\\(?:un)?restrict [A-Za-z0-9]+$\n?|^-- Dumped (?:from|by) .*\n", "", dump)
    # The file has coarser site constants than the database.
    sql = SITE_CONSTANT.sub(lambda match: f"{match[1]}{float(match[2]):.2f}", sql)
    validate(sql)
    return f"-- Campaign schema: {ledger.strip()}\n{sql.rstrip()}\n"


def prepare_roles(dump: str) -> str:
    """The roles of production, from pg_dumpall --roles-only: no password, no comment, no role of the test server."""
    if "PASSWORD" in dump:
        raise ValueError("a password is in the roles")
    lines = [
        re.sub(r" GRANTED BY \w+;$", ";", line)
        for line in dump.splitlines()
        if re.match(r"(CREATE ROLE|ALTER ROLE|GRANT) \S", line) and not re.match(r"\w+ ROLE postgres\b", line)
    ]
    return (
        "-- The roles of production, without passwords. Made by tests/campaign_schema.py.\n" + "\n".join(lines) + "\n"
    )


def validate(sql: str) -> None:
    if "-- PostgreSQL database dump complete" not in sql or "CREATE TABLE public.schema_migrations (" not in sql:
        raise ValueError("incomplete schema dump")
    if re.search(
        r"(?im)^(?:\\|COPY |INSERT INTO |-- Data for Name:|SELECT pg_catalog.setval\("
        r"|CREATE (?:ROLE|USER|SUBSCRIPTION|SERVER) |ALTER (?:ROLE|USER) )",
        sql,
    ):
        raise ValueError("expected schema-only SQL without connection or role definitions")
    if SITE_CONSTANT.search(sql):
        raise ValueError("a site constant has more than two decimals")
    # This repository is public. A person still reads the dump: these patterns are only the obvious ones.
    if re.search(
        r"(?i)\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2}\b|https?://|[\w.+-]+@[\w-]+\.[a-z]{2,}"
        r"|\.svc\b|\.(?:local|lan|home|internal)\b|\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b|\b(?:[0-9a-f]{1,4}:){3,7}:?[0-9a-f]{1,4}\b",
        sql,
    ):
        raise ValueError("a private address, URL, mail address or cluster hostname is in the dump")


def schema_script(path: Path = FIXTURE, root: Path = ROOT) -> str:
    stamp, _, sql = path.read_text().partition("\n")
    if stamp != f"-- Campaign schema: {migration_stamp(root)}":
        raise ValueError("a migration left the campaign schema behind: renew it (docs/agents/contracts.md)")
    # Apply the same checks to the checked-in file, not just to fresh dumps.
    validate(sql)
    return sql


def pending(path: Path = FIXTURE, root: Path = ROOT) -> list[Path]:
    """The migrations that the file does not have yet, in the order of the ledger."""
    line = path.read_text().partition("\n")[0]
    last, digest = line.removeprefix("-- Campaign schema: ").split(" ")
    if hashlib.sha256((root / last).read_bytes()).hexdigest() != digest:
        raise ValueError(f"{last} changed after the campaign schema was made; an applied migration never changes")
    folder = root / "db/migrations"
    names = sorted(p.name for p in folder.glob("[0-9][0-9][0-9]*.sql"))
    return [folder / name for name in names if name > Path(last).name]


def body(sql: str) -> str:
    """What a migration does. The blocks around it compare digests of production, which a copy without rows lacks."""
    sql = sql.rpartition("END $predecessor$;")[2]
    return sql.partition("DO $successor$")[0]


async def renew(dsn: str, binaries: Path, path: Path = FIXTURE, root: Path = ROOT) -> tuple[str, str]:
    """The schema and the roles after the newest migration, made on an empty private server: load, run the new, dump."""
    import asyncpg

    new = pending(path, root)
    with tempfile.TemporaryDirectory() as directory:
        start = Path(directory, "schema.sql")
        start.write_text(f"-- Campaign schema: {migration_stamp(root)}\n{path.read_text().partition(chr(10))[2]}")
        await load(dsn, start, root)
    for migration in new:
        owner = await asyncpg.connect(dsn, user=OWNER)
        try:
            await owner.execute(body(migration.read_text()))
        finally:
            await owner.close()

    def program(name, *args):
        command = [binaries / name, *args, "--dbname", dsn]
        return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True).stdout

    dump = program("pg_dump", *DUMP)
    return prepare(dump, migration_stamp(root), root), prepare_roles(
        program("pg_dumpall", "--roles-only", "--no-role-passwords")
    )


if __name__ == "__main__":
    if sys.argv[1:2] != ["renew"] or len(sys.argv) != 3:
        sys.exit(
            "usage: SCORECARD_TEST_PG_BIN=<PostgreSQL 16 programs> campaign_schema.py renew <DSN of a private server>"
        )
    schema, roles = asyncio.run(renew(sys.argv[2], Path(os.environ["SCORECARD_TEST_PG_BIN"])))
    FIXTURE.write_text(schema)
    (ROOT / "db/schema.sql").write_text(schema)
    ROLES.write_text(roles)
