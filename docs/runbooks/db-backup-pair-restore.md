# Verdify paired logical backup restore

The `verdify-db-backup` CronJob writes three files with one timestamp stem:
`verdify-<UTC>.dump`, `verdify-<UTC>.roles.sql`, and
`verdify-<UTC>.sha256`. The last file is the commit marker. It records the
database owner and the SHA-256 of both artifacts. A dump without its matching
marker is incomplete for disaster recovery, even when `pg_restore -l` parses it.

The roles file comes from `pg_dumpall --roles-only --no-role-passwords
--no-comments --no-security-labels`. The backup fails closed if any role
setting other than `search_path` exists or if a password clause appears. It
never contains a runtime password or Kubernetes Secret value. Runtime
credentials must be provisioned separately through the authorized Secret
owner. The CronJob reads the production database and writes only the backup
PVC; it does not write production database rows.

Objects that migration 316 dropped are restored from their own archive, not from a pair:
[`phase4-drop-316-restore.md`](phase4-drop-316-restore.md).

## Restore a named pair

Use a committed source checkout and an exact stem from a completed backup Job.
The renderer creates a ConfigMap holding the source scripts, a deny-all
NetworkPolicy, and a one-shot Job. The Job mounts the backup PVC read-only,
runs a socket-only PostgreSQL in an `emptyDir`, and has no service-account
token or production DB credential.

```sh
python3 scripts/render-backup-pair-restore-job.py \
  --backup-stem verdify-YYYYMMDDTHHMMSSZ --run-id chosen-id \
  --timescale-version X.Y.Z \
  > /tmp/verdify-backup-pair-restore.yaml
kubectl --context vallery -n verdify-prod apply --dry-run=server \
  -f /tmp/verdify-backup-pair-restore.yaml
kubectl --context vallery -n verdify-prod apply \
  -f /tmp/verdify-backup-pair-restore.yaml
kubectl --context vallery -n verdify-prod wait \
  --for=condition=complete job/verdify-backup-pair-restore-chosen-id --timeout=60m
kubectl --context vallery -n verdify-prod logs job/verdify-backup-pair-restore-chosen-id
```

`--timescale-version` is the TimescaleDB extension version of `verdify-db` when
the pair was dumped (`audit` lines of earlier restores print it as
`timescaledb_version`). A dump restores only into the same extension version,
so the restore creates exactly that version and every Timescale check takes it
as the psql variable `timescale_version`; a pair restored under the wrong
version fails. The Job runs the drill's image, which ships the 2.25.2 and
2.29.2 libraries. Production moved to 2.29.2 at 2026-12-01 00:03Z (#1830):
pairs dumped before then restore with `--timescale-version 2.25.2`, later
ones with `2.29.2`.

The order is deliberate: verify the exact pair and both hashes; initialize a
clean local cluster; replay the password-free role artifact (skipping only the
bootstrap owner role's duplicate `CREATE`); create the rehearsal database with
the recorded owner; create TimescaleDB; restore the database with owners and
ACLs; refresh materialized views; compare the restored password-free role
export byte for byte with its source; then run the aggregate data and bounded
privilege audit. A nonzero Job exit is a failed restore. Retain its Job, Pod,
and source coordinates for diagnosis; never retry against the production DB.

The restore now blocks if any TimescaleDB internal regular or compressed
chunk has an owner different from its logical hypertable, or if a referenced
parent/chunk relation is missing. It then runs a rollback-only hostile fixture:
create an old compressed chunk and a current uncompressed chunk, transfer the
user-owned parent to a rogue role, verify Timescale propagates that owner to
both physical chunk forms, use `REASSIGN OWNED` twice to restore ownership,
and verify the SELECT grant survives. The fixture never directly alters an
internal chunk. If the read-only guard reports an unsupported state, preserve
the failed Job and inspect the logical parent and source owner. In a disposable
restore, repair an ordinary parent through `ALTER TABLE parent OWNER TO owner`
and rerun the guard; never issue `ALTER TABLE` against a Timescale chunk.
The blocking successor fixture also selects a real restored hypertable with
regular and compressed chunks and an explicit ACL. It changes only that
parent's owner, checks propagation to every physical chunk, repairs twice via
`REASSIGN OWNED`, and compares exact relation/column ACLs and both sealed C0
runtime login receipts before rolling back. No candidate or a changed catalog
fails the Job with an actionable error. The broad migration-217 fixture remains
separately advisory: rerunning that immutable migration against the current C0
sealed receipts fails before its owner poison, so treating the whole legacy
fixture as blocking would reject the qualified restore for a different reason.

This is logical recovery evidence. The C0 physical-clone receipt contract
deliberately includes database and role OIDs and is qualified separately.
For #670 completion, observe a **scheduled** CronJob publishing the pair,
then run this restore against that exact scheduled pair and record the Job UID,
source revision, hashes, role parity, data/schema counts, and current Argo
revision. A one-off candidate Job proves the mechanism but not the scheduled
delivery condition.

## Scheduled restore drill (#1549)

CronJob `verdify-prod/verdify-db-restore-drill` (component
`deploy/k8s/components/db-restore-drill`) runs the same restore every Monday at
02:47 UTC, 30 minutes after the nightly dump. At run time
`scripts/run-scheduled-restore-drill.sh` selects the newest stem that has its
`.sha256` commit marker, runs `restore-backup-pair.sh` (pair verification,
role replay, restore, Timescale chunk-ownership guard and fixtures, audit) and
logs one receipt line. `TIMESCALE_VERSION` in the CronJob is the extension
version the nightly pair is dumped at. While `TIMESCALE_UPDATE_TO` is set, the
drill also runs `ALTER EXTENSION timescaledb UPDATE TO` that version on the
restored copy, as the first command of a fresh session, and runs the ownership
guard and both fixtures again at the new version: a rehearsal of the production
extension step on real data. When production moves to a new version, the
CronJob's `TIMESCALE_VERSION` moves with it and `TIMESCALE_UPDATE_TO` is removed. The pod mounts `verdify-db-dumps` read-only, runs
PostgreSQL in `emptyDir` on a local socket, has no service-account token and no
DB credential, and a deny-all NetworkPolicy (`db-restore-drill` is excluded
from `egress-local-only`, so nothing else opens egress for it). Scripts reach
the pod through a generated ConfigMap from byte-identical copies in the
component's `src/` (`tests/test_db_restore_drill.py` checks drift).

Targets (storage-infra#996 app-database tier): **RPO 24 h, RTO 24 h**.
The drill enforces the database share of them and fails when either is
exceeded:

| Measure | Drill threshold | Variable |
|---|---|---|
| Achieved RPO: drill start minus the pair's stem time | 26 h (24 h plus dump schedule jitter) | `DRILL_MAX_RPO_SECONDS=93600` |
| Measured RTO: drill start to the end of restore and audit | 1 h | `DRILL_MAX_RTO_SECONDS=3600` |
| Drill interval | 7 days; `VerdifyDBRestoreDrillStale` (monitoring-stack) fires after 8 days without a successful run | CronJob schedule |

Read the receipt from the Job log or the Pod termination message:

```sh
kubectl --context vallery -n verdify-prod logs job/<verdify-db-restore-drill-job> | grep verdify_restore_drill_receipt
kubectl --context vallery -n verdify-prod get pod -l app.kubernetes.io/component=db-restore-drill \
  -o jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'
```

Fields: `result`, `source_tier`, `backup` (stem), `backup_epoch`,
`start_epoch`, `end_epoch`, `rpo_seconds`, `rto_seconds`, the two thresholds
with `rpo_ok`/`rto_ok`, `restore_exit` and `semantic_ok`. Drill age reaches
Prometheus through kube-state-metrics CronJob status, the same channel as
`VerdifyDBBackupStale`. To run it now, `kubectl create job --from=cronjob/verdify-db-restore-drill <name>` and delete that Job by exact name after reading its receipt.

| Date (UTC) | Job | Backup | Achieved RPO | Measured RTO | Result |
|---|---|---|---|---|---|
| 2026-11-30 | `verdify-db-restore-drill-29933447` | `verdify-20261129T091711Z` | 63,024 s | 529 s | pass |

## Point-in-time recovery (#1548)

The nightly pair bounds data loss at a day. Point-in-time recovery bounds it at
minutes: `verdify-db` archives every WAL segment, and a daily base backup gives a
restore its starting point. Both use barman-cloud (barman 3.20.1, in the
`verdify-timescaledb` image) and write to the archive bucket on the NAS object
tier; the storage owner copies that bucket to B2. Nothing is stored on a Longhorn
volume.

| Piece | Where | What it does |
|---|---|---|
| WAL archive | `verdify-db` settings `archive_mode=on`, `archive_timeout=300`, `archive_command` = `barman-cloud-wal-archive --gzip` | Every completed segment, and at least one every 5 minutes, goes to `s3://verdify-db-archive/barman`, server name `verdify-db` (prefix `barman/verdify-db/wals/`). A failure is retried by PostgreSQL and counted in `pg_stat_archiver.failed_count`. |
| Base backup | CronJob `verdify-db-base-backup` (`components/db-backup`), 03:07 UTC daily | `barman-cloud-backup --gzip` from a pod on the database's node that mounts the database claim read-only, then `barman-cloud-backup-delete` with `RECOVERY WINDOW OF 7 DAYS`. |
| Drill | suspended CronJob `verdify-db-pitr-drill` (`components/db-pitr-drill`), run on demand | Recovers a scratch copy to one named timestamp (below). |
| Keys | `verdify-db-archive-s3-writer` (archive and base backup), `verdify-db-archive-s3-reader` (drill) | Issued by the storage owner; see `deploy/k8s/SECRETS.md`. |
| Alert | `VerdifyDbWalArchiveStale` (maintainer's alert rules) | Fires when the last archived segment is older than 15 minutes or `failed_count` rises. |

Check the archiver:

```sh
kubectl --context vallery -n verdify-prod exec sts/verdify-db -c postgres -- \
  psql -U verdify -Atc "select last_archived_wal, last_archived_time, failed_count, last_failed_wal from pg_stat_archiver"
```

While archiving fails, PostgreSQL keeps every unarchived segment in `pg_wal` on
the database volume. Archiving catches up by itself when the bucket is reachable
again; if the volume fills, the database stops. Fix the archive path; never
delete files from `pg_wal` and never set `archive_mode=off` to make room without
an attended release.

### Run the PITR drill

The drill Job reads the archive with the read-only key, restores the newest base
backup that ends before the target, replays WAL to the target
(`recovery_target_time`, then promote) in `emptyDir` on a local socket, and
checks the copy: the extension, ledger and hypertables are present, every
materialized view is populated, the newest `climate` row is within the RPO limit
of the target, and the Timescale ownership guard of the paired restore passes. It
has no service-account token and no production DB credential, and its
NetworkPolicy allows only DNS and the archive endpoint, so it cannot reach
`verdify-db`.

```sh
# Target: 10 minutes before the start, to the minute.
kubectl --context vallery -n verdify-prod create job --from=cronjob/verdify-db-pitr-drill vp-pitr-<id>
# Or a named timestamp: render, set PITR_TARGET_TIME (ISO 8601 with an offset), apply.
kubectl --context vallery -n verdify-prod create job --from=cronjob/verdify-db-pitr-drill vp-pitr-<id> \
  --dry-run=client -o yaml > /tmp/vp-pitr.yaml   # edit PITR_TARGET_TIME, e.g. 2026-12-01T03:15:00+00:00
kubectl --context vallery -n verdify-prod apply -f /tmp/vp-pitr.yaml
kubectl --context vallery -n verdify-prod wait --for=condition=complete job/vp-pitr-<id> --timeout=8m  # repeat until done
kubectl --context vallery -n verdify-prod logs job/vp-pitr-<id> | grep -E 'verdify_pitr_drill_(receipt|counts)'
```

The `verdify_pitr_drill_counts` line holds, per time-partitioned hypertable, the
rows in the 24 hours up to the target. Compare it read-only with production at
the same target (`T`); a row written after `T` with a timestamp before it (late
telemetry) is the only expected difference:

```sh
kubectl --context vallery -n verdify-prod exec sts/verdify-db -c postgres -- psql -U verdify -d verdify -Atc "
  select d.hypertable_name, (xpath('/row/n/text()', query_to_xml(format(
    'select count(*) as n from %I.%I where %I > %L::timestamptz - interval %L and %I <= %L::timestamptz',
    d.hypertable_schema, d.hypertable_name, d.column_name, 'T', '24 hours', d.column_name, 'T'),
    false, true, '')))[1]::text::bigint
  from timescaledb_information.dimensions d where d.dimension_type = 'Time' order by 1"
```

Receipt fields: `result`, `backup` (base backup id), `target`, `last_replayed_xact`,
`rpo_seconds` (the target minus the last transaction replayed before it; limit
`PITR_MAX_RPO_SECONDS=900`), `rto_seconds` (Job start to a checked, promoted
copy; limit `PITR_MAX_RTO_SECONDS=7200`) and `semantic_ok`. Delete the Job by
exact name after recording the receipt below.

### Recover production to a point in time

Never restore over the live volume. Recover to a new claim with the drill's steps
(restore the base backup, `recovery.signal`, `restore_command` with
`barman-cloud-wal-restore`, `recovery_target_time`), check it as the drill does,
then switch `verdify-db` to the new claim in an attended release with the
ingestor and the other writers stopped. Keep the old volume until the new
database is proven.

| Date (UTC) | Job | Base backup | Target | Achieved RPO | Measured RTO | Result |
|---|---|---|---|---|---|---|
| 2026-12-01 | `vp1548-pitr-1` | `20261201T050521` | 2026-12-01T05:30:00Z | 5 s | 175 s | pass; 24 h row counts equal to production for all 17 hypertables |
