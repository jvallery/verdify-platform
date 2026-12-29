"""How many wall runs a week the pots need, worked out from the soil probes and the water meter (#2193).

The dashboard serves it (API-IRR-14, ``verdify_services.irrigation.need``) and the daily review names a difference that
lasts (``ingestor/tasks/heartbeat.py``).

The rule is the one that #2162 applies by hand. For each metered wall run and each trusted probe:

- before: the median of the 15 minutes that end at the start of the run;
- an hour later: the median of the 15 minutes that end an hour after the run;
- after: the median of the same 15 minutes as before, one day later;
- rise = after - before;
- daily fall = what the pot loses from then to the same 15 minutes before the next watering, divided by the days.

Runs needed a week = 7 x daily fall / (rise + daily fall), rounded up, over the last four metered runs. The mean of the
rises and the mean of the falls go into it. The number keeps a pot where it is, between 40 and 60 % at 06:00.

- A run into a pot that still held 50 % or more says ``still_wet``. A pot takes about 7 points from a run and holds about
  60 %; the rest runs off. In a full pot the rise only makes up for the fall since the last run, so the formula would
  confirm every schedule. Such a run gives a fall but no rise, and when it is the newest one there is no number: fewer
  runs may do. The number comes back with the first run into a drier pot.
- A run that was open for less than half of the shortest schedule's time is not one of the four: a short test by hand
  leaves too little water in the pot to stand for a scheduled run, and would name a good emitter. It still ends the
  measurement of the run before it, like every watering.
- A run without a usable reading says ``not_measured``. So does one that is followed by another watering within a day.
- A run that raised the pot by less than 0.6 points, an hour later and a day later, says ``check_emitter``. When the
  newest usable run does, there is no number: more runs would not reach that pot. A run before a repair no longer counts
  once a later one reached it.
- Runs whose water the pot lost again within the day give no number either.
- With several trusted probes the driest pot decides: the largest number.

The number is a proposal. Nothing here writes, and nothing changes a schedule. Reading ``sensor_registry.trusted`` needs
the dashboard's login or the ingestor's; MCP's may not read it, so MCP has no twin of this read.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict

GREENHOUSE_ID = "vallery"
DENVER = ZoneInfo("America/Denver")
WALL_LINES = ("L01", "L02")
# The climate columns of the probes in the wall pots. ``climate.<column>`` is the sensor's id and its metric key.
# ``soil_moisture_south_2`` is not one of them: it is detached, and only its history is left.
WALL_PROBES = ("soil_moisture_south_1", "soil_moisture_west")
RUNS_USED = 4
MIN_RISE = 0.6
# From here on a pot has no room for a whole run: it holds about 60 % and takes about 7 points.
WET = 50.0
TARGET = (40.0, 60.0)
WINDOW = timedelta(minutes=15)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
# A window with fewer readings than this has no median: the probe was silent for most of it.
MIN_READINGS = 5
LOOKBACK = timedelta(days=60)
# The prewet, the feed and the flush of one fertilized run are one watering.
SAME_WATERING = timedelta(hours=2)
# The wall runs read for the four metered ones: an unmetered run in between is skipped, not counted.
CANDIDATES = 12
# The daily review names a difference that has stood this long.
LASTING = timedelta(days=14)
# A meter delta ends at most this long after the run whose water it holds (``verdify_services.irrigation.runs``).
MAX_DELTA_SPAN = timedelta(minutes=5)

RunStatus = Literal["measured", "still_wet", "check_emitter", "not_measured"]
NeedStatus = Literal["needs", "still_wet", "check_emitter", "not_measured"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProbeReading(_Model):
    probe: str
    status: RunStatus
    before_pct: float | None
    hour_pct: float | None
    after_pct: float | None
    rise_pct: float | None
    fall_pct_per_day: float | None


class NeedRun(_Model):
    started_at: AwareDatetime
    gal: int
    readings: list[ProbeReading]


class ProbeNeed(_Model):
    probe: str
    status: NeedStatus
    runs_needed: int | None
    morning_pct: float | None


class WateringNeed(_Model):
    """API-IRR-14's answer. ``runs`` are the metered runs the number rests on, newest first."""

    status: NeedStatus
    runs_needed: int | None
    runs_scheduled: int
    target_low_pct: float
    target_high_pct: float
    probes: list[ProbeNeed]
    runs: list[NeedRun]


# ── Pure rules ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Watering:
    """The ledger rows of one wall run: its stages, oldest first."""

    rows: tuple[Mapping[str, Any], ...]

    @property
    def start(self) -> datetime:
        return self.rows[0]["started_at"]

    @property
    def end(self) -> datetime:
        return max(row["ended_at"] for row in self.rows)

    @property
    def open_s(self) -> int:
        return sum(row["open_s"] for row in self.rows)


def waterings(rows: Sequence[Mapping[str, Any]]) -> list[Watering]:
    """Ledger rows, oldest first, as waterings: a row that starts within two hours of the last one's end joins it."""
    out: list[Watering] = []
    for row in rows:
        if out and row["started_at"] - out[-1].end <= SAME_WATERING:
            out[-1] = Watering((*out[-1].rows, row))
        else:
            out.append(Watering((row,)))
    return out


def watering_gallons(item: Watering, deltas: Sequence[Mapping[str, Any]]) -> int | None:
    """The gallons that API-IRR-11 shows for these rows: the meter's deltas that overlap one of them, each once, half up.
    None without a delta, and when another open relay shared one."""
    own = [
        delta
        for delta in deltas
        if delta["prior_ts"] is not None
        and any(
            row["started_at"] < delta["ts"] <= row["ended_at"] + MAX_DELTA_SPAN and delta["prior_ts"] < row["ended_at"]
            for row in item.rows
        )
    ]
    if not own or any(delta["attribution_class"] == "ambiguous_overlap" for delta in own):
        return None
    total = sum(
        (Decimal(str(delta["delta_gal"])) for delta in own if delta["attribution_class"] == "meter_attributed"),
        Decimal(0),
    )
    return int(total.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def probe_reading(
    probe: str,
    before: float | None,
    hour: float | None,
    after: float | None,
    later: float | None,
    days: float | None,
) -> ProbeReading:
    """One probe over one run. ``hour`` is the median an hour after it. ``after`` is None too when the next watering came within a day. ``later`` is the median
    before the next watering, or now, ``days`` after ``after``."""
    rise = None if before is None or after is None else round(after - before, 1)
    fall = None
    if rise is not None and later is not None and days is not None and days >= 1:
        fall = round((after - later) / days, 2)
    status: RunStatus
    if before is not None and before >= WET:
        status = "still_wet"
    elif before is None or rise is None:
        status = "not_measured"
    elif rise >= MIN_RISE:
        status = "measured"
    elif hour is None:
        status = "not_measured"
    else:
        status = "measured" if hour - before >= MIN_RISE else "check_emitter"
    return ProbeReading(
        probe=probe,
        status=status,
        before_pct=before,
        hour_pct=hour,
        after_pct=after,
        rise_pct=rise,
        fall_pct_per_day=fall,
    )


def runs_needed(rise: float, fall: float) -> int | None:
    """7 x fall / (rise + fall), rounded up; at most 7. A pot that does not dry needs none. None when a run leaves too
    little in the pot to count on."""
    rise, fall = max(rise, 0.0), max(fall, 0.0)
    if rise + fall < MIN_RISE:
        return None
    return math.ceil(round(7 * fall / (rise + fall), 6))


def probe_need(readings: Sequence[ProbeReading]) -> tuple[NeedStatus, int | None]:
    """One probe's answer from its last four runs, newest first."""
    usable = [item for item in readings if item.status != "not_measured"]
    if not usable:
        return "not_measured", None
    if usable[0].status == "still_wet":
        return "still_wet", None
    if usable[0].status == "check_emitter":
        return "check_emitter", None
    # A wet pot dries like any other, so its fall counts; its rise doesn't.
    falls = [
        item.fall_pct_per_day for item in usable if item.status != "check_emitter" and item.fall_pct_per_day is not None
    ]
    rises = [item.rise_pct for item in usable if item.status == "measured" and item.rise_pct is not None]
    number = runs_needed(sum(rises) / len(rises), sum(falls) / len(falls)) if falls else None
    return ("not_measured", None) if number is None else ("needs", number)


def wall_need(probes: Sequence[ProbeNeed]) -> tuple[NeedStatus, int | None]:
    """The driest pot decides. Without a number, a pot that the water does not reach comes first, then one that is
    still wet, then a silent probe."""
    numbers = [item.runs_needed for item in probes if item.runs_needed is not None]
    if numbers:
        return "needs", max(numbers)
    if any(item.status == "check_emitter" for item in probes):
        return "check_emitter", None
    if any(item.status == "still_wet" for item in probes):
        return "still_wet", None
    return "not_measured", None


def scheduled_runs(slots: Sequence[Mapping[str, Any]]) -> int:
    """The planned wall runs of a week: one for each weekday of each enabled schedule."""
    return sum(int(slot["days"]).bit_count() for slot in slots if slot["enabled"])


def shortest_open_s(slots: Sequence[Mapping[str, Any]]) -> float:
    """Half the open time of the shortest enabled schedule (of any, when none is enabled): a shorter run is a test."""
    planned = [slot["planned_s"] for slot in slots if slot["enabled"]] or [slot["planned_s"] for slot in slots]
    return min(planned, default=0) / 2


# ── Database (bounded; parameters only) ─────────────────────────────────────

_WATERINGS_SQL = """
SELECT id, line_id, slot_id, cause, open_s, started_at, ended_at
  FROM irrigation_ledger
 WHERE greenhouse_id = $1 AND line_id = ANY($2::text[]) AND open_s > 0
   AND started_at > $3::timestamptz - $4::interval AND ended_at <= $3
 ORDER BY started_at, id
"""

_DELTAS_SQL = """
SELECT ts, prior_ts, delta_gal, attribution_class
  FROM v_water_event_attribution
 WHERE greenhouse_id = $1 AND ts > $2::timestamptz AND ts <= $3::timestamptz
"""

_SCHEDULED_SQL = """
SELECT days, enabled, updated_at, prewet_s + on_s * count + flush_s AS planned_s
  FROM irrigation_slot
 WHERE greenhouse_id = $1 AND line_id = ANY($2::text[]) AND NOT degraded_only
"""

_TRUSTED_SQL = "SELECT sensor_id FROM sensor_registry WHERE sensor_id = ANY($1::text[]) AND trusted"

_MEDIANS_SQL = (
    "SELECT w.at, m.* FROM unnest($1::timestamptz[]) AS w(at) CROSS JOIN LATERAL (SELECT "
    + ", ".join(
        f"CASE WHEN count({probe}) >= {MIN_READINGS} THEN "
        f"round((percentile_cont(0.5) WITHIN GROUP (ORDER BY {probe}))::numeric, 1)::float8 END AS {probe}"
        for probe in WALL_PROBES
    )
    + " FROM climate WHERE ts >= w.at AND ts < w.at + $2::interval) AS m"
)


async def _gallons(conn, item: Watering) -> int | None:
    rows = await conn.fetch(_DELTAS_SQL, GREENHOUSE_ID, item.start, item.end + MAX_DELTA_SPAN)
    return watering_gallons(item, rows)


async def _metered(conn, items: Sequence[Watering], shortest_s: float) -> list[tuple[int, int]]:
    """The places and gallons of the last four waterings that were long enough and that the meter saw, newest first."""
    out: list[tuple[int, int]] = []
    places = [place for place, item in enumerate(items) if item.open_s >= shortest_s]
    for place in reversed(places[-CANDIDATES:]):
        gal = await _gallons(conn, items[place])
        if gal:
            out.append((place, gal))
            if len(out) == RUNS_USED:
                break
    return out


def _morning(at: datetime) -> datetime:
    """06:00 local of the newest day whose 06:00 reading is complete."""
    day = at.astimezone(DENVER).date()
    start = datetime.combine(day, time(6), tzinfo=DENVER)
    return start if start + WINDOW <= at else datetime.combine(day - DAY, time(6), tzinfo=DENVER)


async def _need_at(conn, at: datetime) -> WateringNeed:
    ids = {f"climate.{probe}": probe for probe in WALL_PROBES}
    trusted = {ids[row["sensor_id"]] for row in await conn.fetch(_TRUSTED_SQL, list(ids))}
    items = waterings(await conn.fetch(_WATERINGS_SQL, GREENHOUSE_ID, list(WALL_LINES), at, LOOKBACK))
    slots = await conn.fetch(_SCHEDULED_SQL, GREENHOUSE_ID, list(WALL_LINES))
    metered = await _metered(conn, items, shortest_open_s(slots))

    # The start of each window: before a run, an hour after it, a day later, and before what ends the fall (the next
    # watering, or now).
    windows: dict[int, tuple[datetime, datetime | None, datetime | None, datetime | None]] = {}
    for place, _gal in metered:
        before = items[place].start - WINDOW
        after = before + DAY
        following = items[place + 1].start if place + 1 < len(items) else at
        measurable = after + WINDOW <= following
        hour = items[place].end + HOUR
        windows[place] = (
            before,
            hour - WINDOW if hour <= at else None,
            after if measurable else None,
            following - WINDOW if measurable else None,
        )
    morning = _morning(at)
    wanted = {morning, *(start for row in windows.values() for start in row if start is not None)}
    medians = {row["at"]: row for row in await conn.fetch(_MEDIANS_SQL, sorted(wanted), WINDOW)}

    def median(start: datetime | None, probe: str) -> float | None:
        return None if start is None else medians[start][probe]

    shown = [probe for probe in WALL_PROBES if probe in trusted]
    by_probe: dict[str, list[ProbeReading]] = {probe: [] for probe in shown}
    runs: list[NeedRun] = []
    for place, gal in metered:
        before, hour, after, later = windows[place]
        days = None if after is None or later is None else (later - after) / DAY
        readings = [
            probe_reading(
                probe, median(before, probe), median(hour, probe), median(after, probe), median(later, probe), days
            )
            for probe in shown
        ]
        for reading in readings:
            by_probe[reading.probe].append(reading)
        runs.append(NeedRun(started_at=items[place].start, gal=gal, readings=readings))

    probes = []
    for probe in shown:
        status, number = probe_need(by_probe[probe])
        probes.append(ProbeNeed(probe=probe, status=status, runs_needed=number, morning_pct=median(morning, probe)))
    status, number = wall_need(probes)
    return WateringNeed(
        status=status,
        runs_needed=number,
        runs_scheduled=scheduled_runs(slots),
        target_low_pct=TARGET[0],
        target_high_pct=TARGET[1],
        probes=probes,
        runs=runs,
    )


async def need(conn) -> WateringNeed:
    """API-IRR-14 ``GET /v1/irrigation/need``, in one read-only snapshot."""
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        return await _need_at(conn, await conn.fetchval("SELECT now()"))


async def lasting_difference(conn) -> WateringNeed | None:
    """Today's need when it has differed from the schedule for two weeks, else None: the needed number was another one
    today, a week ago and two weeks ago, and nobody changed a wall schedule in between."""
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        at = await conn.fetchval("SELECT now()")
        slots = await conn.fetch(_SCHEDULED_SQL, GREENHOUSE_ID, list(WALL_LINES))
        if any(slot["updated_at"] > at - LASTING for slot in slots):
            return None
        today = await _need_at(conn, at)
        for moment in (today, await _need_at(conn, at - LASTING / 2), await _need_at(conn, at - LASTING)):
            if moment.runs_needed is None or moment.runs_needed == moment.runs_scheduled:
                return None
        return today
