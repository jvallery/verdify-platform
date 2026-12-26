"""The daily scorecard gives the stored compliance of a day: zero stays zero and a missing value stays missing.

It runs on production's schema with made-up days and reads as the MCP server's login.
"""

import asyncio

import asyncpg
import campaign_schema

from verdify_schemas.mcp_responses import ScorecardResponse

DAYS = """
INSERT INTO daily_summary (date, compliance_pct, temp_compliance_pct, vpd_compliance_pct, stress_hours_heat,
    stress_hours_cold, stress_hours_vpd_high, stress_hours_vpd_low)
VALUES ('2026-09-04', 6.1, 34.3, 30.8, 4, 0, 5, 0),
       ('2026-09-03', 10, 20, 30, 2, 0, 3, 0),
       ('2026-09-02', 0, 0, 0, 1, 0, 1, 0),
       ('2026-09-01', NULL, NULL, NULL, NULL, NULL, NULL, NULL);
"""


def test_the_scorecard_is_the_stored_day(campaign_dsn):
    async def run():
        owner = await asyncpg.connect(campaign_dsn, user=campaign_schema.OWNER)
        mcp = await asyncpg.connect(campaign_dsn, user="verdify_mcp_runtime_login")
        try:
            await owner.execute("INSERT INTO greenhouses (id, name) VALUES ('vallery', 'Test') ON CONFLICT DO NOTHING")
            await owner.execute(DAYS)
            await owner.execute("REFRESH MATERIALIZED VIEW mv_daily_kpi")

            async def card(day):
                rows = await mcp.fetch(f"SELECT metric, value FROM fn_planner_scorecard('{day}')")
                assert rows and {row["metric"] for row in rows} <= ScorecardResponse.metric_names()
                assert len(rows) == len({row["metric"] for row in rows})
                return {row["metric"]: row["value"] and float(row["value"]) for row in rows}

            newest = await card("2026-09-04")
            assert newest["scorecard_contract_version"] == 3
            # The served band only: no price is in the score.
            assert newest["planner_score"] == newest["compliance_pct"] == 6.1
            assert newest["planner_score_resource_weight_pct"] == newest["resource_terms_available"] == 0
            assert (newest["temp_compliance_pct"], newest["vpd_compliance_pct"]) == (34.3, 30.8)
            assert newest["total_stress_h"] == 9
            assert newest["7d_avg_compliance"] == 5  # 10 and 0 count, the day without a value does not
            assert (await card("2026-09-02"))["compliance_pct"] == 0
            missing = await card("2026-09-01")
            assert missing["compliance_pct"] is None and missing["total_stress_h"] is None
        finally:
            await mcp.close()
            await owner.close()

    asyncio.run(run())
