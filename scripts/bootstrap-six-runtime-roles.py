#!/usr/bin/env python3
"""Initial-only verifier bootstrap for #643; never rotate an existing verifier."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

DUTIES = ("grafana", "setpoint_server", "lab_publisher", "vision")

# The one database state that both role hooks accept: the state after this image's newest migration. The migrate hook runs
# before them, so no earlier state can hold here. Each migration and the seals that it moves are in one file, which
# scripts/c0-migration-delivery.py reads too; nothing in this file changes for a new migration.
REGISTER = json.loads(Path(__file__).with_name("migration-register.json").read_text())
SEALS = {duty: seal for entry in REGISTER for duty, seal in entry.get("seals", {}).items()}
# (number, file, SHA-256) of each migration that the runner must have stamped: those since 268, which made the roles.
LEDGER = tuple((int(e["file"][:3]), e["file"], e["sha256"]) for e in REGISTER if e["file"] >= "268")


class BootstrapError(RuntimeError):
    pass


# Linux caps one argv string at MAX_ARG_STRLEN (128 KiB), and exec fails with E2BIG
# before psql starts. The sealed state grows with each migration, so longer SQL
# goes through --file on the Job's private /tmp. psql runs --command and --file
# actions in the order given.
# bootstrap-maintenance-runtime-roles.py shares this helper.
# No command carries a credential: values stay in environment and stdin.
COMMAND_ARG_MAX_BYTES = 64 * 1024


def psql(user, password, commands, *, password_input="", transactional=False):
    # Values stay in environment/stdin. Never relay raw errors/SQL/verifiers.
    args = [
        "psql",
        "-X",
        "--no-password",
        "--quiet",
        "--tuples-only",
        "--no-align",
        "--set=ON_ERROR_STOP=1",
        "-h",
        os.environ["DB_HOST"],
        "-p",
        os.environ["DB_PORT"],
        "-d",
        os.environ["DB_NAME"],
        "-U",
        user,
    ]
    if transactional:
        args.append("--single-transaction")
    env = dict(os.environ, PGPASSWORD=password)
    with tempfile.TemporaryDirectory(prefix="bootstrap-sql-") as workdir:
        for index, command in enumerate(commands):
            if len(command.encode()) <= COMMAND_ARG_MAX_BYTES:
                args.extend(["--command", command])
                continue
            path = os.path.join(workdir, f"{index}.sql")
            with open(path, "w", encoding="utf-8") as sql_file:
                sql_file.write(command)
            args.extend(["--file", path])
        result = subprocess.run(
            args,
            input=password_input,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            check=False,
        )
    if result.returncode:
        raise BootstrapError("database bootstrap operation refused")
    return result.stdout.strip()


def ledger_row_sql(seq, filename, sha256):
    return (
        "EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' "
        f"AND seq={seq} AND filename='db/migrations/{filename}' AND sha256='{sha256}' AND stamp_method='runner')"
    )


def reader_scope_sql(function, definer):
    """The function is verdify's, with a fixed search_path and no EXECUTE for PUBLIC."""
    return (
        f"EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid={function} AND {definer}"
        " AND pg_get_userbyid(p.proowner)='verdify'"
        " AND 'search_path=pg_catalog, public, pg_temp'=ANY(p.proconfig)"
        " AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a"
        " WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))"
    )


def execute_sql(duty, function, allowed):
    return (
        f"has_function_privilege('verdify_{duty}_runtime_login',{function},'EXECUTE')"
        f" IS NOT DISTINCT FROM {str(allowed).upper()}"
    )


def native_reader_scope_sql():
    # The seals also bind this definition. Explicit capability checks prevent a grant or a raw-table shortcut from
    # becoming bootstrap authority.
    reader = "to_regprocedure('public.fn_fixed_panel_native_route_measurement(date,text)')"
    checks = [reader_scope_sql(reader, "p.prosecdef")]
    for duty in ("api", "mcp", "grafana", "ingestor", "setpoint_server", "lab_publisher", "vision"):
        checks.append(execute_sql(duty, reader, duty in ("mcp", "grafana")))
    for duty in ("api", "mcp", "ingestor", *DUTIES):
        checks.append(
            f"NOT has_table_privilege('verdify_{duty}_runtime_login','public.fixed_panel_native_events','SELECT')"
        )
    return "(" + " AND ".join(checks) + ")"


def physical_reader_scope_sql():
    reader = "to_regprocedure('public.fn_physical_crop_band_evidence(date,text)')"
    private = [
        f"to_regprocedure('public.{signature}')"
        for signature in (
            "fn_publish_physical_crop_band_evidence(jsonb,jsonb)",
            "fn_validate_physical_crop_band_diagnostic(jsonb)",
            "fn_physical_crop_band_revision_immutable()",
        )
    ]
    checks = [
        reader_scope_sql(reader, "p.prosecdef=TRUE"),
        *(reader_scope_sql(function, "p.prosecdef=FALSE") for function in private),
    ]
    for duty in ("api", "mcp", "ingestor", *DUTIES):
        login = f"verdify_{duty}_runtime_login"
        checks += [
            execute_sql(duty, reader, duty == "mcp"),
            *(execute_sql(duty, function, False) for function in private),
            f"has_table_privilege('{login}',to_regclass('public.physical_crop_band_revisions'),"
            "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') IS NOT DISTINCT FROM FALSE",
            f"has_sequence_privilege('{login}',to_regclass('public.physical_crop_band_revisions_revision_id_seq'),"
            "'USAGE,SELECT,UPDATE') IS NOT DISTINCT FROM FALSE",
        ]
    checks.append(
        "EXISTS(SELECT 1 FROM pg_class c WHERE c.oid=to_regclass('public.physical_crop_band_revisions')"
        " AND pg_get_userbyid(c.relowner)='verdify'"
        " AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a WHERE a.grantee=0))"
    )
    return "(" + " AND ".join(checks) + ")"


def seal_profile_sql(seq, digests):
    """The newest migration is seq, and each seal has its digest, computed now and in its receipt."""
    ordinary = [(f"verdify_{duty}_runtime_login", digests[duty]) for duty in ("api", "ingestor")]
    checks = [
        f"(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')={seq}",
        *(
            f"encode(public.fn_runtime_ordinary_boundary_digest('{login}'),'hex')='{digest}'"
            for login, digest in ordinary
        ),
        f"encode(public.fn_mcp_runtime_boundary_digest(),'hex')='{digests['mcp']}'",
        *(
            "EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r"
            f" WHERE r.login_name='{login}' AND r.boundary_sha256=decode('{digest}','hex'))"
            for login, digest in ordinary
        ),
        "EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt r"
        f" WHERE singleton AND r.boundary_sha256=decode('{digests['mcp']}','hex'))",
    ]
    return "(" + " AND ".join(checks) + ")"


def sealed_sql():
    """True only in the state after this image's newest migration."""
    rows = [ledger_row_sql(*row) for row in LEDGER]
    state = " AND ".join(
        [
            "(SELECT count(*)=2 FROM public.runtime_ordinary_login_attestation_receipts)",
            "(SELECT count(*)=1 FROM public.mcp_runtime_boundary_receipt)",
            "NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r"
            " WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))",
            "EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt r"
            " WHERE singleton AND r.boundary_sha256=public.fn_mcp_runtime_boundary_digest())",
            *rows[:2],
            seal_profile_sql(LEDGER[-1][0], SEALS),
            *rows[2:7],
            native_reader_scope_sql(),
            physical_reader_scope_sql(),
        ]
    )
    # One bracket for each later row. The brackets and the order mean nothing to PostgreSQL: they keep the text that
    # production has run since migration 275.
    later = rows[7:]
    return "(" * (len(later) + 1) + state + ")" + "".join(f" AND {row})" for row in later)


def identity_sql(login, duty):
    return f"""current_user=session_user AND current_user='{login}'
      AND current_setting('search_path')='{duty}, pg_catalog, public, pg_temp'
      AND NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT r.rolreplication
      AND NOT r.rolbypassrls AND r.rolcanlogin AND r.rolinherit
      AND NOT has_database_privilege(current_user,current_database(),'CREATE')
      AND NOT has_schema_privilege(current_user,'public','CREATE')
      AND (SELECT count(*) FROM pg_auth_members m WHERE m.member=r.oid)=1
      AND EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles d ON d.oid=m.roleid
        WHERE m.member=r.oid AND d.rolname='{duty}' AND NOT m.admin_option
          AND m.inherit_option AND m.set_option AND NOT d.rolcanlogin AND NOT d.rolinherit
          AND NOT d.rolsuper AND NOT d.rolcreatedb AND NOT d.rolcreaterole AND NOT d.rolreplication AND NOT d.rolbypassrls)"""


def admin_role_contract_sql():
    # Every duty login exists with its exact identity.
    checks = []
    for duty in DUTIES:
        role = "verdify_" + duty + "_runtime"
        login = role + "_login"
        common = identity_sql(login, role).split("AND NOT r.rolsuper", 1)[1]
        common = "NOT r.rolsuper" + common.replace("current_user", "r.rolname")
        config = "search_path=" + role + ", pg_catalog, public, pg_temp"
        checks.append("(r.rolname='" + login + "' AND '" + config + "'=ANY(r.rolconfig) AND " + common + ")")
    names = ",".join("'verdify_" + d + "_runtime_login'" for d in DUTIES)
    return (
        "(SELECT count(*)="
        + str(len(DUTIES))
        + " AND bool_and(COALESCE(("
        + " OR ".join(checks)
        + "),FALSE)) FROM pg_roles r WHERE r.rolname IN ("
        + names
        + "))"
    )


def bootstrap():
    if os.environ.get("DB_ADMIN_USER") != "verdify" or not os.environ.get("DB_ADMIN_PASSWORD"):
        raise BootstrapError("owner credential contract mismatch")
    credentials = {d: os.environ.get(d.upper() + "_DB_PASSWORD", "") for d in DUTIES}
    if any(not re.fullmatch("[A-Za-z0-9_-]{64}", value) for value in credentials.values()):
        raise BootstrapError("runtime credential shape mismatch")
    if len(set(credentials.values())) != len(DUTIES) or os.environ["DB_ADMIN_PASSWORD"] in credentials.values():
        raise BootstrapError("runtime credentials must be distinct from each other and owner")
    admin = os.environ["DB_ADMIN_PASSWORD"]
    if psql("verdify", admin, ["SELECT " + sealed_sql() + " AND " + admin_role_contract_sql()]) != "t":
        raise BootstrapError("immutable migration/seal prerequisite mismatch")
    names = ",".join("'verdify_" + d + "_runtime_login'" for d in DUTIES)
    state = json.loads(
        psql(
            "verdify",
            admin,
            [f"SELECT json_object_agg(rolname,rolpassword IS NULL) FROM pg_authid WHERE rolname IN ({names})"],
        )
    )
    expected = {"verdify_" + d + "_runtime_login" for d in DUTIES}
    if set(state) != expected or any(type(v) is not bool for v in state.values()):
        raise BootstrapError("exact active runtime roles required")

    # Existing verifiers must authenticate the supplied custody value before
    # anything is installed; a mismatch grants no password-change authority.
    def attest(duty):
        role = "verdify_" + duty + "_runtime"
        login = role + "_login"
        query = "SELECT " + identity_sql(login, role) + " FROM pg_roles r WHERE r.rolname=current_user"
        if psql(login, credentials[duty], [query]) != "t":
            raise BootstrapError("actual runtime login/duty attestation refused")

    for duty in DUTIES:
        if not state["verdify_" + duty + "_runtime_login"]:
            attest(duty)
    missing = [d for d in DUTIES if state["verdify_" + d + "_runtime_login"]]
    if missing:
        # Lock the shared role catalog before rechecking state. Any competing
        # verifier installation stops this transaction rather than rotating it.
        checks = " OR ".join(
            f"(SELECT rolpassword IS NULL FROM pg_authid WHERE rolname='{name}') IS DISTINCT FROM {'TRUE' if value else 'FALSE'}"
            for name, value in state.items()
        )
        guard = (
            "LOCK TABLE pg_catalog.pg_authid IN SHARE ROW EXCLUSIVE MODE; DO $guard$ BEGIN IF ("
            + sealed_sql()
            + " AND "
            + admin_role_contract_sql()
            + ") IS DISTINCT FROM TRUE OR "
            + checks
            + " THEN RAISE EXCEPTION 'bootstrap authority changed'; END IF; END $guard$; SET password_encryption='scram-sha-256';"
        )
        commands = [guard] + ["\\password verdify_" + d + "_runtime_login" for d in missing]
        secret_input = "".join(credentials[d] + "\n" + credentials[d] + "\n" for d in missing)
        psql("verdify", admin, commands, password_input=secret_input, transactional=True)
    for duty in DUTIES:
        attest(duty)
    if psql("verdify", admin, ["SELECT " + sealed_sql() + " AND " + admin_role_contract_sql()]) != "t":
        raise BootstrapError("existing ordinary seals changed")
    print(
        "[six-runtime-role-bootstrap] active logins attested; initial-only verifiers; existing ordinary seals unchanged"
    )


if __name__ == "__main__":
    try:
        bootstrap()
    except Exception:
        raise SystemExit("[six-runtime-role-bootstrap] fail-closed; credential/database detail withheld") from None
