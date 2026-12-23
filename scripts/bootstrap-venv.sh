#!/usr/bin/env bash
# Create/update the repo-local Python tooling environment.
#
# The packages come from uv.lock (group `dev` of pyproject.toml): the versions
# that CI tests and the images run. The machine needs Python, not uv.

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

venv="${VENV:-.venv}"
requested_python="${BOOTSTRAP_PYTHON:-}"

choose_python() {
  if [[ -n "$requested_python" ]]; then
    printf '%s\n' "$requested_python"
    return
  fi
  for candidate in python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return
    fi
  done
  return 1
}

python_bin="$(choose_python)" || {
  echo "No Python interpreter found. Install Python 3.12+ or set BOOTSTRAP_PYTHON=/path/to/python." >&2
  exit 127
}

"$python_bin" - <<'PY'
import sys

if sys.version_info < (3, 12):
    raise SystemExit(
        "Verdify tooling requires Python 3.12+ per pyproject.toml. "
        f"Found {sys.version.split()[0]}. Install python3.12/python3.13 or set BOOTSTRAP_PYTHON."
    )
PY

tools="$(mktemp -d)"
trap 'rm -rf "$tools"' EXIT
"$python_bin" -m venv "$tools"
"$tools/bin/python" -m pip --disable-pip-version-check -q install --no-deps --only-binary=:all: --require-hashes \
  -r ci/gha/uv-requirements.txt
# A venv that is there keeps its Python: uv deletes one whose version is not that of --python, with all that is in it.
# --inexact keeps what was added by hand, for example esphome.
[[ -x "$venv/bin/python" ]] || "$python_bin" -m venv "$venv"
UV_PROJECT_ENVIRONMENT="$venv" "$tools/bin/uv" sync --locked --inexact --python "$venv/bin/python"

if command -v pre-commit >/dev/null 2>&1 || [[ -x "$venv/bin/pre-commit" ]]; then
  "$venv/bin/pre-commit" install
fi

echo "✓ Verdify tooling venv ready at $venv"
