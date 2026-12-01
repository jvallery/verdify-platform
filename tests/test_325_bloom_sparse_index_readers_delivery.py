"""Exact325 delivery (#1993): the setpoint_snapshot readers may scan its bloom sparse indexes; the MCP reseal.

TimescaleDB 2.29 compresses setpoint_snapshot chunks with a bloom sparse index, whose scan calls
_timescaledb_functions.bloom1_hash (bloom1_contains_any_hashes for = ANY). Both functions took verdify's default
function privileges (no PUBLIC EXECUTE), so every bound-parameter read of the table by a runtime login failed. 325 grants
EXECUTE on exactly those two functions to the four runtime roles that hold SELECT on setpoint_snapshot. The api and
ingestor seals leave extension schemas out and keep 324's values; the MCP seal moves. test_native_qualification_is_recorded
is the merge gate for the rolled-back production run that measured the seals and ran
db/qualification/325-bloom-sparse-index-readers-fixture.sql (each login reads the compressed chunks).
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 324
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
READERS = ("verdify_api_runtime", "verdify_dashboard_runtime", "verdify_ingestor_runtime", "verdify_mcp_runtime")
FUNCTIONS = (
    "_timescaledb_functions.bloom1_hash(anyelement)",
    "_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])",
)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("bloom325_delivery", "c0-migration-delivery.py")
six = load("bloom325_six", "bootstrap-six-runtime-roles.py")
maintenance = load("bloom325_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("bloom325_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_325
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/325-bloom-sparse-index-readers-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/325-bloom-sparse-index-readers-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 326)]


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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_325_SHA256 == six.BLOOM_READERS_MIGRATION[2]
    assert six.BLOOM_READERS_MIGRATION[:2] == (325, c0.SUCCESSOR_325) == (325, "325-bloom-sparse-index-readers.sql")
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="325 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_325: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["325-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_only_the_mcp_seal_moves_and_the_chain_binds_the_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_325 == {**predecessor, "mcp": c0.SUCCESSOR_325_MCP_DIGEST}
    assert registered(325) == {**registered(PREDECESSOR), "mcp": c0.SUCCESSOR_325_MCP_DIGEST}
    assert registered(325) == {k: six.SUCCESSOR_325[k] for k in ("api", "ingestor", "mcp")}
    assert c0.SUCCESSOR_325_MCP_DIGEST != c0.SUCCESSOR_324_MCP_DIGEST
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(325, six.SUCCESSOR_325), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.BLOOM_READERS_MIGRATION) + ")"
    assert six.sealed_sql_325() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=325" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_325()) == 1
    assert '"325-bloom-sparse-index-readers.sql",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert "tests/test_325_bloom_sparse_index_readers_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact324_and_reseals_only_the_mcp_receipt():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    before, after = registered(PREDECESSOR), registered(325)
    for seal in ("api", "ingestor", "mcp"):
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{before[seal]}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{after[seal]}'") == 1, seal
    assert qualifier.successor_literals(SOURCE) == after
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert (
        SUCCESSOR_BLOCK.count(
            f"UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('{after['mcp']}','hex') WHERE singleton;"
        )
        == 1
    )
    assert "'325 refuses an unqualified predecessor'" in SOURCE and "'325 refuses an unqualified successor'" in SOURCE


def test_the_body_is_one_grant_of_two_functions_to_the_four_readers():
    statements = [" ".join(s.split()) for s in BODY.split(";") if s.strip()]
    assert statements == ["GRANT EXECUTE ON FUNCTION " + ", ".join(FUNCTIONS) + " TO " + ", ".join(READERS)]
    assert "PUBLIC" not in BODY.upper()
    code = uncommented(SOURCE).upper()
    assert "WITH GRANT OPTION" not in code and "SECURITY DEFINER" not in code
    for statement in ("CREATE ", "ALTER ", "DROP ", "DELETE", "INSERT", "TRUNCATE", "REVOKE", "_login"):
        assert statement not in BODY, statement


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"PASSWORD", r"\bTRIGGER\b"):
        assert not re.search(forbidden, code), forbidden
    for name, sql in qualifier.sessions(SOURCE, (), qualifier.native_checks(NATIVE)).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
    }


def test_native_fixture_reads_as_each_login_with_bound_parameters_and_writes_nothing():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE)\b", re.sub(r"'[^']*'", "''", uncommented(text)))
    for role in READERS:
        assert f"'{role}_login'" in text, role
    assert text.count("INTO n USING") == 2 and "= ANY($1::text[])" in text
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back production qualification of exact325 and its measured seals."""
    assert FIXTURE.exists(), (
        "325 native qualification pending: with production at 324, run scripts/qualify-migration-successor.py "
        "db/migrations/325-bloom-sparse-index-readers.sql --native-fixture "
        "db/qualification/325-bloom-sparse-index-readers-fixture.sql --fixture "
        "tests/fixtures/325-bloom-sparse-index-readers-native-qualification.json on production (every session "
        "rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_325
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_325_SHA256
    assert evidence["qualified_successor"] == registered(325) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
