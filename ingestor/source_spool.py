"""Bounded, fsync-backed queue for UUID-idempotent equipment source evidence.

SQLite rollback journaling and synchronous=FULL retain either the pre-commit or
post-commit queue. PostgreSQL commit precedes local acknowledgement, so unknown
commits replay the original UUID/payload through the existing insert-only APIs.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path

import asyncpg

log = logging.getLogger(__name__)

# Exact, constant messages reviewed against the three source insert APIs. Never
# match arbitrary P0001 text or projection errors (which can be permissions),
# nor receipt barrier/timestamp errors (which can recover as the clock advances).
PERMANENT_SOURCE_MESSAGES = frozenset(
    {
        "invalid climate source event",
        "climate event UUID already binds different immutable evidence",
        "invalid observational source event",
        "unknown observational source kind",
        "invalid observational log",
        "observational UUID already binds different immutable evidence",
        "equipment state receipt event schema is invalid",
        "equipment state receipt event stream is invalid",
        "equipment state receipt retry differs from immutable source input",
    }
)


class SourceSpool:
    def __init__(
        self,
        path: Path,
        *,
        max_rows: int = 30000,
        max_bytes: int = 128 * 1024 * 1024,
        quarantine_max_rows: int = 1000,
        quarantine_max_bytes: int = 16 * 1024 * 1024,
    ):
        self.path = path
        self.quarantine_path = path.with_name(path.stem + ".quarantine.sqlite")
        self.max_rows, self.max_bytes = max_rows, max_bytes
        self.quarantine_max_rows, self.quarantine_max_bytes = quarantine_max_rows, quarantine_max_bytes
        if min(max_rows, max_bytes, quarantine_max_rows, quarantine_max_bytes) < 1:
            raise ValueError("source spool capacity must be positive")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self.conn.execute("PRAGMA synchronous=FULL")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            self.conn.close()
            raise ValueError("unsupported source spool format; preserve database")
        self.conn.execute("PRAGMA user_version=1")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS source_queue (seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, identity TEXT NOT NULL UNIQUE, payload TEXT NOT NULL)"
        )
        # Additive metadata: older format-1 readers still see the unchanged queue.
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS source_attempts (identity TEXT PRIMARY KEY, attempts INTEGER NOT NULL)"
        )
        self.conn.execute("DELETE FROM source_attempts WHERE identity NOT IN (SELECT identity FROM source_queue)")
        self.conn.commit()
        self.conn.execute("ATTACH DATABASE ? AS quarantine", (str(self.quarantine_path),))
        self.conn.execute("PRAGMA quarantine.journal_mode=DELETE")
        self.conn.execute("PRAGMA quarantine.synchronous=FULL")
        version = self.conn.execute("PRAGMA quarantine.user_version").fetchone()[0]
        if version not in (0, 1):
            self.conn.close()
            raise ValueError("unsupported source quarantine format; preserve database")
        self.conn.execute("PRAGMA quarantine.user_version=1")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS quarantine.source_quarantine ("
            "identity TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, "
            "sqlstate TEXT NOT NULL, attempts INTEGER NOT NULL)"
        )
        self.conn.commit()
        for parent in (path.parent, path.parent.parent):
            directory = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def put(self, kind: str, identity: str, payload: dict, *, replace: tuple[str, ...] = ()) -> None:
        self.put_many([(kind, identity, payload)], replace=replace)

    def put_many(self, entries: list[tuple[str, str, dict]], *, replace: tuple[str, ...] = ()) -> None:
        encoded_entries = [
            (kind, identity, json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False))
            for kind, identity, payload in entries
        ]
        identities: dict[str, tuple[str, str]] = {}
        for kind, identity, encoded in encoded_entries:
            if identity in identities and identities[identity] != (kind, encoded):
                raise ValueError("source UUID reused with different immutable payload")
            identities[identity] = (kind, encoded)
        with self.conn:
            # Verify every existing identity before removing any replaced row.
            for kind, identity, encoded in encoded_entries:
                for table in ("source_queue", "quarantine.source_quarantine"):
                    previous = self.conn.execute(
                        f"SELECT kind,payload FROM {table} WHERE identity=?", (identity,)
                    ).fetchone()
                    if previous is not None and previous != (kind, encoded):
                        raise ValueError("source UUID reused with different immutable payload")
            if encoded_entries and all(
                self.conn.execute("SELECT 1 FROM source_queue WHERE identity=?", (identity,)).fetchone()
                for _, identity, _ in encoded_entries
            ):
                return
            self.conn.executemany("DELETE FROM source_queue WHERE identity=?", [(item,) for item in replace])
            self.conn.executemany("DELETE FROM source_attempts WHERE identity=?", [(item,) for item in replace])
            for kind, identity, encoded in encoded_entries:
                if self.conn.execute("SELECT 1 FROM source_queue WHERE identity=?", (identity,)).fetchone():
                    continue
                count, size = self.backlog()
                if count >= self.max_rows or size + len(encoded.encode()) > self.max_bytes:
                    raise OSError("source spool capacity exhausted; existing evidence retained")
                self.conn.execute(
                    "INSERT INTO source_queue(kind,identity,payload) VALUES(?,?,?)", (kind, identity, encoded)
                )

    def backlog(self) -> tuple[int, int]:
        return self.conn.execute(
            "SELECT count(*),coalesce(sum(length(CAST(payload AS BLOB))),0) FROM source_queue"
        ).fetchone()

    def rows(self):
        return [
            (kind, identity, json.loads(payload))
            for kind, identity, payload in self.conn.execute(
                "SELECT kind,identity,payload FROM source_queue ORDER BY seq"
            )
        ]

    def health(self) -> dict:
        """Bounded metadata only; does not consume rows or expose their payloads."""
        count, size = self.backlog()
        free = shutil.disk_usage(self.path.parent).free
        # Journals/high-water pages consume space beyond serialized payload.
        disk_bytes = sum(
            path.stat().st_size for path in (self.path, Path(str(self.path) + "-journal")) if path.exists()
        )
        utilization = max(count / self.max_rows, size / self.max_bytes)
        oldest = self.conn.execute(
            """SELECT min((julianday(coalesce(
                json_extract(payload,'$.observed_at'),
                json_extract(payload,'$.row.ts'),
                json_extract(payload,'$.source_observed_at'),
                json_extract(payload,'$.source_observed_through'),
                json_extract(payload,'$.observations[0][2]')
            ))-2440587.5)*86400.0) FROM source_queue"""
        ).fetchone()[0]
        # Historical source age, not wall time of enqueue. Legacy format has
        # no local accepted-at clock; absent clocks remain null, never guessed.
        source_age = max(0.0, time.time() - oldest) if oldest is not None else None
        return {
            "format": self.conn.execute("PRAGMA user_version").fetchone()[0],
            "rows": count,
            "payload_bytes": size,
            "disk_bytes": disk_bytes,
            "free_bytes": free,
            "max_rows": self.max_rows,
            "max_payload_bytes": self.max_bytes,
            "utilization": utilization,
            "backlog_high": utilization >= 0.8,
            "oldest_source_age_seconds": source_age,
            "backlog_stale": source_age is not None and source_age >= 300,
            # Allow a full-size new payload and rollback-journal copy. This is
            # headroom warning, not a promise that another write will succeed.
            "disk_headroom_low": free < 2 * self.max_bytes,
        }

    def acknowledge(self, identities: list[str]) -> None:
        with self.conn:
            self.conn.executemany("DELETE FROM source_queue WHERE identity=?", [(identity,) for identity in identities])
            self.conn.executemany(
                "DELETE FROM source_attempts WHERE identity=?", [(identity,) for identity in identities]
            )

    def finish_quarantine(self, identity: str, *, acknowledge: bool = True) -> bool:
        """Finish a durable quarantine whose local acknowledgement was interrupted."""
        saved = self.conn.execute(
            "SELECT kind,payload FROM quarantine.source_quarantine WHERE identity=?", (identity,)
        ).fetchone()
        if saved is None:
            return False
        active = self.conn.execute("SELECT kind,payload FROM source_queue WHERE identity=?", (identity,)).fetchone()
        if active is not None and active != saved:
            raise ValueError("source UUID reused with different immutable payload")
        if acknowledge:
            self.acknowledge([identity])
        return True

    def record_failure(self, identity: str, exc: Exception, *, acknowledge: bool = True) -> bool:
        """Count server data/constraint or reviewed source rejections, up to three.

        Receipt callers defer acknowledgement until their continuity marker has
        committed; True then means archived, with the active row still retained.
        """
        if not isinstance(exc, asyncpg.PostgresError):
            return False
        # A referenced configuration row can return without changing this
        # evidence. Do not quarantine it or let later records overtake it.
        if exc.sqlstate == "23503":
            return False
        if (exc.sqlstate or "")[:2] not in {"22", "23"} and not (
            exc.sqlstate == "P0001"
            and (exc.message or (exc.args[0] if exc.args else None)) in PERMANENT_SOURCE_MESSAGES
        ):
            return False
        if self.finish_quarantine(identity, acknowledge=acknowledge):
            return True
        row = self.conn.execute("SELECT kind,payload FROM source_queue WHERE identity=?", (identity,)).fetchone()
        if row is None:
            raise KeyError("source identity is not queued")
        kind, payload = row
        with self.conn:
            self.conn.execute(
                "INSERT INTO source_attempts(identity,attempts) VALUES(?,1) "
                "ON CONFLICT(identity) DO UPDATE SET attempts=min(attempts+1,3)",
                (identity,),
            )
        attempts = self.conn.execute("SELECT attempts FROM source_attempts WHERE identity=?", (identity,)).fetchone()[0]
        if attempts < 3:
            return False
        with self.conn:
            count, size = self.quarantine_backlog()
            if count >= self.quarantine_max_rows or size + len(payload.encode()) > self.quarantine_max_bytes:
                raise OSError("source quarantine capacity exhausted; active evidence retained")
            self.conn.execute(
                "INSERT INTO quarantine.source_quarantine(identity,kind,payload,sqlstate,attempts) VALUES(?,?,?,?,?)",
                (identity, kind, payload, exc.sqlstate, attempts),
            )
        # This commit must precede ack. If ack fails, finish_quarantine recovers
        # without another DB attempt and the only copy is never discarded.
        log.error(
            "ingestor_spool_quarantined file=%s kind=%s sqlstate=%s attempts=%d",
            self.path.name,
            kind,
            exc.sqlstate,
            attempts,
        )
        if acknowledge:
            self.acknowledge([identity])
        return True

    def quarantine_backlog(self) -> tuple[int, int]:
        return self.conn.execute(
            "SELECT count(*),coalesce(sum(length(CAST(payload AS BLOB))),0) FROM quarantine.source_quarantine"
        ).fetchone()

    def quarantine_rows(self, *, include_payload: bool = False) -> list[dict]:
        """Explicit operator inspection; metadata by default, never logged here."""
        rows = []
        for identity, kind, payload, sqlstate, attempts in self.conn.execute(
            "SELECT identity,kind,payload,sqlstate,attempts FROM quarantine.source_quarantine ORDER BY rowid"
        ):
            row = {"identity": identity, "kind": kind, "sqlstate": sqlstate, "attempts": attempts}
            if include_payload:
                row["payload"] = json.loads(payload)
            rows.append(row)
        return rows

    def replay_quarantined(self, identity: str) -> bool:
        """Explicitly requeue unchanged evidence after repair, resetting attempts.

        Both attached files use FULL rollback journals: SQLite's super-journal
        makes active acceptance and quarantine removal one crash-safe commit.
        Thus no retained quarantine marker can auto-ack an explicit replay.
        Use with the sole writer stopped, not concurrently with a drain.
        """
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            saved = self.conn.execute(
                "SELECT kind,payload FROM quarantine.source_quarantine WHERE identity=?", (identity,)
            ).fetchone()
            if saved is None:
                return False
            active = self.conn.execute("SELECT kind,payload FROM source_queue WHERE identity=?", (identity,)).fetchone()
            if active is not None and active != saved:
                raise ValueError("source UUID reused with different immutable payload")
            if active is None:
                count, size = self.backlog()
                if count >= self.max_rows or size + len(saved[1].encode()) > self.max_bytes:
                    raise OSError("source spool capacity exhausted; quarantine evidence retained")
                self.conn.execute(
                    "INSERT INTO source_queue(kind,identity,payload) VALUES(?,?,?)", (saved[0], identity, saved[1])
                )
            self.conn.execute("DELETE FROM source_attempts WHERE identity=?", (identity,))
            self.conn.execute("DELETE FROM quarantine.source_quarantine WHERE identity=?", (identity,))
        return True

    def close(self) -> None:
        self.conn.close()
