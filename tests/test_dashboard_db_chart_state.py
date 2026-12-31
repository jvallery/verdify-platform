"""Exercise the chart projection through its views and directly callable readers."""

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from test_dashboard_db_settings_reads import scenario

asyncpg = pytest.importorskip("asyncpg")
CHART = "verdify_grafana_runtime"
LOGIN = CHART + "_login"
LIGHTING = Path(__file__).resolve().parents[1] / "grafana/provisioning/dashboards/json/lighting.json"
# The rows without occupancy that the scenario writes: each of these sources must show them, or its check saw nothing.
VISIBLE_ROWS = {
    "alert_log": 1,
    "climate_action_log": 2,
    "equipment_state": 2,
    "maintenance_log": 1,
    "sensor_registry": 1,
    "setpoint_changes": 2,
    "setpoint_snapshot": 2,
    "system_state": 2,
    "v_setpoint_velocity": 1,
    "fn_read_v_setpoint_velocity()": 1,
    "v_lighting_traceability_now": 1,
    "fn_read_v_lighting_traceability_now()": 1,
}


async def check_chart_readers(chart):
    relations = await chart.fetch(
        "SELECT relname FROM pg_class WHERE relnamespace=$1::regnamespace AND has_any_column_privilege(oid,'SELECT')",
        CHART,
    )
    functions = await chart.fetch(
        "SELECT proname FROM pg_proc WHERE pronamespace=$1::regnamespace AND has_function_privilege(oid,'EXECUTE')",
        CHART,
    )
    arguments = {
        "fn_band_timeline": "now()-interval '1 hour', now()",
        "fn_lighting_timeline": "now()-interval '1 hour', now()",
        "fn_runtime_power_30m": "now()-interval '1 hour', now()",
        "fn_forecast_correction": "'temp_f'",
    }
    sources = [name for (name,) in relations]
    sources.extend(f"{name}({arguments.get(name, '')})" for (name,) in functions)
    assert VISIBLE_ROWS.keys() <= set(sources)
    for source in sources:
        rows, leaks = await chart.fetchrow(
            rf"""SELECT count(*), count(*) FILTER (WHERE r::text ~* 'occup|\mocc\M|fixture_reason')
            FROM {CHART}.{source} r"""
        )
        assert leaks == 0, source
        assert rows >= VISIBLE_ROWS.get(source, 0), source
    for source in ("v_lighting_traceability_now", "fn_read_v_lighting_traceability_now()"):
        rows = await chart.fetch(
            f"SELECT occupancy_active, occupancy_lux_demand, expected_on, firmware_reason FROM {source}"
        )
        assert rows and all(value is None for row in rows for value in row)


async def check_lighting(chart):
    for panel in json.loads(LIGHTING.read_text())["panels"]:
        for target in panel.get("targets", []):
            sql = target["rawSql"].replace("$__time(ts)", 'ts AS "time"')
            sql = sql.replace("$__timeFrom()", "(now()-interval '1 day')").replace("$__timeTo()", "now()")
            sql = re.sub(
                r"\$__timeFilter\((.*?)\)(?= AND | ORDER |\n|$)", r"\1 BETWEEN now()-interval '1 day' AND now()", sql
            )
            await chart.fetch(sql)


def test_chart_state_projection(campaign_dsn):
    async def body(owner, now):
        for ts in (now - timedelta(days=45), now):
            await owner.executemany(
                "INSERT INTO system_state(ts, entity, value) VALUES ($1,$2,$3)",
                [
                    (ts, key, value)
                    for key, value in {
                        "occupancy": "occupied",
                        "occupancy_until": (now + timedelta(hours=1)).isoformat(),
                        "occupancy_last_detected": ts.isoformat(),
                        "overrides_active": "fog_gate_rh,occupancy_blocks_equipment",
                        "gl_main_reason": "fixture_reason",
                        "gl_grow_reason": "occupancy_lux_low",
                        "gl_light_source": "indoor",
                        "fog_block_reason": "occupancy",
                        "irr_events": "occ",
                        "vent_mist_assist_status": "occupancy",
                    }.items()
                ],
            )
            await owner.execute(
                "INSERT INTO equipment_state(ts,equipment,state) VALUES ($1,'occupancy',true), ($1,'heat1',false)", ts
            )
            for name in ("setpoint_changes", "setpoint_snapshot"):
                await owner.execute(
                    f"INSERT INTO {name}(ts,parameter,value) VALUES ($1,'sw_occupancy_inhibit',1), ($1,'temp_low',60)",
                    ts,
                )
            await owner.execute(
                """INSERT INTO climate_action_log(ts,climate_action,priority_axis,moisture_assist_state,
                wet_assist_block_reason,fog_block_reason,source_system_state,candidate_summary,relay_truth)
                VALUES ($1,'IDLE','temp','blocked','occupancy','fixture_reason',
                '{"fog_block_reason":"occupancy"}','occupancy',$2)""",
                ts,
                json.dumps(
                    {
                        "occupancy": True,
                        "fan1": True,
                        "fan2": False,
                        "fog": True,
                        "mister_south": False,
                        "mister_west": True,
                        "mister_center": False,
                    }
                ),
            )
        await owner.execute("""INSERT INTO alert_log(alert_type,message,details)
            VALUES ('sensor_offline','occupancy',NULL), ('test','test','{"tag":"occupancy"}')""")
        await owner.execute("""INSERT INTO sensor_registry(sensor_id,type,source_table,expected_interval_s)
            VALUES ('occupancy','binary','equipment_state',30), ('heat1','binary','equipment_state',30)""")
        await owner.execute("INSERT INTO maintenance_log(equipment) VALUES ('occupancy'), ('heat1')")
        assert await owner.fetchval("SELECT occupancy_active FROM v_lighting_traceability_now WHERE light_key='main'")
        assert (
            await owner.fetchval("SELECT firmware_reason FROM v_lighting_traceability_now WHERE light_key='main'")
            == "fixture_reason"
        )
        chart = await asyncpg.connect(campaign_dsn, user=LOGIN)
        try:
            await check_chart_readers(chart)
            assert await chart.fetchval("SELECT count(*) FROM alert_log WHERE details IS NULL") == 1
            assert await chart.fetchval("SELECT count(*) FROM system_state") == 2
            assert await chart.fetchval(
                "SELECT bool_and(entity='gl_light_source' AND value='indoor') FROM system_state"
            )
            assert (
                await chart.fetchval("""SELECT count(*) FROM climate_action_log WHERE moisture_assist_state='inactive'
                AND wet_assist_block_reason IS NULL AND fog_block_reason IS NULL AND source_system_state IS NULL""")
                == 2
            )
            for name in (
                "system_state",
                "equipment_state",
                "setpoint_changes",
                "setpoint_snapshot",
                "v_setpoint_velocity",
                "climate_action_log",
                "v_lighting_minutes_status_now",
                "v_lighting_traceability_now",
                "alert_log",
                "sensor_registry",
                "maintenance_log",
                "plan_journal",
                "mv_equipment_runtime_daily",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await chart.fetch(f"SELECT * FROM public.{name} LIMIT 1")
            action = json.loads((LIGHTING.parents[3] / "dashboards/site-evidence-operations.json").read_text())
            query = next(
                t["rawSql"]
                for panel in action["panels"]
                for t in panel.get("targets", [])
                if "relay_truth" in t["rawSql"]
            ).replace("$__timeFilter(ts)", "true")
            rows = await chart.fetch(query)
            assert len(rows) == 2
            assert rows == await owner.fetch(query)
            assert [rows[0][name] for name in ("Fan1", "Fan2", "Fog", "Mist S", "Mist W", "Mist C")] == [
                "true",
                "false",
                "true",
                "false",
                "true",
                "false",
            ]
            await check_lighting(chart)
        finally:
            await chart.close()
        for role in ("api", "ingestor", "mcp", "dashboard"):
            reader = await asyncpg.connect(campaign_dsn, user=f"verdify_{role}_runtime_login")
            try:
                assert (
                    await reader.fetchval(
                        "SELECT count(*) FROM public.system_state WHERE entity='occupancy' AND value='occupied'"
                    )
                    == 2
                )
                if role != "dashboard":
                    assert (
                        await reader.fetchval(
                            "SELECT count(*) FROM public.climate_action_log WHERE wet_assist_block_reason='occupancy'"
                        )
                        == 2
                    )
            finally:
                await reader.close()

    scenario(campaign_dsn, body)


def test_sparse_diagnostics_preserve_stale_tiles_and_fault_marks(campaign_dsn):
    def panel(dashboard, number):
        path = LIGHTING.parents[3] / "dashboards" / f"site-{dashboard}.json"
        return next(p for p in json.loads(path.read_text())["panels"] if p["id"] == number)

    async def body(owner, now):
        reasons = ["Task WDT", "Interrupt WDT", "Other WDT", "Guru/Panic", "Brown-out"]
        for i, reason in enumerate(reasons):
            # Each boot has two uptime samples. Its reason arrives separately.
            ts = now - timedelta(minutes=50 - 8 * i)
            await owner.execute(
                """INSERT INTO diagnostics (ts, uptime_s, reset_reason) VALUES
                ($1::timestamptz, 10, NULL), ($1 + interval '1 second', NULL, $2),
                ($1 + interval '1 minute', 70, $2)""",
                ts,
                reason,
            )
        await owner.execute(
            """INSERT INTO diagnostics (ts, wifi_rssi, heap_bytes) VALUES
            (now() - interval '10 minutes', -55, 88), (now(), NULL, NULL)"""
        )
        chart = await asyncpg.connect(campaign_dsn, user=LOGIN)
        try:
            for number in (10, 11, 12):
                tile = panel("climate-controller", number)
                row = await chart.fetchrow(tile["targets"][0]["rawSql"])
                mapping = tile["fieldConfig"]["defaults"]["mappings"][0]["options"]
                assert mapping[str(int(row[1]))]["text"] == "STALE"
            sql = panel("evidence-operations", 17)["targets"][0]["rawSql"]
            start = "(now() - interval '1 hour')"
            sql = sql.replace("$__timeFilter(ts)", f"ts BETWEEN {start} AND now()").replace("$__timeFrom()", start)
            rows = await chart.fetch(sql)
            assert [[r for r in reasons if row[r]] for row in rows] == [[r] for r in reasons]
        finally:
            await chart.close()

    scenario(campaign_dsn, body)
