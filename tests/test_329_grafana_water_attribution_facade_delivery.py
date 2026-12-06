"""Exact329 delivery (#2065): Grafana's water attribution facade reads the public view directly.

268 gave Grafana verdify_grafana_runtime.v_water_attribution_daily as a view over the security-definer wrapper
verdify_grafana_runtime.fn_read_v_water_attribution_daily(), which computes every column of every day. Its run counts
come from v_water_run_accounting and take longer than a minute, so the shared water panels (site-climate 107;
site-climate-water 4, 7, 8 and 107) hit the Grafana login's 15 s statement timeout although none reads them. 329
replaces the facade's body with the same 17 columns read straight from public.v_water_attribution_daily, so the planner
computes only what a panel selects. Same name, columns, owner, security barrier and grant. No seal moves.
test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production that measured the seals and ran db/qualification/329-grafana-water-attribution-facade-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 328
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
COLUMNS = (
    "date",
    "greenhouse_id",
    "quality_filtered_meter_gal",
    "attributed_gal",
    "climate_wetting_gal",
    "wall_irrigation_gal",
    "wall_fertigation_gal",
    "unsupported_path_gal",
    "ambiguous_gal",
    "manual_or_unattributed_gal",
    "command_only_runs",
    "ambiguous_runs",
    "meter_attributed_runs",
    "conservation_error_gal",
    "ledger_quality",
    "resource_quality",
    "available_for_scoring",
)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("water329_delivery", "c0-migration-delivery.py")
six = load("water329_six", "bootstrap-six-runtime-roles.py")
maintenance = load("water329_maintenance", "bootstrap-maintenance-runtime-roles.py")
qualifier = load("water329_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_329
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/329-grafana-water-attribution-facade-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/329-grafana-water-attribution-facade-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330)]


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


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_329_SHA256 == six.GRAFANA_WATER_FACADE_MIGRATION[2]
    assert six.GRAFANA_WATER_FACADE_MIGRATION[:2] == (329, c0.SUCCESSOR_329)
    assert c0.SUCCESSOR_329 == "329-grafana-water-attribution-facade.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="329 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_329: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["329-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_successor_keeps_every_seal_and_binds_its_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert six.SUCCESSOR_329 == predecessor
    assert registered(329) == registered(PREDECESSOR) == {k: six.SUCCESSOR_329[k] for k in ("api", "ingestor", "mcp")}
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(329, six.SUCCESSOR_329), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.GRAFANA_WATER_FACADE_MIGRATION) + ")"
    assert six.sealed_sql_329() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=329" in expected
    assert six.sealed_sql().count(" OR " + getattr(six, f"sealed_sql_{PREDECESSOR}")() + " OR " + expected) == 1
    assert maintenance.contract_sql().count(" OR " + six.sealed_sql_329()) == 1
    assert (
        '"329-grafana-water-attribution-facade.sql",'
        in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    )
    assert "tests/test_329_grafana_water_attribution_facade_delivery.py" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_exact328_and_proves_the_seals_unchanged():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(329).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SUCCESSOR_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
        assert SOURCE.count(f"'{digest}'") == 2, seal
    assert qualifier.successor_literals(SOURCE) == registered(PREDECESSOR)
    assert "'329 refuses an unqualified predecessor'" in SOURCE and "'329 changed a runtime boundary'" in SOURCE
    assert "UPDATE public.runtime_ordinary_login_attestation_receipts" not in SOURCE
    assert "UPDATE public.mcp_runtime_boundary_receipt" not in SOURCE


def test_the_body_only_replaces_the_facade_with_the_same_columns_over_the_public_view():
    code = re.sub(r"'(?:[^']|'')*'", "''", BODY)
    statements = [" ".join(s.split()) for s in code.split(";") if s.strip()]
    assert statements[0] == (
        "CREATE OR REPLACE VIEW verdify_grafana_runtime.v_water_attribution_daily WITH (security_barrier=true) AS "
        "SELECT " + ", ".join(f'"{c}"' for c in COLUMNS) + " FROM public.v_water_attribution_daily"
    )
    assert statements[1].startswith("COMMENT ON VIEW verdify_grafana_runtime.v_water_attribution_daily IS")
    assert len(statements) == 2
    code = uncommented(SOURCE).upper()
    for forbidden in ("SECURITY DEFINER", "WITH GRANT OPTION", "TO PUBLIC", "DROP ", "GRANT ", "REVOKE ", "ALTER "):
        assert forbidden not in code, forbidden
    # The predecessor finds the facade over the wrapper; the successor finds it over the public view only.
    assert "fn_read_v_water_attribution_daily()'::regprocedure" in PRED_BLOCK
    assert "d.refobjid='public.v_water_attribution_daily'::regclass" in SUCCESSOR_BLOCK


def test_the_268_facade_had_these_columns_in_this_order():
    text = (ROOT / "db/migrations/268-six-runtime-workload-role-boundaries.sql").read_text()
    line = next(
        item
        for item in text.splitlines()
        if "FUNCTION verdify_grafana_runtime.fn_read_v_water_attribution_daily" in item
    )
    returned = re.findall(r'"([a-z_]+)" [a-z ]+', line.split("RETURNS TABLE(", 1)[1])
    assert tuple(returned) == COLUMNS


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    code = uncommented(SOURCE).upper()
    for forbidden in (r"\bCOMMIT\b", r"CONCURRENTLY", r"VACUUM", r"ALTER SYSTEM", r"PASSWORD", r"\bTRIGGER\b"):
        assert not re.search(forbidden, code), forbidden
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1 and "COMMIT" not in sql.upper().replace("ON COMMIT DROP", ""), name
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
        "verdify_grafana_runtime.v_water_attribution_daily",
    }


def test_native_fixture_reads_each_water_panel_as_grafana_and_writes_nothing():
    text = NATIVE.read_text()
    qualifier.native_checks(NATIVE)
    assert not re.search(
        r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", re.sub(r"'[^']*'", "''", uncommented(text))
    )
    assert "SET LOCAL ROLE verdify_grafana_runtime_login" in text
    assert "SET LOCAL search_path = verdify_grafana_runtime, pg_catalog, public, pg_temp" in text
    for panel in ("site-climate 107", "site-climate-water 4", "site-climate-water 7", "site-climate-water 8"):
        assert f"('{panel}'," in text, panel
    assert "('site-climate-water 107'," in text and "IF v_seconds > 5 THEN" in text
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_the_water_panels_read_the_facade_by_its_name_and_drop_the_nested_time_macro():
    water = json.loads((ROOT / "grafana/dashboards/site-climate-water.json").read_text())
    climate = json.loads((ROOT / "grafana/dashboards/site-climate.json").read_text())

    def panels(board):
        for panel in board["panels"]:
            yield panel
            yield from panel.get("panels", [])

    sql = {
        (uid, panel["id"]): " ".join(t.get("rawSql", "") for t in panel.get("targets", []))
        for uid, board in (("site-climate-water", water), ("site-climate", climate))
        for panel in panels(board)
    }
    for key in (("site-climate", 107), *(("site-climate-water", n) for n in (4, 7, 8, 107))):
        assert "FROM v_water_attribution_daily" in sql[key], key
        assert "$__time(" not in sql[key], key
    assert "(date + time '12:00')::timestamptz AS \"time\"" in sql["site-climate-water", 107]


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact329 on a disposable physical copy, its unchanged seals."""
    assert FIXTURE.exists(), (
        "329 native qualification pending: run scripts/qualify-migration-successor.py "
        "db/migrations/329-grafana-water-attribution-facade.sql --apply-first "
        "db/migrations/328-retired-runtime-logins-lose-their-credentials.sql (while production is at 327) "
        "--native-fixture db/qualification/329-grafana-water-attribution-facade-fixture.sql --fixture "
        "tests/fixtures/329-grafana-water-attribution-facade-native-qualification.json (on a disposable copy; every "
        "session rolls back) and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_329
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_329_SHA256
    assert evidence["qualified_successor"] == registered(329) == registered(PREDECESSOR)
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
