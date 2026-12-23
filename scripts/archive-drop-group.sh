#!/usr/bin/env bash
# archive-drop-group.sh: the checksummed archive of the objects a drop migration removes (#1700).
#
# A dropped table comes back only from its archive, so every drop migration ships with one, recorded in
# docs/runbooks/drop-archives.md (scripts/check-drop-archives.py refuses a drop migration without its row).
# A migration that takes the older rows out of tables that stay (342) archives those tables the same way. Rows keep
# arriving in them, so snapshot.txt and the log say up to which moment the archive is complete.
# The layout is the one of the migration 316 archive (docs/runbooks/phase4-drop-316-restore.md):
#
#   archive/phase4-drops-<label>-<UTC date>/   on the verdify-db-dumps volume
#     tables.dump                 pg_dump -Fc of the tables (schema, data, owners and grants)
#     hypertable-<table>.csv.gz   the chunk data of each hypertable (CSV with a header)
#     views.sql                   schema-only pg_dump of the views and materialized views
#     functions.sql               pg_get_functiondef of each function, then its owner and ACL as a comment line
#     roles.sql                   the named roles from pg_dumpall --roles-only, without passwords
#     counts.tsv                  count(*) per table in the snapshot (expected-counts.tsv when counts were given)
#     snapshot.txt                the moment of the snapshot (UTC): the archive has the rows that were committed by then
#     tables.txt hypertables.txt views.txt functions.txt roles.txt   the lists it worked from
#     MANIFEST.sha256             the SHA-256 of every other file, written last
#
# Everything is read inside one exported REPEATABLE READ, READ ONLY snapshot, and every session runs with
# default_transaction_read_only=on, so the database is never written. The directory is built under a hidden
# name (.phase4-drops-...partial, which the off-site copy skips) and renamed into place only after the row
# counts and the manifest verify; a failed run removes only its own hidden directory. Nothing under
# archive/ is ever deleted or overwritten: archives are kept two years.
#
# Two modes:
#
#   render  (on the operator machine) print the Job for one drop group, from the template
#           deploy/k8s/components/db-backup/drop-archive-job.yaml with this script inlined:
#
#     scripts/archive-drop-group.sh render --label 325 \
#         --tables 'public.t1;public.t2' --views 'public.v1' \
#         --functions 'public.fn(uuid, text)' --roles 'some_role' \
#         --expected-counts 'public.t1=165' | kubectl --context <ctx> create -f -
#
#     --label is the migration number, or vp<issue> while the drop migration has no number yet. Lists are
#     separated by ';'. Function names carry their argument types, as in DROP FUNCTION.
#
#   archive (inside the Job's pod) write the archive from the DROP_* environment the Job sets.
set -euo pipefail

NAME_RE='^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)?$'
FUNC_RE='^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)?\([][a-z0-9_ ,]*\)$'
LABEL_RE='^([0-9]{3,4}|vp[0-9]{1,5})$'

die() { echo "[drop-archive] FATAL: $*" >&2; exit 1; }
# Globals, so the EXIT trap still sees them after archive() returns.
published=0 stage="" final="" psql_pid=""

# split_list "a;b ; c" -> one trimmed, non-empty item per line
split_list() {
  local item
  local -a items
  IFS=';' read -r -a items <<<"${1:-}"
  for item in "${items[@]+"${items[@]}"}"; do
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    [ -n "$item" ] && printf '%s\n' "$item"
  done
  return 0
}

# qualify NAME -> NAME with the public schema when it has none
qualify() { case "$1" in *.*) printf '%s' "$1" ;; *) printf 'public.%s' "$1" ;; esac; }

check_list() { # check_list KIND REGEX LIST
  local item
  while IFS= read -r item; do
    [[ "$item" =~ $2 ]] || die "$1 name '$item' is not a plain lower-case identifier"
  done < <(split_list "$3")
}

render() {
  local label="" tables="" views="" functions="" roles="" expected="" root template
  while [ $# -gt 0 ]; do
    case "$1" in
      --label) label="$2"; shift 2 ;;
      --tables) tables="$2"; shift 2 ;;
      --views) views="$2"; shift 2 ;;
      --functions) functions="$2"; shift 2 ;;
      --roles) roles="$2"; shift 2 ;;
      --expected-counts) expected="$2"; shift 2 ;;
      *) die "unknown argument $1" ;;
    esac
  done
  [[ "$label" =~ $LABEL_RE ]] || die "--label must be a migration number or vp<issue>"
  check_list table "$NAME_RE" "$tables"
  check_list view "$NAME_RE" "$views"
  check_list role '^[a-z_][a-z0-9_]*$' "$roles"
  check_list function "$FUNC_RE" "$functions"
  local pair
  while IFS= read -r pair; do
    [[ "$pair" =~ ^[a-z_][a-z0-9_.]*=[0-9]+$ ]] || die "expected count '$pair' is not <table>=<rows>"
  done < <(split_list "$expected")
  [ -n "$tables$views$functions$roles" ] || die "nothing to archive"
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  template="$root/deploy/k8s/components/db-backup/drop-archive-job.yaml"
  [ -f "$template" ] || die "template $template is missing"
  # Kubernetes expands $(VAR) in a container command and turns a doubled dollar sign into one: refuse the latter.
  if grep -q '\$\$' "${BASH_SOURCE[0]}"; then die "the script contains a doubled dollar sign, which Kubernetes would rewrite"; fi
  awk -v label="$label" -v tables="$tables" -v views="$views" -v functions="$functions" \
      -v roles="$roles" -v expected="$expected" -v script="${BASH_SOURCE[0]}" '
    /^[[:space:]]*# __SCRIPT__$/ {
      indent = $0; sub(/#.*/, "", indent)
      while ((getline line < script) > 0) print (line == "" ? "" : indent line)
      close(script); next
    }
    { gsub(/__LABEL__/, label); gsub(/__TABLES__/, tables); gsub(/__VIEWS__/, views)
      gsub(/__FUNCTIONS__/, functions); gsub(/__ROLES__/, roles); gsub(/__EXPECTED__/, expected); print }
  ' "$template"
}

# ---------------------------------------------------------------- archive mode (in the Job's pod)

log() { echo "[drop-archive] $*"; }

archive() {
  : "${DROP_LABEL:?}" "${BACKUP_DIR:?}" "${DB_HOST:?}" "${DB_PORT:?}" "${DB_NAME:?}" "${DB_USER:?}"
  [[ "$DROP_LABEL" =~ $LABEL_RE ]] || die "DROP_LABEL must be a migration number or vp<issue>"
  check_list table "$NAME_RE" "${DROP_TABLES:-}"
  check_list view "$NAME_RE" "${DROP_VIEWS:-}"
  check_list role '^[a-z_][a-z0-9_]*$' "${DROP_ROLES:-}"
  check_list function "$FUNC_RE" "${DROP_FUNCTIONS:-}"
  umask 007
  export PGOPTIONS="-c default_transaction_read_only=on"
  export PGHOST="$DB_HOST" PGPORT="$DB_PORT" PGDATABASE="$DB_NAME" PGUSER="$DB_USER"

  local day base snapfile fifo snap moment n
  day="$(date -u +%Y%m%d)"
  base="$BACKUP_DIR/archive/phase4-drops-$DROP_LABEL-$day"
  final="$base"
  n=2
  while [ -e "$final" ]; do
    [ "$n" -le 9 ] || die "nine archives of $DROP_LABEL already exist for $day"
    final="$base-a$n"; n=$((n + 1))
  done
  stage="$BACKUP_DIR/archive/.$(basename "$final").partial"
  # A hidden staging directory left by a run that was killed (deadline 60 min) is removed; a newer one may still
  # be written by a run of the same label, so the run refuses. Staging is never copied off-site.
  if [ -e "$stage" ]; then
    if [ -n "$(find "$stage" -maxdepth 0 -mmin +90)" ]; then
      log "removing the stale staging directory $(basename "$stage")"
      rm -rf -- "$stage"
    else
      die "$stage exists and is recent: another run is writing it"
    fi
  fi
  mkdir -p "$BACKUP_DIR/archive"
  mkdir "$stage"
  cleanup() {
    [ -n "${psql_pid:-}" ] && { exec 3>&- 2>/dev/null || true; wait "$psql_pid" 2>/dev/null || true; }
    if [ "$published" -ne 1 ]; then rm -rf -- "$stage"; fi
  }
  trap cleanup EXIT
  cd "$stage"

  split_list "${DROP_TABLES:-}" | while IFS= read -r t; do qualify "$t"; echo; done > tables.txt
  split_list "${DROP_VIEWS:-}" | while IFS= read -r t; do qualify "$t"; echo; done > views.txt
  split_list "${DROP_FUNCTIONS:-}" | while IFS= read -r t; do qualify "$t"; echo; done > functions.txt
  split_list "${DROP_ROLES:-}" > roles.txt

  # The NetworkPolicy rule for a new pod is programmed asynchronously: wait until a query succeeds.
  for n in $(seq 1 30); do
    if psql -X -qAt -c 'SELECT 1' >/dev/null 2>/tmp/psql.err; then break; fi
    [ "$n" -lt 30 ] || { cat /tmp/psql.err >&2; die "the database never answered"; }
    sleep 2
  done

  # One session holds the snapshot open for the whole run; every reader below attaches to it.
  fifo=/tmp/snapshot.fifo
  snapfile=/tmp/snapshot.id
  mkfifo "$fifo"
  psql -X -qAt -v ON_ERROR_STOP=1 <"$fifo" >/tmp/snapshot.out 2>&1 &
  psql_pid=$!
  exec 3>"$fifo"
  printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" \
    "SELECT pg_export_snapshot(), to_char(statement_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US+00') \\g $snapfile" >&3
  for n in $(seq 1 60); do
    [ -s "$snapfile" ] && break
    kill -0 "$psql_pid" 2>/dev/null || { cat /tmp/snapshot.out >&2; die "the snapshot session ended"; }
    sleep 1
  done
  IFS='|' read -r snap moment <"$snapfile" || die "no exported snapshot"
  [[ "$snap" =~ ^[0-9A-F-]+$ && "$moment" =~ ^[0-9:.\ -]+\+00$ ]] || die "no exported snapshot"
  printf '%s\n' "$moment" >snapshot.txt
  log "snapshot $snap of $moment; writing $(basename "$final") for label $DROP_LABEL"

  in_snapshot() { # in_snapshot SQL...  run SQL inside the exported snapshot
    { printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" "SET TRANSACTION SNAPSHOT '$snap';"
      printf '%s\n' "$@"; printf '%s\n' "COMMIT;"; } | psql -X -qAt -v ON_ERROR_STOP=1
  }

  # Every named object must exist in the snapshot.
  local t
  while IFS= read -r t; do
    [ "$(in_snapshot "SELECT relkind FROM pg_class WHERE oid = to_regclass('$t');")" = r ] \
      || die "table $t does not exist"
  done <tables.txt
  while IFS= read -r t; do
    case "$(in_snapshot "SELECT relkind FROM pg_class WHERE oid = to_regclass('$t');")" in
      v | m) ;; *) die "view $t does not exist" ;;
    esac
  done <views.txt
  while IFS= read -r t; do
    [ "$(in_snapshot "SELECT to_regprocedure('$t') IS NOT NULL;")" = t ] || die "function $t does not exist"
  done <functions.txt
  while IFS= read -r t; do
    [ "$(in_snapshot "SELECT count(*) FROM pg_roles WHERE rolname = '$t';")" = 1 ] || die "role $t does not exist"
  done <roles.txt

  : >hypertables.txt
  while IFS= read -r t; do
    if [ "$(in_snapshot "SELECT count(*) FROM timescaledb_information.hypertables
        WHERE format('%I.%I', hypertable_schema, hypertable_name)::regclass = '$t'::regclass;")" = 1 ]; then
      echo "$t" >>hypertables.txt
    fi
  done <tables.txt

  # Tables: schema, data, owners and grants.
  if [ -s tables.txt ]; then
    local -a targs=()
    while IFS= read -r t; do targs+=(-t "$t"); done <tables.txt
    pg_dump -Fc --snapshot="$snap" --strict-names "${targs[@]}" -f tables.dump
  fi
  # Hypertable chunk data (the parent table of a hypertable holds no rows itself).
  while IFS= read -r t; do
    in_snapshot "COPY (SELECT * FROM $t) TO STDOUT WITH (FORMAT csv, HEADER);" | gzip -9 >"hypertable-${t#*.}.csv.gz"
  done <hypertables.txt
  # Views: definitions only.
  if [ -s views.txt ]; then
    local -a vargs=()
    while IFS= read -r t; do vargs+=(-t "$t"); done <views.txt
    pg_dump --schema-only --snapshot="$snap" --strict-names "${vargs[@]}" -f views.sql
    while IFS= read -r t; do
      grep -Eq "^CREATE (MATERIALIZED )?VIEW $t " views.sql || die "views.sql has no definition of $t"
    done <views.txt
  fi
  # Functions: their definitions, each followed by its owner and ACL.
  if [ -s functions.txt ]; then
    while IFS= read -r t; do
      in_snapshot "SELECT pg_get_functiondef(p.oid) || E';\n-- owner: ' || pg_get_userbyid(p.proowner)
          || ' acl: ' || coalesce(p.proacl::text, '(default)') || E'\n'
        FROM pg_proc p WHERE p.oid = to_regprocedure('$t');"
    done <functions.txt >functions.sql
    [ "$(grep -c '^-- owner: ' functions.sql)" = "$(wc -l <functions.txt | tr -d ' ')" ] \
      || die "functions.sql does not hold every function"
  fi
  # Roles: attributes and memberships, never passwords.
  if [ -s roles.txt ]; then
    local pattern
    pattern="$(paste -sd'|' roles.txt)"
    pg_dumpall --roles-only --no-role-passwords --no-comments --no-security-labels -l "$DB_NAME" \
      | grep -E "(ROLE|TO|GRANT) \"?($pattern)\"?( |;|$)" >roles.sql || true
    grep -Eq ' PASSWORD ' roles.sql && die "the role export contains a password clause"
    while IFS= read -r t; do
      grep -Eq "^CREATE ROLE \"?$t\"?;" roles.sql || die "role $t is missing from roles.sql"
    done <roles.txt
  fi

  # Row counts in the snapshot, then the rows the archive actually holds.
  while IFS= read -r t; do
    printf '%s\t%s\n' "$t" "$(in_snapshot "SELECT count(*) FROM $t;")"
  done <tables.txt >counts.tsv
  if [ -s tables.txt ]; then
    pg_restore -f - --data-only tables.dump | awk '
      /^COPY .* FROM stdin;$/ { name = $2; rows = 0; inside = 1; next }
      inside && $0 == "\\." { gsub(/"/, "", name); print name "\t" rows; inside = 0; next }
      inside { rows++ }' >/tmp/dumped.tsv
  fi
  local rows held
  while IFS=$'\t' read -r t rows; do
    if grep -qxF "$t" hypertables.txt; then
      # CSV records: a line ends a record when the quotes seen so far balance.
      held="$(gzip -dc "hypertable-${t#*.}.csv.gz" | awk '{ q += gsub(/"/, "\"") } q % 2 == 0 { r++ } END { print r - 1 }')"
    else
      held="$(awk -F'\t' -v t="$t" '$1 == t { print $2 }' /tmp/dumped.tsv)"
    fi
    [ "$held" = "$rows" ] || die "$t: the snapshot has $rows rows, the archive holds ${held:-none}"
    log "rows $t snapshot=$rows archived=$held"
  done <counts.tsv
  if [ -n "${DROP_EXPECTED_COUNTS:-}" ]; then
    split_list "$DROP_EXPECTED_COUNTS" | while IFS='=' read -r t rows; do
      printf '%s\t%s\n' "$(qualify "$t")" "$rows"
    done >expected-counts.tsv
    cmp -s <(sort counts.tsv) <(sort expected-counts.tsv) \
      || { diff <(sort expected-counts.tsv) <(sort counts.tsv) >&2 || true; die "counts differ from the expected counts"; }
    log "counts equal the expected counts"
  fi

  printf '%s\n' "COMMIT;" >&3
  exec 3>&-
  wait "$psql_pid" || die "the snapshot session failed: $(cat /tmp/snapshot.out)"
  psql_pid=""

  # The manifest last, then verify it, then publish the directory under its final name.
  find . -maxdepth 1 -type f ! -name MANIFEST.sha256 ! -name '*.partial' | sed 's|^\./||' | LC_ALL=C sort \
    | while IFS= read -r f; do sha256sum -- "$f"; done >MANIFEST.sha256.partial
  mv MANIFEST.sha256.partial MANIFEST.sha256
  log "sha256sum -c MANIFEST.sha256"
  sha256sum -c MANIFEST.sha256
  cd "$BACKUP_DIR/archive"
  [ -e "$final" ] && die "$final appeared during the run"
  mv -- "$stage" "$final"
  published=1
  cd "$final"
  sha256sum -c MANIFEST.sha256 >/dev/null || die "the published archive fails its manifest"
  log "counts.tsv:"
  cat counts.tsv
  log "archive archive/$(basename "$final") files=$(wc -l <MANIFEST.sha256) bytes=$(du -sk . | cut -f1)KiB"
  log "MANIFEST.sha256 sha256 $(sha256sum MANIFEST.sha256 | cut -d' ' -f1)"
}

case "${1:-}" in
  render) shift; render "$@" ;;
  archive) shift; archive "$@" ;;
  *) echo "usage: $0 render --label <migration|vp<issue>> [--tables ...] [--views ...] [--functions ...] [--roles ...] [--expected-counts ...]" >&2
     echo "       $0 archive   (inside the Job's pod)" >&2
     exit 2 ;;
esac
