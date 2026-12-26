"""The gap replay writer's SQL on production's schema, as the ingestor's login.

tests/test_gap_replay.py uses a stand-in connection, so it cannot see how PostgreSQL types a parameter. This file runs
write_quarter() and write_pass() unchanged through the write views, with the ledger and the marks on data_gaps.
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import campaign_schema as campaign
import pytest

ROOT = Path(__file__).resolve().parents[1]
INGESTOR_PATH = str(ROOT / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

import gap_replay  # noqa: E402

from verdify_schemas.gap_replay import (  # noqa: E402
    FLAG_CLOCK_TRUSTED,
    RELAYS,
    ClimateRecord,
    PassBegin,
    QuarterHeader,
    Transition,
)

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

VALID = 0b111  # indoor, humidity and outdoor valid


class _Pool:
    """write_pass() takes a pool; this one hands out the test's real connection."""

    def __init__(self, conn) -> None:
        self._conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self._conn


def scenario(dsn, body):
    """Run ``body(conn, ingestor, epoch)`` on emptied tables: the owner, the service's login and a minute an hour ago."""

    async def run():
        conn = await asyncpg.connect(dsn, user=campaign.OWNER)
        ingestor = await asyncpg.connect(dsn, user="verdify_ingestor_runtime_login")
        try:
            await campaign.empty(conn)
            await conn.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            epoch = int(await conn.fetchval("SELECT extract(epoch FROM date_trunc('minute', now()))")) - 3600
            await body(conn, ingestor, epoch)
        finally:
            await ingestor.close()
            await conn.close()

    asyncio.run(run())


def record(dt: int, seq: int) -> ClimateRecord:
    return ClimateRecord(dt=dt, flags=VALID, mode=0, tin=700, tdp=500, tout=400, relays=0, water=123, seq=seq)


def transition(dt: int, equipment: str, on: bool, seq: int) -> Transition:
    return Transition(dt=dt, relay=RELAYS.index(equipment), state=int(on), seq=seq)


def quarter(ver: int, qseq: int, t0: int, records, transitions) -> gap_replay.Quarter:
    header = QuarterHeader(
        boot=7, qseq=qseq, ver=ver, flags=FLAG_CLOCK_TRUSTED, t0=t0, off=0, n_clim=len(records), n_tr=len(transitions)
    )
    return gap_replay.Quarter(header=header, records=list(records), transitions=list(transitions))


def replay_pass(*quarters: gap_replay.Quarter) -> gap_replay.ReplayPass:
    return gap_replay.ReplayPass(
        begin=PassBegin(boot=7, uptime_s=4000, epoch_s=0, n=len(quarters)),
        quarters={q.header.qseq: q for q in quarters},
    )


def at(epoch: int, dt: int):
    return gap_replay.GapReplayHost.place(
        QuarterHeader(boot=7, qseq=0, ver=2, flags=FLAG_CLOCK_TRUSTED, t0=epoch, off=0, n_clim=0, n_tr=0), dt, {}
    )


def test_a_format_2_quarter_is_written_through_the_views_once_and_never_doubles_a_row(campaign_dsn):
    async def body(conn, ingestor, t0):
        # A live climate row 30 s before the third record (inside its 60 s slot) and a live heat1 ON row 3 s after
        # the replayed one: neither is written again.
        await conn.execute("INSERT INTO climate (ts, temp_avg) VALUES ($1, 71.0)", at(t0, 120) - timedelta(seconds=30))
        await conn.execute(
            "INSERT INTO equipment_state (ts, equipment, state) VALUES ($1, 'heat1', true)",
            at(t0, 10) + timedelta(seconds=3),
        )
        q = quarter(
            2,
            40,
            t0,
            [record(0, 1), record(60, 2), record(120, 3)],
            [transition(10, "heat1", True, 1), transition(100, "heat1", False, 2), transition(110, "fan1", True, 3)],
        )
        results = await gap_replay.write_pass(_Pool(ingestor), replay_pass(q))
        assert [(r.skipped, r.ledgered, r.climate_rows, r.transition_rows, r.unplaced) for r in results] == [
            (False, True, 2, 2, 0)
        ]
        climate = await conn.fetch(
            "SELECT ts, temp_avg, dew_point, rh_avg, vpd_avg, outdoor_temp_f, water_total_gal FROM climate ORDER BY ts"
        )
        assert [r["ts"] for r in climate] == [at(t0, 0), at(t0, 60), at(t0, 120) - timedelta(seconds=30)]
        assert (climate[0]["temp_avg"], climate[0]["dew_point"], climate[0]["outdoor_temp_f"]) == (70.0, 50.0, 40.0)
        assert climate[0]["water_total_gal"] == 12.3 and climate[0]["rh_avg"] is not None
        states = await conn.fetch("SELECT ts, equipment, state FROM equipment_state ORDER BY ts, equipment")
        assert [(r["equipment"], r["state"]) for r in states] == [("heat1", True), ("heat1", False), ("fan1", True)]
        assert states[0]["ts"] == at(t0, 10) + timedelta(seconds=3)
        ledger = await conn.fetchrow("SELECT * FROM gap_replay_quarters")
        assert (ledger["boot"], ledger["qseq"], ledger["format_version"]) == (7, 40, 2)
        assert (ledger["climate_rows"], ledger["transition_rows"]) == (3, 3)  # as sent, not as new
        assert (ledger["first_ts"], ledger["last_ts"]) == (at(t0, 0), at(t0, 120))

        # The same quarter in a later pass is skipped whole.
        again = await gap_replay.write_pass(_Pool(ingestor), replay_pass(q))
        assert [r.skipped for r in again] == [True]
        assert await conn.fetchval("SELECT count(*) FROM climate") == 3
        assert await conn.fetchval("SELECT count(*) FROM equipment_state") == 3
        assert await conn.fetchval("SELECT count(*) FROM gap_replay_quarters") == 1

    scenario(campaign_dsn, body)


def test_a_format_1_quarter_uses_the_five_minute_slot(campaign_dsn):
    async def body(conn, ingestor, t0):
        # 200 s before the second record: outside a 60 s slot, inside format 1's 300 s one.
        await conn.execute("INSERT INTO climate (ts, temp_avg) VALUES ($1, 71.0)", at(t0, 300) - timedelta(seconds=200))
        q = quarter(1, 41, t0, [record(0, 1), record(300, 2)], [transition(30, "vent", True, 1)])
        [result] = await gap_replay.write_pass(_Pool(ingestor), replay_pass(q))
        assert (result.ledgered, result.climate_rows, result.transition_rows) == (True, 1, 1)
        assert await conn.fetchval("SELECT format_version FROM gap_replay_quarters WHERE qseq = 41") == 1
        assert await conn.fetchval("SELECT count(*) FROM climate") == 2

    scenario(campaign_dsn, body)


def test_a_pass_marks_the_recent_gaps_it_replayed_whole_or_in_part_and_leaves_the_rest(campaign_dsn):
    async def body(conn, ingestor, t0):
        # The quarters below span [t0, t0 + 180 s) and [t0 + 180 s, t0 + 420 s). Gap 1 lies inside the first; gap 2 runs
        # into the second; gap 3 starts just after both; gap 4 is fully replayed by an old quarter but ended before the
        # lookback; gap 5 is already marked.
        old = t0 - 3 * 86400
        await conn.execute(
            "INSERT INTO gap_replay_quarters (boot, qseq, first_ts, last_ts, climate_rows, transition_rows, "
            "format_version) VALUES (6, 1, $1, $2, 15, 0, 2)",
            at(old, 0),
            at(old, 840),
        )
        gaps = [
            (1, at(t0, 30), at(t0, 150), "snapshot_taken"),
            (2, at(t0, 30), at(t0, 400), "snapshot_taken"),
            (3, at(t0, 430), at(t0, 520), "pending"),
            (4, at(old, 60), at(old, 600), "pending"),
            (5, at(t0, 40), at(t0, 50), "replayed"),
        ]
        for gap_id, start, end, status in gaps:
            await conn.execute(
                "INSERT INTO data_gaps (id, start_ts, end_ts, duration_s, backfill_status) "
                "VALUES ($1, $2, $3, extract(epoch FROM $3::timestamptz - $2::timestamptz), $4)",
                gap_id,
                start,
                end,
                status,
            )
        q = quarter(2, 42, t0, [record(0, 1), record(60, 2), record(120, 3)], [])
        [result] = await gap_replay.write_pass(_Pool(ingestor), replay_pass(q))
        assert result.ledgered
        statuses = dict(await conn.fetch("SELECT id, backfill_status FROM data_gaps ORDER BY id"))
        assert statuses == {1: "replayed", 2: "partial", 3: "pending", 4: "pending", 5: "replayed"}
        assert await conn.fetchval("SELECT count(*) FROM v_data_gaps_unreplayed WHERE id = 1") == 0
        assert await gap_replay.mark_replayed_gaps(ingestor) == 0  # idempotent

        q = quarter(2, 43, t0 + 180, [record(60 * i, 4 + i) for i in range(4)], [])
        await gap_replay.write_pass(_Pool(ingestor), replay_pass(q))
        statuses = dict(await conn.fetch("SELECT id, backfill_status FROM data_gaps ORDER BY id"))
        assert statuses == {1: "replayed", 2: "replayed", 3: "pending", 4: "pending", 5: "replayed"}

    scenario(campaign_dsn, body)
