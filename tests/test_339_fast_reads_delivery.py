"""Exact339 delivery (#2118, #2235): the lighting reads and the health score take only the rows that decide.

The ordinary seals hash the text of the three lighting functions and of both views, and the rights to the water ledger's
state, so the api and ingestor seals move and their receipts are renewed; the MCP seal stays. What the new texts answer
is tested on a private PostgreSQL in tests/test_dashboard_db_fast_reads_339.py. test_native_qualification_is_recorded is
the merge gate for the rolled-back qualification on a disposable physical copy of production that measures the seals and
runs db/qualification/339-fast-reads-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 338
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("reads339_delivery", "c0-migration-delivery.py")
six = load("reads339_six", "bootstrap-six-runtime-roles.py")
qualifier = load("reads339_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_339
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/339-fast-reads-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/339-fast-reads-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, 335, 336, 337, 338, 339]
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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_339_SHA256 == six.FAST_READS_MIGRATION[2]
    assert six.FAST_READS_MIGRATION[:2] == (339, c0.SUCCESSOR_339)
    assert c0.SUCCESSOR_339 == "339-fast-reads.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="339 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_339: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["339-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_the_api_and_ingestor_seals_move_and_the_chain_ends_at_339():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert registered(339) == {k: six.SUCCESSOR_339[k] for k in ("api", "ingestor", "mcp")}
    assert {k for k, v in registered(339).items() if v != registered(PREDECESSOR)[k]} == {"api", "ingestor"}
    before = getattr(six, f"sealed_sql_{PREDECESSOR}")()
    expected = before.replace(
        six.seal_profile_sql(PREDECESSOR, predecessor), six.seal_profile_sql(339, six.SUCCESSOR_339), 1
    )
    assert six.sealed_sql_339() == "(" + expected + " AND " + six.ledger_row_sql(*six.FAST_READS_MIGRATION) + ")"
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=339" in expected
    assert f'"{c0.SUCCESSOR_339}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_renews_the_two_receipts():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    after = registered(339)
    assert qualifier.successor_literals(SOURCE) == after
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        renewed = f"decode('{after[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'"
        assert SUCCESSOR_BLOCK.count(renewed) == 1, seal
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_the_one_right_it_changes_is_the_dashboards_read_of_the_ledger_state():
    code = re.sub(r"--[^\n]*", "", BODY)
    assert re.findall(r"\b(?:GRANT|REVOKE|DROP|OWNER)\b[^;]*", code) == [
        "GRANT SELECT ON public.water_meter_materializer_state TO verdify_dashboard_runtime"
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
        "public.v_lighting_traceability_now",
        "public.v_system_health_score",
    }


def test_native_fixture_writes_nothing_and_starts_both_logins():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", code)
    for login in (API, INGESTOR):
        assert text.count(f"SET SESSION AUTHORIZATION {login};") == 1
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact339 on a disposable physical copy and its measured seals."""
    assert FIXTURE.exists(), (
        "339 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_339} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_339
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_339_SHA256
    assert evidence["qualified_successor"] == registered(339) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
