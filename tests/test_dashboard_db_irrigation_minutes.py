"""Minutes of water by line, cause and day, and the coverage of each day, on production's schema.

``fn_irrigation_minutes_daily`` is what API-IRR-10 reads. Its rows equal an edge walk in plain Python
(``irrigation_db_support.expected_minutes``) on real days and on made-up ones: a midnight, the 25-hour day, an outage,
a day without data. Every login that needs the minutes and the coverage reads them, and the API login does not.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
import time

import irrigation_db_support as support
import pytest
from campaign_schema import OWNER
from conftest import isolated_mutation_test_dsn

asyncpg = pytest.importorskip("asyncpg")

try:
    DSN = isolated_mutation_test_dsn()
except ValueError:
    DSN = None

pytestmark = pytest.mark.skipif(DSN is None, reason="needs VERDIFY_ISOLATED_TEST_DSN (campaign private PostgreSQL)")

COLUMNS = [
    ("greenhouse_id", "text"),
    ("local_day", "date"),
    ("zone", "text"),
    ("line_id", "text"),
    ("cause", "text"),
    ("chemistry", "text"),
    ("slot_id", "integer"),
    ("minutes", "double precision"),
    ("pulses", "integer"),
    ("gal", "integer"),
    ("partial", "boolean"),
]
DAY = dt.date
# Every day from before the first edge to today.
MINUTES = "SELECT * FROM public.fn_irrigation_minutes_daily('2025-01-01', (now() AT TIME ZONE 'America/Denver')::date)"


def run(coro):
    return asyncio.run(coro)


async def connect(user: str = OWNER):
    return await asyncpg.connect(DSN, user=user)


@pytest.fixture(scope="module")
def database(campaign_dsn):
    async def setup():
        conn = await connect()
        try:
            await support.make_hypertable(conn)
            await support.seed_program(conn)
            await conn.execute(support.DAYS_FIXTURE.read_text())
            # Today is the newest climate day; the fixture carries no climate rows.
            await conn.execute("INSERT INTO public.climate (ts, greenhouse_id) VALUES (now(), 'vallery')")
            await conn.execute("ANALYZE")
        finally:
            await conn.close()

    run(setup())


async def fetch_snapshot():
    """The function's rows and the edge walk's expectation, under one now()."""
    conn = await connect()
    try:
        async with conn.transaction():
            inputs = await support.read_inputs(conn)
            rows = {tuple(r) for r in await conn.fetch(MINUTES)}
            coverage = {
                r["local_day"]: r["coverage"]
                for r in await conn.fetch("SELECT local_day, coverage FROM public.v_irrigation_day_coverage")
            }
        return rows, support.expected_minutes(*inputs), coverage, inputs[-1]
    finally:
        await conn.close()


def by_line(rows, day):
    return {r[3]: r for r in rows if r[1] == day}


def test_the_columns_are_the_final_contract(database):
    async def check():
        conn = await connect()
        try:
            function = await conn.fetchrow(
                "SELECT pg_get_function_result(p.oid) AS result, p.prosecdef, p.provolatile::text AS provolatile, "
                "p.proconfig FROM pg_proc p WHERE p.oid = 'public.fn_irrigation_minutes_daily(date, date)'::regprocedure"
            )
            coverage = [
                (r["column_name"], r["data_type"])
                for r in await conn.fetch(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'v_irrigation_day_coverage' ORDER BY ordinal_position"
                )
            ]
            return function, coverage
        finally:
            await conn.close()

    function, coverage = run(check())
    assert coverage == [("greenhouse_id", "text"), ("local_day", "date"), ("coverage", "text")]
    assert function["result"] == "TABLE(" + ", ".join(f"{n} {t}" for n, t in COLUMNS) + ")"
    assert function["prosecdef"] and function["provolatile"] == "s"
    assert function["proconfig"] == ["search_path=pg_catalog, public, pg_temp"]


def test_real_days_match_the_edge_walk_and_the_pinned_values(database):
    rows, expected, coverage, _ = run(fetch_snapshot())
    assert rows == expected
    # 2026-05-29: the wall drip's last run (L01), with every other line exercised.
    may = by_line(rows, DAY(2026, 5, 29))
    assert may["L01"] == ("vallery", DAY(2026, 5, 29), "wall", "L01", "unknown", "clean", None, 1.9, 1, 3, False)
    assert may["L02"][4:] == ("feed", "fert", None, 6.0, 1, 1, False)
    assert may["L03"][2:] == ("supply", "L03", "feed", "fert", None, 23.6, 4, None, False)
    assert may["L04"][7:] == (37.0, 52, 4, False)
    assert may["L11"][2:] == ("fog", "L11", "vpd", "clean", None, 77.6, 60, 10, False)
    # 2026-07-10: south and west misting, on a day an ingestor gap touched.
    july = by_line(rows, DAY(2026, 7, 10))
    assert july["L07"][2:] == ("south", "L07", "vpd", "clean", None, 31.0, 11, 1, True)
    assert july["L09"][2:] == ("west", "L09", "vpd", "clean", None, 4.9, 4, 1, True)
    assert set(july) == {"L04", "L07", "L09", "L11"}
    # October center misting.
    assert by_line(rows, DAY(2026, 10, 12))["L04"][7:] == (3.6, 7, 0, False)
    assert by_line(rows, DAY(2026, 10, 17))["L04"][7:] == (1.2, 2, 0, False)
    assert by_line(rows, DAY(2026, 10, 23))["L04"][7:] == (2.3, 5, 1, True)
    assert by_line(rows, DAY(2026, 10, 23))["L11"][7:] == (11.2, 7, 5, True)
    assert [coverage[DAY(2026, 10, d)] for d in (22, 23, 24)] == ["complete", "partial", "partial"]


def test_fall_back_day_splits_at_local_midnight(database):
    rows, expected, coverage, _ = run(fetch_snapshot())
    assert rows == expected
    halloween, fall_back = by_line(rows, DAY(2026, 10, 31)), by_line(rows, DAY(2026, 11, 1))
    # 23:50 on 10-31 to 00:10 on 11-01: ten minutes each side, one pulse, on its start day.
    # Its only overlapping delta is ambiguous: 0 gallons, not NULL, though
    # 10-31 has no delta of its own.
    assert halloween["L05"][7:] == (10.0, 1, 0, False)
    assert fall_back["L05"][7:] == (10.0, 0, 0, False)
    # All of 2026-11-01 is 25 hours.
    assert fall_back["L06"][7:] == (1500.0, 1, 3, False)
    assert coverage[DAY(2026, 11, 1)] == "complete"


def test_outage_partial_no_data_and_today_are_honest(database):
    rows, expected, coverage, now = run(fetch_snapshot())
    assert rows == expected
    outage = by_line(rows, DAY(2026, 9, 15))
    assert coverage[DAY(2026, 9, 15)] == "partial"
    assert set(outage) == {"L04", "L11"}  # never zero-filled
    assert outage["L04"][7:] == (1.5, 1, 1, True)
    assert outage["L11"][7:] == (3.0, 1, 0, True)
    # One gap covers 09-20 whole: no_data and no minutes row, though the drip ran through it.
    assert coverage[DAY(2026, 9, 20)] == "no_data"
    assert not by_line(rows, DAY(2026, 9, 20))
    assert by_line(rows, DAY(2026, 9, 19))["L01"][7:] == (150.0, 1, None, True)
    assert by_line(rows, DAY(2026, 9, 21))["L01"][7:] == (30.0, 0, None, True)
    # A complete day without runs has a coverage row and no minutes rows.
    assert coverage[DAY(2026, 9, 1)] == "complete" and not by_line(rows, DAY(2026, 9, 1))
    assert coverage[support.local_day(now)] == "partial"


def test_gallons_whole_null_and_zero(database):
    rows, _, _, _ = run(fetch_snapshot())
    feed = by_line(rows, DAY(2026, 9, 25))
    assert feed["L03"][2:] == ("supply", "L03", "feed", "fert", None, 8.0, 1, None, False)
    # Only a high_delta and a phantom zero: no accepted delta that day.
    assert feed["L02"][7:] == (6.0, 1, None, False)
    assert all(r[9] is None for r in rows if r[3] == "L03")
    assert all(isinstance(r[9], int) for r in rows if r[3] != "L03" and r[9] is not None)


def test_days_after_the_newest_climate_row_have_no_data(database):
    async def scenario():
        conn = await connect()
        try:
            tr = conn.transaction()
            await tr.start()
            try:
                await conn.execute("DELETE FROM public.climate")
                # No climate row at all: nothing was recorded, so no day is complete.
                silent = {
                    r["coverage"] for r in await conn.fetch("SELECT coverage FROM public.v_irrigation_day_coverage")
                }
                silent_rows = await conn.fetch(MINUTES)
                silent_expected = support.expected_minutes(*await support.read_inputs(conn))
                assert silent == {"no_data"}
                assert not silent_rows and not silent_expected
                await conn.execute(
                    "INSERT INTO public.climate (ts, greenhouse_id) VALUES "
                    "(('2026-10-18 12:00'::timestamp AT TIME ZONE 'America/Denver'), 'vallery')"
                )
                coverage = {
                    r["local_day"]: r["coverage"]
                    for r in await conn.fetch("SELECT local_day, coverage FROM public.v_irrigation_day_coverage")
                }
                inputs = await support.read_inputs(conn)
                rows = {tuple(r) for r in await conn.fetch(MINUTES)}
                return coverage, rows, support.expected_minutes(*inputs)
            finally:
                await tr.rollback()
        finally:
            await conn.close()

    coverage, rows, expected = run(scenario())
    assert rows == expected
    assert coverage[DAY(2026, 10, 17)] == "complete"
    assert coverage[DAY(2026, 10, 18)] == "partial"
    assert all(state == "no_data" for day, state in coverage.items() if day > DAY(2026, 10, 18))
    assert max(r[1] for r in rows) == DAY(2026, 10, 18)


def test_a_range_returns_the_rows_of_its_days(database):
    async def compare():
        conn = await connect()
        try:
            async with conn.transaction():
                today = await conn.fetchval("SELECT (now() AT TIME ZONE 'America/Denver')::date")
                ranges = [
                    (DAY(2026, 5, 29), DAY(2026, 5, 29)),
                    (DAY(2026, 5, 27), DAY(2026, 7, 11)),
                    (DAY(2026, 9, 19), DAY(2026, 9, 21)),
                    (DAY(2026, 9, 20), DAY(2026, 9, 20)),
                    (DAY(2026, 10, 31), DAY(2026, 11, 1)),
                    (DAY(2026, 11, 1), today),
                    (DAY(2025, 1, 1), today),
                ]
                every_day = await conn.fetch(MINUTES)
                out = []
                for low, high in ranges:
                    days = {tuple(r) for r in every_day if low <= r["local_day"] <= high}
                    found = {
                        tuple(r)
                        for r in await conn.fetch("SELECT * FROM public.fn_irrigation_minutes_daily($1, $2)", low, high)
                    }
                    out.append((low, high, days, found))
                empty = await conn.fetch(
                    "SELECT * FROM public.fn_irrigation_minutes_daily($1, $2)", today, DAY(2026, 1, 1)
                )
                null = await conn.fetch("SELECT * FROM public.fn_irrigation_minutes_daily(NULL, $1)", today)
                return out, empty, null
        finally:
            await conn.close()

    out, empty, null = run(compare())
    for low, high, days, found in out:
        assert found == days, (low, high)
    assert sum(len(days) for *_, days, _ in out) > 100
    assert not empty and not null


def test_gallons_reconcile_with_run_accounting(database):
    async def compare():
        conn = await connect()
        try:
            async with conn.transaction():
                accounting = await conn.fetch(
                    "SELECT (r.run_start AT TIME ZONE 'America/Denver')::date AS local_day, r.relay_slug, "
                    "round(sum(r.meter_attributed_gal)::numeric)::int AS gal "
                    "FROM public.v_water_run_accounting r GROUP BY 1, 2 HAVING sum(r.meter_attributed_gal) IS NOT NULL"
                )
                return accounting, await conn.fetch(f"{MINUTES} WHERE pulses > 0")
        finally:
            await conn.close()

    accounting, minutes = run(compare())
    lines = {relay: line for relay, (line, *_) in support.LINE_MAP.items()}
    mine = {(r["local_day"], r["line_id"]): r["gal"] for r in minutes}
    checked = 0
    for r in accounting:
        key = (r["local_day"], lines[r["relay_slug"]])
        if key in mine:  # no_data days have no minutes rows
            assert mine[key] == r["gal"], key
            checked += 1
    assert checked > 20


def test_runtime_logins_read_and_the_api_login_is_denied(database):
    async def as_login(login):
        conn = await connect(login)
        try:
            results = {}
            for name, sql in (
                ("coverage", "SELECT count(*) FROM public.v_irrigation_day_coverage"),
                ("function", "SELECT count(*) FROM public.fn_irrigation_minutes_daily('2026-05-28', '2026-05-30')"),
                ("raw", "SELECT count(*) FROM public.water_meter_events"),
            ):
                try:
                    results[name] = await conn.fetchval(sql)
                except asyncpg.PostgresError as exc:
                    results[name] = exc.sqlstate
            return results
        finally:
            await conn.close()

    async def acl():
        conn = await connect()
        try:
            relations = await conn.fetch(
                "SELECT a.grantee::regrole::text AS grantee, a.privilege_type "
                "FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a "
                "WHERE c.oid = 'public.v_irrigation_day_coverage'::regclass"
            )
            function = await conn.fetch(
                "SELECT a.grantee, a.grantee::regrole::text AS name, a.privilege_type FROM pg_proc p "
                "CROSS JOIN LATERAL aclexplode(p.proacl) a "
                "WHERE p.oid = 'public.fn_irrigation_minutes_daily(date, date)'::regprocedure"
            )
            return relations, function
        finally:
            await conn.close()

    duties = {"verdify_mcp_runtime", "verdify_ingestor_runtime", "verdify_dashboard_runtime"}
    for duty in duties:
        results = run(as_login(f"{duty}_login"))
        assert results["coverage"] > 0 and results["function"] > 0, (duty, results)
        # The view and the function need no grant on the meter's table. Only the dashboard has one, for its own reads.
        assert (results["raw"] == "42501") is (duty != "verdify_dashboard_runtime"), (duty, results)
    api = run(as_login("verdify_api_runtime_login"))
    assert api == {"coverage": "42501", "function": "42501", "raw": "42501"}
    relations, function = run(acl())
    assert {(r["grantee"], r["privilege_type"]) for r in relations if r["grantee"] != "verdify"} == {
        (duty, "SELECT") for duty in duties
    }
    assert {r["name"] for r in function} == {"verdify", *duties}
    assert all(r["grantee"] != 0 and r["privilege_type"] == "EXECUTE" for r in function)


def p95(samples):
    ordered = sorted(samples)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


# Not collected by the campaign (the name is not test_*): under the load of CI the reads and the two years of rows took
# most of its time. Run by hand with VERDIFY_ISOLATED_TEST_DSN set: pytest -o python_functions='perf_*' <this file>
def perf_production_sized_thirty_day_read_stays_under_two_seconds_at_p95(database):
    """Two years of edges and meter events at the April-July 2026 density.

    The gate is the 30-day p95 of fn_irrigation_minutes_daily, which API-IRR-10 reads.
    """

    async def scenario():
        conn = await connect()
        try:
            tr = conn.transaction()
            await tr.start()
            try:
                for table in ("equipment_state", "water_meter_events", "data_gaps"):
                    await conn.execute(f"DELETE FROM public.{table}")
                # As the server of production is set: compiling a plan over so many chunks takes half a minute.
                await conn.execute("SET LOCAL jit = off")
                now = await conn.fetchval("SELECT now()")
                edges, events, gaps = support.production_sized_rows(now)
                await support.load_production_sized(conn, edges, events, gaps)
                today = support.local_day(now)
                low = today - dt.timedelta(days=29)
                function = []
                for _ in range(20):
                    started = time.perf_counter()
                    rows = await conn.fetch("SELECT * FROM public.fn_irrigation_minutes_daily($1, $2)", low, today)
                    function.append(time.perf_counter() - started)
                started = time.perf_counter()
                long_rows = await conn.fetch(
                    "SELECT * FROM public.fn_irrigation_minutes_daily($1, $2)", today - dt.timedelta(days=399), today
                )
                long_read = time.perf_counter() - started
                return (
                    len(edges),
                    len(events),
                    {tuple(r) for r in rows},
                    {tuple(r) for r in long_rows if r["local_day"] >= low},
                    function,
                    long_rows,
                    long_read,
                )
            finally:
                await tr.rollback()
        finally:
            await conn.close()

    edges, events, rows, same_days, function, long_rows, long_read = run(scenario())
    report = f"edges={edges} meter_events={events} function_p95={p95(function):.3f}s read_400d={long_read:.3f}s"
    print(report)
    assert edges > 200_000 and events > 150_000, report
    assert rows == same_days and len(rows) > 100, report
    assert len({r[1] for r in long_rows}) == 399, report
    assert p95(function) < 2.0, report
    assert long_read < 10.0, report
