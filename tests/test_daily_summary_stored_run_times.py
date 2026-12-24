"""daily_summary takes each relay's run time from the stored copy, and the slow view answers only when it is behind (#2410)."""

import asyncio
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestor"))

from tasks import daily  # noqa: E402

DAY = date(2026, 12, 23)


class Conn:
    """The clock stands ``after`` past the first moment of DAY."""

    def __init__(self, copy, after):
        self.copy, self.after, self.sources = copy, after, []

    async def fetch(self, query, *args):
        assert args == (DAY, "vallery")
        self.sources.append(re.search(r"FROM (\w+)", query)[1])
        return self.copy if self.sources[-1].startswith("mv_") else ["from the view"]

    async def fetchrow(self, query, day, wait):
        return {"begun": self.after >= wait, "finished": self.after >= timedelta(days=1) + wait}


def rows(complete):
    return [{"equipment": "fan1", "is_complete_day": True}, {"equipment": "heat2", "is_complete_day": complete}]


@pytest.mark.parametrize(
    ("copy", "after", "wait_for_copy", "view"),
    [
        (rows(False), timedelta(hours=12), True, False),  # today
        (rows(True), timedelta(hours=30), True, False),  # a finished day
        (rows(False), timedelta(hours=24, minutes=1), True, False),  # just after midnight: renewed at 00:02
        (rows(False), timedelta(hours=25), True, True),  # the copy was not renewed
        ([], timedelta(minutes=1), True, False),  # today, just after midnight
        ([], timedelta(hours=2), True, True),  # the copy lacks the day
        (rows(False), timedelta(hours=24, minutes=1), False, True),  # the task that runs once a day does not wait
        (rows(True), timedelta(hours=24, minutes=1), False, False),
    ],
)
def test_the_view_answers_only_when_the_copy_is_behind(copy, after, wait_for_copy, view):
    conn = Conn(copy, after)
    got = asyncio.run(daily._equipment_runtime_day(conn, DAY, wait_for_copy=wait_for_copy))
    assert conn.sources == ["mv_equipment_runtime_daily", "v_equipment_runtime_daily"][: 2 if view else 1]
    assert got == (["from the view"] if view else copy)


def test_no_task_asks_the_view_by_itself():
    source = (ROOT / "ingestor/tasks/daily.py").read_text()
    assert source.count('source="v_equipment_runtime_daily"') == 1
    assert not re.search(r"FROM v_equipment_runtime_daily", source)
    assert source.count("await _equipment_runtime_day(conn, ") == 2
