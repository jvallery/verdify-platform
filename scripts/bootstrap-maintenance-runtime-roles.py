#!/usr/bin/env python3
"""Initial-only custody for the fixed #643 maintenance duty, the logins of the metrics exporter and of the two backup jobs
and, when its Secret holds a value, the dashboard login (#1143): set a password only while it is NULL, attest as the
login, and refuse a mismatch. Nothing rotates."""

from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "ordinary_bootstrap", Path(__file__).with_name("bootstrap-six-runtime-roles.py")
)
_ordinary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ordinary)
BootstrapError = _ordinary.BootstrapError
psql = _ordinary.psql
DUTIES = ("matview_refresh",)
# The exporter's login (337) has pg_monitor and nothing else: no duty role, no schema and no attestation function.
EXPORTER_DUTY = "db_exporter"
# The logins of the nightly dump and of the daily base backup (347): the built-in roles and server functions that
# pg_dump and barman-cloud-backup need, and nothing else.
BACKUP_DUTIES = {
    "db_dump": (
        ("pg_read_all_data",),
        (
            "_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])",
            "_timescaledb_functions.bloom1_hash(anyelement)",
        ),
    ),
    "db_base_backup": (
        ("pg_read_all_settings", "pg_read_all_stats"),
        (
            "pg_catalog.pg_backup_start(text,boolean)",
            "pg_catalog.pg_backup_stop(boolean)",
            "pg_catalog.pg_create_restore_point(text)",
            "pg_catalog.pg_switch_wal()",
        ),
    ),
}
# Exact bodies are bound from migration 276, the attestation from 346. No arbitrary role/function argument.
FUNCTIONS = {
    "verdify_matview_refresh_runtime.fn_attest_login()": (
        "d5298856d08493f19bb199572d9034ec60359ab8bebe1c646e319a35ea95d48c",
        False,
    ),
    "verdify_matview_refresh_runtime.fn_refresh_mv_band_curve()": (
        "ece76e4b881969b892cabcabc6bceefae9a640645174f740d0e6102ef2b42c44",
        True,
    ),
    "verdify_matview_refresh_runtime.fn_refresh_mv_equipment_runtime_daily()": (
        "3551187d0a5e4d5bcc35ab98a91e86e0ba4381509e96058393b47b4e2ca7697e",
        True,
    ),
    "verdify_matview_refresh_runtime.fn_refresh_mv_daily_kpi()": (
        "1fd126a9c6bc31b84bb5de0b5bb3faff10a02fa436f7abb0f592c2bedc7aebbd",
        True,
    ),
}
# Optional: a missing or empty DASHBOARD_DB_PASSWORD skips this duty; any other value gets the same custody. Its exact
# attestation body is bound from migration 346.
DASHBOARD_DUTY = "dashboard"
DASHBOARD_FUNCTION = (
    "verdify_dashboard_runtime.fn_attest_login()",
    "8ca3a0cd5d5ee5e36e084496992cd318e17c65d9acc69a933499b23d1da90047",
    False,
)


def duty_checks(duty):
    role = "verdify_" + duty + "_runtime"
    login = role + "_login"
    common = _ordinary.identity_sql(login, role).split("AND NOT r.rolsuper", 1)[1]
    common = "NOT r.rolsuper" + common.replace("current_user", "r.rolname")
    return [
        "EXISTS(SELECT 1 FROM pg_roles r WHERE r.rolname='"
        + login
        + "' AND "
        + common
        + " AND 'search_path="
        + role
        + ", pg_catalog, public, pg_temp'=ANY(r.rolconfig))",
        "NOT has_schema_privilege('" + login + "','" + role + "','CREATE')",
        "(SELECT count(*)=0 FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname='" + role + "'))",
        "(SELECT count(*)=1 FROM pg_auth_members WHERE roleid=(SELECT oid FROM pg_roles WHERE rolname='" + role + "'))",
        "NOT EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner IN (SELECT oid FROM pg_roles WHERE rolname IN ('"
        + role
        + "','"
        + login
        + "')))",
        "NOT EXISTS(SELECT 1 FROM pg_class WHERE relowner IN (SELECT oid FROM pg_roles WHERE rolname IN ('"
        + role
        + "','"
        + login
        + "')))",
        "NOT EXISTS(SELECT 1 FROM pg_proc WHERE proowner IN (SELECT oid FROM pg_roles WHERE rolname IN ('"
        + role
        + "','"
        + login
        + "')))",
    ]


def function_check(signature, body_sha, definer):
    role = signature.split(".")[0]
    return (
        "EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid=to_regprocedure('"
        + signature
        + "')"
        + " AND pg_get_userbyid(p.proowner)='verdify' AND p.prosecdef="
        + str(definer).upper()
        + " AND 'search_path=pg_catalog, public, pg_temp'=ANY(p.proconfig)"
        + " AND encode(sha256(convert_to(p.prosrc,'UTF8')),'hex')='"
        + body_sha
        + "'"
        + " AND has_function_privilege('"
        + role
        + "',p.oid,'EXECUTE')"
        + " AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a"
        + " WHERE a.grantee NOT IN (p.proowner,(SELECT oid FROM pg_roles WHERE rolname='"
        + role
        + "'))))"
    )


def exporter_sql():
    """The exporter's login has one membership, pg_monitor without the admin option, and no other right or object."""
    return (
        "EXISTS(SELECT 1 FROM pg_roles r WHERE r.rolname='verdify_" + EXPORTER_DUTY + "_runtime_login'"
        " AND r.rolcanlogin AND NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT r.rolreplication"
        " AND NOT r.rolbypassrls AND pg_has_role(r.oid,'pg_monitor','USAGE')"
        " AND (SELECT count(*)=1 AND NOT bool_or(m.admin_option) FROM pg_auth_members m WHERE m.member=r.oid)"
        " AND NOT EXISTS(SELECT 1 FROM pg_shdepend d WHERE d.refclassid='pg_authid'::regclass AND d.refobjid=r.oid))"
    )


def backup_sql(duty):
    """A backup login has exactly its built-in roles, without the admin option, and may call exactly its functions."""
    roles, functions = BACKUP_DUTIES[duty]
    names = ",".join("'" + name + "'" for name in sorted(roles))
    procedures = ",".join("'" + name + "'::regprocedure::oid" for name in functions)
    others = "d.dbid IN (0,(SELECT oid FROM pg_database WHERE datname=current_database()))"
    if functions:
        others += (
            " AND NOT (d.deptype='a' AND d.classid='pg_proc'::regclass AND d.objid=ANY(ARRAY[" + procedures + "]))"
        )
    return (
        "EXISTS(SELECT 1 FROM pg_roles r WHERE r.rolname='verdify_" + duty + "_runtime_login'"
        " AND r.rolcanlogin AND NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT r.rolreplication"
        " AND NOT r.rolbypassrls"
        " AND (SELECT array_agg(g.rolname::text ORDER BY g.rolname)=ARRAY[" + names + "] AND bool_and(m.inherit_option)"
        " AND NOT bool_or(m.admin_option)"
        " FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid WHERE m.member=r.oid)"
        + "".join(" AND has_function_privilege(r.oid,'" + name + "','EXECUTE')" for name in functions)
        + " AND NOT EXISTS(SELECT 1 FROM pg_shdepend d WHERE d.refclassid='pg_authid'::regclass AND d.refobjid=r.oid"
        + " AND "
        + others
        + "))"
    )


def contract_sql():
    checks = [_ordinary.sealed_sql(), exporter_sql(), *(backup_sql(duty) for duty in BACKUP_DUTIES)]
    for duty in DUTIES:
        login = "verdify_" + duty + "_runtime_login"
        checks.extend(duty_checks(duty))
        for table in ("alert_log", "climate"):
            checks.extend(
                [
                    "NOT has_table_privilege('"
                    + login
                    + "','public."
                    + table
                    + "','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')",
                    "NOT has_any_column_privilege('"
                    + login
                    + "','public."
                    + table
                    + "','SELECT,INSERT,UPDATE,REFERENCES')",
                ]
            )
    for signature, (body_sha, definer) in FUNCTIONS.items():
        checks.append(function_check(signature, body_sha, definer))
    return "(" + " AND ".join(checks) + ")"


def dashboard_contract_sql():
    # fn_attest_login(), bound by its body, checks the login's guardrails and denials when the login attests.
    return "(" + " AND ".join([*duty_checks(DASHBOARD_DUTY), function_check(*DASHBOARD_FUNCTION)]) + ")"


def bootstrap():
    admin = os.environ.get("DB_ADMIN_PASSWORD", "")
    if os.environ.get("DB_ADMIN_USER") != "verdify" or not os.environ.get("DB_NAME") or not admin:
        raise BootstrapError("owner/configured database custody required")
    credentials = {d: os.environ.get(d.upper() + "_DB_PASSWORD", "") for d in (*DUTIES, EXPORTER_DUTY, *BACKUP_DUTIES)}
    dashboard = os.environ.get(DASHBOARD_DUTY.upper() + "_DB_PASSWORD", "")
    if dashboard:
        credentials[DASHBOARD_DUTY] = dashboard
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{64}", v) for v in credentials.values()):
        raise BootstrapError("credential shape refused")
    if len(set(credentials.values())) != len(credentials) or admin in credentials.values():
        raise BootstrapError("distinct bounded custody required")
    guard = contract_sql()
    if dashboard:
        guard = "(" + guard + " AND " + dashboard_contract_sql() + ")"
    if psql("verdify", admin, ["SELECT " + guard]) != "t":
        raise BootstrapError("exact migration/role/function contract refused")
    names = ",".join("'verdify_" + d + "_runtime_login'" for d in credentials)
    state = json.loads(
        psql(
            "verdify",
            admin,
            ["SELECT json_object_agg(rolname,rolpassword IS NULL) FROM pg_authid WHERE rolname IN (" + names + ")"],
        )
    )
    if (
        not isinstance(state, dict)
        or set(state) != {"verdify_" + d + "_runtime_login" for d in credentials}
        or any(type(v) is not bool for v in state.values())
    ):
        raise BootstrapError("exact role states required")

    def attest(duty):
        role = "verdify_" + duty + "_runtime"
        if duty == EXPORTER_DUTY:
            check = exporter_sql()
        elif duty in BACKUP_DUTIES:
            check = backup_sql(duty)
        else:
            check = role + ".fn_attest_login()"
        if psql(role + "_login", credentials[duty], ["SELECT " + check]) != "t":
            raise BootstrapError("actual bounded login attestation refused")

    for duty in credentials:
        if not state["verdify_" + duty + "_runtime_login"]:
            attest(duty)  # A mismatched existing credential grants no rotation.
    missing = [d for d in credentials if state["verdify_" + d + "_runtime_login"]]
    if missing:
        unchanged = " AND ".join(
            "(SELECT rolpassword IS NULL FROM pg_authid WHERE rolname='"
            + name
            + "') IS NOT DISTINCT FROM "
            + str(value).upper()
            for name, value in state.items()
        )
        # No verifier-bearing utility/query/parameter retention, including an
        # overriding pgAudit setting. All values stay in private stdin/env.
        logging = (
            "SET statement_timeout='30s'; SET lock_timeout='5s';"
            "SET log_statement='none'; SET log_min_error_statement='panic';"
            "SET log_min_duration_statement=-1; SET log_duration=off;"
            "SET log_parameter_max_length=0; SET log_parameter_max_length_on_error=0;"
            "SET log_statement_stats=off; SET pg_stat_statements.track_utility=off;"
        )
        locked = (
            logging
            + "LOCK TABLE pg_catalog.pg_authid IN SHARE ROW EXCLUSIVE MODE; DO $guard$ BEGIN IF ("
            + guard
            + " AND "
            + unchanged
            + ") IS DISTINCT FROM TRUE"
            + " OR coalesce(nullif(current_setting('pgaudit.log',true),''),'none')<>'none'"
            + " THEN RAISE EXCEPTION 'maintenance custody changed or audit retention overrides'; END IF; END $guard$;"
            + "SET password_encryption='scram-sha-256';"
        )
        psql(
            "verdify",
            admin,
            [locked] + ["\\password verdify_" + d + "_runtime_login" for d in missing],
            password_input="".join(credentials[d] + "\n" + credentials[d] + "\n" for d in missing),
            transactional=True,
        )
    for duty in credentials:
        attest(duty)
    if psql("verdify", admin, ["SELECT " + guard]) != "t":
        raise BootstrapError("ending maintenance contract changed")
    print(
        f"[maintenance-runtime-bootstrap] {len(credentials)} exact logins attested; initial-only custody; "
        "prior seals unchanged"
    )
    if not dashboard:
        print("[maintenance-runtime-bootstrap] dashboard duty skipped: no DASHBOARD_DB_PASSWORD value")


if __name__ == "__main__":
    try:
        bootstrap()
    except Exception:
        raise SystemExit("[maintenance-runtime-bootstrap] fail-closed; credential/database detail withheld") from None
