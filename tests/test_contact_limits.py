"""Contact request boundaries without a database or provider connection."""

import asyncio
import json
import urllib.parse

import httpx
import pytest
from fastapi import HTTPException, Request
from test_contact_mail import main


@pytest.mark.parametrize("content_type", ["application/json", "application/x-www-form-urlencoded"])
@pytest.mark.parametrize("declared_length", [None, "1", str(1024 * 1024)])
def test_one_megabyte_is_rejected_before_parsing(content_type, declared_length):
    async def scenario():
        consumed = 0

        async def chunks():
            nonlocal consumed
            for _ in range(1024):
                consumed += 1
                yield b"x" * 1024

        headers = {"Content-Type": content_type}
        if declared_length is not None:
            headers["Content-Length"] = declared_length
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            response = await client.post("/api/v1/public/contact", headers=headers, content=chunks())
        assert response.status_code == 413
        assert consumed == main.CONTACT_MAX_BODY_BYTES // 1024 + 1  # Stop reading as soon as the byte limit is crossed.

    asyncio.run(scenario())


@pytest.mark.parametrize("is_json", [True, False])
def test_exact_byte_limit_accepts_both_formats(is_json):
    fields = {"name": "Visitor", "email": "visitor@example.org", "message": "A message long enough."}
    body = json.dumps(fields).encode() if is_json else urllib.parse.urlencode(fields).encode() + b"&padding="
    body += b" " * (main.CONTACT_MAX_BODY_BYTES - len(body))

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    content_type = b"application/json" if is_json else b"application/x-www-form-urlencoded"
    request = Request({"type": "http", "headers": [(b"content-type", content_type)]}, receive)
    payload, form = asyncio.run(main._parse_contact_submission(request))
    assert payload.email == fields["email"] and form is not is_json


@pytest.mark.parametrize("body", [b"{", b"\xff", b'{"name": ' + b"1" * 5000 + b"}", b"[" * 40000])
def test_small_malformed_json_remains_a_validation_error(body):
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main._parse_contact_submission(request))
    assert caught.value.status_code == 422


@pytest.mark.parametrize("is_json", [True, False])
@pytest.mark.parametrize("letter", ["a", "\u0416", "\u6c34", "\u0939", "\n"])
def test_every_message_that_the_page_allows_is_accepted(is_json, letter):
    """The longest fields the form allows, in Latin, Cyrillic, Chinese and Devanagari letters and as line breaks."""
    message = "x" * 10 + letter * 3980 + "x" * 10
    name, affiliation = "\u6c34" * 120, "\u6c34" * 160
    fields = {"name": name, "email": "visitor@example.org", "affiliation": affiliation, "message": message}
    fields |= {"turnstile_token": "t" * 2048}
    # A browser sends a line break in a form as CR LF.
    sent = fields if is_json else fields | {"message": message.replace("\n", "\r\n")}
    body = json.dumps(sent).encode() if is_json else urllib.parse.urlencode(sent).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    content_type = b"application/json" if is_json else b"application/x-www-form-urlencoded"
    request = Request({"type": "http", "headers": [(b"content-type", content_type)]}, receive)
    payload, _ = asyncio.run(main._parse_contact_submission(request))
    assert (payload.name, payload.affiliation, payload.message) == (name, affiliation, message)


def test_a_message_over_the_pages_limit_is_still_refused():
    body = json.dumps({"name": "Visitor", "email": "visitor@example.org", "message": "x" * 4001}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main._parse_contact_submission(request))
    assert caught.value.status_code == 422


def test_addresses_share_only_the_intended_network_bucket():
    hashed = main._contact_ip_hash
    assert hashed("2001:db8:1:2::1") == hashed("2001:db8:1:2:ffff::2")
    assert hashed("2001:db8:1:2::1") != hashed("2001:db8:1:3::1")
    assert hashed("192.0.2.1") != hashed("192.0.2.2")
    assert hashed("192.0.2.1") == hashed("::ffff:192.0.2.1")
