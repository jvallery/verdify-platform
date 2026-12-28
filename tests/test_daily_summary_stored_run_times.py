"""daily_summary takes each relay's run time from the stored copy, and the slow view answers only when it is behind (#2410)."""

import asyncio
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestor"))

from tasks import daily  # noqa: E402

DAY = date(2026, 12, 23)
MIDNIGHT = datetime(2026, 12, 23, 7, tzinfo=UTC)
NEXT_MIDNIGHT = MIDNIGHT + timedelta(days=1)


def hours(value):
    return MIDNIGHT + timedelta(hours=value)


class Conn:
    """The database's clock stands at ``now``."""

    def __init__(self, copy, now):
        self.copy, self.now, self.sources = copy, now, []

    async def fetch(self, query, *args, timeout=None):
        assert args == (DAY, "vallery")
        self.sources.append(re.search(r"FROM (\w+)", query)[1])
        assert timeout == (None if self.sources[-1].startswith("mv_") else 90)
        return self.copy if self.sources[-1].startswith("mv_") else ["from the view"]

    async def fetchrow(self, query, day, wait):
        assert "least(($1::date + 1)::timestamp AT TIME ZONE 'America/Denver', now() - $2::interval) AS due" in query
        return {"day_start": MIDNIGHT, "due": min(NEXT_MIDNIGHT, self.now - wait)}


def rows(*reach):
    return [{"equipment": f"relay{n}", "observed_through": moment} for n, moment in enumerate(reach)]


@pytest.mark.parametrize(
    ("copy", "now", "wait_for_copy", "view"),
    [
        (rows(hours(11.6), hours(11.6)), hours(12), True, False),  # today, renewed 24 minutes ago
        (rows(hours(8), hours(8)), hours(12), True, True),  # today, but the refresh stands still since 08:00
        (rows(hours(11.6), hours(8)), hours(12), True, True),  # one relay is old
        (rows(NEXT_MIDNIGHT), hours(30), True, False),  # a finished day
        (rows(hours(23.5)), hours(24.02), True, False),  # just after midnight: renewed at 00:02
        (rows(hours(23.5)), hours(25), True, True),  # the copy was not renewed
        ([], hours(0.02), True, False),  # today, just after midnight
        ([], hours(2), True, True),  # the copy lacks the day
        (rows(hours(23.5)), hours(24.02), False, True),  # the task that runs once a day does not wait
        (rows(NEXT_MIDNIGHT), hours(24.05), False, False),
    ],
)
def test_the_view_answers_only_when_the_copy_is_behind(copy, now, wait_for_copy, view):
    conn = Conn(copy, now)
    got = asyncio.run(daily._equipment_runtime_day(conn, DAY, wait_for_copy=wait_for_copy))
    assert conn.sources == ["mv_equipment_runtime_daily", "v_equipment_runtime_daily"][: 2 if view else 1]
    assert got == (["from the view"] if view else copy)


def test_no_task_asks_the_view_by_itself():
    source = (ROOT / "ingestor/tasks/daily.py").read_text()
    assert source.count('source="v_equipment_runtime_daily"') == 1
    assert not re.search(r"FROM v_equipment_runtime_daily", source)
    assert source.count("await _equipment_runtime_day(conn, ") == 2
