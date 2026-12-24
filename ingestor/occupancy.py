"""Occupancy bridge actions for Frigate/Sentinel greenhouse presence."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta

import asyncpg
from db_wait import within
from esp32_push import push_occupancy_to_esp32
from quiet_mode import iso_utc, parse_iso_utc

from verdify_schemas import SystemStateRow

log = logging.getLogger("occupancy")

OCCUPANCY_ENTITY = "occupancy"
OCCUPANCY_LAST_DETECTED_ENTITY = "occupancy_last_detected"
OCCUPANCY_UNTIL_ENTITY = "occupancy_until"
OCCUPANCY_SOURCE_ENTITY = "occupancy_source"
OCCUPANCY_TIMEOUT_REASON_ENTITY = "occupancy_timeout_reason"
OCCUPANCY_LATCH_MIN = int(os.environ.get("OCCUPANCY_LATCH_MIN", "15"))
# A visit holds the mist for at most this long after its ON edge, however many
# ON polls re-extend the latch. It matches the firmware occupancy fail-safe
# (firmware/greenhouse/controls.yaml, OCCUPANCY_FAILSAFE_MS = 60 min).
OCCUPANCY_VISIT_MAX_MIN = int(os.environ.get("OCCUPANCY_VISIT_MAX_MIN", "60"))
# How long a sighting waits for the database before the controller is told without it.
OCCUPANCY_DB_WAIT_S = 10.0
OCCUPANCY_STATE_ENTITIES = (
    OCCUPANCY_ENTITY,
    OCCUPANCY_LAST_DETECTED_ENTITY,
    OCCUPANCY_UNTIL_ENTITY,
    OCCUPANCY_SOURCE_ENTITY,
)

# Until when the controller was last told to hold, recorded or not; None after it was told that nobody is there.
_held_until: datetime | None = None


async def _fetch_system_state(conn: asyncpg.Connection, entities: tuple[str, ...]) -> dict[str, str]:
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (entity) entity, value
        FROM system_state
        WHERE entity = ANY($1::text[])
        ORDER BY entity, ts DESC
        """,
        list(entities),
    )
    return {row["entity"]: row["value"] for row in rows}


async def _insert_system_state(conn: asyncpg.Connection, entity: str, value: str) -> None:
    SystemStateRow(ts=datetime.now(UTC), entity=entity, value=value)
    await conn.execute(
        "INSERT INTO v_runtime_system_state_write (ts, entity, value) VALUES (now(), $1, $2)",
        entity,
        value,
    )


def _as_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _effective_occupancy_from_state(state: dict[str, str], now: datetime | None = None) -> bool:
    if state.get(OCCUPANCY_ENTITY) != "occupied":
        return False
    until = parse_iso_utc(state.get(OCCUPANCY_UNTIL_ENTITY))
    return until is not None and until > (now or datetime.now(UTC))


def _latch_end(observed_at: datetime | None, visit_started_at: datetime | None) -> datetime:
    end = _as_utc(observed_at) + timedelta(minutes=OCCUPANCY_LATCH_MIN)
    if visit_started_at is not None:
        end = min(end, _as_utc(visit_started_at) + timedelta(minutes=OCCUPANCY_VISIT_MAX_MIN))
    return end


async def _record_occupancy_observation(
    conn: asyncpg.Connection,
    occupied: bool,
    source: str,
    observed_at: datetime | None = None,
    visit_started_at: datetime | None = None,
) -> tuple[bool, datetime]:
    """Persist a raw occupancy observation and return the effective latched state.

    An occupied observation latches until ``observed_at + OCCUPANCY_LATCH_MIN``;
    an empty one releases only a latch that has already run out (#1370).
    With ``visit_started_at`` (the sensor's ON edge) the latch is also capped at
    ``visit_started_at + OCCUPANCY_VISIT_MAX_MIN``, so a sensor that stays ON
    cannot hold the mist indefinitely.
    """
    now = datetime.now(UTC)
    await _insert_system_state(conn, OCCUPANCY_SOURCE_ENTITY, source)

    if not occupied:
        # #1370: an empty reading does not cut a live latch short. The latch runs
        # OCCUPANCY_LATCH_MIN past the last detection, so the controller's
        # occupancy lights (and the mist hold) return to automatic 15 min after
        # the last sighting, and a camera that loses someone behind the plants
        # for a moment does not switch the lights off.
        state = await _fetch_system_state(conn, (OCCUPANCY_ENTITY, OCCUPANCY_UNTIL_ENTITY))
        held_until = parse_iso_utc(state.get(OCCUPANCY_UNTIL_ENTITY))
        if state.get(OCCUPANCY_ENTITY) == "occupied" and held_until is not None and held_until > now:
            return True, held_until
        await _insert_system_state(conn, OCCUPANCY_UNTIL_ENTITY, iso_utc(now))
        await _insert_system_state(conn, OCCUPANCY_ENTITY, "empty")
        await _insert_system_state(conn, OCCUPANCY_TIMEOUT_REASON_ENTITY, f"released:{source}")
        return False, now

    detected_at = _as_utc(observed_at)
    expires_at = _latch_end(detected_at, visit_started_at)
    await _insert_system_state(conn, OCCUPANCY_LAST_DETECTED_ENTITY, iso_utc(detected_at))
    await _insert_system_state(conn, OCCUPANCY_UNTIL_ENTITY, iso_utc(expires_at))

    if expires_at <= now:
        await _insert_system_state(conn, OCCUPANCY_ENTITY, "empty")
        await _insert_system_state(conn, OCCUPANCY_TIMEOUT_REASON_ENTITY, f"stale_detection:{source}")
        return False, expires_at

    await _insert_system_state(conn, OCCUPANCY_ENTITY, "occupied")
    return True, expires_at


def _still_held(now: datetime) -> bool:
    return _held_until is not None and _held_until > now


async def sync_occupancy_state(
    pool: asyncpg.Pool,
    occupied: bool,
    source: str,
    observed_at: datetime | None = None,
    visit_started_at: datetime | None = None,
) -> None:
    """Record occupancy, latch fresh detections, and push the effective state to ESP32.

    A sighting reaches the controller even when the database is away: the mist hold protects a person, so it does not
    depend on the record. The error is raised all the same, after the push.
    """
    global _held_until

    async def record() -> tuple[bool, datetime]:
        async with pool.acquire() as conn:
            return await _record_occupancy_observation(conn, occupied, source, observed_at, visit_started_at)

    try:
        effective, until = await within(OCCUPANCY_DB_WAIT_S, record())
    except Exception:
        now, until = datetime.now(UTC), _latch_end(observed_at, visit_started_at)
        if occupied and until > now:
            _held_until = max(until, _held_until) if _still_held(now) else until
            log.warning("Occupancy: occupied via %s not recorded; latched until %s", source, iso_utc(_held_until))
            await push_occupancy_to_esp32(True, source)
        raise

    if _still_held(datetime.now(UTC)):
        # The database may not know of this hold, or of an earlier end of it.
        effective, until = True, max(until, _held_until) if effective else _held_until
    _held_until = until if effective else None

    if not occupied and effective:
        log.info("Occupancy: empty reading via %s; latch holds until %s", source, iso_utc(until))
    elif occupied and not effective:
        log.warning("Occupancy: stale occupied observation via %s expired at %s; pushing empty", source, iso_utc(until))
    elif effective:
        log.info("Occupancy: occupied via %s; latched until %s", source, iso_utc(until))
    else:
        log.info("Occupancy: empty via %s", source)

    await push_occupancy_to_esp32(effective, source)


async def expire_occupancy_latch(pool: asyncpg.Pool, source: str = "occupancy_watchdog") -> bool:
    """Fail safe to empty if no fresh occupied detection extends the latch, with or without the database."""
    global _held_until
    now = datetime.now(UTC)

    async def expire_record() -> tuple[bool, datetime | None]:
        async with pool.acquire() as conn:
            state = await _fetch_system_state(conn, OCCUPANCY_STATE_ENTITIES)
            until = parse_iso_utc(state.get(OCCUPANCY_UNTIL_ENTITY))
            if state.get(OCCUPANCY_ENTITY) != "occupied":
                return False, None
            if until is not None and until > now:
                return False, until
            await _insert_system_state(conn, OCCUPANCY_ENTITY, "empty")
            await _insert_system_state(conn, OCCUPANCY_TIMEOUT_REASON_ENTITY, f"expired:{source}")
            return True, None

    ended = _held_until is not None and _held_until <= now
    recorded_until = None
    try:
        record_ended, recorded_until = await within(OCCUPANCY_DB_WAIT_S, expire_record())
        ended = ended or record_ended
        if recorded_until is not None and not _still_held(now):
            _held_until = recorded_until  # after a restart: the end then comes without the database, too
    finally:
        expired = ended and not _still_held(now)
        if expired:
            _held_until = None
            log.warning("Occupancy: latch expired without fresh detection; pushing empty via %s", source)
            await push_occupancy_to_esp32(False, source)
    return expired


async def refresh_latest_occupancy_state(pool: asyncpg.Pool, source: str) -> None:
    """Replay the latest effective occupancy after ESP32 API reconnect."""

    async def read() -> dict[str, str]:
        async with pool.acquire() as conn:
            return await _fetch_system_state(conn, OCCUPANCY_STATE_ENTITIES)

    try:
        if await expire_occupancy_latch(pool, source):
            return
        state = await within(OCCUPANCY_DB_WAIT_S, read())
    except Exception:
        if _still_held(datetime.now(UTC)):
            log.warning("Occupancy: replaying occupied via %s without the database", source)
            await push_occupancy_to_esp32(True, source)
        raise
    effective = _effective_occupancy_from_state(state) or _still_held(datetime.now(UTC))
    if effective:
        log.info("Occupancy: replaying occupied via %s; latch until %s", source, state.get(OCCUPANCY_UNTIL_ENTITY))
    elif state.get(OCCUPANCY_ENTITY) in {"occupied", "empty"}:
        log.info("Occupancy: replaying empty via %s", source)
    else:
        return

    await push_occupancy_to_esp32(effective, source)
