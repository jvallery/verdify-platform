"""
Verdify public API: its health, the pictures of the lab site's charts and cameras, and the lab site's contact form.

It writes only the contact form's table. The dashboard has an API of its own (operator_api.py).

Usage:
    uvicorn main:app --host 0.0.0.0 --port 8080
"""

import asyncio
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from email.message import EmailMessage
from email.utils import formataddr, localtime, make_msgid, parseaddr
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

import asyncpg
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, field_validator

log = logging.getLogger(__name__)


# verdify_schemas is mounted at /app/verdify_schemas inside the container
# (see docker-compose.yml api.volumes). Host-side dev runs should prefer the
# current worktree before the deployed /mnt/iris/verdify checkout.
_REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in reversed(("/app", str(_REPO_ROOT), "/mnt/iris/verdify")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from verdify_public import grafana_public  # noqa: E402
from verdify_public.build_provenance import image_git_sha  # noqa: E402
from verdify_public.camera_cache import PublicCameraCache  # noqa: E402
from verdify_schemas.api import ApiIndex, ContactReceipt, DetailedHealth, Health, SavedDashboard  # noqa: E402
from verdify_schemas.control_proof import LAW_STATE_AGE_SQL, control_proof  # noqa: E402

# ── DB Connection ──

API_RUNTIME_DB_ROLE_REQUIRED_ENV = "VERDIFY_API_RUNTIME_DB_ROLE_REQUIRED"
API_RUNTIME_DB_LOGIN = "verdify_api_runtime_login"


def _api_runtime_db_role_required() -> bool:
    return os.environ.get(API_RUNTIME_DB_ROLE_REQUIRED_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def get_db_dsn():
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        if _api_runtime_db_role_required():
            try:
                database_user = urllib.parse.unquote(urllib.parse.urlsplit(database_url).username or "")
            except ValueError as exc:
                raise RuntimeError("runtime-role cutover rejects malformed DATABASE_URL") from exc
            if not hmac.compare_digest(database_user, API_RUNTIME_DB_LOGIN):
                raise RuntimeError("runtime-role cutover rejects DATABASE_URL with a non-runtime login")
        return database_url
    host = os.environ.get("DB_HOST", "localhost")
    name = os.environ.get("DB_NAME", "verdify")
    user = os.environ.get("DB_USER", "verdify")
    if _api_runtime_db_role_required() and not hmac.compare_digest(user, API_RUNTIME_DB_LOGIN):
        raise RuntimeError("runtime-role cutover requires the exact API database login")
    pw = os.environ.get("DB_PASS", "verdify")
    if host.startswith("/cloudsql/"):
        return f"postgresql://{user}:{pw}@/{name}?host={host}"
    return f"postgresql://{user}:{pw}@{host}:5432/{name}"


pool: asyncpg.Pool = None
API_DB_STATEMENT_TIMEOUT_MS = 15_000
API_DB_POOL_MAX_SIZE = 5

_ORDINARY_RUNTIME_ROLE_ATTESTATION_SQL = """
SELECT current_user = session_user
   AND pg_catalog.current_setting('search_path') =
       'pg_catalog, public, pg_temp'
   AND public.fn_runtime_attest_ordinary_login()
"""


async def _init_db_connection(conn: asyncpg.Connection) -> None:
    if _api_runtime_db_role_required():
        attested = await conn.fetchval(_ORDINARY_RUNTIME_ROLE_ATTESTATION_SQL)
        if attested is not True:
            raise asyncpg.InterfaceError("ordinary API database role attestation failed")


async def _setup_db_connection(conn: asyncpg.Connection) -> None:
    # Pool reset runs RESET ALL when a connection is released. Reapply these
    # safety settings on every checkout so a disconnected HTTP caller cannot
    # leave an unbounded production query running behind it.
    try:
        await conn.execute("SET application_name = 'verdify-api'")
        await conn.execute(f"SET statement_timeout = '{API_DB_STATEMENT_TIMEOUT_MS}ms'")
    except BaseException:
        # The pool closes a connection whose setup failed and waits for the database without a limit; a silent database
        # would hold the caller and its place in the pool. A terminated connection leaves nothing to wait for.
        conn.terminate()
        raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool, _health_cache
    _health_cache = None
    pool = await asyncpg.create_pool(
        get_db_dsn(),
        min_size=1,
        max_size=API_DB_POOL_MAX_SIZE,
        max_inactive_connection_lifetime=60,
        init=_init_db_connection,
        setup=_setup_db_connection,
    )
    contact_mail = asyncio.create_task(_contact_mail_loop())
    try:
        yield
    finally:
        contact_mail.cancel()
        await pool.close()


app = FastAPI(
    title="Verdify public API",
    version="1.0.0",
    description="Health, chart and camera pictures and the contact form of the Verdify lab site",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    # The release check takes its list of routes from here.
    openapi_url="/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://lab.verdify.ai",
        "https://verdify.ai",
        "https://www.verdify.ai",
        "http://localhost:8080",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def noindex_api_responses(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.exception_handler(asyncpg.PostgresError)
@app.exception_handler(asyncpg.InterfaceError)
@app.exception_handler(OSError)
async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    log.warning("%s %s: the database could not be used: %r", request.method, request.url.path, exc)
    return JSONResponse({"detail": "Unavailable right now. Please try again in a few minutes."}, status_code=503)


DEFAULT_GREENHOUSE = "vallery"
CONTACT_ALLOWED_TOPICS = {"build", "control", "data", "press", "collaboration", "correction", "other"}
CONTACT_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CONTACT_URL_RE = re.compile(r"(https?://|www\.)", re.IGNORECASE)
CONTACT_NOTIFY_SUBJECT_PREFIX = "Verdify contact"
CONTACT_RETRY_INTERVAL_S = 600.0
CONTACT_MAX_PER_IP_HOUR = 5
CONTACT_MAX_PER_EMAIL_DAY = 4
# Room for what the page allows: percent-encoding makes 9 bytes of one letter, so 4000 letters with the other fields
# come to about 43 KB.
CONTACT_MAX_BODY_BYTES = 48 * 1024
HEALTH_TIMEOUT_S = 4.0
HEALTH_FAILURE_KEEP_S = 5.0
PUBLIC_CAMERA_IDS = {"greenhouse_1", "greenhouse_2"}
FRIGATE_BASE_URL_ENV = "VERDIFY_FRIGATE_PUBLIC_BASE_URL"
CAMERA_MAX_JPEG_BYTES = 8 * 1024 * 1024
_PUBLIC_CAMERA_CACHE = PublicCameraCache(frozenset(PUBLIC_CAMERA_IDS), ttl_s=20, max_bytes=CAMERA_MAX_JPEG_BYTES)
# /health freshness read (jvallery/verdify-platform#1611). max(ts) over the whole
# climate hypertable scans every chunk (~0.8 s on 2026-11-15, 53 chunks); with a
# literal one-day window it is answered from the newest chunk (~4 ms). The
# unbounded read runs only when the last day has no row, so a stale feed still
# reports its true age. (A COALESCE of both scalar subqueries ran ~1.1 s: the
# planner did not exclude chunks inside it.)
CLIMATE_AGE_RECENT_SQL = (
    "SELECT extract(epoch FROM now() - max(ts))::int FROM climate WHERE ts > now() - interval '1 day'"
)
CLIMATE_AGE_SQL = "SELECT extract(epoch FROM now() - max(ts))::int FROM climate"
CLIMATE_ACTION_PROOF_MISSING_SQL = """
WITH latest AS (
    SELECT climate_action,
           priority_axis,
           climate_intent_version,
           temp_low_f,
           temp_target_f,
           temp_high_f,
           vpd_low_kpa,
           vpd_target_kpa,
           vpd_high_kpa,
           temp_target_delta_f,
           vpd_target_delta_kpa,
           temp_band_error_f,
           vpd_band_error_kpa,
           relay_truth,
           sensor_status
    FROM climate_action_log
    ORDER BY ts DESC
    LIMIT 1
)
SELECT COALESCE(
    (
        SELECT concat_ws(',',
            CASE WHEN climate_action IS NULL OR climate_action = '' THEN 'climate_action' END,
            CASE WHEN priority_axis IS NULL OR priority_axis = '' THEN 'priority_axis' END,
            CASE WHEN climate_intent_version IS NULL OR climate_intent_version = '' THEN 'climate_intent_version' END,
            CASE WHEN temp_low_f IS NULL THEN 'temp_low_f' END,
            CASE WHEN temp_target_f IS NULL THEN 'temp_target_f' END,
            CASE WHEN temp_high_f IS NULL THEN 'temp_high_f' END,
            CASE WHEN vpd_low_kpa IS NULL THEN 'vpd_low_kpa' END,
            CASE WHEN vpd_target_kpa IS NULL THEN 'vpd_target_kpa' END,
            CASE WHEN vpd_high_kpa IS NULL THEN 'vpd_high_kpa' END,
            CASE WHEN temp_target_delta_f IS NULL THEN 'temp_target_delta_f' END,
            CASE WHEN vpd_target_delta_kpa IS NULL THEN 'vpd_target_delta_kpa' END,
            CASE WHEN temp_band_error_f IS NULL THEN 'temp_band_error_f' END,
            CASE WHEN vpd_band_error_kpa IS NULL THEN 'vpd_band_error_kpa' END,
            CASE
                WHEN relay_truth IS NULL
                  OR jsonb_typeof(relay_truth) <> 'object'
                  OR relay_truth = '{}'::jsonb
                THEN 'relay_truth'
            END,
            CASE
                WHEN sensor_status IS NULL
                  OR jsonb_typeof(sensor_status) <> 'object'
                  OR sensor_status = '{}'::jsonb
                THEN 'sensor_status'
            END,
            CASE
                WHEN sensor_status->>'latest_climate_ts' IS NULL
                  OR sensor_status->>'latest_climate_ts' = ''
                THEN 'sensor_status.latest_climate_ts'
            END,
            CASE
                WHEN CASE
                    WHEN sensor_status->>'latest_climate_age_s' ~ '^[0-9]+$'
                    THEN (sensor_status->>'latest_climate_age_s')::int < 300
                    ELSE false
                END IS NOT true
                THEN 'sensor_status.latest_climate_age_s'
            END,
            CASE
                WHEN sensor_status->>'temp_avg_present' IS DISTINCT FROM 'true'
                THEN 'sensor_status.temp_avg_present'
            END,
            CASE
                WHEN sensor_status->>'vpd_avg_present' IS DISTINCT FROM 'true'
                THEN 'sensor_status.vpd_avg_present'
            END,
            CASE
                WHEN sensor_status->>'band_context_complete' IS DISTINCT FROM 'true'
                THEN 'sensor_status.band_context_complete'
            END
        )
        FROM latest
    ),
    'missing'
)
"""


def _truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _trim(value: str | None, max_len: int) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    return trimmed[:max_len]


def _clean_email_header(value: str | None, max_len: int = 160) -> str:
    """One line that Python's mail library accepts: no line break of any kind, no text that reads as a coded word."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+", " ", value or "").replace("=?", "= ?")
    return (_trim(text, max_len) or "").strip()


def _client_ip(request: Request) -> str:
    """Prefer Cloudflare's client IP header; store only a keyed hash."""
    candidates = [
        request.headers.get("CF-Connecting-IP"),
        (request.headers.get("X-Forwarded-For") or "").split(",")[0],
        request.client.host if request.client else None,
    ]
    for candidate in candidates:
        if not candidate:
            continue
        value = candidate.strip()
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            continue
    return "unknown"


def _contact_ip_hash(ip: str) -> str:
    """Keyed with the form's own secret, so that a stored hash does not give its address away. Every API pod holds it,
    because none starts without it. A new secret only starts the hourly count again."""
    key = os.environ.get("VERDIFY_TURNSTILE_SECRET", "").strip()
    if ip != "unknown":
        address = ipaddress.ip_address(ip)
        if isinstance(address, ipaddress.IPv6Address):
            if address.ipv4_mapped:
                ip = str(address.ipv4_mapped)
            else:
                ip = str(ipaddress.ip_network(f"{address}/64", strict=False))
    return hmac.new(key.encode(), f"contact-ip:{ip}".encode(), hashlib.sha256).hexdigest()


def _turnstile_verify_sync(secret: str, token: str, remote_ip: str) -> bool:
    payload = urllib.parse.urlencode(
        {
            "secret": secret,
            "response": token,
            "remoteip": remote_ip,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            body = json.loads(response.read().decode("utf-8"))
    except Exception:
        return False
    return body.get("success") is True and body.get("hostname") == "lab.verdify.ai" and body.get("action") == "contact"


class _CameraHTTPSConnection(http.client.HTTPSConnection):
    """Use cluster DNS for transport while verifying the provider TLS identity."""

    def __init__(self, host: str, port: int, *, tls_server_name: str):
        super().__init__(host, port, timeout=15, context=ssl.create_default_context())
        self.tls_server_name = tls_server_name

    def connect(self):
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.tls_server_name)


def _fetch_camera_snapshot_sync(camera_id: str, height: int) -> bytes:
    # The existing provider credential permits only these two fixed 1080px
    # source-frame routes, with no query parameters. Keep legacy h validation
    # at the public boundary; it cannot expand the upstream credential's scope.
    if camera_id not in PUBLIC_CAMERA_IDS or not 120 <= height <= 1080:
        raise ValueError("unsupported public camera request")
    endpoint = urllib.parse.urlsplit(
        os.environ.get(FRIGATE_BASE_URL_ENV, "https://frigate.frigate.svc.cluster.local:8971")
    )
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.password
        or endpoint.path not in ("", "/")
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("camera provider must be an HTTPS origin")
    tls_server_name = os.environ.get("VERDIFY_FRIGATE_TLS_SERVER_NAME", "cameras.vallery.net")
    token = Path(os.environ.get("VERDIFY_FRIGATE_TOKEN_FILE", "/vfrigate/token")).read_text().strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", token):
        raise ValueError("invalid camera credential")
    connection = _CameraHTTPSConnection(endpoint.hostname, endpoint.port or 443, tls_server_name=tls_server_name)
    try:
        connection.request(
            "GET",
            f"/api/vision/{camera_id}/latest.jpg",
            headers={
                "Host": tls_server_name,
                "Authorization": f"Bearer {token}",
                "User-Agent": "verdify-public-api/2.0",
            },
        )
        response = connection.getresponse()
        # Never follow redirects, forward caller credentials or fall back to
        # unauthenticated admin ports/cached detect frames.
        if response.status != 200:
            raise ValueError("camera provider rejected the request")
        data = response.read(CAMERA_MAX_JPEG_BYTES + 1)
        if (
            response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "image/jpeg"
            or not 1024 <= len(data) <= CAMERA_MAX_JPEG_BYTES
            or not data.startswith(b"\xff\xd8")
            or not data.endswith(b"\xff\xd9")
        ):
            raise ValueError("camera provider returned an invalid JPEG")
        return data
    finally:
        connection.close()


async def _verify_turnstile_if_configured(token: str | None, remote_ip: str) -> bool:
    secret = os.environ.get("VERDIFY_TURNSTILE_SECRET", "").strip()
    if not secret:
        return False
    if not token:
        raise HTTPException(status_code=400, detail="Missing contact verification token")
    verified = await asyncio.to_thread(_turnstile_verify_sync, secret, token, remote_ip)
    if not verified:
        raise HTTPException(status_code=400, detail="Contact verification failed")
    return True


def _contact_smtp_config() -> dict[str, str | int | bool | None]:
    host = _trim(os.environ.get("VERDIFY_CONTACT_SMTP_HOST"), 255)
    port = _int_env("VERDIFY_CONTACT_SMTP_PORT", 587)
    username = _trim(os.environ.get("VERDIFY_CONTACT_SMTP_USERNAME"), 255)
    password = os.environ.get("VERDIFY_CONTACT_SMTP_PASSWORD")
    use_ssl = _truthy_env("VERDIFY_CONTACT_SMTP_SSL")
    starttls = not use_ssl and os.environ.get("VERDIFY_CONTACT_SMTP_STARTTLS", "true").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    timeout_s = _int_env("VERDIFY_CONTACT_SMTP_TIMEOUT_S", 6)
    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "ssl": use_ssl,
        "starttls": starttls,
        "timeout_s": timeout_s,
    }


def _contact_notification_message(
    *,
    submission_id: int,
    created_at,
    notify_to: str,
    name: str,
    email: str,
    topic: str,
    affiliation: str | None,
    message: str,
    user_agent: str | None,
    referrer: str | None,
) -> EmailMessage:
    from_addr = (
        _trim(os.environ.get("VERDIFY_CONTACT_NOTIFY_FROM"), 255)
        or _trim(os.environ.get("VERDIFY_CONTACT_SMTP_USERNAME"), 255)
        or "contact@verdify.ai"
    )
    from_name = _clean_email_header(os.environ.get("VERDIFY_CONTACT_NOTIFY_FROM_NAME") or "Verdify Contact")
    subject_prefix = _clean_email_header(os.environ.get("VERDIFY_CONTACT_NOTIFY_SUBJECT_PREFIX"), 80)
    if not subject_prefix:
        subject_prefix = CONTACT_NOTIFY_SUBJECT_PREFIX

    safe_name = _clean_email_header(name, 120)
    safe_topic = _clean_email_header(topic, 40)
    msg = EmailMessage()
    msg["To"] = notify_to
    msg["From"] = formataddr((from_name, from_addr))
    try:
        msg["Reply-To"] = formataddr((safe_name, email))
    except ValueError:  # an address that no mail header can carry; the text below always has it
        pass
    msg["Date"] = localtime()
    msg["Subject"] = f"[{subject_prefix}] {safe_topic}: {safe_name}"
    msg["Message-ID"] = make_msgid(domain="verdify.ai")
    msg.set_content(
        "\n".join(
            [
                f"New Verdify contact submission #{submission_id}",
                "",
                f"Submitted: {created_at.astimezone(ZoneInfo('America/Denver')):%d %B %Y, %H:%M %Z}",
                f"Name: {name}",
                f"Reply email: {email}",
                f"Topic: {topic}",
                f"Affiliation: {affiliation or '-'}",
                f"Referrer: {referrer or '-'}",
                f"User agent: {user_agent or '-'}",
                "",
                "Message:",
                message,
            ]
        )
    )
    return msg


def _send_contact_notification_sync(msg: EmailMessage, smtp_config: dict[str, str | int | bool | None]) -> None:
    host = smtp_config["host"]
    if not host:
        raise RuntimeError("VERDIFY_CONTACT_SMTP_HOST is not configured")

    # Greet with the sender's domain: a pod has no public name, and smtplib would greet with its bare address.
    options: dict[str, Any] = {
        "local_hostname": parseaddr(str(msg["From"]))[1].rpartition("@")[2] or None,
        "timeout": int(smtp_config["timeout_s"]),
    }
    # smtplib does not check the server's certificate unless it is given a context that does.
    tls = ssl.create_default_context()
    if smtp_config["ssl"]:
        smtp_cls, options["context"] = smtplib.SMTP_SSL, tls
    else:
        smtp_cls = smtplib.SMTP
    with smtp_cls(str(host), int(smtp_config["port"]), **options) as smtp:
        if smtp_config["starttls"]:
            smtp.starttls(context=tls)
        username = smtp_config["username"]
        password = smtp_config["password"]
        if username and password:
            smtp.login(str(username), str(password))
        smtp.send_message(msg)


async def _notify_contact_submission(
    *,
    submission_id: int,
    created_at,
    notify_to: str | None,
    name: str,
    email: str,
    topic: str,
    affiliation: str | None,
    message: str,
    user_agent: str | None,
    referrer: str | None,
) -> None:
    notify_to = _trim(os.environ.get("VERDIFY_CONTACT_NOTIFY_TO"), 254) or _trim(notify_to, 254)
    smtp_config = _contact_smtp_config()
    if not notify_to or not smtp_config["host"]:
        error = (
            "VERDIFY_CONTACT_SMTP_HOST is not configured" if notify_to else "contact notify recipient is not configured"
        )
        log.warning("contact notification not delivered: id=%s reason=%s", submission_id, error)
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE public_contact_submissions
                SET notification_error = $2
                WHERE id = $1
                """,
                submission_id,
                error,
            )
        return

    failure = None
    try:
        msg = _contact_notification_message(
            submission_id=submission_id,
            created_at=created_at,
            notify_to=notify_to,
            name=name,
            email=email,
            topic=topic,
            affiliation=affiliation,
            message=message,
            user_agent=user_agent,
            referrer=referrer,
        )
        try:
            await asyncio.to_thread(_send_contact_notification_sync, msg, smtp_config)
        except smtplib.SMTPDataError as exc:
            if exc.smtp_code < 500:
                raise
            # The mail host refuses this text for good, as it does with spam. Say that the message is there, instead of
            # offering the same text again every ten minutes.
            del msg["Reply-To"], msg["Subject"]
            msg["Subject"] = f"[{CONTACT_NOTIFY_SUBJECT_PREFIX}] message {submission_id} could not be mailed"
            msg.set_content(
                f"The mail host refused the text of contact message {submission_id} ({exc.smtp_code}).\n"
                "The message is stored in the table public_contact_submissions.\n"
            )
            await asyncio.to_thread(_send_contact_notification_sync, msg, smtp_config)
    except Exception as exc:
        # The exception's text can hold an address, so the log gets its type and SMTP code only.
        refused = next(iter(getattr(exc, "recipients", {}).values()), (None,))
        code = getattr(exc, "smtp_code", None) or refused[0] or ""
        log.warning(
            "contact notification not delivered: id=%s reason=%s", submission_id, f"{type(exc).__name__} {code}".strip()
        )
        failure = str(exc)[:500]

    # After the except block: an error of the database must not carry the mail host's words into the log.
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE public_contact_submissions
            SET notification_status = $2,
                notification_attempted_at = now(),
                notification_error = $3
            WHERE id = $1
            """,
            submission_id,
            "sent" if failure is None else "failed",
            failure,
        )


async def _mail_undelivered_contacts() -> int:
    """Mail the stored messages whose last try, or arrival, is one interval old; returns how many were tried. Each is
    claimed on its own, and the claim commits before the mail goes out: two replicas do not take the same message, and
    no row stays locked while the mail host answers. A second copy is possible only when the database is away right
    after the mail host said yes."""
    async with pool.acquire() as conn:
        notify_to = await conn.fetchval("SELECT owner_email FROM greenhouses WHERE id = $1", DEFAULT_GREENHOUSE)
    tried = 0
    while True:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE public_contact_submissions
                SET notification_attempted_at = now()
                WHERE id = (
                    SELECT id
                    FROM public_contact_submissions
                    WHERE notification_status IN ('pending', 'failed')
                      AND status <> 'spam'
                      AND greatest(created_at, notification_attempted_at) < now() - make_interval(secs => $1)
                    ORDER BY created_at
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING id AS submission_id, created_at, name, email, topic, affiliation, message, user_agent, referrer
                """,
                CONTACT_RETRY_INTERVAL_S,
            )
        if row is None:
            return tried
        await _notify_contact_submission(notify_to=notify_to, **row)
        tried += 1


async def _contact_mail_loop() -> None:
    while True:
        await asyncio.sleep(CONTACT_RETRY_INTERVAL_S)
        try:
            await _mail_undelivered_contacts()
        except Exception as exc:  # noqa: BLE001 - one failed pass must not end the loop
            log.warning("contact notification not delivered: retry pass failed: %s", type(exc).__name__)


class PublicContactSubmission(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    message: str = Field(min_length=20, max_length=4000)
    topic: str = Field(default="other", max_length=40)
    affiliation: str | None = Field(default=None, max_length=160)
    website: str | None = Field(default=None, max_length=200)
    turnstile_token: str | None = Field(default=None, max_length=2048)

    @field_validator("message", mode="before")
    @classmethod
    def _count_a_line_break_once(cls, value: Any) -> Any:
        """A form sends a line break as two characters, and the page's own limit counts it as one."""
        return value.replace("\r\n", "\n") if isinstance(value, str) else value


async def _parse_contact_submission(request: Request) -> tuple[PublicContactSubmission, bool]:
    content_type = (request.headers.get("Content-Type") or "").lower()
    # Check the stream itself: Content-Length can be absent or inaccurate.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > CONTACT_MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Contact submission is too large")
        body.extend(chunk)
    try:
        if "application/json" in content_type:
            return PublicContactSubmission.model_validate(json.loads(body)), False

        form_data = {
            key: values[-1] if values else ""
            for key, values in urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True).items()
        }
        return PublicContactSubmission.model_validate(form_data), True
    except (ValueError, RecursionError) as exc:
        # ValueError covers broken JSON and UTF-8, a failed model and a number too long to read; RecursionError deep nesting.
        raise HTTPException(status_code=422, detail="Invalid contact submission") from exc


# ── Root + Health ──


@app.get("/", response_model=ApiIndex)
async def root():
    return {
        "service": "verdify-api",
        "version": "1.0.0",
        "greenhouse": DEFAULT_GREENHOUSE,
        "public_contact": "/api/v1/public/contact",
    }


_health_lock = asyncio.Lock()
_health_cache: tuple[float, dict | None] | None = None  # None in place of the answer: the last read failed


@app.get("/health", response_model=Health)
async def health():
    """Health check endpoint for external monitoring (Prometheus, uptime checks)."""
    global _health_cache
    # Recheck after acquiring the lock so simultaneous probes share one refresh per worker.
    async with _health_lock:
        if _health_cache is not None and time.monotonic() < _health_cache[0]:
            if _health_cache[1] is None:
                raise ConnectionError("the last health read failed a moment ago")
            return _health_cache[1]
        read = asyncio.create_task(_read_health())
        # A read that was given up ends on its own later; its error has been answered already.
        read.add_done_callback(lambda task: task.cancelled() or task.exception())
        try:
            # Not asyncio.timeout: that would also wait for the cancelled read to give its connection back.
            done, _ = await asyncio.wait({read}, timeout=HEALTH_TIMEOUT_S)
            if not done:
                raise TimeoutError("the health read took too long")
            result = read.result()
        except Exception:
            # Callers that queued behind this read get its failure at once, not a wait of their own.
            _health_cache = (time.monotonic() + HEALTH_FAILURE_KEEP_S, None)
            raise
        finally:
            read.cancel()
        _health_cache = (time.monotonic() + 10, result)
        return result


async def _read_health():
    checks = {}
    overall = "ok"

    # This timeout also bounds the release, which waits for the database to confirm a cancelled query.
    async with pool.acquire(timeout=HEALTH_TIMEOUT_S) as conn:
        # Climate data freshness
        age = await conn.fetchval(CLIMATE_AGE_RECENT_SQL)
        if age is None:
            age = await conn.fetchval(CLIMATE_AGE_SQL)
        checks["climate_age_seconds"] = age
        fresh = age is not None and age < 300
        checks["service_ingestor"] = "ok" if fresh else "stale"
        if not fresh:
            overall = "degraded"

        action_age = await conn.fetchval("SELECT extract(epoch FROM now() - max(ts))::int FROM climate_action_log")
        checks["climate_action_log_age_seconds"] = action_age
        action_proof_missing = await conn.fetchval(CLIMATE_ACTION_PROOF_MISSING_SQL)
        checks["climate_action_log_proof_missing"] = action_proof_missing or ""
        # The law's state record proves the controller is deciding; today's action log does while it is absent.
        law_age = await conn.fetchval(LAW_STATE_AGE_SQL)
        checks["climate_law_state_age_seconds"] = law_age
        checks["control_proof"] = control_proof(law_age, action_age, action_proof_missing)
        if checks["control_proof"] == "missing":
            overall = "degraded"

        # Keep the existing response key. An unresolved alert can outlive the last hour.
        alert_count = await conn.fetchval(
            "SELECT count(*) FROM alert_log WHERE resolved_at IS NULL AND disposition IN ('open', 'acknowledged')"
        )
        checks["active_alerts_1h"] = alert_count

        # Setpoint dispatch freshness
        last_dispatch = await conn.fetchval("SELECT extract(epoch FROM now() - max(ts))::int FROM setpoint_changes")
        checks["last_setpoint_change_seconds"] = last_dispatch

        # ESP32 mode
        mode = await conn.fetchval(
            "SELECT value FROM system_state WHERE entity = 'greenhouse_state' ORDER BY ts DESC LIMIT 1"
        )
        checks["greenhouse_mode"] = mode

    # Service health inferred from data freshness (API runs inside Docker — no systemctl/host access)
    action_age = checks.get("climate_action_log_age_seconds", 999)
    action_proof_missing = checks.get("climate_action_log_proof_missing", "missing")
    checks["service_climate_action_log"] = (
        "ok" if isinstance(action_age, (int, float)) and action_age < 300 and not action_proof_missing else "stale"
    )
    checks["service_controller"] = "ok" if checks.get("control_proof") in ("law", "action_log") else "stale"
    # MCP server health is monitored by the ingestor (the daily_review task), not the API.
    # The API can't reach localhost:8000 from inside Docker (MCP binds to 127.0.0.1 on host).

    return {"status": overall, "checks": checks}


@app.get("/health/detailed", response_model=DetailedHealth, response_model_exclude_none=True)
async def health_detailed():
    """Image-provenance + readiness probe (#58).

    Surfaces the verified git SHA baked into the image from either the explicit
    Docker build argument or the managed-CI detached-HEAD receipt, so a running
    pod is traceable to a commit — the k3s/CD equivalent of "what's actually
    deployed right now".
    Also reports baked build metadata and a basic DB-reachability check so a
    readiness probe can distinguish "process up" from "ready to serve".

    Distinct from /health (which grades live greenhouse data freshness): this
    endpoint is about the SERVICE/IMAGE, not the plants. It never touches the
    device loop.
    """
    git_sha = image_git_sha()
    build_time = os.environ.get("VERDIFY_BUILD_TIME", "unknown")
    git_ref = os.environ.get("VERDIFY_GIT_REF", "unknown")

    db_ok = False
    db_error = None
    try:
        async with pool.acquire() as conn:
            db_ok = (await conn.fetchval("SELECT 1")) == 1
    except Exception as e:  # readiness must not raise — answer with a general message, log the details
        db_error = "database unavailable"
        log.warning("detailed health: the database could not be read: %r", e)

    ready = db_ok
    result = {
        "status": "ready" if ready else "not_ready",
        "git_sha": git_sha,
        "git_ref": git_ref,
        "build_time": build_time,
        "checks": {"db_reachable": db_ok},
    }
    if db_error is not None:
        result["checks"]["db_error"] = db_error
    return result


class CameraPicture(Response):
    media_type = "image/jpeg"


@app.get("/api/v1/public/cameras/{camera_id}/latest.jpg", response_class=CameraPicture)
async def public_camera_snapshot(camera_id: str, h: Annotated[int, Query(ge=120, le=1080)] = 1080):
    """Public-safe fixed 1080px source frames; legacy h is accepted for compatibility."""
    if camera_id not in PUBLIC_CAMERA_IDS:
        raise HTTPException(status_code=404, detail="Unknown public camera")
    cached = _PUBLIC_CAMERA_CACHE.cached.get(camera_id)
    cache_hit = cached is not None and time.monotonic() - cached[0] < _PUBLIC_CAMERA_CACHE.ttl_s
    try:
        data = await _PUBLIC_CAMERA_CACHE.get(camera_id, lambda: _fetch_camera_snapshot_sync(camera_id, h))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Camera snapshot unavailable") from exc
    return CameraPicture(
        content=data,
        headers={
            "Cache-Control": "public, max-age=20, stale-while-revalidate=60",
            "X-Camera-Cache": "HIT" if cache_hit else "MISS",
        },
    )


@app.post("/api/v1/public/contact", status_code=202, response_model=ContactReceipt)
async def public_contact_submission(request: Request, background: BackgroundTasks):
    """Accept public project contact without publishing a personal email address. The answer does not wait for the mail
    host: once the message is stored, the mail goes out after it, and _contact_mail_loop repeats it if need be."""
    payload, is_form_submission = await _parse_contact_submission(request)

    if _trim(payload.website, 200):
        if is_form_submission:
            return RedirectResponse("https://lab.verdify.ai/start/contact?sent=1", status_code=303)
        return {"ok": True, "status": "received"}

    name = _trim(payload.name, 120)
    email = _trim(payload.email, 254)
    message = _trim(payload.message, 4000)
    affiliation = _trim(payload.affiliation, 160)
    topic = (payload.topic or "other").strip().lower()

    if not name or len(name) < 2:
        raise HTTPException(status_code=422, detail="Name must be at least 2 characters")
    if not email or not CONTACT_EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="A valid reply email is required")
    if not message or len(message) < 20:
        raise HTTPException(status_code=422, detail="Message must be at least 20 characters")
    if "\x00" in f"{name}{email}{affiliation}{message}":
        raise HTTPException(status_code=422, detail="Message contains a character that cannot be stored")
    if topic not in CONTACT_ALLOWED_TOPICS:
        topic = "other"
    if len(CONTACT_URL_RE.findall(message)) > 3:
        raise HTTPException(status_code=422, detail="Message contains too many links")

    remote_ip = _client_ip(request)
    ip_hash = _contact_ip_hash(remote_ip)
    turnstile_verified = await _verify_turnstile_if_configured(payload.turnstile_token, remote_ip)

    user_agent = _trim(request.headers.get("User-Agent"), 500)
    referrer = _trim(request.headers.get("Referer"), 500)
    metadata = {
        "source": "lab.verdify.ai/start/contact",
        "cf_ray": _trim(request.headers.get("CF-Ray"), 120),
        "turnstile_configured": bool(os.environ.get("VERDIFY_TURNSTILE_SECRET", "").strip()),
    }

    async with pool.acquire() as conn, conn.transaction(isolation="read_committed"):
        # A short, shared transaction serializes this low-volume form across
        # API replicas. Both counts and the insert see earlier accepted messages;
        # verification and mail stay outside the lock. Rollback releases it too.
        await conn.execute("SELECT pg_advisory_xact_lock(746021, 1)")
        recent_ip = await conn.fetchval(
            """
            SELECT count(*)::int
            FROM public_contact_submissions
            WHERE ip_hash = $1
              AND created_at > now() - interval '1 hour'
              AND status <> 'spam'
            """,
            ip_hash,
        )
        if recent_ip is not None and recent_ip >= CONTACT_MAX_PER_IP_HOUR:
            raise HTTPException(status_code=429, detail="Too many contact submissions from this network")

        recent_email = await conn.fetchval(
            """
            SELECT count(*)::int
            FROM public_contact_submissions
            WHERE lower(email) = lower($1)
              AND created_at > now() - interval '1 day'
              AND status <> 'spam'
            """,
            email,
        )
        if recent_email is not None and recent_email >= CONTACT_MAX_PER_EMAIL_DAY:
            raise HTTPException(status_code=429, detail="Too many contact submissions from this address")

        submission = await conn.fetchrow(
            """
            INSERT INTO public_contact_submissions (
              name, email, topic, affiliation, message, ip_hash,
              user_agent, referrer, turnstile_verified, metadata
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb)
            RETURNING id, created_at
            """,
            name,
            email,
            topic,
            affiliation,
            message,
            ip_hash,
            user_agent,
            referrer,
            turnstile_verified,
            json.dumps(metadata),
        )
        notify_to = await conn.fetchval(
            "SELECT owner_email FROM greenhouses WHERE id = $1",
            DEFAULT_GREENHOUSE,
        )

    background.add_task(
        _notify_contact_submission,
        submission_id=submission["id"],
        created_at=submission["created_at"],
        notify_to=notify_to,
        name=name,
        email=email,
        topic=topic,
        affiliation=affiliation,
        message=message,
        user_agent=user_agent,
        referrer=referrer,
    )

    if is_form_submission:
        return RedirectResponse("https://lab.verdify.ai/start/contact?sent=1", status_code=303)
    return {"ok": True, "status": "received"}


@app.get("/api/public/dashboards/{token}", response_model=SavedDashboard)
async def saved_public_dashboard(token: str, request: Request):
    """Public metadata only; native saved-panel queries remain Grafana-owned."""
    try:
        panel = grafana_public.public_panel(token, request.headers.get("referer", ""))
        document = await grafana_public.METADATA_WORK.run(grafana_public.fetch_metadata, token)
        referer_query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.headers.get("referer", "")).query)
        height = int(referer_query.get("height", ["400"])[0])
        return SavedDashboard.model_validate(grafana_public.panel_metadata(document, panel, height))
    except OverflowError:
        raise HTTPException(429, "Dashboard metadata busy") from None
    except ValueError:
        raise HTTPException(404, "Saved public dashboard or panel unavailable") from None
    except Exception:
        raise HTTPException(502, "Public dashboard provider unavailable") from None


class ChartPicture(Response):
    media_type = "image/png"


@app.get("/render/d-solo/{uid}/{slug}", response_class=ChartPicture)
async def saved_public_panel_png(uid: str, slug: str, request: Request, panelId: int = Query(..., ge=1)):
    """Fixed saved-panel renderer; no user URL, SQL, headers, or credentials."""
    try:
        url, options = grafana_public.render_parameters(uid, panelId, dict(request.query_params))
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid saved panel, time or dimensions") from None
    try:
        png = await grafana_public.RENDER_WORK.run(grafana_public.fetch_png, url, options)
    except OverflowError:
        raise HTTPException(429, "Panel renderer busy") from None
    except Exception:
        raise HTTPException(502, "Saved panel renderer unavailable") from None
    return ChartPicture(png, headers={"Cache-Control": "public, max-age=60"})
