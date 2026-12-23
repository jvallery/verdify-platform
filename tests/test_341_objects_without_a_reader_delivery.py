"""Exact341 delivery (#2230): views, functions and tables that nothing reads any more leave the database.

All three seals move: the digest function names less, and the ingestor and MCP lose their grants on what goes.
test_native_qualification_is_recorded is the merge gate for the rolled-back qualification on a disposable physical copy
of production that measures the seals and runs db/qualification/341-objects-without-a-reader-fixture.sql.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 340
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("no_reader341_delivery", "c0-migration-delivery.py")
six = load("no_reader341_six", "bootstrap-six-runtime-roles.py")
qualifier = load("no_reader341_qualifier", "qualify-migration-successor.py")
archives = load("no_reader341_archives", "check-drop-archives.py")
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_341
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/341-objects-without-a-reader-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/341-objects-without-a-reader-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, 335, 336, 337, 338, 339, 340, 341]
PRED_BLOCK = SOURCE[SOURCE.index("DO $predecessor$") : SOURCE.index("END $predecessor$;")]
BODY = SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]
SUCCESSOR_BLOCK = SOURCE[SOURCE.index("DO $successor$") :]
DROPPED = archives.dropped_objects(SOURCE)


def later():
    return [c0.SUCCESSOR_254] + [getattr(c0, f"SUCCESSOR_{n}") for n in NUMBERS]


def files():
    return {getattr(c0, f"SUCCESSOR_{n}"): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in NUMBERS}


def registered(n):
    digests = getattr(c0, f"SUCCESSOR_{n}_DIGESTS")
    return {"api": digests[API], "ingestor": digests[INGESTOR], "mcp": getattr(c0, f"SUCCESSOR_{n}_MCP_DIGEST")}


def dropped(*kinds):
    return {name if "." in name else f"public.{name}" for kind, name in DROPPED if kind in kinds}


def test_exact_ordered_source_admission_denies_unknown_changed_and_skipped():
    raw = MIGRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == c0.SUCCESSOR_341_SHA256 == six.NO_READER_MIGRATION[2]
    assert six.NO_READER_MIGRATION[:2] == (341, c0.SUCCESSOR_341)
    assert c0.SUCCESSOR_341 == "341-objects-without-a-reader.sql"
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="341 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_341: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["341-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def test_all_three_seals_move_and_the_chain_binds_the_exact_ledger_row():
    predecessor = getattr(six, f"SUCCESSOR_{PREDECESSOR}")
    assert registered(341) == six.SUCCESSOR_341
    assert not set(six.SUCCESSOR_341.values()) & set(predecessor.values())
    old = six.seal_profile_sql(PREDECESSOR, predecessor)
    expected = "(" + getattr(six, f"sealed_sql_{PREDECESSOR}")().replace(
        old, six.seal_profile_sql(341, six.SUCCESSOR_341), 1
    )
    expected += " AND " + six.ledger_row_sql(*six.NO_READER_MIGRATION) + ")"
    assert six.sealed_sql_341() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=341" in expected
    assert f'"{c0.SUCCESSOR_341}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()
    assert f"tests/{Path(__file__).name}" in (ROOT / "scripts/ci-local.sh").read_text()


def test_migration_pins_its_exact_predecessor_and_renews_the_three_receipts():
    name = getattr(c0, f"SUCCESSOR_{PREDECESSOR}")
    sha = getattr(c0, f"SUCCESSOR_{PREDECESSOR}_SHA256")
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"'hex') IS DISTINCT FROM '{digest}'") == 1, seal
    after = registered(341)
    assert qualifier.successor_literals(SOURCE) == after
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        renewed = f"decode('{after[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'"
        assert SUCCESSOR_BLOCK.count(renewed) == 1, seal
    renewed = f"UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('{after['mcp']}','hex')"
    assert SUCCESSOR_BLOCK.count(renewed) == 1


def test_no_drop_cascades_and_a_table_goes_only_with_its_archived_rows():
    code, _ = qualifier._code_only(SOURCE)
    assert not re.search(r"\b(CASCADE|IF\s+EXISTS)\b", code)
    counted = re.findall(r"\('(\w+)', \d+\)", BODY.split("END $rows$;", 1)[0])
    assert sorted(f"public.{name}" for name in counted) == sorted(dropped("table"))
    # TimescaleDB refuses a DROP TABLE that names a hypertable beside another table.
    sources = "".join(path.read_text() for path in MIGRATION.parent.glob("*.sql"))
    hypertables = set(re.findall(r"create_hypertable\('(?:public\.)?(\w+)'", sources))
    drops = [re.findall(r"public\.(\w+)", names) for names in re.findall(r"^DROP TABLE (.*?);", code, re.S | re.M)]
    assert sorted(name for names in drops for name in names if name in hypertables) == [
        name for [name, *others] in drops if not others
    ]


def digest_function():
    """The seal function's text as 309 wrote it and 336 changed it, and 341's steps (old text, new text)."""
    text = (ROOT / "db/migrations/309-one-band-retirement.sql").read_text()
    text = text.split("CREATE OR REPLACE FUNCTION public.fn_runtime_ordinary_boundary_digest(p_login_name text)", 1)[1]
    text = text.split("$function$;", 1)[0]
    literal = r"(?:\$(?:old|new)\$(.*?)\$(?:old|new)\$|'([^']*)')"
    earlier = (
        (ROOT / "db/migrations" / c0.SUCCESSOR_336).read_text().split("DO $edit$", 1)[1].split("END $edit$;", 1)[0]
    )
    name = r"'public\.fn_runtime_ordinary_boundary_digest\([^']*'(?:::regprocedure)?, "
    for a, b, c, d in re.findall(rf"\({name}{literal},\s*{literal}\)", earlier, re.S):
        assert text.count(a or b) == 1
        text = text.replace(a or b, c or d)
    block = BODY.split("DO $edit$", 1)[1].split("END $edit$;", 1)[0]
    return text, [(a or b, c or d) for a, b, c, d in re.findall(rf"\({literal},\s*{literal}\)", block, re.S)]


def test_the_seal_function_loses_only_the_text_that_names_what_goes():
    text, edits = digest_function()
    before = text
    assert len(edits) == 12
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)

    def listed(source, name):
        return re.findall(r"'([^']+)'", source.split(f"{name} ", 1)[1].split("ARRAY[", 1)[1].split("];", 1)[0])

    lists = ("v_internal_callees", "v_invoker_helper_closure", "v_protected_relations", "v_protected_sequences")
    gone = {name.removeprefix("public.") for name in dropped("view", "table", "function")}
    # A sequence goes with its table: <table>_<column>_seq.
    owned = tuple(f"{name.removeprefix('public.')}_" for name in dropped("table"))
    for name in lists:
        was, now = listed(before, name), listed(text, name)
        bare = [item.removeprefix("public.").split("(")[0] for item in was]
        kept = [w for w, b in zip(was, bare, strict=True) if b not in gone and not b.startswith(owned)]
        assert now == kept and len(now) < len(was), name
        assert f"cardinality({name}) <> {len(was)}" in before and f"cardinality({name}) <> {len(now)}" in text


def test_no_service_dashboard_or_manifest_names_what_the_migration_drops():
    kinds = [sum(kind == wanted for kind, _ in DROPPED) for wanted in ("view", "function", "table", "role")]
    assert kinds == [172, 122, 38, 4]
    names = {name for kind, name in DROPPED if kind != "role"} | {"verdify_planner_runtime"}
    named = re.compile(r"(?<![\w.])(?:public\.)?(?:" + "|".join(map(re.escape, names)) + r")\b")
    tops = "api verdify_services verdify_schemas mcp ingestor hermes dashboard/app grafana site deploy"
    for top in tops.split():
        for path in (ROOT / top).rglob("*"):
            if path.suffix in {".py", ".ts", ".tsx", ".json", ".yaml", ".sh", ".sql", ".md"}:
                found = named.search(path.read_text())
                assert not found, f"{path}: {found[0]}"


@pytest.mark.parametrize(
    ("schema", "files"),
    [
        ("verdify_grafana_runtime", "grafana/**/*.json"),
        ("verdify_lab_publisher_runtime", "scripts/lab*"),
        ("verdify_setpoint_server_runtime", "scripts/setpoint-server.py"),
        ("verdify_vision_runtime", "deploy/k8s/vision/src/*.py"),
    ],
)
def test_no_login_reads_what_leaves_its_own_schema(schema, files):
    """Its SQL names these objects without the schema, and a public object of the same name is closed to the login."""
    names = "|".join({name.split(".")[1] for _, name in DROPPED if name.startswith(f"{schema}.")})
    paths = list(ROOT.glob(files))
    assert names and paths
    read = re.compile(rf"\b(?:FROM|JOIN|INTO)\s+(?:{names})\b|\b(?=fn_)(?:{names})\(", re.IGNORECASE)
    for path in paths:
        found = read.search(path.read_text().replace("\\n", " "))
        assert not found, f"{path}: {found[0]}"


def test_file_is_wrap_safe_and_every_session_ends_in_rollback():
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    for name, sql in qualifier.sessions(SOURCE, (), checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), name
        assert sql.count("ROLLBACK;") == 1, name
    # Beyond what goes: the receipts, one rebuilt view, and the tables that a dropped foreign key locks.
    stays = """schema_migrations runtime_ordinary_login_attestation_receipts mcp_runtime_boundary_receipt
        v_irrigation_fertigation_runs treatments observations harvests nutrient_recipes crops positions alert_log
        equipment zones planner_trigger_ledger policy_delivery_outbox effective_policy_vectors control_assignments
        control_experiments greenhouses"""
    assert set(qualifier.locked_relations(SOURCE)) - dropped("view", "table") == {
        f"public.{name}" for name in stays.split()
    }


def test_native_fixture_writes_nothing():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP)\b", code)
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_native_qualification_is_recorded():
    """Merge gate: the rolled-back qualification of exact341 on a disposable physical copy and its measured seals."""
    assert FIXTURE.exists(), (
        "341 native qualification pending: run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_341} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)}, with --apply-first for each merged predecessor production has not applied (on a "
        "disposable copy; every session rolls back), and commit the fixture it writes"
    )
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == c0.SUCCESSOR_341
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_341_SHA256
    assert evidence["qualified_successor"] == registered(341) == qualifier.successor_literals(SOURCE)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
