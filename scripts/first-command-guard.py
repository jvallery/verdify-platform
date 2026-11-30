#!/usr/bin/env python3
"""Guards for a migration statement that must open its session (#1830).

TimescaleDB refuses ``ALTER EXTENSION timescaledb UPDATE`` in a session that has
loaded the old library, and every statement except BEGIN loads it (SET and SHOW
included), so the statement cannot be preceded by anything in its session. It is
also irreversible once committed. db/apply-migrations.sh (which commits it) and
scripts/qualify-migration-successor.py (which runs it in rolled-back sessions)
both refuse to send it unless every guard here passes:

- Arming. The caller names the exact target version (the runner's
  VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE, the qualifier's --arm-extension-update)
  and the version it expects to find (VERDIFY_MIGRATE_EXTENSION_FROM,
  --expect-extension-version). Unarmed, nothing is sent.
- Preconditions, read in a read-only session over the same connection settings
  before any write: the extension is at the expected version; the connection's
  lock_timeout and statement_timeout are the bounded values the statement will
  run under (they can only come from libpq startup options, because a SET would
  precede it); every streaming replica present is streaming within the lag
  bound and their number is the one expected (verdify-db runs none); no other
  client transaction is older than the bound; no lock is waiting; the number of
  other client sessions is within the bound; and no session belongs to a login
  the caller names as paused (VERDIFY_MIGRATE_PAUSED_LOGINS).
- A fresh verified backup pair, named by its stem and its dump's SHA-256: the
  pair's manifest checks, both artifacts hash to it, the dump's hash is the one
  named, and the pair is no older than the bound.
- Paused clients (VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS): each named Deployment of
  the hook's namespace is at 0 in spec, pods, ready and terminating pods (a
  missing terminating count refuses), read with
  the hook's service account before anything else.
- Inside the statement's own transaction, right after it: the extension is at
  the target version and the two timeouts are still the bounded values
  (``in_session_sql``); otherwise the transaction rolls back.

Usage by db/apply-migrations.sh (POSIX sh, so it calls this file):

    first-command-guard.py preconditions-sql
    first-command-guard.py runner-check --statement STMT --state JSON
    first-command-guard.py in-session-sql --statement STMT
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

FIRST_COMMAND_MARK = "verdify-migrate: first-command"
# The only statement a migration may declare; db/apply-migrations.sh accepts the same shape.
FIRST_COMMAND = re.compile(
    r"-- verdify-migrate: first-command (ALTER EXTENSION timescaledb UPDATE TO '([0-9]+\.[0-9]+\.[0-9]+)');\n"
)
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
STEM = re.compile(r"verdify-([0-9]{8}T[0-9]{6}Z)")
SHA256 = re.compile(r"[0-9a-f]{64}")
DURATION = re.compile(r"[1-9][0-9]*(ms|s|min|h)")

DEFAULTS = {
    "replicas": 0,
    "max_replica_lag_seconds": 30,
    "max_transaction_seconds": 20,
    "max_client_sessions": 40,
    "max_backup_age_seconds": 93600,
}

# One read-only session; each value is what a refusal names. Run with psql -X -qAt.
PRECONDITIONS_SQL = """BEGIN READ ONLY;
SELECT pg_catalog.json_build_object(
    'first_command_preconditions', true,
    'extversion', (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb'),
    'lock_timeout', pg_catalog.current_setting('lock_timeout'),
    'statement_timeout', pg_catalog.current_setting('statement_timeout'),
    'replicas', (SELECT count(*) FROM pg_catalog.pg_stat_replication),
    'replicas_not_streaming', (SELECT count(*) FROM pg_catalog.pg_stat_replication WHERE state <> 'streaming'),
    'max_replica_lag_seconds', (SELECT coalesce(max(extract(epoch FROM greatest(write_lag, flush_lag, replay_lag))), 0)
                                  FROM pg_catalog.pg_stat_replication),
    'longest_other_transaction_seconds',
        (SELECT coalesce(max(extract(epoch FROM pg_catalog.clock_timestamp() - xact_start)), 0)
           FROM pg_catalog.pg_stat_activity
          WHERE backend_type = 'client backend' AND pid <> pg_catalog.pg_backend_pid() AND xact_start IS NOT NULL),
    'lock_waits', (SELECT count(*) FROM pg_catalog.pg_locks WHERE NOT granted),
    'other_client_sessions', (SELECT count(*) FROM pg_catalog.pg_stat_activity
                               WHERE backend_type = 'client backend' AND pid <> pg_catalog.pg_backend_pid()),
    'sessions_by_login', (SELECT coalesce(pg_catalog.json_object_agg(login, sessions), '{}'::json)
                            FROM (SELECT coalesce(usename::text, '') AS login, count(*) AS sessions
                                    FROM pg_catalog.pg_stat_activity
                                   WHERE backend_type = 'client backend' AND pid <> pg_catalog.pg_backend_pid()
                                   GROUP BY 1) per_login))::text;
ROLLBACK;
"""


class GuardError(ValueError):
    """A refusal; its text names values read from the catalog or the backup, never row data."""


def first_command(sql: str) -> tuple[str, str] | None:
    """(statement, target version) a migration declares must open its session, or None."""
    if FIRST_COMMAND_MARK not in sql:
        return None
    match = FIRST_COMMAND.match(sql)
    if sql.count(FIRST_COMMAND_MARK) != 1 or match is None:
        raise GuardError("malformed first-command declaration (line 1 only, reviewed statement shape only)")
    return match.group(1), match.group(2)


def require_arming(statement: str, armed: str | None, expected_from: str | None) -> tuple[str, str]:
    """The target the caller armed must be the statement's; the version it expects to find must be named."""
    match = FIRST_COMMAND.match(f"-- {FIRST_COMMAND_MARK} {statement};\n")
    if match is None:
        raise GuardError("not a reviewed first-command statement")
    target = match.group(2)
    if not armed:
        raise GuardError(f"not armed: {statement} is sent only when armed with its target version {target}")
    if armed != target:
        raise GuardError(f"armed for {armed}, but the statement updates to {target}")
    if not expected_from or not VERSION.fullmatch(expected_from):
        raise GuardError("the extension version expected before the update must be named (X.Y.Z)")
    if expected_from == target:
        raise GuardError("the expected current version equals the target")
    return target, expected_from


def _duration_ms(text: str) -> int:
    match = DURATION.fullmatch(text or "")
    if match is None:
        raise GuardError(f"timeout {text!r} is not a positive bounded duration")
    unit = {"ms": 1, "s": 1000, "min": 60000, "h": 3600000}[match.group(1)]
    return int(text[: -len(match.group(1))]) * unit


def check_preconditions(
    state: dict,
    *,
    expected_from: str,
    lock_timeout: str,
    statement_timeout: str,
    replicas: int = DEFAULTS["replicas"],
    max_replica_lag_seconds: float = DEFAULTS["max_replica_lag_seconds"],
    max_transaction_seconds: float = DEFAULTS["max_transaction_seconds"],
    max_client_sessions: int = DEFAULTS["max_client_sessions"],
    paused_logins: tuple[str, ...] = (),
) -> None:
    """Every refusal at once, before anything writes."""
    if not isinstance(state, dict) or state.get("first_command_preconditions") is not True:
        raise GuardError("no precondition readback")
    refusals = []
    if state.get("extversion") != expected_from:
        refusals.append(f"timescaledb is {state.get('extversion')}, expected exactly {expected_from}")
    for name, want in (("lock_timeout", lock_timeout), ("statement_timeout", statement_timeout)):
        have = state.get(name)
        try:
            same = _duration_ms(have) == _duration_ms(want)
        except GuardError:
            same = False
        if not same:
            refusals.append(f"session {name} is {have!r}, expected {want!r} (set it as a libpq startup option)")
    if state.get("replicas") != replicas:
        refusals.append(f"{state.get('replicas')} streaming replicas, expected {replicas}")
    if state.get("replicas_not_streaming"):
        refusals.append(f"{state['replicas_not_streaming']} replicas are not streaming")
    if float(state.get("max_replica_lag_seconds") or 0) > max_replica_lag_seconds:
        refusals.append(f"replica lag {state['max_replica_lag_seconds']}s exceeds {max_replica_lag_seconds}s")
    if float(state.get("longest_other_transaction_seconds") or 0) > max_transaction_seconds:
        refusals.append(
            f"another transaction is {state['longest_other_transaction_seconds']}s old (limit {max_transaction_seconds}s)"
        )
    if state.get("lock_waits"):
        refusals.append(f"{state['lock_waits']} lock waits")
    if int(state.get("other_client_sessions") or 0) > max_client_sessions:
        refusals.append(f"{state['other_client_sessions']} other client sessions (limit {max_client_sessions})")
    if paused_logins:
        by_login = state.get("sessions_by_login")
        if not isinstance(by_login, dict):
            refusals.append("no per-login session count")
        else:
            for login in paused_logins:
                if by_login.get(login):
                    refusals.append(f"{by_login[login]} sessions of {login}, which must be paused")
    if refusals:
        raise GuardError("preconditions refused: " + "; ".join(refusals))


def stem_time(stem: str) -> dt.datetime:
    match = STEM.fullmatch(stem or "")
    if match is None:
        raise GuardError("the verified backup is named verdify-YYYYMMDDTHHMMSSZ")
    return dt.datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)


def check_backup_age(stem: str, max_age_seconds: float, now: dt.datetime | None = None) -> float:
    now = now or dt.datetime.now(dt.UTC)
    age = (now - stem_time(stem)).total_seconds()
    if age < -300:
        raise GuardError(f"backup {stem} is dated in the future")
    if age > max_age_seconds:
        raise GuardError(f"backup {stem} is {int(age)}s old (limit {int(max_age_seconds)}s)")
    return age


def check_backup_manifest(stem: str, manifest: str, hashes: dict[str, str], dump_sha256: str) -> None:
    """The pair's manifest, the artifacts' measured hashes and the named dump hash agree."""
    if not SHA256.fullmatch(dump_sha256 or ""):
        raise GuardError("the verified backup's dump SHA-256 must be named")
    lines = manifest.splitlines()
    if len(lines) != 3 or not re.fullmatch(r"# verdify-backup-pair-v1 database=\w+ owner=\w+", lines[0]):
        raise GuardError(f"backup {stem} has an invalid manifest")
    for line, suffix in ((lines[1], "dump"), (lines[2], "roles.sql")):
        if not re.fullmatch(rf"[0-9a-f]{{64}}  {re.escape(stem)}\.{re.escape(suffix)}", line):
            raise GuardError(f"backup {stem} has an invalid {suffix} checksum record")
        if hashes.get(suffix) != line[:64]:
            raise GuardError(f"backup {stem}.{suffix} does not match its manifest")
    if hashes["dump"] != dump_sha256:
        raise GuardError(f"backup {stem}.dump is not the dump that was named")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_backup_dir(backup_dir: Path, stem: str, dump_sha256: str, max_age_seconds: float) -> float:
    """Verify a pair on a mounted backup volume (the migrate hook's)."""
    age = check_backup_age(stem, max_age_seconds)
    paths = {suffix: backup_dir / f"{stem}.{suffix}" for suffix in ("dump", "roles.sql", "sha256")}
    for suffix, path in paths.items():
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise GuardError(f"backup {stem}.{suffix} is missing, empty or linked")
    hashes = {suffix: _sha256_file(paths[suffix]) for suffix in ("dump", "roles.sql")}
    check_backup_manifest(stem, paths["sha256"].read_text(), hashes, dump_sha256)
    return age


def in_session_sql(statement: str, lock_timeout: str, statement_timeout: str) -> str:
    """Right after the statement, in its transaction: the target version and the bounded timeouts."""
    target = first_command(f"-- {FIRST_COMMAND_MARK} {statement};\n")[1]
    for value in (lock_timeout, statement_timeout):
        _duration_ms(value)
    return f"""DO $first_command_bounds$
BEGIN
    IF (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '{target}'
        OR pg_catalog.current_setting('lock_timeout')::interval IS DISTINCT FROM '{lock_timeout}'::interval
        OR pg_catalog.current_setting('statement_timeout')::interval IS DISTINCT FROM '{statement_timeout}'::interval
    THEN RAISE EXCEPTION 'first-command statement ran outside its bounds or did not reach {target}'; END IF;
END $first_command_bounds$;
"""


def _env_number(env: dict, name: str, default: float) -> float:
    raw = env.get(name)
    if raw in (None, ""):
        return default
    try:
        return float(raw)
    except ValueError:
        raise GuardError(f"{name} must be a number") from None


LOGIN = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def runner_limits(env: dict) -> dict:
    """The precondition bounds the runner reads from its environment (the migrate hook's arming)."""
    paused = tuple(name.strip() for name in (env.get("VERDIFY_MIGRATE_PAUSED_LOGINS") or "").split(",") if name.strip())
    for name in paused:
        if not LOGIN.fullmatch(name):
            raise GuardError(f"VERDIFY_MIGRATE_PAUSED_LOGINS names an invalid login {name!r}")
    return dict(
        paused_logins=paused,
        lock_timeout=env.get("VERDIFY_MIGRATE_LOCK_TIMEOUT") or "30s",
        statement_timeout=env.get("VERDIFY_MIGRATE_STATEMENT_TIMEOUT") or "15min",
        replicas=int(_env_number(env, "VERDIFY_MIGRATE_REPLICAS", DEFAULTS["replicas"])),
        max_replica_lag_seconds=_env_number(
            env, "VERDIFY_MIGRATE_MAX_REPLICA_LAG_SECONDS", DEFAULTS["max_replica_lag_seconds"]
        ),
        max_transaction_seconds=_env_number(
            env, "VERDIFY_MIGRATE_MAX_TRANSACTION_SECONDS", DEFAULTS["max_transaction_seconds"]
        ),
        max_client_sessions=int(
            _env_number(env, "VERDIFY_MIGRATE_MAX_CLIENT_SESSIONS", DEFAULTS["max_client_sessions"])
        ),
    )


SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
DEPLOYMENT = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")


def deployment_replicas(name: str, env: dict) -> dict:
    """Read one Deployment of the hook's own namespace with its service account (get only, by name)."""
    base = env.get("VERDIFY_MIGRATE_KUBE_API") or (
        f"https://{env.get('KUBERNETES_SERVICE_HOST', '')}:{env.get('KUBERNETES_SERVICE_PORT', '443')}"
    )
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"):
        raise GuardError("the Kubernetes API is read over https only")
    account = Path(env.get("VERDIFY_MIGRATE_KUBE_ACCOUNT_DIR") or SERVICE_ACCOUNT)
    namespace = (account / "namespace").read_text().strip()
    request = urllib.request.Request(
        f"{base}/apis/apps/v1/namespaces/{namespace}/deployments/{name}",
        headers={"Authorization": "Bearer " + (account / "token").read_text().strip(), "Accept": "application/json"},
    )
    context = ssl.create_default_context(cafile=str(account / "ca.crt")) if parsed.scheme == "https" else None
    for attempt in range(3):
        # A refused connection is retried: the hook's egress policy is created just before it (wave -1).
        try:
            with urllib.request.urlopen(request, timeout=10, context=context) as response:
                body = json.load(response)
            break
        except urllib.error.HTTPError as exc:
            raise GuardError(f"cannot read Deployment {name}: HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            if attempt == 2:
                raise GuardError(f"cannot read Deployment {name}: {type(exc).__name__}") from None
            time.sleep(2)
    status = body.get("status") or {}
    return {
        "spec": (body.get("spec") or {}).get("replicas"),
        "replicas": status.get("replicas") or 0,
        "ready": status.get("readyReplicas") or 0,
        # status.replicas leaves out terminating pods, which can still hold a session for their grace period.
        # The API server reports the field (0 when none); a missing value is treated as unknown.
        "terminating": status.get("terminatingReplicas"),
    }


def check_deployments_paused(env: dict, read=deployment_replicas) -> list[str]:
    """Every Deployment named in VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS is at 0: spec, pods and ready pods."""
    names = [name.strip() for name in (env.get("VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS") or "").split(",") if name.strip()]
    refusals = []
    for name in names:
        if not DEPLOYMENT.fullmatch(name):
            raise GuardError(f"VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS names an invalid Deployment {name!r}")
        found = read(name, env)
        if found["spec"] != 0 or found["replicas"] or found["ready"] or found.get("terminating") != 0:
            refusals.append(
                f"Deployment {name} is not paused (spec {found['spec']}, pods {found['replicas']}, "
                f"ready {found['ready']}, terminating {found.get('terminating')})"
            )
    if refusals:
        raise GuardError("; ".join(refusals))
    return names


def runner_check(statement: str, state: dict, env: dict, read=deployment_replicas) -> str:
    """The runner's guards: arming, paused clients, preconditions and the mounted verified backup, from its environment."""
    target, expected_from = require_arming(
        statement, env.get("VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE"), env.get("VERDIFY_MIGRATE_EXTENSION_FROM")
    )
    paused = check_deployments_paused(env, read)
    check_preconditions(state, expected_from=expected_from, **runner_limits(env))
    backup_dir = env.get("VERDIFY_MIGRATE_BACKUP_DIR")
    stem = env.get("VERDIFY_MIGRATE_VERIFIED_BACKUP")
    if not backup_dir or not stem:
        raise GuardError("a verified backup pair must be named and its volume mounted")
    verify_backup_dir(
        Path(backup_dir),
        stem,
        env.get("VERDIFY_MIGRATE_VERIFIED_BACKUP_SHA256", ""),
        _env_number(env, "VERDIFY_MIGRATE_BACKUP_MAX_AGE_SECONDS", DEFAULTS["max_backup_age_seconds"]),
    )
    paused_text = f"; {', '.join(paused)} at 0" if paused else ""
    return f"armed {target} from {expected_from}{paused_text}; preconditions passed; backup {stem} verified"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preconditions-sql")
    check = sub.add_parser("runner-check")
    check.add_argument("--statement", required=True)
    check.add_argument("--state", required=True)
    session = sub.add_parser("in-session-sql")
    session.add_argument("--statement", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "preconditions-sql":
            sys.stdout.write(PRECONDITIONS_SQL)
        elif args.command == "runner-check":
            try:
                state = json.loads(args.state)
            except ValueError:
                raise GuardError("no precondition readback") from None
            print(runner_check(args.statement, state, dict(os.environ)))
        else:
            sys.stdout.write(
                in_session_sql(
                    args.statement,
                    os.environ.get("VERDIFY_MIGRATE_LOCK_TIMEOUT") or "30s",
                    os.environ.get("VERDIFY_MIGRATE_STATEMENT_TIMEOUT") or "15min",
                )
            )
    except (GuardError, OSError) as exc:
        print(f"first-command guard refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
