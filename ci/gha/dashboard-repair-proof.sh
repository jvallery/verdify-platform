#!/usr/bin/env bash
# Does the Stop's own test (dashboard/stop-proof.test.mjs) fail on the version before a pull request that changes it, and
# pass on the pull request? estate-ci's repair-proof.py runs it on both, twice each; the log keeps the answer. "Not proven"
# is a warning only: a new case for behaviour that is already right has nothing to prove. ci/gha/dashboard.sh calls this.
. "$(dirname "$0")/lib.sh"
proof=dashboard/stop-proof.test.mjs
[ "${GITHUB_EVENT_NAME:-}" = pull_request ] || exit 0
if git diff --quiet HEAD^1 HEAD -- "$proof"; then
  echo "$proof is unchanged: nothing to prove"
  exit 0
fi
status=0
"$ESTATE_CI/repair-proof.py" --old HEAD^1 --new HEAD --files "$proof" --run "node --test $proof" || status=$?
[ "$status" != 1 ] || { echo "::warning::$proof does not prove a repair, which is fine for any other change"; status=0; }
exit "$status"
