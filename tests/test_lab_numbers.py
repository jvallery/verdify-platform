"""scripts/lab-numbers.py: the 14 blocks of the lab pages with full, empty and partly missing data. No database here:
tests/test_dashboard_db_lab_views_331.py runs the same queries on a private one."""

import csv
import importlib.util
import re
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("lab_numbers", ROOT / "scripts/lab-numbers.py")
lab = importlib.util.module_from_spec(spec)
sys.modules["lab_numbers"] = lab  # dataclasses resolve their module while the file executes
spec.loader.exec_module(lab)

import lab_publisher_db  # noqa: E402

NOW = datetime(2026, 12, 22, 20, 9, tzinfo=ZoneInfo("America/Denver"))
FILES = ("verdify-daily.csv", "verdify-hourly.csv", "verdify-columns.csv")


def ago(**time) -> str:
    return (NOW - timedelta(**time)).isoformat()


def d(text: str) -> Decimal:
    return Decimal(text)


def sensor(name: str, low: str, high: str, **time) -> dict:
    return {
        "sensor": name,
        "low": d(low),
        "high": d(high),
        "value": d(high),
        "first": ago(days=6, hours=23),
        "last": ago(**(time or {"minutes": 1})),
    }


WALL = dict(both_in=d("67.05"), temp_in=d("78.5"), temp_below=d("21.5"), temp_above=d("0"))
WALL |= dict(vpd_in=d("81.3"), vpd_below=d("14.7"), vpd_above=d("3.9"))
DAY = dict(both=d("89.6"), low=d("58.7"), high=d("79.8"), outdoors=d("31.8"), starts=134, furnace=d("6.1"), gallons=89)
SLOT = dict(
    zone="center", kind="mister", days=127, start_kind="solar_noon", start_min=-60, on_s=20, count=60, gap_s=480
)
USE = dict(heater=d("619.4"), lamps=d("365.3"), air=d("15.2"), therms=d("138.7"))

# What the database answers, by a part of the query. The longest part that fits counts.
FULL = {
    "FROM lab_day WHERE complete": [{"date": "2026-12-21"}],
    "FROM lab_day": [
        {"date": "2026-12-21", "graded_min": 1440, "both": d("89.6"), "temp": d("99"), "vpd": d("90.3")},
        *(
            # 580, 650 and 610 of 720 minutes, as the database rounds them.
            {"date": f"2026-12-{n:02}", "graded_min": 720, "both": d("80.6"), "temp": d("90.3"), "vpd": d("84.7")}
            for n in range(15, 21)
        ),
        *(
            {"date": str((NOW - timedelta(days=n)).date()), "graded_min": 1440, "both": 70, "temp": 90, "vpd": 80}
            for n in range(8, 31)
        ),
    ],
    "temp_avg IS NOT NULL": [{"ts": ago(minutes=1)}],
    "FROM climate CROSS JOIN": [sensor(name, "40.1", "60.4") for name in lab.SENSORS],
    "FROM lab_tank": [
        {"ts": ago(minutes=4), "ph": d("6.0"), "ph_in_range": True, "salt": 1200, "salt_in_range": True}
        | {"temp": d("74.5"), "temp_in_range": True}
    ],
    "max(date) FILTER (WHERE result = 'done')": [
        {"kind": "mister", "zone": "center", "missed": 0, "short": 0, "done": "2026-12-22"}
    ],
    "AS unknown": [{"kind": "mister", "zone": "center", "done": 14, "short": 0, "missed": 0, "unknown": 0}],
    "max(date) AS date FROM lab_watering_run": [{"date": "2026-12-22"}],
    "FROM lab_watering ORDER": [SLOT],
    "FROM lab_wall_day": [{"wall": wall, **WALL} for wall in ("west", "north", "south", "east")],
    "max(date) AS date FROM lab_review_day": [{"date": "2026-12-21"}],
    "FROM lab_review_day": [{"reviews": 37, "first": "2026-11-15", "last": "2026-12-21"}],
    "avg(compliance_pct)": [
        {
            "month": "2026-11-01",
            "days": 30,
            "both": d("65.4"),
            "low": d("58.2"),
            "high": d("85.1"),
            "furnace": d("171"),
        },
        {
            "month": "2026-12-01",
            "days": 21,
            "both": d("78.4"),
            "low": d("58.2"),
            "high": d("83.4"),
            "furnace": d("185"),
        },
    ],
    "FROM daily_summary s": [{"date": str((NOW - timedelta(days=n)).date()), **DAY} for n in range(1, 31)],
    "FROM lab_band": [
        {"series": series, "anchor": anchor, "value": value, "changed_on": "2026-11-16"}
        for series, value in (
            ("temp_low", d("60.65")),
            ("temp_high", 86),
            ("vpd_low", d("0.845")),
            ("vpd_high", d("1.4")),
        )
        for anchor in lab.ANCHORS
    ],
    "FROM crops": [
        {"name": "vanda orchids", "zone": "center", "position": "CENTER-HANG", "planted_date": "2026-04-01"},
        {"name": "Canna <lilies>", "zone": "south", "position": "South and west walls", "planted_date": None},
        {"name": "Fig", "zone": "rack | <b>2</b>", "position": None, "planted_date": "2026-05-01"},
    ],
    "FROM lab_water_day": [
        {"month": "2026-11-01", "days": 30, "gallons": 1675},
        {"month": "2026-12-01", "days": 21, "gallons": 1408},
    ],
    "AS therms": [
        {"month": "2026-11-01", "days": 30, "heater": 881, "lamps": 476, "air": 15, "therms": 128},
        {"month": "2026-12-01", "days": 21, **USE},
    ],
    "FROM v_dli_daily": [
        {"date": str((NOW - timedelta(days=n)).date()), "light": d(value)}
        for n, value in ((20, "0.61"), (7, "1.85"), (2, "5"), (1, "4.424"))
    ],
}
# The answers of a database with the views and tables, but without a row.
EMPTY = {
    "SELECT max(": [{"date": None, "ts": None}],
    "count(DISTINCT date)": [{"reviews": 0, "first": None, "last": None}],
    "": [],
}


def answers(known: dict) -> lab.Run:
    def rows(sql: str) -> list[dict]:
        text = " ".join(sql.split())
        return known[max((part for part in known if part in text), key=len)]

    return lab.Run(rows, NOW, Path("/nonexistent"))


def full(changes: dict | None = None) -> lab.Run:
    return answers(FULL | (changes or {}))


def with_files(run: lab.Run, folder: Path, days: list[str], hours: list[str]) -> lab.Run:
    content = (["date", *days], ["hour_local", *hours], ["file,column,unit,meaning", "verdify-daily.csv,date,,Day"])
    for name, lines in zip(FILES, content, strict=True):
        (folder / name).write_text("\n".join(lines) + "\n")
    return lab.Run(run.rows, run.now, folder)


def test_every_block_with_full_data(tmp_path):
    run = with_files(full(), tmp_path, ["2025-08-05", "2026-12-21"], ["2025-12-17 17:00", "2026-12-22 19:00"])
    shown = {name: make(run) for name, make in lab.BLOCKS.items()}
    for name, line in {
        # The minutes added up: (1,290 + 6 * 580) of 5,760. From the rounded shares it would be 82.9%, 92.5% and 86.1%.
        "band-week": "| 7 days, December 15 to 21, 2026 | 82.8% | 92.4% | 86.1% |",
        "attention": "Nothing is outside its range.\n\n*Last reading: December 22, 2026, 8:08 PM MST.*",
        "walls": "| North | 67.1% | 78.5% | 81.3% | 21.5% | 0.0% | 14.7% | 3.9% |\n| East |",
        "months-band": "| December 2026 (21 days) | 78.4% | 58.2 | 83.4 | 185 |",
        "days": "| December 21 | 89.6% | 58.7 | 79.8 | 31.8 | 134 | 6.1 | 89 |",
        # Half up: neither 60.6 nor 0.84.
        "band-values": "| Lowest temperature (F) | 60.7 | 60.7 | 60.7 | 60.7 |",
        "watering": "| Mist, orchids in the center | 14 | 0 | 0 |",
        "tank-soil": "| Tank, salt level | 1,200 µS/cm | 800 to 2,000 µS/cm | in range |",
        "plants": "| Vanda orchids | center | April 2026 |\n| Canna lilies | south and west | not recorded |\n"
        "| Fig | rack  b2b | May 2026 |",
        "months-water": "| December 2026 (21 days) | 1,408 | 67 |\n| **Total** | **3,083** | **60** |",
        "months-use": "| December 2026 (21 days) | 233 | 619 | 365 | 15 | 139 | 1,408 |",
        "light": "| 7 days, December 15 to 21, 2026 | 3.76 | 1.85 | 5.00 | 3 | 4 |",
        "reviews": "37 daily reviews, November 15 to December 21, 2026; no day is missing.",
        "files": '| <a href="/static/data/verdify-daily.csv">verdify-daily.csv</a> | 2 | August 5, 2025 | December 21',
    }.items():
        assert line in shown.pop(name), name
    assert not shown
    assert "| Lowest drying power (kPa) | 0.85 |" in lab.band_values(run)
    assert "every day, 60 bursts of 20 seconds with 8 minutes between them, starting 1 hour before solar noon." in (
        lab.watering(run)
    )


def test_every_block_without_data_says_so_in_words(tmp_path):
    run = with_files(answers(EMPTY), tmp_path, [], [])
    no_days = "There is no finished day on record yet."
    said = {
        **dict.fromkeys(("band-week", "walls", "months-band", "days", "months-water", "months-use", "light"), no_days),
        "attention": "There is no reading on record yet.",
        "band-values": "The owner has not set a band yet.",
        "watering": "No watering program is switched on.\n\nNo run is on record for December 8 to 21, 2026.",
        "plants": "The register names no plant.",
        "reviews": "There is no daily review on record yet.",
        "tank-soil": "| Tank, pH | none | 5.5 to 6.5 | not usable: no reading so far |",
        "files": '<a href="/static/data/verdify-hourly.csv">verdify-hourly.csv</a> | 0 |  |  | 1 KB |',
    }
    assert set(said) == set(lab.BLOCKS)
    for name, words in said.items():
        text = lab.BLOCKS[name](run)
        assert words in text and not re.search(r"\b(None|nan|inf)\b|\$", text), name


def test_finished_days_without_any_other_row_are_shown_as_missing():
    run = answers({"FROM lab_day WHERE complete": [{"date": "2026-12-21"}]} | EMPTY)
    assert "| Last full day, December 21, 2026 | no reading | no reading | no reading |" in lab.band_week(run)
    assert "There are no readings of single walls for these days." in lab.band_week(run)
    assert lab.walls(run) == "There are no readings of single walls for November 22 to December 21, 2026."
    assert "Days left out, without a measurement: 30." in lab.days(run)
    assert lab.months_water(run) == "The water meter has no reading in the last 12 months."
    assert lab.light(run) == "The light meter has no full day for November 22 to December 21, 2026."
    for block in (lab.months_band, lab.months_use):
        assert block(run) == "There is no measurement in the last 12 months."


def test_partly_missing_days_are_counted_and_not_guessed():
    some = [{"date": "2026-12-20", "graded_min": 60, "both": 50, "temp": None, "vpd": d("41.7")}]
    table = lab.band_week(full({"FROM lab_day": some}))
    assert "| Last full day, December 21, 2026 | no reading | no reading | no reading |" in table
    assert "| 7 days, December 15 to 21, 2026 (1 day with readings) | 50.0% | no reading | 41.7% |" in table
    holes = DAY | dict.fromkeys(("outdoors", "starts", "gallons"))
    table = lab.days(full({"FROM daily_summary s": [{"date": "2026-12-21", **holes}]}))
    assert "| December 21 | 89.6% | 58.7 | 79.8 | no reading | no reading | 6.1 | no reading |" in table
    assert "Days left out, without a measurement: 29." in table
    # A wall without a graded minute, or without a row, is no wall with 0%, and an unknown probe is not a wall.
    walls = [{"wall": "north", **dict.fromkeys(WALL)}, {"wall": "south", **WALL}, {"wall": "roof", **WALL}]
    run = full({"FROM lab_wall_day": walls})
    shown = dict(line.split(" | ")[:2] for line in lab.walls(run).splitlines()[2:6])
    assert shown == {"| North": "no reading", "| East": "no reading", "| South": "67.1%", "| West": "no reading"}
    assert "Roof" not in lab.walls(run) and "Walls inside" not in lab.attention(run)
    assert "from 67.1% (south) to 67.1% (south)" in lab.band_week(run)
    # A month in which the water meter was silent is not a month without water.
    table = lab.months_use(full({"FROM lab_water_day": FULL["FROM lab_water_day"][1:]}))
    assert "| November 2026 | 259 | 881 | 476 | 15 | 128 | no reading |" in table
    assert "| **Total** | **491** | **1,500** | **841** | **30** | **267** | **1,408** |" in table
    # The tank sends its values one by one, so the last row can lack one.
    tank = FULL["FROM lab_tank"][0] | {"salt": None, "salt_in_range": None}
    text = lab.tank_soil(full({"FROM lab_tank": [tank]}))
    assert "| Tank, salt level | none | 800 to 2,000 µS/cm | unknown |" in text
    # No row for a day with a review means: that day is missing.
    reviews = [{"reviews": 35, "first": "2026-11-15", "last": "2026-12-21"}]
    assert "; 2 days without one." in lab.reviews(full({"FROM lab_review_day": reviews}))
    unknown = [{"kind": "drip", "zone": "wall", "done": 0, "short": 1, "missed": 2, "unknown": 1}]
    text = lab.watering(full({"AS unknown": unknown}))
    assert "| Drip, pots on the south and west walls | 0 | 1 | 2 |" in text
    assert "Runs without a result on record: 1." in text


def test_attention_names_what_is_wrong_and_since_when():
    sensors = [sensor(name, "40.1", "60.4") for name in lab.SENSORS if name not in ("soil_moisture_west", "rh_east")]
    sensors += [sensor("soil_moisture_west", "100", "100"), sensor("rh_east", "40", "50", hours=30)]
    wrong = {
        "hydro_ph BETWEEN 5.5 AND 6.5": [{"ts": "2026-12-01T10:52:00-07:00"}],
        "hydro_ec_us_cm BETWEEN 800 AND 2000": [{"ts": None}],
        "soil_moisture_west <> 100": [{"ts": "2026-11-26T01:30:00+00:00"}],
        "FROM climate CROSS JOIN": sensors,
        "FROM lab_tank": [
            {"ts": ago(minutes=4), "ph": d("4.5"), "ph_in_range": False, "salt": 3710, "salt_in_range": False}
            # A value that is missing in the last row is not out of range.
            | {"temp": None, "temp_in_range": None}
        ],
        "max(date) FILTER (WHERE result = 'done')": [
            row | {"counted_from": "2026-11-03"}
            for row in (
                {"kind": "drip", "zone": "wall", "missed": 4, "short": 1, "done": "2026-11-17"},
                {"kind": "fert_drip", "zone": "wall", "missed": 1, "short": 0, "done": None},
                {"kind": "mister", "zone": "center", "missed": 0, "short": 0, "done": "2026-12-22"},
            )
        ],
        "FROM lab_wall_day": [{"wall": "north", **WALL, "both_in": d("20.5")}, {"wall": "south", **WALL}],
        "max(date) AS date FROM lab_review_day": [{"date": "2026-12-19"}],
    }
    assert lab.attention(full(wrong)).splitlines()[:-2] == [
        "- **Tank, pH:** 4.5, out of range since December 1, 2026. It should be 5.5 to 6.5.",
        "- **Tank, salt level:** 3,710 µS/cm, never in range so far. It should be 800 to 2,000 µS/cm.",
        "- **Drip, pots on the south and west walls:** 4 runs missed and 1 run short, December 16 to 22, 2026. The last "
        "full run was on November 17, 2026.",
        "- **Fertilizer drip, pots on the south and west walls:** 1 run missed, December 16 to 22, 2026. No full run "
        "since the count began on November 3, 2026.",
        "- **Walls inside the band less than half of the time:** north 20.5%, November 22 to December 21, 2026.",
        "- **Daily review:** none since December 19, 2026.",
        # The time is UTC in the database: here it was still November 25.
        "- **Humidity, east wall:** no reading since December 21, 2026, 2:09 PM MST.",
        "- **Soil moisture, west wall:** always 100% since November 25, 2026.",
    ]
    silent = {"FROM climate CROSS JOIN": sensors[:3], "IS NOT NULL": [{"ts": ago(days=9)}]}
    lines = lab.attention(full(silent)).splitlines()
    assert lines[0] == "- **Temperature, west wall:** no reading since December 13, 2026, 8:09 PM MST."
    assert lines[7:9] == ["- And 5 more.", ""]


def test_old_readings_are_said_once_and_not_for_every_sensor():
    old = {"temp_avg IS NOT NULL": [{"ts": ago(hours=26)}], "FROM climate CROSS JOIN": []}
    text = lab.attention(full(old | {"IS NOT NULL": [{"ts": ago(hours=26)}]}))
    assert text.splitlines()[0] == "- **Readings:** none since December 21, 2026, 6:09 PM MST." and "wall:" not in text


def test_the_tank_ranges_are_those_of_the_view():
    view = (ROOT / "db/schema.sql").read_text().split("CREATE VIEW public.v_hydro_status AS", 1)[1].split(";", 1)[0]
    limits = re.findall(r"\(\((hydro_\w+) >= \(([\d.]+)\)[^)]*\) AND \(hydro_\w+ <= \(([\d.]+)\)", view)
    assert {column: (float(low), float(high)) for column, low, high in limits} == {
        column: (low, high) for column, *_, low, high in lab.TANK.values()
    }


def test_a_watering_program_as_a_sentence():
    text = (
        "- **Drip, pots on the south and west walls:** on Monday, Wednesday, Friday and Sunday, 10 minutes, starting "
    )
    slot = SLOT | dict(zone="wall", kind="drip", days=85, on_s=600, count=1, gap_s=0)
    assert lab.program(slot | dict(start_min=-100)) == text + "1 hour 40 minutes before solar noon."
    assert lab.program(slot | dict(start_kind="clock", start_min=13 * 60 + 5)) == text + "at 1:05 PM."
    assert lab.program(slot | dict(start_kind="sunrise", start_min=0)) == text + "at sunrise."
    assert lab.program(slot | dict(start_kind="sunset", start_min=1)) == text + "1 minute after sunset."


def test_numbers_and_dates():
    assert [lab.num(d("0.845"), 2), lab.num(d("-0.01"), 1), lab.num(1234567.5), lab.num(0)] == [
        "0.85",
        "0.0",
        "1,234,568",
        "0",
    ]
    january = lab.date(2026, 1, 9)
    assert lab.span(january - timedelta(days=20), january) == "December 20, 2025 to January 9, 2026"
    run = full({"FROM lab_day WHERE complete": [{"date": "2026-01-09"}]})
    assert run.months() == "date BETWEEN '2025-02-01' AND '2026-01-09'"
    assert full().months() == "date BETWEEN '2026-01-01' AND '2026-12-21'"
    assert lab.moment("2026-07-01T18:00:00+00:00") == "July 1, 2026, 12:00 PM MDT"


def test_pages_are_filled_in_a_copy_and_an_unknown_marker_is_an_error(tmp_path, monkeypatch):
    pages, out = tmp_path / "pages", tmp_path / "out"
    pages.mkdir()
    (pages / "start__contact.md").write_text("# Contact\n")
    (pages / "ai.md").write_text("Before\n\n<!-- block: reviews -->\n\nAfter\n")
    monkeypatch.setattr(lab, "rows", full().rows)
    monkeypatch.setattr(sys, "argv", ["lab-numbers.py", "--pages", str(pages), "--out", str(out), "--data", str(out)])
    assert lab.main() == 0
    assert (out / "start/contact.md").read_text() == "# Contact\n"
    assert (out / "ai.md").read_text().startswith("Before\n\n37 daily reviews, ")
    assert (out / "ai.md").read_text().endswith("*Last review: December 21, 2026.*\n\nAfter\n")
    assert "<!-- block: reviews -->" in (pages / "ai.md").read_text()
    for marker in ("<!-- block: weather -->", "See <!-- block: reviews -->", "<!-- block:reviews -->"):
        with pytest.raises((KeyError, ValueError)):
            lab.fill(marker, full())


def test_a_query_that_fails_ends_the_run_and_writes_nothing(tmp_path, monkeypatch):
    psql = tmp_path / "psql.py"
    psql.write_text(
        "import sys\nsql = sys.stdin.read()\nassert 'default_transaction_read_only = on' in sql\n"
        "if 'broken' in sql:\n    sys.exit('ERROR:  relation does not exist')\nprint('[{\"n\": 1.50}]')\n"
    )
    monkeypatch.setenv("LAB_PSQL", f"{sys.executable} {psql}")
    assert lab_publisher_db.rows("SELECT 1.5 AS n") == [{"n": d("1.50")}]
    pages, out = tmp_path / "pages", tmp_path / "out"
    pages.mkdir()
    (pages / "ai.md").write_text("<!-- block: reviews -->\n")
    monkeypatch.setattr(lab, "rows", lambda sql: lab_publisher_db.rows("SELECT broken"))
    monkeypatch.setattr(sys, "argv", ["lab-numbers.py", "--pages", str(pages), "--out", str(out), "--data", str(out)])
    with pytest.raises(RuntimeError, match="relation does not exist"):
        lab.main()
    assert not out.exists()


def test_the_columns_are_explained_in_the_files_block(tmp_path):
    run = with_files(full(), tmp_path, ["2026-12-21"], ["2026-12-21 23:00"])
    with (tmp_path / "verdify-columns.csv").open("a", newline="") as file:
        csv.writer(file).writerow(["verdify-daily.csv", "temp_min_f", "F", "Temperature, lowest reading"])
    text = lab.files(run)
    assert "<summary>What each column means</summary>\n\n| File | Column | Unit | Meaning |" in text
    assert "| verdify-daily.csv | temp_min_f | F | Temperature, lowest reading |" in text
    (tmp_path / "verdify-hourly.csv").unlink()
    with pytest.raises(FileNotFoundError):
        lab.files(run)
