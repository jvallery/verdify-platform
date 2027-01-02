#!/bin/sh
# Populated databases verify or use qualified migration delivery. Only an
# empty database without ledger delivery can start from the campaign dump.
set -eu
: "${DB_HOST:?DB_HOST required}" "${DB_NAME:?DB_NAME required}" "${DB_USER:?DB_USER required}" "${DB_PASS:?DB_PASS required}"
export PGPASSWORD="$DB_PASS"
PSQL="psql -h ${DB_HOST} -p ${DB_PORT:-5432} -U ${DB_USER} -d ${DB_NAME} -q"

# The C0 profile requires an already-qualified predecessor, even on a fresh DB.
# Delegate before schema replay/repair or ledger bootstrap can mutate anything.
# Keep the existing ledger opt-in; never turn on migration delivery implicitly.
if [ "${VERDIFY_MIGRATE_LEDGER:-0}" = "1" ]; then
  # Also hold a narrowed resource-248 inventory before any legacy DB operation.
  # The owning exact seven-file profile will refuse it; this adds no authority.
  for c0_candidate in "${VERDIFY_MIGRATIONS_DIR:-/db/migrations}"/24[1-8]*.sql; do
    [ -f "$c0_candidate" ] || continue
    echo "[migrate] C0 inventory detected — qualified atomic delivery required."
    exec /usr/local/bin/apply-migrations.sh ${VERDIFY_MIGRATE_PLAN:+--plan}
  done
fi

# Opt-in ledgered numbered-migration delivery (#583, audit §8.7). DEFAULT
# BEHAVIOR UNCHANGED: until the GitOps Job sets VERDIFY_MIGRATE_LEDGER=1
# (Lane F rollout step, not this repo change), a populated DB stays on the
# verify-not-rebuild no-op path below. With the flag set, after the schema
# verify/build the ledgered runner bootstraps the schema_migrations ledger,
# seeds the audited baseline (guarded by VERDIFY_MIGRATE_ALLOW_BASELINE=1),
# and applies pending db/migrations/NNN-*.sql under advisory lock.
run_ledgered_migrations() {
  if [ "${VERDIFY_MIGRATE_LEDGER:-0}" = "1" ]; then
    echo "[migrate] VERDIFY_MIGRATE_LEDGER=1 — running ledgered migration delivery ..."
    /usr/local/bin/apply-migrations.sh ${VERDIFY_MIGRATE_PLAN:+--plan}
  fi
}
# Idempotent / verify-not-rebuild. On an ALREADY-POPULATED DB (the data-migrate
# restore path, or a prior run) the core schema is present, so we VERIFY and
# exit 0 — we do NOT replay schema.sql or re-run the 000 hypertable repair
# (re-running 000 with ON_ERROR_STOP=1 against restored hypertables is unsafe).
# Only a genuinely fresh/empty DB takes the build path.
have_core=$($PSQL -tAc "select to_regclass('public.climate') is not null")
if [ "$have_core" = "t" ]; then
  echo "[migrate] core schema already present — verify-not-rebuild (no-op build)."
  $PSQL -v ON_ERROR_STOP=1 -tAc "select 1 from pg_extension where extname='timescaledb'" | grep -q 1 \
    || { echo "[migrate] FATAL: timescaledb extension missing"; exit 1; }
  for t in climate setpoint_changes equipment_state; do
    [ "$($PSQL -tAc "select to_regclass('public.$t') is not null")" = "t" ] \
      || { echo "[migrate] FATAL: expected core table '$t' missing"; exit 1; }
  done
  echo "[migrate] verify OK — schema present."
  run_ledgered_migrations
  exit 0
fi
if [ "${VERDIFY_MIGRATE_LEDGER:-0}" = "1" ]; then
  echo "[migrate] refusing snapshot bootstrap during ledger delivery" >&2
  exit 1
fi

# Image layout or repository checkout. Collect the entire stamp before psql
# starts so a missing file or read error cannot commit a partial ledger.
# scripts/migration-baseline.py names every migration and refuses an inventory
# that is not complete and exact.
db_dir=$(dirname "$0")
checkout=--checkout
# The image has every file, so there nothing may be missing.
[ -f "$db_dir/schema.sql" ] || { db_dir=/db; checkout=; }
python3 - "$db_dir" "$checkout" $PSQL <<'PY'
import subprocess
import sys
from pathlib import Path

db = Path(sys.argv[1])
schema = (db / "schema.sql").read_text()
rows = []
checked = subprocess.run(
    [sys.executable, db / "../scripts/migration-baseline.py", *filter(None, sys.argv[2:3])],
    stdout=subprocess.PIPE,
    text=True,
)
if checked.returncode:
    sys.exit("the migration inventory is not complete: nothing was built")
for line in checked.stdout.splitlines():
    name, seq, digest = line.split()
    filename = f"db/migrations/{name}"
    rows.append(f"('{filename}', {seq}, '{digest}', 'snapshot', current_user)")
if not rows or not schema.startswith(f"-- Campaign schema: {filename} {digest}\n"):
    sys.exit("renew the campaign schema before building the database")

guard = """
DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace
               AND c.relkind IN ('r','p','v','m','f','S')
               AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                               AND d.objid = c.oid AND d.deptype = 'e')) THEN
        RAISE EXCEPTION 'snapshot requires an empty database';
    END IF;
END $$;
"""
stamp = """
SELECT 'public.climate'::regclass, 'public.setpoint_changes'::regclass, 'public.equipment_state'::regclass;
INSERT INTO public.schema_migrations (filename, seq, sha256, stamp_method, applied_by) VALUES
"""
subprocess.run(
    [*sys.argv[3:], "-X", "-v", "ON_ERROR_STOP=1", "--single-transaction", "-f", "-"],
    input=guard + schema + stamp + ",\n".join(rows) + ";\n",
    text=True, check=True,
)
PY
echo "[migrate] schema and migration ledger built."
