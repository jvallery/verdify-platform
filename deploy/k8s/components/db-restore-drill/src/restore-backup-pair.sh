#!/usr/bin/env bash
# Restore one verified backup pair into a disposable, socket-only PostgreSQL.
set -Eeuo pipefail
umask 077

: "${BACKUP_DIR:?}"
: "${BACKUP_STEM:?}"
: "${PGDATA:?}"
: "${PGHOST:?}"
: "${PGPORT:?}"
: "${PGDATABASE:?}"
: "${VERIFY_SCRIPT:?}"
: "${AUDIT_SQL:?}"
: "${OWNERSHIP_SQL:?}"
: "${OWNER_REPAIR_TEST_SQL:?}"
: "${RESTORED_OWNER_TEST_SQL:?}"
# The TimescaleDB version the pair was dumped at: a dump restores only into the
# same extension version. TIMESCALE_UPDATE_TO, when set, then rehearses
# ALTER EXTENSION timescaledb UPDATE on the restored copy and checks it again.
: "${TIMESCALE_VERSION:?}"
version_pattern='^[0-9]+\.[0-9]+\.[0-9]+$'
if [[ ! "${TIMESCALE_VERSION}" =~ ${version_pattern} ]] \
    || { [ -n "${TIMESCALE_UPDATE_TO:-}" ] && [[ ! "${TIMESCALE_UPDATE_TO}" =~ ${version_pattern} ]]; }; then
  echo "[restore-pair] FATAL: TimescaleDB versions must be X.Y.Z" >&2
  exit 1
fi
if [ "${PGDATABASE}" != verdify_rehearsal ]; then
  echo "[restore-pair] FATAL: disposable database name required" >&2
  exit 1
fi
pair_metadata="$("${VERIFY_SCRIPT}" "${BACKUP_DIR}" "${BACKUP_STEM}")"
IFS='|' read -r source_database owner <<< "${pair_metadata}"
if [ "${source_database}" != verdify ] || [ -z "${owner}" ]; then
  echo "[restore-pair] FATAL: unexpected backup source database or owner" >&2
  exit 1
fi
export PGUSER="${owner}"
dump="${BACKUP_DIR}/${BACKUP_STEM}.dump"
roles="${BACKUP_DIR}/${BACKUP_STEM}.roles.sql"
echo "[restore-pair] verified backup=${BACKUP_STEM} dump_sha256=$(sha256sum -- "${dump}" | awk '{print $1}')"

work_dir="$(mktemp -d "${TMPDIR:-/tmp}/verdify-restore.XXXXXXXX")"
# The TimescaleDB image can run as backup-plane uid 999 without a passwd entry.
if ! getent passwd "$(id -u)" >/dev/null 2>&1; then
  printf 'postgres:x:%s:%s:postgres:/tmp:/bin/sh\n' "$(id -u)" "$(id -g)" > "${work_dir}/nss_passwd"
  printf 'postgres:x:%s:\n' "$(id -g)" > "${work_dir}/nss_group"
  export LD_PRELOAD=/usr/lib/libnss_wrapper.so
  export NSS_WRAPPER_PASSWD="${work_dir}/nss_passwd"
  export NSS_WRAPPER_GROUP="${work_dir}/nss_group"
fi

# initdb needs one bootstrap superuser. It is the manifest's database owner;
# skip exactly its CREATE ROLE line while replaying the real roles artifact.
initdb -D "${PGDATA}" --username="${owner}" --auth-local=trust --auth-host=reject --data-checksums >/dev/null
# No background jobs: the retention jobs in the copy would delete its old readings. No parallel index builds: one of
# them asks for 61 MB of /dev/shm, and a container has 64 MB for everything.
pg_ctl -D "${PGDATA}" \
  -o "-k ${PGHOST} -p ${PGPORT} -c listen_addresses='' -c shared_preload_libraries=timescaledb -c timescaledb.telemetry_level=off -c timescaledb.max_background_workers=0 -c max_parallel_maintenance_workers=0" \
  -w start >/dev/null
cleanup() {
  pg_ctl -D "${PGDATA}" -m fast -w stop >/dev/null 2>&1 || true
}
trap cleanup EXIT
awk -v bootstrap="CREATE ROLE ${owner};" '$0 != bootstrap { print }' "${roles}" > "${work_dir}/roles.replay.sql"
if ! psql -X -v ON_ERROR_STOP=1 -d postgres -f "${work_dir}/roles.replay.sql" \
    >"${work_dir}/roles.stdout" 2>"${work_dir}/roles.stderr"; then
  echo "[restore-pair] FATAL: role replay failed; raw SQL output withheld" >&2
  exit 1
fi
createdb -O "${owner}" "${PGDATABASE}"
psql -X -v ON_ERROR_STOP=1 -d "${PGDATABASE}" \
  -c "SET ROLE \"${owner}\"; CREATE EXTENSION IF NOT EXISTS timescaledb VERSION '${TIMESCALE_VERSION}'" >/dev/null
if [ "$(psql -X -qAt -d "${PGDATABASE}" -c "SELECT extversion FROM pg_extension WHERE extname='timescaledb'")" \
    != "${TIMESCALE_VERSION}" ]; then
  echo "[restore-pair] FATAL: TimescaleDB is not at ${TIMESCALE_VERSION} before the restore" >&2
  exit 1
fi
psql -X -v ON_ERROR_STOP=1 -d "${PGDATABASE}" \
  -c 'SELECT timescaledb_pre_restore()' >/dev/null
pg_restore -l "${dump}" > "${work_dir}/restore.toc"
grep -v 'MATERIALIZED VIEW DATA' "${work_dir}/restore.toc" > "${work_dir}/restore.toc.filtered"
if ! pg_restore --exit-on-error --role "${owner}" \
    --use-list="${work_dir}/restore.toc.filtered" --dbname="${PGDATABASE}" "${dump}" \
    >"${work_dir}/restore.stdout" 2>"${work_dir}/restore.stderr"; then
  echo "[restore-pair] FATAL: database restore failed; the SQL itself is withheld" >&2
  grep '^pg_restore: error' "${work_dir}/restore.stderr" | head -n 5 | cut -c1-300 >&2 || true
  exit 1
fi
psql -X -v ON_ERROR_STOP=1 -d "${PGDATABASE}" \
  -c 'SELECT timescaledb_post_restore()' >/dev/null

# Inspect every Timescale-managed regular and compressed chunk against its
# logical hypertable before any migration replay. Parent ALTER/REASSIGN is the
# supported owner repair path; direct ALTER of an internal chunk is not.
psql -X -qAt -v ON_ERROR_STOP=1 -v timescale_version="${TIMESCALE_VERSION}" \
  -d "${PGDATABASE}" -f "${OWNERSHIP_SQL}"
psql -X -qAt -v ON_ERROR_STOP=1 -d "${PGDATABASE}" -f "${OWNER_REPAIR_TEST_SQL}"
psql -X -qAt -v ON_ERROR_STOP=1 -v timescale_version="${TIMESCALE_VERSION}" \
  -d "${PGDATABASE}" -f "${RESTORED_OWNER_TEST_SQL}"

# Rehearse the extension step on the restored copy. TimescaleDB refuses
# ALTER EXTENSION ... UPDATE once a session has loaded the old version, so it
# runs as the first and only command of a fresh session (psql -X).
if [ -n "${TIMESCALE_UPDATE_TO:-}" ]; then
  if ! psql -X -v ON_ERROR_STOP=1 -d "${PGDATABASE}" \
      -c "ALTER EXTENSION timescaledb UPDATE TO '${TIMESCALE_UPDATE_TO}'" \
      >"${work_dir}/update.stdout" 2>"${work_dir}/update.stderr"; then
    echo "[restore-pair] FATAL: ALTER EXTENSION timescaledb UPDATE TO ${TIMESCALE_UPDATE_TO} failed; raw SQL output withheld" >&2
    exit 1
  fi
  psql -X -qAt -v ON_ERROR_STOP=1 -v timescale_version="${TIMESCALE_UPDATE_TO}" \
    -d "${PGDATABASE}" -f "${OWNERSHIP_SQL}"
  psql -X -qAt -v ON_ERROR_STOP=1 -d "${PGDATABASE}" -f "${OWNER_REPAIR_TEST_SQL}"
  psql -X -qAt -v ON_ERROR_STOP=1 -v timescale_version="${TIMESCALE_UPDATE_TO}" \
    -d "${PGDATABASE}" -f "${RESTORED_OWNER_TEST_SQL}"
  echo "[restore-pair] extension update rehearsed: ${TIMESCALE_VERSION} -> ${TIMESCALE_UPDATE_TO}"
fi

# pg_restore's hardened empty search_path can prevent dependent matviews from
# refreshing in archive order. Refresh them afterward, to a bounded fixed point.
remaining="$(psql -X -qAt -d "${PGDATABASE}" \
  -c 'SELECT count(*) FROM pg_matviews WHERE NOT ispopulated')"
round=0
while [ "${remaining}" -gt 0 ]; do
  round=$((round + 1))
  if [ "${round}" -gt 10 ]; then
    echo "[restore-pair] FATAL: materialized views did not populate" >&2
    exit 1
  fi
  progressed=0
  while IFS= read -r statement; do
    [ -n "${statement}" ] || continue
    if psql -X -v ON_ERROR_STOP=1 -d "${PGDATABASE}" -c "${statement}" \
        >"${work_dir}/refresh.stdout" 2>"${work_dir}/refresh.stderr"; then
      progressed=1
    fi
  done < <(psql -X -qAt -d "${PGDATABASE}" \
    -c "SELECT format('REFRESH MATERIALIZED VIEW %I.%I;', schemaname, matviewname) FROM pg_matviews WHERE NOT ispopulated")
  remaining="$(psql -X -qAt -d "${PGDATABASE}" \
    -c 'SELECT count(*) FROM pg_matviews WHERE NOT ispopulated')"
  if [ "${progressed}" -eq 0 ] && [ "${remaining}" -gt 0 ]; then
    echo "[restore-pair] FATAL: materialized view refresh stalled" >&2
    exit 1
  fi
done

# Re-export the normalized role catalog from the restored cluster. pg_dumpall
# generates a fresh random psql \restrict/\unrestrict key for every invocation;
# remove only those two transport lines before the byte-for-byte comparison.
if ! pg_dumpall --roles-only --no-role-passwords --no-security-labels \
    -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" -l postgres \
    > "${work_dir}/roles.restored.sql" 2>"${work_dir}/roles-diff.stderr"; then
  echo "[restore-pair] FATAL: restored role inventory failed" >&2
  exit 1
fi
awk '$1 != "\\restrict" && $1 != "\\unrestrict" { print }' "${roles}" > "${work_dir}/roles.source.canonical"
awk '$1 != "\\restrict" && $1 != "\\unrestrict" { print }' "${work_dir}/roles.restored.sql" > "${work_dir}/roles.restored.canonical"
if ! cmp -s "${work_dir}/roles.source.canonical" "${work_dir}/roles.restored.canonical"; then
  echo "[restore-pair] FATAL: role attributes, settings or memberships differ source_sha256=$(sha256sum "${work_dir}/roles.source.canonical" | awk '{print $1}') restored_sha256=$(sha256sum "${work_dir}/roles.restored.canonical" | awk '{print $1}')" >&2
  exit 1
else
  echo "[restore-pair] exact password-free role parity=true"
fi
echo "[restore-pair] matview_refresh_rounds=${round}"
psql -X -qAt -v ON_ERROR_STOP=1 -v role_source=paired-password-free-backup \
  -d "${PGDATABASE}" -f "${AUDIT_SQL}"
if [ -n "${V2_INTERFACE_SQL:-}" ]; then
  if [ "${V2_INTERFACE_SQL}" != /scripts/qualify-v2-restored-interface.sql ]; then
    echo "[restore-pair] FATAL: unrecognized v2 interface audit path" >&2
    exit 1
  fi
  first_interface="$(psql -X -qAt -v ON_ERROR_STOP=1 -d "${PGDATABASE}" -f "${V2_INTERFACE_SQL}")"
  second_interface="$(psql -X -qAt -v ON_ERROR_STOP=1 -d "${PGDATABASE}" -f "${V2_INTERFACE_SQL}")"
  if [ "${first_interface}" != "${second_interface}" ]; then
    echo "[restore-pair] FATAL: restored v2 interface audit changed across read-only replays" >&2
    exit 1
  fi
  echo "${first_interface}"
  echo "[restore-pair] PASS: restored v2 interface/role boundary (no assignment or setter call)"
fi
# Leave a copy that can go into service: under its real name, without the two jobs that a copy from before
# 2026-12-23T01:03Z brings back and that delete climate and energy readings after 365 days, and with new login
# receipts. A receipt seals the database's name and the roles' OIDs, so the old ones fit only the old cluster.
psql -X -qAt -v ON_ERROR_STOP=1 -d postgres -c "ALTER DATABASE ${PGDATABASE} RENAME TO ${source_database}"
psql -X -qAt -v ON_ERROR_STOP=1 -d "${source_database}" <<'SQL'
SET client_min_messages = warning;
SELECT public.remove_retention_policy('public.climate', if_exists => true),
       public.remove_retention_policy('public.energy', if_exists => true) \g /dev/null
UPDATE public.runtime_ordinary_login_attestation_receipts
   SET boundary_sha256 = public.fn_runtime_ordinary_boundary_digest(login_name), captured_at = clock_timestamp();
UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256 = public.fn_mcp_runtime_boundary_digest();
SELECT '[restore-pair] new receipt ' || login_name || ' ' || encode(boundary_sha256, 'hex')
  FROM public.runtime_ordinary_login_attestation_receipts
UNION ALL
SELECT '[restore-pair] new receipt verdify_mcp_runtime_login ' || encode(boundary_sha256, 'hex')
  FROM public.mcp_runtime_boundary_receipt;
SQL
# What the API, the ingestor and the MCP server check on every connection, each as its own login.
for service in api:fn_runtime_attest_ordinary_login ingestor:fn_runtime_attest_ordinary_login mcp:fn_mcp_runtime_attest_ordinary_login; do
  accepted="$(psql -X -qAt -v ON_ERROR_STOP=1 -U "verdify_${service%%:*}_runtime_login" -d "${source_database}" \
    -c "SELECT current_user = session_user AND current_setting('search_path') = 'pg_catalog, public, pg_temp' AND public.${service#*:}()")"
  if [ "${accepted}" != t ]; then
    echo "[restore-pair] FATAL: the login check of ${service%%:*} failed" >&2
    exit 1
  fi
done
echo "[restore-pair] logged in as api ingestor mcp"
echo "[restore-pair] PASS: paired logical restore and bounded audit complete"
