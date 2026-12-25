"""What each lab view lets through, and every query of the two lab scripts, read with the publisher's own login.

Wrong rows that the site must not show stand between the right ones.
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
from campaign_schema import OWNER

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from lab_publisher_db import SESSION, as_json  # noqa: E402

LOGIN = "verdify_lab_publisher_runtime_login"
WALLS = ("north", "east", "south", "west")

# Twelve days in May 2026, the heater without heat until the 23rd, no measurement on the 25th. Wrong rows to be left
# out stand between the right ones.
ROWS = f"""
SET TIME ZONE 'America/Denver';
INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery');
INSERT INTO daily_record (date, complete, kwh_metered_24h, drying_s, drying_runs, furnace_starts_after_drying)
  SELECT d, d < '2026-06-01', 25.08, 0, 0, 0 FROM generate_series('2026-05-20'::date, '2026-06-01', '1 day') d;
INSERT INTO daily_relay_record (date, equipment, starts, run_s, event_run_s, repaired_runs)
  SELECT date, equipment, 67, 3600, 3600, 0 FROM daily_record, unnest(ARRAY['heat2', 'fog']) equipment;
INSERT INTO daily_band_compliance (date, definition, graded_min, reconstructed_min, temp_graded_min, temp_in_min,
    temp_below_min, temp_above_min, vpd_graded_min, vpd_in_min, vpd_below_min, vpd_above_min, both_graded_min, both_in_min,
    day_temp_graded_min, day_temp_in_min, day_vpd_graded_min, day_vpd_in_min, day_both_graded_min, day_both_in_min,
    night_temp_graded_min, night_temp_in_min, night_vpd_graded_min, night_vpd_in_min, night_both_graded_min,
    night_both_in_min)
  SELECT date, 'served', 1200, 0, 1200, 1080, 120, 0, 1200, 1020, 180, 0, 1200, 960,
         1200, 1080, 1200, 1020, 1200, 960, 0, 0, 0, 0, 0, 0 FROM daily_record;
INSERT INTO daily_band_compliance_probe (date, probe, definition, both_graded_min, both_in_min, temp_graded_min,
    temp_in_min, temp_below_min, temp_above_min, vpd_graded_min, vpd_in_min, vpd_below_min, vpd_above_min)
VALUES ('2026-05-31', 'north', 'served', 500, 200, 1000, 500, 300, 200, 1000, 600, 150, 250),
       ('2026-05-31', 'west', 'served', 500, 200, 1000, 500, 300, 200, 1000, 600, 150, 250),
       ('2026-05-30', 'north', 'served', 1500, 0, 1500, 750, 450, 300, 1500, 900, 225, 375);
INSERT INTO crop_band_anchors (crop_type, series, anchor, value, updated_at) SELECT 'house', s, a, 60.65, '2026-11-17 03:00+00'
  FROM unnest(ARRAY['temp_low', 'temp_high', 'vpd_low', 'vpd_high', 'temp_target']) s, unnest(ARRAY['mid', 'sr', 'sm', 'ss']) a;
INSERT INTO crop_band_anchors (crop_type, series, anchor, value) VALUES ('another', 'temp_low', 'mid', 1);
INSERT INTO irrigation_line (line_id, name, zone, kind, relay, equipment, device_idx, enabled, reserved, vpd_member,
    schedule_member, paused_until, source, updated_by)
  SELECT line, line, zone, kind, line, line, substr(line, 2)::int - 1, enabled, reserved, member, member, paused, 'test', 'test'
    FROM (VALUES
  ('L01', 'wall', 'drip', true, false, NULL, '2026-01-01'), ('L04', 'center', 'mister', true, false, true, NULL),
  ('L05', 'south', 'fert_mister', true, true, NULL, NULL), ('L06', 'west', 'fert_mister', false, false, NULL, NULL),
  ('L07', 'south', 'mister', true, false, false, NULL), ('L08', 'house', 'fog', true, false, NULL, now() + interval '1 h')
    ) v(line, zone, kind, enabled, reserved, member, paused);
INSERT INTO irrigation_slot (line_id, enabled, degraded_only, days, start_kind, start_min, on_s, source, updated_by)
  SELECT line, enabled, degraded, 127, 'clock', 600, 60, 'test', 'test'
    FROM (VALUES ('L01', true, false), ('L04', true, false), ('L05', true, false), ('L06', true, false),
                 ('L07', true, false), ('L08', true, false), ('L01', false, false), ('L04', true, true)
    ) v(line, enabled, degraded);
INSERT INTO irrigation_ledger (line_id, local_day, cause, outcome, reason, actor)
  SELECT 'L01', current_date - 1, c, o, 'private', 'private' FROM unnest(ARRAY['schedule', 'run_now', 'vpd', 'fallback']) c,
    unnest(ARRAY['ok', 'short', 'stopped', 'preempted', 'missed', 'skipped', 'cap', 'unknown', NULL]) o;
INSERT INTO irrigation_ledger (line_id, local_day, cause, outcome) VALUES ('L01', '2026-05-01', 'feed', 'ok');
INSERT INTO water_meter_events (ts, event_type, delta_gal)
  SELECT d + interval '12 hours', 'delta', 10 FROM generate_series('2026-05-20'::timestamptz, '2026-05-31', '1 day') d;
INSERT INTO planner_review (run_id, kind, status, review_date, requested_by, summary, written_at, failure)
  SELECT gen_random_uuid(), kind, status, day::date, 'test', 'private', now(), failure
    FROM (VALUES ('daily', 'written', '2026-05-31', NULL), ('daily', 'failed', '2026-06-01', 'attempts_exhausted'),
                 ('manual', 'written', '2026-06-02', NULL)) v(kind, status, day, failure);
INSERT INTO daily_summary (date, compliance_pct, temp_compliance_pct, vpd_compliance_pct,
    temp_min, temp_max, temp_avg, rh_min, rh_max, rh_avg, vpd_min, vpd_max, vpd_avg, outdoor_temp_min, outdoor_temp_max,
    runtime_heat1_min, runtime_heat2_min, runtime_fan1_min, runtime_fan2_min, runtime_vent_min, runtime_fog_min,
    runtime_mister_center_h, runtime_mister_south_h, runtime_mister_west_h, runtime_drip_wall_h,
    runtime_grow_light_main_min, runtime_grow_light_grow_min)
  SELECT d, 80, 90, 85, 60, CASE WHEN d = '2026-05-25' THEN 60 ELSE 80 END, 70,
    40, 80, 60, 0.5, 1.5, 1, 30, CASE WHEN d = '2026-05-24' THEN 30 ELSE 70 END, 60, 120, 60, 60, 120, 60, 1, 0, 0, 0, 60, 60
  FROM generate_series('2026-05-20'::date, '2026-06-01', '1 day') d;
-- The light meter counts on two days. On the first it reads 4 mol in all, on the second nothing.
INSERT INTO dli_validity_intervals (valid_from, valid_to, availability, provenance, validity_revision, operator_validated)
  VALUES ('2026-05-30', '2026-06-01', 'available', 'par_quantum_sensor_canopy', 'dli-validity-v2-par', true);
INSERT INTO climate (ts, ppfd_umol_m2_s)
  SELECT t, 4e6 / 86400 FROM generate_series('2026-05-30'::timestamptz, '2026-05-30 23:59', '1 min') t;
INSERT INTO crops (name, zone, position, planted_date, is_active) VALUES
  ('vanda orchids', 'center', 'CENTER-HANG', '2026-04-01', true), ('gone', 'south', 'SOUTH-1', '2025-01-01', false);
-- Two hours on May 31, the first with one repeated outdoor value, and nine days up to now with one reading an hour. The
-- west soil probe changed for the last time eight days ago.
INSERT INTO climate (ts, temp_avg, temp_north, vpd_avg, hydro_ph, outdoor_temp_f)
  SELECT t, 69.5 + extract(minute FROM t)::int % 2, 65, 1, 2147, 60 + extract(hour FROM t)::int % 2 * extract(minute FROM t) FROM generate_series('2026-05-31 10:00'::timestamptz, '2026-05-31 11:59', '1 min') t;
INSERT INTO climate (ts, temp_avg, {", ".join(f"temp_{w}, rh_{w}" for w in WALLS)}, outdoor_temp_f, water_total_gal,
    soil_moisture_south_1, soil_moisture_west, hydro_ph, hydro_ec_us_cm, hydro_water_temp_f)
  SELECT t, n, n, n, n, n, n, n, n, n, n, n, n, CASE WHEN n > 24 THEN 100 ELSE 55 END, CASE WHEN n > 48 THEN 4.5 ELSE 6 END,
         3710, 60 + n % 10
    FROM generate_series(0, 215) n, LATERAL (SELECT now() - interval '1 hour' * (215 - n)) s(t);
INSERT INTO equipment_state (ts, equipment, state) VALUES ('2026-05-31 10:30', 'heat2', true), ('2026-05-31 11:30', 'heat2', false),
  ('2026-05-31 11:50', 'heat1', true), ('2026-05-31 11:50', 'fog', true), ('2026-05-31 12:50', 'fog', false);
"""


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module while the file executes
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rows(campaign_dsn):
    """The rows of a query as the publisher's login sees them, in place of psql."""
    loop = asyncio.new_event_loop()

    async def install() -> asyncpg.Connection:
        owner = await asyncpg.connect(campaign_dsn, user=OWNER)
        await owner.execute(ROWS)
        await owner.close()
        publisher = await asyncpg.connect(campaign_dsn, user=LOGIN)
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
    assert rows("SELECT min(date) AS first, max(date) AS last FROM lab_water_day WHERE gallons > 0") == [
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
    # The day with 1,500 minutes counts three times the one with 500.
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
