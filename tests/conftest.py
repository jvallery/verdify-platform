"""
Shared fixtures for Verdify smoke tests.
All tests run against the live production stack.
"""

import asyncio
import os
import shutil
import subprocess
import threading
from functools import cache
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import pytest
import yaml

# Two changes that only save time. libyaml reads the same documents as PyYAML's own parser in a tenth of the time. And
# pytest lists a folder again for every file in it that the command names: a shard names fifty of the 400 in tests/.
yaml.SafeLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
pytest.Dir.collect = cache(lambda folder, collect=pytest.Dir.collect: list(collect(folder)))

DB_DSN = os.environ.get("DB_DSN", "postgresql://verdify:verdify@localhost:5432/verdify")
DB_QUERY_TIMEOUT_S = int(os.environ.get("VERDIFY_DB_QUERY_TIMEOUT_S", "90"))

_REPO_ROOT = Path(__file__).resolve().parents[1]


def tasks_source_text(repo_root: Path | str | None = None) -> str:
    """Return the full source of the ``tasks`` implementation.

    Issue #46 split the former single-file ``ingestor/tasks.py`` into the
    ``ingestor/tasks/`` package. Source-string invariant tests that used to
    ``Path("ingestor/tasks.py").read_text()`` must now read the whole package
    so the same string assertions still enforce the same invariant. This helper
    concatenates every module in the package (or reads the legacy single file if
    it ever reappears), so callers stay agnostic to the layout.
    """
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT
    pkg = root / "ingestor" / "tasks"
    legacy = root / "ingestor" / "tasks.py"
    if pkg.is_dir():
        parts = [p.read_text() for p in sorted(pkg.glob("*.py"))]
        return "\n".join(parts)
    return legacy.read_text()


def tasks_module_path(repo_root: Path | str | None = None) -> Path:
    """Return the package dir (or legacy file) backing the tasks implementation."""
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT
    pkg = root / "ingestor" / "tasks"
    return pkg if pkg.is_dir() else (root / "ingestor" / "tasks.py")


PROD_OVERLAY = "deploy/k8s/overlays/prod"


@cache
def kustomize(folder: str) -> str:
    """The render of a folder of this checkout, made once in each test process: production's takes seconds."""
    command = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    return subprocess.run([*command, folder], cwd=_REPO_ROOT, check=True, stdout=subprocess.PIPE, text=True).stdout


def rendered_objects(folder: str = PROD_OVERLAY) -> list[dict]:
    """The objects of that render, new ones for every caller, so that a test may change them."""
    return [document for document in yaml.safe_load_all(kustomize(folder)) if document]


# Explicit live DB transport; CI tests must mock this or use private fixtures.
def db_query(sql: str) -> str:
    """Run an explicitly selected DB transport; default to current k3s."""
    if os.environ.get("VERDIFY_DB_QUERY_MODE") == "direct" and shutil.which("psql"):
        cmd = ["psql", "-t", "-A", "-c", sql]
    elif os.environ.get("VERDIFY_DB_BACKEND", "kube") == "kube":
        # The k3s execution path has kubectl, not a Docker socket.
        cmd = [
            "kubectl",
            "exec",
            "-n",
            "verdify-prod",
            "statefulset/verdify-db",
            "-c",
            "postgres",
            "--",
            "psql",
            "-U",
            "verdify",
            "-d",
            "verdify",
            "-t",
            "-A",
            "-c",
            sql,
        ]
    elif os.environ.get("VERDIFY_DB_BACKEND") == "docker":
        cmd = ["docker", "exec", "verdify-timescaledb", "psql", "-U", "verdify", "-d", "verdify", "-t", "-A", "-c", sql]
    else:
        raise ValueError("unsupported VERDIFY_DB_BACKEND; select kube or explicit local docker")
    # Both -c commands run in one psql session. Ignore startup files and
    # stop before the query if the read-only setting fails.
    cmd[-2:-2] = ["-X", "-q", "-v", "ON_ERROR_STOP=1", "-c", "SET default_transaction_read_only = on"]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=DB_QUERY_TIMEOUT_S,
    )
    if result.returncode != 0:
        raise RuntimeError(f"DB query failed: {result.stderr.strip()}")
    return result.stdout.strip()


def db_query_rows(sql: str) -> list[str]:
    """Run a SQL query and return non-empty lines."""
    raw = db_query(sql)
    return [line for line in raw.split("\n") if line.strip()]


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def own_time():
    """A clock for upper bounds, in seconds: a thread of this process sleeps for 10 ms again and again and adds up the
    time that passed, at most 20 ms for one sleep.

    So the clock stands still while a busy machine stops this process, and a bound can stay close to the limit that the
    test is about. On the wall clock it would have to leave room for the longest pause of the machine, and then a wrong
    limit would fit under it as well.
    """
    passed, ended = [0.0], threading.Event()

    def count():
        last = monotonic()
        while not ended.wait(0.01):
            now = monotonic()
            passed[0] += min(now - last, 0.02)
            last = now

    thread = threading.Thread(target=count, daemon=True)
    thread.start()
    yield lambda: passed[0]
    ended.set()
    thread.join()


def isolated_mutation_test_dsn() -> str:
    """Explicit private loopback fixture only; never infer production credentials."""
    dsn = os.environ.get("VERDIFY_ISOLATED_TEST_DSN", "")
    parts = urlsplit(dsn)
    if parts.scheme not in {"postgresql", "postgres"} or parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("mutation tests require an explicit private loopback PostgreSQL fixture")
    if not parts.path.removeprefix("/").startswith("verdify_test_"):
        raise ValueError("mutation fixture database must use verdify_test_ prefix")
    return dsn


@pytest.fixture(scope="module")
def campaign_dsn():
    """The campaign step's private database with production's schema (tests/campaign_schema.py), without a row."""
    import campaign_schema

    if not os.environ.get("VERDIFY_ISOLATED_TEST_DSN"):
        pytest.skip("needs the private TimescaleDB of the campaign step (VERDIFY_ISOLATED_TEST_DSN)")
    dsn = isolated_mutation_test_dsn()
    asyncio.run(campaign_schema.load(dsn))
    return dsn
