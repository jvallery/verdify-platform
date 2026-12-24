"""Helpers for the tests of the C0 release (migrations 241-246): one private database, frozen legacy ledger runner.

Synthetic baseline only: resource-view stand-ins, date_bin instead of Timescale,
synthetic crop anchors, and a legacy band-function dependency sentinel. This is
not a production restore, complete migration history, or physical qualification.
The hash-pinned historical runner preserves the original per-file behavior.
Current owning-runner behavior is tested in test_c0_migration_delivery.
Set SCORECARD_TEST_PG_BIN to server/client binaries; no ambient DB is contacted.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from test_forecast_verification_contract import _baseline as forecast_baseline
from test_scorecard_semantics import _baseline_sql as scorecard_baseline

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = tuple(sorted((ROOT / "db/migrations").glob("24[1-6]-*.sql")))
LEGACY_RUNNER = ROOT / "tests/fixtures/c0-legacy-apply-migrations.sh"
LEGACY_RUNNER_SHA256 = "88995161bec0957e126fcd24564ec921605e3b8b0c553a21bfb3aa02bb64dc6e"


def replace_once(source, old, new):
    # Deliberate fixture composition, never silent rewriting of production SQL.
    assert source.count(old) == 1, old
    return source.replace(old, new, 1)


def band_baseline():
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


def combined_baseline():
    band = replace_once(band_baseline(), "CREATE ROLE verdify_api_runtime;", "")
    forecast = replace_once(forecast_baseline(), "CREATE ROLE verdify_ingestor_runtime;", "")
    forecast = replace_once(
        forecast,
        "CREATE TABLE climate (ts timestamptz, outdoor_temp_f float8, outdoor_rh_pct float8,\n"
        "    solar_irradiance_w_m2 float8, vpd_avg float8);",
        "ALTER TABLE climate ADD COLUMN outdoor_temp_f float8, ADD COLUMN outdoor_rh_pct float8,\n"
        "    ADD COLUMN solar_irradiance_w_m2 float8;",
    )
    forecast = replace_once(
        forecast,
        "INSERT INTO climate SELECT",
        "INSERT INTO climate (ts, outdoor_temp_f, outdoor_rh_pct, solar_irradiance_w_m2, vpd_avg) SELECT",
    )
    return (
        scorecard_baseline()
        + band
        + forecast
        + """
CREATE ROLE verdify_api_runtime_login;
CREATE ROLE verdify_ingestor_runtime_login;
ALTER TABLE setpoint_changes ADD COLUMN source text, ADD COLUMN superseded_by_ts timestamptz;
GRANT USAGE ON SCHEMA public TO verdify_api_runtime, verdify_ingestor_runtime;
GRANT SELECT, INSERT, UPDATE ON daily_summary TO verdify_ingestor_runtime;
GRANT SELECT ON climate, setpoint_changes TO verdify_ingestor_runtime;
"""
    )


def snapshot(query):
    """DDL identities/ACLs/definitions and stored rows, not nontransactional sequences."""
    result = {}
    selections = {
        "relations": "SELECT oid, relname, relkind, relowner, relacl::text FROM pg_class WHERE relnamespace='public'::regnamespace",
        "columns": "SELECT a.* FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid WHERE c.relnamespace='public'::regnamespace",
        "constraints": "SELECT oid, conname, conrelid, pg_get_constraintdef(oid) AS definition FROM pg_constraint WHERE connamespace='public'::regnamespace",
        "functions": "SELECT oid, proowner, proacl::text, prokind, prosrc, probin, CASE WHEN prokind<>'a' THEN pg_get_functiondef(oid) END AS definition FROM pg_proc WHERE pronamespace='public'::regnamespace",
        "aggregates": "SELECT a.* FROM pg_aggregate a JOIN pg_proc p ON p.oid=a.aggfnoid WHERE p.pronamespace='public'::regnamespace",
        "triggers": "SELECT t.oid, pg_get_triggerdef(t.oid) AS definition FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid WHERE c.relnamespace='public'::regnamespace",
        "views": "SELECT oid, pg_get_viewdef(oid) AS definition FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('v','m')",
        "materialized_rows": "SELECT * FROM mv_daily_kpi",
        "daily": "SELECT * FROM daily_summary",
        "climate": "SELECT * FROM climate",
        "forecast": "SELECT * FROM weather_forecast",
        "setpoints": "SELECT * FROM setpoint_changes",
        "migration_ledger": "SELECT * FROM schema_migrations",
    }
    if query("SELECT to_regclass('daily_climate_metric_revisions') IS NOT NULL") == "t":
        selections["revisions"] = "SELECT * FROM daily_climate_metric_revisions"
    for name, sql in selections.items():
        result[name] = query(f"SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY to_jsonb(r)::text), '[]') FROM ({sql}) r")
    return result


@pytest.fixture
def rehearsal(isolated_pg, tmp_path):
    assert hashlib.sha256(LEGACY_RUNNER.read_bytes()).hexdigest() == LEGACY_RUNNER_SHA256
    query = isolated_pg
    baseline = combined_baseline()
    query(baseline)
    query((ROOT / "db/ledger/schema_migrations.sql").read_text())
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    # Never stamp the real audited baseline onto a synthetic database. This
    # explicitly named fixture record is the only pre-existing ledger entry.
    fixture_sha = hashlib.sha256(baseline.encode()).hexdigest()
    query(f"""SELECT stamp_migration('qualification/synthetic-c0-baseline.sql',
        'db/migrations', NULL, '{fixture_sha}', 'manual');""")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PG", "DB_", "POSTGRES_", "VERDIFY_MIGR", "VERDIFY_LEDGER", "VERDIFY_SAFETY"))
        and k != "DATABASE_URL"
    }
    env.update(
        PATH=f"{os.environ['SCORECARD_TEST_PG_BIN']}:{env['PATH']}",
        DB_HOST=query("SHOW unix_socket_directories"),
        DB_PORT="55472",
        DB_NAME="postgres",
        DB_USER="scorecard_fixture",
        DB_PASS="private-synthetic-fixture-only",  # noqa: S106 - private trust-auth socket, not a credential
        VERDIFY_MIGRATIONS_DIR=str(migrations),
        VERDIFY_LEDGER_DIR=str(ROOT / "db/ledger"),
        VERDIFY_SAFETY_CLASSIFIER=str(ROOT / "scripts/check_migration_rollback_safety.py"),
        VERDIFY_MIGRATE_STATEMENT_TIMEOUT="10s",
        VERDIFY_MIGRATE_LOCK_TIMEOUT="2s",
        VERDIFY_MIGRATE_IDLE_TX_TIMEOUT="10s",
    )

    def run(*args):
        return subprocess.run(
            ["sh", str(LEGACY_RUNNER), *args],
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
        )

    assert len(MIGRATIONS) == 6
    return query, migrations, run


def copy_migrations(directory, paths=MIGRATIONS):
    for path in paths:
        shutil.copyfile(path, directory / path.name)


def assert_applied(query, paths=MIGRATIONS):
    rows = json.loads(
        query("""SELECT coalesce(jsonb_agg(to_jsonb(m) ORDER BY filename), '[]')
        FROM schema_migrations m WHERE stamp_method='runner'""")
    )
    assert len(rows) == len(paths)
    for row, path in zip(rows, paths, strict=True):
        assert row["filename"] == f"db/migrations/{path.name}"
        assert row["source"] == "db/migrations"
        assert row["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert row["seq"] == int(path.name.split("-")[0])
        assert row["applied_by"] == "scorecard_fixture" and row["duration_ms"] >= 0


def install_actual_attestation_probe(query):
    """Actual 217 digest/attestor, synthetic catalog closure, no security normalization.

    Missing protected relations are inert placeholders. Missing callees are
    throwing stubs: the real digest may inspect their catalogs, never execute
    their bodies. This is a fingerprint compatibility counterexample, not a
    full migration-217 boundary qualification or authorization to recapture it.
    """
    if query("SELECT count(*) FROM pg_available_extensions WHERE name='pgcrypto'") != "1":
        pytest.skip("this private PostgreSQL build needs pgcrypto for actual 217 digest")
    query("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    source = (ROOT / "db/migrations/217-runtime-role-boundary.sql").read_text()
    digest_start = source.index("CREATE OR REPLACE FUNCTION public.fn_runtime_ordinary_boundary_digest(")
    attest_end = source.index("\nDO $attestation_objects$", digest_start)
    functions = source[digest_start:attest_end]
    declarations = functions[: functions.index("\nBEGIN\n")]
    protected = re.search(r"v_protected_relations text\[\] := ARRAY\[(.*?)\];", declarations, re.S).group(1)
    sequences = re.search(r"v_protected_sequences text\[\] := ARRAY\[(.*?)\];", declarations, re.S).group(1)
    relation_names = re.findall(r"'([a-z_0-9]+)'", protected)
    sequence_names = re.findall(r"'([a-z_0-9]+)'", sequences)
    signatures = re.findall(r"'(public\.[a-z_0-9]+\([^']*\))'::regprocedure", declarations)
    assert len(relation_names) == 50 and len(sequence_names) == 6 and len(signatures) == 55
    query("""
ALTER ROLE verdify_api_runtime_login LOGIN;
ALTER ROLE verdify_ingestor_runtime_login LOGIN;
GRANT verdify_api_runtime TO verdify_api_runtime_login;
GRANT verdify_ingestor_runtime TO verdify_ingestor_runtime_login;
CREATE TABLE public.runtime_ordinary_login_attestation_receipts (
    login_name text PRIMARY KEY, boundary_sha256 bytea NOT NULL,
    captured_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp());
REVOKE ALL ON public.runtime_ordinary_login_attestation_receipts FROM PUBLIC;
""")
    for name in sorted(set(relation_names + sequence_names)):
        if query(f"SELECT to_regclass('public.{name}') IS NULL") == "t":
            query(
                f"CREATE SEQUENCE public.{name}"
                if name in sequence_names
                else f"CREATE TABLE public.{name} (fixture_only integer)"
            )
    for signature in signatures:
        if query(f"SELECT to_regprocedure('{signature}') IS NULL") == "t":
            # Arguments/names come only from the exact versioned source above.
            query(f"""CREATE FUNCTION {signature} RETURNS text LANGUAGE plpgsql AS $stub$
            BEGIN RAISE EXCEPTION 'catalog-only fixture stub must never execute'; END;
            $stub$; REVOKE ALL ON FUNCTION {signature} FROM PUBLIC;""")
    query(functions)
    query("""
REVOKE ALL ON FUNCTION public.fn_runtime_ordinary_boundary_digest(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_runtime_attest_ordinary_login() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.fn_runtime_attest_ordinary_login()
    TO verdify_api_runtime, verdify_ingestor_runtime;
INSERT INTO public.runtime_ordinary_login_attestation_receipts (login_name, boundary_sha256)
SELECT login_name, public.fn_runtime_ordinary_boundary_digest(login_name)
FROM (VALUES ('verdify_api_runtime_login'), ('verdify_ingestor_runtime_login')) names(login_name);
""")


def attestation_probe(query):
    startup_sql = []
    for name in ("api/main.py", "ingestor/ingestor.py"):
        tree = ast.parse((ROOT / name).read_text())
        assignment = next(
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "_ORDINARY_RUNTIME_ROLE_ATTESTATION_SQL"
                for target in node.targets
            )
        )
        startup_sql.append(ast.literal_eval(assignment.value))
    assert startup_sql[0] == startup_sql[1]
    result = {}
    for kind in ("api", "ingestor"):
        login = f"verdify_{kind}_runtime_login"
        result[kind] = query(f"""SET SESSION AUTHORIZATION {login};
            SET search_path = pg_catalog, public, pg_temp;
            {startup_sql[0]};
            RESET SESSION AUTHORIZATION;""")
    return result
