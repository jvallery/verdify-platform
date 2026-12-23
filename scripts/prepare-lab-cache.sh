#!/usr/bin/env bash
# Check the publisher's work folder and the site of the last run before a run.
#
# The persistent wrapper lock keeps it apart from the publisher's scan/promote phase.
set -euo pipefail

ORIGINAL_ARGS=("$@")
ROOT="/work/publisher"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --root)
      ROOT="$2"
      shift 2
      ;;
    *)
      echo "unsupported Lab cache initialization argument" >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PUBLIC_OUTPUT_GUARD="${VERDIFY_PUBLIC_OUTPUT_GUARD:-/usr/local/bin/check-public-output}"
if [[ ! -f "$PUBLIC_OUTPUT_GUARD" && -f "$SCRIPT_DIR/check-public-output.py" ]]; then
  PUBLIC_OUTPUT_GUARD="$SCRIPT_DIR/check-public-output.py"
fi
PUBLIC_OUTPUT_PYTHON="${VERDIFY_PUBLIC_OUTPUT_PYTHON:-${PYTHON:-python3}}"
CACHE_PYTHON="${VERDIFY_CACHE_PYTHON:-python3}"
CACHE_LOCK_HELPER="${VERDIFY_CACHE_LOCK_HELPER:-/usr/local/bin/prepare-lab-cache-lock}"
if [[ ! -f "$CACHE_LOCK_HELPER" && -f "$SCRIPT_DIR/prepare-lab-cache-lock.py" ]]; then
  CACHE_LOCK_HELPER="$SCRIPT_DIR/prepare-lab-cache-lock.py"
fi
PUBLIC_OUTPUT_GUARD_TIMEOUT="${VERDIFY_PUBLIC_OUTPUT_GUARD_TIMEOUT:-300}"
if ! [[ "$PUBLIC_OUTPUT_GUARD_TIMEOUT" =~ ^[0-9]+$ ]] \
    || ((PUBLIC_OUTPUT_GUARD_TIMEOUT < 30 || PUBLIC_OUTPUT_GUARD_TIMEOUT > 600)); then
  echo "Lab cache public validation configuration failed" >&2
  exit 2
fi

umask 077

READY="$ROOT/.layout-v2-scanned-ready"
PUBLIC="$ROOT/public"

if [[ ! -f "$CACHE_LOCK_HELPER" ]]; then
  echo "Lab cache lock initialization failed" >&2
  exit 2
fi
if [[ "${VERDIFY_CACHE_LOCK_HELD_FD:-}" != "9" ]]; then
  exec "$CACHE_PYTHON" "$CACHE_LOCK_HELPER" \
    --root "$ROOT" \
    --fd 9 \
    -- \
    bash "$0" "${ORIGINAL_ARGS[@]}"
fi
if ! "$CACHE_PYTHON" "$CACHE_LOCK_HELPER" --root "$ROOT" --fd 9 --verify-held >/dev/null 2>&1; then
  echo "Lab cache lock initialization failed" >&2
  exit 2
fi

SCAN_COUNT=0
SCAN_SECONDS=0
INIT_STARTED=$SECONDS

validate_public_tree() {
  local scan_started=$SECONDS
  local source="$1"
  local diagnostic="${2:-Lab cache public tree validation failed}"
  local attestation="${3:-}"
  local -a guard_args=(--root "$source")

  if [[ -n "$attestation" ]]; then
    guard_args+=(--attestation-report "$attestation")
  fi

  if [[ ! -f "$PUBLIC_OUTPUT_GUARD" ]] \
      || ! timeout --kill-after=5s "${PUBLIC_OUTPUT_GUARD_TIMEOUT}s" \
        "$PUBLIC_OUTPUT_PYTHON" "$PUBLIC_OUTPUT_GUARD" "${guard_args[@]}" >/dev/null 2>&1; then
    if [[ -n "$attestation" ]]; then
      rm -f -- "$attestation"
    fi
    echo "$diagnostic" >&2
    return 1
  fi
  if [[ -n "$attestation" ]] && ! "$CACHE_PYTHON" -c '
import json
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
raw = path.read_text(encoding="utf-8")
value = json.loads(raw, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
expected = {"contract", "root_identity", "schema_version", "tree_digest"}
if not isinstance(value, dict) or set(value) != expected:
    raise ValueError
if value["contract"] != "verdify.public-output-layout-attestation" or value["schema_version"] != 1:
    raise ValueError
if not all(re.fullmatch(r"sha256:[0-9a-f]{64}", value[key]) for key in ("root_identity", "tree_digest")):
    raise ValueError
canonical = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
if raw != canonical:
    raise ValueError
' "$attestation" >/dev/null 2>&1; then
    rm -f -- "$attestation"
    echo "$diagnostic" >&2
    return 1
  fi
  SCAN_COUNT=$((SCAN_COUNT + 1))
  SCAN_SECONDS=$((SCAN_SECONDS + SECONDS - scan_started))
}

require_real_directory() {
  local path="$1"
  local diagnostic="$2"

  if [[ -L "$path" || ! -d "$path" ]]; then
    echo "$diagnostic" >&2
    return 1
  fi
}

chmod_public_directory() {
  if ! "$CACHE_PYTHON" -c '
import os
import stat
import sys

flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
descriptor = os.open(sys.argv[1], flags)
try:
    if stat.S_IMODE(os.fstat(descriptor).st_mode) != 0o755:
        os.fchmod(descriptor, 0o755)
finally:
    os.close(descriptor)
' "$PUBLIC" >/dev/null 2>&1; then
    echo "Lab cache public root is not a directory" >&2
    return 1
  fi
}

# The marker records layout state only.  It is never consulted as content trust:
# every invocation rescans the current public tree and atomically refreshes the
# marker with the scanner's root identity plus canonical inventory digest.
if [[ ! -L "$PUBLIC" && ! -e "$PUBLIC" ]]; then
  mkdir -- "$PUBLIC"
fi
require_real_directory "$PUBLIC" "Lab cache public root is not a directory"
chmod_public_directory

# Validate the exact current pathname before success.  Any permission change
# used an O_NOFOLLOW directory descriptor;
# this final pass binds the marker to the final served state.
require_real_directory "$PUBLIC" "Lab cache public root is not a directory"
ready_tmp="$(mktemp "$ROOT/.layout-v2-scanned-ready.XXXXXX")"
validate_public_tree "$PUBLIC" "Lab cache public tree validation failed" "$ready_tmp"

# Do not certify an empty cache.
if [[ ! -L "$PUBLIC/index.html" && -f "$PUBLIC/index.html" ]]; then
  chmod 0600 "$ready_tmp"
  mv -f -- "$ready_tmp" "$READY"
else
  rm -f -- "$ready_tmp" "$READY"
fi

# Emit only fixed phase names and integer durations; never tree paths/content.
printf "Lab cache initialization: scans=%s scan_seconds=%s total_seconds=%s\n" \
  "$SCAN_COUNT" "$SCAN_SECONDS" "$((SECONDS - INIT_STARTED))"
