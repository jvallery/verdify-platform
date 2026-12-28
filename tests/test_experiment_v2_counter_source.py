"""Exact raw equipment-counter source contract for protocol v2."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_MANIFEST = ROOT / "deploy/k8s/base/ingestor-deployment.yaml"
SECRETS_DOC = ROOT / "deploy/k8s/SECRETS.md"
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_PASSWORD", "test")
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test")

import ingestor  # noqa: E402


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Connection:
    def __init__(self, *, fail: bool = False, cancel: bool = False) -> None:
        self.fail = fail
        self.cancel = cancel
        self.calls: list[tuple[str, list[tuple[object, ...]]]] = []

    def transaction(self):
        return _Transaction()

    async def executemany(self, query: str, rows: list[tuple[object, ...]]) -> None:
        self.calls.append((query, rows))
        if self.cancel:
            raise asyncio.CancelledError
        if self.fail:
            raise OSError("injected database outage")

    async def fetchrow(self, query: str, *args: object):
        self.calls.append((query, [args]))
        if self.cancel:
            raise asyncio.CancelledError
        if self.fail:
            raise OSError("injected database outage")
        return {"receipt_id": args[0]}


class _Acquire:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _Pool:
    def __init__(self, *, fail: bool = False, cancel: bool = False) -> None:
        self.connection = _Connection(fail=fail, cancel=cancel)

    def acquire(self):
        return _Acquire(self.connection)


def _safe_equipment_source_attestation(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "current_user_name": ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN,
        "session_user_name": ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN,
        "session_user_matches": True,
        "duty_member": True,
        "duty_membership_non_admin": True,
        "login_role_safe": True,
        "is_superuser": False,
        "is_database_owner": False,
        "has_elevated_role_attributes": False,
        "duty_role_safe": True,
        "has_other_role_membership": False,
        "has_unexpected_duty_member": False,
        "has_managed_object_ownership": False,
        "schema_usage": True,
        "has_public_schema_create": False,
        "has_protected_relation_privilege": False,
        "has_protected_sequence_privilege": False,
        "has_unexpected_function_execute": False,
        "has_required_function_execute": True,
    }
    row.update(overrides)
    return row


@pytest.fixture(autouse=True)
def _isolated_counter_source(monkeypatch):
    ingestor.state.pending_counter_samples.clear()
    ingestor.state.pending_equipment.clear()
    ingestor.state.pending_equipment_receipts.clear()
    ingestor.state.equipment.clear()
    ingestor.state.diagnostics.clear()
    ingestor.state.counter_reset_epoch_id = "11111111-1111-4111-8111-111111111111"
    ingestor.state.counter_reset_local_date = datetime.now(ingestor.COUNTER_SOURCE_TIMEZONE).date()
    ingestor.state.counter_last_device_uptime_seconds = None
    ingestor.state.counter_source_connection_generation = 0
    ingestor.state.counter_source_uptime_generation = 0
    ingestor.state.counter_source_firmware_generation = 0
    ingestor.state.counter_source_uptime_observed_at = None
    ingestor.state.counter_source_firmware_observed_at = None
    ingestor.state.counter_source_device_time_generation = 0
    ingestor.state.counter_source_device_time_observed_at = None
    ingestor.state.counter_source_device_time_epoch = None
    ingestor.state.counter_source_local_hour_generation = 0
    ingestor.state.counter_source_local_hour_observed_at = None
    ingestor.state.counter_source_local_hour = None
    ingestor.state.counter_source_sntp_generation = 0
    ingestor.state.counter_source_sntp_observed_at = None
    ingestor.state.counter_source_sntp_valid = False
    ingestor.state.counter_source_device_local_date = None
    ingestor.state.counter_last_native_values.clear()
    ingestor.state.counter_generation_observations.clear()
    ingestor.state.counter_generation_ready = False
    ingestor.state.equipment_source_last_receipt_at = None
    ingestor.state.equipment_source_last_device_observed_at = None
    ingestor.state.equipment_source_last_device_generation = 0
    ingestor.state.equipment_source_gap_version = 0
    ingestor.state.equipment_source_committed_gap_version = 0
    ingestor.shared.esp32.clear()
    monkeypatch.setattr(ingestor.shared, "transport_generation", 7)
    yield
    ingestor.state.pending_counter_samples.clear()
    ingestor.state.pending_equipment.clear()
    ingestor.state.pending_equipment_receipts.clear()
    ingestor.state.equipment.clear()
    ingestor.shared.esp32.clear()


def _prime_source(observed_at: datetime | None = None) -> None:
    ingestor.state.diagnostics.update({"uptime_s": 3600.0, "firmware_version": "greenhouse-fw-a"})
    generation = ingestor.shared.transport_generation
    ingestor.state.counter_source_connection_generation = generation
    ingestor.state.counter_source_uptime_generation = generation
    ingestor.state.counter_source_firmware_generation = generation
    observed_at = datetime.now(UTC) if observed_at is None else observed_at
    ingestor.state.counter_source_uptime_observed_at = observed_at
    ingestor.state.counter_source_firmware_observed_at = observed_at
    device_local = observed_at.astimezone(ingestor.COUNTER_SOURCE_TIMEZONE)
    ingestor.state.counter_source_device_time_generation = generation
    ingestor.state.counter_source_device_time_observed_at = observed_at
    ingestor.state.counter_source_device_time_epoch = int(observed_at.timestamp())
    ingestor.state.counter_source_local_hour_generation = generation
    ingestor.state.counter_source_local_hour_observed_at = observed_at
    ingestor.state.counter_source_local_hour = device_local.hour
    ingestor.state.counter_source_sntp_generation = generation
    ingestor.state.counter_source_sntp_observed_at = observed_at
    ingestor.state.counter_source_sntp_valid = True
    ingestor.state.counter_source_device_local_date = device_local.date()
    ingestor.state.counter_last_device_uptime_seconds = 3600.0
    ingestor.state.counter_generation_ready = True
    ingestor.state.equipment_source_last_device_observed_at = observed_at
    ingestor.state.equipment_source_last_device_generation = generation
    client = object()
    ingestor.shared.esp32.update(
        {
            "client": client,
            "state_subscription_client": client,
            "state_subscription_generation": generation,
        }
    )


def test_ingestor_manifest_uses_existing_optional_secret_for_the_collector_login():
    manifest = INGESTOR_MANIFEST.read_text()
    documentation = SECRETS_DOC.read_text()
    for key in (
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_USER",
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_PASSWORD",
    ):
        assert f"- name: {key}" in manifest
        assert f"key: {key}" in manifest
        assert key in documentation
    assert "VERDIFY_EXPERIMENT_COMPONENT_DB_" not in manifest
    source_section = manifest.split(
        "- name: VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_USER",
        1,
    )[1].split("- name: ESP32_API_KEY", 1)[0]
    assert source_section.count("name: verdify-app-secrets") == 2
    assert source_section.count("optional: true") == 2
    assert "verdify_experiment_v2_equipment_source_collector_login" in manifest


def test_source_unit_map_preserves_mister_hours_and_normal_relay_minutes():
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 12.5)
    ingestor._queue_equipment_counter_sample("runtime_mister_south_h", 0.25)

    relay, mister = ingestor.state.pending_counter_samples
    assert (relay.stream, relay.native_unit, relay.native_value) == ("heat1", "minutes", 12.5)
    assert (mister.stream, mister.native_unit, mister.native_value) == ("mister_south", "hours", 0.25)
    assert relay.counter_reset_epoch_id == mister.counter_reset_epoch_id
    assert relay.source_observed_at.tzinfo is UTC


def test_source_refuses_missing_lineage_nonfinite_and_unknown_counter():
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    assert ingestor.state.pending_counter_samples == []

    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", float("nan"))
    ingestor._queue_equipment_counter_sample("unmapped_counter", 1.0)
    assert ingestor.state.pending_counter_samples == []


def test_reset_epoch_rotates_on_uptime_regression_but_not_monotonic_uptime():
    now = datetime.now(UTC)
    ingestor._rotate_counter_epoch_if_needed(1000.0, now)
    first = ingestor.state.counter_reset_epoch_id
    ingestor._rotate_counter_epoch_if_needed(1001.0, now + timedelta(seconds=1))
    assert ingestor.state.counter_reset_epoch_id == first
    ingestor._rotate_counter_epoch_if_needed(2.0, now + timedelta(seconds=2))
    assert ingestor.state.counter_reset_epoch_id != first


def test_reconnect_holds_evidence_until_fresh_complete_nine_counter_burst(monkeypatch):
    _prime_source()
    old_epoch = ingestor.state.counter_reset_epoch_id
    monkeypatch.setattr(ingestor.shared, "transport_generation", 8)

    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    assert ingestor.state.pending_counter_samples == []
    assert ingestor.state.counter_reset_epoch_id != old_epoch
    reconnect_epoch = ingestor.state.counter_reset_epoch_id

    assert ingestor._record_diagnostic("uptime", 3601.0)
    assert ingestor._record_diagnostic("firmware_version", "greenhouse-fw-a")
    clock_now = datetime.now(UTC)
    assert ingestor._record_diagnostic("controller_time_epoch", str(int(clock_now.timestamp())))
    assert ingestor._record_diagnostic(
        "controller_local_hour",
        clock_now.astimezone(ingestor.COUNTER_SOURCE_TIMEZONE).hour,
    )
    assert ingestor._record_diagnostic("sntp_valid", 1)
    assert ingestor.state.pending_counter_samples == []

    for daily_column, (_stream, unit) in ingestor._COUNTER_SOURCE_BY_DAILY_COLUMN.items():
        if daily_column == "runtime_heat1_min":
            continue
        ingestor._queue_equipment_counter_sample(daily_column, 0.25 if unit == "hours" else 1.0)

    assert len(ingestor.state.pending_counter_samples) == 9
    assert {sample.source_connection_generation for sample in ingestor.state.pending_counter_samples} == {8}
    assert {sample.counter_reset_epoch_id for sample in ingestor.state.pending_counter_samples} == {reconnect_epoch}


def test_uptime_regression_reholds_generation_until_another_complete_burst():
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    assert len(ingestor.state.pending_counter_samples) == 1
    ingestor.state.pending_counter_samples.clear()

    assert ingestor._record_diagnostic("uptime", 2.0)
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 0.1)
    assert ingestor.state.pending_counter_samples == []
    assert not ingestor.state.counter_generation_ready


def test_any_native_counter_decrease_rotates_global_epoch_and_reholds():
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 5.0)
    prior_epoch = ingestor.state.counter_reset_epoch_id
    ingestor.state.pending_counter_samples.clear()

    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 4.9)

    assert ingestor.state.counter_reset_epoch_id != prior_epoch
    assert not ingestor.state.counter_generation_ready
    assert set(ingestor.state.counter_generation_observations) == {"runtime_heat1_min"}
    assert ingestor.state.pending_counter_samples == []


def test_sntp_uncertainty_rotates_epoch_and_blocks_source_evidence():
    _prime_source()
    prior_epoch = ingestor.state.counter_reset_epoch_id

    assert ingestor._record_diagnostic("sntp_valid", 0)
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)

    assert ingestor.state.counter_reset_epoch_id != prior_epoch
    assert not ingestor.state.counter_source_sntp_valid
    assert not ingestor.state.counter_generation_ready
    assert ingestor.state.pending_counter_samples == []


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [("06:59:30", "07:00:30", "device_date_change"), ("07:00:30", "06:59:30", "device_clock_regression")],
)
def test_local_midnight_is_a_change_of_date_and_only_a_clock_set_back_a_regression(monkeypatch, before, after, reason):
    before, after = (datetime.fromisoformat(f"2026-12-23T{at}+00:00") for at in (before, after))
    _prime_source(before)
    prior_epoch = ingestor.state.counter_reset_epoch_id
    reasons = []
    monkeypatch.setattr(ingestor, "_mark_equipment_source_gap", reasons.append)

    assert ingestor._record_diagnostic("controller_time_epoch", str(int(after.timestamp())), after)

    assert reasons == [reason]
    assert ingestor.state.counter_reset_epoch_id != prior_epoch


def test_initial_generation_burst_discards_stale_pre_diagnostic_counter(monkeypatch):
    observed_at = [datetime(2026, 9, 1, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(ingestor.shared, "transport_generation", 8)
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: observed_at[0])

    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    observed_at[0] += timedelta(seconds=61)
    assert ingestor._record_diagnostic("uptime", 3601.0)
    assert ingestor._record_diagnostic("firmware_version", "greenhouse-fw-a")
    assert ingestor._record_diagnostic("controller_time_epoch", str(int(observed_at[0].timestamp())))
    assert ingestor._record_diagnostic(
        "controller_local_hour",
        observed_at[0].astimezone(ingestor.COUNTER_SOURCE_TIMEZONE).hour,
    )
    assert ingestor._record_diagnostic("sntp_valid", 1)
    for daily_column, (_stream, unit) in ingestor._COUNTER_SOURCE_BY_DAILY_COLUMN.items():
        if daily_column != "runtime_heat1_min":
            ingestor._queue_equipment_counter_sample(daily_column, 0.25 if unit == "hours" else 1.0)

    assert ingestor.state.pending_counter_samples == []
    assert "runtime_heat1_min" not in ingestor.state.counter_generation_observations
    assert not ingestor.state.counter_generation_ready

    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    assert len(ingestor.state.pending_counter_samples) == 9
    assert {sample.source_observed_at for sample in ingestor.state.pending_counter_samples} == {observed_at[0]}


def test_exact_samples_flush_through_function_and_unknown_failure_requeues():
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_fan1_min", 20.0)
    original = ingestor.state.pending_counter_samples[0]
    failed_pool = _Pool(fail=True)

    with pytest.raises(OSError, match="database outage"):
        asyncio.run(ingestor.write_equipment_counter_samples(failed_pool))
    assert ingestor.state.pending_counter_samples == [original]
    assert failed_pool.connection.calls[0][1][0][0] == original.sample_id

    recovered_pool = _Pool()
    asyncio.run(ingestor.write_equipment_counter_samples(recovered_pool))
    assert ingestor.state.pending_counter_samples == []
    query, rows = recovered_pool.connection.calls[0]
    assert "fn_record_equipment_counter_sample" in query
    assert rows[0][0] == original.sample_id
    assert rows[0][1] == original.source_observed_at
    assert rows[0][2:4] == ("vallery", "esp32-vallery")
    assert rows[0][4:7] == ("fan1", 20.0, "minutes")
    assert rows[0][9] == ingestor.COUNTER_SOURCE_RUNTIME_INSTANCE_ID
    assert rows[0][10] == 7


def test_counter_write_cancellation_requeues_exact_uuid():
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_fan1_min", 20.0)
    original = ingestor.state.pending_counter_samples[0]

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ingestor.write_equipment_counter_samples(_Pool(cancel=True)))

    assert ingestor.state.pending_counter_samples == [original]


@pytest.mark.asyncio
async def test_equipment_source_pool_attests_exact_login_role_and_function_surface(
    monkeypatch,
) -> None:
    monkeypatch.setenv("DB_USER", "ordinary-owner")
    monkeypatch.setenv(
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_USER",
        ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN,
    )
    monkeypatch.setenv(
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_PASSWORD",
        "bounded-test-password",
    )

    class AttestationConnection:
        async def fetchrow(self, query: str, *args: object):
            assert "has_managed_object_ownership" in query
            assert "has_any_column_privilege" in query
            assert "membership.admin_option" in query
            assert "has_unexpected_duty_member" in query
            assert "pg_has_role(candidate.oid, duty.oid, 'member')" in query
            assert "candidate.prosecdef" in query
            assert "fn_record_equipment_%" in query
            assert args == (
                ingestor._EQUIPMENT_SOURCE_COLLECTOR_DUTY,
                list(ingestor._EQUIPMENT_SOURCE_COLLECTOR_FUNCTIONS),
                list(ingestor._EQUIPMENT_SOURCE_COLLECTOR_TOLERATED_FUNCTIONS),
            )
            assert any("jsonb,boolean,uuid,bigint,text" in signature for signature in args[1])
            # Rule 5 (#1633 release 4): the retired direct-snapshot function is tolerated, never required.
            assert not any("direct_state_snapshot" in signature for signature in args[1])
            assert [s for s in args[2] if "direct_state_snapshot" in s] == list(args[2])
            assert "SELECT 1 FROM required_functions required" in query
            return _safe_equipment_source_attestation()

    class AttestationPool:
        def __init__(self) -> None:
            self.connection = AttestationConnection()
            self.closed = False

        def acquire(self):
            return _Acquire(self.connection)

        async def close(self) -> None:
            self.closed = True

    candidate = AttestationPool()
    observed_kwargs: dict[str, object] = {}

    async def create_pool(**kwargs: object):
        observed_kwargs.update(kwargs)
        return candidate

    monkeypatch.setattr(ingestor.asyncpg, "create_pool", create_pool)
    pool = await ingestor.create_equipment_source_pool()
    assert pool is candidate
    assert observed_kwargs["user"] == ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN
    assert observed_kwargs["max_size"] == 1


@pytest.mark.asyncio
async def test_equipment_source_pool_rejects_wrong_safe_login_before_connect(
    monkeypatch,
) -> None:
    monkeypatch.setenv("DB_USER", "ordinary-owner")
    monkeypatch.setenv(
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_USER",
        "verdify_experiment_randomizer_login",
    )
    monkeypatch.setenv(
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_PASSWORD",
        "bounded-test-password",
    )

    async def forbidden_create_pool(**_kwargs: object):
        raise AssertionError("wrong login must be rejected before connection")

    monkeypatch.setattr(ingestor.asyncpg, "create_pool", forbidden_create_pool)
    assert await ingestor.create_equipment_source_pool() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "unsafe"),
    (
        ("current_user_name", "verdify_experiment_v2_randomizer_login"),
        ("session_user_name", "verdify_experiment_v2_randomizer_login"),
        ("session_user_matches", False),
        ("duty_member", False),
        ("duty_membership_non_admin", False),
        ("login_role_safe", False),
        ("is_superuser", True),
        ("is_database_owner", True),
        ("has_elevated_role_attributes", True),
        ("duty_role_safe", False),
        ("has_other_role_membership", True),
        ("has_unexpected_duty_member", True),
        ("has_managed_object_ownership", True),
        ("schema_usage", False),
        ("has_public_schema_create", True),
        ("has_protected_relation_privilege", True),
        ("has_protected_sequence_privilege", True),
        ("has_unexpected_function_execute", True),
        ("has_required_function_execute", False),
    ),
)
async def test_equipment_source_pool_rejects_each_privilege_escape(
    monkeypatch,
    field: str,
    unsafe: object,
) -> None:
    monkeypatch.setenv("DB_USER", "ordinary-owner")
    monkeypatch.setenv(
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_USER",
        ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN,
    )
    monkeypatch.setenv(
        "VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_PASSWORD",
        "bounded-test-password",
    )

    class UnsafeConnection:
        async def fetchrow(self, _query: str, *_args: object):
            return _safe_equipment_source_attestation(**{field: unsafe})

    class UnsafePool:
        def __init__(self) -> None:
            self.closed = False

        def acquire(self):
            return _Acquire(UnsafeConnection())

        async def close(self) -> None:
            self.closed = True

    candidate = UnsafePool()

    async def create_pool(**_kwargs: object):
        return candidate

    monkeypatch.setattr(ingestor.asyncpg, "create_pool", create_pool)
    with pytest.raises(RuntimeError, match="authority mismatch"):
        await ingestor.create_equipment_source_pool()
    assert candidate.closed


def test_equipment_callback_timestamp_is_receipted_exactly(monkeypatch):
    _prime_source()
    assert ingestor.state.equipment_source_last_device_observed_at is not None
    observed_at = ingestor.state.equipment_source_last_device_observed_at + timedelta(seconds=1)
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: observed_at)
    ingestor.state.key_to_object_id = {1: "heat_1_running"}
    ingestor.state.key_to_type = {1: "binary"}

    ingestor.on_state_change(SimpleNamespace(key=1, state=True))
    pool = _Pool()
    asyncio.run(ingestor.write_equipment_events(pool, observed_at))

    query, rows = pool.connection.calls[0]
    args = rows[0]
    assert "fn_record_equipment_state_source_receipt" in query
    assert args[1] == observed_at
    assert args[2:4] == ("vallery", "esp32-vallery")
    assert args[5] is False
    payload = json.loads(args[4])
    assert payload == [
        {
            "equipment": "heat1",
            "source_observed_at": observed_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "state": True,
        }
    ]
    assert ingestor.state.pending_equipment == []
    assert ingestor.state.pending_equipment_receipts == []


def test_silent_source_does_not_advance_host_clock_receipt():
    _prime_source()
    stale = datetime.now(UTC) - ingestor._COUNTER_DIAGNOSTIC_MAX_AGE - timedelta(seconds=1)
    ingestor.state.equipment_source_last_device_observed_at = stale
    pool = _Pool()

    asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))

    assert pool.connection.calls == []
    assert ingestor.state.equipment_source_last_receipt_at is None


def test_failed_generation_receipt_retries_without_relabel_after_reconnect(monkeypatch):
    _prime_source()
    assert ingestor.state.equipment_source_last_device_observed_at is not None
    observed_at = ingestor.state.equipment_source_last_device_observed_at + timedelta(seconds=1)
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: observed_at)
    ingestor.state.key_to_object_id = {1: "heat_1_running"}
    ingestor.state.key_to_type = {1: "binary"}
    ingestor.on_state_change(SimpleNamespace(key=1, state=True))

    failed = _Pool(fail=True)
    with pytest.raises(OSError, match="database outage"):
        asyncio.run(ingestor.write_equipment_events(failed, observed_at))
    old_receipt = ingestor.state.pending_equipment_receipts[0]
    assert old_receipt.source_connection_generation == 7

    monkeypatch.setattr(ingestor.shared, "transport_generation", 8)
    next_observed_at = observed_at + timedelta(seconds=1)
    _prime_source(next_observed_at)
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: next_observed_at)
    recovered = _Pool()
    asyncio.run(ingestor.write_equipment_events(recovered, observed_at))

    generations = [rows[0][7] for _query, rows in recovered.connection.calls]
    assert generations[0] == 7
    assert 8 in generations
    assert recovered.connection.calls[0][1][0][0] == old_receipt.receipt_id
    assert json.loads(recovered.connection.calls[0][1][0][4])[0]["equipment"] == "heat1"


def test_equal_timestamp_component_handoff_is_atomic_and_not_a_clock_gap(
    monkeypatch,
) -> None:
    observed_at = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
    _prime_source(observed_at - timedelta(seconds=1))
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: observed_at)
    ingestor.state.key_to_object_id = {
        1: "mister___south_wall",
        2: "mister___south_wall__fert__",
    }
    ingestor.state.key_to_type = {1: "switch", 2: "switch"}
    ingestor.state.equipment.update({"mister_south": True, "mister_south_fert": False})

    ingestor.on_state_change(SimpleNamespace(key=1, state=False))
    ingestor.on_state_change(SimpleNamespace(key=2, state=True))
    assert len(ingestor.state.pending_equipment) == 2
    assert not ingestor._equipment_source_gap_pending()

    pool = _Pool()
    asyncio.run(ingestor.write_equipment_events(pool, observed_at))
    args = pool.connection.calls[0][1][0]
    assert args[5] is False
    payload = json.loads(args[4])
    assert {(row["equipment"], row["state"]) for row in payload} == {
        ("mister_south", False),
        ("mister_south_fert", True),
    }
    assert {row["source_observed_at"] for row in payload} == {observed_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}


def test_callback_clock_regression_persists_sticky_gap_on_next_forward_receipt(
    monkeypatch,
) -> None:
    start = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
    _prime_source(start)
    clock = [start]
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: clock[0])
    ingestor.state.key_to_object_id = {1: "heat_1_running"}
    ingestor.state.key_to_type = {1: "binary"}

    initial = _Pool()
    asyncio.run(ingestor.write_equipment_events(initial, start))
    assert initial.connection.calls[0][1][0][5] is False

    clock[0] = start - timedelta(seconds=120)
    ingestor.on_state_change(SimpleNamespace(key=1, state=True))
    clock[0] = start - timedelta(seconds=90)
    ingestor.on_state_change(SimpleNamespace(key=1, state=False))
    assert ingestor.state.equipment_source_last_device_observed_at == start
    assert ingestor.state.pending_equipment == []
    assert ingestor._equipment_source_gap_pending()

    clock[0] = start + timedelta(seconds=30)
    ingestor.on_state_change(SimpleNamespace(key=1, state=True))
    recovered = _Pool()
    asyncio.run(ingestor.write_equipment_events(recovered, clock[0]))
    args = recovered.connection.calls[0][1][0]
    assert args[5] is True
    assert args[7] == 7
    assert ingestor.state.equipment_source_committed_gap_version == (ingestor.state.equipment_source_gap_version)
    assert not ingestor._equipment_source_gap_pending()


def test_new_gap_during_database_await_is_not_cleared_by_older_commit(monkeypatch) -> None:
    observed_at = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
    _prime_source(observed_at)
    monkeypatch.setattr(ingestor, "_equipment_source_now", lambda: observed_at)
    ingestor._mark_equipment_source_gap("before-write")

    class RaceConnection(_Connection):
        async def fetchrow(self, query: str, *args: object):
            self.calls.append((query, [args]))
            ingestor._mark_equipment_source_gap("during-write")
            return {"receipt_id": args[0]}

    class RacePool:
        def __init__(self) -> None:
            self.connection = RaceConnection()

        def acquire(self):
            return _Acquire(self.connection)

    first = RacePool()
    asyncio.run(ingestor.write_equipment_events(first, observed_at))
    assert first.connection.calls[0][1][0][5] is True
    assert ingestor.state.equipment_source_committed_gap_version == 1
    assert ingestor.state.equipment_source_gap_version == 2
    assert ingestor._equipment_source_gap_pending()

    second = _Pool()
    asyncio.run(ingestor.write_equipment_events(second, observed_at))
    assert second.connection.calls[0][1][0][5] is True
    assert not ingestor._equipment_source_gap_pending()


def test_state_event_queue_is_bounded_and_overflow_requests_gap(monkeypatch) -> None:
    monkeypatch.setattr(ingestor, "EQUIPMENT_STATE_EVENT_BUFFER_MAX_ROWS", 1)
    observed_at = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
    _prime_source(observed_at)
    first = ingestor.PendingEquipmentStateEvent(
        observed_at,
        "heat1",
        True,
        ingestor.COUNTER_SOURCE_RUNTIME_INSTANCE_ID,
        7,
        "greenhouse-fw-a",
    )
    second = ingestor.PendingEquipmentStateEvent(
        observed_at + timedelta(seconds=1),
        "heat1",
        False,
        ingestor.COUNTER_SOURCE_RUNTIME_INSTANCE_ID,
        7,
        "greenhouse-fw-a",
    )
    assert ingestor._append_pending_equipment_event(first)
    assert not ingestor._append_pending_equipment_event(second)
    assert ingestor.state.pending_equipment == [first]
    assert ingestor._equipment_source_gap_pending()


@pytest.mark.parametrize(
    ("column", "value"),
    (
        ("runtime_heat1_min", 1_500.01),
        ("runtime_mister_center_h", 25.01),
    ),
)
def test_counter_source_enforces_per_unit_native_bounds(column: str, value: float) -> None:
    _prime_source()
    ingestor._queue_equipment_counter_sample(column, value)
    assert ingestor.state.pending_counter_samples == []
    assert ingestor._equipment_source_gap_pending()


@pytest.mark.parametrize("firmware", ("x" * 513, "firmware-e\u0301"))
def test_invalid_firmware_never_releases_counter_generation(firmware: str) -> None:
    observed_at = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
    _prime_source(observed_at)
    ingestor.state.counter_generation_observations["runtime_heat1_min"] = (
        1.0,
        observed_at,
    )

    assert ingestor._record_diagnostic(
        "firmware_version",
        firmware,
        observed_at + timedelta(seconds=1),
    )

    assert ingestor.state.counter_source_firmware_generation == 0
    assert ingestor.state.counter_source_firmware_observed_at is None
    assert not ingestor.state.counter_generation_ready
    assert "runtime_heat1_min" in ingestor.state.counter_generation_observations
    assert ingestor._equipment_source_gap_pending()


@pytest.fixture
def durable_source(monkeypatch, tmp_path):
    monkeypatch.setenv("VERDIFY_SOURCE_SPOOL_ENABLED", "1")
    monkeypatch.setattr(ingestor, "STATE_DIR", tmp_path)
    monkeypatch.setattr(ingestor, "_source_spool", None)
    yield
    if ingestor._source_spool is not None:
        ingestor._source_spool.close()


def test_durable_counter_process_restart_retains_uuid_and_original_generation(durable_source):
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    original = ingestor.state.pending_counter_samples[0]
    ingestor._source_spool.close()
    ingestor._source_spool = None
    ingestor.state.pending_counter_samples.clear()
    ingestor.shared.transport_generation = 99
    ingestor._restore_source_spool()
    assert ingestor.state.pending_counter_samples == [original]
    assert ingestor._equipment_source_gap_pending()
    assert ingestor.state.equipment_source_last_receipt_at is None
    pool = _Pool()
    asyncio.run(ingestor.write_equipment_counter_samples(pool))
    rows = pool.connection.calls[0][1]
    assert rows[0][0] == original.sample_id
    assert rows[0][1] == original.source_observed_at
    assert rows[0][10] == original.source_connection_generation
    assert ingestor._source_spool.rows() == []


def test_durable_unknown_commit_and_interrupted_replay_keeps_exact_batch(durable_source, monkeypatch):
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    originals = ingestor.state.pending_counter_samples.copy()
    spool = ingestor._durable_source_spool()
    real_ack = spool.acknowledge
    monkeypatch.setattr(spool, "acknowledge", lambda _ids: (_ for _ in ()).throw(OSError("injected local ack failure")))
    pool = _Pool()
    with pytest.raises(OSError, match="ack failure"):
        asyncio.run(ingestor.write_equipment_counter_samples(pool))
    assert ingestor.state.pending_counter_samples == originals
    assert len(spool.rows()) == 1
    monkeypatch.setattr(spool, "acknowledge", real_ack)
    asyncio.run(ingestor.write_equipment_counter_samples(pool))
    assert pool.connection.calls[0][1] == pool.connection.calls[1][1]
    assert spool.rows() == []


def test_durable_event_sealing_is_atomic_and_old_receipt_cannot_make_freshness(durable_source):
    at = datetime(2000, 1, 1, tzinfo=UTC)
    event = ingestor.PendingEquipmentStateEvent(at, "heat1", True, "11111111-1111-4111-8111-111111111111", 2, "old-fw")
    assert ingestor._append_pending_equipment_event(event)
    spool = ingestor._durable_source_spool()
    assert spool.rows()[0][0] == "event"
    receipt = ingestor._new_equipment_receipt(
        source_observed_through=at,
        events=(event,),
        source_runtime_instance_id=event.source_runtime_instance_id,
        source_connection_generation=2,
        firmware_revision="old-fw",
    )
    assert ingestor._append_pending_equipment_receipt(receipt)
    assert [row[0] for row in spool.rows()] == ["receipt"]
    spool.close()
    ingestor._source_spool = None
    ingestor.state.pending_equipment.clear()
    ingestor.state.pending_equipment_receipts.clear()
    ingestor._restore_source_spool()
    assert ingestor.state.pending_equipment_receipts == [receipt]
    asyncio.run(ingestor.write_equipment_events(_Pool(), datetime.now(UTC)))
    assert ingestor.state.equipment_source_last_receipt_at is None
    assert ingestor._equipment_source_gap_pending()
    assert ingestor._source_spool.rows() == []


def _accept_test_receipts(count=2):
    receipts = []
    for day in range(1, count + 1):
        receipt = ingestor._new_equipment_receipt(
            source_observed_through=datetime(2000, 1, day, tzinfo=UTC),
            events=(),
            source_runtime_instance_id="11111111-1111-4111-8111-111111111111",
            source_connection_generation=2,
            firmware_revision="old-fw",
        )
        assert ingestor._append_pending_equipment_receipt(receipt)
        receipts.append(receipt)
    return receipts


def _gap_marker_id(receipt):
    from uuid import UUID, uuid5

    return str(uuid5(UUID(receipt.receipt_id), "quarantine-gap-v1"))


class _RejectReceiptConnection(_Connection):
    def __init__(self, refused, failure):
        super().__init__()
        self.refused, self.failure = refused, failure
        self.committed = []

    async def fetchrow(self, query, *args):
        self.calls.append((query, [args]))
        if args[0] == self.refused:
            raise self.failure
        self.committed.append(args[0])
        return {"receipt_id": args[0]}


def test_poison_receipt_isolated_from_good_neighbours(durable_source):
    import asyncpg

    receipts = _accept_test_receipts(3)
    pool = _Pool()
    pool.connection = _RejectReceiptConnection(receipts[1].receipt_id, asyncpg.CheckViolationError("rejected"))
    for _ in range(2):
        with pytest.raises(asyncpg.CheckViolationError):
            asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
        # The preceding good receipt stays committed and is not retried.
        assert pool.connection.committed == [receipts[0].receipt_id]
        assert ingestor.state.pending_equipment_receipts == receipts[1:]
        assert [r[1] for r in ingestor._source_spool.rows()] == [r.receipt_id for r in receipts[1:]]
    asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
    assert pool.connection.committed == [receipts[0].receipt_id, _gap_marker_id(receipts[1]), receipts[2].receipt_id]
    marker = pool.connection.calls[-2][1][0]
    assert marker[1] == receipts[1].source_observed_through
    assert json.loads(marker[4]) == [] and marker[5] is True
    assert marker[6:] == (receipts[1].source_runtime_instance_id, 2, "old-fw")
    assert ingestor.state.pending_equipment_receipts == []
    assert ingestor._source_spool.rows() == []
    assert ingestor._equipment_source_gap_pending()
    assert ingestor.state.equipment_source_last_receipt_at is None


def test_first_receipt_permanent_rejection_allows_second(durable_source):
    import asyncpg

    receipts = _accept_test_receipts()
    pool = _Pool()
    pool.connection = _RejectReceiptConnection(receipts[0].receipt_id, asyncpg.InvalidTextRepresentationError("bad"))
    for _ in range(2):
        with pytest.raises(asyncpg.InvalidTextRepresentationError):
            asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
    asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
    assert pool.connection.committed == [_gap_marker_id(receipts[0]), receipts[1].receipt_id]
    assert ingestor._source_spool.rows() == []


def test_transient_receipt_error_retains_order_and_original_payload(durable_source):
    import asyncpg

    receipts = _accept_test_receipts()
    original = ingestor._source_spool.rows()
    pool = _Pool()
    pool.connection = _RejectReceiptConnection(receipts[0].receipt_id, asyncpg.UndefinedTableError("release"))
    for _ in range(4):
        with pytest.raises(asyncpg.UndefinedTableError):
            asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
        assert ingestor.state.pending_equipment_receipts == receipts
        assert ingestor._source_spool.rows() == original
    assert pool.connection.committed == []
    recovered = _Pool()
    asyncio.run(ingestor.write_equipment_events(recovered, datetime.now(UTC)))
    assert [rows[0][0] for _, rows in recovered.connection.calls] == [r.receipt_id for r in receipts]


def test_cancellation_after_committed_prefix_retains_only_ordered_tail(durable_source):
    receipts = _accept_test_receipts(3)
    pool = _Pool()
    pool.connection = _RejectReceiptConnection(receipts[1].receipt_id, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
    assert pool.connection.committed == [receipts[0].receipt_id]
    assert ingestor.state.pending_equipment_receipts == receipts[1:]
    assert [row[1] for row in ingestor._source_spool.rows()] == [r.receipt_id for r in receipts[1:]]
    recovered = _Pool()
    asyncio.run(ingestor.write_equipment_events(recovered, datetime.now(UTC)))
    assert [rows[0][0] for _, rows in recovered.connection.calls] == [r.receipt_id for r in receipts[1:]]


def test_receipt_restart_after_quarantine_before_ack(durable_source, monkeypatch):
    import asyncpg

    receipts = _accept_test_receipts()
    pool = _Pool()
    pool.connection = _RejectReceiptConnection(receipts[0].receipt_id, asyncpg.CheckViolationError("rejected"))
    for _ in range(2):
        with pytest.raises(asyncpg.CheckViolationError):
            asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
    spool = ingestor._source_spool
    monkeypatch.setattr(spool, "acknowledge", lambda _: (_ for _ in ()).throw(OSError("ack interrupted")))
    with pytest.raises(OSError):
        asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
    spool.close()
    ingestor._source_spool = None
    ingestor.state.pending_equipment_receipts.clear()
    ingestor._restore_source_spool()
    recovered = _Pool()
    asyncio.run(ingestor.write_equipment_events(recovered, datetime.now(UTC)))
    assert [rows[0][0] for _, rows in recovered.connection.calls] == [
        _gap_marker_id(receipts[0]),
        receipts[1].receipt_id,
    ]
    # The gap marker's uncertain commit replays the exact UUID and envelope.
    assert recovered.connection.calls[0] == pool.connection.calls[-1]
    assert ingestor._source_spool.rows() == []
    assert ingestor._equipment_source_gap_pending()


def test_refused_gap_marker_keeps_archived_receipt_and_ordered_tail(durable_source, caplog):
    import asyncpg

    receipts = _accept_test_receipts()
    original = ingestor._source_spool.rows()

    class InvalidEnvelope(_Connection):
        async def fetchrow(self, query, *args):
            self.calls.append((query, [args]))
            raise asyncpg.CheckViolationError("envelope also refused")

    pool = _Pool()
    pool.connection = InvalidEnvelope()
    for _ in range(4):
        with pytest.raises(asyncpg.CheckViolationError):
            asyncio.run(ingestor.write_equipment_events(pool, datetime.now(UTC)))
        assert ingestor._source_spool.rows() == original
        assert ingestor.state.pending_equipment_receipts == receipts
    assert [rows[0][0] for _, rows in pool.connection.calls] == (
        [receipts[0].receipt_id] * 3 + [_gap_marker_id(receipts[0])] * 2
    )
    assert "gap marker awaits replay; ordered tail retained" in caplog.text
    assert ingestor.state.equipment_source_last_receipt_at is None


def test_quarantined_receipt_and_gap_marker_never_fanout_or_confirm(durable_source, monkeypatch):
    import asyncpg

    at = datetime(2000, 1, 1, tzinfo=UTC)
    ingestor._mark_equipment_source_gap("prior-gap")
    event = ingestor.PendingEquipmentStateEvent(
        at, "heat1", True, ingestor.COUNTER_SOURCE_RUNTIME_INSTANCE_ID, 7, "test-fw"
    )
    receipt = ingestor._new_equipment_receipt(
        source_observed_through=at,
        events=(event,),
        source_runtime_instance_id=event.source_runtime_instance_id,
        source_connection_generation=7,
        firmware_revision="test-fw",
    )
    assert ingestor._append_pending_equipment_receipt(receipt)
    ingestor.state.diagnostics["firmware_version"] = "test-fw"
    published = []
    monkeypatch.setattr(ingestor, "_fanout_publish", lambda *args: published.append(args))
    pool = _Pool()
    pool.connection = _RejectReceiptConnection(receipt.receipt_id, asyncpg.CheckViolationError("rejected"))
    for _ in range(2):
        with pytest.raises(asyncpg.CheckViolationError):
            asyncio.run(ingestor.write_equipment_events(pool, at))
    asyncio.run(ingestor.write_equipment_events(pool, at))
    assert published == []
    assert ingestor.state.equipment_source_committed_gap_version == 0
    assert ingestor.state.equipment_source_last_receipt_at is None
    assert ingestor._equipment_source_gap_pending()


def test_durable_retired_direct_snapshot_row_is_acknowledged_and_dropped(durable_source):
    # The experiment-v2 direct state snapshot is retired (#1649): a record a
    # previous release left in the spool is acknowledged on restore, never replayed.
    spool = ingestor._durable_source_spool()
    spool.put("snapshot", "11111111-1111-4111-8111-111111111111", {"snapshot_id": "retired"})
    spool.close()
    ingestor._source_spool = None
    ingestor._restore_source_spool()
    assert ingestor._source_spool.rows() == []
    assert not hasattr(ingestor.state, "pending_direct_state_snapshots")


def test_durable_full_queue_rejects_new_event_without_losing_previous(durable_source, monkeypatch):
    monkeypatch.setenv("SOURCE_SPOOL_MAX_ROWS", "1")
    at = datetime(2000, 1, 1, tzinfo=UTC)
    first = ingestor.PendingEquipmentStateEvent(at, "heat1", True, "11111111-1111-4111-8111-111111111111", 2, "old-fw")
    second = ingestor.PendingEquipmentStateEvent(
        at, "heat1", False, "11111111-1111-4111-8111-111111111111", 2, "old-fw"
    )
    assert ingestor._append_pending_equipment_event(first)
    assert not ingestor._append_pending_equipment_event(second)
    assert ingestor.state.pending_equipment == [first]
    assert ingestor._equipment_source_gap_pending()
    assert [row[1] for row in ingestor._source_spool.rows()] == [first.event_id]


@pytest.mark.parametrize("cancel", [False, True])
def test_durable_database_interruption_survives_process_state_loss(durable_source, cancel):
    _prime_source()
    ingestor._queue_equipment_counter_sample("runtime_heat1_min", 1.0)
    original = ingestor.state.pending_counter_samples[0]
    expected = asyncio.CancelledError if cancel else OSError
    with pytest.raises(expected):
        asyncio.run(ingestor.write_equipment_counter_samples(_Pool(fail=not cancel, cancel=cancel)))
    assert ingestor.state.pending_counter_samples == [original]
    ingestor._source_spool.close()
    ingestor._source_spool = None
    ingestor.state.pending_counter_samples.clear()
    ingestor._restore_source_spool()
    assert ingestor.state.pending_counter_samples == [original]
    asyncio.run(ingestor.write_equipment_counter_samples(_Pool()))
    assert ingestor._source_spool.rows() == []


def test_controller_health_readings_store_null_for_an_unusable_value(monkeypatch):
    """Migration 314's health columns: a NaN or unusable reading is stored as NULL (not the last value, not 0) and
    never fails the diagnostics row; whole integer readings arrive as int and the gap log state as text."""
    monkeypatch.setattr(ingestor.state, "diagnostics", {})
    assert ingestor._record_diagnostic("nvs_used_entries", 120.0)
    assert ingestor._record_diagnostic("free_heap_minute_low", 38.5)
    assert ingestor._record_diagnostic("gap_log_state", "off: nvs_slow")
    assert ingestor._record_diagnostic("sensor_degraded_active", 0.0)
    assert ingestor.state.diagnostics == {
        "nvs_used_entries": 120,
        "heap_min_free_minute_kb": 38.5,
        "gap_log_state": "off: nvs_slow",
        "sensor_degraded_active": 0,
    }
    for obj_id in ("nvs_used_entries", "free_heap_minute_low", "sensor_degraded_active"):
        assert ingestor._record_diagnostic(obj_id, float("nan"))
    assert ingestor._record_diagnostic("nvs_free_entries", 2.5)
    assert ingestor.state.diagnostics == {"gap_log_state": "off: nvs_slow"}
    row = ingestor.Diagnostics.model_validate({"ts": datetime.now(UTC), **ingestor.state.diagnostics})
    assert row.nvs_used_entries is None and row.gap_log_state == "off: nvs_slow"


def test_af9b_health_counters_reach_their_columns_as_integers_and_nan_as_null(monkeypatch):
    """RULINGS AF9(b): the third flash's three read-only counters (contracts/metrics-coverage 2.1a names)."""
    monkeypatch.setattr(ingestor.state, "diagnostics", {})
    assert ingestor.DIAGNOSTIC_MAP["loop_stack_high_water"] == "loop_stack_high_water_b"
    assert ingestor._record_diagnostic("loop_stack_high_water", 1840.0)
    assert ingestor._record_diagnostic("wifi_disconnect_count", 3.0)
    assert ingestor._record_diagnostic("api_client_count", 2.0)
    assert ingestor.state.diagnostics == {
        "loop_stack_high_water_b": 1840,
        "wifi_disconnect_count": 3,
        "api_client_count": 2,
    }
    row = ingestor.Diagnostics.model_validate({"ts": datetime.now(UTC), **ingestor.state.diagnostics})
    assert (row.loop_stack_high_water_b, row.wifi_disconnect_count, row.api_client_count) == (1840, 3, 2)
    for obj_id in ("loop_stack_high_water", "wifi_disconnect_count", "api_client_count"):
        assert ingestor._record_diagnostic(obj_id, float("nan"))
    assert ingestor.state.diagnostics == {}
    assert not (
        {"loop_stack_high_water_b", "wifi_disconnect_count", "api_client_count"} & ingestor.CARRIED_DIAGNOSTIC_COLUMNS
    )
