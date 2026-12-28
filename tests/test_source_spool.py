"""Crash/replay behavior of the UUID-idempotent equipment source spool."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))
from source_spool import SourceSpool  # noqa: E402


def test_abrupt_process_exit_retains_original_order_and_lineage(tmp_path):
    path = tmp_path / "spool.sqlite"
    program = """
import os,sys
from pathlib import Path
from source_spool import SourceSpool
q=SourceSpool(Path(sys.argv[1]))
q.put('counter','old',{'observed_at':'2000-01-01T00:00:00Z','runtime':'old-runtime','generation':4})
q.put('counter','new',{'observed_at':'2000-01-02T00:00:00Z','runtime':'new-runtime','generation':1})
os._exit(23)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "ingestor")}
    result = subprocess.run([sys.executable, "-c", program, str(path)], env=env, check=False)
    assert result.returncode == 23
    reopened = SourceSpool(path)
    assert [(identity, value["runtime"], value["generation"]) for _, identity, value in reopened.rows()] == [
        ("old", "old-runtime", 4),
        ("new", "new-runtime", 1),
    ]
    reopened.close()


def test_unknown_database_commit_replays_identical_uuid_until_ack(tmp_path):
    path = tmp_path / "spool.sqlite"
    spool = SourceSpool(path)
    spool.put("receipt", "original-uuid", {"observed_at": "2000-01-01T00:00:00Z"})
    # DB accepted, process stopped before local ack. Existing UUID function
    # handles this duplicate; the local queue must not invent a new UUID/time.
    original = spool.rows()
    spool.close()
    spool = SourceSpool(path)
    assert spool.rows() == original
    spool.put("receipt", "original-uuid", original[0][2])
    assert spool.rows() == original
    spool.acknowledge(["original-uuid"])
    spool.close()
    spool = SourceSpool(path)
    assert spool.rows() == []
    spool.close()


def test_interrupted_local_ack_keeps_all_unacknowledged(tmp_path):
    spool = SourceSpool(tmp_path / "spool.sqlite")
    for identity in ("first", "second", "third"):
        spool.put("snapshot", identity, {"identity": identity})
    # Simulate a killed/failed transaction before its commit.
    spool.conn.execute("BEGIN")
    spool.conn.execute("DELETE FROM source_queue WHERE identity='first'")
    spool.conn.rollback()
    assert [row[1] for row in spool.rows()] == ["first", "second", "third"]
    spool.acknowledge(["first"])
    assert [row[1] for row in spool.rows()] == ["second", "third"]
    spool.close()


def test_full_capacity_and_uuid_collision_preserve_accepted_rows(tmp_path):
    spool = SourceSpool(tmp_path / "spool.sqlite", max_rows=1)
    spool.put("counter", "id", {"generation": 2})
    with pytest.raises(ValueError, match="different immutable"):
        spool.put("counter", "id", {"generation": 3})
    with pytest.raises(OSError, match="capacity"):
        spool.put("counter", "new", {"generation": 3})
    assert spool.rows() == [("counter", "id", {"generation": 2})]
    spool.close()


def test_disk_write_failure_does_not_ack_or_remove_existing(tmp_path):
    spool = SourceSpool(tmp_path / "spool.sqlite")
    spool.put("counter", "id", {"generation": 2})
    spool.conn.execute("PRAGMA query_only=ON")
    import sqlite3

    with pytest.raises(sqlite3.OperationalError):
        spool.acknowledge(["id"])
    assert spool.rows() == [("counter", "id", {"generation": 2})]
    spool.close()


def test_failed_atomic_seal_rolls_back_event_removal(tmp_path):
    spool = SourceSpool(tmp_path / "spool.sqlite", max_bytes=20)
    spool.put("event", "event", {"x": 1})
    with pytest.raises(OSError, match="capacity"):
        spool.put("receipt", "receipt", {"payload": "too large to fit"}, replace=("event",))
    assert spool.rows() == [("event", "event", {"x": 1})]
    spool.close()


def test_sqlite_disk_full_rolls_back_without_losing_accepted_evidence(tmp_path):
    import sqlite3

    spool = SourceSpool(tmp_path / "spool.sqlite")
    spool.put("counter", "original", {"generation": 2})
    pages = spool.conn.execute("PRAGMA page_count").fetchone()[0]
    spool.conn.execute(f"PRAGMA max_page_count={pages}")
    with pytest.raises(sqlite3.OperationalError, match="full"):
        spool.put("counter", "new", {"payload": "x" * 1000000})
    assert spool.rows() == [("counter", "original", {"generation": 2})]
    spool.close()


def test_process_death_during_ack_transaction_retains_every_uncommitted_row(tmp_path):
    path = tmp_path / "interrupted.sqlite"
    program = """
import os,sys
from pathlib import Path
from source_spool import SourceSpool
q=SourceSpool(Path(sys.argv[1]))
q.put_many([('event',str(i),{'generation':i,'observed_at':'2000-01-01T00:00:00Z'}) for i in range(100)])
q.conn.execute('BEGIN IMMEDIATE')
q.conn.execute('DELETE FROM source_queue WHERE seq <= 50')
os._exit(23)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "ingestor")}
    result = subprocess.run([sys.executable, "-c", program, str(path)], env=env, check=False)
    assert result.returncode == 23
    q = SourceSpool(path)
    assert [identity for _, identity, _ in q.rows()] == [str(i) for i in range(100)]
    assert q.conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    q.close()


def test_health_counts_payload_bytes_not_characters_and_high_water_disk(tmp_path):
    q = SourceSpool(tmp_path / "health.sqlite", max_rows=5)
    for i in range(4):
        q.put("event", str(i), {"value": "é" * 50})
    health = q.health()
    assert health["rows"] == 4 and health["backlog_high"]
    assert health["disk_bytes"] >= health["payload_bytes"] > 0
    assert health["free_bytes"] > 0
    q.acknowledge([str(i) for i in range(4)])
    drained = q.health()
    assert drained["rows"] == drained["payload_bytes"] == 0
    assert not drained["backlog_high"]
    # SQLite high-water allocation remains visible after the logical drain.
    assert drained["disk_bytes"] > 0
    q.close()


def test_unsupported_format_retained_and_v1_backup_restores_accepted_identity(tmp_path):
    import sqlite3

    path = tmp_path / "format.sqlite"
    backup = tmp_path / "v1-backup.sqlite"
    q = SourceSpool(path)
    q.put("event", "accepted", {"generation": 7, "observed_at": "2000-01-01T00:00:00Z"})
    original = q.rows()
    with sqlite3.connect(backup) as saved:
        q.conn.backup(saved)
    q.conn.execute("PRAGMA user_version=999")
    q.close()
    with pytest.raises(ValueError, match="unsupported"):
        SourceSpool(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (999,)
        assert conn.execute("SELECT count(*) FROM source_queue").fetchone() == (1,)
    restored = SourceSpool(backup)
    assert restored.rows() == original
    restored.close()


@pytest.mark.parametrize(
    "payload",
    [
        {"observed_at": "2000-01-01T00:00:00Z"},
        {"row": {"ts": "2000-01-01T00:00:00+00:00"}},
        {"source_observed_at": "2000-01-01T00:00:00Z"},
        {"source_observed_through": "2000-01-01T00:00:00Z"},
        {"observations": [["state", 1, "2000-01-01T00:00:00Z"]]},
    ],
)
def test_health_uses_retained_source_clock_and_empty_queue_clears_age(tmp_path, payload):
    q = SourceSpool(tmp_path / "clock.sqlite")
    q.put("event", "original", payload)
    report = q.health()
    assert report["oldest_source_age_seconds"] > 86400
    assert report["backlog_stale"]
    q.acknowledge(["original"])
    assert q.health()["oldest_source_age_seconds"] is None
    assert not q.health()["backlog_stale"]
    q.put("event", "no-clock", {"generation": 7})
    assert q.health()["oldest_source_age_seconds"] is None
    q.close()


def reject_three(q, identity="bad"):
    error = asyncpg.CheckViolationError("private rejected payload")
    assert not q.record_failure(identity, error)
    assert not q.record_failure(identity, error)
    return q.record_failure(identity, error)


@pytest.mark.parametrize("error", [asyncpg.DataError("private"), asyncpg.CheckViolationError("private")])
def test_permanent_attempts_survive_restart_and_quarantine_is_separate(tmp_path, caplog, error):
    path = tmp_path / "spool.sqlite"
    q = SourceSpool(path)
    q.put("event", "bad", {"value": "private"})
    for _ in range(2):
        assert not q.record_failure("bad", error)
        q.close()
        q = SourceSpool(path)
    assert q.record_failure("bad", error)
    assert q.rows() == []
    assert q.conn.execute("SELECT * FROM source_attempts").fetchall() == []
    assert q.quarantine_path == tmp_path / "spool.quarantine.sqlite"
    assert q.quarantine_rows(include_payload=True) == [
        {"identity": "bad", "kind": "event", "payload": {"value": "private"}, "sqlstate": error.sqlstate, "attempts": 3}
    ]
    assert "payload" not in q.quarantine_rows()[0]
    assert "private" not in caplog.text
    assert (
        f"ingestor_spool_quarantined file=spool.sqlite kind=event sqlstate={error.sqlstate} attempts=3" in caplog.text
    )
    # A pre-quarantine reader can still open and consume the unchanged format.
    with sqlite3.connect(path) as old:
        assert old.execute("PRAGMA user_version").fetchone() == (1,)
        assert old.execute("SELECT seq,kind,identity,payload FROM source_queue").fetchall() == []
    q.close()


@pytest.mark.parametrize(
    "error",
    [
        OSError("offline"),
        TimeoutError(),
        ValueError("bad local decode"),
        asyncpg.InsufficientPrivilegeError(),
        asyncpg.ForeignKeyViolationError(),
        asyncpg.UndefinedTableError(),
        asyncpg.QueryCanceledError(),
        asyncpg.LockNotAvailableError(),
        asyncpg.DeadlockDetectedError(),
        asyncpg.SerializationError(),
        asyncpg.AdminShutdownError(),
        asyncpg.ConnectionDoesNotExistError(),
        type("FakeDatabaseError", (Exception,), {"sqlstate": "23514"})(),
    ],
)
def test_non_permanent_failures_never_count_or_quarantine(tmp_path, error):
    q = SourceSpool(tmp_path / "spool.sqlite")
    q.put("event", "bad", {"value": 1})
    original = q.rows()
    for _ in range(4):
        assert not q.record_failure("bad", error)
    assert q.rows() == original
    assert q.quarantine_rows() == []
    assert q.conn.execute("SELECT * FROM source_attempts").fetchall() == []
    q.close()


def test_quarantine_ack_failure_recovered_without_database_retry(tmp_path, monkeypatch):
    path = tmp_path / "spool.sqlite"
    q = SourceSpool(path)
    q.put("event", "bad", {"value": 1})
    monkeypatch.setattr(q, "acknowledge", lambda _: (_ for _ in ()).throw(OSError("ack failed")))
    with pytest.raises(OSError, match="ack failed"):
        reject_three(q)
    assert len(q.rows()) == len(q.quarantine_rows()) == 1
    q.close()
    q = SourceSpool(path)
    assert q.finish_quarantine("bad")
    assert q.rows() == [] and len(q.quarantine_rows()) == 1
    q.close()


@pytest.mark.parametrize("limit", ["rows", "bytes"])
def test_full_quarantine_retains_active_and_never_evicts(tmp_path, limit):
    q = SourceSpool(
        tmp_path / "spool.sqlite",
        quarantine_max_rows=1 if limit == "rows" else 10,
        quarantine_max_bytes=7 if limit == "bytes" else 1000,
    )
    q.put("event", "bad", {"x": 1})
    assert reject_three(q)
    saved = q.quarantine_rows(include_payload=True)
    q.put("event", "next", {"x": 2})
    with pytest.raises(OSError, match="quarantine capacity"):
        reject_three(q, "next")
    assert q.rows() == [("event", "next", {"x": 2})]
    assert q.quarantine_rows(include_payload=True) == saved
    q.close()


def test_quarantine_sqlite_full_retains_only_active_copy(tmp_path):
    q = SourceSpool(tmp_path / "spool.sqlite")
    q.put("event", "bad", {"large": "x" * 100000})
    pages = q.conn.execute("PRAGMA quarantine.page_count").fetchone()[0]
    q.conn.execute(f"PRAGMA quarantine.max_page_count={pages}")
    with pytest.raises(sqlite3.OperationalError, match="full"):
        reject_three(q)
    assert len(q.rows()) == 1 and q.quarantine_rows() == []
    q.close()


def test_explicit_replay_resets_attempts_and_prevents_auto_ack(tmp_path):
    path = tmp_path / "spool.sqlite"
    q = SourceSpool(path)
    q.put("event", "bad", {"original": 1})
    original = q.rows()
    assert reject_three(q)
    with pytest.raises(ValueError, match="immutable"):
        q.put("event", "bad", {"original": 2})
    assert q.replay_quarantined("bad")
    q.close()
    q = SourceSpool(path)
    assert q.rows() == original and q.quarantine_rows() == []
    assert not q.finish_quarantine("bad")
    assert not q.record_failure("bad", asyncpg.CheckViolationError())
    assert not q.record_failure("bad", asyncpg.CheckViolationError())
    q.acknowledge(["bad"])
    assert q.conn.execute("SELECT * FROM source_attempts").fetchall() == []
    q.close()


def test_replay_active_full_preserves_quarantine_and_retry_budget(tmp_path):
    q = SourceSpool(tmp_path / "spool.sqlite", max_rows=1)
    q.put("event", "bad", {})
    assert reject_three(q)
    q.put("event", "new", {})
    with pytest.raises(OSError, match="capacity"):
        q.replay_quarantined("bad")
    assert [row[1] for row in q.rows()] == ["new"]
    assert q.quarantine_rows()[0]["attempts"] == 3
    q.close()


def test_replay_sqlite_full_retains_archive_and_original_bytes(tmp_path):
    q = SourceSpool(tmp_path / "spool.sqlite")
    q.put("event", "bad", {"large": "x" * 100000})
    assert reject_three(q)
    saved = q.quarantine_rows(include_payload=True)
    # Fill the active file's reusable pages before replay needs a new page.
    q.put("event", "new", {"large": "y" * 100000})
    pages = q.conn.execute("PRAGMA main.page_count").fetchone()[0]
    q.conn.execute(f"PRAGMA main.max_page_count={pages}")
    with pytest.raises(sqlite3.OperationalError, match="full"):
        q.replay_quarantined("bad")
    assert [row[1] for row in q.rows()] == ["new"]
    assert q.quarantine_rows(include_payload=True) == saved
    q.close()


@pytest.mark.parametrize("phase", ["quarantine_ack", "replay_uncommitted", "replay_committed"])
def test_process_death_quarantine_and_replay_boundaries(tmp_path, phase):
    path = tmp_path / "spool.sqlite"
    program = """
import os,sys,asyncpg
from pathlib import Path
from source_spool import SourceSpool
q=SourceSpool(Path(sys.argv[1]))
q.put('event','bad',{'original':1})
q.record_failure('bad',asyncpg.CheckViolationError())
q.record_failure('bad',asyncpg.CheckViolationError())
if sys.argv[2]=='quarantine_ack':
    def ack(_):
        q.conn.execute('BEGIN IMMEDIATE')
        q.conn.execute('DELETE FROM source_queue')
        os._exit(23)
    q.acknowledge=ack
q.record_failure('bad',asyncpg.CheckViolationError())
if sys.argv[2]=='replay_uncommitted':
    # Die after both files changed, before their joint commit.
    def crash():
        os._exit(23)
    q.conn.create_function('crash',0,crash)
    q.conn.execute('CREATE TEMP TRIGGER die AFTER DELETE ON quarantine.source_quarantine BEGIN SELECT crash(); END')
q.replay_quarantined('bad')
os._exit(23)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "ingestor")}
    result = subprocess.run([sys.executable, "-c", program, str(path), phase], env=env, check=False)
    assert result.returncode == 23
    q = SourceSpool(path)
    if phase == "quarantine_ack":
        assert q.rows() == [("event", "bad", {"original": 1})]
        assert q.finish_quarantine("bad")
        assert q.rows() == [] and len(q.quarantine_rows()) == 1
    elif phase == "replay_uncommitted":
        assert q.rows() == [] and len(q.quarantine_rows()) == 1
        assert q.replay_quarantined("bad")
        assert not q.finish_quarantine("bad")
    else:
        assert q.quarantine_rows() == []
        assert q.rows() == [("event", "bad", {"original": 1})]
        assert not q.finish_quarantine("bad")
    assert q.conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert q.conn.execute("PRAGMA quarantine.integrity_check").fetchone() == ("ok",)
    q.close()


def test_receipt_can_defer_ack_until_gap_marker_commits_across_restart(tmp_path):
    path = tmp_path / "spool.sqlite"
    q = SourceSpool(path)
    q.put("receipt", "bad", {"events": ["rejected"]})
    original = q.rows()
    error = asyncpg.CheckViolationError()
    assert not q.record_failure("bad", error, acknowledge=False)
    assert not q.record_failure("bad", error, acknowledge=False)
    assert q.record_failure("bad", error, acknowledge=False)
    assert q.rows() == original
    q.close()
    q = SourceSpool(path)
    assert q.finish_quarantine("bad", acknowledge=False)
    assert q.rows() == original
    assert q.record_failure("bad", error, acknowledge=False)
    assert q.rows() == original
    # The caller has now committed its idempotent gap marker.
    q.acknowledge(["bad"])
    assert q.rows() == [] and len(q.quarantine_rows()) == 1
    q.close()


@pytest.mark.parametrize(
    "message",
    [
        "invalid climate source event",
        "climate event UUID already binds different immutable evidence",
        "invalid observational source event",
        "unknown observational source kind",
        "invalid observational log",
        "observational UUID already binds different immutable evidence",
        "equipment state receipt event schema is invalid",
        "equipment state receipt event stream is invalid",
        "equipment state receipt retry differs from immutable source input",
    ],
)
def test_reviewed_source_raise_messages_are_permanent(tmp_path, message):
    q = SourceSpool(tmp_path / "spool.sqlite")
    q.put("event", "bad", {})
    # Real server errors populate message independently of detail/context.
    error = asyncpg.RaiseError(message)
    error.message = message
    error.detail = "private rejected value"
    for expected in (False, False, True):
        assert q.record_failure("bad", error) is expected
    assert q.quarantine_rows()[0]["sqlstate"] == "P0001"
    q.close()


@pytest.mark.parametrize(
    "message",
    [
        "equipment state receipt requires an exact live source barrier",
        "equipment state receipt event timestamp is invalid",
        "climate payload column is outside runtime INSERT projection: uptime_s",
        "observational field outside pinned INSERT projection: uptime_s",
        "unknown function rejection",
        "invalid climate source event: extra context",
    ],
)
def test_unreviewed_or_recoverable_raise_messages_remain_queued(tmp_path, message):
    q = SourceSpool(tmp_path / "spool.sqlite")
    q.put("event", "bad", {})
    for _ in range(4):
        assert not q.record_failure("bad", asyncpg.RaiseError(message))
    assert len(q.rows()) == 1 and q.quarantine_rows() == []
    q.close()
