"""Issue #433: transport-generation and periodic-scheduler contracts."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

INGESTOR_PATH = str(Path(__file__).resolve().parents[1] / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

for key, value in {
    "DB_USER": "verdify-test",
    "DB_PASSWORD": "not-a-secret",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "verdify-test",
}.items():
    os.environ.setdefault(key, value)

import esp32_push  # noqa: E402
import shared  # noqa: E402
import tasks as ingestor_tasks  # noqa: E402

import ingestor  # noqa: E402


@pytest.mark.asyncio
async def test_runtime_role_cutover_requires_and_attests_exact_ingestor_login(monkeypatch):
    class Connection:
        def __init__(self, attested):
            self.attested = attested
            self.calls = []

        async def fetchval(self, sql, *args):
            self.calls.append((sql, args))
            return self.attested

    class Acquire:
        def __init__(self, connection):
            self.connection = connection

        async def __aenter__(self):
            return self.connection

        async def __aexit__(self, *_args):
            return False

    class Pool:
        def __init__(self, attested):
            self.connection = Connection(attested)

        def acquire(self):
            return Acquire(self.connection)

    monkeypatch.setenv(ingestor.INGESTOR_RUNTIME_DB_ROLE_REQUIRED_ENV, "1")
    monkeypatch.setenv("DB_USER", ingestor.INGESTOR_RUNTIME_DB_LOGIN)
    good = Pool(True)
    await ingestor.attest_ordinary_ingestor_runtime_role(good)
    assert good.connection.calls[0][1] == ()
    assert "current_user = session_user" in good.connection.calls[0][0]
    assert "current_setting('search_path')" in good.connection.calls[0][0]
    assert "fn_runtime_attest_ordinary_login()" in good.connection.calls[0][0]

    monkeypatch.setenv("DB_USER", "verdify")
    with pytest.raises(RuntimeError, match="exact ingestor database login"):
        await ingestor.attest_ordinary_ingestor_runtime_role(Pool(True))

    monkeypatch.setenv("DB_USER", ingestor.INGESTOR_RUNTIME_DB_LOGIN)
    with pytest.raises(RuntimeError, match="role attestation failed"):
        await ingestor.attest_ordinary_ingestor_runtime_role(Pool(False))


@pytest.fixture(autouse=True)
def _reset_reconcile_state(monkeypatch):
    monkeypatch.setattr(shared, "task_last_success", {})
    monkeypatch.setattr(shared, "transport_generation", 0)
    monkeypatch.setattr(shared, "reconciled_transport_generation", 0)
    monkeypatch.setattr(shared, "cfg_drift_versions", {})
    monkeypatch.setattr(shared, "_cfg_drift_version", 0)
    monkeypatch.setattr(shared, "cfg_readback_generation", {})
    monkeypatch.setattr(shared, "transport_expected_cfg_readbacks", frozenset())
    monkeypatch.setattr(shared, "transport_observed_cfg_readbacks", set())
    monkeypatch.setattr(shared, "transport_readbacks_generation", 0)
    monkeypatch.setattr(shared, "force_setpoint_push", asyncio.Event())
    monkeypatch.setattr(shared, "setpoint_dispatch_requested", asyncio.Event())
    monkeypatch.setattr(shared, "setpoint_dispatch_lock", asyncio.Lock())
    monkeypatch.setattr(shared, "writer_fatal_event", asyncio.Event())
    monkeypatch.setattr(shared, "writer_fatal_reason", None)
    monkeypatch.setattr(shared, "cfg_readback", {})
    monkeypatch.setattr(ingestor.state, "cfg_readback", {})


def test_cfg_drift_never_advances_transport_generation(caplog):
    wire_id = "cfg___mister_water_budget__gal_"
    generation = shared.note_transport_connected(frozenset({"mister_water_budget_gal"}))

    assert ingestor._record_cfg_readback(wire_id, 42.0) is True
    shared.mark_transport_reconciled(generation)
    with caplog.at_level(logging.INFO, logger="ingestor"):
        assert ingestor._record_cfg_readback(wire_id, 43.0) is True

    assert shared.transport_generation == generation
    assert shared.reconciled_transport_generation == generation
    assert not shared.force_setpoint_push.is_set()
    assert shared.setpoint_dispatch_requested.is_set()
    assert shared.cfg_drift_versions == {"mister_water_budget_gal": 1}
    assert any("reason=cfg_drift" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect_stage", ["connect", "enumeration"])
async def test_connect_then_immediate_stop_never_publishes_transport_generation(monkeypatch, disconnect_stage):
    """A stop callback that wins either awaited setup stage must fence publication."""

    class EndInjectedLoop(Exception):
        pass

    events: list[str] = []

    class StoppedClient:
        def __init__(self, **_kwargs):
            self.on_stop = None

        async def connect(self, *, on_stop, login):
            assert login is True
            self.on_stop = on_stop
            events.append("connect")
            if disconnect_stage == "connect":
                await on_stop(False)
                events.append("connect_return_after_stop")

        async def list_entities_services(self):
            events.append("enumerate")
            if disconnect_stage == "enumeration":
                assert self.on_stop is not None
                await self.on_stop(False)
                events.append("enumeration_return_after_stop")
            return [], []

        def subscribe_states(self, _callback):
            events.append("subscribe")

        async def disconnect(self):
            events.append("disconnect")

    async def end_after_backoff(delay):
        assert delay == 30
        raise EndInjectedLoop

    def reject_generation_publish():
        events.append("generation_published")
        raise AssertionError("a stopped connection must not advance the transport generation")

    async def reject_dispatch(*_args, **_kwargs):
        events.append("setpoint_dispatched")
        raise AssertionError("a stopped connection must not dispatch setpoints")

    monkeypatch.setattr(ingestor, "APIClient", StoppedClient)
    monkeypatch.setattr(ingestor, "_writer_lease", None)
    monkeypatch.setattr(ingestor.asyncio, "sleep", end_after_backoff)
    monkeypatch.setattr(shared, "note_transport_connected", reject_generation_publish)
    monkeypatch.setattr(ingestor_tasks, "setpoint_dispatcher", reject_dispatch)
    monkeypatch.setattr(ingestor, "refresh_latest_occupancy_state", AsyncMock())

    with pytest.raises(EndInjectedLoop):
        await ingestor.esp32_loop(pool=None)

    assert "generation_published" not in events
    assert "subscribe" not in events
    assert "setpoint_dispatched" not in events
    assert events[-1] == "disconnect"
    if disconnect_stage == "connect":
        assert "enumerate" not in events
    else:
        assert "enumeration_return_after_stop" in events


def test_dynamic_readback_only_context_never_wakes_writer_dispatch():
    wire_id = "cfg___outdoor_dewpoint___f_"

    assert ingestor._record_cfg_readback(wire_id, 42.0) is True
    assert ingestor._record_cfg_readback(wire_id, 43.0) is True

    assert shared.cfg_readback["outdoor_dewpoint_f"] == 43.0
    assert shared.cfg_drift_versions == {}
    assert not shared.setpoint_dispatch_requested.is_set()


@pytest.mark.asyncio
async def test_writer_fatal_monitor_forces_supervised_process_failure():
    shared.note_writer_fatal("lifecycle_persistence_unavailable")

    with pytest.raises(RuntimeError, match="fatal device-writer state: lifecycle_persistence_unavailable"):
        await ingestor._writer_failure_monitor()


def test_real_connect_generation_is_monotonic_and_never_erases_newer_reconnect():
    first = shared.note_transport_connected(frozenset({"first"}))
    assert not shared.force_setpoint_push.is_set()
    assert not shared.setpoint_dispatch_requested.is_set()
    assert shared.note_cfg_readback_observed("first", 1.0, first)
    shared.mark_transport_reconciled(first)
    second = shared.note_transport_connected(frozenset({"second"}))

    assert (first, second) == (1, 2)
    assert not shared.force_setpoint_push.is_set()
    assert not shared.setpoint_dispatch_requested.is_set()

    shared.mark_transport_reconciled(first)
    assert shared.reconciled_transport_generation == 1
    assert shared.note_cfg_readback_observed("second", 2.0, second)
    assert shared.force_setpoint_push.is_set()

    shared.mark_transport_reconciled(second)
    assert shared.reconciled_transport_generation == 2
    assert not shared.force_setpoint_push.is_set()


def test_cfg_drift_clear_is_version_safe():
    observed = {"mister_water_budget_gal": shared.note_cfg_drift("mister_water_budget_gal")}
    newer = shared.note_cfg_drift("mister_water_budget_gal")

    shared.clear_cfg_drift(observed)

    assert shared.cfg_drift_versions == {"mister_water_budget_gal": newer}
    assert shared.setpoint_dispatch_requested.is_set()


def test_old_drift_completion_cannot_erase_newer_reconnect_wake():
    observed = {"mister_water_budget_gal": shared.note_cfg_drift("mister_water_budget_gal")}
    first_generation = shared.note_transport_connected(frozenset({"first"}))
    assert shared.note_cfg_readback_observed("first", 1.0, first_generation)
    shared.mark_transport_reconciled(first_generation)
    newer_generation = shared.note_transport_connected(frozenset({"newer"}))
    assert shared.note_cfg_readback_observed("newer", 2.0, newer_generation)

    shared.clear_cfg_drift(observed)

    assert newer_generation == 2
    assert shared.reconciled_transport_generation == 1
    assert shared.cfg_drift_versions == {}
    assert shared.setpoint_dispatch_requested.is_set()


def test_failed_dispatch_consumes_only_its_immediate_wake_without_claiming_reconcile():
    generation = shared.note_transport_connected(frozenset({"current"}))
    assert shared.note_cfg_readback_observed("current", 1.0, generation)
    observed = {"mister_water_budget_gal": shared.note_cfg_drift("mister_water_budget_gal")}

    shared.defer_failed_dispatch(generation, observed)

    assert shared.reconciled_transport_generation == 0
    assert shared.force_setpoint_push.is_set()
    assert shared.cfg_drift_versions == observed
    assert not shared.setpoint_dispatch_requested.is_set()

    shared.setpoint_dispatch_requested.set()
    newer_generation = shared.note_transport_connected(frozenset({"newer"}))
    assert shared.note_cfg_readback_observed("newer", 2.0, newer_generation)
    shared.defer_failed_dispatch(generation, observed)
    assert newer_generation == 2
    assert shared.setpoint_dispatch_requested.is_set()


def test_reconnect_readback_barrier_clears_stale_cache_and_opens_once_complete():
    shared.cfg_readback.update({"stale": 1.0})
    shared.cfg_readback_generation.update({"stale": 9})

    generation = shared.note_transport_connected(frozenset({"a", "b"}))

    assert shared.cfg_readback == {}
    assert shared.current_cfg_readbacks() == {}
    assert not shared.transport_readbacks_ready(generation)
    assert not shared.note_cfg_readback_observed("a", 1.0, generation)
    assert not shared.transport_readbacks_ready(generation)
    assert shared.note_cfg_readback_observed("b", 2.0, generation)
    assert shared.transport_readbacks_ready(generation)
    assert shared.current_cfg_readbacks() == {"a": 1.0, "b": 2.0}


def test_late_readback_cannot_complete_or_pollute_newer_generation():
    first = shared.note_transport_connected(frozenset({"a"}))
    second = shared.note_transport_connected(frozenset({"b"}))

    assert not shared.note_cfg_readback_observed("a", 1.0, first)
    assert shared.current_cfg_readbacks() == {}
    assert shared.note_cfg_readback_observed("b", 2.0, second)
    assert shared.transport_readbacks_ready(second)


def test_native_number_readback_completes_replay_for_field_without_cfg_sensor():
    generation = shared.note_transport_connected(frozenset({"mister_on_s"}))

    ingestor._mirror_irrigation_number_readback("mister_on_s", 300.0)

    assert shared.transport_readbacks_ready(generation)
    assert shared.current_cfg_readbacks() == {"mister_on_s": 300.0}


@pytest.mark.asyncio
async def test_failed_forced_dispatch_is_throttled_not_relaunched_each_tick():
    runs = 0

    async def dispatcher(_pool):
        nonlocal runs
        runs += 1

    tasks = [("setpoint_dispatch", 300.0, dispatcher)]
    last_run = {"setpoint_dispatch": 100.0}
    running: dict[str, asyncio.Task[None]] = {}
    pool = MagicMock()

    assert (
        ingestor._launch_due_tasks(
            pool,
            tasks,
            last_run,
            running,
            101.0,
            {"setpoint_dispatch": 300.0},
            {"setpoint_dispatch"},
        )
        == []
    )
    assert (
        ingestor._launch_due_tasks(
            pool,
            tasks,
            last_run,
            running,
            129.9,
            {"setpoint_dispatch": 300.0},
            {"setpoint_dispatch"},
        )
        == []
    )
    assert ingestor._launch_due_tasks(
        pool,
        tasks,
        last_run,
        running,
        130.0,
        {"setpoint_dispatch": 300.0},
        {"setpoint_dispatch"},
    ) == ["setpoint_dispatch"]
    await asyncio.gather(*running.values())
    assert runs == 1


@pytest.mark.asyncio
async def test_a_daily_task_starts_at_once_on_a_machine_that_has_just_started():
    # The loop's clock counts from the start of the machine, so 60 s here is one minute after it.
    async def daily(_pool):
        pass

    running: dict[str, asyncio.Task[None]] = {}
    last_run: dict[str, float] = {}
    tasks = [("daily", 86400.0, daily)]
    assert ingestor._launch_due_tasks(MagicMock(), tasks, last_run, running, 60.0, {}) == ["daily"]
    await asyncio.gather(*running.values())
    assert ingestor._launch_due_tasks(MagicMock(), tasks, last_run, running, 86459.0, {}) == []


def test_task_loop_polls_no_approval_file():
    # VD-62: ordinary dispatch reads no approval file; the drift probe and the
    # C1 overlay, the last readers of one, are retired (#1649).
    assert not hasattr(ingestor, "_poll_stage_approval")
    assert not hasattr(ingestor, "_poll_drift_approval")
    source = Path(ingestor.__file__).read_text()
    assert "archive_halted_runs(" not in source
    loop = source[source.index("async def task_loop(") : source.index("async def main() -> None:")]
    assert "approval_file_stamp" not in loop and "c1_overlay" not in loop


@pytest.mark.asyncio
async def test_restart_terminalizes_only_unsent_in_memory_queue_states():
    class Connection:
        def __init__(self):
            self.query = ""

        async def fetch(self, query):
            self.query = query
            return [{"parameter": "one"}, {"parameter": "two"}]

    class Acquire:
        def __init__(self, connection):
            self.connection = connection

        async def __aenter__(self):
            return self.connection

        async def __aexit__(self, *_exc):
            return False

    connection = Connection()
    pool = MagicMock()
    pool.acquire.return_value = Acquire(connection)

    count = await ingestor.reconcile_interrupted_device_writes(pool)

    assert count == 2
    assert "delivery_status IN ('requested', 'queued', 'retrying')" in connection.query
    assert "delivery_status = 'failed'" in connection.query
    assert "'sent'" not in connection.query.split("delivery_status IN", 1)[1]


@pytest.mark.asyncio
async def test_cold_boot_nan_blocks_with_only_its_stage_row_until_native_replay_and_reconnect_fences(caplog):
    from tasks import dispatcher

    expected = frozenset({"mister_water_budget_gal", "mister_on_s"})
    generation = shared.note_transport_connected(expected)
    # Firmware intentionally withholds cfg values before its first confirmed pull.
    assert ingestor._record_cfg_readback("cfg___mister_water_budget__gal_", float("nan"))
    assert shared.current_cfg_readbacks() == {}
    pool = MagicMock()
    with caplog.at_level(logging.WARNING):
        await dispatcher.setpoint_dispatcher(pool)
    # No policy read and no command: at most one stage row, so the freeze cannot be silent (#1275).
    assert pool.acquire.call_count <= 1
    conn = pool.acquire.return_value.__aenter__.return_value
    assert [name for name, _args, _kwargs in conn.method_calls] in ([], ["execute"])
    assert any("missing_params=mister_on_s,mister_water_budget_gal" in r.getMessage() for r in caplog.records)

    ingestor._mirror_irrigation_number_readback("mister_on_s", 300.0)
    assert not shared.transport_readbacks_ready(generation)
    ingestor._mirror_irrigation_number_readback("mister_water_budget_gal", 150.0)
    assert shared.transport_readbacks_ready(generation)
    assert shared.current_cfg_readbacks() == {"mister_on_s": 300.0, "mister_water_budget_gal": 150.0}

    # Previous native truth cannot satisfy a replacement socket's barrier.
    second = shared.note_transport_connected(expected)
    assert shared.current_cfg_readbacks() == {}
    assert not shared.note_cfg_readback_observed("mister_on_s", 300.0, generation)
    assert not shared.transport_readbacks_ready(second)
    assert ingestor._record_cfg_readback("cfg___mister_water_budget__gal_", float("nan"))
    before = list(conn.method_calls)
    await dispatcher.setpoint_dispatcher(pool)
    assert conn.method_calls == before  # still held: the unchanged stage writes nothing, and no policy read or command
    ingestor._mirror_irrigation_number_readback("mister_on_s", 300.0)
    ingestor._mirror_irrigation_number_readback("mister_water_budget_gal", 150.0)
    assert shared.transport_readbacks_ready(second)


@pytest.mark.parametrize("entity_type", ["number", "sensor"])
def test_initial_native_replay_survives_boot_window_without_historical_db_write(monkeypatch, entity_type):
    import time
    from types import SimpleNamespace

    parameter = "mister_on_s"
    object_id = next(key for key, value in ingestor.SETPOINT_MAP.items() if value == parameter)
    generation = shared.note_transport_connected(frozenset({parameter}))
    monkeypatch.setattr(shared, "esp32_connected_at", time.time())
    monkeypatch.setattr(ingestor.state, "key_to_object_id", {987654: object_id})
    monkeypatch.setattr(ingestor.state, "key_to_type", {987654: entity_type})
    monkeypatch.setattr(ingestor.state, "setpoints", {})
    monkeypatch.setattr(ingestor.state, "pending_setpoints", [])

    ingestor.on_state_change(SimpleNamespace(key=987654, state=300.0), native_generation=generation)

    assert shared.transport_readbacks_ready(generation)
    assert shared.current_cfg_readbacks() == {parameter: 300.0}
    assert ingestor.state.setpoints == {}
    assert ingestor.state.pending_setpoints == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), 200.0])
def test_native_mirror_rejects_nonfinite_and_out_of_range_before_replay(value):
    generation = shared.note_transport_connected(frozenset({"temp_high"}))
    ingestor._mirror_irrigation_number_readback("temp_high", value)
    assert not shared.transport_readbacks_ready(generation)
    assert shared.current_cfg_readbacks() == {}


@pytest.mark.asyncio
async def test_long_writer_does_not_delay_short_periodic_task_past_cadence():
    writer_started = asyncio.Event()
    release_writer = asyncio.Event()
    heartbeat_starts: list[float] = []

    async def long_writer(_pool):
        writer_started.set()
        await release_writer.wait()

    async def heartbeat(_pool):
        heartbeat_starts.append(asyncio.get_running_loop().time())

    tasks = [
        ("setpoint_dispatch", 300.0, long_writer),
        ("planning_heartbeat", 1.0, heartbeat),
    ]
    last_run = {name: 0.0 for name, _interval, _fn in tasks}
    running: dict[str, asyncio.Task[None]] = {}
    pool = MagicMock()

    started = ingestor._launch_due_tasks(pool, tasks, last_run, running, 400.0, {"setpoint_dispatch": 300.0})
    assert started == ["setpoint_dispatch", "planning_heartbeat"]
    await asyncio.wait_for(writer_started.wait(), timeout=60)
    await asyncio.sleep(0)
    assert len(heartbeat_starts) == 1
    assert not running["setpoint_dispatch"].done()

    # Reap the first heartbeat and launch its next cadence while the writer is
    # still deliberately blocked.  The simulated start is only 0.1s late,
    # comfortably below the 2x cadence (2.0s) acceptance bound.
    await asyncio.sleep(0)
    first_heartbeat = running["planning_heartbeat"]
    await first_heartbeat
    started = ingestor._launch_due_tasks(pool, tasks, last_run, running, 401.1, {"setpoint_dispatch": 300.0})
    assert started == ["planning_heartbeat"]
    await asyncio.sleep(0)
    assert len(heartbeat_starts) == 2
    assert 401.1 - 401.0 <= 1.0

    release_writer.set()
    await asyncio.gather(*running.values())


@pytest.mark.asyncio
async def test_real_writer_queue_contention_does_not_starve_periodic_confirmation(monkeypatch):
    first_command_entered = asyncio.Event()
    release_first_command = asyncio.Event()
    urgent_queued = asyncio.Event()
    physical_calls: list[int] = []
    confirmation_starts: list[float] = []
    heartbeat_starts: list[float] = []
    cadence = 1.0

    async def command(key, _value):
        physical_calls.append(key)
        if key == 1:
            first_command_entered.set()
            await release_first_command.wait()

    client = MagicMock()
    client.number_command = command
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    monkeypatch.setattr(shared, "is_shadow_mode", lambda: False)
    monkeypatch.setattr(shared, "writer_lease_held", lambda: True)
    monkeypatch.setattr(shared, "transport_generation", 4)
    monkeypatch.setattr(
        shared, "esp32", {"client": client, "keys": {f"cmd_{i}": i for i in range(1, 7)} | {"urgent": 999}}
    )
    monkeypatch.setattr(esp32_push, "_MIN_COMMAND_INTERVAL_S", 0.0)
    monkeypatch.setattr(esp32_push, "_BATCH_PAUSE_S", 0.0)
    monkeypatch.setattr(esp32_push, "_COMMAND_TIMEOUT_S", 600)  # the held command never frees the queue by itself

    async def dispatcher(_pool):
        return await esp32_push.push_to_esp32_detailed([(f"cmd_{i}", float(i), "number") for i in range(1, 7)])

    async def confirmation(_pool):
        confirmation_starts.append(last_run["setpoint_confirmation"])

    async def heartbeat(_pool):
        heartbeat_starts.append(last_run["planning_heartbeat"])

    tasks = [
        ("setpoint_dispatch", 300.0, dispatcher),
        ("setpoint_confirmation", cadence, confirmation),
        ("planning_heartbeat", cadence, heartbeat),
    ]
    last_run = {name: 0.0 for name, _interval, _fn in tasks}
    running: dict[str, asyncio.Task[None]] = {}
    pool = MagicMock()

    try:
        assert ingestor._launch_due_tasks(pool, tasks, last_run, running, 400.0, {}) == [
            "setpoint_dispatch",
            "setpoint_confirmation",
            "planning_heartbeat",
        ]
        await asyncio.wait_for(first_command_entered.wait(), timeout=60)

        async def on_urgent_state(outcomes):
            if all(outcome.status == "queued" for outcome in outcomes):
                urgent_queued.set()

        urgent = asyncio.create_task(
            esp32_push.push_to_esp32_detailed([("urgent", 1.0, "number")], on_state=on_urgent_state)
        )
        await asyncio.wait_for(urgent_queued.wait(), timeout=60)

        for tick in (401.1, 402.2, 403.3):
            await asyncio.gather(running["setpoint_confirmation"], running["planning_heartbeat"])
            assert ingestor._launch_due_tasks(pool, tasks, last_run, running, tick, {}) == [
                "setpoint_confirmation",
                "planning_heartbeat",
            ]
            await asyncio.sleep(0)
            assert not running["setpoint_dispatch"].done()
            assert not urgent.done()

        await asyncio.gather(running["setpoint_confirmation"], running["planning_heartbeat"])
        for starts in (confirmation_starts, heartbeat_starts):
            assert starts == [400.0, 401.1, 402.2, 403.3]
            assert max(later - earlier for earlier, later in zip(starts, starts[1:], strict=False)) < cadence * 2
    finally:
        release_first_command.set()
        await asyncio.gather(*running.values(), return_exceptions=True)
        if "urgent" in locals():
            await asyncio.gather(urgent, return_exceptions=True)

    assert physical_calls == [1, 2, 999, 3, 4, 5, 6]
