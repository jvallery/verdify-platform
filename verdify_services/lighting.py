"""API-22: the grow lights by day for Graphs → Lighting (#1357).

One entry per America/Denver day the window touches, up to now, for each circuit (main and grow):

- ``on_s`` and ``starts``: the Lutron readback in ``equipment_state`` over the whole day (seeded with
  ``fn_equip_at`` at the first day's midnight). More than 600 s after a readback row the light is unknown, as on its
  lane (API-05), and unknown time is not on time: a dead poller does not make lamp hours.
- the policy the controller ran that day: its readback (``setpoint_snapshot``) of ``gl_<light>_lux_threshold``,
  ``_lux_hysteresis``, ``_sunrise_hour``, ``_sunset_hour`` (the cutoff) and ``_target_light_minutes``, in force at the
  day's end (or now). ``lux_off`` is the threshold plus the hysteresis.
- ``umol_on`` and ``umol_off``: the same two limits as the light meter in the house counts them, in µmol/m²/s.
- ``qualified_min``: the controller's rule. Each minute from the start hour to the cutoff (or now) counts once when the
  light the lamps went by was at or above the ON threshold or the light was on during it (``lamp_light()``).

Everything is read from tables the dashboard login already reads (no view or grant of its own: the lighting views take
30 s for a few days and are not granted), in one read-only transaction with the 10 s statement timeout. The daily light
sum is not here: it comes from the PAR meter (#1184; ADR-0008) and is the metric ``daily.dli_mol_m2_day``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import asyncpg
from pydantic import BaseModel, ConfigDict, Field

from verdify_services import series
from verdify_services.reads import LIGHT_SOURCE_ENTITY, OUTDOOR_SOURCE_FRESH

Light = Literal["main", "grow"]
LIGHTS: tuple[tuple[Light, str, str], ...] = (("main", "grow_light_main", "Main"), ("grow", "grow_light_grow", "Grow"))
# The policy each day carries, by the readback parameter's suffix (gl_<light>_<suffix>).
POLICY_SUFFIXES: Mapping[str, str] = {
    "lux_on": "lux_threshold",
    "hysteresis": "lux_hysteresis",
    "start_hour": "sunrise_hour",
    "cutoff_hour": "sunset_hour",
    "target_min": "target_light_minutes",
}
# The controller re-publishes its readback every minute or so; a value older than this at the day's end is no value.
POLICY_LOOKBACK = timedelta(days=2)
MINUTE = timedelta(minutes=1)

# The controller's own numbers for the light the lamps go by, from lamp_light() in firmware/lib/greenhouse_logic.h
# (docs/firmware-control-contract.md, section 9.4); a test runs that function beside this module's.
LUX_PER_HOUSE_UMOL = 40000 / 175
HOUSE_LIGHT_AVERAGE = timedelta(minutes=30)
HOUSE_LIGHT_SILENT = timedelta(minutes=5)  # so long the controller holds the meter's last reading

# The readback in force at each day's end, per parameter: idx_snapshot_param (parameter, ts DESC) answers each probe.
POLICY_SQL = (
    "SELECT d.day, p.parameter, (SELECT s.value FROM public.setpoint_snapshot s "
    "WHERE s.parameter = p.parameter AND s.ts <= d.at AND s.ts > d.at - $3::interval "
    "ORDER BY s.ts DESC LIMIT 1) AS value "
    "FROM unnest($1::date[], $2::timestamptz[]) AS d(day, at) CROSS JOIN unnest($4::text[]) AS p(parameter)"
)
# Each minute's light on the roof (lux) and at the light meter in the house (µmol/m²/s).
LIGHT_SQL = (
    "SELECT time_bucket('1 minute', ts) AS minute, avg(outdoor_lux) AS roof, avg(ppfd_umol_m2_s) AS house "
    "FROM public.climate WHERE ts >= $1::timestamptz AND ts < $2::timestamptz GROUP BY 1 ORDER BY 1"
)
SOURCE_SQL = (
    "SELECT ts, value FROM public.system_state "
    "WHERE entity = $1 AND ts >= $2::timestamptz AND ts < $3::timestamptz ORDER BY ts"
)


class LightingDay(BaseModel):
    date: date
    partial: bool
    on_s: int
    starts: int
    start_hour: int | None
    cutoff_hour: int | None
    lux_on: float | None
    lux_off: float | None
    umol_on: float | None
    umol_off: float | None
    target_min: int | None
    window_min: int | None
    qualified_min: int | None


class LightingCircuit(BaseModel):
    light: Light
    equipment: str
    label: str
    days: list[LightingDay]


class LightingDays(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: datetime = Field(alias="from")
    to: datetime
    circuits: list[LightingCircuit]


def parameter(light: str, field: str) -> str:
    return f"gl_{light}_{POLICY_SUFFIXES[field]}"


def local_hour(day: date, hour: int) -> datetime:
    """The wall-clock hour of an America/Denver day, in UTC (24 is the next midnight)."""
    extra, hour = divmod(hour, 24)
    target = day + timedelta(days=extra)
    return datetime(target.year, target.month, target.day, hour, tzinfo=series.DENVER).astimezone(UTC)


def on_spans(
    seed: bool | None,
    seeded_at: datetime | None,
    rows: Iterable[tuple[datetime, bool | None]],
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, datetime, bool | None]]:
    """The light's runs over [start, end): seeded at ``start``, equal states collapsed, None where the readback is stale.

    ``seeded_at`` is the newest readback row in the 600 s before ``start``, or None."""
    rows = [(ts, state) for ts, state in rows if start <= ts < end]
    unknown = series.stale_spans((ts for ts, _ in rows), seeded_at, start, end)
    word: dict[str, bool | None] = {"on": True, "off": False, "unknown": None}
    return [(low, high, word[state]) for state, low, high in series.lane_intervals(seed, rows, unknown, start, end)]


def lamp_light(
    rows: Iterable[tuple[datetime, float | None, float | None]], sources: Sequence[tuple[datetime, str]]
) -> dict[datetime, float]:
    """The light the lamps went by in each minute, as lux on the roof.

    ``rows`` are (minute, roof, house) and ``sources`` is what the controller said, both in time order. ``house`` is the
    running average of the meter in the house, which begins again after a silence of five minutes; ``clock`` is no light
    at all. While the controller has said nothing for ten minutes the light is the roof's: so on every day before it
    began to say it.
    """
    light: dict[datetime, float] = {}
    average: float | None = None
    read, said = None, 0
    for minute, roof, house in rows:
        if house is None:
            if average is not None and minute - read >= HOUSE_LIGHT_SILENT:
                average = None
        else:
            if average is None:
                average = house
            else:  # the controller averages every second, also while no row was stored
                average += (house - average) * (1 - math.exp((read - minute) / HOUSE_LIGHT_AVERAGE))
            read = minute
        while said < len(sources) and sources[said][0] < minute + MINUTE:
            said += 1
        said_at, source = sources[said - 1] if said else (minute, "roof")
        if minute - said_at > OUTDOOR_SOURCE_FRESH:
            source = "roof"
        if source == "house" and average is not None:
            light[minute] = average * LUX_PER_HOUSE_UMOL
        elif source == "roof" and roof is not None:
            light[minute] = roof
    return light


def day_facts(
    spans: Sequence[tuple[datetime, datetime, bool | None]],
    lux: Mapping[datetime, float],
    policy: Mapping[str, float | None],
    day: date,
    now: datetime,
) -> LightingDay:
    """One circuit's day: on time and starts over the whole day, and the qualified minutes inside its window.

    A run counts as a start when the last known state before it was off."""
    day_start, day_end = series.denver_midnight(day), series.denver_midnight(day + timedelta(days=1))
    until = min(day_end, now)
    on_s = 0.0
    starts = 0
    before: bool | None = None
    for low, high, state in spans:
        if state:
            on_s += max(0.0, (min(high, until) - max(low, day_start)).total_seconds())
            if before is False and day_start <= low < until:
                starts += 1
        if state is not None:
            before = state

    def whole(field: str) -> int | None:
        value = policy.get(field)
        return None if value is None else int(round(value))

    lux_on, hysteresis = policy.get("lux_on"), policy.get("hysteresis")
    start_hour, cutoff_hour = whole("start_hour"), whole("cutoff_hour")
    window_min = qualified_min = None
    if lux_on is not None and start_hour is not None and cutoff_hour is not None:
        window_start, window_end = local_hour(day, start_hour), min(local_hour(day, cutoff_hour), until)
        window_min = qualified_min = 0
        lit = [(low, high) for low, high, state in spans if state and high > window_start and low < window_end]
        minute = window_start
        while minute < window_end:
            window_min += 1
            natural = lux.get(minute, 0.0) >= lux_on
            if natural or any(low < minute + MINUTE and high > minute for low, high in lit):
                qualified_min += 1
            minute += MINUTE
    lux_off = None if lux_on is None or hysteresis is None else lux_on + hysteresis
    return LightingDay(
        date=day,
        partial=until < day_end,
        on_s=int(round(on_s)),
        starts=starts,
        start_hour=start_hour,
        cutoff_hour=cutoff_hour,
        lux_on=lux_on,
        lux_off=lux_off,
        umol_on=None if lux_on is None else round(lux_on / LUX_PER_HOUSE_UMOL, 1),
        umol_off=None if lux_off is None else round(lux_off / LUX_PER_HOUSE_UMOL, 1),
        target_min=whole("target_min"),
        window_min=window_min,
        qualified_min=qualified_min,
    )


def window_days(from_: datetime, end: datetime) -> list[date]:
    """The America/Denver days that [from_, end) touches."""
    return (
        [start.astimezone(series.DENVER).date() for start in series.denver_day_starts(from_, end)]
        if from_ < end
        else []
    )


async def lighting_days(
    conn: asyncpg.Connection, from_: datetime, to: datetime, *, now: datetime | None = None
) -> LightingDays:
    """API-22 ``GET /v1/lighting``: each circuit's days over [from_, to), at most 31 days, up to now."""
    now = series._now(now)
    from_, to = series._validate_window(from_, to, series.MAX_STATES_WINDOW)
    days = window_days(from_, min(to, now))
    circuits: list[LightingCircuit] = []
    policy: dict[tuple[date, str], float | None] = {}
    seeds: dict[str, bool | None] = {}
    seeded_at: dict[str, datetime] = {}
    rows: dict[str, list[tuple[datetime, bool | None]]] = {}
    if days:
        first = series.denver_midnight(days[0])
        end = min(series.denver_midnight(days[-1] + timedelta(days=1)), now)
        ats = [min(series.denver_midnight(day + timedelta(days=1)), now) for day in days]
        names = [parameter(light, field) for light, _, _ in LIGHTS for field in POLICY_SUFFIXES]
        equipment = [name for _, name, _ in LIGHTS]
        async with series._read_transaction(conn):
            for row in await conn.fetch(POLICY_SQL, days, ats, POLICY_LOOKBACK, names):
                policy[(row["day"], row["parameter"])] = series._number(row["value"])
            seeds = {row["equipment"]: row["state"] for row in await conn.fetch(series.SEED_SQL, equipment, first)}
            seeded_at = {
                row["equipment"]: row["ts"]
                for row in await conn.fetch(series.LIGHT_SEED_SQL, equipment, first - series.LUTRON_FRESH, first)
            }
            for row in await conn.fetch(series.EQUIPMENT_ROWS_SQL, equipment, first, end):
                rows.setdefault(row["equipment"], []).append((row["ts"], row["state"]))
            sources = [
                (row["ts"], row["value"]) for row in await conn.fetch(SOURCE_SQL, LIGHT_SOURCE_ENTITY, first, end)
            ]
            minutes = await conn.fetch(LIGHT_SQL, first, end)
        lux = lamp_light(
            ((row["minute"], series._number(row["roof"]), series._number(row["house"])) for row in minutes), sources
        )
        for light, name, label in LIGHTS:
            spans = on_spans(seeds.get(name), seeded_at.get(name), rows.get(name, []), first, end)
            circuits.append(
                LightingCircuit(
                    light=light,
                    equipment=name,
                    label=label,
                    days=[
                        day_facts(
                            spans,
                            lux,
                            {field: policy.get((day, parameter(light, field))) for field in POLICY_SUFFIXES},
                            day,
                            now,
                        )
                        for day in days
                    ],
                )
            )
    else:
        circuits = [LightingCircuit(light=light, equipment=name, label=label, days=[]) for light, name, label in LIGHTS]
    return LightingDays(from_=from_, to=to, circuits=circuits)
