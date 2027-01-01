"""Time in band is graded against the band the controller served, on production's schema.

One America/Denver day of 20 s climate has a hole and a NaN. The band_house_* audit rows come every 300 s (+17 s, as
the dispatcher writes them) with a one-hour gap, and a half-hour gap in vpd_high alone. Every 5-minute grade is
checked against an independent Python reading of the definition. The day's rollup, its copy in daily_summary and the
scorecard have to agree with the grades. Only the login of the refresh job may refresh, and it fills the missing days
back to 2026-09-01.
"""

import asyncio
import bisect
import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import asyncpg
import pytest

OWNER = "verdify"
LOGIN = "verdify_matview_refresh_runtime_login"
DENVER = ZoneInfo("America/Denver")
DAY = date(2026, 11, 4)
START = datetime(2026, 11, 4, 7, tzinfo=UTC)  # America/Denver midnight (MST)
END = START + timedelta(days=1)
ROLES = ("temp_low", "temp_high", "vpd_low", "vpd_high")
BASE = {"temp_low": 62.0, "temp_high": 68.0, "vpd_low": 0.6, "vpd_high": 0.9}
CARRY = timedelta(seconds=600)


async def connect(dsn: str, user: str | None = None) -> asyncpg.Connection:
    return await asyncpg.connect(dsn, user=user) if user else await asyncpg.connect(dsn)


def temp_at(ts: datetime) -> float:
    return 65 + 8 * math.sin(ts.timestamp() / 5000.0)


def vpd_at(ts: datetime) -> float:
    return 0.75 + 0.4 * math.cos(ts.timestamp() / 4000.0)


def band_at(role: str, ts: datetime) -> float:
    return BASE[role] + 0.5 * math.sin(ts.timestamp() / 9000.0)


def readings() -> list[tuple[datetime, float, float]]:
    rows, ts = [], START
    while ts < END:
        hole = START + timedelta(hours=13) <= ts < START + timedelta(hours=13, minutes=20)
        if not hole:
            rows.append((ts, temp_at(ts), float("nan") if ts == START + timedelta(hours=2) else vpd_at(ts)))
        ts += timedelta(seconds=20)
    return rows


def band_rows() -> list[tuple[datetime, str, float]]:
    rows, ts = [], START - timedelta(minutes=10)
    while ts <= END:
        for role in ROLES:
            gap = START + timedelta(hours=10) <= ts < START + timedelta(hours=11)
            vpd_high_gap = role == "vpd_high" and START + timedelta(hours=19) <= ts < START + timedelta(
                hours=19, minutes=30
            )
            if not (gap or vpd_high_gap):
                rows.append((ts + timedelta(seconds=17), role, band_at(role, ts)))
        ts += timedelta(minutes=5)
    return rows


async def seed(dsn: str, columns: tuple[str, ...], climate: list[tuple], bands: list[tuple], days=()) -> None:
    """The greenhouse, its readings, the audit rows (ts, role, value) of the house band, and a summary row a day."""
    owner = await connect(dsn, OWNER)
    try:
        await owner.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
        await owner.executemany(
            f"INSERT INTO public.climate ({', '.join(columns)}) "
            f"VALUES ({', '.join(f'${i + 1}' for i in range(len(columns)))})",
            climate,
        )
        await owner.executemany(
            "INSERT INTO public.setpoint_snapshot (ts, parameter, value, greenhouse_id, zone, band_role) "
            "VALUES ($1, 'band_house_' || $2, $3, 'vallery', 'house', $2)",
            bands,
        )
        await owner.executemany(
            "INSERT INTO public.daily_summary (date, greenhouse_id) VALUES ($1, 'vallery')", [(day,) for day in days]
        )
    finally:
        await owner.close()


async def install(dsn: str) -> None:
    await seed(dsn, ("ts", "temp_avg", "vpd_avg"), readings(), band_rows())
    owner = await connect(dsn, OWNER)
    try:
        # The store has to replace these two shares.
        await owner.execute(
            "INSERT INTO public.daily_summary (date, greenhouse_id, temp_compliance_pct, vpd_compliance_pct) "
            f"VALUES ('{DAY}', 'vallery', 26.8, 72.3)"
        )
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    asyncio.run(install(campaign_dsn))
    return campaign_dsn


def run(coroutine):
    return asyncio.run(coroutine)


async def fetch(dsn: str, sql: str, *args, user: str = OWNER):
    conn = await connect(dsn, user)
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def expected_grades(dsn: str) -> dict[datetime, tuple[str, int | None, int | None]]:
    """The definition read independently: 5-minute means, the newest audit row within the carry, else the crop."""
    buckets: dict[datetime, list[tuple[float, float]]] = defaultdict(list)
    for ts, temp, vpd in readings():
        buckets[START + timedelta(minutes=5 * ((ts - START) // timedelta(minutes=5)))].append((temp, vpd))
    audit = defaultdict(list)
    for ts, role, value in sorted(band_rows()):
        audit[role].append((ts, value))
    out = {}
    for bucket, rows in buckets.items():
        temps = [t for t, _ in rows if math.isfinite(t)]
        vpds = [v for _, v in rows if math.isfinite(v)]
        band = {}
        for role in ROLES:
            times = [ts for ts, _ in audit[role]]
            index = bisect.bisect_left(times, bucket + timedelta(minutes=5)) - 1
            in_carry = index >= 0 and audit[role][index][0] >= bucket - CARRY
            band[role] = audit[role][index][1] if in_carry else None
        source = "audit"
        if None in band.values():
            source = "reconstructed"
            [crop] = run(fetch(dsn, "SELECT * FROM public.fn_band_setpoints($1)", bucket)) or [None]
            band = {role: (crop[role] if crop else None) for role in ROLES}

        def grade(value, low, high):
            if value is None or low is None or high is None or low > high:
                return None
            return -1 if value < low else 1 if value > high else 0

        temp = sum(temps) / len(temps) if temps else None
        vpd = sum(vpds) / len(vpds) if vpds else None
        out[bucket] = (
            source,
            grade(temp, band["temp_low"], band["temp_high"]),
            grade(vpd, band["vpd_low"], band["vpd_high"]),
        )
    return out


def test_every_bucket_is_graded_against_the_band_in_force(dsn):
    got = {
        row["bucket"]: (row["band_source"], row["temp_grade"], row["vpd_grade"])
        for row in run(fetch(dsn, "SELECT * FROM public.fn_band_compliance_5m($1, $2)", START, END))
    }
    expected = expected_grades(dsn)
    assert got == expected
    assert len(got) == 288 - 4  # the four buckets of the 20-minute hole have no reading and are not graded
    assert {bucket for bucket, (source, _, _) in got.items() if source == "reconstructed"} >= {
        START + timedelta(hours=10, minutes=10) + timedelta(minutes=5 * n) for n in range(10)
    }
    assert {grade for _, grade, _ in got.values()} >= {-1, 0, 1}


def test_the_day_rolls_up_in_graded_minutes_and_is_copied_into_daily_summary(dsn):
    rows = run(fetch(dsn, "SELECT * FROM public.fn_band_compliance_5m($1, $2)", START, END))
    [stored] = run(fetch(dsn, "SELECT * FROM public.fn_band_compliance_store($1)", DAY))

    def minutes(predicate):
        return 5 * sum(1 for row in rows if predicate(row))

    assert stored["temp_graded_min"] == minutes(lambda r: r["temp_grade"] is not None)
    assert stored["temp_in_min"] == minutes(lambda r: r["temp_grade"] == 0)
    assert stored["vpd_below_min"] == minutes(lambda r: r["vpd_grade"] == -1)
    assert stored["night_vpd_in_min"] == minutes(lambda r: not r["is_day"] and r["vpd_grade"] == 0)
    assert stored["day_both_in_min"] == minutes(lambda r: r["is_day"] and r["temp_grade"] == 0 and r["vpd_grade"] == 0)
    assert stored["reconstructed_min"] == minutes(
        lambda r: r["band_source"] == "reconstructed" and (r["temp_grade"] is not None or r["vpd_grade"] is not None)
    )
    assert stored["temp_in_band_pct"] == round(100.0 * stored["temp_in_min"] / stored["temp_graded_min"], 1)
    assert 0 < stored["day_temp_graded_min"] < stored["temp_graded_min"]  # both halves of the day are graded
    [summary] = run(fetch(dsn, "SELECT * FROM public.daily_summary WHERE date = $1", DAY))
    assert summary["temp_compliance_pct"] == stored["temp_in_band_pct"]
    assert summary["vpd_compliance_pct"] == stored["vpd_in_band_pct"]
    assert summary["compliance_pct"] == stored["both_in_band_pct"]
    assert summary["stress_hours_cold"] == round(stored["temp_below_min"] / 60.0, 2)
    assert summary["stress_hours_vpd_high"] == round(stored["vpd_above_min"] / 60.0, 2)
    # Storing again recomputes the same day.
    [again] = run(fetch(dsn, "SELECT * FROM public.fn_band_compliance_store($1)", DAY))
    assert {k: v for k, v in again.items() if k != "computed_at"} == {
        k: v for k, v in stored.items() if k != "computed_at"
    }


def test_only_the_duty_login_refreshes_and_it_fills_the_missing_days(dsn):
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        run(fetch(dsn, "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance()"))
    today = datetime.now(DENVER).date()
    first = run(fetch(dsn, "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n", user=LOGIN))
    assert first[0]["n"] == 2 + 31
    while (
        run(fetch(dsn, "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n", user=LOGIN))[0]["n"]
        > 2
    ):
        pass
    days = {row["date"] for row in run(fetch(dsn, "SELECT date FROM public.daily_band_compliance"))}
    wanted = {date(2026, 9, 1) + timedelta(days=n) for n in range((today - date(2026, 9, 1)).days + 1)}
    assert wanted <= days
    with pytest.raises(asyncpg.exceptions.InvalidParameterValueError):
        run(fetch(dsn, "SELECT public.fn_band_compliance_store($1)", today + timedelta(days=1)))
    # The duty login reaches the rollup only through the refresh.
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        run(fetch(dsn, "SELECT count(*) FROM public.daily_band_compliance", user=LOGIN))
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
        run(fetch(dsn, "SELECT public.fn_band_compliance_store($1)", DAY, user=LOGIN))


def test_the_scorecard_reads_the_rollup(dsn):
    [row] = run(fetch(dsn, "SELECT * FROM public.v_daily_scorecard WHERE date = $1", DAY))
    [stored] = run(fetch(dsn, "SELECT * FROM public.daily_band_compliance WHERE date = $1", DAY))
    assert row["temp_in_band_pct"] == stored["temp_in_band_pct"]
    assert row["time_in_band_day_pct"] == stored["both_in_band_day_pct"]
    assert row["time_in_band_night_pct"] == stored["both_in_band_night_pct"]
    assert row["vpd_below_band_pct"] == stored["vpd_below_band_pct"]
    assert row["band_reconstructed_pct"] == stored["reconstructed_pct"] and row["band_reason"] is None


def test_a_day_that_was_graded_before_it_ended_is_graded_again(dsn):
    """358: the job stopped in the middle of DAY, or in its first hour after, and came back days later."""
    refresh = "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n"
    house = "SELECT * FROM public.daily_band_compliance WHERE date = $1"
    probes = "SELECT min(computed_at) AS at FROM public.daily_band_compliance_probe WHERE date = $1"
    run(fetch(dsn, "SELECT public.fn_band_compliance_store($1)", DAY))
    while run(fetch(dsn, refresh, user=LOGIN))[0]["n"] > 2:
        pass
    [whole] = run(fetch(dsn, house, DAY))
    empty = ", ".join(f"{key} = 0" for key in whole.keys() if key.endswith("_min"))
    for stopped, again in (
        (END - timedelta(hours=12), True),
        (END + timedelta(minutes=59), True),
        (END + timedelta(hours=1), False),
    ):
        run(
            fetch(
                dsn, f"UPDATE public.daily_band_compliance SET {empty}, computed_at = $2 WHERE date = $1", DAY, stopped
            )
        )
        run(fetch(dsn, "UPDATE public.daily_summary SET temp_compliance_pct = 100 WHERE date = $1", DAY))
        assert run(fetch(dsn, refresh, user=LOGIN))[0]["n"] == (3 if again else 2), stopped
        [row] = run(fetch(dsn, house, DAY))
        assert (row["computed_at"] > stopped) is again
        assert row["temp_graded_min"] == (whole["temp_graded_min"] if again else 0)
        if again:
            [summary] = run(fetch(dsn, "SELECT * FROM public.daily_summary WHERE date = $1", DAY))
            assert summary["temp_compliance_pct"] == whole["temp_in_band_pct"]
            assert run(fetch(dsn, probes, DAY))[0]["at"] == row["computed_at"]
            assert run(fetch(dsn, refresh, user=LOGIN))[0]["n"] == 2  # once is enough


def test_an_old_day_that_fails_does_not_stop_today_and_a_failing_yesterday_does(dsn):
    refresh = "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n"
    state = "SELECT date, computed_at FROM public.daily_band_compliance WHERE date = ANY($1::date[])"
    today = datetime.now(DENVER).date()
    yesterday, noon = today - timedelta(days=1), END - timedelta(hours=12)

    async def refuse(day):
        owner = await connect(dsn, OWNER)
        try:
            await owner.execute(
                "CREATE OR REPLACE FUNCTION public.test_refuse_day() RETURNS trigger LANGUAGE plpgsql AS "
                f"$$ BEGIN IF NEW.date = '{day}' THEN RAISE EXCEPTION 'refused by the test'; END IF; RETURN NEW; END $$; "
                "CREATE OR REPLACE TRIGGER test_refuse_day BEFORE INSERT ON public.daily_band_compliance "
                "FOR EACH ROW EXECUTE FUNCTION public.test_refuse_day()"
            )
        finally:
            await owner.close()

    while run(fetch(dsn, refresh, user=LOGIN))[0]["n"] > 2:
        pass
    run(fetch(dsn, "UPDATE public.daily_band_compliance SET computed_at = $2 WHERE date = $1", DAY, noon))
    try:
        run(refuse(DAY))
        before = dict(run(fetch(dsn, state, [DAY, today])))
        assert run(fetch(dsn, refresh, user=LOGIN))[0]["n"] == 2
        after = dict(run(fetch(dsn, state, [DAY, today])))
        assert after[today] > before[today] and after[DAY] == noon
        run(refuse(yesterday))
        with pytest.raises(asyncpg.exceptions.RaiseError, match="refused by the test"):
            run(fetch(dsn, refresh, user=LOGIN))
    finally:
        run(fetch(dsn, "DROP TRIGGER test_refuse_day ON public.daily_band_compliance"))
    assert run(fetch(dsn, refresh, user=LOGIN))[0]["n"] == 3
    assert dict(run(fetch(dsn, state, [DAY])))[DAY] > noon


@pytest.fixture(params=[120, 20])
def probe_window(dsn, request):
    """The refresh looks for the first audit row in the last 120 days. With 20 days the audit rows of DAY are out of
    its reach, as they are for the real function from March 2027 on. Only this private database gets that function."""
    definition = (
        "SELECT pg_get_functiondef('verdify_matview_refresh_runtime.fn_refresh_band_compliance()'::regprocedure) AS d"
    )
    [shipped] = run(fetch(dsn, definition))
    assert shipped["d"].count("v_today - 120") == 1
    run(fetch(dsn, shipped["d"].replace("v_today - 120", f"v_today - {request.param}")))
    yield request.param
    run(fetch(dsn, shipped["d"]))


def test_an_old_day_whose_probe_grade_fails_does_not_stop_today(dsn, probe_window):
    """361: the probe backfill of old days warns, as the older days do since 358."""
    refresh = "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n"
    stored = "SELECT computed_at FROM public.daily_band_compliance WHERE date = $1"
    probes = "SELECT count(*) AS n FROM public.daily_band_compliance_probe WHERE date = $1"
    today = datetime.now(DENVER).date()
    old = today - timedelta(days=10)
    window = datetime.combine(today - timedelta(days=probe_window), datetime.min.time(), DENVER)
    assert probe_window == 120 or window > END + timedelta(days=1)
    # The backfill begins on the day after the first audit row in the window. This one, a day earlier, takes old into it.
    run(
        fetch(
            dsn,
            "INSERT INTO public.setpoint_snapshot (ts, parameter, value, greenhouse_id, zone, band_role) "
            "VALUES ($1, 'band_house_temp_low', 62, 'vallery', 'house', 'temp_low') ON CONFLICT DO NOTHING",
            datetime.combine(old - timedelta(days=1), datetime.min.time(), DENVER) + timedelta(hours=12),
        )
    )
    while run(fetch(dsn, refresh, user=LOGIN))[0]["n"] > 2:
        pass
    [had] = run(fetch(dsn, probes, old))
    assert had["n"] > 0
    run(fetch(dsn, "DELETE FROM public.daily_band_compliance_probe WHERE date = $1", old))
    run(
        fetch(
            dsn,
            "CREATE OR REPLACE FUNCTION public.test_refuse_probe() RETURNS trigger LANGUAGE plpgsql AS "
            f"$$ BEGIN IF NEW.date = '{old}' THEN RAISE EXCEPTION 'refused by the test'; END IF; RETURN NEW; END $$",
        )
    )
    run(
        fetch(
            dsn,
            "CREATE TRIGGER test_refuse_probe BEFORE INSERT ON public.daily_band_compliance_probe "
            "FOR EACH ROW EXECUTE FUNCTION public.test_refuse_probe()",
        )
    )
    try:
        [before] = run(fetch(dsn, stored, today))
        assert run(fetch(dsn, refresh, user=LOGIN))[0]["n"] == 2
        [after] = run(fetch(dsn, stored, today))
        assert after["computed_at"] > before["computed_at"]
    finally:
        run(fetch(dsn, "DROP TRIGGER test_refuse_probe ON public.daily_band_compliance_probe"))
    assert run(fetch(dsn, refresh, user=LOGIN))[0]["n"] == 3  # the backfill takes the day again
    assert run(fetch(dsn, probes, old)) == [had]
