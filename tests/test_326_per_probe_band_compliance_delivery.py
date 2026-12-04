"""Exact326 delivery: ordered admission, the per-probe grade, unchanged seals, native evidence.

Each zone probe (north, south, east, west) is graded with the house bucket's band, band source and day flag
(fn_band_compliance_probe_5m), rolled up per day (fn_band_compliance_probe_day), stored beside the house rollup
(daily_band_compliance_probe, fn_band_compliance_probe_store) by the same refresh duty, and shown on v_daily_scorecard.
The new objects are verdify's with no grant and the refresh keeps its one grant, so every seal keeps 325's value.
test_dashboard_db_probe_band_326.py runs the functions; test_native_qualification_is_recorded is the merge gate for
the rolled-back production run that measures the seals and runs db/qualification/326-per-probe-band-compliance-fixture.sql
over a stored day.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 325
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
PROBES = ("north", "south", "east", "west")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("probe326_delivery", "c0-migration-delivery.py")
six = load("probe326_six", "bootstrap-six-runtime-roles.py")
maintenance = load("probe326_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("probe326_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_326
SOURCE = MIGRATION.read_text()
M290 = (ROOT / "db/migrations/290-band-compliance.sql").read_text()
M311 = (ROOT / "db/migrations/311-one-compliance-definition.sql").read_text()
NATIVE = ROOT / "db/qualification/326-per-probe-band-compliance-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/326-per-probe-band-compliance-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 327)]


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


def view_body(text):
    return text.split("CREATE OR REPLACE VIEW public.v_daily_scorecard AS", 1)[1].split(";\n", 1)[0]


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_326_SHA256 == six.PROBE_BAND_MIGRATION[2]
    assert six.PROBE_BAND_MIGRATION[:2] == (326, c0.SUCCESSOR_326) == (326, "326-per-probe-band-compliance.sql")
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="326 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_326: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["326-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_326 == predecessor
    assert registered(326) == registered(PREDECESSOR) == {k: six.SUCCESSOR_326[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(326, six.SUCCESSOR_326), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.PROBE_BAND_MIGRATION) + ")"
    assert six.sealed_sql_326() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=326" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_326()) == 1
    assert '"326-per-probe-band-compliance.sql",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert "tests/test_326_per_probe_band_compliance_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact325_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    assert qualifier.successor_literals((ROOT / "db/migrations" / name).read_text()) == registered(PREDECESSOR)
    for seal, digest in registered(326).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'326 refuses an unqualified predecessor'" in SOURCE and "'326 changed a runtime boundary'" in SOURCE
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"PASSWORD", r"\bTRIGGER\b"):
        assert not re.search(forbidden, code), forbidden
    for name, sql in qualifier.sessions(SOURCE, (), qualifier.native_checks(NATIVE)).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name


def test_the_body_adds_one_table_three_functions_and_replaces_the_refresh_and_the_scorecard():
    assert re.findall(r"CREATE (?:OR REPLACE )?FUNCTION (\S+)\(", BODY) == [
        "public.fn_band_compliance_probe_5m",
        "public.fn_band_compliance_probe_day",
        "public.fn_band_compliance_probe_store",
        "verdify_matview_refresh_runtime.fn_refresh_band_compliance",
    ]
    assert re.findall(r"CREATE TABLE (\S+) \(", BODY) == ["public.daily_band_compliance_probe"]
    assert re.findall(r"CREATE OR REPLACE VIEW (\S+) AS", BODY) == ["public.v_daily_scorecard"]
    assert re.findall(r"\bGRANT\b", BODY) == []
    assert [" ".join(r.split()) for r in re.findall(r"\bREVOKE\b.*?;", BODY, re.S)] == [
        "REVOKE ALL ON FUNCTION public.fn_band_compliance_probe_5m(timestamptz, timestamptz) FROM PUBLIC;",
        "REVOKE ALL ON FUNCTION public.fn_band_compliance_probe_day(date) FROM PUBLIC;",
        "REVOKE ALL ON FUNCTION public.fn_band_compliance_probe_store(date) FROM PUBLIC;",
    ]
    for statement in ("ALTER ", "DROP ", "DELETE", "UPDATE public", "TRUNCATE"):
        assert statement not in BODY, statement
    for runtime in ("verdify_api_runtime", "verdify_ingestor_runtime", "verdify_mcp", "verdify_dashboard"):
        assert runtime not in BODY, runtime
    # Only the refresh is SECURITY DEFINER, as 290 made it.
    assert BODY.count("SECURITY DEFINER") == 1


def test_the_probe_grade_reuses_the_house_bucket_band_and_frozen_rule():
    body = " ".join(SOURCE.split("AS $probe$", 1)[1].split("$probe$;", 1)[0].split())
    assert "FROM public.fn_band_compliance_5m(p_start, p_end) h" in body
    assert "FROM public.fn_climate_frozen_rows(p_start, p_end) f" in body
    assert "NOT EXISTS (SELECT 1 FROM frozen f WHERE f.ts = c.ts)" in body
    assert "date_bin('5 minutes', c.ts, p_start)" in body
    assert "JOIN house h ON h.bucket = r.bucket" in body
    for probe in PROBES:
        assert f"('{probe}', c.temp_{probe}, c.vpd_{probe})" in body, probe
    # The grade cases are 290's, read from the probe's mean.
    grade = " ".join(M290.split("AS $grade$", 1)[1].split("$grade$;", 1)[0].split())
    for axis in ("temp_f", "vpd_kpa"):
        low, high = ("temp_low", "temp_high") if axis == "temp_f" else ("vpd_low", "vpd_high")
        case = f"WHEN b.{axis} < b.{low} THEN -1 WHEN b.{axis} > b.{high} THEN 1 ELSE 0 END"
        assert case in grade
        assert (
            case.replace(f"b.{axis}", f"r.{axis}").replace(f"b.{low}", f"h.{low}").replace(f"b.{high}", f"h.{high}")
            in body
        )


def test_the_refresh_keeps_290s_house_loop_and_backfills_the_probes_alone():
    def lines(text):
        return [line.strip() for line in uncommented(text).splitlines() if line.strip()]

    def refresh(text):
        return text.split("fn_refresh_band_compliance() RETURNS integer", 1)[1].split("END $refresh$;", 1)[0]

    def house_loop(text):
        body = refresh(text)
        return body[body.index("FOR v_day IN") : body.index("END LOOP;") + len("END LOOP;")]

    # The house loop is 290's, word for word, with one probe store added after the house store.
    new_loop, old_loop = lines(house_loop(SOURCE)), lines(house_loop(M290))
    store = "PERFORM public.fn_band_compliance_store(v_day);"
    assert new_loop == [
        *old_loop[: old_loop.index(store) + 1],
        "PERFORM public.fn_band_compliance_probe_store(v_day);",
        *old_loop[old_loop.index(store) + 1 :],
    ]
    # The probe backfill comes after it, calls the probe store only, and is bounded: oldest first, 7 days a run,
    # days with a house row and no probe rows, from the first day the band audit rows still cover.
    backfill = " ".join(refresh(SOURCE).split("END LOOP;", 1)[1].split())
    assert "fn_band_compliance_store(" not in backfill
    assert backfill.count("PERFORM public.fn_band_compliance_probe_store(v_day);") == 1
    assert "SELECT b.date FROM public.daily_band_compliance b" in backfill
    assert "ORDER BY b.date LIMIT 7" in backfill
    assert "b.date >= v_probe_floor AND b.date < v_today - 1" in backfill
    assert "s.parameter = 'band_house_temp_low' AND s.zone = 'house'" in backfill
    assert "GREATEST(DATE '2026-09-01'," in backfill


def test_the_scorecard_keeps_311s_columns_and_appends_the_probes():
    def columns(body):
        select = body.split("\nSELECT\n", 1)[1].split("\n  FROM (SELECT s.date", 1)[0]
        return [line.strip().rstrip(",") for line in uncommented(select).splitlines() if line.strip()]

    old, new = view_body(M311), view_body(SOURCE)
    assert new.startswith(old.split("    b.temp_above_full_cooling_min\n", 1)[0])
    appended = [f"pr.{axis}_in_band_{probe}_pct" for axis in ("temp", "vpd") for probe in PROBES]
    assert columns(new)[: len(columns(old))] == [*columns(old)]
    assert columns(new)[len(columns(old)) :] == appended
    assert "LEFT JOIN public.daily_band_compliance b ON b.date = d.date" in new
    assert "FROM public.daily_band_compliance_probe p" in new


def test_native_fixture_reads_a_stored_day_independently_and_writes_nothing():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE)\b", re.sub(r"'[^']*'", "''", uncommented(text)))
    assert "fn_band_compliance_probe_5m" not in text  # the independent read does not use the function it checks
    # The CronJob's call runs as its own login, timed against the CronJob's deadline, and leaves finished house days
    # byte-identical.
    assert "SET SESSION AUTHORIZATION verdify_matview_refresh_runtime_login;" in text
    assert "verdify_matview_refresh_runtime.fn_refresh_band_compliance()" in text
    assert "current_setting('probe326.ms')::numeric >= 120000" in text
    assert "WHERE b::text IS DISTINCT FROM h.house" in text
    for probe in PROBES:
        assert f"('{probe}', r.vpd_{probe})" in text, probe
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back production qualification of exact326 and its unchanged seals."""
    assert FIXTURE.exists(), (
        "326 native qualification pending: with production at 325, run scripts/qualify-migration-successor.py "
        "db/migrations/326-per-probe-band-compliance.sql --native-fixture "
        "db/qualification/326-per-probe-band-compliance-fixture.sql --fixture "
        "tests/fixtures/326-per-probe-band-compliance-native-qualification.json on production (every session "
        "rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_326
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_326_SHA256
    assert evidence["qualified_successor"] == registered(326) == registered(PREDECESSOR)
    assert evidence["qualified_successor"] == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    # The refresh finished well inside the CronJob's 300 s deadline on production data.
    assert evidence["native_fixture"]["refresh_ms"] < 120000
