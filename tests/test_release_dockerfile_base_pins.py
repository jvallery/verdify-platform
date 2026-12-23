"""Immutable base-image contract for the experiment-v2 release build closure."""

import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
PYTHON_BASE = "python:3.13-slim@sha256:b3575dcf816cdacc5292df77a6e3e59b8941631078373a045efa2ac1e9c5c3b2"
POSTGRES_BASE = "postgres:16-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685"

EXPECTED_EXTERNAL_FROM = {
    "api/Dockerfile": [PYTHON_BASE],
    "ingestor/Dockerfile": [PYTHON_BASE],
    "mcp/Dockerfile": [PYTHON_BASE],
    "db/Dockerfile.migrate": [POSTGRES_BASE],
}


def _external_from_images(path: Path) -> list[str]:
    aliases: set[str] = set()
    external: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        words = raw_line.split()
        if not words or words[0].upper() != "FROM":
            continue
        image = words[1]
        if image not in aliases:
            external.append(image)
        if len(words) >= 4 and words[-2].upper() == "AS":
            aliases.add(words[-1])
    return external


def test_release_build_closure_uses_exact_immutable_base_images():
    observed = {relative: _external_from_images(REPO_ROOT / relative) for relative in EXPECTED_EXTERNAL_FROM}
    assert observed == EXPECTED_EXTERNAL_FROM


PIP_FREE_RUNTIME_DOCKERFILES = (
    "api/Dockerfile",
    "ingestor/Dockerfile",
    "mcp/Dockerfile",
    "scripts/Dockerfile.setpoint-server",
    "scripts/Dockerfile.lab-publisher",
)


def _final_stage(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text[text.rindex("\nFROM ") :]


def test_runtime_stages_drop_build_only_pip():
    # #1458: pip's vendored msgpack/urllib3/setuptools are reported as fixable
    # HIGHs in every python-slim runtime that keeps it.
    missing = [
        relative
        for relative in PIP_FREE_RUNTIME_DOCKERFILES
        if "-m pip uninstall -y pip" not in _final_stage(REPO_ROOT / relative)
    ]
    assert missing == []


def test_each_image_installs_only_its_group_of_the_lock_and_checks_hashes():
    # #2217: what CI tested is what an image runs, and the public API image never carries another image's packages.
    groups = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["dependency-groups"]
    for image in ("api", "mcp", "ingestor"):
        assert all(isinstance(package, str) for package in groups[image]), image  # an include-group is a table
        text = (REPO_ROOT / image / "Dockerfile").read_text(encoding="utf-8")
        assert f" uv export -q --frozen --only-group {image} -o requirements.txt " in text, image
        installs = [line for line in text.splitlines() if "pip install" in line]
        assert len(installs) == 2, installs  # uv itself, then the exported group
        assert all("--require-hashes" in line for line in installs), installs
        # A package that comes as source is refused, or built with the setuptools of uv-requirements.txt.
        assert "--only-binary=:all:" in installs[1] or "--no-build-isolation" in installs[1], installs
