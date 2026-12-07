"""Exact330 delivery (#1543): the four retired runtime roles and the code-only schemas of their duties are dropped.

verdify_writer_watchdog_runtime(_login) and verdify_ha_backfill_runtime(_login) have no consumer and, since 328, no
credential; the bootstrap contracts accept their absence since #2073. 330 drops the two schemas' six views and eight
functions, the two schemas and the four roles, every object by name and every DROP RESTRICT (no CASCADE), and revokes
the HA backfill role's two bloom-function grants by name (no DROP OWNED, no REASSIGN OWNED: the roles own nothing).
Its predecessor block refuses, before anything is dropped, any object with storage or any unlisted object in the two
schemas, any owned object, session, membership, grantor or unlisted privilege of the four roles. No seal moves.
The recreate text is db/rollback/330-recreate-retired-runtime-roles.sql, every statement copied from 268, 276, 327 and
328. test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical
copy of production that measured the seals and ran db/qualification/330-retired-runtime-roles-dropped-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 329
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
LOGINS = ("verdify_writer_watchdog_runtime_login", "verdify_ha_backfill_runtime_login")
DUTY_ROLES = ("verdify_writer_watchdog_runtime", "verdify_ha_backfill_runtime")
SCHEMAS = ("verdify_ha_backfill_runtime", "verdify_writer_watchdog_runtime")
VIEWS = ("climate", "diagnostics", "energy", "equipment_state", "setpoint_snapshot", "system_state")
HA_FUNCTIONS = tuple(f"verdify_ha_backfill_runtime.fn_insert_{view}()" for view in VIEWS)
WATCHDOG_FUNCTIONS = ("verdify_writer_watchdog_runtime.fn_attest_login()", "verdify_writer_watchdog_runtime.fn_sweep")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("dropped330_delivery", "c0-migration-delivery.py")
six = load("dropped330_six", "bootstrap-six-runtime-roles.py")
maintenance = load("dropped330_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("dropped330_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_330
SOURCE = MIGRATION.read_text()
ROLLBACK = ROOT / "db/rollback/330-recreate-retired-runtime-roles.sql"
NATIVE = ROOT / "db/qualification/330-retired-runtime-roles-dropped-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/330-retired-runtime-roles-dropped-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 331)]


def uncommented(text):
    return re.sub(r"--[^\n]*", "", text)


BODY = uncommented(SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0])
PRED_BLOCK = SOURCE[SOURCE.index("DO $predecessor$") : SOURCE.index("END $predecessor$;")]
SUCCESSOR_BLOCK = SOURCE[SOURCE.index("DO $successor$") :]


def later():
    return [c0.SUCCESSOR_254] + [getattr(c0, f"SUCCESSOR_{n}") for n in NUMBERS]


def files():
    return {getattr(c0, f"SUCCESSOR_{n}"): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in NUMBERS}


def registered(n):
    digests = getattr(c0, f"SUCCESSOR_{n}_DIGESTS")
    return {"api": digests[API], "ingestor": digests[INGESTOR], "mcp": getattr(c0, f"SUCCESSOR_{n}_MCP_DIGEST")}


def statements(text):
    return [" ".join(s.split()) for s in re.sub(r"'(?:[^']|'')*'", "''", text).split(";") if s.strip()]


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_330_SHA256 == six.RETIRED_ROLES_DROPPED_MIGRATION[2]
    assert six.RETIRED_ROLES_DROPPED_MIGRATION[:2] == (330, c0.SUCCESSOR_330)
    assert c0.SUCCESSOR_330 == "330-retired-runtime-roles-dropped.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="330 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_330: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["330-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_330 == predecessor
    assert registered(330) == registered(PREDECESSOR) == {k: six.SUCCESSOR_330[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(330, six.SUCCESSOR_330), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.RETIRED_ROLES_DROPPED_MIGRATION) + ")"
    assert six.sealed_sql_330() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=330" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_330()) == 1
    assert (
        '"330-retired-runtime-roles-dropped.sql",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    )
    assert "tests/test_330_retired_runtime_roles_dropped_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact329_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(330).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'330 refuses an unqualified predecessor'" in SOURCE and "'330 changed a runtime boundary'" in SOURCE
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_predecessor_refuses_storage_unlisted_objects_ownership_sessions_and_grants_before_any_drop():
    # Guard 1: nothing is dropped before the whole predecessor block has passed.
    code = uncommented(SOURCE)
    assert code.index("END $predecessor$;") < code.index("DROP ")
    # The named schemas hold no relation with storage, hypertable or continuous aggregate, and only the listed code.
    assert "c.relkind <> 'v'" in PRED_BLOCK
    assert "_timescaledb_catalog.hypertable h WHERE h.schema_name = ANY(v_schemas)" in PRED_BLOCK
    for column in ("user_view_schema", "partial_view_schema", "direct_view_schema"):
        assert f"a.{column} = ANY(v_schemas)" in PRED_BLOCK
    assert "v_objects IS DISTINCT FROM v_expected" in PRED_BLOCK
    for view in VIEWS:
        assert f"'view verdify_ha_backfill_runtime.{view}'" in PRED_BLOCK
    # Nothing outside depends on them; the roles own nothing, hold only listed grants, are members and grantors of
    # nothing but the two login memberships, have no session and nothing in another database refers to them.
    assert "an object outside the retired duty schemas depends on them" in PRED_BLOCK
    assert "s.deptype <> 'a'" in PRED_BLOCK and "pg_catalog.current_database()" in PRED_BLOCK
    assert "pg_catalog.pg_database d JOIN pg_catalog.pg_roles r ON r.oid = d.datdba" in PRED_BLOCK
    assert "pg_catalog.pg_default_acl" in PRED_BLOCK
    assert "v_grants IS DISTINCT FROM v_expected_grants" in PRED_BLOCK
    assert "m.grantor IN" in PRED_BLOCK and "pg_catalog.pg_stat_activity a WHERE a.usename = ANY(v_roles)" in PRED_BLOCK
    assert "a.rolpassword IS NULL AND a.rolvaliduntil < pg_catalog.now()" in PRED_BLOCK
    # No other role, PUBLIC included, holds a privilege on the two schemas or anything in them (a hand grant).
    other = PRED_BLOCK[PRED_BLOCK.index("-- No role but the owner and the four") :]
    other = other[: other.index("END IF;")]
    for acl in ("n.nspacl", "c.relacl", "t.attacl", "p.proacl", "t.typacl IS NOT NULL"):
        assert acl in other, acl
    assert (
        "g.grantee NOT IN (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = 'verdify' OR rolname = ANY(v_roles))"
        in other
    )
    assert other.index("aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner)))") > 0
    for role in (*LOGINS, *DUTY_ROLES):
        assert f"'{role}'" in PRED_BLOCK, role


def test_the_body_drops_only_named_code_schemas_and_roles_and_revokes_by_name():
    body = statements(BODY)
    views = ", ".join(f"verdify_ha_backfill_runtime.{view}" for view in VIEWS)
    functions = ", ".join(
        [
            *HA_FUNCTIONS,
            "verdify_writer_watchdog_runtime.fn_attest_login()",
            "verdify_writer_watchdog_runtime.fn_sweep(text, bigint)",
        ]
    )
    assert body == [
        f"DROP VIEW {views} RESTRICT",
        f"DROP FUNCTION {functions} RESTRICT",
        "DROP SCHEMA verdify_ha_backfill_runtime, verdify_writer_watchdog_runtime RESTRICT",
        "REVOKE EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement), "
        "_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[]) "
        "FROM verdify_ha_backfill_runtime",
        "DROP ROLE " + ", ".join([*LOGINS, *DUTY_ROLES]),
    ]
    code = re.sub(r"'(?:[^']|'')*'", "''", uncommented(SOURCE)).upper()
    # Guards 2 and 3: no CASCADE anywhere, no DROP OWNED, no REASSIGN, no table, data or credential statement.
    for forbidden in (
        r"\bCASCADE\b",
        r"\bDROP\s+OWNED\b",
        r"\bREASSIGN\b",
        r"\bDROP\s+TABLE\b",
        r"\bTRUNCATE\b",
        r"\bDELETE\s+FROM\b",
        r"\bINSERT\s+INTO\b",
        r"\bUPDATE\s+\w",
        r"\bPASSWORD\b",
        r"\bGRANT\s",
    ):
        assert not re.search(forbidden, code), forbidden


def test_successor_proves_the_roles_and_schemas_gone_and_everyone_else_unchanged():
    assert "rolname ~ '^verdify_(writer_watchdog|ha_backfill)_runtime(_login)?$'" in SUCCESSOR_BLOCK
    for schema in SCHEMAS:
        assert f"to_regnamespace('{schema}') IS NOT NULL" in SUCCESSOR_BLOCK
    assert "AND a.grantee <> p.proowner)<>14" in SUCCESSOR_BLOCK
    assert "a.rolcanlogin AND a.rolpassword IS NOT NULL AND a.rolvaliduntil IS NULL)<>10" in SUCCESSOR_BLOCK


def test_the_rollback_recreates_everything_from_its_source_migrations():
    """Guard 4: the recreate text is in the repository, every statement copied from 268, 276, 327 or 328."""
    text = ROLLBACK.read_text()
    sources = {
        n: (ROOT / "db/migrations" / name).read_text()
        for n, name in (
            (268, "268-six-runtime-workload-role-boundaries.sql"),
            (276, "276-ordinary-maintenance-runtime-boundaries.sql"),
            (327, "327-compressed-chunk-readers-and-forecast-facade.sql"),
            (328, "328-retired-runtime-logins-lose-their-credentials.sql"),
        )
    }
    narrowed_bloom = (
        "GRANT EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),\n"
        "    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])\n"
        "    TO verdify_ha_backfill_runtime;"
    )
    assert narrowed_bloom in text
    code = text.replace(narrowed_bloom, "")
    chunks = [c.strip() for c in re.split(r"\n\s*\n", uncommented(code)) if c.strip()]
    for chunk in chunks:
        assert any(chunk in source for source in sources.values()), chunk[:120]
    for role in (*DUTY_ROLES, *LOGINS):
        assert f"CREATE ROLE {role} " in text, role
    for view in VIEWS:
        assert f"CREATE VIEW verdify_ha_backfill_runtime.{view} " in text
        assert f"CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.{view} " in text
    for function in (*HA_FUNCTIONS, *WATCHDOG_FUNCTIONS):
        assert f"CREATE FUNCTION {function.removesuffix('()')}(" in text, function
    # The watchdog bodies are the ones the maintenance contract bound before #2073.
    for signature, (sha, _) in maintenance.FUNCTIONS.items():
        if maintenance.retired_function(signature):
            name = signature.split("(")[0]
            match = re.search(r"CREATE FUNCTION " + re.escape(name) + r"\(.*?AS (\$\w+\$)(.*?)\1", text, re.S)
            assert match and hashlib.sha256(match.group(2).encode()).hexdigest() == sha, signature
    assert "PASSWORD NULL VALID UNTIL '1970-01-01 00:00:00+00'" in text and "PASSWORD '" not in text
    assert str(ROLLBACK.relative_to(ROOT)) in SOURCE


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM"):
        assert not re.search(forbidden, code), forbidden
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name


def test_native_fixture_evaluates_both_bootstrap_contracts_after_the_drop():
    """330 commits in the migrate hook before the two bootstrap hooks run, so the qualification evaluates both
    contracts, exactly as the hooks send them, on the catalog 330 leaves. The fixture is generated."""
    text = NATIVE.read_text()
    assert text.startswith("-- GENERATED by scripts/gen-330-qualification-fixture.py")
    contracts = text[text.index("DO $contracts$") : text.index("END $contracts$;")]
    assert text.index("END $dropped$;") < text.index("DO $contracts$")
    # The six-role hook: the sealed chain through 330's profile, and the role contract.
    assert six.sealed_sql_330() in contracts and six.admin_role_contract_sql() in contracts
    # The maintenance hook: every active duty's checks, the retired duties' no-credential checks, every active function.
    for duty in maintenance.ACTIVE_DUTIES:
        for check in maintenance.duty_checks(duty):
            assert check in contracts, duty
    for duty in (*maintenance.RETIRED_DUTIES, *six.RETIRED_DUTIES):
        assert six.retired_login_sql(duty) in contracts, duty
    for signature, (sha, definer) in maintenance.FUNCTIONS.items():
        if not maintenance.retired_function(signature):
            assert maintenance.function_check(signature, sha, definer) in contracts, signature
    assert contracts.count("IS DISTINCT FROM TRUE THEN") == 2


def test_native_fixture_is_its_generators_output():
    assert NATIVE.read_text() == load("dropped330_fixture_gen", "gen-330-qualification-fixture.py").render()


def test_native_fixture_reads_the_catalog_only():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(
        r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", re.sub(r"'[^']*'", "''", uncommented(text))
    )
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact330 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "330 native qualification pending: with production at 329, run scripts/qualify-migration-successor.py "
        "db/migrations/330-retired-runtime-roles-dropped.sql --native-fixture "
        "db/qualification/330-retired-runtime-roles-dropped-fixture.sql --fixture "
        "tests/fixtures/330-retired-runtime-roles-dropped-native-qualification.json (on a disposable copy; every "
        "session rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_330
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_330_SHA256
    assert evidence["qualified_successor"] == registered(330) == registered(PREDECESSOR)
    assert evidence["qualified_successor"] == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True and evidence["compressed_readers"]["failures"] == []
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
