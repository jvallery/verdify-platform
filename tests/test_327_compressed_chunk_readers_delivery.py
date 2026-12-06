"""Exact327 delivery (#1994, #2002): the facade readers of bloom-indexed hypertables, Grafana's forecast facade.

TimescaleDB 2.29 compresses setpoint_snapshot and diagnostics chunks with default bloom sparse indexes, and a scan
calls the bloom functions under the reading login, also through a view. 325 granted them to the four direct readers of
setpoint_snapshot; db/qualification/compressed-chunk-readers.sql found four roles that reach a bloom-indexed hypertable
through their own schema's facade (Grafana, HA backfill, the lab publisher, the planner). 327 grants them the same two
functions and gives Grafana a facade over v_forecast_accuracy (the shared weather panels). No seal moves.
test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production that measured the seals, ran db/qualification/327-compressed-chunk-readers-and-forecast-facade-fixture.sql
and the compressed-chunk reader check.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 326
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
READERS = (
    "verdify_grafana_runtime",
    "verdify_ha_backfill_runtime",
    "verdify_lab_publisher_runtime",
    "verdify_planner_runtime",
)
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


c0 = load("readers327_delivery", "c0-migration-delivery.py")
six = load("readers327_six", "bootstrap-six-runtime-roles.py")
maintenance = load("readers327_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("readers327_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_327
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/327-compressed-chunk-readers-and-forecast-facade-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/327-compressed-chunk-readers-and-forecast-facade-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 328)]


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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_327_SHA256 == six.COMPRESSED_READERS_MIGRATION[2]
    assert (
        six.COMPRESSED_READERS_MIGRATION[:2]
        == (327, c0.SUCCESSOR_327)
        == (
            327,
            "327-compressed-chunk-readers-and-forecast-facade.sql",
        )
    )
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="327 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_327: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["327-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_327 == predecessor
    assert registered(327) == registered(PREDECESSOR) == {k: six.SUCCESSOR_327[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(327, six.SUCCESSOR_327), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.COMPRESSED_READERS_MIGRATION) + ")"
    assert six.sealed_sql_327() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=327" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_327()) == 1
    assert (
        '"327-compressed-chunk-readers-and-forecast-facade.sql",'
        in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    )
    assert "tests/test_327_compressed_chunk_readers_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact326_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(327).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'327 refuses an unqualified predecessor'" in SOURCE and "'327 changed a runtime boundary'" in SOURCE
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE
    # The predecessor holds 325's eight grants exactly; the successor holds those and the eight new ones.
    assert ")<>8" in PRED_BLOCK and ")<>16" in SUCCESSOR_BLOCK


def test_the_body_grants_two_functions_to_the_four_facade_readers_and_adds_one_grafana_facade():
    code = re.sub(r"'(?:[^']|'')*'", "''", BODY)  # the comment's text may hold a semicolon
    statements = [" ".join(s.split()) for s in code.split(";") if s.strip()]
    assert statements[0] == "GRANT EXECUTE ON FUNCTION " + ", ".join(FUNCTIONS) + " TO " + ", ".join(READERS)
    assert statements[1] == (
        "CREATE VIEW verdify_grafana_runtime.v_forecast_accuracy WITH (security_barrier=true) AS "
        'SELECT "forecast_hour", "temp_error_f", "vpd_error_kpa" FROM public.v_forecast_accuracy'
    )
    assert statements[2:4] == [
        "REVOKE ALL ON verdify_grafana_runtime.v_forecast_accuracy FROM PUBLIC",
        "GRANT SELECT ON verdify_grafana_runtime.v_forecast_accuracy TO verdify_grafana_runtime",
    ]
    assert statements[4].startswith("COMMENT ON VIEW verdify_grafana_runtime.v_forecast_accuracy IS")
    assert len(statements) == 5
    code = uncommented(SOURCE).upper()
    assert "WITH GRANT OPTION" not in code and "SECURITY DEFINER" not in code
    assert "TO PUBLIC" not in code
    for statement in ("ALTER ", "DROP ", "DELETE", "INSERT", "TRUNCATE", "_login"):
        assert statement not in BODY, statement


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"PASSWORD", r"\bTRIGGER\b"):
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


def test_native_fixture_reads_as_each_facade_login_with_bound_parameters_and_writes_nothing():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(
        r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", re.sub(r"'[^']*'", "''", uncommented(text))
    )
    for role in READERS:
        assert f"'{role}_login', '{role}', 'setpoint_snapshot'" in text, role
    assert "greenhouse_id = $1" in text and "greenhouse_id = ANY($1)" in text
    assert "verdify_grafana_runtime.v_forecast_accuracy" in text
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact327 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "327 native qualification pending: with production at 326, run scripts/qualify-migration-successor.py "
        "db/migrations/327-compressed-chunk-readers-and-forecast-facade.sql --native-fixture "
        "db/qualification/327-compressed-chunk-readers-and-forecast-facade-fixture.sql --fixture "
        "tests/fixtures/327-compressed-chunk-readers-and-forecast-facade-native-qualification.json (on a disposable "
        "copy; every session rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_327
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_327_SHA256
    assert evidence["qualified_successor"] == registered(327) == registered(PREDECESSOR)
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
