"""Migration 324 (#1666) on a private TimescaleDB: frozen climate rows are flagged and not graded.

The CI campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. The test builds 290 as test_dashboard_db_band_compliance does
(db/schema.sql, the matview-refresh duty, 290's body), writes two hours of one-minute climate rows whose probes move,
with three runs inside them, stores the day and a second day with 290's store, then runs the statements between
324's $predecessor$ and $successor$ blocks:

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
from test_dashboard_db_band_compliance import (
    LOGIN,
    OWNER,
    PRODUCTION_ROLES,
    REFRESH_DUTY,
    as_admin,
    connect,
    fetch,
    private_dsn,
    schema_script,
)
from test_dashboard_db_band_compliance import migration_body as body_290

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "db/migrations/324-frozen-climate-rows-not-graded.sql"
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


def migration_body() -> str:
    sql = MIGRATION.read_text()
    assert sql.count("END $predecessor$;") == 1 and sql.count("DO $successor$") == 1
    return sql.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]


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
    admin = await connect(dsn)
    try:
        if await admin.fetchval("SELECT to_regclass('public.daily_band_compliance') IS NOT NULL"):
            pytest.fail("test_dashboard_db_frozen_climate_324 needs a fresh database")
    finally:
        await admin.close()
    await as_admin(dsn, PRODUCTION_ROLES)
    await as_admin(dsn, schema_script())
    await as_admin(dsn, REFRESH_DUTY)
    owner = await connect(dsn, OWNER)
    try:
        await owner.execute("SET search_path = pg_catalog, public, pg_temp;\n" + body_290())
        await owner.execute(
            "INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery') ON CONFLICT (id) DO NOTHING"
        )
        await owner.executemany(
            f"INSERT INTO public.climate (greenhouse_id, {', '.join(COLUMNS)}) "
            f"VALUES ('vallery', {', '.join(f'${i + 1}' for i in range(len(COLUMNS)))})",
            readings(),
        )
        await owner.executemany(
            "INSERT INTO public.setpoint_snapshot (ts, parameter, value, greenhouse_id, zone, band_role) "
            "VALUES ($1, 'band_house_' || $2, $3, 'vallery', 'house', $2)",
            band_rows(),
        )
        # Both days are stored by 290 before 324, as production's are; 324 regrades the day with a frozen row only.
        for day in (DAY, OTHER_DAY):
            await owner.execute("SELECT public.fn_band_compliance_store($1)", day)
        await owner.execute(
            "CREATE TABLE public.test_324_before AS SELECT date, graded_min, computed_at FROM public.daily_band_compliance"
        )
        await owner.execute("SET search_path = pg_catalog, public, pg_temp;\n" + migration_body())
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def dsn():
    value = private_dsn()
    asyncio.run(install(value))
    return value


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


def test_the_migration_regraded_only_the_day_with_a_frozen_row(dsn):
    before = {r["date"]: r for r in run(fetch(dsn, "SELECT * FROM public.test_324_before"))}
    after = {
        r["date"]: r for r in run(fetch(dsn, "SELECT date, graded_min, computed_at FROM public.daily_band_compliance"))
    }
    assert before[DAY]["graded_min"] == 120 and after[DAY]["graded_min"] == 105
    assert after[DAY]["computed_at"] > before[DAY]["computed_at"]
    assert after[OTHER_DAY]["graded_min"] == before[OTHER_DAY]["graded_min"] == 120
    assert after[OTHER_DAY]["computed_at"] == before[OTHER_DAY]["computed_at"]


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
