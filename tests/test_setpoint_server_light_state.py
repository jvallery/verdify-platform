"""Setpoint-server start-up light state: read-only retries fill both lights without a /lights call.

A new pod's first requests to Home Assistant can time out. The server starts its HTTP listener first, then retries
the state read for each unknown light, reads both again 90 s after start, and its keep-alive refreshes a light that
is still unknown. Every Home Assistant call here is a state read; no command is sent.
"""

from __future__ import annotations

import asyncio
import importlib.util
import runpy
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "setpoint-server.py"


@pytest.fixture
def server(monkeypatch):
    if "asyncpg" not in sys.modules and importlib.util.find_spec("asyncpg") is None:
        monkeypatch.setitem(sys.modules, "asyncpg", ModuleType("asyncpg"))
    module = runpy.run_path(str(SCRIPT), run_name="_test_setpoint_server_light_state")
    g = module["read_light_states"].__globals__
    g["_light_state"].update({"main": None, "grow": None})

    def no_command(*_args, **_kwargs):
        raise AssertionError("a light command was sent")

    monkeypatch.setitem(g, "ha_call", no_command)
    return g


class FakeHA:
    """Times out (returns None, as ha_get_state does) for the first ``failures`` reads of each light."""

    def __init__(self, failures: int, states: dict[str, str]):
        self.failures = failures
        self.states = states
        self.reads: list[str] = []

    def __call__(self, entity_id: str) -> str | None:
        self.reads.append(entity_id)
        if self.reads.count(entity_id) <= self.failures:
            return None
        return self.states[entity_id]


def run_settle(g):
    clock = {"now": 0.0}
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    asyncio.run(g["settle_light_states"](sleep=sleep, clock=lambda: clock["now"]))
    return sleeps


def test_a_start_up_timeout_then_success_sets_both_lights_without_a_lights_call(server, monkeypatch):
    ha = FakeHA(1, {"switch.greenhouse_main": "on", "switch.greenhouse_grow": "off"})
    monkeypatch.setitem(server, "ha_get_state", ha)
    sleeps = run_settle(server)
    assert server["_light_state"] == {"main": True, "grow": False}
    # One failed read of each light, one retry 5 s later, then the 90 s recheck of both.
    assert sleeps == [5.0, 85.0]
    assert ha.reads.count("switch.greenhouse_main") == 3 and ha.reads.count("switch.greenhouse_grow") == 3


def test_reads_stop_retrying_after_the_window_and_leave_unknown_lights_unknown(server, monkeypatch):
    ha = FakeHA(10_000, {"switch.greenhouse_main": "on", "switch.greenhouse_grow": "on"})
    monkeypatch.setitem(server, "ha_get_state", ha)
    sleeps = run_settle(server)
    assert server["_light_state"] == {"main": None, "grow": None}
    assert sum(sleeps) <= 90.0 and sleeps.count(5.0) == 12


def test_the_retry_does_not_overwrite_a_state_set_by_a_confirmed_command(server, monkeypatch):
    server["_light_state"]["main"] = False
    monkeypatch.setitem(server, "ha_get_state", lambda entity_id: "on")
    assert server["read_light_states"](True) is True
    assert server["_light_state"] == {"main": False, "grow": True}


def test_an_unavailable_light_stays_unknown(server, monkeypatch):
    monkeypatch.setitem(server, "ha_get_state", lambda entity_id: "unavailable")
    assert server["read_light_states"](False) is False
    assert server["_light_state"] == {"main": None, "grow": None}
