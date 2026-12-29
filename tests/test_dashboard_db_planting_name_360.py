"""Migration 360 names planting 23 and nothing else: every other column, planting and event stays as it was."""

import asyncio
from pathlib import Path

import asyncpg
import pytest
from campaign_schema import OWNER, body

MIGRATION = Path(__file__).resolve().parents[1] / "db/migrations/360-name-hydroponic-planting.sql"
OLD = "Hydroponic plants, type not confirmed"
NEW = "Lettuce and peppers (hydroponic channels)"
PLANTING = """
INSERT INTO public.crops (id, name, position, zone, planted_date, stage, notes, is_active, greenhouse_id, updated_at)
VALUES ($1, $2, 'east_hydro', 'east', DATE '2026-12-23', 'vegetative', 'Type not confirmed.', true, 'vallery',
        TIMESTAMPTZ '2026-12-23 15:30+00')
"""


async def exercise(dsn: str) -> dict:
    owner = await asyncpg.connect(dsn, user=OWNER)

    async def migrate() -> dict:
        async with owner.transaction():
            await owner.execute(body(MIGRATION.read_text()))
        return {
            "crops": {row["id"]: dict(row) for row in await owner.fetch("SELECT * FROM public.crops")},
            "events": [tuple(row) for row in await owner.fetch("SELECT * FROM public.crop_events ORDER BY id")],
            "revisions": await owner.fetchval("SELECT count(*) FROM public.crop_assignment_revisions"),
        }

    try:
        result = {"empty": await migrate()}
        await owner.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
        await owner.execute(PLANTING, 23, "Basil")
        result["other name"] = await migrate()
        await owner.execute("UPDATE public.crops SET name = $1 WHERE id = 23", OLD)
        await owner.execute(PLANTING, 24, OLD)
        result["before"] = {
            "crops": {row["id"]: dict(row) for row in await owner.fetch("SELECT * FROM public.crops")},
            "events": [tuple(row) for row in await owner.fetch("SELECT * FROM public.crop_events ORDER BY id")],
            "revisions": await owner.fetchval("SELECT count(*) FROM public.crop_assignment_revisions"),
        }
        result["first"] = await migrate()
        result["second"] = await migrate()
        return result
    finally:
        await owner.close()


@pytest.fixture(scope="module")
def result(campaign_dsn):
    return asyncio.run(exercise(campaign_dsn))


def test_a_database_without_the_planting_passes(result):
    assert result["empty"] == {"crops": {}, "events": [], "revisions": 0}


def test_a_planting_with_another_name_stays(result):
    assert result["other name"]["crops"][23]["name"] == "Basil"


def test_only_the_name_and_note_of_planting_23_change(result):
    before, after = result["before"], result["first"]
    old, new = before["crops"][23], after["crops"][23]
    assert {column for column in new if new[column] != old[column]} == {"name", "notes", "updated_at"}
    assert new["name"] == NEW
    assert "not confirmed" not in new["notes"]
    assert after["crops"][24] == before["crops"][24]
    assert after["events"] == before["events"]
    assert after["revisions"] == before["revisions"] + 1


def test_a_second_run_changes_nothing(result):
    assert result["second"] == result["first"]
