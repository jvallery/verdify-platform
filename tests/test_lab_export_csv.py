"""scripts/lab-export-csv.py: the data files of the lab site. No database here: tests/test_dashboard_db_lab_views_331.py
runs the same queries on a private one."""

import csv
import importlib.util
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("lab_export_csv", ROOT / "scripts/lab-export-csv.py")
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)


def second(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=export.DENVER).timestamp())


def day(date: str, **known) -> dict:
    return {column.name: None for column in export.DAILY} | {"date": date} | known


def hour(text: str, **known) -> dict:
    return {c.name: None for c in export.HOURLY if c.sql} | {"hour": second(text) // 3600, "readings": 60} | known


def run(monkeypatch, tmp_path, days=(), hours=(), messages=()) -> dict[str, list[dict]]:
    """The three files, read back, made from these answers of the database."""

    def rows(sql: str) -> list:
        return list(messages if "equipment_state" in sql else hours if "FROM climate" in sql else days)

    monkeypatch.setattr(export, "rows", rows)
    monkeypatch.setattr(sys, "argv", ["lab-export-csv.py", "--out", str(tmp_path / "data")])
    assert export.main() == 0
    found = {}
    for path in (tmp_path / "data").iterdir():
        assert path.read_bytes().isascii()
        with path.open(newline="") as file:
            found[path.name.removeprefix("verdify-").removesuffix(".csv")] = list(csv.DictReader(file))
    return found


def test_minutes_are_split_at_every_full_hour():
    start = second("2026-12-21T10:50")
    messages = [[start, True], [start + 4500, False], [start + 4500, True], [start + 4800, False]]
    ten = start // 3600
    assert export.minutes_on(messages, start + 9000) == {ten: 10, ten + 1: 60, ten + 2: 10}
    # Still on at the last message: it counts on to the end, and not beyond.
    assert export.minutes_on([[start, True]], start + 1200) == {ten: 10, ten + 1: 10}
    assert export.minutes_on([[start, False]], start + 1200) == export.minutes_on([], start) == {}


def test_full_data(monkeypatch, tmp_path):
    found = run(
        monkeypatch,
        tmp_path,
        [day("2026-12-21", temp_min_f=Decimal("58.7"), furnace_h=Decimal("0.50"), heater_h=Decimal("0.00"))],
        [hour("2026-12-21T10:00", temp_f=Decimal("66.0")), hour("2026-12-21T11:00"), hour("2026-12-22T00:00")],
        [
            {
                "equipment": "heat2",
                "messages": [[second("2026-12-21T10:45"), True], [second("2026-12-21T11:15"), False]],
            },
            {"equipment": "heat1", "messages": [[second("2026-12-22T00:20"), True]]},
        ],
    )
    [only] = found["daily"]
    assert (only["date"], only["temp_min_f"], only["furnace_h"], only["water_gal"]) == (
        "2026-12-21",
        "58.7",
        "0.50",
        "",
    )
    first, second_hour, today = found["hourly"]
    assert (first["hour_local"], first["hour_utc"]) == ("2026-12-21 10:00", "2026-12-21 17:00")
    assert (first["temp_f"], first["temp_east_f"], first["furnace_min"]) == ("66.0", "", "15.0")
    assert (second_hour["furnace_min"], second_hour["heater_min"]) == ("15.0", "0.0")
    # The day is not over, so there is no daily record to compare with. The heater is still on.
    assert (today["heater_min"], today["furnace_min"]) == ("40.0", "0.0")


def test_minutes_that_do_not_match_the_daily_record_stay_empty(monkeypatch, tmp_path):
    lost = [[second("2026-12-20T10:00"), True], [second("2026-12-20T14:00"), False]]
    found = run(
        monkeypatch,
        tmp_path,
        # The message "off" came three hours late. There is no record of the fan, and no record of December 19 at all.
        [day("2026-12-20", furnace_h=Decimal("1.00"), vent_h=Decimal("3.90")), day("2026-12-21")],
        [hour("2026-12-19T10:00"), hour("2026-12-20T10:00")],
        [{"equipment": name, "messages": lost} for name in ("heat2", "vent", "fan1")],
    )
    without, day_20 = found["hourly"]
    assert {without[c] for c in without if c.endswith("_min")} == {""}
    assert (day_20["furnace_min"], day_20["vent_min"], day_20["fan1_min"]) == ("", "60.0", "")


def test_an_empty_database_gives_files_with_a_head_only(monkeypatch, tmp_path):
    found = run(monkeypatch, tmp_path)
    assert found["daily"] == found["hourly"] == []
    assert (tmp_path / "data/verdify-daily.csv").read_text().startswith("date,temp_mean_f,")


def test_every_column_is_explained(monkeypatch, tmp_path):
    columns = run(monkeypatch, tmp_path)["columns"]
    for name in ("daily", "hourly"):
        head = (tmp_path / f"data/verdify-{name}.csv").read_text().strip().split(",")
        assert head == [row["column"] for row in columns if row["file"] == f"verdify-{name}.csv"]
        assert len(head) == len(set(head))
    assert all(row["meaning"] for row in columns)
    assert not any(word in str(columns).lower() for word in ("occup", "presence"))


def test_a_query_that_fails_writes_no_file(monkeypatch, tmp_path):
    def rows(sql: str) -> list:
        if "equipment_state" in sql:
            raise RuntimeError("a query failed")
        return []

    monkeypatch.setattr(export, "rows", rows)
    monkeypatch.setattr(sys, "argv", ["lab-export-csv.py", "--out", str(tmp_path / "data")])
    with pytest.raises(RuntimeError, match="a query failed"):
        export.main()
    assert not (tmp_path / "data").exists()
