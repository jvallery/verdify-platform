#!/usr/bin/env bash
# lab-publish-k3s.sh - builds lab.verdify.ai inside the cluster and publishes it.
#
# It reads three sources and never writes to one of them:
#   $LAB_PAGES_DIR  the pages, from Git (ConfigMap verdify-lab-pages, made from deploy/k8s/lab-content)
#   the database    the publisher's own schema (lab-export-csv.py, lab-numbers.py)
#   $PHOTOS_URI     the photos, in the object store
# Its last step uploads the finished site as one object to the public bucket. That is its only upload, so a run that
# fails before it leaves the site published last as it is. docs/runbooks/lab-content-pipeline.md has the whole way.
set -euo pipefail

: "${LAB_S3_BUCKET:?set LAB_S3_BUCKET in the verdify-lab-publisher-s3 Secret}"

export PATH="/opt/venv/bin:${PATH}"
export PYTHONPATH="${PYTHONPATH:-/app}"
export PYTHON="${PYTHON:-/opt/venv/bin/python}"
export VERDIFY_SCRIPT_ROOT="${VERDIFY_SCRIPT_ROOT:-/app/scripts}"

PAGES_DIR="${LAB_PAGES_DIR:-/pages}"
PHOTOS_URI="s3://${LAB_S3_BUCKET}/${LAB_S3_PREFIX:-lab}/photos"
ENDPOINT_URL="${LAB_S3_ENDPOINT_URL:-${AWS_ENDPOINT_URL:-}}"
WORK_ROOT="${LAB_WORK_ROOT:-/work/publisher}"
PUBLIC_DIR="$WORK_ROOT/public"
STATE_DIR="$WORK_ROOT/state"
SITE_RUNTIME="${LAB_SITE_RUNTIME:-/opt/verdify-site}"
SITE_SOURCE="${VERDIFY_SITE_SOURCE:-/app/site}"
BUILD_SCRIPT="${LAB_BUILD_SCRIPT:-$VERDIFY_SCRIPT_ROOT/rebuild-site.sh}"
GUARD="${VERDIFY_PUBLIC_OUTPUT_GUARD:-$VERDIFY_SCRIPT_ROOT/check-public-output.py}"
CACHE_PYTHON="${VERDIFY_CACHE_PYTHON:-python3}"
CACHE_LOCK_HELPER="${VERDIFY_CACHE_LOCK_HELPER:-$VERDIFY_SCRIPT_ROOT/prepare-lab-cache-lock.py}"

DATABASE_TIMEOUT=180
PHOTOS_TIMEOUT=60
GUARD_TIMEOUT=120
BUILD_TIMEOUT=300
WINDOW_CLOSED_RC=3
LOCKED_RC=75

receipt() {
  "$CACHE_PYTHON" "$VERDIFY_SCRIPT_ROOT/lab-publish-receipt.py" "$@" --state-dir "$STATE_DIR"
}

# One run at a time, and never beside prepare-lab-cache, which takes the same lock. The helper opens the lock file
# without following a link and starts this script again with the lock on descriptor 8.
if [[ "${VERDIFY_CACHE_LOCK_HELD_FD:-}" != 8 ]]; then
  rc=0
  "$CACHE_PYTHON" "$CACHE_LOCK_HELPER" --root "$WORK_ROOT" --fd 8 --nonblocking \
    --busy-exit-code "$LOCKED_RC" --busy-message "Lab publish skipped class=active_cache_contention" \
    -- bash "$0" || rc=$?
  case "$rc" in
    "$LOCKED_RC") receipt contention || echo "Lab publisher contention receipt failed" >&2 ;;
    # Nothing was uploaded, and the next run comes within the hour: a failure only once the last publication is old.
    "$WINDOW_CLOSED_RC") if receipt recent; then rc=0; fi ;;
  esac
  exit "$rc"
fi
if ! "$CACHE_PYTHON" "$CACHE_LOCK_HELPER" --root "$WORK_ROOT" --fd 8 --verify-held >/dev/null 2>&1; then
  echo "Lab cache lock initialization failed" >&2
  exit 2
fi

RECORDED=0
# Ends the run. CLASS is a fixed word for the log and the receipt.
fail() { # CLASS [EXIT_CODE]
  receipt failure --class "$1" || echo "Lab publisher failure receipt failed" >&2
  RECORDED=1
  echo "Lab publish ended class=$1; the site published last stays up" >&2
  exit "${2:-1}"
}

on_exit() {
  local rc=$?
  rm -rf -- "$RUN_DIR"
  if [[ "$rc" -ne 0 && "$RECORDED" -eq 0 ]]; then receipt failure --class unexpected_failure || true; fi
}

# The tables behind the views are refreshed at :02 and :32; a refresh may start two minutes late and take five. So a
# script may read the database from :10 to :31 and from :40 to :01. Its time limit ends it there: 10 s for the KILL and
# 45 s for the last statement on the server are over before the next refresh starts.
from_database() { # CLASS SCRIPT [ARGUMENT...]
  local class="$1" script="$2" left limit rc=0
  shift 2
  left=$((1260 - ($(date -u +%s) - 600) % 1800))
  limit=$((left < DATABASE_TIMEOUT ? left : DATABASE_TIMEOUT))
  if ((left > 0)); then
    timeout --kill-after=10s "${limit}s" "$PYTHON" "$VERDIFY_SCRIPT_ROOT/$script" "$@" || rc=$?
  fi
  if ((left <= 0 || (limit == left && (rc == 124 || rc == 137)))); then
    echo "The database is open to this job from :10 to :31 and from :40 to :01 of the hour" >&2
    fail database_window_closed "$WINDOW_CLOSED_RC"
  fi
  if ((rc != 0)); then fail "$class"; fi
}

# The tool's own words name the endpoint and the bucket, so only a class of its error goes into the log.
s3_error_class() { # REPORT EXIT_CODE
  if [[ "$2" -eq 124 || "$2" -eq 137 ]] || grep -Eqi 'timed? ?out|timeout' "$1"; then
    echo timeout
  elif grep -Eqi 'AccessDenied|InvalidAccessKeyId|SignatureDoesNotMatch|Forbidden|(^|[^0-9])(401|403)([^0-9]|$)|permission' "$1"; then
    echo credentials_permission
  elif grep -Eqi 'Could not connect to the endpoint|Name or service not known|Temporary failure in name resolution|No such host|nodename nor servname' "$1"; then
    echo dns
  else
    echo unavailable
  fi
}

# Copies the photos that a page or the head of every page (the share picture) names. No other file leaves the store.
get_photos() {
  local dir="$SOURCE_DIR/static/photos" report="$RUN_DIR/s3-error" class="" attempt photo rc
  local -a photos missing=() filters=(--exclude '*')
  mapfile -t photos < <(grep -rohE '/static/photos/[A-Za-z0-9._-]+' "$SOURCE_DIR" \
    "$SITE_SOURCE/quartz/components/Head.tsx" | sed 's|.*/||' | sort -u)
  for photo in "${photos[@]}"; do filters+=(--include "$photo"); done
  for attempt in 1 2; do
    rc=0
    timeout --kill-after=5s "${PHOTOS_TIMEOUT}s" aws ${ENDPOINT_URL:+--endpoint-url "$ENDPOINT_URL"} s3 sync \
      "$PHOTOS_URI/" "$dir/" --only-show-errors "${filters[@]}" 2>"$report" || rc=$?
    if ((rc == 0)); then break; fi
    class="$(s3_error_class "$report" "$rc")"
    echo "Lab photos attempt ${attempt}/2 failed class=${class}" >&2
    if ((attempt == 1)); then sleep 2; fi
  done
  for photo in "${photos[@]}"; do
    if [[ ! -s "$dir/$photo" ]]; then missing+=("$photo"); fi
  done
  if ((${#missing[@]})); then echo "Lab photos not copied: ${missing[*]}" >&2; fi
  if ((rc != 0)); then fail "photos_${class}"; fi
  if ((${#missing[@]})); then fail photo_missing; fi
}

# Everything this run makes besides the built site, gone when it ends.
RUN_DIR="$(mktemp -d "${LAB_PUBLIC_SCRATCH:-/tmp}/lab-run.XXXXXX")"
SOURCE_DIR="$RUN_DIR/content"
trap on_exit EXIT
receipt start
[[ -n "${LAB_PUBLIC_BUCKET:-}" ]] || fail public_generation_configuration

export PGHOST="${PGHOST:-${DB_HOST:-verdify-db}}"
export PGPORT="${PGPORT:-${DB_PORT:-5432}}"
export PGDATABASE="${PGDATABASE:-${DB_NAME:-verdify}}"
export PGUSER="${PGUSER:-${DB_USER:-verdify}}"
export PGPASSWORD="${PGPASSWORD:-${POSTGRES_PASSWORD:-${DB_PASS:-}}}"
from_database data_files lab-export-csv.py --out "$SOURCE_DIR/static/data"
from_database numbers lab-numbers.py --pages "$PAGES_DIR" --out "$SOURCE_DIR" --data "$SOURCE_DIR/static/data"
echo "Lab publish numbers done seconds=${SECONDS}"
get_photos
timeout --kill-after=10s "${GUARD_TIMEOUT}s" "$PYTHON" "$GUARD" --root "$SOURCE_DIR" \
  --json-report "$STATE_DIR/public-output-source-report.json" || fail source_guard

# Quartz builds beside the public tree of the last run. The output guard scans the result and puts it in its place.
ln -sfn "$SOURCE_DIR" "$SITE_RUNTIME/content"
export VERDIFY_SITE_SOURCE="$SITE_SOURCE"
export VERDIFY_SITE_RUNTIME="$SITE_RUNTIME"
export VERDIFY_SITE_PUBLIC="$PUBLIC_DIR"
export VERDIFY_SITE_BUILD_ROOT="$WORK_ROOT/builds"
export VERDIFY_SITE_BUILD_LOG="$STATE_DIR/site-build.log"
export VERDIFY_SITE_BUILD_LOCK="$WORK_ROOT/locks/site-build.lock"
export VERDIFY_SITE_BUILD_LOCKED_RC="$LOCKED_RC"
export VERDIFY_SITE_BUILD_MARKER="$STATE_DIR/site-build-last-run"
export VERDIFY_PUBLIC_OUTPUT_BUILD_REPORT="$STATE_DIR/public-output-build-report.json"
timeout --kill-after=10s "${BUILD_TIMEOUT}s" "$BUILD_SCRIPT" || fail build_or_output_guard
echo "Lab publish build done seconds=${SECONDS}"

receipt success --content-dir "$SOURCE_DIR" --public-dir "$PUBLIC_DIR" --public-manifest "$RUN_DIR/public.json" \
  --source-uri configmap:verdify-lab-pages --candidate "$RUN_DIR/receipt.json" || fail invalid_receipt
"$PYTHON" "$VERDIFY_SCRIPT_ROOT/lab-public-transfer.py" publish --root "$WORK_ROOT" \
  --manifest "$RUN_DIR/public.json" --receipt "$RUN_DIR/receipt.json" --scratch "$RUN_DIR" ||
  fail public_generation_upload
receipt commit --candidate "$RUN_DIR/receipt.json" || fail receipt_commit
echo "Lab publish complete seconds=${SECONDS}"
