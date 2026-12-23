#!/usr/bin/env bash
# GHA validate: the `validate` step on the exact checkout. The job image of the
# verdify-platform-ci set is verdify-ci-validate (ci/validate.Dockerfile:
# python:3.13-bookworm plus PostgreSQL 16, so the containment fixture downloads
# no PGDG packages), same dependency bootstrap, same gate: scripts/ci-local.sh with CI_BASE_REF set, so
# the diff gates (rules 6 and 7, firmware replay diff) run. VALIDATE_PART (set
# per matrix job in .github/workflows/ci.yml) selects one parallel part (#1459).
. "$(dirname "$0")/lib.sh"

# Assert instead of install: ci-local.sh skips the g++ gates when the compiler
# is absent, so a missing toolchain must fail here rather than drop a gate.
for tool in g++ git curl tar make; do
  command -v "$tool" >/dev/null || { echo "CI image is missing $tool" >&2; exit 1; }
done

ci_require_runner_tools

ci_fetch_history
impact="$(mktemp -d)"
if [ "${GITHUB_EVENT_NAME:-}" = push ]; then
  ci_classify "$impact" --push >/dev/null
else
  ci_classify "$impact" >/dev/null
fi
# A digest-only pin push to main skips the full parts, as natively.
if [ "$(cat "$impact/mode")" = skip ]; then
  echo "path impact: digest-only pin diff; validation not required"
  exit 0
fi
base="$(ci_base)"
if [ -n "$base" ]; then
  export CI_BASE_REF="$base"
else
  unset CI_BASE_REF
fi

# No editable install (pyproject has no build-system); dependency lists come
# straight from pyproject, as in the native step.
python3 - <<'PY' > "$impact/reqs.txt"
import tomllib
d = tomllib.load(open("pyproject.toml", "rb"))
reqs = list(d["project"]["dependencies"])
opt = d["project"].get("optional-dependencies", {})
for grp in ("dev", "planner", "api"):
    reqs += opt.get(grp, [])
print("\n".join(reqs))
PY
# uv installs the same packages as pip in seconds instead of a minute and a half. The job image has no uv,
# so its pip fetches one hash-pinned wheel into a folder outside .venv.
python3 -m pip --disable-pip-version-check -q install --no-deps --only-binary=:all: --require-hashes \
  --target "$impact/uv" -r ci/gha/uv-requirements.txt
uv_install() { "$impact/uv/bin/uv" pip install --python .venv/bin/python --link-mode=copy "$@"; }
python3 -m venv --without-pip .venv
uv_install -r "$impact/reqs.txt" paho-mqtt 'mcp[cli]' pydantic-settings pytest pytest-asyncio
# G10: the closed-loop climate law simulation runs in the form asked for here, and the job fails unless that
# form wrote its receipt. The form is the full weather year, except on a pull request whose changed files all
# lie outside the simulation (climate-law-year in ci/gha/verdify_path_impact.py).
sim_form=""
case "${VALIDATE_PART:-all}" in all | containment-firmware) sim_form=full ;; esac
if [ -n "$sim_form" ]; then
  if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && [ "$(cat "$impact/climate-law-year")" = false ]; then
    sim_form=quick
  fi
  export CLIMATE_LAW_SIM="$sim_form" CLIMATE_LAW_SIM_RECEIPT="$impact/climate_law_sim.receipt"
fi
case "${VALIDATE_PART:-all}" in
  all | rest)
    uv_install --no-deps --only-binary=:all: --require-hashes -r ci/gha/grafana-sql-requirements.txt
    .venv/bin/python -m pytest -q ci/gha/tests/test_dropped_object_readers.py
    ;;
esac
bash scripts/ci-local.sh
if [ -n "$sim_form" ]; then
  grep -q "^mode=$sim_form " "$CLIMATE_LAW_SIM_RECEIPT" 2>/dev/null \
    || { echo "climate law simulation: the $sim_form form is due and left no receipt" >&2; exit 1; }
  cat "$CLIMATE_LAW_SIM_RECEIPT"
fi
