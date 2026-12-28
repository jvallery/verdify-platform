"""Climate durable acceptance and exact-identity replay, without live services."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))
for key, value in {
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "test",
}.items():
    os.environ.setdefault(key, value)
import ingestor  # noqa: E402


class Pool:
    def __init__(self, *, fail=False, cancel=False):
        self.fail, self.cancel = fail, cancel
        self.events = {}
        self.calls = []

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def fetchval(self, query, *args):
        self.calls.append(args)
        if self.cancel:
            raise asyncio.CancelledError
        if self.fail:
            raise OSError("injected DB unavailable")
        if args[0] in self.events:
            assert self.events[args[0]] == args
            return False
        self.events[args[0]] = args
        return True


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("VERDIFY_CLIMATE_EVENT_SPOOL_ENABLED", "1")
    monkeypatch.setattr(ingestor, "STATE_DIR", tmp_path)
    monkeypatch.setattr(ingestor, "CLIMATE_SPOOL_PATH", tmp_path / "legacy.jsonl")
    monkeypatch.setattr(ingestor, "_climate_event_spool", None)
    monkeypatch.setattr(ingestor, "state", ingestor.State())
    monkeypatch.setattr(ingestor.shared, "transport_generation", 7)
    monkeypatch.setattr(ingestor, "_fanout_publish", lambda *args: None)
    yield
    if ingestor._climate_event_spool is not None:
        ingestor._climate_event_spool.close()


def test_clear_only_after_fsync_acceptance_and_replay_preserves_identity():
    ts = datetime(2000, 1, 1, tzinfo=UTC)
    ingestor.state.climate["temp_avg"] = 72
    asyncio.run(ingestor.write_climate(Pool(fail=True), ts))
    assert ingestor.state.climate == {}
    original = ingestor._get_climate_event_spool().rows()
    assert len(original) == 1
    ingestor._climate_event_spool.close()
    ingestor._climate_event_spool = None
    ingestor.state.climate_latest.clear()
    ingestor.shared.transport_generation = 99
    pool = Pool()
    asyncio.run(ingestor.write_climate(pool, datetime(2001, 1, 1, tzinfo=UTC)))
    assert pool.calls[0][0] == original[0][1]
    assert pool.calls[0][1] == ts
    assert pool.calls[0][4] == 7
    assert ingestor._get_climate_event_spool().rows() == []
    assert ingestor.state.cfg_readback == {}


def test_disk_full_acceptance_keeps_fresh_and_oldest(monkeypatch):
    monkeypatch.setattr(ingestor, "CLIMATE_SPOOL_MAX_ROWS", 1)
    ts = datetime(2000, 1, 1, tzinfo=UTC)
    ingestor.state.climate["temp_avg"] = 72
    asyncio.run(ingestor.write_climate(Pool(fail=True), ts))
    original = ingestor._get_climate_event_spool().rows()
    ingestor.state.climate["temp_avg"] = 73
    with pytest.raises(OSError, match="capacity"):
        asyncio.run(ingestor.write_climate(Pool(fail=True), datetime(2000, 1, 2, tzinfo=UTC)))
    assert ingestor.state.climate == {"temp_avg": 73}
    assert ingestor._get_climate_event_spool().rows() == original


def test_unknown_commit_retries_same_uuid_and_fans_out_once(monkeypatch):
    ts = datetime(2000, 1, 1, tzinfo=UTC)
    ingestor.state.climate["temp_avg"] = 72
    spool = ingestor._get_climate_event_spool()
    real_ack = spool.acknowledge
    monkeypatch.setattr(spool, "acknowledge", lambda _: (_ for _ in ()).throw(OSError("ack interrupted")))
    published = []
    monkeypatch.setattr(ingestor, "_fanout_publish", lambda *args: published.append(args))
    pool = Pool()
    asyncio.run(ingestor.write_climate(pool, ts))
    assert len(pool.events) == 1
    assert len(spool.rows()) == 1
    assert published == []
    monkeypatch.setattr(spool, "acknowledge", real_ack)
    asyncio.run(ingestor._drain_climate_event_spool(pool))
    assert pool.calls[0] == pool.calls[1]
    assert spool.rows() == []
    # Fanout is best-effort, not exactly-once. Unknown commits do not fanout
    # a duplicate or reconstruct confirmation from a replayed climate row.
    assert published == []


def test_cancelled_db_write_retains_event_for_restart():
    ingestor.state.climate["temp_avg"] = 72
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ingestor.write_climate(Pool(cancel=True), datetime(2000, 1, 1, tzinfo=UTC)))
    assert len(ingestor._get_climate_event_spool().rows()) == 1


def test_fifo_replay_and_original_callback_provenance():
    pool = Pool(fail=True)
    for day in (1, 2):
        ingestor.state.climate["temp_avg"] = 70 + day
        ingestor.state.climate_provenance["temp_avg"] = {
            "received_at": f"2000-01-0{day}T00:00:00Z",
            "connection_generation": day,
            "runtime_instance_id": "original",
        }
        asyncio.run(ingestor.write_climate(pool, datetime(2000, 1, day, tzinfo=UTC)))
    original = ingestor._get_climate_event_spool().rows()
    pool = Pool()
    asyncio.run(ingestor._drain_climate_event_spool(pool))
    assert [call[0] for call in pool.calls] == [row[1] for row in original]
    assert '"connection_generation": 1' in pool.calls[0][6]
    assert '"connection_generation": 2' in pool.calls[1][6]


def test_a_soil_probe_out_of_the_soil_is_stored_as_null():
    """#2118 G: such a probe reports 0 % and the temperature of the air. The other probe keeps its values."""
    pool = Pool()
    south = ("south_1_soil_moisture____", "south_1_soil_temp___f_", "south_1_soil_ec___s_cm_", "south_wall_soil_ph")
    west = {"west_soil_moisture____": 100.0, "west_wall_soil_ec": 0.0}
    for minute, values in enumerate([(39.1, 60.1, 24.0, 3.1), (0.0, 65.3, 0.0, 7.0), (38.9, 60.4, 25.0, 3.1)]):
        for sensor, value in {**dict(zip(south, values, strict=True)), **west}.items():
            assert ingestor._record_climate_sensor(sensor, value)
        asyncio.run(ingestor.write_climate(pool, datetime(2026, 12, 23, 12, minute, tzinfo=UTC)))
    rows = [json.loads(call[5]) for call in pool.calls]
    columns = ("soil_moisture_south_1", "soil_temp_south_1", "soil_ec_south_1", "soil_ph_south_1")
    assert [tuple(row[column] for column in columns) for row in rows] == [
        (39.1, 60.1, 24.0, 3.1),
        (None, None, None, None),
        (38.9, 60.4, 25.0, 3.1),
    ]
    assert all((row["soil_moisture_west"], row["soil_ec_west"]) == (100.0, 0.0) for row in rows)


def test_invalid_humidity_loses_only_its_column_and_recovers(caplog):
    pool = Pool()
    for minute, humidity in enumerate((101, 65)):
        ingestor.state.climate.update(rh_avg=humidity, temp_avg=72, vpd_avg=1.2)
        asyncio.run(ingestor.write_climate(pool, datetime(2000, 1, 1, 0, minute, tzinfo=UTC)))
    rows = [json.loads(call[5]) for call in pool.calls]
    assert rows == [
        {"rh_avg": None, "temp_avg": 72, "vpd_avg": 1.2},
        {"rh_avg": 65, "temp_avg": 72, "vpd_avg": 1.2},
    ]
    assert "climate field invalid; stored null column=rh_avg" in caplog.text
    assert "row failed schema validation" not in caplog.text


def test_multiple_invalid_columns_leave_valid_columns_and_envelope_checked():
    ingestor.state.climate.update(rh_avg=101, hydro_ph=-1, temp_avg=72)
    assert ingestor._fresh_climate_sample(datetime(2000, 1, 1, tzinfo=UTC)) == {
        "rh_avg": None,
        "hydro_ph": None,
        "temp_avg": 72,
    }
    assert ingestor._fresh_climate_sample(datetime(2000, 1, 1)) is None


def test_climate_permanent_failure_quarantines_only_bad_record_after_three_attempts(caplog):
    import asyncpg

    for day in (1, 2):
        ingestor._accept_climate_event(datetime(2000, 1, day, tzinfo=UTC), {"temp_avg": 70 + day})
    spool = ingestor._get_climate_event_spool()
    original = spool.rows()

    class RejectFirst(Pool):
        async def fetchval(self, query, *args):
            if args[0] == original[0][1]:
                self.calls.append(args)
                raise asyncpg.CheckViolationError("injected permanent rejection")
            return await super().fetchval(query, *args)

    pool = RejectFirst()
    for _ in range(2):
        with pytest.raises(asyncpg.CheckViolationError):
            asyncio.run(ingestor._drain_climate_event_spool(pool))
        assert spool.rows() == original
    asyncio.run(ingestor._drain_climate_event_spool(pool))
    assert spool.rows() == []
    assert list(pool.events) == [original[1][1]]
    assert "ingestor_spool_quarantined" in caplog.text


def test_climate_transient_failure_keeps_fifo_across_restart():
    import asyncpg

    for day in (1, 2):
        ingestor._accept_climate_event(datetime(2000, 1, day, tzinfo=UTC), {"temp_avg": 70 + day})
    original = ingestor._get_climate_event_spool().rows()

    class Transient(Pool):
        async def fetchval(self, query, *args):
            self.calls.append(args)
            raise asyncpg.InsufficientPrivilegeError("injected release failure")

    pool = Transient()
    for _ in range(4):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            asyncio.run(ingestor._drain_climate_event_spool(pool))
    assert [call[0] for call in pool.calls] == [original[0][1]] * 4
    ingestor._climate_event_spool.close()
    ingestor._climate_event_spool = None
    assert ingestor._get_climate_event_spool().rows() == original
    recovered = Pool()
    asyncio.run(ingestor._drain_climate_event_spool(recovered))
    assert list(recovered.events) == [row[1] for row in original]


def test_climate_restart_between_quarantine_and_ack_preserves_both_records(monkeypatch):
    import asyncpg

    for day in (1, 2):
        ingestor._accept_climate_event(datetime(2000, 1, day, tzinfo=UTC), {"temp_avg": 70 + day})
    spool = ingestor._get_climate_event_spool()
    original = spool.rows()

    class RejectFirst(Pool):
        async def fetchval(self, query, *args):
            if args[0] == original[0][1]:
                raise asyncpg.NumericValueOutOfRangeError("injected permanent rejection")
            return await super().fetchval(query, *args)

    for _ in range(2):
        with pytest.raises(asyncpg.NumericValueOutOfRangeError):
            asyncio.run(ingestor._drain_climate_event_spool(RejectFirst()))
    monkeypatch.setattr(spool, "acknowledge", lambda _: (_ for _ in ()).throw(OSError("ack interrupted")))
    with pytest.raises(OSError):
        asyncio.run(ingestor._drain_climate_event_spool(RejectFirst()))
    spool.close()
    ingestor._climate_event_spool = None
    recovered = Pool()
    asyncio.run(ingestor._drain_climate_event_spool(recovered))
    assert list(recovered.events) == [original[1][1]]
    assert ingestor._get_climate_event_spool().rows() == []


def test_legacy_jsonl_is_preserved_and_blocks_activation(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.jsonl"
    legacy.write_text('{"ts":"2000-01-01T00:00:00Z","temp_avg":72}\n')
    with pytest.raises(RuntimeError, match="lacks event identities"):
        ingestor._get_climate_event_spool()
    assert legacy.read_text() == '{"ts":"2000-01-01T00:00:00Z","temp_avg":72}\n'


def test_periodic_health_reports_stopped_backlog_and_failure_without_payload(caplog, monkeypatch):
    import logging

    monkeypatch.setattr(ingestor, "CLIMATE_SPOOL_MAX_ROWS", 1)
    monkeypatch.setattr(ingestor, "_source_spool", None)
    monkeypatch.setattr(ingestor, "_observation_spool", None)
    ingestor.state.climate["temp_avg"] = 72
    asyncio.run(ingestor.write_climate(Pool(fail=True), datetime(2000, 1, 1, tzinfo=UTC)))
    # No new acceptance is needed for the periodic warning to fire.
    caplog.clear()
    with caplog.at_level(logging.INFO):
        ingestor._report_spool_health()
    report = json.loads(next(r.message.split("ingestor_spool_health ", 1)[1] for r in caplog.records))
    assert report["queue"] == "climate" and report["backlog_high"] and report["rows"] == 1
    assert "temp_avg" not in str(report)
    asyncio.run(ingestor._drain_climate_event_spool(Pool()))
    caplog.clear()
    with caplog.at_level(logging.INFO):
        ingestor._report_spool_health()
    assert '"backlog_high": false' in caplog.text
    monkeypatch.setattr(ingestor._climate_event_spool, "health", lambda: (_ for _ in ()).throw(OSError("failure")))
    ingestor._report_spool_health()
    assert "ingestor_spool_health_failed queue=climate reason=OSError" in caplog.text


@pytest.mark.parametrize("spool_enabled", ["1", "0"])
def test_no_row_of_copies_after_the_controller_falls_silent(monkeypatch, spool_enabled):
    """#1775: an empty fresh buffer writes no row, even with a last-known cache; the spools still drain."""
    monkeypatch.setenv("VERDIFY_CLIMATE_EVENT_SPOOL_ENABLED", spool_enabled)
    ingestor.state.climate_latest["temp_avg"] = (63.14, datetime(2000, 1, 1, 0, 0, tzinfo=UTC))
    drained = []

    async def drain(_pool):
        drained.append(True)

    async def insert(_pool, row):
        raise AssertionError(f"a carry-only row was written: {row}")

    monkeypatch.setattr(ingestor, "_drain_climate_event_spool", drain)
    monkeypatch.setattr(ingestor, "_insert_climate_row", insert)
    asyncio.run(ingestor.write_climate(Pool(), datetime(2000, 1, 1, 0, 1, tzinfo=UTC)))
    assert drained == ([True] if spool_enabled == "1" else [])
    assert ingestor._get_climate_event_spool().rows() == []
    assert ingestor.state.climate_latest["temp_avg"][0] == 63.14


def test_a_fresh_value_still_carries_the_other_sensors(monkeypatch):
    """While connected, on-change sensors keep their last value inside the 600 s window (unchanged)."""
    monkeypatch.setenv("VERDIFY_CLIMATE_EVENT_SPOOL_ENABLED", "0")
    ingestor.state.climate_latest["rh_avg"] = (60.4, datetime(2000, 1, 1, 0, 0, tzinfo=UTC))
    ingestor.state.climate_latest["temp_case"] = (70.0, datetime(1999, 12, 31, 23, 40, tzinfo=UTC))
    ingestor.state.climate["temp_avg"] = 63.1
    written = []

    async def insert(_pool, row):
        written.append(row)

    async def nothing(_pool):
        return None

    monkeypatch.setattr(ingestor, "_insert_climate_row", insert)
    monkeypatch.setattr(ingestor, "_drain_climate_spool", nothing)
    ts = datetime(2000, 1, 1, 0, 1, tzinfo=UTC)
    asyncio.run(ingestor.write_climate(Pool(), ts))
    assert written == [{"ts": ts, "rh_avg": 60.4, "temp_avg": 63.1}]
    assert ingestor.state.climate == {}


@pytest.mark.asyncio
async def test_due_samples_reach_sqlite_during_two_blocked_database_operations(monkeypatch):
    """Neither an unrelated SQL wait nor a blocked climate replay delays local sampling."""
    from datetime import timedelta

    start = datetime(2000, 1, 1, tzinfo=UTC)
    now = start

    class Clock(datetime):
        @classmethod
        def now(cls, _tz=None):
            return now

    active_observation = asyncio.Event()
    active_replay = asyncio.Event()
    release_replay = asyncio.Event()
    stored = asyncio.Queue()
    spool = ingestor._get_climate_event_spool()
    original_put = spool.put

    def put(kind, identity, payload):
        original_put(kind, identity, payload)
        stored.put_nowait(identity)

    class BlockedPool(Pool):
        async def fetchval(self, query, *args):
            active_replay.set()
            await release_replay.wait()
            return await super().fetchval(query, *args)

    async def hold_observation(_pool):
        active_observation.set()
        await asyncio.Event().wait()

    real_sleep = asyncio.sleep

    async def next_tick(_delay):
        # Yield to both SQL clients. Source time advances only as each local sample is accepted.
        await real_sleep(0.001)

    monkeypatch.setattr(ingestor, "datetime", Clock)
    monkeypatch.setattr(asyncio, "sleep", next_tick)
    monkeypatch.setattr(ingestor, "_drain_observations", hold_observation)
    monkeypatch.setattr(ingestor, "_report_spool_health", lambda: None)
    monkeypatch.setattr(spool, "put", put)
    monkeypatch.setenv("VERDIFY_OBSERVATION_SPOOL_ENABLED", "1")

    pool = BlockedPool()
    worker = asyncio.create_task(ingestor.flush_loop(pool))
    try:
        async with asyncio.timeout(60):
            await active_observation.wait()
            sample_ids = []
            sample_times = []
            for minute in range(1, 6):
                now = start + timedelta(minutes=minute)
                assert ingestor._record_climate_sensor("avg_temp___f_", 60 + minute)
                sample_ids.append(await stored.get())
                sample_times.append(now.isoformat())
                await active_replay.wait()

            accepted = spool.rows()
            assert [identity for _, identity, _ in accepted] == sample_ids
            assert [event["row"]["temp_avg"] for _, _, event in accepted] == [61, 62, 63, 64, 65]
            assert [event["row"]["ts"] for _, _, event in accepted] == sample_times
            assert [event["sample_provenance"]["temp_avg"]["received_at"] for _, _, event in accepted] == sample_times

            release_replay.set()
            while spool.rows():
                await real_sleep(0)
            assert list(pool.events) == sample_ids
            assert stored.empty()
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
