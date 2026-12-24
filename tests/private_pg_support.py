"""The ``private_pg`` fixture: a disposable PostgreSQL on a private Unix socket.

It starts only when SCORECARD_TEST_PG_BIN names the directory of the PostgreSQL 16 programs; without it the
tests that use it skip. It holds the database verdify_rehearsal, which is empty, and its owner verdify. Nothing
here opens a network connection.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

BOOTSTRAP = "c5_fixture"


@pytest.fixture
def private_pg():
    directory = os.environ.get("SCORECARD_TEST_PG_BIN")
    if not directory:
        pytest.skip("set SCORECARD_TEST_PG_BIN to run the tests on a private PostgreSQL")
    pg = Path(directory)
    cluster = Path(tempfile.mkdtemp(prefix="c5-native-pg-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "DB_", "POSTGRES_"))}
    env["LC_ALL"] = "C"

    def run(args):
        r = subprocess.run(args, text=True, capture_output=True, env=env, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def query(sql, *, database="verdify_rehearsal", user="verdify"):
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
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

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
                f"-k {cluster} -c listen_addresses='' -p 55475",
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
        yield query
    finally:
        if started:
            run([str(pg / "pg_ctl"), "-D", str(cluster / "data"), "-m", "fast", "-w", "stop"])
        shutil.rmtree(cluster)
