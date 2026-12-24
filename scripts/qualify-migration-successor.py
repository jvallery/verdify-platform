#!/usr/bin/env python3
"""Rolled-back native qualification of a receipt-resealing migration (VD-30 rule).

A migration that changes runtime grants carries the api, ingestor and MCP seal
digests its grants produce, and those hash production role OIDs and grants, so
only the production catalog, or a physical copy of it, can measure them.

Where it runs (#1739). By default (``--target copy``) nothing runs on production
but one read-only session. The tool snapshots the database volume
(VolumeSnapshot, class ``longhorn-v1-snapshot``), restores the snapshot to a new
claim on a class for rebuildable scratch data and starts a disposable PostgreSQL Job on it with the production image:
socket only, WAL archiving off, TimescaleDB background workers off, no Service,
no service-account token, no Secret. Its pod carries the restore drill's
component label, so the drill's deny-all NetworkPolicy isolates it and the
namespace's local-egress policy leaves it out; the tool refuses to start the pod
unless every NetworkPolicy that selects it allows nothing and one of them covers
both directions. Its objects are labelled
``app.kubernetes.io/name=verdify-qualify-copy`` and deleted at the end, pass or
fail. The copy's crash recovery replays the WAL it was snapshotted with, so it is
production at the snapshot point, with the same OIDs (a logical restore gives
new OIDs and cannot measure the seals). Then one read-only session on production
(``application_name`` ``verdify-qualify-readback``, which takes only
AccessShareLock on relations and reports its own) reads the migration ledger and
the seal digests, and the copy's must equal them; otherwise production changed
after the snapshot and the run refuses. The probe, final and after sessions
below then run on the copy. A watchdog ends a session within 10 s of its inner
psql (the one in the copy's pod) exiting, so a stalled exec stream cannot hold a
run. ``--target production`` runs the sessions on production as before; it takes
exclusive locks there and needs the quiet window in
docs/runbooks/laptop-operator.md, so use it only when no copy can be made.

The copy runs the image that production runs. A migration that needs a newer
server first (an extension update whose library only the next database image
holds, #2390) names that image with ``--copy-image NAME@sha256:DIGEST``: a
digest, never a tag, and only for the copy. The copy starts on production's data
directory, as production itself does later, so the image must hold the same
major version of PostgreSQL. The seals of the copy must still equal
production's: a run therefore also shows that the new server changes none of
them. The evidence names the image (``copy_image``) and what each side answered
for its version (``readback.server_version``).

The final session also runs db/qualification/compressed-chunk-readers.sql after
the migration (#1994): every runtime login that may SELECT a hypertable with
compressed chunks reads its newest compressed window with bound parameters, and
every login that reaches a bloom-indexed hypertable, directly or through views,
holds EXECUTE on the bloom sparse-index functions. A failure refuses the run and
names the login and the function.

The sessions, each one transaction that ends in ROLLBACK:

  probe   the file up to its ``DO $successor$`` block, then the live digests:
          the successor literals the file must carry.
  final   the exact file, then its receipts and digests read inside the
          transaction (``inside_transaction_receipts_match``).
  after   read only: the live digests and receipts again (``after_rollback``).

A successor whose merged predecessors are not applied in production yet names
each of them with ``--apply-first``, in filename order. The probe and final
sessions then apply each one before the successor as db/apply-migrations.sh
applies a wrap-safe file (the ledger advisory lock, the start of its timer, the
not-yet-ledgered guard, the file, then ``stamp_migration(..., 'runner', ...)``)
and set the session bounds again after it. Each predecessor's own
``$predecessor$`` and ``$successor$`` blocks must pass, its receipts must equal
its digests, and both sessions must read the same state before the successor
runs (``applied_first_seals``). ``--native-fixture`` runs a check file after the
successor in the final session; it reports one ``QUALIFY native_fixture {json}``
line with ``"all_passed": true``.

A chain is deadlock-safe. A predecessor's view replacement holds an exclusive
lock that a later file's ALTER would otherwise extend while a production reader
waits on the view and holds the table (2026-11-06: 291 and 293). So whenever
``--apply-first`` or ``--prelock`` is given, each writing session first locks,
in name order and before anything else runs, every existing relation any file
of the chain locks exclusively: ALTER, DROP, TRUNCATE, REFRESH, CREATE OR
REPLACE VIEW, trigger, rule, policy and index targets, FOREIGN KEY targets and
the files' own LOCK TABLE targets (in their own mode when that is the only one
the chain takes on the relation, ACCESS EXCLUSIVE otherwise). An index locks its
table; relations the chain creates are not locked. LOCK on a view also locks
its base relations (PostgreSQL locks views recursively). ``--prelock RELATION``
adds a relation the SQL hides (dynamic DDL, a DO block or an extension call) in
ACCESS EXCLUSIVE mode. The up-front locks wait at most 5 s each
(``lock_timeout``), so the qualifier waits on production rather than racing it;
a session that ends on a lock timeout or a detected deadlock is run again, at
most three attempts with backoff. Without either option the sessions are
byte-identical to earlier runs.

A first-command migration (its first line ``-- verdify-migrate: first-command
<statement>;``, the shape db/apply-migrations.sh accepts: today only ``ALTER
EXTENSION timescaledb UPDATE TO 'X.Y.Z'``) runs as the runner runs it: the
statement and BEGIN reach the server as the session's first request (psql
``\\;``), so the probe and final sessions open with the statement inside their
transaction and still end in ROLLBACK. The live state before it is read in its
own read-only session first (``before``), because nothing may precede the
statement in its session. Such a file takes no ``--apply-first``.

The statement is irreversible once committed, so it is guarded
(scripts/first-command-guard.py). Unarmed, a run is a dry run: it reads the
preconditions in a read-only session, prints the sessions it would send and what
would refuse them, and sends no statement. ``--arm-extension-update X.Y.Z``
(the file's own target) with ``--expect-extension-version`` arms it, and then,
before any session writes: the preconditions must pass (the extension at exactly
the expected version; the connection's lock and statement timeouts equal to
``--first-command-lock-timeout`` and ``--first-command-statement-timeout``,
which must arrive as libpq startup ``options`` in ``--psql`` because any SET or
SHOW would load the old library and the server would then refuse the statement;
replicas, the oldest other transaction, lock waits and other client sessions
within bounds; read again immediately before each armed session), and the pair
named by ``--verified-backup`` and ``--verified-backup-sha256`` must verify in
the cluster (a short Job reads it on the backup volume) and be fresh. Inside
each armed session the version reached and both timeouts are checked right
after the statement, and after each armed session a read-only session must find
the extension back at the expected version. This tool checks only the pair's
checksums and age: before an armed run the restore drill must also have restored
that pair, and its offsite copy must exist.

On the copy the tool sets these timeouts in the copy's connection string itself
(``--first-command-lock-timeout``, ``--first-command-statement-timeout``). On
production, scripts/verdify-db.sh runs psql in the database pod and passes no
environment, so the timeouts go in the connection string of ``--psql``. An armed
run on production, under the "Exclusive-lock windows" procedure in
docs/runbooks/laptop-operator.md::

    python3 scripts/qualify-migration-successor.py db/migrations/NNN-....sql \\
        --target production \\
        --psql "bash scripts/verdify-db.sh prod -d \\"dbname=verdify options='-c lock_timeout=8s -c statement_timeout=120s'\\"" \\
        --kubectl "kubectl --context <cluster>" \\
        --arm-extension-update X.Y.Z --expect-extension-version X.Y.Z \\
        --verified-backup verdify-YYYYMMDDTHHMMSSZ --verified-backup-sha256 SHA256 --probe-only

Nothing commits. The successor, each predecessor and the native fixture are
refused before any session starts if they commit on their own or hold top-level
transaction control or a psql meta-command. Each session sets a 120 s statement
timeout and a 10 s lock timeout before any file runs and again after each
predecessor, ON_ERROR_STOP ends psql on the first error, and the server rolls
the open transaction back on disconnect. ``--probe-only`` stops after the probe.
Otherwise the fixture is written only when the file's literals equal the probe,
the final run's receipts match, the native fixture passed and every value read
after the rollback equals its value before it. A rewritten fixture keeps its
projection but drops ``applied_first`` and native-fixture evidence that this
run did not produce.

    python3 scripts/qualify-migration-successor.py \\
        db/migrations/280-desired-state-activity-log.sql \\
        --fixture tests/fixtures/280-desired-state-native-qualification.json

    python3 scripts/qualify-migration-successor.py \\
        db/migrations/293-x.sql \\
        --apply-first db/migrations/290-band-compliance.sql \\
        --apply-first db/migrations/291-energy-daily-load-magnitude.sql \\
        --prelock public.some_relation_the_sql_hides \\
        --fixture tests/fixtures/293-x-native-qualification.json

    python3 scripts/qualify-migration-successor.py \\
        db/migrations/281-irrigation-minutes-by-zone.sql \\
        --apply-first db/migrations/280-desired-state-activity-log.sql \\
        --native-fixture db/qualification/281-irrigation-minutes-fixture.sql \\
        --fixture tests/fixtures/281-irrigation-minutes-native-qualification.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "db/migrations"
DEFAULT_PSQL = "bash scripts/verdify-db.sh prod"
# The compressed-chunk reader check (#1994), appended to the final session.
READER_CHECK = ROOT / "db/qualification/compressed-chunk-readers.sql"
# A session ends within this many seconds of its inner psql exiting (#1739): the copy's psql runs under a wrapper that
# reports its exit on stderr, and a kubectl exec stream that stays open after it is ended.
INNER_EXIT = "verdify-qualify-inner-exit"
WATCHDOG_GRACE_SECONDS = 5.0
SESSION_TIMEOUT_SECONDS = 900  # a session may hold two migrations that rewrite tables (342 after 341)
PSQL_FLAGS = ["-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-f", "-"]
BOUNDS = "SET LOCAL statement_timeout = '120s';\nSET LOCAL lock_timeout = '10s';\n"
STATE = """SELECT 'QUALIFY {label} ' || pg_catalog.json_build_object(
    'api', encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'), 'hex'),
    'ingestor', encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'), 'hex'),
    'mcp', encode(public.fn_mcp_runtime_boundary_digest(), 'hex'),
    'api_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                     WHERE login_name = 'verdify_api_runtime_login'),
    'ingestor_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                          WHERE login_name = 'verdify_ingestor_runtime_login'),
    'mcp_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.mcp_runtime_boundary_receipt WHERE singleton),
    'max_seq', (SELECT max(seq) FROM public.schema_migrations WHERE source = 'db/migrations'))::text;
"""
SUCCESSOR_LITERALS = {
    "api": r"fn_runtime_ordinary_boundary_digest\('verdify_api_runtime_login'\),'hex'\) IS DISTINCT FROM '([0-9a-f]{64})'",
    "ingestor": (
        r"fn_runtime_ordinary_boundary_digest\('verdify_ingestor_runtime_login'\),'hex'\)"
        r" IS DISTINCT FROM '([0-9a-f]{64})'"
    ),
    "mcp": r"fn_mcp_runtime_boundary_digest\(\),'hex'\) IS DISTINCT FROM '([0-9a-f]{64})'",
}
SEALS = ("api", "ingestor", "mcp")
TRANSACTION_CONTROL = {"ABORT", "BEGIN", "COMMIT", "END", "PREPARE", "RELEASE", "ROLLBACK", "SAVEPOINT", "START"}
# db/apply-migrations.sh accepts these names only, so they quote safely in SQL.
MIGRATION_NAME = re.compile(r"[0-9][a-zA-Z0-9._-]*\.sql")
# The runner's per-file wrapper around a wrap-safe file, in its order: its
# advisory lock, the clock it times the file from, its not-yet-ledgered guard,
# the file, then the ledger stamp with the duration and the applying user.
RUNNER_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('verdify-schema-migrations'));\n"
RUNNER_GUARD = """SELECT pg_catalog.set_config('verdify_qualify.t0', pg_catalog.clock_timestamp()::text, true);
DO $qualify_apply_first$
BEGIN
    IF EXISTS (SELECT 1 FROM public.schema_migrations
                WHERE source = 'db/migrations' AND filename = '{rel}') THEN
        RAISE EXCEPTION '{rel} is already applied: qualify without --apply-first';
    END IF;
END
$qualify_apply_first$;
"""
RUNNER_STAMP = """SELECT public.stamp_migration(
    '{rel}', 'db/migrations', {seq}, '{sha}', 'runner',
    (extract(epoch from pg_catalog.clock_timestamp()
        - pg_catalog.current_setting('verdify_qualify.t0')::timestamptz) * 1000)::int,
    current_user);
"""
NATIVE_FIXTURE_LINE = "'QUALIFY native_fixture '"
# The guards for a statement that must open its session (shared with db/apply-migrations.sh).
FIRST_COMMAND_LOCK_TIMEOUT = "8s"
FIRST_COMMAND_STATEMENT_TIMEOUT = "120s"
BACKUP_CHECK_SECONDS = 600
# Evidence only a run with --apply-first or --native-fixture records. A fixture
# keeps its projection across runs but never this evidence from an earlier one.
OPTION_EVIDENCE = ("applied_first", "applied_first_seals", "native_fixture", "native_fixture_sha256", "prelock")
# Evidence of the reader check and of a run on the copy (#1739, #1994); dropped the same way when a run lacks it.
RUN_EVIDENCE = ("compressed_readers", "copy_image", "target", "readback")
# Evidence only a first-command file's run records; dropped the same way.
FIRST_COMMAND_EVIDENCE = (
    "first_command",
    "native_before_source_sha256",
    "first_command_preconditions",
    "preconditions_rechecked_before",
    "verified_backup",
    "extension_after_rollback",
)

# Up-front locks for a chain: each waits at most PRELOCK_TIMEOUT, then BOUNDS
# applies again. A session that fails on a lock is retried, LOCK_ATTEMPTS in all.
# LOCK TABLE on a view also locks its base relations. A wait shorter than the longest routine reader of one
# loses every attempt that starts behind it (315, 2026-11-16).
PRELOCK_TIMEOUT = "8s"
LOCK_ATTEMPTS = 3
LOCK_BACKOFF_SECONDS = 5.0
# SQLSTATE 55P03 (lock_not_available, lock_timeout) and 40P01 (deadlock_detected).
LOCK_FAILURE = re.compile(r"canceling statement due to lock timeout|deadlock detected|could not obtain lock", re.I)
ACCESS_EXCLUSIVE = "ACCESS EXCLUSIVE"
LOCK_MODES = (
    "ACCESS SHARE",
    "ROW SHARE",
    "ROW EXCLUSIVE",
    "SHARE UPDATE EXCLUSIVE",
    "SHARE",
    "SHARE ROW EXCLUSIVE",
    "EXCLUSIVE",
    ACCESS_EXCLUSIVE,
)
_IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)'
_QNAME = rf"{_IDENT}(?:\s*\.\s*{_IDENT})?"
_QLIST = rf"{_QNAME}(?:\s*,\s*(?:ONLY\s+)?{_QNAME})*"
_IF_EXISTS = r"(?:IF\s+EXISTS\s+)?"
# Statement shapes that lock an existing relation, with the mode they take.
# Each pattern matches from the statement's start; group "rels" holds the names.
_LOCKING = (
    (
        rf"ALTER\s+(?:TABLE|VIEW|MATERIALIZED\s+VIEW|FOREIGN\s+TABLE|INDEX)\s+{_IF_EXISTS}(?:ONLY\s+)?(?P<rels>{_QNAME})",
        ACCESS_EXCLUSIVE,
    ),
    (
        rf"DROP\s+(?:TABLE|VIEW|MATERIALIZED\s+VIEW|FOREIGN\s+TABLE|INDEX)\s+{_IF_EXISTS}(?P<rels>{_QLIST})",
        ACCESS_EXCLUSIVE,
    ),
    (rf"CREATE\s+OR\s+REPLACE\s+(?:TEMP\s+|TEMPORARY\s+|RECURSIVE\s+)*VIEW\s+(?P<rels>{_QNAME})", ACCESS_EXCLUSIVE),
    (rf"TRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?(?P<rels>{_QLIST})", ACCESS_EXCLUSIVE),
    (rf"REFRESH\s+MATERIALIZED\s+VIEW\s+(?:CONCURRENTLY\s+)?(?P<rels>{_QNAME})", ACCESS_EXCLUSIVE),
    (rf"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY\b).*?\bON\s+(?:ONLY\s+)?(?P<rels>{_QNAME})", "SHARE"),
    (
        rf"CREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\s+{_IDENT}\s.*?\bON\s+(?P<rels>{_QNAME})",
        "SHARE ROW EXCLUSIVE",
    ),
    (rf"(?:ALTER|DROP)\s+(?:TRIGGER|POLICY|RULE)\s+{_IF_EXISTS}{_IDENT}\s+ON\s+(?P<rels>{_QNAME})", ACCESS_EXCLUSIVE),
    (rf"CREATE\s+POLICY\s+{_IDENT}\s+ON\s+(?P<rels>{_QNAME})", ACCESS_EXCLUSIVE),
    (rf"CREATE\s+(?:OR\s+REPLACE\s+)?RULE\s+{_IDENT}\s+AS\s+ON\s+\w+\s+TO\s+(?P<rels>{_QNAME})", ACCESS_EXCLUSIVE),
)
_LOCK_STATEMENT = re.compile(
    rf"LOCK\s+(?:TABLE\s+)?(?:ONLY\s+)?(?P<rels>{_QLIST})(?:\s+IN\s+(?P<mode>[A-Z ]+?)\s+MODE)?(?:\s+NOWAIT)?\s*$",
    re.I | re.S,
)
_PLPGSQL_LEAD = re.compile(r"\b(?:BEGIN|THEN|ELSE|LOOP)\s+", re.I)
BODY = "\x00"  # stands in for a dollar-quoted body while statements are split
SEMICOLON = "\x01"  # stands in for a ";" inside a quoted identifier while statements are split
_REFERENCES = re.compile(rf"\bREFERENCES\s+(?P<rels>{_QNAME})", re.I)


class QualificationError(RuntimeError):
    pass


def _safety():
    name = "check_migration_rollback_safety"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/check_migration_rollback_safety.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # its dataclass resolves annotations through sys.modules
        spec.loader.exec_module(module)
    return sys.modules[name]


def split_successor(sql: str) -> tuple[str, str]:
    """Return (everything before the successor block, the successor block)."""
    if sql.count("END $predecessor$;") != 1 or sql.count("DO $successor$") != 1:
        raise QualificationError("the file needs exactly one $predecessor$ and one $successor$ block")
    head, tail = sql.split("DO $successor$")
    if "END $predecessor$;" not in head:
        raise QualificationError("the predecessor block must precede the successor block")
    return head, "DO $successor$" + tail


def successor_literals(sql: str) -> dict[str, str]:
    block = split_successor(sql)[1]
    found = {}
    for seal, pattern in SUCCESSOR_LITERALS.items():
        values = re.findall(pattern, block)
        if len(values) != 1:
            raise QualificationError(f"the successor block must assert one {seal} digest")
        found[seal] = values[0]
    return found


def _guard():
    name = "first_command_guard"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/first-command-guard.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def first_command(sql: str) -> str | None:
    """The statement a migration declares must open its session, or None."""
    try:
        found = _guard().first_command(sql)
    except _guard().GuardError as exc:
        raise QualificationError(str(exc)) from None
    return None if found is None else found[0]


def transaction(
    body: str,
    *,
    read_only: bool = False,
    first: str | None = None,
    bounds: tuple[str, str] = (FIRST_COMMAND_LOCK_TIMEOUT, FIRST_COMMAND_STATEMENT_TIMEOUT),
) -> str:
    if first is not None and read_only:
        raise QualificationError("a first-command session cannot be read only")
    if first is not None:
        # The statement and BEGIN are one request; its version and bounds are checked before anything else.
        opener = f"{first} \\; BEGIN;\n" + _guard().in_session_sql(first, *bounds)
    else:
        opener = "BEGIN READ ONLY;\n" if read_only else "BEGIN;\n"
    sql = opener + BOUNDS + body
    if not sql.endswith("\n"):
        sql += "\n"
    return sql + "ROLLBACK;\n"


def seq_of(name: str) -> int | None:
    """The runner's ledger seq: the leading number (095a -> 95), or NULL."""
    match = re.match(r"([0-9]+)[a-zA-Z]?-", name)
    return int(match.group(1)) if match else None


def refuse_self_committing(path: Path) -> None:
    if _safety().classify(path).self_committing:
        raise QualificationError(f"{path.name} commits on its own and cannot run inside a rolled-back transaction")


def applied_first(path: Path) -> tuple[dict, str]:
    """A merged predecessor that production lacks, applied and stamped as the runner would, then the bounds again."""
    if (
        not MIGRATION_NAME.fullmatch(path.name)
        or path.is_symlink()
        or not path.is_file()
        or path.resolve().parent != MIGRATIONS.resolve()
    ):
        raise QualificationError(f"--apply-first takes a migration file in db/migrations, not {path}")
    refuse_self_committing(path)
    raw = path.read_bytes()
    sql = raw.decode()
    refuse_transaction_control(sql)
    rel, seq, sha = f"db/migrations/{path.name}", seq_of(path.name), hashlib.sha256(raw).hexdigest()
    block = (
        RUNNER_LOCK
        + RUNNER_GUARD.format(rel=rel)
        + sql
        + ("" if sql.endswith("\n") else "\n")
        + RUNNER_STAMP.format(rel=rel, seq="NULL" if seq is None else seq, sha=sha)
        + BOUNDS
    )
    return {"migration": path.name, "seq": seq, "sha256": sha}, block


def reader_checks(path: Path = READER_CHECK) -> str:
    """The compressed-chunk reader check (#1994) for the end of the final session; it reports compressed_readers."""
    refuse_self_committing(path)
    sql = path.read_text()
    refuse_transaction_control(sql)
    if sql.count("'QUALIFY compressed_readers '") != 1:
        raise QualificationError("the reader check must report exactly one 'QUALIFY compressed_readers {json}' line")
    return sql


def reader_refusal(readers: dict | None) -> str | None:
    """None when the reader check passed, else the refusal naming each login and function."""
    if not readers:
        return "the final session did not report the compressed-chunk reader check"
    if readers.get("all_passed") is True and not readers.get("failures"):
        return None
    named = "; ".join(
        f"{f.get('login')} cannot execute {f.get('function')} reading {f.get('relation')} (via {f.get('via')})"
        for f in readers.get("failures") or []
    )
    return "compressed-chunk reader check refused: " + (named or "no failure named")


def native_checks(path: Path) -> str:
    """A check file for the final session, after the successor; it reports one QUALIFY native_fixture line."""
    refuse_self_committing(path)
    sql = path.read_text()
    refuse_transaction_control(sql)
    if sql.count(NATIVE_FIXTURE_LINE) != 1:
        raise QualificationError("the native fixture must report exactly one 'QUALIFY native_fixture {json}' line")
    return sql


def sessions(
    sql: str,
    first: Sequence[str] = (),
    checks: str | None = None,
    prelock: str = "",
    *,
    bounds: tuple[str, str] = (FIRST_COMMAND_LOCK_TIMEOUT, FIRST_COMMAND_STATEMENT_TIMEOUT),
) -> dict[str, str]:
    head, _ = split_successor(sql)
    applied = "".join(first) + (STATE.format(label="applied") if first else "")
    tail = "" if checks is None else checks + ("" if checks.endswith("\n") else "\n")
    opening = first_command(sql)
    if opening is not None:
        if first:
            raise QualificationError("a first-command migration takes no --apply-first")
        return {
            "before": transaction(STATE.format(label="before"), read_only=True),
            "probe": transaction(prelock + head + "\n" + STATE.format(label="successor"), first=opening, bounds=bounds),
            "final": transaction(
                prelock + sql + "\n" + STATE.format(label="inside") + tail, first=opening, bounds=bounds
            ),
            "after": transaction(STATE.format(label="after"), read_only=True),
        }
    return {
        "probe": transaction(
            prelock + STATE.format(label="before") + applied + head + "\n" + STATE.format(label="successor")
        ),
        "final": transaction(prelock + applied + sql + "\n" + STATE.format(label="inside") + tail),
        "after": transaction(STATE.format(label="after"), read_only=True),
    }


def _session(command: list[str], sql: str, timeout: float = SESSION_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    """Run one psql session: ``sql`` on stdin, its output collected, with a watchdog (#1739).

    A psql that runs under the copy's wrapper reports ``verdify-qualify-inner-exit <code>`` on stderr when it exits.
    The outer command (kubectl exec) should end with it; if it is still running WATCHDOG_GRACE_SECONDS later, it is
    killed and the session refused, so a killed inner psql ends the run within 10 s instead of at ``timeout``.
    """
    proc = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT
    )
    out: list[str] = []
    err: list[str] = []
    inner: dict[str, object] = {}

    def feed() -> None:
        try:
            proc.stdin.write(sql)
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    def drain(stream, sink: list[str], watch: bool) -> None:
        for line in iter(stream.readline, ""):
            if watch and line.startswith(INNER_EXIT + " "):
                inner.setdefault("code", line.split()[1] if len(line.split()) > 1 else "?")
                inner.setdefault("at", time.monotonic())
                continue
            sink.append(line)

    threads = [
        threading.Thread(target=feed, daemon=True),
        threading.Thread(target=drain, args=(proc.stdout, out, False), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, err, True), daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if "at" in inner and now - float(inner["at"]) > WATCHDOG_GRACE_SECONDS:
                raise QualificationError(
                    f"the inner psql exited (code {inner['code']}) but its session did not end within "
                    f"{WATCHDOG_GRACE_SECONDS:.0f} s: refused"
                )
            if now > deadline:
                raise subprocess.TimeoutExpired(command, timeout)
            time.sleep(0.1)
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    for thread in threads[1:]:
        thread.join(timeout=5)
    returncode = proc.returncode
    if inner.get("code") not in (None, "0") and returncode == 0:
        returncode = 1  # the inner psql failed; never read that as a clean session
    return subprocess.CompletedProcess(command, returncode, "".join(out), "".join(err))


def run(psql: list[str], sql: str) -> dict[str, dict]:
    """One psql session; a session that ends on a lock timeout or deadlock runs again, LOCK_ATTEMPTS in all.

    Each session is one transaction that rolls back, so running it again repeats nothing.
    """
    for attempt in range(1, LOCK_ATTEMPTS + 1):
        result = _session(psql + PSQL_FLAGS, sql)
        if result.returncode == 0:
            break
        # The database error names the failed statement; it carries no secret. Classify on the whole
        # text: an error raised inside a DO block's EXECUTE is followed by a CONTEXT that quotes the
        # statement (a view definition runs to several thousand characters), so the last 2000
        # characters alone can hold neither the ERROR line nor the words that mark a lock failure.
        stderr = result.stderr.strip()
        first_error = next((line.strip() for line in stderr.splitlines() if "ERROR:" in line), "")
        error = stderr[-2000:]
        if first_error and first_error not in error:
            error = f"{first_error[:500]} [...] {error}"
        if attempt == LOCK_ATTEMPTS or not LOCK_FAILURE.search(stderr):
            raise QualificationError(f"psql session failed (attempt {attempt} of {LOCK_ATTEMPTS}): {error}")
        print(f"psql session lost a lock wait (attempt {attempt} of {LOCK_ATTEMPTS}); retrying", file=sys.stderr)
        time.sleep(LOCK_BACKOFF_SECONDS * 2 ** (attempt - 1))
    states = {}
    for line in result.stdout.splitlines():
        if line.startswith("QUALIFY "):
            _, label, payload = line.split(" ", 2)
            if label in states:
                raise QualificationError(f"the session reported {label} twice")
            states[label] = json.loads(payload)
    return states


def read_json(psql: list[str], sql: str) -> dict:
    """One read-only session that prints one JSON object (the first-command preconditions)."""
    result = _session(psql + PSQL_FLAGS, sql, timeout=120)
    if result.returncode != 0:
        raise QualificationError(f"read-only session failed: {result.stderr.strip()[-1000:]}")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        raise QualificationError("read-only session returned no JSON") from None


VERSION_SQL = """BEGIN READ ONLY;
SELECT pg_catalog.json_build_object(
    'extversion', (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb'))::text;
ROLLBACK;
"""


def require_rolled_back(psql: list[str], expected: str, after: str) -> None:
    found = read_json(psql, VERSION_SQL).get("extversion")
    if found != expected:
        raise QualificationError(
            f"after the {after} session timescaledb is {found}, not {expected}: the update did not roll back. "
            "Stop: restore per docs/runbooks/db-backup-pair-restore.md if the database is not what it was"
        )


def armed_run(psql: list[str], sql: str, expected: str, label: str, recheck=None) -> dict[str, dict]:
    """An armed first-command session; whatever it returns or raises, the extension must be back at ``expected``.

    ``recheck`` reads and checks the preconditions again immediately before it: the first read can be minutes old
    by then (the backup check Job alone may take up to BACKUP_CHECK_SECONDS).
    """
    if recheck is not None:
        recheck(label)
    try:
        return run(psql, sql)
    finally:
        require_rolled_back(psql, expected, label)


def backup_check_job(stem: str, image: str, name: str) -> dict:
    """A Job that verifies the pair on the backup volume with the drill's own verifier and prints its hashes."""
    script = (
        'set -eu; bash /scripts/verify-backup-pair.sh /backups "$STEM" >/dev/null; cd /backups; '
        'sha256sum "$STEM.dump" "$STEM.roles.sql"; echo MANIFEST; cat "$STEM.sha256"'
    )
    secure = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}, "readOnlyRootFilesystem": True}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "labels": {"app.kubernetes.io/name": "verdify-qualify-backup-check"}},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": BACKUP_CHECK_SECONDS,
            "ttlSecondsAfterFinished": 600,
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "priorityClassName": "estate-batch",
                    "securityContext": {
                        "runAsUser": 999,
                        "runAsGroup": 999,
                        "fsGroup": 999,
                        "runAsNonRoot": True,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [
                        {
                            "name": "verify",
                            "image": image,
                            "command": ["/bin/bash", "-c", script],
                            "env": [{"name": "STEM", "value": stem}],
                            "securityContext": secure,
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "64Mi"},
                                "limits": {"cpu": "1", "memory": "256Mi"},
                            },
                            "volumeMounts": [
                                {"name": "backups", "mountPath": "/backups", "readOnly": True},
                                {"name": "scripts", "mountPath": "/scripts", "readOnly": True},
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "backups",
                            "persistentVolumeClaim": {"claimName": "verdify-db-dumps", "readOnly": True},
                        },
                        {"name": "scripts", "configMap": {"name": "verdify-db-restore-drill-scripts"}},
                    ],
                }
            },
        },
    }


def _kubectl(kubectl: list[str], namespace: str, *args: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        [*kubectl, "-n", namespace, *args], input=stdin, text=True, capture_output=True, timeout=120, check=False
    )
    if result.returncode != 0:
        raise QualificationError(f"kubectl {args[0]} failed: {result.stderr.strip()[-500:]}")
    return result.stdout


def verify_backup_in_cluster(
    kubectl: list[str], namespace: str, stem: str, dump_sha256: str, max_age_seconds: float
) -> dict:
    """The named pair verifies on the backup volume, is the named dump, and is fresh."""
    guard = _guard()
    try:
        age = guard.check_backup_age(stem, max_age_seconds)
        if not guard.SHA256.fullmatch(dump_sha256 or ""):
            raise guard.GuardError("the verified backup's dump SHA-256 must be named")
    except guard.GuardError as exc:
        raise QualificationError(str(exc)) from None
    image = _kubectl(
        kubectl,
        namespace,
        "get",
        "cronjob",
        "verdify-db-restore-drill",
        "-o",
        "jsonpath={.spec.jobTemplate.spec.template.spec.containers[0].image}",
    ).strip()
    if "@sha256:" not in image:
        raise QualificationError("the drill image is not pinned by digest")
    name = f"verdify-qualify-backup-{stem.removeprefix('verdify-').lower()}-{int(time.time()) % 100000}"
    _kubectl(kubectl, namespace, "create", "-f", "-", stdin=json.dumps(backup_check_job(stem, image, name)))
    try:
        deadline = time.monotonic() + BACKUP_CHECK_SECONDS
        while True:
            status = json.loads(_kubectl(kubectl, namespace, "get", "job", name, "-o", "json")).get("status", {})
            if status.get("succeeded"):
                break
            if status.get("failed") or time.monotonic() > deadline:
                raise QualificationError(f"backup {stem} did not verify on the backup volume")
            time.sleep(5)
        output = _kubectl(kubectl, namespace, "logs", f"job/{name}")
    finally:
        subprocess.run(
            [*kubectl, "-n", namespace, "delete", "job", name, "--wait=false"],
            capture_output=True,
            timeout=60,
            check=False,
        )
    measured, _, manifest = output.partition("MANIFEST\n")
    hashes = {}
    for line in measured.splitlines():
        digest, _, path = line.partition("  ")
        for suffix in ("dump", "roles.sql"):
            if path == f"{stem}.{suffix}":
                hashes[suffix] = digest
    try:
        guard.check_backup_manifest(stem, manifest, hashes, dump_sha256)
    except guard.GuardError as exc:
        raise QualificationError(str(exc)) from None
    return {"stem": stem, "dump_sha256": dump_sha256, "age_seconds": int(age), "verified_on_backup_volume": True}


# ---------------------------------------------------------------------------------------------------------------------
# The disposable physical copy (#1739). Everything below talks to Kubernetes through ``kubectl``; nothing writes to the
# production database. The copy's objects carry COPY_LABELS and are deleted at the end of every run.
COPY_NAME = "verdify-qualify-copy"
# The drill's deny-all NetworkPolicy (components/db-restore-drill) selects this component, and the namespace's
# egress-local-only policy leaves it out, so the copy's isolation is in force before its pod exists.
COPY_COMPONENT = "db-restore-drill"
COPY_LABELS = {
    "app.kubernetes.io/name": COPY_NAME,
    "app.kubernetes.io/component": COPY_COMPONENT,
    "app.kubernetes.io/part-of": "verdify",
}
SOURCE_STATEFULSET = "verdify-db"
SOURCE_CLAIM = "db-data-verdify-db-0"
SNAPSHOT_CLASS = "longhorn-v1-snapshot"
# The copy's claim: a class for rebuildable scratch data (deleted with its claim, no backup schedule), never the
# database's own class. A copy is rebuilt from production by the next run.
COPY_STORAGE_CLASS = "longhorn-v1-rebuildable-rwo"
COPY_PGDATA = "/var/lib/postgresql/data/pgdata"
READBACK_APPLICATION = "verdify-qualify-readback"
READBACK_HOLD_SECONDS = 2
COPY_SNAPSHOT_SECONDS = 600
COPY_START_SECONDS = 1800
COPY_DELETE_SECONDS = 300
COPY_DEADLINE_SECONDS = 7200
# --copy-image: a digest names one build for good; a tag can move between the qualification and the release.
COPY_IMAGE = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}")
# The ledger and the seals, read the same way on production (the readback) and on the copy.
COPY_STATE_SQL = """SELECT pg_catalog.json_build_object(
    'ledger_rows', (SELECT count(*) FROM public.schema_migrations),
    'ledger_max_seq', (SELECT max(seq) FROM public.schema_migrations WHERE source = 'db/migrations'),
    'ledger_sha256', (SELECT encode(pg_catalog.sha256(pg_catalog.convert_to(
                          coalesce(string_agg(m::text, E'\\n' ORDER BY m::text), ''), 'UTF8')), 'hex')
                        FROM public.schema_migrations m),
    'api', encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'), 'hex'),
    'ingestor', encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'), 'hex'),
    'mcp', encode(public.fn_mcp_runtime_boundary_digest(), 'hex'),
    'api_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                     WHERE login_name = 'verdify_api_runtime_login'),
    'ingestor_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                          WHERE login_name = 'verdify_ingestor_runtime_login'),
    'mcp_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.mcp_runtime_boundary_receipt WHERE singleton),
    'application_name', pg_catalog.current_setting('application_name'),
    'server_version', pg_catalog.current_setting('server_version'),
    'relation_locks', (SELECT coalesce(json_agg(DISTINCT l.mode ORDER BY l.mode), '[]'::json)
                         FROM pg_catalog.pg_locks l
                        WHERE l.pid = pg_catalog.pg_backend_pid() AND l.locktype = 'relation'))::text;
"""
COMPARED = ("ledger_rows", "ledger_max_seq", "ledger_sha256", *SEALS, *(seal + "_receipt" for seal in SEALS))


def readback_sql(hold_seconds: float = READBACK_HOLD_SECONDS) -> str:
    """The one production session: read only, named, its own relation locks reported, then held ``hold_seconds``.

    The hold keeps it visible to a pg_locks sample; it holds AccessShareLock only.
    """
    return (
        f"SET application_name = '{READBACK_APPLICATION}';\n"
        "BEGIN READ ONLY;\n"
        "SET LOCAL statement_timeout = '60s';\n"
        "SET LOCAL lock_timeout = '5s';\n"
        + COPY_STATE_SQL
        + f"SELECT pg_catalog.pg_sleep({float(hold_seconds)});\n"
        + "ROLLBACK;\n"
    )


def copy_state_sql() -> str:
    return "BEGIN READ ONLY;\nSET LOCAL statement_timeout = '120s';\n" + COPY_STATE_SQL + "ROLLBACK;\n"


def compare_readback(production: dict, copy: dict) -> dict:
    """The copy must be production at the snapshot point: the same ledger and seals; the readback only shared locks."""
    locks = production.get("relation_locks")
    if production.get("application_name") != READBACK_APPLICATION:
        raise QualificationError("the production readback did not run as " + READBACK_APPLICATION)
    if not isinstance(locks, list) or any(mode != "AccessShareLock" for mode in locks):
        raise QualificationError(f"the production readback held relation locks other than AccessShareLock: {locks}")
    differ = [key for key in COMPARED if production.get(key) != copy.get(key)]
    if differ:
        raise QualificationError(
            "the copy is not production at the snapshot point (production changed after the snapshot, or the copy is "
            "not physical): " + ", ".join(differ) + " differ. Run again."
        )
    return {
        "application_name": READBACK_APPLICATION,
        "relation_locks": locks,
        "ledger_and_digests_equal": True,
        "server_version": {"production": production.get("server_version"), "copy": copy.get("server_version")},
        **{key: production[key] for key in ("ledger_rows", "ledger_max_seq", "ledger_sha256")},
    }


def selects(selector: dict | None, labels: dict[str, str]) -> bool:
    """Whether a Kubernetes label selector selects ``labels`` (an empty selector selects every pod)."""
    selector = selector or {}
    if any(labels.get(key) != value for key, value in (selector.get("matchLabels") or {}).items()):
        return False
    for expression in selector.get("matchExpressions") or []:
        key, operator, values = expression.get("key"), expression.get("operator"), expression.get("values") or []
        present = key in labels
        if operator == "In" and not (present and labels[key] in values):
            return False
        if operator == "NotIn" and present and labels[key] in values:
            return False
        if operator == "Exists" and not present:
            return False
        if operator == "DoesNotExist" and present:
            return False
        if operator not in ("In", "NotIn", "Exists", "DoesNotExist"):
            return False
    return True


def require_isolated(policies: Sequence[dict], labels: dict[str, str]) -> list[str]:
    """Every NetworkPolicy that selects the copy's pod allows nothing, and one covers Ingress and Egress."""
    selecting = [policy for policy in policies if selects((policy.get("spec") or {}).get("podSelector"), labels)]
    names = sorted(policy["metadata"]["name"] for policy in selecting)
    allowing = sorted(
        policy["metadata"]["name"]
        for policy in selecting
        if (policy.get("spec") or {}).get("ingress") or (policy.get("spec") or {}).get("egress")
    )
    if allowing:
        raise QualificationError("a NetworkPolicy that selects the copy allows traffic: " + ", ".join(allowing))
    if not any(
        {"Ingress", "Egress"} <= set((policy.get("spec") or {}).get("policyTypes") or []) for policy in selecting
    ):
        raise QualificationError("no deny-all NetworkPolicy covering Ingress and Egress selects the copy's pod")
    return names


def copy_objects(run_id: str, source: dict) -> dict[str, dict]:
    """The VolumeSnapshot, the claim restored from it and the PostgreSQL Job, named ``verdify-qualify-copy-<run_id>``."""
    name = f"{COPY_NAME}-{run_id}"
    metadata = {"name": name, "labels": dict(COPY_LABELS)}
    snapshot = {
        "apiVersion": "snapshot.storage.k8s.io/v1",
        "kind": "VolumeSnapshot",
        "metadata": metadata,
        "spec": {"volumeSnapshotClassName": SNAPSHOT_CLASS, "source": {"persistentVolumeClaimName": SOURCE_CLAIM}},
    }
    claim = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": metadata,
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": COPY_STORAGE_CLASS,
            "resources": {"requests": {"storage": source["size"]}},
            "dataSource": {"apiGroup": "snapshot.storage.k8s.io", "kind": "VolumeSnapshot", "name": name},
        },
    }
    secure = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    ready = {
        "exec": {"command": ["pg_isready", "-U", "verdify", "-d", "verdify"]},
        "periodSeconds": 5,
        "timeoutSeconds": 5,
    }
    command = [
        # The volume's group ownership (fsGroup) widens the directory's mode, which PostgreSQL refuses; the image's
        # entrypoint narrows it the same way before the production server starts.
        "sh",
        "-c",
        'chmod 0700 "$PGDATA" && exec postgres "$@"',
        "postgres",
        "-D",
        COPY_PGDATA,
        # Socket only, no WAL archive (the copy must never write to production's archive), no TimescaleDB jobs
        # (compression and refresh would change the copy and contend with the sessions).
        "-c",
        "listen_addresses=",
        "-c",
        "archive_mode=off",
        "-c",
        "shared_preload_libraries=timescaledb,pg_stat_statements",
        "-c",
        "timescaledb.max_background_workers=0",
        "-c",
        "shared_buffers=256MB",
        "-c",
        "max_connections=20",
    ]
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": metadata,
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": COPY_DEADLINE_SECONDS,
            "ttlSecondsAfterFinished": 600,
            "template": {
                "metadata": {"labels": dict(COPY_LABELS)},
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "priorityClassName": "estate-batch",
                    "imagePullSecrets": source["image_pull_secrets"],
                    "securityContext": source["security_context"],
                    "containers": [
                        {
                            "name": "postgres",
                            "image": source["image"],
                            "command": command,
                            "env": [{"name": "PGDATA", "value": COPY_PGDATA}],
                            "securityContext": secure,
                            "readinessProbe": ready,
                            "resources": {
                                "requests": {"cpu": "250m", "memory": "1Gi"},
                                "limits": {"memory": "2Gi"},
                            },
                            "volumeMounts": [{"name": "db-data", "mountPath": "/var/lib/postgresql/data"}],
                        }
                    ],
                    "volumes": [{"name": "db-data", "persistentVolumeClaim": {"claimName": name}}],
                },
            },
        },
    }
    return {"volumesnapshot": snapshot, "pvc": claim, "job": job}


def copy_psql(kubectl: Sequence[str], namespace: str, pod: str, bounds: tuple[str, str]) -> list[str]:
    """psql in the copy's pod, under the wrapper that reports its exit to the watchdog."""
    wrapper = f'psql "$@"; code=$?; echo "{INNER_EXIT} $code" >&2; exit $code'
    conninfo = f"dbname=verdify user=verdify options='-c lock_timeout={bounds[0]} -c statement_timeout={bounds[1]}'"
    return [*kubectl, "-n", namespace, "exec", "-i", pod, "-c", "postgres", "--"] + [
        "sh",
        "-c",
        wrapper,
        "verdify-qualify-psql",
        "-d",
        conninfo,
    ]


class DisposableCopy:
    """A physical copy of verdify-db for one run: snapshot, restored claim and PostgreSQL Job, deleted on exit."""

    def __init__(
        self,
        kubectl: Sequence[str],
        namespace: str,
        bounds: tuple[str, str] = (FIRST_COMMAND_LOCK_TIMEOUT, FIRST_COMMAND_STATEMENT_TIMEOUT),
        run_id: str | None = None,
        sleep=time.sleep,
        clock=time.monotonic,
        image: str | None = None,
    ):
        self.kubectl = list(kubectl)
        self.namespace = namespace
        self.bounds = bounds
        self.image = image
        self.run_id = run_id or f"{dt.datetime.now(dt.UTC):%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
        self.name = f"{COPY_NAME}-{self.run_id}"
        self.sleep, self.clock = sleep, clock
        self.created: list[str] = []
        self.evidence: dict = {"name": self.name}

    def _get(self, *args: str) -> dict:
        return json.loads(_kubectl(self.kubectl, self.namespace, "get", *args, "-o", "json"))

    def _wait(self, what: str, seconds: float, probe) -> dict:
        deadline = self.clock() + seconds
        while True:
            found = probe()
            if found:
                return found
            if self.clock() > deadline:
                raise QualificationError(f"the copy's {what} was not ready within {seconds:.0f} s")
            self.sleep(5)

    def source(self) -> dict:
        statefulset = self._get("statefulset", SOURCE_STATEFULSET)
        template = statefulset["spec"]["template"]["spec"]
        container = next(c for c in template["containers"] if c["name"] == "postgres")
        if "@sha256:" not in container["image"]:
            raise QualificationError("the database image is not pinned by digest")
        claim = self._get("pvc", SOURCE_CLAIM)
        if claim.get("status", {}).get("phase") != "Bound":
            raise QualificationError(f"the database claim {SOURCE_CLAIM} is not Bound")
        return {
            "image": self.image or container["image"],
            "image_pull_secrets": template.get("imagePullSecrets") or [],
            "security_context": template.get("securityContext") or {},
            "storage_class": claim["spec"]["storageClassName"],
            "size": claim["status"].get("capacity", {}).get("storage")
            or claim["spec"]["resources"]["requests"]["storage"],
        }

    def __enter__(self) -> list[str]:
        try:
            return self._start()
        except BaseException:
            self.cleanup()
            raise

    def _start(self) -> list[str]:
        source = self.source()
        objects = copy_objects(self.run_id, source)
        policies = self._get("networkpolicy").get("items", [])
        self.evidence["isolation"] = require_isolated(
            policies, objects["job"]["spec"]["template"]["metadata"]["labels"]
        )
        self.evidence["image"] = source["image"]

        self.created.append("volumesnapshot")
        _kubectl(self.kubectl, self.namespace, "create", "-f", "-", stdin=json.dumps(objects["volumesnapshot"]))

        def snapshot_ready():
            status = self._get("volumesnapshot", self.name).get("status") or {}
            if (status.get("error") or {}).get("message"):
                raise QualificationError("the snapshot failed: " + status["error"]["message"][:300])
            return status if status.get("readyToUse") else None

        snapshot = self._wait("snapshot", COPY_SNAPSHOT_SECONDS, snapshot_ready)
        self.evidence["snapshot_time"] = snapshot.get("creationTime")

        self.created.append("pvc")
        _kubectl(self.kubectl, self.namespace, "create", "-f", "-", stdin=json.dumps(objects["pvc"]))
        self.created.append("job")
        _kubectl(self.kubectl, self.namespace, "create", "-f", "-", stdin=json.dumps(objects["job"]))

        def bound_volume():
            claim = self._get("pvc", self.name)
            return claim["spec"].get("volumeName") if claim.get("status", {}).get("phase") == "Bound" else None

        volume = self._wait("claim", COPY_START_SECONDS, bound_volume)
        # The copy's volume is its own and goes with its claim, whatever the class's default.
        _kubectl(
            self.kubectl,
            self.namespace,
            "patch",
            "pv",
            volume,
            "--type",
            "merge",
            "-p",
            json.dumps({"spec": {"persistentVolumeReclaimPolicy": "Delete"}}),
        )
        self.evidence["volume"] = volume

        def ready_pod():
            pods = self._get("pods", "-l", f"job-name={self.name}").get("items", [])
            for pod in pods:
                phase = pod.get("status", {}).get("phase")
                if phase in ("Failed", "Succeeded"):
                    raise QualificationError(f"the copy's PostgreSQL pod ended ({phase}) before it was ready")
                statuses = pod.get("status", {}).get("containerStatuses") or []
                if phase == "Running" and statuses and all(status.get("ready") for status in statuses):
                    return pod["metadata"]["name"]
            return None

        pod = self._wait("PostgreSQL pod", COPY_START_SECONDS, ready_pod)
        self.evidence["pod"] = pod
        return copy_psql(self.kubectl, self.namespace, pod, self.bounds)

    def __exit__(self, *exc) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        """Delete the Job (and its pod), the claim (and its volume) and the snapshot; then none may remain."""
        failures = []
        for kind in ("job", "pvc", "volumesnapshot"):
            if kind not in self.created:
                continue
            args = ["delete", kind, self.name, "--ignore-not-found", "--wait=true", f"--timeout={COPY_DELETE_SECONDS}s"]
            if kind == "job":
                args.append("--cascade=foreground")
            result = subprocess.run(
                [*self.kubectl, "-n", self.namespace, *args],
                capture_output=True,
                text=True,
                timeout=COPY_DELETE_SECONDS + 60,
                check=False,
            )
            if result.returncode != 0:
                failures.append(f"{kind}/{self.name}: {result.stderr.strip()[-300:]}")
        self.created.clear()
        left = subprocess.run(
            [
                *self.kubectl,
                "-n",
                self.namespace,
                "get",
                "job,pvc,volumesnapshot",
                "-l",
                f"app.kubernetes.io/name={COPY_NAME}",
                "-o",
                "name",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        remaining = [line for line in left.stdout.split() if line.endswith("/" + self.name)]
        if remaining or failures:
            self.evidence["cleanup"] = {"remaining": remaining, "failures": failures}
            raise QualificationError(
                "the copy was not fully deleted; delete by exact name: " + ", ".join(remaining + failures)
            )
        self.evidence["cleanup"] = "deleted"


def qualify_on_copy(
    migration: Path,
    fixture: Path | None,
    production_psql: list[str],
    *,
    kubectl: Sequence[str] = ("kubectl",),
    namespace: str = "verdify-prod",
    first_command_bounds: tuple[str, str] = (FIRST_COMMAND_LOCK_TIMEOUT, FIRST_COMMAND_STATEMENT_TIMEOUT),
    copy_factory=None,
    copy_image: str | None = None,
    **options,
) -> dict:
    """``qualify`` on a disposable physical copy, after the one read-only production readback (#1739)."""
    if copy_image is not None and not COPY_IMAGE.fullmatch(copy_image):
        raise QualificationError(f"--copy-image names one build by its digest (NAME@sha256:DIGEST), not {copy_image!r}")
    copy = (copy_factory or DisposableCopy)(kubectl, namespace, first_command_bounds, image=copy_image)
    with copy as psql:
        on_copy = read_json(psql, copy_state_sql())
        production = read_json(production_psql, readback_sql())
        readback = compare_readback(production, on_copy)
        print("readback: " + json.dumps(readback, sort_keys=True), file=sys.stderr)
        report = qualify(
            migration,
            None,
            psql,
            kubectl=kubectl,
            namespace=namespace,
            first_command_bounds=first_command_bounds,
            **options,
        )
    report.update(target="copy", copy_image=copy.evidence["image"], readback=readback, copy=copy.evidence)
    if fixture is not None and not report.get("dry_run") and "migration" in report:
        existing = json.loads(fixture.read_text()) if fixture.exists() else {}
        kept = {
            key: value
            for key, value in existing.items()
            if key not in OPTION_EVIDENCE and key not in FIRST_COMMAND_EVIDENCE and key not in RUN_EVIDENCE
        }
        recorded = {key: value for key, value in report.items() if key != "copy"}
        fixture.write_text(json.dumps({**kept, **recorded}, indent=2) + "\n")
    return report


def seals(state: dict) -> dict[str, str]:
    return {seal: state[seal] for seal in SEALS}


def receipts_match(state: dict) -> bool:
    return all(state[seal] is not None and state[seal] == state[seal + "_receipt"] for seal in SEALS)


def refuse_transaction_control(sql: str) -> None:
    """Only the session may begin and end the transaction: no top-level control or psql meta-command."""
    if any(line.lstrip().startswith("\\") for line in sql.splitlines()):
        raise QualificationError("a psql meta-command cannot run inside the qualification session")
    for statement in _safety().strip_sql_noise(sql).split(";"):
        words = statement.split()
        if words and words[0].upper() in TRANSACTION_CONTROL:
            raise QualificationError(f"top-level {words[0].upper()} would end the rolled-back transaction")


def _code_only(sql: str) -> tuple[str, list[str]]:
    """``sql`` with comments and string literals blanked and each dollar-quoted body replaced by BODY; quoted
    identifiers kept. Also returns the bodies, in order."""
    out, bodies, i, n = [], [], 0, len(sql)
    dollar = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")
    while i < n:
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j == -1 else j
        elif sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
        elif sql[i] == "$" and (tag := dollar.match(sql, i)):
            end = sql.find(tag.group(0), tag.end())
            j = n if end == -1 else end + len(tag.group(0))
            bodies.append(sql[tag.end() : n if end == -1 else end])
            out.append(f" {BODY} ")
            i = j
            continue
        elif sql[i] in "'\"":
            quote, j = sql[i], i + 1
            while j < n:
                if sql.startswith(quote * 2, j):
                    j += 2
                elif sql[j] == quote:
                    j += 1
                    break
                else:
                    j += 1
            if quote == '"':  # kept, with any ";" masked so it cannot split the statement
                out.append(sql[i:j].replace(";", SEMICOLON))
                i = j
                continue
        else:
            out.append(sql[i])
            i += 1
            continue
        out.append(" ")
        i = j
    return "".join(out), bodies


def _relation_names(text: str) -> list[str]:
    """Normalized ``schema.name`` for each name in a comma list; an unqualified name is in public."""
    names = []
    for raw in re.findall(rf"(?:ONLY\s+)?({_QNAME})", text, re.I):
        parts = [
            part.strip()[1:-1].replace('""', '"').replace(SEMICOLON, ";")
            if part.strip().startswith('"')
            else part.strip().lower()
            for part in re.findall(_IDENT, raw)
        ]
        names.append(".".join(["public", *parts] if len(parts) == 1 else parts))
    return names


def _statement_hits(statement: str) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    lock = _LOCK_STATEMENT.match(statement)
    if lock:
        mode = " ".join((lock.group("mode") or ACCESS_EXCLUSIVE).upper().split())
        if mode not in LOCK_MODES:
            raise QualificationError(f"unknown lock mode in: {statement[:200]}")
        hits += [(name, mode) for name in _relation_names(lock.group("rels"))]
    for pattern, mode in _LOCKING:
        match = re.match(pattern, statement, re.I | re.S)
        if match:
            hits += [(name, mode) for name in _relation_names(match.group("rels"))]
    if re.match(r"(?:CREATE|ALTER)\s+TABLE\b", statement, re.I):
        hits += [
            (name, "SHARE ROW EXCLUSIVE")
            for m in _REFERENCES.finditer(statement)
            for name in _relation_names(m.group("rels"))
        ]
    return hits


def locked_relations(sql: str, *, executed: bool = False) -> dict[str, set[str]]:
    """Every relation a file's statements lock exclusively, with the modes they take.

    Top-level statements count, and so does what a top-level DO block runs: its own statements and every
    dollar-quoted string inside it (``EXECUTE $ddl$ ... $ddl$``). Function bodies do not run when the file
    applies, so they are skipped. ``executed`` marks text a DO block runs.
    """
    found: dict[str, set[str]] = {}
    code, bodies = _code_only(sql)
    for raw in code.split(";"):
        statement = " ".join(raw.split())
        inner = [bodies.pop(0) for _ in range(statement.count(BODY))]
        starts = [statement]
        if executed:  # a PL/pgSQL statement may follow BEGIN, THEN, ELSE or LOOP
            starts += [statement[m.end() :] for m in _PLPGSQL_LEAD.finditer(statement)]
        for start in starts:
            for name, mode in _statement_hits(start):
                found.setdefault(name, set()).add(mode)
        if executed or re.match(r"DO\b", statement, re.I):
            for body in inner:
                for name, modes in locked_relations(body, executed=True).items():
                    found.setdefault(name, set()).update(modes)
    return found


def prelock_plan(files: Sequence[str], extra: Sequence[str] = ()) -> list[tuple[str, str]]:
    """The chain's up-front locks in name order: a relation's one mode, or ACCESS EXCLUSIVE when it takes several."""
    modes: dict[str, set[str]] = {}
    for sql in files:
        for name, found in locked_relations(sql).items():
            modes.setdefault(name, set()).update(found)
    for relation in extra:
        names = _relation_names(relation)
        if len(names) != 1 or not re.fullmatch(rf"\s*{_QNAME}\s*", relation):
            raise QualificationError(f"--prelock takes one relation name, not {relation!r}")
        modes.setdefault(names[0], set()).add(ACCESS_EXCLUSIVE)
    return [(name, next(iter(found)) if len(found) == 1 else ACCESS_EXCLUSIVE) for name, found in sorted(modes.items())]


def _sql_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def prelock_sql(plan: Sequence[tuple[str, str]]) -> str:
    """Lock the plan's existing relations in order, each within PRELOCK_TIMEOUT.

    An index locks its table; LOCK TABLE takes no materialized view or foreign table.
    """
    if not plan:
        return ""
    rows = ",\n            ".join(
        f"({index}, {_sql_literal(_quote_relation(name))}, {_sql_literal(mode)})"
        for index, (name, mode) in enumerate(plan, 1)
    )
    return (
        f"""SET LOCAL lock_timeout = '{PRELOCK_TIMEOUT}';
DO $qualify_prelock$
DECLARE
    target record;
BEGIN
    FOR target IN
        SELECT CASE WHEN c.relkind IN ('i', 'I') THEN x.indrelid ELSE c.oid END AS rel, want.mode
          FROM (VALUES
            {rows}) AS want(ord, name, mode)
          JOIN pg_catalog.pg_class c ON c.oid = pg_catalog.to_regclass(want.name)
          LEFT JOIN pg_catalog.pg_index x ON x.indexrelid = c.oid
         WHERE c.relkind IN ('r', 'p', 'v', 'i', 'I')
         ORDER BY want.ord
    LOOP
        EXECUTE pg_catalog.format('LOCK TABLE %s IN %s MODE', target.rel::regclass, target.mode);
    END LOOP;
END
$qualify_prelock$;
"""
        + BOUNDS
    )


def _quote_relation(name: str) -> str:
    return ".".join('"' + part.replace('"', '""') + '"' for part in name.split(".", 1))


def qualify(
    migration: Path,
    fixture: Path | None,
    psql: list[str],
    *,
    probe_only: bool = False,
    apply_first: Sequence[Path] = (),
    native_fixture: Path | None = None,
    prelock: Sequence[str] = (),
    arm_extension_update: str | None = None,
    expect_extension_version: str | None = None,
    verified_backup: str | None = None,
    verified_backup_sha256: str | None = None,
    max_backup_age_seconds: float = 93600,
    limits: dict | None = None,
    first_command_bounds: tuple[str, str] = (FIRST_COMMAND_LOCK_TIMEOUT, FIRST_COMMAND_STATEMENT_TIMEOUT),
    kubectl: Sequence[str] = ("kubectl",),
    namespace: str = "verdify-prod",
    reader_check: bool = False,
) -> dict:
    if _safety().classify(migration).self_committing:
        raise QualificationError("a self-committing migration cannot be qualified inside a rolled-back transaction")
    raw = migration.read_bytes()
    sql = raw.decode()
    refuse_transaction_control(sql)
    names = [path.name for path in apply_first]
    if names != sorted(set(names)) or any(name >= migration.name for name in names):
        raise QualificationError("--apply-first names each unapplied predecessor once, in filename order")
    first = [applied_first(path) for path in apply_first]
    checks = None if native_fixture is None else native_checks(native_fixture)
    if reader_check:
        readers_sql = reader_checks()
        checks = readers_sql if checks is None else checks + ("" if checks.endswith("\n") else "\n") + readers_sql
    chained = bool(first or prelock)
    # A predecessor's DROP of what the successor recreates is still locked first: it exists now.
    locks = prelock_plan([path.read_text() for path in apply_first] + [sql], prelock) if chained else []
    plan = sessions(sql, [block for _, block in first], checks, prelock_sql(locks), bounds=first_command_bounds)
    opening = first_command(sql)
    guard = _guard()
    evidence: dict = {}
    expected_from = None
    if opening is not None:
        preconditions = read_json(psql, guard.PRECONDITIONS_SQL)
        bounds = {
            "lock_timeout": first_command_bounds[0],
            "statement_timeout": first_command_bounds[1],
            **(limits or {}),
        }
        if arm_extension_update is None:
            # Dry run: read only, and say what an armed run would send and what would refuse it.
            try:
                guard.check_preconditions(preconditions, expected_from=expect_extension_version or "", **bounds)
                refusal = None
            except guard.GuardError as exc:
                refusal = str(exc)
            return {
                "dry_run": True,
                "first_command": opening,
                "statement_sent": False,
                "would_refuse": refusal,
                "preconditions": preconditions,
                "sessions_sha256": {name: hashlib.sha256(text.encode()).hexdigest() for name, text in plan.items()},
                "arm_with": "--arm-extension-update "
                + guard.first_command(sql)[1]
                + " --expect-extension-version X.Y.Z --verified-backup STEM --verified-backup-sha256 SHA256",
            }
        try:
            _, expected_from = guard.require_arming(opening, arm_extension_update, expect_extension_version)
            guard.check_preconditions(preconditions, expected_from=expected_from, **bounds)
        except guard.GuardError as exc:
            raise QualificationError(str(exc)) from None
        if not verified_backup:
            raise QualificationError("an armed run names a fresh verified backup pair (--verified-backup)")
        evidence["first_command_preconditions"] = preconditions
        evidence["verified_backup"] = verify_backup_in_cluster(
            list(kubectl), namespace, verified_backup, verified_backup_sha256 or "", max_backup_age_seconds
        )
        evidence["preconditions_rechecked_before"] = []

        def recheck(label: str) -> None:
            try:
                guard.check_preconditions(
                    read_json(psql, guard.PRECONDITIONS_SQL), expected_from=expected_from, **bounds
                )
            except guard.GuardError as exc:
                raise QualificationError(f"before the {label} session: {exc}") from None
            evidence["preconditions_rechecked_before"].append(label)

    # A first-command session can read nothing before its statement: the state before is its own session.
    before = run(psql, plan["before"])["before"] if opening is not None else None
    probe = (
        armed_run(psql, plan["probe"], expected_from, "probe", recheck)
        if opening is not None
        else run(psql, plan["probe"])
    )
    before, successor = before or probe["before"], probe["successor"]
    if not receipts_match(before):
        raise QualificationError("the live receipts do not equal the live digests before the probe")
    applied = probe["applied"] if first else None
    if first:
        last_seq = first[-1][0]["seq"]
        if not receipts_match(applied) or (last_seq is not None and applied["max_seq"] != last_seq):
            raise QualificationError("the predecessors applied first did not leave matching receipts and their stamp")
    measured = seals(successor)
    print("probe successor digests: " + json.dumps(measured, sort_keys=True))
    literals = successor_literals(sql)
    if probe_only:
        result = {"qualified_successor": measured, "file_literals": literals}
        if first:
            result["applied_first_seals"] = seals(applied)
        if chained:
            result["prelock"] = [list(lock) for lock in locks]
        return result
    if literals != measured:
        raise QualificationError(
            "the file's successor literals differ from the probe; set them (and the c0-migration-delivery.py and "
            "bootstrap-six-runtime-roles.py registrations) to the measured digests, then run again"
        )
    final = (
        armed_run(psql, plan["final"], expected_from, "final", recheck)
        if opening is not None
        else run(psql, plan["final"])
    )
    if opening is not None:
        evidence["extension_after_rollback"] = expected_from
    inside = final["inside"]
    if first and final.get("applied") != applied:
        raise QualificationError("the final session read a different state after the predecessors than the probe")
    after = run(psql, plan["after"])["after"]
    report = {
        "migration": migration.name,
        "measured_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "before": seals(before),
        "qualified_successor": measured,
        "after_rollback": seals(after),
        "exact_final_migration_sha256": hashlib.sha256(raw).hexdigest(),
        "final_migration_qualification_pending": False,
        "inside_transaction_receipts_match": receipts_match(inside) and seals(inside) == measured,
        "final_migration_rollback_verified": after == before,
        "native_probe_source_sha256": hashlib.sha256(plan["probe"].encode()).hexdigest(),
        "qualification_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    if first:
        report["applied_first"] = [record for record, _ in first]
        report["applied_first_seals"] = seals(applied)
    if chained:
        report["prelock"] = [list(lock) for lock in locks]
    if opening is not None:
        report["first_command"] = opening
        report["native_before_source_sha256"] = hashlib.sha256(plan["before"].encode()).hexdigest()
        report.update(evidence)
    passed = report["inside_transaction_receipts_match"] and report["final_migration_rollback_verified"]
    if reader_check:
        report["compressed_readers"] = final.get("compressed_readers")
        refusal = reader_refusal(report["compressed_readers"])
        if refusal is not None:
            raise QualificationError(refusal)
    if native_fixture is not None:
        report["native_fixture"] = final.get("native_fixture")
        report["native_fixture_sha256"] = hashlib.sha256(native_fixture.read_bytes()).hexdigest()
        passed = passed and (report["native_fixture"] or {}).get("all_passed") is True
    if not passed:
        raise QualificationError("native qualification failed: " + json.dumps(report, sort_keys=True))
    if fixture is not None:
        existing = json.loads(fixture.read_text()) if fixture.exists() else {}
        kept = {
            key: value
            for key, value in existing.items()
            if key not in OPTION_EVIDENCE and key not in FIRST_COMMAND_EVIDENCE and key not in RUN_EVIDENCE
        }
        fixture.write_text(json.dumps({**kept, **report}, indent=2) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("migration", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--probe-only", action="store_true")
    parser.add_argument(
        "--apply-first",
        type=Path,
        action="append",
        default=[],
        metavar="MIGRATION",
        help="a merged predecessor not yet applied in production; repeat in filename order",
    )
    parser.add_argument(
        "--prelock",
        action="append",
        default=[],
        metavar="RELATION",
        help="also lock this relation in ACCESS EXCLUSIVE mode up front (SQL the parser cannot see); repeatable",
    )
    parser.add_argument("--native-fixture", type=Path, help="checks run after the successor in the final session")
    first = parser.add_argument_group("first-command files (see above); unarmed, a run is a read-only dry run")
    first.add_argument("--arm-extension-update", metavar="X.Y.Z", help="arm: the file's own target version")
    first.add_argument("--expect-extension-version", metavar="X.Y.Z", help="the version the database must be at")
    first.add_argument("--verified-backup", metavar="verdify-YYYYMMDDTHHMMSSZ", help="a fresh verified pair")
    first.add_argument("--verified-backup-sha256", metavar="SHA256", help="that pair's dump SHA-256")
    first.add_argument("--max-backup-age-seconds", type=float, default=93600)
    first.add_argument("--replicas", type=int, default=0, help="streaming replicas expected (default 0)")
    first.add_argument("--max-replica-lag-seconds", type=float, default=30)
    first.add_argument("--max-transaction-seconds", type=float, default=20)
    first.add_argument("--max-client-sessions", type=int, default=40)
    first.add_argument("--paused-login", action="append", default=[], help="a login that must have no session")
    first.add_argument("--first-command-lock-timeout", default=FIRST_COMMAND_LOCK_TIMEOUT)
    first.add_argument("--first-command-statement-timeout", default=FIRST_COMMAND_STATEMENT_TIMEOUT)
    parser.add_argument(
        "--target",
        choices=("copy", "production"),
        default="copy",
        help="copy (default): the sessions run on a disposable physical copy and production gets one read-only "
        "readback; production: the sessions run on production itself (exclusive locks; the quiet window applies)",
    )
    parser.add_argument(
        "--copy-image",
        metavar="NAME@sha256:DIGEST",
        help="the database image of the copy, when the migration needs the next one (default: production's image)",
    )
    parser.add_argument(
        "--kubectl", default="kubectl", help="command prefix for the copy and the backup check Job (default: kubectl)"
    )
    parser.add_argument("--namespace", default="verdify-prod")
    parser.add_argument(
        "--psql",
        default=DEFAULT_PSQL,
        help=f"command prefix that runs psql on production (default: {DEFAULT_PSQL}); with --target copy only the "
        "readback uses it",
    )
    args = parser.parse_args(argv)
    try:
        run_on, for_the_copy = qualify, {}
        if args.target == "copy":
            run_on, for_the_copy = qualify_on_copy, {"copy_image": args.copy_image}
        elif args.copy_image is not None:
            raise QualificationError("--copy-image is for the copy: with --target production there is none")
        report = run_on(
            args.migration,
            args.fixture,
            shlex.split(args.psql),
            probe_only=args.probe_only,
            apply_first=args.apply_first,
            native_fixture=args.native_fixture,
            prelock=args.prelock,
            arm_extension_update=args.arm_extension_update,
            expect_extension_version=args.expect_extension_version,
            verified_backup=args.verified_backup,
            verified_backup_sha256=args.verified_backup_sha256,
            max_backup_age_seconds=args.max_backup_age_seconds,
            limits={
                "replicas": args.replicas,
                "max_replica_lag_seconds": args.max_replica_lag_seconds,
                "max_transaction_seconds": args.max_transaction_seconds,
                "max_client_sessions": args.max_client_sessions,
                "paused_logins": tuple(args.paused_login),
            },
            first_command_bounds=(args.first_command_lock_timeout, args.first_command_statement_timeout),
            kubectl=shlex.split(args.kubectl),
            namespace=args.namespace,
            reader_check=True,
            **for_the_copy,
        )
    except (OSError, ValueError, KeyError, QualificationError, subprocess.TimeoutExpired) as exc:
        print(f"qualification refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
