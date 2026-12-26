"""Climate rows that repeat unchanged are flagged as frozen and not graded, and the operator API counts the same rows.

Two hours of one-minute climate rows have probes that move, with three runs inside them. A second day has none.

  run A  minutes 30-49   20 identical rows (averages and every zone probe), far above the band: rows 2 to 20 are
                         frozen, so rows 16 to 20 are; the buckets 35, 40 and 45 hold frozen rows only and are not
                         graded; bucket 30 is graded on its first row alone.
  run B  minutes 70-84   15 identical rows: not frozen (a run must be longer than 15 rows).
  run C  minutes 90-109  20 rows with every probe null and the averages moving (a replayed gap-log row): not frozen.
"""

import asyncio
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
from test_dashboard_db_band_compliance import LOGIN, OWNER, connect, fetch, seed

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("temp_low", "temp_high", "vpd_low", "vpd_high")
BAND = {"temp_low": 60.0, "temp_high": 75.0, "vpd_low": 0.4, "vpd_high": 1.4}
DAY = date(2026, 11, 4)
W0 = datetime(2026, 11, 4, 15, tzinfo=UTC)  # 08:00 MST
OTHER_DAY = date(2026, 11, 2)
OTHER_W0 = datetime(2026, 11, 2, 15, tzinfo=UTC)
PROBES = ("temp_north", "temp_south", "temp_east", "temp_west", "rh_north", "rh_south", "rh_east", "rh_west")
COLUMNS = ("ts", "temp_avg", "vpd_avg", *PROBES)
RUN_A = range(30, 50)
RUN_B = range(70, 85)
RUN_C = range(90, 110)
FROZEN_A = (90.0, 2.1, 89.0, 90.5, 90.2, 90.3, 30.0, 31.0, 32.0, 33.0)


def moving(ts: datetime) -> tuple:
    x = ts.timestamp()
    temp = 68 + 3 * math.sin(x / 700.0)
    rh = 55 + 5 * math.cos(x / 900.0)
    return (temp, 0.9 + 0.2 * math.sin(x / 800.0), *(temp + k / 10 for k in range(4)), *(rh + k for k in range(4)))


def day_rows(w0: datetime, runs: bool) -> list[tuple]:
    rows = []
    for minute in range(120):
        ts = w0 + timedelta(minutes=minute)
        if runs and minute in RUN_A:
            values = FROZEN_A
        elif runs and minute in RUN_B:
            values = moving(w0 + timedelta(minutes=RUN_B[0]))
        elif runs and minute in RUN_C:
            values = (moving(ts)[0], moving(ts)[1], *([None] * len(PROBES)))
        else:
            values = moving(ts)
        rows.append((ts, *values))
    return rows


def readings() -> list[tuple]:
    return day_rows(W0, True) + day_rows(OTHER_W0, False)


def expected_frozen(rows: list[tuple]) -> set[datetime]:
    """The definition read independently: repeats inside a run of more than 15 identical rows."""
    frozen, run = set(), []
    for row in rows + [None]:
        same = row is not None and run and row[1:] == run[-1][1:] and (row[1] is not None or row[2] is not None)
        if same:
            run.append(row)
            continue
        if len(run) > 15:
            frozen.update(r[0] for r in run[1:])
        run = [row] if row is not None else []
    return frozen


def band_rows() -> list[tuple]:
    rows = []
    for w0 in (W0, OTHER_W0):
        ts = w0 - timedelta(minutes=10)
        while ts <= w0 + timedelta(hours=2):
            rows.extend((ts + timedelta(seconds=17), role, BAND[role]) for role in ROLES)
            ts += timedelta(minutes=5)
    return rows


async def install(dsn: str) -> None:
    await seed(dsn, COLUMNS, readings(), band_rows())
    owner = await connect(dsn, OWNER)
    try:
        for day in (DAY, OTHER_DAY):
            await owner.execute("SELECT public.fn_band_compliance_store($1)", day)
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    asyncio.run(install(campaign_dsn))
    return campaign_dsn


def run(coroutine):
    return asyncio.run(coroutine)


def frozen(dsn: str, start: datetime, end: datetime) -> list[asyncpg.Record]:
    return run(fetch(dsn, "SELECT * FROM public.fn_climate_frozen_rows($1, $2)", start, end))


def minute(m: int) -> datetime:
    return W0 + timedelta(minutes=m)


def test_twenty_identical_rows_rows_16_to_20_are_flagged_with_every_repeat(dsn):
    rows = frozen(dsn, W0, W0 + timedelta(hours=2))
    got = {r["ts"] for r in rows}
    assert got == expected_frozen(day_rows(W0, True))
    assert got == {minute(m) for m in RUN_A[1:]}
    assert {minute(m) for m in RUN_A[15:20]} <= got  # rows 16 to 20
    assert minute(RUN_A[0]) not in got  # the run's first row is the last real reading
    assert {(r["run_start"], r["run_rows"]) for r in rows} == {(minute(30), 20)}


def test_fifteen_identical_rows_and_replayed_rows_are_not_frozen(dsn):
    got = {r["ts"] for r in frozen(dsn, W0, W0 + timedelta(hours=2))}
    assert not got & {minute(m) for m in (*RUN_B, *RUN_C)}
    assert frozen(dsn, OTHER_W0, OTHER_W0 + timedelta(hours=2)) == []


def test_a_window_edge_inside_a_run_still_sizes_the_whole_run(dsn):
    # Rows 16 to 20 alone, and rows 2 to 5 alone: the 15 rows either side of the window size the run.
    assert [r["ts"] for r in frozen(dsn, minute(45), minute(50))] == [minute(m) for m in range(45, 50)]
    assert [r["ts"] for r in frozen(dsn, minute(30), minute(35))] == [minute(m) for m in range(31, 35)]
    assert {r["run_rows"] for r in frozen(dsn, minute(45), minute(50))} == {20}


def test_frozen_rows_are_not_graded(dsn):
    grades = {
        r["bucket"]: r for r in run(fetch(dsn, "SELECT * FROM public.fn_band_compliance_5m($1, $2)", W0, minute(120)))
    }
    for m in (35, 40, 45):
        assert minute(m) not in grades, m
    # Bucket 30 is graded on run A's first row alone; bucket 50 holds moving rows only.
    assert grades[minute(30)]["temp_f"] == pytest.approx(FROZEN_A[0])
    assert grades[minute(30)]["temp_grade"] == 1
    assert minute(50) in grades and grades[minute(50)]["temp_grade"] == 0
    # Run B and run C are graded like any other rows.
    for m in (70, 75, 80, 90, 95, 100, 105):
        assert minute(m) in grades, m
    assert len(grades) == 24 - 3
    # The stored day leaves the three buckets out, and the day without a frozen row keeps all of its own.
    days = run(
        fetch(dsn, "SELECT date, graded_min FROM public.daily_band_compliance WHERE date IN ($1, $2)", DAY, OTHER_DAY)
    )
    assert dict(map(tuple, days)) == {DAY: 105, OTHER_DAY: 120}


def test_the_refresh_duty_still_grades_and_cannot_read_the_frozen_rows(dsn):
    [row] = run(fetch(dsn, "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n", user=LOGIN))
    assert row["n"] >= 2
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        run(fetch(dsn, "SELECT * FROM public.fn_climate_frozen_rows($1, $2)", W0, minute(120), user=LOGIN))


def operator_frozen_count(dsn: str, start: datetime, end: datetime) -> int:
    """#1981: the operator API's frozen-row read (api/product_metrics.py), run as written."""
    import sys

    api = str(ROOT / "api")
    if api not in sys.path:
        sys.path.insert(0, api)
    import product_metrics

    [row] = run(fetch(dsn, product_metrics.FROZEN_ROWS_SQL, start, end))
    return row["n"]


def test_1981_operator_read_counts_19_of_20_identical_rows_and_matches_the_function(dsn):
    # Run A is 20 identical rows: 19 are frozen, so the gauge reads 19 for a window holding the run.
    assert operator_frozen_count(dsn, W0, W0 + timedelta(hours=1)) == 19
    # The same rows as fn_climate_frozen_rows for every window, including windows that cut a run.
    for start, end in (
        (W0, W0 + timedelta(hours=2)),
        (minute(45), minute(50)),
        (minute(30), minute(35)),
        (minute(60), minute(120)),
        (OTHER_W0, OTHER_W0 + timedelta(hours=2)),
    ):
        assert operator_frozen_count(dsn, start, end) == len(frozen(dsn, start, end)), (start, end)
