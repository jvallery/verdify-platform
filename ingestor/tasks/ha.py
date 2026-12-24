"""tasks.ha — split from the monolithic tasks.py (issue #46).

Behaviour-preserving extraction; bodies are byte-identical to the
original module. The tasks package __init__ re-exports the public
surface so every `from tasks import X` still resolves.
"""

import os

from shelly_energy import INSERT_SQL as SHELLY_INSERT_SQL
from shelly_energy import WRITE_FIELDS
from shelly_modbus import build_sample as build_modbus_sample
from shelly_modbus import read_registers, unavailable_sample

from ._common import (
    _HA_STATE_FILE,
    _HYDRO_MAP,
    _LIGHT_ENTITIES,
    _OCCUPANCY_ENTITIES,
    HA_TOKEN_FILE,
    LEAK_CLEAR_GPM,
    LEAK_DWELL_TICKS,
    LEAK_TRIGGER_GPM,
    UTC,
    ClimateRow,
    EquipmentStateEvent,
    ValidationError,
    _fetch_ha_batch,
    _ha_prev_state,
    _ha_state,
    _leak_counter,
    _leak_state,
    _load_token,
    asyncio,
    asyncpg,
    datetime,
    expire_occupancy_latch,
    json,
    log,
    sync_occupancy_state,
    update_latest_climate_row,
)


async def water_flowing_sync(pool: asyncpg.Pool) -> None:
    global _leak_counter, _leak_state
    async with pool.acquire() as conn:
        flow = await conn.fetchval("SELECT flow_gpm FROM climate WHERE flow_gpm IS NOT NULL ORDER BY ts DESC LIMIT 1")
        flow = float(flow) if flow is not None else 0.0

        # water_flowing
        flowing = flow > 0.05
        current = await conn.fetchval(
            "SELECT state FROM equipment_state WHERE equipment = 'water_flowing' ORDER BY ts DESC LIMIT 1"
        )
        if current is None or flowing != current:
            await conn.execute(
                "INSERT INTO v_runtime_equipment_state_write (ts, equipment, state) VALUES (NOW(), 'water_flowing', $1)",
                flowing,
            )

        # leak_detected — hysteresis: use tighter clear threshold while latched
        effective_threshold = LEAK_CLEAR_GPM if _leak_state else LEAK_TRIGGER_GPM
        leak_candidate = False
        if flow > effective_threshold:
            valve_names = [
                "mister_south",
                "mister_west",
                "mister_center",
                "mister_any",
                "drip_wall",
                "drip_center",
                "mister_south_fert",
                "mister_west_fert",
                "drip_wall_fert",
                "drip_center_fert",
                "fert_master_valve",
                # #1381: the fogger draws from the same meter (the controller's
                # bs_leak_detected already counts fog_rly as a valve).
                "fog",
            ]
            ph = ", ".join(f"${i + 1}" for i in range(len(valve_names)))
            any_open = await conn.fetchval(
                f"""
                SELECT bool_or(sub.state) FROM (
                    SELECT DISTINCT ON (equipment) state
                    FROM equipment_state WHERE equipment IN ({ph})
                    ORDER BY equipment, ts DESC
                ) sub
            """,
                *valve_names,
            )
            if not any_open:
                leak_candidate = True

        _leak_counter = (_leak_counter + 1) if leak_candidate else 0
        leak = _leak_counter >= LEAK_DWELL_TICKS

        current_leak = await conn.fetchval(
            "SELECT state FROM equipment_state WHERE equipment = 'leak_detected' ORDER BY ts DESC LIMIT 1"
        )
        if current_leak is None or leak != current_leak:
            await conn.execute(
                "INSERT INTO v_runtime_equipment_state_write (ts, equipment, state) VALUES (NOW(), 'leak_detected', $1)",
                leak,
            )
        _leak_state = leak


async def water_meter_materialize(pool: asyncpg.Pool) -> None:
    """Advance the idempotent cumulative-meter event ledger (#437)."""
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM public.fn_runtime_materialize_water_meter_events('vallery', now())")
    if row is None:
        log.error("water_meter_materialize: materializer returned no status row")
        return
    status = row["ledger_status"]
    message = "water_meter_materialize: processed=%s events=%s through=%s status=%s"
    args = (
        row["processed_sample_count"],
        row["event_rows_upserted"],
        row["materialized_through"],
        status,
    )
    if status in {"stale", "unavailable"}:
        log.warning(message, *args)
    else:
        log.info(message, *args)


_shelly_previous_sources = (None, None)


async def shelly_sync(pool: asyncpg.Pool) -> None:
    global _shelly_previous_sources
    loop = asyncio.get_running_loop()
    try:
        identity, registers = await loop.run_in_executor(
            None, read_registers, os.environ.get("VERDIFY_SHELLY_MODBUS_HOST")
        )
        sample = build_modbus_sample(identity, registers, datetime.now(UTC), _shelly_previous_sources)
    except (OSError, ValueError):
        # Preserve a gap row on transport/identity/protocol failure; never attach
        # a new observation clock to cached HA watts or an old successful read.
        sample = unavailable_sample(datetime.now(UTC))
    async with pool.acquire() as conn:
        await conn.execute(SHELLY_INSERT_SQL, *(getattr(sample, field) for field in WRITE_FIELDS))
    _shelly_previous_sources = tuple(
        source if quality == "ok" else previous
        for source, quality, previous in zip(
            (sample.ch0_source_ts, sample.ch1_source_ts),
            (sample.ch0_quality, sample.ch1_quality),
            _shelly_previous_sources,
            strict=True,
        )
    )
    log.info(
        "shelly_source_sample revision=%s ch0=%s ch1=%s source0=%s source1=%s observed=%s",
        sample.measurement_revision,
        sample.ch0_quality,
        sample.ch1_quality,
        sample.ch0_source_ts,
        sample.ch1_source_ts,
        sample.ts,
    )


async def ha_sensor_sync(pool: asyncpg.Pool) -> None:
    """Poll the three reads Home Assistant keeps (D-IRP-24, irrigation §7).

    The Lutron grow-light readback, the YINMIK hydro probe (until #1183) and the
    Frigate occupancy sensor. Nothing else is requested from Home Assistant.
    """
    global _ha_prev_state
    token = _load_token(HA_TOKEN_FILE)
    all_eids = list(_LIGHT_ENTITIES) + list(_HYDRO_MAP) + list(_OCCUPANCY_ENTITIES)
    loop = asyncio.get_event_loop()
    states = await loop.run_in_executor(None, _fetch_ha_batch, token, all_eids)
    if not states:
        await expire_occupancy_latch(pool, "ha_sensor_sync")
        return

    # Load previous state on first run
    if not _ha_prev_state and _HA_STATE_FILE.exists():
        _ha_prev_state = json.loads(_HA_STATE_FILE.read_text())

    now = datetime.now(UTC)
    new_state = dict(_ha_prev_state)
    occupancy_observations: list[tuple[bool, datetime, datetime | None]] = []

    async with pool.acquire() as conn:
        # Hydro probe → climate, merged into the latest ESP32 climate row.
        climate_cols = {}
        for eid, (col, conv) in _HYDRO_MAP.items():
            ha = _ha_state(states, eid)
            if ha is None:
                continue
            val = ha.as_float()
            if val is not None:
                climate_cols[col] = conv(val) if conv else val
        if climate_cols:
            try:
                ClimateRow.model_validate({"ts": now, **climate_cols})
            except ValidationError as e:
                log.error("HA climate overlay failed schema validation: %s", e)
                climate_cols = {}
        if climate_cols:
            await update_latest_climate_row(conn, climate_cols)

        # Grow lights → equipment_state. Record every HA poll so lighting
        # traceability can prove physical state after OTA even if a relay held.
        for eid, equip in _LIGHT_ENTITIES.items():
            ha = _ha_state(states, eid)
            if ha is None or not ha.is_available:  # an unreachable switch is not a lamp that is off
                continue
            is_on = ha.state == "on"
            changed = new_state.get(eid) != is_on
            try:
                EquipmentStateEvent(ts=now, equipment=equip, state=is_on)
            except ValidationError as e:
                log.error("Light event skipped (validation failed: %s)", e)
                continue
            await conn.execute(
                "INSERT INTO v_runtime_equipment_state_write (ts, equipment, state) VALUES ($1, $2, $3)",
                now,
                equip,
                is_on,
            )
            if changed:
                log.info("Light: %s → %s", equip, "ON" if is_on else "OFF")
            new_state[eid] = is_on

        # Occupancy → latched system_state + ESP32 occupancy switch. The Frigate
        # sensor through HA is the only input (decisions Round 2b A). Every poll
        # that sees it available is an observation: ON re-extends the latch from
        # the poll time, capped at OCCUPANCY_VISIT_MAX_MIN after the ON edge
        # (HA last_changed); OFF releases at once. An unavailable sensor records
        # nothing, so expire_occupancy_latch() below ends the hold
        # OCCUPANCY_LATCH_MIN after the last ON poll.
        for eid, entity in _OCCUPANCY_ENTITIES.items():
            ha = _ha_state(states, eid)
            if ha is None or not ha.is_available:
                continue
            val = "occupied" if ha.state == "on" else "empty"
            key = f"occupancy_{entity}"
            if new_state.get(key) != val:
                log.info("Occupancy: %s (via HA)", val)
            if val == "empty":
                occupancy_observations.append((False, now, None))
            elif ha.last_changed is not None:
                occupancy_observations.append((True, now, ha.last_changed))
            elif new_state.get(key) != val:
                # No ON edge from HA: latch once from this first ON poll and
                # let later ON polls leave it to expire (no unbounded hold).
                occupancy_observations.append((True, now, now))
            new_state[key] = val

    for occupied, observed_at, visit_started_at in occupancy_observations:
        await sync_occupancy_state(
            pool,
            occupied,
            "ha_sensor_sync",
            observed_at=observed_at,
            visit_started_at=visit_started_at,
        )
    await expire_occupancy_latch(pool, "ha_sensor_sync")

    _ha_prev_state = new_state
    _HA_STATE_FILE.write_text(json.dumps(new_state))
