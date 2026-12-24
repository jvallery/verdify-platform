"""Rows that nobody can read again from their source wait on disk while the database is away.

Three writers have no queue of their own: the power meter (its registers hold only the present value), the controller's
decision once a minute (the drying time of the daily record comes from it) and the reservoir probe. ``write`` stores a row
at once, as before. Only when the database cannot take it just now does the row go to the queue, and ``drain`` stores it
later, under the time at which it was observed.

An insert has no event id. After a lost connection nobody knows whether its commit went through, so ``drain`` looks for
the row's time first. That is enough because the ingestor is the only writer of these rows.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import asyncpg
from db_wait import within
from source_spool import SourceSpool

log = logging.getLogger("ingestor.history")

# Two days of an outage: 2,880 decisions, 576 power samples and 576 probe readings.
MAX_ROWS = 4032
DB_WAIT_S = 10.0
# A pass begins no new row after DRAIN_S. The first decision on a new connection takes seconds, so one row may take longer.
DRAIN_S = 5.0
DRAIN_WAIT_S = 30.0

# Stores one payload under the time at which it was observed.
Store = Callable[[asyncpg.Connection, datetime, dict], Awaitable[object]]

_spool: SourceSpool | None = None


def enabled() -> bool:
    return os.environ.get("VERDIFY_SOURCE_SPOOL_ENABLED") == "1"


def spool() -> SourceSpool:
    global _spool
    if _spool is None:
        path = Path(os.environ.get("STATE_DIR", "/srv/verdify/state")) / "spool" / "history-v1.sqlite"
        try:
            _spool = SourceSpool(path, max_rows=MAX_ROWS)
        except sqlite3.OperationalError:  # a full disk or a lock: the file itself may be good
            raise
        except sqlite3.DatabaseError as exc:
            # A host that lost power can leave a file that SQLite does not read. This queue is a side line: it is put
            # aside and begins anew, so that it never stops the only writer to the controller.
            aside = path.with_name(f"{path.name}.damaged-{int(time.time())}")
            for part in ("", "-journal"):
                old = path.with_name(path.name + part)
                if old.exists():
                    old.rename(aside.with_name(aside.name + part))
            log.error("history queue unreadable (%s), kept as %s", type(exc).__name__, aside.name)
            _spool = SourceSpool(path, max_rows=MAX_ROWS)
    return _spool


def database_at_fault(exc: BaseException, conn: asyncpg.Connection | None) -> bool:
    """The database could not take the row just now, so the row is worth keeping.

    Every other error is the row's own, or this program's, and would come again: a value or a constraint that the
    database refuses, a wrong number of arguments, a field that is missing. ``conn`` is None before there is one.
    """
    if isinstance(exc, asyncpg.InterfaceError):  # the driver's own word: a lost connection or a wrong call
        return not isinstance(exc, ValueError) and (conn is None or conn.is_closed())
    if isinstance(exc, asyncpg.PostgresError):  # also read-only, a lock, a full disk, a migration half done
        return not isinstance(
            exc,
            asyncpg.DataError | asyncpg.IntegrityConstraintViolationError | asyncpg.WithCheckOptionViolationError,
        )
    # The driver's stale idea of a type that a migration changed; TimeoutError and a refused connection.
    return isinstance(exc, asyncpg.InternalClientError | OSError)


async def write(pool: asyncpg.Pool, kind: str, observed_at: datetime, payload: dict, store: Store) -> None:
    """Store the row now, or keep it on disk when the database is away."""

    keep = True  # until a connection says otherwise

    async def now() -> None:
        nonlocal keep
        async with pool.acquire() as conn:
            try:
                await store(conn, observed_at, payload)
            except Exception as exc:
                keep = database_at_fault(exc, conn)
                raise

    try:
        await within(DB_WAIT_S, now())
    except Exception as exc:
        if not enabled() or not keep or not database_at_fault(exc, None):
            raise
        spool().put(kind, str(uuid4()), {"observed_at": observed_at.isoformat(), "payload": payload})
        log.warning("%s of %s waits on disk: %s", kind, observed_at.isoformat(), type(exc).__name__)


async def drain(pool: asyncpg.Pool, stores: Mapping[str, tuple[str | None, Store]]) -> int:
    """Store the oldest waiting rows. When the database cannot take one, the pass ends and the rest keeps its place.

    Only a row that is itself at fault is dropped, with a line in the log.

    ``stores`` has, for each kind, the table to look in for the row's time (None: storing it twice does no harm).
    """
    if not enabled() or not spool().backlog()[0]:
        return 0

    async def oldest() -> int:
        stored = 0
        end = time.monotonic() + DRAIN_S
        async with pool.acquire() as conn:
            for kind, identity, event in spool().rows():
                if time.monotonic() >= end:
                    break
                try:
                    table, store = stores[kind]
                    at = datetime.fromisoformat(event["observed_at"])
                    if table is None or not await conn.fetchval(
                        f"SELECT EXISTS (SELECT 1 FROM {table} WHERE ts = $1)", at
                    ):
                        await store(conn, at, event["payload"])
                        stored += 1
                except Exception as exc:
                    if database_at_fault(exc, conn):
                        raise
                    log.error("%s of %s dropped: %s", kind, event.get("observed_at"), type(exc).__name__)
                spool().acknowledge([identity])
        return stored

    stored = await within(DRAIN_WAIT_S, oldest())
    log.info("%d waiting rows stored", stored)
    return stored
