"""Every test file has a place in CI.

A new tests/test_*.py that no list names is run by no pull request and by no nightly run, and nothing says so.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The campaign shards select these by pattern (ci/gha/campaign_shard.py).
SELECTED_BY_PATTERN = "test_dashboard_db_*.py"


def _named_in(path: Path) -> set[str]:
    return set(re.findall(r"\btest_\w+", path.read_text(encoding="utf-8")))


def test_every_test_file_is_in_a_list() -> None:
    # A comment in scripts/ci-local.sh counts: that is where a file that needs the live stack says why it is left out.
    lists = [ROOT / "scripts/ci-local.sh", ROOT / "Makefile", ROOT / "ci/gha/campaign-shard-weights.json"]
    lists += sorted((ROOT / "ci").rglob("*.sh")) + sorted((ROOT / ".github/workflows").glob("*.yml"))
    named = set().union(*map(_named_in, lists))
    by_pattern = {path.stem for path in (ROOT / "tests").glob(SELECTED_BY_PATTERN)}
    files = {path.stem for path in (ROOT / "tests").glob("test_*.py")}
    missing = sorted(files - by_pattern - named)
    assert not missing, f"add to PURE_LOGIC_TESTS in scripts/ci-local.sh, or say there why not: {missing}"
