"""Chart facades keep their row contracts, with unavailable solar metadata represented by NULL."""

import os
import subprocess
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml
from test_dashboard_db_role_hooks import maintenance
from test_dashboard_db_settings_reads import scenario

from verdify_services.vpd_envelope import ENVELOPE_RANGE_SQL

asyncpg = pytest.importorskip("asyncpg")
pytestmark = pytest.mark.skipif(
    not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"),
    reason="needs the campaign step's private PostgreSQL",
)
GRAFANA = "verdify_grafana_runtime_login"
MASKED = {
    "climate": {
        "solar_altitude_deg",
        "solar_azimuth_deg",
        "solar_phase",
        "solar_sunrise_min",
        "solar_noon_min",
        "solar_sunset_min",
    },
    "v_climate_merged": {"solar_alt", "solar_az"},
    "v_band_curve": {"solar_phase"},
}
HELPERS = ("fn_solar_altitude", "fn_solar_phase", "fn_solar_sunrise_hour", "fn_solar_sunset_hour")


def test_chart_rows_keep_types_and_values_except_unavailable_fields(campaign_dsn):
    async def body(owner, now):
        at = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
        await owner.execute(
            "INSERT INTO public.climate (ts, greenhouse_id, temp_avg, dew_point, outdoor_temp_f, outdoor_rh_pct, "
            "solar_irradiance_w_m2, solar_altitude_deg, solar_azimuth_deg, solar_phase, solar_sunrise_min, "
            "solar_noon_min, solar_sunset_min) VALUES ($1, 'vallery', 70, 50, 40, 60, 12, -25, 123, 3, 420, 720, 1020)",
            at,
        )
        stored = await owner.fetchrow("SELECT * FROM public.climate WHERE ts=$1", at)
        chart = await asyncpg.connect(campaign_dsn, user=GRAFANA)
        try:
            for view, masked in MASKED.items():
                columns = await owner.fetch(
                    "SELECT a.attname, a.atttypid, a.atttypmod, b.atttypid AS source_type, "
                    "b.atttypmod AS source_mod FROM pg_attribute a JOIN pg_attribute b "
                    "ON b.attrelid=$2::regclass AND b.attname=a.attname "
                    "WHERE a.attrelid=$1::regclass AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum",
                    f"verdify_grafana_runtime.{view}",
                    f"public.{view}",
                )
                assert columns
                assert all(c["atttypid"] == c["source_type"] and c["atttypmod"] == c["source_mod"] for c in columns)
                names = ", ".join('"' + c["attname"] + '"' for c in columns)
                clock = "bucket" if view == "v_climate_merged" else "ts"
                query = f"SELECT {names} FROM {{schema}}.{view} ORDER BY {clock}"
                original = await owner.fetch(query.format(schema="public"))
                projected = await chart.fetch(query.format(schema="verdify_grafana_runtime"))
                assert original and len(projected) == len(original)
                assert any(row[next(iter(masked))] is not None for row in original)
                for before, after in zip(original, projected, strict=True):
                    assert dict(after) == {key: None if key in masked else value for key, value in dict(before).items()}

            rows = await chart.fetch("SELECT * FROM verdify_grafana_runtime.fn_read_v_band_curve()")
            assert rows and all(row["solar_phase"] is None for row in rows)
            original = await owner.fetchrow("SELECT * FROM public.fn_lighting_policy($1, 'vallery')", at)
            projected = await chart.fetchrow(
                "SELECT * FROM verdify_grafana_runtime.fn_lighting_policy($1, 'vallery')", at
            )
            hours = {"sunrise_hour", "natural_sunset_hour", "cutoff_hour"}
            assert all(original[key] is not None for key in hours)
            assert dict(projected) == {key: None if key in hours else value for key, value in dict(original).items()}
            for query in (
                "SELECT solar_altitude_deg FROM public.climate LIMIT 1",
                "SELECT solar_alt FROM public.v_climate_merged LIMIT 1",
                "SELECT solar_phase FROM public.v_band_curve LIMIT 1",
                "SELECT solar_phase FROM public.mv_band_curve LIMIT 1",
                "SELECT * FROM public.fn_lighting_policy(now(), 'vallery')",
                "SELECT * FROM public.fn_realized_solar_night_dryout(CURRENT_DATE, CURRENT_DATE, 'vallery')",
                *(f"SELECT public.{helper}(now())" for helper in HELPERS),
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await chart.fetch(query)
        finally:
            await chart.close()

        # This is the internal consumer's actual query, including its deep-night predicate.
        internal = await asyncpg.connect(campaign_dsn, user="verdify_dashboard_runtime_login")
        try:
            rows = await internal.fetch(ENVELOPE_RANGE_SQL, at, at + timedelta(hours=1), [], "vallery", -18)
            assert len(rows) == 1 and rows[0]["t_in"] == 70
            assert await internal.fetchval("SELECT solar_altitude_deg FROM public.climate WHERE ts=$1", at) == -25
        finally:
            await internal.close()
        assert await owner.fetchrow("SELECT * FROM public.climate WHERE ts=$1", at) == stored

    scenario(campaign_dsn, body)


def test_existing_callers_keep_results_after_explicit_helper_grants(campaign_dsn):
    async def body(owner, _):
        await owner.execute(
            "INSERT INTO public.crop_band_anchors (crop_type, series, anchor, value, greenhouse_id, season, growth_stage) "
            "SELECT 'house', 'temp_low', anchor, value, 'vallery', 'all', 'default' "
            "FROM (VALUES ('sr', 65), ('sm', 70), ('ss', 63), ('mid', 60)) AS a(anchor,value)"
        )
        fixture = Path(__file__).resolve().parents[1] / "db/qualification/351-chart-function-callers.sql"
        await owner.execute(fixture.read_text())
        # A new role cannot call a helper through PUBLIC; the grant rehearsal left no extra right.
        assert not await owner.fetchval(
            "SELECT has_function_privilege($1, 'public.fn_solar_phase(timestamptz)', 'EXECUTE')", GRAFANA
        )

    scenario(campaign_dsn, body)


def test_all_granted_chart_surfaces_with_solar_metadata_are_accounted_for(campaign_dsn):
    async def body(owner, _):
        rows = await owner.fetch(
            "SELECT n.nspname, c.relname, a.attname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid=c.oid WHERE n.nspname NOT LIKE 'pg_%' "
            "AND a.attnum>0 AND NOT a.attisdropped AND has_table_privilege($1,c.oid,'SELECT') "
            "AND a.attname ~ '(solar_alt|solar_az|solar_phase|solar_sunrise|solar_noon|solar_sunset|is_day|day_night)'",
            GRAFANA,
        )
        assert {tuple(row) for row in rows} == {
            ("verdify_grafana_runtime", view, column) for view, columns in MASKED.items() for column in columns
        }
        # Every changed view retains its barrier, owner and read grant.
        for view in MASKED:
            row = await owner.fetchrow(
                "SELECT pg_get_userbyid(relowner) AS owner, reloptions, has_table_privilege($2,oid,'SELECT') AS reads "
                "FROM pg_class WHERE oid=$1::regclass",
                f"verdify_grafana_runtime.{view}",
                GRAFANA,
            )
            assert row["owner"] == "verdify" and row["reads"] and "security_barrier=true" in row["reloptions"]

    scenario(campaign_dsn, body)


def test_maintenance_duties_work_without_unrelated_helper_grants(campaign_dsn):
    async def body(owner, _):
        root = Path(__file__).resolve().parents[1]
        exporter = next(
            doc
            for doc in yaml.safe_load_all((root / "deploy/k8s/base/db-exporter.yaml").read_text())
            if doc["kind"] == "ConfigMap"
        )
        queries = yaml.safe_load(exporter["data"]["queries.yaml"])
        names = ", ".join(f"public.{helper}(timestamptz)" for helper in HELPERS)
        dump_bin = Path(os.environ["SCORECARD_TEST_PG_BIN"]) / "pg_dump"
        parts = urlsplit(campaign_dsn)
        dump_dsn = parts._replace(netloc=f"verdify_db_dump_runtime_login@{parts.hostname}:{parts.port}").geturl()
        try:
            for public_access in (True, False):
                await owner.execute(
                    f"GRANT EXECUTE ON FUNCTION {names} TO PUBLIC"
                    if public_access
                    else f"REVOKE EXECUTE ON FUNCTION {names} FROM PUBLIC"
                )
                assert await owner.fetchval("SELECT " + maintenance.exporter_sql())
                for duty in maintenance.BACKUP_DUTIES:
                    assert await owner.fetchval("SELECT " + maintenance.backup_sql(duty))
                login = await asyncpg.connect(campaign_dsn, user="verdify_db_exporter_runtime_login")
                try:
                    for config in queries.values():
                        await login.fetch(config["query"])
                    for query in ("SELECT * FROM pg_stat_database", "SELECT * FROM pg_stat_bgwriter"):
                        await login.fetch(query)
                finally:
                    await login.close()
                # pg_dump reads catalog definitions, not the solar calculation helpers.
                result = subprocess.run(
                    [str(dump_bin), "--schema-only", "--dbname", dump_dsn], capture_output=True, text=True, check=False
                )
                assert result.returncode == 0, result.stderr
                assert "PostgreSQL database dump complete" in result.stdout
        finally:
            await owner.execute(f"REVOKE EXECUTE ON FUNCTION {names} FROM PUBLIC")
        for login in (
            "verdify_db_exporter_runtime_login",
            "verdify_db_dump_runtime_login",
            "verdify_db_base_backup_runtime_login",
        ):
            for helper in HELPERS:
                assert not await owner.fetchval(
                    "SELECT has_function_privilege($1,$2,'EXECUTE')", login, f"public.{helper}(timestamptz)"
                )

    scenario(campaign_dsn, body)
