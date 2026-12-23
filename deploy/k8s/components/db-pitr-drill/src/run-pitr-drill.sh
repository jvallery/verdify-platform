#!/bin/bash
# Point-in-time recovery drill for verdify-db (#1548).
#
# Recovers a scratch copy of verdify-db from the barman-cloud archive to one named
# timestamp, inside this pod only: the base backup and the WAL are read with the
# archive's read-only key, PostgreSQL runs on a local socket in emptyDir, and it
# never connects to the production database. It then runs the semantic checks,
# logs in as the API, the ingestor and the MCP server do, prints per-hypertable
# row counts for the 24 hours up to the target (to compare read-only against
# production at the same timestamp) and one receipt line with each step's seconds.
# A real recovery is this same run on a new claim instead of the emptyDir.
#
# PITR_TARGET_TIME  the named timestamp, ISO 8601 with an offset
#                   (2026-12-01T03:15:00+00:00); empty means the start of the
#                   drill minus PITR_TARGET_LAG_SECONDS, truncated to the minute.
# Runbook: docs/runbooks/db-backup-pair-restore.md, "Point-in-time recovery".
set -euo pipefail

log() { echo "[pitr-drill] $*"; }
start_epoch=$(date -u +%s)
result=fail
backup_id=""
target=""
target_epoch=0
last_xact=""
last_xact_epoch=0
semantic_ok=false
logins=""
steps=""
step_epoch=$start_epoch

# The step that ran until now is over: its name and its seconds go into the receipt.
step() {
  local now
  now=$(date -u +%s)
  steps="${steps:+${steps},}\"$1\":$((now - step_epoch))"
  step_epoch=$now
}

receipt() {
  local end_epoch rpo rto rpo_ok rto_ok
  end_epoch=$(date -u +%s)
  rto=$((end_epoch - start_epoch))
  rpo=-1
  if [ "$last_xact_epoch" -gt 0 ]; then rpo=$((target_epoch - last_xact_epoch)); fi
  rpo_ok=false; rto_ok=false
  if [ "$rpo" -ge 0 ] && [ "$rpo" -le "$PITR_MAX_RPO_SECONDS" ]; then rpo_ok=true; fi
  if [ "$rto" -le "$PITR_MAX_RTO_SECONDS" ]; then rto_ok=true; fi
  if [ "$result" = pass ] && { [ "$rpo_ok" != true ] || [ "$rto_ok" != true ]; }; then result=fail; fi
  printf '{"event":"verdify_pitr_drill_receipt","result":"%s","source_tier":"nas-local:%s/%s","backup":"%s","target":"%s","target_epoch":%s,"last_replayed_xact":"%s","start_epoch":%s,"end_epoch":%s,"rpo_seconds":%s,"rto_seconds":%s,"max_rpo_seconds":%s,"max_rto_seconds":%s,"rpo_ok":%s,"rto_ok":%s,"semantic_ok":%s,"logins":"%s","step_seconds":{%s}}\n' \
    "$result" "$ARCHIVE_DESTINATION" "$ARCHIVE_SERVER_NAME" "$backup_id" "$target" "$target_epoch" "$last_xact" \
    "$start_epoch" "$end_epoch" "$rpo" "$rto" "$PITR_MAX_RPO_SECONDS" "$PITR_MAX_RTO_SECONDS" "$rpo_ok" "$rto_ok" "$semantic_ok" \
    "$logins" "$steps"
}

stop_postgres() {
  if [ -s "$PGDATA/postmaster.pid" ]; then pg_ctl -D "$PGDATA" -m fast -w -t 120 stop >/dev/null 2>&1 || true; fi
}
on_exit() {
  local rc=$?
  stop_postgres
  receipt
  if [ "$result" != pass ] && [ "$rc" -eq 0 ]; then rc=1; fi
  exit "$rc"
}
trap on_exit EXIT

if [ -n "${PITR_TARGET_TIME:-}" ]; then
  target_epoch=$(python3 -c 'import datetime,sys; t=datetime.datetime.fromisoformat(sys.argv[1]); assert t.tzinfo, "PITR_TARGET_TIME needs an offset"; print(int(t.timestamp()))' "$PITR_TARGET_TIME")
else
  target_epoch=$(( (start_epoch - PITR_TARGET_LAG_SECONDS) / 60 * 60 ))
fi
target=$(python3 -c 'import datetime,sys; print(datetime.datetime.fromtimestamp(int(sys.argv[1]), datetime.timezone.utc).isoformat())' "$target_epoch")
if [ "$target_epoch" -ge "$start_epoch" ]; then
  log "target ${target} is not in the past"; exit 1
fi
log "named target ${target}"
if [ -e "$PGDATA" ]; then
  log "${PGDATA} exists: a recovery needs an empty volume"; exit 1
fi

cloud=(--endpoint-url "$ARCHIVE_ENDPOINT")
log "backups in ${ARCHIVE_DESTINATION} ${ARCHIVE_SERVER_NAME}:"
barman-cloud-backup-list "${cloud[@]}" "$ARCHIVE_DESTINATION" "$ARCHIVE_SERVER_NAME"
backup_id=$(barman-cloud-backup-list "${cloud[@]}" --format json "$ARCHIVE_DESTINATION" "$ARCHIVE_SERVER_NAME" |
  python3 -c '
import datetime, json, sys
from dateutil import parser
target = datetime.datetime.fromtimestamp(int(sys.argv[1]), datetime.timezone.utc)
done = []
for b in json.load(sys.stdin)["backups_list"]:
    stamp = b.get("end_time_iso") or b.get("end_time")
    if b.get("status") != "DONE" or not stamp:
        continue
    end = parser.parse(stamp)
    if end.tzinfo is None:
        end = end.replace(tzinfo=datetime.timezone.utc)
    if end < target:
        done.append((end, b["backup_id"]))
print(max(done)[1] if done else "")
' "$target_epoch")
if [ -z "$backup_id" ]; then
  log "no completed base backup ends before ${target}"; exit 1
fi
log "restoring base backup ${backup_id}"

mkdir -p "$PGDATA"
chmod 0700 "$PGDATA"
barman-cloud-restore "${cloud[@]}" "$ARCHIVE_DESTINATION" "$ARCHIVE_SERVER_NAME" "$backup_id" "$PGDATA"
step base_backup
rm -f "$PGDATA/postmaster.pid" "$PGDATA/standby.signal"
touch "$PGDATA/recovery.signal"
mkdir -p "$PGDATA/pg_wal"

restore_command="barman-cloud-wal-restore --endpoint-url ${ARCHIVE_ENDPOINT} ${ARCHIVE_DESTINATION} ${ARCHIVE_SERVER_NAME} %f %p"
log "recovering to ${target}"
postgres -D "$PGDATA" \
  -c listen_addresses='' -c unix_socket_directories="$PGHOST" -c port="$PGPORT" \
  -c archive_mode=off -c shared_buffers=512MB -c max_wal_size=4GB \
  -c shared_preload_libraries=timescaledb,pg_stat_statements \
  -c timescaledb.max_background_workers=0 \
  -c restore_command="$restore_command" \
  -c recovery_target_time="$target" -c recovery_target_inclusive=true \
  -c recovery_target_action=promote \
  -c logging_collector=off -c log_min_duration_statement=-1 \
  >/tmp/postgres.log 2>&1 &
postgres_pid=$!

deadline=$((start_epoch + PITR_MAX_RTO_SECONDS))
while :; do
  if ! kill -0 "$postgres_pid" 2>/dev/null; then
    log "postgres exited during recovery:"; tail -n 40 /tmp/postgres.log; exit 1
  fi
  state=$(psql -Atqc 'select pg_is_in_recovery()' 2>/dev/null || true)
  if [ "$state" = f ]; then break; fi
  if [ "$(date -u +%s)" -ge "$deadline" ]; then
    log "recovery not finished within ${PITR_MAX_RTO_SECONDS}s"; tail -n 40 /tmp/postgres.log; exit 1
  fi
  sleep 5
done
step wal_replay
grep -E 'recovery stopping|last completed transaction|selected new timeline|archive recovery complete|consistent recovery state' /tmp/postgres.log || true

last_xact=$(psql -Atqc "select to_char(pg_last_xact_replay_timestamp() at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"')")
last_xact_epoch=$(psql -Atqc 'select floor(extract(epoch from pg_last_xact_replay_timestamp()))::bigint')
log "recovered; last replayed transaction ${last_xact}"
if [ "$last_xact_epoch" -gt "$target_epoch" ]; then
  log "last replayed transaction is after the target"; exit 1
fi

# Semantic checks on the recovered copy.
psql -v ON_ERROR_STOP=1 -v target="$target" -Atq <<'SQL'
DO $check$
BEGIN
  IF current_setting('listen_addresses') <> '' THEN
    RAISE EXCEPTION 'the PITR drill must run socket-only';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb')
     OR to_regclass('public.schema_migrations') IS NULL
     OR to_regclass('public.climate') IS NULL THEN
    RAISE EXCEPTION 'recovered extension, ledger or climate relation is missing';
  END IF;
  IF (SELECT count(*) FROM public.schema_migrations) = 0
     OR (SELECT count(*) FROM timescaledb_information.hypertables) = 0
     OR EXISTS (SELECT 1 FROM pg_matviews WHERE NOT ispopulated) THEN
    RAISE EXCEPTION 'recovered ledger, hypertables or matviews are incomplete';
  END IF;
END
$check$;
SQL
newest_climate_lag=$(psql -Atqc "select floor(extract(epoch from (timestamptz '${target}' - max(ts))))::bigint from public.climate where ts <= timestamptz '${target}'")
log "newest climate row is ${newest_climate_lag}s before the target"
if [ -z "$newest_climate_lag" ] || [ "$newest_climate_lag" -gt "$PITR_MAX_RPO_SECONDS" ]; then
  log "climate telemetry at the target is missing or stale"; exit 1
fi
ts_version=$(psql -Atqc "select extversion from pg_extension where extname = 'timescaledb'")
psql -v ON_ERROR_STOP=1 -v timescale_version="$ts_version" -Atq -f "$OWNERSHIP_SQL" >/dev/null
log "timescale ownership guard passed at ${ts_version}"

# What the API, the ingestor and the MCP server check on every connection, each as its own login.
for service in api:fn_runtime_attest_ordinary_login ingestor:fn_runtime_attest_ordinary_login mcp:fn_mcp_runtime_attest_ordinary_login; do
  name=${service%%:*}
  accepted=$(psql -U "verdify_${name}_runtime_login" -Atqc "select current_user = session_user and current_setting('search_path') = 'pg_catalog, public, pg_temp' and public.${service#*:}()")
  if [ "$accepted" != t ]; then
    log "the login check of ${name} failed"; exit 1
  fi
  logins="${logins:+${logins} }${name}"
done
log "logged in as ${logins}"

# Row counts in the 24 hours up to the target, per time-partitioned hypertable.
# The same query run read-only on production compares the two (runbook).
psql -v ON_ERROR_STOP=1 -Atq <<SQL
SELECT jsonb_build_object(
  'event', 'verdify_pitr_drill_counts',
  'target', '${target}',
  'window_start', (timestamptz '${target}' - interval '24 hours')::text,
  'schema_migrations', (SELECT count(*) FROM public.schema_migrations),
  'latest_migration', (SELECT filename FROM public.schema_migrations ORDER BY applied_at DESC, filename DESC LIMIT 1),
  'timescaledb_version', '${ts_version}',
  'counts', (SELECT jsonb_object_agg(d.hypertable_name,
               (xpath('/row/n/text()', query_to_xml(format(
                 'select count(*) as n from %I.%I where %I > %L::timestamptz - interval %L and %I <= %L::timestamptz',
                 d.hypertable_schema, d.hypertable_name, d.column_name, '${target}', '24 hours',
                 d.column_name, '${target}'), false, true, '')))[1]::text::bigint)
             FROM timescaledb_information.dimensions d
             WHERE d.dimension_type = 'Time')
);
SQL

# A copy from before 2026-12-23T01:03Z brings back, switched on, the two jobs that delete climate and energy readings
# after 365 days. This server runs no background jobs, but the production server would run them at once.
psql -v ON_ERROR_STOP=1 -Atqc "set client_min_messages = warning; select remove_retention_policy('public.climate', if_exists => true), remove_retention_policy('public.energy', if_exists => true)" >/dev/null
step checks
semantic_ok=true
result=pass
log "pass"
