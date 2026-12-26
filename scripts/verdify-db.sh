#!/usr/bin/env bash
# Direct psql access to the Verdify TimescaleDBs from any kubectl host
# (laptop-root's MacBook, an agent pod, CI) — no VPN, no LB exposure, no
# credentials on disk. Two modes:
#
#   scripts/verdify-db.sh prod [--write] [psql args...]
#       kubectl-exec psql inside the pod of StatefulSet verdify-db (auth happens in-pod;
#       no password ever leaves the cluster). Interactive when run from a TTY
#       with no args, one-shot otherwise:
#         scripts/verdify-db.sh prod -c "SELECT count(*) FROM climate;"
#         scripts/verdify-db.sh prod  -t -A -c "SELECT max(ts) FROM climate;"
#       The session is READ ONLY (default_transaction_read_only=on), whichever way the SQL comes: -c, a file on stdin or
#       typed. PostgreSQL then refuses every change of data or schema. --write, right after "prod", opens a session that
#       may write:
#         scripts/verdify-db.sh prod --write -v ON_ERROR_STOP=1 < change.sql
#       It is a guard against a mistake and not a permission: SQL that turns the setting off can write. Connection
#       options (-d "dbname=... options=...") would replace the setting, so they need --write.
#
#   scripts/verdify-db.sh prod --tunnel [localport]
#       Foreground kubectl port-forward for tools that need a real TCP socket
#       (psycopg/pandas/DBeaver). Default localport 5433. This script cannot make a tunnel read only: each client
#       decides for itself, and may write unless it sets PGOPTIONS as the printed line does. kubectl port-forward
#       rides the kubelet/API-server channel,
#       so the in-cluster default-deny NetworkPolicies do not apply to it.
#       Fetch the password into your client env WITHOUT printing it:
#         export PGPASSWORD="$(kubectl -n verdify-prod get secret \
#           verdify-app-secrets -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)"
#
# The DB identity is db=verdify user=verdify, password in k8s Secret
# verdify-app-secrets/POSTGRES_PASSWORD. The dev DB/overlay is retired; prod is
# the only supported target and shares the box with the live greenhouse write path.
#
# Related: scripts/lib/psql-verdify.sh is the same transport for the shell scripts, with the same read-only default;
# there VERDIFY_DB_BACKEND=kube is what --write is here. This wrapper is the human/analysis front-end.
set -euo pipefail

usage() {
  cat >&2 <<USAGE
usage: $0 [prod] [--write] [psql args...]
       $0 [prod] --tunnel [localport]

The psql session is read only: -c, a file on stdin and typed SQL alike. --write opens one that may write.
--tunnel is a plain port-forward, which this script cannot make read only: a client on it may write unless it sets
PGOPTIONS='-c default_transaction_read_only=on'.
USAGE
  exit 2
}

ENV="prod"
case "${1:-}" in
  prod) ENV="$1"; shift ;;
  dev)
    echo "verdify-dev is retired; use prod." >&2
    exit 2
    ;;
  -h|--help) usage ;;
esac
NS="verdify-${ENV}"
READ_ONLY="-c default_transaction_read_only=on"

if [ "${1:-}" = "--tunnel" ]; then
  if [ -n "${2:-}" ]; then PORT="$2"; else PORT=5433; fi
  echo "Port-forwarding ${NS}/svc/verdify-db -> localhost:${PORT}  (Ctrl-C to stop)" >&2
  echo "Connect:  PGOPTIONS='${READ_ONLY}' psql -h localhost -p ${PORT} -U verdify -d verdify" >&2
  echo "          Without PGOPTIONS the session may write: the tunnel itself is not read only." >&2
  echo "Password: export PGPASSWORD=\"\$(kubectl -n ${NS} get secret verdify-app-secrets -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)\"" >&2
  exec kubectl -n "$NS" port-forward svc/verdify-db "${PORT}:5432"
fi

SESSION=(env "PGOPTIONS=${READ_ONLY}")
if [ "${1:-}" = "--write" ]; then
  shift
  [ "${1:-}" != "--tunnel" ] || usage
  SESSION=()
else
  # libpq takes the options of a connection string INSTEAD of PGOPTIONS, so the session could write.
  for arg in "$@"; do
    if [[ "$arg" =~ (^|[^A-Za-z0-9_])options[[:space:]]*= ]]; then
      echo "$0: connection options replace the read-only setting; name --write after \"prod\" to use them" >&2
      exit 2
    fi
  done
fi

TTY_FLAGS=()
if [ -t 0 ] && [ -t 1 ]; then
  TTY_FLAGS=(-it)
elif [ ! -t 0 ]; then
  TTY_FLAGS=(-i)
fi
exec kubectl exec "${TTY_FLAGS[@]+"${TTY_FLAGS[@]}"}" -n "$NS" statefulset/verdify-db -c postgres -- \
  "${SESSION[@]+"${SESSION[@]}"}" psql -U verdify -d verdify "$@"
