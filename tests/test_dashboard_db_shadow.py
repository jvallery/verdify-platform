"""Exercise the shadow pool on the campaign server."""

import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))


@pytest.mark.asyncio
async def test_real_postgres_read_only_backstop_and_pool_reset(monkeypatch, campaign_dsn):
    dsn = campaign_dsn
    import asyncpg
    import shared

    import config

    raw_pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1)
    schema = f"shadow_mode_probe_{uuid4().hex}"
    try:
        async with raw_pool.acquire() as conn:
            await conn.execute(f'CREATE SCHEMA "{schema}"')
            await conn.execute(f'CREATE TABLE "{schema}".events (value integer NOT NULL)')
            await conn.execute(
                f"""
                CREATE PROCEDURE pg_temp.shadow_mode_probe_write()
                LANGUAGE plpgsql
                AS $body$
                BEGIN
                    INSERT INTO "{schema}".events (value) VALUES (1);
                END
                $body$
                """
            )

        monkeypatch.setattr(config, "SHADOW_MODE", True)
        shadow_pool = shared.wrap_pool_for_shadow(raw_pool)
        mutation = "CALL pg_temp.shadow_mode_probe_write()"
        assert shared._is_write_sql(mutation) is False
        async with shadow_pool.acquire() as conn:
            with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
                await conn.execute(mutation)

        # asyncpg's release reset must remove the session default before this
        # physical connection can return to a non-shadow caller.
        async with raw_pool.acquire() as conn:
            assert await conn.fetchval("SHOW default_transaction_read_only") == "off"
            await conn.execute(mutation)
            assert await conn.fetchval(f'SELECT count(*) FROM "{schema}".events') == 1
    finally:
        async with raw_pool.acquire() as conn:
            await conn.execute("SET default_transaction_read_only = off")
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await raw_pool.close()
