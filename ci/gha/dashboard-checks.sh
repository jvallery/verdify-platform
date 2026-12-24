#!/usr/bin/env bash
# The dashboard job's checks, run inside its job image by ci/gha/dashboard.sh.
. "$(dirname "$0")/lib.sh"
# Fail on a toolchain that is not the dashboard architecture's §3 pins.
node_version="$(node --version)"
pnpm_version="$(pnpm --version)"
playwright_version="$(node -p "require('/opt/weather-browser-tools/node_modules/@playwright/test/package.json').version")"
echo "dashboard toolchain: node ${node_version}, pnpm ${pnpm_version}, @playwright/test ${playwright_version}"
# Two versions while the runner's image moves to 24.22.3; then the dashboard's own image follows and one is left.
[ "$node_version" = v24.22.1 ] || [ "$node_version" = v24.22.3 ] || { echo "dashboard CI image: node ${node_version}, expected v24.22.1 or v24.22.3" >&2; exit 1; }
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
# The same for several checks at once, each one argument of plain words. Every log prints whole, in the order given, so
# a check that hangs is stopped (124) before the job's own limit, which would lose the logs.
check_side_by_side() {
  local logs name status i=0 pids=()
  logs="$(mktemp -d)"
  for name in "$@"; do
    # shellcheck disable=SC2086
    (SECONDS=0 status=0; timeout --kill-after=10 1200 $name || status=$?; echo "($SECONDS s)"; exit "$status") \
      > "$logs/${#pids[@]}" 2>&1 < /dev/null &
    pids+=("$!")
  done
  for name in "$@"; do
    status=0
    wait "${pids[i]}" || status=$?
    echo "== dashboard: $name =="
    cat "$logs/$i"
    [ "$status" = 0 ] || { echo "::error::dashboard: $name failed ($status)"; failed+=("$name"); }
    i=$((i + 1))
  done
  rm -rf "$logs"
}
# DASHBOARD_PART (ci.yml's dashboard-part matrix, #1984) splits the work so each job
# stays inside the 15-minute budget: "checks" runs lint, types, unit tests and the
# contract check; "browser-<g>of<G>" runs part g of G of the browser suite
# (Playwright's --shard=g/G). Unset runs everything, as before.
part="${DASHBOARD_PART:-all}"
case "$part" in
  all|checks)
    # The unit tests take longest and use half of the job's processors.
    check_side_by_side "pnpm lint" "pnpm typecheck" "pnpm test" "pnpm run --if-present contract:check"
    ;;
esac
case "$part" in
  all) check pnpm run --if-present test:browser ;;
  browser-[0-9]of[0-9]|browser-[0-9]of[0-9][0-9]|browser-[0-9][0-9]of[0-9][0-9])
    group="${part#browser-}"
    # Playwright cuts its list of tests into the parts, and WebKit's tests, which draw on the processor, are its end: with
    # a quarter of the tests the last part took up to a minute and a half longer than the others. These weights, one for
    # each part, share out the time instead (measured 2026-12-23). Playwright fails when their number does not match.
    export PWTEST_SHARD_WEIGHTS=23:25:23:15
    check pnpm run --if-present test:browser "--shard=${group%%of*}/${group#*of}"
    ;;
  checks) ;;
  *) echo "::error::unknown DASHBOARD_PART=${part}" >&2; exit 2 ;;
esac
if [ "${#failed[@]}" -gt 0 ]; then
  printf '== dashboard FAILED: %s check(s) ==\n' "${#failed[@]}"
  printf '  %s\n' "${failed[@]}"
  exit 1
fi
