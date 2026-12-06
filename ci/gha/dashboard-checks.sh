#!/usr/bin/env bash
# The dashboard job's checks, run inside its job image by ci/gha/dashboard.sh.
. "$(dirname "$0")/lib.sh"
# Fail on a toolchain that is not the dashboard architecture's §3 pins.
node_version="$(node --version)"
pnpm_version="$(pnpm --version)"
playwright_version="$(node -p "require('/opt/weather-browser-tools/node_modules/@playwright/test/package.json').version")"
echo "dashboard toolchain: node ${node_version}, pnpm ${pnpm_version}, @playwright/test ${playwright_version}"
[ "$node_version" = v24.22.1 ] || { echo "dashboard CI image: node ${node_version}, expected v24.22.1" >&2; exit 1; }
[ "$pnpm_version" = 12.15.0 ] || { echo "dashboard CI image: pnpm ${pnpm_version}, expected 12.15.0" >&2; exit 1; }
[ "$playwright_version" = 1.64.1 ] || { echo "dashboard CI image: @playwright/test ${playwright_version}, expected 1.64.1" >&2; exit 1; }
cd dashboard
pnpm install --frozen-lockfile
# Setup stops at its first failure (above); every check below runs even when an
# earlier one failed, each failure prints under its name, and the job exits 1 at the end.
failed=()
check() {
  echo "== dashboard: $* =="
  "$@" || { echo "::error::dashboard: $* failed"; failed+=("$*"); }
}
# DASHBOARD_PART (ci.yml's dashboard-part matrix, #1984) splits the work so each job
# stays inside the 15-minute budget: "checks" runs lint, types, unit tests and the
# contract check; "browser-<g>of<G>" runs browser shard group g of G
# (PW_SHARD_GROUP, e2e/run-shards.mjs). Unset runs everything, as before.
part="${DASHBOARD_PART:-all}"
case "$part" in
  all|checks)
    check pnpm lint
    check pnpm typecheck
    check pnpm test
    check pnpm run --if-present contract:check
    ;;
esac
case "$part" in
  all) check pnpm run --if-present test:browser ;;
  browser-[0-9]of[0-9]|browser-[0-9]of[0-9][0-9]|browser-[0-9][0-9]of[0-9][0-9])
    group="${part#browser-}"
    PW_SHARD_GROUP="${group%%of*}/${group#*of}" check pnpm run --if-present test:browser
    ;;
  checks) ;;
  *) echo "::error::unknown DASHBOARD_PART=${part}" >&2; exit 2 ;;
esac
if [ "${#failed[@]}" -gt 0 ]; then
  printf '== dashboard FAILED: %s check(s) ==\n' "${#failed[@]}"
  printf '  %s\n' "${failed[@]}"
  exit 1
fi
