"""The ``private_pg`` fixture: a disposable PostgreSQL on a private Unix socket.

It starts only when CNPG_TEST_PG_BIN names the directory of the PostgreSQL 16 programs; without it the
tests that use it skip. It holds the ordinary-login attesters of migrations 217 and 259 with stand-ins for
their digests. Nothing here opens a network connection.
"""

import importlib.util
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("boundary", ROOT / "scripts/ordinary-boundary-diff.py")
_boundary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_boundary)
MCP_ATTEST_SOURCE = ROOT / "db/migrations/259-mcp-ordinary-runtime-boundary.sql"
BOOTSTRAP = "c5_fixture"


@pytest.fixture
def private_pg():
    directory = os.environ.get("CNPG_TEST_PG_BIN")
    if not directory:
        pytest.skip("set CNPG_TEST_PG_BIN for private socket native attester proof")
    pg = Path(directory)
    cluster = Path(tempfile.mkdtemp(prefix="c5-native-pg-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "DB_", "POSTGRES_"))}
    env["LC_ALL"] = "C"

    def run(args):
        r = subprocess.run(args, text=True, capture_output=True, env=env, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def query(sql, *, database="verdify_rehearsal", user="verdify", check=True):
        r = subprocess.run(
            [
                str(pg / "psql"),
                "-X",
                "-qAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                str(cluster),
                "-p",
                "55475",
                "-U",
                user,
                "-d",
                database,
            ],
            input=sql,
            text=True,
            capture_output=True,
            env=env,
            timeout=60,
        )
        if check:
            assert r.returncode == 0, r.stderr
        return r.stdout.strip() if check else r

    started = False
    try:
        run(
            [
                str(pg / "initdb"),
                "-D",
                str(cluster / "data"),
                "-U",
                BOOTSTRAP,
                "--auth-local=trust",
                "--auth-host=reject",
                "--no-locale",
                "--encoding=UTF8",
            ]
        )
        run(
            [
                str(pg / "pg_ctl"),
                "-D",
                str(cluster / "data"),
                "-l",
                str(cluster / "server.log"),
                "-o",
                f"-k {cluster} -c listen_addresses='' -c cluster_name=verdify-cnpg-rehearsal -p 55475",
                "-w",
                "start",
            ]
        )
        started = True
        query(
            "CREATE ROLE verdify SUPERUSER LOGIN; CREATE DATABASE verdify_rehearsal OWNER verdify;",
            database="postgres",
            user=BOOTSTRAP,
        )
        query(
            "CREATE EXTENSION pgcrypto; CREATE MATERIALIZED VIEW public.v_relay_stuck AS SELECT 1 AS value; CREATE MATERIALIZED VIEW public.v_climate_merged AS SELECT 1 AS value; CREATE TABLE control_experiments(x integer); CREATE TABLE control_assignments(x integer); "
            "CREATE TABLE schema_migrations(source text,filename text,sha256 text); INSERT INTO schema_migrations VALUES('fixture','fixture','immutable');"
        )
        for login in (*_boundary.LOGINS, "verdify_mcp_runtime_login"):
            duty = login.removesuffix("_login")
            query(
                f"CREATE ROLE {duty} NOLOGIN NOINHERIT; CREATE ROLE {login} LOGIN INHERIT; GRANT {duty} TO {login} WITH ADMIN FALSE,INHERIT TRUE,SET TRUE;"
            )
        ordinary = (
            _boundary.SOURCE.read_text()
            .split("CREATE OR REPLACE FUNCTION public.fn_runtime_attest_ordinary_login()", 1)[1]
            .split("\nDO $attestation_objects$", 1)[0]
        )
        mcp = (
            MCP_ATTEST_SOURCE.read_text()
            .split("CREATE FUNCTION public.fn_mcp_runtime_attest_ordinary_login()", 1)[1]
            .split("REVOKE ALL ON FUNCTION public.fn_mcp_runtime_attest_ordinary_login()", 1)[0]
        )
        query(
            """CREATE TABLE runtime_ordinary_login_attestation_receipts(login_name text PRIMARY KEY,boundary_sha256 bytea,captured_at timestamptz);
        CREATE TABLE mcp_runtime_boundary_receipt(singleton boolean PRIMARY KEY,boundary_sha256 bytea);
        INSERT INTO runtime_ordinary_login_attestation_receipts VALUES('verdify_api_runtime_login',decode(repeat('99',32),'hex'),clock_timestamp()),('verdify_ingestor_runtime_login',decode(repeat('99',32),'hex'),clock_timestamp());
        INSERT INTO mcp_runtime_boundary_receipt VALUES(true,decode(repeat('99',32),'hex'));
        REVOKE ALL ON runtime_ordinary_login_attestation_receipts,mcp_runtime_boundary_receipt FROM PUBLIC;
        CREATE FUNCTION fn_runtime_ordinary_boundary_digest(text) RETURNS bytea LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
          SELECT public.digest(pg_get_functiondef(to_regprocedure('public.fn_runtime_attest_ordinary_login()'))||$1||
            (SELECT jsonb_agg(jsonb_build_array(rolname,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls) ORDER BY rolname)::text
             FROM pg_roles WHERE rolname LIKE 'verdify_%'),'sha256') $$;
        CREATE FUNCTION fn_mcp_runtime_boundary_digest() RETURNS bytea LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
          SELECT public.digest(pg_get_functiondef(to_regprocedure('public.fn_mcp_runtime_attest_ordinary_login()'))||coalesce((SELECT jsonb_agg(to_jsonb(m) ORDER BY roleid,member)::text FROM pg_auth_members m WHERE member=(SELECT oid FROM pg_roles WHERE rolname='verdify_mcp_runtime_login')),''),'sha256') $$;
        """
            + "CREATE FUNCTION public.fn_runtime_attest_ordinary_login()"
            + ordinary
            + "CREATE FUNCTION public.fn_mcp_runtime_attest_ordinary_login()"
            + mcp
        )
        query(
            "REVOKE ALL ON FUNCTION fn_runtime_ordinary_boundary_digest(text),fn_mcp_runtime_boundary_digest(),fn_runtime_attest_ordinary_login(),fn_mcp_runtime_attest_ordinary_login() FROM PUBLIC; "
            "GRANT EXECUTE ON FUNCTION fn_runtime_attest_ordinary_login() TO verdify_api_runtime,verdify_ingestor_runtime; GRANT EXECUTE ON FUNCTION fn_mcp_runtime_attest_ordinary_login() TO verdify_mcp_runtime;"
        )
        yield query
    finally:
        if started:
            run([str(pg / "pg_ctl"), "-D", str(cluster / "data"), "-m", "fast", "-w", "stop"])
        shutil.rmtree(cluster)
