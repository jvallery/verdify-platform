"""Exact331 delivery (#2227): eight views in the lab publisher's schema for the numbers of lab.verdify.ai.

331 creates the eight views, makes each a security barrier and grants SELECT to verdify_lab_publisher_runtime alone.
What a view does not name cannot reach the public site, so the columns are pinned here. No seal moves.
tests/test_dashboard_db_lab_views_331.py runs the views on the campaign's private TimescaleDB.
test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production that measured the seals and ran db/qualification/331-lab-site-views-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 330
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
ROLE = "verdify_lab_publisher_runtime"
# Every column the public site can be made from, and the table or view it is read from.
VIEWS = {
    "lab_day": (
        "v_daily_record",
        "date complete graded_min both_in_band_pct temp_in_band_pct vpd_in_band_pct starts_climate kwh_metered_24h",
    ),
    "lab_wall_day": (
        "daily_band_compliance_probe",
        "date wall both_graded_min both_in_min temp_graded_min temp_in_min temp_below_min temp_above_min "
        "vpd_graded_min vpd_in_min vpd_below_min vpd_above_min",
    ),
    "lab_band": ("crop_band_anchors", "series anchor value changed_on"),
    "lab_watering": (
        "irrigation_slot irrigation_line",
        "zone kind days start_kind start_min on_s count gap_s",
    ),
    "lab_watering_run": ("irrigation_ledger irrigation_line", "date zone kind result"),
    "lab_water_day": ("v_water_daily", "date gallons"),
    "lab_tank": ("v_hydro_status", "ts ph ph_in_range salt salt_in_range temp temp_in_range"),
    "lab_review_day": ("planner_review", "date"),
}


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("lab331_delivery", "c0-migration-delivery.py")
six = load("lab331_six", "bootstrap-six-runtime-roles.py")
maintenance = load("lab331_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("lab331_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_331
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/331-lab-site-views-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/331-lab-site-views-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 332)]
PRED_BLOCK = SOURCE[SOURCE.index("DO $predecessor$") : SOURCE.index("END $predecessor$;")]
SUCCESSOR_BLOCK = SOURCE[SOURCE.index("DO $successor$") :]


def code(text):
    """SQL without comments, with every string blanked."""
    return re.sub(r"'(?:[^']|'')*'", "''", re.sub(r"--[^\n]*", "", text))


def later():
    return [c0.SUCCESSOR_254] + [getattr(c0, f"SUCCESSOR_{n}") for n in NUMBERS]


def files():
    return {getattr(c0, f"SUCCESSOR_{n}"): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in NUMBERS}


def registered(n):
    digests = getattr(c0, f"SUCCESSOR_{n}_DIGESTS")
    return {"api": digests[API], "ingestor": digests[INGESTOR], "mcp": getattr(c0, f"SUCCESSOR_{n}_MCP_DIGEST")}


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_331_SHA256 == six.LAB_SITE_VIEWS_MIGRATION[2]
    assert six.LAB_SITE_VIEWS_MIGRATION[:2] == (331, c0.SUCCESSOR_331)
    assert c0.SUCCESSOR_331 == "331-lab-site-views.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="331 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_331: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["331-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_331 == predecessor
    assert registered(331) == registered(PREDECESSOR) == {k: six.SUCCESSOR_331[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(331, six.SUCCESSOR_331), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.LAB_SITE_VIEWS_MIGRATION) + ")"
    assert six.sealed_sql_331() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=331" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_331()) == 1
    assert f'"{c0.SUCCESSOR_331}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact330_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(331).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'331 refuses an unqualified predecessor'" in SOURCE and "'331 changed a runtime boundary'" in SOURCE
    assert "UPDATE public." not in SOURCE


def test_the_body_only_creates_the_eight_views_for_the_publisher():
    body = code(SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0])
    statements = [" ".join(s.split()) for s in body.split(";") if s.strip()]
    names = list(VIEWS)
    for name, view, comment in zip(names, statements[0:16:2], statements[1:16:2], strict=True):
        assert view.startswith(f"CREATE VIEW {ROLE}.{name} WITH (security_barrier=true) AS SELECT "), name
        assert comment.startswith(f"COMMENT ON VIEW {ROLE}.{name} IS"), name
        sources, columns = VIEWS[name]
        assert re.findall(r"(?:FROM|JOIN) public\.(\w+)", view) == sources.split(), name
        assert "*" not in view and "public.fn_" not in view, name
        # The output name is the last word of each item between SELECT and FROM.
        listed = re.sub(r"\([^()]*\)", "", view.split(" AS SELECT ", 1)[1].split(" FROM public.", 1)[0])
        assert [re.split(r"[ .]", item)[-1] for item in listed.split(", ")] == columns.split(), name
    everything = ", ".join(f"{ROLE}.{name}" for name in names)
    assert statements[16:] == [f"REVOKE ALL ON {everything} FROM PUBLIC", f"GRANT SELECT ON {everything} TO {ROLE}"]
    for forbidden in ("SECURITY DEFINER", "WITH GRANT OPTION", "TO PUBLIC", "DROP ", "ALTER ", "OR REPLACE"):
        assert forbidden not in code(SOURCE).upper(), forbidden


def test_only_the_house_band_and_planned_runs_leave_the_database():
    assert "WHERE crop_type = 'house' AND series IN ('temp_low', 'temp_high', 'vpd_low', 'vpd_high');" in SOURCE
    assert "WHERE r.cause IN ('schedule', 'feed');" in SOURCE
    assert "WHERE kind = 'daily' AND status = 'written';" in SOURCE


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
    }


def test_native_fixture_reads_every_view_as_the_publisher_and_writes_nothing():
    text = NATIVE.read_text()
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", code(text))
    assert f"SET LOCAL ROLE {ROLE}_login" in text and "IF v_seconds > 5 THEN" in text
    assert re.findall(r"'(lab_\w+)'", text.split("v_view text;", 1)[0]) == list(VIEWS)
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact331 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "331 native qualification pending: run scripts/qualify-migration-successor.py "
        "db/migrations/331-lab-site-views.sql --apply-first db/migrations/330-keep-climate-and-energy-readings.sql "
        "(while production is at 329) --native-fixture db/qualification/331-lab-site-views-fixture.sql --fixture "
        "tests/fixtures/331-lab-site-views-native-qualification.json (on a disposable copy; every session rolls back) "
        "and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_331
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_331_SHA256
    assert evidence["qualified_successor"] == registered(331) == registered(PREDECESSOR)
    assert evidence["qualified_successor"] == qualifier.successor_literals(SOURCE)
    assert evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True and evidence["compressed_readers"]["failures"] == []
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
    assert evidence["readback"]["relation_locks"] == ["AccessShareLock"]
