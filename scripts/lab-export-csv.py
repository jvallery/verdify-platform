#!/usr/bin/env python3
"""Write the data files of lab.verdify.ai: every day, every hour, and what the columns mean.

    lab-export-csv.py --out DIR

Each file holds the whole history and is written new each time. An empty field means that there is no reading; a zero
is a zero. A query that fails ends the run before any file is written.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

from lab_publisher_db import MEASURED, rows

DENVER = ZoneInfo("America/Denver")

# In several outages the old system wrote its last values again and again. So a day or an hour in which the temperature
# never changed holds no measurement: MEASURED for the days of the house, these for its hours and for the outdoor values.
MEASURED_HOUR = "min(temp_avg) < max(temp_avg)"
OUTDOOR_DAY = "CASE WHEN s.outdoor_temp_min < s.outdoor_temp_max THEN {} END"
OUTDOOR_HOUR = "CASE WHEN min(outdoor_temp_f) < max(outdoor_temp_f) THEN avg({}) END"


class Column(NamedTuple):
    name: str
    unit: str
    meaning: str
    sql: str = ""
    digits: int = 1


# Name in the files: name in the relay messages, what its time counts, its hours in the daily record.
MACHINES = {
    "heater": (
        "heat1",
        "the electric heater was switched on. Before May 23, 2026 this gave no heat.",
        "s.runtime_heat1_min / 60",
    ),
    "furnace": ("heat2", "the gas furnace was switched on", "s.runtime_heat2_min / 60"),
    "fan1": ("fan1", "exhaust fan 1 was switched on", "s.runtime_fan1_min / 60"),
    "fan2": ("fan2", "exhaust fan 2 was switched on", "s.runtime_fan2_min / 60"),
    "vent": ("vent", "the vent was open", "s.runtime_vent_min / 60"),
    "fogger": ("fog", "the fogger was switched on", "s.runtime_fog_min / 60"),
    "mist_center": ("mister_center", "the mist valve for the center was open", "s.runtime_mister_center_h"),
    "mist_south": ("mister_south", "the mist valve for the south wall was open", "s.runtime_mister_south_h"),
    "mist_west": ("mister_west", "the mist valve for the west wall was open", "s.runtime_mister_west_h"),
    "drip_wall": ("drip_wall", "the drip valve for the pots on the walls was open", "s.runtime_drip_wall_h"),
    "shelf_lamps": (
        "grow_light_grow",
        "the lamps over the shelves were switched on",
        "s.runtime_grow_light_grow_min / 60",
    ),
}

DAILY = (
    Column("date", "", "Day in Mountain Time. Days without a measurement are left out."),
    Column("temp_mean_f", "F", "Temperature of the house (the mean of its wall probes), mean of the day", "s.temp_avg"),
    Column("temp_min_f", "F", "Temperature of the house, lowest reading", "s.temp_min"),
    Column("temp_max_f", "F", "Temperature of the house, highest reading", "s.temp_max"),
    Column("humidity_mean_pct", "%", "Relative humidity of the house, mean of the day", "s.rh_avg"),
    Column("humidity_min_pct", "%", "Relative humidity of the house, lowest reading", "s.rh_min"),
    Column("humidity_max_pct", "%", "Relative humidity of the house, highest reading", "s.rh_max"),
    Column(
        "vpd_mean_kpa", "kPa", "Drying power (vapor pressure deficit) of the house, mean of the day", "s.vpd_avg", 2
    ),
    Column("vpd_min_kpa", "kPa", "Drying power of the house, lowest reading", "s.vpd_min", 2),
    Column("vpd_max_kpa", "kPa", "Drying power of the house, highest reading", "s.vpd_max", 2),
    Column("outdoor_min_f", "F", "Outdoor temperature, lowest reading", OUTDOOR_DAY.format("s.outdoor_temp_min")),
    Column("outdoor_max_f", "F", "Outdoor temperature, highest reading", OUTDOOR_DAY.format("s.outdoor_temp_max")),
    Column(
        "in_band_pct",
        "%",
        "Share of the time with temperature and drying power both inside the band of that time",
        "s.compliance_pct",
    ),
    Column("temp_in_band_pct", "%", "Share of the time with the temperature inside the band", "s.temp_compliance_pct"),
    Column("vpd_in_band_pct", "%", "Share of the time with the drying power inside the band", "s.vpd_compliance_pct"),
    Column(
        "machine_starts",
        "",
        "Starts of heater, furnace, fans, vent and fogger together, since October 17, 2026",
        "d.starts_climate",
        0,
    ),
    *(Column(f"{name}_h", "hours", f"Hours {what}", sql, 2) for name, (_, what, sql) in MACHINES.items()),
    Column("water_gal", "gallons", "Water through the meter", "w.gallons", 0),
    Column(
        "electricity_kwh",
        "kWh",
        "Electricity of heater, fans, vent and fogger by the meter, since October 21, 2026. The lamps are not on it.",
        "d.kwh_metered_24h",
        2,
    ),
    Column(
        "light_mol_m2",
        "mol per square meter",
        "Light of the day at the light meter, since November 25, 2026",
        "l.crop_dli_mol_m2_day",
        2,
    ),
)

HOURLY = (
    Column("hour_local", "", "Start of the hour in Mountain Time. Hours without a measurement are left out."),
    Column("hour_utc", "", "Start of the hour in UTC"),
    Column(
        "readings",
        "",
        "Number of readings of the house, normally 30 until March 22, 2026 and 60 since. With few readings the hour is "
        "incomplete. In 14 hours from June to September 2026 there are up to 674, because several were stored each "
        "minute; that hardly changes the means.",
        "count(temp_avg)",
        0,
    ),
    Column("temp_f", "F", "Temperature of the house (the mean of its wall probes), mean of the hour", "avg(temp_avg)"),
    Column("humidity_pct", "%", "Relative humidity of the house", "avg(rh_avg)"),
    Column("vpd_kpa", "kPa", "Drying power (vapor pressure deficit) of the house", "avg(vpd_avg)", 2),
    *(
        column
        for wall in ("north", "east", "south", "west")
        for column in (
            Column(f"temp_{wall}_f", "F", f"Temperature at the {wall} wall", f"avg(temp_{wall})"),
            Column(f"vpd_{wall}_kpa", "kPa", f"Drying power at the {wall} wall", f"avg(vpd_{wall})", 2),
        )
    ),
    Column("outdoor_temp_f", "F", "Outdoor temperature", OUTDOOR_HOUR.format("outdoor_temp_f")),
    Column("outdoor_humidity_pct", "%", "Outdoor relative humidity", OUTDOOR_HOUR.format("outdoor_rh_pct")),
    Column(
        "sun_w_m2",
        "W per square meter",
        "Sunlight at the weather station. Until March 2026 empty at night.",
        OUTDOOR_HOUR.format("solar_irradiance_w_m2"),
        0,
    ),
    # Earlier values of these four cannot be used: zero, one value for months, or nonsense.
    Column(
        "soil_south_pct",
        "%",
        "Soil moisture in a pot at the south wall, since November 26, 2026",
        "avg(soil_moisture_south_1) FILTER (WHERE ts >= '2026-11-26')",
    ),
    Column(
        "tank_ph",
        "",
        "pH of the hydroponic tank, since November 15, 2026",
        "avg(hydro_ph) FILTER (WHERE ts >= '2026-11-15')",
        2,
    ),
    Column(
        "tank_salt_us_cm",
        "uS/cm",
        "Salt level (electrical conductivity) of the hydroponic tank, since November 15, 2026",
        "avg(hydro_ec_us_cm) FILTER (WHERE ts >= '2026-11-15')",
        0,
    ),
    Column(
        "tank_temp_f",
        "F",
        "Water temperature of the hydroponic tank, since November 15, 2026",
        "avg(hydro_water_temp_f) FILTER (WHERE ts >= '2026-11-15')",
    ),
    *(Column(f"{name}_min", "minutes", f"Minutes {what}") for name, (_, what, _) in MACHINES.items()),
)


def select(columns: tuple[Column, ...]) -> str:
    return ", ".join(f"round(({c.sql})::numeric, {c.digits}) AS {c.name}" for c in columns if c.sql)


def every_day() -> list[dict]:
    """One row for each finished day with a measurement."""
    return rows(f"""
        SELECT s.date, {select(DAILY)}
          FROM daily_summary s LEFT JOIN lab_water_day w ON w.date = s.date LEFT JOIN lab_day d ON d.date = s.date
          LEFT JOIN v_dli_daily l ON l.date = s.date
         WHERE {MEASURED} AND s.date <= (SELECT max(date) FROM lab_day WHERE complete) ORDER BY s.date""")


def minutes_on(messages: list, end: int) -> dict[int, float]:
    """Minutes a machine was on in each hour, counted from 1970, by its messages [second, on or off] up to the end."""
    minutes = defaultdict(float)
    for (start, on), (stop, _) in pairwise([*messages, (end, False)]):
        while on and start < stop:
            next_hour = (start // 3600 + 1) * 3600
            minutes[start // 3600] += (min(stop, next_hour) - start) / 60
            start = next_hour
    return minutes


def every_hour(days: list[dict]) -> list[dict]:
    """One row for each finished hour with a measurement."""
    found = rows(f"""
        SELECT extract(epoch FROM date_trunc('hour', ts))::bigint / 3600 AS hour, {select(HOURLY)}
          FROM climate WHERE ts < date_trunc('hour', now())
         GROUP BY date_trunc('hour', ts) HAVING {MEASURED_HOUR} ORDER BY 1""")
    relays = ", ".join(f"'{relay}'" for relay, _, _ in MACHINES.values())
    messages = {
        row["equipment"]: row["messages"]
        for row in rows(f"""
            SELECT equipment, json_agg(json_build_array(extract(epoch FROM ts)::bigint, state) ORDER BY ts) AS messages
              FROM equipment_state WHERE equipment IN ({relays}) GROUP BY equipment""")
    }
    for row in found:
        start = datetime.fromtimestamp(row["hour"] * 3600, UTC)
        row["hour_utc"] = f"{start:%Y-%m-%d %H:%M}"
        row["hour_local"] = f"{start.astimezone(DENVER):%Y-%m-%d %H:%M}"
    end = (found[-1]["hour"] + 1) * 3600 if found else 0
    record = {day["date"]: day for day in days}
    last = max(record, default="")
    for name, (relay, _, _) in MACHINES.items():
        minutes = minutes_on(messages.get(relay, []), end)
        by_day = defaultdict(float)
        for hour, value in minutes.items():
            by_day[str(datetime.fromtimestamp(hour * 3600, DENVER).date())] += value
        for row in found:
            day = row["hour_local"][:10]
            hours = record.get(day, {}).get(f"{name}_h")
            # Messages can get lost. Where they do not match the daily record, nobody knows the minutes of the hours.
            known = day > last or (hours is not None and abs(by_day[day] - float(hours) * 60) <= 10)
            row[f"{name}_min"] = f"{minutes.get(row['hour'], 0):.1f}" if known else None
    return found


def write(path: Path, head: list[str], lines: list) -> None:
    with path.open("w", encoding="ascii", newline="") as file:
        csv.writer(file, lineterminator="\n").writerows([head, *lines])
    print(f"{path.name}: {len(lines)} rows")


def main() -> int:
    parser = argparse.ArgumentParser(description="Write the data files of the lab site.")
    parser.add_argument("--out", type=Path, required=True, help="folder for the three files")
    args = parser.parse_args()
    days = every_day()
    content = {"verdify-daily.csv": (DAILY, days), "verdify-hourly.csv": (HOURLY, every_hour(days))}
    args.out.mkdir(parents=True, exist_ok=True)
    for name, (columns, found) in content.items():
        write(args.out / name, [c.name for c in columns], [[row[c.name] for c in columns] for row in found])
    explained = [(name, c.name, c.unit, c.meaning) for name, (columns, _) in content.items() for c in columns]
    write(args.out / "verdify-columns.csv", ["file", "column", "unit", "meaning"], explained)
    return 0


if __name__ == "__main__":
    sys.exit(main())
