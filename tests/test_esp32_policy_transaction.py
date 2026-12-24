"""esp32_push whole-vector policy transactions (#584 Lane C).

Proves at the physical chokepoint, with a mocked API client:
- a policy transaction is NON-INTERLEAVABLE: an ordinary per-parameter push
  queued while it runs is delivered only after every transaction call;
- the transaction preserves default-deny (#79), the writer fences, and the
  service-availability guard.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_INGESTOR_PATH = str(Path(__file__).resolve().parents[1] / "ingestor")
if _INGESTOR_PATH not in sys.path:
    sys.path.insert(0, _INGESTOR_PATH)

import esp32_push  # noqa: E402
import shared  # noqa: E402
from esp32_push import PolicyServiceCall, push_policy_transaction  # noqa: E402

POLICY_SERVICES = {
    name: f"svc-{name}"
    for name in (
        "policy_begin",
        "policy_chunk",
        "policy_validate",
        "policy_commit",
        "policy_abort",
        "irr_program_begin",
        "irr_program_chunk",
        "irr_program_commit",
    )
}


@pytest.fixture(autouse=True)
def _writer_env(monkeypatch):
    """Fast pacing, clean gate/hold state, restored shared.esp32."""
    saved = dict(shared.esp32)
    monkeypatch.setattr(esp32_push, "_MIN_COMMAND_INTERVAL_S", 0.0)
    monkeypatch.setattr(esp32_push, "_BATCH_PAUSE_S", 0.0)
    monkeypatch.delenv("VERDIFY_DEVICE_WRITE_ENABLED", raising=False)
    esp32_push._DEVICE_WRITE_DISABLED_LOGGED = False
    yield
    shared.esp32.clear()
    shared.esp32.update(saved)


def _install_client(order: list) -> MagicMock:
    client = MagicMock()

    async def execute_service(service, payload):
        order.append(("service", service, dict(payload)))
        await asyncio.sleep(0.02)

    def number_command(key, value):
        order.append(("number", key, value))

    client.execute_service = execute_service
    client.number_command = number_command
    client.switch_command = MagicMock(return_value=None)
    shared.esp32["client"] = client
    shared.esp32["keys"] = {"mister_engage_kpa": 11, "fog_escalation_kpa": 12}
    shared.esp32["services"] = dict(POLICY_SERVICES)
    return client


# ── Non-interleaving ────────────────────────────────────────────────────────


def test_ordinary_push_queues_behind_an_active_policy_transaction(monkeypatch):
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    order: list = []

    async def scenario():
        _install_client(order)
        calls = [
            PolicyServiceCall("policy_begin", {"generation": 1}),
            PolicyServiceCall("policy_chunk", {"seq": 0}),
            PolicyServiceCall("policy_validate", {}),
            PolicyServiceCall("policy_commit", {"generation": 1}),
        ]
        txn = asyncio.create_task(push_policy_transaction(calls))
        while not esp32_push.policy_transaction_active():
            await asyncio.sleep(0.001)
        # A simulated concurrent ordinary request: it must queue, not splice.
        ordinary = asyncio.create_task(esp32_push.push_to_esp32([("mister_engage_kpa", 1.3, "number")]))
        return await txn, await ordinary

    result, pushed = asyncio.run(scenario())
    assert result.ok
    assert pushed == 1
    kinds = [entry[0] for entry in order]
    assert kinds == ["service", "service", "service", "service", "number"], (
        f"ordinary command interleaved into the policy transaction: {kinds}"
    )
    assert [entry[1] for entry in order[:4]] == [
        "svc-policy_begin",
        "svc-policy_chunk",
        "svc-policy_validate",
        "svc-policy_commit",
    ]


# ── Writer guarantees preserved ─────────────────────────────────────────────


def test_transaction_respects_default_deny_device_write_gate():
    order: list = []

    async def scenario():
        _install_client(order)
        return await push_policy_transaction([PolicyServiceCall("policy_begin", {})])

    result = asyncio.run(scenario())
    assert not result.ok
    assert result.failure.reason == "device_writes_disabled"
    assert order == []


def test_transaction_fails_when_writer_lease_not_held(monkeypatch):
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    monkeypatch.setattr(shared, "writer_lease_held", lambda: False)
    order: list = []

    async def scenario():
        _install_client(order)
        return await push_policy_transaction([PolicyServiceCall("policy_begin", {})])

    result = asyncio.run(scenario())
    assert not result.ok
    assert result.failure.reason == "writer_lease_not_held"
    assert order == []


def test_transaction_fails_closed_on_missing_service(monkeypatch):
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    order: list = []

    async def scenario():
        _install_client(order)
        del shared.esp32["services"]["policy_commit"]
        return await push_policy_transaction(
            [PolicyServiceCall("policy_begin", {}), PolicyServiceCall("policy_commit", {})]
        )

    result = asyncio.run(scenario())
    assert not result.ok
    assert result.failure.reason == "policy_service_unavailable"
    assert result.failure.index == 1
    # The begin call went out; nothing after the failure did.
    assert [entry[1] for entry in order] == ["svc-policy_begin"]


def test_transaction_fences_reconnect_mid_sequence(monkeypatch):
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    order: list = []

    async def scenario():
        client = _install_client(order)

        async def execute_service(service, payload):
            order.append(("service", service, dict(payload)))
            shared.transport_generation += 1  # reconnect happens mid-transaction

        client.execute_service = execute_service
        return await push_policy_transaction(
            [PolicyServiceCall("policy_begin", {}), PolicyServiceCall("policy_commit", {})]
        )

    generation_before = shared.transport_generation
    try:
        result = asyncio.run(scenario())
    finally:
        shared.transport_generation = generation_before
    assert not result.ok
    assert result.failure.reason == "transport_generation_changed"
    assert len(order) == 1


@pytest.mark.parametrize("moment", ["during_the_first_call", "while_it_paces"])
def test_transaction_stops_when_the_writer_lease_is_lost_on_the_way(monkeypatch, moment):
    """The lease is asked again before every call, after the pause: a writer that lost it sends nothing more."""
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    lease = {"held": True}
    monkeypatch.setattr(shared, "writer_lease_held", lambda: lease["held"])
    order: list = []

    async def scenario():
        client = _install_client(order)

        async def execute_service(service, payload):
            order.append(("service", service, dict(payload)))
            if moment == "during_the_first_call":
                lease["held"] = False

        async def pace():
            if order and moment == "while_it_paces":
                lease["held"] = False

        client.execute_service = execute_service
        monkeypatch.setattr(esp32_push, "_pace_command", pace)
        return await push_policy_transaction(
            [PolicyServiceCall("irr_program_begin", {}), PolicyServiceCall("irr_program_commit", {})]
        )

    result = asyncio.run(scenario())
    assert not result.ok
    assert result.failure.index == 1
    assert result.failure.reason == "writer_lease_not_held"
    assert [entry[1] for entry in order] == ["svc-irr_program_begin"]


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("lease", "writer_lease_not_held"),
        ("reconnect", "transport_generation_changed"),
        ("client", "transport_client_changed"),
    ],
)
@pytest.mark.parametrize("moment", ["waits_for_the_lock", "first_pause"])
def test_transaction_asks_before_its_first_call(monkeypatch, moment, fault, reason):
    """What was true when the program was accepted does not count after a wait: not even its begin goes out."""
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    lease = {"held": True}
    monkeypatch.setattr(shared, "writer_lease_held", lambda: lease["held"])
    monkeypatch.setattr(shared, "transport_generation", shared.transport_generation)
    order: list = []

    def fail():
        if fault == "lease":
            lease["held"] = False
        elif fault == "reconnect":
            shared.transport_generation += 1
        else:
            _install_client(order)

    async def scenario():
        _install_client(order)

        async def pace():
            if moment == "first_pause":
                fail()

        monkeypatch.setattr(esp32_push, "_pace_command", pace)
        esp32_push._reset_queue_for_loop(asyncio.get_running_loop())
        lock = esp32_push._PUSH_LOCK
        async with lock:
            task = asyncio.create_task(push_policy_transaction([PolicyServiceCall("irr_program_begin", {})]))
            while not lock._waiters:
                assert not task.done()
                await asyncio.sleep(0)
            if moment == "waits_for_the_lock":
                fail()
        return await asyncio.wait_for(task, timeout=60)

    result = asyncio.run(scenario())
    assert not result.ok
    assert result.failure.index == 0
    assert result.failure.reason == reason
    assert order == []


@pytest.mark.parametrize("fault", ["error", "no_answer"])
def test_transaction_stops_at_the_call_that_fails(monkeypatch, fault):
    """No later call goes out, and a call without an answer counts as unknown, not as sent."""
    monkeypatch.setenv("VERDIFY_DEVICE_WRITE_ENABLED", "1")
    monkeypatch.setattr(esp32_push, "_COMMAND_TIMEOUT_S", 0.01 if fault == "no_answer" else 60)
    order: list = []

    async def scenario():
        client = _install_client(order)

        async def execute_service(service, payload):
            order.append(("service", service, dict(payload)))
            if service == "svc-irr_program_chunk":
                if fault == "error":
                    raise RuntimeError("injected")
                await asyncio.Event().wait()

        client.execute_service = execute_service
        return await push_policy_transaction(
            [PolicyServiceCall(name, {}) for name in ("irr_program_begin", "irr_program_chunk", "irr_program_commit")]
        )

    result = asyncio.run(scenario())
    assert not result.ok
    assert result.failure.index == 1
    assert result.failure.reason == (
        "command_error:RuntimeError" if fault == "error" else "command_timeout_outcome_unknown"
    )
    assert [entry[1] for entry in order] == ["svc-irr_program_begin", "svc-irr_program_chunk"]
