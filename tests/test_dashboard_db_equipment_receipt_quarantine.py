"""A quarantined receipt leaves a real SQL continuity gap before its immutable tail."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import asyncpg
import pytest
from campaign_schema import OWNER

ROOT = Path(__file__).resolve().parents[1]


def test_quarantine_marker_preserves_chain_and_replays_identically(campaign_dsn, monkeypatch):
    # These satisfy import-time config only; every connection uses campaign_dsn.
    for name in ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_PORT", "DB_NAME"):
        monkeypatch.setenv(name, "1")
    monkeypatch.syspath_prepend(str(ROOT / "ingestor"))
    import ingestor

    greenhouse = "receipt-quarantine-test"
    device = "test-controller"
    monkeypatch.setattr(ingestor, "GREENHOUSE_ID", greenhouse)
    monkeypatch.setattr(ingestor, "DEVICE_ID", device)

    async def body():
        owner = await asyncpg.connect(campaign_dsn, user=OWNER)
        try:
            await owner.execute(
                "INSERT INTO public.greenhouses (id, name) VALUES ($1, 'Receipt quarantine fixture')", greenhouse
            )
            start = await owner.fetchval("SELECT now() - interval '2 minutes'")
            runtime = str(uuid4())

            def receipt(seconds, equipment, state):
                observed_at = start + timedelta(seconds=seconds)
                event = ingestor.PendingEquipmentStateEvent(observed_at, equipment, state, runtime, 1, "test-firmware")
                return ingestor.PendingEquipmentStateReceipt(
                    receipt_id=str(uuid4()),
                    source_observed_through=observed_at,
                    events=(event,),
                    source_runtime_instance_id=runtime,
                    source_connection_generation=1,
                    firmware_revision="test-firmware",
                    gap_requested=False,
                    gap_version=0,
                )

            first = receipt(0, "heat1", True)
            poisoned = receipt(20, "invalid-stream", True)
            tail = receipt(40, "heat1", False)
            marker_id = uuid5(UUID(poisoned.receipt_id), "quarantine-gap-v1")
            marker_query = "SELECT * FROM public.equipment_state_source_receipts WHERE receipt_id = $1"

            async with asyncpg.create_pool(
                campaign_dsn, user=ingestor._EQUIPMENT_SOURCE_COLLECTOR_LOGIN, min_size=1, max_size=1
            ) as pool:
                await ingestor._store_equipment_receipt(pool, first)
                # Exercise the server's actual P0001 rejection. The Python model
                # would reject this unknown stream before sending the SQL.
                async with pool.acquire() as conn:
                    with pytest.raises(
                        asyncpg.RaiseError, match="equipment state receipt event stream is invalid"
                    ) as bad:
                        async with conn.transaction():
                            await conn.fetchrow(
                                "SELECT * FROM public.fn_record_equipment_state_source_receipt("
                                "$1::uuid,$2::timestamptz,$3::text,$4::text,$5::jsonb,"
                                "$6::boolean,$7::uuid,$8::bigint,$9::text)",
                                poisoned.receipt_id,
                                poisoned.source_observed_through,
                                greenhouse,
                                device,
                                json.dumps(
                                    [
                                        {
                                            "equipment": poisoned.events[0].equipment,
                                            "state": poisoned.events[0].state,
                                            "source_observed_at": poisoned.events[0].source_observed_at.isoformat(),
                                        }
                                    ]
                                ),
                                poisoned.gap_requested,
                                poisoned.source_runtime_instance_id,
                                poisoned.source_connection_generation,
                                poisoned.firmware_revision,
                            )
                    assert bad.value.sqlstate == "P0001"

                # Production builds the empty marker from the original poisoned
                # envelope, without validating or rewriting its refused events.
                await ingestor._store_equipment_receipt(pool, poisoned, quarantine_gap=True)
                original_marker = await owner.fetchrow(marker_query, marker_id)
                assert original_marker is not None
                assert original_marker["gap_requested"] is True
                assert original_marker["gap_before"] is True
                assert original_marker["gap_reason"] == "collector_reported_gap"
                assert original_marker["event_count"] == 0
                assert json.loads(original_marker["events_canonical"]) == []
                assert original_marker["source_observed_through"] == poisoned.source_observed_through
                assert original_marker["source_runtime_instance_id"] == UUID(runtime)
                assert original_marker["source_connection_generation"] == poisoned.source_connection_generation
                assert original_marker["firmware_revision"] == poisoned.firmware_revision
                assert original_marker["greenhouse_id"] == greenhouse
                assert original_marker["device_id"] == device

                await ingestor._store_equipment_receipt(pool, tail)
                # Simulate an unknown marker commit, including retry after C:
                # every stored field (sequence, recorded_at and hashes) is stable.
                await ingestor._store_equipment_receipt(pool, poisoned, quarantine_gap=True)
                assert await owner.fetchrow(marker_query, marker_id) == original_marker

                with pytest.raises(asyncpg.RaiseError, match="retry differs from immutable source input"):
                    await ingestor._store_equipment_receipt(
                        pool,
                        replace(
                            poisoned, source_observed_through=poisoned.source_observed_through + timedelta(seconds=1)
                        ),
                        quarantine_gap=True,
                    )

                # Even repairing the stream cannot insert the old event after
                # its gap marker. The archive is not an unconditional replay log.
                repaired = replace(poisoned, events=(replace(poisoned.events[0], equipment="heat1"),))
                with pytest.raises(asyncpg.RaiseError, match="event is outside its source interval") as replay:
                    await ingestor._store_equipment_receipt(pool, repaired)
                assert replay.value.sqlstate == "P0001"

            chain = await owner.fetch(
                "SELECT * FROM public.equipment_state_source_receipts "
                "WHERE source_runtime_instance_id = $1 ORDER BY source_sequence",
                UUID(runtime),
            )
            assert [row["receipt_id"] for row in chain] == [UUID(first.receipt_id), marker_id, UUID(tail.receipt_id)]
            assert [row["source_sequence"] for row in chain] == [1, 2, 3]
            assert chain[1]["previous_receipt_sha256"] == chain[0]["receipt_sha256"]
            assert chain[2]["previous_receipt_sha256"] == chain[1]["receipt_sha256"]
            assert chain[2]["gap_requested"] is tail.gap_requested is False
            assert chain[2]["gap_before"] is False
            assert chain[2]["source_observed_through"] == tail.source_observed_through
            assert not await owner.fetchval(
                "SELECT EXISTS (SELECT 1 FROM public.equipment_state_source_receipts WHERE receipt_id = $1)",
                UUID(poisoned.receipt_id),
            )
            events = await owner.fetch(
                "SELECT ts, equipment, state FROM public.equipment_state WHERE greenhouse_id = $1 ORDER BY ts",
                greenhouse,
            )
            assert [tuple(row) for row in events] == [
                (first.source_observed_through, "heat1", True),
                (tail.source_observed_through, "heat1", False),
            ]
        finally:
            await owner.close()

    asyncio.run(body())
