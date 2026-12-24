"""Exact342 delivery (#2204): the four ledgers of the ingestor keep 35 days, and the database records its slow queries.

No seal moves: no role behind a seal may read a ledger or the record of the queries. Two tests are merge gates. One
wants the numbers of the archive in the migration and in its record. The other wants the rolled-back qualification on a
disposable physical copy of production, which reads the seals and runs db/qualification/342-short-ledgers-fixture.sql.
tests/test_dashboard_db_short_ledgers_342.py runs the migration's body on a database.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 341
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("ledgers342_delivery", "c0-migration-delivery.py")
six = load("ledgers342_six", "bootstrap-six-runtime-roles.py")
qualifier = load("ledgers342_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_342
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/342-short-ledgers-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/342-short-ledgers-native-qualification.json"
RECORD = ROOT / "docs/runbooks/drop-archives.md"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, 335, 336, 337, 338, 339, 340, 341, 342]
PRED_BLOCK = SOURCE[SOURCE.index("DO $predecessor$") : SOURCE.index("END $predecessor$;")]
BODY = SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]
SUCCESSOR_BLOCK = SOURCE[SOURCE.index("DO $successor$") :]
CLOCKS = {
    "equipment_counter_samples": "recorded_at",
    "equipment_state_source_receipts": "recorded_at",
    "climate_source_events": "accepted_at",
    "observational_source_events": "accepted_at",
}


def later():
    return [c0.SUCCESSOR_254] + [getattr(c0, f"SUCCESSOR_{n}") for n in NUMBERS]


def files():
    return {getattr(c0, f"SUCCESSOR_{n}"): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in NUMBERS}


def registered(n):
    digests = getattr(c0, f"SUCCESSOR_{n}_DIGESTS")
    return {"api": digests[API], "ingestor": digests[INGESTOR], "mcp": getattr(c0, f"SUCCESSOR_{n}_MCP_DIGEST")}


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_342_SHA256 == six.SHORT_LEDGERS_MIGRATION[2]
    assert six.SHORT_LEDGERS_MIGRATION[:2] == (342, c0.SUCCESSOR_342)
    assert c0.SUCCESSOR_342 == "342-short-ledgers.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="342 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_342: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["342-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_no_seal_moves_and_the_chain_binds_the_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert registered(342) == registered(PREDECESSOR) == six.SUCCESSOR_342 == predecessor
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(342, six.SUCCESSOR_342), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.SHORT_LEDGERS_MIGRATION) + ")"
    assert six.sealed_sql_342() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=342" in expected
    assert f'"{c0.SUCCESSOR_342}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(342).items():
        for block in (PRED_BLOCK, SUCCESSOR_BLOCK):
            assert block.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "receipts SET" not in SOURCE and "receipt SET" not in SOURCE


def test_only_the_ledgers_are_locked_and_the_archive_is_checked_before():
    """The tables that a reading goes to stay open, so a writer that holds one and wants a ledger cannot deadlock."""
    ledgers = {f"public.{name}" for name in CLOCKS}
    indexes = {name for name in qualifier.locked_relations(SOURCE) if name.startswith("public.idx_")}
    assert set(qualifier.locked_relations(SOURCE)) - indexes == ledgers | {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
    }
    code, _ = qualifier._code_only(BODY)
    lock, first = code.index("LOCK TABLE"), re.search(r"\b(ALTER|DROP|TRUNCATE|CREATE|DELETE|INSERT)\b", code).start()
    assert BODY.index("END $archive$;") < BODY.index("LOCK TABLE") and lock < first
    assert set(re.findall(r"public\.\w+", code[lock : code.index(";", lock)])) == ledgers


def test_35_days_everywhere_and_always_by_the_time_of_the_acceptance():
    """The time of a reading is the wrong clock: a reading can arrive for the first time when it is two days old."""
    assert set(re.findall(r"interval '(\d+ days?)'", BODY)) == {"1 day", "2 days", "35 days"}
    for name, clock in CLOCKS.items():
        assert f"SELECT * FROM public.{name} WHERE {clock} >= now() - interval '35 days';" in BODY
        assert f"DELETE FROM public.{name} WHERE {clock} < now() - interval '35 days';" in BODY


def test_the_archive_in_the_migration_is_the_recorded_one():
    """Merge gate: the migration deletes rows only when it knows the numbers of the archive that holds them."""
    block = BODY.split("DO $archive$", 1)[1].split("END $archive$;", 1)[0]
    moment = re.search(r"v_complete_to constant timestamptz := '([^']+)';", block)[1]
    counts = {name: (clock, int(rows)) for name, clock, rows in re.findall(r"\('(\w+)', '(\w+)', (\d+)\)", block)}
    assert {name: clock for name, (clock, _) in counts.items()} == CLOCKS
    [row] = [line for line in RECORD.read_text().splitlines() if line.startswith("| 342 |")]
    assert moment != "-infinity" and all(rows for _, rows in counts.values()), (
        "342 does not know its archive yet: write the moment and the four row counts of the archive into the $archive$ "
        f"block of {MIGRATION.relative_to(ROOT)} and, with the SHA-256 of its manifest, into the row for 342 in "
        f"{RECORD.relative_to(ROOT)}; then register the new SHA-256 of the migration in the two scripts"
    )
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?\+00", moment) and f" {moment} " in row
    for name, (_, rows) in counts.items():
        assert f"`public.{name}` ({rows} rows)" in row
    assert re.search(r"\| `[0-9a-f]{64}` \|", row)


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1, name


def test_native_fixture_changes_no_table_itself():
    """It calls the writers, the daily job and the daily record, in the transaction that is rolled back."""
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP|TRUNCATE)\b", code)
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact342 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "342 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_342} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_342
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_342_SHA256
    assert evidence["qualified_successor"] == registered(342) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
