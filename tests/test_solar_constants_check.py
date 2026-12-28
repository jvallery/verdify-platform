"""#393 gate: check-solar-constants.py catches cross-surface solar-constant drift.

Mutation tests work on copies, leaving firmware and SQL sources intact.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

SURFACE_RELS = [
    "verdify_schemas/solar.py",
    "firmware/lib/greenhouse_solar.h",
    "db/migrations/356-coarser-site-constants.sql",
    "db/schema.sql",
    "tests/fixtures/campaign-schema.sql",
]


def load_guard():
    script_path = REPO_ROOT / "scripts" / "check-solar-constants.py"
    spec = importlib.util.spec_from_file_location("check_solar_constants_under_test", script_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def guard_tree(tmp_path, monkeypatch):
    """The real surface files copied into an isolated tree the tests may mutate."""
    for rel in SURFACE_RELS:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / rel, dst)
    guard = load_guard()
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    return guard, tmp_path


def _mutate(root: Path, rel: str, old: str, new: str) -> None:
    path = root / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, f"mutation anchor missing from {rel}: {old!r}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_guard_passes_on_real_repo():
    guard = load_guard()
    assert guard.main([]) == 0


def test_guard_passes_on_copied_tree(guard_tree):
    guard, _root = guard_tree
    assert guard.main([]) == 0


def test_firmware_latitude_drift_fails_naming_both_locations(guard_tree, capsys):
    guard, root = guard_tree
    _mutate(root, "firmware/lib/greenhouse_solar.h", "40.22f", "41.2f")
    assert guard.main([]) == 1
    err = capsys.readouterr().err
    assert "firmware/lib/greenhouse_solar.h" in err
    assert "verdify_schemas/solar.py" in err  # names the canonical side too
    assert "latitude" in err


def test_migration_longitude_drift_fails(guard_tree, capsys):
    guard, root = guard_tree
    _mutate(
        root,
        "db/migrations/356-coarser-site-constants.sql",
        "lon_deg double precision := -105.08;",
        "lon_deg double precision := -105.2;",
    )
    assert guard.main([]) == 1
    err = capsys.readouterr().err
    assert "db/migrations/356-coarser-site-constants.sql" in err
    assert "verdify_schemas/solar.py" in err
    assert "longitude" in err


def test_canonical_zenith_drift_fails_every_mirror(guard_tree, capsys):
    guard, root = guard_tree
    _mutate(root, "verdify_schemas/solar.py", "_ZENITH_DEG = 90.833", "_ZENITH_DEG = 90.0")
    assert guard.main([]) == 1
    err = capsys.readouterr().err
    for rel in SURFACE_RELS[1:]:
        assert rel in err


def test_formatting_change_without_value_change_still_passes(guard_tree):
    """Numeric values can be formatted differently."""
    guard, root = guard_tree
    _mutate(root, "firmware/lib/greenhouse_solar.h", "40.22f", "40.22")
    assert guard.main([]) == 0


def test_removed_constant_fails_instead_of_silently_passing(guard_tree, capsys):
    guard, root = guard_tree
    _mutate(
        root,
        "firmware/lib/greenhouse_solar.h",
        "static constexpr float GH_LATITUDE_DEG  = 40.22f;",
        "// latitude now comes from NVS (hypothetical refactor)",
    )
    assert guard.main([]) == 1
    err = capsys.readouterr().err
    assert "PARSE FAILURE" in err
    assert "firmware/lib/greenhouse_solar.h" in err


def test_missing_surface_file_fails(guard_tree, capsys):
    guard, root = guard_tree
    (root / "db/schema.sql").unlink()
    assert guard.main([]) == 1
    assert "MISSING SURFACE" in capsys.readouterr().err


@pytest.mark.parametrize("rel", SURFACE_RELS[2:])
def test_trigger_drift_fails(guard_tree, capsys, rel):
    guard, root = guard_tree
    _mutate(root, rel, "lat CONSTANT DOUBLE PRECISION := 40.22;", "lat CONSTANT DOUBLE PRECISION := 41.2;")
    assert guard.main([]) == 1
    assert rel in capsys.readouterr().err


def test_later_migration_drift_fails(guard_tree, capsys):
    guard, root = guard_tree
    path = root / "db/migrations/999-change.sql"
    path.write_text("lon_deg double precision := -105.2;")
    assert guard.main([]) == 1
    assert path.name in capsys.readouterr().err
