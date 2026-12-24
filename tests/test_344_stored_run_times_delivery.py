"""Exact344 delivery (#2410, #2193): the ingestor's login may read the stored run times, the trust marks of the sensors
and the water of each watering.

test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production, which measures the seals and runs db/qualification/344-stored-run-times-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 343
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("reads344_delivery", "c0-migration-delivery.py")
six = load("reads344_six", "bootstrap-six-runtime-roles.py")
qualifier = load("reads344_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_344
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/344-stored-run-times-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/344-stored-run-times-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, *range(335, 345)]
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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_344_SHA256 == six.INGESTOR_READS_MIGRATION[2]
    assert six.INGESTOR_READS_MIGRATION[:2] == (344, c0.SUCCESSOR_344)
    assert c0.SUCCESSOR_344 == "344-stored-run-times.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="344 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_344: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["344-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_the_chain_binds_the_exact_ledger_row_and_the_mcp_seal_stays():
    assert registered(344) == {k: six.SUCCESSOR_344[k] for k in ("api", "ingestor", "mcp")}
    before = registered(PREDECESSOR)
    assert registered(344)["ingestor"] != before["ingestor"] and registered(344)["mcp"] == before["mcp"]
    old = six.seal_profile_sql(PREDECESSOR, getattr(six, f"SUCCESSOR_{PREDECESSOR}"))
    expected = getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(old, six.seal_profile_sql(344, six.SUCCESSOR_344), 1)
    assert six.sealed_sql_344() == "(" + expected + " AND " + six.ledger_row_sql(*six.INGESTOR_READS_MIGRATION) + ")"
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=344" in expected
    assert f'"{c0.SUCCESSOR_344}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_renews_the_two_receipts():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    after = registered(344)
    assert qualifier.successor_literals(SOURCE) == after
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        renewed = f"decode('{after[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'"
        assert SUCCESSOR_BLOCK.count(renewed) == 1, seal
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_the_ingestor_gets_three_rights_to_read_and_nothing_else():
    statements = [" ".join(s.split()) for s in re.sub(r"--[^\n]*", "", BODY).split(";") if s.strip()]
    assert statements == [
        "GRANT SELECT ON public.mv_equipment_runtime_daily, public.v_water_event_attribution "
        "TO verdify_ingestor_runtime",
        "GRANT SELECT (sensor_id, trusted) ON public.sensor_registry TO verdify_ingestor_runtime",
    ]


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
    }


def test_native_fixture_reads_as_the_ingestor_and_changes_nothing():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP|TRUNCATE)\b", code)
    assert text.count(f"SET SESSION AUTHORIZATION {INGESTOR};") == 1
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact344 on a disposable physical copy and its measured seals."""
    assert FIXTURE.exists(), (
        "344 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_344} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_344
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_344_SHA256
    assert evidence["qualified_successor"] == registered(344) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
