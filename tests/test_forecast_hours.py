"""Forecast hours across a clock change. Open-Meteo labels every hour of an answer with one offset, the one in force when
it was made; the stored hours must follow that offset and not Denver's wall clock."""

import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))

from tasks import forecast  # noqa: E402


def _answer(monkeypatch, first: str, offset_s: int | None, hours: int = 48) -> list[dict] | None:
    start = datetime.fromisoformat(first)
    times = [(start + timedelta(hours=n)).isoformat(timespec="minutes") for n in range(hours)]
    body = {"hourly": {"time": times, "temperature_2m": [float(n) for n in range(hours)]}}
    if offset_s is not None:
        body["utc_offset_seconds"] = offset_s
    monkeypatch.setattr(forecast.urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(json.dumps(body).encode()))
    return forecast._fetch_forecast()


@pytest.mark.parametrize(
    ("first", "offset_s", "first_utc"),
    [
        ("2026-10-31T12:00", -6 * 3600, datetime(2026, 10, 31, 18, tzinfo=UTC)),  # made in summer time, across its end
        ("2027-03-13T12:00", -7 * 3600, datetime(2027, 3, 13, 19, tzinfo=UTC)),  # made in winter time, across its end
        ("2026-12-24T00:00", -7 * 3600, datetime(2026, 12, 24, 7, tzinfo=UTC)),
    ],
)
def test_hours_follow_the_offset_of_the_answer(monkeypatch, first, offset_s, first_utc):
    rows = _answer(monkeypatch, first, offset_s)
    assert [row["ts"] for row in rows] == [first_utc + timedelta(hours=n) for n in range(48)]
    assert [row["temp_f"] for row in rows] == [float(n) for n in range(48)]


def test_an_answer_without_its_offset_counts_as_a_failed_fetch(monkeypatch):
    assert _answer(monkeypatch, "2026-12-24T00:00", None) is None
