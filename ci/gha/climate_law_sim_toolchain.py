#!/usr/bin/env python3
"""The toolchain a climate law simulation run used, for its receipt (#1984).

    .venv/bin/python ci/gha/climate_law_sim_toolchain.py

Prints one line, `toolchain=<16 hex> <description>`: the C++ compiler the harness builds with (`$CXX`, default
g++, first line of --version), the Python version, and the resolved version of every third-party distribution the
harness imports, directly or through the repository modules it imports. The job image and those dependencies are
not paths of this repository (the image is pinned by the runner configuration, the dependencies resolve from
pyproject.toml ranges on every run), so path impact cannot see them change. The receipt carries this digest, and a
firmware release (scripts/climate-law-sim-receipt.py) accepts a full receipt only on the toolchain CI uses now.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.metadata
import os
import platform
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "firmware" / "test" / "climate_law_sim.py"


def _module_file(name: str) -> Path | None:
    path = ROOT.joinpath(*name.split("."))
    if (path / "__init__.py").is_file():
        return path / "__init__.py"
    return path.with_suffix(".py") if path.with_suffix(".py").is_file() else None


def third_party_modules(script: Path = HARNESS) -> set[str]:
    """Top-level names the script's repository import closure imports from outside the repository and stdlib."""
    seen: set[Path] = set()
    external: set[str] = set()
    pending = [(script, "")]
    while pending:
        path, package = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package.split(".")[: len(package.split(".")) - node.level + 1]
                    module = ".".join([*base, *([node.module] if node.module else [])])
                else:
                    module = node.module or ""
                names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            else:
                continue
            for name in names:
                parts = name.split(".")
                found_any = False
                for depth in range(1, len(parts) + 1):
                    found = _module_file(".".join(parts[:depth]))
                    if found:
                        found_any = True
                        owner = parts[:depth] if found.name == "__init__.py" else parts[: depth - 1]
                        pending.append((found, ".".join(owner)))
                top = parts[0]
                if not found_any and top and top not in sys.stdlib_module_names and top != "__future__":
                    external.add(top)
    return external


def describe() -> str:
    cxx = shlex.split(os.environ.get("CXX", "g++"))
    try:
        version = subprocess.run([*cxx, "--version"], capture_output=True, text=True, check=True).stdout
        compiler = version.splitlines()[0].strip()
    except (OSError, subprocess.CalledProcessError, IndexError):
        compiler = "unavailable"
    distributions = importlib.metadata.packages_distributions()
    packages = set()
    for module in third_party_modules():
        for dist in distributions.get(module, [module]):
            try:
                packages.add(f"{dist.lower()}=={importlib.metadata.version(dist)}")
            except importlib.metadata.PackageNotFoundError:
                packages.add(f"{dist.lower()}==missing")
    return "; ".join([f"cxx={compiler}", f"python={platform.python_version()}", *sorted(packages)])


def main() -> int:
    text = describe()
    print(f"toolchain={hashlib.sha256(text.encode()).hexdigest()[:16]} {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
