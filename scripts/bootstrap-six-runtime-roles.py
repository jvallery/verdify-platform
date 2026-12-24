#!/usr/bin/env python3
"""Initial-only verifier bootstrap for #643; never rotate an existing verifier."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile

DUTIES = ("grafana", "setpoint_server", "lab_publisher", "vision")
PREDECESSORS = {
    "api": "ad619765f93959500d7ed438f90000ceaf614b2f744553d4a4e269a7b15103d3",
    "ingestor": "8bf588e5381e236f68aabc6672f61d982321a444f418973089d6a10a5a1efcf6",
    "mcp": "81836c70a76578da82b77899da5d1cafee4597ea819e35ee68a3fd6cf669fa45",
}
MIGRATION_SHA = "aed9c4e562ff0420e315d14211224d1fff6469b9e0d2a541aedbc0bc562447e0"

OPS_MIGRATION_SHA = "672d1afa92e37f243d5893fbd57cd2b84e86ea19c1c79d3975c04dfd39663532"

# A bootstrap accepts only catalog/source profiles qualified together. Unknown
# or intermediate migration states never inherit authority from a receipt.
SUCCESSOR_273 = {
    "api": "aef9e39647d84c313d76795f15b382eb5ebccb5828eecac83e73cbb97002e10e",
    "ingestor": "98e59209b41ba7a445150fde66be889bdc98689c43c80aa8bc5d0c3f7a677ef7",
    "mcp": "79e5bd322c1b9c60104c26b82b3d302d89fda26366031f7871f697f3c97ccf4b",
}
SUCCESSOR_MIGRATIONS = (
    (271, "271-legacy-band-trace-deprecation.sql", "8ddc650184a178b59102c46a6cf1c6b706578ce08d6680294a425694397f7642"),
    (
        272,
        "272-current-climate-scorecard-snapshot.sql",
        "ca2e6cd2ae157aa6ebdda58964fc3eb52cbdde70d7c69f158fa0eef6294d19aa",
    ),
    (
        273,
        "273-native-route-measurement-reader.sql",
        "a0e4fe7bea3d27ea0d4218c5d423707e19b821e2684d5884c1280b03f78df76a",
    ),
)

SUCCESSOR_274 = {
    "api": "67bb961f69e72f8d59f8d38dce96201682b1fb8fb40d423071c987b075cf994e",
    "ingestor": "126f95dc75242a126579331fadf711f0c1e8e408d20ec7cd94e3d1e27a0dcf75",
    "mcp": "7083e4d43044e7f2b0150b58fa3cc8cc45c599a68b1f3cafaf9242e0f0f79e68",
}
PHYSICAL_MIGRATION = (
    274,
    "274-qualified-physical-crop-band-publication.sql",
    "0b939df1a79e3ce71835e59aedb5d1898805cd43cae72b79fa905f77067a8e4f",
)


SUCCESSOR_275 = {
    "api": "5091627a4dfd40c679ed4e2c0729cde507f705ab9c45c1e2eb82b42d29634bba",
    "ingestor": "8690d5fc25a742cdd4abbbb940b0f000f708ef567e5ff301fbfd3d27f449a743",
    "mcp": SUCCESSOR_274["mcp"],
}
LIGHTING_MIGRATION = (
    275,
    "275-lighting-minutes-policy-bounded-jit.sql",
    "f4f8da110236461680f41770bad766a7e28b1a6db1982ecc632e93930a375dc4",
)


class BootstrapError(RuntimeError):
    pass


# Linux caps one argv string at MAX_ARG_STRLEN (128 KiB), and exec fails with E2BIG
# before psql starts. The sealed profile grows with each migration, so longer SQL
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


def native_reader_scope_sql():
    # The protected catalog seals also bind this definition. Explicit capability
    # checks prevent a grant or raw-table shortcut from becoming bootstrap authority.
    reader = "to_regprocedure('public.fn_fixed_panel_native_route_measurement(date,text)')"
    permissions = [
        f"has_function_privilege('verdify_{d}_runtime_login',{reader},'EXECUTE') IS NOT DISTINCT FROM {str(allowed).upper()}"
        for d, allowed in (
            ("api", True),
            ("mcp", True),
            ("grafana", True),
            ("ingestor", False),
            ("setpoint_server", False),
            ("lab_publisher", False),
            ("vision", False),
        )
    ]
    no_raw_reads = [
        f"NOT has_table_privilege('verdify_{d}_runtime_login','public.fixed_panel_native_events','SELECT')"
        for d in ("api", "mcp", "ingestor", *DUTIES)
    ]
    properties = (
        "EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid="
        + reader
        + " AND p.prosecdef AND pg_get_userbyid(p.proowner)='verdify' "
        + "AND 'search_path=pg_catalog, public, pg_temp'=ANY(p.proconfig) "
        + "AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a "
        + "WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))"
    )
    return "(" + " AND ".join([properties, *permissions, *no_raw_reads]) + ")"


def seal_profile_sql(seq, digests):
    expressions = [
        f"(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')={seq}",
        *[
            f"encode(public.fn_runtime_ordinary_boundary_digest('verdify_{d}_runtime_login'),'hex')='{digests[d]}'"
            for d in ("api", "ingestor")
        ],
        f"encode(public.fn_mcp_runtime_boundary_digest(),'hex')='{digests['mcp']}'",
        *[
            "EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r WHERE r.login_name='verdify_"
            + d
            + "_runtime_login' AND r.boundary_sha256=decode('"
            + digests[d]
            + "','hex'))"
            for d in ("api", "ingestor")
        ],
        "EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt r WHERE singleton "
        + "AND r.boundary_sha256=decode('"
        + digests["mcp"]
        + "','hex'))",
    ]
    return "(" + " AND ".join(expressions) + ")"


def sealed_sql_270_273():
    expressions = [
        "(SELECT count(*)=2 FROM public.runtime_ordinary_login_attestation_receipts)",
        "(SELECT count(*)=1 FROM public.mcp_runtime_boundary_receipt)",
        "NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))",
        "EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt r WHERE singleton AND r.boundary_sha256=public.fn_mcp_runtime_boundary_digest())",
        ledger_row_sql(268, "268-six-runtime-workload-role-boundaries.sql", MIGRATION_SHA),
        ledger_row_sql(270, "270-facility-safe-ops-projection.sql", OPS_MIGRATION_SHA),
    ]
    current = seal_profile_sql(270, PREDECESSORS)
    successor = (
        "("
        + " AND ".join(
            [
                seal_profile_sql(273, SUCCESSOR_273),
                *(ledger_row_sql(*migration) for migration in SUCCESSOR_MIGRATIONS),
                native_reader_scope_sql(),
            ]
        )
        + ")"
    )
    expressions.append("(" + current + " OR " + successor + ")")
    return " AND ".join(expressions)


def physical_reader_scope_sql():
    reader = "to_regprocedure('public.fn_physical_crop_band_evidence(date,text)')"
    private_functions = (
        "fn_publish_physical_crop_band_evidence(jsonb,jsonb)",
        "fn_validate_physical_crop_band_diagnostic(jsonb)",
        "fn_physical_crop_band_revision_immutable()",
    )
    checks = []
    for signature, definer in (
        ("fn_physical_crop_band_evidence(date,text)", True),
        *((name, False) for name in private_functions),
    ):
        function = "to_regprocedure('public." + signature + "')"
        checks.append(
            "EXISTS(SELECT 1 FROM pg_proc p WHERE p.oid="
            + function
            + " AND p.prosecdef="
            + str(definer).upper()
            + " AND pg_get_userbyid(p.proowner)='verdify'"
            + " AND 'search_path=pg_catalog, public, pg_temp'=ANY(p.proconfig)"
            + " AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a"
            + " WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))"
        )
    for duty in ("api", "mcp", "ingestor", *DUTIES):
        login = "verdify_" + duty + "_runtime_login"
        duty_checks = [
            "has_function_privilege('"
            + login
            + "',"
            + reader
            + ",'EXECUTE') IS NOT DISTINCT FROM "
            + str(duty in ("api", "mcp")).upper()
        ]
        for signature in private_functions:
            duty_checks.append(
                "has_function_privilege('"
                + login
                + "',to_regprocedure('public."
                + signature
                + "'),'EXECUTE') IS NOT DISTINCT FROM FALSE"
            )
        duty_checks.append(
            "has_table_privilege('"
            + login
            + "',to_regclass('public.physical_crop_band_revisions'),"
            + "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') IS NOT DISTINCT FROM FALSE"
        )
        duty_checks.append(
            "has_sequence_privilege('"
            + login
            + "',to_regclass('public.physical_crop_band_revisions_revision_id_seq'),"
            + "'USAGE,SELECT,UPDATE') IS NOT DISTINCT FROM FALSE"
        )
        checks.extend(duty_checks)
    checks.append(
        "EXISTS(SELECT 1 FROM pg_class c WHERE c.oid=to_regclass('public.physical_crop_band_revisions')"
        + " AND pg_get_userbyid(c.relowner)='verdify'"
        + " AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a WHERE a.grantee=0))"
    )
    return "(" + " AND ".join(checks) + ")"


def sealed_sql_270_274():
    # Preserve the independently qualified predecessor expression byte-for-byte.
    # The new profile correlates exact catalog seals, ledger bytes and authority.
    successor = [
        "(SELECT count(*)=2 FROM public.runtime_ordinary_login_attestation_receipts)",
        "(SELECT count(*)=1 FROM public.mcp_runtime_boundary_receipt)",
        "NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))",
        "EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt r WHERE singleton AND r.boundary_sha256=public.fn_mcp_runtime_boundary_digest())",
        ledger_row_sql(268, "268-six-runtime-workload-role-boundaries.sql", MIGRATION_SHA),
        ledger_row_sql(270, "270-facility-safe-ops-projection.sql", OPS_MIGRATION_SHA),
        seal_profile_sql(274, SUCCESSOR_274),
        *(ledger_row_sql(*migration) for migration in SUCCESSOR_MIGRATIONS),
        ledger_row_sql(*PHYSICAL_MIGRATION),
        native_reader_scope_sql(),
        physical_reader_scope_sql(),
    ]
    return "((" + sealed_sql_270_273() + ") OR (" + " AND ".join(successor) + "))"


def sealed_sql_275():
    # Explicitly qualified successor only; never infer authority from later rows.
    expressions = [
        "(SELECT count(*)=2 FROM public.runtime_ordinary_login_attestation_receipts)",
        "(SELECT count(*)=1 FROM public.mcp_runtime_boundary_receipt)",
        "NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))",
        "EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt r WHERE singleton AND r.boundary_sha256=public.fn_mcp_runtime_boundary_digest())",
        ledger_row_sql(268, "268-six-runtime-workload-role-boundaries.sql", MIGRATION_SHA),
        ledger_row_sql(270, "270-facility-safe-ops-projection.sql", OPS_MIGRATION_SHA),
        seal_profile_sql(275, SUCCESSOR_275),
        *(ledger_row_sql(*migration) for migration in SUCCESSOR_MIGRATIONS),
        ledger_row_sql(*PHYSICAL_MIGRATION),
        ledger_row_sql(*LIGHTING_MIGRATION),
        native_reader_scope_sql(),
        physical_reader_scope_sql(),
    ]
    return "(" + " AND ".join(expressions) + ")"


MAINTENANCE_MIGRATION = (
    276,
    "276-ordinary-maintenance-runtime-boundaries.sql",
    "7509d3f84e64c92ef0539be15c3a64c4fb60f9f84bb2e053b4246d9ae4331764",
)


def sealed_sql_276():
    # No prior role, function, receipt or grant changes: only exact new private
    # maintenance duties. Keep every275 predicate; bind the explicit276 ledger.
    predecessor = sealed_sql_275()
    current = seal_profile_sql(275, SUCCESSOR_275)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(276, SUCCESSOR_275), 1)
        + " AND "
        + ledger_row_sql(*MAINTENANCE_MIGRATION)
        + ")"
    )


SUCCESSOR_277 = {
    "api": SUCCESSOR_275["api"],
    "ingestor": SUCCESSOR_275["ingestor"],
    "mcp": "1cd20508c9196bf9758d7df40ae699e6b83aefccb91a4c5242492f7993f6eb02",
}
GETTER_MIGRATION = (
    277,
    "277-realized-solar-night-readback-timeline.sql",
    "a8a0bc063bd655d2e96dd3d424768169edb4ea714c7a1b51dca2b41cc39b29a1",
)


def sealed_sql_277():
    # Preserve the qualified276 expression. Admit only the measured getter
    # successor with its exact ledger row, three seals and existing authority.
    predecessor = sealed_sql_276()
    current = seal_profile_sql(276, SUCCESSOR_275)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(277, SUCCESSOR_277), 1)
        + " AND "
        + ledger_row_sql(*GETTER_MIGRATION)
        + ")"
    )


GRAFANA_TIMEOUT_MIGRATION = (
    278,
    "278-grafana-public-saved-query-bounds.sql",
    "3ba5b19da2695d6656cfd5174dac0028eba917738f5498b83af0914ec5d86312",
)


def sealed_sql_278():
    # Keep every277 authority predicate, bind the exact278 runner stamp, and
    # retain all three natively measured seals. Only Grafana role defaults change.
    predecessor = sealed_sql_277()
    current = seal_profile_sql(277, SUCCESSOR_277)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(278, SUCCESSOR_277), 1)
        + " AND "
        + ledger_row_sql(*GRAFANA_TIMEOUT_MIGRATION)
        + ")"
    )


SOURCE_CLOCK_MIGRATION = (
    279,
    "279-authentic-meter-source-clock-consumers.sql",
    "e610493bc9c8b9ec376b520e0c304f7bbd9f4d73d6d98e765e54408758eb3114",
)
SUCCESSOR_279 = {
    "api": "9904555fb62c32503b99cd3cd447c4412afd0451782d7216cf7a21557339357e",
    "ingestor": "0e03e19dd7ceaf65c54e14d8fa38dacffa8472e2173d0d7f41a6a03ea758d8f7",
    "mcp": "1cd20508c9196bf9758d7df40ae699e6b83aefccb91a4c5242492f7993f6eb02",
}


def sealed_sql_279():
    predecessor = sealed_sql_278()
    current = seal_profile_sql(278, SUCCESSOR_277)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(279, SUCCESSOR_279), 1)
        + " AND "
        + ledger_row_sql(*SOURCE_CLOCK_MIGRATION)
        + ")"
    )


DESIRED_STATE_MIGRATION = (
    280,
    "280-desired-state-activity-log.sql",
    "44531a0c3a9ddd48f64ce639f9f9f1c2d0f948960ba65a68943d5947881b8bfe",
)
SUCCESSOR_280 = {
    "api": "af3647c841270c17097fd00c5d27d8dd6b46413a15838f08fd5b6cbbcda343d7",
    "ingestor": "4697e11eb2e66a73f727304df3419d3dd4635199bc346ba5e62cfe2f2a194103",
    "mcp": "685212a93b79c980c422db5baacb8f61309af392a9a7a8e9a46baf8e55fde291",
}


def sealed_sql_280():
    # Keep every279 predicate and bind the exact280 runner stamp with the three
    # natively qualified seals its desired-state and activity-log grants move.
    predecessor = sealed_sql_279()
    current = seal_profile_sql(279, SUCCESSOR_279)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(280, SUCCESSOR_280), 1)
        + " AND "
        + ledger_row_sql(*DESIRED_STATE_MIGRATION)
        + ")"
    )


IRRIGATION_MINUTES_MIGRATION = (
    281,
    "281-irrigation-minutes-by-zone.sql",
    "45a6d18db74d6ae5f3744049b77a91f9fc243a099483949eb369a6a0e8d2f3f8",
)
SUCCESSOR_281 = {
    "api": "aa226e5fb29a9aa0548c597ef718236d0d83737cb23c322920977a9655958dc7",
    "ingestor": "2449cf2fc05464a4deedb5f78de6da6d3208c870dd9f841133d3c8fe5f0513db",
    "mcp": "9cb30130e47e95af13af14f2fc08c89e2422e89e14bd3b448e4448849ab194b3",
}


def sealed_sql_281():
    # Keep every 280 predicate and bind the exact 281 runner stamp with the three
    # seals its minutes-by-zone view and reader grants move.
    predecessor = sealed_sql_280()
    current = seal_profile_sql(280, SUCCESSOR_280)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(281, SUCCESSOR_281), 1)
        + " AND "
        + ledger_row_sql(*IRRIGATION_MINUTES_MIGRATION)
        + ")"
    )


DASHBOARD_LOGIN_MIGRATION = (
    282,
    "282-dashboard-runtime-login.sql",
    "b58f0df3b66f79dc968aee502d41b4860e269285c5369dc0a06273c44908377a",
)
# 282 grants only on the objects it creates, so it moves no seal: its profile is
# 281's qualified successor, as 276 kept 275's. The rolled-back native
# qualification, with 280 and 281 applied first, measures it.
SUCCESSOR_282 = SUCCESSOR_281


def sealed_sql_282():
    # Keep every 281 predicate and bind the exact 282 runner stamp; the dashboard
    # duty, its schema and its sessions table change no seal.
    predecessor = sealed_sql_281()
    current = seal_profile_sql(281, SUCCESSOR_281)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(282, SUCCESSOR_282), 1)
        + " AND "
        + ledger_row_sql(*DASHBOARD_LOGIN_MIGRATION)
        + ")"
    )


IRRIGATION_TABLES_MIGRATION = (
    283,
    "283-irrigation-tables.sql",
    "0b07a5042edc29cb90da4c800da6514e47517240d765c0da0217b68cc7fe92c2",
)
# 283's grants reach 282's dashboard duty on relations the ingestor reads, so its
# ordinary seals hash that duty's production OID; the rolled-back native
# qualification, run once 282 is applied, measures all three.
SUCCESSOR_283 = {
    "api": "030df35ca3b0bc8b94de5f394f96c2292674b2df58aea2d46990c53ad3bd1ad7",
    "ingestor": "c03d427cbbf327c8843496c744d718e1fca70c1e6d98963022ac87e308954096",
    "mcp": "6cab4f0f09eef201254ba2ea858f514c9476f0a58954ed09762320cce919893e",
}


def sealed_sql_283():
    # Keep every 282 predicate and bind the exact 283 runner stamp with the three
    # seals its irrigation grants move.
    predecessor = sealed_sql_282()
    current = seal_profile_sql(282, SUCCESSOR_282)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(283, SUCCESSOR_283), 1)
        + " AND "
        + ledger_row_sql(*IRRIGATION_TABLES_MIGRATION)
        + ")"
    )


DASHBOARD_GRANTS_MIGRATION = (
    284,
    "284-dashboard-runtime-grants.sql",
    "559d8260ec7138a3bec502f7b29f50587f6a752cc5144fa31e15b406c4ddcaf4",
)
# 284's grants move both ordinary seals, which hash the dashboard duty's production
# OID, and leave the MCP seal at 283's; the rolled-back native qualification, run
# once 282 is applied, measures them.
SUCCESSOR_284 = {
    "api": "03d2a7ce5efd2eecee965672175585bad43194b5fea85d99739efe70e01a81a8",
    "ingestor": "c571ff1bdc212ca84815718406aaa6b7242ba9f86a2727d3855168dcd4ed81ad",
    "mcp": SUCCESSOR_283["mcp"],
}


def sealed_sql_284():
    # Keep every 283 predicate and bind the exact 284 runner stamp with the two
    # ordinary seals its dashboard grants move.
    predecessor = sealed_sql_283()
    current = seal_profile_sql(283, SUCCESSOR_283)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(284, SUCCESSOR_284), 1)
        + " AND "
        + ledger_row_sql(*DASHBOARD_GRANTS_MIGRATION)
        + ")"
    )


DAILY_SCORECARD_MIGRATION = (
    285,
    "285-daily-scorecard-view.sql",
    "89db770e96f030d2836fe033dce035e8c244d7b08a52c7f6ac378f5526c9ca77",
)
# One verdify-owned view, granted to the dashboard duty alone: neither digest takes it in, so all
# three seals should stay 284's. These are 284's values as stand-ins until the rolled-back native
# qualification measures 285; its fixture records which they are.
SUCCESSOR_285 = SUCCESSOR_284


def sealed_sql_285():
    # Keep every 284 predicate and bind the exact 285 runner stamp.
    predecessor = sealed_sql_284()
    current = seal_profile_sql(284, SUCCESSOR_284)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(285, SUCCESSOR_285), 1)
        + " AND "
        + ledger_row_sql(*DAILY_SCORECARD_MIGRATION)
        + ")"
    )


LIGHTING_MANUAL_MIGRATION = (
    286,
    "286-lighting-policy-ignores-manual.sql",
    "6bacb419d3aa6d1d16f05c5a1d451f78001db1cedf3315539853f69bf3144eee",
)
# Both lighting policy functions are in the ordinary digest's helper closure, so the
# api and ingestor seals move, as 275's jit change did; the MCP seal should stay 285's.
# The rolled-back native qualification measured them.
SUCCESSOR_286 = {
    "api": "6b43af2ab8da8871469a379b1c322ade82481a92a7d32300381ea5e60fd2dd8c",
    "ingestor": "6b0c82221c3d826a83b8c7a5cd674c23d4bc39ee9c9912a9aaa5bae0d90dbdcc",
    "mcp": SUCCESSOR_285["mcp"],
}


def sealed_sql_286():
    # Keep every 285 predicate and bind the exact 286 runner stamp with the two
    # ordinary seals its lighting policy replacements move.
    predecessor = sealed_sql_285()
    current = seal_profile_sql(285, SUCCESSOR_285)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(286, SUCCESSOR_286), 1)
        + " AND "
        + ledger_row_sql(*LIGHTING_MANUAL_MIGRATION)
        + ")"
    )


RETIRE_HIGH_WIND_MIGRATION = (
    287,
    "287-retire-high-wind-rule.sql",
    "c95444af3859465b89b6d3659de6aad2b91a00ade552ecfdca3072beec516933",
)
# One forecast_action_rules row is disabled. Data only, and neither digest hashes table rows,
# so all three seals stay 286's. The rolled-back native qualification measured them.
SUCCESSOR_287 = SUCCESSOR_286


def sealed_sql_287():
    # Keep every 286 predicate and bind the exact 287 runner stamp.
    predecessor = sealed_sql_286()
    current = seal_profile_sql(286, SUCCESSOR_286)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(287, SUCCESSOR_287), 1)
        + " AND "
        + ledger_row_sql(*RETIRE_HIGH_WIND_MIGRATION)
        + ")"
    )


RETIRE_IRRIGATION_REGISTRY_MIGRATION = (
    288,
    "288-retire-irrigation-registry-rows.sql",
    "124d2b86136db77eb453fb854485cb2248a994e55dd12711c2b833b9c54245f2",
)
# Six sensor_registry rows go inactive. Data only, and neither digest hashes table rows,
# so all three seals stay 287's. The rolled-back native qualification measures them.
SUCCESSOR_288 = SUCCESSOR_287


def sealed_sql_288():
    # Keep every 287 predicate and bind the exact 288 runner stamp.
    predecessor = sealed_sql_287()
    current = seal_profile_sql(287, SUCCESSOR_287)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(288, SUCCESSOR_288), 1)
        + " AND "
        + ledger_row_sql(*RETIRE_IRRIGATION_REGISTRY_MIGRATION)
        + ")"
    )


ALERT_SILENCE_MIGRATION = (
    289,
    "289-alert-silences.sql",
    "e9173348a9476a69b6ca7285cdfd1e14820ac00af373fa37f6b0e32104314475",
)
# alert_silence's SELECT for the ingestor duty puts the table in both ordinary digests, so the api
# and ingestor seals move; the MCP digest takes in no ingestor entry, so its seal stays 288's. These
# are a read-only projection on production at exact288 until the rolled-back native qualification
# measures them.
SUCCESSOR_289 = {
    "api": "a752a89a07b5b90ecbe6ccaf44358492aa8da6c562d608c8880d24d77088af7e",
    "ingestor": "b17c9da67fe6456c1fd470ac5dc82dfdd20320b3d808c482162b11952bd57011",
    "mcp": SUCCESSOR_288["mcp"],
}


def sealed_sql_289():
    # Keep every 288 predicate and bind the exact 289 runner stamp with the two
    # ordinary seals its grant moves.
    predecessor = sealed_sql_288()
    current = seal_profile_sql(288, SUCCESSOR_288)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(289, SUCCESSOR_289), 1)
        + " AND "
        + ledger_row_sql(*ALERT_SILENCE_MIGRATION)
        + ")"
    )


BAND_COMPLIANCE_MIGRATION = (
    290,
    "290-band-compliance.sql",
    "557d8d03a61a284e05e1b9bc26db7e3748898531ea7b80f0a6b4e458c922e6be",
)
# daily_band_compliance, its functions and the scorecard view are verdify's; the one EXECUTE goes to the
# matview-refresh duty in its own schema, which neither ordinary login nor an MCP role can use. All three
# seals stay 289's. The rolled-back native qualification measures them.
SUCCESSOR_290 = SUCCESSOR_289


def sealed_sql_290():
    # Keep every 289 predicate and bind the exact 290 runner stamp.
    predecessor = sealed_sql_289()
    current = seal_profile_sql(289, SUCCESSOR_289)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(290, SUCCESSOR_290), 1)
        + " AND "
        + ledger_row_sql(*BAND_COMPLIANCE_MIGRATION)
        + ")"
    )


ENERGY_DAILY_MIGRATION = (
    291,
    "291-energy-daily-load-magnitude.sql",
    "afd21ce741451d2530f78e94fb82bf1f7a3159476350cd6eb527a1543ae664ae",
)
# v_energy_daily's new text and two appended columns are in its relation entry, which both ordinary
# digests take in, so the api and ingestor seals move; no MCP role or PUBLIC holds an entry on the view,
# so the MCP seal stays 290's. The rolled-back native qualification measures them.
SUCCESSOR_291 = {
    "api": "b4b8499b426ef1c7abb2c6c996dee098d9aec968ddc3292d210cca70c2e77b76",
    "ingestor": "2dcc7c99cd7cb2e80745ee1f2f05af9f5fa3dcdf0f6bbdd34e9cf1b870692806",
    "mcp": SUCCESSOR_290["mcp"],
}


def sealed_sql_291():
    # Keep every 290 predicate and bind the exact 291 runner stamp with the two
    # ordinary seals the view replacement moves.
    predecessor = sealed_sql_290()
    current = seal_profile_sql(290, SUCCESSOR_290)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(291, SUCCESSOR_291), 1)
        + " AND "
        + ledger_row_sql(*ENERGY_DAILY_MIGRATION)
        + ")"
    )


CROP_PLANTINGS_MIGRATION = (
    293,
    "293-crop-plantings.sql",
    "fe591976baeb81eb7676b6ff3198a9f370ba6bb7db8f69218c1d5f47ddbd48b7",
)
# 293's layout columns, crop_occupancy and grants move all three seals. It chains from 291 (292 is a gap).
# The rolled-back native qualification on production at 291 measured them
# (tests/fixtures/293-crop-plantings-native-qualification.json).
SUCCESSOR_293 = {
    "api": "f0a0d02a96692609b37d8429085163f4ce2668431a1840f7b1635856d846a547",
    "ingestor": "533b81f25b05bb544d4ecffe62d4c16c51644acff1190bbde2a85dc49130687e",
    "mcp": "2f5f7ccadf8006a351353c4fce8aec9a59f634b605adf2bcda5e6e61dbe254b9",
}


def sealed_sql_293():
    # Keep every 291 predicate and bind the exact 293 runner stamp with its seals.
    predecessor = sealed_sql_291()
    current = seal_profile_sql(291, SUCCESSOR_291)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(293, SUCCESSOR_293), 1)
        + " AND "
        + ledger_row_sql(*CROP_PLANTINGS_MIGRATION)
        + ")"
    )


CORTEX_PLANNER_MIGRATION = (
    294,
    "294-cortex-planner-shadow-storage.sql",
    "99e1feb22a465bafb7adf5852fec5def47357a5b9cd6bd15314c93c02697bb5d",
)
# #1350: seal-preserving. No object 294 adds carries an api, ingestor, MCP or PUBLIC privilege, so every
# seal keeps 293's value. Chained from 293; 294 and 296 ship in one PR, in that order.
SUCCESSOR_294 = dict(SUCCESSOR_293)


def sealed_sql_294():
    # Keep every 293 predicate and bind the exact 294 runner stamp.
    predecessor = sealed_sql_293()
    current = seal_profile_sql(293, SUCCESSOR_293)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(294, SUCCESSOR_294), 1)
        + " AND "
        + ledger_row_sql(*CORTEX_PLANNER_MIGRATION)
        + ")"
    )


KNOWLEDGE_EMBEDDINGS_MIGRATION = (
    296,
    "296-knowledge-embeddings-cortex.sql",
    "aec163e31534e28d7ffd2e5b4bc0402819c8096c70d1d5ab28a804dec795d40d",
)
# #1351: knowledge_embeddings (halfvec 2560, Cortex embed.main) and its search function, SELECT and
# EXECUTE for the MCP duty only. The MCP digest takes in both entries, so the MCP seal moves; neither
# object carries an api, ingestor or PUBLIC entry, so both ordinary seals stay 294's. Chained from 294.
# The rolled-back native qualification measured the MCP seal
# (tests/fixtures/296-knowledge-embeddings-native-qualification.json).
SUCCESSOR_296 = {**SUCCESSOR_294, "mcp": "984604e2c5e99ec801a752792373b53b1e817e5667b10ae35798da5c88eb0ef9"}


def sealed_sql_296():
    # Keep every 294 predicate and bind the exact 296 runner stamp with the MCP seal its grants move.
    predecessor = sealed_sql_294()
    current = seal_profile_sql(294, SUCCESSOR_294)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(296, SUCCESSOR_296), 1)
        + " AND "
        + ledger_row_sql(*KNOWLEDGE_EMBEDDINGS_MIGRATION)
        + ")"
    )


GREENHOUSE_BRIEF_MIGRATION = (
    301,
    "301-greenhouse-brief.sql",
    "24945842499e5d907d2c49ef4cbf4e57ada2f29b297c9744edd055421f7d0e1d",
)
# greenhouse_brief is written by the dashboard duty and read by the MCP duty; neither ordinary login reaches it,
# so the api and ingestor seals stay 296's and the MCP seal moves. Chained from 296 (#1388); the rolled-back
# native qualification measured the MCP seal (tests/fixtures/301-greenhouse-brief-native-qualification.json).
SUCCESSOR_301 = {**SUCCESSOR_296, "mcp": "af3f7ef2493b94b11e9e7c3f5ead6bf61c8542e477d26da117f3930b0530d873"}


def sealed_sql_301():
    # Keep every 296 predicate and bind the exact 301 runner stamp with the MCP seal its grant moves.
    predecessor = sealed_sql_296()
    current = seal_profile_sql(296, SUCCESSOR_296)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(301, SUCCESSOR_301), 1)
        + " AND "
        + ledger_row_sql(*GREENHOUSE_BRIEF_MIGRATION)
        + ")"
    )


PLANNER_SECTION_MIGRATION = (
    302,
    "302-planner-section-reads.sql",
    "a18aeb0588b5f4e56b7a78ce3dea7c592873b9fae54f0701c45f6d9bbbd8f3bf",
)
# The four Planner-section read views are verdify's, with SELECT for the dashboard duty only, which neither
# ordinary login nor an MCP role holds. All three seals stay 301's; the rolled-back native qualification
# confirmed it.
SUCCESSOR_302 = SUCCESSOR_301


def sealed_sql_302():
    # Keep every 301 predicate and bind the exact 302 runner stamp.
    predecessor = sealed_sql_301()
    current = seal_profile_sql(301, SUCCESSOR_301)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(302, SUCCESSOR_302), 1)
        + " AND "
        + ledger_row_sql(*PLANNER_SECTION_MIGRATION)
        + ")"
    )


SOIL_TARGETS_MIGRATION = (
    303,
    "303-soil-targets-configurable.sql",
    "fa983725905c01373290a490cd557fda86841a3c84cdee0f965513f924a3af97",
)
# Soil-moisture targets become configurable (#1345): new columns on a table 217 protects by name and the ingestor
# login reads, and SELECT plus threshold UPDATE for the dashboard and MCP duties, so all three seals move. The
# rolled-back native qualification measured them (tests/fixtures/303-soil-targets-native-qualification.json).
SUCCESSOR_303 = {
    **SUCCESSOR_302,
    "api": "42091d8bc52adfff17ef589ca7d71ac3a97fe37af4460b551a938f313635bb8c",
    "ingestor": "c7ad6a83e598b8f6da9ebd0086c008b13cfa2812647516ecdf8a7d1b32331940",
    "mcp": "2c6a1cbe628ea66fafe30784189f6c9ba7c33983792a46cd7383d7dae67dc245",
}


def sealed_sql_303():
    # Keep every 302 predicate and bind the exact 303 runner stamp with the three seals it moves.
    predecessor = sealed_sql_302()
    current = seal_profile_sql(302, SUCCESSOR_302)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(303, SUCCESSOR_303), 1)
        + " AND "
        + ledger_row_sql(*SOIL_TARGETS_MIGRATION)
        + ")"
    )


WATER_DAY_MIGRATION = (
    304,
    "304-water-day-local-end.sql",
    "1d89d1807dcbb19905ad147f8c0596d6066df48733dd5103739e28529003d901",
)
# v_water_meter_daily keeps its columns, owner and ACL (the dashboard duty's SELECT only), which neither ordinary
# login nor an MCP role holds; v_water_daily, which the ingestor reads, keeps its text. All three seals stay 303's.
SUCCESSOR_304 = SUCCESSOR_303


def sealed_sql_304():
    # Keep every 303 predicate and bind the exact 304 runner stamp.
    predecessor = sealed_sql_303()
    current = seal_profile_sql(303, SUCCESSOR_303)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(304, SUCCESSOR_304), 1)
        + " AND "
        + ledger_row_sql(*WATER_DAY_MIGRATION)
        + ")"
    )


BAND_DRYOUT_MIGRATION = (
    305,
    "305-band-nightly-dryout.sql",
    "4e2db419f15541080310ca99782f38f298b17d8318b845a997b88672799b971e",
)
# daily_band_compliance keeps no ACL entry and fn_band_dryout_night is verdify's with PUBLIC's EXECUTE revoked,
# reached only through the refresh duty's entry point. All three seals stay 304's.
SUCCESSOR_305 = SUCCESSOR_304


def sealed_sql_305():
    # Keep every 304 predicate and bind the exact 305 runner stamp.
    predecessor = sealed_sql_304()
    current = seal_profile_sql(304, SUCCESSOR_304)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(305, SUCCESSOR_305), 1)
        + " AND "
        + ledger_row_sql(*BAND_DRYOUT_MIGRATION)
        + ")"
    )


VPD_ENVELOPE_MIGRATION = (
    306,
    "306-vpd-envelope-sql-mirror.sql",
    "6d87f428b317cac9b4179f191d8342d897c29bd2b3046d6e61bb41e11bc41094",
)
# Nine pure fn_vpd_envelope_* functions, verdify's with PUBLIC's EXECUTE revoked: no runtime login can execute
# them, so no digest takes them in. All three seals stay 305's.
SUCCESSOR_306 = SUCCESSOR_305


def sealed_sql_306():
    # Keep every 305 predicate and bind the exact 306 runner stamp.
    predecessor = sealed_sql_305()
    current = seal_profile_sql(305, SUCCESSOR_305)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(306, SUCCESSOR_306), 1)
        + " AND "
        + ledger_row_sql(*VPD_ENVELOPE_MIGRATION)
        + ")"
    )


PAR_PPFD_MIGRATION = (
    307,
    "307-climate-ppfd-column.sql",
    "8f6b6c9baaa5652d89bf6a48b3cd503df1c14d360181e0f1bfdbe0e53349d544",
)
# The canopy PAR meter's column (#1184): climate.ppfd_umol_m2_s, readable through the api, ingestor and MCP duties'
# table-level SELECT, and an ingestor INSERT column on the runtime write facade. The rolled-back native qualification
# measures the successor seals (tests/fixtures/307-climate-ppfd-column-native-qualification.json).
SUCCESSOR_307 = {
    **SUCCESSOR_306,
    "api": "021da321ca9bfa77f5f5724a3e3d8f2e7463b4a1435e47f8b3aa81e4fb8f22ac",
    "ingestor": "95ba4bed31a9598ddbd1f2d269d1345d205496f3dcfc784b55d9905ab3128a1e",
    "mcp": "2c6a1cbe628ea66fafe30784189f6c9ba7c33983792a46cd7383d7dae67dc245",
}


def sealed_sql_307():
    # Keep every 306 predicate and bind the exact 307 runner stamp with the seals it measures.
    predecessor = sealed_sql_306()
    current = seal_profile_sql(306, SUCCESSOR_306)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(307, SUCCESSOR_307), 1)
        + " AND "
        + ledger_row_sql(*PAR_PPFD_MIGRATION)
        + ")"
    )


DLI_PAR_MIGRATION = (
    308,
    "308-dli-canopy-ppfd.sql",
    "564c6df281c836a19a4632caf6ed001832bbd1d5da5749b8a5d607a1bb4a752d",
)
# Interior DLI from the canopy PAR meter (#1184): v_dli_current and v_dli_daily integrate PPFD, the protected ledger
# dli_validity_intervals opens dli-validity-v2-par, and the dashboard duty reads both views. The rolled-back native
# qualification measures the successor seals (tests/fixtures/308-dli-canopy-ppfd-native-qualification.json).
SUCCESSOR_308 = {
    **SUCCESSOR_307,
    "api": "abe5012d9c2c9a4d02049b7ab585ff883e3e855d8065fadb18f59ade662307e0",
    "ingestor": "0d7c46acb4cd65df380602c94ff0efc9acf2dea64768c4b7dea12ed7cdf3ef2f",
    "mcp": "5d3e5448a5f35ba198ef830fef8946df92ecbbca921e7b20a84d30ba7cbb7d49",
}


def sealed_sql_308():
    # Keep every 307 predicate and bind the exact 308 runner stamp with the seals it measures.
    predecessor = sealed_sql_307()
    current = seal_profile_sql(307, SUCCESSOR_307)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(308, SUCCESSOR_308), 1)
        + " AND "
        + ledger_row_sql(*DLI_PAR_MIGRATION)
        + ")"
    )


ONE_BAND_MIGRATION = (
    309,
    "309-one-band-retirement.sql",
    "65c356059893386dd49aa2531555875f287272e33f48aba46c6d082cfd25b0d1",
)
# One band (#1623): the served house band is the only temp/VPD measurement, planning water excludes house water, the
# crop-band grading, the inference-infra telemetry and never-written daily_summary columns retire, and the ordinary
# digest drops the retired facades and helpers. The rolled-back native qualification measures the successor seals
# (tests/fixtures/309-one-band-retirement-native-qualification.json).
SUCCESSOR_309 = {
    **SUCCESSOR_308,
    "api": "f4fa14a4bb8a9430922a717194b328e8104b8a7c34be2f25f9c556372e43667e",
    "ingestor": "41ad8abfea5bbfb587b882e69e08af3832dd33b9b1a1d536b3b48a95aadff443",
    "mcp": "16ece5c6457f67f7865da99a3534452d9d8c2b9f0bb35e58ff664030a489ad22",
}


def sealed_sql_309():
    # Keep every 308 predicate and bind the exact 309 runner stamp with the seals it measures.
    predecessor = sealed_sql_308()
    current = seal_profile_sql(308, SUCCESSOR_308)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(309, SUCCESSOR_309), 1)
        + " AND "
        + ledger_row_sql(*ONE_BAND_MIGRATION)
        + ")"
    )


DAILY_RECORD_MIGRATION = (
    310,
    "310-daily-record.sql",
    "2f0aa50d6ff2401cc08e734214ca73fdac0ea279a495b1846f2b37fdabe3acd1",
)
# The daily record (#1668, plan section 10): relay starts and run time with lost OFF events repaired, and the day's
# utilities, in two verdify tables with no ACL entry and functions whose PUBLIC EXECUTE is revoked, so every seal keeps
# 309's value (tests/fixtures/310-daily-record-native-qualification.json).
SUCCESSOR_310 = dict(SUCCESSOR_309)


def sealed_sql_310():
    # Keep every 309 predicate and bind the exact 310 runner stamp with the unchanged seals.
    predecessor = sealed_sql_309()
    current = seal_profile_sql(309, SUCCESSOR_309)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(310, SUCCESSOR_310), 1)
        + " AND "
        + ledger_row_sql(*DAILY_RECORD_MIGRATION)
        + ")"
    )


COMPLIANCE_DEFINITION_MIGRATION = (
    311,
    "311-one-compliance-definition.sql",
    "b53904cde320fc4a2543017c4d5733bc31528fd4a4c57e8c68e940b394c935f7",
)
# One compliance definition (#1667): August stored on the served band, capacity-limited minutes and the scorecard's
# two appended columns, on a table with no ACL entry and a view that keeps its dashboard grant, so every seal keeps
# 310's value (tests/fixtures/311-one-compliance-definition-native-qualification.json).
SUCCESSOR_311 = dict(SUCCESSOR_310)


def sealed_sql_311():
    # Keep every 310 predicate and bind the exact 311 runner stamp with the unchanged seals.
    predecessor = sealed_sql_310()
    current = seal_profile_sql(310, SUCCESSOR_310)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(311, SUCCESSOR_311), 1)
        + " AND "
        + ledger_row_sql(*COMPLIANCE_DEFINITION_MIGRATION)
        + ")"
    )


OPERATOR_METRICS_READS_MIGRATION = (
    312,
    "312-operator-metrics-reads.sql",
    "66e6bfe12302b2d2756514a2c9903f05e728b1326d6c21aee07362baeca7afa2",
)
# The operator API's metric reads (#1633, package 6): SELECT for the dashboard duty on daily_band_compliance,
# daily_record and the new v_dashboard_energy projection. energy's own ACL is unchanged and no relation gains an api,
# ingestor, MCP or PUBLIC entry, so every seal keeps 311's value
# (tests/fixtures/312-operator-metrics-reads-native-qualification.json).
SUCCESSOR_312 = dict(SUCCESSOR_311)


def sealed_sql_312():
    # Keep every 311 predicate and bind the exact 312 runner stamp with the unchanged seals.
    predecessor = sealed_sql_311()
    current = seal_profile_sql(311, SUCCESSOR_311)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(312, SUCCESSOR_312), 1)
        + " AND "
        + ledger_row_sql(*OPERATOR_METRICS_READS_MIGRATION)
        + ")"
    )


PLANNER_REVIEW_MIGRATION = (
    313,
    "313-planner-review.sql",
    "933d856e07503d36115b744eea09b4208e688ad2bbec06f48692e2a850d58e0b",
)
# The daily review (#1659, climate refactor 5.1): planner_review with ingestor and MCP duty grants and the ingestor's
# SELECT on v_daily_record move all three seals; the literals are the rolled-back production probe's
# (tests/fixtures/313-planner-review-native-qualification.json).
SUCCESSOR_313 = {
    **SUCCESSOR_312,
    "api": "4a39a38fcb5cebc8aa5385b8569db3969fece16210e5c505188624c1b84f6820",
    "ingestor": "ca2eea00fdfbbef0ddc34a8d29471d5ffc98c299e17b0772f9ee583fdb5e831f",
    "mcp": "5b31cf1e74b78963e266cfd22dc3867a7972dbb53eff209f3c121781fb90f8dc",
}


def sealed_sql_313():
    # Keep every 312 predicate and bind the exact 313 runner stamp with its successor seals.
    predecessor = sealed_sql_312()
    current = seal_profile_sql(312, SUCCESSOR_312)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(313, SUCCESSOR_313), 1)
        + " AND "
        + ledger_row_sql(*PLANNER_REVIEW_MIGRATION)
        + ")"
    )


CONTROLLER_HEALTH_GAP_LEDGER_MIGRATION = (
    314,
    "314-controller-health-and-gap-ledger.sql",
    "568e0f739d735693c019c7e0bd673820ca5a1eff318e57cc23e6d409c5be680f",
)
# The controller health columns and the gap-replay ledger (#1633, host release 3; RULINGS AE1, AE3, AE8): nine
# nullable diagnostics columns appended to the ingestor's write facade with INSERT for the ingestor duty, and
# gap_replay_quarters with SELECT and a column INSERT for it, so the ingestor seal moves and the api and MCP seals are
# measured again. Measured by the native probe of 2026-11-16 (record:
# tests/fixtures/314-controller-health-and-gap-ledger-native-qualification.json): the api and ingestor seals move,
# the MCP seal is 313's.
SUCCESSOR_314 = {
    **SUCCESSOR_313,
    "api": "e46edc0830022a67995caf59825649963e27557256b4e0e23e6fb423eee2f373",
    "ingestor": "86372bad7c5108b4e461579c10d46f4977a82ea26ea218dd07361680adfd365c",
    "mcp": "5b31cf1e74b78963e266cfd22dc3867a7972dbb53eff209f3c121781fb90f8dc",
}


def sealed_sql_314():
    # Keep every 313 predicate and bind the exact 314 runner stamp with its successor seals.
    predecessor = sealed_sql_313()
    current = seal_profile_sql(313, SUCCESSOR_313)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(314, SUCCESSOR_314), 1)
        + " AND "
        + ledger_row_sql(*CONTROLLER_HEALTH_GAP_LEDGER_MIGRATION)
        + ")"
    )


REPLAYED_GAPS_COUNTER_CHECK_MIGRATION = (
    315,
    "315-replayed-gaps-counter-check-and-health.sql",
    "a5cadbc8645f7ee3fde65c41e8709b6dba6295dce1fa4f3406237f081dd49fff",
)
# Replayed gaps stop counting as missing, the relay counter check and three health columns (#1633, host release 4;
# RULINGS AF7, AF9, AF10): v_data_trust_ledger and v_irrigation_day_coverage read v_data_gaps_unreplayed, the dashboard
# and ingestor duties read v_relay_counter_reconciliation_daily, and three nullable diagnostics columns are appended to the ingestor's
# write facade with INSERT for the ingestor duty, so the ingestor seal moves and the api and MCP seals are measured
# again (record: tests/fixtures/315-replayed-gaps-counter-check-and-health-native-qualification.json). Measured by the
# native probe of 2026-11-16: all three seals move.
SUCCESSOR_315 = {
    **SUCCESSOR_314,
    "api": "7022e3a448569e051a81a19ff621bade902fab0b393c2e45756f7bb9449702dc",
    "ingestor": "3ead905daede269bd598b38c86c0477d33e1b51c425a2efc7d5c16c042a745f2",
    "mcp": "ae8180a5fc5dc400fc0f9c49fc6f069c89af033a9b9425ef52a14bf85b202256",
}


def sealed_sql_315():
    # Keep every 314 predicate and bind the exact 315 runner stamp with its successor seals.
    predecessor = sealed_sql_314()
    current = seal_profile_sql(314, SUCCESSOR_314)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(315, SUCCESSOR_315), 1)
        + " AND "
        + ledger_row_sql(*REPLAYED_GAPS_COUNTER_CHECK_MIGRATION)
        + ")"
    )


EXPERIMENT_V2_SHADOW_DROPS_MIGRATION = (
    316,
    "316-experiment-v2-and-shadow-drops.sql",
    "8439a0e4d9c6cc2809a4a6f61b1a217e2e6ffba1320cad2f55c9582baf56924c",
)
# The first drops of the climate refactor (#1633, host release 4; contracts phase4-drops): the confirmed-component
# experiment v2, the policy twin, the planner graph and memory tables, planner_pack, forecast_deviation_thresholds, the
# retired planner experiment views and thirteen retired roles. The dropped grants move the api, ingestor and MCP seals
# (record: tests/fixtures/316-experiment-v2-and-shadow-drops-native-qualification.json). Measured by the native
# probe of 2026-11-16: all three move.
SUCCESSOR_316 = {
    **SUCCESSOR_315,
    "api": "46285cc61b12abcb6e08a3898941a837f0c9c8701761408d8af901e30a291d76",
    "ingestor": "74023040d4e1cec522dc7cc0b51348c0898e7006da193b4a3b96613eac49ad4f",
    "mcp": "d78c9a7e114bdece47f0a9f6768e3c3d869a1598dcfce38b1a668ef631551929",
}


def sealed_sql_316():
    # Keep every 315 predicate and bind the exact 316 runner stamp with its successor seals.
    predecessor = sealed_sql_315()
    current = seal_profile_sql(315, SUCCESSOR_315)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(316, SUCCESSOR_316), 1)
        + " AND "
        + ledger_row_sql(*EXPERIMENT_V2_SHADOW_DROPS_MIGRATION)
        + ")"
    )


SERVED_BAND_READERS_MIGRATION = (
    317,
    "317-served-band-readers-and-relay-record.sql",
    "83aed4a2c57f9a70225b70ecaa44bdc89ca9f8fe5e4bfac9b41da70c1880eed4",
)
# Host release 5 (#1633, #1734): the band readers read the served band, v_setpoint_forward goes, the retired irrigation
# readback counts read NULL, and the relay counter check gains boots and the early-record rule. fn_heat_staging_inversion
# (ordinary digest), the ingestor duty's schedule and counter views and MCP's scorecard function change, so the seals
# are measured by the native probe (record: tests/fixtures/317-served-band-readers-and-relay-record-native-qualification.json).
# Until then, the literals are 316's (fail closed).
SUCCESSOR_317 = {
    **SUCCESSOR_316,
    "api": "956b9db1d8755c0c008dc16c5b4c287af021f19e63d9481ec42af14aca28d87d",
    "ingestor": "d388eb9b34e866b8f33e25040cf0e0ae7a829f97cff7e13ae158a6b0613bca5d",
    "mcp": "aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718",
}


def sealed_sql_317():
    # Keep every 316 predicate and bind the exact 317 runner stamp with its successor seals.
    predecessor = sealed_sql_316()
    current = seal_profile_sql(316, SUCCESSOR_316)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(317, SUCCESSOR_317), 1)
        + " AND "
        + ledger_row_sql(*SERVED_BAND_READERS_MIGRATION)
        + ")"
    )


RETIRE_PLAN_CYCLE_LESSONS_MIGRATION = (
    318,
    "318-retire-plan-cycle-lessons.sql",
    "58910b66c5f9bcc2b771d7b3ae43e084e122e990095bd083f60647860f9368b3",
)
# Host release 5 (#1633, #1734, review C-9): the 27 planner lessons that teach the retired plan cycle are set inactive.
# Data only: no catalog object changes, so the seals are 317's (they move together if 317's are re-measured).
SUCCESSOR_318 = {
    **SUCCESSOR_317,
}


def sealed_sql_318():
    # Keep every 317 predicate and bind the exact 318 runner stamp with its successor seals.
    predecessor = sealed_sql_317()
    current = seal_profile_sql(317, SUCCESSOR_317)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(318, SUCCESSOR_318), 1)
        + " AND "
        + ledger_row_sql(*RETIRE_PLAN_CYCLE_LESSONS_MIGRATION)
        + ")"
    )


BAND_DIVERGENCE_MODE_MIGRATION = (
    319,
    "319-band-divergence-mode-ignores-partial-rows.sql",
    "6ea156b44640b7ceb3255126584a57676e1fd7139f35358a3f17e8412d3e9f77",
)
# Host release 6 (#1770; #1633, #1734): v_band_device_divergence's mode reads the newest diagnostics row that carries a
# band_source. The view is in a runtime's readable set, so the seals are measured by the native probe (record:
# tests/fixtures/319-band-divergence-mode-ignores-partial-rows-native-qualification.json).
SUCCESSOR_319 = {
    **SUCCESSOR_318,
    "api": "b227cdf249d50b28bd110be2e994aa58ef27b546dc508b56b912093d790e70fd",
    "ingestor": "12d74c04e3f189f324dba042cfe0948bd794be63f64b84dc12e0dcdc8a51828c",
    "mcp": "aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718",
}


def sealed_sql_319():
    # Keep every 318 predicate and bind the exact 319 runner stamp with its successor seals.
    predecessor = sealed_sql_318()
    current = seal_profile_sql(318, SUCCESSOR_318)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(319, SUCCESSOR_319), 1)
        + " AND "
        + ledger_row_sql(*BAND_DIVERGENCE_MODE_MIGRATION)
        + ")"
    )


DASHBOARD_PROJECTIONS_MIGRATION = (
    320,
    "320-dashboard-projections.sql",
    "71deafa19652c44c110e8f7370db4cb5bbfa359853301dd69a680bb26cbcbfc1",
)
# The dashboard read model: SELECT for the dashboard duty on v_dashboard_review, v_dashboard_relay_day and
# v_dashboard_gap_replay, column projections of planner_review, daily_relay_record and gap_replay_quarters owned by
# verdify. The tables' own ACLs are unchanged and no relation gains an api, ingestor, MCP or PUBLIC entry, so every seal
# keeps 319's value (tests/fixtures/320-dashboard-projections-native-qualification.json).
SUCCESSOR_320 = {
    **SUCCESSOR_319,
}


def sealed_sql_320():
    # Keep every 319 predicate and bind the exact 320 runner stamp with the unchanged seals.
    predecessor = sealed_sql_319()
    current = seal_profile_sql(319, SUCCESSOR_319)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(320, SUCCESSOR_320), 1)
        + " AND "
        + ledger_row_sql(*DASHBOARD_PROJECTIONS_MIGRATION)
        + ")"
    )


INGESTOR_GAP_READS_WATER_RESET_MIGRATION = (
    321,
    "321-ingestor-gap-and-compliance-reads-water-reset-delta.sql",
    "614190ef3f32c728d8ca667e854d0559c36573ab204c9ef03851d57395787a5c",
)
# iso-2 F2 and F4, #1668 items 2 and 3 (#1633, #1734): the ingestor runtime gains UPDATE (backfill_status) on data_gaps
# and SELECT on v_data_gaps_unreplayed and daily_band_compliance, so the seals are measured by the native probe (record:
# tests/fixtures/321-ingestor-gap-and-compliance-reads-water-reset-delta-native-qualification.json).
SUCCESSOR_321 = {
    **SUCCESSOR_320,
    "api": "6c25f8edeca86917bc4b0c8bb7aa960d6d6a280bfaf2e32b574701439d52f40c",
    "ingestor": "b37744a7416c1a79835f5876fd3357b1e18c1f3ca91b721005c740c1b6debf42",
    "mcp": "aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718",
}


def sealed_sql_321():
    # Keep every 320 predicate and bind the exact 321 runner stamp with its successor seals.
    predecessor = sealed_sql_320()
    current = seal_profile_sql(320, SUCCESSOR_320)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(321, SUCCESSOR_321), 1)
        + " AND "
        + ledger_row_sql(*INGESTOR_GAP_READS_WATER_RESET_MIGRATION)
        + ")"
    )


SOIL_WALL_TELEMETRY_MIGRATION = (
    322,
    "322-sen0604-wall-soil-telemetry.sql",
    "01763312b7a46a538698adcccd3667970a4d581e0fa7ade54023290589c94a97",
)
SUCCESSOR_322 = {
    **SUCCESSOR_321,
    "api": "100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e",
    "ingestor": "5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79",
}


def sealed_sql_322():
    predecessor = sealed_sql_321()
    current = seal_profile_sql(321, SUCCESSOR_321)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(322, SUCCESSOR_322), 1)
        + " AND "
        + ledger_row_sql(*SOIL_WALL_TELEMETRY_MIGRATION)
        + ")"
    )


TIMESCALE_UPDATE_MIGRATION = (
    323,
    "323-timescaledb-2-29-2.sql",
    "37b54b7544b9527c677b226cd29ccd79fc1cd90be4afbb4099577cd9de6b227f",
)
# #1830: TimescaleDB 2.29.2 drops the compressed hypertables and changes the chunk catalog, so the seals are measured by
# the armed, rolled-back native probe (record: tests/fixtures/323-timescaledb-2-29-2-native-qualification.json); only
# the MCP seal moves.
SUCCESSOR_323 = {
    **SUCCESSOR_322,
    "api": "100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e",
    "ingestor": "5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79",
    "mcp": "be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8",
}


def sealed_sql_323():
    predecessor = sealed_sql_322()
    current = seal_profile_sql(322, SUCCESSOR_322)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(323, SUCCESSOR_323), 1)
        + " AND "
        + ledger_row_sql(*TIMESCALE_UPDATE_MIGRATION)
        + ")"
    )


FROZEN_CLIMATE_MIGRATION = (
    324,
    "324-frozen-climate-rows-not-graded.sql",
    "3349f9fe67b74e06581ba8b1f7625f9bd64ba264cdfb7daac1974a749b4da690",
)
# #1666: frozen climate rows are left out of the grade by two verdify-owned invoker functions with no runtime grant, and
# the days holding a frozen row are regraded. No relation or grant changes, so every seal keeps 323's value
# (tests/fixtures/324-frozen-climate-rows-not-graded-native-qualification.json).
SUCCESSOR_324 = {
    **SUCCESSOR_323,
}


def sealed_sql_324():
    # Keep every 323 predicate and bind the exact 324 runner stamp with the unchanged seals.
    predecessor = sealed_sql_323()
    current = seal_profile_sql(323, SUCCESSOR_323)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(324, SUCCESSOR_324), 1)
        + " AND "
        + ledger_row_sql(*FROZEN_CLIMATE_MIGRATION)
        + ")"
    )


BLOOM_READERS_MIGRATION = (
    325,
    "325-bloom-sparse-index-readers.sql",
    "9123bca8353738e9f17516cded4dab19cea4550484a5e4f2806dee6cd2b2d7dd",
)
# #1993: EXECUTE on _timescaledb_functions.bloom1_hash and bloom1_contains_any_hashes for the api, dashboard, ingestor and
# MCP runtime roles, the readers of setpoint_snapshot, whose 2.29 compressed chunks carry a bloom sparse index. Only the
# MCP seal moves (tests/fixtures/325-bloom-sparse-index-readers-native-qualification.json).
SUCCESSOR_325 = {
    **SUCCESSOR_324,
    "mcp": "6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c",
}


def sealed_sql_325():
    # Keep every 324 predicate and bind the exact 325 runner stamp with its seals.
    predecessor = sealed_sql_324()
    current = seal_profile_sql(324, SUCCESSOR_324)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(325, SUCCESSOR_325), 1)
        + " AND "
        + ledger_row_sql(*BLOOM_READERS_MIGRATION)
        + ")"
    )


PROBE_BAND_MIGRATION = (
    326,
    "326-per-probe-band-compliance.sql",
    "8221f5ffbbbfc444e49f37a16c293e93648b2cd775a3141c48ea10436cf631ce",
)
# #1979: time in band per zone probe (daily_band_compliance_probe and its functions, verdify's with no grant; the
# band-compliance refresh replaced in place; v_daily_scorecard appends the probe shares). No seal moves.
SUCCESSOR_326 = SUCCESSOR_325


def sealed_sql_326():
    # Keep every 325 predicate and bind the exact 326 runner stamp with its seals.
    predecessor = sealed_sql_325()
    current = seal_profile_sql(325, SUCCESSOR_325)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(326, SUCCESSOR_326), 1)
        + " AND "
        + ledger_row_sql(*PROBE_BAND_MIGRATION)
        + ")"
    )


COMPRESSED_READERS_MIGRATION = (
    327,
    "327-compressed-chunk-readers-and-forecast-facade.sql",
    "a9b88c0f3cf2c2fef1eada713d54abf6304ca3c43c83b26d6d487c1edf3796f7",
)
# #1994, #2002: EXECUTE on the two bloom sparse-index functions for the Grafana, HA backfill, lab publisher and planner
# runtime roles (each reads a bloom-indexed hypertable through its own facade), and Grafana's v_forecast_accuracy
# facade. No seal moves.
SUCCESSOR_327 = SUCCESSOR_326


def sealed_sql_327():
    # Keep every 326 predicate and bind the exact 327 runner stamp with its seals.
    predecessor = sealed_sql_326()
    current = seal_profile_sql(326, SUCCESSOR_326)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(327, SUCCESSOR_327), 1)
        + " AND "
        + ledger_row_sql(*COMPRESSED_READERS_MIGRATION)
        + ")"
    )


RETIRED_CREDENTIALS_MIGRATION = (
    328,
    "328-retired-runtime-logins-lose-their-credentials.sql",
    "393ac4cf92a9c566c5b4624ad3a427e2d8e9f046b5ccc0839724e7735a962e01",
)
# #1543: the two retired runtime logins (writer watchdog, HA backfill) lose their password verifiers and expire. They
# keep LOGIN and their memberships, which admin_role_contract_sql() and the maintenance duty checks require of every
# duty login. No seal moves.
SUCCESSOR_328 = SUCCESSOR_327


def sealed_sql_328():
    # Keep every 327 predicate and bind the exact 328 runner stamp with its seals.
    predecessor = sealed_sql_327()
    current = seal_profile_sql(327, SUCCESSOR_327)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(328, SUCCESSOR_328), 1)
        + " AND "
        + ledger_row_sql(*RETIRED_CREDENTIALS_MIGRATION)
        + ")"
    )


GRAFANA_WATER_FACADE_MIGRATION = (
    329,
    "329-grafana-water-attribution-facade.sql",
    "11982ccd5d1a096f321d151fbcd4273aee1c2a842be45328b70c6da9324e52d1",
)
# #2065: Grafana's v_water_attribution_daily facade reads public.v_water_attribution_daily directly, not through the
# 268 wrapper function. Same columns, owner, security barrier and grant. No seal moves.
SUCCESSOR_329 = SUCCESSOR_328


def sealed_sql_329():
    # Keep every 328 predicate and bind the exact 329 runner stamp with its seals.
    predecessor = sealed_sql_328()
    current = seal_profile_sql(328, SUCCESSOR_328)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(329, SUCCESSOR_329), 1)
        + " AND "
        + ledger_row_sql(*GRAFANA_WATER_FACADE_MIGRATION)
        + ")"
    )


KEEP_READINGS_MIGRATION = (
    330,
    "330-keep-climate-and-energy-readings.sql",
    "9b9c83954b493a9d6cdb6837c8ae99ca957dce8ab141315085723157d9e299db",
)
# Climate and energy readings are kept for good: their two retention policies go. No seal moves.
SUCCESSOR_330 = SUCCESSOR_329


def sealed_sql_330():
    # Keep every 329 predicate and bind the exact 330 runner stamp with its seals.
    predecessor = sealed_sql_329()
    current = seal_profile_sql(329, SUCCESSOR_329)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(330, SUCCESSOR_330), 1)
        + " AND "
        + ledger_row_sql(*KEEP_READINGS_MIGRATION)
        + ")"
    )


LAB_SITE_VIEWS_MIGRATION = (
    331,
    "331-lab-site-views.sql",
    "5edb3a86d1b62ffe60f9c5f8691256f8303dfb89866cc225100d10f4d5d34033",
)
# Eight views in the lab publisher's own schema, for its role alone. No seal moves.
SUCCESSOR_331 = SUCCESSOR_330


def sealed_sql_331():
    # Keep every 330 predicate and bind the exact 331 runner stamp with its seals.
    predecessor = sealed_sql_330()
    current = seal_profile_sql(330, SUCCESSOR_330)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(331, SUCCESSOR_331), 1)
        + " AND "
        + ledger_row_sql(*LAB_SITE_VIEWS_MIGRATION)
        + ")"
    )


WEEKLY_CHECK_READS_MIGRATION = (
    334,
    "334-review-reads-weekly-checks.sql",
    "6ba2be8c9c1ad37364ca0bd31359497ec2ee1a75f2a6378f8ae7f2685f99af6f",
)
# #2195: the ingestor's role may read crop_events, for the daily review. The api and ingestor seals move.
SUCCESSOR_334 = {
    **SUCCESSOR_331,
    "api": "60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e",
    "ingestor": "5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c",
}


def sealed_sql_334():
    # Keep every 331 predicate and bind the exact 334 runner stamp with its seals.
    predecessor = sealed_sql_331()
    current = seal_profile_sql(331, SUCCESSOR_331)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(334, SUCCESSOR_334), 1)
        + " AND "
        + ledger_row_sql(*WEEKLY_CHECK_READS_MIGRATION)
        + ")"
    )


WATER_POWER_MIGRATION = (
    335,
    "335-water-and-power-counted-right.sql",
    "22f5fde1a21ffea1765afcad19c1f3fd67826f6d2a2bc26d0905fabdeea10d6d",
)
# #2118, #2200, #2201: the water materializer and both energy views change. The api and ingestor seals move.
SUCCESSOR_335 = {
    **SUCCESSOR_334,
    "api": "7b7964bb180472a11a5bd5a053d416ead89993ac63d6483739a35ae87df82c9d",
    "ingestor": "333d0d3d36c6df132b57f0aa87f660a6d70ef552f42de4eaa48eab77691faf74",
}


def sealed_sql_335():
    # Keep every 334 predicate and bind the exact 335 runner stamp with its seals.
    predecessor = sealed_sql_334()
    current = seal_profile_sql(334, SUCCESSOR_334)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(335, SUCCESSOR_335), 1)
        + " AND "
        + ledger_row_sql(*WATER_POWER_MIGRATION)
        + ")"
    )


RETIRED_PARTS_MIGRATION = (
    336,
    "336-retired-parts.sql",
    "2fdaa7a2ded1d85ef28b1fa71d3da7efc3d2e60d89ae6a27f5c04885291100c4",
)
# #2118, #2203, #2187, #2279: retired parts leave. The digest function names three relations fewer and the MCP role loses
# its grant on the alert runbook table, so all three seals move.
SUCCESSOR_336 = {
    "api": "a949149ec3ba951586f0d8ab63ff4dcb7b302d264304b0a99dc85d4d15fb63d8",
    "ingestor": "5858089540bd2ca2723e93ccc820e47e5fe84c3e2ae2147c36631e417c5bc7fb",
    "mcp": "56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b",
}


def sealed_sql_336():
    # Keep every 335 predicate and bind the exact 336 runner stamp with its seals.
    predecessor = sealed_sql_335()
    current = seal_profile_sql(335, SUCCESSOR_335)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(336, SUCCESSOR_336), 1)
        + " AND "
        + ledger_row_sql(*RETIRED_PARTS_MIGRATION)
        + ")"
    )


DATABASE_LOGINS_MIGRATION = (
    337,
    "337-database-logins.sql",
    "129a888bb45f4b524999f3e52069a00e2bfdff03b269f6094152188ed5411bd2",
)
# Three logins that no seal reads: the metrics exporter gets one, the planner's and agent are off. The seals stay 336's.
SUCCESSOR_337 = SUCCESSOR_336


def sealed_sql_337():
    # Keep every 336 predicate and bind the exact 337 runner stamp with its seals.
    predecessor = sealed_sql_336()
    current = seal_profile_sql(336, SUCCESSOR_336)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(337, SUCCESSOR_337), 1)
        + " AND "
        + ledger_row_sql(*DATABASE_LOGINS_MIGRATION)
        + ")"
    )


API_RIGHTS_MIGRATION = (
    338,
    "338-api-login-loses-unused-rights.sql",
    "3065cea12d713fdc1fa96a94a75357a8216ba80d04480f7ef7156270b65c993b",
)
# #2210: the API's role keeps the rights of the routes that are left. The api and ingestor seals move.
SUCCESSOR_338 = {
    **SUCCESSOR_337,
    "api": "a4cf2c7721c544a6d1287e5e91e759c86aa229a1850db0475302c0c657368477",
    "ingestor": "8938ac1accf4d2d85f58621383f009c8fa63524f9daa406a0f3b1e2e91686950",
}


def sealed_sql_338():
    # Keep every 337 predicate, but close the two readers that the API's login had to be able to call, and bind the exact
    # 338 runner stamp with its seals.
    predecessor = sealed_sql_337()
    current = seal_profile_sql(337, SUCCESSOR_337)
    assert predecessor.count(current) == 1
    state = predecessor.replace(current, seal_profile_sql(338, SUCCESSOR_338), 1)
    for reader in ("fn_fixed_panel_native_route_measurement", "fn_physical_crop_band_evidence"):
        call = (
            f"has_function_privilege('verdify_api_runtime_login',to_regprocedure('public.{reader}(date,text)'),'EXECUTE')"
            " IS NOT DISTINCT FROM "
        )
        assert state.count(call + "TRUE") == 1
        state = state.replace(call + "TRUE", call + "FALSE")
    return "(" + state + " AND " + ledger_row_sql(*API_RIGHTS_MIGRATION) + ")"


FAST_READS_MIGRATION = (
    339,
    "339-fast-reads.sql",
    "4e30cfff3fa9d19940ff9237f2575ed55332a4db77d7693a5154a8cb35f8a56f",
)
# #2118, #2235: the lighting reads, the health score and one right of the dashboard. The api and ingestor seals move.
SUCCESSOR_339 = {
    **SUCCESSOR_338,
    "api": "6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224",
    "ingestor": "003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba",
}


def sealed_sql_339():
    # Keep every 338 predicate and bind the exact 339 runner stamp with its seals.
    predecessor = sealed_sql_338()
    current = seal_profile_sql(338, SUCCESSOR_338)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(339, SUCCESSOR_339), 1)
        + " AND "
        + ledger_row_sql(*FAST_READS_MIGRATION)
        + ")"
    )


TRUE_CHARTS_MIGRATION = (
    340,
    "340-true-charts.sql",
    "600e1ced1eab7c49ad4c3d963eca81f2aa43f27f189e385581e6b29549c5863d",
)
# #2197, #2118, #2235: a mark in the sensor registry and a view for Grafana, which no seal reads. The seals stay 339's.
SUCCESSOR_340 = SUCCESSOR_339


def sealed_sql_340():
    # Keep every 339 predicate and bind the exact 340 runner stamp with its seals.
    predecessor = sealed_sql_339()
    current = seal_profile_sql(339, SUCCESSOR_339)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(340, SUCCESSOR_340), 1)
        + " AND "
        + ledger_row_sql(*TRUE_CHARTS_MIGRATION)
        + ")"
    )


NO_READER_MIGRATION = (
    341,
    "341-objects-without-a-reader.sql",
    "208b2f2df4d2ff7b01c2dcda123da0b55a78520a290989729c85558d234fb034",
)
# #2230: views, functions and tables that nothing reads leave, and the digest function names less. All three seals move.
SUCCESSOR_341 = {
    "api": "c6ad369043e9ee987699bb310fff6ecad8bcb001d57d4a638b6c15e3a7233559",
    "ingestor": "2bbf769b8f88ae1f2f301f9935eff5c1274195334b9d6c3b04e128893f9ec7af",
    "mcp": "4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6",
}


def sealed_sql_341():
    # Keep every 340 predicate and bind the exact 341 runner stamp with its seals.
    predecessor = sealed_sql_340()
    current = seal_profile_sql(340, SUCCESSOR_340)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(341, SUCCESSOR_341), 1)
        + " AND "
        + ledger_row_sql(*NO_READER_MIGRATION)
        + ")"
    )


SHORT_LEDGERS_MIGRATION = (
    342,
    "342-short-ledgers.sql",
    "9bcaa06e24fca7a6117fda9c91ee637a79e913ef56b1ceaf05356aa269f7b5e3",
)
# #2204: the ingestor's ledgers keep 35 days, and slow queries are recorded for the owner. The seals stay 341's.
SUCCESSOR_342 = SUCCESSOR_341


def sealed_sql_342():
    # Keep every 341 predicate and bind the exact 342 runner stamp with its seals.
    predecessor = sealed_sql_341()
    current = seal_profile_sql(341, SUCCESSOR_341)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(342, SUCCESSOR_342), 1)
        + " AND "
        + ledger_row_sql(*SHORT_LEDGERS_MIGRATION)
        + ")"
    )


TIMESCALE_2_29_3_MIGRATION = (
    343,
    "343-timescaledb-2-29-3.sql",
    "9dd9225297da83ec7faf86b9c8233e8b99075958c6f0f9c0a73fff9201922610",
)
# #2390: TimescaleDB 2.29.3 and pgvector 0.8.7. Only the MCP seal moves: it hashes two functions of TimescaleDB.
SUCCESSOR_343 = {
    **SUCCESSOR_342,
    "mcp": "dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07",
}


def sealed_sql_343():
    # Keep every 342 predicate and bind the exact 343 runner stamp with its seals.
    predecessor = sealed_sql_342()
    current = seal_profile_sql(342, SUCCESSOR_342)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(343, SUCCESSOR_343), 1)
        + " AND "
        + ledger_row_sql(*TIMESCALE_2_29_3_MIGRATION)
        + ")"
    )


INGESTOR_READS_MIGRATION = (
    344,
    "344-stored-run-times.sql",
    "3650dde1e6a94d350774e2fc03c33d3339a684e6c52bd513f187eb2f9ed8c238",
)
# #2410, #2193: three relations that the ingestor's role may read. The ordinary seals hash the grants on them.
SUCCESSOR_344 = {
    **SUCCESSOR_343,
    "api": "0000000000000000000000000000000000000000000000000000000000000000",
    "ingestor": "1111111111111111111111111111111111111111111111111111111111111111",
}


def sealed_sql_344():
    # Keep every 343 predicate and bind the exact 344 runner stamp with its seals.
    predecessor = sealed_sql_343()
    current = seal_profile_sql(343, SUCCESSOR_343)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(344, SUCCESSOR_344), 1)
        + " AND "
        + ledger_row_sql(*INGESTOR_READS_MIGRATION)
        + ")"
    )


GREENHOUSE_ROW_MIGRATION = (
    345,
    "345-controller-address-leaves-the-table.sql",
    "39a1294e441e26d8ad73040befa9182dd97540cc3dd8d95280e6194b04643e1b",
)
# #2370: the greenhouse row without the columns of the controller connection.
SUCCESSOR_345 = {
    **SUCCESSOR_344,
    "api": "345a345a345a345a345a345a345a345a345a345a345a345a345a345a345a345a",
    "ingestor": "345b345b345b345b345b345b345b345b345b345b345b345b345b345b345b345b",
    "mcp": "345c345c345c345c345c345c345c345c345c345c345c345c345c345c345c345c",
}


def sealed_sql_345():
    # Keep every 344 predicate and bind the exact 345 runner stamp with its seals.
    predecessor = sealed_sql_344()
    current = seal_profile_sql(344, SUCCESSOR_344)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(345, SUCCESSOR_345), 1)
        + " AND "
        + ledger_row_sql(*GREENHOUSE_ROW_MIGRATION)
        + ")"
    )


UNWRITTEN_TABLES_MIGRATION = (
    346,
    "346-tables-without-a-writer.sql",
    "07621722e9f4dc3c653d6825e26461a5ab04395a976cdee980dcd472b20277f1",
)
# #2370: the digest no longer names the tables that go, and the logins lose rights that no program uses.
SUCCESSOR_346 = {
    **SUCCESSOR_345,
    "api": "346a346a346a346a346a346a346a346a346a346a346a346a346a346a346a346a",
    "ingestor": "346b346b346b346b346b346b346b346b346b346b346b346b346b346b346b346b",
    "mcp": "346c346c346c346c346c346c346c346c346c346c346c346c346c346c346c346c",
}


def sealed_sql_346():
    # Keep every 345 predicate and bind the exact 346 runner stamp with its seals.
    predecessor = sealed_sql_345()
    current = seal_profile_sql(345, SUCCESSOR_345)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(346, SUCCESSOR_346), 1)
        + " AND "
        + ledger_row_sql(*UNWRITTEN_TABLES_MIGRATION)
        + ")"
    )


BACKUP_LOGINS_MIGRATION = (
    347,
    "347-backup-logins.sql",
    "d620c5ce29ccfcdbd1eea7945d9e97bc03d178f698e73293151a4287a49c0899",
)
# The logins of the nightly dump and the base backup. No seal reads them.
SUCCESSOR_347 = SUCCESSOR_346


def sealed_sql_347():
    # Keep every 346 predicate and bind the exact 347 runner stamp with its seals.
    predecessor = sealed_sql_346()
    current = seal_profile_sql(346, SUCCESSOR_346)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(347, SUCCESSOR_347), 1)
        + " AND "
        + ledger_row_sql(*BACKUP_LOGINS_MIGRATION)
        + ")"
    )


SHORT_VIEWS_MIGRATION = (
    348,
    "348-equipment-runtime-reads-its-days.sql",
    "269c82ea3833a2c80a297f14cc3446be3a3f62ed17d6e7a0cc2f989becf14ee0",
)
# #2410: the seals contain the text of the two views.
SUCCESSOR_348 = {
    **SUCCESSOR_347,
    "api": "348a348a348a348a348a348a348a348a348a348a348a348a348a348a348a348a",
    "ingestor": "348b348b348b348b348b348b348b348b348b348b348b348b348b348b348b348b",
    "mcp": "348c348c348c348c348c348c348c348c348c348c348c348c348c348c348c348c",
}


def sealed_sql_348():
    # Keep every 347 predicate and bind the exact 348 runner stamp with its seals.
    predecessor = sealed_sql_347()
    current = seal_profile_sql(347, SUCCESSOR_347)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(348, SUCCESSOR_348), 1)
        + " AND "
        + ledger_row_sql(*SHORT_VIEWS_MIGRATION)
        + ")"
    )


UNUSED_ROLES_MIGRATION = (
    349,
    "349-unused-logins-leave.sql",
    "7ce49d1bd245b2e55c52eed74292f5f53ec71a2c16409b578e4da86ee394c4f8",
)
# #2118: four unused roles and one right of the api go.
SUCCESSOR_349 = {
    **SUCCESSOR_348,
    "api": "349a349a349a349a349a349a349a349a349a349a349a349a349a349a349a349a",
    "ingestor": "349b349b349b349b349b349b349b349b349b349b349b349b349b349b349b349b",
}


def sealed_sql_349():
    # Keep every 348 predicate and bind the exact 349 runner stamp with its seals.
    predecessor = sealed_sql_348()
    current = seal_profile_sql(348, SUCCESSOR_348)
    assert predecessor.count(current) == 1
    return (
        "("
        + predecessor.replace(current, seal_profile_sql(349, SUCCESSOR_349), 1)
        + " AND "
        + ledger_row_sql(*UNUSED_ROLES_MIGRATION)
        + ")"
    )


def sealed_sql():
    """The state after this image's newest migration. The migrate hook runs before this check, so no earlier state can
    hold here, and to compute all of them took over a minute."""
    return globals()[max(name for name in globals() if re.fullmatch(r"sealed_sql_\d{3}", name))]()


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
