"""The contact form and its retry on production's schema, as the API's login.

Two servers work through the same waiting messages at the same time: each message is mailed once.
"""

import asyncio
import os
from types import SimpleNamespace

import campaign_schema as campaign
import pytest
from fastapi import BackgroundTasks, HTTPException
from test_contact_mail import main

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

TABLE = "public_contact_submissions"


async def scenario(monkeypatch, dsn) -> None:
    owner = await asyncpg.connect(dsn, user=campaign.OWNER)
    pools = []
    try:
        await owner.execute(
            "INSERT INTO greenhouses (id, name, owner_email) VALUES ($1, 'Greenhouse', 'owner@example.org')",
            main.DEFAULT_GREENHOUSE,
        )
        await owner.executemany(
            f"""
            INSERT INTO {TABLE} (name, email, message, created_at, status, notification_status, notification_attempted_at)
            VALUES ($1, 'visitor@example.org', 'A message long enough for the form.',
                    now() - $2 * interval '1 minute', $3, $4, now() - $5 * interval '1 minute')
            """,
            [
                *((f"waiting {n:02}", 60.0 + n, "new", "pending", None) for n in range(20)),
                *((f"failed {n:02}", 60.0 + n, "read", "failed", 11.0) for n in range(10)),
                ("just arrived", 1.0, "new", "pending", None),
                ("tried just now", 60.0, "new", "failed", 1.0),
                ("spam", 60.0, "spam", "pending", None),
                ("done", 60.0, "new", "sent", 30.0),
            ],
        )
        mails: list[str] = []

        async def notify(*, submission_id, notify_to, name, **_fields):
            assert notify_to == "owner@example.org"
            mails.append(name)
            await asyncio.sleep(0.01)
            async with main.pool.acquire() as conn:
                await conn.execute(
                    f"UPDATE {TABLE} SET notification_status = 'sent' WHERE id = $1",
                    submission_id,
                )

        monkeypatch.setattr(main, "_notify_contact_submission", notify)
        pools.append(await asyncpg.create_pool(dsn, user="verdify_api_runtime_login", min_size=4, max_size=4))
        monkeypatch.setattr(main, "pool", pools[0], raising=False)
        tried = await asyncio.gather(*(main._mail_undelivered_contacts() for _ in range(4)))

        expected = [f"failed {n:02}" for n in range(10)] + [f"waiting {n:02}" for n in range(20)]
        assert sorted(mails) == expected and sum(tried) == 30
        assert await main._mail_undelivered_contacts() == 0

        async def parsed(_request):
            form = {"name": "Visitor", "email": "visitor@example.net", "message": "A message long enough."}
            return main.PublicContactSubmission(**form), False

        monkeypatch.setattr(main, "_parse_contact_submission", parsed)
        monkeypatch.delenv("VERDIFY_TURNSTILE_SECRET", raising=False)
        background = BackgroundTasks()
        await main.public_contact_submission(SimpleNamespace(headers={}, client=None), background)
        await background()
        assert mails[30:] == ["Visitor"]
    finally:
        for pool in pools:
            await pool.close()
        await owner.close()


def test_the_form_stores_a_message_and_two_servers_mail_each_waiting_one_once(monkeypatch, campaign_dsn):
    asyncio.run(scenario(monkeypatch, campaign_dsn))


@pytest.mark.parametrize("same_network, limit", [(True, 5), (False, 4)])
def test_parallel_submissions_obey_network_and_email_limits(monkeypatch, campaign_dsn, same_network, limit):
    async def parallel():
        owner = await asyncpg.connect(campaign_dsn, user=campaign.OWNER)
        try:
            await campaign.empty(owner)
        finally:
            await owner.close()
        # Independent database sessions exercise the same boundary as API replicas.
        pool = await asyncpg.create_pool(campaign_dsn, user="verdify_api_runtime_login", min_size=8, max_size=8)
        monkeypatch.setattr(main, "pool", pool)
        monkeypatch.delenv("VERDIFY_TURNSTILE_SECRET", raising=False)

        async def parsed(request):
            return main.PublicContactSubmission(
                name="Visitor", email=request.email, message="A message long enough."
            ), False

        monkeypatch.setattr(main, "_parse_contact_submission", parsed)

        async def visit(n):
            address = f"2001:db8:1:2::{n + 1}" if same_network else f"2001:db8:{n + 1}:2::1"
            email = (
                f"visitor{n}@example.org"
                if same_network
                else ("Visitor@example.org" if n % 2 else "visitor@example.org")
            )
            request = SimpleNamespace(headers={}, client=SimpleNamespace(host=address), email=email)
            try:
                await main.public_contact_submission(request, BackgroundTasks())
                return 202
            except HTTPException as exc:
                return exc.status_code

        try:
            results = await asyncio.gather(*(visit(n) for n in range(12)))
            assert sorted(results) == [202] * limit + [429] * (12 - limit)
            async with pool.acquire() as conn:
                assert await conn.fetchval(f"SELECT count(*) FROM {TABLE}") == limit
        finally:
            await pool.close()

    asyncio.run(parallel())
