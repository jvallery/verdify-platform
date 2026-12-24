#!/usr/bin/env python3
"""Fill the numbers into the pages of lab.verdify.ai.

    lab-numbers.py --pages deploy/k8s/lab-content/pages --out DIR --data DIR

A page holds lines such as `<!-- block: band-week -->`. In a copy of the page the script puts a table or a list in
their place, made from the publisher's views of the database, with the time of its last reading. `start__contact.md`
becomes `start/contact.md`. --data is the folder that lab-export-csv.py has written.

A block without data says so in words. A query that fails ends the run, so the last good site stays up. No block shows
the text of a review or anything about people.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import cached_property
from pathlib import Path
from zoneinfo import ZoneInfo

from lab_publisher_db import MEASURED, rows

DENVER = ZoneInfo("America/Denver")
MARKER = re.compile(r"^<!-- block: (\S+) -->$", re.MULTILINE)
DATA_URL = "/static/data/"

WALLS = ("north", "east", "south", "west")
ANCHORS = {"mid": "Solar midnight", "sr": "Sunrise", "sm": "Solar noon", "ss": "Sunset"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WATER = {"drip": "Drip", "fert_drip": "Fertilizer drip", "mister": "Mist", "fert_mister": "Fertilizer mist"}
PLACE = {
    "wall": "pots on the south and west walls",
    "center": "orchids in the center",
    "south": "south wall",
    "west": "west wall",
}

# Value of the tank: column of the readings, name, unit, digits, lowest and highest good value. The view v_hydro_status,
# which says whether the last value is in its range, holds the same limits.
TANK = {
    "ph": ("hydro_ph", "Tank, pH", "", 1, 5.5, 6.5),
    "salt": ("hydro_ec_us_cm", "Tank, salt level", " µS/cm", 0, 800, 2000),
    "temp": ("hydro_water_temp_f", "Tank, temperature", " F", 1, 60, 75),
}
SOIL = {
    "soil_moisture_south_1": "Soil moisture, south wall",
    "soil_moisture_west": "Soil moisture, west wall",
}
# The readings the site relies on. One that is silent for a day, or shows one value for a week, needs attention.
SENSORS = (
    {f"temp_{wall}": f"Temperature, {wall} wall" for wall in WALLS}
    | {f"rh_{wall}": f"Humidity, {wall} wall" for wall in WALLS}
    | {"outdoor_temp_f": "Temperature, outdoors", "water_total_gal": "Water meter"}
    | SOIL
    | {column: name for column, name, *_ in TANK.values()}
)
UNITS = {column: unit for column, _, unit, *_ in TANK.values()} | {"water_total_gal": " gallons"}

# One method for every month: kilowatts (for the furnace therms an hour) times the minutes each machine ran. Heater,
# fogger, fans and vent as measured (docs/planner/greenhouse-reference.md), lamps and furnace by their labels.
USE = """
    sum(CASE WHEN date >= '2026-05-23' THEN runtime_heat1_min * 1.434 ELSE 0 END) / 60 AS heater,
    sum(runtime_grow_light_main_min * 0.63 + runtime_grow_light_grow_min * 0.816) / 60 AS lamps,
    sum((runtime_fan1_min + runtime_fan2_min) * 0.094 + runtime_vent_min * 0.024 + runtime_fog_min * 0.771) / 60
        AS air,
    sum(runtime_heat2_min * 0.75) / 60 AS therms"""
DOLLARS = {"kwh": 0.111, "therm": 0.83, "gallon": 0.00484}


def num(value, digits: int = 0) -> str:
    if value is None:
        return "no reading"
    step = Decimal(1).scaleb(-digits)
    return f"{Decimal(str(value)).quantize(step, ROUND_HALF_UP) + 0:,}"


def pct(value) -> str:
    return "no reading" if value is None else f"{num(value, 1)}%"


def day(d: date, year: bool = True) -> str:
    return f"{d:%B} {d.day}, {d.year}" if year else f"{d:%B} {d.day}"


def span(first: date, last: date) -> str:
    if first == last:
        return day(last)
    if first.year != last.year:
        return f"{day(first)} to {day(last)}"
    end = f"{last.day}, {last.year}" if first.month == last.month else day(last)
    return f"{day(first, year=False)} to {end}"


def moment(when: datetime | str) -> str:
    when = (datetime.fromisoformat(when) if isinstance(when, str) else when).astimezone(DENVER)
    return f"{day(when)}, {when:%-I:%M %p %Z}"


def counted(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def length(seconds: int) -> str:
    parts = ((seconds // 3600, "hour"), (seconds % 3600 // 60, "minute"), (seconds % 60, "second"))
    return " ".join(counted(n, unit) for n, unit in parts if n)


def plain(text: str) -> str:
    """A text a person has typed, without the signs that Markdown and HTML act on."""
    return re.sub(r"[^\w '().,-]", "", text)


def joined(words: list[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def table(head: tuple[str, ...], lines: list[tuple], numbers: bool = True) -> str:
    rule = ["---"] + ["---:" if numbers else "---"] * (len(head) - 1)
    return "\n".join("| " + " | ".join(line) + " |" for line in (head, rule, *lines))


def block(*parts: str) -> str:
    return "\n\n".join(part for part in parts if part)


def folded(title: str, text: str) -> str:
    return f"<details>\n<summary>{title}</summary>\n\n{text}\n\n</details>"


@dataclass(frozen=True)
class Run:
    """What every block works with. Tests put their own rows, time and folder here."""

    rows: Callable[[str], list[dict]]
    now: datetime
    data: Path

    @cached_property
    def last(self) -> date | None:
        """The last day with a finished record. Every table by day or by month ends there."""
        found = self.rows("SELECT max(date) AS date FROM lab_day WHERE complete")[0]["date"]
        return date.fromisoformat(found) if found else None

    def last_time(self, condition: str) -> datetime | None:
        """The last reading for which the condition held: from then on it did not."""
        found = self.rows(f"SELECT max(ts) AS ts FROM climate WHERE {condition}")[0]["ts"]
        return datetime.fromisoformat(found).astimezone(DENVER) if found else None

    @cached_property
    def last_reading(self) -> datetime | None:
        return self.last_time("temp_avg IS NOT NULL")

    @cached_property
    def sensors(self) -> dict[str, tuple[Decimal | None, str]]:
        """For each sensor its last value within 7 days and, if it cannot be used, why and since when."""
        columns = ", ".join(f"('{column}', {column})" for column in SENSORS)
        found = {
            row["sensor"]: row
            for row in self.rows(f"""
                SELECT v.sensor, min(v.value) AS low, max(v.value) AS high, min(ts) AS first, max(ts) AS last,
                       (array_agg(v.value ORDER BY ts DESC))[1] AS value
                  FROM climate CROSS JOIN LATERAL (VALUES {columns}) v(sensor, value)
                 WHERE ts > now() - interval '7 days' AND v.value IS NOT NULL GROUP BY 1""")
        }
        state = {}
        for column in SENSORS:
            row = found.get(column)
            last = datetime.fromisoformat(row["last"]) if row else None
            fault = ""
            if last is None or self.now - last > timedelta(hours=24):
                last = last or self.last_time(f"{column} IS NOT NULL")
                fault = f"no reading since {moment(last)}" if last else "no reading so far"
            elif row["low"] == row["high"] and last - datetime.fromisoformat(row["first"]) > timedelta(days=6):
                changed = self.last_time(f"{column} <> {row['value']}")
                unit = UNITS.get(column, " F" if "temp" in column else "%")
                fault = f"always {num(row['value'], 1).removesuffix('.0')}{unit}"
                fault += f" since {day(changed)}" if changed else ""
            state[column] = (row and row["value"], fault)
        return state

    @cached_property
    def tank(self) -> dict:
        """The last reading of the tank."""
        return (self.rows("SELECT * FROM lab_tank") or [{}])[0]

    @cached_property
    def tank_out(self) -> dict[str, str]:
        """For each value of the tank that is usable and outside its range, since when."""
        since = {}
        for key, (column, *_, low, high) in TANK.items():
            if self.tank.get(f"{key}_in_range") is False and not self.sensors[column][1]:
                good = self.last_time(f"{column} BETWEEN {low} AND {high}")
                since[key] = f"out of range since {day(good)}" if good else "never in range so far"
        return since

    @cached_property
    def walls(self) -> list[dict]:
        """The shares of the walls with readings, over the 30 days to the last finished one."""
        if not self.last:
            return []
        shares = ", ".join(
            f"100.0 * sum({of}_{part}_min) / NULLIF(sum({of}_graded_min), 0) AS {of}_{part}"
            for of, parts in (("both", ("in",)), ("temp", ("in", "below", "above")), ("vpd", ("in", "below", "above")))
            for part in parts
        )
        found = self.rows(f"SELECT wall, {shares} FROM lab_wall_day WHERE {self.days(30)} GROUP BY wall")
        return [row for wall in WALLS for row in found if row["wall"] == wall and row["both_in"] is not None]

    @cached_property
    def water(self) -> list[dict]:
        """The gallons of 12 months. On a day without water and without a measurement nothing was recorded."""
        return self.rows(f"""
            SELECT date_trunc('month', date)::date AS month, count(*) AS days, sum(gallons) AS gallons
              FROM lab_water_day
             WHERE {self.months()} AND (gallons > 0 OR date IN (SELECT date FROM daily_summary WHERE {MEASURED}))
             GROUP BY 1 ORDER BY 1""")

    def days(self, count: int) -> str:
        """The SQL condition for that many days up to the last finished one."""
        return f"date BETWEEN '{self.last - timedelta(days=count - 1)}' AND '{self.last}'"

    def period(self, count: int) -> str:
        return span(self.last - timedelta(days=count - 1), self.last)

    def months(self) -> str:
        """The SQL condition for 12 calendar months, the one of the last finished day included."""
        first = date(self.last.year - (self.last.month < 12), self.last.month % 12 + 1, 1)
        return f"date BETWEEN '{first}' AND '{self.last}'"


NO_DAYS = "There is no finished day on record yet."
NO_MONTHS = "There is no measurement in the last 12 months."


def last_day(run: Run) -> str:
    return f"*Last full day: {day(run.last)}.*"


def month(row: dict) -> str:
    """'December 2026', or 'December 2026 (21 days)' when days have no measurement or are still to come."""
    first = date.fromisoformat(row["month"])
    whole = ((first + timedelta(days=31)).replace(day=1) - first).days
    return f"{first:%B %Y}" + ("" if row["days"] == whole else f" ({counted(row['days'], 'day')})")


def mean_by_minutes(days: list[dict], share: str) -> Decimal | None:
    """The share of all minutes with readings. The database rounds the share of a day, but a day consists of steps of
    five minutes, so the minutes behind the share come back exactly."""
    days = [day for day in days if day["graded_min"] and day[share] is not None]
    inside = sum(round(day[share] * day["graded_min"] / 500) * 5 for day in days)
    return Decimal(100 * inside) / sum(day["graded_min"] for day in days) if days else None


def band_week(run: Run) -> str:
    if not run.last:
        return NO_DAYS
    found = run.rows(f"""
        SELECT date, graded_min, both_in_band_pct AS both, temp_in_band_pct AS temp, vpd_in_band_pct AS vpd
          FROM lab_day WHERE {run.days(30)} AND graded_min > 0""")
    lines = []
    for count, name in ((1, "Last full day"), (7, "7 days"), (30, "30 days")):
        first = run.last - timedelta(days=count - 1)
        chosen = [row for row in found if row["date"] >= str(first)]
        missing = f" ({counted(len(chosen), 'day')} with readings)" if 0 < len(chosen) < count else ""
        shares = (pct(mean_by_minutes(chosen, share)) for share in ("both", "temp", "vpd"))
        lines.append((f"{name}, {span(first, run.last)}{missing}", *shares))
    single = "There are no readings of single walls for these days."
    if run.walls:
        low, high = (pick(run.walls, key=lambda row: row["both_in"]) for pick in (min, max))
        single = (
            f"Single walls over the 30 days: from {pct(low['both_in'])} ({low['wall']}) "
            f"to {pct(high['both_in'])} ({high['wall']})."
        )
    return block(table(("Time inside the band", "Both", "Temperature", "Drying power"), lines), single, last_day(run))


def attention(run: Run) -> str:
    if not run.last_reading:
        return "There is no reading on record yet."
    lines = []
    stale = run.now - run.last_reading > timedelta(hours=1)
    if stale:
        lines.append(f"**Readings:** none since {moment(run.last_reading)}.")
    for key, since in run.tank_out.items():
        _, name, unit, digits, low, high = TANK[key]
        lines.append(
            f"**{name}:** {num(run.tank[key], digits)}{unit}, {since}. It should be {low:,} to {high:,}{unit}."
        )
    week = run.now.date() - timedelta(days=6)
    for row in run.rows(f"""
        SELECT kind, zone, count(*) FILTER (WHERE result = 'missed' AND date >= '{week}') AS missed,
               count(*) FILTER (WHERE result = 'short' AND date >= '{week}') AS short,
               max(date) FILTER (WHERE result = 'done') AS done,
               (SELECT min(date) FROM lab_watering_run) AS counted_from
          FROM lab_watering_run GROUP BY kind, zone ORDER BY missed DESC, short DESC, kind"""):
        counts = [f"{counted(row[key], 'run')} {key}" for key in ("missed", "short") if row[key]]
        if counts:
            done = row["done"] and day(date.fromisoformat(row["done"]))
            began = day(date.fromisoformat(row["counted_from"]))
            full = f"The last full run was on {done}." if done else f"No full run since the count began on {began}."
            lines.append(f"**{watered(row)}:** {joined(counts)}, {span(week, run.now.date())}. {full}")
    if low := [f"{row['wall']} {pct(row['both_in'])}" for row in run.walls if row["both_in"] < 50]:
        lines.append(f"**Walls inside the band less than half of the time:** {joined(low)}, {run.period(30)}.")
    review = run.rows("SELECT max(date) AS date FROM lab_review_day")[0]["date"]
    for name, last in (("Daily record", run.last), ("Daily review", review and date.fromisoformat(review))):
        # The night writes the day before, so a missing one shows on the third day.
        if not last or run.now.date() - last > timedelta(days=2):
            lines.append(f"**{name}:** " + (f"none since {day(last)}." if last else "none on record."))
    if not stale:
        lines += [f"**{SENSORS[column]}:** {fault}." for column, (_, fault) in run.sensors.items() if fault]
    if len(lines) > 8:
        lines[7:] = [f"And {len(lines) - 7} more."]
    return block(
        "\n".join(f"- {line}" for line in lines) or "Nothing is outside its range.",
        f"*Last reading: {moment(run.last_reading)}.*",
    )


def walls(run: Run) -> str:
    if not run.walls:
        return f"There are no readings of single walls for {run.period(30)}." if run.last else NO_DAYS
    head = ("Wall", "Both", "Temperature", "Drying power", "Too cold", "Too warm", "Too humid", "Too dry")
    keys = ("both_in", "temp_in", "vpd_in", "temp_below", "temp_above", "vpd_below", "vpd_above")
    # A wall without readings stays in the table and says so.
    found = {wall: {} for wall in WALLS} | {row["wall"]: row for row in run.walls}
    return block(
        table(head, [(wall.capitalize(), *(pct(row.get(key)) for key in keys)) for wall, row in found.items()]),
        f"*Share of the time with readings, {run.period(30)}.*",
    )


def months_band(run: Run) -> str:
    if not run.last:
        return NO_DAYS
    found = run.rows(f"""
        SELECT date_trunc('month', date)::date AS month, count(*) AS days, avg(compliance_pct) AS both,
               min(temp_min) AS low, max(temp_max) AS high, sum(runtime_heat2_min) / 60 AS furnace
          FROM daily_summary WHERE {run.months()} AND {MEASURED} GROUP BY 1 ORDER BY 1""")
    if not found:
        return NO_MONTHS
    lines = [(month(r), pct(r["both"]), num(r["low"], 1), num(r["high"], 1), num(r["furnace"])) for r in found]
    return block(
        table(("Month", "Inside the band", "Coldest (F)", "Warmest (F)", "Furnace (hours)"), lines),
        "Each month is measured against the band of that time. New rules and a wider band since November 16, 2026.",
        last_day(run),
    )


def days(run: Run) -> str:
    if not run.last:
        return NO_DAYS
    found = run.rows(f"""
        SELECT date, s.compliance_pct AS both, s.temp_min AS low, s.temp_max AS high, s.outdoor_temp_min AS outdoors,
               d.starts_climate AS starts, s.runtime_heat2_min / 60 AS furnace, w.gallons
          FROM daily_summary s LEFT JOIN lab_day d USING (date) LEFT JOIN lab_water_day w USING (date)
         WHERE {run.days(30)} AND {MEASURED} ORDER BY date DESC""")
    head = ("Day", "Inside the band", "Coldest (F)", "Warmest (F)", "Coldest outdoors (F)", "Machine starts")
    lines = [
        (
            day(date.fromisoformat(r["date"]), year=False),
            pct(r["both"]),
            *(num(r[key], 1) for key in ("low", "high", "outdoors")),
            num(r["starts"]),
            num(r["furnace"], 1),
            num(r["gallons"]),
        )
        for r in found
    ]
    return block(
        folded(f"Day by day, {run.period(30)}", table((*head, "Furnace (hours)", "Water (gallons)"), lines)),
        f"Days left out, without a measurement: {30 - len(lines)}." if len(lines) < 30 else "",
        last_day(run),
    )


def band_values(run: Run) -> str:
    found = run.rows("SELECT series, anchor, value, changed_on FROM lab_band")
    if not found:
        return "The owner has not set a band yet."
    names = (
        ("temp_low", "Lowest temperature (F)", 1),
        ("temp_high", "Highest temperature (F)", 1),
        ("vpd_low", "Lowest drying power (kPa)", 2),
        ("vpd_high", "Highest drying power (kPa)", 2),
    )
    lines = []
    for series, name, digits in names:
        value = {row["anchor"]: num(row["value"], digits) for row in found if row["series"] == series}
        lines.append((name, *(value.get(anchor, "not set") for anchor in ANCHORS)))
    changed = date.fromisoformat(max(row["changed_on"] for row in found))
    return block(table(("Edge of the band", *ANCHORS.values()), lines), f"*Last changed: {day(changed)}.*")


def watered(row: dict) -> str:
    return f"{WATER.get(row['kind'], row['kind'])}, {PLACE.get(row['zone'], row['zone'])}"


def program(row: dict) -> str:
    """One watering program as a sentence."""
    chosen = [name for bit, name in enumerate(WEEKDAYS) if row["days"] >> bit & 1]
    when = "every day" if len(chosen) == 7 else f"on {joined(chosen)}"
    amount = length(row["on_s"])
    if row["count"] > 1:
        amount = f"{row['count']} bursts of {amount} with {length(row['gap_s'])} between them"
    minute = row["start_min"]
    if row["start_kind"] == "clock":
        start = f"at {time(minute // 60, minute % 60):%-I:%M %p}"
    else:
        start = row["start_kind"].replace("_", " ")
        start = f"{length(abs(minute) * 60)} {'before' if minute < 0 else 'after'} {start}" if minute else f"at {start}"
    return f"- **{watered(row)}:** {when}, {amount}, starting {start}."


def watering(run: Run) -> str:
    programs = run.rows("SELECT * FROM lab_watering ORDER BY kind, zone, start_kind, start_min")
    last = run.now.date() - timedelta(days=1)
    first = last - timedelta(days=13)
    found = run.rows(f"""
        SELECT kind, zone, count(*) FILTER (WHERE result = 'done') AS done,
               count(*) FILTER (WHERE result = 'short') AS short,
               count(*) FILTER (WHERE result = 'missed') AS missed, count(*) FILTER (WHERE result IS NULL) AS unknown
          FROM lab_watering_run WHERE date BETWEEN '{first}' AND '{last}' GROUP BY kind, zone ORDER BY kind, zone""")
    parts = ["\n".join(map(program, programs)) or "No watering program is switched on."]
    if found:
        keys = ("done", "short", "missed")
        lines = [(watered(row), *(num(row[key]) for key in keys)) for row in found]
        parts.append(table((f"Runs, {span(first, last)}", "Done", "Short", "Missed"), lines))
        parts.append("Done: the valve was open for the planned time. Short: it closed early. Missed: it did not open.")
    else:
        parts.append(f"No run is on record for {span(first, last)}.")
    if unknown := sum(row["unknown"] for row in found):
        parts.append(f"Runs without a result on record: {unknown}.")
    if newest := run.rows("SELECT max(date) AS date FROM lab_watering_run")[0]["date"]:
        parts.append(f"*Last run on record: {day(date.fromisoformat(newest))}.*")
    return block(*parts)


def tank_soil(run: Run) -> str:
    lines = []
    for key, (column, name, unit, digits, low, high) in TANK.items():
        value, (_, fault) = run.tank.get(key), run.sensors[column]
        reading = "none" if value is None else num(value, digits) + unit
        fine = "unknown" if value is None else "in range"
        state = f"not usable: {fault}" if fault else run.tank_out.get(key, fine)
        lines.append((name, reading, f"{low:,} to {high:,}{unit}", state))
    for column, name in SOIL.items():
        value, fault = run.sensors[column]
        reading = "none" if value is None else pct(value)
        lines.append((name, reading, "not set", f"not usable: {fault}" if fault else "usable"))
    times = [("Last reading", run.last_reading), ("Tank", run.tank.get("ts"))]
    times = " ".join(f"{name}: {moment(when)}." for name, when in times if when)
    return block(
        table(("Sensor", "Last reading", "Should be", "State"), lines, numbers=False), f"*{times}*" if times else ""
    )


def plants(run: Run) -> str:
    found = run.rows("SELECT name, zone, position, planted_date FROM crops WHERE is_active ORDER BY planted_date, name")
    lines = []
    for row in found:
        places = re.findall("north|south|east|west|center", (row["position"] or "").lower())
        planted = row["planted_date"]
        lines.append(
            (
                plain(row["name"]).capitalize(),
                joined(places) or plain(row["zone"] or "") or "not recorded",
                f"{date.fromisoformat(planted):%B %Y}" if planted else "not recorded",
            )
        )
    return block(
        table(("Plant", "Place", "Since"), lines, numbers=False) if lines else "The register names no plant.",
        f"*From the register of plants, read on {day(run.now)}.*",
    )


def months_water(run: Run) -> str:
    if not run.last:
        return NO_DAYS
    if not run.water:
        return "The water meter has no reading in the last 12 months."
    lines = [(month(row), num(row["gallons"]), num(row["gallons"] / row["days"])) for row in run.water]
    total, count = (sum(row[key] for row in run.water) for key in ("gallons", "days"))
    lines.append(("**Total**", f"**{num(total)}**", f"**{num(total / count)}**"))
    return block(table(("Month", "Gallons", "Gallons a day"), lines), last_day(run))


def months_use(run: Run) -> str:
    if not run.last:
        return NO_DAYS
    found = run.rows(f"""
        SELECT date_trunc('month', date)::date AS month, count(*) AS days, {USE}
          FROM daily_summary WHERE {run.months()} AND {MEASURED} GROUP BY 1 ORDER BY 1""")
    if not found:
        return NO_MONTHS
    water = {row["month"]: row["gallons"] for row in run.water}
    sums = []
    for row in found:
        heater, lamps, air, therms = (float(row[key] or 0) for key in ("heater", "lamps", "air", "therms"))
        gallons = water.get(row["month"])  # None: the meter was silent for the whole month
        dollars = (heater + lamps + air) * DOLLARS["kwh"] + therms * DOLLARS["therm"]
        dollars += float(gallons or 0) * DOLLARS["gallon"]
        sums.append((dollars, heater, lamps, air, therms, gallons))
    lines = [(month(row), *map(num, values)) for row, values in zip(found, sums, strict=True)]
    totals = (sum(value or 0 for value in column) for column in zip(*sums, strict=True))
    lines.append(("**Total**", *(f"**{num(total)}**" for total in totals)))
    head = ("Heater (kWh)", "Lamps (kWh)", "Fogger, fans, vent (kWh)", "Gas (therms)", "Water (gallons)")
    return block(
        table(("Month", "Cost (dollars)", *head), lines),
        f"Prices: {DOLLARS['kwh']} dollars a kWh, {DOLLARS['therm']} a therm of gas, {DOLLARS['gallon']} a gallon. "
        "Of these numbers only the water is measured. Electricity is calculated from the hours each machine ran, gas "
        "from the hours of the furnace, at 0.75 therm an hour. The heater counts as zero before May 23, 2026, because "
        "it gave no heat.",
        last_day(run),
    )


def light(run: Run) -> str:
    if not run.last:
        return NO_DAYS
    found = run.rows(f"""
        SELECT date, crop_dli_mol_m2_day AS light FROM v_dli_daily
         WHERE {run.days(30)} AND crop_dli_mol_m2_day IS NOT NULL ORDER BY date""")
    if not found:
        return f"The light meter has no full day for {run.period(30)}."
    lines = []
    for count in (7, 30):
        first = str(run.last - timedelta(days=count - 1))
        values = [row["light"] for row in found if row["date"] >= first]
        shown = (sum(values) / len(values), min(values), max(values)) if values else (None,) * 3
        lines.append(
            (
                f"{count} days, {run.period(count)}",
                *(num(v, 2) for v in shown),
                num(len(values)),
                num(count - len(values)),
            )
        )
    head = ("Light (mol per square meter a day)", "Mean", "Darkest day", "Brightest day", "Full days", "Days left out")
    return block(
        table(head, lines),
        "A day without a full reading is left out.",
        f"*Last full reading: {day(date.fromisoformat(found[-1]['date']))}.*",
    )


def reviews(run: Run) -> str:
    [row] = run.rows(
        "SELECT count(DISTINCT date) AS reviews, min(date) AS first, max(date) AS last FROM lab_review_day"
    )
    if not row["reviews"]:
        return "There is no daily review on record yet."
    first, last = date.fromisoformat(row["first"]), date.fromisoformat(row["last"])
    missing = (last - first).days + 1 - row["reviews"]
    without = f"{counted(missing, 'day')} without one" if missing else "no day is missing"
    return block(
        f"{counted(row['reviews'], 'daily review')}, {span(first, last)}; {without}.", f"*Last review: {day(last)}.*"
    )


def files(run: Run) -> str:
    content = {}
    for name in ("verdify-daily.csv", "verdify-hourly.csv", "verdify-columns.csv"):
        with (run.data / name).open(encoding="utf-8", newline="") as file:
            content[name] = list(csv.reader(file))[1:]
    lines = []
    for name, found in content.items():
        # The last file explains the columns of the others: it has no days.
        ends = [found[0][0], found[-1][0]] if found and name != "verdify-columns.csv" else []
        first, last = (day(date.fromisoformat(end[:10])) for end in ends) if ends else ("", "")
        size = max(1, (run.data / name).stat().st_size / 1000)
        lines.append((f'<a href="{DATA_URL}{name}">{name}</a>', num(len(found)), first, last, f"{num(size)} KB"))
    columns = table(("File", "Column", "Unit", "Meaning"), content["verdify-columns.csv"], numbers=False)
    return block(
        table(("File", "Rows", "First day", "Last day", "Size"), lines),
        folded("What each column means", columns),
        f"*Written: {moment(run.now)}.*",
    )


BLOCKS: dict[str, Callable[[Run], str]] = {
    "band-week": band_week,
    "attention": attention,
    "walls": walls,
    "months-band": months_band,
    "days": days,
    "band-values": band_values,
    "watering": watering,
    "tank-soil": tank_soil,
    "plants": plants,
    "months-water": months_water,
    "months-use": months_use,
    "light": light,
    "reviews": reviews,
    "files": files,
}


def fill(text: str, run: Run) -> str:
    """The page with a table or a list in place of every marker line."""
    done = MARKER.sub(lambda found: BLOCKS[found[1]](run), text)
    if "<!-- block" in done:
        raise ValueError("a block marker that is not alone on its line")
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description="Fill the numbers into a copy of the lab pages.")
    parser.add_argument("--pages", type=Path, required=True, help="folder with the pages")
    parser.add_argument("--out", type=Path, required=True, help="folder for the filled pages")
    parser.add_argument("--data", type=Path, required=True, help="folder with the files of lab-export-csv.py")
    args = parser.parse_args()
    pages = sorted(args.pages.glob("*.md"))
    if not pages or args.pages.resolve() == args.out.resolve():
        parser.error("--pages needs pages, and --out has to be another folder")
    run = Run(rows, datetime.now(DENVER), args.data)
    filled = {page.name: fill(page.read_text(encoding="utf-8"), run) for page in pages}
    for name, text in filled.items():
        target = args.out / name.replace("__", "/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    print(f"{len(filled)} pages filled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
