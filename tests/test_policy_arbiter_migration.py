"""Migration 208 (the identity columns of the action log, #584) source-contract tests.

Same file-based pattern as tests/test_experiment_schema_migration.py: CI proves
the migration's structural invariants without a live database.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION = REPO_ROOT / "db" / "migrations" / "208-policy-arbiter-lane-c.sql"


def _load_classifier():
    name = "check_migration_rollback_safety"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / "check_migration_rollback_safety.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _stripped_sql() -> str:
    return _load_classifier().strip_sql_noise(MIGRATION.read_text())


def test_migration_208_exists_and_is_safe_to_wrap():
    assert MIGRATION.is_file()
    classifier = _load_classifier()
    c = classifier.classify(MIGRATION)
    assert not c.self_committing, f"208 must stay non-self-transactional (safe-to-wrap); reasons: {c.reasons}"


def test_action_log_columns_are_nullable_hypertable_safe_add_columns():
    """Plain nullable ADD COLUMN IF NOT EXISTS only — no DEFAULT, no NOT NULL,
    no backfilling UPDATE against the hypertable."""
    sql = MIGRATION.read_text()
    for column in ("policy_vector_id", "policy_generation", "policy_activation_sha256"):
        assert f"ADD COLUMN IF NOT EXISTS {column}" in sql, column
    stripped = _stripped_sql()
    for match in re.finditer(r"ADD COLUMN IF NOT EXISTS\s+\w+\s+\w+([^;]*);", stripped):
        tail = match.group(1)
        assert "DEFAULT" not in tail.upper(), f"hypertable ADD COLUMN must not set a default: {match.group(0)}"
        assert "NOT NULL" not in tail.upper(), f"hypertable ADD COLUMN must stay nullable: {match.group(0)}"
    assert not re.search(r"\bUPDATE\s+public\.climate_action_log\b", stripped, re.IGNORECASE), "no backfill"
