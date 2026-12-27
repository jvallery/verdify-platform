"""What the dashboard login reads and writes on production's schema.

The login holds exactly the relations, columns, sequences and functions listed here. It reads each of them, writes the
desired state, the activity log, the alerts' handling and the band anchors as the services do, and is refused the
setpoints, the telemetry and every other change. Every write rolls back.
"""

from __future__ import annotations

import asyncio

import asyncpg
import pytest
from campaign_schema import OWNER
from conftest import isolated_mutation_test_dsn

from verdify_services import reads

DUTY = "verdify_dashboard_runtime"
LOGIN = "verdify_dashboard_runtime_login"
OK, DENIED = "ok", "42501"

# Everything the login holds beyond PUBLIC in the public schema. A migration that grants or revokes changes this list.
READS = """
    activity_log alert_log climate crop_band_anchors crop_catalog crop_events crop_occupancy crops
    daily_band_compliance daily_record daily_summary dashboard_session data_gaps desired_state diagnostics
    equipment_state greenhouse_brief harvests irrigation_command irrigation_ledger irrigation_line
    irrigation_push irrigation_slot plan_journal planner_trigger_ledger positions setpoint_changes
    setpoint_clamps setpoint_plan setpoint_snapshot shelf_water_lines shelves soil_moisture_targets system_state
    v_daily_scorecard v_dashboard_energy v_dashboard_gap_replay v_dashboard_relay_day v_dashboard_review
    v_data_gaps_unreplayed v_desired_state_current v_dli_daily v_irrigation_day_coverage v_irrigation_line_state
    v_position_current v_relay_counter_reconciliation_daily v_sensor_staleness v_water_attribution_daily
    v_water_event_attribution v_water_meter_daily v_water_relay_runs water_meter_events
    water_meter_materializer_state weather_forecast zones
""".split()
WRITES = {
    "activity_log": "INSERT",
    "crop_events": "INSERT",
    "crop_occupancy": "INSERT",
    "crops": "INSERT",
    "dashboard_session": "DELETE INSERT",
    "desired_state": "INSERT",
    "greenhouse_brief": "DELETE INSERT",
    "harvests": "INSERT",
    "irrigation_command": "INSERT",
    "irrigation_slot": "DELETE INSERT UPDATE",
}
UPDATES = {
    "alert_log": "acknowledged_at acknowledged_by disposition notes resolution resolved_at resolved_by",
    "crop_band_anchors": "value width_above width_below",
    "crop_occupancy": "during",
    "crops": "cleared_at count end_reason expected_harvest is_active notes position position_id stage updated_at variety zone zone_id",
    "greenhouse_brief": "checked_at outdated_at",
    "irrigation_line": "check_note checked_at checked_by daily_cap_min enabled manual paused_until reason schedule_member source updated_at updated_by vpd_member vpd_reserve_min",
    "soil_moisture_targets": "max_pct min_pct notes reason saturation_pct updated_at updated_by updated_source wilt_pct",
}
COLUMN_READS = {
    "dli_validity_intervals": "availability greenhouse_id operator_validated provenance unavailable_reason valid_from valid_to validity_revision",
    "sensor_registry": "sensor_id trusted",
}
SEQUENCES = """
    activity_log_id_seq crop_events_id_seq crop_occupancy_id_seq crops_id_seq desired_state_id_seq
    harvests_id_seq irrigation_slot_slot_id_seq
""".split()
# Enough rows that each read below takes its populated path. A row per series and anchor for the house
# gives the band functions complete curves.
ROWS = """
INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery');
INSERT INTO public.climate (ts, temp_avg, rh_avg, vpd_avg, flow_gpm, outdoor_temp_f, outdoor_rh_pct, water_total_gal)
VALUES (now() - interval '1 minute', 75, 60, 1.2, 0.05, 60, 30, 100);
INSERT INTO public.diagnostics (ts, firmware_version, uptime_s, heap_bytes, wifi_rssi)
VALUES (now() - interval '1 minute', 'test', 100, 40, -60);
INSERT INTO public.system_state (ts, entity, value) VALUES
    (now() - interval '1 minute', 'ingestor_heartbeat', 'alive'),
    (now() - interval '1 hour', 'greenhouse_state', 'IDLE'),
    (now() - interval '1 minute', 'mode_reason', 'test');
INSERT INTO public.equipment_state (ts, equipment, state) VALUES
    (now() - interval '2 hours', 'fan1', true),
    (now() - interval '1 hour', 'fan1', false),
    (now() - interval '2 hours', 'leak_detected', true);
INSERT INTO public.setpoint_snapshot (ts, parameter, value, zone, band_role) VALUES
    (now() - interval '1 minute', 'band_house_temp_low', 70, 'house', 'temp_low'),
    (now() - interval '1 minute', 'band_house_temp_high', 80, 'house', 'temp_high'),
    (now() - interval '1 minute', 'mister_engage_kpa', 1.4, NULL, NULL),
    (now() - interval '1 minute', 'fog_escalation_kpa', 0.6, NULL, NULL);
INSERT INTO public.alert_log (ts, alert_type, severity, category, sensor_id, message, source, disposition) VALUES
    (now() - interval '2 hours', 'leak_detected', 'critical', 'system', 'water', 'test', 'system', 'open'),
    (now() - interval '2 hours', 'setpoint_delivery_stuck', 'warning', 'system', NULL, 'test', 'system', 'open');
INSERT INTO public.desired_state (param, value, manual, source, actor, created_at)
VALUES ('mister_engage_kpa', 1.5, true, 'dashboard', 'jason', now() - interval '1 hour');
INSERT INTO public.setpoint_clamps (ts, parameter, requested, applied, reason)
VALUES (now() - interval '10 minutes', 'mister_engage_kpa', 1.5, 1.4, 'test');
INSERT INTO public.setpoint_changes (ts, parameter, value, source)
VALUES (now() - interval '10 minutes', 'mister_engage_kpa', 1.4, 'dispatcher');
INSERT INTO public.water_meter_events (ts, event_type, delta_gal, quality_flag)
VALUES (now() - interval '5 minutes', 'delta', 1, 'ok');
INSERT INTO public.crop_band_anchors (crop_type, series, anchor, value, width_below, width_above)
SELECT 'house', series, anchor, 70, 1, 1
  FROM unnest(ARRAY['temp_low', 'temp_target', 'temp_high', 'vpd_low', 'vpd_target', 'vpd_high']) series
 CROSS JOIN unnest(ARRAY['sr', 'sm', 'ss', 'mid']) anchor;
"""
# Each function the login may execute, called as the services call it.
CALLS = {
    "public.fn_band_setpoints(timestamptz)": "SELECT * FROM public.fn_band_setpoints(now())",
    "public.fn_crop_band_value(text,text,timestamptz,text,text,text)": (
        "SELECT public.fn_crop_band_value('house', 'temp_low', now())"
    ),
    "public.fn_current_season()": "SELECT public.fn_current_season()",
    "public.fn_equip_at(text,timestamptz)": "SELECT public.fn_equip_at('fan1', now())",
    "public.fn_irrigation_minutes_daily(date,date)": (
        "SELECT * FROM public.fn_irrigation_minutes_daily(current_date, current_date)"
    ),
    "public.fn_dli_validity(timestamptz,text)": "SELECT * FROM public.fn_dli_validity(now(), 'vallery')",
    "verdify_dashboard_runtime.fn_attest_login()": "SELECT verdify_dashboard_runtime.fn_attest_login()",
    "public.fn_zone_vpd_targets(timestamptz)": "SELECT * FROM public.fn_zone_vpd_targets(now())",
    # Migration 351 makes these formerly PUBLIC helpers explicit for calculation callers.
    "public.fn_solar_altitude(timestamptz)": "SELECT public.fn_solar_altitude(now())",
    "public.fn_solar_phase(timestamptz)": "SELECT public.fn_solar_phase(now())",
    "public.fn_solar_sunrise_hour(timestamptz)": "SELECT public.fn_solar_sunrise_hour(now())",
    "public.fn_solar_sunset_hour(timestamptz)": "SELECT public.fn_solar_sunset_hour(now())",
}


def run(coro):
    return asyncio.run(coro)


async def connect(user: str | None = None):
    dsn = isolated_mutation_test_dsn()
    return await asyncpg.connect(dsn, user=user) if user else await asyncpg.connect(dsn)


async def reach(conn, login: str) -> dict[str, set]:
    """What a login holds beyond PUBLIC's: by relation privilege, column, sequence and function."""
    relations = await conn.fetch(
        """SELECT format('%I.%I', n.nspname, c.relname) AS name, p.privilege
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(privilege)
            WHERE n.nspname IN ('public', 'verdify_dashboard_runtime') AND c.relkind IN ('r','p','v','m','f')
              AND has_table_privilege($1, c.oid, p.privilege) AND NOT has_table_privilege('public', c.oid, p.privilege)""",
        login,
    )
    columns = await conn.fetch(
        """SELECT format('%I.%I', n.nspname, c.relname) AS name, a.attname::text AS column_name, p.privilege
             FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
            WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f') AND a.attnum > 0 AND NOT a.attisdropped
              AND has_column_privilege($1, c.oid, a.attnum, p.privilege)
              AND NOT has_table_privilege($1, c.oid, p.privilege)""",
        login,
    )
    sequences = await conn.fetch(
        """SELECT format('%I.%I', n.nspname, c.relname) AS name, p.privilege
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN unnest(ARRAY['USAGE','SELECT','UPDATE']) p(privilege)
            WHERE n.nspname = 'public'
              AND CASE WHEN c.relkind = 'S' THEN has_sequence_privilege($1, c.oid, p.privilege) ELSE FALSE END""",
        login,
    )
    functions = await conn.fetch(
        """SELECT p.oid::regprocedure::text AS name
             FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname IN ('public', 'verdify_dashboard_runtime')
              AND has_function_privilege($1, p.oid, 'EXECUTE') AND NOT has_function_privilege('public', p.oid, 'EXECUTE')""",
        login,
    )
    return {
        "relations": {(row["name"], row["privilege"]) for row in relations},
        "columns": {(row["name"], row["column_name"], row["privilege"]) for row in columns},
        "sequences": {(row["name"], row["privilege"]) for row in sequences},
        "functions": {row["name"] for row in functions},
    }


async def install() -> None:
    owner = await connect(OWNER)
    try:
        await owner.execute(ROWS)
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def seeded(campaign_dsn):
    run(install())


async def attempts(statements) -> list[str]:
    """Each (sql, *args) as the login, in its own savepoint of one rolled-back transaction: 'ok' or SQLSTATE."""
    conn = await connect(LOGIN)
    outcomes = []
    try:
        outer = conn.transaction()
        await outer.start()
        try:
            for sql, *args in statements:
                try:
                    async with conn.transaction():
                        await conn.execute(sql, *args)
                    outcomes.append(OK)
                except asyncpg.PostgresError as exc:
                    outcomes.append(exc.sqlstate)
        finally:
            await outer.rollback()
    finally:
        await conn.close()
    return outcomes


def test_the_login_reads_each_listed_relation(seeded):
    assert run(attempts([(f"SELECT * FROM public.{name} LIMIT 1",) for name in READS])) == [OK] * len(READS)


def test_the_login_reads_only_the_listed_columns_of_a_relation(seeded):
    for name, columns in COLUMN_READS.items():
        assert run(
            attempts([(f"SELECT {columns.replace(' ', ', ')} FROM public.{name}",), (f"SELECT * FROM public.{name}",)])
        ) == [OK, DENIED], name


def test_the_login_executes_each_listed_function(seeded):
    assert run(attempts([(call,) for call in CALLS.values()])) == [OK] * len(CALLS)


def test_the_band_functions_return_values_through_the_helpers_beneath_them(seeded):
    async def check():
        conn = await connect(LOGIN)
        try:
            band = await conn.fetchrow("SELECT * FROM public.fn_band_setpoints(now())")
            zones = await conn.fetchrow("SELECT * FROM public.fn_zone_vpd_targets(now())")
            season = await conn.fetchval("SELECT public.fn_current_season()")
            equip = await conn.fetchval("SELECT public.fn_equip_at('fan1', now())")
            return band, zones, season, equip
        finally:
            await conn.close()

    band, zones, season, equip = run(check())
    assert band["temp_low"] == pytest.approx(70) and band["vpd_high"] == pytest.approx(70)
    assert zones["vpd_target_center"] == pytest.approx(70)  # orchid has no anchors here: the house curve
    assert season in ("spring", "summer", "fall", "winter")
    assert equip is False  # the newest fan1 row


def test_the_login_inserts_desired_state_and_activity_log_with_their_sequences(seeded):
    async def check():
        conn = await connect(LOGIN)
        transaction = conn.transaction()
        await transaction.start()
        try:
            desired = await conn.fetchrow(
                "INSERT INTO desired_state (greenhouse_id, param, value, manual, source, actor, reason) "
                "VALUES ('vallery', 'vd74', 1.5, true, 'dashboard', 'jason', 'test') RETURNING id, manual"
            )
            activity = await conn.fetchval(
                "INSERT INTO public.activity_log (source, actor, action, target) "
                "VALUES ('dashboard', 'jason', 'setting.write', 'vd74') RETURNING id"
            )
            current = await conn.fetchval("SELECT value FROM v_desired_state_current WHERE param = 'vd74'")
            return desired, activity, current
        finally:
            await transaction.rollback()
            await conn.close()

    desired, activity, current = run(check())
    assert desired["id"] > 0 and desired["manual"] is True and activity > 0 and current == 1.5


@pytest.mark.parametrize("name", ["alert_log", "crop_band_anchors"])
def test_the_login_updates_only_the_listed_columns(seeded, name):
    async def fetch():
        conn = await connect()
        try:
            rows = await conn.fetch(
                "SELECT attname::text FROM pg_attribute WHERE attrelid = $1::regclass AND attnum > 0 "
                "AND NOT attisdropped ORDER BY attnum",
                f"public.{name}",
            )
            row_id = await conn.fetchval(f"SELECT min(id) FROM public.{name}")
            return [row[0] for row in rows], row_id
        finally:
            await conn.close()

    columns, row_id = run(fetch())
    granted = UPDATES[name].split()
    assert set(granted) < set(columns)
    outcomes = run(
        attempts([(f"UPDATE public.{name} SET {column} = {column} WHERE id = $1", row_id) for column in columns])
    )
    assert dict(zip(columns, outcomes, strict=True)) == {c: OK if c in granted else DENIED for c in columns}


def test_ack_resolve_and_a_band_write_run_as_the_services_run_them(seeded):
    """The columns of verdify_services' statements, and the updated_at triggers with no column grant."""

    async def check():
        conn = await connect(LOGIN)
        transaction = conn.transaction()
        await transaction.start()
        try:
            acked = await conn.fetch(
                "UPDATE alert_log SET disposition = 'acknowledged', acknowledged_at = now(), "
                "acknowledged_by = 'jason', notes = coalesce('a note', notes) "
                "WHERE alert_type = 'leak_detected' AND sensor_id IS NOT DISTINCT FROM 'water' "
                "AND resolved_at IS NULL AND disposition = 'open' RETURNING id, updated_at > created_at AS moved"
            )
            resolved = await conn.fetch(
                "UPDATE alert_log SET disposition = 'resolved', resolved_at = now(), resolved_by = 'jason', "
                "resolution = 'a note' WHERE alert_type = 'leak_detected' AND sensor_id IS NOT DISTINCT FROM 'water' "
                "AND resolved_at IS NULL AND disposition <> 'suppressed' RETURNING id"
            )
            anchors = await conn.fetch(
                "UPDATE crop_band_anchors SET value = 71 WHERE series = 'temp_low' AND crop_type = 'house' "
                "RETURNING id, updated_at > created_at AS moved"
            )
            widths = await conn.execute(
                "UPDATE crop_band_anchors SET width_below = 2, width_above = 2 WHERE series = 'temp_low'"
            )
            return acked, resolved, anchors, widths
        finally:
            await transaction.rollback()
            await conn.close()

    acked, resolved, anchors, widths = run(check())
    assert len(acked) == 1 and acked[0]["moved"] and [r["id"] for r in resolved] == [acked[0]["id"]]
    assert len(anchors) == 4 and all(row["moved"] for row in anchors) and widths == "UPDATE 4"


def test_the_login_is_refused_everything_else(seeded):
    statements = {
        "INSERT INTO public.setpoint_changes (ts, parameter, value, source) VALUES (now(), 'x', 1, 'manual')": DENIED,
        "UPDATE public.setpoint_changes SET value = 1": DENIED,
        "DELETE FROM public.setpoint_changes": DENIED,
        "INSERT INTO public.setpoint_plan (ts, parameter, value, plan_id) VALUES (now(), 'x', 1, 'x')": DENIED,
        "UPDATE public.setpoint_plan SET value = 1": DENIED,
        "DELETE FROM public.setpoint_plan": DENIED,
        "SELECT * FROM public.v_greenhouse_now LIMIT 1": DENIED,
        "UPDATE public.desired_state SET value = 1": DENIED,
        "DELETE FROM public.desired_state": DENIED,
        "UPDATE public.activity_log SET reason = 'x'": DENIED,
        "DELETE FROM public.activity_log": DENIED,
        "INSERT INTO public.alert_log (alert_type, message) VALUES ('x', 'x')": DENIED,
        "DELETE FROM public.alert_log": DENIED,
        "INSERT INTO public.crop_band_anchors (crop_type, series, anchor, value) VALUES ('x', 'temp_low', 'sr', 1)": DENIED,
        "DELETE FROM public.crop_band_anchors": DENIED,
        "INSERT INTO public.climate (ts) VALUES (now())": DENIED,
        "INSERT INTO public.equipment_state (ts, equipment, state) VALUES (now(), 'fan1', true)": DENIED,
        "INSERT INTO public.system_state (ts, entity, value) VALUES (now(), 'x', 'x')": DENIED,
        "TRUNCATE public.desired_state": DENIED,
        "SELECT nextval('public.alert_log_id_seq')": DENIED,
        "CREATE TABLE public.vd74_probe (id int)": DENIED,
    }  # fmt: skip
    assert dict(zip(statements, run(attempts([(sql,) for sql in statements])), strict=True)) == statements


def test_the_login_holds_exactly_the_listed_rights(seeded):
    async def held():
        conn = await connect()
        try:
            names = await conn.fetch("SELECT unnest($1::text[])::regprocedure::text AS name", list(CALLS))
            return await reach(conn, LOGIN), {row["name"] for row in names}
        finally:
            await conn.close()

    now, functions = run(held())
    assert now == {
        "relations": {(f"public.{name}", "SELECT") for name in READS}
        | {(f"public.{name}", privilege) for name, listed in WRITES.items() for privilege in listed.split()},
        "columns": {
            (f"public.{name}", column, privilege)
            for privilege, columns in (("UPDATE", UPDATES), ("SELECT", COLUMN_READS))
            for name, listed in columns.items()
            for column in listed.split()
        },
        "sequences": {(f"public.{name}", "USAGE") for name in SEQUENCES},
        "functions": functions,
    }


def test_the_login_still_attests(seeded):
    async def check():
        conn = await connect(LOGIN)
        try:
            return await conn.fetchval(f"SELECT {DUTY}.fn_attest_login()")
        finally:
            await conn.close()

    assert run(check()) is True


def test_the_operator_api_reads_run_as_the_login(seeded):
    """/v1/now and /v1/equipment."""

    async def check():
        conn = await connect(LOGIN)
        try:
            return await reads.now(conn), await reads.equipment(conn)
        finally:
            await conn.close()

    now, equipment = run(check())
    assert now.indoor.temp_f.value == 75 and now.writer.last_at is not None and now.freshness.ingestor.age_s is not None
    assert now.alerts.critical >= 1 and now.leak.active is True and now.leak.alert_id is not None
    assert any(item.equipment == "fan1" and item.state == "off" for item in equipment.items)
