"""daily_summary cycles and day boundaries follow the America/Denver greenhouse day.

The database and the ingestor container both run on UTC. Before this fix the firmware-counter
snapshot fired at 00:05 UTC (17:05 MST) and stamped the UTC date, so a local day's partial counters
landed on the next day's row; grow_light_daily's CURRENT_DATE - 1 named the local day still in
progress between 17:00 and 24:00 MST; and daily_summary_live never rewrote the fan, heat, fog, vent
and grow-light cycles, so those wrong values stood (2026-11-14: cycles_heat1 17 stored, 40 in
v_equipment_runtime_daily).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY = (ROOT / "ingestor" / "tasks" / "daily.py").read_text()
INGESTOR = (ROOT / "ingestor" / "ingestor.py").read_text()


def _block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i : src.index(end, i)]


def test_live_refresh_rewrites_every_transition_cycle_column():
    block = _block(DAILY, "async def _refresh_daily_summary_for_date", "async def daily_summary_live")
    for col in (
        "cycles_fan1",
        "cycles_fan2",
        "cycles_heat1",
        "cycles_heat2",
        "cycles_fog",
        "cycles_vent",
        "cycles_grow_light",
    ):
        assert re.search(rf"\b{col}=\$\d+", block), f"daily_summary_live does not write {col}"
    for eq in ("fan1", "fan2", "heat1", "heat2", "fog", "vent"):
        assert f'cycles.get("{eq}")' in block, f"{eq} cycles must come from the transition view, NULL when absent"


# The columns whose value is not read from the row of the same name.
CALCULATED = {
    "date": "target_day",
    "runtime_grow_light_min": "gl_min",
    "kwh_estimated": "kwh",
    "therms_estimated": "therms",
    "cost_electric": "None",
    "cost_gas": "cg",
    "cost_water": "None",
    "cost_total": "None",
    "water_used_gal": "water_gal",
    "mister_water_gal": "mister_water_gal",
    "min_dp_margin_f": "min_margin_f",
    "dp_risk_hours": "risk_hours",
    "cycles_grow_light": "grow_light_main",
}


def test_live_refresh_writes_each_value_to_its_own_column():
    """The update numbers its values by hand, so taking one out must not move the others (#2365)."""
    refresh = next(n for n in ast.parse(DAILY).body if getattr(n, "name", "") == "_refresh_daily_summary_for_date")
    calls = [node.args for node in ast.walk(refresh) if isinstance(node, ast.Call) and node.args]
    sql, *values = next(args for args in calls if "temp_min=$2" in str(getattr(args[0], "value", "")))
    columns = re.findall(r"(\w+) ?= ?\$(\d+)", sql.value)
    assert sorted(int(number) for _, number in columns) == list(range(1, len(values) + 1))
    source = {"runtime": "rt.get", "cycles": "cycles.get"}
    for column, number in columns:
        value = ast.unparse(values[int(number) - 1])
        if column in CALCULATED:
            assert re.search(rf"\b{CALCULATED[column]}\b", value), (column, value)
            continue
        kind, _, name = column.partition("_")
        read = f"{source[kind]}('{re.sub('_(min|h)$', '', name)}'" if kind in source else f"climate['{column}']"
        assert value.startswith(read), (column, value)


def test_grow_light_daily_yesterday_is_the_local_day():
    block = _block(DAILY, "async def grow_light_daily", "async def _refresh_daily_summary_for_date")
    assert "CURRENT_DATE - 1" not in block
    assert "(now() AT TIME ZONE 'America/Denver')::date - 1" in block


def test_firmware_snapshot_uses_the_local_clock_before_the_midnight_reset():
    snapshot = _block(INGESTOR, "async def write_daily_summary", "async with pool.acquire() as conn:")
    assert "datetime.now(COUNTER_SOURCE_TIMEZONE).date()" in snapshot
    assert "datetime.now(UTC).date()" not in snapshot
    trigger = _block(INGESTOR, "# Daily summary: snapshot the firmware day counters", "await write_daily_summary(pool)")
    assert "datetime.now(COUNTER_SOURCE_TIMEZONE)" in trigger
    assert "now_mt.hour == 23 and now_mt.minute == 58" in trigger
    assert 'ZoneInfo("America/Denver")' in INGESTOR.split("COUNTER_SOURCE_TIMEZONE =", 1)[1].splitlines()[0]
