#!/usr/bin/env bash
# GHA validate: the `validate` step on the exact checkout. The job image of the
# verdify-platform-ci set is verdify-ci-validate (ci/validate.Dockerfile:
# python:3.13-bookworm plus PostgreSQL 16, so the containment fixture downloads
# no PGDG packages), same dependency bootstrap, same gate: scripts/ci-local.sh with CI_BASE_REF set, so
# the diff gates (rules 6 and 7, firmware replay diff) run. VALIDATE_PART (set
# per matrix job in .github/workflows/ci.yml) selects one parallel part (#1459);
# VALIDATE_PART=pins is the pin-only light path (ci/gha/pins-check.sh), which
# ci.yml selects instead of the four parts when every change is a digest pin.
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
# A digest-only pin push to main skips the full parts, as natively; the pins
# part still proves the render and the pin shape.
if [ "$(cat "$impact/mode")" = skip ] && [ "${VALIDATE_PART:-}" != pins ]; then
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
python3 -m venv .venv
.venv/bin/pip -q install -r "$impact/reqs.txt" paho-mqtt 'mcp[cli]' pydantic-settings pytest pytest-asyncio
if [ "${VALIDATE_PART:-}" = pins ]; then
  bash ci/gha/pins-check.sh
else
  # G10: the closed-loop climate law simulation runs in the mode asked for here, and the job fails unless the run
  # wrote a receipt naming that mode. ci.yml passes CLIMATE_LAW_SIM from path impact (#1984): "quick" only when no
  # input of the simulation changed on a pull request or push; the nightly run, a full-run dispatch, every
  # classifier fallback and any other value run the full weather year.
  sim_part=0
  case "${VALIDATE_PART:-all}" in all | containment-firmware) sim_part=1 ;; esac
  if [ "$sim_part" = 1 ]; then
    if [ "${CLIMATE_LAW_SIM:-}" != quick ]; then
      CLIMATE_LAW_SIM=full
    fi
    export CLIMATE_LAW_SIM CLIMATE_LAW_SIM_RECEIPT="$impact/climate_law_sim.receipt"
  fi
  case "${VALIDATE_PART:-all}" in
    all | rest)
      .venv/bin/pip --disable-pip-version-check install --no-deps --only-binary=:all: --require-hashes \
        -r ci/gha/grafana-sql-requirements.txt
      .venv/bin/python -m pytest -q ci/gha/tests/test_dropped_object_readers.py
      ;;
  esac
  bash scripts/ci-local.sh
  if [ "$sim_part" = 1 ]; then
    grep -q "^mode=${CLIMATE_LAW_SIM} " "$CLIMATE_LAW_SIM_RECEIPT" 2>/dev/null \
      || { echo "climate law simulation: the ${CLIMATE_LAW_SIM} run did not pass (no ${CLIMATE_LAW_SIM} receipt)" >&2; exit 1; }
    # The line scripts/climate-law-sim-receipt.py reads back: the mode, bound to the exact tree this job tested, and
    # the toolchain it ran on (compiler, Python, the resolved packages the harness imports), which no path here pins.
    toolchain="$(.venv/bin/python ci/gha/climate_law_sim_toolchain.py)"
    echo "CLIMATE_LAW_SIM_RECEIPT tree=$(git rev-parse 'HEAD^{tree}') $(cat "$CLIMATE_LAW_SIM_RECEIPT" | tr -d '\n') ${toolchain%% *}"
    echo "CLIMATE_LAW_SIM_TOOLCHAIN ${toolchain}"
  fi
fi
