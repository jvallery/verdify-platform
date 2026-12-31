#!/usr/bin/env python3
"""
Verdify MCP Server — greenhouse tools for the daily reviewer (Iris), named agents and the operator.

Run: python mcp/server.py
Transport: streamable-http on port 8400
"""

import asyncio
import functools
import hmac
import ipaddress
import json
import logging
import os
import re
import stat
import sys
import time
import urllib.parse
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import asyncpg
from mcp.server.fastmcp import FastMCP
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

# verdify_schemas lives one level up from this server file in every worktree.
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from verdify_schemas import (  # noqa: E402
    ALL_TUNABLES,
    AlertResolvePayload,
    ClimateSnapshot,
    EquipmentStateRow,
    ForecastSummaryRow,
    ScorecardResponse,
    SetpointSummary,
)
from verdify_schemas.irrigation import LineId, StartKind, Weekday  # noqa: E402
from verdify_schemas.realized_dryout import (  # noqa: E402
    RealizedDryoutEvidence,
    read_realized_dryout_evidence,
)
from verdify_schemas.route_only_crop_band_reader import read_route_only_crop_band_evidence  # noqa: E402
from verdify_services import activity as activity_service  # noqa: E402
from verdify_services import alerts as alerts_service  # noqa: E402
from verdify_services import crops as crop_service  # noqa: E402
from verdify_services import reads as reads_service  # noqa: E402
from verdify_services import settings as settings_service  # noqa: E402
from verdify_services import soil as soil_service  # noqa: E402
from verdify_services.actor import Actor as ServiceActor  # noqa: E402
from verdify_services.problems import Problem, ServiceError, problem  # noqa: E402

# ── Config ──
# Read DB password from .env
_env_path = Path("/srv/verdify/.env")
_db_pass = "verdify"
if _env_path.exists():
    for line in _env_path.read_text().splitlines():
        if line.startswith("POSTGRES_PASSWORD="):
            _db_pass = line.split("=", 1)[1].strip().strip('"').strip("'")
# #24: the MCP server is already DSN-native — it connects via asyncpg against
# DB_DSN, never `docker exec psql`. This IS the VERDIFY_DB_BACKEND=dsn path of
# the shared scripts/lib/psql-verdify.sh contract: setting DB_DSN to an
# in-cluster Postgres endpoint moves this service off the VM with no code change.
# Default below preserves the live VM connection (localhost:5432).
DB_DSN = os.environ.get("DB_DSN", f"postgresql://verdify:{_db_pass}@localhost:5432/verdify")
MCP_RUNTIME_DB_ROLE_REQUIRED_ENV = "VERDIFY_MCP_RUNTIME_DB_ROLE_REQUIRED"
MCP_RUNTIME_DB_LOGIN = "verdify_mcp_runtime_login"
_MCP_RUNTIME_DB_ATTESTATION_SQL = """
SELECT current_user = session_user
   AND current_user = 'verdify_mcp_runtime_login'
   AND pg_catalog.current_setting('search_path') =
       'pg_catalog, public, pg_temp'
   AND public.fn_mcp_runtime_attest_ordinary_login()
"""


def _mcp_runtime_db_role_required() -> bool:
    return os.environ.get(MCP_RUNTIME_DB_ROLE_REQUIRED_ENV, "").strip() == "1"


def _validate_mcp_runtime_dsn() -> None:
    if not _mcp_runtime_db_role_required():
        return
    try:
        dsn_user = urllib.parse.unquote(urllib.parse.urlsplit(DB_DSN).username or "")
        dsn_password = urllib.parse.urlsplit(DB_DSN).password
    except ValueError as exc:
        raise RuntimeError("MCP ordinary database DSN is malformed") from exc
    if (
        not hmac.compare_digest(dsn_user, MCP_RUNTIME_DB_LOGIN)
        or not hmac.compare_digest(os.environ.get("DB_USER", ""), MCP_RUNTIME_DB_LOGIN)
        or not dsn_password
        or not os.environ.get("DB_PASSWORD")
        or os.environ.get("POSTGRES_PASSWORD")
        or os.environ.get("DB_PASS")
    ):
        raise RuntimeError("MCP ordinary database login contract failed")


async def _attest_mcp_runtime_connection(conn: asyncpg.Connection) -> None:
    if _mcp_runtime_db_role_required() and await conn.fetchval(_MCP_RUNTIME_DB_ATTESTATION_SQL) is not True:
        raise RuntimeError("MCP ordinary database attestation failed")


_validate_mcp_runtime_dsn()
MCP_DB_STATEMENT_TIMEOUT_MS = max(
    1000,
    int(os.environ.get("VERDIFY_MCP_DB_STATEMENT_TIMEOUT_MS", "15000")),
)


_DENVER_TZ = ZoneInfo("America/Denver")


def _local_time(ts: datetime | None) -> str | None:
    """A stored time as America/Denver with its date and offset, so an old reading does not look like today's."""
    return None if ts is None else ts.astimezone(_DENVER_TZ).isoformat(timespec="seconds")


def _json(obj):
    """JSON serialize with asyncpg/Decimal support."""
    import decimal

    def default(o):
        if isinstance(o, decimal.Decimal):
            return float(o)
        if isinstance(o, datetime | date):
            return o.isoformat()
        return str(o)

    return json.dumps(obj, default=default)


# ═══════════════════════════════════════════════════════════════
# SERVER-SIDE AUDIENCE AUTHORIZATION (#585, audit §8.8)
# ═══════════════════════════════════════════════════════════════
# Before this layer the ONLY boundary in front of the 27 registered tools was
# the NetworkPolicy ingress allowlist: the `Authorization: Bearer
# ${VERDIFY_MCP_TOKEN}` header Hermes already sends
# (deploy/k8s/components/hermes-iris/hermes-config.yaml) was never validated.
# A client-side `tools.include` list is not enough: the MCP layer itself
# refuses a tool that is not for the caller's audience.
#
# Modes (VERDIFY_MCP_AUTH_MODE):
#   off     — explicit development-only bypass; authorization is fully
#             disabled, byte-identical to the pre-#585 behavior.
#   log     — every would-be denial is emitted as one structured JSON log line
#             (never the token value) and the call proceeds. Prod runs this
#             first to prove the token registry before any blocking.
#   enforce — denials reject the tool call with a clear error. FAIL-CLOSED: a
#             missing or unknown bearer token denies every tool.
# Any unrecognized mode value is treated as "enforce" — a typo must fail
# closed, never silently disable authorization.
#
# Token registry (audience → bearer token) is env-driven, matching the flat
# VERDIFY_MCP_* env config style of this file:
#   VERDIFY_MCP_TOKEN_IRIS       — the current Hermes Iris profile credential
#                                  (same value hermes-config.yaml sends as
#                                  ${VERDIFY_MCP_TOKEN}).
#   VERDIFY_MCP_TOKEN_ADMIN      — operator/debug credential; all tools.
#   VERDIFY_MCP_TOKEN_OBSERVER   — protocol-only availability probe; no tools.
# Tokens must be distinct per audience and valid RFC 6750 bearer credentials.
# Invalid and duplicate entries are excluded from the registry. Token values
# are never logged, never echoed in errors, and never surfaced by /readyz
# (environment-variable names only).
#
# Named agents (VD-59, architecture §5.6) are the fourth audience, `agent`. Their
# keys never come from the environment: each agent is one file in the mounted
# Secret verdify-mcp-agents (agent_key_registry below), so VERDIFY_MCP_TOKEN_AGENT
# stays an unrecognized variable and a nameless agent cannot exist.

VERDIFY_MCP_AUTH_MODE_ENV = "VERDIFY_MCP_AUTH_MODE"
VERDIFY_MCP_AUTH_MODES = ("off", "log", "enforce")
_AUDIENCE_TOKEN_ENV_PREFIX = "VERDIFY_MCP_TOKEN_"
AGENT_AUDIENCE = "agent"
KNOWN_AUDIENCES = frozenset({"iris", "admin", "observer", AGENT_AUDIENCE})
# The environment-token parser keeps its three audiences.
_AUDIENCE_TOKEN_ENV_NAMES = {
    f"{_AUDIENCE_TOKEN_ENV_PREFIX}{audience.upper()}": audience for audience in KNOWN_AUDIENCES - {AGENT_AUDIENCE}
}
# RFC 6750 b64token. Besides empty/whitespace/control values, this rejects
# characters that cannot be represented as one unambiguous Bearer credential.
_BEARER_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/\-]+=*")

_TOOL_AUTH_LOGGER = logging.getLogger("verdify.mcp.auth")
_TOOL_AUDIT_LOGGER = logging.getLogger("verdify.mcp.audit")
_TOOL_AUDIT_LOGGER.setLevel(logging.INFO)
# MCPTransportAuthMiddleware writes the line of a refused call; the web server's own would only repeat it.
logging.getLogger("uvicorn.access").addFilter(lambda record: record.args[-1] != 401)
_MCP_PATH = "/mcp"


class ToolAccessDenied(Exception):
    """Raised in enforce mode; surfaces to the MCP client as a tool error."""


def auth_mode() -> str:
    """Resolve the authorization mode from the environment.

    Absent, empty, or unrecognized values fail CLOSED to ``enforce``. Only an
    explicit supported value can select the development ``off`` bypass.
    """
    raw = os.environ.get(VERDIFY_MCP_AUTH_MODE_ENV, "").strip().lower()
    if not raw:
        return "enforce"
    return raw if raw in VERDIFY_MCP_AUTH_MODES else "enforce"


def audience_token_configuration() -> tuple[dict[str, str], list[str], list[str], list[str]]:
    """Read and validate VERDIFY_MCP_TOKEN_<AUDIENCE> env vars.

    Returns (unambiguous audience → token, unrecognized env var NAMES,
    duplicate-token env var NAMES, invalid-token env var NAMES). Duplicate
    values remove every affected audience from the matchable registry, so an
    accidentally shared admin credential can never resolve by lexical
    ordering. Values never leave this function except in the validated
    registry and are never logged/readied.
    """
    candidates: dict[str, tuple[str, str]] = {}
    unrecognized: list[str] = []
    invalid: list[str] = []
    for key in sorted(os.environ):
        if not key.startswith(_AUDIENCE_TOKEN_ENV_PREFIX):
            continue
        audience = _AUDIENCE_TOKEN_ENV_NAMES.get(key)
        if audience is None:
            unrecognized.append(key)
            continue
        token = os.environ[key]
        if _BEARER_TOKEN_PATTERN.fullmatch(token) is None:
            invalid.append(key)
            continue
        candidates[audience] = (key, token)

    audiences_by_token: dict[str, list[str]] = {}
    for audience, (_key, token) in candidates.items():
        audiences_by_token.setdefault(token, []).append(audience)
    duplicate_audiences = {
        audience for audiences in audiences_by_token.values() if len(audiences) > 1 for audience in audiences
    }
    duplicate_env_names = sorted(candidates[audience][0] for audience in duplicate_audiences)
    registry = {
        audience: token for audience, (_key, token) in candidates.items() if audience not in duplicate_audiences
    }
    return registry, unrecognized, duplicate_env_names, invalid


def resolve_token_audience(token: str | None, registry: dict[str, str]) -> str | None:
    """Map a presented bearer token to an audience, or None.

    hmac.compare_digest gives a constant-time comparison per candidate, and the
    loop always scans the full registry (no early exit) so response timing does
    not reveal which audience matched. ``audience_token_configuration`` removes
    duplicate values before this function can match them.
    """
    if not token:
        return None
    token_bytes = token.encode()
    matched: str | None = None
    for audience in sorted(registry):
        if hmac.compare_digest(token_bytes, registry[audience].encode()) and matched is None:
            matched = audience
    return matched


# ── Named agent keys (VD-59) ──
# Secret verdify-mcp-agents holds one key per named in-cluster agent: the key is
# the agent's name and its value the agent's bearer token. The Deployment mounts
# it read-only and optional, without subPath (a subPath mount never sees Secret
# updates), so the kubelet's atomic `..data` swap delivers every add, removal or
# rotation into the running pods. MCP re-reads the directory at most every
# AGENT_KEYS_REFRESH_SECONDS: no restart and no device-gated sync admits or cuts
# off one agent. Names and values are validated here; values never leave the
# returned registry.
VERDIFY_MCP_AGENT_KEYS_DIR_ENV = "VERDIFY_MCP_AGENT_KEYS_DIR"
DEFAULT_MCP_AGENT_KEYS_DIR = "/etc/verdify/mcp-agents"
AGENT_KEYS_REFRESH_SECONDS = 60.0
# The OpenAPI Actor source pattern (agent:<name>), capped at 63 characters.
_AGENT_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
# `admin` is the environment admin credential's actor name (agent:admin).
_RESERVED_AGENT_NAMES = frozenset({"admin"})
_AGENT_KEY_MAX_BYTES = 4096
_AGENT_KEY_WHITESPACE = " \t\n\r\x0b\x0c"


@dataclass(frozen=True)
class _AgentKeyScan:
    directory: str
    loaded_at: float
    keys: dict[str, str]
    rejected: frozenset[str]


_agent_key_scan: _AgentKeyScan | None = None


def _agent_keys_clock() -> float:
    """The agent-key cache clock: time.monotonic(), a seam for the cache tests."""
    return time.monotonic()


def _read_agent_key(path: str) -> str | None:
    """One key file's token, or None when the file is not one bearer token.

    Raises FileNotFoundError for a name that vanished: between the kubelet's
    `..data` swap and its cleanup, a removed key's top-level link dangles.
    """
    info = os.stat(path)  # follows the kubelet's `<name> -> ..data/<name>` link
    if not stat.S_ISREG(info.st_mode) or info.st_size > _AGENT_KEY_MAX_BYTES:
        return None
    with open(path, "rb") as handle:
        raw = handle.read(_AGENT_KEY_MAX_BYTES + 1)
    if len(raw) > _AGENT_KEY_MAX_BYTES:
        return None
    try:
        token = raw.decode("ascii").strip(_AGENT_KEY_WHITESPACE)
    except UnicodeDecodeError:
        return None
    return token if _BEARER_TOKEN_PATTERN.fullmatch(token) else None


def _scan_agent_key_directory(directory: str) -> tuple[dict[str, str], set[str]]:
    """Read every agent key file in ``directory``; reject by name, never by value."""
    try:
        names = sorted(os.listdir(directory))
    except (FileNotFoundError, NotADirectoryError):
        return {}, set()  # no Secret mounted: no agents
    except OSError as exc:
        _TOOL_AUTH_LOGGER.warning(
            "%s", _json({"event": "mcp_agent_keys_unreadable", "error_class": type(exc).__name__})
        )
        return {}, set()
    tokens: dict[str, str] = {}
    rejected: set[str] = set()
    for name in names:
        if name.startswith("."):
            continue  # the kubelet's `..data` link and its timestamped payload directory
        if _AGENT_NAME_PATTERN.fullmatch(name) is None or name in _RESERVED_AGENT_NAMES:
            rejected.add(name)
            continue
        try:
            token = _read_agent_key(os.path.join(directory, name))
        except FileNotFoundError:
            continue  # removed mid-swap: absent, not rejected
        except OSError:
            token = None
        if token is None:
            rejected.add(name)
        else:
            tokens[name] = token
    names_by_token: dict[str, list[str]] = {}
    for name, token in tokens.items():
        names_by_token.setdefault(token, []).append(name)
    shared = {name for sharing in names_by_token.values() if len(sharing) > 1 for name in sharing}
    return {name: token for name, token in tokens.items() if name not in shared}, rejected | shared


def agent_key_registry() -> tuple[dict[str, str], list[str]]:
    """Named agent keys: (agent name → token, rejected agent names).

    Reads the directory in VERDIFY_MCP_AGENT_KEYS_DIR (default
    /etc/verdify/mcp-agents) and caches the scan for 60 s on time.monotonic(),
    so a key added to or removed from the mounted Secret is seen within a minute
    of its file changing. One file per agent: the file name is the agent name,
    the content its token with surrounding whitespace stripped; names starting
    with `.` are skipped and a missing or empty directory means no agents.

    Rejected by name only, never touching the environment audiences: names
    outside the Actor source pattern, the reserved name admin, a token that is
    not one RFC 6750 bearer credential, a token shared by two names (both
    dropped) and a token equal to an environment audience's token (the agent
    key dropped). Rejections never change readiness.
    """
    global _agent_key_scan
    directory = os.environ.get(VERDIFY_MCP_AGENT_KEYS_DIR_ENV, "").strip() or DEFAULT_MCP_AGENT_KEYS_DIR
    now = _agent_keys_clock()
    scan = _agent_key_scan
    if scan is None or scan.directory != directory or now - scan.loaded_at >= AGENT_KEYS_REFRESH_SECONDS:
        keys, scan_rejected = _scan_agent_key_directory(directory)
        scan = _AgentKeyScan(directory=directory, loaded_at=now, keys=keys, rejected=frozenset(scan_rejected))
        _agent_key_scan = scan
    environment_registry, _unrecognized, _duplicates, _invalid = audience_token_configuration()
    environment_tokens = [token.encode() for token in environment_registry.values()]
    registry: dict[str, str] = {}
    rejected = set(scan.rejected)
    for name, token in scan.keys.items():
        token_bytes = token.encode()
        collides = False
        for environment_token in environment_tokens:
            collides = hmac.compare_digest(token_bytes, environment_token) or collides
        if collides:
            rejected.add(name)
        else:
            registry[name] = token
    return registry, sorted(rejected)


def resolve_caller(token: str | None) -> tuple[str | None, str | None]:
    """Map a presented bearer token to (audience, agent name), or (None, None).

    The environment audiences resolve first through resolve_token_audience,
    then the named agent keys through the same full-scan hmac.compare_digest
    loop. Both registries are always scanned in full, so timing does not reveal
    which side (if any) matched; agent_key_registry() drops an agent key equal
    to an environment token, so at most one side can match. A removed key
    resolves to nothing once the cache refreshes, at the transport and at
    dispatch alike.
    """
    registry, _unrecognized, _duplicate_env_names, _invalid_token_env_names = audience_token_configuration()
    agents, _rejected = agent_key_registry()
    audience = resolve_token_audience(token, registry)
    agent_name = resolve_token_audience(token, agents)
    if audience is not None:
        return audience, None
    if agent_name is not None:
        return AGENT_AUDIENCE, agent_name
    return None, None


# ── Request actor (VD-59, architecture §5.6) ──
@dataclass(frozen=True)
class McpActor:
    """Who called: the R4 source string and the actor's name.

    iris → (iris, iris); a named agent → (agent:<name>, <name>); the admin
    credential → (agent:admin, admin). Writes build verdify_services.Actor
    (source, name, None) from it.
    """

    source: str
    name: str


_REQUEST_ACTOR: ContextVar[McpActor | None] = ContextVar("verdify_mcp_request_actor", default=None)


def request_actor(audience: str | None, agent_name: str | None = None) -> McpActor | None:
    """The actor a resolved caller writes as; None for observer or no caller."""
    if audience == "iris":
        return McpActor(source="iris", name="iris")
    if audience == AGENT_AUDIENCE and agent_name:
        return McpActor(source=f"agent:{agent_name}", name=agent_name)
    if audience == "admin":
        return McpActor(source="agent:admin", name="admin")
    return None


def current_actor() -> McpActor | None:
    """The in-flight tool call's actor, or None (auth mode off, or no resolved caller).

    The only way a tool learns who called: no tool argument sets a source, an
    actor or a *_by column. A write that records an actor refuses with
    `forbidden` when this is None.
    """
    return _REQUEST_ACTOR.get()


def _bearer_token_from_authorization(value: str | None) -> str | None:
    """Parse one Authorization header without ever retaining or logging it."""
    scheme, separator, credential = (value or "").partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    return credential.strip() or None


def _transport_request_denial(token: str | None) -> dict[str, str | None] | None:
    """Return a transport-authentication denial, or None for a known caller."""
    _registry, _unrecognized, duplicate_env_names, _invalid_token_env_names = audience_token_configuration()
    if duplicate_env_names:
        return {"audience": None, "reason": "duplicate_token_configuration"}
    audience, _agent_name = resolve_caller(token)
    if audience is not None:
        return None
    return {
        "audience": None,
        "reason": "missing_token" if not token else "unknown_token",
    }


def _transport_bearer_token(scope) -> str | None:
    """Extract exactly one bearer credential from raw ASGI request headers."""
    authorization_values = [
        value.decode("latin-1") for name, value in scope.get("headers", []) if name.lower() == b"authorization"
    ]
    if len(authorization_values) != 1:
        return None
    return _bearer_token_from_authorization(authorization_values[0])


async def _send_transport_unauthorized(send) -> None:
    """Send a deliberately generic 401 without exposing token or inventory data."""
    body = b'{"error":"unauthorized"}'
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"www-authenticate", b"Bearer"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class MCPTransportAuthMiddleware:
    """Authenticate every MCP HTTP request before FastMCP creates a session.

    This is raw ASGI middleware rather than ``BaseHTTPMiddleware`` so streaming
    request/response channels are not buffered or replaced. The plain
    ``/readyz`` custom route intentionally stays public for Kubernetes probes.
    Per-tool audience authorization remains the second enforcement layer after
    a known audience reaches the protocol endpoint.
    """

    def __init__(self, app, *, mcp_path: str = _MCP_PATH) -> None:
        self.app = app
        self.mcp_path = mcp_path.rstrip("/") or "/"
        self.next_missing_token_line = 0.0

    async def __call__(self, scope, receive, send) -> None:
        path = str(scope.get("path", "")).rstrip("/") or "/"
        if scope.get("type") != "http" or path != self.mcp_path:
            await self.app(scope, receive, send)
            return

        mode = auth_mode()
        if mode == "off":
            await self.app(scope, receive, send)
            return

        denial = _transport_request_denial(_transport_bearer_token(scope))
        if denial is None:
            await self.app(scope, receive, send)
            return

        enforced = mode == "enforce" or denial["reason"] == "duplicate_token_configuration"
        # Probes call without a token every few seconds: one line an hour stands for all of them.
        if denial["reason"] != "missing_token" or time.monotonic() >= self.next_missing_token_line:
            if denial["reason"] == "missing_token":
                self.next_missing_token_line = time.monotonic() + 3600
            _TOOL_AUTH_LOGGER.warning(
                "%s",
                _json(
                    {
                        "event": "mcp_transport_authn_denial",
                        "mode": mode,
                        "enforced": enforced,
                        "peer_ip": (scope.get("client") or [None])[0],
                        **denial,
                    }
                ),
            )
        if enforced:
            await _send_transport_unauthorized(send)
            return
        await self.app(scope, receive, send)


def _tool_call_denial(name: str, token: str | None, caller: tuple[str | None, str | None] | None = None) -> dict | None:
    """Return a denial record for this (tool, token), or None when allowed.

    ``caller`` is the token's resolve_caller() result when the dispatcher
    already holds it, so authorization and attribution share one resolution.
    """
    _registry, _unrecognized, duplicate_env_names, _invalid_token_env_names = audience_token_configuration()
    if duplicate_env_names:
        return {
            "tool": name,
            "audience": None,
            "reason": "duplicate_token_configuration",
        }
    audience, agent_name = resolve_caller(token) if caller is None else caller
    if audience is None:
        return {
            "tool": name,
            "audience": None,
            "reason": "missing_token" if not token else "unknown_token",
        }
    # A named agent's denial also names the agent (never its token).
    caller_fields = {"audience": audience, **({"agent": agent_name} if agent_name else {})}
    allowed_audiences = TOOL_AUDIENCES.get(name)
    if allowed_audiences is None:
        # A tool outside the inventory is never authorizable — the startup
        # assertion makes this unreachable in a correctly built image, but a
        # denial here keeps the layer fail-closed regardless.
        return {"tool": name, **caller_fields, "reason": "tool_not_in_audience_registry"}
    if audience not in allowed_audiences:
        return {"tool": name, **caller_fields, "reason": "tool_not_in_audience"}
    return None


def authorize_tool_call(name: str, token: str | None, caller: tuple[str | None, str | None] | None = None) -> None:
    """Gatekeeper for every tool dispatch. Raises ToolAccessDenied in enforce mode."""
    mode = auth_mode()
    if mode == "off":
        return
    denial = _tool_call_denial(name, token, caller)
    if denial is None:
        return
    # Structured, grep-able denial record. Contains audience/tool/reason —
    # NEVER the presented token.
    enforced = mode == "enforce" or denial["reason"] == "duplicate_token_configuration"
    _TOOL_AUTH_LOGGER.warning(
        "%s",
        _json({"event": "mcp_tool_authz_denial", "mode": mode, "enforced": enforced, **denial}),
    )
    if enforced:
        audience = denial["audience"] or "none (unknown or missing bearer token)"
        raise ToolAccessDenied(
            f"unauthorized: tool '{name}' is not available to this credential "
            f"(audience: {audience}). Server-side audience authorization is in "
            f"fail-closed mode (#585)."
        )


def _request_bearer_token(server) -> str | None:
    """Extract the bearer token of the in-flight MCP request, if any.

    The streamable-http transport attaches the originating Starlette Request to
    every message (ServerMessageMetadata.request_context), and the low-level
    server publishes it through the request_ctx contextvar for the duration of
    each handler call — so this is per-request-correct even on a long-lived
    session. Absent context (stdio, in-process calls, import stubs) resolves to
    None, which under enforce mode denies: fail closed.
    """
    lowlevel = getattr(server, "_mcp_server", None)
    if lowlevel is None:
        return None
    try:
        ctx = lowlevel.request_context
    except LookupError:
        return None
    headers = getattr(getattr(ctx, "request", None), "headers", None)
    if headers is None:
        return None
    return _bearer_token_from_authorization(headers.get("authorization"))


# Conservative capability classification: mixed-action tools remain write-capable.
_TOOL_READ_ONLY = frozenset(
    {
        "climate",
        "scorecard",
        "equipment_state",
        "forecast",
        "get_setpoints",
        "history",
        "irrigation_status",
        "irrigation_schedule",
        "irrigation_history",
        "get_greenhouse_snapshot",
        "settings",
        "activity",
        "band_profile",
        "band_profile_preview",
        "soil_targets",
    }
)


def _tool_transport_peer(server):
    """Record only the transport peer; forwarded claims are never promoted to identity."""
    try:
        request = server._mcp_server.request_context.request
    except (AttributeError, LookupError):
        return None
    host = getattr(getattr(request, "client", None), "host", None)
    try:
        return str(ipaddress.ip_address(host))
    except (TypeError, ValueError):
        return None


def _tool_edge_request_id_claim(server):
    """Bounded opaque correlation only; a CF-Ray claim never supplies identity.

    A trusted join also needs the isolated edge router/entrypoint and this
    event's actual transport peer matching that proxy. Internal clients can
    supply this header, so neither its presence nor its shape proves provenance.
    """
    try:
        headers = server._mcp_server.request_context.request.headers
    except (AttributeError, LookupError):
        return None
    if not callable(getattr(headers, "get", None)):
        return None
    getlist = getattr(headers, "getlist", None)
    values = getlist("cf-ray") if callable(getlist) else [headers.get("cf-ray")]
    if len(values) != 1:
        return None
    value = values[0]
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-fA-F]{16,32}-[A-Z]{3}", value) is None:
        return None
    return value


class AudienceAuthorizedFastMCP(FastMCP):
    """FastMCP with server-side audience authorization at the dispatch choke point.

    FastMCP.call_tool is the single public method the low-level MCP server
    invokes for every tool call, so overriding it covers every registered
    tool without touching any tool body or signature (and without a
    per-tool decorator or ASGI-middleware fallback). A raised ToolAccessDenied is
    converted by the low-level server into an isError tool result with this
    message — the session stays healthy.

    The caller is resolved once per call (resolve_caller) and drives both the
    authorization decision and the request actor (current_actor), which is set
    for the duration of the tool body and reset afterwards (VD-59).
    """

    async def call_tool(self, name, arguments):
        token = _request_bearer_token(self)
        caller: tuple[str | None, str | None] = (None, None)
        if auth_mode() != "off":
            caller = resolve_caller(token)
        authorize_tool_call(name, token, caller)
        audience, agent_name = caller
        actor = request_actor(audience, agent_name)
        peer = _tool_transport_peer(self)
        started = time.monotonic()
        outcome = "exception"
        actor_reset = _REQUEST_ACTOR.set(actor)
        try:
            result = await super().call_tool(name, arguments)
            # Completed is a dispatch outcome, never a claim that a business action succeeded.
            outcome = "tool_error" if getattr(result, "isError", False) is True else "completed"
            return result
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            _REQUEST_ACTOR.reset(actor_reset)
            _TOOL_AUDIT_LOGGER.info(
                "%s",
                _json(
                    {
                        "event": "mcp_tool_call",
                        "audience": audience,
                        # The R4 source string only; never a token.
                        "actor": actor.source if actor is not None else None,
                        "tool": name if name in TOOL_AUDIENCES else "unregistered",
                        "capability": "read" if name in _TOOL_READ_ONLY else "write_capable",
                        "result": outcome,
                        "duration_ms": round((time.monotonic() - started) * 1000, 3),
                        "peer_ip": peer,
                        "client_ip_source": "transport_peer" if peer else "unavailable",
                        "edge_request_id_claim": _tool_edge_request_id_claim(self),
                        "auth_mode": auth_mode(),
                    }
                ),
            )

    async def list_tools_unfiltered(self):
        """Internal inventory for readiness/registry checks, never protocol dispatch."""
        return await super().list_tools()

    async def list_tools(self):
        """Expose only the in-flight request audience's authorized inventory."""
        tools = await self.list_tools_unfiltered()
        mode = auth_mode()
        if mode == "off":
            return tools
        _registry, _unrecognized, duplicate_env_names, _invalid_token_env_names = audience_token_configuration()
        if duplicate_env_names:
            return []
        audience, _agent_name = resolve_caller(_request_bearer_token(self))
        if audience is None:
            return []
        allowed = audience_allowlist(audience)
        return [tool for tool in tools if tool.name in allowed]

    def streamable_http_app(self):
        """Wrap the entire protocol endpoint before initialize/list dispatch."""
        return MCPTransportAuthMiddleware(
            super().streamable_http_app(),
            mcp_path=self.settings.streamable_http_path,
        )


# Every backticked tool name here must be registered: tests/test_mcp_irrigation_read_tools.py fails on one that
# tools/list for admin does not return, so the paragraph grows with each tool.
SERVER_INSTRUCTIONS = """Verdify greenhouse tools. Use these to read the climate, the record and the
    forecast, and to run the water program. The controller runs the climate law on its own: no tool writes a
    climate value, that is the band, the drying cost limit or a climate setting. Two things an agent may
    change do reach the climate law: the occupancy switch sw_occupancy_inhibit, which holds back mist and
    fog, and a mister line's settings, which decide whether and how long that mister serves humidity. Iris is the daily reviewer: once a day and on a manual request it reads the record and stores
    one review with `review_write` (its run id is the trigger_id of the wake-up). A review may propose a band edit;
    only the owner applies it, in the dashboard's band editor.

    `set_setting` changes an operator switch (occupancy, a light circuit out of service) within the registry and
    stores the `manual` flag it carries (default false); any other setting is refused with `forbidden`, the band
    rows and the drying cost limit included. `settings` and `activity` read the catalog, history and every write.

    The house band is operator-owned and has no write tool: `band_profile` reads its profile,
    anchors and day curve with the last 24 h measured, and `band_profile_preview` evaluates a
    draft without saving it. The dashboard saves the band.

    Irrigation: `irrigation_status`, `irrigation_schedule` and `irrigation_history` only read
    the water program, in the operator API's JSON, with unknown as null, never 0. Named agents
    and admin share the writes, with the dashboard's checks: `irrigation_schedule_set`,
    `irrigation_line_set`, `irrigation_run`, `irrigation_stop` and `irrigation_clear_fault`.
    Before the irrigation firmware, run works on L01 only, clear-fault waits for it, schedule and
    line writes are stored for the first program push, and irrigation_stop always works. `manual`:
    MCP creates and definition edits store false unless you pass true; pause, resume, run, stop
    and clear-fault never change it.
    `check_required`: only a person records a line's check, on the dashboard. `request_id` makes
    a write safe to retry: the same id and payload returns the stored result with `replayed: true`.
    A refusal is the Problem JSON with isError: its code is from the OpenAPI ProblemCode list, and
    `retryable` is true only where waiting helps. A value outside a tool's schema is refused before
    the tool runs, with isError and a plain message. An irrigation write changes watering, and on L04, L07
    and L09 `irrigation_line_set` also changes which misters the climate loop may use."""

mcp = AudienceAuthorizedFastMCP(
    "verdify",
    instructions=SERVER_INSTRUCTIONS,
    # Bind explicitly so MCP_HTTP_HOST/PORT env vars actually take effect.
    # FastMCP only auto-reads FASTMCP_-prefixed env vars, so the
    # os.environ.setdefault block in __main__ was dead code. Reading the env
    # here lets a systemd drop-in (Environment=MCP_HTTP_HOST=0.0.0.0) make
    # the server reachable from the hermes-iris Docker container via the
    # docker0 / verdify-internal bridge IP. Default stays 127.0.0.1:8000.
    host=os.environ.get("MCP_HTTP_HOST", "127.0.0.1"),
    port=int(os.environ.get("MCP_HTTP_PORT", "8000")),
    # MCP Python SDK 1.27 supports stateless Streamable HTTP for legacy clients.
    # Verdify uses no server-initiated sampling/roots/elicitation, so every
    # authenticated request can safely land on either prod replica without an
    # in-memory Mcp-Session-Id and cross-pod 404s.
    stateless_http=True,
)

# ── Tool inventory as data (#585) ──
# EVERY @mcp.tool() registered in this file must have an entry here — the
# module-bottom _assert_tool_audience_registry_complete() fails startup on any
# drift, so a new tool cannot silently skip authorization.
#
# Audiences:
#   iris       — the daily reviewer: the reads its review uses and review_write,
#                nothing that changes the greenhouse or its records (#2199). Exactly
#                hermes-config.yaml tools.include, the one list in Git
#                (tests/test_mcp_audience_auth.py); /readyz reports it as
#                required_tools and the gateway's readiness probe compares the two.
#   agent      — named in-cluster agents (VD-59, architecture §5.6), one key
#                each in Secret verdify-mcp-agents (agent_key_registry). The
#                live greenhouse reads plus alerts, settings, activity, set_setting,
#                every irrigation tool and the planting tools (#1328). Never the
#                reviewer's tools.
#                Calls are attributed agent:<name>.
#   admin      — operator/debug credential; every tool. Its writes are
#                attributed agent:admin.
#   observer   — protocol-only availability probe; no tools.
TOOL_AUDIENCES: dict[str, frozenset[str]] = {
    # Monitoring
    "climate": frozenset({"iris", "agent", "admin"}),
    "scorecard": frozenset({"iris", "agent", "admin"}),
    "equipment_state": frozenset({"iris", "agent", "admin"}),
    "forecast": frozenset({"agent", "admin"}),
    "get_setpoints": frozenset({"agent", "admin"}),
    "history": frozenset({"agent", "admin"}),
    "alerts": frozenset({"iris", "agent", "admin"}),
    "settings": frozenset({"agent", "admin"}),
    "activity": frozenset({"agent", "admin"}),
    # Irrigation reads (VD-60, #1173): the REST JSON of API-IRR-01, -02, -10 and -11.
    "irrigation_status": frozenset({"iris", "agent", "admin"}),
    "irrigation_schedule": frozenset({"iris", "agent", "admin"}),
    "irrigation_history": frozenset({"iris", "agent", "admin"}),
    # #1346: the greenhouse snapshot (Now's AI-written summary). Never Iris: the snapshot is
    # never an input to a plan.
    "get_greenhouse_snapshot": frozenset({"agent", "admin"}),
    # Writes. The planner writes no setting (climate refactor 4.2): set_setting is for named agents and admin, and
    # the service refuses an agent anything but an operator switch.
    "set_setting": frozenset({"agent", "admin"}),
    # The daily review (5.1): Iris stores its review; admin requests a manual one.
    "review_write": frozenset({"iris", "admin"}),
    # Operator-only surfaces (never in the Hermes include list)
    "review_run": frozenset({"admin"}),
    # Irrigation writes (VD-64, #1177; VD-61, #1174): named agents and admin; the reviewer changes no watering (#2199).
    "irrigation_schedule_set": frozenset({"agent", "admin"}),
    "irrigation_line_set": frozenset({"agent", "admin"}),
    "irrigation_run": frozenset({"agent", "admin"}),
    "irrigation_stop": frozenset({"agent", "admin"}),
    "irrigation_clear_fault": frozenset({"agent", "admin"}),
    # Plantings (#1328): records only (no setting, band or target), over verdify_services.crops. Named agents and
    # admin; the reviewer gets none.
    "crop_locations": frozenset({"agent", "admin"}),
    "resolve_positions": frozenset({"agent", "admin"}),
    "record_planting": frozenset({"agent", "admin"}),
    "record_plantings": frozenset({"agent", "admin"}),
    "move_planting": frozenset({"agent", "admin"}),
    "harvest_planting": frozenset({"agent", "admin"}),
    "remove_planting": frozenset({"agent", "admin"}),
    "annotate_planting": frozenset({"agent", "admin"}),
    "planting_history": frozenset({"agent", "admin"}),
    # The house band (#1334): API-23's read for named agents and admin. No band write tool exists (the band is
    # operator-owned; API-24 is the dashboard's), and Iris is left out so its profile stays the Hermes include list.
    "band_profile": frozenset({"agent", "admin"}),
    "band_profile_preview": frozenset({"agent", "admin"}),
    # Soil-moisture targets (#1345): API-SOIL-01/02's twins for named agents and admin. Iris is left out: a target
    # moves the soil_dryout page, which is an operator setting, not a plan.
    "soil_targets": frozenset({"agent", "admin"}),
    "soil_target_set": frozenset({"agent", "admin"}),
}

# Registry entries for tools that are DESIGNED but not yet registered. Each
# moves into TOOL_AUDIENCES when its @mcp.tool() lands; until then the startup
# assertion keeps the two maps disjoint so a pending entry cannot mask a
# registered tool that skipped authorization.
PENDING_TOOL_AUDIENCES: dict[str, frozenset[str]] = {}


def audience_allowlist(audience: str) -> frozenset[str]:
    """The set of registered tools an audience may call."""
    return frozenset(name for name, audiences in TOOL_AUDIENCES.items() if audience in audiences)


async def _db() -> asyncpg.Connection:
    # Hermes's MCP client timeout is intentionally longer than the database
    # query budget. A server-side fence prevents a timed-out tool call from
    # leaving a PostgreSQL backend consuming memory until it reaches a send
    # boundary.
    conn = await asyncpg.connect(
        DB_DSN,
        server_settings={
            "application_name": "verdify-mcp",
            "statement_timeout": f"{MCP_DB_STATEMENT_TIMEOUT_MS}ms",
        },
    )
    try:
        await _attest_mcp_runtime_connection(conn)
    except Exception:
        await conn.close()
        raise
    except BaseException:  # cancelled: the readiness probe gives up after its own limit
        conn.terminate()
        raise
    return conn


# ── Service-layer tools (architecture §5.6) ──
# Thin adapters over verdify_services: the REST JSON from the same Pydantic
# models, a refusal as its Problem JSON with isError, and the actor only from
# the request. The new tools carry no return annotation, so FastMCP passes the
# CallToolResult through unchanged.


def _tool_result(body: dict[str, Any], *, is_error: bool = False):
    # Imported here: CI loads this module under a FastMCP stub without the MCP runtime.
    import mcp.types as mcp_types

    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=json.dumps(body))],
        isError=is_error,
    )


def _tool_ok(model, replayed: bool = False):
    """The REST JSON of ``model``, with a top-level ``replayed: true`` on a replay (MCP has no headers)."""
    body = model.model_dump(mode="json")
    return _tool_result({**body, "replayed": True} if replayed else body)


def _tool_problem(refusal: Problem):
    """The Problem JSON REST sends as application/problem+json, with isError."""
    return _tool_result(refusal.body(), is_error=True)


def _answers_problems(tool):
    """Answer a service refusal, a query over the database's limit or a database outage as Problem JSON."""

    @functools.wraps(tool)
    async def answered(*args, **kwargs):
        try:
            return await tool(*args, **kwargs)
        except ServiceError as refused:
            return _tool_problem(refused.problem)
        except asyncpg.QueryCanceledError:
            limit_s = MCP_DB_STATEMENT_TIMEOUT_MS // 1000
            return _tool_problem(problem("query_timeout", f"The database stopped the query at its {limit_s} s limit."))
        except (
            OSError,
            asyncpg.PostgresConnectionError,
            asyncpg.InterfaceError,
            # Starting up or shutting down (57P0x), out of connections or memory (53xxx).
            asyncpg.OperatorInterventionError,
            asyncpg.InsufficientResourcesError,
        ):
            return _tool_problem(problem("unavailable", "The database could not answer. Try again."))

    return answered


@asynccontextmanager
async def _service_connection() -> AsyncIterator[asyncpg.Connection]:
    conn = await _db()
    try:
        yield conn
    finally:
        await conn.close()


def _service_actor() -> ServiceActor | None:
    """The request's actor as verdify_services takes it: never an argument of the tool."""
    actor = current_actor()
    return None if actor is None else ServiceActor(source=actor.source, name=actor.name)


def _uuid_argument(name: str, value: str | None) -> str | None:
    """A UUID string argument in its canonical form; ``invalid_request`` when it is not one."""
    if value is None:
        return None
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ServiceError(problem("invalid_request", f"{name} must be a UUID", field=name)) from exc


def _time_argument(name: str, value: str | None) -> datetime | None:
    """An ISO-8601 time argument with its UTC offset; ``invalid_request`` when it is not one."""
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ServiceError(
            problem("invalid_request", f"{name} must be an ISO-8601 time with its UTC offset", field=name)
        ) from exc
    if parsed.utcoffset() is None:
        raise ServiceError(problem("invalid_request", f"{name} needs its UTC offset", field=name))
    return parsed


class ReadinessConnection:
    """The database connection of /readyz.

    The login check of a new connection costs the database about a second, and the probe comes every ten seconds to
    each pod. So the probe keeps its connection and replaces it, with a new login check, once a minute. A failure is
    never kept: the next probe starts with a new connection. A tool call still checks the login every time.
    """

    KEEP_S = 60.0
    TIMEOUT_S = 4.5  # the kubelet waits 5 s

    def __init__(self) -> None:
        self._conn: asyncpg.Connection | None = None
        self._opened_at = 0.0
        self._lock = asyncio.Lock()

    async def check(self) -> None:
        """Raise unless the database answers on a connection whose login was checked within the last minute."""
        async with asyncio.timeout(self.TIMEOUT_S), self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                try:
                    if time.monotonic() - self._opened_at < self.KEEP_S:
                        await conn.fetchval("SELECT 1")
                        self._conn = conn
                        return
                    await conn.close()
                except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
                    pass  # The database restarted: a new connection tells whether it answers again.
                finally:
                    if self._conn is None:
                        conn.terminate()
            conn = await _db()
            try:
                await conn.fetchval("SELECT 1")
                self._conn, self._opened_at = conn, time.monotonic()
            finally:
                if self._conn is None:
                    conn.terminate()


_readiness = ReadinessConnection()


@mcp.custom_route("/readyz", methods=["GET"])
async def mcp_ready(_request):
    """Tool-level readiness used by Hermes and release acceptance.

    A listening TCP socket is insufficient: required tools can disappear from
    registration while the process remains healthy.  Readiness also proves a
    minimal DB round trip because every control tool depends on that store.
    """
    # Starlette is a runtime dependency of the MCP package, but schema-only CI
    # intentionally imports this module with lightweight MCP stubs.  Keep the
    # response dependency off that import path.
    from starlette.responses import JSONResponse

    # Readiness validates the complete server registry, not the current probe's
    # unauthenticated protocol view. Protocol tools/list is audience-filtered.
    registered = {tool.name for tool in await mcp.list_tools_unfiltered()}
    required = audience_allowlist("iris")
    missing = sorted(required - registered)
    db_error: str | None = None
    try:
        await _readiness.check()
    except Exception as exc:
        db_error = type(exc).__name__
    # #585: operators must be able to SEE the authorization rollout state
    # (off → log → enforce) on the same surface release acceptance already
    # reads. Names only — never token values. Enforce mode with an empty token
    # registry would fail-closed every tool call, so that misconfiguration
    # reports not-ready instead of serving a fully bricked tool surface.
    mode = auth_mode()
    token_registry, unrecognized_token_envs, duplicate_token_envs, invalid_token_envs = audience_token_configuration()
    auth_misconfigured = bool(unrecognized_token_envs or duplicate_token_envs or invalid_token_envs) or (
        mode == "enforce" and "iris" not in token_registry
    )
    # VD-59: named agents are reported by name only and never change `ready`.
    # The readiness probe's failureThreshold is 1, and one bad agent key must
    # not take Iris's tool surface out of service.
    agent_keys, rejected_agent_keys = agent_key_registry()
    ready = not missing and db_error is None and not auth_misconfigured
    return JSONResponse(
        {
            "ready": ready,
            "required_tools": sorted(required),
            "missing_tools": missing,
            "db": "ok" if db_error is None else "unavailable",
            "db_error_class": db_error,
            "auth_mode": mode,
            "auth_audiences_configured": sorted(token_registry),
            "auth_unrecognized_token_envs": unrecognized_token_envs,
            "auth_duplicate_token_envs": duplicate_token_envs,
            "auth_invalid_token_envs": invalid_token_envs,
            "auth_misconfigured": auth_misconfigured,
            "auth_agents_configured": sorted(agent_keys),
            "auth_agent_keys_rejected": rejected_agent_keys,
        },
        status_code=200 if ready else 503,
    )


# ═══════════════════════════════════════════════════════════════
# MONITORING TOOLS
# ═══════════════════════════════════════════════════════════════


@mcp.tool()
async def climate() -> str:
    """Get current greenhouse climate readings (temp, VPD, RH, dew point, zone sensors, outdoor).

    lux is the older light meter in the house; 0 means 2,820 lx or less. Until the
    controller reports which light meter the lamps use (gl_light_source), readings above 0 are 2,820 lx too low.
    """
    conn = await _db()
    try:
        row = await conn.fetchrow("""
            SELECT round(temp_avg::numeric,1) as temp_f,
                   round(vpd_avg::numeric,2) as vpd_kpa,
                   round(rh_avg::numeric,0) as rh_pct,
                   round(dew_point::numeric,1) as dew_point_f,
                   round((temp_avg - dew_point)::numeric,1) as dp_margin_f,
                   round(vpd_south::numeric,2) as vpd_south,
                   round(vpd_west::numeric,2) as vpd_west,
                   round(vpd_east::numeric,2) as vpd_east,
                   round(outdoor_temp_f::numeric,1) as outdoor_temp,
                   round(outdoor_rh_pct::numeric,0) as outdoor_rh,
                   round(lux::numeric,0) as lux,
                   round(solar_irradiance_w_m2::numeric,0) as solar_w,
                   round(solar_irradiance_w_m2::numeric,0) as solar_w_m2,
                   extract(epoch FROM now() - ts)::int as age_seconds
            FROM climate ORDER BY ts DESC LIMIT 1
        """)
        mode = await conn.fetchval(
            "SELECT value FROM system_state WHERE entity = 'greenhouse_state' ORDER BY ts DESC LIMIT 1"
        )
        # Sprint 23+: validate-on-emit through ClimateSnapshot. Schema drift
        # in the SELECT (e.g. a renamed column) fails here, not silently in
        # Iris's downstream parse.
        snap = ClimateSnapshot.model_validate({**dict(row), "mode": mode})
        return snap.model_dump_json()
    finally:
        await conn.close()


async def read_physical_crop_band_evidence(conn, day, greenhouse_id="vallery"):
    """Read only trusted-owner published revisions; invalid latest rows fail closed."""
    from verdify_schemas.physical_crop_band import PhysicalCropBandEvidence

    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '3000ms'")
            row = await conn.fetchrow(
                "SELECT reader_contract_version,day,greenhouse_id,served_at,revision_id,recorded_at,"
                "diagnostic,unavailable_reason FROM public.fn_physical_crop_band_evidence($1::date,$2::text)",
                day,
                greenhouse_id,
                timeout=3.5,
            )
        data = dict(row)
        if data["day"] != day or data["greenhouse_id"] != greenhouse_id:
            raise ValueError("physical evidence scope mismatch")
        if isinstance(data.get("diagnostic"), str):
            data["diagnostic"] = json.loads(data["diagnostic"])
        data["availability"] = "available" if data["unavailable_reason"] is None else "unavailable"
        return PhysicalCropBandEvidence.model_validate(data)
    except (asyncpg.QueryCanceledError, TimeoutError):
        reason = "db_statement_timeout"
    except (asyncpg.UndefinedFunctionError, asyncpg.UndefinedTableError, asyncpg.InsufficientPrivilegeError):
        reason = "reader_unavailable"
    except (ValidationError, ValueError, TypeError, KeyError, OverflowError):
        reason = "invalid_diagnostic"
    return PhysicalCropBandEvidence(day=day, greenhouse_id=greenhouse_id, unavailable_reason=reason)


@mcp.tool()
async def scorecard(target_date: str = "", include_realized_dryout: bool = False) -> str:
    """Get a daily scorecard; pass YYYY-MM-DD or omit for today.

    Inspect scorecard_contract_version and metric_semantics first. Contract 3
    (migration 309, #1623) has ONE temperature/VPD measurement basis: the dynamic
    served house band (band_house_* audit rows). compliance_pct /
    temp_compliance_pct / vpd_compliance_pct are the shares of 5-minute
    house-reading buckets inside that band (migration 290's daily_band_compliance;
    the database writes them). Stress hours are the hours below or above that band
    per axis and can overlap. They are not fixed-panel crop outcomes; coverage is
    unverified and no center probe is measured. Never widen the served band to
    improve the score.

    planner_score = compliance_pct at 100% weight, always:
    planner_score_resource_weight_pct and resource_terms_available are 0. kwh,
    therms, water_gal and cost_* are informational nominal-model estimates,
    never an objective; electric heat1 is the primary heat by design, so its
    runtime and cost are not something to minimise. water_gal is planning water
    (climate wetting + wall irrigation + wall fertigation); house/hose water is
    not planning information. Null means unavailable, not zero or perfect.
    Composite outcome fields remain null until their physical evidence contract
    is implemented.

    For ordinary Iris outcome review, explicitly call scorecard with a single
    target_date (YYYY-MM-DD) and include_realized_dryout=true for the prior
    completed solar night. target_date is both the scalar scorecard calendar day
    and the separate dry-out night START date; that night crosses local midnight.
    The opt-in adds one read under the existing DB budget, at most 500 episodes
    and 64 KiB of dry-out evidence. Ordinary calls do not run this query. Reuse
    the returned result within a planning cycle; do not poll or retry unavailable
    evidence. Inspect availability, evidence_status, confound_reasons, relay
    truth and observed AH/VPD response before using any disposition. Safety pass
    alone is not effectiveness; empty episodes or missing daylight evidence
    cannot prove zero admission, complete coverage or a causal crop benefit.

    Response is validated through verdify_schemas.ScorecardResponse. Partial days
    may contain null metrics; inspect evidence limitations before using a score."""
    conn = await _db()
    try:
        if target_date:
            d = datetime.strptime(target_date, "%Y-%m-%d").date()
        else:
            d = await conn.fetchval("SELECT (now() AT TIME ZONE 'America/Denver')::date")
        try:
            rows = await conn.fetch("SELECT * FROM fn_planner_scorecard($1::date)", d)
        except asyncpg.QueryCanceledError:
            return _json(
                {
                    "availability": "unavailable",
                    "reason": "db_statement_timeout",
                    "query_budget_ms": MCP_DB_STATEMENT_TIMEOUT_MS,
                    "guidance": "Do not infer zero performance; continue from fresh climate and forecast evidence.",
                }
            )
        try:
            sc = ScorecardResponse.from_metric_rows(rows)
        except ValidationError as e:
            return _json(
                {
                    "error": "ScorecardResponse validation failed — DB may have new metrics",
                    "details": json.loads(e.json()),
                    "raw": {r["metric"]: (float(r["value"]) if r["value"] is not None else None) for r in rows},
                }
            )
        sc.physical_crop_band_evidence = await read_physical_crop_band_evidence(conn, d)
        sc.route_only_crop_band_evidence = await read_route_only_crop_band_evidence(conn, d)
        if include_realized_dryout:
            sc.realized_solar_night_dryout = (
                await read_realized_dryout_evidence(conn, d, MCP_DB_STATEMENT_TIMEOUT_MS)
                if target_date
                else RealizedDryoutEvidence(unavailable_reason="explicit_night_date_required")
            )
        return sc.model_dump_json(by_alias=True)
    finally:
        await conn.close()


@mcp.tool()
async def equipment_state() -> str:
    """Get the last known state of all greenhouse equipment (relays, misters, heaters, fans, vent).

    since is the local time (America/Denver, with date and offset) of the row that reported the state.
    climate_age_seconds is the age of the newest climate reading, the same in every row: above 300 (or null) the
    controller is not reporting, and the states are its last word, not the state now."""
    conn = await _db()
    try:
        climate_age = await conn.fetchval(
            "SELECT extract(epoch FROM now() - ts)::int FROM climate ORDER BY ts DESC LIMIT 1"
        )
        rows = await conn.fetch("""
            SELECT equipment, state, ts
            FROM (SELECT DISTINCT ON (equipment) equipment, state, ts
                  FROM equipment_state ORDER BY equipment, ts DESC) sub
            WHERE equipment IN ('fan1','fan2','vent','fog','heat1','heat2',
                'mister_south','mister_west','mister_center')
            ORDER BY equipment
        """)
        validated = [
            EquipmentStateRow(
                equipment=r["equipment"],
                state=r["state"],
                since=_local_time(r["ts"]),
                climate_age_seconds=climate_age,
            ).model_dump(mode="json")
            for r in rows
        ]
        return json.dumps(validated)
    finally:
        await conn.close()


@mcp.tool()
async def forecast(hours: int = 72) -> str:
    """Get weather forecast summary for the next N hours (default 72).
    Returns hourly temp, RH, VPD, cloud cover, solar radiation. time is the hour and fetched_at the moment the
    forecast was fetched, both America/Denver with date and offset: an old fetched_at is an old forecast."""
    try:
        hours = max(1, min(int(hours), 168))
    except (TypeError, ValueError):
        return json.dumps({"error": "hours must be an integer between 1 and 168"})
    conn = await _db()
    try:
        try:
            rows = await conn.fetch(
                """
            SELECT ts, fetched_at,
                   round(temp_f::numeric,0) as temp, round(rh_pct::numeric,0) as rh,
                   round(vpd_kpa::numeric,2) as vpd, round(cloud_cover_pct::numeric,0) as cloud,
                   round(GREATEST(COALESCE(direct_radiation_w_m2,0),0)::numeric,0) as solar
            FROM (
                SELECT DISTINCT ON (ts) ts, temp_f, rh_pct, vpd_kpa, cloud_cover_pct,
                       direct_radiation_w_m2, fetched_at
                FROM weather_forecast
                WHERE ts > now() AND ts < now() + ($1::int * interval '1 hour')
                ORDER BY ts, fetched_at DESC
            ) sub
            ORDER BY ts
            LIMIT $1
                """,
                hours,
            )
        except asyncpg.QueryCanceledError:
            return _json(
                {
                    "availability": "unavailable",
                    "reason": "db_statement_timeout",
                    "query_budget_ms": MCP_DB_STATEMENT_TIMEOUT_MS,
                    "guidance": "Do not infer benign weather from an unavailable forecast.",
                }
            )
        validated = [
            ForecastSummaryRow.model_validate(
                {**dict(r), "time": _local_time(r["ts"]), "fetched_at": _local_time(r["fetched_at"])}
            ).model_dump(mode="json")
            for r in rows
        ]
        return json.dumps(validated)
    finally:
        await conn.close()


# ═══════════════════════════════════════════════════════════════
# SETPOINT TOOLS
# ═══════════════════════════════════════════════════════════════


_SERVED_BAND_PARAMETERS = ("temp_low", "temp_high", "vpd_low", "vpd_high", "temp_target", "vpd_target")


@mcp.tool()
async def get_setpoints() -> str:
    """Get all current active setpoints: the served band now (source band) and each other setting's newest value.

    updated is the local time (America/Denver, with date and offset) of that value; the band's is now."""
    conn = await _db()
    try:
        # The band has one source, fn_band_setpoints (RULINGS AF2): the settings ledger's band rows are not it.
        rows = await conn.fetch(
            """
            WITH band AS (
                SELECT p.parameter, p.value, 'band'::text AS source, now() AS ts
                  FROM fn_band_setpoints(now()) b,
                       LATERAL (VALUES ('temp_low', b.temp_low), ('temp_high', b.temp_high),
                                       ('vpd_low', b.vpd_low), ('vpd_high', b.vpd_high),
                                       ('temp_target', b.temp_target), ('vpd_target', b.vpd_target)) p(parameter, value)
            ), ledger AS (
                SELECT DISTINCT ON (parameter) parameter, value, source, ts
                  FROM setpoint_changes
                 WHERE parameter <> ALL($2::text[])
                 ORDER BY parameter, ts DESC
            )
            SELECT parameter, round(value::numeric,3) as value, source, ts
            FROM (SELECT * FROM band WHERE value IS NOT NULL UNION ALL SELECT * FROM ledger) sub
            WHERE parameter = ANY($1::text[])
            ORDER BY parameter
            """,
            sorted(ALL_TUNABLES),
            list(_SERVED_BAND_PARAMETERS),
        )
        validated = [
            SetpointSummary.model_validate({**dict(r), "updated": _local_time(r["ts"])}).model_dump(mode="json")
            for r in rows
        ]
        return json.dumps(validated)
    finally:
        await conn.close()


# ═══════════════════════════════════════════════════════════════
# REVIEW REQUEST
# ═══════════════════════════════════════════════════════════════


@mcp.tool()
async def review_run(
    review_date: Annotated[
        str,
        Field(description="America/Denver day to review, YYYY-MM-DD; default yesterday. Today or earlier."),
    ] = "",
):
    """Request a manual review (the manual trigger). The ingestor delivers it to Iris within a minute; Iris reads
    the record of that day and writes one review with review_write. Returns the review's run_id."""
    from verdify_schemas.review import ReviewRequested

    caller = current_actor()
    if caller is None:
        return _tool_problem(problem("forbidden", "A review request needs a resolved caller"))
    today = datetime.now(_DENVER_TZ).date()
    if review_date:
        try:
            day = date.fromisoformat(review_date)
        except ValueError:
            return _tool_problem(problem("invalid_request", "review_date must be YYYY-MM-DD", field="review_date"))
        if day > today:
            return _tool_problem(problem("invalid_request", "review_date is in the future", field="review_date"))
    else:
        day = today - timedelta(days=1)
    run_id = str(uuid4())
    conn = await _db()
    try:
        await conn.execute(
            "INSERT INTO planner_review (run_id, kind, review_date, requested_by) VALUES ($1::uuid, 'manual', $2, $3)",
            run_id,
            day,
            caller.source,
        )
    finally:
        await conn.close()
    return _tool_ok(ReviewRequested(run_id=run_id, review_date=day))


# ═══════════════════════════════════════════════════════════════
# REVIEW TOOL (climate refactor 5.1: the planner is a daily reviewer)
# ═══════════════════════════════════════════════════════════════


@mcp.tool()
async def review_write(
    trigger_id: Annotated[str, Field(description="The review's run id, from the audit header of the wake-up")],
    summary: Annotated[str, Field(min_length=1, max_length=4000, description="The review, plain text")],
    band_proposal: Annotated[
        dict[str, Any] | None,
        Field(
            description=(
                'Optional band edit proposal, a JSON object: {"anchors": {"<band row>": <number>, ...}, '
                '"price": "<the price-list row(s) you quote, as one string>", "reason": "<why>"}. '
                "A proposal only: the owner applies it in the band editor or does not. It is refused, with the reason, when "
                "the band editor would refuse to save it over the stored band."
            )
        ),
    ] = None,
):
    """Store the review for this wake-up (once). It writes no setting, no band and no plan."""
    from verdify_schemas.review import ReviewWrite, ReviewWritten
    from verdify_services import band_profile as band_service

    if current_actor() is None:
        return _tool_problem(problem("forbidden", "A review needs a resolved caller"))
    try:
        run_id = str(UUID(trigger_id))
    except (TypeError, ValueError):
        return _tool_problem(problem("invalid_request", "trigger_id must be the review's run id", field="trigger_id"))
    try:
        review = ReviewWrite.model_validate({"summary": summary, "band_proposal": band_proposal})
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ())) or "band_proposal"
        return _tool_problem(problem("invalid_request", f"{where}: {first.get('msg')}"[:300], field="band_proposal"))
    proposal = review.band_proposal.model_dump(mode="json") if review.band_proposal else None
    conn = await _db()
    try:
        if review.band_proposal is not None:
            # The band editor's own checks, over the stored band: a proposal the owner could not save is not stored.
            try:
                await band_service.check_proposal(conn, review.band_proposal.anchors)
            except ServiceError as refused:
                detail = f"band_proposal: {refused.problem.detail}"
                return _tool_problem(problem(refused.problem.code, detail, field="band_proposal"))
        row = await conn.fetchrow(
            """
            UPDATE planner_review
               SET status = 'written', written_at = now(), summary = $2, band_proposal = $3::jsonb
             WHERE run_id = $1::uuid AND status IN ('requested', 'delivered') AND written_at IS NULL
            RETURNING kind, review_date
            """,
            run_id,
            review.summary,
            json.dumps(proposal) if proposal is not None else None,
        )
    finally:
        await conn.close()
    if row is None:
        return _tool_problem(problem("not_found", "No open review has this run id (already written or unknown)"))
    return _tool_ok(ReviewWritten(run_id=run_id, kind=row["kind"], review_date=row["review_date"]))


# ═══════════════════════════════════════════════════════════════
# HISTORY TOOL
# ═══════════════════════════════════════════════════════════════


HISTORY_MAX_ROWS = 500
_HISTORY_EQUIPMENT = ("fan1", "fan2", "vent", "fog", "heat1", "heat2", "mister_south", "mister_west", "mister_center")
# $1 is the bucket and $2 the window. Newest first, one row past the cap, so a cut answer keeps the newest buckets.
_HISTORY_SQL = {
    "climate": """
        SELECT time_bucket($1::interval, ts) AS time,
               round(avg(temp_avg)::numeric, 1) AS temp_f,
               round(avg(vpd_avg)::numeric, 2) AS vpd_kpa,
               round(avg(rh_avg)::numeric, 0) AS rh_pct,
               round(avg(dew_point)::numeric, 1) AS dew_point_f,
               round(avg(outdoor_temp_f)::numeric, 1) AS outdoor_temp,
               round(avg(outdoor_rh_pct)::numeric, 0) AS outdoor_rh
        FROM climate WHERE ts > now() - $2::interval AND temp_avg IS NOT NULL
        GROUP BY 1 ORDER BY 1 DESC""",
    "energy": """
        SELECT time_bucket($1::interval, ts) AS time,
               round(avg(COALESCE(abs(ch0_power_w) + abs(ch1_power_w), abs(watts_total)))::numeric, 0) AS watts
        FROM energy WHERE ts > now() - $2::interval
        GROUP BY 1 ORDER BY 1 DESC""",
    "outdoor": """
        SELECT time_bucket($1::interval, ts) AS time,
               round(avg(outdoor_temp_f)::numeric, 1) AS temp_f,
               round(avg(outdoor_rh_pct)::numeric, 0) AS rh_pct,
               round(avg(solar_irradiance_w_m2)::numeric, 0) AS solar_w
        FROM climate WHERE ts > now() - $2::interval AND outdoor_temp_f IS NOT NULL
        GROUP BY 1 ORDER BY 1 DESC""",
    # equipment_state holds changes, so each row is the relay's state until its next one. The state at the start of the
    # window is the newest row before it. Each span is divided over the buckets it covers; a relay's bucket counts only
    # the time in which its state is known.
    "equipment": f"""
        WITH relay AS (
            SELECT equipment FROM unnest(ARRAY[{", ".join(f"'{name}'" for name in _HISTORY_EQUIPMENT)}]) AS r(equipment)
        ), event AS (
            SELECT relay.equipment, before.state, now() - $2::interval AS ts
              FROM relay CROSS JOIN LATERAL (
                   SELECT e.state FROM equipment_state e
                    WHERE e.equipment = relay.equipment AND e.ts <= now() - $2::interval
                    ORDER BY e.ts DESC LIMIT 1) AS before
            UNION ALL
            SELECT e.equipment, e.state, e.ts FROM equipment_state e
             WHERE e.ts > now() - $2::interval AND e.ts <= now() AND e.equipment IN (SELECT equipment FROM relay)
        ), span AS (
            SELECT equipment, state, ts AS began,
                   lead(ts, 1, now()) OVER (PARTITION BY equipment ORDER BY ts) AS ended
              FROM event
        ), part AS (
            SELECT span.equipment, span.state, bucket.time,
                   extract(epoch FROM least(span.ended, bucket.time + $1::interval)
                                      - greatest(span.began, bucket.time)) AS seconds
              FROM span CROSS JOIN LATERAL generate_series(
                   time_bucket($1::interval, span.began), span.ended, $1::interval) AS bucket(time)
        )
        SELECT time, equipment,
               round(100 * coalesce(sum(seconds) FILTER (WHERE state), 0) / sum(seconds), 0) AS on_pct
        FROM part WHERE seconds > 0
        GROUP BY 1, 2 ORDER BY 1 DESC, 2""",
    "diagnostics": """
        SELECT time_bucket($1::interval, ts) AS time,
               round(avg(wifi_rssi)::numeric, 0) AS wifi_rssi,
               round(avg(heap_bytes)::numeric, 0) AS heap_bytes,
               round(max(uptime_s)::numeric, 0) AS uptime_s
        FROM diagnostics WHERE ts > now() - $2::interval
        GROUP BY 1 ORDER BY 1 DESC""",
}


def _history_page(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """The newest ``HISTORY_MAX_ROWS`` of ``rows`` (newest first), oldest first, and whether older ones were cut. A
    bucket the cut would split is left out whole."""
    cut = len(rows) > HISTORY_MAX_ROWS
    kept = [dict(row) for row in rows[:HISTORY_MAX_ROWS]]
    if cut:
        split = rows[HISTORY_MAX_ROWS]["time"]
        kept = [row for row in kept if row["time"] != split]
    return sorted(kept, key=lambda row: (row["time"], row.get("equipment", ""))), cut


@mcp.tool()
async def history(metric: str = "climate", hours: int = 24, resolution_min: int = 15) -> str:
    """Get historical time-bucketed data for any sensor domain.
    metric: 'climate' (temp, vpd, rh, dew_point), 'equipment' (on_pct: the share of each bucket's time a relay was on),
            'energy' (power watts), 'outdoor' (weather station), 'diagnostics' (ESP32 health)
    hours: lookback window (default 24)
    resolution_min: bucket size in minutes (default 15)
    Returns {"rows": [...], "truncated": bool, "note": str or null}: rows are time-bucketed records, oldest first, at
    most 500. When the window holds more, the newest are returned, truncated is true and note says from when they run."""
    sql = _HISTORY_SQL.get(metric)
    if sql is None:
        return json.dumps({"error": f"Unknown metric '{metric}'. Use: {', '.join(_HISTORY_SQL)}"})
    if hours < 1 or resolution_min < 1:
        return json.dumps({"error": "hours and resolution_min must be 1 or more"})
    try:
        bucket, window = timedelta(minutes=resolution_min), timedelta(hours=hours)
    except OverflowError:
        return json.dumps({"error": "hours or resolution_min is too large"})

    conn = await _db()
    try:
        found = await conn.fetch(f"{sql} LIMIT {HISTORY_MAX_ROWS + 1}", bucket, window)
    finally:
        await conn.close()
    rows, cut = _history_page(found)
    note = None
    if cut:
        since = f"from {rows[0]['time'].isoformat()}" if rows else "none"
        note = (
            f"Cut to the newest rows ({since}): the window of {hours} h holds more than {HISTORY_MAX_ROWS}. "
            "Ask for fewer hours or a larger resolution_min to see it whole."
        )
    return _json({"rows": rows, "truncated": cut, "note": note})


# ═══════════════════════════════════════════════════════════════
# ALERT MANAGEMENT
# ═══════════════════════════════════════════════════════════════


def _alert_row(alert: alerts_service.Alert) -> dict[str, Any]:
    """A merged alert in the tool's row shape. A resolved row is acknowledged only when that came after its last raise:
    a probe's alert opens again in its old row, which keeps the old acknowledgement."""
    seen = alert.last_seen_at or alert.first_seen_at
    acknowledged = alert.status == "acknowledged"
    if alert.status == "resolved" and alert.acknowledged_at is not None:
        acknowledged = alert.acknowledged_at >= seen
    return {
        "id": alert.id,
        "time": seen.astimezone(ZoneInfo("America/Denver")).strftime("%m-%d %H:%M"),
        "alert_type": alert.alert_type,
        "severity": alert.severity,
        "message": alert.message,
        "disposition": alert.status,
        "acknowledged": acknowledged,
        "resolved": alert.status == "resolved",
        "count": alert.count,
    }


async def _recent_alert_rows(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """Every page of ``alerts.list(status="recent")``: every open alert plus the last 24 h of resolved ones."""
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = await alerts_service.list(conn, status="recent", limit=alerts_service.LIMIT_MAX, cursor=cursor)
        rows.extend(_alert_row(alert) for alert in page.items)
        cursor = page.next_cursor
        if cursor is None:
            return rows


def _alert_refusal(alert_id: int, refused: ServiceError) -> str:
    if refused.problem.code == "unknown_target":
        return json.dumps({"error": f"alert_id {alert_id} not found"})
    return json.dumps({"error": refused.problem.detail})


@mcp.tool()
async def alerts(action: str = "list", alert_id: int = 0, data: str = "") -> str:
    """Manage greenhouse alerts. Actions: list, acknowledge, resolve.
    list: every open alert plus those resolved in the last 24 h, repeats merged into one row with their count.
    disposition is open, acknowledged (somebody has seen it, and it is still open) or resolved; acknowledged is true
    only when somebody acknowledged the alert, so it is false for one that closed by itself
    acknowledge: mark every repeat as seen
    resolve: close every repeat with resolution notes (data can be JSON or plain text)
    acknowledge and resolve are recorded as the calling credential (agent:<name> or
    agent:admin); acknowledged_by and resolved_by in data are ignored. The daily reviewer
    only lists."""
    if action != "list" and (caller := current_actor()) is not None and caller.source == "iris":
        return json.dumps({"error": "forbidden: the daily reviewer only lists alerts"})
    d: dict[str, Any] = {}
    if data:
        try:
            parsed = json.loads(data)
        except ValueError:
            parsed = None
        d = parsed if isinstance(parsed, dict) else {"resolution": data}
    conn = await _db()
    try:
        if action == "list":
            return _json(await _recent_alert_rows(conn))

        elif action == "acknowledge" and alert_id:
            # VD-59: the actor comes only from the request, never from data.
            actor = _service_actor()
            if actor is None:
                return json.dumps({"error": "forbidden: no resolved caller"})
            try:
                acknowledged = await alerts_service.ack(conn, actor, alert_id, None, None)
            except ServiceError as refused:
                return _alert_refusal(alert_id, refused)
            # ack touches only rows with resolved_at IS NULL: a resolved row's merged row reads resolved.
            done = "already_resolved" if acknowledged.value.status == "resolved" else "acknowledged"
            return json.dumps({"ok": True, "alert_id": alert_id, "action": done})

        elif action == "resolve" and alert_id:
            # VD-59: the actor comes only from the request, never from data.
            actor = _service_actor()
            if actor is None:
                return json.dumps({"error": "forbidden: no resolved caller"})
            try:
                res = AlertResolvePayload.model_validate(
                    {
                        "resolved_by": actor.source,
                        "resolution": d.get("resolution") or f"Resolved by {actor.source}",
                    }
                )
            except ValidationError as e:
                return json.dumps({"error": "AlertResolvePayload validation failed", "details": json.loads(e.json())})
            try:
                await alerts_service.resolve(conn, actor, alert_id, res.resolution, None)
            except ServiceError as refused:
                return _alert_refusal(alert_id, refused)
            return json.dumps({"ok": True, "alert_id": alert_id, "action": "resolved"})

        return json.dumps({"error": f"Unknown action '{action}'. Use: list, acknowledge, resolve"})
    finally:
        await conn.close()


# ═══════════════════════════════════════════════════════════════
# SETTINGS AND ACTIVITY (architecture §5.6)
# ═══════════════════════════════════════════════════════════════


@mcp.tool()
@_answers_problems
async def set_setting(
    param: Annotated[str, Field(description="The setting's registry name, as the settings tool lists it.")],
    value: Annotated[
        float | None, Field(description="The value to store, in the setting's unit. Omit it with release=true.")
    ] = None,
    release: Annotated[bool, Field(description="True, with no value: release the setting to its default.")] = False,
    manual: Annotated[bool, Field(description="Hold the value manual. Stored as passed.")] = False,
    reason: Annotated[str | None, Field(description="Why, at most 500 characters.")] = None,
    request_id: Annotated[
        str | None, Field(description="A UUID you generate; a retry with the same one and payload changes nothing.")
    ] = None,
    trigger_id: Annotated[
        str | None, Field(description="Optional review run id (UUID), kept only in the activity log.")
    ] = None,
    planner_instance: Annotated[
        Literal["local", "opus"] | None, Field(description="Optional planner instance, kept only in the activity log.")
    ] = None,
):
    """Change an operator switch within the registry, or release it. Any other setting is refused (`forbidden`).

    REST twins: API-10 `PUT /v1/settings/{param}` (a write: pass value) and API-11
    `DELETE /v1/settings/{param}` (a release: release=true and no value). Any other combination is
    `invalid_request`. The change reaches the controller through the dispatcher's next pass.

    manual defaults to false here; a write stores the flag it carries, so writing a manual setting without
    manual=true clears it (manual_before and the activity log say so).

    Returns the API-10 DesiredSetting: the snapped value, snapped_from when snapping changed it, manual,
    manual_before and state `requested`. The same request_id and payload return the stored JSON with a top-level
    replayed: true and append nothing.

    Refusals are Problem JSON with isError: `unknown_target`; `read_only` with the reason; `out_of_range` with min,
    max and current; `manual` when Iris writes or releases a setting whose newest row is manual (a person's value
    stays; other agents' writes win); `request_id_reused` when the same request_id carries another payload;
    `invalid_request` when request_id or trigger_id is not a UUID; `forbidden` when the call has no resolved caller,
    for an owner-only setting, which only the owner sets from the dashboard (the band rows, the zone VPD curves,
    the zone priorities, the manual override timeout and the drying cost limit), and for every setting that is not
    an operator switch: an agent writes no climate value.

    trigger_id and planner_instance only annotate the activity log."""
    actor = _service_actor()
    if actor is None:
        raise ServiceError(problem("forbidden", "set_setting needs a resolved caller"))
    if release:
        if value is not None:
            raise ServiceError(problem("invalid_request", "A release takes no value", field="value"))
        if manual:
            raise ServiceError(problem("invalid_request", "A release cannot be manual", field="manual"))
    elif value is None:
        raise ServiceError(problem("invalid_request", "Pass value, or release=true with no value", field="value"))
    request_key = _uuid_argument("request_id", request_id)
    trigger = _uuid_argument("trigger_id", trigger_id)
    # Only the activity detail: nothing here reads, locks or updates a planner delivery or trigger ledger row.
    extra_detail = {
        name: audit
        for name, audit in (("trigger_id", trigger), ("planner_instance", planner_instance))
        if audit is not None
    }
    async with _service_connection() as conn:
        if release:
            result = await settings_service.release(conn, actor, param, reason, request_key, extra_detail=extra_detail)
        else:
            result = await settings_service.write(
                conn, actor, param, value, manual, reason, request_key, extra_detail=extra_detail
            )
    return _tool_ok(result.value, replayed=result.replayed)


def _setting_selected(
    setting: settings_service.Setting,
    param: str | None,
    group: str | None,
    writable_only: bool,
    manual_only: bool,
) -> bool:
    return (
        (param is None or setting.param == param)
        and (group is None or setting.group == group)
        and (not writable_only or setting.writable)
        and (not manual_only or (setting.desired is not None and setting.desired.manual))
    )


@mcp.tool()
@_answers_problems
async def settings(
    param: Annotated[str | None, Field(description="One setting's registry name.")] = None,
    group: Annotated[
        settings_service.SettingGroup | None, Field(description="Only the rows of this Setting.group.")
    ] = None,
    writable_only: Annotated[bool, Field(description="Only the rows a write can change now.")] = False,
    manual_only: Annotated[bool, Field(description="Only the rows whose newest desired row is manual.")] = False,
    since: Annotated[
        str | None, Field(description="History start, ISO-8601 with its UTC offset (API-12's from).")
    ] = None,
    until: Annotated[str | None, Field(description="History end, ISO-8601 with its UTC offset (API-12's to).")] = None,
):
    """Read the settings catalog, or one setting's history.

    REST twins: API-09 `GET /v1/settings` and API-12 `GET /v1/settings/{param}/history`.

    With no window: API-09's `{items, server_time}`, filtered by param, group, writable_only and manual_only. Each
    row carries applied_from (whose value is in force: manual, desired, band or default), min, max, step,
    its desired row and its readback state, and `help`: what the setting is (summary), what the
    controller does with it (effect), what raising and lowering it does (raise, lower; for a switch, turning it on and
    off) and any caution, the same words the dashboard shows; a guardrail row has guardrail true. A read-only row
    carries read_only_kind, and a derived row source_params, the writable settings it is computed from. Explain a
    change with that text. Narrow it: the whole catalog is large.

    With param, since and until all given: API-12's SettingHistory over [since, until), the desired rows and readback
    change points; since and until map to API-12's from and to, and the other filters do not apply. since or until without the other two is `invalid_request`. An unknown param in a history read is
    `not_found`. Refusals are Problem JSON with isError."""
    if since is None and until is None:
        async with _service_connection() as conn:
            rows = await reads_service.settings_rows(conn)
        items = [row for row in rows.items if _setting_selected(row, param, group, writable_only, manual_only)]
        return _tool_ok(rows.model_copy(update={"items": items}))
    if param is None or since is None or until is None:
        raise ServiceError(
            problem(
                "invalid_request",
                "A history read needs param, since and until together",
                field="since" if since is None else "until" if until is None else "param",
            )
        )
    from_, to = _time_argument("since", since), _time_argument("until", until)
    async with _service_connection() as conn:
        return _tool_ok(await reads_service.setting_history(conn, param, from_, to))


@mcp.tool()
@_answers_problems
async def activity(
    source: Annotated[
        str | None, Field(description="dashboard, iris, system, agent (every agent) or agent:<name>.")
    ] = None,
    actor: Annotated[str | None, Field(description="The actor's exact name.")] = None,
    action: Annotated[str | None, Field(description="A prefix, such as setting.write or irrigation.")] = None,
    target: Annotated[str | None, Field(description="The exact target: a setting, plan id, alert id or line.")] = None,
    since: Annotated[
        str | None, Field(description="Oldest time, ISO-8601 with its UTC offset (API-17's from).")
    ] = None,
    limit: Annotated[int, Field(description="Rows per page, 1 to 200.")] = activity_service.LIMIT_DEFAULT,
    cursor: Annotated[str | None, Field(description="The previous page's next_cursor.")] = None,
):
    """Read every write by people, Iris, agents and the system, newest first: what happened to your writes and who
    changed the same target since.

    REST twin: API-17 `GET /v1/activity`. Returns ActivityPage `{items, next_cursor}`; each setting row carries its
    readback state and confirmed_at. since maps to API-17's from. Narrow it: a plan.write row lists every row its
    plan wrote, up to hundreds. A bad filter, limit, cursor or time is `invalid_request` as Problem JSON with
    isError."""
    from_ = _time_argument("since", since)
    async with _service_connection() as conn:
        return _tool_ok(
            await reads_service.activity_page(
                conn,
                source=source,
                actor=actor,
                action=action,
                target=target,
                from_=from_,
                limit=limit,
                cursor=cursor,
            )
        )


# ── The house band (#1334): API-23's read, never its Save ──
# The band is operator-owned (decisions 2026-11-05): there is no band write tool, and Iris is not in these reads'
# audience. API-24 (PUT /v1/band/profile) stays the dashboard's.

_BAND_DAY_DESCRIPTION = "America/Denver day, YYYY-MM-DD, at most 400 days from today; default today."


def _band_day(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ServiceError(problem("invalid_request", "day is a local date, YYYY-MM-DD", field="day")) from exc


def _band_temp(description: str, minimum: float | None = None):
    return Field(default=None, description=f"{description}, °F.", ge=minimum)


def _band_vpd(description: str, minimum: float | None = None):
    return Field(default=None, description=f"{description}, kPa.", ge=minimum)


@mcp.tool()
@_answers_problems
async def band_profile(day: Annotated[str | None, Field(description=_BAND_DAY_DESCRIPTION)] = None):
    """Read the house band: its profile, its 24 anchors and its curve over one day. REST twin: API-23
    (GET /v1/band/profile) with no draft; the same JSON (BandProfilePreview).

    It only reads. Returns current (profile: day and night targets, the temperature ± widths and the VPD range below
    and above; the 24 raw anchors; simple), the day's curve at 10-min steps of t (temp and vpd low, target and high,
    as the controller evaluates them), the sun times, the guardrails, overshoot, the night heat estimate, the expected night VPD ribbon and its fit, findings,
    measured (the last 24 h of house temp_avg and vpd_avg on t by local clock time: today's before now, yesterday's
    after) and forecast (the day's outdoor temperature and VPD). draft equals current and changed is empty. Unknown
    values are null, never 0.

    There is no band write tool: the band is operator-owned and is saved on the dashboard (Control → Band). Use
    band_profile_preview to evaluate a change. Refusals return the Problem JSON with isError: invalid_request (day),
    read_only (the house band has no complete anchor set), query_timeout and unavailable (both retryable)."""
    from verdify_services import band_profile as band_service

    parsed = _band_day(day)
    async with _service_connection() as conn:
        return _tool_ok(await band_service.preview(conn, None, None, parsed))


@mcp.tool()
@_answers_problems
async def band_profile_preview(
    temp_day: Annotated[float | None, _band_temp("Temperature target at solar noon")] = None,
    temp_night: Annotated[float | None, _band_temp("Temperature target at solar midnight")] = None,
    temp_width_day: Annotated[float | None, _band_temp("± around the day target", 0)] = None,
    temp_width_night: Annotated[float | None, _band_temp("± around the night target", 0)] = None,
    vpd_day: Annotated[float | None, _band_vpd("VPD target at solar noon")] = None,
    vpd_night: Annotated[float | None, _band_vpd("VPD target at solar midnight")] = None,
    vpd_below_day: Annotated[float | None, _band_vpd("Range below the day target", 0)] = None,
    vpd_above_day: Annotated[float | None, _band_vpd("Range above the day target", 0)] = None,
    vpd_below_night: Annotated[float | None, _band_vpd("Range below the night target", 0)] = None,
    vpd_above_night: Annotated[float | None, _band_vpd("Range above the night target", 0)] = None,
    anchors: Annotated[
        dict[str, float] | None,
        Field(description='Advanced: raw house anchors by param, such as {"band_temp_low_sr": 62.5}.'),
    ] = None,
    day: Annotated[str | None, Field(description=_BAND_DAY_DESCRIPTION)] = None,
):
    """Evaluate a draft of the house band without saving it. REST twin: API-23 (GET /v1/band/profile) with the same
    fields; the same JSON (BandProfilePreview).

    It only reads: nothing is stored and nothing reaches the controller. A field left out keeps the band's value; any
    temperature field recompiles the temperature series with sunrise and sunset at the midpoint of noon and midnight,
    any VPD field the VPD series; anchors then override single raw anchors. Returns current and draft (profile, anchors,
    simple), changed (the anchors a Save would write), both curves over the day at 10-min steps of t, findings (error: band_order, guardrail, band_width (narrower than the
    control law's minimum widths anywhere in the day), night_floor (the law's drying line, vpd_low plus its drying
    margin, under the night floor anywhere in the night; guardrails carries the numbers); warning: overshoot,
    dewpoint_unreached), the night heat estimate for both, the expected night VPD,
    measured (the last 24 h of the house reading on t) and forecast (outdoor). Unknown values are null, never 0.

    There is no band write tool: the band is operator-owned and is saved on the dashboard (Control → Band). Refusals
    return the Problem JSON with isError: invalid_request (day), unknown_target (an anchor that is not a house band
    anchor), out_of_range (an anchor outside its registry bounds), read_only (the house band has no complete anchor
    set), query_timeout and unavailable (both retryable). A field outside its schema is refused before the tool runs."""
    from verdify_services import band_profile as band_service

    patch = band_service.BandProfilePatch(
        temp_day=temp_day,
        temp_night=temp_night,
        temp_width_day=temp_width_day,
        temp_width_night=temp_width_night,
        vpd_day=vpd_day,
        vpd_night=vpd_night,
        vpd_below_day=vpd_below_day,
        vpd_above_day=vpd_above_day,
        vpd_below_night=vpd_below_night,
        vpd_above_night=vpd_above_night,
    )
    parsed = _band_day(day)
    async with _service_connection() as conn:
        return _tool_ok(await band_service.preview(conn, patch, dict(anchors or {}), parsed))


# ═══════════════════════════════════════════════════════════════
# Sprint 23 — Topology + crop-history tools
# ═══════════════════════════════════════════════════════════════
#
# These expose the topology tables (zones/shelves/positions/equipment)
# and the crop-history views, so an answer can reference
# "what is currently at SOUTH-FLOOR-1" instead of opaque zone strings.


# ═══════════════════════════════════════════════════════════════
# IRRIGATION WRITES (VD-64, #1177; VD-61, #1174)
# ═══════════════════════════════════════════════════════════════
# Thin adapters over verdify_services.irrigation.writes: the same validation, refusal codes and activity row as the
# operator API's API-IRR-03 to -08 and -13, and the same JSON. The actor comes only from current_actor().
# verdify_services and mcp.types are imported inside the functions: CI loads this module under a FastMCP stub without the
# MCP runtime.

ScheduleLineId = Literal["L01", "L02", "L04", "L05", "L06", "L07", "L08", "L09", "L10"]
MisterLineId = Literal["L04", "L07", "L09"]
LineTarget = Literal[LineId, "all"]

_WaterReason = Annotated[str | None, Field(description="Why, at most 500 characters; shown in Activity.")]
_WaterRequestId = Annotated[
    str | None, Field(description="A UUID; the same one and arguments replay the stored result.")
]
_WaterTriggerId = Annotated[str | None, Field(description="Kept only in the activity log.")]
_WaterPlannerInstance = Annotated[str | None, Field(description="Kept only in the activity log.")]


class ScheduleStart(BaseModel):
    """The OpenAPI ScheduleStart: clock with a local HH:MM, or a solar kind with offset_min (0 when left out)."""

    model_config = ConfigDict(extra="forbid")

    kind: StartKind
    clock: Annotated[
        str | None,
        Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$", description="Local HH:MM, when kind is clock."),
    ] = None
    offset_min: Annotated[
        int | None, Field(ge=-240, le=240, description="Minutes from the solar event, when kind is not clock.")
    ] = None


async def _irrigation_write(tool: str, write):
    """Run one irrigation write as the request's actor (current_actor(), never an argument) on its own
    connection: the service's JSON, or the Problem JSON with isError."""
    from verdify_services.actor import Actor
    from verdify_services.problems import ServiceError, problem

    caller = current_actor()
    if caller is None:
        return _tool_problem(problem("forbidden", "A water write needs a resolved caller: a named agent or admin"))
    actor = Actor(source=caller.source, name=caller.name)
    conn = None
    try:
        conn = await _db()
        result = await write(conn, actor)
    except ServiceError as refused:
        return _tool_problem(refused.problem)
    except Exception as exc:  # the database or its connection; never a refusal
        print(f"[mcp.{tool}] failed: {type(exc).__name__}", file=sys.stderr)
        return _tool_problem(
            problem(
                "unavailable",
                "The irrigation service could not answer. Retry with the same request_id: it stores the "
                "write once and returns it if it was stored",
            )
        )
    finally:
        if conn is not None:
            await conn.close()
    return _tool_ok(result.value, replayed=result.replayed)


@mcp.tool()
async def irrigation_schedule_set(
    slot_id: Annotated[
        int | None,
        Field(ge=1, le=65535, description="The schedule to edit or delete; leave it out to create one."),
    ] = None,
    delete: Annotated[bool, Field(description="Delete the schedule slot_id names; send no schedule field.")] = False,
    line_id: Annotated[
        ScheduleLineId | None,
        Field(description="The relay: L01, L02 or L04-L10. To create, give it or circuit_id and variant."),
    ] = None,
    circuit_id: Annotated[
        Literal["wall_drip", "center_drip", "center_mister", "south_mister", "west_mister"] | None,
        Field(
            description="Instead of line_id (#1336): the physical line: wall_drip (every wall and shelf), center_drip, "
            "center_mister, south_mister or west_mister. Send variant with it."
        ),
    ] = None,
    variant: Annotated[
        Literal["clean", "fertilized"] | None,
        Field(
            description="With circuit_id: clean water, or fertilized (opens the fertilizer master valve L03; clean "
            "never does). A variant whose valve is not wired is unknown_target."
        ),
    ] = None,
    days: Annotated[list[Weekday] | None, Field(min_length=1, description="The weekdays. Needed to create.")] = None,
    start: Annotated[ScheduleStart | None, Field(description="When it starts each day. Needed to create.")] = None,
    on_s: Annotated[
        int | None,
        Field(ge=10, le=7200, description="Seconds per run or pulse; misters 10-90. Needed to create."),
    ] = None,
    count: Annotated[int | None, Field(ge=1, le=60, description="Pulses in a mist window; drips 1.")] = None,
    gap_s: Annotated[
        int | None, Field(ge=0, le=600, description="Seconds between pulses: misters 30-600; drips 0.")
    ] = None,
    prewet_s: Annotated[int | None, Field(ge=0, le=1800, description="Fertilizer lines: clean seconds before.")] = None,
    flush_s: Annotated[int | None, Field(ge=0, le=1800, description="Fertilizer lines: clean seconds after.")] = None,
    degraded_only: Annotated[
        bool | None, Field(description="L04, L07 and L09: run only while the zone's VPD sensor is degraded.")
    ] = None,
    enabled: Annotated[bool | None, Field(description="Whether it runs; a disabled schedule stays stored.")] = None,
    label: Annotated[str | None, Field(max_length=60, description="A short name, shown on Water.")] = None,
    manual: Annotated[bool, Field(description="Stored on a create or edit; false unless you pass true.")] = False,
    reason: _WaterReason = None,
    request_id: _WaterRequestId = None,
    trigger_id: _WaterTriggerId = None,
    planner_instance: _WaterPlannerInstance = None,
):
    """Changes watering only; it writes no climate value and is not a review.

    Create, edit or delete a schedule. REST twins: API-IRR-03 (POST /v1/irrigation/schedules), API-IRR-04 (PUT
    /v1/irrigation/schedules/{slot_id}) and API-IRR-05 (DELETE /v1/irrigation/schedules/{slot_id}). Returns the Schedule
    JSON with sync and manual_before; a delete returns {"slot_id": <id>, "deleted": true, "manual_before": <flag>}.

    No slot_id creates, and needs the line (line_id, or circuit_id and variant), days, start and on_s. An edit may send
    variant alone to switch clean and fertilized on the same physical line. A slot_id edits: omitted fields keep their value, except
    manual. delete true with a slot_id and no schedule field deletes. irrigation_schedule has the bounds per line kind
    and the limit of 24 schedules.

    manual stores false on every create and edit unless you pass true, so an edit clears a person's flag: manual_before
    says so and Activity shows "manual cleared". Before the irrigation firmware the write is stored and reaches the
    controller with the first program push. The same request_id (a UUID) and arguments return the stored result with
    replayed: true.

    Refusals are the Problem JSON with isError: invalid_request, unknown_target, out_of_range (min and max are the bounds
    for the line kind), too_close (two starts on a line under 30 min apart), too_many_schedules, request_id_reused,
    forbidden, and unavailable (the database; retry with the same request_id)."""
    from verdify_services.irrigation import writes
    from verdify_services.problems import problem

    fields = {
        name: value
        for name, value in (
            ("line_id", line_id),
            ("circuit_id", circuit_id),
            ("variant", variant),
            ("days", days),
            ("start", None if start is None else start.model_dump(exclude_none=True)),
            ("on_s", on_s),
            ("count", count),
            ("gap_s", gap_s),
            ("prewet_s", prewet_s),
            ("flush_s", flush_s),
            ("degraded_only", degraded_only),
            ("enabled", enabled),
            ("label", label),
        )
        if value is not None
    }
    audit = {
        "reason": reason,
        "request_id": request_id,
        "trigger_id": trigger_id,
        "planner_instance": planner_instance,
    }

    if delete:
        extra = next(iter(fields), "manual" if manual else None)
        if slot_id is None or extra is not None:
            detail = "delete needs a slot_id" if slot_id is None else f"delete takes no schedule field, not {extra}"
            return _tool_problem(problem("invalid_request", detail, field="slot_id" if slot_id is None else extra))

        async def write(conn, actor):
            return await writes.schedule_delete(conn, actor, slot_id, **audit)

    elif slot_id is None:

        async def write(conn, actor):
            return await writes.schedule_create(conn, actor, fields, manual=manual, **audit)

    else:

        async def write(conn, actor):
            return await writes.schedule_update(conn, actor, slot_id, fields, manual=manual, **audit)

    return await _irrigation_write("irrigation_schedule_set", write)


def _line_write_manual(line_id: str, definition: bool, pause: bool, manual: bool | None) -> bool | None:
    """What a line write passes as manual: REST's line_edit_manual with MCP's default, false (architecture §5.6). A
    definition edit stores the flag it carries. A pause or resume on one line passes none, so the flag stays, even with
    manual beside it. Anything else passes what it was sent: manual alone sets it, and the service refuses it on all."""
    if definition:
        return False if manual is None else manual
    return None if pause and line_id != "all" else manual


@mcp.tool()
async def irrigation_line_set(
    line_id: Annotated[LineTarget, Field(description="The line, L01-L11, or all to pause or resume every line.")],
    enabled: Annotated[
        bool | None, Field(description="Off stops everything on the line, VPD misting included.")
    ] = None,
    vpd_member: Annotated[
        bool | None,
        Field(
            description="L04, L07 and L09: VPD control. When the climate loop wants humidity and its safety gate "
            "passes, the controller may send this mister short mist pulses, one mister at a time by rank (center "
            "first unless another member's own VPD is further above its target), within the line's daily cap and the "
            "daily mist and fog limit. Needs the line enabled (line_disabled otherwise)."
        ),
    ] = None,
    schedule_member: Annotated[bool | None, Field(description="L04, L07 and L09: schedules and runs here.")] = None,
    daily_cap_min: Annotated[int | None, Field(ge=0, le=480, description="Minutes a day; 0 is no cap.")] = None,
    vpd_reserve_min: Annotated[
        int | None, Field(ge=0, le=480, description="Minutes of the cap kept for VPD; at most daily_cap_min.")
    ] = None,
    paused_until: Annotated[
        AwareDatetime | None,
        Field(
            description="ISO date-time with its UTC offset: no scheduled or run-now start until then, though VPD misting "
            "carries on. A time at or before now resumes the line."
        ),
    ] = None,
    manual: Annotated[
        bool | None,
        Field(description="A definition edit stores it, false when left out; alone it sets it; a pause ignores it."),
    ] = None,
    reason: _WaterReason = None,
    request_id: _WaterRequestId = None,
    trigger_id: _WaterTriggerId = None,
    planner_instance: _WaterPlannerInstance = None,
):
    """Changes watering and which misters may serve the climate; it writes no climate value and is not a review.

    On the misters L04, L07 and L09, enabled, vpd_member, daily_cap_min and vpd_reserve_min decide whether and for how
    many minutes a day the climate loop may mist with that line. The band and the climate settings stay the owner's.

    Change one line, or pause or resume every line. REST twin: API-IRR-08 (PUT /v1/irrigation/lines/{line_id}). Returns
    {"lines": [...]}: each changed line as irrigation_status shows it, with manual_before. Only the fields you send
    change; line_id all takes only paused_until and reason.

    manual: a definition edit (enabled, vpd_member, schedule_member, daily_cap_min or vpd_reserve_min) stores what you
    pass, false by default, so it clears a person's flag: manual_before says so and Activity shows "manual cleared". A
    pause or resume never changes it, even with manual beside it; manual alone sets it.

    Only a person records a line's one-time check, on the dashboard: enabling a line with no recorded check, or turning
    schedule_member on with none, is check_required, and the same call succeeds once it is recorded. Before the
    irrigation firmware the write is stored and reaches the controller with the first program push. The same request_id
    (a UUID) and arguments return the stored result with replayed: true.

    Refusals are the Problem JSON with isError: out_of_range (min and max are the bounds), check_required,
    invalid_request (all with any field but paused_until, manual included; a mister flag off L04, L07 or L09),
    line_disabled (vpd_member true on a line that stays disabled), unknown_target, request_id_reused, forbidden, and
    unavailable (the database; retry with the same request_id)."""
    from verdify_services.irrigation import writes

    definition = {
        name: value
        for name, value in (
            ("enabled", enabled),
            ("vpd_member", vpd_member),
            ("schedule_member", schedule_member),
            ("daily_cap_min", daily_cap_min),
            ("vpd_reserve_min", vpd_reserve_min),
        )
        if value is not None
    }
    fields = definition if paused_until is None else {**definition, "paused_until": paused_until}
    sent_manual = _line_write_manual(line_id, bool(definition), paused_until is not None, manual)

    async def write(conn, actor):
        return await writes.line_update(
            conn,
            actor,
            line_id,
            fields,
            manual=sent_manual,
            reason=reason,
            request_id=request_id,
            trigger_id=trigger_id,
            planner_instance=planner_instance,
        )

    return await _irrigation_write("irrigation_line_set", write)


@mcp.tool()
async def irrigation_run(
    line_id: Annotated[
        LineId | None,
        Field(
            description="The relay to run: L01, L02, L04-L10, or fog L11; L03 takes no runs. Or give circuit_id and "
            "variant instead. Before the firmware: L01."
        ),
    ] = None,
    circuit_id: Annotated[
        Literal["wall_drip", "center_drip", "center_mister", "south_mister", "west_mister"] | None,
        Field(
            description="Instead of line_id (#1336): the physical line: wall_drip (every wall and shelf), center_drip, "
            "center_mister, south_mister or west_mister. Send variant with it."
        ),
    ] = None,
    variant: Annotated[
        Literal["clean", "fertilized"] | None,
        Field(
            description="With circuit_id: clean water, or fertilized (opens the fertilizer master valve L03; clean "
            "never does). A variant whose valve is not wired is unknown_target."
        ),
    ] = None,
    minutes: Annotated[
        int | None,
        Field(
            ge=1,
            le=120,
            description="Drips L01, L02, L05, L06, and fog L11 (1-30). Before the irrigation firmware: L01, left out "
            "or exactly irrig_wall_duration_min.",
        ),
    ] = None,
    prewet_s: Annotated[
        int | None, Field(ge=0, le=1800, description="L02, L06, L08 and L10: clean seconds before the feed.")
    ] = None,
    flush_s: Annotated[
        int | None, Field(ge=0, le=1800, description="L02, L06, L08 and L10: clean seconds after the feed.")
    ] = None,
    on_s: Annotated[int | None, Field(ge=10, le=90, description="Misters L04, L07-L10: seconds per pulse.")] = None,
    count: Annotated[int | None, Field(ge=1, le=60, description="Misters L04, L07-L10: pulses.")] = None,
    gap_s: Annotated[
        int | None, Field(ge=30, le=600, description="Misters L04, L07-L10: seconds between pulses.")
    ] = None,
    reason: _WaterReason = None,
    request_id: _WaterRequestId = None,
    trigger_id: _WaterTriggerId = None,
    planner_instance: _WaterPlannerInstance = None,
):
    """Changes watering only; it writes no climate value and is not a review.

    Run one line now, or be refused; nothing is queued. REST twin: API-IRR-06 (POST /v1/irrigation/lines/{line_id}/run).
    Returns the Command JSON: status pending, then sent, or failed (not sent within 2 min, ended by a Stop, or the line
    already running). Whether water started shows on the line's relay in equipment_state within about 30 s, not here.

    Name the line by its relay (line_id) or as a physical line and variant (circuit_id and variant): a fertilized
    variant runs its fertilizer relay with the master valve, a clean one never opens it.

    Send exactly the fields of the line's kind. Fog L11: minutes, 1-30 (unavailable until the controller runs the
    firmware that takes it). Drips L01, L05: minutes. Fertilizer drips L02, L06: minutes, prewet_s,
    flush_s. Misters L04, L07, L09, Schedule on or off: on_s, count, gap_s. Fertilizer misters L08, L10: on_s,
    count, gap_s, prewet_s, flush_s, never minutes; a rinse needs the clean partner enabled, or the controller ends the
    run skipped.

    Before the irrigation firmware, run works on L01 only: the controller's "Wall Drips - RUN CLEAN" press, which runs
    the wall drip for its irrig_wall_duration_min. Leave minutes out, or send exactly that value.
    irrigation_stop always works and ends a run early.

    Run and stop never carry manual. The same request_id (a UUID) and arguments return the stored command with
    replayed: true.

    Refusals are the Problem JSON with isError: line_busy and manifold_busy (retryable, retry_after_s when known),
    cap_reached, line_disabled, line_paused, line_faulted, not_schedule_member (a mister with Schedule off, only until
    the controller runs the firmware that drops that rule), out_of_range (before the firmware, minutes
    is not irrig_wall_duration_min; min and max give it), invalid_request (a missing field or another kind's, such as
    minutes on L08), unknown_target (L03, or a variant whose valve is not wired), request_id_reused, forbidden, and unavailable (a line other than L01
    before the irrigation firmware, not retryable; the database, retryable with the same request_id)."""
    from verdify_services.irrigation import writes

    async def write(conn, actor):
        return await writes.run(
            conn,
            actor,
            line_id,
            minutes=minutes,
            reason=reason,
            request_id=request_id,
            trigger_id=trigger_id,
            planner_instance=planner_instance,
            prewet_s=prewet_s,
            flush_s=flush_s,
            on_s=on_s,
            count=count,
            gap_s=gap_s,
            circuit_id=circuit_id,
            variant=variant,
        )

    return await _irrigation_write("irrigation_run", write)


@mcp.tool()
async def irrigation_stop(
    line_id: Annotated[
        LineId | None, Field(description="The line to stop, L01-L11; leave it out to stop every wet line.")
    ] = None,
    reason: _WaterReason = None,
    request_id: _WaterRequestId = None,
):
    """Changes watering only; it writes no climate value and is not a review.

    Stop one line, or every wet line when line_id is left out. REST twin: API-IRR-07 (POST /v1/irrigation/stop). Returns
    the Command JSON (kind stop; line_id null for every line). Whether water stopped shows on the relays in
    equipment_state within about 30 s.

    irrigation_stop always works: it is never refused for the firmware, the controller's heap or a writes switch, and it
    goes out ahead of any run. Before the irrigation firmware it ends the wall drip job and switches every open wet relay
    in its scope (L01-L10) off; L11 fog stays with the climate controller.
    After a Stop, VPD misting may pulse again; to keep a line off, disable it. A Stop disables nothing: survival fog and
    the next scheduled run can still start.

    Run and stop never carry manual. The same request_id (a UUID) and arguments return the stored command with
    replayed: true. Refusals are the Problem JSON with isError: unknown_target, invalid_request, request_id_reused,
    forbidden, and unavailable (the database; retry with the same request_id)."""
    from verdify_services.irrigation import writes

    async def write(conn, actor):
        return await writes.stop(conn, actor, line_id, reason=reason, request_id=request_id)

    return await _irrigation_write("irrigation_stop", write)


@mcp.tool()
async def irrigation_clear_fault(
    line_id: Annotated[
        MisterLineId | None, Field(description="The mister to clear: L04, L07 or L09; leave it out for every mister.")
    ] = None,
    reason: _WaterReason = None,
    request_id: _WaterRequestId = None,
):
    """Changes watering only; it writes no climate value and is not a review.

    Clear a mister's watchdog latch, or every mister's when line_id is left out; harmless with nothing latched. REST
    twin: API-IRR-13 (POST /v1/irrigation/clear-fault). Returns the Command JSON (kind clear_fault; line_id null for every
    mister): pending, then sent, or failed when not sent within 2 min. The line's fault in irrigation_status shows whether
    the latch cleared.

    Clear-fault never carries or checks manual. The same request_id (a UUID) and arguments return the stored command with
    replayed: true. Refusals are the Problem JSON with isError: unknown_target (a line with no latch), request_id_reused,
    forbidden, and unavailable (before the irrigation firmware, not retryable, and nothing is stored; the database,
    retryable with the same request_id)."""
    from verdify_services.irrigation import writes

    async def write(conn, actor):
        return await writes.clear_fault(conn, actor, line_id, reason=reason, request_id=request_id)

    return await _irrigation_write("irrigation_clear_fault", write)


# ═══════════════════════════════════════════════════════════════
# IRRIGATION READS (VD-60, #1173)
# ═══════════════════════════════════════════════════════════════
# Thin adapters over verdify_services.irrigation.reads, the functions the operator API's API-IRR-01, -02, -10 and -11
# call: the same models, so the same JSON, and the same Problem JSON with isError on a refusal.

IrrigationCauseArgument = Literal["vpd", "schedule", "run_now", "feed", "prewet", "flush", "fallback", "unknown"]
RunOutcomeArgument = Literal["ok", "short", "stopped", "preempted", "skipped", "missed", "cap", "unknown"]
RunPurposeArgument = Literal["irrigation", "climate"]
# The REST names of the window arguments: `from` is a Python keyword, so the tool says since and until.
_HISTORY_WINDOW_FIELDS = {"from": "since", "to": "until"}


async def _irrigation_read(tool: str, read):
    """Run one irrigation read on its own connection: the REST JSON, or the Problem JSON with isError. The actor
    comes from the request (current_actor(), never an argument); a read records nothing, so it may be None."""
    from verdify_services.actor import Actor
    from verdify_services.problems import ServiceError, problem

    conn = None
    try:
        caller = current_actor()
        actor = None if caller is None else Actor(source=caller.source, name=caller.name)
        conn = await _db()
        model = await read(conn, actor)
    except ServiceError as refused:
        field = _HISTORY_WINDOW_FIELDS.get(refused.problem.field)
        return _tool_problem(refused.problem.model_copy(update={"field": field}) if field else refused.problem)
    except asyncpg.QueryCanceledError:
        return _tool_problem(
            problem(
                "query_timeout",
                f"The database stopped the query at its {MCP_DB_STATEMENT_TIMEOUT_MS // 1000} s limit. "
                "Narrow the window or retry.",
            )
        )
    except Exception as exc:  # the database or its connection; never a refusal
        print(f"[mcp.{tool}] failed: {type(exc).__name__}", file=sys.stderr)
        return _tool_problem(problem("unavailable", "The irrigation service could not answer. Retry."))
    finally:
        if conn is not None:
            await conn.close()
    return _tool_ok(model)


def _history_local_day(name: str, value: str) -> date:
    from verdify_services.problems import ServiceError, problem

    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ServiceError(
            problem("invalid_request", f"With view minutes, {name} is a local date, YYYY-MM-DD.", field=name)
        ) from exc


def _history_moment(name: str, value: str) -> datetime:
    from verdify_services.problems import ServiceError, problem

    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        moment = None
    if moment is None or moment.utcoffset() is None:
        raise ServiceError(
            problem("invalid_request", f"With view runs, {name} is a date-time with its UTC offset.", field=name)
        )
    return moment


@mcp.tool()
async def irrigation_status():
    """Read the irrigation program as it is now. REST twin: API-IRR-01 (GET /v1/irrigation); the same JSON.

    It only reads and does not count as your plan for a trigger. Returns server_time, the engine flag and the
    program sync, every line (state with its cause and observed_at, flags, manual, pause, fault, today's minutes
    and gallons, next run, last water, last outcome), the physical lines (circuits), the active runs, today's minutes by
    zone, the limits, the leak state, occupancy and freshness. A drip line's last water is its newest run that the water
    meter saw, and a circuit's no_water_days is set once a scheduled line has had no water for more than twice its longest
    planned gap. Unknown values are null, never 0; a line reads state unknown while the controller is not reporting.

    It takes no arguments, so invalid_request and window_too_large never apply. Refusals return the Problem JSON with
    isError: query_timeout (the database stopped the query) and unavailable (the database is out of reach); both are
    retryable."""
    from verdify_services.irrigation import reads

    return await _irrigation_read("irrigation_status", reads.status)


@mcp.tool()
async def get_greenhouse_snapshot():
    """Read the greenhouse snapshot: the 3-5 sentence summary at the top of the dashboard's Now page, written by the
    local Cortex model (llm.primary.longctx) from the current conditions. The same text Now shows (API-02's
    ``snapshot``).

    It only reads and does not count as your plan for a trigger. Returns server_time and snapshot: text,
    generated_at, as_of (the newest run that found the same conditions), model, stale with stale_reason (old: more
    than 30 min; failed: a later attempt failed), and outdated (a band verdict or the open alerts changed since;
    Now hides it). snapshot is null when none was written in the last 2 h. The text is a summary for people, never
    an input to a plan. Refusals: unavailable (the database is out of reach; retryable)."""
    from verdify_services import brief
    from verdify_services.problems import problem

    conn = None
    try:
        conn = await _db()
        model = await brief.read(conn)
    except Exception as exc:  # the database or its connection; never a refusal
        print(f"[mcp.get_greenhouse_snapshot] failed: {type(exc).__name__}", file=sys.stderr)
        return _tool_problem(problem("unavailable", "The greenhouse snapshot could not be read. Retry."))
    finally:
        if conn is not None:
            await conn.close()
    return _tool_ok(model)


@mcp.tool()
async def irrigation_schedule(
    days: Annotated[int, Field(ge=1, le=7, description="Days ahead, today included: 1-7.")] = 7,
    past_days: Annotated[int, Field(ge=0, le=7, description="Days back, planned against actual: 0-7.")] = 0,
):
    """Read the schedules and the week planned against actual. REST twin: API-IRR-02 (GET /v1/irrigation/schedules);
    the same JSON.

    It only reads and does not count as your plan for a trigger. Returns every schedule with its sync, each occurrence
    with its status, the solar times per day, the bounds per line kind (bounds: drip, fert_drip, mister, fert_mister)
    and counts: schedules stored, against max_schedules 24. Before the irrigation firmware a planned occurrence reads
    blocked, "arrives with the irrigation firmware". Unknown values are null, never 0.

    Refusals return the Problem JSON with isError: query_timeout and unavailable (the database; both retryable). days
    or past_days outside their ranges is the REST twin's invalid_request, refused before the tool runs with isError and
    a plain message. Both windows are bounded, so window_too_large never applies."""
    from verdify_services.irrigation import reads

    async def read(conn, actor):
        return await reads.agenda(conn, actor, days=days, past_days=past_days)

    return await _irrigation_read("irrigation_schedule", read)


@mcp.tool()
async def irrigation_history(
    view: Annotated[Literal["minutes", "runs"], Field(description="minutes per day, or the ended runs.")],
    since: Annotated[
        str,
        Field(description="The REST from. minutes: a local date, YYYY-MM-DD. runs: a date-time with its UTC offset."),
    ],
    until: Annotated[
        str,
        Field(
            description="The REST to. minutes: a local date, included. runs: a date-time with its UTC offset, "
            "not included."
        ),
    ],
    group_by: Annotated[
        Literal["zone", "line", "cause"], Field(description="minutes only: what each row totals by.")
    ] = "zone",
    line: Annotated[LineId | None, Field(description="runs only: one line, L01-L11.")] = None,
    cause: Annotated[IrrigationCauseArgument | None, Field(description="runs only: why water ran.")] = None,
    outcome: Annotated[RunOutcomeArgument | None, Field(description="runs only: how a run ended.")] = None,
    cursor: Annotated[str | None, Field(description="runs only: next_cursor of the page before.")] = None,
    purpose: Annotated[
        RunPurposeArgument | None,
        Field(
            description="irrigation (watering: schedule, run_now, feed, prewet, flush) or climate (VPD and fallback "
            "misting, and fog); omit for both."
        ),
    ] = None,
):
    """Read watering history. REST twins: view minutes is API-IRR-10 (GET /v1/irrigation/minutes) and view runs is
    API-IRR-11 (GET /v1/irrigation/runs); the same JSON.

    It only reads and does not count as your plan for a trigger. since and until are the REST from and to.

    View minutes: minutes, pulses and whole gallons per local day (America/Denver), up to 400 days, by group_by and
    always split by cause, purpose and chemistry. A day with coverage no_data has no rows: a gap, never 0.

    View runs: the ended runs, newest first, up to 31 days, 50 to a page, filtered by line, cause, outcome and
    purpose; pass next_cursor as cursor for the next page. The run in progress is in irrigation_status.

    Every row carries its purpose: irrigation (watering plants) or climate (VPD and fallback misting, and every fog
    run), which outnumbers irrigation many times over. purpose keeps one of them in either view; omitted, both are
    returned. "Did the plants get watered?" is purpose irrigation.

    Unknown values are null, never 0. Refusals return the Problem JSON with isError: window_too_large (a wider window;
    max gives the limit), invalid_request (a bad since, until or cursor, or an argument that does not belong to the
    view, such as outcome with minutes; field names it), query_timeout and unavailable (the database; both
    retryable). A value outside an enum is refused before the tool runs, with isError and a plain message."""
    from verdify_services.irrigation import reads
    from verdify_services.problems import ServiceError, problem

    try:
        if view == "minutes":
            other_view = {"line": line, "cause": cause, "outcome": outcome, "cursor": cursor}
            for name, value in other_view.items():
                if value is not None:
                    raise ServiceError(problem("invalid_request", f"{name} belongs to view runs.", field=name))
            first, last = _history_local_day("since", since), _history_local_day("until", until)

            async def read(conn, actor):
                return await reads.minutes(conn, actor, first, last, group_by, purpose=purpose)

        else:
            if group_by != "zone":
                raise ServiceError(problem("invalid_request", "group_by belongs to view minutes.", field="group_by"))
            start, end = _history_moment("since", since), _history_moment("until", until)

            async def read(conn, actor):
                return await reads.runs(
                    conn, actor, start, end, line=line, cause=cause, outcome=outcome, cursor=cursor, purpose=purpose
                )

    except ServiceError as refused:
        return _tool_problem(refused.problem)
    return await _irrigation_read("irrigation_history", read)


# ═══════════════════════════════════════════════════════════════
# PLANTING TOOLS (#1328): verdify_services.crops, the Crops page's service
# ═══════════════════════════════════════════════════════════════
# Records only: no tool here changes a setting, band or target. Open to named agents and admin. Each write returns the
# planting with its resolved cells and id, so undo is remove_planting(end_reason="removed").

_Positions = Annotated[
    list[str],
    Field(
        min_length=1,
        max_length=40,
        description=(
            "Places, each a label (EAST-HYDRO-12), a range (EAST-HYDRO-1..10, hydro 1-30), a rail (rail A top), "
            "shelf cells (west top 1-3), every cell of a place (all south shelves), a shelf (south floor, hanging) "
            "or a zone (center). Ambiguous text is refused with the candidates."
        ),
    ),
]
_PlantingId = Annotated[int, Field(ge=1, le=2**31 - 1, description="The planting id (crops.id).")]
_PlantingWhen = Annotated[
    str | None, Field(description="ISO 8601 time with offset, or a date (local midnight); default now.")
]
_PlantingReason = Annotated[str | None, Field(max_length=500, description="Why; shown in Activity.")]
_PlantingRequestId = Annotated[
    str | None, Field(description="A UUID; the same one and arguments replay the stored result.")
]


def _when(value: str | None):
    """An ISO time or date as the service takes it; text it cannot read is left for its validation."""
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value) if "T" in value or " " in value.strip() else date.fromisoformat(value)
    except ValueError:
        return value


async def _planting_read(tool: str, read, *, records: str = "The planting records"):
    conn = None
    try:
        conn = await _db()
        model = await read(conn)
    except ServiceError as refused:
        return _tool_problem(refused.problem)
    except asyncpg.QueryCanceledError:
        return _tool_problem(problem("query_timeout", "The database stopped the query at its limit. Retry."))
    except Exception as exc:  # the database or its connection; never a refusal
        print(f"[mcp.{tool}] failed: {type(exc).__name__}", file=sys.stderr)
        return _tool_problem(problem("unavailable", f"{records} could not be read. Retry."))
    finally:
        if conn is not None:
            await conn.close()
    return _tool_ok(model)


async def _planting_write(tool: str, write, *, kind: str = "planting"):
    """One planting (or other records) write as the request's actor (current_actor(), never an argument) on its own
    connection."""
    caller = current_actor()
    if caller is None:
        return _tool_problem(problem("forbidden", f"A {kind} write needs a resolved caller: a named agent or admin"))
    actor = ServiceActor(source=caller.source, name=caller.name)
    conn = None
    try:
        conn = await _db()
        result = await write(conn, actor)
    except ServiceError as refused:
        return _tool_problem(refused.problem)
    except Exception as exc:  # the database or its connection; never a refusal
        print(f"[mcp.{tool}] failed: {type(exc).__name__}", file=sys.stderr)
        return _tool_problem(
            problem(
                "unavailable",
                f"The {kind} service could not answer. Retry with the same request_id: it stores the write once",
            )
        )
    finally:
        if conn is not None:
            await conn.close()
    return _tool_ok(result.value, replayed=result.replayed)


def _body(**fields) -> dict[str, Any]:
    return {name: value for name, value in fields.items() if value is not None}


@mcp.tool()
async def crop_locations(
    zone: Annotated[str | None, Field(description="Keep one zone: center, east, north, south or west.")] = None,
):
    """Read the location tree and what each place holds now. REST twin: API-CROP-01 (GET /v1/crops/locations).

    Returns every zone, its shelves (wall, kind, tier, the irrigation lines that reach it) and their cells (layout
    group, row and column), with the plantings at zone and shelf level and each cell's occupant. A zone or shelf holds
    any number of plantings; a cell at most one. Reads only."""
    return await _planting_read("crop_locations", lambda conn: crop_service.locations(conn, zone=zone))


@mcp.tool()
async def resolve_positions(
    positions: _Positions,
    at: _PlantingWhen = None,
    planting_id: Annotated[
        int | None, Field(ge=1, description="Leave this planting out of the conflicts (its own cells on a move).")
    ] = None,
):
    """Preview what place text means, writing nothing. REST twin: API-CROP-06 (GET /v1/crops/resolve).

    Returns places (zone, shelf, cell), cells, where (compressed, e.g. EAST-HYDRO-1..10) and conflicts: the plantings
    holding those cells at `at`. Refusals: invalid_request (unreadable text), ambiguous_position (current lists the
    candidates)."""
    return await _planting_read(
        "resolve_positions",
        lambda conn: crop_service.resolve(conn, positions, at=_when(at), planting_id=planting_id),
    )


@mcp.tool()
async def record_planting(
    crop: Annotated[str, Field(min_length=1, max_length=200, description="Catalog slug or name (lettuce), or a name.")],
    positions: _Positions,
    variety: Annotated[str | None, Field(max_length=200)] = None,
    count: Annotated[int | None, Field(ge=0, description="Plants in the planting; leave it out when unknown.")] = None,
    count_per_cell: Annotated[int | None, Field(ge=0, description="Plants in each cell, when cells are named.")] = None,
    planted_at: _PlantingWhen = None,
    stage: Annotated[str | None, Field(description="seed (default), germination, seedling, vegetative, ...")] = None,
    notes: Annotated[str | None, Field(max_length=2000)] = None,
    replace: Annotated[
        bool, Field(description="End or trim whatever holds a requested cell instead of refusing.")
    ] = False,
    dry_run: Annotated[bool, Field(description="Resolve and show conflicts only; nothing is written.")] = False,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """Record one planting across the places named. REST twin: API-CROP-07 (POST /v1/crops/plantings).

    Records only: it changes no setting, band or target. Returns the planting with its id, cells and where; undo is
    remove_planting(end_reason="removed"). A cell already held is refused with position_occupied (current names the
    cells) unless replace. dry_run returns the API-CROP-06 preview instead. Refusals: invalid_request,
    ambiguous_position, position_occupied, request_id_reused, forbidden."""
    if dry_run:
        return await _planting_read(
            "record_planting", lambda conn: crop_service.resolve(conn, positions, at=_when(planted_at))
        )
    body = _body(
        crop=crop,
        positions=positions,
        variety=variety,
        count=count,
        count_per_cell=count_per_cell,
        planted_at=_when(planted_at),
        stage=stage,
        notes=notes,
        replace=replace,
        reason=reason,
    )
    return await _planting_write(
        "record_planting", lambda conn, actor: crop_service.plant(conn, actor, body, request_id=request_id)
    )


class PlantingItem(BaseModel):
    """One planting of a bulk re-plant: record_planting's arguments."""

    model_config = ConfigDict(extra="forbid")

    crop: str = Field(min_length=1, max_length=200)
    positions: list[str] = Field(min_length=1, max_length=40)
    variety: str | None = Field(default=None, max_length=200)
    count: int | None = Field(default=None, ge=0)
    count_per_cell: int | None = Field(default=None, ge=0)
    stage: str | None = None
    notes: str | None = Field(default=None, max_length=2000)


@mcp.tool()
async def record_plantings(
    items: Annotated[list[PlantingItem], Field(min_length=1, max_length=40, description="The plantings, in order.")],
    planted_at: _PlantingWhen = None,
    replace: Annotated[bool, Field(description="Each item ends or trims what holds its cells.")] = False,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """Bulk re-plant: record several plantings at one time, each as record_planting would. No REST twin (the
    dashboard sends API-CROP-07 per planting).

    Each item is its own write: one refused does not stop the rest. Returns {"results": [...]}, one per item in
    order, each the planting or {"problem": <Problem JSON>}. With request_id each item's key is derived from it and
    the item's index, so a retry replays what was stored."""
    from uuid import uuid5

    base = None
    if request_id is not None:
        try:
            base = UUID(request_id)
        except ValueError:
            return _tool_problem(problem("invalid_request", "request_id is a UUID", field="request_id"))
    caller = current_actor()
    if caller is None:
        return _tool_problem(problem("forbidden", "A planting write needs a resolved caller: a named agent or admin"))
    actor = ServiceActor(source=caller.source, name=caller.name)
    results: list[dict[str, Any]] = []
    conn = None
    try:
        conn = await _db()
        for index, item in enumerate(items):
            body = _body(**item.model_dump(), planted_at=_when(planted_at), replace=replace, reason=reason)
            key = None if base is None else uuid5(base, f"record_plantings:{index}")
            try:
                result = await crop_service.plant(conn, actor, body, request_id=key)
            except ServiceError as refused:
                results.append({"problem": refused.problem.body()})
                continue
            entry = result.value.model_dump(mode="json")
            results.append({**entry, "replayed": True} if result.replayed else entry)
    except Exception as exc:  # the database or its connection; never a refusal
        print(f"[mcp.record_plantings] failed: {type(exc).__name__}", file=sys.stderr)
        return _tool_problem(
            problem("unavailable", "The planting service could not answer. Retry with the same request_id")
        )
    finally:
        if conn is not None:
            await conn.close()
    return _tool_result({"results": results})


@mcp.tool()
async def move_planting(
    planting_id: _PlantingId,
    to_positions: _Positions,
    from_positions: Annotated[
        list[str] | None, Field(description="The places it leaves; default every place it is now.")
    ] = None,
    moved_at: _PlantingWhen = None,
    replace: Annotated[bool, Field(description="End or trim whatever holds a destination cell.")] = False,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """Move a planting; the old and new places both stay in its history. REST twin: API-CROP-08.

    Refusals: invalid_request, ambiguous_position, position_occupied, planting_ended, unknown_target,
    request_id_reused."""
    body = _body(
        to_positions=to_positions,
        from_positions=from_positions,
        moved_at=_when(moved_at),
        replace=replace,
        reason=reason,
    )
    return await _planting_write(
        "move_planting", lambda conn, actor: crop_service.move(conn, actor, planting_id, body, request_id=request_id)
    )


@mcp.tool()
async def harvest_planting(
    planting_id: _PlantingId,
    count: Annotated[int | None, Field(ge=0, description="Units harvested.")] = None,
    weight_kg: Annotated[float | None, Field(ge=0, le=10000)] = None,
    positions: Annotated[list[str] | None, Field(description="Cells cleared by this harvest; default none.")] = None,
    final: Annotated[bool, Field(description="The last harvest: the planting ends as harvested.")] = False,
    harvested_at: _PlantingWhen = None,
    notes: Annotated[str | None, Field(max_length=2000)] = None,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """Record a harvest; partial unless final. REST twin: API-CROP-09.

    Clearing every place it holds also ends the planting. Refusals: invalid_request, planting_ended, unknown_target,
    request_id_reused."""
    body = _body(
        count=count,
        weight_kg=weight_kg,
        positions=positions,
        final=final,
        harvested_at=_when(harvested_at),
        notes=notes,
        reason=reason,
    )
    return await _planting_write(
        "harvest_planting",
        lambda conn, actor: crop_service.harvest(conn, actor, planting_id, body, request_id=request_id),
    )


@mcp.tool()
async def remove_planting(
    planting_id: _PlantingId,
    end_reason: Annotated[Literal["failed", "removed", "reconciled"], Field(description="Why it ended.")],
    at: _PlantingWhen = None,
    note: Annotated[str | None, Field(max_length=2000)] = None,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """End a planting without a harvest; every open place closes. REST twin: API-CROP-10. Undo by recording it
    again. Refusals: invalid_request, planting_ended, unknown_target, request_id_reused."""
    body = _body(end_reason=end_reason, at=_when(at), note=note, reason=reason)
    return await _planting_write(
        "remove_planting",
        lambda conn, actor: crop_service.end(conn, actor, planting_id, body, request_id=request_id),
    )


@mcp.tool()
async def annotate_planting(
    planting_id: _PlantingId,
    note: Annotated[str | None, Field(min_length=1, max_length=2000)] = None,
    alive: Annotated[int | None, Field(ge=0, le=100000, description="Weekly check: plants alive.")] = None,
    new_growth: Annotated[bool | None, Field(description="Weekly check: is there new growth.")] = None,
    trend: Annotated[
        Literal["better", "same", "worse"] | None, Field(description="Weekly check: against last week.")
    ] = None,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """Add a note to a planting's history (ended plantings too). Or, without a note, its weekly check: alive,
    new_growth and trend, all three as a person told you, never your own guess. Returns the event. Refusals:
    invalid_request, unknown_target, request_id_reused."""
    body = _body(note=note, alive=alive, new_growth=new_growth, trend=trend, reason=reason)
    return await _planting_write(
        "annotate_planting",
        lambda conn, actor: crop_service.annotate(conn, actor, planting_id, body, request_id=request_id),
    )


@mcp.tool()
async def planting_history(
    planting_id: Annotated[int | None, Field(ge=1, description="One planting: its places, events, harvests.")] = None,
    position: Annotated[str | None, Field(description="One cell label: who has held it, current first.")] = None,
    active: Annotated[
        bool | None, Field(description="With neither: true active (default), false ended, null both.")
    ] = True,
    zone: Annotated[str | None, Field(description="With neither: plantings ever in this zone.")] = None,
    limit: Annotated[int, Field(ge=1, le=500)] = 100,
):
    """Read plantings. REST twins: API-CROP-03 (planting_id), API-CROP-04 (position) and API-CROP-02 (list)."""
    if planting_id is not None:
        return await _planting_read("planting_history", lambda conn: crop_service.planting(conn, planting_id))
    if position is not None:
        return await _planting_read("planting_history", lambda conn: crop_service.position_history(conn, position))
    return await _planting_read(
        "planting_history", lambda conn: crop_service.plantings(conn, active=active, zone=zone, limit=limit)
    )


# Soil-moisture targets (#1345, migration 303): API-SOIL-01/02's twins over verdify_services.soil. wilt_pct is what
# the ingestor's soil_dryout rule pages on; the probe map is read-only here.
_SoilPct = Annotated[float | None, Field(ge=0, le=100, description="Percent volumetric water content.")]


@mcp.tool()
async def soil_targets():
    """Read every probe zone's soil-moisture target. REST twin: API-SOIL-01 (GET /v1/soil-targets).

    Each target has zone, wilt_pct (soil_dryout pages when the probe stays below it for more than 2 h in the day),
    min_pct, max_pct, saturation_pct, notes, the probe it reads (probe, sensor_id, occupancy_zone) and who last
    changed it. Targets are plant-agnostic: no crop is named. Reads only."""
    return await _planting_read("soil_targets", soil_service.targets, records="The soil targets")


@mcp.tool()
async def soil_target_set(
    zone: Annotated[str, Field(min_length=1, max_length=40, description="The probe zone: south_1, south_2 or west.")],
    wilt_pct: _SoilPct = None,
    min_pct: _SoilPct = None,
    max_pct: _SoilPct = None,
    saturation_pct: _SoilPct = None,
    notes: Annotated[str | None, Field(max_length=500)] = None,
    reason: _PlantingReason = None,
    request_id: _PlantingRequestId = None,
):
    """Change one zone's soil-moisture thresholds or note. REST twin: API-SOIL-02 (PUT /v1/soil-targets/{zone}).

    Give only the fields that change; the result must keep 0 <= wilt < min < max < saturation <= 100. A wilt_pct
    change moves the soil_dryout page on the ingestor's next cycle. Returns the stored target. Refusals: not_found
    (unknown zone), out_of_range (order or bounds), invalid_request (no field given)."""
    body = _body(wilt_pct=wilt_pct, min_pct=min_pct, max_pct=max_pct, saturation_pct=saturation_pct, notes=notes)
    return await _planting_write(
        "soil_target_set",
        lambda conn, actor: soil_service.set_target(conn, actor, zone, body, reason=reason, request_id=request_id),
        kind="soil target",
    )


# ═══════════════════════════════════════════════════════════════
# AUTHORIZATION INVENTORY GUARD (#585)
# ═══════════════════════════════════════════════════════════════


def _sync_registered_tool_names() -> frozenset[str] | None:
    """Unfiltered registered tool names, or None under CI import stubs.

    Startup deliberately reads the internal tool manager rather than the
    audience-filtered protocol ``list_tools`` override. Schema-only and logic
    CI import this module with a lightweight FastMCP stub that has no
    _tool_manager; the completeness guard then runs in
    tests/test_mcp_audience_auth.py against the stub's recorded registrations
    instead of here.
    """
    manager = getattr(mcp, "_tool_manager", None)
    if manager is None:
        return None
    return frozenset(tool.name for tool in manager.list_tools())


def _assert_tool_audience_registry_complete() -> None:
    """Fail startup if any registered tool could bypass audience authorization."""
    for name, audiences in TOOL_AUDIENCES.items():
        if not audiences or not audiences <= KNOWN_AUDIENCES:
            raise AssertionError(f"TOOL_AUDIENCES[{name!r}] must be a non-empty subset of {sorted(KNOWN_AUDIENCES)}")
        if "admin" not in audiences:
            raise AssertionError(f"TOOL_AUDIENCES[{name!r}] must include 'admin' (admin means ALL tools)")
    masked = sorted(set(TOOL_AUDIENCES) & set(PENDING_TOOL_AUDIENCES))
    if masked:
        raise AssertionError(f"tools present in both TOOL_AUDIENCES and PENDING_TOOL_AUDIENCES: {masked}")
    registered = _sync_registered_tool_names()
    if registered is None:
        return
    unauthorized = sorted(registered - set(TOOL_AUDIENCES))
    stale = sorted(set(TOOL_AUDIENCES) - registered)
    if unauthorized:
        raise AssertionError(
            f"registered MCP tools missing from TOOL_AUDIENCES (would bypass #585 authorization): {unauthorized}"
        )
    if stale:
        raise AssertionError(f"TOOL_AUDIENCES entries with no registered tool: {stale}")


_assert_tool_audience_registry_complete()


# ═══════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    # One JSON line per allowed dispatch, independent of Uvicorn/root log levels.
    _audit_handler = logging.StreamHandler(sys.stdout)
    _audit_handler.setFormatter(logging.Formatter("%(message)s"))
    _TOOL_AUDIT_LOGGER.addHandler(_audit_handler)
    _TOOL_AUDIT_LOGGER.propagate = False
    os.environ.setdefault("MCP_HTTP_HOST", "127.0.0.1")
    os.environ.setdefault("MCP_HTTP_PORT", "8000")
    if _mcp_runtime_db_role_required():

        async def _startup_db_attestation() -> None:
            conn = await _db()
            await conn.close()

        asyncio.run(_startup_db_attestation())
    mcp.run(transport="streamable-http")
