"""Migration 326 (#1979) on a private TimescaleDB: time in band for each zone probe, beside the house average.

The CI campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. The test builds 290, 305, 311 and 324 as their own tests do,
then runs the statements between 326's $predecessor$ and $successor$ blocks. The test day is five local days before
today, so the refresh's probe backfill reaches it whatever day CI runs. It writes two hours of one-minute climate rows
(08:00 to 10:00 local) in which the probes read differently, against a served band whose temperature top moves from
75 F to 85 F at 09:00 local:

  north  80 F until minute 75, then 70 F; VPD 0.9 kPa   -> above the band until 09:00, in band after it
  south  70 F; VPD 0.9 kPa, then 1.5 kPa from minute 90  -> VPD above the band for the last 30 minutes
  east   70.0 to 70.4 F; VPD 0.3 kPa for minutes 30-59  -> VPD below the band for 30 minutes
  west   no reading                                       -> nothing graded, shares null

Each probe's minutes are checked against an independent reading of its own columns under the same rules: 5-minute
buckets from the local midnight, the bucket mean against the band in force for that bucket, edges inclusive.

The house rows of the test day and of an earlier day are stored first, then the refresh duty's call runs. It must store
the test day's probes through the probe backfill and leave both house rows, and their daily_summary copies,
byte-identical. The earlier day is before the first day the band audit rows cover, so it gets no probe rows.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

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
DENVER = ZoneInfo("America/Denver")
DAY = datetime.now(DENVER).date() - timedelta(days=5)
EARLY_DAY = DAY - timedelta(days=3)  # stored, but before the first day the band audit rows cover
MIDNIGHT = datetime(DAY.year, DAY.month, DAY.day, tzinfo=DENVER).astimezone(UTC)
AUDIT_FROM = MIDNIGHT - timedelta(days=1, minutes=10)  # covers DAY fully, so DAY is the probe backfill's first day
W0 = MIDNIGHT + timedelta(hours=8)
SWITCH = W0 + timedelta(hours=1)  # the band's temperature top moves from 75 F to 85 F
MINUTES = 120
PROBES = ("north", "south", "east", "west")
ROLES = ("temp_low", "temp_high", "vpd_low", "vpd_high")


def body(name: str) -> str:
    sql = (ROOT / "db/migrations" / name).read_text()
    assert sql.count("END $predecessor$;") == 1 and sql.count("DO $successor$") == 1
    return sql.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]


def band_at(ts: datetime) -> dict[str, float]:
    return {"temp_low": 60.0, "temp_high": 75.0 if ts < SWITCH else 85.0, "vpd_low": 0.5, "vpd_high": 1.2}


def probe_reading(probe: str, m: int) -> tuple[float | None, float | None]:
    if probe == "north":
        return (80.0 if m < 75 else 70.0), 0.9
    if probe == "south":
        return 70.0, (0.9 if m < 90 else 1.5)
    if probe == "east":
        return 70.0 + (m % 5) / 10, (0.3 if 30 <= m < 60 else 0.8)
    return None, None


def climate_rows() -> list[tuple]:
    rows = []
    for m in range(MINUTES):
        temps = {p: probe_reading(p, m)[0] for p in PROBES}
        vpds = {p: probe_reading(p, m)[1] for p in PROBES}
        live_t = [v for v in temps.values() if v is not None]
        live_v = [v for v in vpds.values() if v is not None]
        rows.append(
            (
                W0 + timedelta(minutes=m),
                sum(live_t) / len(live_t),
                sum(live_v) / len(live_v),
                *(temps[p] for p in PROBES),
                *(vpds[p] for p in PROBES),
            )
        )
    return rows


def band_rows() -> list[tuple]:
    rows, ts = [], AUDIT_FROM
    while ts <= W0 + timedelta(minutes=MINUTES):
        stamp = ts + timedelta(seconds=17)
        rows.extend((stamp, role, band_at(stamp)[role]) for role in ROLES)
        ts += timedelta(minutes=5)
    return rows


def grade(value: float | None, low: float, high: float) -> int | None:
    if value is None:
        return None
    return -1 if value < low else 1 if value > high else 0


def independent_minutes(probe: str) -> dict[str, int]:
    """The probe's own columns read without the database: bucket means against the band in force, in minutes."""
    buckets: dict[datetime, list[tuple]] = {}
    for m in range(MINUTES):
        ts = W0 + timedelta(minutes=m)
        start = MIDNIGHT + timedelta(minutes=5 * ((ts - MIDNIGHT) // timedelta(minutes=5)))
        buckets.setdefault(start, []).append(probe_reading(probe, m))
    out = dict.fromkeys(
        ("temp_graded", "temp_in", "temp_below", "temp_above", "vpd_graded", "vpd_in", "vpd_below", "vpd_above"), 0
    )
    out.update(both_graded=0, both_in=0)
    for start, readings in buckets.items():
        band = band_at(start + timedelta(seconds=17))  # the audit row written inside the bucket is the one in force
        temps = [t for t, _ in readings if t is not None]
        vpds = [v for _, v in readings if v is not None]
        t = grade(sum(temps) / len(temps), band["temp_low"], band["temp_high"]) if temps else None
        v = grade(sum(vpds) / len(vpds), band["vpd_low"], band["vpd_high"]) if vpds else None
        for axis, g in (("temp", t), ("vpd", v)):
            if g is not None:
                out[f"{axis}_graded"] += 5
                out[f"{axis}_{('below', 'in', 'above')[g + 1]}"] += 5
        if t is not None and v is not None:
            out["both_graded"] += 5
            out["both_in"] += 5 if t == 0 and v == 0 else 0
    return out


async def install(dsn: str) -> None:
    admin = await connect(dsn)
    try:
        if await admin.fetchval("SELECT to_regclass('public.daily_band_compliance') IS NOT NULL"):
            pytest.fail("test_dashboard_db_probe_band_326 needs a fresh database")
    finally:
        await admin.close()
    await as_admin(dsn, PRODUCTION_ROLES)
    await as_admin(dsn, schema_script())
    await as_admin(dsn, REFRESH_DUTY)
    owner = await connect(dsn, OWNER)
    try:
        await owner.execute("SET search_path = pg_catalog, public, pg_temp;\n" + body_290())
        for name in (
            "305-band-nightly-dryout.sql",
            "311-one-compliance-definition.sql",
            "324-frozen-climate-rows-not-graded.sql",
        ):
            await owner.execute("SET search_path = pg_catalog, public, pg_temp;\n" + body(name))
        await owner.execute(
            "INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery') ON CONFLICT (id) DO NOTHING"
        )
        columns = ["ts", "temp_avg", "vpd_avg", *(f"temp_{p}" for p in PROBES), *(f"vpd_{p}" for p in PROBES)]
        await owner.executemany(
            f"INSERT INTO public.climate (greenhouse_id, {', '.join(columns)}) "
            f"VALUES ('vallery', {', '.join(f'${i + 1}' for i in range(len(columns)))})",
            climate_rows(),
        )
        await owner.executemany(
            "INSERT INTO public.setpoint_snapshot (ts, parameter, value, greenhouse_id, zone, band_role) "
            "VALUES ($1, 'band_house_' || $2, $3, 'vallery', 'house', $2)",
            band_rows(),
        )
        await owner.executemany(
            "INSERT INTO public.daily_summary (date, greenhouse_id) VALUES ($1, 'vallery')", [(DAY,), (EARLY_DAY,)]
        )
        await owner.execute(
            "SET search_path = pg_catalog, public, pg_temp;\n" + body("326-per-probe-band-compliance.sql")
        )
        # Both house days are stored before the refresh, as production's are; their rows are kept to compare.
        for day in (DAY, EARLY_DAY):
            await owner.execute("SELECT public.fn_band_compliance_store($1)", day)
        await owner.execute(
            "CREATE TABLE public.test_326_house_before AS "
            "SELECT b.date, b::text AS house, (SELECT s::text FROM public.daily_summary s WHERE s.date = b.date) "
            "AS summary FROM public.daily_band_compliance b"
        )
    finally:
        await owner.close()
    login = await connect(dsn, LOGIN)
    try:
        await login.fetchval("SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance()")
    finally:
        await login.close()


@pytest.fixture(scope="module")
def dsn():
    value = private_dsn()
    asyncio.run(install(value))
    return value


def run(coroutine):
    return asyncio.run(coroutine)


def stored(dsn: str) -> dict[str, asyncpg.Record]:
    rows = run(fetch(dsn, "SELECT * FROM public.daily_band_compliance_probe WHERE date = $1", DAY))
    return {r["probe"]: r for r in rows}


def test_each_probe_matches_an_independent_reading_of_its_columns(dsn):
    rows = stored(dsn)
    assert set(rows) == set(PROBES)
    for probe in PROBES:
        want = independent_minutes(probe)
        got = {key: rows[probe][f"{key}_min"] for key in want}
        assert got == want, probe


def test_the_probes_differ_as_written(dsn):
    rows = stored(dsn)
    north, south, east, west = (rows[p] for p in PROBES)
    # north is above the 75 F top until 09:00 local and inside the 85 F top after it.
    assert (north["temp_in_min"], north["temp_above_min"], north["temp_in_band_pct"]) == (60, 60, 50.0)
    assert north["vpd_in_band_pct"] == 100.0
    assert (south["vpd_in_min"], south["vpd_above_min"], south["vpd_in_band_pct"]) == (90, 30, 75.0)
    assert (east["vpd_in_min"], east["vpd_below_min"], east["vpd_in_band_pct"]) == (90, 30, 75.0)
    assert east["temp_in_band_pct"] == south["temp_in_band_pct"] == 100.0
    assert west["temp_graded_min"] == west["vpd_graded_min"] == 0
    assert west["temp_in_band_pct"] is None and west["vpd_in_band_pct"] is None


def test_a_probe_is_graded_on_the_house_buckets_and_band(dsn):
    house = {
        r["bucket"]: r
        for r in run(
            fetch(dsn, "SELECT * FROM public.fn_band_compliance_5m($1, $2)", MIDNIGHT, MIDNIGHT + timedelta(days=1))
        )
    }
    probe = run(
        fetch(dsn, "SELECT * FROM public.fn_band_compliance_probe_5m($1, $2)", MIDNIGHT, MIDNIGHT + timedelta(days=1))
    )
    assert probe and {r["probe"] for r in probe} == {"north", "south", "east"}
    for r in probe:
        h = house[r["bucket"]]
        for column in ("is_day", "band_source", "temp_low", "temp_high", "vpd_low", "vpd_high"):
            assert r[column] == h[column], (r["bucket"], r["probe"], column)
    assert len(probe) == 3 * MINUTES // 5


def test_the_refresh_leaves_every_stored_house_day_byte_identical(dsn):
    before = {r["date"]: r for r in run(fetch(dsn, "SELECT * FROM public.test_326_house_before"))}
    assert set(before) == {DAY, EARLY_DAY}
    after = {
        r["date"]: r
        for r in run(
            fetch(
                dsn,
                "SELECT b.date, b::text AS house, "
                "(SELECT s::text FROM public.daily_summary s WHERE s.date = b.date) AS summary "
                "FROM public.daily_band_compliance b WHERE b.date = ANY($1::date[])",
                [DAY, EARLY_DAY],
            )
        )
    }
    for day in (DAY, EARLY_DAY):
        assert after[day]["house"] == before[day]["house"], day
        assert after[day]["summary"] == before[day]["summary"], day


def test_the_probe_backfill_starts_at_the_first_day_the_audit_rows_cover(dsn):
    [row] = run(
        fetch(
            dsn,
            "SELECT count(*) FILTER (WHERE date = $1) AS day, count(*) FILTER (WHERE date = $2) AS early "
            "FROM public.daily_band_compliance_probe",
            DAY,
            EARLY_DAY,
        )
    )
    assert (row["day"], row["early"]) == (4, 0)


def test_the_house_rollup_is_unchanged_beside_the_probes(dsn):
    [house] = run(fetch(dsn, "SELECT * FROM public.daily_band_compliance WHERE date = $1", DAY))
    assert house["temp_graded_min"] == house["vpd_graded_min"] == MINUTES
    assert house["definition"] == "served-band-5m-v1"


def test_the_scorecard_shows_each_probe_beside_the_house(dsn):
    [row] = run(fetch(dsn, "SELECT * FROM public.v_daily_scorecard WHERE date = $1", DAY))
    rows = stored(dsn)
    for axis in ("temp", "vpd"):
        for probe in PROBES:
            assert row[f"{axis}_in_band_{probe}_pct"] == rows[probe][f"{axis}_in_band_pct"], (axis, probe)
    assert row["vpd_in_band_north_pct"] == 100.0 and row["vpd_in_band_west_pct"] is None
    assert row["temp_in_band_pct"] is not None


def test_the_refresh_duty_stores_the_probes_and_cannot_read_them_directly(dsn):
    [row] = run(fetch(dsn, "SELECT verdify_matview_refresh_runtime.fn_refresh_band_compliance() AS n", user=LOGIN))
    assert row["n"] >= 2
    [count] = run(
        fetch(
            dsn,
            "SELECT count(*) AS n FROM public.daily_band_compliance_probe "
            "WHERE date = (now() AT TIME ZONE 'America/Denver')::date",
        )
    )
    assert count["n"] == 4
    for sql in (
        "SELECT * FROM public.daily_band_compliance_probe",
        "SELECT public.fn_band_compliance_probe_store(CURRENT_DATE)",
    ):
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            run(fetch(dsn, sql, user=LOGIN))
