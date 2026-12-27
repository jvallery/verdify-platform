"""Read-only, same-response Shelly channel evidence (#981; HA source contract).

Only Modbus function 04 is emitted. A separate identity read verifies the meter;
clock, error and signed power are decoded together from one 40-register response.
This is diagnostic source freshness, never circuit/scientific commissioning.
"""

import errno
import itertools
import json
import logging
import socket
import struct
import time
from datetime import UTC, datetime
from math import isfinite
from uuid import uuid4

from verdify_schemas.telemetry import EnergySample

try:
    from shelly_energy import MAX_AGE_SECONDS, POWER_ENTITIES
except ImportError:  # package imports for bounded unit tests
    from .shelly_energy import MAX_AGE_SECONDS, POWER_ENTITIES

REVISION = "shelly_modbus_source_v2"
EXPECTED_MAC = "AC15186DAAFC"
MAX_CHANNEL_SKEW_SECONDS = 5
# The meter stamps whole seconds, so with some jitter a fresh reading looks up to a second early (#2200).
MAX_LEAD_SECONDS = 2
EVENT_SCHEMA_VERSION = 1
_reader_started_at = datetime.now(UTC).isoformat()
_reader_epoch = str(uuid4())
_attempt_sequence = itertools.count(1)
_log = logging.getLogger("ingestor.shelly")


def _receive_exact(connection, count, deadline):
    data = bytearray()
    while len(data) < count:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Modbus response deadline exceeded")
        connection.settimeout(remaining)
        chunk = connection.recv(count - len(data))
        if not chunk:
            raise ValueError("truncated Modbus response")
        data.extend(chunk)
    return bytes(data)


def _read_input(connection, transaction, offset, count):
    # Constants are bounded by the two exact qualified reads, never user input.
    if (offset, count) not in {(0, 6), (2000, 40)}:
        raise ValueError("unqualified Modbus register request")
    deadline = time.monotonic() + 3
    connection.sendall(struct.pack(">HHHBBHH", transaction, 0, 6, 1, 4, offset, count))
    header = _receive_exact(connection, 7, deadline)
    received, protocol, length, unit = struct.unpack(">HHHB", header)
    if received != transaction or protocol != 0 or unit != 1 or length != 3 + 2 * count:
        raise ValueError("invalid Modbus response identity or length")
    body = _receive_exact(connection, length - 1, deadline)
    if body[:2] != bytes([4, 2 * count]):
        raise ValueError("invalid Modbus input-register response")
    return struct.unpack(">" + "H" * count, body[2:])


def read_registers(host, port=502):
    """Two exact read-only requests, 3s socket bound, no retries or HA cache."""
    if not host:
        raise ValueError("source endpoint unconfigured")
    with socket.create_connection((host, port), timeout=3) as connection:
        connection.settimeout(3)
        identity = _read_input(connection, 1, 0, 6)
        channels = _read_input(connection, 2, 2000, 40)
        try:
            peer_address = connection.getpeername()[0]
        except OSError:
            # Peer metadata is diagnostic, not a condition for storing the read.
            peer_address = None
    return identity, channels, peer_address


def _number(registers, offset, kind):
    return struct.unpack(kind, struct.pack(">HH", registers[offset + 1], registers[offset]))[0]


def identity_matches(identity):
    try:
        mac = b"".join(struct.pack("<H", word) for word in identity).decode("ascii").upper()
        return len(identity) == 6 and mac == EXPECTED_MAC
    except (TypeError, ValueError, UnicodeError, struct.error):
        return False


def build_sample(identity, registers, observed_at, previous=None):
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("energy observation requires an aware timestamp")
    values = []
    times = []
    qualities = []
    valid_identity = identity_matches(identity) and len(registers) == 40
    for index in range(2):
        value, source, quality = None, None, "invalid"
        if valid_identity:
            try:
                offset = index * 20
                source = datetime.fromtimestamp(_number(registers, offset, ">I"), UTC)
                power = _number(registers, offset + 7, ">f")
                age = (observed_at - source).total_seconds()
                prior = (previous or (None, None))[index]
                if registers[offset + 2] != 0:
                    quality = "unavailable"
                elif not isfinite(power):
                    quality = "nonfinite"
                else:
                    value = power
                    quality = "future" if age < -MAX_LEAD_SECONDS else "stale" if age >= MAX_AGE_SECONDS else "ok"
                    if prior is not None and source < prior:
                        quality = "invalid"
            except (ValueError, OverflowError, TypeError, IndexError, struct.error):
                quality = "invalid"
        values.append(value)
        times.append(source)
        qualities.append(quality)
    if all(times) and abs((times[0] - times[1]).total_seconds()) > MAX_CHANNEL_SKEW_SECONDS:
        qualities = ["invalid", "invalid"]
    total = sum(values) if qualities == ["ok", "ok"] else None
    return EnergySample(
        ts=observed_at,
        measurement_revision=REVISION,
        watts_total=total,
        ch0_power_w=values[0],
        ch1_power_w=values[1],
        ch0_source_ts=times[0],
        ch1_source_ts=times[1],
        ch0_entity_id=POWER_ENTITIES[0],
        ch1_entity_id=POWER_ENTITIES[1],
        ch0_quality=qualities[0],
        ch1_quality=qualities[1],
    )


def unavailable_sample(observed_at):
    """A failed read is an explicit gap, with no cached value or refreshed clock."""
    return EnergySample(
        ts=observed_at,
        measurement_revision=REVISION,
        ch0_entity_id=POWER_ENTITIES[0],
        ch1_entity_id=POWER_ENTITIES[1],
        ch0_quality="unavailable",
        ch1_quality="unavailable",
    )


def _failure_class(exc, host):
    if not host:
        return "unconfigured"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, socket.gaierror):
        return "name_resolution"
    if isinstance(exc, OSError):
        return "unreachable" if exc.errno in {errno.EHOSTUNREACH, errno.ENETUNREACH} else "transport"
    return "bad_response" if isinstance(exc, ValueError) else "internal"


def observe_sample(host, reader, reader_instance, previous=None, port=502):
    """Complete one existing read and publish its result before returning to persistence.

    Runs in the read worker: cancellation of its asyncio waiter does not suppress
    an already-running attempt's best-effort event. Arguments are snapshots, not rereads
    of configuration. Unexpected exceptions retain their original propagation.
    """
    sequence = next(_attempt_sequence)
    sample, observed_at, peer_address = None, None, None
    identity_validated, failure = False, "internal"
    try:
        identity, registers, peer_address = read_registers(host, port)
        observed_at = datetime.now(UTC)
        identity_validated = identity_matches(identity)
        sample = build_sample(identity, registers, observed_at, previous)
        failure = (
            "wrong_identity"
            if not identity_validated
            else "quality"
            if (sample.ch0_quality, sample.ch1_quality) != ("ok", "ok")
            else None
        )
    except (OSError, ValueError) as exc:
        failure = _failure_class(exc, host)
        observed_at = observed_at or datetime.now(UTC)
        sample = unavailable_sample(observed_at)
    finally:
        # Telemetry is best effort; a logging/serialization error must never
        # interrupt the read or the history row. No exception text is published.
        try:
            event = {
                "event": "shelly_modbus_attempt",
                "schema_version": EVENT_SCHEMA_VERSION,
                "measurement_revision": REVISION,
                "reader": reader,
                "reader_instance": reader_instance,
                "reader_epoch": _reader_epoch,
                "reader_started_at": _reader_started_at,
                "attempt_sequence": sequence,
                "target": host,
                "port": port,
                "peer_address": peer_address,
                "identity_validated": identity_validated,
                "observed_at": (observed_at or datetime.now(UTC)).isoformat(),
                "ch0_source_ts": sample.ch0_source_ts.isoformat() if sample and sample.ch0_source_ts else None,
                "ch1_source_ts": sample.ch1_source_ts.isoformat() if sample and sample.ch1_source_ts else None,
                "ch0_quality": sample.ch0_quality if sample else "unavailable",
                "ch1_quality": sample.ch1_quality if sample else "unavailable",
                "failure_class": failure,
            }
            _log.info("shelly_modbus_attempt %s", json.dumps(event, separators=(",", ":"), allow_nan=False))
        except Exception:  # noqa: BLE001 - observability cannot break energy collection
            pass
    return sample
