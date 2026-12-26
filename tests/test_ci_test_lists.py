"""Every offline test must be selected by a command in CI."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Only make test runs these. They access the running stack.
LIVE = {"test_02_database.py", "test_05_ingestor.py", "test_08_observability.py", "test_13_operational_recovery.py"}


def selected(script):
    commands = re.sub(r"(?m)\s*#.*$", "", script).replace("\\\n", " ")
    return {
        name
        for command in re.findall(r"(?m)^\s*(?:\$PY -m pytest .*|PURE_LOGIC_TESTS=\([^)]*\))", commands)
        for name in re.findall(r"tests/(test_\w+\.py)\b", command)
    }


def test_comments_are_not_commands():
    assert selected("# tests/test_missing.py\n$PY -m pytest tests/test_ok.py # tests/test_missing.py") == {"test_ok.py"}


def test_every_test_file_is_in_a_list():
    named = selected((ROOT / "scripts/ci-local.sh").read_text())
    # The campaign runner selects the migration runner explicitly and the rest by glob.
    campaign = {path.name for path in (ROOT / "tests").glob("test_dashboard_db_*.py")}
    campaign.add("test_apply_migrations_runner.py")
    files = {path.name for path in (ROOT / "tests").glob("test_*.py")}
    assert not (LIVE & named)
    assert not (missing := sorted(files - campaign - LIVE - named)), f"add to scripts/ci-local.sh: {missing}"


def test_unexplained_skip():
    import pytest

    pytest.skip("deliberate validation probe")
