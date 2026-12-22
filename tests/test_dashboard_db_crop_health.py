"""The crop health routes on a private database: the SQL text the API sends runs, and the answer keeps its shape.

Both routes answered 500 for months because the query's string had lost its ``f`` prefix, which no offline test could
see. The CI campaign step runs each tests/test_dashboard_db_*.py file against a fresh loopback PostgreSQL and hands it
over in VERDIFY_ISOLATED_TEST_DSN; without one this file skips.
"""

from __future__ import annotations

import asyncio
from importlib import util

import irrigation_db_support as support
import pytest
from conftest import isolated_mutation_test_dsn

asyncpg = pytest.importorskip("asyncpg")
httpx = pytest.importorskip("httpx")

try:
    DSN = isolated_mutation_test_dsn()
except ValueError:
    DSN = None

pytestmark = pytest.mark.skipif(DSN is None, reason="needs VERDIFY_ISOLATED_TEST_DSN (campaign private PostgreSQL)")

_SPEC = util.spec_from_file_location("verdify_api_main_crop_health", support.REPO_ROOT / "api" / "main.py")
assert _SPEC and _SPEC.loader
main = util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(main)

TABLES = ("crop_catalog", "crops", "observations")
ROWS = """
INSERT INTO public.crop_catalog (id, slug, common_name, category, season)
VALUES (1, 'basil', 'Basil', 'herb', 'warm'), (2, $1, 'Private', 'flower', 'warm');
"""
CROPS = """
INSERT INTO public.crops (id, name, zone, position, planted_date, stage, is_active, greenhouse_id, crop_catalog_id)
VALUES (1, 'Basil', 'east', 'E-1', current_date, 'vegetative', true, 'vallery', 1),
       (2, 'Basil', 'east', 'E-2', current_date, 'seed', true, 'vallery', 1),
       (3, 'Basil', 'east', 'E-3', current_date, 'seed', false, 'vallery', 1),
       (4, 'Basil', 'east', 'E-4', current_date, 'seed', true, 'elsewhere', 1),
       (5, 'Private', 'east', 'E-5', current_date, 'seed', true, 'vallery', 2);
INSERT INTO public.observations (ts, obs_type, crop_id, health_score)
VALUES (now() - interval '1 day', 'health', 1, 0.8), (now() - interval '2 days', 'health', 1, 0.61),
       (now() - interval '8 days', 'health', 1, 0.1), (now() - interval '1 day', 'note', 1, NULL),
       (now() - interval '1 day', 'health', 5, 0.9);
"""


def tables_sql() -> str:
    sections = support.schema_sections()
    keys = [(name, "TABLE") for name in TABLES]
    keys += [(f"{name}_id_seq", kind) for name in TABLES for kind in ("SEQUENCE", "SEQUENCE OWNED BY")]
    keys += [(f"{name} id", "DEFAULT") for name in TABLES]
    text = "\n".join(sections[(name, kind, "public")] for name, kind in keys)
    return "\n".join(line for line in text.splitlines() if " OWNER TO " not in line)


async def _answers() -> list[httpx.Response]:
    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute(tables_sql())
        await conn.execute(ROWS.replace("$1", f"'{main.PUBLIC_CROP_EXCLUDE_SLUGS_DB[0]}'"))
        await conn.execute(CROPS)
    finally:
        await conn.close()
    async with asyncpg.create_pool(DSN, min_size=1, max_size=1, setup=main._setup_db_connection) as main.pool:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
            return [
                await client.get(route) for route in ("/api/v1/health/summary", "/api/v1/greenhouses/vallery/health")
            ]


def test_both_routes_answer_with_the_active_public_crops_of_the_greenhouse():
    summary, by_greenhouse = asyncio.run(_answers())
    assert (summary.status_code, by_greenhouse.status_code) == (200, 200)
    assert summary.json() == by_greenhouse.json()
    watched, unwatched = summary.json()
    # The mean of the last seven days only; an inactive crop, another greenhouse and a non-public crop are left out.
    assert (watched["position"], watched["avg_health"], watched["obs_count"]) == ("E-1", 0.71, 2)
    assert (unwatched["position"], unwatched["avg_health"], unwatched["obs_count"]) == ("E-2", None, 0)
