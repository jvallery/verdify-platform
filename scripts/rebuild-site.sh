#!/usr/bin/env bash
# rebuild-site.sh — Quartz build + low-downtime publish.
# Invoked by lab-publish-k3s.sh, which runs once at a time.
#
# Builds happen outside the live `public/` directory, so the previous complete
# site stays in place while Quartz works. A successful candidate is then
# atomically exchanged with the live directory, avoiding partial trees and the
# Quartz clear-and-rebuild 404 window.

set -euo pipefail

SITE_RUNTIME=${VERDIFY_SITE_RUNTIME:?}
SITE_CONTENT=${VERDIFY_SITE_CONTENT:?}
LIVE_PUBLIC=${VERDIFY_SITE_PUBLIC:?}
SCRIPT_ROOT=${VERDIFY_SCRIPT_ROOT:?}
PYTHON=${PYTHON:-python3}
PUBLIC_OUTPUT_GUARD=${VERDIFY_PUBLIC_OUTPUT_GUARD:-"$SCRIPT_ROOT/check-public-output.py"}
PUBLIC_OUTPUT_REPORT=${VERDIFY_PUBLIC_OUTPUT_BUILD_REPORT:?}
ATOMIC_PROMOTER="$SCRIPT_ROOT/atomic-promote-directory.py"
# The bounded guard timeout is the publish backpressure guard. Its default
# keeps real headroom over the measured worst case (125.06s for the 1,184-file
# stage tree in docs/reviews/public-output-guard-performance-2026-07-11.md):
# the timeout stays fail-closed, but it must not SIGKILL a legitimate
# full-tree scan as the public tree grows.
PUBLIC_OUTPUT_GUARD_TIMEOUT=${VERDIFY_PUBLIC_OUTPUT_GUARD_TIMEOUT:-300}
STALE_CANDIDATE_MIN_AGE=${VERDIFY_STALE_CANDIDATE_MIN_AGE:-3600}
if ! [[ "$PUBLIC_OUTPUT_GUARD_TIMEOUT" =~ ^[0-9]+$ ]] \
    || ((PUBLIC_OUTPUT_GUARD_TIMEOUT < 30 || PUBLIC_OUTPUT_GUARD_TIMEOUT > 600)); then
    echo "public-output guard timeout must be between 30 and 600 seconds" >&2
    exit 2
fi
if ! [[ "$STALE_CANDIDATE_MIN_AGE" =~ ^[0-9]+$ ]] \
    || ((STALE_CANDIDATE_MIN_AGE < 300 || STALE_CANDIDATE_MIN_AGE > 86400)); then
    echo "stale candidate age must be between 300 and 86400 seconds" >&2
    exit 2
fi

echo "$(date -Is) rebuild starting"
live_parent="$(dirname "$LIVE_PUBLIC")"
live_name="$(basename "$LIVE_PUBLIC")"
if ! "$PYTHON" "$ATOMIC_PROMOTER" \
    --cleanup-stale "$LIVE_PUBLIC" \
    --min-age-seconds "$STALE_CANDIDATE_MIN_AGE"; then
    echo "$(date -Is) stale candidate recovery FAILED"
    exit 1
fi
staging=""
discard_staging() {
    if [ -n "${staging:-}" ]; then
        "$PYTHON" "$ATOMIC_PROMOTER" --discard-candidate "$staging" >/dev/null 2>&1 || true
    fi
}
trap discard_staging EXIT

cd "$SITE_RUNTIME"
build_ok=false
for attempt in 1 2; do
    if [ -n "$staging" ]; then
        discard_staging
    fi
    staging="$(mktemp -d "$live_parent/.${live_name}.candidate.XXXXXXXX")"
    if node ./quartz/bootstrap-cli.mjs build --directory "$SITE_CONTENT" --output "$staging" 2>&1 | tail -5; then
        if [ -f "$staging/index.html" ]; then
            build_ok=true
            break
        fi
        echo "$(date -Is) quartz build attempt $attempt FAILED — staging index.html missing"
    else
        echo "$(date -Is) quartz build attempt $attempt FAILED"
    fi
    if [ "$attempt" -lt 2 ]; then
        echo "$(date -Is) retrying quartz build after transient failure"
        sleep 5
    fi
done
if [ "$build_ok" != true ]; then
    echo "$(date -Is) quartz build FAILED"
    exit 1
fi

# Quartz builds directly into a private same-filesystem candidate. The
# guard keeps that exact directory descriptor and its parent open from
# scan through descriptor-relative promotion; there is no post-scan
# copy or separate pathname-based promoter handoff.
if ! timeout --kill-after=10s "${PUBLIC_OUTPUT_GUARD_TIMEOUT}s" \
    "$PYTHON" "$PUBLIC_OUTPUT_GUARD" \
        --root "$staging" \
        --json-report "$PUBLIC_OUTPUT_REPORT" \
        --promote-to "$LIVE_PUBLIC"; then
    echo "$(date -Is) public-output guard FAILED — live public tree unchanged"
    # The guard descriptor-cleans only the inode it scanned. A timeout
    # or rejected pathname swap is left for age/identity-gated recovery;
    # the shell must never rm a possibly substituted pathname.
    staging=""
    exit 1
fi
# Normal promotion descriptor-cleans the retired live tree. A SIGKILL
# between exchange and cleanup intentionally leaves the old tree under
# this candidate name for age/identity-gated startup recovery.
staging=""

pages=$(find "$LIVE_PUBLIC" -name '*.html' | wc -l)
echo "$(date -Is) rebuild complete — $pages pages emitted"
