"""Exact336 delivery (#2118 A, C, E and H, #2203, #2187, #2279): retired parts of the database leave.

All three seals move: the digest function names three relations fewer, and the MCP role loses its grant with
slack_alert_runbooks. test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a
disposable physical copy of production that measures the seals and runs db/qualification/336-retired-parts-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 335
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("retired336_delivery", "c0-migration-delivery.py")
six = load("retired336_six", "bootstrap-six-runtime-roles.py")
qualifier = load("retired336_qualifier", "qualify-migration-successor.py")
archives = load("retired336_archives", "check-drop-archives.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_336
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/336-retired-parts-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/336-retired-parts-native-qualification.json"
BASELINE = (ROOT / "db/schema.sql").read_text()
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, 335, 336]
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
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_336_SHA256 == six.RETIRED_PARTS_MIGRATION[2]
    assert six.RETIRED_PARTS_MIGRATION[:2] == (336, c0.SUCCESSOR_336)
    assert c0.SUCCESSOR_336 == "336-retired-parts.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="336 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_336: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["336-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_all_three_seals_move_and_the_chain_binds_the_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert registered(336) == six.SUCCESSOR_336
    assert not set(six.SUCCESSOR_336.values()) & set(predecessor.values())
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(336, six.SUCCESSOR_336), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.RETIRED_PARTS_MIGRATION) + ")"
    assert six.sealed_sql_336() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=336" in expected
    assert f'"{c0.SUCCESSOR_336}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_renews_the_three_receipts():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    after = registered(336)
    assert qualifier.successor_literals(SOURCE) == after
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        renewed = f"decode('{after[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'"
        assert SUCCESSOR_BLOCK.count(renewed) == 1, seal
    renewed = f"UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('{after['mcp']}','hex')"
    assert SUCCESSOR_BLOCK.count(renewed) == 1


def test_the_merged_climate_view_keeps_its_text_columns_comment_and_reader():
    def text(sql):
        return re.sub(r"public\.|[()\s]", "", sql)

    stored = BASELINE.split("CREATE MATERIALIZED VIEW public.v_climate_merged AS", 1)[1].split("WITH NO DATA;", 1)[0]
    plain = BODY.split("CREATE VIEW public.v_climate_merged AS", 1)[1].split(";", 1)[0]
    assert text(plain) == text(stored)
    comment = re.search(r"COMMENT ON MATERIALIZED VIEW public\.v_climate_merged IS (.*;)", BASELINE).group(1)
    assert f"COMMENT ON VIEW public.v_climate_merged IS\n    {comment}" in BODY
    # Grafana's own view (migration 268) comes back with the same columns, option and grant.
    columns = ["bucket", *re.findall(r"\bAS (\w+)", plain)[1:]]
    wrapper = BODY.split("CREATE VIEW verdify_grafana_runtime.v_climate_merged ", 1)[1].split(";", 1)[0]
    listed = wrapper.split("SELECT", 1)[1].split("FROM", 1)[0]
    assert [name.strip() for name in listed.split(",")] == columns and len(columns) == 19
    assert wrapper.startswith("WITH (security_barrier=true)") and wrapper.endswith("FROM public.v_climate_merged")
    assert "GRANT SELECT ON verdify_grafana_runtime.v_climate_merged TO verdify_grafana_runtime;" in BODY


def edits():
    """(function, old text, new text) of each step of the $edit$ block, in its order."""
    block = BODY.split("DO $edit$", 1)[1].split("END $edit$;", 1)[0]
    literal = r"(?:\$(?:old|new)\$(.*?)\$(?:old|new)\$|'([^']*)')"
    rows = re.findall(rf"\('public\.(\w+)\([^']*'(?:::regprocedure)?, {literal},\s*{literal}\)", block, re.S)
    return [(name, a or b, c or d) for name, a, b, c, d in rows]


def test_two_functions_lose_only_the_text_that_names_what_is_gone():
    digest = (ROOT / "db/migrations/309-one-band-retirement.sql").read_text()
    source = {
        "fn_equipment_health": BASELINE.split("CREATE FUNCTION public.fn_equipment_health()", 1)[1].split("$$;", 1)[0],
        "fn_runtime_ordinary_boundary_digest": digest.split(
            "CREATE OR REPLACE FUNCTION public.fn_runtime_ordinary_boundary_digest(p_login_name text)", 1
        )[1].split("$function$;", 1)[0],
    }
    before = dict(source)
    assert len(edits()) == 6
    for name, old, new in edits():
        assert source[name].count(old) == 1, (name, old)
        source[name] = source[name].replace(old, new)
    health = source["fn_equipment_health"]
    assert "stuck" in before["fn_equipment_health"] and "stuck" not in health.lower()
    assert [part in health for part in ("-- WiFi deductions", "-- Heap deductions", "-- Probe health")] == [True] * 3

    def listed(text):
        block = text.split("v_protected_relations text[] := ARRAY[", 1)[1].split("];", 1)[0]
        return re.findall(r"'(\w+)'", block)

    was, now = (listed(texts["fn_runtime_ordinary_boundary_digest"]) for texts in (before, source))
    gone = ["v_relay_stuck", "v_runtime_setpoint_plan_write", "slack_alert_runbooks"]
    assert [name for name in was if name not in gone] == now
    assert f"cardinality(v_protected_relations) <> {len(was)}" in before["fn_runtime_ordinary_boundary_digest"]
    assert f"cardinality(v_protected_relations) <> {len(now)}" in source["fn_runtime_ordinary_boundary_digest"]


def test_no_service_dashboard_or_manifest_names_what_the_migration_drops():
    dropped = {name for _, name in archives.dropped_objects(SOURCE)}
    assert len(dropped) == 26
    named = re.compile(r"(?<![\w.])(?:public\.)?(?:" + "|".join(map(re.escape, dropped)) + r")\b")
    tops = "api verdify_services verdify_schemas mcp ingestor hermes dashboard/app grafana site deploy"
    for top in tops.split():
        for path in (ROOT / top).rglob("*"):
            if path.suffix in {".py", ".ts", ".tsx", ".json", ".yaml", ".sh", ".sql", ".md"}:
                assert not named.search(path.read_text()), path


def test_the_forecast_table_keeps_35_days():
    assert BODY.count("SELECT public.add_retention_policy('public.weather_forecast', INTERVAL '35 days');") == 1
    # The host deletes a forecast after 30 days, so no chunk that the job drops has a row.
    host = (ROOT / "ingestor/tasks/forecast.py").read_text()
    assert "fetched_at < now() - interval '30 days'" in " ".join(host.split()).lower()


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1, name
    schema = "verdify_ha_backfill_runtime."
    backfill = ("climate", "diagnostics", "energy", "equipment_state", "setpoint_snapshot", "system_state")
    assert set(qualifier.locked_relations(SOURCE)) == {
        "public.schema_migrations",
        "public.runtime_ordinary_login_attestation_receipts",
        "public.mcp_runtime_boundary_receipt",
        "public.v_relay_stuck",
        "public.v_climate_merged",
        "verdify_grafana_runtime.v_climate_merged",
        "public.v_iris_planning_context",
        "public.v_plan_comparison",
        "public.v_runtime_setpoint_plan_write",
        "public.slack_alert_runbooks",
        *(schema + name for name in backfill),
    }


def test_native_fixture_reads_as_the_two_logins_and_writes_nothing():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", code)
    assert text.count("SET LOCAL ROLE verdify_grafana_runtime_login;") == 1
    assert text.count(f"SET LOCAL ROLE {INGESTOR};") == 1
    # The chart's own SQL, with Grafana's $__timeFilter expanded.
    for page, panel in (("site-climate-heating", 21), ("site-evidence-economics", 221)):
        board = json.loads((ROOT / f"grafana/dashboards/{page}.json").read_text())
        queries = [t.get("rawSql", "") for p in board["panels"] if p["id"] == panel for t in p["targets"]]
        [chart] = [sql for sql in queries if "v_climate_merged" in sql]
        head = " ".join(chart.split("WHERE $__timeFilter", 1)[0].split())
        assert head in " ".join(text.split()), page
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact336 on a disposable physical copy and its measured seals."""
    assert FIXTURE.exists(), (
        "336 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_336} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_336
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_336_SHA256
    assert evidence["qualified_successor"] == registered(336) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
