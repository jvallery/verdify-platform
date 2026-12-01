"""The hourly forecast fetch retries a failure every 45 s nine times, then once 15 minutes later, then gives up until
the next run. Every retry waits past the 30 s DNS caches of the relay and the cluster resolver, so it reads a fresh
answer of Open-Meteo's DNS instead of the address that just failed."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestor"))

from tasks import forecast  # noqa: E402

DNS_CACHE_S = 30.0
FETCH_TIMEOUT_S = 30.0
TASK_TIMEOUT_S = 2100.0


def test_forecast_fetch_retries_on_the_bounded_schedule_and_stops():
    calls: list[int] = []
    waits: list[float] = []

    def failing_fetch():
        calls.append(1)
        return None

    async def fake_sleep(delay):
        waits.append(delay)

    assert asyncio.run(forecast._fetch_forecast_with_retry(failing_fetch, fake_sleep)) is None
    assert len(calls) == 11
    assert waits == [45.0] * 9 + [900.0]
    assert all(w > DNS_CACHE_S for w in waits)
    # Worst case: every attempt runs to its timeout. It still ends inside the task timeout and the hourly cadence.
    assert sum(waits) + len(calls) * FETCH_TIMEOUT_S < TASK_TIMEOUT_S < 3600.0

    results = iter([None, None, [{"ts": "2026-11-16T00:00"}]])
    calls.clear()
    waits.clear()

    def flaky_fetch():
        calls.append(1)
        return next(results)

    assert asyncio.run(forecast._fetch_forecast_with_retry(flaky_fetch, fake_sleep)) == [{"ts": "2026-11-16T00:00"}]
    assert len(calls) == 3
    assert waits == [45.0, 45.0]
