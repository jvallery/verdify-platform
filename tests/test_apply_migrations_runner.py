"""db/apply-migrations.sh (ledgered migration runner, #583) behavior tests.

No live database: a stub `psql` on PATH answers the runner's control queries
and logs every invocation, so we can verify plan mode, the baseline guard,
sha computation, duplicate-number tolerance, and the edited-in-place fatal.
One test runs the runner on a private PostgreSQL. The campaign step sets
SCORECARD_TEST_PG_BIN for it; without that variable it skips.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from test_scorecard_semantics import isolated_pg as isolated_pg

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
if [ "$apply" = "-" ]; then
  # A read-only session on stdin: the first-command guard's preconditions.
  if grep -q first_command_preconditions; then
    echo "PRECONDITIONS" >> "$LOG"
    printf '%s\n' "${STUB_PRECONDITIONS:-}"
  fi
  exit 0
fi
if [ -n "$apply" ]; then
  echo "APPLY $apply" >> "$LOG"
  echo "APPLY-ARGS $*" >> "$LOG"
  case "$apply" in *.psql) [ -z "$STUB_FAILURE" ] || exit "$STUB_FAILURE" ;; esac
  echo "APPLY-OPTIONS ${PGOPTIONS:-}" >> "$LOG"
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
        timeout=60,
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


def test_on_a_real_server_each_run_applies_the_ledger_sql_again_and_a_file_is_stamped_once(runner_env, isolated_pg):
    """The stub accepts any SQL: only a server finds a fault in db/ledger/schema_migrations.sql."""
    database = {
        "PATH": f"{os.environ['SCORECARD_TEST_PG_BIN']}:{os.environ['PATH']}",
        "DB_HOST": isolated_pg("SHOW unix_socket_directories"),
        "DB_PORT": "55472",
        "DB_NAME": "postgres",
        "DB_USER": "scorecard_fixture",
    }
    first = _run(runner_env, **database)
    assert first.returncode == 0, first.stderr
    assert "done: applied 3 migration(s)" in first.stdout
    rows = "SELECT filename, seq, sha256, stamp_method, applied_by FROM schema_migrations ORDER BY filename"
    stamped = isolated_pg(rows)
    assert stamped.splitlines() == [
        f"db/migrations/{path.name}|{int(path.name[:3])}|{_sha(path)}|runner|scorecard_fixture"
        for path in sorted(runner_env["migrations"].iterdir())
    ]

    second = _run(runner_env, **database)
    assert second.returncode == 0, second.stderr
    assert "plan: 0 pending, 3 already ledgered" in second.stdout
    assert isolated_pg(rows) == stamped

    # Another stamp of the same file replaces its row, and the runner then refuses the file.
    isolated_pg(f"SELECT stamp_migration('db/migrations/095a-suffixed.sql', p_sha256 => '{'0' * 64}')")
    assert isolated_pg("SELECT count(*) FROM schema_migrations") == "3"
    edited = _run(runner_env, **database)
    assert edited.returncode != 0
    assert "095a-suffixed.sql: ledger sha 0000" in edited.stderr


def test_on_a_real_server_the_baseline_fills_an_empty_ledger_and_a_second_run_changes_nothing(runner_env, isolated_pg):
    bin_dir, socket = os.environ["SCORECARD_TEST_PG_BIN"], isolated_pg("SHOW unix_socket_directories")
    migrations = runner_env["tmp"] / "numbered"
    migrations.mkdir()
    newest = "206-water-est-completed-day-guard.sql"  # the last file of the baseline
    (migrations / newest).write_bytes((REPO_ROOT / "db/migrations" / newest).read_bytes())
    (migrations / "207-later.sql").write_text("CREATE TABLE fixture_later (id int);\n")
    isolated_pg("CREATE TABLE public.climate (ts timestamptz)")  # a database in use, and it has no ledger yet
    run = _run(
        runner_env,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        DB_HOST=socket,
        DB_PORT="55472",
        DB_NAME="postgres",
        DB_USER="scorecard_fixture",
        VERDIFY_MIGRATIONS_DIR=migrations,
        VERDIFY_MIGRATE_ALLOW_BASELINE="1",
    )
    assert run.returncode == 0, run.stderr
    assert "plan: 1 pending, 1 already ledgered" in run.stdout
    counts = "SELECT stamp_method, count(*) FROM schema_migrations GROUP BY 1 ORDER BY 1"
    assert isolated_pg(counts).splitlines() == ["baseline|214", "runner|1"]

    rows = "SELECT md5(string_agg(m::text, ',' ORDER BY filename)) FROM schema_migrations m"
    before = isolated_pg(rows)
    backfill = [f"{bin_dir}/psql", "-X", "-q", "-h", socket, "-p", "55472", "-U", "scorecard_fixture", "-d", "postgres"]
    backfill += ["-f", str(REPO_ROOT / "db/ledger/backfill_ledger.sql")]
    # Without ON_ERROR_STOP psql goes on after the error, up to the COMMIT at the end.
    for options in ([], ["-v", "ON_ERROR_STOP=1"]):
        again = subprocess.run([*backfill, *options], capture_output=True, text=True, timeout=60)
        assert "already has rows" in again.stderr and bool(again.returncode) == bool(options)
        assert isolated_pg(rows) == before


# --- first-command files (#1830): the statement opens its session, and only when every guard passes ---

FIRST_COMMAND_FILE = "323-timescale-update.sql"
UPDATE = "ALTER EXTENSION timescaledb UPDATE TO '2.29.2'"
FIRST_COMMAND_SQL = (
    f"-- verdify-migrate: first-command {UPDATE};\n"
    "SET LOCAL search_path = pg_catalog, public, pg_temp;\n"
    "CREATE OR REPLACE FUNCTION fixture_fn() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;\n"
)
GOOD_PRECONDITIONS = {
    "first_command_preconditions": True,
    "extversion": "2.25.2",
    "lock_timeout": "30s",
    "statement_timeout": "15min",
    "replicas": 0,
    "replicas_not_streaming": 0,
    "max_replica_lag_seconds": 0,
    "longest_other_transaction_seconds": 1.5,
    "lock_waits": 0,
    "other_client_sessions": 12,
}


def _only(runner_env, name, sql):
    for path in runner_env["migrations"].iterdir():
        path.unlink()
    (runner_env["migrations"] / name).write_text(sql)


def _backup(directory: Path, stem: str | None = None) -> tuple[str, str]:
    """A pair in the backup job's layout: dump, roles and the checksum manifest."""
    import datetime as dt

    directory.mkdir(exist_ok=True)
    stem = stem or "verdify-" + dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    dump, roles = b"PGDMP fixture dump", b"-- roles fixture\n"
    (directory / f"{stem}.dump").write_bytes(dump)
    (directory / f"{stem}.roles.sql").write_bytes(roles)
    dump_sha, roles_sha = hashlib.sha256(dump).hexdigest(), hashlib.sha256(roles).hexdigest()
    (directory / f"{stem}.sha256").write_text(
        "# verdify-backup-pair-v1 database=verdify owner=verdify\n"
        f"{dump_sha}  {stem}.dump\n{roles_sha}  {stem}.roles.sql\n"
    )
    return stem, dump_sha


def _armed(runner_env, **overrides):
    stem, sha = _backup(runner_env["tmp"] / "backups")
    env = {
        "VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE": "2.29.2",
        "VERDIFY_MIGRATE_EXTENSION_FROM": "2.25.2",
        "VERDIFY_MIGRATE_BACKUP_DIR": runner_env["tmp"] / "backups",
        "VERDIFY_MIGRATE_VERIFIED_BACKUP": stem,
        "VERDIFY_MIGRATE_VERIFIED_BACKUP_SHA256": sha,
        "STUB_PRECONDITIONS": json.dumps(GOOD_PRECONDITIONS),
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v is not None}


def _apply(runner_env, **extra):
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
        **extra,
    )
    return res, copies


def _nothing_applied(runner_env):
    return ".psql" not in runner_env["log"].read_text()


def test_armed_first_command_file_opens_its_session_checks_its_bounds_and_commits_once(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    state = {**GOOD_PRECONDITIONS, "lock_timeout": "8s", "statement_timeout": "2min"}
    limits = {"VERDIFY_MIGRATE_LOCK_TIMEOUT": "8s", "VERDIFY_MIGRATE_STATEMENT_TIMEOUT": "2min"}
    res, copies = _apply(runner_env, **_armed(runner_env, STUB_PRECONDITIONS=json.dumps(state), **limits))
    assert res.returncode == 0, res.stderr
    assert "first-command: ALTER EXTENSION timescaledb UPDATE TO '2.29.2'" in res.stdout
    assert "armed 2.29.2 from 2.25.2; preconditions passed; backup verdify-" in res.stdout
    assert f"applied + stamped: {FIRST_COMMAND_FILE}" in res.stdout
    log = runner_env["log"].read_text()
    assert log.index("PRECONDITIONS") < log.index(".psql")
    script = (copies / f"apply-{FIRST_COMMAND_FILE}.psql").read_text()
    lines = script.splitlines()
    # psql sends the update and BEGIN as one request, before any other statement.
    assert lines[0] == "\\set ON_ERROR_STOP on"
    assert lines[1] == f"{UPDATE} \\; BEGIN;"
    # Right after it: the version reached and the session's timeouts, before the lock or the file.
    bounds = script.index("DO $first_command_bounds$")
    assert bounds < script.index("pg_advisory_xact_lock") < script.index("\\i ")
    assert "IS DISTINCT FROM '2.29.2'" in script
    assert "current_setting('lock_timeout')::interval IS DISTINCT FROM '8s'::interval" in script
    assert "current_setting('statement_timeout')::interval IS DISTINCT FROM '2min'::interval" in script
    assert lines[-1] == "COMMIT;"
    assert sum("BEGIN;" in line for line in lines) == 1 and lines.count("COMMIT;") == 1
    # Nothing else may be asked first, and the limits come with the connection.
    (args,) = [line for line in log.splitlines() if line.startswith("APPLY-ARGS ") and line.endswith(".psql")]
    assert " -X " in args and " -c " not in args
    options = {line for line in log.splitlines() if line.startswith("APPLY-OPTIONS ")}
    assert options and all("-c statement_timeout=2min -c lock_timeout=8s " in line for line in options)
    # No --single-transaction: it would send BEGIN before the update.
    assert "APPLY-FLAG single-transaction" not in log


def test_unarmed_first_command_file_is_refused_and_nothing_is_applied(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    res, _ = _apply(runner_env, **_armed(runner_env, VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE=None))
    assert res.returncode != 0
    assert "not armed" in res.stderr
    assert _nothing_applied(runner_env)


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE": "2.28.0"}, "armed for 2.28.0"),
        ({"VERDIFY_MIGRATE_EXTENSION_FROM": None}, "expected before the update must be named"),
        ({"VERDIFY_MIGRATE_VERIFIED_BACKUP": None}, "verified backup pair must be named"),
        ({"VERDIFY_MIGRATE_BACKUP_DIR": None}, "verified backup pair must be named"),
        ({"VERDIFY_MIGRATE_VERIFIED_BACKUP_SHA256": "0" * 64}, "is not the dump that was named"),
        ({"VERDIFY_MIGRATE_VERIFIED_BACKUP": "verdify-20200101T000000Z"}, "old"),
    ],
)
def test_first_command_arming_and_backup_refusals(runner_env, overrides, match):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    env = _armed(runner_env)
    if (overrides.get("VERDIFY_MIGRATE_VERIFIED_BACKUP") or "").startswith("verdify-2020"):
        _backup(runner_env["tmp"] / "backups", overrides["VERDIFY_MIGRATE_VERIFIED_BACKUP"])
    env.update(overrides)
    res, _ = _apply(runner_env, **{k: v for k, v in env.items() if v is not None})
    assert res.returncode != 0
    assert match in res.stderr
    assert _nothing_applied(runner_env)


def test_a_tampered_backup_artifact_is_refused(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    env = _armed(runner_env)
    (runner_env["tmp"] / "backups" / f"{env['VERDIFY_MIGRATE_VERIFIED_BACKUP']}.roles.sql").write_text("changed\n")
    res, _ = _apply(runner_env, **env)
    assert res.returncode != 0
    assert "roles.sql does not match its manifest" in res.stderr
    assert _nothing_applied(runner_env)


@pytest.mark.parametrize(
    "field,value,match",
    [
        ("extversion", "2.29.2", "timescaledb is 2.29.2, expected exactly 2.25.2"),
        ("lock_timeout", "0", "lock_timeout is '0'"),
        ("statement_timeout", "1h", "statement_timeout is '1h'"),
        ("replicas", 1, "1 streaming replicas, expected 0"),
        ("longest_other_transaction_seconds", 25.0, "another transaction is 25.0s old"),
        ("lock_waits", 2, "2 lock waits"),
        ("other_client_sessions", 41, "41 other client sessions (limit 40)"),
    ],
)
def test_each_precondition_refuses_before_anything_is_applied(runner_env, field, value, match):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    state = {**GOOD_PRECONDITIONS, field: value}
    res, _ = _apply(runner_env, **_armed(runner_env, STUB_PRECONDITIONS=json.dumps(state)))
    assert res.returncode != 0
    assert match in res.stderr
    assert _nothing_applied(runner_env)


def test_a_missing_precondition_readback_is_refused(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    res, _ = _apply(runner_env, **_armed(runner_env, STUB_PRECONDITIONS=""))
    assert res.returncode != 0
    assert "no precondition readback" in res.stderr
    assert _nothing_applied(runner_env)


def test_ordinary_file_keeps_single_transaction_wrapper_and_needs_no_arming(runner_env):
    _only(runner_env, "323-ordinary.sql", "CREATE TABLE IF NOT EXISTS fixture_d (id int);\n")
    res, copies = _apply(runner_env)
    assert res.returncode == 0, res.stderr
    lines = (copies / "apply-323-ordinary.sql.psql").read_text().splitlines()
    assert lines[1] == lines[2] == ""
    assert lines[3].startswith("SELECT pg_advisory_xact_lock(")
    assert "COMMIT;" not in lines
    log = runner_env["log"].read_text()
    assert "APPLY-FLAG single-transaction" in log and "PRECONDITIONS" not in log


@pytest.mark.parametrize(
    "sql",
    [
        # Not on line 1.
        f"-- header\n-- verdify-migrate: first-command {UPDATE};\n",
        # Another statement shape.
        "-- verdify-migrate: first-command DROP EXTENSION timescaledb;\n",
        f"-- verdify-migrate: first-command {UPDATE}; SELECT 1;\n",
        "-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO 'latest';\n",
        # Declared twice.
        f"-- verdify-migrate: first-command {UPDATE};\n-- verdify-migrate: first-command {UPDATE};\n",
    ],
)
def test_malformed_first_command_declaration_is_fatal_before_any_apply(runner_env, sql):
    _only(runner_env, FIRST_COMMAND_FILE, sql + "SELECT 1;\n")
    res, _ = _apply(runner_env, **_armed(runner_env))
    assert res.returncode != 0
    assert "malformed first-command declaration" in res.stderr
    assert _nothing_applied(runner_env)


def test_self_committing_first_command_file_is_refused(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL + "COMMIT;\n")
    res, _ = _apply(runner_env, **_armed(runner_env))
    assert res.returncode != 0
    assert "first-command migration must be wrap-safe" in res.stderr
    assert _nothing_applied(runner_env)


def test_a_session_of_a_paused_login_refuses_before_anything_is_applied(runner_env):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    state = {**GOOD_PRECONDITIONS, "sessions_by_login": {"verdify_api_runtime_login": 2}}
    env = _armed(
        runner_env,
        STUB_PRECONDITIONS=json.dumps(state),
        VERDIFY_MIGRATE_PAUSED_LOGINS="verdify_api_runtime_login,verdify_mcp_runtime_login",
    )
    res, _ = _apply(runner_env, **env)
    assert res.returncode != 0
    assert "2 sessions of verdify_api_runtime_login, which must be paused" in res.stderr
    assert _nothing_applied(runner_env)
    state["sessions_by_login"] = {"verdify_ingestor_runtime_login": 9}
    res, _ = _apply(runner_env, **{**env, "STUB_PRECONDITIONS": json.dumps(state)})
    assert res.returncode == 0, res.stderr


class _Deployments:
    """A stand-in API server for the hook's Deployment reads (http on 127.0.0.1 only)."""

    def __init__(self, replicas, terminating=None):
        import http.server
        import threading

        outer = self
        self.replicas, self.terminating, self.paths = replicas, terminating or {}, []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.paths.append((self.path, self.headers.get("Authorization")))
                name = self.path.rsplit("/", 1)[-1]
                n = outer.replicas.get(name, 0)
                status = {"replicas": n, "readyReplicas": n, "terminatingReplicas": 0}
                if name in outer.terminating:
                    status = {"replicas": 0, "readyReplicas": 0, "terminatingReplicas": outer.terminating[name]}
                body = json.dumps({"spec": {"replicas": n}, "status": status}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def env(self, account):
        return {
            "VERDIFY_MIGRATE_KUBE_API": f"http://127.0.0.1:{self.server.server_address[1]}",
            "VERDIFY_MIGRATE_KUBE_ACCOUNT_DIR": account,
            "VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS": "verdify-api,verdify-mcp,verdify-operator-api",
        }


@pytest.mark.parametrize("up", [{}, {"verdify-api": 2}, {"verdify-mcp": 1}, {"verdify-operator-api": 1}])
def test_the_runner_refuses_unless_the_three_client_deployments_are_at_zero(runner_env, up):
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    account = runner_env["tmp"] / "account"
    account.mkdir()
    (account / "namespace").write_text("verdify-prod\n")
    (account / "token").write_text("fixture-token\n")
    api = _Deployments(up)
    try:
        res, _ = _apply(runner_env, **_armed(runner_env, **api.env(account)))
    finally:
        api.server.shutdown()
    paths = [path for path, _ in api.paths]
    assert paths[:3] == [
        f"/apis/apps/v1/namespaces/verdify-prod/deployments/{name}"
        for name in ("verdify-api", "verdify-mcp", "verdify-operator-api")
    ]
    assert all(auth == "Bearer fixture-token" for _, auth in api.paths)
    if up:
        assert res.returncode != 0
        assert f"Deployment {next(iter(up))} is not paused" in res.stderr
        assert _nothing_applied(runner_env)
        assert "PRECONDITIONS" in runner_env["log"].read_text()  # read-only, before the guard decides
    else:
        assert res.returncode == 0, res.stderr
        assert "verdify-api, verdify-mcp, verdify-operator-api at 0" in res.stdout


def test_the_runner_refuses_while_a_client_pod_is_still_terminating(runner_env):
    """Scaled to 0 with a pod in its grace period: spec, pods and ready read 0, terminating reads 1."""
    _only(runner_env, FIRST_COMMAND_FILE, FIRST_COMMAND_SQL)
    account = runner_env["tmp"] / "account"
    account.mkdir()
    (account / "namespace").write_text("verdify-prod\n")
    (account / "token").write_text("fixture-token\n")
    api = _Deployments({}, terminating={"verdify-operator-api": 1})
    try:
        res, _ = _apply(runner_env, **_armed(runner_env, **api.env(account)))
    finally:
        api.server.shutdown()
    assert res.returncode != 0
    assert "Deployment verdify-operator-api is not paused (spec 0, pods 0, ready 0, terminating 1)" in res.stderr
    assert _nothing_applied(runner_env)


@pytest.mark.parametrize("failure", ["raise RuntimeError()", "raise SystemExit(2)", "pass"])
def test_broken_classifier_never_applies_unwrapped(runner_env, failure):
    classifier = runner_env["tmp"] / "broken.py"
    classifier.write_text(failure)
    result = _run(runner_env, STUB_LEDGER_COUNT=5, VERDIFY_SAFETY_CLASSIFIER=classifier)
    assert result.returncode != 0
    assert "safety classifier failed" in result.stderr
    assert _nothing_applied(runner_env)


def test_explicit_self_commit_runs_unwrapped(runner_env):
    _only(runner_env, "100-self.sql", "BEGIN;\nSELECT 1;\nCOMMIT;\n")
    result, _ = _apply(runner_env)
    assert result.returncode == 0, result.stderr
    assert "SELF-COMMITTING" in result.stdout
    assert "APPLY-FLAG single-transaction" not in runner_env["log"].read_text()


def test_apply_failure_names_file_and_psql_status(runner_env):
    _only(runner_env, "100-broken.sql", "SELECT 1;\n")
    result, _ = _apply(runner_env, STUB_FAILURE=3)
    assert result.returncode != 0
    assert "100-broken.sql FAILED (psql exit 3)" in result.stderr
    assert "-v VERBOSITY=verbose" in runner_env["log"].read_text()
