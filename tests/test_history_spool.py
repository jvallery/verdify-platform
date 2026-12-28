"""Power samples, controller decisions and probe readings survive a database outage: each one once, at its own time."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ingestor"), str(ROOT)]
for key in ("DB_USER", "DB_PASSWORD", "DB_NAME"):
    os.environ.setdefault(key, "test")
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_PORT", "5432")

import history_spool  # noqa: E402
from shelly_energy import WRITE_FIELDS, store_sample  # noqa: E402
from shelly_modbus import unavailable_sample  # noqa: E402
from tasks import hydro  # noqa: E402

import ingestor  # noqa: E402

T0 = datetime(2026, 12, 26, 16, 0, 0, 123456, tzinfo=UTC)


class Database:
    """Keeps rows by table. ``away`` refuses connections; ``cut`` stores the row and then loses the connection."""

    def __init__(self):
        self.away = self.cut = self.silent = False
        self.rows: dict[str, list[tuple]] = {}

    def acquire(self):
        return self

    async def __aenter__(self):
        if self.away:
            raise ConnectionRefusedError
        return self

    async def __aexit__(self, *exc):
        if self.silent:
            await asyncio.Event().wait()  # as asyncpg does on a dead connection: whoever waits for this never returns

    def is_closed(self):
        return self.cut

    async def execute(self, sql, *args):
        if self.silent:
            await asyncio.Event().wait()
        table = next(t for t in ("energy", "climate_action_log", "climate") if f"v_runtime_{t}_write" in sql)
        self.rows.setdefault(table, []).append(args)
        if self.cut:
            raise asyncpg.ConnectionDoesNotExistError("connection was closed in the middle of operation")

    async def fetchval(self, sql, at=None):
        if "EXISTS" not in sql:
            return at  # the climate row of that minute
        table = sql.split("v_runtime_")[1].split("_write")[0]
        return any(at in args[:2] for args in self.rows.get(table, []))


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("VERDIFY_SOURCE_SPOOL_ENABLED", "1")
    monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(history_spool, "_spool", None)
    monkeypatch.setattr(ingestor, "_climate_event_spool", None)
    monkeypatch.setattr(ingestor.state, "system", {"climate_action": "DEHUM_VENT", "climate_priority_axis": "vpd"})
    return Database()


async def one_minute(db, minute):
    at = T0 + timedelta(minutes=minute)
    sample = unavailable_sample(at).model_copy(update={"ch0_power_w": 100.5, "ch0_source_ts": at})
    await history_spool.write(db, "energy", at, sample.model_dump(mode="json"), store_sample)
    assert await ingestor.write_climate_action_log(db, at) is True
    await history_spool.write(db, "hydro", at, {"hydro_ph": 6.1}, hydro.store_late)


def times(db, table, place):
    return [args[place] for args in db.rows.get(table, [])]


def minutes(*values):
    return [T0 + timedelta(minutes=value) for value in values]


def test_every_row_is_stored_once_at_its_own_time_also_after_a_restart(db, monkeypatch):
    async def play():
        await one_minute(db, 0)
        db.away = True
        await one_minute(db, 1)
        await one_minute(db, 2)
        with pytest.raises(ConnectionRefusedError):
            await ingestor._drain_history(db)
        history_spool.spool().close()
        monkeypatch.setattr(history_spool, "_spool", None)  # the ingestor starts again
        db.away = False
        await one_minute(db, 3)
        await ingestor._drain_history(db)
        await ingestor._drain_history(db)

    asyncio.run(play())
    assert sorted(times(db, "energy", 0)) == minutes(0, 1, 2, 3)
    assert sorted(times(db, "climate_action_log", 1)) == minutes(0, 1, 2, 3)
    assert sorted(times(db, "climate", 1)) == minutes(0, 1, 2, 3)
    assert history_spool.spool().backlog()[0] == 0
    waited = next(args for args in db.rows["energy"] if args[0] == minutes(1)[0])
    live = next(args for args in db.rows["energy"] if args[0] == minutes(0)[0])
    assert waited[WRITE_FIELDS.index("ch0_source_ts")] == minutes(1)[0]
    assert [type(value) for value in waited] == [type(value) for value in live]
    log = {args[1]: args for args in db.rows["climate_action_log"]}
    assert log[minutes(1)[0]][2:] == log[minutes(0)[0]][2:]
    assert json.loads(log[minutes(1)[0]][17])["climate_action"] == "DEHUM_VENT"


def test_a_commit_whose_answer_was_lost_is_not_stored_twice(db):
    async def play():
        db.cut = True
        await one_minute(db, 0)
        db.cut = False
        assert history_spool.spool().backlog()[0] == 3
        await ingestor._drain_history(db)

    asyncio.run(play())
    assert times(db, "energy", 0) == minutes(0) and times(db, "climate_action_log", 1) == minutes(0)
    assert history_spool.spool().backlog()[0] == 0


@pytest.mark.parametrize("disk_s", [0, 0.5], ids=["idle", "slow disk"])
def test_a_silent_database_holds_nobody_up(db, monkeypatch, own_time, disk_s):
    """The bound is on the wait for the database alone, not on the queue's own disk work after it."""
    monkeypatch.setattr(history_spool, "DB_WAIT_S", 0.01)
    db.silent = True
    asked, waits = [], []
    execute, spool = db.execute, history_spool.spool

    async def silent_execute(sql, *args):
        asked.append(own_time())
        await execute(sql, *args)

    def slow_spool():
        waits.append(own_time() - asked[-1])
        time.sleep(disk_s)
        return spool()

    monkeypatch.setattr(db, "execute", silent_execute)
    monkeypatch.setattr(history_spool, "spool", slow_spool)

    async def play():
        # Only ends a hang: a writer that waits for the dead connection to close would never come back.
        await asyncio.wait_for(asyncio.shield(asyncio.ensure_future(one_minute(db, 0))), 60)

    asyncio.run(play())
    assert len(waits) == len(asked) == 3
    assert max(waits) < 5  # the limit is 0.01 s here, and 10 s where the program would ignore it
    assert spool().backlog()[0] == 3


def test_a_row_the_database_refuses_is_no_outage_and_blocks_nothing(db):
    async def refuse(_conn, _at, _payload):
        raise asyncpg.CheckViolationError("bad row")

    async def play():
        with pytest.raises(asyncpg.CheckViolationError):
            await history_spool.write(db, "energy", T0, {}, refuse)
        assert history_spool.spool().backlog()[0] == 0
        db.away = True
        await one_minute(db, 0)
        db.away = False
        stores = {"energy": (None, refuse), "climate_action": (None, refuse), "hydro": (None, hydro.store_late)}
        assert await history_spool.drain(db, stores) == 1

    asyncio.run(play())
    assert history_spool.spool().backlog()[0] == 0


@pytest.mark.parametrize(
    "error",
    [
        asyncpg.ReadOnlySQLTransactionError("read-only"),
        asyncpg.LockNotAvailableError("lock timeout"),
        asyncpg.DiskFullError("no space"),
        asyncpg.UndefinedTableError("a migration is at work"),
        asyncpg.InsufficientPrivilegeError("a migration is at work"),
        asyncpg.InternalServerError("timescaledb: already loaded with a different version"),
        asyncpg.OutdatedSchemaCacheError("a migration changed a type"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_database_that_cannot_write_just_now_costs_no_row(db, error):
    async def refuse(_conn, _at, _payload):
        raise error

    async def play():
        await history_spool.write(db, "energy", T0, {}, refuse)
        await history_spool.write(db, "energy", T0 + timedelta(minutes=1), {}, refuse)
        assert history_spool.spool().backlog()[0] == 2
        with pytest.raises(type(error)):
            await history_spool.drain(db, {"energy": (None, refuse)})

    asyncio.run(play())
    assert history_spool.spool().backlog()[0] == 2


def test_a_long_queue_is_stored_in_several_short_passes(db, monkeypatch):
    clock = iter(range(100))
    monkeypatch.setattr(history_spool.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(history_spool, "DRAIN_S", 3)

    async def play():
        db.away = True
        for minute in range(4):
            await history_spool.write(db, "hydro", T0 + timedelta(minutes=minute), {"hydro_ph": 6.1}, hydro.store_late)
        db.away = False
        assert await history_spool.drain(db, {"hydro": (None, hydro.store_late)}) == 2
        assert await history_spool.drain(db, {"hydro": (None, hydro.store_late)}) == 2

    asyncio.run(play())
    assert times(db, "climate", 1) == minutes(0, 1, 2, 3)


def test_a_mistake_in_the_program_does_not_hold_up_the_rows_behind_it(db):
    async def wrong_call(_conn, _at, _payload):
        raise asyncpg.InterfaceError("the server expects 2 arguments for this query, 3 were passed")

    async def play():
        with pytest.raises(asyncpg.InterfaceError):
            await history_spool.write(db, "energy", T0, {}, wrong_call)
        assert history_spool.spool().backlog()[0] == 0
        history_spool.spool().put("a kind of another version", "1", {"observed_at": T0.isoformat(), "payload": {}})
        db.away = True
        await one_minute(db, 0)
        db.away = False
        stores = {"energy": (None, wrong_call), "climate_action": (None, wrong_call), "hydro": (None, hydro.store_late)}
        assert await history_spool.drain(db, stores) == 1

    asyncio.run(play())
    assert history_spool.spool().backlog()[0] == 0 and times(db, "climate", 1) == minutes(0)


def test_a_late_probe_reading_without_a_climate_row_is_named(monkeypatch, caplog):
    async def no_row(*_args):
        return False

    monkeypatch.setattr(hydro, "update_latest_climate_row", no_row)
    with caplog.at_level("WARNING"):
        asyncio.run(hydro.store_late(None, T0, {"hydro_ph": 6.1}))
    assert "dropped: no climate row" in caplog.text


def test_the_climate_rows_go_first(db, monkeypatch):
    class Waiting:
        def backlog(self):
            return 1, 10

    async def play():
        db.away = True
        await one_minute(db, 0)
        db.away = False
        monkeypatch.setattr(ingestor, "_climate_event_spool", Waiting())
        await ingestor._drain_history(db)

    asyncio.run(play())
    assert db.rows == {} and history_spool.spool().backlog()[0] == 3
    assert "c.ts <= $2" in ingestor._CLIMATE_ACTION_LOG_INSERT


def test_without_a_state_volume_the_error_is_raised_as_before(db, monkeypatch):
    monkeypatch.delenv("VERDIFY_SOURCE_SPOOL_ENABLED")
    db.away = True
    with pytest.raises(ConnectionRefusedError):
        asyncio.run(one_minute(db, 0))


def test_a_damaged_queue_file_is_put_aside_and_stops_nothing(db, tmp_path, caplog):
    folder = tmp_path / "state" / "spool"
    folder.mkdir(parents=True)
    (folder / "history-v1.sqlite").write_bytes(b"no database at all " * 100)

    async def play():
        ingestor._report_spool_health()
        db.away = True
        await one_minute(db, 0)
        assert history_spool.spool().backlog()[0] == 3

    asyncio.run(play())
    [aside] = folder.glob("history-v1.sqlite.damaged-*")
    assert aside.read_bytes().startswith(b"no database at all")
    assert "history queue unreadable" in caplog.text


def test_a_queue_that_cannot_be_opened_does_not_end_the_health_report(db, monkeypatch, caplog):
    def no_space():
        raise OSError("no space left on device")

    monkeypatch.setattr(history_spool, "spool", no_space)
    ingestor._report_spool_health()
    assert "ingestor_spool_health_failed queue=history" in caplog.text
