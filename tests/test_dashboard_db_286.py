"""The two lighting policies ignore rows that a person set by hand, and the minutes policy runs without jit.

A confirmed manual row is an override with its own end. It must not go on moving the policy after its release. A row
of any other source still decides.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

OWNER = "verdify"
P_TS = datetime(2026, 11, 2, 18, 0, tzinfo=UTC)
CIRCUIT = "public.fn_lighting_circuit_policy(timestamptz,text)"
MINUTES = "public.fn_lighting_minutes_policy(timestamptz,text)"
# Every parameter either function reads from setpoint_changes.
LEGACY = {
    "gl_dli_target": 13.0,
    "gl_sunrise_hour": 6.0,
    "gl_sunset_hour": 19.0,
    "gl_lux_threshold": 41000.0,
    "gl_lux_hysteresis": 7000.0,
    "sw_gl_auto_mode": 1.0,
}
CIRCUIT_VALUES = {
    "main": {"dli_target": 12.0, "target_light_minutes": 720.0, "sunrise_hour": 6.0, "sunset_hour": 18.0},
    "grow": {"dli_target": 22.0, "target_light_minutes": 960.0, "sunrise_hour": 6.0, "sunset_hour": 22.0},
}
POLICY = {
    **LEGACY,
    **{
        f"gl_{key}_{name}": value
        for key, values in CIRCUIT_VALUES.items()
        for name, value in {
            **values,
            "lux_threshold": 40000.0,
            "lux_hysteresis": 8000.0,
            "min_on_s": 120.0,
            "min_off_s": 60.0,
        }.items()
    },
    "sw_gl_main_auto_mode": 1.0,
    "sw_gl_grow_auto_mode": 1.0,
}
# A person's values: every one differs from the policy's, gl_main_dli_target 14 among them.
MANUAL = {
    param: (1.0 - value if param.startswith("sw_") else 14.0 if param == "gl_main_dli_target" else value + 1.0)
    for param, value in POLICY.items()
}


@pytest.fixture(scope="module")
def dsn(campaign_dsn):
    return campaign_dsn


async def insert_rows(conn: asyncpg.Connection, values: dict[str, float], source: str, at: datetime) -> None:
    """Confirmed setpoint_changes rows, as a delivered push leaves them."""
    await conn.executemany(
        """INSERT INTO public.setpoint_changes (ts, parameter, value, source, greenhouse_id, confirmed_at, delivery_status)
           VALUES ($1, $2, $3, $4, 'vallery', $5, 'confirmed')""",
        [(at, param, value, source, at + timedelta(seconds=30)) for param, value in values.items()],
    )


async def outputs(conn: asyncpg.Connection) -> dict[str, list[dict]]:
    result = {}
    for name in ("fn_lighting_circuit_policy", "fn_lighting_minutes_policy"):
        rows = await conn.fetch(
            f"SELECT to_jsonb(t)::text AS row FROM public.{name}($1, 'vallery') t ORDER BY t.light_key", P_TS
        )
        result[name] = [json.loads(row["row"]) for row in rows]
    return result


def test_manual_rows_stop_moving_either_lighting_policy_and_jit_stays_off(dsn):
    async def check():
        owner = await asyncpg.connect(dsn, user=OWNER)
        try:
            await owner.execute("INSERT INTO public.greenhouses (id, name) VALUES ('vallery', 'Vallery')")
            # The dispatcher's own confirmed pushes of the policy (source band), as production has.
            await insert_rows(owner, POLICY, "band", P_TS - timedelta(hours=3))
            before = await outputs(owner)
            assert len(before["fn_lighting_circuit_policy"]) == len(before["fn_lighting_minutes_policy"]) == 2
            main = next(row for row in before["fn_lighting_circuit_policy"] if row["light_key"] == "main")
            assert main["dli_target"] == POLICY["gl_main_dli_target"]

            # The same values from a plan move both policies, so only their source can make them count for nothing.
            transaction = owner.transaction()
            await transaction.start()
            await insert_rows(owner, MANUAL, "plan", P_TS - timedelta(hours=1))
            moved = await outputs(owner)
            await transaction.rollback()
            for name in before:
                assert moved[name] != before[name], name
            main = next(row for row in moved["fn_lighting_circuit_policy"] if row["light_key"] == "main")
            assert main["dli_target"] == 14.0

            await insert_rows(owner, MANUAL, "manual", P_TS - timedelta(hours=1))
            assert await outputs(owner) == before

            # Only manual rows are ignored: a newer plan row still overrides.
            await insert_rows(owner, {"gl_main_dli_target": 16.0}, "plan", P_TS - timedelta(minutes=30))
            after_plan = await outputs(owner)
            main = next(row for row in after_plan["fn_lighting_circuit_policy"] if row["light_key"] == "main")
            minutes = next(row for row in after_plan["fn_lighting_minutes_policy"] if row["light_key"] == "main")
            assert main["dli_target"] == minutes["legacy_dli_target"] == 16.0

            for function, config in ((MINUTES, ["jit=off"]), (CIRCUIT, None)):
                assert config == await owner.fetchval(
                    "SELECT proconfig FROM pg_catalog.pg_proc WHERE oid = $1::regprocedure", function
                )
        finally:
            await owner.close()

    asyncio.run(check())
