"""Rows that nobody can read again from their source wait on disk while the database is away.

Three writers have no queue of their own: the power meter (its registers hold only the present value), the controller's
decision once a minute (the drying time of the daily record comes from it) and the reservoir probe. ``write`` stores a row
at once, as before. Only when the database cannot be reached does the row go to the queue, and ``drain`` stores it
later, under the time at which it was observed.

An insert has no event id. After a lost connection nobody knows whether its commit went through, so ``drain`` looks for
the row's time first. That is enough because the ingestor is the only writer of these rows.
"""

from __future__ import annotations

import logging
import os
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
DRAIN_ROWS = 200

# Stores one payload under the time at which it was observed.
Store = Callable[[asyncpg.Connection, datetime, dict], Awaitable[object]]

_spool: SourceSpool | None = None


def enabled() -> bool:
    return os.environ.get("VERDIFY_SOURCE_SPOOL_ENABLED") == "1"


def spool() -> SourceSpool:
    global _spool
    if _spool is None:
        state_dir = Path(os.environ.get("STATE_DIR", "/srv/verdify/state"))
        _spool = SourceSpool(state_dir / "spool" / "history-v1.sqlite", max_rows=MAX_ROWS)
    return _spool


def database_away(exc: BaseException) -> bool:
    """The connection failed, not the row. A row that the database refuses is an error now and would be one later."""
    return isinstance(
        exc,
        OSError  # TimeoutError and a refused connection
        | asyncpg.PostgresConnectionError
        | asyncpg.CannotConnectNowError
        | asyncpg.AdminShutdownError
        | asyncpg.CrashShutdownError
        | asyncpg.InterfaceError,
    ) and not isinstance(exc, ValueError)  # asyncpg's own DataError is an InterfaceError too


async def write(pool: asyncpg.Pool, kind: str, observed_at: datetime, payload: dict, store: Store) -> None:
    """Store the row now, or keep it on disk when the database is away."""

    async def now() -> None:
        async with pool.acquire() as conn:
            await store(conn, observed_at, payload)

    try:
        await within(DB_WAIT_S, now())
    except Exception as exc:
        if not enabled() or not database_away(exc):
            raise
        spool().put(kind, str(uuid4()), {"observed_at": observed_at.isoformat(), "payload": payload})
        log.warning("%s of %s waits on disk: %s", kind, observed_at.isoformat(), type(exc).__name__)


async def drain(pool: asyncpg.Pool, stores: Mapping[str, tuple[str | None, Store]]) -> int:
    """Store the oldest waiting rows. The first lost connection ends the pass, and the rest keeps its place.

    ``stores`` has, for each kind, the table to look in for the row's time (None: storing it twice does no harm).
    """
    if not enabled() or not spool().backlog()[0]:
        return 0

    async def oldest() -> int:
        stored = 0
        async with pool.acquire() as conn:
            for kind, identity, event in spool().rows()[:DRAIN_ROWS]:
                table, store = stores[kind]
                at = datetime.fromisoformat(event["observed_at"])
                try:
                    if table is None or not await conn.fetchval(
                        f"SELECT EXISTS (SELECT 1 FROM {table} WHERE ts = $1)", at
                    ):
                        await store(conn, at, event["payload"])
                        stored += 1
                except Exception as exc:
                    if database_away(exc):
                        raise
                    log.error("%s of %s dropped: %s", kind, event["observed_at"], type(exc).__name__)
                spool().acknowledge([identity])
        return stored

    stored = await within(DB_WAIT_S, oldest())
    log.info("%d waiting rows stored", stored)
    return stored
