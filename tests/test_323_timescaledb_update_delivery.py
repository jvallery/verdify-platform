"""Exact323 delivery (#1830): TimescaleDB 2.25.2 -> 2.29.2 as the file's first command, the digest function, seals.

TimescaleDB refuses ALTER EXTENSION ... UPDATE in a session that has loaded the old library, so 323 declares the
statement on its first line and db/apply-migrations.sh opens the file's session with it (only when the migrate hook is
armed for it and scripts/first-command-guard.py passes). 2.29 drops the compressed hypertables whose grants the three
boundary digests hash, and removes the chunk catalog columns fn_mcp_runtime_boundary_digest() read; 323 replaces that
function with one valid on both versions and reseals all three receipts. test_native_qualification_is_recorded is the
merge gate: the armed, rolled-back production qualification records the measured seals and the native fixture.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 322
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
UPDATE = "ALTER EXTENSION timescaledb UPDATE TO '2.29.2'"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


c0 = load("timescale323_delivery", "c0-migration-delivery.py")
six = load("timescale323_six", "bootstrap-six-runtime-roles.py")
qualifier = load("timescale323_qualifier", "qualify-migration-successor.py")
guard = qualifier._guard()
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_323
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/323-timescaledb-2-29-2-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/323-timescaledb-2-29-2-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 324)]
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
    assert hashlib.sha256(MIGRATION.read_bytes()).hexdigest() == c0.SUCCESSOR_323_SHA256
    assert six.TIMESCALE_UPDATE_MIGRATION == (323, c0.SUCCESSOR_323, c0.SUCCESSOR_323_SHA256)
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="323 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_323: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["323-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def ledger(sha=None):
    rows = {("db/migrations", "db/migrations/" + c0.SUCCESSOR_322): {"sha256": c0.SUCCESSOR_322_SHA256}}
    if sha is not None:
        rows[("db/migrations", "db/migrations/" + c0.SUCCESSOR_323)] = {"sha256": sha}
    return rows


def test_the_resource_contract_requires_2_29_2_exactly_once_323_is_stamped():
    assert c0.resource_timescale_version(ledger()) == "2.25.2"
    assert c0.resource_timescale_version(ledger(c0.SUCCESSOR_323_SHA256)) == "2.29.2"
    with pytest.raises(c0.DeliveryError, match="323 successor source drift"):
        c0.resource_timescale_version(ledger("0" * 64))
    source = (ROOT / "scripts/c0-migration-delivery.py").read_text()
    deliver = source[source.index("def deliver(directory") :]
    assert deliver.index("rows = ledger_rows(env)") < deliver.index("required = resource_timescale_version(rows)")
    assert 'f"resource qualification requires TimescaleDB {required}"' in deliver


def test_the_update_is_the_files_first_command_and_the_file_is_wrap_safe():
    assert SOURCE.splitlines()[0] == f"-- verdify-migrate: first-command {UPDATE};"
    assert qualifier.first_command(SOURCE) == UPDATE
    assert guard.first_command(SOURCE) == (UPDATE, "2.29.2")
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = qualifier._code_only(SOURCE)[0].upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"PASSWORD", r"\bTRUNCATE\b",
                      r"\bDELETE\b", r"\bDROP\b", r"\bINSERT\b", r"\bGRANT\b", r"\bREVOKE\b", r"\bOWNER TO\b"):  # fmt: skip
        assert not re.search(forbidden, code), forbidden
    # The only statement after the update besides the guards and the reseal: the digest function.
    assert re.findall(r"\bCREATE\b[^\n]*", code) == [
        "CREATE OR REPLACE FUNCTION PUBLIC.FN_MCP_RUNTIME_BOUNDARY_DIGEST()"
    ]
    assert re.findall(r"\bALTER\b[^\n]*", uncommented(SOURCE).upper()) == []
    plan = qualifier.sessions(SOURCE, (), qualifier.native_checks(NATIVE))
    for name in ("probe", "final"):
        assert plan[name].startswith(f"{UPDATE} \\; BEGIN;\nDO $first_command_bounds$") and plan[name].endswith(
            "ROLLBACK;\n"
        )
    assert "ALTER EXTENSION" not in plan["before"] + plan["after"]


def test_predecessor_binds_exact322_receipts_and_the_updated_extension():
    name, sha = c0.SUCCESSOR_322, c0.SUCCESSOR_322_SHA256
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    # Live digests move with the update itself, so the predecessor binds the 322 receipts.
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"boundary_sha256=decode('{digest}','hex')") == 1, seal
    assert "IS DISTINCT FROM '2.29.2'" in PRED_BLOCK
    assert "LIKE '\\_compressed\\_hypertable\\_%'" in PRED_BLOCK


def test_the_digest_function_reads_the_chunk_catalog_on_either_version():
    function = SOURCE[SOURCE.index("CREATE OR REPLACE FUNCTION public.fn_mcp_runtime_boundary_digest()") :]
    function = function[: function.index("$body$;") + 7]
    assert "to_jsonb(ch)" in function and "j ? 'relid'" in function
    assert not re.search(r"\bch\.(dropped|schema_name|table_name)\b", function)
    assert "compression_settings s ON s.relid::oid = nc.chunk_oid" in function
    assert "_hyper_[0-9]+_[0-9]+_chunk_compressed" in function and "compress_hyper_[0-9]+_[0-9]+_chunk" in function
    assert "SECURITY DEFINER" in function and "SET search_path = pg_catalog, pg_temp" in function


def test_the_native_fixture_checks_the_extension_chunks_jobs_and_the_ingestor_write():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert "SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;" in text
    assert text.count("RESET SESSION AUTHORIZATION;") == 1
    assert not re.search(r"\b(INSERT INTO|DELETE FROM|UPDATE public)\b", uncommented(text))
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_successor_reseals_every_receipt_with_the_registered_literals():
    literals = qualifier.successor_literals(SOURCE)
    assert literals == registered(323)
    assert literals == {k: six.SUCCESSOR_323[k] for k in ("api", "ingestor", "mcp")}
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        assert f"decode('{literals[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'" in (
            SUCCESSOR_BLOCK
        )
    assert f"decode('{literals['mcp']}','hex') WHERE singleton;" in SUCCESSOR_BLOCK
    assert "'323 refuses an unqualified successor'" in SUCCESSOR_BLOCK


def test_the_projection_is_the_files_literals():
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["migration"] == c0.SUCCESSOR_323
    assert evidence["projected_successor"] == qualifier.successor_literals(SOURCE)


def test_native_qualification_is_recorded():
    """Merge gate: the armed, rolled-back production qualification of exact323 and its measured seals."""
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False, (
        "323 native qualification pending: run scripts/qualify-migration-successor.py armed (see its docstring) with "
        f"db/migrations/{c0.SUCCESSOR_323} --native-fixture db/qualification/323-timescaledb-2-29-2-fixture.sql "
        "--fixture tests/fixtures/323-timescaledb-2-29-2-native-qualification.json, and commit the fixture"
    )
    assert evidence["migration"] == c0.SUCCESSOR_323
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_323_SHA256
    assert evidence["qualified_successor"] == registered(323)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["first_command"] == UPDATE
    assert evidence["extension_after_rollback"] == "2.25.2"
    assert evidence["preconditions_rechecked_before"] == ["probe", "final"]
    assert evidence["verified_backup"]["verified_on_backup_volume"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
