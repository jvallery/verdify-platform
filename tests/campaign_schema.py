"""Prepare and read the reviewed schema of a qualified database, never its rows."""

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/campaign-schema.sql"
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
    sql = re.sub(r"(?m)^\\(?:un)?restrict [A-Za-z0-9]+$", "", dump)
    validate(sql)
    return f"-- Campaign schema: {ledger.strip()}\n{sql}"


def validate(sql: str) -> None:
    if "-- PostgreSQL database dump complete" not in sql or "CREATE TABLE public.schema_migrations (" not in sql:
        raise ValueError("incomplete schema dump")
    if re.search(
        r"(?im)^(?:\\|COPY |INSERT INTO |-- Data for Name:|SELECT pg_catalog.setval\("
        r"|CREATE (?:ROLE|USER|SUBSCRIPTION|SERVER) |ALTER (?:ROLE|USER) )",
        sql,
    ):
        raise ValueError("expected schema-only SQL without connection or role definitions")
    # This repository is public. A person still reads the dump: these four patterns are only the obvious ones.
    if re.search(
        r"(?i)\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2}\b|https?://|[\w.+-]+@[\w-]+\.[a-z]{2,}"
        r"|\.svc\b|\.cluster\.local\b",
        sql,
    ):
        raise ValueError("a private address, URL, mail address or cluster hostname is in the dump")


def schema_script(path: Path = FIXTURE, root: Path = ROOT) -> str:
    stamp, _, sql = path.read_text().partition("\n")
    if stamp != f"-- Campaign schema: {migration_stamp(root)}":
        raise ValueError("renew the campaign schema from the qualified successor (tests/campaign_schema.py)")
    # Apply the same checks to the checked-in file, not just to fresh dumps.
    validate(sql)
    return sql


if __name__ == "__main__":
    dump_path, ledger_path = map(Path, sys.argv[1:])
    sys.stdout.write(prepare(dump_path.read_text(), ledger_path.read_text()))
