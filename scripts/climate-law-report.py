#!/usr/bin/env python3
"""Compare the greenhouse in two periods on days with about the same weather, and print one Markdown report (#2120).

    scripts/climate-law-report.py --before 2026-10-17 2026-11-13 --after 2026-11-18 2026-12-23 > report.md

It only reads the production database, through scripts/verdify-db.sh. The same dates give the same text. The report says
itself how days are matched, how the uncertainty is made and when a figure is called better or worse.
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import re
import subprocess
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from itertools import chain
from pathlib import Path
from statistics import fmean
from typing import NamedTuple
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DENVER = ZoneInfo("America/Denver")

# Two days have about the same weather when none of these is further apart: the mean outdoor temperature (F), the mean
# water in the outdoor air (grams per cubic metre) and the sun of the day (kWh per square metre).
LIMITS = {"outdoor": 5.0, "moisture": 1.0, "sun": 1.5}
ENOUGH = 0.9  # A day counts for a figure when this share of its record is there.
RUN = 3  # Neighbouring days are alike, so the uncertainty leaves out runs of this many days.
# Student's t: the number of standard errors that holds 19 of 20 cases, for 1, 2, 3 ... degrees of freedom.
T95 = (12.71, 4.30, 3.18, 2.78, 2.57, 2.45, 2.36, 2.31, 2.26, 2.23, 2.20, 2.18, 2.16, 2.14, 2.13, 2.12, 2.11, 2.10)

# The climate law and this band of the owner both began on this day. Every day is graded by this band: its values are for
# sunrise, solar noon, sunset and solar midnight.
SINCE = date(2026, 11, 16)
BAND = {
    "temp_low": (62.5, 71.8, 70.0, 60.7),
    "temp_high": (72.5, 85.8, 84.0, 70.7),
    "vpd_low": (0.755, 0.862, 0.845, 0.738),
    "vpd_high": (1.29, 1.39, 1.37, 1.27),
}
WALLS = ("north", "west", "east")
RELAYS = {
    "heat1": "Electric heater",
    "heat2": "Gas furnace",
    "fan1": "Fan 1",
    "fan2": "Fan 2",
    "vent": "Vent",
    "fog": "Fogger",
    "mister_center": "Orchids' mist",
    "mister_south": "South wall mist",
    "mister_west": "West wall mist",
    "drip_wall": "Wall drip",
    "drip_center": "Center drip",
}
NOT_JUDGED = ("heat1_run_h", "mister", "drip")  # the owner's main heat, and the relays that run by a timer


class Figure(NamedTuple):
    key: str
    name: str
    digits: int
    good: int  # 1: more is better, -1: less is better, 0: not judged


MAIN = (
    Figure("band_day", "Time in the band by day (%)", 0, 1),
    Figure("band_night", "Time in the band by night (%)", 0, 1),
    Figure("dry_minutes", "Dry time from midnight to 06:00 (minutes)", 0, 1),
    Figure("dried", "Nights that dried out (% of nights)", 0, 0),
    Figure("starts", "Starts of the six climate relays", 0, -1),
    Figure("gas", "Gas (therms, estimate)", 1, -1),
    Figure("water", "Water for fog and mist (gallons)", 0, -1),
    Figure("electricity", "Electricity (kWh)", 1, 0),
)
UPDATE = (
    Figure("cold_north", "North wall too cold (% of the time)", 0, -1),
    Figure("cold_west", "West wall too cold (% of the time)", 0, -1),
    Figure("fog_starts", "Fog bursts", 0, -1),
    Figure("too_cold", "Drying refused as too cold (over 10 minutes, cost inside the limit)", 1, -1),
)
GAPS = (Figure("gaps", "Link gaps, on all days whatever the weather", 1, -1),)
EACH_RELAY = tuple(
    Figure(f"{relay}_{what}", f"{name}, {unit}", digits, 0 if f"{relay}_{what}".startswith(NOT_JUDGED) else -1)
    for relay, name in RELAYS.items()
    for what, unit, digits in (("starts", "starts", 0), ("run_h", "hours", 1))
)

# Each query gives at most one row for each local day. {start} and {end} are the local midnights around a period.
LOCAL_DAY = "(ts AT TIME ZONE 'America/Denver')::date"
RECORD = f"""
SELECT r.date, r.counter_sample_pct, r.meter_coverage_pct, r.water_complete, r.starts_climate, r.therms_est,
       r.kwh_metered_24h, r.wetting_gal, s.runtime_grow_light_main_min / 60 AS lamp_h,
       (SELECT (max(created_at) AT TIME ZONE 'America/Denver')::date FROM desired_state
        WHERE param LIKE 'band%' AND created_at < (r.date + 1)::timestamp AT TIME ZONE 'America/Denver') AS band_set,
       {", ".join(f"r.{relay}_starts, r.{relay}_run_h" for relay in RELAYS)}
FROM v_daily_record r LEFT JOIN daily_summary s USING (date)
WHERE r.complete AND r.date BETWEEN '{{first}}' AND '{{last}}'"""
# One record a minute says why the law does not dry (dr), what drying costs (e) and the limit of this cost (lim).
REFUSALS = f"""
WITH record AS (
  SELECT ts, least(lead(ts) OVER (ORDER BY ts) - ts, interval '3 minutes') AS held,
         coalesce(value::jsonb->>'dr' = 'too_cold'
                  AND (value::jsonb->>'e')::float <= (value::jsonb->>'lim')::float, false) AS refused
  FROM system_state WHERE entity = 'climate_law_state' AND ts >= {{start}} AND ts < {{end}}
), numbered AS (
  SELECT *, count(*) FILTER (WHERE NOT refused) OVER (ORDER BY ts) AS episode FROM record
), long AS (
  SELECT min(ts) AS ts FROM numbered WHERE refused GROUP BY episode HAVING sum(held) > interval '10 minutes'
)
SELECT * FROM (SELECT {LOCAL_DAY} AS date, count(*) AS law_records FROM record GROUP BY 1) a
LEFT JOIN (SELECT {LOCAL_DAY} AS date, count(*) AS too_cold FROM long GROUP BY 1) b USING (date)"""
CONTROLLER = f"""
SELECT {LOCAL_DAY} AS date, min(heap_min_free_kb) AS free_kb, string_agg(DISTINCT firmware_version, ' ') AS programs
FROM diagnostics WHERE ts >= {{start}} AND ts < {{end}} GROUP BY 1"""
# A gap after a start of the recorder itself says nothing about the link.
LINK_GAPS = f"""
SELECT {LOCAL_DAY} AS date, count(*) AS gaps
FROM (SELECT start_ts AS ts FROM data_gaps WHERE duration_s >= 60 AND reason <> 'ingestor_process_restart'
        AND start_ts >= {{start}} AND start_ts < {{end}}) gap GROUP BY 1"""
MIST = f"""
SELECT {LOCAL_DAY} AS date, count(*) AS mist_pulses,
       count(*) FILTER (WHERE (ts AT TIME ZONE 'America/Denver')::time >= '16:00') AS late_pulses
FROM (SELECT ts, state, lag(state) OVER (ORDER BY ts) AS was FROM equipment_state
      WHERE equipment = 'mister_center' AND ts >= {{start}} AND ts < {{end}}) edge
WHERE state AND was IS DISTINCT FROM true GROUP BY 1"""
# Every five minutes of the period, also those without a reading. Phase 0 is sunrise, 1 solar noon, 2 sunset, 3 midnight.
STEPS = f"""
SELECT extract(epoch FROM t)::bigint AS t, fn_solar_phase(t + interval '150 seconds') AS phase, outdoor, outdoor_rh, sun, wind, steers_by,
       {", ".join(f"temp_{wall}, vpd_{wall}" for wall in (*WALLS, "south"))}
FROM generate_series({{start}}, {{end}} - interval '5 minutes', interval '5 minutes') t LEFT JOIN (
  SELECT date_bin('5 minutes', ts, '2000-01-01 00:00+00') AS bin, avg(outdoor_temp_f) AS outdoor,
         avg(outdoor_rh_pct) AS outdoor_rh, avg(solar_irradiance_w_m2) AS sun, avg(wind_speed_mph) AS wind,
         avg(temp_avg) AS steers_by,
         {", ".join(f"avg(temp_{wall}) AS temp_{wall}, avg(vpd_{wall}) AS vpd_{wall}" for wall in (*WALLS, "south"))}
  FROM climate WHERE greenhouse_id = 'vallery' AND ts >= {{start}} AND ts < {{end}}
    AND ts NOT IN (SELECT ts FROM fn_climate_frozen_rows({{start}}, {{end}}))
  GROUP BY 1) reading ON bin = t ORDER BY 1"""


# --- Reading ---------------------------------------------------------------------------------------------------------


def rows(sql: str) -> list[dict]:
    """Run one read-only query on the production database."""
    command = [str(ROOT / "scripts/verdify-db.sh"), "prod", "-X", "-q", "--csv", "-v", "ON_ERROR_STOP=1"]
    command += ["-c", "SET default_transaction_read_only = on; SET statement_timeout = '30s'"]
    command += ["-c", "SET max_parallel_workers_per_gather = 0", "-c", sql]
    out = subprocess.run(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True, text=True, timeout=120
    ).stdout
    return [{name: value or None for name, value in row.items()} for row in csv.DictReader(io.StringIO(out))]


def read(first: date, last: date) -> list[dict]:
    """The complete days of a period, each with its weather and its figures."""
    midnight = "(timestamp '{}' AT TIME ZONE 'America/Denver')".format
    period = {"first": first, "last": last, "start": midnight(first), "end": midnight(last + timedelta(days=1))}
    records = {date.fromisoformat(row["date"]): row for row in rows(RECORD.format(**period))}
    for sql in (REFUSALS, CONTROLLER, LINK_GAPS, MIST):
        for row in rows(sql.format(**period)):
            records.get(date.fromisoformat(row["date"]), {}).update(row)
    steps = by_local_day(rows(STEPS.format(**period)))
    return [day_values(day, records[day], steps[day]) for day in sorted(records)]


def by_local_day(steps: list[dict]) -> dict[date, list[dict]]:
    """Sort five-minute steps into the calendar days of the greenhouse, which are 23, 24 or 25 hours long."""
    days = defaultdict(list)
    for step in steps:
        numbers = {name: None if value is None else float(value) for name, value in step.items()}
        numbers["local"] = datetime.fromtimestamp(numbers["t"], DENVER)
        days[numbers["local"].date()].append(numbers)
    return days


# --- One day ---------------------------------------------------------------------------------------------------------


def band(edge: str, phase: float) -> float:
    """An edge of the band at one moment: the smooth daily curve through its four values."""
    rise, noon, sunset, midnight = BAND[edge]
    turn = math.pi * phase / 2
    return (
        (rise + noon + sunset + midnight) / 4
        + (rise - sunset) / 2 * math.cos(turn)
        + (noon - midnight) / 2 * math.sin(turn)
        + (rise - noon + sunset - midnight) / 4 * math.cos(2 * turn)
    )


def in_band(step: dict) -> float | None:
    """Share of the three walls where temperature and humidity (VPD) are both inside the band."""
    walls = [(step[f"temp_{wall}"], step[f"vpd_{wall}"]) for wall in WALLS]
    if None in chain(*walls):
        return None
    t_low, t_high, v_low, v_high = (band(edge, step["phase"]) for edge in BAND)
    return fmean(t_low <= t <= t_high and v_low <= v <= v_high for t, v in walls)


def dry_air(step: dict) -> bool | None:
    """Dry enough to dry the plants at night: the mean VPD of the three walls is at least 0.74 and the band's low edge."""
    vpd = [step[f"vpd_{wall}"] for wall in WALLS]
    return None if None in vpd else fmean(vpd) >= max(band("vpd_low", step["phase"]), 0.74)


def too_cold(step: dict, wall: str) -> bool | None:
    return None if step[f"temp_{wall}"] is None else step[f"temp_{wall}"] < band("temp_low", step["phase"])


def lead(step: dict) -> float | None:
    """How far the reading the controller steers by lies above the mean of the three walls."""
    walls = [step[f"temp_{wall}"] for wall in WALLS]
    return None if None in (*walls, step["steers_by"]) else step["steers_by"] - fmean(walls)


def moisture(step: dict) -> float | None:
    """Grams of water in a cubic metre of outdoor air (Magnus formula)."""
    if step["outdoor"] is None or step["outdoor_rh"] is None:
        return None
    celsius = (step["outdoor"] - 32) / 1.8
    pressure = step["outdoor_rh"] / 100 * 6.112 * math.exp(17.62 * celsius / (243.12 + celsius))
    return 216.7 * pressure / (273.15 + celsius)


def average(steps: list[dict], value: Callable[[dict], float | None], scale: float = 1) -> float | None:
    """The mean over the recorded steps, or None when fewer than ENOUGH of all steps are recorded."""
    found = [x for step in steps if (x := value(step)) is not None]
    return scale * fmean(found) if steps and len(found) >= ENOUGH * len(steps) else None


def day_values(day: date, record: dict, steps: list[dict]) -> dict:
    """The weather and the figures of one day. A figure is None when too much of its record is missing."""

    def value(key: str, recorded: bool = True) -> float | None:
        return float(record[key]) if recorded and record.get(key) is not None else None

    relays = (value("counter_sample_pct") or 0) >= 100 * ENOUGH
    law = (value("law_records") or 0) > ENOUGH * 5 * len(steps)
    night = [step for step in steps if step["local"].hour < 6]
    dry_minutes = None if average(night, dry_air) is None else 5.0 * sum(dry_air(step) or 0 for step in night)
    return {
        "day": day,
        "outdoor": average(steps, lambda step: step["outdoor"]),
        "moisture": average(steps, moisture),
        "sun": average(steps, lambda step: step["sun"], len(steps) / 12 / 1000),
        "band_day": average([step for step in steps if step["phase"] < 2], in_band, 100),
        "band_night": average([step for step in steps if step["phase"] >= 2], in_band, 100),
        "cold_north": average(steps, lambda step: too_cold(step, "north"), 100),
        "cold_west": average(steps, lambda step: too_cold(step, "west"), 100),
        "dry_minutes": dry_minutes,
        "dried": None if dry_minutes is None else 100.0 * (dry_minutes >= 240),
        **{f"{relay}_{what}": value(f"{relay}_{what}", relays) for relay in RELAYS for what in ("starts", "run_h")},
        "starts": value("starts_climate", relays),
        "gas": value("therms_est", relays),
        "electricity": value("kwh_metered_24h", (value("meter_coverage_pct") or 0) >= 100 * ENOUGH),
        "water": value("wetting_gal", record["water_complete"] == "t"),
        "too_cold": (value("too_cold") or 0.0) if law else None,
        "gaps": value("gaps") or 0.0,
        "free_kb": value("free_kb"),
        "programs": (record.get("programs") or "").split(),
        "south_probe": average(steps, lambda step: step["temp_south"]) is not None,
        "lead": average(steps, lead),
        "timed_mist": (value("mist_pulses") or 0) >= 30,  # the timer gives 60 pulses a day
        "short_mist": (value("mist_pulses") or 0) >= 30 and (value("late_pulses") or 0) < 10,
        "wall_water": bool(value("drip_wall_starts")),
        "climate_law": day > SINCE,
        "same_band": day > SINCE and record["band_set"] == SINCE.isoformat(),
        "lamp_h": value("lamp_h"),
        "wind": average(steps, lambda step: step["wind"]),
    }


# --- Comparing -------------------------------------------------------------------------------------------------------


class Result(NamedTuple):
    before: float  # mean over the days after of the mean of their partners
    after: float
    weather: float  # what the rest of the weather difference explains
    difference: float  # after - before - weather
    pairs: list[tuple[dict, list[dict]]]  # each day after with its partners


def compare(before: list[dict], after: list[dict], key: str, limits: dict = LIMITS) -> Result | None:
    """Each day after against the mean of all days before with about the same weather."""
    before, after = ([day for day in days if day[key] is not None] for days in (before, after))
    pairs = []
    for day in after:
        partners = [old for old in before if all(abs(day[name] - old[name]) <= limits[name] for name in limits)]
        if partners:
            pairs.append((day, partners))
    if not pairs or len(before) + len(after) < 10:
        return None
    old, new, _ = mean_pair(pairs, key)
    slope = slopes([before, after], key, limits)
    weather = sum(slope[name] * mean_pair(pairs, name)[2] for name in limits)
    return Result(old, new, weather, new - old - weather, pairs)


def mean_pair(pairs: list, name: str) -> tuple[float, float, float]:
    """Mean of the partners, mean of the days after, and the step between them."""
    old, new = fmean(fmean(p[name] for p in partners) for _, partners in pairs), fmean(day[name] for day, _ in pairs)
    return old, new, new - old


def slopes(periods: list[list[dict]], key: str, limits: dict) -> dict[str, float]:
    """How much a figure changes with each part of the weather inside the two periods (least squares)."""
    centred = [[] for _ in (*limits, key)]
    for days in periods:
        for column, name in zip(centred, (*limits, key), strict=True):
            middle = fmean(day[name] for day in days)
            column += [day[name] - middle for day in days]
    equations = [[math.sumprod(a, b) for b in centred] for a in centred[:-1]]
    for i, row in enumerate(equations):
        row[:] = [x / row[i] for x in row]
        for other in equations[:i] + equations[i + 1 :]:
            other[:] = [x - other[i] * y for x, y in zip(other, row, strict=True)]
    return {name: row[-1] for name, row in zip(limits, equations, strict=True)}


def uncertainty(before: list[dict], after: list[dict], key: str, limits: dict = LIMITS) -> float | None:
    """Half the width of the range that holds the true difference in 19 of 20 cases; None when the days are too few.

    Leave out one run of RUN neighbouring days, compare again, and see how far the difference moves (a jackknife over
    runs of days, in each period). A day before that serves many days after moves them all, so its weight is counted.
    """
    full = compare(before, after, key, limits)
    if full is None:
        return None
    compared = {day["day"] for after_day, partners in full.pairs for day in (after_day, *partners)}
    total = weight = 0.0
    for days in (before, after):
        run = {day["day"]: (day["day"] - days[0]["day"]).days // RUN for day in days}
        moved = []
        for left_out in sorted(set(run.values())):
            rest = [day for day in days if run[day["day"]] != left_out]
            again = compare(rest, after, key, limits) if days is before else compare(before, rest, key, limits)
            if again is None:
                return None
            moved.append(again.difference)
        free = len({run[day] for day in run if day in compared}) - 1  # only runs with compared days carry evidence
        if not free:
            return None
        variance = sum((x - fmean(moved)) ** 2 for x in moved) * (len(moved) - 1) / len(moved)
        total += variance
        weight += variance**2 / free
    if not total:
        return None
    freedom = max(1, int(total**2 / weight + 1e-9))  # Welch
    return T95[min(freedom, len(T95)) - 1] * math.sqrt(total)


def verdict(figure: Figure, result: Result | None, error: float | None) -> str:
    """The one rule: the difference is larger than its uncertainty, with the weather taken out and also without."""
    if not figure.good:
        return "not judged"
    if result is None or error is None:
        return "not decided"
    plain = result.after - result.before
    if min(abs(plain), abs(result.difference)) <= error or plain * result.difference < 0:
        return "not decided"
    return "better" if plain * figure.good > 0 else "worse"


# --- Writing ---------------------------------------------------------------------------------------------------------


def signed(value: float, digits: int) -> str:
    text = f"{value:+.{digits}f}"
    return text.lstrip("+-") if float(text) == 0 else text.replace("-", "−")


def short(days: Iterable[date]) -> str:
    return ", ".join(f"{day.day} {day:%b}" for day in days) or "none"


def span(first: date, last: date) -> str:
    return f"{first.day} {first:%B}{f' {first.year}' * (first.year != last.year)} to {last.day} {last:%B %Y}"


def table(header: str, lines: list[list[str]]) -> str:
    names = header.split(" | ")
    return "\n".join("| " + " | ".join(line) + " |" for line in (names, ["---"] + ["---:"] * (len(names) - 1), *lines))


def flow(text: str) -> str:
    """One line for each paragraph: a GitHub comment breaks the text at every end of a line."""
    return re.sub(r" +\n", "\n", re.sub(r"(?<!\n)\n *(?=[^\s|#-])", " ", text))


def mean_of(days: list[dict], key: str, digits: int) -> str:
    """The plain mean of a figure over some days."""
    found = [day[key] for day in days if day[key] is not None]
    return f"{fmean(found):z.{digits}f}" if found else "no data"


def figures(chosen: Iterable[Figure], before: list[dict], after: list[dict], limits: dict = LIMITS) -> list[list[str]]:
    """The table lines of some figures. The last cell is the verdict."""
    lines = []
    for figure in chosen:
        result, error = compare(before, after, figure.key, limits), uncertainty(before, after, figure.key, limits)
        n = figure.digits
        if result:
            shown = [f"{result.before:.{n}f}", f"{result.after:.{n}f}"]
            counts = len({day["day"] for _, partners in result.pairs for day in partners}), len(result.pairs)
            weather = signed(result.weather, n) if limits else "–"
            difference = f"{signed(result.difference, n)} ± {'?' if error is None else f'{error:.{n}f}'}"
            if figure.key == "dried":  # the weather cannot be taken out of a yes or no
                weather, difference = "–", signed(result.after - result.before, n)
        else:  # nothing to compare: show each period by itself
            shown = [mean_of(days, figure.key, n) for days in (before, after)]
            counts = [sum(day[figure.key] is not None for day in days) for days in (before, after)]
            weather, difference = "–", "no data on one side" if "no data" in shown else "too few days"
        call = verdict(figure, result, error)
        lines.append([figure.name, *shown, weather, difference, f"{counts[0]} / {counts[1]}", call])
    return lines


def report(periods: list[tuple[date, date]], before: list[dict], after: list[dict]) -> str:
    """The whole report, from the complete days of the two periods."""
    old, new = ([day for day in days if None not in [day[name] for name in LIMITS]] for days in (before, after))
    # The orchids' evening mist gets shorter inside the period after (#2162). While such days are few, they stand apart.
    early = [day for day in after if day["short_mist"]]
    apart = early if 2 * len(early) < len(after) else []
    new = [day for day in new if day not in apart]
    matched = compare(old, new, "outdoor")
    if not matched:
        raise SystemExit("Nothing to compare: too few days, or no day before with the weather of a day after.")
    links = defaultdict(list)
    for day, partners in matched.pairs:
        for partner in partners:
            links[day["day"]].append(partner["day"])
            links[partner["day"]].append(day["day"])
    compared = [[day for day in days if day["day"] in links] for days in (old, new)]
    outdoor = [[day["outdoor"] for day in days if day["outdoor"] is not None] for days in (compared[1], after)]
    rest = [signed(mean_pair(matched.pairs, name)[2], 1) for name in LIMITS]

    main = figures(MAIN, old, new)
    calls = {"better": [], "worse": [], "not decided": [], "not judged": []}
    for line in main:
        calls[line[-1]].append(line[0].split(" (")[0].lower())
    whole = "not decided"
    for call, opposite in (("better", "worse"), ("worse", "better")):
        if len(calls[call]) >= 2 and not calls[opposite]:  # one figure alone can be chance
            whole = call

    ran = [figure for figure in EACH_RELAY if any(day[figure.key] for day in old + new)]
    silent = [name.lower() for relay, name in RELAYS.items() if not any(day[f"{relay}_starts"] for day in old + new)]
    memory = [[day["free_kb"] for day in days if day["free_kb"] is not None] for days in (before, after)]
    memory = [f"{min(values):.1f} KB" if values else "no data" for values in memory]

    def count(name: str, key: str) -> list[str]:
        return [name, *(f"{sum(day[key] for day in days)} of {len(days)}" for days in compared)]

    north, west = ([mean_of(days, key, 0) for days in (before, after)] for key in ("cold_north", "cold_west"))
    versions = [str(len({name for day in days for name in day["programs"]}) or "no data") for days in compared]
    others = [
        count("Days under the climate law of 16 November 2026", "climate_law"),
        count("Days on which the greenhouse was steered by the band used here", "same_band"),
        count("Days with readings of the south wall probe", "south_probe"),
        [
            "What the controller steers by, above the mean of the three walls (°F)",
            *(mean_of(days, "lead", 1) for days in compared),
        ],
        count("Days with the orchids' mist on its timer", "timed_mist"),
        count("Days on which this mist was over by about 16:00", "short_mist"),
        count("Days with water for the pots on the walls", "wall_water"),
        ["Hours of the main lamps a day", *(mean_of(days, "lamp_h", 1) for days in compared)],
        ["Mean wind outside (mph)", *(mean_of(days, "wind", 1) for days in compared)],
        ["Versions of the controller's program", *versions],
    ]
    evening = ""
    if apart:
        shown = {"outdoor": 0, "band_day": 0, "band_night": 0, "dry_minutes": 0, "starts": 0, "gas": 1}
        lines = [[short([day["day"]]), *(mean_of([day], key, n) for key, n in shown.items())] for day in apart]
        header = "Day | Outdoor mean (°F) | In the band by day (%) | By night (%) | Dry minutes | Relay starts | Gas (therms)"
        evening = f"Such days are not in the comparison above. So few days decide nothing.\n\n{table(header, lines)}"
    matched_lines = [
        [short([day["day"]]), *(f"{day[name]:.1f}" for name in LIMITS), short(links[day["day"]])]
        for day in chain(*reversed(compared))
    ]

    def holes(*keys: str) -> str:
        return short(day["day"] for day in before + after if any(day[key] is None for key in keys))

    alone = [day["day"] for day in new if day["day"] not in links]
    everyone = {first + timedelta(days=n) for first, last in periods for n in range((last - first).days + 1)}
    absent = sorted(everyone - {day["day"] for day in before + after})
    columns = "Mean of a day | Before | After | Weather | Difference | Days before / after | Verdict"
    (first_before, last_before), (first_after, last_after) = periods
    return flow(f"""# The greenhouse before and after, on days with about the same weather

Before: {span(first_before, last_before)}. After: {span(first_after, last_after)}. (#2120)

Made with `scripts/climate-law-report.py --before {first_before} {last_before} --after {first_after} {last_after}`.
The same command gives the same figures.

## Result

**As a whole: {whole}.** This is about the greenhouse as it ran in the two periods, not about the climate law alone. The
climate law is the set of rules by which the controller has steered heat, air and fog since 16 November 2026.

- Better: {", ".join(calls["better"]) or "none"}.
- Worse: {", ".join(calls["worse"]) or "none"}.
- Not decided: {", ".join(calls["not decided"]) or "none"}.

{len(compared[1])} of the {(last_after - first_after).days + 1} days after can be compared. They have a partner: a day
before with about the same weather. Their outdoor mean was {min(outdoor[0]):.0f} to {max(outdoor[0]):.0f} °F. All days
after had {min(outdoor[1]):.0f} to {max(outdoor[1]):.0f} °F. The partners are {len(compared[0])} of the
{(last_before - first_before).days + 1} days before, from {span(compared[0][0]["day"], compared[0][-1]["day"])}. The
report says nothing about weather that the compared days did not have.

{table(columns, main)}

- **Weather** is the part of the change that the weather explains. Difference = after − before − weather.
- **In the band**: temperature and humidity (as VPD, which says how dry the air is) are both inside the owner's band.
  The figure is the mean of the north, west and east wall. The south wall is left out, because its probe was missing
  until 14 November 2026. The day lasts from sunrise to sunset.
- **Dry time**: minutes in which the air at these three walls was dry enough to dry the plants. A night with 240 of
  them dried out.
- **Climate relays**: the electric heater, the gas furnace, two fans, the vent and the fogger.
- **Gas** is an estimate from the run hours of the furnace, because no gas meter is read.
- **Water** is metered. The orchids' mist takes about 30 gallons a day of it when its timer runs. If the timer runs in
  only one of the two periods, about 30 gallons of the difference come from it.
- **Electricity** is metered on two circuits. Nearly all of it is the electric heater. The lamps are not on this meter.

## What the comparison cannot tell apart

The compared days have about the same temperature, humidity and sun, but other things differ. A line that differs between
the two columns can be a cause of a difference above. The report cannot say which one it is. Slow changes, such as pots
that dry out, stay in the difference too.

The south wall probe sits in heated air. It came back on 14 November 2026. Until the controller update (#2121) the
controller steers by the mean of all four wall probes. When that reading lies above the mean of the three walls, they are
kept colder and damper (#2184).

{table("On the compared days | Before | After", others)}

## Relays

{table(columns, figures(ran, old, new))}

Never switched on in either period: {", ".join(silent) or "none"}.

## Figures for the controller update (#2121)

On all days, whatever the weather, the north wall was too cold for {north[0]} % of the time before and {north[1]} % after.
The west wall was too cold for {west[0]} % before and {west[1]} % after. The update should bring these two under 50 % and
under 25 %, and the lowest free memory to 16 KB or more. The table compares days with about the same weather, as above.

{table(columns, figures(UPDATE, old, new) + figures(GAPS, before, after, {}))}

- **Lowest free memory** of the controller: {memory[0]} before, {memory[1]} after. One lowest value has no uncertainty,
  so it gets no verdict. This reading and the versions above are kept for 180 days, all other figures for good.
- **Drying refused**: the controller wanted to dry the air at a cost inside the owner's limit, but the greenhouse was too
  cold to start. It has written down its reasons since 16 November 2026, so older days have no data.
- **Link gaps**: times without contact to the controller. The record holds only gaps of more than two minutes.

## Days with the shorter evening mist

With the shorter evening mist (#2162) the orchids' mist is over by about 16:00. That was so on {len(early)} of the
{len(after)} days after. {evening}

## How it is made

- **Days.** A day is a calendar day in Denver. All times are Denver time (MST, in summer MDT). A day counts for a figure
  when at least {100 * ENOUGH:.0f} % of its record is there.
- **Partners.** Each day after is compared with the mean of all days before with about the same weather. That means: the
  outdoor mean differs by at most {LIMITS["outdoor"]:.0f} °F, the water in the outdoor air by at most
  {LIMITS["moisture"]:.0f} g/m³ and the sun by at most {LIMITS["sun"]} kWh/m².
- **Weather.** Partners are close, but not equal. The days after differed by {rest[0]} °F, {rest[1]} g/m³ of water and
  {rest[2]} kWh/m² of sun on average. How much a figure follows the weather is read from all days of both periods
  (straight line, least squares). This part is taken out.
- **Uncertainty.** One run of {RUN} neighbouring days is left out at a time, and the comparison is made again. How far the
  result moves gives the range that holds the true difference in 19 of 20 cases. So it counts that neighbouring days are
  alike and that one day before can serve several days after.
- **Verdict.** A figure is better or worse when the difference is larger than its uncertainty, with the weather taken out
  and also without. Otherwise it is not decided. More time in the band and more dry time are good. So are fewer starts,
  shorter run times, less gas, less water, fewer refusals and fewer gaps. One verdict in twenty can still be chance.
- **As a whole.** Better when at least two figures of the first table are better and none is worse. Worse when it is the
  other way round. Otherwise not decided. One figure alone can be chance.
- **Not judged.** The hours of electric heat and the electricity, because this is the main heat by the owner's choice.
  Relays that run by a timer. The count of dried nights, because the weather cannot be taken out of a yes or no. The dry
  time stands for it.
- **Band.** All days are graded by the band the owner set on 16 November 2026. Until then the greenhouse was steered by
  another band. At noon and at sunset its lower temperature edge was 2 °F higher and its upper one 2 °F lower. Its upper
  humidity (VPD) edge was 0.1 kPa lower at all hours. The daily figures in the database (`daily_band_compliance_probe`)
  grade each day by the band of that day. So before 17 November 2026 they differ from the ones here.
- **Rounding.** A sum can be off by one in the last digit.

## Matched days

{table("Day | Outdoor mean (°F) | Water in the air (g/m³) | Sun (kWh/m²) | Compared with", matched_lines)}

## Days left out

- Days after without a partner ({len(alone)}): {short(alone)}.
- Not on record as a complete day: {short(absent)}.
- Too many holes in the weather record: {holes(*LIMITS)}.
- Left out only where the record of the figure has too many holes. Walls: {holes("band_day", "band_night")}. Relays and
  gas: {holes("starts")}. Electricity: {holes("electricity")}. Water: {holes("water")}.
""")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("before", "after"):
        parser.add_argument(f"--{name}", nargs=2, type=date.fromisoformat, metavar=("FIRST", "LAST"), required=True)
    args = parser.parse_args()
    periods = [tuple(args.before), tuple(args.after)]
    if not periods[0][0] <= periods[0][1] < periods[1][0] <= periods[1][1]:
        parser.error("give the first and the last day of each period, the period before first")
    print(report(periods, *(read(*period) for period in periods)), end="")


if __name__ == "__main__":
    main()
