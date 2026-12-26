#!/usr/bin/env bash
# The job pin-origin of ci.yml: every image digest that a pull request moves was built here from a
# commit on main and is not older than the one it replaces (ci/gha/pin_origin.py).
. "$(dirname "$0")/lib.sh"
ci_fetch_history
exec python3 ci/gha/pin_origin.py
