#!/usr/bin/env bash
# psql-verdify.sh: the one way the shell scripts reach the Verdify database (#24).
#
# The library chooses HOW psql is started. The callers pass only psql flags and SQL.
#
#   . "$(dirname "$0")/lib/psql-verdify.sh"            # adjust the relative path
#   verdify_psql -t -A -F '|' -c "SELECT 1"             # one query
#   echo "SELECT 1" | verdify_psql_stdin -t -A -f -     # stdin
#   DB=(); while IFS= read -r arg; do DB+=("$arg"); done < <(verdify_psql_cmd)
#   "${DB[@]}" -t -A -c "SELECT 1"                      # a caller that keeps the command as an array
#
# VERDIFY_DB_BACKEND:
#   (unset)  the production database through kubectl exec, READ ONLY: every session starts with
#            default_transaction_read_only=on, so a script that nobody pointed at production cannot write there.
#   kube     the same database, and the session may write. The firmware targets of the Makefile set it, because
#            the preflight records an accepted override in alert_log.
#   dsn      a bare psql with PG* or DB_HOST, DB_PORT, DB_NAME, DB_USER, POSTGRES_PASSWORD: in the cluster, or a
#            database that the host reaches itself.
#   docker   docker exec into a local container, for a throwaway database on a developer's machine.
# Any other value is an error: nothing is guessed.
# scripts/verdify-db.sh, the front-end for people, has the same default; its flag --write is what "kube" is here.
#
# VERDIFY_PSQL_MODE (docker-exec | direct | kube-exec) is the older name of the same choice and wins if it is set.
#
# Other variables:
#   VERDIFY_DB_CONTAINER    docker container name  (default verdify-timescaledb)
#   VERDIFY_DB_USER         db user                (default verdify)
#   VERDIFY_DB_NAME         db name                (default verdify)
#   VERDIFY_DOCKER_STDIN    1 passes stdin on (exec -i), for piped SQL
#   VERDIFY_KUBECTL         kubectl, or a remote driver of several words such as
#                           "ssh <control-plane node> sudo k3s kubectl"             (default kubectl)
#   VERDIFY_DB_NAMESPACE    namespace              (default verdify-prod)
#   VERDIFY_DB_POD          what to exec into      (default statefulset/verdify-db: its pod, whatever its number)
#   VERDIFY_DB_PGCONTAINER  pod container w/ psql  (default postgres)
#
# The function intentionally does NOT bake -t/-A/-F/-c etc.: callers pass those
# so each site keeps its exact formatting flags.

# Guard against double-sourcing.
if [[ -n "${_VERDIFY_PSQL_LIB_LOADED:-}" ]]; then
    return 0 2>/dev/null || true
fi
_VERDIFY_PSQL_LIB_LOADED=1

# Production is only read unless the caller names a backend.
_VERDIFY_READ_ONLY=0
if [[ -z "${VERDIFY_PSQL_MODE:-}" ]]; then
    case "${VERDIFY_DB_BACKEND:-}" in
        "") VERDIFY_PSQL_MODE="kube-exec"; _VERDIFY_READ_ONLY=1 ;;
        docker|docker-exec) VERDIFY_PSQL_MODE="docker-exec" ;;
        dsn|direct|in-cluster) VERDIFY_PSQL_MODE="direct" ;;
        kube|kubectl|kube-exec) VERDIFY_PSQL_MODE="kube-exec" ;;
        *)
            echo "psql-verdify.sh: unknown VERDIFY_DB_BACKEND='${VERDIFY_DB_BACKEND}' (use docker|dsn|kube)" >&2
            VERDIFY_PSQL_MODE="unknown"
            ;;
    esac
fi
VERDIFY_DB_CONTAINER="${VERDIFY_DB_CONTAINER:-verdify-timescaledb}"
VERDIFY_DB_USER="${VERDIFY_DB_USER:-${DB_USER:-verdify}}"
VERDIFY_DB_NAME="${VERDIFY_DB_NAME:-${DB_NAME:-verdify}}"

VERDIFY_KUBECTL="${VERDIFY_KUBECTL:-kubectl}"
VERDIFY_DB_NAMESPACE="${VERDIFY_DB_NAMESPACE:-verdify-prod}"
VERDIFY_DB_POD="${VERDIFY_DB_POD:-statefulset/verdify-db}"
VERDIFY_DB_PGCONTAINER="${VERDIFY_DB_PGCONTAINER:-postgres}"

# _verdify_kube_pgoptions — the PGOPTIONS of a kubectl exec session: the caller's own, and read only by default.
_verdify_kube_pgoptions() {
    local options
    options="$(_verdify_pgoptions_from_extra "$@")"
    if [[ "$_VERDIFY_READ_ONLY" == "1" ]]; then
        options="${options:+$options }-c default_transaction_read_only=on"
    fi
    printf '%s' "$options"
}

# _verdify_pgoptions_from_extra — pull a `-e PGOPTIONS=...` pair out of the
# docker-extra args a call site passes to verdify_psql_cmd (e.g. the firmware
# preflight's statement_timeout). In docker-exec mode those args are forwarded
# verbatim to `docker exec`; the direct/kube-exec backends have no docker, so we
# translate the PGOPTIONS into an in-band `env PGOPTIONS=...` so the statement
# timeout is NOT silently dropped (the latent bug #254 calls out). Echoes the
# bare PGOPTIONS value (no `-e`/key); empty if none present.
_verdify_pgoptions_from_extra() {
    local prev="" f
    for f in "$@"; do
        if [[ "$prev" == "-e" && "$f" == PGOPTIONS=* ]]; then
            printf '%s' "${f#PGOPTIONS=}"
            return 0
        fi
        prev="$f"
    done
}

# verdify_psql_cmd — print the connection-prefix argv (one token per line) for
# the active mode. Call sites that keep a `DB=(...)` array do:
#     mapfile -t DB < <(verdify_psql_cmd); "${DB[@]}" -t -A -c "SELECT 1"
# Pass extra `docker exec` flags (e.g. -e PGOPTIONS=...) as args; they are
# inserted right after `docker exec` in docker-exec mode and ignored otherwise.
verdify_psql_cmd() {
    local -a docker_extra=("$@")
    case "$VERDIFY_PSQL_MODE" in
        docker-exec)
            printf '%s\n' docker exec
            if [[ "${VERDIFY_DOCKER_STDIN:-0}" == "1" ]]; then
                printf '%s\n' -i
            fi
            local f
            for f in ${docker_extra[@]+"${docker_extra[@]}"}; do
                printf '%s\n' "$f"
            done
            printf '%s\n' "$VERDIFY_DB_CONTAINER" psql -U "$VERDIFY_DB_USER" -d "$VERDIFY_DB_NAME"
            ;;
        direct|in-cluster)
            # Resolve connection from the k3s ConfigMap/Secret contract, falling
            # back to PG* if already set. psql reads PG* env, so export them and
            # emit a bare `psql`.
            export PGHOST="${PGHOST:-${DB_HOST:-localhost}}"
            export PGPORT="${PGPORT:-${DB_PORT:-5432}}"
            export PGDATABASE="${PGDATABASE:-$VERDIFY_DB_NAME}"
            export PGUSER="${PGUSER:-$VERDIFY_DB_USER}"
            if [[ -z "${PGPASSWORD:-}" ]]; then
                if [[ -n "${POSTGRES_PASSWORD:-}" ]]; then
                    export PGPASSWORD="$POSTGRES_PASSWORD"
                elif [[ -n "${DB_PASS:-}" ]]; then
                    export PGPASSWORD="$DB_PASS"
                fi
            fi
            # #254: don't drop a caller's `-e PGOPTIONS=...` (e.g. the planner
            # context statement_timeout). This function is normally consumed by
            # `mapfile < <(verdify_psql_cmd ...)`, so an export here occurs in a
            # process-substitution subshell and cannot reach the eventual psql
            # process. Emit `env PGOPTIONS=... psql` as command argv instead.
            local _pgopt
            _pgopt="$(_verdify_pgoptions_from_extra ${docker_extra[@]+"${docker_extra[@]}"})" || return 2
            if [[ -n "$_pgopt" && -z "${PGOPTIONS:-}" ]]; then
                printf '%s\n' env "PGOPTIONS=${_pgopt}"
            fi
            printf '%s\n' psql
            ;;
        kube-exec)
            # #254: re-home the VM `docker exec verdify-timescaledb psql ...` to
            # `<kubectl> exec [-i] -n <ns> <pod> -c <container> -- psql ...`. The
            # firmware preflight (and any other docker-exec call site) becomes
            # mode-agnostic: only the connection PREFIX changes, the psql flags +
            # SQL the call site appends are untouched. VERDIFY_KUBECTL is word-
            # split so a multi-token remote driver (ssh ... sudo k3s kubectl)
            # works. A `-e PGOPTIONS=...` from docker_extra is translated into an
            # in-pod `env PGOPTIONS=...` so statement_timeout survives.
            # Before the first line is printed: a prefix without its options must never reach a caller.
            local _kpgopt
            _kpgopt="$(_verdify_kube_pgoptions ${docker_extra[@]+"${docker_extra[@]}"})" || return 2
            # shellcheck disable=SC2206  # intentional word-split of the driver
            local -a _kctl=($VERDIFY_KUBECTL)
            printf '%s\n' "${_kctl[@]}"
            printf '%s\n' exec
            if [[ "${VERDIFY_DOCKER_STDIN:-0}" == "1" ]]; then
                printf '%s\n' -i
            fi
            printf '%s\n' -n "$VERDIFY_DB_NAMESPACE" "$VERDIFY_DB_POD" \
                -c "$VERDIFY_DB_PGCONTAINER" --
            if [[ -n "$_kpgopt" ]]; then
                printf '%s\n' env "PGOPTIONS=${_kpgopt}"
            fi
            printf '%s\n' psql -U "$VERDIFY_DB_USER" -d "$VERDIFY_DB_NAME"
            ;;
        *)
            echo "psql-verdify.sh: unknown VERDIFY_PSQL_MODE='$VERDIFY_PSQL_MODE'" >&2
            return 2
            ;;
    esac
}

# verdify_psql — run psql against the Verdify DB in the active mode. All args are
# passed straight to psql (after the connection prefix). stdin is forwarded, so
# heredoc/piped SQL works in docker-exec mode IF VERDIFY_DOCKER_STDIN=1 (or call
# verdify_psql_stdin which sets it for you).
verdify_psql() {
    # No mapfile: the bash of macOS (3.2) does not have it. No prefix means an unknown backend, already reported.
    local -a cmd=()
    local arg
    while IFS= read -r arg; do cmd+=("$arg"); done < <(verdify_psql_cmd)
    [[ ${#cmd[@]} -gt 0 ]] || return 2
    "${cmd[@]}" "$@"
}

# verdify_psql_stdin — like verdify_psql but guarantees the container gets stdin
# (docker exec -i). Use for `... | verdify_psql_stdin -f -` or heredocs.
verdify_psql_stdin() {
    VERDIFY_DOCKER_STDIN=1 verdify_psql "$@"
}

# verdify_psql_cmd_with — print the connection-prefix argv but with extra
# docker-exec flags (e.g. -e PGOPTIONS). Thin wrapper for readability.
verdify_psql_cmd_with() {
    verdify_psql_cmd "$@"
}

# verdify_pg_program_cmd <program> [docker-extra...] — print the connection-prefix
# argv (one token per line) for ANY Postgres client other than psql (pg_dump,
# pg_restore, an interactive shell, ...). Same mode switch as verdify_psql_cmd:
#   docker-exec — docker exec [-i] <container> <program>
#   direct      — exports PG* (so libpq picks up host/port/db/user/password) and
#                 emits a bare <program> name.
# The DB connection flags (-U/-d) are baked in docker-exec mode to match the VM;
# in direct mode they come from PG*, so the caller adds only program flags.
#
#   mapfile -t DUMP < <(verdify_pg_program_cmd pg_dump)
#   "${DUMP[@]}" -Fc verdify > out.dump
verdify_pg_program_cmd() {
    local program="${1:?verdify_pg_program_cmd: program name required}"
    shift
    local -a docker_extra=("$@")
    case "$VERDIFY_PSQL_MODE" in
        docker-exec)
            printf '%s\n' docker exec
            if [[ "${VERDIFY_DOCKER_STDIN:-0}" == "1" ]]; then
                printf '%s\n' -i
            fi
            if [[ "${VERDIFY_DOCKER_TTY:-0}" == "1" ]]; then
                printf '%s\n' -t
            fi
            local f
            for f in ${docker_extra[@]+"${docker_extra[@]}"}; do
                printf '%s\n' "$f"
            done
            printf '%s\n' "$VERDIFY_DB_CONTAINER" "$program" -U "$VERDIFY_DB_USER" -d "$VERDIFY_DB_NAME"
            ;;
        direct|in-cluster)
            # Reuse the PG* export side-effect from verdify_psql_cmd, then emit a
            # bare program name. libpq clients (pg_dump etc.) read PG*.
            verdify_psql_cmd >/dev/null || return $?
            printf '%s\n' "$program"
            ;;
        kube-exec)
            # #254: `<kubectl> exec [-i][-t] -n <ns> <pod> -c <container> --
            # <program> -U <user> -d <db>`. -U/-d baked to match the docker-exec
            # contract (the pod's libpq has no PG* from the caller's host).
            # Before the first line is printed: a prefix without its options must never reach a caller.
            local _kpgopt
            _kpgopt="$(_verdify_kube_pgoptions ${docker_extra[@]+"${docker_extra[@]}"})" || return 2
            local -a _kctl=($VERDIFY_KUBECTL)
            printf '%s\n' "${_kctl[@]}"
            printf '%s\n' exec
            if [[ "${VERDIFY_DOCKER_STDIN:-0}" == "1" ]]; then
                printf '%s\n' -i
            fi
            if [[ "${VERDIFY_DOCKER_TTY:-0}" == "1" ]]; then
                printf '%s\n' -t
            fi
            printf '%s\n' -n "$VERDIFY_DB_NAMESPACE" "$VERDIFY_DB_POD" \
                -c "$VERDIFY_DB_PGCONTAINER" --
            if [[ -n "$_kpgopt" ]]; then
                printf '%s\n' env "PGOPTIONS=${_kpgopt}"
            fi
            printf '%s\n' "$program" -U "$VERDIFY_DB_USER" -d "$VERDIFY_DB_NAME"
            ;;
        *)
            echo "psql-verdify.sh: unknown VERDIFY_PSQL_MODE='$VERDIFY_PSQL_MODE'" >&2
            return 2
            ;;
    esac
}
