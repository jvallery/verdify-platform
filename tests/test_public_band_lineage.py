"""Public band-lineage SQL on an isolated local PostgreSQL.

BAND_TRACE_TEST_PG_BIN selects server binaries, never an existing database.
No DB_DSN, provider, production socket or kubectl is used.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "db/migrations/243-public-band-lineage.sql"
START = "2026-09-04T21:00:00Z"
END = "2026-09-04T21:04:00Z"
CALL = f"public.fn_public_band_trace_v2('{START}', '{END}', 'vallery')"


@pytest.fixture
def isolated_pg(tmp_path):
    bin_dir = os.environ.get("BAND_TRACE_TEST_PG_BIN")
    if not bin_dir:
        pytest.skip("set BAND_TRACE_TEST_PG_BIN to run isolated PostgreSQL proof")
    # Socket path must fit the Unix 108-byte limit; pytest tmp_path can be long.
    import tempfile

    cluster = Path(tempfile.mkdtemp(prefix="band_trace-pg-"))
    pg_bin = Path(bin_dir)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["LC_ALL"] = "C"

    def run(args, **kwargs):
        result = subprocess.run(args, env=env, text=True, capture_output=True, timeout=60, **kwargs)
        assert result.returncode == 0, result.stderr  # only our synthetic local fixture
        return result

    started = False
    try:
        run(
            [
                str(pg_bin / "initdb"),
                "-D",
                str(cluster / "data"),
                "-U",
                "band_trace_fixture",
                "--auth-local=trust",
                "--auth-host=reject",
                "--no-locale",
                "--encoding=UTF8",
            ]
        )
        run(
            [
                str(pg_bin / "pg_ctl"),
                "-D",
                str(cluster / "data"),
                "-l",
                str(cluster / "server.log"),
                "-o",
                f"-k {cluster} -c listen_addresses='' -p 55472",
                "-w",
                "start",
            ]
        )
        started = True

        def query(sql):
            result = run(
                [
                    str(pg_bin / "psql"),
                    "-X",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-h",
                    str(cluster),
                    "-p",
                    "55472",
                    "-U",
                    "band_trace_fixture",
                    "-d",
                    "postgres",
                    "-qAt",
                ],
                input=sql,
            )
            return result.stdout.strip()

        yield query
    finally:
        if started:
            run([str(pg_bin / "pg_ctl"), "-D", str(cluster / "data"), "-m", "fast", "-w", "stop"])
        # Only this fixture's generated cluster, never an existing DB/workspace.
        shutil.rmtree(cluster)


def baseline():
    # Execute the actual current six-column resolver body (migration 181), with
    # synthetic anchor lookup values. This is not a production crop calibration.
    source = (ROOT / "db/migrations/181-serve-band-target-one-source.sql").read_text()
    resolver = source[
        source.index("CREATE OR REPLACE FUNCTION public.fn_band_setpoints") : source.index("COMMENT ON FUNCTION")
    ]
    return f"""
CREATE ROLE verdify_api_runtime;
CREATE ROLE band_trace_denied;
CREATE TABLE public.climate (
    ts timestamptz, greenhouse_id text, temp_avg float8, vpd_avg float8,
    house_temp_target_f float8 DEFAULT 75, house_vpd_target float8 DEFAULT 1);
CREATE TABLE public.setpoint_changes (
    ts timestamptz, greenhouse_id text, parameter text, value float8, expired_at timestamptz);
CREATE TABLE public.setpoint_snapshot (
    ts timestamptz, greenhouse_id text, parameter text, value float8);
CREATE TABLE public.diagnostics (ts timestamptz, greenhouse_id text, band_source text);
CREATE FUNCTION public.fn_crop_band_value(text,text,timestamptz)
RETURNS float8 LANGUAGE sql STABLE AS $$ SELECT CASE $2
WHEN 'temp_low' THEN 60 WHEN 'temp_high' THEN 90 WHEN 'vpd_low' THEN 0.5
WHEN 'vpd_high' THEN 1.5 WHEN 'temp_target' THEN 80 WHEN 'vpd_target' THEN 1.2 END::float8 $$;
{resolver}
CREATE FUNCTION public.fn_band_trace(timestamptz,timestamptz,text)
RETURNS integer LANGUAGE sql AS $$ SELECT 119 $$;
CREATE VIEW public.legacy_dependent AS SELECT public.fn_band_trace(now(),now(),'vallery') AS value;
INSERT INTO public.climate(ts,greenhouse_id,temp_avg,vpd_avg) VALUES
('2026-09-04T21:00Z','vallery',75,1),
('2026-09-04T21:01Z','vallery',95,NULL),
('2026-09-04T21:02Z','vallery',NULL,2),
('2026-09-04T21:03Z','vallery',NULL,NULL),
('2026-09-04T21:01Z','other',-999,99);
INSERT INTO public.setpoint_changes
SELECT '2026-09-04T20:59Z','vallery',p,v,NULL FROM
(VALUES ('temp_low',60),('temp_high',90),('vpd_low',0.5),('vpd_high',1.5)) x(p,v);
INSERT INTO public.setpoint_snapshot SELECT ts,greenhouse_id,parameter,value FROM public.setpoint_changes;
INSERT INTO public.diagnostics VALUES ('2026-09-04T20:59Z','vallery','onchip_curve');
"""


def as_json(query, sql):
    return json.loads(query(f"SELECT coalesce(jsonb_agg(to_jsonb(r)), '[]') FROM ({sql}) r"))


def test_real_sql_acl_and_forward_rollback(isolated_pg):
    q = isolated_pg
    q(baseline())
    legacy = q("SELECT 'public.fn_band_trace(timestamptz,timestamptz,text)'::regprocedure::oid")
    # Whole-transaction rollback leaves the old function/dependent view untouched.
    q("BEGIN;\n" + MIGRATION.read_text() + "\nROLLBACK;")
    assert q("SELECT to_regprocedure('public.fn_public_band_trace_v2(timestamptz,timestamptz,text)') IS NULL") == "t"
    assert q("SELECT value FROM public.legacy_dependent") == "119"
    q(MIGRATION.read_text())
    installed = q("SELECT 'public.fn_public_band_trace_v2(timestamptz,timestamptz,text)'::regprocedure::oid")
    q(MIGRATION.read_text())
    assert q("SELECT 'public.fn_public_band_trace_v2(timestamptz,timestamptz,text)'::regprocedure::oid") == installed
    assert q("SELECT 'public.fn_band_trace(timestamptz,timestamptz,text)'::regprocedure::oid") == legacy
    assert q("SELECT count(*) FROM public.climate") == "5"
    assert q("SELECT has_table_privilege('verdify_api_runtime','public.climate','SELECT')") == "f"
    assert (
        q(
            "SELECT has_function_privilege('band_trace_denied','public.fn_public_band_trace_v2(timestamptz,timestamptz,text)','EXECUTE')"
        )
        == "f"
    )
    assert q(f"SET ROLE verdify_api_runtime; SELECT count(*) FROM {CALL}; RESET ROLE") == "4"
    rows = as_json(q, f"SELECT * FROM {CALL}")
    assert len(rows) == 4
    assert [r["reconstructed_both_in_band"] for r in rows] == [True, None, None, None]
    assert [r["reconstructed_temp_in_band"] for r in rows] == [True, False, None, None]
    assert [r["reconstructed_vpd_in_band"] for r in rows] == [True, None, False, None]
    assert rows[0]["lineage"]["edges"]["vpd_high"]["numeric_comparison"] == "equal_numeric"
    assert rows[0]["lineage"]["band_source_snapshot"] == "onchip_curve"

    # Latest conflicting snapshot is not arbitrarily picked or skipped to an older value.
    q("""
INSERT INTO public.setpoint_snapshot VALUES
('2026-09-04T21:01Z','vallery','temp_low',60),
('2026-09-04T21:01Z','vallery','temp_low',61);
INSERT INTO public.setpoint_changes VALUES
('2026-09-04T21:01Z','vallery','vpd_high',1.5,NULL),
('2026-09-04T21:01Z','vallery','vpd_high',2,NULL);
""")
    rows = as_json(q, f"SELECT * FROM {CALL}")
    edge = rows[1]["lineage"]["edges"]["temp_low"]
    assert edge["cfg_snapshot_conflict"] is True
    assert edge["cfg_snapshot_value"] is None
    assert edge["numeric_comparison"] == "unavailable"
    assert rows[1]["lineage"]["edges"]["vpd_high"]["desired_value"] is None

    q("""
INSERT INTO public.climate(ts,greenhouse_id,temp_avg,vpd_avg)
VALUES ('2026-09-04T21:20Z','vallery',75,1);
INSERT INTO public.setpoint_snapshot VALUES ('2026-09-04T21:21Z','vallery','temp_low',99);
""")
    stale = as_json(
        q, "SELECT * FROM public.fn_public_band_trace_v2('2026-09-04T21:20Z','2026-09-04T21:21Z','vallery')"
    )[0]
    assert stale["lineage"]["edges"]["temp_low"]["cfg_snapshot_value"] is None
    assert stale["lineage"]["band_source_snapshot"] is None
    assert stale["lineage"]["edges"]["temp_low"]["desired_value"] == 60

    # The 900-second database lookback is inclusive, future snapshots are excluded.
    q("""
INSERT INTO public.climate(ts,greenhouse_id,temp_avg,vpd_avg)
VALUES ('2026-09-04T21:14Z','vallery',75,1), ('2026-09-04T21:15Z','vallery',75,1);
INSERT INTO public.setpoint_changes VALUES
('2026-09-04T21:13Z','vallery','temp_high',999,'2026-09-04T21:14Z');
""")
    cutoff = as_json(
        q, "SELECT * FROM public.fn_public_band_trace_v2('2026-09-04T21:14Z','2026-09-04T21:16Z','vallery')"
    )
    assert cutoff[0]["lineage"]["edges"]["temp_high"]["cfg_snapshot_value"] == 90
    assert cutoff[1]["lineage"]["edges"]["temp_high"]["cfg_snapshot_value"] is None
    assert cutoff[0]["lineage"]["edges"]["temp_high"]["desired_value"] == 90
    assert cutoff[0]["lineage"]["raw_observation_freshness_verified"] is False

    # Invalid telemetry and inverted/nonfinite bands stay unavailable, not passes.
    q("""
INSERT INTO public.climate(ts,greenhouse_id,temp_avg,vpd_avg)
VALUES ('2026-09-04T21:30Z','vallery','NaN','Infinity');
INSERT INTO public.setpoint_changes VALUES
('2026-09-04T21:29Z','vallery','temp_low',100,NULL),
('2026-09-04T21:29Z','vallery','vpd_high','NaN',NULL);
""")
    invalid = as_json(
        q, "SELECT * FROM public.fn_public_band_trace_v2('2026-09-04T21:30Z','2026-09-04T21:31Z','vallery')"
    )[0]
    assert invalid["temp_avg"] is None
    assert invalid["vpd_avg"] is None
    assert invalid["desired_both_in_band"] is None
    assert invalid["lineage"]["edges"]["vpd_high"]["desired_value"] is None

    # Check the actual function security configuration as well as its grants.
    assert (
        q(
            "SELECT prosecdef AND proconfig @> ARRAY['search_path=pg_catalog, public'] FROM pg_proc WHERE oid='public.fn_public_band_trace_v2(timestamptz,timestamptz,text)'::regprocedure"
        )
        == "t"
    )
    q(f"""
SET ROLE band_trace_denied;
DO $test$ BEGIN
    BEGIN PERFORM {CALL}; RAISE EXCEPTION 'unauthorized read succeeded';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $test$;
RESET ROLE;
""")

    # Empty resolver output must not erase climate rows. Missing is not a zero score.
    q(
        "CREATE OR REPLACE FUNCTION public.fn_band_setpoints(target_ts timestamptz) RETURNS TABLE(temp_low float8,temp_high float8,vpd_low float8,vpd_high float8,temp_target float8,vpd_target float8) LANGUAGE sql STABLE AS $$ SELECT 60::float8,90::float8,0.5::float8,1.5::float8,80::float8,1.2::float8 WHERE false $$"
    )
    rows = as_json(q, f"SELECT * FROM {CALL}")
    assert len(rows) == 4
    assert all(r["reconstructed_both_in_band"] is None for r in rows)
    q("""
DO $test$ BEGIN
    BEGIN
        PERFORM public.fn_public_band_trace_v2('2026-09-01','2026-09-10','vallery');
        RAISE EXCEPTION 'unbounded window accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
    BEGIN
        PERFORM public.fn_public_band_trace_v2('2026-09-01','2026-09-02','other');
        RAISE EXCEPTION 'other greenhouse accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
END $test$;
""")
