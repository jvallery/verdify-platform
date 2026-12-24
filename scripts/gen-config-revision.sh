#!/usr/bin/env bash
# gen-config-revision.sh — restarts the pods that read verdify-config when it changes (#587).
#
# WHY: api, mcp, ingestor and setpoint-server read the ConfigMap verdify-config
# through envFrom. An edit of the ConfigMap restarts no pod, so a new value would
# wait for the next unrelated rollout. This script writes a hash of the ConfigMap's
# sources as the annotation `verdify.io/config-revision` into the pod templates of
# these four. An edit then changes the templates, and the next Argo CD sync
# restarts exactly these pods.
#
# HASH INPUT (canonical, no argument): the base ConfigMap and every overlay file
# that patches verdify-config, found by content, sorted, hashed with sha256sum.
# Production's own values stand in such patches (overlays/prod), so an edit there
# changes the revision too. All overlays share one revision. A sync is started by
# hand, and the ingestor keeps its single-writer Recreate strategy.
#
# USAGE:
#   scripts/gen-config-revision.sh                 # rewrite annotations in place (idempotent)
#   scripts/gen-config-revision.sh --check         # CI gate: fail if annotations are stale
#   scripts/gen-config-revision.sh --print         # print the canonical revision
#   scripts/gen-config-revision.sh --print prod    # print a revision scoped to base + one
#                                                  # overlay's config patches (rollout
#                                                  # verification aid; scoped values are
#                                                  # NEVER written — the committed value is
#                                                  # always the canonical all-overlay hash)
#
# CI: tests/test_21_config_revision.py and the scripts/ci-local.sh step run
# `--check`, so a verdify-config edit without the annotation bump fails CI.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BASE_CM="deploy/k8s/base/configmap.yaml"
OVERLAY_DIR="deploy/k8s/overlays"

# Pod templates carrying the annotation (the long-running envFrom consumers).
# migration-job / lab-publisher are Jobs/CronJobs — they read
# the ConfigMap fresh at each run, so they need no rollout trigger.
ANNOTATED_FILES=(
  "deploy/k8s/base/api-deployment.yaml"
  "deploy/k8s/base/mcp-deployment.yaml"
  "deploy/k8s/base/ingestor-deployment.yaml"
  "deploy/k8s/components/setpoint-server/setpoint-server.yaml"
)

ANNOTATION="verdify.io/config-revision"

mode="write"
overlays=()
for arg in "$@"; do
  case "$arg" in
    --check) mode="check" ;;
    --print) mode="print" ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    *) overlays+=("$arg") ;;
  esac
done

# Discover verdify-config patch ConfigMaps by content: standalone ConfigMap
# docs named verdify-config directly under an overlay dir. Deployment patches
# that merely *reference* the ConfigMap (configMapRef) are excluded by the
# `kind: ConfigMap` requirement.
discover_patches() {
  local dir="$1"
  grep -rl --include='*.yaml' '^  name: verdify-config$' "$dir" 2>/dev/null \
    | while read -r f; do
        grep -q '^kind: ConfigMap$' "$f" && echo "$f"
      done
}

inputs=("$BASE_CM")
if [ "${#overlays[@]}" -eq 0 ]; then
  scope_dirs=("$OVERLAY_DIR")
else
  scope_dirs=()
  for o in "${overlays[@]}"; do
    d="$OVERLAY_DIR/$o"
    [ -d "$d" ] || { echo "ERROR: no such overlay: $o ($d)" >&2; exit 2; }
    scope_dirs+=("$d")
  done
fi
for d in "${scope_dirs[@]}"; do
  while IFS= read -r f; do inputs+=("$f"); done < <(discover_patches "$d")
done

# Deterministic order + repo-relative paths inside the hashed text.
mapfile -t inputs < <(printf '%s\n' "${inputs[@]}" | LC_ALL=C sort -u)

revision="$(sha256sum "${inputs[@]}" | sha256sum | cut -c1-12)"

if [ "$mode" = "print" ]; then
  echo "$revision"
  exit 0
fi

if [ "${#overlays[@]}" -gt 0 ]; then
  echo "ERROR: overlay-scoped invocation is --print only; the committed" >&2
  echo "annotation is always the canonical all-overlay hash (run with no args)." >&2
  exit 2
fi

status=0
for f in "${ANNOTATED_FILES[@]}"; do
  if ! grep -q "$ANNOTATION" "$f"; then
    echo "ERROR: $f is missing the $ANNOTATION pod-template annotation" >&2
    status=1
    continue
  fi
  mapfile -t current_revisions < <(
    grep -o "$ANNOTATION: \"[0-9a-f]*\"" "$f" | cut -d'"' -f2
  )
  stale=0
  for current in "${current_revisions[@]}"; do
    [ "$current" = "$revision" ] || stale=1
  done
  if [ "$stale" -eq 0 ]; then
    continue
  fi
  if [ "$mode" = "check" ]; then
    echo "STALE: $f has $ANNOTATION values [${current_revisions[*]}], expected only \"$revision\"" >&2
    status=1
  else
    # An explicit backup suffix works with both GNU and BSD sed; the bare
    # `-i -E` form makes BSD sed parse `-E` as the backup suffix.
    sed -i.bak -E "s|($ANNOTATION: )\"[0-9a-f]*\"|\\1\"$revision\"|" "$f"
    rm -f -- "$f.bak"
    echo "updated $f -> $revision"
  fi
done

if [ "$mode" = "check" ] && [ "$status" -ne 0 ]; then
  echo "" >&2
  echo "verdify-config sources changed without a config-revision bump." >&2
  echo "Fix: scripts/gen-config-revision.sh  (then commit the annotation updates)" >&2
fi
[ "$mode" = "check" ] && [ "$status" -eq 0 ] && echo "config-revision OK ($revision)"
exit "$status"
