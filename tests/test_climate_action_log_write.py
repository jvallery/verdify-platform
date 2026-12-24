"""The ingestor writes one climate_action_log row for each tick, with one statement through the write view.

Proved against the ingestor's real write_climate_action_log on a scripted connection.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

_INGESTOR_PATH = str(Path(__file__).resolve().parents[1] / "ingestor")
if _INGESTOR_PATH not in sys.path:
    sys.path.insert(0, _INGESTOR_PATH)
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# ingestor.py builds its DSN from env at import; harmless stubs for CI.
for _key, _value in (
    ("DB_USER", "test"),
    ("DB_PASSWORD", "test"),
    ("DB_HOST", "localhost"),
    ("DB_PORT", "5432"),
    ("DB_NAME", "test"),
):
    os.environ.setdefault(_key, _value)

from scripted_db import FakeConn, FakePool  # noqa: E402

import ingestor  # noqa: E402
from verdify_schemas import ClimateActionLogRow  # noqa: E402


@pytest.fixture(autouse=True)
def _tick_state():
    saved = dict(ingestor.state.system)
    ingestor.state.system.update({"climate_action": "IDLE", "climate_priority_axis": "temp"})
    yield
    ingestor.state.system.clear()
    ingestor.state.system.update(saved)


def test_a_tick_writes_one_row_with_one_statement_through_the_write_view():
    conn = FakeConn([])
    ts = datetime.now(UTC)
    assert asyncio.run(ingestor.write_climate_action_log(FakePool(conn), ts)) is True
    [(kind, sql, args)] = conn.calls
    assert kind == "execute"
    assert "INSERT INTO v_runtime_climate_action_log_write (" in sql and "INSERT INTO climate_action_log" not in sql
    assert args[:4] == (ingestor.GREENHOUSE_ID, ts, "IDLE", "temp")
    # Every argument has its placeholder, and every placeholder its argument.
    assert {int(number) for number in re.findall(r"\$(\d+)", sql)} == set(range(1, len(args) + 1))


def test_every_column_of_the_row_gets_one_value():
    columns, values = re.search(
        r"_write \((.+?)\)\s+SELECT\s+(.+)\s+FROM band\b", ingestor._CLIMATE_ACTION_LOG_INSERT, re.S
    ).groups()
    assert [name.strip() for name in columns.split(",")] == list(ClimateActionLogRow.model_fields)
    while "(" in values:
        values = re.sub(r"\([^()]*\)", "", values)  # a comma inside parentheses separates no value
    assert len(values.split(",")) == len(ClimateActionLogRow.model_fields)


def test_the_statement_reads_the_climate_and_the_band_only():
    # No plan applies since climate refactor 4.2, so setpoint_plan is not read (#1734 C-7).
    sources = re.findall(r"\b(?:FROM|JOIN)\s+([a-z_.]+)", ingestor._CLIMATE_ACTION_LOG_INSERT)
    assert set(sources) == {"climate", "latest_climate", "fn_band_setpoints", "band"}


def test_af2a_the_action_log_band_edges_come_from_the_band_source():
    """RULINGS AF2(a): the four edges come from fn_band_setpoints."""
    band = ingestor._CLIMATE_ACTION_LOG_INSERT.split("band AS (", 1)[1].split("INSERT INTO", 1)[0]
    for edge, column in (
        ("temp_low", "temp_low_f"),
        ("temp_high", "temp_high_f"),
        ("vpd_low", "vpd_low_kpa"),
        ("vpd_high", "vpd_high_kpa"),
    ):
        assert f"bs.{edge}" in band and column in band
    assert "FROM fn_band_setpoints(" in band
