#!/usr/bin/env bash
# GHA secret-scan: gitleaks from the estate-ci toolbox (verdify-platform#1542). Findings are redacted in the log;
# reviewed false positives are allowlisted in .gitleaks.toml.
# A pull request: every file that its merge with main adds or changes, read whole. All others were read when they came
# in. Every other run, and a pull request that changes the rules or this script: all files of the checked-out tree.
# First, on every run and over all files: the names and places that no secret rule knows (scripts/check-private-names.py),
# and the links between the documents (scripts/check-doc-links.py), which need no job of their own.
set -euo pipefail
failed=0
python3 scripts/check-private-names.py || failed=1  # and go on, so that one run shows both kinds of findings
python3 scripts/check-doc-links.py || failed=1  # every pull request, because the light docs path runs no other check
command -v gitleaks >/dev/null || { echo "secret-scan: gitleaks is not on the runner image" >&2; exit 1; }
gitleaks version
rules="$PWD/.gitleaks.toml"
# The checkout is GitHub's merge commit, and its first parent is main. Where that is missing, all files are read.
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && git diff --quiet HEAD^1 HEAD -- .gitleaks.toml ci/gha/gitleaks.sh; then
  changed="$(mktemp -d)"
  trap 'rm -rf "$changed"' EXIT
  git diff -z --name-only --no-renames --diff-filter=d HEAD^1 HEAD | git checkout-index -z --stdin --prefix="$changed/"
  cd "$changed"
  echo "secret-scan: the $(find . ! -type d | wc -l) files that this pull request adds or changes"
fi
gitleaks dir --redact --no-banner --config "$rules" .
exit "$failed"
