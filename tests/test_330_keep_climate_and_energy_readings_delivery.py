"""Exact330 delivery: climate and energy readings are kept for good.

330 removes the two retention policies that dropped every climate and energy chunk older than 365 days, and changes
nothing else. A policy is a row of TimescaleDB's job catalog, which no boundary digest reads, so no seal moves.
tests/test_dashboard_db_keep_readings_330.py runs the two statements on the campaign's private TimescaleDB.
test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production that measured the seals.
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


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("keep330_delivery", "c0-migration-delivery.py")
six = load("keep330_six", "bootstrap-six-runtime-roles.py")
maintenance = load("keep330_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("keep330_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_330
SOURCE = MIGRATION.read_text()
FIXTURE = ROOT / "tests/fixtures/330-keep-climate-and-energy-readings-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 331)]
PRED_BLOCK = SOURCE[SOURCE.index("DO $predecessor$") : SOURCE.index("END $predecessor$;")]
SUCCESSOR_BLOCK = SOURCE[SOURCE.index("DO $successor$") :]


def uncommented(text):
    return re.sub(r"--[^\n]*", "", text)


def later():
    return [c0.SUCCESSOR_254] + [getattr(c0, f"SUCCESSOR_{n}") for n in NUMBERS]


def files():
    return {getattr(c0, f"SUCCESSOR_{n}"): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in NUMBERS}


def registered(n):
    digests = getattr(c0, f"SUCCESSOR_{n}_DIGESTS")
    return {"api": digests[API], "ingestor": digests[INGESTOR], "mcp": getattr(c0, f"SUCCESSOR_{n}_MCP_DIGEST")}


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_330_SHA256 == six.KEEP_READINGS_MIGRATION[2]
    assert six.KEEP_READINGS_MIGRATION[:2] == (330, c0.SUCCESSOR_330)
    assert c0.SUCCESSOR_330 == "330-keep-climate-and-energy-readings.sql"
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
    expected += " AND " + six.ledger_row_sql(*six.KEEP_READINGS_MIGRATION) + ")"
    assert six.sealed_sql_330() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=330" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_330()) == 1
    assert f'"{c0.SUCCESSOR_330}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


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
    assert "UPDATE public." not in SOURCE


def test_the_body_only_removes_the_climate_and_energy_retention_policies():
    body = uncommented(SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0])
    assert [" ".join(s.split()) for s in body.split(";") if s.strip()] == [
        "SELECT public.remove_retention_policy('public.climate', if_exists => true)",
        "SELECT public.remove_retention_policy('public.energy', if_exists => true)",
    ]
    assert "proc_name='policy_retention'" in SUCCESSOR_BLOCK and "IN ('climate','energy')" in SUCCESSOR_BLOCK


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    for name, sql in qualifier.sessions(SOURCE, (), qualifier.reader_checks()).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
    }


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact330 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "330 native qualification pending: run scripts/qualify-migration-successor.py "
        "db/migrations/330-keep-climate-and-energy-readings.sql --fixture "
        "tests/fixtures/330-keep-climate-and-energy-readings-native-qualification.json (on a disposable copy; every "
        "session rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_330
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_330_SHA256
    assert evidence["qualified_successor"] == registered(330) == registered(PREDECESSOR)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["compressed_readers"]["all_passed"] is True and evidence["compressed_readers"]["failures"] == []
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
    assert evidence["readback"]["relation_locks"] == ["AccessShareLock"]
