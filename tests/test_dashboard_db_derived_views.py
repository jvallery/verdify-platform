"""Functions and views that work a number out of readings: forecast error, light hours, risk hours, health scores, gaps.

Each test adds a few made-up rows on production's schema and reads them with the rights of a login that reads them in
production. It does so in one transaction, so now() stands still, and nothing stays behind.
"""

import asyncio
import json
from pathlib import Path

import asyncpg
import pytest

DASHBOARD = "verdify_dashboard_runtime_login"
GRAFANA = "verdify_grafana_runtime_login"
INGESTOR = "verdify_ingestor_runtime_login"
LAB = "verdify_lab_publisher_runtime_login"
MCP = "verdify_mcp_runtime_login"

# Noon in the greenhouse, two days ago.
NOON = "(((now() AT TIME ZONE 'America/Denver')::date - 2 + time '12:00') AT TIME ZONE 'America/Denver')"
# The same value at all four anchors makes a curve flat, so it has this value at every hour.
BAND = """
INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Test');
INSERT INTO crop_band_anchors (crop_type, series, anchor, value)
    SELECT crop, series, anchor, value FROM unnest(ARRAY['sr', 'sm', 'ss', 'mid']) anchor CROSS JOIN (VALUES
        ('house', 'temp_low', 60), ('house', 'temp_high', 70), ('house', 'vpd_low', 0.5), ('house', 'vpd_high', 1.0),
        ('house', 'vpd_target', 0.9), ('cannabis', 'vpd_target', 1.1), ('citrus', 'vpd_target', 1.2),
        ('pepper', 'vpd_target', 1.3), ('orchid', 'vpd_target', 1.4)) v(crop, series, value);
"""


class Session:
    def __init__(self, conn):
        self.conn = conn

    async def add(self, sql):
        await self.conn.execute(f"SET LOCAL ROLE verdify; {sql}")

    async def read(self, login, sql):
        await self.conn.execute(f"SET LOCAL ROLE {login}")
        return [tuple(row) for row in await self.conn.fetch(sql)]


@pytest.fixture
def on_band(campaign_dsn):
    """Runs a test on BAND in a transaction that is rolled back."""

    def run(test):
        async def body():
            conn = await asyncpg.connect(campaign_dsn)
            transaction = conn.transaction()
            await transaction.start()
            try:
                db = Session(conn)
                await db.add(BAND)
                await test(db)
            finally:
                await transaction.rollback()
                await conn.close()

        asyncio.run(body())

    return run


def test_each_zone_has_the_target_of_its_own_crop(on_band):
    async def test(db):
        (zones,) = await db.read(
            MCP,
            "SELECT vpd_target_south, vpd_target_west, vpd_target_east, vpd_target_center "
            "FROM fn_zone_vpd_targets(now())",
        )
        assert zones == pytest.approx((1.1, 1.2, 1.3, 1.4))

    on_band(test)


def test_the_forecast_correction_is_forecast_minus_measured_over_seven_days(on_band):
    async def test(db):
        # 3 F too warm two days ago. The 9 F of ten days ago are too old to count.
        await db.add("""
            CREATE TEMP TABLE hours ON COMMIT DROP AS SELECT date_trunc('hour', now(), 'UTC') - days * interval '1 day'
                AS hour, error FROM (VALUES (2, 3), (10, 9)) v(days, error);
            INSERT INTO climate (ts, outdoor_temp_f, outdoor_rh_pct) SELECT hour, 50, 40 FROM hours;
            INSERT INTO weather_forecast (ts, fetched_at, temp_f, rh_pct)
                SELECT hour, hour - interval '2 hours', 50 + error, 40 FROM hours""")
        sql = "SELECT avg_error, samples FROM verdify_grafana_runtime.fn_forecast_correction('temp_f', 24)"
        assert await db.read(GRAFANA, sql) == [(3, 1)]

    on_band(test)


def test_the_light_hours_give_the_highest_daily_target_at_400_umol(on_band):
    async def test(db):
        # 21.6 mol at 400 umol a second take 54,000 seconds, which is 15 hours.
        await db.add("""INSERT INTO crops (name, position, zone, planted_date, is_active, target_dli)
            VALUES ('first', 'A', 'center', '2026-01-01', true, 21.6), ('second', 'B', 'east', '2026-01-01', true, 15)""")
        sql = "SELECT max_crop_name, target_light_hours FROM fn_lighting_policy(now())"
        assert await db.read(INGESTOR, sql) == [("first", 15)]

    on_band(test)


def light_settings(start, end, target):
    return f"""INSERT INTO setpoint_changes (ts, parameter, value, source, confirmed_at, delivery_status)
        SELECT now() - interval '3 days', 'gl_' || light || '_' || name, value, 'band', now() - interval '3 days',
               'confirmed'
          FROM unnest(ARRAY['main', 'grow']) light CROSS JOIN (VALUES ('sunrise_hour', {start}), ('sunset_hour', {end}),
               ('target_light_minutes', {target}), ('lux_threshold', 40000), ('lux_hysteresis', 8000)) v(name, value)"""


def test_a_minute_counts_once_with_the_sun_or_the_lamp(on_band):
    async def test(db):
        # From midnight the lamp is on in minutes 0 and 1, and the sun is bright in minutes 1 and 2.
        midnight = "(date_trunc('day', now() AT TIME ZONE 'America/Denver') AT TIME ZONE 'America/Denver')"
        await db.add(light_settings(0, 23, 600))
        await db.add(f"""
            INSERT INTO equipment_state (ts, equipment, state) VALUES ({midnight}, 'grow_light_main', true),
                ({midnight} + interval '2 minutes', 'grow_light_main', false);
            INSERT INTO climate (ts, outdoor_lux) VALUES ({midnight} + interval '1 minute', 50000),
                ({midnight} + interval '2 minutes', 50000)""")
        ((passed, *minutes),) = await db.read(
            GRAFANA,
            f"SELECT floor(extract(epoch FROM now() - {midnight}) / 60)::int, switch_on_minutes, "
            "natural_qualified_minutes, overlap_minutes, qualified_light_minutes "
            "FROM verdify_grafana_runtime.v_lighting_traceability_now WHERE light_key = 'main'",
        )
        # In the first three minutes after midnight not all of them have passed.
        assert minutes == [sum(m < passed for m in counted) for counted in ([0, 1], [1, 2], [1], [0, 1, 2])]

    on_band(test)


def test_in_the_dark_the_lamp_is_expected_until_its_minutes_are_reached(on_band):
    async def test(db):
        await db.add(light_settings(11, 18, 60))
        rows = await db.read(
            GRAFANA,
            "SELECT main_expected_on, main_qualified_light_minutes, grow_expected_on, grow_qualified_light_minutes "
            f"FROM verdify_grafana_runtime.fn_lighting_timeline({NOON}, {NOON} + interval '1 hour')",
        )
        assert rows == [(1, 30, 1, 30), (1, 60, 1, 60), (0, 60, 0, 60)]

    on_band(test)


def test_an_action_is_judged_by_a_reading_15_to_18_minutes_later(on_band):
    async def test(db):
        # Both began 10 F above the band. After 16 minutes the first is 4 F above it. The second has its next reading
        # after 20 minutes, which is too late.
        await db.add(f"""
            INSERT INTO climate_action_log (ts, greenhouse_id, climate_action, priority_axis, temp_band_error_f)
                VALUES ({NOON}, 'vallery', 'VENT_COOL', 'temp', 10),
                       ({NOON} + interval '2 hours', 'vallery', 'DEHUM_VENT', 'temp', 10);
            INSERT INTO climate (ts, temp_avg, vpd_avg) VALUES ({NOON} + interval '16 minutes', 74, 0.8),
                ({NOON} + interval '140 minutes', 74, 0.8)""")
        rows = await db.read(
            MCP,
            "SELECT climate_action, decisions, avg_abs_temp_error_before_f, avg_temp_abs_error_delta_15m_f FROM "
            f"fn_climate_action_daily_scorecard(({NOON} AT TIME ZONE 'America/Denver')::date) ORDER BY 1",
        )
        assert rows == [("DEHUM_VENT", 1, 10, None), ("VENT_COOL", 1, 10, -6)]

    on_band(test)


def test_the_scorecard_keeps_the_four_kinds_of_stress_apart(on_band):
    async def test(db):
        await db.add("""INSERT INTO daily_summary (date, stress_hours_heat, stress_hours_cold, stress_hours_vpd_high,
                stress_hours_vpd_low) VALUES ('2026-09-04', 4, 1, 5, 2);
            REFRESH MATERIALIZED VIEW mv_daily_kpi""")
        card = dict(await db.read(MCP, "SELECT metric, value FROM fn_planner_scorecard('2026-09-04')"))
        kinds = ("heat_stress_h", "cold_stress_h", "vpd_high_stress_h", "vpd_low_stress_h", "total_stress_h")
        assert [card[kind] for kind in kinds] == [4, 1, 5, 2, 12]

    on_band(test)


def test_the_dew_point_is_a_risk_below_5_f_and_critical_below_3_f(on_band):
    async def test(db):
        # A reading every five minutes: an hour with a margin of 7 F, one with 4 F and one with 2 F.
        await db.add(f"""INSERT INTO climate (ts, temp_avg, dew_point)
            SELECT {NOON} + n * interval '5 minutes', 60, 60 - (ARRAY[7, 4, 2])[1 + n / 12] FROM generate_series(0, 35) n""")
        sql = "SELECT min_margin_f, risk_hours, critical_hours FROM v_dew_point_risk"
        assert await db.read(INGESTOR, sql) == [(2, 2, 1)]

    on_band(test)


# Both are due every ten minutes. The second is 25 minutes old.
SENSORS = """
INSERT INTO sensor_registry (sensor_id, type, source_table, source_column, expected_interval_s, active)
    VALUES ('one', 'relay', 'equipment_state', 'fan1', 600, true), ('two', 'relay', 'equipment_state', 'fan2', 600, true);
INSERT INTO equipment_state (ts, equipment, state) VALUES (now() - interval '15 minutes', 'fan1', false),
    (now() - interval '25 minutes', 'fan2', false);
"""


def test_a_sensor_is_stale_after_two_intervals(on_band):
    async def test(db):
        await db.add(SENSORS)
        sql = "SELECT sensor_id, is_stale, staleness_ratio FROM v_sensor_staleness ORDER BY 1"
        assert await db.read(DASHBOARD, sql) == [("one", False, 1.5), ("two", True, 2.5)]

    on_band(test)


def test_the_health_score_weighs_its_four_parts(on_band):
    async def test(db):
        # Sensors 50; alerts 100 - 10 - 3 = 87; equipment 100; controller 40 (now) + 20 (signal) + 30 (an hour up) = 90.
        # 0.30 * 50 + 0.25 * 87 + 0.20 * 100 + 0.25 * 90 = 79.25.
        await db.add(SENSORS)
        await db.add("""
            INSERT INTO alert_log (alert_type, severity, message) VALUES ('a', 'critical', 'x'), ('b', 'warning', 'x');
            INSERT INTO diagnostics (ts, wifi_rssi, heap_bytes, probe_health, uptime_s) VALUES (now(), -60, 50, 'OK', 3600);
            INSERT INTO climate (ts, temp_avg) VALUES (now(), 65)""")
        assert await db.read(GRAFANA, "SELECT health_score FROM verdify_grafana_runtime.v_greenhouse_now") == [(79,)]

    on_band(test)


def test_weak_signal_low_memory_and_a_bad_probe_lower_the_equipment_score(on_band):
    async def test(db):
        sql = "SELECT score_pct FROM verdify_grafana_runtime.v_system_health_score WHERE component = 'equipment_health'"
        for age, (row, score) in enumerate(
            [
                ("-90, 10, 'FAULT'", 100 - 25 - 25 - 15),
                ("-60, 50, 'FAULT'", 100 - 15),
                ("-60, 20, 'OK'", 100 - 10),
                ("-60, 10, 'OK'", 100 - 25),
                ("-80, 50, 'OK'", 100 - 10),
                ("-90, 50, 'OK'", 100 - 25),
                ("-60, 50, 'OK'", 100),
            ]
        ):
            await db.add(f"""INSERT INTO diagnostics (ts, wifi_rssi, heap_bytes, probe_health)
                VALUES (now() - interval '1 minute' + {age} * interval '1 second', {row})""")
            assert await db.read(GRAFANA, sql) == [(score,)], row

    on_band(test)


@pytest.mark.parametrize(
    ("column", "bad", "good", "score"),
    [("wifi_rssi", "-80", "-60", 90), ("heap_bytes", "10", "50", 75), ("probe_health", "'FAULT'", "'OK'", 85)],
)
def test_equipment_keeps_each_bad_reading_through_sparse_rows(on_band, column, bad, good, score):
    async def test(db):
        await db.add("""INSERT INTO diagnostics (ts, wifi_rssi, heap_bytes, probe_health)
            VALUES (now() - interval '3 minutes', -60, 50, 'OK')""")
        await db.add(f"""INSERT INTO diagnostics (ts, {column}) VALUES (now() - interval '2 minutes', {bad});
            INSERT INTO diagnostics (ts) VALUES (now() - interval '1 minute')""")
        sql = "SELECT score_pct FROM verdify_grafana_runtime.v_system_health_score WHERE component = 'equipment_health'"
        assert await db.read(GRAFANA, sql) == [(score,)]
        # A new good observation recovers this field even when the next row is sparse.
        await db.add(f"""INSERT INTO diagnostics (ts, {column}) VALUES (now() - interval '30 seconds', {good});
            INSERT INTO diagnostics (ts) VALUES (now())""")
        assert await db.read(GRAFANA, sql) == [(100,)]

    on_band(test)


@pytest.mark.parametrize("missing", ["wifi_rssi", "heap_bytes", "probe_health", "all"])
def test_equipment_is_unavailable_when_any_required_reading_is_too_old(on_band, missing):
    async def test(db):
        await db.add("""INSERT INTO diagnostics (ts, wifi_rssi, heap_bytes, probe_health)
            VALUES (now() - interval '15 minutes 1 second', -60, 50, 'OK'),
                   (now() + interval '1 second', -60, 50, 'OK');
            INSERT INTO climate (ts, temp_avg) VALUES (now(), 65)""")
        values = {"wifi_rssi": "-60", "heap_bytes": "50", "probe_health": "'OK'"}
        for column, value in values.items():
            if missing not in (column, "all"):
                await db.add(f"INSERT INTO diagnostics (ts, {column}) VALUES (now(), {value})")
        sql = "SELECT score_pct, details->'score' FROM verdify_grafana_runtime.v_system_health_score "
        assert await db.read(GRAFANA, sql + "WHERE component = 'equipment_health'") == [(None, "null")]
        # The public composite remains numeric and cannot award the missing equipment's 20 points.
        ((score,),) = await db.read(GRAFANA, "SELECT health_score FROM verdify_grafana_runtime.v_greenhouse_now")
        assert 0 <= score <= 80

    on_band(test)


def test_equipment_without_diagnostics_is_unavailable(on_band):
    async def test(db):
        assert await db.read(
            GRAFANA,
            "SELECT score_pct FROM verdify_grafana_runtime.v_system_health_score WHERE component = 'equipment_health'",
        ) == [(None,)]
        dashboard = json.loads(
            (Path(__file__).resolve().parents[1] / "grafana/dashboards/site-evidence-operations.json").read_text()
        )
        panel = next(panel for panel in dashboard["panels"] if panel["id"] == 18)
        # SET ROLE does not load the login's configured search_path, which Grafana uses.
        await db.add("SET LOCAL search_path = verdify_grafana_runtime, public")
        rows = await db.read(GRAFANA, panel["targets"][0]["rawSql"])
        assert next(row for row in rows if row[0] == "Equipment Health") == (
            "Equipment Health",
            None,
            "Unavailable: missing readings within 15 minutes",
        )

    on_band(test)


def test_equipment_accepts_the_freshness_boundary_and_independent_fields(on_band):
    async def test(db):
        await db.add("""INSERT INTO diagnostics (ts, wifi_rssi, heap_bytes, probe_health) VALUES
            (now() - interval '15 minutes', -80, NULL, NULL),
            (now() - interval '10 minutes', NULL, 20, NULL),
            (now() - interval '5 minutes', NULL, NULL, 'FAULT'),
            (now(), NULL, NULL, NULL)""")
        assert await db.read(
            GRAFANA,
            "SELECT score_pct FROM verdify_grafana_runtime.v_system_health_score WHERE component = 'equipment_health'",
        ) == [(65,)]

    on_band(test)


def test_the_second_heater_without_the_first_is_an_inversion(on_band):
    async def test(db):
        await db.add("""
            INSERT INTO climate (ts, temp_avg) VALUES (now(), 58);
            INSERT INTO equipment_state (ts, equipment, state) VALUES (now() - interval '10 minutes', 'heat1', false),
                (now() - interval '5 minutes', 'heat2', true)""")
        sql = "SELECT heat1_state, duration_s, temp_avg, temp_low FROM fn_heat_staging_inversion()"
        assert await db.read(INGESTOR, sql) == [(False, 300, 58, pytest.approx(60))]
        await db.add("INSERT INTO equipment_state (ts, equipment, state) VALUES (now(), 'heat1', true)")
        assert await db.read(INGESTOR, sql) == []

    on_band(test)


def test_the_tank_is_in_range_from_ph_5_5_to_6_5(on_band):
    async def test(db):
        sql = "SELECT ph, ph_in_range FROM verdify_lab_publisher_runtime.lab_tank"
        for age, (ph, good) in enumerate([(5.4, False), (5.5, True), (6.5, True), (6.6, False)]):
            await db.add(f"""INSERT INTO climate (ts, hydro_ph)
                VALUES (now() - interval '1 hour' + {age} * interval '1 minute', {ph})""")
            assert [(float(value), ok) for value, ok in await db.read(LAB, sql)] == [(ph, good)]

    on_band(test)


def test_a_replayed_quarter_covers_its_last_record_and_one_step_more(on_band):
    async def test(db):
        # A gap of an hour. Format 1 has a record every five minutes, so minutes 0 to 10 cover up to 15. Format 2 has
        # one every minute, so minutes 30 to 44 cover up to 45.
        await db.add(f"""
            INSERT INTO data_gaps (id, start_ts, end_ts, duration_s) VALUES (1, {NOON}, {NOON} + interval '1 hour', 3600);
            INSERT INTO gap_replay_quarters (boot, qseq, first_ts, last_ts, climate_rows, transition_rows, format_version)
                VALUES (1, 1, {NOON}, {NOON} + interval '10 minutes', 3, 0, 1),
                       (1, 2, {NOON} + interval '30 minutes', {NOON} + interval '44 minutes', 15, 0, 2)""")
        rows = await db.read(
            DASHBOARD,
            f"SELECT extract(epoch FROM start_ts - {NOON}) / 60, extract(epoch FROM end_ts - {NOON}) / 60 "
            "FROM v_data_gaps_unreplayed ORDER BY 1",
        )
        assert rows == [(15, 30), (45, 60)]

    on_band(test)


def test_a_mister_that_lowers_the_vpd_has_a_positive_effect(on_band):
    async def test(db):
        await db.add(f"""
            INSERT INTO equipment_state (ts, equipment, state) VALUES ({NOON}, 'mister_south', true),
                ({NOON} + interval '5 minutes', 'mister_south', false);
            INSERT INTO climate (ts, vpd_avg) VALUES ({NOON} - interval '1 minute', 1.5),
                ({NOON} + interval '6 minutes', 1.1)""")
        sql = "SELECT equipment, duration_s, vpd_delta FROM verdify_grafana_runtime.v_mister_effectiveness"
        assert [(name, s, float(delta)) for name, s, delta in await db.read(GRAFANA, sql)] == [
            ("mister_south", 300, 0.4)
        ]

    on_band(test)


def test_chart_history_expires_without_hiding_missing_feedback(on_band):
    async def test(db):
        await db.add("""INSERT INTO climate (ts, temp_avg, dew_point, soil_moisture_south_1, moisture_center)
            VALUES (now() - interval '40 days', 65, 64, 25, 35);
            INSERT INTO equipment_state (ts, equipment, state)
            SELECT now() - age + offset_min * interval '1 minute', 'drip_wall_fert', state
            FROM (VALUES (interval '40 days'), (interval '2 days')) ages(age)
            CROSS JOIN (VALUES (0, true), (6, false)) edges(offset_min, state)""")
        feedback = "SELECT status, last_sample_ts FROM v_irrigation_sensor_feedback_status WHERE zone = 'south'"
        assert await db.read(INGESTOR, feedback) == [("missing", None)]
        await db.add(f"""INSERT INTO climate (ts, temp_avg, dew_point, soil_moisture_south_1)
            VALUES ({NOON}, 73, 66, 25), ({NOON} + interval '10 hours', 63, 58, 20),
                   (now(), NULL, NULL, 20)""")
        assert await db.read(INGESTOR, "SELECT min_margin_f FROM v_dew_point_risk") == [(5,)]
        assert await db.read(GRAFANA, "SELECT dif FROM verdify_grafana_runtime.v_dif") == [(10,)]
        assert await db.read(
            GRAFANA, "SELECT fert_duration_min FROM verdify_grafana_runtime.v_irrigation_fertigation_runs"
        ) == [(6,)]
        assert await db.read(
            INGESTOR, "SELECT status FROM v_irrigation_sensor_feedback_status WHERE signal = 'moisture_center'"
        ) == [("missing",)]
        assert await db.read(
            INGESTOR, "SELECT status FROM v_irrigation_sensor_feedback_status WHERE zone = 'south'"
        ) == [("ok",)]

    on_band(test)


def test_disease_hours_count_flagged_minutes_once_per_hour(on_band):
    async def test(db):
        # A full hour of risk, then alternating flagged and clear minutes.
        # Repeat the first flagged minute and leave the next hour empty.
        await db.add("""
            WITH samples AS (
                SELECT minute, 0 AS seconds FROM generate_series(0, 119) AS minute
                UNION ALL SELECT 60, 30
                UNION ALL SELECT 180, 0
            )
            INSERT INTO climate (ts, temp_avg, rh_avg, vpd_avg)
            SELECT date_trunc('hour', now()) - interval '4 hours'
                   + make_interval(mins => minute, secs => seconds), 70,
                   CASE WHEN minute < 60 OR minute % 2 = 0 THEN 90 ELSE 70 END,
                   CASE WHEN minute < 60 THEN 0.3 ELSE 0.7 END
            FROM samples
        """)
        hours = await db.read(
            GRAFANA,
            "SELECT botrytis_consecutive_hours::float, condensation_consecutive_hours::float "
            "FROM verdify_grafana_runtime.v_disease_risk ORDER BY hour",
        )
        assert hours == [(1, 1), (0.5, 0), (pytest.approx(0.02), 0)]

    on_band(test)
