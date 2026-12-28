"""Database deadlines and client-side TCP keepalive.

The locked asyncpg 0.32 also uses command_timeout as its cancellation budget,
then terminates an unresponsive connection. The wire-protocol regression test
proves both the query and cancellation paths stay bounded.
"""

import socket

import asyncpg

COMMAND_TIMEOUT_S = 30.0


async def configure_connection(conn: asyncpg.Connection) -> None:
    # asyncpg exposes no public socket accessor. Configure the client socket,
    # rather than server-side tcp_keepalives_* (which cannot bound this peer).
    sock = conn._transport.get_extra_info("socket")
    if sock is not None and sock.family in (socket.AF_INET, socket.AF_INET6):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 60000)


POOL_OPTIONS = {
    "command_timeout": COMMAND_TIMEOUT_S,
    "timeout": 10.0,
    "init": configure_connection,
}
