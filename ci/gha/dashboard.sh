#!/usr/bin/env bash
# GHA dashboard: one part of the dashboard checks on the exact checkout, in the
# dashboard toolchain image (job image of the verdify-platform-ci-dashboard set;
# natively jvallery/weather-ci), through estate-ci sidecar-run.sh. ci.yml starts
# the parts only when path impact sets dashboard-check; "ci / dashboard" always
# reports.
. "$(dirname "$0")/lib.sh"
case "${DASHBOARD_PART:-all}" in all|checks) bash ci/gha/dashboard-repair-proof.sh ;; esac
ENV_NAMES="CI GITHUB_SHA GITHUB_REF GITHUB_REPOSITORY GITHUB_EVENT_NAME DASHBOARD_PART" TIMEOUT_MINUTES=25 \
  "$ESTATE_CI/sidecar-run.sh" job <<< "bash ci/gha/dashboard-checks.sh"
