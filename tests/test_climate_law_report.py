"""scripts/climate-law-report.py: the matching, the uncertainty, days with missing data and the edges of a day.

No database: the days are made here.
"""

import importlib.util
import random
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("climate_law_report", ROOT / "scripts/climate-law-report.py")
law = importlib.util.module_from_spec(spec)
sys.modules["climate_law_report"] = law
spec.loader.exec_module(law)

BEFORE, AFTER = date(2026, 10, 17), date(2026, 11, 18)


def day(first: date, n: int, x: float | None, outdoor: float = 50, moisture: float = 4, sun: float = 3) -> dict:
    return {"day": first + timedelta(days=n), "outdoor": outdoor, "moisture": moisture, "sun": sun, "x": x}


def weather(rng: random.Random) -> dict:
    return {"outdoor": rng.uniform(45, 55), "moisture": rng.uniform(3, 5), "sun": rng.uniform(2, 4)}


# --- matching ---


def test_a_day_is_compared_with_the_mean_of_all_days_before_inside_every_limit() -> None:
    before = [day(BEFORE, 0, 10), day(BEFORE, 1, 20, outdoor=53)] + [
        day(BEFORE, n, 99, outdoor=80) for n in range(2, 10)
    ]
    after = [
        day(AFTER, 0, 1, outdoor=45),  # 5 F from the first day, which is the limit, and 8 F from the second
        day(AFTER, 1, 3, outdoor=51),  # near both
        day(AFTER, 2, 500, outdoor=51, moisture=5.1),  # too much water in the air
        day(AFTER, 3, 500, outdoor=51, sun=1.4),  # too little sun
    ]
    result = law.compare(before, after, "x")
    assert [(new["day"].day, [old["x"] for old in partners]) for new, partners in result.pairs] == [
        (18, [10]),
        (19, [10, 20]),
    ]
    assert (result.before, result.after) == (12.5, 2)  # each day after counts once, however many partners it has


def test_the_rest_of_the_weather_difference_is_taken_out() -> None:
    rng = random.Random(1)  # noqa: S311 - the same test data every time
    before, after = ([day(first, n, None, **weather(rng)) for n in range(20)] for first in (BEFORE, AFTER))
    for days, step in ((before, 0), (after, 7)):
        for one in days:
            one["x"] = 2 * one["outdoor"] - 5 * one["moisture"] + 3 * one["sun"] + step
    result = law.compare(before, after, "x")
    assert result.difference == pytest.approx(7)
    assert result.after - result.before - result.weather == pytest.approx(7)
    assert abs(result.weather) > 0.01


# --- uncertainty ---


def test_the_uncertainty_holds_what_it_promises() -> None:
    """Days alike their neighbours, without any difference: at most 1 of 10 calls is wrong. A large one is found."""
    rng = random.Random(2)  # noqa: S311 - the same test data every time
    figure = law.Figure("x", "x", 0, 1)
    wrong = found = 0
    for _ in range(100):
        noise = 0.0
        periods = []
        for first in (BEFORE, AFTER):
            days = []
            for n in range(28):
                noise = 0.3 * noise + rng.gauss(0, 1)
                days.append(day(first, n, noise, **weather(rng)))
            periods.append(days)
        before, after = periods
        wrong += (
            law.verdict(figure, law.compare(before, after, "x"), law.uncertainty(before, after, "x")) != "not decided"
        )
        for one in after:
            one["x"] += 3
        found += law.verdict(figure, law.compare(before, after, "x"), law.uncertainty(before, after, "x")) == "better"
    assert wrong <= 10
    assert found >= 95


def test_days_alike_their_neighbours_are_less_evidence() -> None:
    before = [
        day(BEFORE, n, 0.1 * (n % 2), outdoor=50 + n % 5, moisture=4 + 0.1 * (n % 7), sun=3 + 0.1 * (n % 3))
        for n in range(24)
    ]
    alike, mixed = (
        [day(AFTER, n, x) for n, x in enumerate(series)] for series in ([0, 0, 0, 6, 6, 6] * 4, [0, 6] * 12)
    )
    assert law.uncertainty(before, alike, "x") > 2 * law.uncertainty(before, mixed, "x")


def test_one_day_before_that_carries_everything_decides_nothing() -> None:
    before = [day(BEFORE, 0, 1)] + [
        day(BEFORE, n, 1, outdoor=70 + n, moisture=9 + n % 3, sun=n % 4) for n in range(1, 20)
    ]
    after = [day(AFTER, n, 50 + n % 2) for n in range(20)]
    assert len(law.compare(before, after, "x").pairs) == 20
    assert law.uncertainty(before, after, "x") is None
    assert law.figures([law.Figure("x", "X", 0, 1)], before, after)[0][-2:] == ["1 / 20", "not decided"]


# --- the rule ---


@pytest.mark.parametrize(
    ("good", "before", "after", "taken_out", "error", "call"),
    [
        (1, 40, 50, 1, 8, "better"),
        (-1, 40, 50, 1, 8, "worse"),
        (1, 40, 50, 1, 9, "not decided"),  # not larger than its uncertainty
        (1, 40, 50, -5, 12, "not decided"),  # only the weather makes it large enough
        (1, 40, 50, 20, 8, "not decided"),  # the weather turns the sign
        (1, 40, 50, 1, None, "not decided"),
        (0, 40, 50, 1, 2, "not judged"),
    ],
)
def test_the_one_rule(good, before, after, taken_out, error, call) -> None:
    result = law.Result(before, after, taken_out, after - before - taken_out, [])
    assert law.verdict(law.Figure("x", "x", 0, good), result, error) == call


def test_electric_heat_and_timers_are_never_judged() -> None:
    judged = {figure.key for figure in (*law.MAIN, *law.UPDATE, *law.EACH_RELAY) if figure.good}
    assert not judged & {"heat1_run_h", "electricity", "mister_center_starts", "mister_center_run_h", "drip_wall_run_h"}
    assert {"heat1_starts", "heat2_run_h", "fog_starts", "gas"} <= judged


# --- one day ---


def steps(first: date, days: int, **values: str | None) -> list[dict]:
    """What the query gives: a row for every five minutes from the first local midnight on, as text."""
    start = int(datetime(first.year, first.month, first.day, tzinfo=law.DENVER).timestamp())
    last = first + timedelta(days=days)
    end = int(datetime(last.year, last.month, last.day, tzinfo=law.DENVER).timestamp())
    reading = {"phase": "3.5", "outdoor": "50", "outdoor_rh": "50", "sun": "100", "wind": "2", "steers_by": "65.3"}
    for wall in ("north", "west", "east", "south"):
        reading |= {f"temp_{wall}": "64", f"vpd_{wall}": "0.9"}
    return [{"t": str(t), **reading, **values} for t in range(start, end, 300)]


def record(**values: object) -> dict:
    relays = {f"{relay}_{what}": "0" for relay in law.RELAYS for what in ("starts", "run_h")}
    return {
        **relays,
        "counter_sample_pct": "100",
        "meter_coverage_pct": "100",
        "water_complete": "t",
        "starts_climate": "90",
        "therms_est": "5",
        "kwh_metered_24h": "29",
        "wetting_gal": "60",
        "lamp_h": "9",
        "band_set": None,
        **values,
    }


def test_a_day_has_its_own_edges_and_its_own_length_when_the_clock_changes() -> None:
    autumn = law.by_local_day(steps(date(2026, 10, 31), 3))
    assert [len(autumn[date(2026, *d)]) for d in ((10, 31), (11, 1), (11, 2))] == [288, 300, 288]
    edges = [datetime.fromtimestamp(autumn[date(2026, 11, 1)][n]["t"], UTC).isoformat() for n in (0, -1)]
    assert edges == ["2026-11-01T06:00:00+00:00", "2026-11-02T06:55:00+00:00"]
    assert len(law.by_local_day(steps(date(2027, 3, 14), 1))[date(2027, 3, 14)]) == 276

    long_day = law.day_values(date(2026, 11, 1), record(), autumn[date(2026, 11, 1)])
    assert long_day["sun"] == pytest.approx(2.5)  # 100 W/m2 for 25 hours
    assert long_day["dry_minutes"] == 7 * 60  # from midnight to 06:00 this night had seven hours


def test_a_figure_without_enough_record_is_left_out_and_the_others_stay() -> None:
    first = date(2026, 11, 20)
    whole = steps(first, 1)
    holes = [{**row, "temp_north": None} if n < 40 else row for n, row in enumerate(whole)]  # 14 % of the day
    values = law.day_values(
        first, record(counter_sample_pct="86.8", water_complete="f"), law.by_local_day(holes)[first]
    )
    assert [values[key] for key in ("band_night", "cold_north", "starts", "gas", "water", "too_cold")] == [None] * 6
    assert (values["cold_west"], values["electricity"], values["outdoor"], values["dried"]) == (0, 29, 50, 100)
    assert law.day_values(first, record(law_records="1440"), law.by_local_day(whole)[first])["too_cold"] == 0


# --- the report ---


def period(first: date, days: int, starts: int, gas: int = 2, water: int = 60, **values: str) -> list[dict]:
    result = []
    for n in range(days):
        one = first + timedelta(days=n)
        reading = {"outdoor": str(48 + n % 5), "outdoor_rh": str(45 + n % 7), "sun": str(100 + n % 4)}
        counted = {"starts_climate": starts + n % 3, "therms_est": gas + n % 2 / 10, "wetting_gal": water + n % 2}
        found = law.by_local_day(steps(one, 1, **reading))[one]
        result.append(law.day_values(one, record(**counted, **values), found))
    return result


@pytest.mark.parametrize(
    ("starts", "gas", "water", "whole", "worse"),
    [
        (130, 2, 60, "not decided", "starts of the six climate relays"),  # one figure alone
        (130, 5, 60, "worse", "starts of the six climate relays, gas"),
        (130, 5, 20, "not decided", "starts of the six climate relays, gas"),  # two are worse, but water is better
        (30, 1, 60, "better", "none"),
    ],
)
def test_the_whole_needs_two_figures_and_none_against_them(starts, gas, water, whole, worse) -> None:
    periods = [(BEFORE, date(2026, 11, 13)), (AFTER, date(2026, 12, 15))]
    text = law.report(periods, period(BEFORE, 28, 60), period(AFTER, 28, starts, gas, water))
    assert f"**As a whole: {whole}.**" in text
    assert f"- Worse: {worse}.\n" in text


def test_the_report_says_what_is_missing_and_sets_the_short_mist_apart() -> None:
    law_on = {"mist_pulses": "60", "law_records": "1440", "band_set": "2026-11-16"}
    before = period(BEFORE, 28, 60)
    before[0]["outdoor"] = 80  # too warm to be a partner
    after = period(AFTER, 34, 130, 5, late_pulses="23", **law_on)
    after += period(date(2026, 12, 22), 1, 130, 5, late_pulses="0", **law_on)
    periods = [(BEFORE, date(2026, 11, 13)), (AFTER, date(2026, 12, 23))]
    text = law.report(periods, before, after)
    assert text == law.report(periods, before, after)
    assert "34 of the 36 days after can be compared." in text
    assert "| no data | 0.0 | – | no data on one side | 0 / 34 | not decided |" in text
    assert "That was so on 1 of the 35 days after. Such days are not in the comparison above." in text
    assert (
        "Their outdoor mean was 48 to 52 °F. All days after had 48 to 52 °F. "
        "The partners are 27 of the 28 days before, from 18 October to 13 November 2026."
    ) in text
    assert "| What the controller steers by, above the mean of the three walls (°F) | 1.3 | 1.3 |" in text
    assert "| Nights that dried out (% of nights) | 100 | 100 | – | 0 | 27 / 34 | not judged |" in text
    assert "| 22 Dec | 48 |" in text
    assert "- Not on record as a complete day: 23 Dec.\n" in text
    assert "Lowest free memory** of the controller: no data before, no data after." in text


def test_days_with_the_short_mist_are_compared_when_they_are_the_rule() -> None:
    after = period(date(2026, 12, 25), 14, 130, mist_pulses="60", late_pulses="0")
    text = law.report(
        [(BEFORE, date(2026, 11, 13)), (date(2026, 12, 25), date(2027, 1, 7))], period(BEFORE, 28, 60), after
    )
    assert "14 of the 14 days after can be compared." in text
    assert "That was so on 14 of the 14 days after.\n" in text
    assert "| Days on which this mist was over by about 16:00 | 0 of 28 | 14 of 14 |" in text
