"""The contact form and its retry on a private PostgreSQL: the campaign step.

The table comes from migrations 107 and 108, and the API's role has exactly the rights migration 338 gives it, so a
statement outside them fails here. Two servers work through the same waiting messages at the same time: each message
is mailed once. Runs only against VERDIFY_ISOLATED_TEST_DSN (a fresh server per file in the campaign step); skipped
elsewhere.
"""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from test_contact_mail import main

asyncpg = pytest.importorskip("asyncpg")

pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL (VERDIFY_ISOLATED_TEST_DSN)",
)

SCHEMA = "contact_mail"
ROLE = "contact_mail_api"
TABLE = "public_contact_submissions"
MIGRATIONS = Path(__file__).parents[1] / "db" / "migrations"


def rights() -> str:
    """Migration 338's grants for the contact form, for the test's role and schema."""
    text = (MIGRATIONS / "338-api-login-loses-unused-rights.sql").read_text()
    grants = text.split("-- The contact form.\n")[1].split("DO $successor$")[0]
    return grants.replace("public.", "").replace("verdify_api_runtime", ROLE)


async def install(conn) -> None:
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE; CREATE SCHEMA {SCHEMA}; SET search_path = {SCHEMA}")
    for name in ("107-public-contact-submissions.sql", "108-public-contact-notification-status.sql"):
        await conn.execute((MIGRATIONS / name).read_text())
    await conn.execute("CREATE TABLE greenhouses (id text PRIMARY KEY, owner_email text)")
    await conn.execute("INSERT INTO greenhouses VALUES ($1, 'owner@example.org')", main.DEFAULT_GREENHOUSE)
    await conn.execute(f"DO $$ BEGIN CREATE ROLE {ROLE} NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
    await conn.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {ROLE}")
    await conn.execute(rights())


async def remove(conn) -> None:
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE; DROP OWNED BY {ROLE}; DROP ROLE {ROLE}")


async def scenario(monkeypatch) -> None:
    dsn = os.environ["VERDIFY_ISOLATED_TEST_DSN"]
    owner = await asyncpg.connect(dsn)
    pools = []
    try:
        await install(owner)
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
        settings = {"search_path": SCHEMA, "role": ROLE}
        pools.append(await asyncpg.create_pool(dsn, min_size=4, max_size=4, server_settings=settings))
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
        await remove(owner)
        await owner.close()


def test_the_form_stores_a_message_and_two_servers_mail_each_waiting_one_once(monkeypatch):
    asyncio.run(scenario(monkeypatch))
