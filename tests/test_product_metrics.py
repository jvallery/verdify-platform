"""Package 6 (contracts/metrics-coverage.md, RULINGS V1 to V5): the operator API's product metrics.

One exposure point: a background timer refreshes fixed query groups into a cache and ``/metrics`` renders the cache.
These tests hold the contract: labels come from fixed lists (unknown -> ``other``) so cardinality is bounded; a slow
or failed group drops only its own series and shows its age; a scrape never queries; the lifetime counters never
count a controller restart's step back; the release pins come from the mounted file.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
if str(API) not in sys.path:
    sys.path.insert(0, str(API))

import operator_api  # noqa: E402
import product_metrics as pm  # noqa: E402

from verdify_schemas.telemetry import INGESTOR_REJECTED_TABLES, IngestorCounters  # noqa: E402

SETTINGS = operator_api.Settings(
    token="operator-api-test-token-not-a-secret-0001",  # noqa: S106
    db_host="verdify-db",
    db_name="verdify",
    db_user=operator_api.DASHBOARD_LOGIN,
    db_password="dashboard-login-test-password",  # noqa: S106
    source_revision="0123456789abcdef0123456789abcdef01234567",
)

DIAG = {
    "age_s": 12.0,
    "heap_bytes": 67.8359375,
    "heap_min_free_kb": 8.47265625,
    "heap_largest_free_block_kb": 36.0,
    "wifi_rssi": -53.0,
    "uptime_s": 804193.1875,
    "reset_reason": "Software reset",
    "firmware_version": "2026.11.7.0133.9517acb6",
    "sntp_valid": 1,
    "sntp_miss_count": 0,
    "last_sntp_sync_age_s": 30,
    "active_probe_count": 6,
    "band_source": "onchip_curve",
}
LAW = '{"v":1,"l":5,"o":1028,"dr":"not_drier","e":2.345,"lim":3.5,"br":0,"b":[60.0,78.0,0.6,1.2]}'
STATE_ROWS = [
    {"entity": "greenhouse_state", "age_s": 30.0, "value": "DEHUM_VENT"},
    {"entity": "outdoor_source", "age_s": 40.0, "value": "station"},
    {"entity": "climate_law_state", "age_s": 20.0, "value": LAW},
    {
        "entity": "relay_counters",
        "age_s": 50.0,
        "value": '{"v":1,"h1":100,"h2":50,"f1":10,"f2":5,"fg":7,"vt":9,"f1s":3600,"f2s":60}',
    },
    {"entity": "climate_drying_meter", "age_s": 70.0, "value": '{"v":1,"s":10,"g":20,"wh":30,"rw":40}'},
    {
        "entity": "ingestor_counters",
        "age_s": 15.0,
        "value": IngestorCounters(rc=2, pr=1, rj={"climate": 3}, fw="2026.11.7.0133.9517acb6").compact(),
    },
    {"entity": "ingestor_heartbeat", "age_s": 15.0, "value": "alive"},
]


def lines(text: str) -> dict[str, float]:
    return {
        line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1])
        for line in text.splitlines()
        if line and not line.startswith("#")
    }


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Conn:
    """Answers every statement of every group from fixed rows; ``fail`` and ``slow`` name statements to break."""

    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    async def _maybe(self, sql: str) -> None:
        self.pool.queries.append(sql)
        if sql in self.pool.fail:
            raise OSError("boom")
        if sql in self.pool.slow:
            await asyncio.sleep(10)

    async def execute(self, sql, *args):
        assert sql in (operator_api.SETUP_SQL, pm.STATEMENT_TIMEOUT_SQL)
        return "SET"

    async def fetchval(self, sql, *args):
        if sql == operator_api.ATTEST_SQL:
            return True
        await self._maybe(sql)
        if sql == pm.UNREPLAYED_SQL:
            return 2  # 2026-11-17: gaps 424 and 425, with an empty gap_replay_quarters ledger
        if sql == pm.FROZEN_ROWS_SQL:
            start, end = args
            assert end - start == pm.FROZEN_WINDOW
            return 0
        assert sql == pm.OLDEST_UNCONFIRMED_SQL
        return 125.0

    async def fetchrow(self, sql, *args):
        await self._maybe(sql)
        if sql == pm.CONTROLLER_SQL:
            return DIAG
        if sql == pm.HOUSE_SQL:
            return {"age_s": 30.0, "temp_avg": 70.5, "vpd_avg": 0.9, "rh_avg": 65.0}
        if sql == pm.PROBES_SQL:
            return {probe: (None if probe == "rh_case" else 45.0) for probe in pm.PROBES}
        if sql == pm.FRESHNESS_SQL:
            return {table: 20.0 for table in pm.FLOW_TABLES}
        if sql == pm.FLOW_SQL:
            return {table: 5 for table in pm.FLOW_TABLES}
        if sql == pm.DAILY_RECORD_SQL:
            return {
                "complete": False,
                "kwh_metered": None,
                "therms_est": 0.8,
                "water_gal": 90.0,
                "meter_coverage_pct": 65.0,
            }
        if sql == pm.METER_SQL:
            return None  # no meter row in the last hour
        if sql == pm.HEALTH_SQL:
            return dict.fromkeys(HEALTH_COLUMNS)  # before the third flash: every reading NULL
        if sql == pm.ENGINE_SQL:
            return {"value": "true"}
        if sql == pm.LEAD_FAN_SQL:
            return {"fan": "fan2"}
        raise AssertionError(sql)

    async def fetch(self, sql, *args):
        await self._maybe(sql)
        if sql == pm.STATE_SQL:
            assert args == (list(pm.STATE_ENTITIES),)
            return STATE_ROWS
        if sql == pm.RELAYS_SQL:
            assert args == (list(pm.RELAYS),)
            return [
                {"equipment": "heat1", "age_s": 100.0, "state": True},
                {"equipment": "vent", "age_s": 5.0, "state": False},
            ]
        if sql == pm.DELIVERY_SQL:
            return [
                {"status": "confirmed", "source": "band", "n": 300},
                {"status": "confirmed", "source": "plan", "n": 250},
                {"status": "weird", "source": "someone", "n": 2},
            ]
        if sql == pm.COMPLIANCE_SQL:
            return [
                {
                    "day": "yesterday",
                    "temp_in_min": 720,
                    "temp_graded_min": 1440,
                    "vpd_in_min": 0,
                    "vpd_graded_min": 0,
                    "both_in_min": 0,
                    "both_graded_min": 0,
                }
            ]
        if sql == pm.DEVICES_SQL:
            return [{"equipment": "drip_wall", "state": False}, {"equipment": "grow_light_main", "state": True}]
        if sql == pm.TABLES_SQL:
            return [{"tbl": "climate", "bytes": 90456064}, {"tbl": "weird", "bytes": 1}]
        if sql == pm.GAPS_SQL:
            return [{"status": "replayed", "n": 2, "seconds": 400.0}, {"status": "none", "n": 1, "seconds": 130.0}]
        from verdify_services import alerts

        if sql == alerts._OPEN_SQL:
            return []
        raise AssertionError(sql)


HEALTH_COLUMNS = (
    "heap_min_free_minute_kb",
    "heap_largest_block_minute_low_kb",
    "loop_worst_ms",
    "restart_count",
    "nvs_used_entries",
    "nvs_free_entries",
    "nvs_write_worst_ms",
    "gap_log_state",
    "sensor_degraded_active",
    "loop_stack_high_water_b",
    "wifi_disconnect_count",
    "api_client_count",
)


class Pool:
    def __init__(self, fail=(), slow=()) -> None:
        self.fail, self.slow = set(fail), set(slow)
        self.queries: list[str] = []
        self.acquires = 0

    @contextlib.asynccontextmanager
    async def acquire(self):
        self.acquires += 1
        yield Conn(self)

    async def close(self):
        pass


def metrics(clock=None, pins: Path | None = None) -> pm.ProductMetrics:
    return pm.ProductMetrics(clock=clock or Clock(), release_pins_path=pins or Path("/nonexistent/release-pins.yaml"))


def test_every_group_serves_and_reports_its_age():
    cache = metrics()
    asyncio.run(cache.refresh_due(Pool()))
    got = lines(cache.render())
    for group in pm.GROUPS:
        assert got[f'verdify_metrics_refresh_success{{group="{group.name}"}}'] == 1
        assert got[f'verdify_metrics_refresh_age_seconds{{group="{group.name}"}}'] == 0
    assert got["verdify_controller_heap_free_bytes"] == pytest.approx(67.8359375 * 1024)  # heap_bytes holds KB
    assert got["verdify_controller_heap_min_free_bytes"] == pytest.approx(8.47265625 * 1024)
    assert got["verdify_controller_heap_largest_free_block_bytes"] == 36 * 1024
    assert got['verdify_controller_reset_reason{reason="software"}'] == 1
    assert got['verdify_controller_firmware_info{version="2026.11.7.0133.9517acb6"}'] == 1
    assert got['verdify_greenhouse_state{state="DEHUM_VENT"}'] == 1
    assert got['verdify_outdoor_source{source="station"}'] == 1
    assert got['verdify_relay_on{relay="heat1"}'] == 1 and got['verdify_relay_on{relay="vent"}'] == 0
    assert got['verdify_sensor_age_seconds{sensor="rh_case"}'] == pm.PROBE_WINDOW_S
    assert got['verdify_sensor_age_seconds{sensor="temp_case"}'] == 45
    assert got['verdify_setpoint_rows_24h{source="other",status="other"}'] == 2
    assert got["verdify_setpoint_oldest_unconfirmed_seconds"] == 125
    assert got['verdify_data_gaps_7d{status="replayed"}'] == 2
    assert got["verdify_data_gaps_unreplayed"] == 2
    assert got['verdify_table_rows_5m{table="climate"}'] == 5
    assert got["verdify_climate_frozen_rows_1h"] == 0
    assert got['verdify_ingestor_rows_rejected_total{table="climate"}'] == 3
    assert got["verdify_ingestor_reconnects_total"] == 2
    assert got['verdify_firmware_pin_info{version="2026.11.7.0133.9517acb6"}'] == 1
    assert got['verdify_band_compliance_ratio{axis="temp",window="yesterday"}'] == 0.5
    assert 'verdify_band_compliance_ratio{axis="vpd",window="yesterday"}' not in got  # nothing graded: no ratio
    assert got['verdify_band_compliance_graded_minutes{axis="vpd",window="yesterday"}'] == 0
    assert got["verdify_daily_record_complete"] == 0 and got["verdify_meter_coverage_ratio"] == 0.65
    assert 'verdify_utility_yesterday{utility="electric_kwh"}' not in got  # NULL stays absent, never 0
    assert got['verdify_utility_yesterday{utility="gas_therm"}'] == 0.8
    assert got['verdify_meter_age_seconds{meter="ch1"}'] == 3600  # no row in the hour: the window's edge


def test_the_law_state_decodes_its_masks_band_and_refusal():
    got = lines(pm.render(pm._law_samples(json.loads(LAW))))
    assert got['verdify_law_latch{latch="heat1"}'] == 1 and got['verdify_law_latch{latch="cool"}'] == 1  # l=5
    assert got['verdify_law_latch{latch="heat2"}'] == 0
    assert got['verdify_law_request{request="vent"}'] == 1 and got['verdify_law_request{request="cold"}'] == 1  # o=1028
    assert got['verdify_law_drying_refusal{reason="not_drier"}'] == 1
    assert got['verdify_band_edge{edge="vpd_high"}'] == 1.2
    assert got["verdify_law_drying_cost_kwh_per_kg"] == 2.345
    no_gain = pm._law_samples(
        {"v": 1, "l": 0, "o": 0, "dr": "new_reason", "e": 1000000000, "lim": 3.5, "br": 1, "b": []}
    )
    got = lines(pm.render(no_gain))
    assert "verdify_law_drying_cost_kwh_per_kg" not in got  # the 1e9 "no gain" sentinel is not a cost
    assert got['verdify_law_drying_refusal{reason="other"}'] == 1


def test_a_failed_group_drops_only_its_series_and_its_age_grows():
    clock, logged = Clock(), []
    cache = metrics(clock)
    cache.on_failure = lambda group, error: logged.append((group, error))
    asyncio.run(cache.refresh_due(Pool()))
    clock.now += 60
    broken = Pool(fail={pm.CONTROLLER_SQL})
    asyncio.run(cache.refresh_due(broken))
    clock.now += 60
    asyncio.run(cache.refresh_due(broken))  # still failing: logged once only
    got = lines(cache.render())
    assert not any(name.startswith("verdify_controller_") for name in got)
    assert got['verdify_metrics_refresh_success{group="controller"}'] == 0
    assert got['verdify_metrics_refresh_age_seconds{group="controller"}'] == 120
    assert got['verdify_metrics_refresh_age_seconds{group="state"}'] == 0
    assert got['verdify_greenhouse_state{state="DEHUM_VENT"}'] == 1
    assert logged == [("controller", "OSError")]


def test_a_slow_group_times_out_without_holding_the_others(monkeypatch):
    monkeypatch.setattr(pm, "QUERY_TIMEOUT_S", 0.05)
    cache = metrics()
    asyncio.run(cache.refresh_due(Pool(slow={pm.PROBES_SQL})))
    got = lines(cache.render())
    assert got['verdify_metrics_refresh_success{group="probes"}'] == 0
    assert got['verdify_metrics_refresh_duration_seconds{group="probes"}'] == 0  # the fake clock does not move
    assert not any(name.startswith("verdify_sensor_age_seconds") for name in got)
    assert got['verdify_metrics_refresh_success{group="flow"}'] == 1


def test_groups_run_on_their_own_periods():
    clock = Clock()
    cache = metrics(clock)
    pool = Pool()
    asyncio.run(cache.refresh_due(pool))
    first = len(pool.queries)
    clock.now += 60
    asyncio.run(cache.refresh_due(pool))
    again = pool.queries[first:]
    assert pm.CONTROLLER_SQL in again and pm.PROBES_SQL not in again and pm.FLOW_SQL not in again
    clock.now += 240
    asyncio.run(cache.refresh_due(pool))
    assert pm.PROBES_SQL in pool.queries[first + len(again) :]


def test_a_scrape_never_queries():
    pool = Pool()
    app = operator_api.create_app(settings=SETTINGS, pool=pool)
    with TestClient(app) as client:
        cache = app.state.product_metrics
        client.portal.call(cache.refresh_due, pool)
        cache.due = lambda now: []  # stop the background timer from running anything further
        before = (pool.acquires, len(pool.queries))
        for _ in range(3):
            response = client.get("/metrics")
            assert response.status_code == 200
        assert (pool.acquires, len(pool.queries)) == before
    assert "verdify_alert_metrics_up 1" in response.text
    assert "verdify_controller_uptime_seconds" in response.text


def test_the_alert_gauge_goes_down_when_its_read_is_stale():
    clock = Clock()
    cache = metrics(clock)
    asyncio.run(cache.refresh_due(Pool()))
    assert cache.alert_tally() == {}
    clock.now += pm.ALERTS_FRESH_S + 1
    assert cache.alert_tally() is None  # verdify_alert_metrics_up 0


def test_alert_labels_are_bounded():
    tally = pm.alert_tally({("critical", "sensor_offline"): 1, ("loud", "made_up_type"): 2, ("warning", "x"): 1})
    assert tally == {("critical", "sensor_offline"): 1, ("other", "other"): 2, ("warning", "other"): 1}


def test_lifetime_counters_never_count_a_restart_step_back():
    acc = pm.Accumulator()
    assert acc.advance("starts", "heat1", 1000) == 0  # starts at 0 with this process
    assert acc.advance("starts", "heat1", 1010) == 10
    assert acc.advance("starts", "heat1", 1004) == 10  # the hourly persist stepped back: no count, no reset
    assert acc.advance("starts", "heat1", 1006) == 12


@pytest.mark.parametrize("version", (1, 2))
def test_both_versions_of_the_relay_counters_are_exported(version):
    counters = {"v": version, "h1": 100, "h2": 50, "f1": 10, "f2": 5, "fg": 7, "vt": 9, "f1s": 3600, "f2s": 60}
    if version == 2:
        counters |= {"h1s": 7200, "h2s": 900, "fgs": 120, "vts": 240}
    row = {"entity": "relay_counters", "age_s": 5.0, "value": json.dumps(counters)}
    got = lines(pm.render(pm.state_samples([row], pm.Accumulator())))
    assert sum(name.startswith("verdify_relay_starts_total") for name in got) == 6
    assert sum(name.startswith("verdify_relay_on_seconds_total") for name in got) == (6 if version == 2 else 2)


def test_a_clean_counter_map_exports_zero_rejected_rows_for_every_table():
    for rj in ({}, None):
        counters = {"v": 1, "rc": 0, "pr": 0, "rj": rj, "gr": 0}
        got = lines(pm.render(pm._ingestor_samples(counters, 1.0)))
        rejected = {k: v for k, v in got.items() if k.startswith("verdify_ingestor_rows_rejected_total")}
        assert rejected == {f'verdify_ingestor_rows_rejected_total{{table="{t}"}}': 0 for t in pm.REJECTED_TABLES}
    got = lines(pm.render(pm._ingestor_samples({"rj": {"climate": 2}}, 1.0)))
    assert got['verdify_ingestor_rows_rejected_total{table="climate"}'] == 2
    assert got['verdify_ingestor_rows_rejected_total{table="diagnostics"}'] == 0


TASK_SUCCESS_METRIC = "verdify_ingestor_task_last_success_timestamp_seconds"


def task_success_values(text):
    task_lines = [line for line in text.splitlines() if line.startswith(TASK_SUCCESS_METRIC + "{")]
    # Check the raw exposition as well as the map, which would hide duplicate series.
    assert len(task_lines) == len(pm.INGESTOR_TASKS) == 15
    got = lines("\n".join(task_lines))
    assert set(got) == {f'{TASK_SUCCESS_METRIC}{{task="{task}"}}' for task in pm.INGESTOR_TASKS}
    return {task: got[f'{TASK_SUCCESS_METRIC}{{task="{task}"}}'] for task in pm.INGESTOR_TASKS}


def test_ingestor_task_success_exports_every_task_and_ignores_unknown_names():
    now = 1_000_000.0
    tasks = {task: now - index - 0.5 for index, task in enumerate(pm.INGESTOR_TASKS)}
    payload = {"v": 1, "tasks": {**tasks, "unknown_task": now, 'unbounded"\nlabel': now}}
    rows = [{"entity": "ingestor_counters", "age_s": 15, "value": json.dumps(payload)}]
    text = pm.render(pm.state_samples(rows, pm.Accumulator(), now=now))
    assert task_success_values(text) == tasks
    assert f"# TYPE {TASK_SUCCESS_METRIC} gauge" in text
    assert "unknown_task" not in text and "unbounded" not in text


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "",
        "broken json",
        "null",
        "[]",
        '{"v":2,"tasks":{"daily_review":999999}}',
        '{"v":1}',
        '{"v":1,"tasks":null}',
        '{"v":1,"tasks":[]}',
        '{"v":1,"tasks":"bad"}',
        '{"v":1,"tasks":42}',
    ],
)
def test_missing_or_malformed_ingestor_payload_exports_zero_task_timestamps(payload):
    rows = [] if payload is None else [{"entity": "ingestor_counters", "age_s": 15, "value": payload}]
    got = task_success_values(pm.render(pm.state_samples(rows, pm.Accumulator(), now=1_000_000)))
    assert got == dict.fromkeys(pm.INGESTOR_TASKS, 0)


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        "999999",
        "not a timestamp",
        [],
        {},
        -1,
        float("nan"),
        float("inf"),
        -float("inf"),
        10**400,
        1_000_000.001,
    ],
)
def test_invalid_task_timestamp_is_zero_without_losing_other_tasks(value):
    payload = {"v": 1, "tasks": {"daily_review": value, "ingestor_heartbeat": 999999.5}}
    rows = [{"entity": "ingestor_counters", "age_s": 15, "value": json.dumps(payload)}]
    got = task_success_values(pm.render(pm.state_samples(rows, pm.Accumulator(), now=1_000_000)))
    assert got == {**dict.fromkeys(pm.INGESTOR_TASKS, 0), "ingestor_heartbeat": 999999.5}


def test_task_timestamps_do_not_advance_and_stale_state_read_exports_only_zeros(monkeypatch):
    clock = Clock()
    tasks = dict.fromkeys(pm.INGESTOR_TASKS, clock.now)
    monkeypatch.setattr(
        sys.modules[__name__],
        "STATE_ROWS",
        [{"entity": "ingestor_counters", "age_s": 15, "value": json.dumps({"v": 1, "tasks": tasks})}],
    )
    cache, pool = metrics(clock), Pool()
    asyncio.run(cache.refresh_due(pool))
    queries = len(pool.queries)
    assert task_success_values(cache.render()) == tasks
    clock.now += 180
    assert task_success_values(cache.render()) == tasks  # exactly 180 seconds is still fresh
    assert clock.now - task_success_values(cache.render())["daily_review"] == 180
    clock.now += 0.001
    text = cache.render()
    assert task_success_values(text) == dict.fromkeys(pm.INGESTOR_TASKS, 0)
    assert lines(text)['verdify_metrics_refresh_success{group="state"}'] == 1
    assert lines(text)['verdify_metrics_refresh_age_seconds{group="state"}'] == pytest.approx(180.001)
    assert len(pool.queries) == queries
    # Re-reading an unchanged counters row refreshes the cache, never the task timestamp.
    asyncio.run(cache.refresh_due(pool))
    assert task_success_values(cache.render()) == tasks
    assert clock.now - task_success_values(cache.render())["daily_review"] == pytest.approx(180.001)


@pytest.mark.parametrize("initial_read_fails", [False, True])
def test_task_series_are_zero_at_startup_and_on_initial_read_failure(initial_read_fails):
    cache = metrics()
    if initial_read_fails:
        asyncio.run(cache.refresh_due(Pool(fail={pm.STATE_SQL})))
    text = cache.render()
    assert task_success_values(text) == dict.fromkeys(pm.INGESTOR_TASKS, 0)
    assert lines(text)['verdify_metrics_refresh_success{group="state"}'] == 0


def test_failed_state_read_immediately_zeros_task_series_and_recovers(monkeypatch):
    clock = Clock()
    tasks = dict.fromkeys(pm.INGESTOR_TASKS, clock.now - 10)
    monkeypatch.setattr(
        sys.modules[__name__],
        "STATE_ROWS",
        [{"entity": "ingestor_counters", "age_s": 15, "value": json.dumps({"v": 1, "tasks": tasks})}],
    )
    cache = metrics(clock)
    asyncio.run(cache.refresh_due(Pool()))
    assert task_success_values(cache.render()) == tasks
    clock.now += 60
    asyncio.run(cache.refresh_due(Pool(fail={pm.STATE_SQL})))
    text = cache.render()
    assert task_success_values(text) == dict.fromkeys(pm.INGESTOR_TASKS, 0)
    got = lines(text)
    assert got['verdify_metrics_refresh_success{group="state"}'] == 0
    assert got['verdify_metrics_refresh_age_seconds{group="state"}'] == 60
    assert got["verdify_controller_uptime_seconds"] == DIAG["uptime_s"]
    clock.now += 60
    asyncio.run(cache.refresh_due(Pool()))
    assert task_success_values(cache.render()) == tasks
    assert lines(cache.render())['verdify_metrics_refresh_success{group="state"}'] == 1


def test_a_day_without_setting_changes_exports_zero_delivery_counts():
    got = lines(pm.render(pm.delivery_samples([], None)))
    assert got == {
        **{
            f'verdify_setpoint_rows_24h{{source="{source}",status="{status}"}}': 0
            for status in pm.DELIVERY_STATUSES
            for source in pm.SETPOINT_SOURCES
        },
        "verdify_setpoint_oldest_unconfirmed_seconds": 0,
    }
    got = lines(pm.render(pm.delivery_samples([{"status": "confirmed", "source": "band", "n": 3}], 12)))
    assert got['verdify_setpoint_rows_24h{source="band",status="confirmed"}'] == 3
    assert got['verdify_setpoint_rows_24h{source="manual",status="failed"}'] == 0
    assert got["verdify_setpoint_oldest_unconfirmed_seconds"] == 12


def test_unknown_values_map_to_other_and_cardinality_is_bounded():
    garbage = [
        {"entity": "greenhouse_state", "age_s": 1.0, "value": "HACKED\nstate"},
        {"entity": "outdoor_source", "age_s": 1.0, "value": "a token=abc"},
        {"entity": "not_ours", "age_s": 1.0, "value": "x"},
        {
            "entity": "ingestor_counters",
            "age_s": 1.0,
            "value": '{"v":1,"rc":1,"pr":0,"rj":{"made_up":5},"fw":"bad pin!"}',
        },
    ]
    got = lines(pm.render(pm.state_samples(garbage, pm.Accumulator())))
    assert got['verdify_greenhouse_state{state="other"}'] == 1
    assert got['verdify_outdoor_source{source="other"}'] == 1
    assert got['verdify_ingestor_rows_rejected_total{table="other"}'] == 5
    assert got['verdify_firmware_pin_info{version="other"}'] == 1
    assert not any("not_ours" in name for name in got)
    diag = dict(DIAG, reset_reason="7", band_source="mystery", firmware_version="x y")
    got = lines(pm.render(pm.controller_samples(diag)))
    assert got['verdify_controller_reset_reason{reason="other"}'] == 1
    assert got['verdify_controller_band_source{source="other"}'] == 1
    assert got['verdify_controller_firmware_info{version="other"}'] == 1
    # The worst case from the fixed lists stays well under the 400 series of the design.
    worst = (
        len(pm.FAMILIES)
        + len(pm.RESET_REASONS)
        + len(pm.BAND_SOURCES)
        + len(pm.GREENHOUSE_STATES)
        + len(pm.OUTDOOR_SOURCES)
        + 4
        + len(pm.LAW_LATCHES)
        + len(pm.LAW_REQUESTS)
        + len(pm.DRYING_REFUSALS)
        + len(pm.BAND_EDGES)
        + len(pm.STATE_ENTITIES)
        + 2 * len(pm.RELAYS)
        + len(pm.RELAY_START_KEYS)
        + len(pm.RELAY_SECONDS_KEYS)
        + len(pm.PROBES)
        + 2 * len(pm.FLOW_TABLES)
        + 2 * (len(pm.GAP_STATUSES) + 1)
        + (len(pm.DELIVERY_STATUSES) + 1) * (len(pm.SETPOINT_SOURCES) + 1)
        + len(pm.REJECTED_TABLES)
        + len(pm.INGESTOR_TASKS)
        + 1
        + len(pm.RELEASE_IMAGES)
        + 3 * len(pm.GROUPS)
        + (len(pm.SEVERITIES) + 1) * (len(pm.KNOWN_ALERT_TYPES) + 1)
    )
    assert worst < 800  # alert pairs dominate; in practice one severity per type


def test_the_rejected_tables_agree_with_the_ingestor_schema():
    assert set(INGESTOR_REJECTED_TABLES) == pm.REJECTED_TABLES


def test_no_label_value_carries_free_text():
    cache = metrics()
    asyncio.run(cache.refresh_due(Pool()))
    for line in cache.render().splitlines():
        for value in re.findall(r'="([^"]*)"', line):
            assert re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value), line


def test_every_statement_is_time_bounded():
    for sql in (
        pm.CONTROLLER_SQL,
        pm.STATE_SQL,
        pm.RELAYS_SQL,
        pm.HOUSE_SQL,
        pm.PROBES_SQL,
        pm.FRESHNESS_SQL,
        pm.FLOW_SQL,
        pm.GAPS_SQL,
        pm.DELIVERY_SQL,
        pm.OLDEST_UNCONFIRMED_SQL,
    ):
        tables = re.findall(r"\bFROM (\w+)", sql)
        bounds = re.findall(r"\b(?:ts|start_ts) > now\(\) - interval", sql)
        sources = [t for t in tables if t not in ("unnest", "now")]
        assert sources and len(bounds) >= len(sources), sql


def test_the_unreplayed_gaps_statement_reads_the_one_definition_and_its_windows():
    sql = pm.UNREPLAYED_SQL
    assert "FROM v_data_gaps_unreplayed u" in sql and "data_gaps g" not in sql
    assert "u.duration_s >= 120" in sql and "= 'armed'" in sql
    assert "u.end_ts > now() - interval '24 hours'" in sql and "u.end_ts <= now() - interval '30 minutes'" in sql


def test_the_daily_and_meter_statements_are_key_bounded():
    # The daily tables are keyed by date (one or two rows); the meter reads 312's projection, never energy.
    assert "WHERE date BETWEEN" in pm.COMPLIANCE_SQL and "FROM daily_band_compliance" in pm.COMPLIANCE_SQL
    assert "WHERE date = (now() AT TIME ZONE 'America/Denver')::date - 1" in pm.DAILY_RECORD_SQL
    assert "FROM public.v_dashboard_energy" in pm.METER_SQL and "ts > now() - interval '1 hour'" in pm.METER_SQL
    assert "LIMIT 1" in pm.METER_SQL
    assert {group.name: group.period_s for group in pm.GROUPS}.items() >= {"compliance": 300, "utilities": 300}.items()


def test_release_pins_come_from_the_mounted_file():
    """The mounted copy is the prod overlay's kustomization.yaml; its `images:` block names other images too (#2218)."""
    path = ROOT / "deploy/k8s/overlays/prod/kustomization.yaml"
    pins = {entry["newName"].rsplit("/", 1)[1]: entry["digest"] for entry in yaml.safe_load(path.read_text())["images"]}
    assert sorted(pm.read_release_pins(path)) == sorted(
        pm.sample("verdify_release_pin_info", 1, image=image, digest=pins[image])
        for image in ("verdify-api", "verdify-mcp", "verdify-ingestor", "verdify-migrate")
    )
    assert pm.read_release_pins(ROOT / "missing.yaml") == []


def test_release_pins_are_read_again_when_the_mounted_file_changes(tmp_path):
    # #1734 C-5: the fixed-name ConfigMap no longer rolls the pod, so a promotion must show without a restart.
    def doc(image, digest):
        return f"apiVersion: builtin\nkind: ImageTagTransformer\nmetadata:\n  name: pin\nimageTag:\n  name: registry.example/{image}\n  digest: sha256:{digest * 64}\n"

    pins = tmp_path / "release-pins.yaml"
    pins.write_text(doc("verdify-api", "a"))
    metrics = pm.ProductMetrics(groups=(), release_pins_path=pins)
    first = [name for name in lines(metrics.render()) if name.startswith("verdify_release_pin_info")]
    assert len(first) == 1 and f"sha256:{'a' * 64}" in first[0] and 'image="verdify-api"' in first[0]
    swapped = tmp_path / "new.yaml"  # the kubelet's swap: a new file under the same name
    swapped.write_text(doc("verdify-api", "b"))
    swapped.replace(pins)
    second = [name for name in lines(metrics.render()) if name.startswith("verdify_release_pin_info")]
    assert len(second) == 1 and f"sha256:{'b' * 64}" in second[0]
    pins.unlink()
    assert not [name for name in lines(metrics.render()) if name.startswith("verdify_release_pin_info")]


def test_health_readings_absent_give_no_sample():
    assert pm.health_samples(None) == []
    assert pm.health_samples(dict.fromkeys(HEALTH_COLUMNS)) == []
    cache = metrics()
    asyncio.run(cache.refresh_due(Pool()))
    text = cache.render()
    assert 'verdify_metrics_refresh_success{group="health"} 1' in text
    for family in (
        "verdify_controller_heap_min_free_window_bytes",
        "verdify_controller_restarts_total",
        "verdify_controller_nvs_entries",
        "verdify_controller_gap_log_armed",
        "verdify_controller_sensor_degraded_active",
        "verdify_controller_loop_stack_free_min_bytes",
        "verdify_controller_wifi_disconnects_total",
        "verdify_controller_api_clients",
    ):
        assert f"\n{family}" not in text and not text.startswith(family)


def test_health_readings_scale_and_label():
    row = {
        "heap_min_free_minute_kb": 18.5,
        "heap_largest_block_minute_low_kb": 30.0,
        "loop_worst_ms": 120.0,
        "restart_count": 7,
        "nvs_used_entries": 900,
        "nvs_free_entries": 2500,
        "nvs_write_worst_ms": 0.0,
        "gap_log_state": "off: nvs_slow",
        "sensor_degraded_active": 0,
        "loop_stack_high_water_b": 3120,
        "wifi_disconnect_count": 2,
        "api_client_count": 1,
    }
    got = {(n, labels): v for n, labels, v in pm.health_samples(row)}
    assert got[("verdify_controller_heap_min_free_window_bytes", ())] == 18.5 * 1024
    assert got[("verdify_controller_heap_largest_free_block_window_bytes", ())] == 30 * 1024
    assert got[("verdify_controller_loop_worst_seconds", ())] == 0.12
    assert got[("verdify_controller_restarts_total", ())] == 7
    assert got[("verdify_controller_nvs_entries", (("state", "used"),))] == 900
    assert got[("verdify_controller_nvs_entries", (("state", "free"),))] == 2500
    assert got[("verdify_controller_nvs_write_worst_seconds", ())] == 0.0  # 0 = no write: a real sample
    assert got[("verdify_controller_gap_log_armed", ())] == 0
    assert got[("verdify_controller_gap_log_state", (("state", "off: nvs_slow"),))] == 1
    assert got[("verdify_controller_sensor_degraded_active", ())] == 0
    assert got[("verdify_controller_loop_stack_free_min_bytes", ())] == 3120
    assert got[("verdify_controller_wifi_disconnects_total", ())] == 2
    assert got[("verdify_controller_api_clients", ())] == 1
    one = pm.health_samples({**dict.fromkeys(HEALTH_COLUMNS), "gap_log_state": "something new"})
    assert ("verdify_controller_gap_log_state", (("state", "other"),), 1.0) in one
    assert ("verdify_controller_gap_log_armed", (), 0.0) in one


def test_device_and_table_families():
    got = {
        (n, labels): v
        for n, labels, v in pm.device_samples(
            [
                {"equipment": "mister_south", "state": True},
                {"equipment": "grow_light_grow", "state": False},
                {"equipment": "heat1", "state": True},
                {"equipment": "drip_wall", "state": None},
            ],
            {"value": "false"},
            {"fan": "Fan 1"},
        )
    }
    assert got[("verdify_irrigation_zone_on", (("zone", "mister_south"),))] == 1
    assert got[("verdify_lights_on", (("circuit", "grow_light_grow"),))] == 0
    assert got[("verdify_irrigation_engine_ok", ())] == 0
    assert got[("verdify_lead_fan", (("fan", "fan1"),))] == 1 and got[("verdify_lead_fan", (("fan", "fan2"),))] == 0
    assert not any(n == "verdify_relay_on" or "heat1" in str(labels) for n, labels in got)
    assert pm.device_samples([], None, {"fan": None}) == []
    assert pm.table_samples([{"tbl": "climate", "bytes": 5}, {"tbl": "other", "bytes": 7}]) == [
        ("verdify_table_bytes", (("table", "climate"),), 5.0)
    ]
    cache = metrics()
    asyncio.run(cache.refresh_due(Pool()))
    text = cache.render()
    assert 'verdify_table_bytes{table="climate"} 90456064' in text
    assert 'verdify_lead_fan{fan="fan2"} 1' in text


def test_1981_frozen_rows_gauge_reads_the_count_and_serves_nothing_without_one():
    # 20 identical rows: the first is the last real reading, the 19 repeats are frozen (migration 324).
    assert lines(pm.render(pm.frozen_samples(19))) == {"verdify_climate_frozen_rows_1h": 19}
    assert lines(pm.render(pm.frozen_samples(0))) == {"verdify_climate_frozen_rows_1h": 0}
    assert pm.frozen_samples(None) == []
