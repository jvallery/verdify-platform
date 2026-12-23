"""How the scripts of the scheduled Lab publisher read the database."""

import json
import os
import shlex
import subprocess
from decimal import Decimal

SESSION = """SET default_transaction_read_only = on;
SET statement_timeout = '45s';
SET TIME ZONE 'America/Denver';
SET search_path = verdify_lab_publisher_runtime, pg_catalog;
"""
# A daily record whose lowest and highest temperature are the same holds no measurement: on 14 days with an outage the
# last value and the last state of every machine were written again.
MEASURED = "temp_min < temp_max"


def as_json(sql: str) -> str:
    return f"SELECT COALESCE(json_agg(q), '[]') FROM ({sql}) q"


def rows(sql: str) -> list[dict]:
    """The rows of one query on the publisher's own schema. A query that fails raises, which ends the run.

    psql connects by the PG* variables. LAB_PSQL names another command, for example "scripts/verdify-db.sh prod".
    """
    command = [*shlex.split(os.environ.get("LAB_PSQL", "psql")), "-XqAt", "-v", "ON_ERROR_STOP=1", "-f", "-"]
    done = subprocess.run(
        command, input=f"{SESSION}{as_json(sql)};\n", capture_output=True, text=True, timeout=60, check=False
    )
    if done.returncode:
        raise RuntimeError(f"a query failed: {done.stderr.strip()}")
    return json.loads(done.stdout, parse_float=Decimal)
