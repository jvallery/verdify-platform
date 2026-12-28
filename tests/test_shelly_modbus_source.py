"""Qualified same-response source conversion and read-only wire boundary; no device I/O."""

import asyncio
import errno
import importlib
import itertools
import json
import logging
import struct
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))
import shelly_energy
import shelly_modbus as energy

NOW = datetime(2026, 10, 20, 20, 0, tzinfo=UTC)
METER = "ab" * 6
PREFIX = f"sensor.shellyproem50_{METER}_energy_meter"
MAC = struct.unpack("<6H", METER.encode())


@pytest.fixture(autouse=True)
def fabricated_identity(monkeypatch):
    monkeypatch.setenv("VERDIFY_SHELLY_MAC", METER.upper())
    monkeypatch.setenv("VERDIFY_SHELLY_ENTITY_PREFIX", PREFIX)
    mac, prefix = shelly_energy.meter_identity()
    monkeypatch.setattr(energy, "EXPECTED_MAC", mac)
    monkeypatch.setattr(energy, "POWER_ENTITIES", tuple(f"{prefix}_{i}_power" for i in (0, 1)))


@pytest.mark.parametrize("mac,prefix", [("", PREFIX), ("invalid", PREFIX), (METER, ""), (METER, PREFIX + "_other")])
def test_incomplete_or_mismatched_configuration_cannot_qualify(monkeypatch, mac, prefix):
    monkeypatch.setenv("VERDIFY_SHELLY_MAC", mac)
    monkeypatch.setenv("VERDIFY_SHELLY_ENTITY_PREFIX", prefix)
    assert shelly_energy.meter_identity() == (None, None)


def block(a=0, b=-123.5, at=NOW):
    result = [0] * 40
    for index, power in enumerate([a, b]):
        offset = index * 20
        hi, lo = struct.unpack(">HH", struct.pack(">I", int(at.timestamp())))
        result[offset : offset + 2] = [lo, hi]
        hi, lo = struct.unpack(">HH", struct.pack(">f", power))
        result[offset + 7 : offset + 9] = [lo, hi]
    return result


def test_authentic_zero_advances_signed_values_and_revision_stays_separate():
    first = energy.build_sample(MAC, block(), NOW)
    later = NOW + timedelta(seconds=300)
    second = energy.build_sample(MAC, block(at=later), later, (first.ch0_source_ts, first.ch1_source_ts))
    assert (first.ch0_entity_id, first.ch1_entity_id) == (f"{PREFIX}_0_power", f"{PREFIX}_1_power")
    assert first.ch0_power_w == second.ch0_power_w == 0
    assert first.watts_total == second.watts_total == -123.5
    assert second.ch0_source_ts > first.ch0_source_ts
    assert second.measurement_revision == "shelly_modbus_source_v2"
    assert second.kwh_today is second.watts_heat is second.watts_fans is second.watts_other is None


@pytest.mark.parametrize(
    "age,quality",
    [(0, "ok"), (299, "ok"), (300, "stale"), (-0.9, "ok"), (-2, "ok"), (-2.1, "future"), (-3600, "future")],
)
def test_clock_boundaries(age, quality):
    sample = energy.build_sample(MAC, block(), NOW + timedelta(seconds=age))
    assert sample.ch0_quality == sample.ch1_quality == quality
    assert (sample.watts_total is not None) == (quality == "ok")


@pytest.mark.parametrize("invalid", ["identity", "truncated", "error", "nan", "infinity", "skew", "retrograde"])
def test_bad_source_cannot_become_usable(invalid):
    identity, registers, previous = MAC, block(), None
    if invalid == "identity":
        identity = (0,) * 6
    if invalid == "truncated":
        registers = registers[:-1]
    if invalid == "error":
        registers[2] = 1
    if invalid in ["nan", "infinity"]:
        registers = block(a=float("nan") if invalid == "nan" else float("inf"))
    if invalid == "skew":
        registers[20:22] = block(at=NOW - timedelta(seconds=6))[20:22]
    if invalid == "retrograde":
        previous = (NOW + timedelta(seconds=1), NOW)
    sample = energy.build_sample(identity, registers, NOW, previous)
    assert sample.watts_total is None
    assert sample.ch0_quality != "ok" or sample.ch1_quality != "ok"


def test_unavailable_never_refreshes_an_old_source_clock():
    sample = energy.unavailable_sample(NOW)
    assert sample.ch0_source_ts is sample.ch1_source_ts is sample.watts_total is None
    assert sample.ch0_quality == sample.ch1_quality == "unavailable"


class Connection:
    def __init__(self, data):
        self.data, self.requests = data, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, timeout):
        assert 0 < timeout <= 3

    def getpeername(self):
        return ("192.0.2.50", 502)

    def sendall(self, payload):
        self.requests.append(payload)

    def recv(self, size):
        out, self.data = self.data[: min(size, 3)], self.data[min(size, 3) :]
        return out


def response(transaction, words, unit=1, function=4):
    body = bytes([function, len(words) * 2]) + struct.pack(">" + "H" * len(words), *words)
    return struct.pack(">HHHB", transaction, 0, len(body) + 1, unit) + body


def test_wire_only_emits_the_two_qualified_function_four_reads():
    connection = Connection(response(1, MAC) + response(2, block()))
    with patch("socket.create_connection", return_value=connection):
        identity, registers, peer = energy.read_registers("fixture.invalid")
    assert identity == MAC and tuple(block()) == registers
    assert peer == "192.0.2.50"
    assert [struct.unpack(">HHHBBHH", x) for x in connection.requests] == [
        (1, 0, 6, 1, 4, 0, 6),
        (2, 0, 6, 1, 4, 2000, 40),
    ]


@pytest.mark.parametrize("payload", [b"", response(2, MAC), response(1, MAC, unit=2), response(1, MAC, function=3)])
def test_wrong_or_incomplete_wire_response_fails_closed(payload):
    connection = Connection(payload)
    with patch("socket.create_connection", return_value=connection), pytest.raises(ValueError):
        energy.read_registers("fixture.invalid")


def test_unqualified_register_range_cannot_be_requested():
    connection = Connection(b"")
    with pytest.raises(ValueError):
        energy._read_input(connection, 1, 100, 1)
    assert not connection.requests


def events(caplog):
    return [
        json.loads(record.getMessage().split("shelly_modbus_attempt ", 1)[1])
        for record in caplog.records
        if record.name == "ingestor.shelly"
    ]


@pytest.fixture
def attempt_log(monkeypatch, caplog):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(energy, "datetime", Clock)
    monkeypatch.setattr(energy, "_attempt_sequence", itertools.count(1))
    caplog.set_level(logging.INFO, logger="ingestor.shelly")
    return caplog


def test_attempt_binds_exact_socket_target_port_reader_and_peer(attempt_log):
    connection = Connection(response(1, MAC) + response(2, block()))
    with patch("socket.create_connection", return_value=connection) as connect:
        sample = energy.observe_sample("meter.example", "test/reader", "reader-pod", port=1502)
    connect.assert_called_once_with(("meter.example", 1502), timeout=3)
    (event,) = events(attempt_log)
    assert event == {
        "event": "shelly_modbus_attempt",
        "schema_version": 1,
        "measurement_revision": energy.REVISION,
        "reader": "test/reader",
        "reader_instance": "reader-pod",
        "reader_epoch": energy._reader_epoch,
        "reader_started_at": energy._reader_started_at,
        "attempt_sequence": 1,
        "target": "meter.example",
        "port": 1502,
        "peer_address": "192.0.2.50",
        "identity_validated": True,
        "observed_at": sample.ts.isoformat(),
        "ch0_source_ts": NOW.isoformat(),
        "ch1_source_ts": NOW.isoformat(),
        "ch0_quality": "ok",
        "ch1_quality": "ok",
        "failure_class": None,
    }


@pytest.mark.parametrize(
    "failure,expected",
    [
        (TimeoutError("never publish this"), "timeout"),
        (ConnectionRefusedError("never publish this"), "refused"),
        (OSError(errno.EHOSTUNREACH, "never publish this"), "unreachable"),
        (ValueError("never publish this"), "bad_response"),
    ],
)
def test_success_failure_recovery_invalidates_last_good(attempt_log, failure, expected):
    with patch.object(
        energy,
        "read_registers",
        side_effect=[
            (MAC, block(), "192.0.2.50"),
            failure,
            (MAC, block(), "192.0.2.50"),
        ],
    ):
        samples = [energy.observe_sample("meter.example", "test/reader", "pod") for _ in range(3)]
    first, failed, recovered = events(attempt_log)
    assert [e["attempt_sequence"] for e in (first, failed, recovered)] == [1, 2, 3]
    assert first["reader_epoch"] == failed["reader_epoch"] == recovered["reader_epoch"]
    assert first["failure_class"] is recovered["failure_class"] is None
    assert failed["failure_class"] == expected
    assert failed["ch0_source_ts"] is failed["ch1_source_ts"] is None
    assert failed["ch0_quality"] == failed["ch1_quality"] == "unavailable"
    assert samples[1].watts_total is None
    assert "never publish this" not in attempt_log.text


def test_unconfigured_host_is_an_explicit_result_without_connection(attempt_log):
    with patch("socket.create_connection") as connect:
        energy.observe_sample(None, "test/reader", "pod")
    connect.assert_not_called()
    (event,) = events(attempt_log)
    assert event["target"] is None and event["port"] == 502
    assert event["failure_class"] == "unconfigured"


@pytest.mark.parametrize(
    "identity,registers,failure",
    [
        ((0,) * 6, block(), "wrong_identity"),
        (MAC, block(at=NOW - timedelta(seconds=301)), "quality"),
    ],
)
def test_identity_and_quality_failures_emit(attempt_log, identity, registers, failure):
    with patch.object(energy, "read_registers", return_value=(identity, registers, "192.0.2.50")):
        energy.observe_sample("meter.example", "test/reader", "pod")
    (event,) = events(attempt_log)
    assert event["failure_class"] == failure
    assert event["identity_validated"] == (failure == "quality")


def test_repeated_read_preserves_both_raw_clocks_including_tolerated_future(attempt_log):
    registers = block(at=NOW + timedelta(seconds=1))
    registers[20:22] = block(at=NOW - timedelta(seconds=1))[20:22]
    with patch.object(energy, "read_registers", return_value=(MAC, registers, "192.0.2.50")):
        for _ in range(2):
            energy.observe_sample("meter.example", "test/reader", "pod")
    first, second = events(attempt_log)
    assert first["ch0_source_ts"] == second["ch0_source_ts"] == (NOW + timedelta(seconds=1)).isoformat()
    assert first["ch1_source_ts"] == second["ch1_source_ts"] == (NOW - timedelta(seconds=1)).isoformat()
    assert first["ch0_quality"] == first["ch1_quality"] == "ok"


def test_unexpected_exception_emits_before_propagating(attempt_log):
    with patch.object(energy, "read_registers", side_effect=RuntimeError("private detail")):
        with pytest.raises(RuntimeError):
            energy.observe_sample("meter.example", "test/reader", "pod")
    (event,) = events(attempt_log)
    assert event["failure_class"] == "internal"
    assert event["ch0_quality"] == "unavailable"
    assert "private detail" not in attempt_log.text


def test_logging_or_serialization_failure_cannot_stop_row(attempt_log):
    with patch.object(energy, "read_registers", return_value=(MAC, block(), "192.0.2.50")):
        with patch.object(energy._log, "info", side_effect=RuntimeError):
            assert energy.observe_sample("meter.example", "test/reader", "pod").watts_total == -123.5
        assert energy.observe_sample("meter.example", object(), "pod").watts_total == -123.5


def test_missing_peer_metadata_does_not_discard_a_read(attempt_log):
    connection = Connection(response(1, MAC) + response(2, block()))
    with patch("socket.create_connection", return_value=connection):
        with patch.object(connection, "getpeername", side_effect=OSError):
            sample = energy.observe_sample("meter.example", "test/reader", "pod")
    assert sample.watts_total == -123.5
    (event,) = events(attempt_log)
    assert event["peer_address"] is None and event["identity_validated"]


def test_restart_has_distinct_epoch_even_with_repeated_sequence_and_source(attempt_log, monkeypatch):
    monkeypatch.setattr(energy, "_reader_started_at", NOW.isoformat())
    with patch.object(energy, "read_registers", return_value=(MAC, block(), "192.0.2.50")):
        energy.observe_sample("meter.example", "test/reader", "pod")
        # Simulate a new process in the same pod: sequence and source may repeat,
        # but its epoch cannot be confused with delayed logs from the old process.
        monkeypatch.setattr(energy, "_reader_epoch", "00000000-0000-4000-8000-000000000001")
        monkeypatch.setattr(energy, "_reader_started_at", (NOW + timedelta(seconds=300)).isoformat())
        monkeypatch.setattr(energy, "_attempt_sequence", itertools.count(1))
        energy.observe_sample("meter.example", "test/reader", "pod")
    old, new = events(attempt_log)
    assert old["attempt_sequence"] == new["attempt_sequence"] == 1
    assert old["ch0_source_ts"] == new["ch0_source_ts"]
    assert old["reader_epoch"] != new["reader_epoch"]
    assert old["reader_started_at"] < new["reader_started_at"]


@pytest.fixture
def ha_task(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "ingestor"))
    for key in ("DB_USER", "DB_PASSWORD", "DB_NAME"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("DB_HOST", "localhost")
    module = importlib.import_module("tasks.ha")
    monkeypatch.setattr(module, "observe_sample", energy.observe_sample)
    monkeypatch.setattr(module, "_shelly_previous_sources", (None, None))
    monkeypatch.setenv("VERDIFY_SHELLY_MODBUS_HOST", "meter.example")
    monkeypatch.setenv("VERDIFY_SHELLY_READER_ID", "test/reader")
    monkeypatch.setenv("POD_NAME", "reader-pod")
    return module


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("persistence", ["spool", "database"])
async def test_event_precedes_blocked_and_failed_persistence(ha_task, attempt_log, monkeypatch, failure, persistence):
    entered, release = asyncio.Event(), asyncio.Event()

    async def database(*args):
        assert len(events(attempt_log)) == 1
        entered.set()
        await release.wait()
        raise RuntimeError("database unavailable")

    async def spool(pool, table, ts, payload, writer):
        assert len(events(attempt_log)) == 1
        if persistence == "database":
            await writer(pool, payload)
        entered.set()
        await release.wait()
        raise RuntimeError("spool unavailable")

    monkeypatch.setattr(ha_task.history_spool, "write", spool)
    monkeypatch.setattr(ha_task, "store_sample", database)
    with patch.object(
        energy,
        "read_registers",
        side_effect=TimeoutError if failure else None,
        return_value=(MAC, block(), "192.0.2.50"),
    ):
        task = asyncio.create_task(ha_task.shelly_sync(object()))
        await asyncio.wait_for(entered.wait(), 3)
        assert not task.done() and len(events(attempt_log)) == 1
        release.set()
        with pytest.raises(RuntimeError, match=persistence):
            await task
    assert len(events(attempt_log)) == 1


@pytest.mark.asyncio
async def test_runtime_snapshot_and_cancellation_of_running_attempt(ha_task, attempt_log, monkeypatch):
    started, release = threading.Event(), threading.Event()
    completed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def connect(endpoint, timeout):
        assert endpoint == ("meter.example", 502)
        started.set()
        assert release.wait(3)
        return Connection(response(1, MAC) + response(2, block()))

    original_log = energy._log.info

    def logged(*args):
        original_log(*args)
        loop.call_soon_threadsafe(completed.set)

    monkeypatch.setattr(energy._log, "info", logged)
    with patch("socket.create_connection", side_effect=connect):
        task = asyncio.create_task(ha_task.shelly_sync(object()))
        assert await asyncio.to_thread(started.wait, 3)
        monkeypatch.setenv("VERDIFY_SHELLY_MODBUS_HOST", "other.example")
        monkeypatch.setenv("VERDIFY_SHELLY_READER_ID", "other/reader")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await asyncio.wait_for(completed.wait(), 3)
    (event,) = events(attempt_log)
    assert event["target"] == "meter.example" and event["reader"] == "test/reader"
    assert event["reader_instance"] == "reader-pod"
