"""The settings, history, alerts and activity reads on production's schema, as the logins that run them.

The MCP tools call the same functions as the dashboard, so the shared reads run as the MCP's login; the Now read and the
clamp run as the dashboard's. A write goes through verdify_services as the login of the service that would make it.
Every age is measured from the server's now(), so each fixture is placed relative to it.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path

import campaign_schema as campaign
import jsonschema
import pytest
import yaml
from conftest import isolated_mutation_test_dsn

from verdify_schemas.setting_help import band_in_force_sources, setting_label
from verdify_schemas.tunable_registry import REGISTRY
from verdify_services import alerts, reads, settings
from verdify_services.actor import Actor

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = yaml.safe_load((ROOT / "docs/design/dashboard/openapi/dashboard-api.v1.yaml").read_text())
MCP = "verdify_mcp_runtime_login"
DASHBOARD = "verdify_dashboard_runtime_login"

S = timedelta(seconds=1)
MIN = timedelta(minutes=1)
H = timedelta(hours=1)
D = timedelta(days=1)
STEWARD = Actor.agent("steward")
OTHER_AGENT = Actor.agent("pathfinder")
PERSON = Actor.person("jason", "operator")


def scenario(dsn, body):
    """Run ``body(conn, t0)`` as the owner on emptied tables; ``t0`` is the server's now() before the fixture."""

    async def run():
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        try:
            await campaign.empty(conn)
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            await body(conn, await conn.fetchval("SELECT now()"))
        finally:
            await conn.close()

    asyncio.run(run())


async def as_login(login, call, *args, **kwargs):
    """``call`` on a connection of a service's own login, with production's grants."""
    conn = await asyncpg.connect(isolated_mutation_test_dsn(), user=login)
    try:
        return await call(conn, *args, **kwargs)
    finally:
        await conn.close()


def openapi_errors(schema: dict, instance) -> list[str]:
    validator = jsonschema.Draft202012Validator({**schema, "components": OPENAPI["components"]})
    return [f"{list(error.absolute_path)}: {error.message}" for error in validator.iter_errors(instance)]


def response_schema(path: str) -> dict:
    return OPENAPI["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]


# ── fixture rows ────────────────────────────────────────────────────────────


async def reporting_now(conn, t0):
    await conn.execute("INSERT INTO system_state (ts, entity, value) VALUES ($1, 'ingestor_heartbeat', 'alive')", t0)
    await conn.execute("INSERT INTO climate (ts, temp_avg, vpd_avg) VALUES ($1, 79.0, 1.0)", t0 - 20 * S)


async def snapshot(conn, ts, parameter, value, zone=None, band_role=None):
    await conn.execute(
        "INSERT INTO setpoint_snapshot (ts, parameter, value, zone, band_role, target_value) "
        "VALUES ($1, $2, $3, $4, $5, $6)",
        ts,
        parameter,
        value,
        zone,
        band_role,
        value if band_role else None,
    )


async def full_plan(conn, plan_id, created, *, status, rows, active, journal_after=timedelta(0)):
    """A set_plan plan: its plan_journal row and its waypoints (set_plan deactivates the older plans' rows)."""
    await conn.execute(
        "INSERT INTO plan_journal (plan_id, created_at, valid_from, expires_at, lifecycle_status) "
        "VALUES ($1, $2, $2, $3, $4)",
        plan_id,
        created + journal_after,
        created + 3 * D,
        status,
    )
    await waypoints(conn, plan_id, created, rows, active=active)


async def waypoints(conn, plan_id, created, rows, *, source="iris", active=True):
    await conn.executemany(
        "INSERT INTO setpoint_plan (ts, parameter, value, plan_id, source, created_at, is_active, expires_at) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
        [(ts, parameter, value, plan_id, source, created, active, created + 3 * D) for ts, parameter, value in rows],
    )


async def alert(conn, ts, alert_type, sensor_id, *, severity="warning", disposition="open", details=None):
    return await conn.fetchval(
        "INSERT INTO alert_log (ts, alert_type, severity, category, sensor_id, message, disposition, details, "
        "acknowledged_at) VALUES ($1, $2, $3, 'sensor', $4, $5, $6, $7::jsonb, $8) RETURNING id",
        ts,
        alert_type,
        severity,
        sensor_id,
        f"{alert_type} {sensor_id}",
        disposition,
        json.dumps(details) if details is not None else None,
        ts if disposition == "acknowledged" else None,
    )


# ── API-09: every registry row, then the Band in force ──────────────────────


def test_api09_lists_every_registry_row_with_its_label_and_unit_and_the_band_in_force(campaign_dsn):
    async def body(conn, t0):
        await reporting_now(conn, t0)
        newest = {}
        for index, (zone, role) in enumerate((zone, role) for zone in reads.BAND_ZONES for role in reads.BAND_ROLES):
            value = round((80.0 if role.startswith("temp") else 1.0) + index / 100, 3)
            await snapshot(conn, t0 - 70 * MIN, f"band_{zone}_{role}", value - 5, zone, role)  # outside the hour
            if (zone, role) != ("east", "vpd_target"):  # one role the dispatcher did not write this hour
                await snapshot(conn, t0 - 3 * MIN, f"band_{zone}_{role}", value, zone, role)
                newest[(zone, role)] = value
        await snapshot(conn, t0 - 1 * MIN, "temp_low", 40.0)  # the legacy wide limit is a registry row

        result = await as_login(MCP, reads.settings_rows)
        assert openapi_errors(response_schema("/v1/settings"), result.model_dump(mode="json")) == []
        registry = [item for item in result.items if item.group != "band_in_force"]
        # Every REGISTRY row, in order, by control_class: a missing row fails here.
        assert [(item.param, item.control_class) for item in registry] == [
            (name, spec.control_class) for name, spec in REGISTRY.items()
        ]
        for item in registry:
            spec = REGISTRY[item.param]
            # The served label is the help label where the registry label is the raw param name.
            assert (item.label, item.unit) == (setting_label(item.param), spec.unit), item.param
            assert item.help is not None, item.param
        rows = {item.param: item for item in result.items}
        assert (rows["mister_hysteresis_kpa"].label, rows["mister_hysteresis_kpa"].unit) == ("Mister Hysteresis", "kPa")
        legacy = rows["temp_low"]
        assert (legacy.group, legacy.writable, legacy.readback.value) == ("read_only", False, 40.0)

        band = [item for item in result.items if item.group == "band_in_force"]
        assert [item.param for item in band] == [
            f"band_{zone}_{role}" for zone in ("house", "center", "south", "west", "east") for role in reads.BAND_ROLES
        ]
        for item in band:
            zone, role = item.param.removeprefix("band_").split("_", 1)
            assert (item.control_class, item.kind, item.writable, item.read_only_reason) == (
                "crop_band",
                "numeric",
                False,
                "derived by the dispatcher from the crop band anchors",
            )
            assert (item.read_only_kind, item.source_params) == (
                "band_in_force",
                list(band_in_force_sources(zone, role)),
            )
            assert item.unit == ("°F" if role.startswith("temp") else "kPa")
            assert (item.readback_via, item.desired, item.applied_from, item.state) == (
                "none",
                None,
                "band",
                "no_readback",
            )
            if (zone, role) in newest:
                assert (item.readback.value, item.readback.observed_at) == (newest[(zone, role)], t0 - 3 * MIN)
        assert (rows["band_house_temp_low"].label, rows["band_west_vpd_high"].label) == (
            "House temp low",
            "West VPD high",
        )
        missing = rows["band_east_vpd_target"].readback
        assert (missing.value, missing.observed_at, missing.reason) == (None, None, reads.NO_BAND_ROW)
        assert result.server_time >= t0

    scenario(campaign_dsn, body)


def test_a_plan_in_force_is_never_shown_or_applied_since_climate_refactor_4_2(campaign_dsn):
    async def body(conn, t0):
        await reporting_now(conn, t0)
        written = t0 - 2 * H
        await full_plan(
            conn,
            "iris-vd55-48",
            written,
            status="effective",
            rows=[(written, "outdoor_staleness_max_s", 648.75), (t0 + 3 * H, "outdoor_staleness_max_s", 660.0)],
            active=True,
        )
        await waypoints(
            conn,
            "preemptive-vd55",
            t0 - 10 * MIN,
            [(t0 - 10 * MIN, "sw_gl_main_solar_phasing", 1.0)],
            source="preemptive",
        )
        await snapshot(conn, t0 - 1 * MIN, "outdoor_staleness_max_s", 648.75)

        rows = {item.param: item for item in (await as_login(MCP, reads.settings_rows)).items}
        delay = rows["outdoor_staleness_max_s"]
        # The plan rows stay, but no plan applies: no plan block (release C), and the source is never plan.
        assert delay.desired is None and delay.applied_from != "plan" and "plan" not in delay.model_dump()
        assert rows["sw_gl_main_solar_phasing"].applied_from != "plan"

    scenario(campaign_dsn, body)


# ── API-14 and API-02: merged repeats and the one count ─────────────────────


def test_thirty_soil_sensor_offline_repeats_return_one_row_counted_thirty(campaign_dsn):
    async def body(conn, t0):
        ids = [
            await alert(conn, t0 - (40 - minute) * MIN, "soil_sensor_offline", "soil.west_1") for minute in range(30)
        ]
        await alert(
            conn,
            t0 - 3 * D,
            "soil_sensor_offline",
            "soil.south_1",
            details={"count": 30, "last_seen_at": (t0 - 5 * MIN).isoformat()},
        )

        page = await as_login(MCP, alerts.list, "open", 50, None)
        assert openapi_errors(response_schema("/v1/alerts"), page.model_dump(mode="json")) == []
        assert len(page.items) == 2 and page.next_cursor is None
        rows = sorted(page.items, key=lambda item: item.first_seen_at)
        south, west = rows
        assert (west.id, west.count, west.first_seen_at, west.last_seen_at) == (
            ids[0],
            30,
            t0 - 40 * MIN,
            t0 - 11 * MIN,
        )
        assert (south.count, south.last_seen_at, south.status, south.details["count"]) == (30, t0 - 5 * MIN, "open", 30)

    scenario(campaign_dsn, body)


def test_api02_counts_exactly_the_open_rows_api14_returns(campaign_dsn):
    async def body(conn, t0):
        await reporting_now(conn, t0)
        for minutes in (30, 20, 10):  # three open repeats of one relay
            await alert(conn, t0 - minutes * MIN, "relay_stuck", "equipment.fan2", severity="critical")
        await alert(conn, t0 - 15 * MIN, "sensor_offline", "climate.rh_south", disposition="acknowledged")

        page = await as_login(MCP, alerts.list, "open", 50, None)
        now = await as_login(DASHBOARD, reads.now)
        open_rows = [item for item in page.items if item.status == "open"]
        assert len(page.items) == 2 and [item.count for item in open_rows] == [3]
        assert now.alerts.open == len(open_rows) == 1
        assert (now.alerts.critical, now.alerts.warning, now.alerts.info) == (1, 0, 0)
        assert now.alerts == await as_login(MCP, alerts.open_count)

    scenario(campaign_dsn, body)


# ── API-17: the activity log, filtered, paged and with readback outcomes ────


def test_activity_by_agent_steward_is_that_agent_only_newest_first_and_paged(campaign_dsn):
    async def body(conn, t0):
        await reporting_now(conn, t0)
        # Climate refactor 4.2: an agent writes and releases only the operator switches.
        first = (
            await as_login(MCP, settings.write, STEWARD, "sw_occupancy_inhibit", 0, False, "people in", None)
        ).value
        await snapshot(conn, await conn.fetchval("SELECT now()"), "sw_occupancy_inhibit", 0)  # confirms the first
        await as_login(DASHBOARD, settings.write, PERSON, "sw_gl_main_out_of_service", 1, True, None, None)
        await as_login(MCP, settings.write, OTHER_AGENT, "sw_gl_grow_out_of_service", 0, False, None, None)
        second = (
            await as_login(MCP, settings.write, STEWARD, "sw_occupancy_inhibit", 1, False, "people out", None)
        ).value
        await as_login(MCP, settings.release, STEWARD, "sw_gl_main_out_of_service", "back to auto", None)

        async def pages(**filters):
            out, cursor = [], None
            while True:
                page = await as_login(MCP, reads.activity_page, limit=2, cursor=cursor, **filters)
                assert openapi_errors(response_schema("/v1/activity"), page.model_dump(mode="json")) == []
                out.append(page.items)
                cursor = page.next_cursor
                if cursor is None:
                    return out

        steward = await pages(source="agent:steward")
        assert [len(items) for items in steward] == [2, 1]
        rows = [entry for items in steward for entry in items]
        assert {(entry.actor.source, entry.actor.name) for entry in rows} == {("agent:steward", "steward")}
        assert [entry.action for entry in rows] == ["setting.release", "setting.write", "setting.write"]
        assert [(entry.ts, entry.id) for entry in rows] == sorted(((e.ts, e.id) for e in rows), reverse=True)
        release, newest, oldest = rows
        assert (release.state, release.confirmed_at) == ("released", None)
        assert (newest.detail["desired_id"], newest.state, newest.confirmed_at) == (second.id, "requested", None)
        assert (oldest.detail["desired_id"], oldest.state) == (first.id, "confirmed")
        assert oldest.confirmed_at is not None and oldest.confirmed_at >= first.created_at

        agents = [entry for items in await pages(source="agent") for entry in items]
        assert {entry.actor.source for entry in agents} == {"agent:steward", "agent:pathfinder"} and len(agents) == 4
        everyone = await as_login(MCP, reads.activity_page, action="setting.", target="sw_gl_main_out_of_service")
        assert [(entry.actor.source, entry.action) for entry in everyone.items] == [
            ("agent:steward", "setting.release"),
            ("dashboard", "setting.write"),
        ]
        # The person's manual write was released after it: an older row reads released or (not) confirmed.
        assert everyone.items[1].state == "not_confirmed"

    scenario(campaign_dsn, body)


# ── API-12: desired rows and readbacks; the MCP history adds the plan values ─


def test_api12_marks_forecast_rule_superseded_and_overridden_waypoints(campaign_dsn):
    param = "mister_hysteresis_kpa"  # release 4 (#1633): a kPa setting that remains

    async def body(conn, t0):
        await reporting_now(conn, t0)
        plan_a, plan_b = t0 - 8 * H, t0 - 5 * H
        rows_a = [(t0 - 8 * H, param, 0.14), (t0 - 6 * H, param, 0.145), (t0 + 1 * H, param, 0.15)]
        rows_a.append((t0 + 3 * H, param, 0.149))
        await full_plan(conn, "iris-vd55-a", plan_a, status="superseded", rows=rows_a, active=False)
        rows_b = [(t0 - 5 * H, param, 0.16), (t0 + 3 * H, param, 0.165)]
        await full_plan(conn, "iris-vd55-b", plan_b, status="effective", rows=rows_b, active=True)
        await waypoints(conn, "preemptive-vd55", t0 - 1 * H, [(t0 - 1 * H, param, 0.17)], source="preemptive")
        await waypoints(conn, "operator-vd55", t0 - 7 * H, [(t0 - 7 * H, param, 9.0)], source="operator")
        [desired_id] = await conn.fetch(
            "INSERT INTO desired_state (param, value, manual, source, actor, created_at) "
            "VALUES ($1, 0.155, false, 'agent:steward', 'steward', $2) RETURNING id",
            param,
            t0 - 2 * H,
        )
        await snapshot(conn, t0 - 3 * H, param, 0.16)
        await snapshot(conn, t0 - 90 * MIN, param, 0.155)

        served = await as_login(MCP, reads.setting_history, param, t0 - 10 * H, t0 + 6 * H)
        body_json = served.model_dump(mode="json")
        assert openapi_errors({"$ref": "#/components/schemas/SettingHistory"}, body_json) == []
        assert "from" in body_json and "from_" not in body_json and "plan" not in body_json  # release C
        history = await as_login(MCP, reads.setting_history_with_plan, param, t0 - 10 * H, t0 + 6 * H)
        assert (history.unit, history.min, history.max) == ("kPa", 0.05, 0.5)
        assert [(point.at, point.value, point.source, point.effective) for point in history.plan] == [
            (t0 - 8 * H, 0.14, "iris", True),
            (t0 - 6 * H, 0.145, "iris", True),
            (t0 - 5 * H, 0.16, "iris", True),
            (t0 - 1 * H, 0.17, "preemptive", True),  # the forecast rule, written after the desired row
            (t0 + 1 * H, 0.15, "iris", False),  # plan A was superseded by plan B (written t0 - 5 h)
            (t0 + 3 * H, 0.165, "iris", False),  # plan B's own row, after the newer non-manual desired row
        ]
        assert [(row.id, row.value, row.manual) for row in history.desired] == [(desired_id["id"], 0.155, False)]
        assert [(point.at, point.value) for point in history.readback] == [(t0 - 3 * H, 0.16), (t0 - 90 * MIN, 0.155)]

        with pytest.raises(Exception) as unknown:
            await as_login(MCP, reads.setting_history, "band_house_temp_low", t0 - 1 * H, t0)
        assert unknown.value.problem.code == "not_found"

    scenario(campaign_dsn, body)


def test_api12_a_plan_is_never_superseded_by_its_own_journal_row(campaign_dsn):
    """60 plans up to 2026-04-28 wrote their journal row after their waypoints, at most 54 s later."""
    param = "mister_hysteresis_kpa"  # release 4 (#1633): a kPa setting that remains

    async def body(conn, t0):
        await reporting_now(conn, t0)
        written = t0 - 4 * H
        rows = [(written, param, 0.14), (t0 - 1 * H, param, 0.145), (t0 + 1 * H, param, 0.15)]
        await full_plan(conn, "iris-vd55-late", written, status="effective", rows=rows, active=True, journal_after=S)

        history = await as_login(MCP, reads.setting_history_with_plan, param, t0 - 6 * H, t0 + 6 * H)
        assert [(point.value, point.effective) for point in history.plan] == [(0.14, True), (0.145, True), (0.15, True)]

    scenario(campaign_dsn, body)


# ── a clamp reads not_confirmed with its reason (release C retired held) ────


def test_a_clamped_setting_reads_not_confirmed_with_the_clamp_as_its_reason(campaign_dsn):
    async def body(conn, t0):
        await reporting_now(conn, t0)
        held = (
            await as_login(DASHBOARD, settings.write, PERSON, "site_pressure_hpa", 845, True, "clamp test", None)
        ).value
        await conn.execute(
            "INSERT INTO setpoint_clamps (ts, parameter, requested, applied, reason) "
            "VALUES (now(), 'site_pressure_hpa', 845, 840, 'campaign_guard')"
        )
        await snapshot(conn, await conn.fetchval("SELECT now()"), "site_pressure_hpa", 840.0)

        rows = {item.param: item for item in (await as_login(DASHBOARD, reads.settings_rows)).items}
        row = rows["site_pressure_hpa"]
        assert (row.applied_from, row.desired.id, row.desired.state) == ("manual", held.id, "not_confirmed")
        assert row.desired.state_reason.code == "clamped" and row.desired.state_reason.applied_value == 840.0

    scenario(campaign_dsn, body)
