"""db/apply-migrations.sh (ledgered migration runner, #583) behavior tests.

No live database: a stub `psql` on PATH answers the runner's control queries
and logs every invocation, so we can verify plan mode, the baseline guard,
sha computation, duplicate-number tolerance, and the edited-in-place fatal.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER = REPO_ROOT / "db" / "apply-migrations.sh"

STUB_PSQL = r"""#!/bin/sh
LOG="${STUB_PSQL_LOG:?}"
sql=""
apply=""
next=""
for a in "$@"; do
  if [ "$next" = "c" ]; then sql="$a"; next=""; continue; fi
  if [ "$next" = "f" ]; then apply="$a"; next=""; continue; fi
  case "$a" in
    -c) next=c ;;
    -f) next=f ;;
  esac
done
if [ -n "$apply" ]; then
  echo "APPLY $apply" >> "$LOG"
  case " $* " in *" --single-transaction "*) echo "APPLY-FLAG single-transaction" >> "$LOG" ;; esac
  if [ -n "${STUB_APPLY_COPY_DIR:-}" ]; then
    cp "$apply" "${STUB_APPLY_COPY_DIR}/$(basename "$apply")"
    # Record the stamp the script would write, so the runner's readback matches.
    stamp=$(sed -n "s/^    '\(db\/migrations\/[^']*\)', 'db\/migrations', [0-9NUL]*, '\([0-9a-f]*\)', 'runner',$/\1 \2/p" "$apply")
    [ -n "$stamp" ] && [ -n "${STUB_LEDGER_SHA_FILE:-}" ] && echo "$stamp" >> "$STUB_LEDGER_SHA_FILE"
  fi
  exit 0
fi
echo "QUERY $sql" >> "$LOG"
case "$sql" in
  *"to_regclass('public.schema_migrations')"*) echo "${STUB_HAVE_LEDGER:-t}" ;;
  *"to_regclass('public.climate')"*) echo "${STUB_POPULATED:-t}" ;;
  *"count(*) FROM schema_migrations"*) echo "${STUB_LEDGER_COUNT:-0}" ;;
  *"COALESCE(sha256"*)
    fn=$(printf '%s' "$sql" | sed -n "s/.*filename = '\([^']*\)'.*/\1/p")
    if [ -n "${STUB_LEDGER_SHA_FILE:-}" ] && [ -f "$STUB_LEDGER_SHA_FILE" ]; then
      awk -v f="$fn" '$1 == f {print $2}' "$STUB_LEDGER_SHA_FILE"
    fi
    ;;
  *"SELECT 1"*) echo 1 ;;
esac
exit 0
"""


@pytest.fixture()
def runner_env(tmp_path):
    """Fixture migrations dir (with historical duplicate numbers) + stub psql."""
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    # Duplicate leading number, distinct filenames — the historical 070 shape.
    (migrations / "070-plan-accuracy-72h.sql").write_text(
        "-- fixture A\nCREATE TABLE IF NOT EXISTS fixture_a (id int);\n"
    )
    (migrations / "070-plan-accuracy-by-day.sql").write_text(
        "-- fixture B\nCREATE TABLE IF NOT EXISTS fixture_b (id int);\n"
    )
    (migrations / "095a-suffixed.sql").write_text("-- fixture C\nCREATE TABLE IF NOT EXISTS fixture_c (id int);\n")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "psql"
    stub.write_text(STUB_PSQL)
    stub.chmod(0o755)

    log = tmp_path / "psql.log"
    env = dict(os.environ)
    env.update(
        {
            "PATH": f"{bindir}:{env['PATH']}",
            "DB_HOST": "stub",
            "DB_NAME": "stub",
            "DB_USER": "stub",
            "DB_PASS": "stub",
            "VERDIFY_MIGRATIONS_DIR": str(migrations),
            "STUB_PSQL_LOG": str(log),
        }
    )
    return {"env": env, "migrations": migrations, "log": log, "tmp": tmp_path}


def _run(runner_env, *args, **extra_env):
    env = dict(runner_env["env"])
    env.update({k: str(v) for k, v in extra_env.items()})
    return subprocess.run(
        ["sh", str(RUNNER), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("shell", ["sh", "bash"])
@pytest.mark.parametrize(
    "filename,expected",
    [
        ("000-zero.sql", "0"),
        ("008-eight.sql", "8"),
        ("070-first.sql", "70"),
        ("095a-suffixed.sql", "95"),
        ("241-scorecard.sql", "241"),
        ("not-numbered.sql", "NULL"),
    ],
)
def test_sequence_parser_is_decimal_under_declared_shell(shell, filename, expected):
    source = RUNNER.read_text()
    function = source[source.index("seq_of() {") : source.index("\nis_wrap_safe() {")]
    result = subprocess.run(
        [shell, "-c", function + '\nseq_of "$1"', "sequence-fixture", filename],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_plan_mode_lists_pending_with_shas_and_applies_nothing(runner_env):
    res = _run(
        runner_env,
        "--plan",
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="5",
    )
    assert res.returncode == 0, res.stderr
    out = res.stdout
    # Duplicate-numbered files are both individually pending (identity =
    # filename + sha, never the leading number).
    for name in (
        "070-plan-accuracy-72h.sql",
        "070-plan-accuracy-by-day.sql",
        "095a-suffixed.sql",
    ):
        sha = _sha(runner_env["migrations"] / name)
        assert f"pending: {name} sha256={sha}" in out, name
    assert "plan: 3 pending" in out
    assert "PLAN complete — nothing applied." in out
    # The stub logged zero -f applications.
    assert "APPLY" not in runner_env["log"].read_text()


def test_plan_orders_duplicates_by_filename(runner_env):
    res = _run(
        runner_env,
        "--plan",
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="5",
    )
    out = res.stdout
    assert out.index("070-plan-accuracy-72h.sql") < out.index("070-plan-accuracy-by-day.sql")
    assert out.index("070-plan-accuracy-by-day.sql") < out.index("095a-suffixed.sql")


def test_ledgered_files_with_matching_sha_are_skipped(runner_env):
    shafile = runner_env["tmp"] / "ledger-shas.txt"
    known = runner_env["migrations"] / "070-plan-accuracy-72h.sql"
    shafile.write_text(f"db/migrations/070-plan-accuracy-72h.sql {_sha(known)}\n")
    res = _run(
        runner_env,
        "--plan",
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="1",
        STUB_LEDGER_SHA_FILE=shafile,
    )
    assert res.returncode == 0, res.stderr
    assert "plan: 2 pending, 1 already ledgered" in res.stdout


def test_edited_in_place_migration_is_fatal(runner_env):
    shafile = runner_env["tmp"] / "ledger-shas.txt"
    shafile.write_text("db/migrations/070-plan-accuracy-72h.sql " + "0" * 64 + "\n")
    res = _run(
        runner_env,
        "--plan",
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="1",
        STUB_LEDGER_SHA_FILE=shafile,
    )
    assert res.returncode != 0
    assert "edited after it was applied" in res.stderr


def test_populated_db_with_empty_ledger_refuses_without_baseline_flag(runner_env):
    res = _run(
        runner_env,
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="0",
    )
    assert res.returncode != 0
    assert "VERDIFY_MIGRATE_ALLOW_BASELINE=1" in res.stderr
    # Nothing from the migrations dir was applied.
    log = runner_env["log"].read_text()
    assert "070-plan-accuracy" not in log


def test_plan_mode_surfaces_baseline_requirement_without_failing(runner_env):
    res = _run(
        runner_env,
        "--plan",
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="0",
    )
    assert res.returncode == 0, res.stderr
    assert "VERDIFY_MIGRATE_ALLOW_BASELINE=1" in res.stdout
    assert "PLAN complete — nothing applied." in res.stdout
    assert "APPLY" not in runner_env["log"].read_text()


def test_fresh_db_plan_treats_everything_pending_without_baseline_gate(runner_env):
    res = _run(
        runner_env,
        "--plan",
        STUB_HAVE_LEDGER="f",
        STUB_POPULATED="f",
        STUB_LEDGER_COUNT="0",
    )
    assert res.returncode == 0, res.stderr
    assert "would bootstrap schema_migrations ledger" in res.stdout
    assert "plan: 3 pending" in res.stdout
    assert "ALLOW_BASELINE" not in res.stdout


FIRST_COMMAND_FILE = "323-timescale-update.sql"
FIRST_COMMAND_SQL = (
    "-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.2';\n"
    "SET LOCAL search_path = pg_catalog, public, pg_temp;\n"
    "CREATE OR REPLACE FUNCTION fixture_fn() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;\n"
)


def _only(runner_env, name, sql):
    for path in runner_env["migrations"].iterdir():
        path.unlink()
    (runner_env["migrations"] / name).write_text(sql)


def _apply(runner_env):
    copies = runner_env["tmp"] / "applied"
    copies.mkdir(exist_ok=True)
    shafile = runner_env["tmp"] / "ledger-shas.txt"
    shafile.touch()
    res = _run(
        runner_env,
        STUB_HAVE_LEDGER="t",
        STUB_POPULATED="t",
        STUB_LEDGER_COUNT="5",
        STUB_LEDGER_SHA_FILE=shafile,
        STUB_APPLY_COPY_DIR=copies,
    )
    return res, copies


def test_first_command_file_opens_its_session_and_commits_once(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    res, copies = _apply(runner_env)
    assert res.returncode == 0, res.stderr
    assert "first-command: ALTER EXTENSION timescaledb UPDATE TO '2.29.2'" in res.stdout
    assert f"applied + stamped: {FIRST_COMMAND_FILE}" in res.stdout
    script = (copies / f"apply-{FIRST_COMMAND_FILE}.psql").read_text().splitlines()
    # psql sends the update and BEGIN as one request, before any other statement.
    assert script[0] == "\\set ON_ERROR_STOP on"
    assert script[1] == "ALTER EXTENSION timescaledb UPDATE TO '2.29.2' \\; BEGIN;"
    assert script[2] == "SELECT pg_advisory_xact_lock(hashtext('verdify-schema-migrations'));"
    assert script.index(f"\\i {runner_env['migrations'] / FIRST_COMMAND_FILE}") > 2
    assert script[-1] == "COMMIT;"
    assert sum("BEGIN;" in line for line in script) == 1
    assert script.count("COMMIT;") == 1
    # No --single-transaction: it would send BEGIN before the update.
    assert "APPLY-FLAG single-transaction" not in runner_env["log"].read_text()


def test_ordinary_file_keeps_single_transaction_wrapper(runner_env):
    _only(runner_env, "323-ordinary.sql", "CREATE TABLE IF NOT EXISTS fixture_d (id int);\n")
    res, copies = _apply(runner_env)
    assert res.returncode == 0, res.stderr
    script = (copies / "apply-323-ordinary.sql.psql").read_text().splitlines()
    assert script[1] == ""
    assert script[2].startswith("SELECT pg_advisory_xact_lock(")
    assert "COMMIT;" not in script
    assert "APPLY-FLAG single-transaction" in runner_env["log"].read_text()


@pytest.mark.parametrize(
    "sql",
    [
        # Not on line 1.
        "-- header\n-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.2';\n",
        # Another statement shape.
        "-- verdify-migrate: first-command DROP EXTENSION timescaledb;\n",
        "-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.2'; SELECT 1;\n",
        "-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO 'latest';\n",
        # Declared twice.
        "-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.2';\n"
        "-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.2';\n",
    ],
)
def test_malformed_first_command_declaration_is_fatal_before_any_apply(runner_env, sql):
    _only(runner_env, FIRST_COMMAND_FILE, sql + "SELECT 1;\n")
    res, _ = _apply(runner_env)
    assert res.returncode != 0
    assert "malformed first-command declaration" in res.stderr
    assert ".psql" not in runner_env["log"].read_text()


def test_self_committing_first_command_file_is_refused(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL + "COMMIT;\n")
    res, _ = _apply(runner_env)
    assert res.returncode != 0
    assert "first-command migration must be wrap-safe" in res.stderr
