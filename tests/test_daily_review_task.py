"""The daily review task (#1659, #1660, climate refactor 5.1) with a fake database and a fake Hermes.

The task requests yesterday's review after 07:00 local, delivers it to Hermes with bounded retries, records the run's
end and usage, fails a review whose run ended without review_write, and raises daily_review_missed after 10:00 until
the review is written. The last tests read the input it renders. No test reaches a database or a network.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

INGESTOR_PATH = str(Path(__file__).resolve().parents[1] / "ingestor")
if INGESTOR_PATH not in sys.path:
    sys.path.insert(0, INGESTOR_PATH)

for key, value in {
    "DB_USER": "verdify-test",
    "DB_PASSWORD": "not-a-secret",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "verdify-test",
}.items():
    os.environ.setdefault(key, value)

import review_prompt  # noqa: E402
from tasks import heartbeat  # noqa: E402

from verdify_schemas.alerts import AlertEnvelope  # noqa: E402

DENVER = ZoneInfo("America/Denver")
RUN_ID = "11111111-2222-4333-8444-555555555555"


class Conn:
    """Records every statement; answers fetch/fetchrow from queues the test sets."""

    def __init__(self, fetch=None, fetchrow=None, fetchval=None):
        self.executed: list[tuple[str, tuple]] = []
        self.fetched: list[str] = []
        self.fetch_rows = list(fetch or [])
        self.fetchrow_value = fetchrow
        self.fetchval_values = list(fetchval or [])

    async def execute(self, sql, *args):
        self.executed.append((" ".join(sql.split()), args))
        return "OK"

    async def fetch(self, sql, *args):
        self.fetched.append(" ".join(sql.split()))
        return self.fetch_rows.pop(0) if self.fetch_rows else []

    async def fetchval(self, sql, *args):
        self.fetched.append(" ".join(sql.split()))
        return self.fetchval_values.pop(0) if self.fetchval_values else None

    async def fetchrow(self, sql, *args):
        return self.fetchrow_value


class Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class Acquire:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *exc):
                return False

        return Acquire()


def local(hour, minute=0):
    return datetime(2026, 11, 17, hour, minute, tzinfo=DENVER)


def test_no_daily_row_before_seven_and_yesterdays_row_after():
    conn = Conn()
    asyncio.run(heartbeat._ensure_daily_row(conn, local(6, 59)))
    assert conn.executed == [] and conn.fetched == []
    asyncio.run(heartbeat._ensure_daily_row(conn, local(7, 0)))
    ((sql, args),) = conn.executed
    assert "INSERT INTO planner_review" in sql and "ON CONFLICT (review_date) WHERE kind = 'daily' DO NOTHING" in sql
    assert args[1] == date(2026, 11, 16)


def test_an_existing_daily_row_is_looked_up_and_no_insert_is_tried():
    conn = Conn(fetchval=[1])
    asyncio.run(heartbeat._ensure_daily_row(conn, local(7, 1)))
    assert conn.executed == []


def _deliver(monkeypatch, status, hermes_run_id, attempts=0):
    conn = Conn(
        fetch=[[{"run_id": RUN_ID, "kind": "daily", "review_date": date(2026, 11, 16), "attempts": attempts}]],
        fetchval=[attempts + 1],  # the claim
    )

    async def context(_conn, review_date):
        assert review_date == date(2026, 11, 16)
        return {}

    posted = []
    monkeypatch.setattr(heartbeat, "gather_review_context", context)
    monkeypatch.setattr(heartbeat, "build_review_prompt", lambda **kw: f"review {kw['run_id']}")
    monkeypatch.setattr(
        heartbeat, "_post_review", lambda run_id, kind, message: posted.append(message) or (status, hermes_run_id)
    )
    asyncio.run(heartbeat._deliver_due(Pool(conn)))
    assert posted == [f"review {RUN_ID}"]
    assert any(sql.startswith("UPDATE planner_review SET attempts = attempts + 1") for sql in conn.fetched)
    return conn.executed


def test_an_attempt_another_pass_claimed_is_not_posted(monkeypatch):
    conn = Conn(
        fetch=[[{"run_id": RUN_ID, "kind": "daily", "review_date": date(2026, 11, 16), "attempts": 0}]],
        fetchval=[None],
    )
    posted = []
    monkeypatch.setattr(heartbeat, "_post_review", lambda *a: posted.append(a) or (202, "run_abc"))
    asyncio.run(heartbeat._deliver_due(Pool(conn)))
    assert posted == [] and conn.executed == []


def test_an_accepted_delivery_records_the_hermes_run(monkeypatch):
    ((sql, args),) = _deliver(monkeypatch, 202, "run_abc")
    assert "SET status = 'delivered'" in sql
    assert args == (RUN_ID, 1, "run_abc", 202)


def test_a_rejected_delivery_retries_then_fails_with_a_fixed_class(monkeypatch):
    ((sql, args),) = _deliver(monkeypatch, 503, None)
    assert args[:4] == (RUN_ID, 1, 503, "gateway_rejected") and args[4] is False
    ((sql, args),) = _deliver(monkeypatch, 0, None)
    assert args[3] == "gateway_unreachable"
    ((sql, args),) = _deliver(monkeypatch, 0, None, attempts=heartbeat.REVIEW_MAX_ATTEMPTS - 1)
    assert args[3] == "attempts_exhausted" and args[4] is True


def test_a_run_that_ended_without_review_write_fails_and_usage_is_kept(monkeypatch):
    delivered = datetime.now(DENVER) - timedelta(minutes=5)
    rows = [
        {"run_id": RUN_ID, "hermes_run_id": "run_abc", "status": "delivered", "delivered_at": delivered},
    ]
    conn = Conn(fetch=[[], rows])  # nothing past the deadline, then the poll window
    usage = {"input_tokens": 9000, "output_tokens": 800, "total_tokens": 9800}
    monkeypatch.setattr(heartbeat, "_fetch_hermes_run_status", lambda run_id: {"status": "completed", "usage": usage})
    asyncio.run(heartbeat._poll_runs(Pool(conn)))
    ((sql, args),) = conn.executed
    assert "run_finished_at = now()" in sql
    assert "status = CASE WHEN status = 'delivered' THEN 'failed' ELSE status END" in sql
    assert args == (RUN_ID, 9000, 800, 9800, "completed_without_review")


def test_the_deadline_fails_a_delivered_run_with_no_poll_window(monkeypatch):
    conn = Conn(fetch=[[{"run_id": RUN_ID}], []])
    monkeypatch.setattr(heartbeat, "_fetch_hermes_run_status", lambda run_id: {"status": "running"})
    asyncio.run(heartbeat._poll_runs(Pool(conn)))
    deadline = conn.fetched[0]
    assert "SET status = 'failed', failure = 'hermes_run_failed'" in deadline
    assert "WHERE status = 'delivered' AND delivered_at < now()" in deadline and "2 hours" not in deadline
    assert conn.executed == []


def test_the_missed_alert_waits_for_ten_and_a_written_review_resolves_it():
    missing = Conn(fetchrow=None)
    asyncio.run(heartbeat._daily_review_alert(missing, local(9, 59)))
    assert missing.executed == []
    asyncio.run(heartbeat._daily_review_alert(missing, local(10, 0)))
    ((sql, args),) = missing.executed
    assert "INSERT INTO alert_log" in sql and args[0] == "daily_review_missed" and args[3] == "system.daily_review"

    written = Conn(fetchrow={"status": "written", "attempts": 1, "failure": None})
    asyncio.run(heartbeat._daily_review_alert(written, local(10, 30)))
    ((sql, args),) = written.executed
    assert "UPDATE alert_log" in sql and "disposition = 'resolved'" in sql and args == ("system.daily_review",)


def test_a_review_requested_late_gets_its_hour_before_it_counts_as_missed():
    """Release 3 review PLANNER-02: after a late start the row is requested past 10:00; no alert while it is in flight."""
    in_flight = Conn(
        fetchrow={"status": "requested", "attempts": 0, "failure": None, "in_flight": True}, fetchval=[None]
    )
    asyncio.run(heartbeat._daily_review_alert(in_flight, local(10, 5)))
    assert in_flight.executed == []
    stale = Conn(fetchrow={"status": "delivered", "attempts": 1, "failure": None, "in_flight": False}, fetchval=[None])
    asyncio.run(heartbeat._daily_review_alert(stale, local(11, 10)))
    ((sql, args),) = stale.executed
    assert "INSERT INTO alert_log" in sql and args[0] == "daily_review_missed"


def test_a_written_manual_review_of_the_day_resolves_a_failed_daily_one():
    conn = Conn(fetchrow={"status": "failed", "attempts": 6, "failure": "attempts_exhausted"}, fetchval=[1])
    asyncio.run(heartbeat._daily_review_alert(conn, local(11, 0)))
    ((sql, args),) = conn.executed
    assert "UPDATE alert_log" in sql and "disposition = 'resolved'" in sql


def test_the_missed_alert_payload_is_a_valid_envelope_with_no_free_text_failure():
    payload = heartbeat.daily_review_missed_alert(
        date(2026, 11, 16), {"status": "failed", "attempts": 6, "failure": "attempts_exhausted"}
    )
    env = AlertEnvelope.model_validate(payload)
    assert env.alert_type == "daily_review_missed"
    assert env.details == {
        "review_date": "2026-11-16",
        "status": "failed",
        "attempts": 6,
        "failure": "attempts_exhausted",
    }


def _input(**context) -> dict[str, str]:
    """The rendered input by heading."""
    sections = review_prompt.render_context(context).split("## ")[1:]
    return {heading: text.strip() for heading, text in (section.split("\n", 1) for section in sections)}


def _alert(**changes) -> dict:
    """One row of the open-alerts query."""
    return {
        "alert_type": "house_cold",
        "severity": "warning",
        "subject": "climate.house",
        "message": "Cold",
        "acknowledged": False,
        "days": 0,
        "times": None,
        "first_day": date(2026, 11, 17),
        "days_of_7": 1,
    } | changes


def _line(**changes) -> dict:
    """One row of the watering lines."""
    return {
        "line_id": "L01",
        "name": "Drip",
        "scheduled": True,
        "last_water": date(2026, 11, 17),
        "dry_days": 35,
        "misses": 20,
        "why": "L04 held the water",
    } | changes


def test_each_open_item_carries_the_age_the_review_copies():
    text = _input(
        open=[
            _alert(subject="deploy", severity="info", days=1),
            _alert(subject="climate.temp_intake", times=51, first_day=date(2026, 10, 24), days_of_7=7),
            _alert(days=3, days_of_7=4, acknowledged=True),
            _alert(alert_type="irrigation_fault", severity="critical", subject="irrigation.L01", days=2),
            # Raised again yesterday, but the line has been without water for 35 days.
            _alert(alert_type="irrigation_run_missed", severity="critical", subject="irrigation.L01", days=1),
            _alert(alert_type="reservoir_out_of_range", subject="device.hydro_probe"),
        ],
        lines=[_line()],
        reservoir={"range": "pH 5.5 to 6.5", "last_day": date(2026, 11, 25), "days": 27},
    )["Open items"]
    items, information = text.split("\n\nFor information only, not an open item:\n\n")
    assert items.splitlines()[2:] == [
        "|critical|irrigation.L01|35 days without water|1 of the last 7 days|no|Cold|",
        "|critical|irrigation.L01|2 days|1 of the last 7 days|no|Cold|",
        "|warning|device.hydro_probe|27 days out of range|1 of the last 7 days|no|Cold|",
        "|warning|climate.house|3 days|4 of the last 7 days|yes|Cold|",
        "|warning|climate.temp_intake|since today|51 times since 2026-10-24|no|Cold|",
    ]
    assert information.splitlines()[2:] == ["|info|deploy|1 day|1 of the last 7 days|no|Cold|"]


def test_with_nothing_open_the_whole_first_paragraph_is_nothing_needs_you():
    assert _input(open=[])["Open items"] == "Nothing is open."
    assert _input(open=[_alert(severity="info")])["Open items"].startswith("Nothing is open.\n\nFor information only")
    prompt = review_prompt.build_review_prompt(
        run_id=RUN_ID, kind="daily", review_date=date(2026, 11, 16), context={"open": []}
    )
    assert 'When nothing is open, the whole first paragraph is "Nothing needs you."' in prompt


def test_a_failed_alert_read_is_not_taken_for_nothing_open():
    class Failing(Conn):
        async def fetch(self, sql, *args):
            if "FROM alert_log" in sql:
                raise heartbeat.asyncpg.PostgresError
            return await super().fetch(sql, *args)

    conn = Failing(fetchrow={"last_day": None, "days": None})
    context = asyncio.run(heartbeat.gather_review_context(conn, date(2026, 11, 16)))
    assert _input(**context)["Open items"] == "Not available. Take them from the alerts tool."


def test_each_watering_line_shows_its_last_water_and_what_held_its_run():
    lines = [_line(), _line(line_id="L02", scheduled=False, last_water=None, dry_days=None, misses=0, why=None)]
    assert _input(lines=lines)["Watering lines"].splitlines()[2:] == [
        "|L01 Drip|2026-11-17|35|20|L04 held the water|",
        "|L02 Drip, no schedule|never|-|0|-|",
    ]


def test_a_wall_schedule_that_has_not_matched_the_need_for_two_weeks_gets_one_line():
    text = _input(lines=[_line()], watering_need=(2, 4))["Watering lines"]
    assert "for two weeks: 2 a week needed, 4 scheduled" in text.splitlines()[-1]
    assert "needed" not in _input(lines=[_line()], watering_need=None)["Watering lines"]


def test_the_review_goes_on_without_the_watering_need(monkeypatch):
    async def difference(conn):
        return SimpleNamespace(runs_needed=2, runs_scheduled=4)

    async def refused(conn):
        raise heartbeat.asyncpg.PostgresError

    conn = Conn(fetchrow={"last_day": None, "days": None})
    for read, expected in ((difference, (2, 4)), (refused, None)):
        monkeypatch.setattr(heartbeat, "lasting_difference", read)
        context = asyncio.run(heartbeat.gather_review_context(conn, date(2026, 11, 16)))
        assert context.get("watering_need") == expected


def test_the_day_stands_beside_the_means_of_the_days_before_and_of_the_reference_period():
    record = [
        {"date": date(2026, 11, 17), "complete": False, "outdoor_f": 40.0, "heat2_run_h": 2.0, "night_dried_out": True},
        {"date": date(2026, 11, 16), "complete": True, "outdoor_f": 30.0, "heat2_run_h": 4.0, "night_dried_out": True},
        {"date": date(2026, 11, 15), "complete": True, "outdoor_f": None, "heat2_run_h": 5.0, "night_dried_out": True},
    ]
    record[1] |= {"kwh_metered_24h": 27.4, "meter_coverage_pct": 99.3}
    text = _input(record=record, reference=[{"outdoor_f": 44.0, "heat2_run_h": 6.5}])["The daily record (newest first)"]
    head, _rule, *rows = (line.strip("|").split("|") for line in text.splitlines())
    assert rows[1][head.index("kwh_metered_24h") :][:2] == ["27.4", "99.3"]  # the electricity with its coverage
    columns = [head.index(name) for name in ("date", "outdoor_f", "heat2_run_h", "night_dried_out")]
    assert [[row[column] for column in columns] for row in rows] == [
        ["2026-11-17 so far", "40", "2", "True"],
        ["2026-11-16", "30", "4", "True"],
        ["2026-11-15", "-", "5", "True"],
        ["mean of the 2 days before", "30", "4.5", "-"],
        ["reference: mean of the 1 days from {} to {}".format(*review_prompt.REFERENCE_PERIOD), "44", "6.5", "-"],
    ]


def test_a_reference_period_in_progress_ends_with_the_reviewed_day():
    asked = []

    class Asked(Conn):
        async def fetch(self, sql, *args):
            if "v_daily_record" in sql:
                asked.append(args)
            return []

    first = review_prompt.REFERENCE_PERIOD[0]
    conn = Asked(fetchrow={"last_day": None, "days": None})
    asyncio.run(heartbeat.gather_review_context(conn, first + timedelta(days=2)))
    assert asked[1] == (first, first + timedelta(days=2))


def test_the_reviewer_sees_its_earlier_proposals_beside_the_band_in_force():
    heading = "Your earlier band proposals (newest first)"

    class Stored(Conn):
        async def fetch(self, sql, *args):
            if "band_proposal" in sql:
                assert args == (date(2026, 12, 15),)
                return [{"review_date": date(2026, 12, 6), "anchors": '{"band_temp_low_sm": 69.8}'}]
            return []

    conn = Stored(fetchrow={"last_day": None, "days": None})
    context = asyncio.run(heartbeat.gather_review_context(conn, date(2026, 12, 15)))
    context["band"] = {"band_temp_low_sm": 71.8, "band_vpd_high_sm": 1.49}
    assert _input(**context)[heading].splitlines()[2:] == ["|2026-12-06|no|band_temp_low_sm 69.8 (now 71.8)|"]

    applied = {"day": date(2026, 11, 19), "anchors": {"band_vpd_high_sm": 1.49}}
    assert _input(band=context["band"], proposals=[applied])[heading].splitlines()[2:] == [
        "|2026-11-19|yes|band_vpd_high_sm 1.49 (now 1.49)|"
    ]
    applied["anchors"]["band_temp_target_sm"] = 80.5  # a value that the band read does not hold
    assert _input(band=context["band"], proposals=[applied])[heading].splitlines()[2:] == [
        "|2026-11-19|-|band_vpd_high_sm 1.49 (now 1.49), band_temp_target_sm 80.5|"
    ]
    assert _input(proposals=[applied])[heading].splitlines()[2].split("|")[2] == "-"  # the band could not be read
    assert _input(proposals=[])[heading] == "None."
    assert _input()[heading] == "Not available."


def test_the_drying_minutes_have_one_total_and_leave_the_runtime_to_the_record():
    text = _input(drying={"furnace": 353.0, "none": 15.0, "cost": 39.0})[
        "The law's drying record (minutes with drying wanted)"
    ]
    table, note = text.split("\n\n")
    assert table.splitlines()[2:] == [
        "|wanted in all|407|",
        "|allowed|15|",
        "|refused: furnace|353|",
        "|refused: cost|39|",
    ]
    assert note.startswith("How long drying ran is drying_h in the daily record")
    assert _input(drying={})["The law's drying record (minutes with drying wanted)"] == "Drying was not wanted."


def test_the_defaults_of_a_failed_band_read_are_not_shown_as_the_band_in_force(monkeypatch):
    from tasks import band_anchors

    def shown(origin):
        async def read(conn):
            return {"band_temp_low_sm": 71.8}, origin

        monkeypatch.setattr(band_anchors, "crop_band_anchor_values", read)
        conn = Conn(fetchrow={"last_day": None, "days": None})
        return asyncio.run(heartbeat.gather_review_context(conn, date(2026, 12, 15))).get("band")

    assert shown(band_anchors.ANCHOR_ORIGIN_DB) == {"band_temp_low_sm": 71.8}
    assert shown(band_anchors.ANCHOR_ORIGIN_TABLE_ERROR) is None
    assert shown(band_anchors.ANCHOR_ORIGIN_TABLE_ABSENT) is None
