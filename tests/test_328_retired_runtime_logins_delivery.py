"""Exact328 delivery (#1543): the two retired runtime logins lose their credentials.

verdify_writer_watchdog_runtime_login and verdify_ha_backfill_runtime_login have no consumer and no delivered
credential but still held SCRAM verifiers. 328 sets PASSWORD NULL and an expiry in the past on both. They keep LOGIN,
their one membership and their search_path, because the six-role and maintenance bootstrap contracts require those of
every duty login; dropping the roles waits for those contracts to be restructured. No seal moves.
test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production that measured the seals and ran db/qualification/328-retired-runtime-logins-lose-their-credentials-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 327
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
RETIRED = ("verdify_writer_watchdog_runtime_login", "verdify_ha_backfill_runtime_login")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("retired328_delivery", "c0-migration-delivery.py")
six = load("retired328_six", "bootstrap-six-runtime-roles.py")
maintenance = load("retired328_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("retired328_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_328
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/328-retired-runtime-logins-lose-their-credentials-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/328-retired-runtime-logins-lose-their-credentials-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 329)]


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


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_328_SHA256 == six.RETIRED_CREDENTIALS_MIGRATION[2]
    assert (
        six.RETIRED_CREDENTIALS_MIGRATION[:2]
        == (328, c0.SUCCESSOR_328)
        == (
            328,
            "328-retired-runtime-logins-lose-their-credentials.sql",
        )
    )
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="328 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_328: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["328-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_328 == predecessor
    assert registered(328) == registered(PREDECESSOR) == {k: six.SUCCESSOR_328[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(328, six.SUCCESSOR_328), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.RETIRED_CREDENTIALS_MIGRATION) + ")"
    assert six.sealed_sql_328() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=328" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_328()) == 1
    assert (
        '"328-retired-runtime-logins-lose-their-credentials.sql",'
        in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    )
    assert "tests/test_328_retired_runtime_logins_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact327_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(328).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'328 refuses an unqualified predecessor'" in SOURCE and "'328 changed a runtime boundary'" in SOURCE
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_predecessor_refuses_sessions_owned_objects_and_other_databases():
    for role in (*RETIRED, "verdify_writer_watchdog_runtime", "verdify_ha_backfill_runtime"):
        assert PRED_BLOCK.count(f"'{role}'") >= 3, role
    assert "pg_catalog.pg_stat_activity" in PRED_BLOCK
    assert "s.deptype <> 'a'" in PRED_BLOCK and "s.dbid NOT IN (0," in PRED_BLOCK
    assert "pg_catalog.pg_database d JOIN pg_catalog.pg_roles r ON r.oid = d.datdba" in PRED_BLOCK


def test_the_body_only_removes_the_two_verifiers_and_expires_the_two_logins():
    statements = [" ".join(s.split()) for s in re.sub(r"'(?:[^']|'')*'", "''", BODY).split(";") if s.strip()]
    assert statements == [f"ALTER ROLE {login} PASSWORD NULL VALID UNTIL ''" for login in RETIRED]
    assert BODY.count("VALID UNTIL '1970-01-01 00:00:00+00'") == 2
    code = uncommented(SOURCE).upper()
    # LOGIN stays: the bootstrap contracts require it of every duty login, retired or not.
    for forbidden in ("NOLOGIN", "DROP ", "REVOKE", "GRANT ", "DELETE", "INSERT", "TRUNCATE", "CREATE "):
        assert forbidden not in code, forbidden
    assert "r.rolcanlogin AND r.rolinherit" in six.identity_sql("x", "y")
    assert "AND r.rolcanlogin" in SUCCESSOR_BLOCK.replace("a.rolcanlogin", "r.rolcanlogin")


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"\bTRIGGER\b"):
        assert not re.search(forbidden, code), forbidden
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
    }


def test_native_fixture_reads_the_catalog_only_and_checks_the_bootstrap_contract_attributes():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(
        r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", re.sub(r"'[^']*'", "''", uncommented(text))
    )
    for login in RETIRED:
        assert f"'{login}'" in text, login
    for attribute in ("a.rolpassword IS NULL", "a.rolvaliduntil < pg_catalog.now()", "r.rolcanlogin AND r.rolinherit"):
        assert attribute in text, attribute
    assert "m.inherit_option AND m.set_option" in text and "NOT m.admin_option" in text
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact328 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "328 native qualification pending: with production at 327, run scripts/qualify-migration-successor.py "
        "db/migrations/328-retired-runtime-logins-lose-their-credentials.sql --native-fixture "
        "db/qualification/328-retired-runtime-logins-lose-their-credentials-fixture.sql --fixture "
        "tests/fixtures/328-retired-runtime-logins-lose-their-credentials-native-qualification.json (on a disposable "
        "copy; every session rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_328
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_328_SHA256
    assert evidence["qualified_successor"] == registered(328) == registered(PREDECESSOR)
    assert evidence["qualified_successor"] == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True and evidence["compressed_readers"]["failures"] == []
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
    assert evidence["readback"]["relation_locks"] == ["AccessShareLock"]
