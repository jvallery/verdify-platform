"""scripts/qualify-migration-successor.py: --apply-first and --native-fixture (VD-39).

A successor whose merged predecessors are not applied in production yet is measured
with each predecessor applied and stamped first, as db/apply-migrations.sh would,
inside the same rolled-back sessions. These tests replay the psql sessions without
a database.
"""

import copy
import hashlib
import importlib.util
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RUNNER = (ROOT / "db/apply-migrations.sh").read_text()
SEALS = ("api", "ingestor", "mcp")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


qualifier = load("qualify_successor_options", "qualify-migration-successor.py")


@pytest.fixture(autouse=True)
def no_cluster(monkeypatch):
    """No test here may make a copy in a cluster: the copy refuses unless a test passes its own."""

    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the cluster")

    monkeypatch.setattr(qualifier, "DisposableCopy", refuse)


def seals(tag):
    return {seal: hashlib.sha256(f"{tag}:{seal}".encode()).hexdigest() for seal in SEALS}


def migration(n, successor):
    """A wrap-safe file in the 280 shape: predecessor block, one table, successor seals."""
    literals = "\n".join(
        f"    -- {seal}\n    IF {pattern} THEN NULL; END IF;"
        for seal, pattern in (
            (
                "api",
                f"encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '{successor['api']}'",
            ),
            (
                "ingestor",
                f"encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '{successor['ingestor']}'",
            ),
            ("mcp", f"encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '{successor['mcp']}'"),
        )
    )
    return (
        f"-- {n}: test stand-in.\nSET LOCAL search_path=pg_catalog,public,pg_temp;\n"
        f"DO $predecessor$\nBEGIN\n    NULL;\nEND $predecessor$;\n"
        f"CREATE TABLE public.t{n} (id int);\n"
        f"DO $successor$\nBEGIN\n{literals}\nEND $successor$;\n"
    )


@pytest.fixture
def migrations(tmp_path, monkeypatch):
    directory = tmp_path / "db" / "migrations"
    directory.mkdir(parents=True)
    monkeypatch.setattr(qualifier, "MIGRATIONS", directory)
    (directory / "500-first.sql").write_text(migration(500, seals("500")))
    (directory / "501-second.sql").write_text(migration(501, seals("501")))
    (directory / "502-target.sql").write_text(migration(502, seals("502")))
    return directory


def state(tag, receipts=None, max_seq=499):
    values = seals(tag)
    receipts = values if receipts is None else seals(receipts)
    return {**values, **{seal + "_receipt": receipts[seal] for seal in SEALS}, "max_seq": max_seq}


def replay(monkeypatch, *, applied=None, final_applied=None, native=None, after=None):
    """Replay probe, final and after for 502 with 500 and 501 applied first."""
    replies = {
        "probe": {
            "before": state("live"),
            "applied": applied or state("501", max_seq=501),
            "successor": state("502", "501", 501),
        },
        "final": {
            "applied": final_applied or applied or state("501", max_seq=501),
            "inside": state("502", max_seq=501),
            **({} if native is None else {"native_fixture": native}),
        },
        "after": {"after": after or state("live")},
    }
    sent = {}

    def run(psql, sql):
        name = "probe" if "QUALIFY successor" in sql else "final" if "QUALIFY inside" in sql else "after"
        sent[name] = sql
        return replies[name]

    monkeypatch.setattr(qualifier, "run", run)
    return sent


def test_without_options_the_sessions_apply_no_other_migration():
    sql = (ROOT / "db/migrations/280-desired-state-activity-log.sql").read_text()
    plan = qualifier.sessions(sql)
    assert plan == qualifier.sessions(sql, (), None)
    assert "QUALIFY applied" not in plan["probe"] + plan["final"]


def test_seq_and_lock_and_stamp_are_the_runners():
    assert re.search(r"sed -E 's/\^\(\[0-9\]\+\)\[a-zA-Z\]\?-\.\*/\\1/'", RUNNER)
    for name, seq in (("280-x.sql", 280), ("095a-x.sql", 95), ("008-x.sql", 8), ("000-x.sql", 0), ("abc.sql", None)):
        assert qualifier.seq_of(name) == seq, name
    assert "pg_advisory_xact_lock(hashtext('verdify-schema-migrations'))" in RUNNER
    assert "pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('verdify-schema-migrations'))" in qualifier.RUNNER_LOCK
    runner_stamp = re.search(
        r"SELECT stamp_migration\(\n    '\$\{rel\}', 'db/migrations', \$\{seq\}, '\$\{sha\}', 'runner',", RUNNER
    )
    assert runner_stamp, "db/apply-migrations.sh changed how it stamps the ledger"
    assert "current_user);" in RUNNER.split("SELECT stamp_migration(", 1)[1].split("EOF", 1)[0]
    # The runner's per-file order, which applied_first() follows: lock, timer, guard, file, stamp.
    wrapper = RUNNER.split('cat > "$script" <<EOF', 1)[1].split("\nEOF\n", 1)[0]
    steps = [
        "${LOCK_SQL}",
        "SELECT clock_timestamp() AS verdify_t0",
        "DO \\$guard\\$",
        "\\\\i ${file}",
        "stamp_migration(",
    ]
    positions = [wrapper.index(step) for step in steps]
    assert positions == sorted(positions), "db/apply-migrations.sh changed its per-file order"


def test_apply_first_wraps_each_predecessor_as_the_runner_does(migrations):
    path = migrations / "500-first.sql"
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    record, block = qualifier.applied_first(path)
    assert record == {"migration": "500-first.sql", "seq": 500, "sha256": sha}
    rel = "db/migrations/500-first.sql"
    parts = [
        qualifier.RUNNER_LOCK,
        "SELECT pg_catalog.set_config('verdify_qualify.t0', pg_catalog.clock_timestamp()::text, true);",
        f"WHERE source = 'db/migrations' AND filename = '{rel}') THEN",
        raw.decode(),
        f"SELECT public.stamp_migration(\n    '{rel}', 'db/migrations', 500, '{sha}', 'runner',",
        "current_user);",
        qualifier.BOUNDS,
    ]
    positions = [block.index(part) for part in parts]
    assert positions == sorted(positions) and positions[0] == 0 and block.endswith(qualifier.BOUNDS)
    assert "COMMIT" not in block and "ROLLBACK" not in block


def test_both_sessions_apply_the_predecessors_in_order_and_set_the_bounds_after_each(migrations):
    first = [qualifier.applied_first(migrations / name)[1] for name in ("500-first.sql", "501-second.sql")]
    sql = (migrations / "502-target.sql").read_text()
    head, _ = qualifier.split_successor(sql)
    plan = qualifier.sessions(sql, first, "SELECT 'QUALIFY native_fixture ' || '{}';\n")
    for name in ("probe", "final"):
        session = plan[name]
        assert session.count("ROLLBACK;") == 1 and session.endswith("ROLLBACK;\n") and "COMMIT" not in session
        assert session.count(qualifier.BOUNDS) == 3  # the session start, then after 500 and after 501
        order = [
            session.index(first[0]),
            session.index(first[1]),
            session.index("QUALIFY applied"),
            session.index(head),
        ]
        assert order == sorted(order), name
    assert plan["probe"].index("QUALIFY before") < plan["probe"].index(first[0])
    assert "QUALIFY native_fixture" not in plan["probe"]
    assert plan["final"].index("QUALIFY inside") < plan["final"].index("QUALIFY native_fixture")
    assert plan["after"].startswith("BEGIN READ ONLY;") and "public.t500" not in plan["after"]


@pytest.mark.parametrize(
    "body, match",
    [
        ("CREATE TABLE public.x (id int);\nCOMMIT;\n", "commits on its own"),
        ("VACUUM public.x;\n", "commits on its own"),
        ("BEGIN;\nCREATE TABLE public.x (id int);\n", "top-level BEGIN"),
        ("CREATE TABLE public.x (id int);\nROLLBACK;\n", "top-level ROLLBACK"),
        ("SAVEPOINT s;\n", "top-level SAVEPOINT"),
        ("\\i other.sql\n", "psql meta-command"),
    ],
)
def test_apply_first_refuses_what_the_rolled_back_session_cannot_hold(migrations, body, match):
    path = migrations / "499-bad.sql"
    path.write_text(body)
    with pytest.raises(qualifier.QualificationError, match=match):
        qualifier.applied_first(path)


def test_apply_first_takes_only_regular_migration_files(migrations, tmp_path):
    outside = tmp_path / "500-first.sql"
    outside.write_text((migrations / "500-first.sql").read_text())
    link = migrations / "499-link.sql"
    link.symlink_to(migrations / "500-first.sql")
    odd = migrations / "first'; DROP.sql"
    odd.write_text("SELECT 1;\n")
    for path in (outside, link, odd, migrations / "498-missing.sql"):
        with pytest.raises(qualifier.QualificationError, match="takes a migration file in db/migrations"):
            qualifier.applied_first(path)


def test_predecessors_are_named_once_in_filename_order_before_the_successor(migrations, monkeypatch):
    monkeypatch.setattr(qualifier, "run", lambda psql, sql: pytest.fail("no session may start"))
    target = migrations / "502-target.sql"
    first, second = migrations / "500-first.sql", migrations / "501-second.sql"
    for apply_first in ([second, first], [first, first], [first, target], [migrations / "503-late.sql"]):
        with pytest.raises(qualifier.QualificationError, match="once, in filename order"):
            qualifier.qualify(target, None, ["psql"], apply_first=apply_first)


def test_qualify_records_the_predecessors_and_the_state_they_leave(migrations, monkeypatch, tmp_path):
    fixture = tmp_path / "fixture.json"
    checks = tmp_path / "checks.sql"
    checks.write_text("SELECT 'QUALIFY native_fixture ' || json_build_object('all_passed', true)::text;\n")
    sent = replay(monkeypatch, native={"all_passed": True})
    target = migrations / "502-target.sql"
    first, second = migrations / "500-first.sql", migrations / "501-second.sql"
    report = qualifier.qualify(target, fixture, ["psql"], apply_first=[first, second], native_fixture=checks)
    assert set(sent) == {"probe", "final", "after"}
    assert report["applied_first"] == [
        {"migration": path.name, "seq": int(path.name[:3]), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        for path in (first, second)
    ]
    assert report["applied_first_seals"] == seals("501")
    assert report["before"] == report["after_rollback"] == seals("live")
    assert report["qualified_successor"] == seals("502")
    assert report["native_fixture"] == {"all_passed": True}
    assert report["native_fixture_sha256"] == hashlib.sha256(checks.read_bytes()).hexdigest()
    assert report["native_probe_source_sha256"] == hashlib.sha256(sent["probe"].encode()).hexdigest()
    assert json.loads(fixture.read_text()) == report
    probe = qualifier.qualify(target, None, ["psql"], probe_only=True, apply_first=[first, second])
    assert probe["applied_first_seals"] == seals("501") and probe["qualified_successor"] == seals("502")


def test_a_later_run_without_the_options_drops_their_earlier_evidence(migrations, monkeypatch, tmp_path):
    """A rewritten fixture keeps its projection, never evidence this run did not produce."""
    fixture = tmp_path / "fixture.json"
    pending = {"projected_successor": seals("502"), "projection": "read only", "native_fixture_sha256": "0" * 64}
    pending.update(target="copy", copy_image="stale", readback={"stale": True})  # what a run on the copy recorded
    fixture.write_text(json.dumps(pending))
    checks = tmp_path / "checks.sql"
    checks.write_text("SELECT 'QUALIFY native_fixture ' || json_build_object('all_passed', true)::text;\n")
    target = migrations / "502-target.sql"
    first = [migrations / "500-first.sql", migrations / "501-second.sql"]
    replay(monkeypatch, native={"all_passed": True})
    qualifier.qualify(target, fixture, ["psql"], apply_first=first, native_fixture=checks)
    assert set(qualifier.OPTION_EVIDENCE) <= set(json.loads(fixture.read_text()))
    replay(monkeypatch)
    report = qualifier.qualify(target, fixture, ["psql"])
    rewritten = json.loads(fixture.read_text())
    assert rewritten == {"projected_successor": seals("502"), "projection": "read only", **report}
    assert not set(qualifier.OPTION_EVIDENCE) & set(rewritten)


@pytest.mark.parametrize(
    "replies, match",
    [
        ({"applied": state("501", "500", 501)}, "did not leave matching receipts"),
        ({"applied": state("501", max_seq=500)}, "did not leave matching receipts"),
        ({"final_applied": state("501x", max_seq=501)}, "different state after the predecessors"),
        ({"native": {"all_passed": False}}, "native qualification failed"),
        ({"native": None}, "native qualification failed"),
        ({"after": state("live", max_seq=501)}, "native qualification failed"),
    ],
)
def test_qualify_refuses_an_unclean_apply_first_run(migrations, monkeypatch, tmp_path, replies, match):
    fixture = tmp_path / "fixture.json"
    checks = tmp_path / "checks.sql"
    checks.write_text("SELECT 'QUALIFY native_fixture ' || json_build_object('all_passed', true)::text;\n")
    replies = dict(replies)
    native = replies.pop("native", {"all_passed": True})
    replay(monkeypatch, native=native, **replies)
    target = migrations / "502-target.sql"
    with pytest.raises(qualifier.QualificationError, match=match):
        qualifier.qualify(
            target,
            fixture,
            ["psql"],
            apply_first=[migrations / "500-first.sql", migrations / "501-second.sql"],
            native_fixture=checks,
        )
    assert not fixture.exists()


@pytest.mark.parametrize(
    "text, match",
    [
        ("SELECT 1;\n", "exactly one 'QUALIFY native_fixture"),
        ("SELECT 'QUALIFY native_fixture ' || '{}';\nSELECT 'QUALIFY native_fixture ' || '{}';\n", "exactly one"),
        ("SELECT 'QUALIFY native_fixture ' || '{}';\nCOMMIT;\n", "commits on its own"),
        ("ROLLBACK;\nSELECT 'QUALIFY native_fixture ' || '{}';\n", "top-level ROLLBACK"),
        ("\\set x 1\nSELECT 'QUALIFY native_fixture ' || '{}';\n", "psql meta-command"),
    ],
)
def test_native_fixture_obeys_the_session_guards(tmp_path, text, match):
    path = tmp_path / "checks.sql"
    path.write_text(text)
    with pytest.raises(qualifier.QualificationError, match=match):
        qualifier.native_checks(path)


def test_run_refuses_a_label_reported_twice(monkeypatch):
    line = 'QUALIFY before {"api": "a"}'
    result = subprocess.CompletedProcess([], 0, stdout=f"{line}\n{line}\n", stderr="")
    monkeypatch.setattr(qualifier, "_session", lambda *args, **kwargs: result)
    with pytest.raises(qualifier.QualificationError, match="reported before twice"):
        qualifier.run(["psql"], "SELECT 1;")


def test_main_passes_repeated_apply_first_in_the_order_given(monkeypatch, capsys):
    seen = {}

    def fake(migration, fixture, psql, **options):
        seen.update(options, migration=migration, psql=psql)
        return {"ok": True}

    monkeypatch.setattr(qualifier, "qualify_on_copy", fake)
    argv = [
        "db/migrations/281-x.sql",
        "--apply-first",
        "db/migrations/279-a.sql",
        "--apply-first",
        "db/migrations/280-b.sql",
        "--native-fixture",
        "db/qualification/281-x.sql",
        "--psql",
        "psql -X",
    ]
    assert qualifier.main(argv) == 0
    assert seen["apply_first"] == [Path("db/migrations/279-a.sql"), Path("db/migrations/280-b.sql")]
    assert seen["native_fixture"] == Path("db/qualification/281-x.sql") and seen["psql"] == ["psql", "-X"]
    assert qualifier.main(["db/migrations/281-x.sql"]) == 0
    assert seen["apply_first"] == [] and seen["native_fixture"] is None
    capsys.readouterr()


# --- first-command files (#1830): armed only, guarded before any write, checked after every rollback ---

UPDATE = "ALTER EXTENSION timescaledb UPDATE TO '2.29.2'"
BACKUP = "verdify-20261130T091711Z"
BACKUP_SHA = "b" * 64
GOOD = {
    "first_command_preconditions": True,
    "extversion": "2.25.2",
    "lock_timeout": "8s",
    "statement_timeout": "2min",
    "replicas": 0,
    "replicas_not_streaming": 0,
    "max_replica_lag_seconds": 0,
    "longest_other_transaction_seconds": 0.4,
    "lock_waits": 0,
    "other_client_sessions": 9,
}
ARMED = {
    "arm_extension_update": "2.29.2",
    "expect_extension_version": "2.25.2",
    "verified_backup": BACKUP,
    "verified_backup_sha256": BACKUP_SHA,
}


def first_command_migration(n, successor):
    return f"-- verdify-migrate: first-command {UPDATE};\n" + migration(n, successor)


@pytest.fixture
def target(migrations):
    path = migrations / "502-target.sql"
    path.write_text(first_command_migration(502, seals("502")))
    return path


def database(monkeypatch, *, preconditions=None, versions=("2.25.2", "2.25.2", "2.25.2"), later=()):
    """Replay every session; record what reaches the database."""
    sent, reads = [], []
    replies = {
        "before": {"before": state("live")},
        "probe": {"successor": state("502", "live")},
        "final": {"inside": state("502")},
        "after": {"after": state("live")},
    }
    remaining = list(versions)
    rereads = list(later)

    def run(psql, sql):
        label = next(label for label in ("before", "successor", "inside", "after") if f"QUALIFY {label}" in sql)
        name = {"successor": "probe", "inside": "final"}.get(label, label)
        sent.append((name, sql))
        return replies[name]

    def read_json(psql, sql):
        if "first_command_preconditions" in sql:
            reads.append("preconditions")
            if reads.count("preconditions") > 1 and rereads:
                return dict(rereads.pop(0))
            return dict(GOOD if preconditions is None else preconditions)
        reads.append("version")
        return {"extversion": remaining.pop(0)}

    backups = []
    monkeypatch.setattr(qualifier, "run", run)
    monkeypatch.setattr(qualifier, "read_json", read_json)
    monkeypatch.setattr(
        qualifier,
        "verify_backup_in_cluster",
        lambda kubectl, namespace, stem, sha, age: backups.append(stem) or {"stem": stem, "dump_sha256": sha},
    )
    return sent, reads, backups


def statements(sent):
    return [name for name, sql in sent if "ALTER EXTENSION" in sql]


def test_a_first_command_file_opens_its_rolled_back_sessions_with_the_statement_and_its_bounds():
    sql = first_command_migration(502, seals("502"))
    plan = qualifier.sessions(sql)
    assert set(plan) == {"before", "probe", "final", "after"}
    for name in ("probe", "final"):
        text = plan[name]
        lines = text.splitlines()
        # The statement and BEGIN are one request, before any other statement; the session still rolls back.
        assert lines[0] == f"{UPDATE} \\; BEGIN;"
        # Right after it, before the session's own bounds or the file: the version and both timeouts.
        assert lines[1] == "DO $first_command_bounds$"
        assert text.index("current_setting('lock_timeout')::interval IS DISTINCT FROM '8s'::interval") < text.index(
            "SET LOCAL statement_timeout"
        )
        assert "current_setting('statement_timeout')::interval IS DISTINCT FROM '120s'::interval" in text
        assert "IS DISTINCT FROM '2.29.2'" in text
        assert sum(line.endswith("BEGIN;") or line.startswith("BEGIN READ") for line in lines) == 1
        assert lines[-1] == "ROLLBACK;"
    assert "QUALIFY before" not in plan["probe"]
    assert plan["before"].startswith("BEGIN READ ONLY;\n") and "QUALIFY before" in plan["before"]
    assert "ALTER EXTENSION" not in plan["before"] + plan["after"]
    custom = qualifier.sessions(sql, bounds=("5s", "90s"))["probe"]
    assert "'5s'::interval" in custom and "'90s'::interval" in custom
    # The runner sends the same request for the same declaration.
    assert 'OPEN_SQL="${first} \\\\; BEGIN;"' in RUNNER
    assert "verdify-migrate: first-command \\(ALTER EXTENSION timescaledb UPDATE TO" in RUNNER


@pytest.mark.parametrize(
    "header",
    [
        "-- verdify-migrate: first-command DROP EXTENSION timescaledb;\n",
        f"-- verdify-migrate: first-command {UPDATE}; SELECT 1;\n",
        f"-- note\n-- verdify-migrate: first-command {UPDATE};\n",
        f"-- verdify-migrate: first-command {UPDATE};\n-- verdify-migrate: first-command {UPDATE};\n",
    ],
)
def test_a_malformed_first_command_declaration_is_refused(header):
    with pytest.raises(qualifier.QualificationError, match="malformed first-command"):
        qualifier.sessions(header + migration(502, seals("502")))


def test_a_first_command_file_takes_no_apply_first(target, migrations):
    with pytest.raises(qualifier.QualificationError, match="no --apply-first"):
        qualifier.qualify(target, None, ["psql"], apply_first=[migrations / "500-first.sql"], **ARMED)


@pytest.mark.parametrize("probe_only", [False, True])
def test_unarmed_is_a_read_only_dry_run_that_sends_no_statement(target, monkeypatch, tmp_path, probe_only):
    sent, reads, backups = database(monkeypatch)
    fixture = tmp_path / "fixture.json"
    report = qualifier.qualify(target, fixture, ["psql"], probe_only=probe_only)
    assert report["dry_run"] is True and report["statement_sent"] is False
    assert report["first_command"] == UPDATE and report["would_refuse"] is not None  # no expected version named
    assert sent == [] and reads == ["preconditions"] and backups == []
    assert not fixture.exists()
    report = qualifier.qualify(target, None, ["psql"], expect_extension_version="2.25.2")
    assert report["would_refuse"] is None and set(report["sessions_sha256"]) == {"before", "probe", "final", "after"}


def test_main_without_arming_never_reaches_the_database_with_the_statement(target, monkeypatch, capsys):
    sent, _, _ = database(monkeypatch)
    assert qualifier.main([str(target), "--target", "production"]) == 0
    assert sent == [] and '"dry_run": true' in capsys.readouterr().out


@pytest.mark.parametrize(
    "arming,match",
    [
        ({"arm_extension_update": "2.28.0"}, "armed for 2.28.0"),
        ({"expect_extension_version": None}, "expected before the update must be named"),
        ({"verified_backup": None}, "names a fresh verified backup pair"),
    ],
)
def test_arming_must_name_the_target_the_current_version_and_a_backup(target, monkeypatch, arming, match):
    sent, _, backups = database(monkeypatch)
    with pytest.raises(qualifier.QualificationError, match=match):
        qualifier.qualify(target, None, ["psql"], **{**ARMED, **arming})
    assert sent == [] and backups == []


@pytest.mark.parametrize(
    "field,value,match",
    [
        ("extversion", "2.29.2", "timescaledb is 2.29.2, expected exactly 2.25.2"),
        ("lock_timeout", "0", "lock_timeout is '0'"),
        ("statement_timeout", "0", "statement_timeout is '0'"),
        ("replicas", 1, "1 streaming replicas, expected 0"),
        ("replicas_not_streaming", 1, "1 replicas are not streaming"),
        ("max_replica_lag_seconds", 31, "replica lag 31s exceeds 30"),
        ("longest_other_transaction_seconds", 21, "another transaction is 21s old"),
        ("lock_waits", 1, "1 lock waits"),
        ("other_client_sessions", 41, "41 other client sessions (limit 40)"),
    ],
)
def test_each_precondition_refuses_before_any_session_writes(target, monkeypatch, field, value, match):
    sent, _, backups = database(monkeypatch, preconditions={**GOOD, field: value})
    with pytest.raises(qualifier.QualificationError, match=re.escape(match)):
        qualifier.qualify(target, None, ["psql"], **ARMED)
    assert sent == [] and backups == []


def test_replicas_are_counted_against_the_number_expected(target, monkeypatch):
    sent, _, _ = database(monkeypatch, preconditions={**GOOD, "replicas": 2})
    report = qualifier.qualify(target, None, ["psql"], probe_only=True, limits={"replicas": 2}, **ARMED)
    assert statements(sent) == ["probe"] and report["qualified_successor"] == seals("502")


def test_an_armed_run_verifies_the_backup_then_checks_the_version_after_each_rollback(target, monkeypatch, tmp_path):
    sent, reads, backups = database(monkeypatch)
    fixture = tmp_path / "fixture.json"
    report = qualifier.qualify(target, fixture, ["psql"], **ARMED)
    assert backups == [BACKUP]
    assert [name for name, _ in sent] == ["before", "probe", "final", "after"]
    assert statements(sent) == ["probe", "final"]
    # Read again right before each armed session, after the backup check.
    assert reads == ["preconditions", "preconditions", "version", "preconditions", "version"]
    assert report["preconditions_rechecked_before"] == ["probe", "final"]
    assert report["first_command"] == UPDATE
    assert report["first_command_preconditions"] == GOOD
    assert report["verified_backup"] == {"stem": BACKUP, "dump_sha256": BACKUP_SHA}
    assert report["extension_after_rollback"] == "2.25.2"
    assert report["before"] == report["after_rollback"] == seals("live")
    assert report["qualified_successor"] == seals("502")
    plan = qualifier.sessions(target.read_text())
    assert report["native_probe_source_sha256"] == hashlib.sha256(plan["probe"].encode()).hexdigest()
    assert report["native_before_source_sha256"] == hashlib.sha256(plan["before"].encode()).hexdigest()
    assert json.loads(fixture.read_text()) == report


@pytest.mark.parametrize("versions,stage", [(("2.29.2",), "probe"), (("2.25.2", "2.29.2"), "final")])
def test_a_session_that_left_the_extension_updated_stops_the_run(target, monkeypatch, versions, stage):
    sent, _, _ = database(monkeypatch, versions=versions)
    with pytest.raises(qualifier.QualificationError, match=f"after the {stage} session timescaledb is 2.29.2"):
        qualifier.qualify(target, None, ["psql"], **ARMED)
    assert sent[-1][0] == stage


def test_the_version_is_checked_even_when_the_armed_session_fails(target, monkeypatch):
    database(monkeypatch, versions=("2.25.2",))
    checked = []
    monkeypatch.setattr(
        qualifier, "run", lambda psql, sql: (_ for _ in ()).throw(qualifier.QualificationError("psql failed"))
    )
    monkeypatch.setattr(qualifier, "require_rolled_back", lambda psql, expected, label: checked.append(label))
    with pytest.raises(qualifier.QualificationError, match="psql failed"):
        qualifier.qualify(target, None, ["psql"], **ARMED)
    assert checked == []  # the before session failed first; nothing armed ran
    calls = []

    def run(psql, sql):
        calls.append(sql)
        if "ALTER EXTENSION" in sql:
            raise qualifier.QualificationError("psql failed")
        return {"before": state("live")}

    monkeypatch.setattr(qualifier, "run", run)
    with pytest.raises(qualifier.QualificationError, match="psql failed"):
        qualifier.qualify(target, None, ["psql"], **ARMED)
    assert checked == ["probe"]


def test_the_backup_check_job_reads_the_pair_read_only_and_must_match(monkeypatch):
    commands = []
    manifest = (
        "# verdify-backup-pair-v1 database=verdify owner=verdify\n"
        f"{BACKUP_SHA}  {BACKUP}.dump\n{'c' * 64}  {BACKUP}.roles.sql\n"
    )
    logs = f"{BACKUP_SHA}  {BACKUP}.dump\n{'c' * 64}  {BACKUP}.roles.sql\nMANIFEST\n{manifest}"

    def fake(args, input=None, text=True, capture_output=True, timeout=None, check=False):
        commands.append((args, input))
        verb = args[3]
        out = {
            "get": "registry.example/verdify-timescaledb@sha256:" + "d" * 64
            if "cronjob" in args
            else json.dumps({"status": {"succeeded": 1}}),
            "create": "",
            "logs": logs,
            "delete": "",
        }[verb]
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(qualifier.subprocess, "run", fake)
    monkeypatch.setattr(qualifier._guard(), "check_backup_age", lambda stem, age: 3600.0)
    result = qualifier.verify_backup_in_cluster(["kubectl"], "verdify-prod", BACKUP, BACKUP_SHA, 93600)
    assert result["verified_on_backup_volume"] is True
    job = json.loads(next(stdin for args, stdin in commands if args[3] == "create"))
    pod = job["spec"]["template"]["spec"]
    assert job["spec"]["ttlSecondsAfterFinished"] and job["spec"]["backoffLimit"] == 0
    assert pod["volumes"][0]["persistentVolumeClaim"] == {"claimName": "verdify-db-dumps", "readOnly": True}
    assert all(mount["readOnly"] for mount in pod["containers"][0]["volumeMounts"])
    assert any(args[3] == "delete" for args, _ in commands)
    with pytest.raises(qualifier.QualificationError, match="is not the dump that was named"):
        qualifier.verify_backup_in_cluster(["kubectl"], "verdify-prod", BACKUP, "e" * 64, 93600)


@pytest.mark.parametrize(
    "stage,later", [("probe", [{**GOOD, "lock_waits": 3}]), ("final", [GOOD, {**GOOD, "lock_waits": 3}])]
)
def test_preconditions_that_go_bad_after_the_first_read_stop_the_next_armed_session(target, monkeypatch, stage, later):
    sent, _, backups = database(monkeypatch, later=later)
    with pytest.raises(
        qualifier.QualificationError, match=f"before the {stage} session: preconditions refused: 3 lock waits"
    ):
        qualifier.qualify(target, None, ["psql"], **ARMED)
    assert backups == [BACKUP]
    assert statements(sent) == ([] if stage == "probe" else ["probe"])


def test_only_the_sessions_of_a_run_on_production_may_write(monkeypatch, capsys):
    seen = []
    for name in ("qualify", "qualify_on_copy"):
        monkeypatch.setattr(qualifier, name, lambda migration, fixture, psql, **options: seen.append(psql) or {})
    read_only = ["bash", "scripts/verdify-db.sh", "prod"]
    for arguments in ([], ["--target", "production"], ["--target", "production", "--psql", "psql -X"]):
        assert qualifier.main(["db/migrations/281-x.sql", *arguments]) == 0
    assert seen == [read_only, [*read_only, "--write"], ["psql", "-X"]]
    capsys.readouterr()


def test_the_documented_armed_transport_carries_the_bounds_as_startup_options():
    line = next(line for line in qualifier.__doc__.splitlines() if "--psql" in line and "verdify-db.sh" in line)
    psql = shlex.split(shlex.split(line.strip().removesuffix("\\"))[1])
    assert psql[:5] == ["bash", "scripts/verdify-db.sh", "prod", "--write", "-d"]
    assert psql[5] == (
        "dbname=verdify options='-c lock_timeout="
        + qualifier.FIRST_COMMAND_LOCK_TIMEOUT
        + " -c statement_timeout="
        + qualifier.FIRST_COMMAND_STATEMENT_TIMEOUT
        + "'"
    )


# --- #1739: the disposable physical copy, its readback and the watchdog; #1994: the reader check -------------------

REAL_COPY = qualifier.DisposableCopy  # the class itself; the autouse guard replaces the module's name in each test

OUTER = """
import subprocess, sys, time
pidfile = sys.argv[1]
inner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
open(pidfile, "w").write(str(inner.pid))
code = inner.wait()
sys.stderr.write(f"verdify-qualify-inner-exit {code}\\n")
sys.stderr.flush()
time.sleep(600)  # the exec stream that does not end with its inner psql
"""


def test_a_killed_inner_psql_makes_the_tool_refuse_within_ten_seconds(tmp_path, own_time):
    import os
    import signal
    import threading
    import time

    outer, pidfile = tmp_path / "outer.py", tmp_path / "inner.pid"
    outer.write_text(OUTER)
    killed = {}

    def kill_inner():
        deadline = time.monotonic() + 60
        while not pidfile.exists() or not pidfile.read_text():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        os.kill(int(pidfile.read_text()), signal.SIGKILL)
        killed["at"] = own_time()

    threading.Thread(target=kill_inner, daemon=True).start()
    with pytest.raises(qualifier.QualificationError, match="inner psql exited .* did not end"):
        qualifier.run([sys.executable, str(outer), str(pidfile)], "SELECT 1;\n")
    assert own_time() - killed["at"] < 10


def test_a_session_whose_inner_psql_exits_cleanly_reads_as_before(tmp_path):
    script = tmp_path / "psql.py"
    script.write_text(
        "import sys\nsys.stdin.read()\nprint('QUALIFY after {\"a\": 1}')\n"
        "sys.stderr.write('verdify-qualify-inner-exit 0\\n')\n"
    )
    assert qualifier.run([sys.executable, str(script)], "SELECT 1;\n") == {"after": {"a": 1}}
    result = qualifier._session([sys.executable, str(script)], "SELECT 1;\n")
    assert result.returncode == 0 and "verdify-qualify-inner-exit" not in result.stderr


def test_a_failed_inner_psql_is_never_read_as_a_clean_session(tmp_path):
    script = tmp_path / "psql.py"
    script.write_text("import sys\nsys.stdin.read()\nsys.stderr.write('verdify-qualify-inner-exit 3\\n')\n")
    assert qualifier._session([sys.executable, str(script)], "SELECT 1;\n").returncode != 0


DRILL = ROOT / "deploy/k8s/components/db-pitr-drill"
SOURCE = {
    "image": "registry.example/verdify-timescaledb@sha256:" + "a" * 64,
    "job": yaml.safe_load((DRILL / "pitr-drill-cronjob.yaml").read_text())["spec"]["jobTemplate"]["spec"],
    "machine": "m1",
}


def test_the_copy_is_the_archive_drill_which_then_serves_on_a_socket():
    job = qualifier.copy_job("r1", SOURCE)
    assert job["metadata"] == {"name": "verdify-qualify-copy-r1", "labels": qualifier.COPY_LABELS}
    spec = job["spec"]
    pod = spec["template"]["spec"]
    assert spec["backoffLimit"] == 0 and spec["ttlSecondsAfterFinished"] and spec["activeDeadlineSeconds"]
    assert pod["automountServiceAccountToken"] is False and pod["enableServiceLinks"] is False
    assert "serviceAccountName" not in pod and pod["restartPolicy"] == "Never"
    labels = spec["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/component"] == "db-pitr-drill"  # never "db": no Service and no production policy
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "m1"} and "affinity" not in pod
    (container,) = pod["containers"]
    assert container["image"] == SOURCE["image"]
    # The sessions go into the container that the Job really has, whatever the drill calls its own.
    session = qualifier.copy_psql(["kubectl"], "ns", "pod", ("1s", "1s"))
    assert session[session.index("-c") + 1] == container["name"]
    # The space is the pod's own, and asked for: nothing of the copy outlives the Job.
    assert not [v for v in pod["volumes"] if not {"emptyDir", "configMap"} & set(v)]
    assert container["resources"]["requests"]["ephemeral-storage"] == "40Gi"
    shell, _, script = container["command"]
    drill, ready, server = script.split(" && ")
    assert (shell, drill) == ("/bin/bash", "/bin/bash /scripts/run-pitr-drill.sh")
    assert ready.startswith("touch ") and ready.split()[1] in container["readinessProbe"]["exec"]["command"][2]
    assert server.startswith('exec postgres -D "$PGDATA"')
    for setting in ("listen_addresses= ", "archive_mode=off", "archive_command=/bin/false", "max_background_workers=0"):
        assert setting in server
    assert "barman-cloud-wal-archive" not in server
    assert SOURCE["job"]["template"]["spec"]["containers"][0]["command"][-1] == "/scripts/run-pitr-drill.sh"


@pytest.mark.parametrize("change", ["claim", "secret", "token"])
def test_a_drill_that_could_leave_or_write_something_is_refused(change):
    source = copy.deepcopy(SOURCE)
    pod = source["job"]["template"]["spec"]
    if change == "claim":
        pod["volumes"][0] = {"name": "restore-data", "persistentVolumeClaim": {"claimName": "x"}}
    elif change == "secret":
        ref = {"secretKeyRef": {"name": "verdify-db-archive-s3-writer", "key": "k"}}
        pod["containers"][0]["env"].append({"name": "K", "valueFrom": ref})
    else:
        pod["automountServiceAccountToken"] = True
    with pytest.raises(qualifier.QualificationError, match="verdify-db-pitr-drill"):
        qualifier.copy_job("r1", source)


def machine(name, ready="True", **spec):
    labels = {"kubernetes.io/hostname": name}
    status = {"conditions": [{"type": "Ready", "status": ready}]}
    return {"metadata": {"name": name, "labels": labels}, "spec": spec, "status": status}


# What the tool reads of production for SOURCE.
PRODUCTION = {
    "statefulset": {
        "spec": {"template": {"spec": {"containers": [{"name": "postgres", "image": SOURCE["image"]}]}}},
    },
    "cronjob": {"spec": {"jobTemplate": {"spec": SOURCE["job"]}}},
    "nodes": {"items": [machine("m1")]},
    "--raw": {"node": {"fs": {"capacityBytes": 100 << 30, "availableBytes": 90 << 30}}},
}


def test_the_copy_goes_where_the_most_disk_is_really_free():
    gib = 1 << 30
    free = {"a": 80, "b": 100, "full": 65, "closed": 130, "tainted": 130, "down": 130}

    def disk(name):
        return {"capacityBytes": 140 * gib, "availableBytes": free[name] * gib}

    taint = {"key": "k", "effect": "NoSchedule"}
    shut = [machine("closed", unschedulable=True), machine("tainted", taints=[taint]), machine("down", ready="Unknown")]
    assert qualifier.roomy_machine([machine("a"), machine("b"), *shut], disk) == "b"
    with pytest.raises(qualifier.QualificationError, match="no machine has 40Gi"):
        qualifier.roomy_machine([machine("full"), *shut], disk)  # 25 GiB of 140 would be left
    assert qualifier.roomy_machine([machine("a"), machine("b"), *shut], disk, ["b"]) == "a"
    with pytest.raises(qualifier.QualificationError, match="names no machine of the cluster: bb"):
        qualifier.roomy_machine([machine("a"), machine("b")], disk, ["bb"])


def test_no_claim_volume_or_snapshot_is_named_in_what_the_tool_sends():
    text = (ROOT / "scripts/qualify-migration-successor.py").read_text()
    sent = re.findall(r'"(delete|create|patch|replace|apply)", "?([a-z.-]+)', text)
    assert sorted(sent) == [("create", "-f"), ("create", "-f"), ("delete", "job"), ("delete", "job")]
    assert not re.search(r'"(VolumeSnapshot|PersistentVolumeClaim|pvc|pv|volumesnapshot)"', text)


def policy(name, selector, types, **rules):
    return {"metadata": {"name": name}, "spec": {"podSelector": selector, "policyTypes": types, **rules}}


DRILL_ONLY = yaml.safe_load((DRILL / "pitr-drill-networkpolicy.yaml").read_text())
ARCHIVE = policy(
    "verdify-db-archive-egress",
    {"matchExpressions": [{"key": "app.kubernetes.io/component", "operator": "In", "values": ["db", "db-pitr-drill"]}]},
    ["Egress"],
    egress=[{"ports": [{"port": 3900}], "to": [{"podSelector": {}}]}],
)
LOCAL_ONLY = policy(
    "egress-local-only",
    {"matchExpressions": [{"key": "app.kubernetes.io/component", "operator": "NotIn", "values": ["db-pitr-drill"]}]},
    ["Egress"],
    egress=[{"to": [{"ipBlock": {"cidr": "10.0.0.0/8"}}]}],
)
DEFAULT_DENY = policy("default-deny-ingress", {}, ["Ingress"])
DB_INGRESS = policy(
    "allow-db-from-app", {"matchLabels": {"app.kubernetes.io/component": "db"}}, ["Ingress"], ingress=[{"from": []}]
)


def test_the_copy_starts_only_where_it_reaches_dns_and_the_archive_and_nothing_reaches_it():
    labels = qualifier.COPY_LABELS
    assert qualifier.require_isolated([DRILL_ONLY, ARCHIVE, LOCAL_ONLY, DEFAULT_DENY, DB_INGRESS], labels) == [
        "default-deny-ingress",
        "verdify-db-archive-egress",
        "verdify-db-pitr-drill",
    ]
    for more in ({"egress": [{"to": []}]}, {"egress": [{"ports": [{"port": 5432}]}]}, {"ingress": [{"from": []}]}):
        with pytest.raises(qualifier.QualificationError, match="allows other traffic: wider"):
            qualifier.require_isolated([DRILL_ONLY, policy("wider", {}, ["Egress"], **more)], labels)
    with pytest.raises(qualifier.QualificationError, match="no NetworkPolicy covering"):
        qualifier.require_isolated([DEFAULT_DENY, LOCAL_ONLY], labels)


@pytest.mark.parametrize(
    "selector,selected",
    [
        ({}, True),
        ({"matchLabels": {"app.kubernetes.io/name": "verdify-qualify-copy"}}, True),
        ({"matchLabels": {"app.kubernetes.io/name": "other"}}, False),
        ({"matchExpressions": [{"key": "app.kubernetes.io/component", "operator": "In", "values": ["db"]}]}, False),
        ({"matchExpressions": [{"key": "tier", "operator": "DoesNotExist"}]}, True),
        ({"matchExpressions": [{"key": "tier", "operator": "Exists"}]}, False),
    ],
)
def test_label_selectors_are_read_as_kubernetes_reads_them(selector, selected):
    assert qualifier.selects(selector, qualifier.COPY_LABELS) is selected


def copy_state(**changes):
    state = {
        "ledger_rows": 400,
        "ledger_max_seq": 326,
        "ledger_sha256": "l" * 64,
        **seals("live"),
        **{seal + "_receipt": seals("live")[seal] for seal in SEALS},
        "application_name": "psql",
        "server_version": "16.15",
        "relation_locks": ["AccessShareLock"],
    }
    return {**state, **changes}


def test_the_readback_must_find_production_equal_to_the_copy_under_shared_locks_only():
    production = copy_state(application_name="verdify-qualify-readback")
    result = qualifier.compare_readback(production, copy_state())
    assert result["ledger_and_digests_equal"] is True and result["relation_locks"] == ["AccessShareLock"]
    # A copy on the next image answers another version. That is recorded and is no difference; a seal it moves is one.
    newer = qualifier.compare_readback(production, copy_state(server_version="16.16"))
    assert newer["server_version"] == {"production": "16.15", "copy": "16.16"}
    with pytest.raises(qualifier.QualificationError, match="api differ"):
        qualifier.compare_readback(production, copy_state(server_version="16.16", api="0" * 64))
    with pytest.raises(qualifier.QualificationError, match="not production at its moment .*: ledger_sha256 differ"):
        qualifier.compare_readback(production, copy_state(ledger_sha256="m" * 64))
    with pytest.raises(qualifier.QualificationError, match="mcp differ"):
        qualifier.compare_readback(production, copy_state(mcp="0" * 64))
    with pytest.raises(qualifier.QualificationError, match="other than AccessShareLock"):
        qualifier.compare_readback({**production, "relation_locks": ["RowExclusiveLock"]}, copy_state())
    with pytest.raises(qualifier.QualificationError, match="did not run as verdify-qualify-readback"):
        qualifier.compare_readback(copy_state(), copy_state())


def test_the_readback_is_one_named_read_only_session():
    sql = qualifier.readback_sql()
    assert sql.startswith("SET application_name = 'verdify-qualify-readback';\nBEGIN READ ONLY;\n")
    assert sql.rstrip().endswith("ROLLBACK;") and sql.count("BEGIN") == 1
    assert "locktype = 'relation'" in sql and "pg_sleep" in sql
    for word in ("INSERT", "UPDATE", "DELETE", "LOCK TABLE", "GRANT", "CREATE"):
        assert word not in sql


class FakeCopy:
    def __init__(self, kubectl, namespace, bounds, image=None, avoid=()):
        self.evidence = {"name": "verdify-qualify-copy-test", "image": image or SOURCE["image"]}
        self.events = []
        FakeCopy.last = self

    def __enter__(self):
        self.events.append("enter")
        return ["copy-psql"]

    def __exit__(self, *exc):
        self.events.append("exit")


def test_on_the_copy_the_sessions_run_there_and_production_gets_only_the_readback(monkeypatch, tmp_path):
    reads = []

    def read_json(psql, sql):
        reads.append((psql, sql))
        return copy_state(application_name="verdify-qualify-readback") if psql == ["prod-psql"] else copy_state()

    seen = {}

    def qualify(migration, fixture, psql, **options):
        seen.update(psql=psql, fixture=fixture, **options)
        return {"migration": migration.name, "inside_transaction_receipts_match": True}

    monkeypatch.setattr(qualifier, "read_json", read_json)
    monkeypatch.setattr(qualifier, "qualify", qualify)
    fixture = tmp_path / "f.json"
    fixture.write_text(
        json.dumps({"projection": 1, "readback": "stale", "copy_image": "stale", "target": "production"})
    )
    report = qualifier.qualify_on_copy(
        Path("327-x.sql"), fixture, ["prod-psql"], copy_factory=FakeCopy, reader_check=True
    )
    assert [psql for psql, _ in reads] == [["copy-psql"], ["prod-psql"]]
    assert reads[1][1] == qualifier.readback_sql()
    assert seen["psql"] == ["copy-psql"] and seen["fixture"] is None and seen["reader_check"] is True
    assert FakeCopy.last.events == ["enter", "exit"]
    assert report["target"] == "copy" and report["readback"]["ledger_and_digests_equal"] is True
    written = json.loads(fixture.read_text())
    assert written["projection"] == 1 and written["target"] == "copy" and "copy" not in written
    assert written["copy_image"] == SOURCE["image"]  # production's own, when no other is named


NEXT_IMAGE = "registry.example/verdify-timescaledb@sha256:" + "c" * 64


def test_the_copy_runs_the_image_that_is_named_and_the_evidence_names_it(monkeypatch, tmp_path):
    """#2390: a migration that only the next database image can run is qualified before production has that image."""
    copy = REAL_COPY(["kubectl"], "verdify-prod", image=NEXT_IMAGE)

    def answer(prefix, namespace, verb, kind, *args, stdin=None):
        return json.dumps(PRODUCTION[kind])

    monkeypatch.setattr(qualifier, "_kubectl", answer)
    assert copy.source() == {**SOURCE, "image": NEXT_IMAGE}  # everything else is production's
    job = qualifier.copy_job("r1", copy.source())["spec"]["template"]["spec"]
    assert [container["image"] for container in job["containers"]] == [NEXT_IMAGE]
    with pytest.raises(qualifier.QualificationError, match="no machine has"):
        REAL_COPY(["kubectl"], "verdify-prod", avoid=["m1"]).source()
    default = REAL_COPY(["kubectl"], "verdify-prod")
    assert default.source() == SOURCE

    def read_json(psql, sql):
        if psql == ["prod-psql"]:
            return copy_state(application_name="verdify-qualify-readback")
        return copy_state(server_version="16.16")

    monkeypatch.setattr(qualifier, "read_json", read_json)
    monkeypatch.setattr(qualifier, "qualify", lambda migration, *args, **options: {"migration": migration.name})
    fixture = tmp_path / "f.json"
    qualifier.qualify_on_copy(
        Path("343-x.sql"), fixture, ["prod-psql"], copy_factory=FakeCopy, copy_image=NEXT_IMAGE, reader_check=True
    )
    written = json.loads(fixture.read_text())
    assert written["copy_image"] == NEXT_IMAGE
    assert written["readback"]["server_version"] == {"production": "16.15", "copy": "16.16"}


@pytest.mark.parametrize(
    "image",
    ["", "sha256:" + "c" * 64, "registry.example/verdify-timescaledb", "registry.example/verdify-timescaledb:gha-1"]
    + [NEXT_IMAGE[:-1], NEXT_IMAGE + "0", NEXT_IMAGE.upper(), NEXT_IMAGE + "\n", "--privileged " + NEXT_IMAGE],
)
def test_only_a_digest_names_the_copys_image(monkeypatch, capsys, image):
    def untouched(*args, **options):
        raise AssertionError("the run reached the cluster")

    monkeypatch.setattr(qualifier, "DisposableCopy", untouched)
    assert qualifier.main(["db/migrations/343-x.sql", "--copy-image=" + image]) == 2
    assert "names one build by its digest" in capsys.readouterr().err


def test_production_never_takes_another_image(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(qualifier, "qualify", lambda *args, **options: seen.append(options) or {"ok": True})
    monkeypatch.setattr(qualifier, "qualify_on_copy", lambda *args, **options: seen.append(options) or {"ok": True})
    argv = ["db/migrations/343-x.sql", "--target", "production"]
    assert qualifier.main([*argv, "--copy-image", NEXT_IMAGE]) == 2 and not seen
    assert "--copy-image is for the copy" in capsys.readouterr().err
    assert qualifier.main(argv) == 0 and "copy_image" not in seen.pop()
    assert qualifier.main(["db/migrations/343-x.sql", "--copy-image", NEXT_IMAGE]) == 0
    assert seen.pop()["copy_image"] == NEXT_IMAGE
    assert qualifier.main([*argv, "--avoid-machine", "m1"]) == 2 and not seen
    assert qualifier.main(["db/migrations/343-x.sql", "--avoid-machine", "m1", "--avoid-machine", "m2"]) == 0
    assert seen.pop()["avoid_machines"] == ["m1", "m2"]
    capsys.readouterr()


def test_a_failed_run_on_the_copy_still_ends_it(monkeypatch):
    monkeypatch.setattr(
        qualifier, "read_json", lambda psql, sql: copy_state(application_name="verdify-qualify-readback")
    )

    def qualify(*args, **options):
        raise qualifier.QualificationError("native qualification failed")

    monkeypatch.setattr(qualifier, "qualify", qualify)
    with pytest.raises(qualifier.QualificationError, match="native qualification failed"):
        qualifier.qualify_on_copy(Path("327-x.sql"), None, ["prod-psql"], copy_factory=FakeCopy)
    assert FakeCopy.last.events == ["enter", "exit"]


@pytest.mark.parametrize("phase", ["Running", "Failed"])
def test_a_run_creates_and_ends_one_job_whatever_happens(monkeypatch, phase):
    created, ended, images = [], [], []
    pod = {"metadata": {"name": "p"}, "status": {"phase": phase, "containerStatuses": [{"ready": True}]}}
    answers = {
        **PRODUCTION,
        "networkpolicy": {"items": [DRILL_ONLY, ARCHIVE, LOCAL_ONLY]},
        "pods": {"items": [pod]},
    }

    def kubectl(prefix, namespace, verb, *args, stdin=None):
        if verb == "create":
            body = json.loads(stdin)
            created.append(body["kind"])
            images.extend(container["image"] for container in body["spec"]["template"]["spec"]["containers"])
        return {"get": json.dumps(answers.get(args[0])), "create": "", "logs": "no completed base backup"}[verb]

    def run(args, **kwargs):
        ended.append(args[args.index("delete") + 1 : args.index("delete") + 3])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(qualifier, "_kubectl", kubectl)
    monkeypatch.setattr(qualifier.subprocess, "run", run)
    run_copy = REAL_COPY(["kubectl"], "verdify-prod", run_id="r2", sleep=lambda s: None, image=NEXT_IMAGE)
    if phase == "Failed":
        with pytest.raises(qualifier.QualificationError, match="no completed base backup"):
            run_copy.__enter__()
    else:
        with run_copy as psql:
            assert "p" in psql and ended == []
    assert images == [NEXT_IMAGE] == [run_copy.evidence["image"]]
    assert created == ["Job"] and ended == [["job", "verdify-qualify-copy-r2"]]


def test_the_reader_check_ends_the_final_session_and_refuses_naming_login_and_function(migrations, monkeypatch):
    failure = {
        "login": "verdify_mcp_runtime_login",
        "relation": "setpoint_snapshot",
        "function": "_timescaledb_functions.bloom1_hash(anyelement)",
        "via": "read by greenhouse_id",
    }
    sent = replay(monkeypatch)
    replies_final = {"compressed_readers": {"all_passed": False, "failures": [failure]}}
    original = qualifier.run

    def run(psql, sql):
        result = original(psql, sql)
        return {**result, **replies_final} if "QUALIFY inside" in sql else result

    monkeypatch.setattr(qualifier, "run", run)
    target = migrations / "502-target.sql"
    first = [migrations / "500-first.sql", migrations / "501-second.sql"]
    with pytest.raises(
        qualifier.QualificationError,
        match=r"verdify_mcp_runtime_login cannot execute _timescaledb_functions\.bloom1_hash\(anyelement\)",
    ):
        qualifier.qualify(target, None, ["psql"], apply_first=first, reader_check=True)
    readers = qualifier.READER_CHECK.read_text()
    assert sent["final"].rstrip().endswith(readers.rstrip() + "\nROLLBACK;")
    assert readers not in sent["probe"] and readers not in sent["after"]
    replies_final["compressed_readers"] = {"all_passed": True, "failures": [], "reads": 3, "checked": 8}
    report = qualifier.qualify(target, None, ["psql"], apply_first=first, reader_check=True)
    assert report["compressed_readers"]["all_passed"] is True


def test_the_reader_check_reads_as_each_login_and_writes_nothing():
    sql = re.sub(r"--[^\n]*", "", qualifier.reader_checks())
    assert "SET LOCAL ROLE %I" in sql and "insufficient_privilege" in sql and "USING" in sql
    assert "has_function_privilege" in sql and "bloom1\\_%" in sql
    for word in ("INSERT ", "UPDATE ", "DELETE ", "GRANT ", "REVOKE ", "CREATE ", "ALTER ", "DROP "):
        assert word not in sql.upper()
    assert sql.count("'QUALIFY compressed_readers '") == 1


@pytest.mark.parametrize("reads", [None, 0, -1, True, "1"])
def test_a_pass_without_a_positive_read_count_is_refused(reads):
    assert qualifier.reader_refusal({"all_passed": True, "failures": [], "reads": reads})
