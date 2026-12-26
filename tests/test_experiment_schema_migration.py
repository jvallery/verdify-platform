"""The migration ledger, its audited baseline and what the migrate image holds."""

import hashlib
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO_ROOT / "db" / "migrations"
LEDGER_SQL = REPO_ROOT / "db" / "ledger" / "schema_migrations.sql"
BACKFILL_SQL = REPO_ROOT / "db" / "ledger" / "backfill_ledger.sql"
DOCKERFILE = REPO_ROOT / "db" / "Dockerfile.migrate"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
MIGRATE_SH = REPO_ROOT / "db" / "migrate.sh"


def test_ledger_ddl_has_runner_audit_columns_and_seven_arg_stamp():
    sql = LEDGER_SQL.read_text()
    assert "duration_ms" in sql
    assert "applied_by" in sql
    assert "DROP FUNCTION IF EXISTS stamp_migration(TEXT, TEXT, INTEGER, TEXT, TEXT);" in sql
    assert "p_duration_ms INTEGER DEFAULT NULL" in sql


def test_the_baseline_stamps_each_file_up_to_206_and_no_later_one():
    """A stamped file is one that the runner skips. So a later migration in the baseline would never run."""
    stamps = re.findall(
        r"stamp_migration\('db/migrations/([^']+)', 'db/migrations', \d+, '([0-9a-f]{64})'", BACKFILL_SQL.read_text()
    )
    assert sorted(stamps) == [
        (path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(MIGRATIONS.glob("*.sql"))
        if int(path.name[:3]) <= 206
    ]


def test_the_baseline_file_is_what_its_generator_writes():
    made = subprocess.run(
        ["bash", REPO_ROOT / "scripts/gen-ledger-backfill.sh", "--stdout"], capture_output=True, text=True, check=True
    )
    assert made.stdout == BACKFILL_SQL.read_text()


def test_migrate_image_carries_migrations_and_runner():
    docker = DOCKERFILE.read_text()
    assert "COPY db/migrations/ /db/migrations/" in docker
    assert "COPY db/ledger/ /db/ledger/" in docker
    assert "COPY db/apply-migrations.sh /usr/local/bin/apply-migrations.sh" in docker
    assert "check_migration_rollback_safety.py" in docker

    ignore_lines = DOCKERIGNORE.read_text().splitlines()
    ordered_reincludes = [
        "!db",
        "db/*",
        "!db/schema.sql",
        "!db/migrate.sh",
        "!db/apply-migrations.sh",
        "!db/migrations",
        "db/migrations/*",
        "!db/migrations/*.sql",
        "!db/ledger",
        "db/ledger/*",
        "!db/ledger/*.sql",
    ]
    indexes = [ignore_lines.index(line) for line in ordered_reincludes]
    assert indexes == sorted(indexes), "Kaniko re-include rules must stay ordered"
    assert not [line for line in ignore_lines if "migrations/tests" in line]


def test_migrate_sh_ledger_branch_is_opt_in():
    sh = MIGRATE_SH.read_text()
    assert "VERDIFY_MIGRATE_LEDGER:-0" in sh, "ledger branch must default OFF"
    assert "apply-migrations.sh" in sh
