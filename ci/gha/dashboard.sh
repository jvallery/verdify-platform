#!/usr/bin/env bash
# Run the browser suite selected by the path-impact job on this checkout.
. "$(dirname "$0")/lib.sh"
ENV_NAMES="CI GITHUB_SHA GITHUB_REF GITHUB_REPOSITORY GITHUB_EVENT_NAME" TIMEOUT_MINUTES=45 \
  "$ESTATE_CI/sidecar-run.sh" job <<< "bash ci/gha/dashboard-checks.sh"
