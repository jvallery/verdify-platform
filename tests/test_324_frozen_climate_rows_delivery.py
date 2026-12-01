"""Exact324 delivery: ordered admission, the frozen-row grade, unchanged seals, native evidence.

A climate row that repeats its averages and every zone probe inside a run of more than 15 identical rows is frozen
(fn_climate_frozen_rows), and fn_band_compliance_5m leaves it out; the stored days that hold a frozen row are regraded.
Both functions are verdify's with no grant beyond their owner and no relation changes, so every seal keeps 323's
value. test_dashboard_db_frozen_climate_324.py runs the functions; test_native_qualification_is_recorded is the merge
gate for the rolled-back production run that measures the seals and runs
db/qualification/324-frozen-climate-rows-not-graded-fixture.sql over the stored freezes.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 323
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("frozen324_delivery", "c0-migration-delivery.py")
six = load("frozen324_six", "bootstrap-six-runtime-roles.py")
maintenance = load("frozen324_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("frozen324_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_324
SOURCE = MIGRATION.read_text()
M290 = (ROOT / "db/migrations/290-band-compliance.sql").read_text()
NATIVE = ROOT / "db/qualification/324-frozen-climate-rows-not-graded-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/324-frozen-climate-rows-not-graded-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 325)]
PROBE_KEY = "temp_avg, vpd_avg, temp_north, temp_south, temp_east, temp_west, rh_north, rh_south, rh_east, rh_west"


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


def grade_body(text):
    return text.split("AS $grade$", 1)[1].split("$grade$;", 1)[0]


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_324_SHA256 == six.FROZEN_CLIMATE_MIGRATION[2]
    assert (
        six.FROZEN_CLIMATE_MIGRATION[:2] == (324, c0.SUCCESSOR_324) == (324, "324-frozen-climate-rows-not-graded.sql")
    )
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="324 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_324: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["324-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_324 == predecessor
    assert registered(324) == registered(PREDECESSOR) == {k: six.SUCCESSOR_324[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(324, six.SUCCESSOR_324), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.FROZEN_CLIMATE_MIGRATION) + ")"
    assert six.sealed_sql_324() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=324" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_324()) == 1
    assert (
        '"324-frozen-climate-rows-not-graded.sql",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    )
    assert "tests/test_324_frozen_climate_rows_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact323_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    assert qualifier.successor_literals((ROOT / "db/migrations" / name).read_text()) == registered(PREDECESSOR)
    for seal, digest in registered(324).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'324 refuses an unqualified predecessor'" in SOURCE and "'324 changed a runtime boundary'" in SOURCE
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_predecessor_binds_290s_grading_text():
    assert f"md5(p.prosrc)='{hashlib.md5(grade_body(M290).encode(), usedforsecurity=False).hexdigest()}'" in PRED_BLOCK


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"PASSWORD", r"\bTRIGGER\b"):
        assert not re.search(forbidden, code), forbidden
    for name, sql in qualifier.sessions(SOURCE, (), qualifier.native_checks(NATIVE)).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name
    # Functions only: the qualifier locks nothing beyond the ledger and receipt tables.
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
    }


def test_the_body_changes_two_functions_and_regrades_only_through_the_store():
    assert re.findall(r"CREATE (?:OR REPLACE )?FUNCTION (\S+)\(", BODY) == [
        "public.fn_climate_frozen_rows",
        "public.fn_band_compliance_5m",
    ]
    assert re.findall(r"\bGRANT\b", BODY) == []
    assert [" ".join(r.split()) for r in re.findall(r"\bREVOKE\b.*?;", BODY, re.S)] == [
        "REVOKE ALL ON FUNCTION public.fn_climate_frozen_rows(timestamptz, timestamptz) FROM PUBLIC;"
    ]
    assert "SECURITY DEFINER" not in BODY
    for statement in ("CREATE TABLE", "CREATE VIEW", "ALTER ", "DROP ", "DELETE", "UPDATE", "INSERT", "TRUNCATE"):
        assert statement not in BODY, statement
    for runtime in ("verdify_api_runtime", "verdify_ingestor_runtime", "verdify_mcp", "verdify_matview"):
        assert runtime not in BODY, runtime
    assert BODY.count("PERFORM public.fn_band_compliance_store(v_day);") == 1


def test_the_grade_is_290s_with_the_frozen_rows_left_out():
    def lines(text):
        return [line.strip() for line in uncommented(text).splitlines() if line.strip()]

    new, old = lines(grade_body(SOURCE)), lines(grade_body(M290))
    assert [line for line in new if line not in old] == [
        "WITH frozen AS MATERIALIZED (",
        "SELECT f.ts FROM public.fn_climate_frozen_rows(p_start, p_end) f",
        "), reading AS (",
        "AND NOT EXISTS (SELECT 1 FROM frozen z WHERE z.ts = c.ts)",
    ]
    assert [line for line in old if line not in new] == ["WITH reading AS ("]
    # The signature and its result columns are 290's.
    head = "CREATE OR REPLACE FUNCTION public.fn_band_compliance_5m(p_start timestamptz, p_end timestamptz)"
    assert (
        SOURCE[SOURCE.index(head) + len(head) : SOURCE.index("AS $grade$")]
        == M290[
            M290.index("CREATE FUNCTION public.fn_band_compliance_5m(p_start timestamptz, p_end timestamptz)")
            + len("CREATE FUNCTION public.fn_band_compliance_5m(p_start timestamptz, p_end timestamptz)") : M290.index(
                "AS $grade$"
            )
        ]
    )


def test_the_frozen_rule_compares_the_averages_and_every_zone_probe():
    body = SOURCE.split("AS $frozen$", 1)[1].split("$frozen$;", 1)[0]
    flat = " ".join(body.split())
    key = ", ".join(f"s.{c}" for c in PROBE_KEY.split(", "))
    assert flat.count(f"({key}) IS NOT DISTINCT FROM lag(({key})) OVER (ORDER BY s.ts)") == 1
    assert "WHEN s.temp_avg IS NULL AND s.vpd_avg IS NULL THEN 1" in flat
    assert "z.starts = 0 AND z.run_rows > 15" in flat
    assert flat.count("LIMIT 15") == 2


def test_native_fixture_reads_the_stored_freezes_and_writes_nothing():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE)\b", re.sub(r"'[^']*'", "''", uncommented(text)))
    assert "b.graded_min = 1415" in text and "n <> 29" in text
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back production qualification of exact324 and its unchanged seals."""
    assert FIXTURE.exists(), (
        "324 native qualification pending: with production at 323, run scripts/qualify-migration-successor.py "
        "db/migrations/324-frozen-climate-rows-not-graded.sql --native-fixture "
        "db/qualification/324-frozen-climate-rows-not-graded-fixture.sql --fixture "
        "tests/fixtures/324-frozen-climate-rows-not-graded-native-qualification.json on production (every session "
        "rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_324
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_324_SHA256
    assert evidence["qualified_successor"] == registered(324) == registered(PREDECESSOR)
    assert evidence["qualified_successor"] == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == registered(PREDECESSOR)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
