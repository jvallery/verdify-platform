"""Exact340 delivery (#2197, #2118, #2235): the sensor registry marks a sensor that is not trusted, Grafana reads the
watering programs that the controller runs, and old rows of the register are closed.

No seal moves: no role behind a seal may read the registry or Grafana's views. test_native_qualification_is_recorded is
the merge gate for the rolled-back qualification on a disposable physical copy of production that reads the seals and
runs db/qualification/340-true-charts-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 339
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("charts340_delivery", "c0-migration-delivery.py")
six = load("charts340_six", "bootstrap-six-runtime-roles.py")
qualifier = load("charts340_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_340
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/340-true-charts-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/340-true-charts-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, 335, 336, 337, 338, 339, 340]
PRED_BLOCK = SOURCE[SOURCE.index("DO $predecessor$") : SOURCE.index("END $predecessor$;")]
BODY = SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]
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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_340_SHA256 == six.TRUE_CHARTS_MIGRATION[2]
    assert six.TRUE_CHARTS_MIGRATION[:2] == (340, c0.SUCCESSOR_340)
    assert c0.SUCCESSOR_340 == "340-true-charts.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="340 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_340: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["340-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_no_seal_moves_and_the_chain_binds_the_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert registered(340) == registered(PREDECESSOR) == six.SUCCESSOR_340 == predecessor
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(340, six.SUCCESSOR_340), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.TRUE_CHARTS_MIGRATION) + ")"
    assert six.sealed_sql_340() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=340" in expected
    assert f'"{c0.SUCCESSOR_340}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(340).items():
        for block in (PRED_BLOCK, SUCCESSOR_BLOCK):
            assert block.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "receipts SET" not in SOURCE and "receipt SET" not in SOURCE


def test_two_grants_and_the_lock_order_of_a_reader():
    assert [" ".join(grant.split()) for grant in re.findall(r"\bGRANT\b[^;]+", BODY)] == [
        "GRANT SELECT (sensor_id, trusted) ON public.sensor_registry TO verdify_dashboard_runtime",
        "GRANT SELECT ON verdify_grafana_runtime.watering_schedule TO verdify_grafana_runtime",
    ]
    # A reader locks the view and then its table; the other order could deadlock with it.
    assert BODY.index("LOCK TABLE verdify_grafana_runtime.sensor_registry") < BODY.index("ALTER TABLE")


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1, name
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
        "public.sensor_registry",
        "verdify_grafana_runtime.sensor_registry",
    }


def test_native_fixture_reads_as_grafana_and_the_dashboard_and_writes_nothing():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", code)
    for login in ("verdify_grafana_runtime_login", "verdify_dashboard_runtime_login"):
        assert text.count(f"SET LOCAL ROLE {login};") == 1
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact340 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "340 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_340} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_340
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_340_SHA256
    assert evidence["qualified_successor"] == registered(340) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
