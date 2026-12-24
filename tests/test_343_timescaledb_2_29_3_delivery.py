"""Exact343 delivery (#2390): TimescaleDB 2.29.3 as the file's first command, pgvector 0.8.7, two rebuilt GIN indexes.

The update needs the database image with PostgreSQL 16.16, so production runs that image already when 343 comes. One
seal moves, the one of MCP: it hashes two functions of TimescaleDB, whose definitions name the library with its version.
test_native_qualification_is_recorded is the merge gate. It wants the armed and rolled-back qualification on a copy of
production that runs the new image before production does (scripts/qualify-migration-successor.py --copy-image).
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR = 342
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
UPDATE = "ALTER EXTENSION timescaledb UPDATE TO '2.29.3'"
# The image that production gets just before 343: PostgreSQL 16.16, TimescaleDB 2.29.3 and pgvector 0.8.7.
IMAGE = (
    "registry.vallery.net/verdifyconsultancy/verdify-timescaledb"
    "@sha256:a8fec1e5ae8f97e34f314912d02322013ebf4c5ba9c6a099713a66c873ea9d27"
)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("timescale343_delivery", "c0-migration-delivery.py")
six = load("timescale343_six", "bootstrap-six-runtime-roles.py")
qualifier = load("timescale343_qualifier", "qualify-migration-successor.py")
guard = qualifier._guard()
safety = qualifier._safety()
MIGRATION = ROOT / "db/migrations" / c0.SUCCESSOR_343
SOURCE = MIGRATION.read_text()
NATIVE = ROOT / "db/qualification/343-timescaledb-2-29-3-fixture.sql"
FIXTURE = ROOT / "tests/fixtures/343-timescaledb-2-29-3-native-qualification.json"
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 332), *range(334, 344)]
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
    sha = hashlib.sha256(MIGRATION.read_bytes()).hexdigest()
    assert sha == c0.SUCCESSOR_343_SHA256
    assert six.TIMESCALE_2_29_3_MIGRATION == (343, c0.SUCCESSOR_343, sha)
    c0.reviewed_post_254(later(), files())
    c0.reviewed_post_254(later()[:-1], files())
    with pytest.raises(c0.DeliveryError, match="343 successor source drift"):
        c0.reviewed_post_254(later(), {**files(), c0.SUCCESSOR_343: "0" * 64})
    rows = later()
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + ["343-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files())


def ledger(**stamped):
    """Ledger rows of the migrations that moved TimescaleDB, each with the SHA-256 given for its number."""
    return {
        ("db/migrations", "db/migrations/" + getattr(c0, f"SUCCESSOR_{number[1:]}")): {"sha256": sha}
        for number, sha in stamped.items()
    }


def test_the_resource_contract_requires_the_version_that_the_ledger_says():
    """The hook compares it with the live version before the runner starts, so 2.29.2 holds until 343 is stamped."""
    old, new = c0.SUCCESSOR_323_SHA256, c0.SUCCESSOR_343_SHA256
    assert c0.resource_timescale_version(ledger(n323=old)) == "2.29.2"
    assert c0.resource_timescale_version(ledger(n323=old, n343=new)) == "2.29.3"
    for drifted, name in ((ledger(n323=old, n343="0" * 64), "343"), (ledger(n323="0" * 64, n343=new), "323")):
        with pytest.raises(c0.DeliveryError, match=f"{name} successor source drift"):
            c0.resource_timescale_version(drifted)


def test_the_update_is_the_files_first_command_and_the_file_is_wrap_safe():
    assert SOURCE.splitlines()[0] == f"-- verdify-migrate: first-command {UPDATE};"
    assert guard.first_command(SOURCE) == (UPDATE, "2.29.3")
    assert not safety.classify(MIGRATION).self_committing
    qualifier.refuse_transaction_control(SOURCE)
    checks = qualifier.native_checks(NATIVE) + qualifier.reader_checks()
    plan = qualifier.sessions(SOURCE, (), checks)
    for name in ("probe", "final"):
        assert plan[name].startswith(f"{UPDATE} \\; BEGIN;\nDO $first_command_bounds$"), name
        assert plan[name].endswith("ROLLBACK;\n") and plan[name].count("ROLLBACK;") == 1, name
    assert "ALTER EXTENSION" not in plan["before"] + plan["after"]


def test_the_body_updates_pgvector_and_rebuilds_the_two_gin_indexes_and_does_nothing_else():
    """The native fixture refuses when the database has a GIN index that is not one of these two."""
    assert [part.strip() for part in re.sub(r"--[^\n]*", "", BODY).split(";") if part.strip()] == [
        "ALTER EXTENSION vector UPDATE TO '0.8.7'",
        "REINDEX INDEX public.idx_plan_journal_climate_intents",
        "REINDEX INDEX public.idx_plan_journal_structured",
    ]


def test_predecessor_binds_the_receipts_of_342_and_the_updated_extension():
    name, sha = c0.SUCCESSOR_342, c0.SUCCESSOR_342_SHA256
    assert hashlib.sha256((ROOT / "db/migrations" / name).read_bytes()).hexdigest() == sha
    assert f"seq={PREDECESSOR} AND filename='db/migrations/{name}'" in PRED_BLOCK and f"sha256='{sha}'" in PRED_BLOCK
    assert f"seq>{PREDECESSOR})" in PRED_BLOCK and "stamp_method='runner'" in PRED_BLOCK
    assert "IS DISTINCT FROM '2.29.3'" in PRED_BLOCK
    # The update has moved the live MCP digest already when this block runs.
    assert "boundary_digest(" not in PRED_BLOCK
    for seal, digest in registered(PREDECESSOR).items():
        assert PRED_BLOCK.count(f"boundary_sha256=decode('{digest}','hex')") == 1, seal


def test_only_the_mcp_seal_moves_and_the_chain_binds_the_exact_ledger_row():
    old, new = registered(PREDECESSOR), registered(343)
    assert {seal for seal in new if new[seal] != old[seal]} == {"mcp"}
    assert qualifier.successor_literals(SOURCE) == new == six.SUCCESSOR_343
    assert SOURCE.count(f"receipt SET boundary_sha256=decode('{new['mcp']}','hex') WHERE singleton;") == 1
    assert len(re.findall(r"receipts? SET", SOURCE)) == 1
    before = six.seal_profile_sql(PREDECESSOR, six.SUCCESSOR_342)
    expected = "(" + six.sealed_sql_342().replace(before, six.seal_profile_sql(343, six.SUCCESSOR_343), 1)
    expected += " AND " + six.ledger_row_sql(*six.TIMESCALE_2_29_3_MIGRATION) + ")"
    assert six.sealed_sql_343() == expected
    assert "(SELECT max(seq) FROM public.schema_migrations WHERE source='db/migrations')=343" in expected
    assert f'"{c0.SUCCESSOR_343}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()


def database(seals):
    """What the hook reads before and after the runner, from a database with these seals and receipts."""
    ordinary = {
        **{key: seals[key] for key in ("api", "ingestor")},
        **{f"{key}_receipt": seals[key] for key in ("api", "ingestor")},
        "receipt_count": 2,
        "column_update": None,
        "table_update": False,
    }
    granted = ("scorecard", "scorecard_exec", "band_exec", "season_exec", "zone_exec", "anchor_read", "profile_read")
    mcp = {"mcp": seals["mcp"], "mcp_receipt": seals["mcp"], "mcp_login": True, "mcp_arm_read": False}
    mcp |= {"mcp_experiment_read": False, **{f"outcome_{name}": True for name in granted}}

    def read(sql, environment):
        if "fn_mcp_runtime_boundary_digest" in sql:
            return json.dumps(mcp)
        return json.dumps(ordinary) if "fn_runtime_ordinary_boundary_digest" in sql else "a" * 64

    return read


def test_the_hook_accepts_the_seals_of_343_once_it_is_stamped_and_no_earlier(monkeypatch):
    """The hook reads the seals again when 343 is committed and cannot go back. A gap in its chain fails that sync."""
    contract = {"version": c0.transition.RESOURCE_VERSION, "predecessor_ledger_sha256": "a" * 64}
    before, after = later()[:-1], later()
    for stamped, number, accepted in (
        (before, 342, True),
        (after, 343, True),
        (before, 343, False),
        (after, 342, False),
    ):
        monkeypatch.setattr(c0, "psql", database(registered(number)))
        if accepted:
            c0.verify_post_249(contract, {}, later=stamped)
        else:
            with pytest.raises(c0.DeliveryError, match="reviewed MCP ordinary boundary is not exact"):
                c0.verify_post_249(contract, {}, later=stamped)
    monkeypatch.setattr(c0, "psql", database({**registered(343), "api": "0" * 64}))
    with pytest.raises(c0.DeliveryError, match="reviewed post-249 boundary is not exact"):
        c0.verify_post_249(contract, {}, later=after)


def test_native_fixture_changes_no_table_itself():
    text = NATIVE.read_text()
    code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", text))
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|CREATE|ALTER|DROP|TRUNCATE)\b", code)
    assert "SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;" in text
    assert text.count("RESET SESSION AUTHORIZATION;") == 1
    assert text.strip().splitlines()[-1].endswith("'all_passed', true)::text;")


def test_the_projection_is_the_files_literals():
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["migration"] == c0.SUCCESSOR_343
    assert evidence["projected_successor"] == qualifier.successor_literals(SOURCE)


def test_native_qualification_is_recorded():
    """Merge gate: the armed and rolled-back qualification of exact343 on a copy of production with the new image."""
    evidence = json.loads(FIXTURE.read_text())
    assert evidence["final_migration_qualification_pending"] is False, (
        "343 native qualification pending. When production has 342, run scripts/qualify-migration-successor.py "
        f"db/migrations/{c0.SUCCESSOR_343} --native-fixture {NATIVE.relative_to(ROOT)} --fixture "
        f"{FIXTURE.relative_to(ROOT)} --copy-image {IMAGE} --arm-extension-update 2.29.3 --expect-extension-version "
        "2.29.2 with --kubectl, --verified-backup and --verified-backup-sha256, and commit the fixture it writes"
    )
    assert evidence["migration"] == c0.SUCCESSOR_343
    assert evidence["exact_final_migration_sha256"] == c0.SUCCESSOR_343_SHA256
    assert evidence["qualified_successor"] == registered(343)
    assert evidence["before"] == evidence["after_rollback"] == registered(PREDECESSOR)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["first_command"] == UPDATE
    assert evidence["extension_after_rollback"] == "2.29.2"
    assert evidence["preconditions_rechecked_before"] == ["probe", "final"]
    assert evidence["verified_backup"]["verified_on_backup_volume"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(NATIVE.read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    # The copy ran the new image, and its seals before the update were production's.
    assert evidence["target"] == "copy" and evidence["copy_image"] == IMAGE
    assert evidence["readback"]["server_version"]["copy"] == "16.16"
    assert evidence["readback"]["ledger_and_digests_equal"] is True


def test_nothing_stands_outside_the_checks_and_every_check_refuses():
    """A lost lock, a check that only warns or a statement outside the checks would pass the qualification as well."""
    text = re.sub(r"(?m)^\s*--[^\n]*\n", "", SOURCE)
    opening, checks, _, seals, rest = re.split(r"(DO \$(?:predecessor|successor)\$.*?END \$\w+\$;)", text, flags=re.S)
    assert re.sub(r"\s+", " ", opening).strip() == (
        "SET LOCAL search_path = pg_catalog, public, pg_temp; LOCK TABLE public.schema_migrations, "
        "public.runtime_ordinary_login_attestation_receipts, public.mcp_runtime_boundary_receipt "
        "IN SHARE ROW EXCLUSIVE MODE;"
    )
    assert rest.strip() == ""
    assert (
        re.findall(r"RAISE (\w+)", checks) == ["EXCEPTION"] and re.findall(r"RAISE (\w+)", seals) == ["EXCEPTION"] * 2
    )
    # Every condition refuses by itself: they are joined by OR at the first level, and none is missing.
    starts = [
        re.sub(r"\s+", " ", line).strip()[:44] for line in re.findall(r"(?m)^(?: {4}IF| {8}(?:OR|AND)) .*", checks)
    ]
    assert starts == [
        "IF current_user <> 'verdify'",
        "OR (SELECT extversion FROM pg_catalog.pg_ext",
        "OR NOT EXISTS(SELECT 1 FROM public.schema_mi",
        "OR EXISTS(SELECT 1 FROM public.schema_migrat",
        "OR (SELECT count(*) FROM public.runtime_ordi",
        "OR (SELECT count(*) FROM public.mcp_runtime_",
        "OR NOT EXISTS(SELECT 1 FROM public.runtime_o",
        "OR NOT EXISTS(SELECT 1 FROM public.runtime_o",
        "OR NOT EXISTS(SELECT 1 FROM public.mcp_runti",
    ]
    assert len(re.findall(r"(?m)^(?: {4}IF encode| {8}OR (?:encode|EXISTS))", seals)) == 4
