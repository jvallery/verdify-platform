"""Private PostgreSQL publication → actual MCP consumer."""

from __future__ import annotations

import ast
import asyncio
import copy
import json
from datetime import datetime
from pathlib import Path

import asyncpg
import pytest
from pydantic import ValidationError
from test_physical_crop_band_evidence import DAY, qualified_row
from test_scorecard_semantics import isolated_pg  # noqa: F401

from verdify_schemas.mcp_responses import ScorecardResponse
from verdify_schemas.physical_crop_band import PhysicalCropBandEvidence

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "db/migrations/274-qualified-physical-crop-band-publication.sql"


def extract(path, name, namespace):
    tree = ast.parse((ROOT / path).read_text())
    node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
    node.decorator_list = []
    node.returns = None
    for arg in node.args.args:
        arg.annotation = None
    if name != "read_physical_crop_band_evidence":
        node.args.defaults = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / path), "exec"), namespace)  # noqa: S102
    return namespace[name]


def qualification(d):
    return {
        "contract": "trusted-owner-physical-qualification-v1",
        "attested_by": "verdify",
        "authenticity_statement": "SYNTHETIC PRIVATE FIXTURE ONLY: never production physical evidence.",
        "artifact_sha256": "f" * 64,
        "input_hashes": {
            k: d[k]
            for k in ("target_manifest_sha256", "panel_manifest_sha256", "input_sha256", "calculation_source_sha256")
        },
    }


def test_private_sql_actual_transport_to_the_planner(isolated_pg):  # noqa: F811
    query = isolated_pg
    query(
        "CREATE ROLE verdify LOGIN; CREATE ROLE verdify_api_runtime; CREATE ROLE verdify_mcp_runtime; "
        "CREATE ROLE verdify_api_runtime_login LOGIN IN ROLE verdify_api_runtime; "
        "CREATE ROLE verdify_mcp_runtime_login LOGIN IN ROLE verdify_mcp_runtime; "
        "CREATE ROLE unauthorized LOGIN; GRANT CREATE ON SCHEMA public TO verdify;"
    )
    sql = MIGRATION.read_text().split("END $preflight$;", 1)[1].split("DO $postflight$", 1)[0]
    query("SET ROLE verdify; " + sql + " RESET ROLE;")
    host = query("SHOW unix_socket_directories").strip()
    port = int(query("SHOW port"))
    diagnostic = qualified_row()["diagnostic"]

    async def run():
        owner = await asyncpg.connect(user="verdify", database="postgres", host=host, port=port)
        await owner.execute(
            "CREATE FUNCTION public.fn_planner_scorecard(date) RETURNS TABLE(metric text,value numeric) LANGUAGE sql AS $$ SELECT * FROM (VALUES ('scorecard_contract_version',3.0),('compliance_pct',6.1),('planner_score',6.1)) x $$"
        )
        for user in ("verdify_api_runtime_login", "verdify_mcp_runtime_login", "unauthorized"):
            conn = await asyncpg.connect(user=user, database="postgres", host=host, port=port)
            for command in (
                "SELECT * FROM public.physical_crop_band_revisions",
                "INSERT INTO public.physical_crop_band_revisions(day,greenhouse_id,diagnostic,qualification) VALUES(current_date,'vallery','{}','{}')",
                "SELECT public.fn_publish_physical_crop_band_evidence('{}','{}')",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(command)
            await conn.close()
        for mutate in ("physical_proof_eligible", "per_probe_freshness_verified", "historical_crop_target_verified"):
            bad = copy.deepcopy(diagnostic)
            bad[mutate] = False
            with pytest.raises(asyncpg.RaiseError):
                await owner.fetchval(
                    "SELECT public.fn_publish_physical_crop_band_evidence($1::jsonb,$2::jsonb)",
                    json.dumps(bad),
                    json.dumps(qualification(bad)),
                )
        bad = copy.deepcopy(diagnostic)
        bad["joint"]["in_band_pct"] = 85.8
        with pytest.raises(asyncpg.RaiseError):
            await owner.fetchval(
                "SELECT public.fn_publish_physical_crop_band_evidence($1::jsonb,$2::jsonb)",
                json.dumps(bad),
                json.dumps(qualification(bad)),
            )
        second = copy.deepcopy(diagnostic)
        second["target_version"] += "-reviewed-v2"
        for d in (diagnostic, second):
            await owner.fetchval(
                "SELECT public.fn_publish_physical_crop_band_evidence($1::jsonb,$2::jsonb)",
                json.dumps(d),
                json.dumps(qualification(d)),
            )
        assert await owner.fetchval("SELECT count(*) FROM public.physical_crop_band_revisions") == 2
        assert (
            await owner.fetchval(
                "SELECT diagnostic->>'target_version' FROM public.physical_crop_band_revisions WHERE revision_id=1"
            )
            == diagnostic["target_version"]
        )
        for key in qualification(diagnostic):
            invalid_q = qualification(diagnostic)
            del invalid_q[key]
            with pytest.raises(asyncpg.RaiseError):
                await owner.fetchval(
                    "SELECT public.fn_publish_physical_crop_band_evidence($1::jsonb,$2::jsonb)",
                    json.dumps(diagnostic),
                    json.dumps(invalid_q),
                )
        from datetime import UTC, date, datetime, time
        from zoneinfo import ZoneInfo

        future = copy.deepcopy(diagnostic)
        future["day"] = "2050-09-25"
        future["window_start"] = (
            datetime.combine(date(2050, 9, 25), time(), ZoneInfo("America/Denver")).astimezone(UTC).isoformat()
        )
        future["window_end"] = (
            datetime.combine(date(2050, 9, 26), time(), ZoneInfo("America/Denver")).astimezone(UTC).isoformat()
        )
        with pytest.raises(asyncpg.CheckViolationError):
            await owner.fetchval(
                "SELECT public.fn_publish_physical_crop_band_evidence($1::jsonb,$2::jsonb)",
                json.dumps(future),
                json.dumps(qualification(future)),
            )

        with pytest.raises(asyncpg.RaiseError):
            await owner.execute("DELETE FROM public.physical_crop_band_revisions")
        with pytest.raises(asyncpg.RaiseError):
            await owner.execute("UPDATE public.physical_crop_band_revisions SET diagnostic='{}'")
        await owner.close()
        conn = await asyncpg.connect(user="verdify_mcp_runtime_login", database="postgres", host=host, port=port)
        ns = {
            "asyncpg": asyncpg,
            "json": json,
            "ValidationError": ValidationError,
            "PhysicalCropBandEvidence": PhysicalCropBandEvidence,
        }
        reader = extract("mcp/server.py", "read_physical_crop_band_evidence", ns)
        physical = await reader(conn, DAY)
        assert physical.availability == "available" and physical.revision_id == 2
        missing = await reader(conn, DAY.replace(day=24))
        assert missing.availability == "unavailable" and missing.diagnostic is None
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM pg_catalog.pg_proc WHERE proname='fn_physical_crop_band_evidence'"
            )
            == 1
        )
        await conn.close()
        return ns

    reader_namespace = asyncio.run(run())

    # The registered MCP tool executes its SQL on an actual private database connection.
    async def scorecard(day):
        async def db():
            return await asyncpg.connect(user="verdify_mcp_runtime_login", database="postgres", host=host, port=port)

        async def route(c, d):
            from verdify_schemas.physical_crop_band import RouteOnlyCropBandEvidence

            return RouteOnlyCropBandEvidence(day=d)

        async def native(c, d):
            from verdify_schemas.fixed_panel_native_route import NativeFixedPanelRouteEvidence

            return NativeFixedPanelRouteEvidence(day=d)

        ns = dict(
            reader_namespace,
            datetime=datetime,
            ScorecardResponse=ScorecardResponse,
            _db=db,
            read_route_only_crop_band_evidence=route,
            read_native_fixed_panel_route_evidence=native,
        )
        from mcp.server.fastmcp import FastMCP

        server = FastMCP("private-physical-fixture")
        server.tool()(extract("mcp/server.py", "scorecard", ns))
        result = await server.call_tool("scorecard", {"target_date": day.isoformat(), "include_realized_dryout": False})
        return json.loads(result[0].text)

    wire = asyncio.run(scorecard(DAY))
    assert wire["planner_score"] == wire["compliance_pct"] == 6.1
    assert wire["physical_crop_band_evidence"]["revision_id"] == 2
    assert wire["physical_crop_band_evidence"]["diagnostic"]["joint"]["in_band_pct"] == pytest.approx(100 * 2 / 96)
    # Iris receives this exact registered scorecard tool JSON.
    import yaml

    hermes = yaml.safe_load((ROOT / "deploy/k8s/components/hermes-iris/hermes-config.yaml").read_text())
    iris = yaml.safe_load(hermes["data"]["config.yaml"])
    assert "scorecard" in iris["mcp_servers"]["verdify_greenhouse"]["tools"]["include"]
