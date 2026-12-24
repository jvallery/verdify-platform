"""Exact345 to exact349: one chain that is released together behind the database update (343) and 344.

345 drops two columns of the greenhouse row, 346 the tables that no program writes, 347 makes the logins of the two
backups, 348 lets two views read only the days that they need, and 349 drops four unused roles.

test_native_qualification_is_recorded is the merge gate for the rolled-back qualification of each file on a disposable
physical copy of production, which measures the seals and runs the file's checks in db/qualification.
"""

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API, INGESTOR = "verdify_api_runtime_login", "verdify_ingestor_runtime_login"
CHAIN = [345, 346, 347, 348, 349]
NUMBERS = [*range(255, 292), 293, 294, 296, *range(301, 330), 330, 331, 334, *range(335, 350)]
# The seals that a file moves. 345 is written for all three; the copy shows which of them really move.
MOVES = {346: "all", 347: "none", 348: "all", 349: "ordinary"}


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


c0 = load("chain345_delivery", "c0-migration-delivery.py")
six = load("chain345_six", "bootstrap-six-runtime-roles.py")
qualifier = load("chain345_qualifier", "qualify-migration-successor.py")
safety = qualifier._safety()


def name(n):
    return getattr(c0, f"SUCCESSOR_{n}")


def migration(n):
    return ROOT / "db/migrations" / name(n)


def native(n):
    return ROOT / "db/qualification" / f"{Path(name(n)).stem}-fixture.sql"


def registered(n):
    digests = getattr(c0, f"SUCCESSOR_{n}_DIGESTS")
    return {"api": digests[API], "ingestor": digests[INGESTOR], "mcp": getattr(c0, f"SUCCESSOR_{n}_MCP_DIGEST")}


def later(last=349):
    return [c0.SUCCESSOR_254] + [name(n) for n in NUMBERS if n <= last]


def files(last=349):
    return {name(n): getattr(c0, f"SUCCESSOR_{n}_SHA256") for n in NUMBERS if n <= last}


@pytest.mark.parametrize("n", CHAIN)
def test_exact_source_is_admitted_and_a_changed_one_is_not(n):
    raw = migration(n).read_bytes()
    [ledger] = [v for v in vars(six).values() if isinstance(v, tuple) and v[:1] == (n,)]
    assert ledger == (n, name(n), hashlib.sha256(raw).hexdigest())
    assert ledger[2] == getattr(c0, f"SUCCESSOR_{n}_SHA256")
    c0.reviewed_post_254(later(n), files(n))
    with pytest.raises(c0.DeliveryError, match=f"{n} successor source drift"):
        c0.reviewed_post_254(later(n), {**files(n), name(n): "0" * 64})
    rows = later(n)
    for invalid in (rows + ["399-unknown.sql"], rows[:-2] + rows[-1:], rows[:-1] + [f"{n}-other.sql"]):
        with pytest.raises(c0.DeliveryError, match="unreviewed"):
            c0.reviewed_post_254(invalid, files(n))
    assert f'"{name(n)}",' in (ROOT / "tests/test_experiment_schema_migration.py").read_text()


@pytest.mark.parametrize("n", CHAIN)
def test_the_chain_binds_the_exact_ledger_row_and_the_seals(n):
    assert registered(n) == {k: getattr(six, f"SUCCESSOR_{n}")[k] for k in ("api", "ingestor", "mcp")}
    assert qualifier.successor_literals(migration(n).read_text()) == registered(n)
    before, after = registered(n - 1), registered(n)
    moved = {k for k in before if before[k] != after[k]}
    if n in MOVES:
        assert moved == {"all": {"api", "ingestor", "mcp"}, "ordinary": {"api", "ingestor"}, "none": set()}[MOVES[n]]
    old = six.seal_profile_sql(n - 1, getattr(six, f"SUCCESSOR_{n - 1}"))
    expected = getattr(six, f"sealed_sql_{n - 1}")().replace(
        old, six.seal_profile_sql(n, getattr(six, f"SUCCESSOR_{n}")), 1
    )
    ledger = six.ledger_row_sql(n, name(n), getattr(c0, f"SUCCESSOR_{n}_SHA256"))
    assert getattr(six, f"sealed_sql_{n}")() == "(" + expected + " AND " + ledger + ")"


@pytest.mark.parametrize("n", CHAIN)
def test_each_file_pins_its_predecessor_and_renews_the_receipts(n):
    source = migration(n).read_text()
    before = source[source.index("DO $predecessor$") : source.index("END $predecessor$;")]
    sha = hashlib.sha256(migration(n - 1).read_bytes()).hexdigest()
    assert f"seq={n - 1} AND filename='db/migrations/{name(n - 1)}'" in before and f"sha256='{sha}'" in before
    assert f"seq>{n - 1})" in before and "stamp_method='runner'" in before
    for seal in set(registered(n - 1).values()):
        assert before.count(f"IS DISTINCT FROM '{seal}'") == 1
    after = source[source.index("DO $successor$") :]
    for login, seal in ((API, "api"), (INGESTOR, "ingestor")):
        renewed = f"decode('{registered(n)[seal]}','hex'), captured_at=clock_timestamp() WHERE login_name='{login}'"
        assert after.count(renewed) == (0 if n == 347 else 1), seal
    renewed = f"mcp_runtime_boundary_receipt SET boundary_sha256=decode('{registered(n)['mcp']}','hex') WHERE singleton"
    assert after.count(renewed) == (0 if n in (347, 349) else 1)
    # Nothing runs between the check of the predecessor and the first statement but settings and the three ledgers' lock.
    head = re.sub(r"--[^\n]*", "", source[: source.index("DO $predecessor$")])
    assert {s.split()[0] for s in head.split(";") if s.strip()} == {"SET", "LOCK"}


@pytest.mark.parametrize("n", CHAIN)
def test_each_file_is_wrap_safe_and_every_session_ends_in_rollback(n):
    source = migration(n).read_text()
    assert not safety.classify(migration(n)).self_committing
    qualifier.refuse_transaction_control(source)
    checks = qualifier.native_checks(native(n)) + qualifier.reader_checks()
    first = [qualifier.applied_first(migration(m))[1] for m in range(344, n)]
    for label, sql in qualifier.sessions(source, first, checks).items():
        assert sql.startswith("BEGIN") and sql.endswith("ROLLBACK;\n"), label


def test_no_drop_says_cascade():
    for n in CHAIN:
        assert "CASCADE" not in re.sub(r"--[^\n]*", "", migration(n).read_text()), n


@pytest.mark.parametrize("n", [344, *CHAIN])
def test_nothing_is_left_to_fill_in(n):
    """Red until the copy has measured the seals and the archive of 346 is written."""
    source = migration(n).read_text()
    assert "PENDING" not in source
    for digest in registered(n).values():
        assert len(set(digest)) > 8, f"{n} still has a place holder for a seal"


@pytest.mark.parametrize("n", CHAIN)
def test_native_qualification_is_recorded(n):
    """Merge gate: the rolled-back qualification of the exact file on a disposable physical copy and its seals."""
    fixture = ROOT / "tests/fixtures" / f"{Path(name(n)).stem}-native-qualification.json"
    assert fixture.exists(), (
        f"{n} native qualification pending: run scripts/qualify-migration-successor.py {name(n)} --native-fixture "
        f"{native(n).relative_to(ROOT)} --fixture {fixture.relative_to(ROOT)}, with --apply-first for each "
        "predecessor that production has not applied, and commit the fixture it writes"
    )
    evidence = json.loads(fixture.read_text())
    assert evidence["final_migration_qualification_pending"] is False
    assert evidence["migration"] == name(n)
    assert evidence["exact_final_migration_sha256"] == getattr(c0, f"SUCCESSOR_{n}_SHA256")
    assert evidence["qualified_successor"] == registered(n)
    assert evidence["before"] == evidence["after_rollback"]
    assert evidence.get("applied_first_seals", evidence["before"]) == registered(n - 1)
    assert evidence["final_migration_rollback_verified"] is True
    assert evidence["inside_transaction_receipts_match"] is True
    assert evidence["native_fixture_sha256"] == hashlib.sha256(native(n).read_bytes()).hexdigest()
    assert evidence["native_fixture"]["all_passed"] is True
    assert evidence["compressed_readers"]["all_passed"] is True
    assert evidence["target"] == "copy"
    assert evidence["readback"]["ledger_and_digests_equal"] is True
