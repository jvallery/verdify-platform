"""API-22, the grow lights by day for Graphs → Lighting (#1357): DB-free, with a connection that answers by SQL marker."""

from __future__ import annotations

import asyncio
import math
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from tests.test_verdify_services_series import FakeConnection
from verdify_services import lighting as lt
from verdify_services import series as s
from verdify_services.problems import ServiceError

MIN = timedelta(minutes=1)
DAY = timedelta(days=1)
ROOT = Path(__file__).resolve().parents[1]


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


POLICY = {"lux_on": 40000.0, "hysteresis": 8000.0, "start_hour": 7.0, "cutoff_hour": 20.0, "target_min": 780.0}


def polled(changes, start, end):
    """The readback as the poller stores it: a row every five minutes, with the state of the newest change (else off)."""
    times = sorted({*(start + n * 5 * MIN for n in range(1, (end - start) // (5 * MIN))), *(ts for ts, _ in changes)})
    return [(ts, [False, *(state for at, state in changes if at <= ts)][-1]) for ts in times]


def test_hours_without_a_readback_are_not_on_time():
    """Home Assistant away: the newest row says on, and nobody knows the light after ten minutes."""
    day = date(2026, 11, 5)
    midnight = s.denver_midnight(day)
    six, noon = midnight + timedelta(hours=6), midnight + timedelta(hours=12)
    rows = polled([(six, True)], midnight, six + timedelta(minutes=30))
    away = lt.on_spans(False, midnight, rows, midnight, noon)
    assert away[-1] == (six + timedelta(minutes=35), noon, None)
    facts = lt.day_facts(away, {}, POLICY, day, now=noon)
    assert (facts.on_s, facts.starts, facts.qualified_min) == (35 * 60, 1, 0)
    # It comes back at noon and the light is still on: the same run. Off before and on after the gap is a start.
    evening = midnight + timedelta(hours=18)
    back = [*rows, *polled([(noon, True)], noon, evening)]
    facts = lt.day_facts(lt.on_spans(False, midnight, back, midnight, evening), {}, POLICY, day, now=evening)
    assert (facts.on_s, facts.starts) == (35 * 60 + 6 * 3600, 1)
    dark = [*polled([], midnight, six), *polled([(noon, True)], noon, evening)]
    facts = lt.day_facts(lt.on_spans(False, midnight, dark, midnight, evening), {}, POLICY, day, now=evening)
    assert (facts.on_s, facts.starts) == (6 * 3600, 1)
    # No row near midnight: the day begins unknown, not with yesterday's state.
    assert lt.on_spans(True, None, [], midnight, noon) == [(midnight, noon, None)]


def test_local_hours_follow_the_denver_wall_clock_across_the_fall_back():
    assert lt.local_hour(date(2026, 11, 5), 7) == at("2026-11-05T14:00:00+00:00")  # MST
    assert lt.local_hour(date(2026, 10, 30), 7) == at("2026-10-30T13:00:00+00:00")  # MDT
    assert lt.local_hour(date(2026, 11, 5), 24) == at("2026-11-06T07:00:00+00:00")


def test_a_day_counts_on_time_starts_and_minutes_with_enough_light_or_the_light_on():
    day = date(2026, 11, 5)
    midnight = s.denver_midnight(day)
    seven = lt.local_hour(day, 7)
    # Off at midnight, on 06:00-08:00, off, on 18:00-21:00.
    rows = [
        (midnight + timedelta(hours=6), True),
        (midnight + timedelta(hours=8), False),
        (midnight + timedelta(hours=18), True),
        (midnight + timedelta(hours=21), False),
    ]
    spans = lt.on_spans(False, midnight, polled(rows, midnight, midnight + DAY), midnight, midnight + DAY)
    # Bright from 12:00 to 14:00 (120 minutes), one dim minute at 12:30.
    lux = {seven + timedelta(hours=5) + n * MIN: 50000.0 for n in range(120)}
    lux[seven + timedelta(hours=5, minutes=30)] = 39999.0
    facts = lt.day_facts(spans, lux, POLICY, day, now=midnight + timedelta(days=2))
    assert (facts.on_s, facts.starts, facts.partial) == (5 * 3600, 2, False)
    assert (facts.start_hour, facts.cutoff_hour, facts.lux_on, facts.lux_off, facts.target_min) == (
        7,
        20,
        40000.0,
        48000.0,
        780,
    )
    # The same two limits as the light meter in the house counts them.
    assert (facts.umol_on, facts.umol_off) == (175.0, 210.0)
    # The window is 07:00-20:00: 60 lit minutes (07-08), 119 bright, 120 lit (18-20).
    assert (facts.window_min, facts.qualified_min) == (13 * 60, 60 + 119 + 120)


def test_today_counts_up_to_now_and_a_day_without_a_policy_readback_has_no_minutes():
    day = date(2026, 11, 5)
    midnight = s.denver_midnight(day)
    now = lt.local_hour(day, 9)
    spans = lt.on_spans(True, midnight, polled([(midnight, True)], midnight, now), midnight, now)
    facts = lt.day_facts(spans, {}, POLICY, day, now=now)
    assert (facts.partial, facts.on_s, facts.starts, facts.window_min, facts.qualified_min) == (
        True,
        9 * 3600,
        0,
        120,
        120,
    )
    bare = lt.day_facts(spans, {}, {**POLICY, "lux_on": None, "hysteresis": None}, day, now=now)
    assert (bare.window_min, bare.qualified_min, bare.lux_off) == (None, None, None)
    assert (bare.umol_on, bare.umol_off) == (None, None)


NOON = lt.local_hour(date(2026, 12, 28), 12)


def lamp_light(readings, sources=()):
    """The light by the minute after 12:00, from (minute, roof, house) and (minute, what the controller said)."""
    light = lt.lamp_light(
        ((NOON + n * MIN, roof, house) for n, roof, house in readings), [(NOON + n * MIN, said) for n, said in sources]
    )
    return {(minute - NOON) // MIN: round(lux) for minute, lux in light.items()}


def every_five(source, minutes):
    return [(n, source) for n in range(0, minutes, 5)]


def test_the_days_before_the_controller_said_its_light_count_by_the_roof():
    # Whatever the meter in the house read: until then no lamp went by it.
    assert lamp_light([(0, 50000.0, 20.0), (1, 30000.0, 400.0), (2, None, 400.0)]) == {0: 50000, 1: 30000}


def test_the_light_in_the_house_counts_as_its_average_and_begins_again_after_a_silence():
    sun, shadow = 70000.0, 100.0
    readings = [(n, sun, 200.0) for n in range(60)] + [(n, sun, shadow) for n in range(60, 70)]
    light = lamp_light(readings, every_five("house", 70))
    assert light[0] == light[59] == round(200 * 40000 / 175)
    # Eight minutes in the shadow still count, though the meter shows far less than 175 there.
    assert light[67] >= 40000 > light[68] and light[69] == round((100 + 100 * math.exp(-10 / 30)) * 40000 / 175)
    # The meter is silent for ten minutes, and the lamps go by the roof. Its first reading after that counts in full.
    readings += [(n, sun, None) for n in range(70, 80)] + [(80, sun, 90.0)]
    light = lamp_light(readings, [*every_five("house", 70), (70, "roof"), (75, "roof"), (80, "house")])
    assert light[79] == 70000 and light[80] == round(90 * 40000 / 175)
    # Minutes that were not stored are no silence: the controller went on, and most of an hour later the past is over.
    assert lamp_light([(0, sun, 200.0), (50, sun, 100.0)], [(0, "house"), (50, "house")])[50] == round(
        (100 + 100 * math.exp(-50 / 30)) * 40000 / 175
    )


def test_a_few_minutes_without_a_reading_are_no_silence():
    # The controller holds the last reading for five minutes and goes on with its average.
    readings = [(n, 70000.0, 200.0) for n in range(60)]
    held = round(200 * 40000 / 175)
    light = lamp_light([*readings, (60, 70000.0, None), (61, 70000.0, 100.0)], every_five("house", 65))
    assert light[60] == held and light[61] == round((100 + 100 * math.exp(-2 / 30)) * 40000 / 175)
    gap = [(n, 70000.0, None) for n in range(60, 65)]
    light = lamp_light([*readings, *gap, (65, 70000.0, 100.0)], every_five("house", 70))
    assert light[63] == held and 64 not in light and light[65] == round(100 * 40000 / 175)


def test_by_the_clock_no_light_counts_and_what_was_said_holds_for_ten_minutes():
    readings = [(n, 50000.0, 300.0) for n in range(30)]
    # The controller says it again every five minutes. After ten without a word nobody knows: an older firmware runs.
    light = lamp_light(readings, [(0, "clock"), (5, "house")])
    assert [n for n in range(30) if n not in light] == [0, 1, 2, 3, 4]
    assert [light[n] for n in (5, 15, 16, 29)] == [round(300 * 40000 / 175)] * 2 + [50000] * 2


@pytest.fixture(scope="module")
def controller_light(tmp_path_factory):
    """The controller's own lamp_light(), one pass a second, given one reading of each meter a minute."""
    work = tmp_path_factory.mktemp("light")
    (work / "light.cpp").write_text(r"""
#include <cstdio>
#include "greenhouse_logic.h"
int main() {
  HouseLight house;
  int minute;
  float roof, umol;
  while (scanf("%d %f %f", &minute, &roof, &umol) == 3) {
    LampLight light{};
    for (int s = 0; s < 60; ++s) light = lamp_light({umol, roof, 0u, 600u, minute, 440, 998}, house, 1.0f);
    printf("%s %.0f\n", lamp_light_source_name(light.source), light.lux);
  }
}
""")
    command = [
        "c++",
        "-std=c++17",
        "-I",
        str(ROOT / "firmware/lib"),
        str(work / "light.cpp"),
        "-o",
        str(work / "light"),
    ]
    subprocess.run(command, check=True, timeout=60)
    return work / "light"


def test_the_day_is_counted_by_the_light_the_controller_makes(controller_light):
    def meters(n):  # a winter day with sun from 7:20 to 16:38, and shadows on the meter in the house
        sun = max(0.0, math.sin(math.pi * (n - 440) / 558)) if 440 < n < 998 else 0.0
        silent = 780 <= n < 800
        return n, round(95000 * sun), None if silent else round((90 if n % 47 < 12 else 520) * sun)

    midnight = s.denver_midnight(date(2026, 12, 28))
    day = [meters(n) for n in range(1440)]
    given = "".join(f"{n} {roof} {'nan' if house is None else house}\n" for n, roof, house in day)
    out = subprocess.run([str(controller_light)], input=given, check=True, capture_output=True, text=True, timeout=60)
    made = [line.split() for line in out.stdout.splitlines()]
    assert {source for source, _ in made} == {"house", "roof"}
    # What the host stores of it: the source with every change and every five minutes, and one reading a minute.
    sources = [(midnight + n * MIN, made[n][0]) for n in range(1440) if n % 5 == 0 or made[n][0] != made[n - 1][0]]
    light = lt.lamp_light(((midnight + n * MIN, float(roof), house) for n, roof, house in day), sources)
    for n, (_, lux) in enumerate(made):
        assert light[midnight + n * MIN] == pytest.approx(float(lux), abs=0.001 * float(lux) + 1), f"minute {n}"


def test_lighting_days_reads_the_policy_state_and_lux_once_and_answers_each_circuit():
    now = at("2026-11-05T21:00:00+00:00")  # 14:00 MST
    from_, to = now - timedelta(days=1), now + timedelta(days=1)
    days = [date(2026, 11, 4), date(2026, 11, 5)]
    policy_rows = [
        {"day": day, "parameter": lt.parameter(light, field), "value": value}
        for day in days
        for light in ("main", "grow")
        for field, value in POLICY.items()
    ]
    seven = lt.local_hour(days[1], 7)
    conn = FakeConnection(
        [
            ("setpoint_snapshot", policy_rows),
            ("fn_equip_at", [{"equipment": "grow_light_main", "state": False}]),
            (
                "SELECT equipment, ts, state",
                [
                    {"equipment": "grow_light_main", "ts": ts, "state": state}
                    for ts, state in polled([(seven, True)], s.denver_midnight(days[0]), now)
                ],
            ),
            # From 07:20 on the lamps go by the meter in the house, which sees 10 minutes of sun.
            # In the minute without a reading the controller still holds the last one.
            ("system_state", [{"ts": seven + n * MIN, "value": "house"} for n in range(20, 420, 5)]),
            (
                "outdoor_lux",
                [
                    {"minute": seven + n * MIN, "roof": 41000.0, "house": 180.0 if n < 30 else None if n == 30 else 1.0}
                    for n in range(420)
                ],
            ),
        ]
    )
    result = asyncio.run(lt.lighting_days(conn, from_, to, now=now))
    assert conn.readonly is True
    main, grow = result.circuits
    assert (main.light, main.equipment, main.label, grow.equipment) == (
        "main",
        "grow_light_main",
        "Main",
        "grow_light_grow",
    )
    assert [day.date for day in main.days] == days and [day.partial for day in main.days] == [False, True]
    # Main has been on since 07:00 today; grow never had a row, so nothing is known of it.
    assert (main.days[0].on_s, main.days[1].on_s, main.days[1].starts) == (0, 7 * 3600, 1)
    assert (main.days[1].window_min, main.days[1].qualified_min) == (7 * 60, 7 * 60)
    assert (grow.days[1].on_s, grow.days[1].qualified_min) == (0, 31)
    policy_sql, policy_args = conn.fetches[0]
    assert policy_args[0] == days and policy_args[1] == [s.denver_midnight(days[1]), now]
    assert lt.POLICY_LOOKBACK == policy_args[2] and len(policy_args[3]) == 10
    window = (s.denver_midnight(days[0]), now)
    assert [args for _, args in conn.fetches[-2:]] == [("gl_light_source", *window), window]
    assert ["ORDER BY ts", "ORDER BY 1"] == [sql[sql.index("ORDER BY") :] for sql, _ in conn.fetches[-2:]]  # by time


def test_a_window_after_now_reads_nothing_and_a_long_window_is_refused():
    now = at("2026-11-05T21:00:00+00:00")
    conn = FakeConnection()
    future = asyncio.run(lt.lighting_days(conn, now + MIN, now + timedelta(hours=2), now=now))
    assert [circuit.days for circuit in future.circuits] == [[], []] and conn.fetches == []
    with pytest.raises(ServiceError) as caught:
        asyncio.run(lt.lighting_days(conn, now - timedelta(days=32), now, now=now))
    assert caught.value.problem.code == "window_too_large"


def test_the_response_model_follows_the_committed_schema():
    from tests.test_verdify_services_series import OPENAPI

    committed = OPENAPI["components"]["schemas"]["LightingDays"]
    schema = lt.LightingDays.model_json_schema(by_alias=True, mode="serialization")
    assert set(schema["properties"]) == set(committed["properties"]) and set(committed["required"]) <= set(
        schema["properties"]
    )
    day = committed["properties"]["circuits"]["items"]["properties"]["days"]["items"]
    assert set(lt.LightingDay.model_fields) == set(day["properties"]) == set(day["required"])
