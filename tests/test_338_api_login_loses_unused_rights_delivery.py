"""Exact338 delivery (#2210): the public API's login keeps the rights of the routes that are left and loses the rest.

DROP OWNED BY empties the role, and a short list of grants gives it what /health and the contact form use. The api and
ingestor seals hash every grant on a relation either login can reach, so both move and their receipts are renewed; the
MCP seal stays. test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable
physical copy of production that measures the seals and runs db/qualification/338-api-login-loses-unused-rights-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 337
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
READERS = ("fn_fixed_panel_native_route_measurement", "fn_physical_crop_band_evidence")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("rights338_delivery", "c0-migration-delivery.py")
six = load("rights338_six", "bootstrap-six-runtime-roles.py")
qualifier = load("rights338_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_338
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/338-api-login-loses-unused-rights-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/338-api-login-loses-unused-rights-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, 335, 336, 337, 338]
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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_338_SHA256 == six.API_RIGHTS_MIGRATION[2]
    assert six.API_RIGHTS_MIGRATION[:2] == (338, c0.SUCCESSOR_338)
    assert c0.SUCCESSOR_338 == "338-api-login-loses-unused-rights.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="338 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_338: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["338-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_the_api_and_ingestor_seals_move_and_the_role_check_closes_two_readers_to_the_api():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert registered(338) == {k: six.SUCCESSOR_338[k] for k in ("api", "ingestor", "mcp")}
    assert {k for k, v in registered(338).items() if v != registered(PREDECESSOR)[k]} == {"api", "ingestor"}
    before = getattr(six, f"sealed_sql_{PREDECESSOR}")()
    # What the check before 338 demands of the API's login: these two calls. Every other line about it forbids something.
    demanded = re.findall(rf"has_\w+\('{API}',[^']*'public\.(\w+)[^']*'\),'\w+'\) IS NOT DISTINCT FROM TRUE", before)
    assert sorted(demanded) == sorted(READERS)
    expected = before.replace(
        six.seal_profile_sql(PREDECESSOR, predecessor), six.seal_profile_sql(338, six.SUCCESSOR_338), 1
    )
    for reader in READERS:
        call = f"has_function_privilege('{API}',to_regprocedure('public.{reader}(date,text)'),'EXECUTE')"
        expected = expected.replace(f"{call} IS NOT DISTINCT FROM TRUE", f"{call} IS NOT DISTINCT FROM FALSE")
    assert six.sealed_sql_338() == "(" + expected + " AND " + six.ledger_row_sql(*six.API_RIGHTS_MIGRATION) + ")"
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=338" in expected
    assert f'"{c0.SUCCESSOR_338}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_renews_the_two_receipts():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    after = registered(338)
    assert qualifier.successor_literals(SOURCE) == after
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        renewed = f"decode('{after[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'"
        assert SUCCESSOR_BLOCK.count(renewed) == 1, seal
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_the_role_is_emptied_first_and_then_gets_the_rights_of_health_and_the_contact_form():
    statements = [" ".join(s.split()) for s in re.sub(r"--[^\n]*", "", BODY).split(";") if s.strip()]
    assert statements == [
        "DROP OWNED BY verdify_api_runtime",
        "REVOKE USAGE ON SCHEMA public FROM verdify_ingestor_runtime, verdify_mcp_runtime",
        "GRANT USAGE ON SCHEMA public TO verdify_api_runtime, verdify_ingestor_runtime, verdify_mcp_runtime",
        "GRANT EXECUTE ON FUNCTION public.fn_runtime_attest_ordinary_login() TO verdify_api_runtime",
        "GRANT SELECT ON public.alert_log, public.climate, public.climate_action_log, public.setpoint_changes, "
        "public.system_state, public.v_planner_performance TO verdify_api_runtime",
        "GRANT SELECT, INSERT (name, email, topic, affiliation, message, ip_hash, user_agent, referrer, "
        "turnstile_verified, metadata), UPDATE (notification_status, notification_attempted_at, notification_error) "
        "ON public.public_contact_submissions TO verdify_api_runtime",
        "GRANT USAGE ON SEQUENCE public.public_contact_submissions_id_seq TO verdify_api_runtime",
        "GRANT SELECT (id, owner_email) ON public.greenhouses TO verdify_api_runtime",
    ]
    # DROP OWNED BY would drop what the role owns, so the migration refuses to start while it owns anything.
    assert "refobjid='verdify_api_runtime'::regrole AND deptype<>'a'" in PRED_BLOCK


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


def test_native_fixture_acts_as_the_api_and_writes_one_contact_message():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert set(re.findall(r"\b(?:INSERT INTO|UPDATE)\s+([a-z_]+)", code)) == {"public_contact_submissions"}
    assert not re.search(r"\b(DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", code)
    assert text.count(f"SET SESSION AUTHORIZATION {API};") == 1
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact338 on a disposable physical copy and its measured seals."""
    assert FIXTURE.exists(), (
        "338 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_338} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_338
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_338_SHA256
    assert evidence["qualified_successor"] == registered(338) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
