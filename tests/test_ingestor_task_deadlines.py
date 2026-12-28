"""Dead PostgreSQL peers must not strand periodic tasks in cancellation."""

import asyncio
import socket
import struct
import sys
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))

import asyncpg
import database
import pytest
import task_health

# Reuse the ingestor test's import/bootstrap boundary.
from test_03_ingestor import ingestor, shared

from verdify_schemas.ingestor_tasks import INGESTOR_TASKS


@asynccontextmanager
async def silent_postgres():
    """Authenticate, then blackhole queries AND the separate CancelRequest."""
    peers = set()
    handlers = set()
    cancelled = asyncio.Event()

    async def peer(reader, writer):
        task = asyncio.current_task()
        handlers.add(task)
        peers.add(writer)
        try:
            try:
                header = await reader.readexactly(4)
            except asyncio.IncompleteReadError as exc:
                if exc.partial:
                    raise
                # The cancellation deadline can close an accepted socket
                # before asyncpg gets a turn to write its CancelRequest.
                return
            size = struct.unpack("!I", header)[0]
            data = await reader.readexactly(size - 4)
            if struct.unpack("!I", data[:4])[0] == 80877102:
                cancelled.set()
            else:

                def message(kind, body):
                    return kind + struct.pack("!I", len(body) + 4) + body

                writer.write(
                    message(b"R", struct.pack("!I", 0))
                    + message(b"S", b"server_version\x0016.0\x00")
                    + message(b"S", b"client_encoding\x00UTF8\x00")
                    + message(b"K", struct.pack("!II", 1, 2))
                    + message(b"Z", b"I")
                )
                await writer.drain()
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            peers.discard(writer)
            handlers.discard(task)

    server = await asyncio.start_server(peer, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], cancelled
    finally:
        server.close()
        await server.wait_closed()
        for writer in list(peers):
            writer.close()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", INGESTOR_TASKS)
@pytest.mark.parametrize("task_budget,command_budget", [(0.02, 0.05), (60, 0.02)])
async def test_silent_connection_and_cancel_end_every_task(
    name, monkeypatch, caplog, own_time, task_budget, command_budget
):
    monkeypatch.setattr(shared, "task_last_success", {name: 123.0})
    monkeypatch.setattr(shared, "setpoint_dispatch_lock", asyncio.Lock())
    cancellations = []
    cancel_current_command = asyncpg.Connection._cancel_current_command

    def record_cancellation(conn, *args, **kwargs):
        cancel_current_command(conn, *args, **kwargs)
        cancellations.append(conn)

    # This synchronous dispatch precedes the cancellation socket's async
    # connect/write. Receiving its packet races the very deadline under test.
    monkeypatch.setattr(asyncpg.Connection, "_cancel_current_command", record_cancellation)
    async with silent_postgres() as (port, _):
        pool = await asyncpg.create_pool(
            host="127.0.0.1",
            port=port,
            user="test",
            database="test",
            ssl=False,
            min_size=1,
            max_size=1,
            **{**database.POOL_OPTIONS, "command_timeout": command_budget},
        )
        try:

            async def stuck(pool):
                async with pool.acquire() as conn:
                    sock = conn._con._transport.get_extra_info("socket")
                    assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
                    await conn.execute("SELECT 1")

            started = own_time()
            await asyncio.wait_for(ingestor._run_periodic_task(pool, name, stuck, task_budget), timeout=60)
            assert own_time() - started < 0.5
            assert len(cancellations) == 1
            assert cancellations[0].is_closed()
            assert f"Task {name} timed out" in caplog.text
            assert shared.task_last_success[name] == 123.0
            # A fresh checkout proves the dead socket was discarded and its
            # holder returned. Merely counting idle live sockets misses this.
            conn = await pool.acquire(timeout=60)
            assert not conn.is_closed()
            assert conn._con is not cancellations[0]
            conn.terminate()
            await pool.release(conn)
        finally:
            pool.terminate()


@pytest.mark.asyncio
async def test_silent_peer_receives_cancel_request():
    # Prove the wire path separately, without racing a millisecond deadline
    # against the peer's opportunity to read the packet on a busy runner.
    async with silent_postgres() as (port, cancelled):
        conn = await asyncpg.connect(host="127.0.0.1", port=port, user="test", database="test", ssl=False)
        cancellation = asyncio.create_task(
            asyncpg.connect_utils._cancel(
                loop=asyncio.get_running_loop(),
                addr=conn._addr,
                params=conn._params,
                backend_pid=conn._protocol.backend_pid,
                backend_secret=conn._protocol.backend_secret,
            )
        )
        try:
            await asyncio.wait_for(cancelled.wait(), timeout=60)
            assert not cancellation.done()
        finally:
            cancellation.cancel()
            await asyncio.gather(cancellation, return_exceptions=True)
            conn.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_failure_keeps_success_and_other_tasks_progress(monkeypatch, caplog, partial):
    monkeypatch.setattr(shared, "task_last_success", {"water_flowing": 123.0})

    async def fail(pool):
        if partial:
            task_health.note_failure()
            await asyncio.sleep(0)
            return
        raise RuntimeError("unavailable")

    async def succeed(pool):
        pass

    await asyncio.gather(
        ingestor._run_periodic_task(None, "water_flowing", fail, 1),
        ingestor._run_periodic_task(None, "alert_monitor", succeed, 1),
    )
    assert shared.task_last_success["water_flowing"] == 123.0
    assert shared.task_last_success["alert_monitor"] > 123.0
    assert "Task water_flowing failed" in caplog.text
