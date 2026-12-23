"""The lab contact form's mail: a proper greeting, a checked certificate, and one log line without visitor data for
every failure. The alert on undelivered messages (kept outside this repository) matches that line."""

import asyncio
import smtplib
import ssl
from importlib import util
from pathlib import Path

import pytest

_SPEC = util.spec_from_file_location("verdify_api_main_contact_mail", Path(__file__).parents[1] / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)

SUBMISSION = {
    "submission_id": 7,
    "created_at": "2026-12-22 12:00 UTC",
    "notify_to": "owner@example.org",
    "name": "Visitor",
    "email": "visitor@example.org",
    "topic": "other",
    "affiliation": None,
    "message": "A message long enough for the form.",
    "user_agent": None,
    "referrer": None,
}


class Relay:
    """Stands in for smtplib.SMTP and records how it is used."""

    error: Exception | None = None
    calls: dict = {}

    def __init__(self, host, port, **options):
        Relay.calls["connect"] = (host, port, options)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, *, context=None):
        Relay.calls["tls"] = context

    def send_message(self, msg):
        if Relay.error:
            raise Relay.error
        Relay.calls["mail"] = msg


class Pool:
    """Stands in for the database pool and its connection; keeps the last statement."""

    statement = ""

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement, *args):
        self.statement = " ".join(statement.split())


@pytest.fixture
def pool(monkeypatch):
    for name in ("NOTIFY_TO", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_SSL", "SMTP_STARTTLS", "SMTP_PORT"):
        monkeypatch.delenv(f"VERDIFY_CONTACT_{name}", raising=False)
    monkeypatch.setenv("VERDIFY_CONTACT_SMTP_HOST", "relay.example.org")
    monkeypatch.setenv("VERDIFY_CONTACT_NOTIFY_FROM", "lab@example.net")
    monkeypatch.setattr(main.smtplib, "SMTP", Relay)
    monkeypatch.setattr(main, "pool", Pool())
    monkeypatch.setattr(Relay, "calls", {})
    monkeypatch.setattr(Relay, "error", None)
    return main.pool


def test_it_greets_with_the_senders_domain_and_checks_the_certificate(pool):
    asyncio.run(main._notify_contact_submission(**SUBMISSION))
    host, port, options = Relay.calls["connect"]
    assert (host, port, options["local_hostname"]) == ("relay.example.org", 587, "example.net")
    assert Relay.calls["tls"].verify_mode == ssl.CERT_REQUIRED and Relay.calls["tls"].check_hostname
    assert Relay.calls["mail"]["To"] == "owner@example.org"
    assert "visitor@example.org" in Relay.calls["mail"]["Reply-To"]
    assert "notification_status = 'sent'" in pool.statement


def test_a_sender_with_a_non_ascii_address_still_reaches_the_owner(pool):
    asyncio.run(main._notify_contact_submission(**{**SUBMISSION, "email": "j\u00f6rg@example.org"}))
    assert Relay.calls["mail"]["Reply-To"] is None
    assert "j\u00f6rg@example.org" in Relay.calls["mail"].get_content()


@pytest.mark.parametrize("fault", ["refused", "no host"])
def test_every_failure_leaves_one_log_line_without_visitor_data(pool, monkeypatch, caplog, fault):
    if fault == "refused":
        monkeypatch.setattr(Relay, "error", smtplib.SMTPSenderRefused(550, b"no relay for visitor", "lab@example.net"))
    else:
        monkeypatch.delenv("VERDIFY_CONTACT_SMTP_HOST")
    asyncio.run(main._notify_contact_submission(**SUBMISSION))
    (line,) = [r.getMessage() for r in caplog.records if r.name == main.log.name]
    assert line.startswith("contact notification not delivered: id=7 reason=")
    assert "@" not in line and "isitor" not in line
