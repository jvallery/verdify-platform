"""Owning-runner C0 delivery: exact contract, atomic transition, readback.

The normal runner delegates before bootstrap when its inventory includes any
C0 migration. There is no per-file fallback and no contract-generation mode.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("c0_boundary_transition", ROOT / "scripts/c0-boundary-transition.py")
transition = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(transition)
CORE_SQL = """BEGIN READ ONLY;
SET LOCAL statement_timeout = '30s';
SELECT jsonb_build_object(
    'timescale', EXISTS(SELECT 1 FROM pg_catalog.pg_extension WHERE extname='timescaledb'),
    'timescale_version', (SELECT extversion FROM pg_catalog.pg_extension WHERE extname='timescaledb'),
    'core', to_regclass('public.climate') IS NOT NULL
        AND to_regclass('public.setpoint_changes') IS NOT NULL
        AND to_regclass('public.equipment_state') IS NOT NULL);
COMMIT;"""
LEDGER_SQL = """BEGIN READ ONLY;
SET LOCAL statement_timeout = '30s';
SELECT coalesce(jsonb_agg(jsonb_build_object('source',source,'filename',filename,
    'seq',seq,'sha256',sha256,'stamp_method',stamp_method) ORDER BY source,filename),'[]')
FROM public.schema_migrations;
COMMIT;"""
# Every migration from 249 on, in order: its file, its SHA-256 and the seals that it moves (api, ingestor, mcp), as
# scripts/qualify-migration-successor.py measured them. A seal that a migration does not name keeps its value. This
# file is the only place where a migration is registered; scripts/bootstrap-six-runtime-roles.py reads it too.
REGISTER = json.loads(Path(__file__).with_name("migration-register.json").read_text())
SHA256 = {entry["file"]: entry["sha256"] for entry in REGISTER}
FILES = {int(name[:3]): name for name in SHA256}


def seals_after(names):
    """The seals that the registered migrations of ``names`` left: each keeps the value of the last one that moved it."""
    seals = {}
    for entry in REGISTER:
        if entry["file"] in names:
            seals.update(entry.get("seals", {}))
    return seals


# First migration that drops the observed-minute column the 249 grant names (#1623).
OBSERVED_MINUTE_COLUMN_DROP_SEQ = 309
# The TimescaleDB version before 323, then the migrations that move it, in order, and the version after each.
TIMESCALE_BEFORE_323 = "2.25.2"
TIMESCALE_UPDATES = (
    (FILES[323], SHA256[FILES[323]], "2.29.2"),
    (FILES[343], SHA256[FILES[343]], "2.29.3"),
)
# Exact emergency hotfix predecessor: the 262 receipt was resealed to this
# live digest while 263 was prepared. Only a pending 263 may admit either the
# original reviewed 262 pair or this pair; mixed receipt/live values fail.
SUCCESSOR_263_HOTFIX_PREDECESSOR_MCP_DIGEST = "c6e6952976cbc27f8342ae2304fb69ecdbec682c46ed1ddaeb8b7a00894d6bd7"


class DeliveryError(ValueError):
    """A locally authored, value-free diagnostic safe for the job log."""


def require(ok, message):
    if not ok:
        raise DeliveryError(message)


def reviewed_post_254(later, files=None):
    """Admit only the reviewed, ordered receipt successors after 254."""
    successors = [name for name in later if int(name[:3]) > 254]
    reviewed = [name for name in SHA256 if int(name[:3]) > 254]
    require(successors == reviewed[: len(successors)], "unreviewed post-254 receipt successor")
    if successors:
        require(FILES[254] in later, "unreviewed post-254 receipt successor")
    if files is not None:
        for name in successors:
            require(files.get(name) == SHA256[name], f"reviewed {name[:3]} successor source drift")


def inventory(directory):
    require(directory.is_dir(), "migration directory unavailable")
    files = {}
    for path in sorted(directory.glob("*.sql")):
        require(path.is_file() and not path.is_symlink(), "migration must be a regular file")
        require(re.fullmatch(r"[0-9][a-zA-Z0-9._-]*\.sql", path.name), "invalid migration filename")
        raw = path.read_bytes()
        installed = ROOT / "db/migrations" / path.name
        require(installed.is_file() and raw == installed.read_bytes(), "inventory differs from image source")
        files[path.name] = hashlib.sha256(raw).hexdigest()
    cohort = {name: sha for name, sha in files.items() if re.match(r"24[1-7]", name)}
    require(cohort == transition.MIGRATIONS, "complete exact C0 inventory required")
    transition.checked_sources()
    return files


def load_contract(environment, *, plan):
    filename = environment.get("VERDIFY_C0_BOUNDARY_CONTRACT", "")
    pin = environment.get("VERDIFY_C0_BOUNDARY_CONTRACT_SHA256", "")
    if plan and not filename and not pin:
        return None, None
    require(filename and pin, "C0 requires a reviewed contract and independent hash pin")
    require(transition.is_hash(pin), "invalid contract hash pin")
    contract, actual = transition.boundary.read_snapshot(Path(filename))
    require(actual == pin, "contract does not match reviewed hash pin")
    transition.validate(contract)
    return contract, actual


def psql(sql, environment):
    for key in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASS"):
        require(environment.get(key), "required database binding missing")
    env = dict(environment)
    env["PGPASSWORD"] = env["DB_PASS"]
    env["PGOPTIONS"] = (
        "-c statement_timeout=15min -c lock_timeout=30s "
        "-c idle_in_transaction_session_timeout=5min -c search_path=pg_catalog,public,pg_temp"
    )
    command = [
        "psql",
        "-X",
        "-qAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        "VERBOSITY=verbose",
        "-h",
        env["DB_HOST"],
        "-p",
        env.get("DB_PORT", "5432"),
        "-U",
        env["DB_USER"],
        "-d",
        env["DB_NAME"],
    ]
    result = subprocess.run(command, input=sql, env=env, text=True, capture_output=True, timeout=1200)
    if result.returncode:
        # Server errors can contain row values, SQL context or credentials.
        # Preserve only a syntactically bounded SQLSTATE, never raw stdout/stderr.
        state = re.search(r"(?:ERROR|FATAL):\s+([A-Z0-9]{5}):", result.stderr)
        raise DeliveryError("database command refused" + (f" (SQLSTATE {state.group(1)})" if state else ""))
    return result.stdout.strip()


def resource_timescale_version(rows):
    """The TimescaleDB version the resource contract requires: the one that the newest stamped update left."""
    version = TIMESCALE_BEFORE_323
    for name, sha, after in TIMESCALE_UPDATES:
        row = rows.get(("db/migrations", "db/migrations/" + name))
        if row is not None:
            require(row.get("sha256") == sha, f"reviewed {name[:3]} successor source drift")
            version = after
    return version


def ledger_rows(environment):
    raw = psql(LEDGER_SQL, environment)
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        raise DeliveryError("invalid ledger readback") from None
    require(isinstance(rows, list), "invalid ledger readback")
    result = {}
    for row in rows:
        require(
            isinstance(row, dict) and set(row) == {"source", "filename", "seq", "sha256", "stamp_method"},
            "invalid ledger row",
        )
        require(isinstance(row["source"], str) and isinstance(row["filename"], str), "invalid ledger identity")
        key = (row["source"], row["filename"])
        require(key not in result, "duplicate ledger identity")
        result[key] = row
    return result


def verify_inventory_ledger(files, rows, *, after=False, version=transition.VERSION):
    migrations = transition.release_migrations(version)
    pending = 0
    for name, sha in files.items():
        row = rows.get(("db/migrations", "db/migrations/" + name))
        if name in migrations:
            if row is None:
                pending += 1
                require(not after, "C0 stamp missing after transaction")
            else:
                require(
                    row["sha256"] == sha and row["seq"] == int(name[:3]) and row["stamp_method"] == "runner",
                    "C0 stamp is not exact",
                )
        else:
            require(row is not None, "pending migration outside the qualified C0 bundle")
            require(
                row["sha256"] == sha or (row["sha256"] is None and row["stamp_method"] == "baseline"),
                "prior image/ledger source mismatch",
            )
    require(pending in (0, len(migrations)), "partial C0 release must not resume per-file")
    return pending


def successor_probe(contract):
    migrations = transition.release_migrations(contract["version"])
    member = (
        "source='db/migrations' AND filename IN ("
        + ",".join(transition.literal("db/migrations/" + name) for name in migrations)
        + ")"
    )
    return f"""BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL statement_timeout = '30s';
DO $c0_delivery_readback$
DECLARE v_digest text;
BEGIN
    {transition.function_guard(contract["version"])}
    {transition.ledger_shape_guard()}
    IF ({transition.ledger_digest_sql("NOT (" + member + ")")})
        IS DISTINCT FROM '{contract["predecessor_ledger_sha256"]}'
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts) <> 2 THEN
        RAISE EXCEPTION 'C0 delivery readback refuses predecessor ledger or receipt count drift';
    END IF;
    {transition.digest_guard(contract["after"], contract["after"])}
END;
$c0_delivery_readback$;
COMMIT;"""


def completed_resource_successor(files, rows, contract):
    """Admit the first post-C0 migration only after all nine exact C0 stamps."""
    if contract is None or contract["version"] != transition.RESOURCE_VERSION or FILES[249] not in files:
        return False
    migrations = transition.release_migrations(contract["version"])
    if not all(rows.get(("db/migrations", "db/migrations/" + name)) is not None for name in migrations):
        return False
    require(files[FILES[249]] == SHA256[FILES[249]], "reviewed successor source drift")
    prior = {name: sha for name, sha in files.items() if int(name[:3]) < 249}
    require(verify_inventory_ledger(prior, rows, version=contract["version"]) == 0, "C0 predecessor incomplete")
    require(
        all(rows.get(("db/migrations", "db/migrations/" + name)) is not None for name in prior),
        "pending migration outside reviewed successor",
    )
    row = rows.get(("db/migrations", "db/migrations/" + FILES[249]))
    if row is not None:
        require(
            row["sha256"] == SHA256[FILES[249]] and row["seq"] == 249 and row["stamp_method"] == "runner",
            "successor stamp is not exact",
        )
    return True


def post_249_inventory(files, rows):
    """Admit only an ordered, exact ledger prefix of ordinary successors."""
    later = {name: sha for name, sha in files.items() if int(name[:3]) >= 250}
    for name in later:
        require(re.fullmatch(r"[0-9]{3}[a-zA-Z]?-[a-zA-Z0-9._-]+\.sql", name), "invalid post-249 migration filename")
    require(
        not any(
            source == "db/migrations"
            and row["seq"] is not None
            and row["seq"] >= 250
            and filename.removeprefix("db/migrations/") not in later
            for (source, filename), row in rows.items()
        ),
        "post-249 ledger source absent from inventory",
    )
    pending = False
    for name, sha in sorted(later.items()):
        row = rows.get(("db/migrations", "db/migrations/" + name))
        if row is None:
            pending = True
            continue
        require(not pending, "post-249 ledger has an out-of-order stamp")
        require(
            row["sha256"] == sha and row["seq"] == int(name[:3]) and row["stamp_method"] == "runner",
            "post-249 stamp is not exact",
        )
    return later


def verify_post_249(contract, environment, *, later=(), hotfix_predecessor_263=False):
    """The frozen C0 after digest legitimately changes at the reviewed grant."""
    reviewed_post_254(later)
    if hotfix_predecessor_263:
        require(FILES[262] in later and FILES[263] not in later, "263 hotfix predecessor requires exact applied 262")
    migrations = transition.release_migrations(contract["version"])
    excluded = ["db/migrations/" + name for name in migrations] + ["db/migrations/" + FILES[249]]
    excluded += ["db/migrations/" + name for name in later]
    member = "source='db/migrations' AND filename IN (" + ",".join(map(transition.literal, excluded)) + ")"
    digest = psql(
        "BEGIN READ ONLY; SET LOCAL statement_timeout='30s'; "
        + transition.ledger_digest_sql("NOT (" + member + ")")
        + "; COMMIT;",
        environment,
    )
    require(digest == contract["predecessor_ledger_sha256"], "post-C0 predecessor ledger drift")
    # Later migrations may intentionally change ordinary runtime grants. The
    # exact 249 boundary is checked before the first one. Every reviewed
    # receipt successor advances both runtime digests with an exact source pin.
    sql = """BEGIN READ ONLY;
SET LOCAL statement_timeout='30s';
SELECT jsonb_build_object(
    'api', encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'), 'hex'),
    'ingestor', encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'), 'hex'),
    'api_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                    WHERE login_name='verdify_api_runtime_login'),
    'ingestor_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                         WHERE login_name='verdify_ingestor_runtime_login'),
    'receipt_count', (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts),
    'column_update', (SELECT has_column_privilege('verdify_ingestor_runtime_login', 'public.daily_summary',
                                                  a.attname::text, 'UPDATE')
                        FROM pg_attribute a
                       WHERE a.attrelid = 'public.daily_summary'::regclass
                         AND a.attname = 'climate_observed_minute_metrics' AND NOT a.attisdropped),
    'table_update', has_table_privilege('verdify_ingestor_runtime_login', 'public.daily_summary', 'UPDATE'));
COMMIT;"""
    state = json.loads(psql(sql, environment))
    seals = seals_after({FILES[249], *later})
    expected = {
        "api": seals["api"],
        "ingestor": seals["ingestor"],
        "api_receipt": seals["api"],
        "ingestor_receipt": seals["ingestor"],
        "receipt_count": 2,
        "column_update": True,
        "table_update": False,
    }
    # Migration 309 (#1623) drops daily_summary.climate_observed_minute_metrics with the
    # retired observed-minute diagnostic; from then on the 249 column grant has nothing to name.
    if any(int(name[:3]) >= OBSERVED_MINUTE_COLUMN_DROP_SEQ for name in later):
        expected["column_update"] = None
    if later and FILES[254] not in later:
        state.pop("api", None)
        state.pop("ingestor", None)
        expected.pop("api")
        expected.pop("ingestor")
    require(state == expected, "reviewed post-249 boundary is not exact")
    if FILES[259] in later:
        mcp_sql = """BEGIN READ ONLY;
SET LOCAL statement_timeout='30s';
SELECT jsonb_build_object(
    'mcp', encode(public.fn_mcp_runtime_boundary_digest(), 'hex'),
    'mcp_receipt', (SELECT encode(boundary_sha256, 'hex')
                      FROM public.mcp_runtime_boundary_receipt WHERE singleton),
    'mcp_login', (SELECT rolcanlogin AND rolinherit AND NOT rolsuper
                    FROM pg_roles WHERE rolname='verdify_mcp_runtime_login'),
    'mcp_arm_read', coalesce(has_table_privilege('verdify_mcp_runtime_login',
                        to_regclass('public.control_assignments'), 'SELECT'), false),
    'mcp_experiment_read', coalesce(has_table_privilege('verdify_mcp_runtime_login',
                        to_regclass('public.control_experiments'), 'SELECT'), false),
    'outcome_scorecard', to_regprocedure('public.fn_climate_action_daily_scorecard(date)') IS NOT NULL,
    'outcome_scorecard_exec', coalesce(has_function_privilege(
         'verdify_mcp_runtime_login',
         to_regprocedure('public.fn_climate_action_daily_scorecard(date)'), 'EXECUTE'), false),
    'outcome_band_exec', has_function_privilege('verdify_mcp_runtime_login',
         'public.fn_crop_band_value(text,text,timestamptz,text,text,text)', 'EXECUTE'),
    'outcome_season_exec', has_function_privilege('verdify_mcp_runtime_login',
         'public.fn_current_season()', 'EXECUTE'),
    'outcome_zone_exec', has_function_privilege('verdify_mcp_runtime_login',
         'public.fn_zone_vpd_targets(timestamptz)', 'EXECUTE'),
    'outcome_anchor_read', has_table_privilege('verdify_mcp_runtime_login',
         'public.crop_band_anchors', 'SELECT'),
    'outcome_profile_read', has_table_privilege('verdify_mcp_runtime_login',
         'public.crop_target_profiles', 'SELECT'));
COMMIT;"""
        mcp_state = json.loads(psql(mcp_sql, environment))
        repaired = FILES[260] in later
        acl_repaired = FILES[261] in later
        expected_mcp = seals["mcp"]
        if hotfix_predecessor_263:
            require(
                mcp_state.get("mcp")
                in {
                    seals["mcp"],
                    SUCCESSOR_263_HOTFIX_PREDECESSOR_MCP_DIGEST,
                }
                and mcp_state.get("mcp_receipt") == mcp_state.get("mcp"),
                "263 predecessor MCP boundary is not exact",
            )
            expected_mcp = mcp_state["mcp"]
        require(
            mcp_state
            == {
                "mcp": expected_mcp,
                "mcp_receipt": expected_mcp,
                "mcp_login": True,
                "mcp_arm_read": False,
                "mcp_experiment_read": False,
                "outcome_scorecard": repaired,
                "outcome_scorecard_exec": repaired,
                "outcome_band_exec": acl_repaired,
                "outcome_season_exec": acl_repaired,
                "outcome_zone_exec": acl_repaired,
                "outcome_anchor_read": acl_repaired,
                "outcome_profile_read": acl_repaired,
            },
            "reviewed MCP ordinary boundary is not exact",
        )


def run_successor_249(directory, environment, *, plan):
    runner = ROOT / "db/apply-migrations.sh"
    if not runner.is_file():
        runner = Path("/usr/local/bin/apply-migrations.sh")
    require(runner.is_file(), "ledgered successor runner missing")
    with tempfile.TemporaryDirectory(prefix="verdify-c0-successor-") as temporary:
        shutil.copyfile(directory / FILES[249], Path(temporary) / FILES[249])
        env = dict(environment, VERDIFY_MIGRATIONS_DIR=temporary)
        command = ["sh", str(runner)] + (["--plan"] if plan else [])
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=1200)
        require(result.returncode == 0, "ledgered successor runner failed")


def run_post_249(directory, later, environment, *, plan):
    if not later:
        return
    runner = ROOT / "db/apply-migrations.sh"
    if not runner.is_file():
        runner = Path("/usr/local/bin/apply-migrations.sh")
    require(runner.is_file(), "ledgered post-249 runner missing")
    with tempfile.TemporaryDirectory(prefix="verdify-post-249-") as temporary:
        for name in sorted(later):
            shutil.copyfile(directory / name, Path(temporary) / name)
        env = dict(environment, VERDIFY_MIGRATIONS_DIR=temporary)
        command = ["sh", str(runner)] + (["--plan"] if plan else [])
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=3600)
        if result.returncode != 0:
            # The log of the hook says why scripts/first-command-guard.py refused: its line names values of the
            # catalog, the cluster and the backup pair. Every other line may hold a raw database error and stays out.
            for line in result.stderr.splitlines():
                if line.startswith("first-command guard refused: "):
                    print(line, file=sys.stderr)
            # Only report a known inventory name and bounded codes, never the SQL or row data.
            detail = f"runner exit {result.returncode}"
            for line in reversed(result.stderr.splitlines()):
                failure = re.match(r"\[apply-migrations\] FATAL: ([\w.-]+\.sql)(?::| FAILED \(psql exit (\d+)\))", line)
                if failure and failure[1] in later:
                    code = f"psql exit {failure[2]}" if failure[2] else detail
                    detail = f"{failure[1]}, {code}"
                    break
            state = re.search(r"(?:ERROR|FATAL):\s+([A-Z0-9]{5}):", result.stderr)
            if state:
                detail += f", SQLSTATE {state[1]}"
            raise DeliveryError(f"ledgered post-249 runner failed ({detail})")


def deliver_resource_successor(directory, files, rows, contract, environment, *, plan):
    later = post_249_inventory(files, rows)
    reviewed_post_254(later, files)
    pending_later = [name for name in later if ("db/migrations", "db/migrations/" + name) not in rows]
    row = rows.get(("db/migrations", "db/migrations/" + FILES[249]))
    if row is not None:
        applied_later = [name for name in later if rows.get(("db/migrations", "db/migrations/" + name))]
        verify_post_249(
            contract,
            environment,
            later=applied_later,
            hotfix_predecessor_263=(FILES[262] in applied_later and FILES[263] in pending_later),
        )
        print("Post-C0 migration 249 verified.")
    else:
        psql(successor_probe(contract), environment)
        run_successor_249(directory, environment, plan=plan)
        if not plan:
            after_rows = ledger_rows(environment)
            require(completed_resource_successor(files, after_rows, contract), "successor ledger readback failed")
            require(
                after_rows.get(("db/migrations", "db/migrations/" + FILES[249])) is not None,
                "successor stamp missing after transaction",
            )
            verify_post_249(contract, environment)
            print("Post-C0 migration 249 committed with exact grant, receipts and ledger stamp.")
        else:
            print("C0 successor PLAN: reviewed migration 249; no writes.")
    if later:
        if pending_later or plan:
            run_post_249(directory, later, environment, plan=plan)
        if not plan:
            after_rows = ledger_rows(environment)
            require(len(post_249_inventory(files, after_rows)) == len(later), "post-249 inventory readback failed")
            require(
                all(after_rows.get(("db/migrations", "db/migrations/" + name)) for name in later),
                "post-249 stamp missing after runner",
            )
            verify_post_249(contract, environment, later=list(later))
            print(f"Post-C0 migrations 250+ verified: {len(later)} exact runner stamps.")
        else:
            print(f"Post-C0 successor PLAN: {len(later)} later migration(s); no writes.")


def deliver(directory, *, plan=False, environment=None):
    env = dict(os.environ if environment is None else environment)
    files = inventory(directory)
    contract, pin = load_contract(env, plan=plan)
    version = contract["version"] if contract else transition.VERSION
    migrations = transition.release_migrations(version)
    require(
        all(files.get(name) == sha for name, sha in migrations.items()),
        "complete exact selected release inventory required",
    )
    transition.checked_sources(version)
    # Preserve the entrypoint's existing core/Timescale guard after dispatch,
    # but never reach schema replay or repair when this prerequisite is missing.
    core = json.loads(psql(CORE_SQL, env))
    require(
        isinstance(core, dict) and core.get("timescale") is True and core.get("core") is True,
        "Timescale extension and existing core schema required",
    )
    rows = ledger_rows(env)
    if version == transition.RESOURCE_VERSION:
        required = resource_timescale_version(rows)
        require(core.get("timescale_version") == required, f"resource qualification requires TimescaleDB {required}")
    if completed_resource_successor(files, rows, contract):
        deliver_resource_successor(directory, files, rows, contract, env, plan=plan)
        return
    pending = verify_inventory_ledger(files, rows, version=version)
    if plan:
        bundle = "240-248" if version == transition.RESOURCE_VERSION else "241-247"
        print(f"C0 PLAN: {pending} pending; atomic bundle={bundle}; contract_supplied={contract is not None}.")
        print("Read-only inventory check only; target fingerprints, execution and deployment remain unverified.")
        return
    sql = transition.emit_sql(contract, pin)
    sql_sha = hashlib.sha256(sql.encode()).hexdigest()
    print(f"C0 atomic delivery: contract_sha256={pin}; sql_sha256={sql_sha}", flush=True)
    psql(sql, env)
    verify_inventory_ledger(files, ledger_rows(env), after=True, version=version)
    psql(successor_probe(contract), env)
    count = "nine" if version == transition.RESOURCE_VERSION else "seven"
    print(f"C0 committed state verified: {count} exact stamps and both successor receipts/catalogs.")
    print("Ordinary application sessions, Argo health and live consumer adoption require separate verification.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrations-dir", type=Path, required=True)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)
    try:
        deliver(args.migrations_dir, plan=args.plan)
    except (OSError, ValueError, TypeError, OverflowError, subprocess.TimeoutExpired) as exc:
        # Only locally authored diagnostics may be surfaced. Never echo paths,
        # subprocess arguments, contract values or raw DB errors from exceptions.
        suffix = " " + str(exc) + "." if isinstance(exc, DeliveryError) else ""
        print("C0 delivery refused or unverified; no per-file fallback." + suffix, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
