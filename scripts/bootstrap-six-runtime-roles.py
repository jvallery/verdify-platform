#!/usr/bin/env python3
"""Initial-only verifier bootstrap for #643; never rotate an existing verifier."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile

DUTIES = ("grafana", "setpoint_server", "lab_publisher", "vision")

# The one database state that both role hooks accept: the state after this image's newest migration. The migrate hook runs
# before them, so no earlier state can hold here.
# A new migration adds its row at the end of LEDGER and, where it moves a seal, the digest that
# scripts/qualify-migration-successor.py measured in SEALS. Nothing else in this file changes.
SEALS = {
    "api": "cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187",
    "ingestor": "05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007",
    "mcp": "be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877",
}
# (number, file, SHA-256) of each migration that the runner must have stamped.
LEDGER = (
    (
        268,
        "268-six-runtime-workload-role-boundaries.sql",
        "aed9c4e562ff0420e315d14211224d1fff6469b9e0d2a541aedbc0bc562447e0",
    ),
    (270, "270-facility-safe-ops-projection.sql", "672d1afa92e37f243d5893fbd57cd2b84e86ea19c1c79d3975c04dfd39663532"),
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
    (
        274,
        "274-qualified-physical-crop-band-publication.sql",
        "0b939df1a79e3ce71835e59aedb5d1898805cd43cae72b79fa905f77067a8e4f",
    ),
    (
        275,
        "275-lighting-minutes-policy-bounded-jit.sql",
        "f4f8da110236461680f41770bad766a7e28b1a6db1982ecc632e93930a375dc4",
    ),
    (
        276,
        "276-ordinary-maintenance-runtime-boundaries.sql",
        "7509d3f84e64c92ef0539be15c3a64c4fb60f9f84bb2e053b4246d9ae4331764",
    ),
    (
        277,
        "277-realized-solar-night-readback-timeline.sql",
        "a8a0bc063bd655d2e96dd3d424768169edb4ea714c7a1b51dca2b41cc39b29a1",
    ),
    (
        278,
        "278-grafana-public-saved-query-bounds.sql",
        "3ba5b19da2695d6656cfd5174dac0028eba917738f5498b83af0914ec5d86312",
    ),
    (
        279,
        "279-authentic-meter-source-clock-consumers.sql",
        "e610493bc9c8b9ec376b520e0c304f7bbd9f4d73d6d98e765e54408758eb3114",
    ),
    (280, "280-desired-state-activity-log.sql", "44531a0c3a9ddd48f64ce639f9f9f1c2d0f948960ba65a68943d5947881b8bfe"),
    (281, "281-irrigation-minutes-by-zone.sql", "45a6d18db74d6ae5f3744049b77a91f9fc243a099483949eb369a6a0e8d2f3f8"),
    (282, "282-dashboard-runtime-login.sql", "b58f0df3b66f79dc968aee502d41b4860e269285c5369dc0a06273c44908377a"),
    (283, "283-irrigation-tables.sql", "0b07a5042edc29cb90da4c800da6514e47517240d765c0da0217b68cc7fe92c2"),
    (284, "284-dashboard-runtime-grants.sql", "559d8260ec7138a3bec502f7b29f50587f6a752cc5144fa31e15b406c4ddcaf4"),
    (285, "285-daily-scorecard-view.sql", "89db770e96f030d2836fe033dce035e8c244d7b08a52c7f6ac378f5526c9ca77"),
    (286, "286-lighting-policy-ignores-manual.sql", "6bacb419d3aa6d1d16f05c5a1d451f78001db1cedf3315539853f69bf3144eee"),
    (287, "287-retire-high-wind-rule.sql", "c95444af3859465b89b6d3659de6aad2b91a00ade552ecfdca3072beec516933"),
    (
        288,
        "288-retire-irrigation-registry-rows.sql",
        "124d2b86136db77eb453fb854485cb2248a994e55dd12711c2b833b9c54245f2",
    ),
    (289, "289-alert-silences.sql", "e9173348a9476a69b6ca7285cdfd1e14820ac00af373fa37f6b0e32104314475"),
    (290, "290-band-compliance.sql", "557d8d03a61a284e05e1b9bc26db7e3748898531ea7b80f0a6b4e458c922e6be"),
    (291, "291-energy-daily-load-magnitude.sql", "afd21ce741451d2530f78e94fb82bf1f7a3159476350cd6eb527a1543ae664ae"),
    (293, "293-crop-plantings.sql", "fe591976baeb81eb7676b6ff3198a9f370ba6bb7db8f69218c1d5f47ddbd48b7"),
    (294, "294-cortex-planner-shadow-storage.sql", "99e1feb22a465bafb7adf5852fec5def47357a5b9cd6bd15314c93c02697bb5d"),
    (296, "296-knowledge-embeddings-cortex.sql", "aec163e31534e28d7ffd2e5b4bc0402819c8096c70d1d5ab28a804dec795d40d"),
    (301, "301-greenhouse-brief.sql", "24945842499e5d907d2c49ef4cbf4e57ada2f29b297c9744edd055421f7d0e1d"),
    (302, "302-planner-section-reads.sql", "a18aeb0588b5f4e56b7a78ce3dea7c592873b9fae54f0701c45f6d9bbbd8f3bf"),
    (303, "303-soil-targets-configurable.sql", "fa983725905c01373290a490cd557fda86841a3c84cdee0f965513f924a3af97"),
    (304, "304-water-day-local-end.sql", "1d89d1807dcbb19905ad147f8c0596d6066df48733dd5103739e28529003d901"),
    (305, "305-band-nightly-dryout.sql", "4e2db419f15541080310ca99782f38f298b17d8318b845a997b88672799b971e"),
    (306, "306-vpd-envelope-sql-mirror.sql", "6d87f428b317cac9b4179f191d8342d897c29bd2b3046d6e61bb41e11bc41094"),
    (307, "307-climate-ppfd-column.sql", "8f6b6c9baaa5652d89bf6a48b3cd503df1c14d360181e0f1bfdbe0e53349d544"),
    (308, "308-dli-canopy-ppfd.sql", "564c6df281c836a19a4632caf6ed001832bbd1d5da5749b8a5d607a1bb4a752d"),
    (309, "309-one-band-retirement.sql", "65c356059893386dd49aa2531555875f287272e33f48aba46c6d082cfd25b0d1"),
    (310, "310-daily-record.sql", "2f0aa50d6ff2401cc08e734214ca73fdac0ea279a495b1846f2b37fdabe3acd1"),
    (311, "311-one-compliance-definition.sql", "b53904cde320fc4a2543017c4d5733bc31528fd4a4c57e8c68e940b394c935f7"),
    (312, "312-operator-metrics-reads.sql", "66e6bfe12302b2d2756514a2c9903f05e728b1326d6c21aee07362baeca7afa2"),
    (313, "313-planner-review.sql", "933d856e07503d36115b744eea09b4208e688ad2bbec06f48692e2a850d58e0b"),
    (
        314,
        "314-controller-health-and-gap-ledger.sql",
        "568e0f739d735693c019c7e0bd673820ca5a1eff318e57cc23e6d409c5be680f",
    ),
    (
        315,
        "315-replayed-gaps-counter-check-and-health.sql",
        "a5cadbc8645f7ee3fde65c41e8709b6dba6295dce1fa4f3406237f081dd49fff",
    ),
    (316, "316-experiment-v2-and-shadow-drops.sql", "8439a0e4d9c6cc2809a4a6f61b1a217e2e6ffba1320cad2f55c9582baf56924c"),
    (
        317,
        "317-served-band-readers-and-relay-record.sql",
        "83aed4a2c57f9a70225b70ecaa44bdc89ca9f8fe5e4bfac9b41da70c1880eed4",
    ),
    (318, "318-retire-plan-cycle-lessons.sql", "58910b66c5f9bcc2b771d7b3ae43e084e122e990095bd083f60647860f9368b3"),
    (
        319,
        "319-band-divergence-mode-ignores-partial-rows.sql",
        "6ea156b44640b7ceb3255126584a57676e1fd7139f35358a3f17e8412d3e9f77",
    ),
    (320, "320-dashboard-projections.sql", "71deafa19652c44c110e8f7370db4cb5bbfa359853301dd69a680bb26cbcbfc1"),
    (
        321,
        "321-ingestor-gap-and-compliance-reads-water-reset-delta.sql",
        "614190ef3f32c728d8ca667e854d0559c36573ab204c9ef03851d57395787a5c",
    ),
    (322, "322-sen0604-wall-soil-telemetry.sql", "01763312b7a46a538698adcccd3667970a4d581e0fa7ade54023290589c94a97"),
    (323, "323-timescaledb-2-29-2.sql", "37b54b7544b9527c677b226cd29ccd79fc1cd90be4afbb4099577cd9de6b227f"),
    (324, "324-frozen-climate-rows-not-graded.sql", "3349f9fe67b74e06581ba8b1f7625f9bd64ba264cdfb7daac1974a749b4da690"),
    (325, "325-bloom-sparse-index-readers.sql", "9123bca8353738e9f17516cded4dab19cea4550484a5e4f2806dee6cd2b2d7dd"),
    (326, "326-per-probe-band-compliance.sql", "8221f5ffbbbfc444e49f37a16c293e93648b2cd775a3141c48ea10436cf631ce"),
    (
        327,
        "327-compressed-chunk-readers-and-forecast-facade.sql",
        "a9b88c0f3cf2c2fef1eada713d54abf6304ca3c43c83b26d6d487c1edf3796f7",
    ),
    (
        328,
        "328-retired-runtime-logins-lose-their-credentials.sql",
        "393ac4cf92a9c566c5b4624ad3a427e2d8e9f046b5ccc0839724e7735a962e01",
    ),
    (
        329,
        "329-grafana-water-attribution-facade.sql",
        "11982ccd5d1a096f321d151fbcd4273aee1c2a842be45328b70c6da9324e52d1",
    ),
    (
        330,
        "330-keep-climate-and-energy-readings.sql",
        "9b9c83954b493a9d6cdb6837c8ae99ca957dce8ab141315085723157d9e299db",
    ),
    (331, "331-lab-site-views.sql", "5edb3a86d1b62ffe60f9c5f8691256f8303dfb89866cc225100d10f4d5d34033"),
    (334, "334-review-reads-weekly-checks.sql", "6ba2be8c9c1ad37364ca0bd31359497ec2ee1a75f2a6378f8ae7f2685f99af6f"),
    (335, "335-water-and-power-counted-right.sql", "22f5fde1a21ffea1765afcad19c1f3fd67826f6d2a2bc26d0905fabdeea10d6d"),
    (336, "336-retired-parts.sql", "2fdaa7a2ded1d85ef28b1fa71d3da7efc3d2e60d89ae6a27f5c04885291100c4"),
    (337, "337-database-logins.sql", "129a888bb45f4b524999f3e52069a00e2bfdff03b269f6094152188ed5411bd2"),
    (338, "338-api-login-loses-unused-rights.sql", "3065cea12d713fdc1fa96a94a75357a8216ba80d04480f7ef7156270b65c993b"),
    (339, "339-fast-reads.sql", "4e30cfff3fa9d19940ff9237f2575ed55332a4db77d7693a5154a8cb35f8a56f"),
    (340, "340-true-charts.sql", "600e1ced1eab7c49ad4c3d963eca81f2aa43f27f189e385581e6b29549c5863d"),
    (341, "341-objects-without-a-reader.sql", "208b2f2df4d2ff7b01c2dcda123da0b55a78520a290989729c85558d234fb034"),
    (342, "342-short-ledgers.sql", "9bcaa06e24fca7a6117fda9c91ee637a79e913ef56b1ceaf05356aa269f7b5e3"),
    (343, "343-timescaledb-2-29-3.sql", "9dd9225297da83ec7faf86b9c8233e8b99075958c6f0f9c0a73fff9201922610"),
    (344, "344-stored-run-times.sql", "f91f59d67e9dab22425a63fc3cad34c73a41672b9ed40374746cd83f7502147b"),
    (
        345,
        "345-controller-address-leaves-the-table.sql",
        "a1c5db9c46f476c5e327b1ab3b9543d52adef0204d78875bdea56a5c0aeae9cc",
    ),
    (346, "346-tables-without-a-writer.sql", "d0d8fb2800cbdbeab3c10d256edd1ad8441dbe335ce56913ec5ceccdafecbfc2"),
    (347, "347-backup-logins.sql", "27d9a9e372038f9f067ae82bb46fe9e095d0b02a92e70ffac56567343828f3c5"),
    (
        348,
        "348-equipment-runtime-reads-its-days.sql",
        "ef1659a8cae3d658243eea86056f11370ed61b8bdd8856bf20c8a2bd2d72f10b",
    ),
    (349, "349-unused-logins-leave.sql", "3a1c3b948fa2b116b9aae39a03a92a5000fbe0e6361c8b0df60c161c08757d25"),
    (350, "350-chart-data-projections.sql", "82e34fce326298c8e77c0035800f417b2adcb7673e2567ca6e49c389f96b115e"),
    (351, "351-chart-function-grants.sql", "819314be5da218f5851affb9663358af9e417dce65c479fc5e434f02e0a9a000"),
    (352, "352-chart-state-projections.sql", "c9a15f9a841f9bfdd19b7c786c38e29360364453436ff5392f0610efdc93484c"),
    (353, "353-bounded-chart-views.sql", "3a58b4ef6e69545c4c354d0bc39b39aa6e43b5af0e494516131733b9c3f23699"),
    (354, "354-disease-risk-hours.sql", "f4c4396ece2d64d3791ff75d7cb71e22a1fe585cdbf138b10c01388b888f0d7f"),
    (355, "355-equipment-health-freshness.sql", "1cf40501125278290099e22401606a9ae17dad6a74cf5491a8b0e124ae21afab"),
    (356, "356-coarser-site-constants.sql", "ae373847e1db5770d02928f9810ec496d45f373df2be6c623a56a891a8c832d4"),
    (357, "357-mcp-band-read-only.sql", "9f8d92827496209183782757ef4f88a10be5e6e5dad69fb3b52a90e97d1343b2"),
    (358, "358-partial-days-and-empty-scores.sql", "2e8b968e939e3cba50db4d7306023daf1267273c98019c45f51ecea42c91bcb9"),
)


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
