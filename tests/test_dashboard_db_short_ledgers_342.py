"""Migration 342 on a private PostgreSQL: the four ledgers keep 35 days and still store every reading once (#2204).

The campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets VERDIFY_ISOLATED_TEST_DSN;
without it this file skips. The ledgers, their triggers and writers, and the daily record come from the migrations that
made them; what the daily record only reads besides is empty here. The statements between 342's $predecessor$ and
$successor$ blocks run once, while one writer still holds a ledger and while eight writers wait for the ledgers. Where
TimescaleDB is missing, a stand-in notes the job.
"""

import asyncio
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest
from test_dashboard_db_band_compliance import OWNER, PRODUCTION_ROLES, as_admin, connect, private_dsn

MIGRATIONS = Path(__file__).resolve().parents[1] / "db/migrations"
SOURCE = (MIGRATIONS / "342-short-ledgers.sql").read_text()
BODY = SOURCE.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]
INGESTOR = "verdify_ingestor_runtime_login"
COLLECTOR = "verdify_experiment_v2_equipment_source_collector_login"
EQUIPMENT_OWNER = "verdify_experiment_v2_owner"
# Each ledger: its key, the clock that counts, who writes it, and where its readings go.
LEDGERS = {
    "equipment_counter_samples": ("sample_id", "recorded_at", COLLECTOR, None),
    "equipment_state_source_receipts": ("receipt_id", "recorded_at", COLLECTOR, "equipment_state"),
    "climate_source_events": ("event_id", "accepted_at", INGESTOR, "climate"),
    "observational_source_events": ("event_id", "accepted_at", INGESTOR, "system_state"),
}
RUN = uuid4()  # one run of the ingestor
DAY = timedelta(days=1)

ROLES = "\n".join(
    f"DO $role$ BEGIN CREATE ROLE {role}; EXCEPTION WHEN duplicate_object THEN NULL; END $role$;"
    for role in (
        f"{EQUIPMENT_OWNER} NOLOGIN",
        "verdify_experiment_equipment_source_collector NOLOGIN",
        "verdify_ingestor_runtime NOLOGIN",
        f"{COLLECTOR} LOGIN",
        f"{INGESTOR} LOGIN",
    )
) + (
    f"\nGRANT verdify_experiment_equipment_source_collector TO {COLLECTOR};"
    f"\nGRANT verdify_ingestor_runtime TO {INGESTOR};"
)
ADD_JOB = """
CREATE SCHEMA timescaledb_information;
CREATE TABLE timescaledb_information.jobs (job_id serial, proc_schema name, proc_name name, schedule_interval interval,
    initial_start timestamptz, scheduled boolean DEFAULT true);
CREATE FUNCTION public.add_job(proc regproc, schedule_interval interval, config jsonb DEFAULT NULL,
    initial_start timestamptz DEFAULT NULL) RETURNS integer LANGUAGE sql AS $add$
    INSERT INTO timescaledb_information.jobs (proc_schema, proc_name, schedule_interval, initial_start)
    SELECT n.nspname, p.proname, $2, $4 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.oid = $1
    RETURNING job_id $add$;
"""
READ_ONLY_HERE = """
CREATE TABLE public.greenhouses (id text PRIMARY KEY);
INSERT INTO public.greenhouses VALUES ('vallery');
CREATE TABLE public.climate (ts timestamptz, greenhouse_id text, temp_avg float8, flow_gpm float8);
CREATE TABLE public.system_state (ts timestamptz, greenhouse_id text, entity text, value text);
CREATE TABLE public.equipment_state (ts timestamptz, equipment text, state boolean, greenhouse_id text);
CREATE VIEW public.v_runtime_climate_write AS SELECT * FROM public.climate;
CREATE VIEW public.v_runtime_system_state_write AS SELECT * FROM public.system_state;
GRANT INSERT ON public.v_runtime_climate_write, public.v_runtime_system_state_write TO verdify_ingestor_runtime;
CREATE TABLE public.climate_action_log (ts timestamptz, greenhouse_id text, climate_action text);
CREATE TABLE public.diagnostics (ts timestamptz, uptime_s float8);
CREATE TABLE public.equipment (id int, greenhouse_id text, slug text, is_active boolean);
CREATE TABLE public.resource_coefficients (id int, equipment_id int, resource_kind text, nominal_value numeric,
    valid_from timestamptz, valid_to timestamptz);
CREATE TABLE public.v_energy_daily (date date, greenhouse_id text, measured_kwh numeric, avg_watts numeric,
    meter_coverage_pct numeric);
CREATE TABLE public.v_water_attribution_daily (date date, greenhouse_id text, quality_filtered_meter_gal numeric,
    climate_wetting_gal numeric, planning_water_gal numeric, manual_or_unattributed_gal numeric,
    available_for_scoring boolean);
"""


def part(number: int, start: str, end: str) -> str:
    """The statement of a migration from its start to the end that follows."""
    text = next(MIGRATIONS.glob(f"{number}-*.sql")).read_text()
    begin = text.index(start)
    return text[begin : text.index(end, begin) + len(end)]


def before_342() -> str:
    counters, receipts = "equipment_counter_samples", "equipment_state_source_receipts"
    return "\n".join(
        [
            READ_ONLY_HERE,
            f"GRANT INSERT ON public.equipment_state TO {EQUIPMENT_OWNER};",
            *(
                part(216, start, end)
                for table in (counters, receipts)
                for start, end in (
                    (f"CREATE TABLE IF NOT EXISTS public.{table} (", "\n);\n"),
                    (f"CREATE OR REPLACE FUNCTION public.fn_{table}_immutable()", "\n$body$;\n"),
                    (f"CREATE TRIGGER trg_{table}_immutable", ";\n"),
                )
            ),
            *(
                part(216, f"CREATE INDEX IF NOT EXISTS idx_{index}", ";\n")
                for index in (f"{counters}_window", f"{counters}_epoch", f"{receipts}_window", f"{receipts}_chain")
            ),
            *(
                part(216, f"CREATE OR REPLACE FUNCTION public.{name}(", "\n$body$;\n")
                + f"ALTER FUNCTION public.{name} OWNER TO {EQUIPMENT_OWNER};\n"
                + f"REVOKE ALL ON FUNCTION public.{name} FROM PUBLIC;\n"
                + f"GRANT EXECUTE ON FUNCTION public.{name} TO verdify_experiment_equipment_source_collector;"
                for name in ("fn_record_equipment_counter_sample", "fn_record_equipment_state_source_receipt")
            ),
            *(f"ALTER TABLE public.{table} OWNER TO {EQUIPMENT_OWNER};" for table in (counters, receipts)),
            part(265, "CREATE TABLE public.climate_source_events (", "\n);\n"),
            part(266, "CREATE OR REPLACE FUNCTION public.fn_record_climate_source_event(", "\nEND $body$;\n"),
            part(267, "CREATE TABLE public.observational_source_events (", "\n);\n"),
            part(315, "CREATE OR REPLACE FUNCTION public.fn_record_observational_source_event(", "\nEND $body$;\n"),
            *(
                f"REVOKE ALL ON FUNCTION public.{name} FROM PUBLIC;"
                f"GRANT EXECUTE ON FUNCTION public.{name} TO verdify_ingestor_runtime;"
                for name in ("fn_record_climate_source_event", "fn_record_observational_source_event")
            ),
            part(310, "CREATE FUNCTION public.fn_daily_record_relays()", "$relays$;\n"),
            part(310, "CREATE FUNCTION public.fn_relay_run_intervals(", "\n$intervals$;\n"),
            part(310, "CREATE TABLE public.daily_relay_record (", "\n);\n"),
            part(310, "CREATE TABLE public.daily_record (", "\n);\n"),
            part(317, "ALTER TABLE public.daily_record ADD COLUMN dry_refusal", "\n$record$").removesuffix("$record$"),
            ";",
            part(317, "CREATE OR REPLACE FUNCTION public.fn_daily_record_store(p_day date)", "\n$store$;\n"),
        ]
    )


# 41 days of the first furnace, by local time: it runs from 03:00 to 03:20 each day. On the two days that are stored again
# below it also runs twice for 10 minutes, at 10:00 and at 15:00, and the event of the first stop is lost. Its counter
# books a run when it stops, and starts again at midnight. A reading comes every minute.
FURNACE = """
CREATE TEMP TABLE local_day AS
SELECT d::date AS day, d::timestamp AT TIME ZONE 'America/Denver' AS start, d::date IN ($1::date, $1::date - 3) AS lost
  FROM generate_series($1::date - 9, $1::date + 31, interval '1 day') AS d;
"""
FURNACE_ROWS = """
INSERT INTO public.equipment_state (ts, equipment, state, greenhouse_id)
SELECT start + make_interval(mins => minute), 'heat1', state, 'vallery'
  FROM local_day CROSS JOIN (VALUES (180, true, false), (200, false, false), (600, true, true), (900, true, true),
                                    (910, false, true)) AS edge(minute, state, only_lost)
 WHERE (lost OR NOT only_lost) AND start + make_interval(mins => minute) < now();
INSERT INTO public.equipment_counter_samples (sample_id, source_observed_at, greenhouse_id, device_id, stream,
    native_value, native_unit, counter_value_minutes, counter_reset_epoch_id, device_uptime_seconds,
    source_runtime_instance_id, source_connection_generation, firmware_revision, recorded_at, sample_sha256)
SELECT gen_random_uuid(), at, 'vallery', 'controller', 'heat1', booked, 'minutes', booked, gen_random_uuid(), 60,
       gen_random_uuid(), 1, 'test', at + interval '1 second', encode(sha256(at::text::bytea), 'hex')
  FROM local_day CROSS JOIN generate_series(0, 1439) AS minute
 CROSS JOIN LATERAL (SELECT start + make_interval(mins => minute) AS at,
                            20 * (minute >= 200)::int + 10 * (lost AND minute >= 610)::int
                                + 10 * (lost AND minute >= 910)::int AS booked) AS reading
 WHERE at < now() - interval '1 minute';
"""


def migration(moment, held: dict[str, int]) -> str:
    """342's own statements with the numbers of this world's archive."""
    sql, moments = re.subn(r"(v_complete_to constant timestamptz := )'[^']*'", rf"\g<1>'{moment}'", BODY)
    sql, rows = re.subn(
        r"\('(\w+)', '(recorded_at|accepted_at)', \d+\)", lambda m: f"('{m[1]}', '{m[2]}', {held[m[1]]})", sql
    )
    assert (moments, rows) == (1, 4)
    return "SET LOCAL search_path = pg_catalog, public, pg_temp;\n" + sql


def sending(ledger: str, key, at: datetime) -> tuple:
    """What the ingestor sends for one reading: the same UUID, time and content every time."""
    if ledger == "equipment_counter_samples":
        sql = "fn_record_equipment_counter_sample($1, $2, 'vallery', 'controller', 'mister_center', 0.5, 'hours', "
        return f"SELECT recorded_at FROM public.{sql} $3, 60, $3, 1, 'test')", key, at, RUN
    if ledger == "equipment_state_source_receipts":
        events = json.dumps([{"equipment": "gl1", "state": True, "source_observed_at": at.isoformat()}])
        sql = "fn_record_equipment_state_source_receipt($1, $2, 'vallery', 'controller', $4, false, $3, 1, 'test')"
        return f"SELECT recorded_at FROM public.{sql}", key, at, RUN, events
    if ledger == "climate_source_events":
        sql = "fn_record_climate_source_event($1, $2, 'vallery', $3, 1, '{\"temp_avg\": 70.5}', '{}')"
    else:
        payload = '{"entity": "mode", "value": "idle"}'
        sql = f"fn_record_observational_source_event($1, 'system_state', $2, 'vallery', $3, 1, '{payload}')"
    return f"SELECT public.{sql}", key, at, RUN


async def send(dsn: str, ledger: str, key, at: datetime):
    conn = await connect(dsn, LEDGERS[ledger][2])
    try:
        return await conn.fetchval(*sending(ledger, key, at))
    finally:
        await conn.close()


async def refusal(conn, sql: str) -> tuple[str, str]:
    try:
        async with conn.transaction():
            await conn.execute(sql)
    except asyncpg.PostgresError as error:
        return error.sqlstate, str(error)
    return "", "accepted"


async def lock_waits(conn, number: int) -> None:
    for _ in range(600):
        waiting = await conn.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        if waiting == number:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{waiting} sessions wait for a lock, not {number}")


async def grow_old(conn, ledger: str, key, days: int) -> None:
    """The database accepted this row so many days ago. The trigger of the equipment ledgers stands aside for it."""
    column, clock, _, _ = LEDGERS[ledger]
    await conn.execute(f"ALTER TABLE public.{ledger} DISABLE TRIGGER USER")
    await conn.execute(
        f"UPDATE public.{ledger} SET {clock} = {clock} - {days} * interval '1 day' WHERE {column} = '{key}'"
    )
    await conn.execute(f"ALTER TABLE public.{ledger} ENABLE TRIGGER USER")


async def shape(conn) -> dict:
    """What must stay as it is: the tables themselves, their owners, grants, columns, checks and foreign rights."""
    return {
        ledger: tuple(
            await conn.fetchrow(
                "SELECT c.oid, pg_get_userbyid(c.relowner), c.relacl::text, "
                "(SELECT string_agg(a.attname || ' ' || format_type(a.atttypid, a.atttypmod) || ' ' || a.attnotnull, ', '"
                "  ORDER BY a.attnum) FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum > 0), "
                "(SELECT string_agg(k.conname || ' ' || pg_get_constraintdef(k.oid), ', ' ORDER BY k.conname) "
                "  FROM pg_constraint k WHERE k.conrelid = c.oid AND k.contype IN ('c', 'p')) "
                "FROM pg_class c WHERE c.oid = $1::text::regclass",
                f"public.{ledger}",
            )
        )
        for ledger in LEDGERS
    }


async def rows_in(conn, table: str, at: datetime) -> int:
    return await conn.fetchval(f"SELECT count(*) FROM public.{table} WHERE ts = $1", at)


async def record(conn, day: date) -> tuple:
    """The stored day without the time of its computation."""
    head = await conn.fetchrow("SELECT * FROM public.daily_record WHERE date = $1", day)
    relays = await conn.fetch("SELECT * FROM public.daily_relay_record WHERE date = $1 ORDER BY equipment", day)
    return tuple({k: v for k, v in dict(row).items() if k != "computed_at"} for row in (head, *relays))


async def build(dsn: str) -> SimpleNamespace:
    world = SimpleNamespace(refused={}, waited={}, again={}, target={})
    await as_admin(dsn, PRODUCTION_ROLES)
    conn, late, watch = [await connect(dsn, OWNER) for _ in range(3)]
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto SCHEMA public")
        world.timescale = bool(await conn.fetch("SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'"))
        await conn.execute("CREATE EXTENSION IF NOT EXISTS timescaledb" if world.timescale else ADD_JOB)
        await conn.execute(ROLES)
        await conn.execute(before_342())

        # One reading of each age for every ledger, in the order of the readings.
        now = await conn.fetchval("SELECT now()")
        world.events = {}
        for name, days in (("36 days", 36), ("34 days", 34), ("fresh", 0)):
            for ledger in LEDGERS:
                key, at = uuid4(), now - days * DAY - timedelta(minutes=10)
                await send(dsn, ledger, key, at)
                await grow_old(conn, ledger, key, days)
                world.events[ledger, name] = (key, at)
        # A day that can always be stored again, and one that never can. In between it depends on the hour and on a change
        # of the clock.
        today = await conn.fetchval("SELECT (now() AT TIME ZONE 'America/Denver')::date")
        world.old_day, world.too_old = today - 31 * DAY, today - 34 * DAY
        await conn.execute(FURNACE.replace("$1", f"'{world.old_day}'"))
        await conn.execute(FURNACE_ROWS)
        for day in (world.old_day, world.too_old):
            await conn.execute("SELECT public.fn_daily_record_store($1)", day)
        world.stored = {day: await record(conn, day) for day in (world.old_day, world.too_old)}
        world.function = await conn.fetchval("SELECT pg_get_functiondef('public.fn_daily_record_store'::regproc)")

        # The archive.
        moment = await conn.fetchval("SELECT clock_timestamp()")
        held = {ledger: await conn.fetchval(f"SELECT count(*) FROM public.{ledger}") for ledger in LEDGERS}
        for ledger in LEDGERS:
            await conn.execute(f"CREATE TABLE before_{ledger} AS TABLE public.{ledger}")
        world.held, world.shape = held, await shape(conn)
        one_missing = held | {"climate_source_events": held["climate_source_events"] - 1}
        for name, sql in {
            "as it is": "SET LOCAL search_path = pg_catalog, public, pg_temp;\n" + BODY,
            "a row is missing": migration(moment, one_missing),
            "too old": migration(now - 36 * DAY, held),
        }.items():
            world.refused[name] = await refusal(conn, sql)
        world.shape_after_refusals = await shape(conn)

        # A writer that came before the lock ends first.
        key, at = uuid4(), now - timedelta(minutes=5)
        world.events["observational_source_events", "late"] = (key, at)
        before_the_lock = late.transaction()
        await before_the_lock.start()
        await late.fetchval(*sending("observational_source_events", key, at))
        release = conn.transaction()
        await release.start()
        world.now = await conn.fetchval("SELECT now()")
        running = asyncio.create_task(conn.execute(migration(moment, held)))
        await lock_waits(watch, 1)
        await before_the_lock.commit()
        await running
        # Writers that come later wait for the commit: each ledger gets a repeat and a new reading.
        for ledger in LEDGERS:
            world.events[ledger, "new"] = (uuid4(), now - timedelta(minutes=1))
        writers = {
            (ledger, name): asyncio.create_task(send(dsn, ledger, *world.events[ledger, name]))
            for ledger in LEDGERS
            for name in ("fresh", "new")
        }
        await lock_waits(watch, len(writers))
        await release.commit()
        for key, writer in writers.items():
            world.waited[key] = await writer
        world.kept = {
            ledger: tuple(
                await conn.fetchrow(
                    f"SELECT (SELECT count(*) FROM (SELECT * FROM before_{ledger} WHERE {clock} >= $1::timestamptz - interval '35 days' "
                    f"EXCEPT SELECT * FROM public.{ledger}) AS lost), "
                    f"(SELECT array_agg({column}::text ORDER BY {clock}) FROM (SELECT * FROM public.{ledger} "
                    f"EXCEPT SELECT * FROM before_{ledger}) AS added), "
                    f"(SELECT count(*) FROM before_{ledger} WHERE {clock} < $1::timestamptz - interval '35 days'), "
                    f"(SELECT count(*) FROM public.{ledger} WHERE {clock} < $1::timestamptz - interval '35 days')",
                    world.now,
                )
            )
            for ledger, (column, clock, _, _) in LEDGERS.items()
        }
        world.shape_after = await shape(conn)
        world.indexes = [
            row[0]
            for row in await conn.fetch(
                "SELECT indexname::text FROM pg_indexes WHERE schemaname = 'public' AND tablename = ANY($1) ORDER BY 1",
                list(LEDGERS),
            )
        ]
        world.options = {
            row[0]
            for row in await conn.fetch(
                "SELECT reloptions::text FROM pg_class WHERE oid = ANY($1::text[]::regclass[])",
                [f"public.{ledger}" for ledger in LEDGERS],
            )
        }

        # Time passes: the daily job runs, and readings come once more.
        old = {}
        for ledger in LEDGERS:
            old[ledger] = uuid4()
            if ledger == "equipment_state_source_receipts":  # the oldest row of its run, as in life
                old[ledger] = world.events[ledger, "34 days"][0]
                await grow_old(conn, ledger, old[ledger], 2)
            else:
                await send(dsn, ledger, old[ledger], now - timedelta(seconds=30))
                await grow_old(conn, ledger, old[ledger], 36)
        async with conn.transaction():  # one now() for the count and the job: a reading gets too old every minute
            world.young = {
                ledger: await conn.fetchval(
                    f"SELECT count(*) FROM public.{ledger} WHERE {clock} >= now() - interval '35 days'"
                )
                for ledger, (_, clock, _, _) in LEDGERS.items()
            }
            await conn.execute("CALL public.trim_source_ledgers_job(0, NULL)")
        world.after_job = {t: await conn.fetchval(f"SELECT count(*) FROM public.{t}") for t in LEDGERS}
        world.old_gone = {
            ledger: await conn.fetchval(f"SELECT count(*) FROM public.{ledger} WHERE {column} = $1", old[ledger]) == 0
            for ledger, (column, _, _, _) in LEDGERS.items()
        }
        for (ledger, name), (key, at) in world.events.items():
            if ledger == "equipment_state_source_receipts" and name in ("34 days", "36 days"):
                continue
            world.again[ledger, name] = await send(dsn, ledger, key, at)
        for (ledger, name), (key, at) in world.events.items():
            table = LEDGERS[ledger][3]
            world.target[ledger, name] = (
                await rows_in(conn, table, at)
                if table
                else await conn.fetchval(
                    "SELECT count(*) FROM public.equipment_counter_samples WHERE sample_id = $1", key
                )
            )
        await send(dsn, "equipment_state_source_receipts", uuid4(), now - timedelta(seconds=20))
        world.chain = await conn.fetch(
            "SELECT source_sequence, previous_receipt_sha256, receipt_sha256 "
            "FROM public.equipment_state_source_receipts ORDER BY source_sequence"
        )

        world.no_change = {
            sql: await refusal(conn, sql)
            for sql in (
                "UPDATE public.equipment_counter_samples SET stream = stream",
                "UPDATE public.equipment_state_source_receipts SET device_id = device_id",
            )
        }
        world.job = await conn.fetch(
            "SELECT schedule_interval, initial_start, scheduled FROM timescaledb_information.jobs "
            "WHERE proc_schema = 'public' AND proc_name = 'trim_source_ledgers_job'"
        )
        world.rights = [
            tuple(row)
            for row in await conn.fetch(
                "SELECT r.rolname::text, c.relname::text FROM pg_class c, pg_roles r WHERE r.rolname = ANY($1) "
                "AND c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v', 'm', 'p', 'f') "
                "AND (c.relname = ANY($2) OR c.relname LIKE 'pg_stat_statements%') "
                "AND has_table_privilege(r.oid, c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')",
                [INGESTOR, COLLECTOR],
                list(LEDGERS),
            )
        ]
        world.may_run = [
            tuple(row)
            for row in await conn.fetch(
                "SELECT r.rolname::text, p.proname::text FROM pg_proc p, pg_roles r WHERE r.rolname = ANY($1) "
                "AND (p.proname LIKE 'pg_stat_statements%' OR p.proname = 'trim_source_ledgers_job') "
                "AND has_function_privilege(r.oid, p.oid, 'EXECUTE')",
                [INGESTOR, COLLECTOR],
            )
        ]
        world.statistics = await conn.fetchval("SELECT to_regclass('public.pg_stat_statements') IS NOT NULL")

        world.day_refused = await refusal(conn, f"SELECT public.fn_daily_record_store(DATE '{world.too_old}')")
        await conn.execute("SELECT public.fn_daily_record_store($1)", world.old_day)
        world.stored_after = {day: await record(conn, day) for day in (world.old_day, world.too_old)}
        world.function_after = await conn.fetchval("SELECT pg_get_functiondef('public.fn_daily_record_store'::regproc)")
        return world
    finally:
        for connection in (conn, late, watch):
            await connection.close()


@pytest.fixture(scope="module")
def world():
    return asyncio.run(build(private_dsn()))


def test_it_runs_only_with_the_numbers_of_its_archive(world):
    assert world.refused["as it is"][1].startswith("342 refuses: ")
    held = world.held["climate_source_events"]
    code, text = world.refused["a row is missing"]
    assert code == "P0001" and re.fullmatch(
        rf"342 refuses: climate_source_events holds {held} rows up to .+, its archive {held - 1}", text
    )
    assert re.fullmatch(r"342 refuses: its archive ends at .+, and younger rows would go", world.refused["too old"][1])
    assert world.shape_after_refusals == world.shape


def test_a_ledger_keeps_its_35_days_and_nothing_older(world):
    late = str(world.events["observational_source_events", "late"][0])
    for ledger, (lost, added, older_before, older_after) in world.kept.items():
        new = [str(world.events[ledger, "new"][0])]
        assert (lost, added, older_after) == (0, [late] + new if ledger.startswith("obs") else new, 0), ledger
        assert older_before >= 1, ledger
    assert world.kept["equipment_counter_samples"][2] > 7000  # five to six days of the furnace, a reading a minute


def test_the_tables_stay_the_same_objects(world):
    assert world.shape_after == world.shape
    assert {row[1] for row in world.shape.values()} == {OWNER, EQUIPMENT_OWNER}
    assert world.indexes == [
        "climate_source_events_pkey",
        "equipment_counter_samples_pkey",
        "equipment_state_source_receipts_pkey",
        "equipment_state_source_receipts_runtime_sequence_uq",
        "idx_equipment_counter_samples_observed",
        "observational_source_events_pkey",
    ]
    assert world.options == {"{autovacuum_vacuum_scale_factor=0,autovacuum_vacuum_threshold=1000}"}


@pytest.mark.parametrize("ledger", LEDGERS)
def test_a_reading_that_comes_again_is_stored_once(world, ledger):
    """Again while the tables are replaced, again after 34 days, and again after the daily job."""
    is_event = ledger.endswith("_events")
    if is_event:
        assert world.waited[ledger, "fresh"] is False and world.waited[ledger, "new"] is True
    names = [name for of, name in world.again if of == ledger and name != "36 days"]
    assert {"fresh", "new"} <= set(names) and ("34 days" in names or ledger == "equipment_state_source_receipts")
    for name in names:
        assert world.target[ledger, name] == 1, name
        assert not is_event or world.again[ledger, name] is False, name
    if not is_event:  # these answer a repeat with the time at which they stored the row
        assert world.again[ledger, "new"] == world.waited[ledger, "new"]
        assert world.again[ledger, "fresh"] == world.waited[ledger, "fresh"]


def test_a_reading_that_waited_35_days_would_be_stored_again(world):
    """The limit that 342 sets. A queue holds two days, and its oldest copy is two weeks old."""
    for ledger in ("climate_source_events", "observational_source_events"):
        assert world.again[ledger, "36 days"] is True and world.target[ledger, "36 days"] == 2


def test_the_receipts_of_a_run_stay_a_chain(world):
    assert [row["source_sequence"] for row in world.chain] == [3, 4, 5]
    assert world.chain[0]["previous_receipt_sha256"] is not None  # its receipt is gone
    for before, after in zip(world.chain, world.chain[1:], strict=False):
        assert after["previous_receipt_sha256"] == before["receipt_sha256"]


def test_the_daily_job_deletes_only_what_is_too_old(world):
    assert all(world.old_gone.values())
    assert world.after_job == world.young
    [(every, first, scheduled)] = [tuple(row) for row in world.job]
    assert every == DAY and scheduled
    assert (first.hour, first.minute, first.second) == (10, 45, 0)
    assert timedelta(0) < first - world.now <= DAY


def test_an_accepted_row_never_changes_and_no_login_reads_a_ledger(world):
    assert [text for _, text in world.no_change.values()] == [
        "equipment counter samples are append-only",
        "equipment state source receipts are append-only",
    ]
    assert world.rights == []


def test_the_statistics_belong_to_the_owner_alone(world):
    """The start-up check of the equipment collector refuses a login that can read any relation in public."""
    assert world.statistics and world.may_run == []


def test_a_day_is_stored_again_only_while_its_samples_are_there(world):
    heat1 = {day: next(row for row in rows if row.get("equipment") == "heat1") for day, rows in world.stored.items()}
    for day in (world.old_day, world.too_old):  # three runs of 40 minutes in all, one of them repaired from the counter
        assert (heat1[day]["starts"], heat1[day]["run_s"], heat1[day]["repaired_runs"]) == (3, 2400.0, 2)
    assert world.stored_after == world.stored
    assert world.day_refused == (
        "22023",
        f"daily record day {world.too_old} is too old to store again: its relay samples are kept for 35 days; "
        "the stored record stays as it is",
    )


def test_the_function_keeps_its_text_but_for_the_refusal(world):
    before, after = world.function.splitlines(), world.function_after.splitlines()
    place = next(i for i, line in enumerate(before) if line.startswith("    v_end := (p_day + 1)")) + 1
    added = len(after) - len(before)
    assert after[:place] + after[place + added :] == before
    assert after[place + 1] == "    IF v_start - interval '2 days' < now() - interval '35 days' THEN"
