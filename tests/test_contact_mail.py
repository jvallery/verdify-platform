"""The lab contact form's mail: a proper greeting, a checked certificate, and one log line without visitor data for
every failure. The alert on undelivered messages (kept outside this repository) matches that line."""

import asyncio
import smtplib
import ssl
from datetime import UTC, datetime
from importlib import util
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks

_SPEC = util.spec_from_file_location("verdify_api_main_contact_mail", Path(__file__).parents[1] / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)

SUBMISSION = {
    "submission_id": 7,
    "created_at": datetime(2026, 9, 16, 3, 2, 54, 712139, tzinfo=UTC),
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
    """Stands in for smtplib.SMTP and records how it is used; ``errors`` are raised first, one for each mail."""

    errors: list[Exception] = []
    calls: dict = {}
    mails: list = []

    def __init__(self, host, port, **options):
        Relay.calls["connect"] = (host, port, options)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, *, context=None):
        Relay.calls["tls"] = context

    def send_message(self, msg):
        if Relay.errors:
            raise Relay.errors.pop(0)
        Relay.mails.append(msg.as_string())
        Relay.calls["mail"] = msg


class Pool:
    """Stands in for the database pool and its connection; keeps what the last statement wrote."""

    wrote = ()

    def acquire(self):
        return self

    def transaction(self, **_options):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, _statement, *args):
        self.wrote = args

    async def fetchval(self, statement, *_args):
        return "owner@example.org" if "owner_email" in statement else 0

    async def fetchrow(self, _statement, *_args):
        return {"id": 7, "created_at": SUBMISSION["created_at"]}


@pytest.fixture
def pool(monkeypatch):
    for name in ("NOTIFY_TO", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_SSL", "SMTP_STARTTLS", "SMTP_PORT"):
        monkeypatch.delenv(f"VERDIFY_CONTACT_{name}", raising=False)
    monkeypatch.setenv("VERDIFY_CONTACT_SMTP_HOST", "relay.example.org")
    monkeypatch.setenv("VERDIFY_CONTACT_NOTIFY_FROM", "lab@example.net")
    monkeypatch.setattr(main.smtplib, "SMTP", Relay)
    monkeypatch.setattr(main, "pool", Pool())
    for name, empty in (("calls", {}), ("errors", []), ("mails", [])):
        monkeypatch.setattr(Relay, name, empty)
    return main.pool


def test_it_greets_with_the_senders_domain_and_checks_the_certificate(pool):
    asyncio.run(main._notify_contact_submission(**SUBMISSION))
    host, port, options = Relay.calls["connect"]
    assert (host, port, options["local_hostname"]) == ("relay.example.org", 587, "example.net")
    assert Relay.calls["tls"].verify_mode == ssl.CERT_REQUIRED and Relay.calls["tls"].check_hostname
    mail = Relay.calls["mail"]
    assert mail["To"] == "owner@example.org" and mail["Date"]
    assert "visitor@example.org" in mail["Reply-To"]
    assert "Submitted: 15 September 2026, 21:02 MDT" in mail.get_content()
    assert pool.wrote == (7, "sent", None)


@pytest.mark.parametrize(
    "who",
    [
        {"email": "j\u00f6rg@example.org"},
        {"email": "=?utf-8?q?x=0d=0ay?=@example.org"},
        {"name": "Ann\u2028Lee\x0b\x85"},
        {"name": "=?utf-8?q?x=0d=0aBcc:_other?="},
    ],
)
def test_a_name_or_address_that_no_header_can_carry_still_reaches_the_owner(pool, who):
    asyncio.run(main._notify_contact_submission(**{**SUBMISSION, **who}))
    mail = Relay.calls["mail"]
    assert "A message long enough" in mail.get_content() and mail["Bcc"] is None
    if "email" in who:
        assert who["email"] in mail.get_content()


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (smtplib.SMTPSenderRefused(550, b"no relay for visitor", "lab@example.net"), "SMTPSenderRefused 550"),
        (smtplib.SMTPRecipientsRefused({"owner@example.org": (552, b"full")}), "SMTPRecipientsRefused 552"),
        (smtplib.SMTPDataError(451, b"try later"), "SMTPDataError 451"),
        (TimeoutError("visitor@example.org"), "TimeoutError"),
        (None, "VERDIFY_CONTACT_SMTP_HOST is not configured"),
    ],
)
def test_every_failure_leaves_one_log_line_without_visitor_data(pool, monkeypatch, caplog, fault, reason):
    if fault is None:
        monkeypatch.delenv("VERDIFY_CONTACT_SMTP_HOST")
    else:
        Relay.errors.append(fault)
    asyncio.run(main._notify_contact_submission(**SUBMISSION))
    (line,) = [r.getMessage() for r in caplog.records if r.name == main.log.name]
    assert line == f"contact notification not delivered: id=7 reason={reason}"
    assert "sent" not in pool.wrote and Relay.mails == []


def test_a_text_the_mail_host_refuses_for_good_is_announced_once_and_not_offered_again(pool, caplog):
    Relay.errors.append(smtplib.SMTPDataError(550, b"looks like spam"))
    asyncio.run(main._notify_contact_submission(**SUBMISSION))
    (mail,) = Relay.mails
    assert "[Verdify contact] message 7 could not be mailed" in mail and "550" in mail
    assert "isitor" not in mail and "long enough" not in mail
    assert pool.wrote == (7, "sent", None) and not caplog.records


def test_the_visitor_does_not_wait_for_the_mail_host(pool, monkeypatch):
    form = {k: SUBMISSION[k] for k in ("name", "email", "topic", "affiliation", "message")}

    async def parsed(_request):
        return SimpleNamespace(**form, website=None, turnstile_token=None), True

    async def verified(*_args):
        return True

    monkeypatch.setattr(main, "_parse_contact_submission", parsed)
    monkeypatch.setattr(main, "_verify_turnstile_if_configured", verified)
    request = SimpleNamespace(headers={}, client=None)

    async def visit():
        background = BackgroundTasks()
        answer = await main.public_contact_submission(request, background)
        assert answer.status_code == 303 and Relay.mails == []
        await background()

    asyncio.run(visit())
    assert len(Relay.mails) == 1 and pool.wrote == (7, "sent", None)
