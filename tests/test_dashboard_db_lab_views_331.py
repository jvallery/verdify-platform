"""Migration 331 on a private database: what each lab view lets through, and every query of the two lab scripts.

The CI campaign step starts a fresh server for each tests/test_dashboard_db_*.py file and sets
VERDIFY_ISOLATED_TEST_DSN; without it this file skips. The test makes the tables behind the views with the columns that
matter, the publisher's schema with stand-ins for the five views it already has, and runs the statements between 331's
$predecessor$ and $successor$ blocks. All reads run as verdify_lab_publisher_runtime_login.
"""

import asyncio
import csv
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import asyncpg
import pytest
from test_dashboard_db_band_compliance import OWNER, PRODUCTION_ROLES, as_admin, connect, private_dsn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from lab_publisher_db import SESSION, as_json  # noqa: E402

MIGRATION = ROOT / "db/migrations/331-lab-site-views.sql"
ROLE = "verdify_lab_publisher_runtime"
WALLS = ("north", "east", "south", "west")

SOURCES = f"""
CREATE ROLE {ROLE} NOLOGIN NOINHERIT;
CREATE ROLE {ROLE}_login LOGIN INHERIT;
GRANT {ROLE} TO {ROLE}_login;
CREATE SCHEMA {ROLE};
GRANT USAGE ON SCHEMA {ROLE} TO {ROLE};

CREATE TABLE public.v_daily_record (date date, complete boolean, graded_min integer, both_in_band_pct float8,
    temp_in_band_pct float8, vpd_in_band_pct float8, starts_climate integer, kwh_metered_24h numeric);
CREATE TABLE public.daily_band_compliance_probe (date date, probe text, both_graded_min integer, both_in_min integer,
    temp_graded_min integer, temp_in_min integer, temp_below_min integer, temp_above_min integer,
    vpd_graded_min integer, vpd_in_min integer, vpd_below_min integer, vpd_above_min integer);
CREATE TABLE public.crop_band_anchors (crop_type text, series text, anchor text, value float8, updated_at timestamptz);
CREATE TABLE public.irrigation_line (greenhouse_id text DEFAULT 'vallery', line_id text, zone text, kind text,
    enabled boolean DEFAULT true, reserved boolean DEFAULT false, schedule_member boolean DEFAULT true,
    paused_until timestamptz);
CREATE TABLE public.irrigation_slot (greenhouse_id text DEFAULT 'vallery', line_id text, enabled boolean DEFAULT true,
    degraded_only boolean DEFAULT false, days smallint DEFAULT 127, start_kind text DEFAULT 'clock',
    start_min smallint DEFAULT 600, on_s integer DEFAULT 60, count integer DEFAULT 1, gap_s integer DEFAULT 0);
CREATE TABLE public.irrigation_ledger (greenhouse_id text DEFAULT 'vallery', line_id text DEFAULT 'L01',
    local_day date, cause text, outcome text, reason text, actor text);
CREATE TABLE public.v_water_daily (day timestamptz, used_gal float8);
CREATE TABLE public.v_hydro_status (ts timestamptz, ph numeric, ec_us_cm numeric, water_temp_f numeric,
    ph_in_range boolean, ec_in_range boolean, temp_in_range boolean);
CREATE TABLE public.planner_review (kind text, status text, review_date date, summary text);

CREATE TABLE {ROLE}.climate (ts timestamptz, temp_avg float8, rh_avg float8, vpd_avg float8,
    {", ".join(f"temp_{w} float8, rh_{w} float8, vpd_{w} float8" for w in WALLS)},
    outdoor_temp_f float8, outdoor_rh_pct float8, solar_irradiance_w_m2 float8, water_total_gal float8,
    soil_moisture_south_1 float8, soil_moisture_west float8, hydro_ph float8, hydro_ec_us_cm float8,
    hydro_water_temp_f float8);
CREATE TABLE {ROLE}.daily_summary (date date, compliance_pct float8, temp_compliance_pct float8,
    vpd_compliance_pct float8, {", ".join(f"{q}_{f} float8" for q in ("temp", "rh", "vpd") for f in ("min", "max", "avg"))},
    outdoor_temp_min float8, outdoor_temp_max float8, runtime_heat1_min float8, runtime_heat2_min float8,
    runtime_fan1_min float8, runtime_fan2_min float8, runtime_vent_min float8, runtime_fog_min float8,
    runtime_mister_center_h float8, runtime_mister_south_h float8, runtime_mister_west_h float8,
    runtime_drip_wall_h float8, runtime_grow_light_main_min float8, runtime_grow_light_grow_min float8);
CREATE TABLE {ROLE}.equipment_state (ts timestamptz, equipment text, state boolean);
CREATE TABLE {ROLE}.crops (name text, zone text, position text, planted_date date, is_active boolean);
CREATE TABLE {ROLE}.v_dli_daily (date date, crop_dli_mol_m2_day float8);
GRANT SELECT ON ALL TABLES IN SCHEMA {ROLE} TO {ROLE};
"""

# Twelve days in May 2026, the heater without heat until the 23rd, no measurement on the 25th. Wrong rows to be left
# out stand between the right ones.
ROWS = f"""
SET TIME ZONE 'America/Denver';
INSERT INTO public.v_daily_record SELECT d, d < '2026-06-01', 1200, 80, 90, 85, 134, 25.08
  FROM generate_series('2026-05-20'::date, '2026-06-01', '1 day') d;
INSERT INTO public.daily_band_compliance_probe SELECT '2026-05-31', w, 1000, 400, 1000, 500, 300, 200, 1000, 600, 150, 250
  FROM unnest(ARRAY['north', 'west']) w;
INSERT INTO public.daily_band_compliance_probe VALUES ('2026-05-30', 'north', 3000, 0, 0, 0, 0, 0, 0, 0, 0, 0);
INSERT INTO public.crop_band_anchors SELECT 'house', s, a, 60.65, '2026-11-17 03:00+00'
  FROM unnest(ARRAY['temp_low', 'temp_high', 'vpd_low', 'vpd_high', 'dli']) s, unnest(ARRAY['mid', 'sr', 'sm', 'ss']) a;
INSERT INTO public.crop_band_anchors VALUES ('another', 'temp_low', 'mid', 1, now());
INSERT INTO public.irrigation_line (line_id, zone, kind, enabled, reserved, schedule_member, paused_until) VALUES
  ('L01', 'wall', 'drip', true, false, true, '2026-01-01'), ('L04', 'center', 'mister', true, false, NULL, NULL),
  ('L05', 'south', 'mister', true, true, true, NULL), ('L06', 'west', 'mister', false, false, true, NULL),
  ('L07', 'east', 'mister', true, false, false, NULL), ('L08', 'north', 'mister', true, false, true, now() + interval '1 h');
INSERT INTO public.irrigation_slot (line_id) VALUES ('L01'), ('L04'), ('L05'), ('L06'), ('L07'), ('L08');
INSERT INTO public.irrigation_slot (line_id, enabled, degraded_only) VALUES ('L01', false, false), ('L01', true, true);
INSERT INTO public.irrigation_ledger (local_day, cause, outcome, reason, actor)
  SELECT current_date - 1, c, o, 'private', 'private' FROM unnest(ARRAY['schedule', 'run_now', 'vpd', 'fallback']) c,
    unnest(ARRAY['ok', 'short', 'stopped', 'preempted', 'missed', 'skipped', 'cap', 'unknown', NULL]) o;
INSERT INTO public.irrigation_ledger (local_day, cause, outcome) VALUES ('2026-05-01', 'feed', 'ok');
INSERT INTO public.v_water_daily SELECT d, 10 FROM generate_series('2026-05-20'::timestamptz, '2026-05-31', '1 day') d;
INSERT INTO public.v_hydro_status VALUES (now(), 4.5, 3710, 74.5, false, false, true);
INSERT INTO public.planner_review VALUES ('daily', 'written', '2026-05-31', 'private'),
  ('daily', 'failed', '2026-06-01', 'private'), ('weekly', 'written', '2026-06-02', 'private');

INSERT INTO {ROLE}.daily_summary SELECT d, 80, 90, 85, 60, CASE WHEN d = '2026-05-25' THEN 60 ELSE 80 END, 70,
    40, 80, 60, 0.5, 1.5, 1, 30, CASE WHEN d = '2026-05-24' THEN 30 ELSE 70 END, 60, 120, 60, 60, 120, 60, 1, 0, 0, 0, 60, 60
  FROM generate_series('2026-05-20'::date, '2026-06-01', '1 day') d;
INSERT INTO {ROLE}.v_dli_daily VALUES ('2026-05-30', 4), ('2026-05-31', NULL);
INSERT INTO {ROLE}.crops VALUES ('vanda orchids', 'center', 'CENTER-HANG', '2026-04-01', true),
  ('gone', 'south', NULL, '2025-01-01', false);
-- Two hours on May 31, the first with one repeated outdoor value, and nine days up to now with one reading an hour. The
-- west soil probe changed for the last time eight days ago.
INSERT INTO {ROLE}.climate (ts, temp_avg, temp_north, vpd_avg, hydro_ph, outdoor_temp_f)
  SELECT t, 69.5 + extract(minute FROM t)::int % 2, 65, 1, 2147, 60 + extract(hour FROM t)::int % 2 * extract(minute FROM t) FROM generate_series('2026-05-31 10:00'::timestamptz, '2026-05-31 11:59', '1 min') t;
INSERT INTO {ROLE}.climate (ts, temp_avg, {", ".join(f"temp_{w}, rh_{w}" for w in WALLS)}, outdoor_temp_f, water_total_gal,
    soil_moisture_south_1, soil_moisture_west, hydro_ph, hydro_ec_us_cm, hydro_water_temp_f)
  SELECT t, n, n, n, n, n, n, n, n, n, n, n, n, CASE WHEN n > 24 THEN 100 ELSE 55 END, CASE WHEN n > 48 THEN 4.5 ELSE 6 END,
         3710, 60 + n % 10
    FROM generate_series(0, 215) n, LATERAL (SELECT now() - interval '1 hour' * (215 - n)) s(t);
INSERT INTO {ROLE}.equipment_state VALUES ('2026-05-31 10:30', 'heat2', true), ('2026-05-31 11:30', 'heat2', false),
  ('2026-05-31 11:50', 'heat1', true), ('2026-05-31 11:50', 'fog', true), ('2026-05-31 12:50', 'fog', false);
"""


def migration_body() -> str:
    sql = MIGRATION.read_text()
    assert sql.count("END $predecessor$;") == 1 and sql.count("DO $successor$") == 1
    return sql.split("END $predecessor$;", 1)[1].split("DO $successor$", 1)[0]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rows():
    """The rows of a query as the publisher's login sees them, in place of psql."""
    dsn = private_dsn()
    loop = asyncio.new_event_loop()

    async def install() -> asyncpg.Connection:
        await as_admin(dsn, PRODUCTION_ROLES)
        owner = await connect(dsn, OWNER)
        await owner.execute(SOURCES)
        await owner.execute(ROWS)
        await owner.execute(migration_body())
        await owner.close()
        publisher = await connect(dsn, f"{ROLE}_login")
        await publisher.execute(SESSION)
        return publisher

    publisher = loop.run_until_complete(install())
    yield lambda sql: json.loads(loop.run_until_complete(publisher.fetchval(as_json(sql))), parse_float=Decimal)
    loop.run_until_complete(publisher.close())
    loop.close()


def test_each_view_lets_only_the_public_rows_through(rows):
    assert rows("SELECT count(*) AS n, min(changed_on) AS on FROM lab_band") == [{"n": 16, "on": "2026-11-16"}]
    assert rows("SELECT zone, kind FROM lab_watering ORDER BY zone") == [
        {"zone": "center", "kind": "mister"},
        {"zone": "wall", "kind": "drip"},
    ]
    assert rows("SELECT result, count(*) AS n FROM lab_watering_run GROUP BY result ORDER BY result") == [
        {"result": "done", "n": 2},
        {"result": "missed", "n": 3},
        {"result": "short", "n": 3},
        {"result": None, "n": 2},
    ]
    assert rows("SELECT * FROM lab_review_day") == [{"date": "2026-05-31"}]
    assert rows("SELECT min(date) AS first, max(date) AS last FROM lab_water_day") == [
        {"first": "2026-05-20", "last": "2026-05-31"}
    ]


def test_the_publisher_cannot_read_the_tables_behind_the_views(rows):
    for table in ("planner_review", "irrigation_ledger", "irrigation_slot", "crop_band_anchors"):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            rows(f"SELECT * FROM public.{table}")


def test_every_query_of_both_scripts_runs_as_the_publisher(rows, tmp_path, monkeypatch):
    export, lab = load("lab-export-csv"), load("lab-numbers")
    monkeypatch.setattr(export, "rows", rows)
    monkeypatch.setattr(sys, "argv", ["lab-export-csv.py", "--out", str(tmp_path)])
    assert export.main() == 0
    with (tmp_path / "verdify-daily.csv").open(newline="") as file:
        days = list(csv.DictReader(file))
    # June 1 is not finished and May 25 has no measurement.
    assert len(days) == 11 and "2026-05-25" not in {row["date"] for row in days}
    assert (days[-1]["furnace_h"], days[-1]["water_gal"], days[-1]["light_mol_m2"]) == ("2.00", "10", "")
    assert [row["outdoor_min_f"] for row in days if row["date"] in ("2026-05-24", "2026-05-26")] == ["", "30.0"]
    with (tmp_path / "verdify-hourly.csv").open(newline="") as file:
        # One reading in an hour is a repeated old value and no measurement.
        [ten, eleven] = csv.DictReader(file)
    assert (ten["hour_utc"], ten["readings"], ten["temp_f"], ten["temp_east_f"]) == (
        "2026-05-31 16:00",
        "60",
        "70.0",
        "",
    )
    assert (ten["outdoor_temp_f"], eleven["outdoor_temp_f"]) == ("", "89.5")
    # Fog ran an hour as in the daily record. The furnace did not, and the pH of May is nonsense.
    assert (ten["fogger_min"], eleven["fogger_min"], ten["furnace_min"], ten["tank_ph"]) == ("0.0", "10.0", "", "")

    now = datetime.now(lab.DENVER)
    run = lab.Run(rows, now, tmp_path)
    shown = {name: make(run) for name, make in lab.BLOCKS.items()}
    # The day with 3,000 minutes counts three times the one with 1,000.
    assert "| North | 10.0% | 50.0% | 60.0% | 30.0% | 20.0% | 15.0% | 25.0% |" in shown["walls"]
    assert "| 7 days, May 25 to 31, 2026 | 80.0% | 90.0% | 85.0% |" in shown["band-week"]
    assert "| May 2026 (11 days) | 80.0% | 60.0 | 80.0 | 22 |" in shown["months-band"]
    # Heater from the 23rd without the 25th 8 * 1.434, lamps 11 * 1.446, air 11 * (0.771 + 2 * 0.094 + 2 * 0.024),
    # gas 11 * 2 * 0.75; the water of every day counts.
    assert "| May 2026 (11 days) | 19 | 11 | 16 | 11 | 17 | 120 |" in shown["months-use"]
    assert "| May 2026 (12 days) | 120 | 10 |" in shown["months-water"]
    assert "| May 31 | 80.0% | 60.0 | 80.0 | 30.0 | 134 | 2.0 | 10 |" in shown["days"]
    assert "| 30 days, May 2 to 31, 2026 | 4.00 | 4.00 | 4.00 | 1 | 29 |" in shown["light"]
    assert "| Drip, pots on the south and west walls | 1 | 3 | 3 |" in shown["watering"]
    assert "| Vanda orchids | center | April 2026 |" in shown["plants"] and "Gone" not in shown["plants"]
    assert shown["reviews"].startswith("1 daily review, May 31, 2026; no day is missing.")
    turned = lab.day((now - timedelta(hours=191)).date())
    assert f"**Soil moisture, west wall:** always 100% since {turned}." in shown["attention"]
    assert (
        f"**Tank, pH:** 4.5, out of range since {lab.day((now - timedelta(hours=167)).date())}." in shown["attention"]
    )
    # A value that never moves is a stuck sensor and not a tank out of range.
    assert "**Tank, salt level:** always 3,710 µS/cm." in shown["attention"]
    assert "3 runs missed and 3 runs short" in shown["attention"]
