# Verdify paired logical backup restore

If the database is lost or wrong, go to
[Put a recovered copy into service](#put-a-recovered-copy-into-service).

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

Use a committed source checkout, the repository's `.venv` (`make setup`) and an
exact stem from a completed backup Job. The renderer creates a ConfigMap holding
the source scripts, a deny-all NetworkPolicy, and a one-shot Job. The Job mounts
the backup PVC read-only, runs a socket-only PostgreSQL in an `emptyDir`, and
has no service-account token or production DB credential.

```sh
.venv/bin/python scripts/render-backup-pair-restore-job.py \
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
privilege audit. Last, the copy is made fit for service: it gets its name
`verdify` back and new login receipts, and the Job logs in as the API, the
ingestor and the MCP server. A nonzero Job exit is a failed restore. Retain its
Job, Pod, and source coordinates for diagnosis; never retry against the
production DB.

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

### Monthly sets

The first good set of each month is also linked into the folder `monthly`, beside
the nightly sets, and stays there for two years. A hard link is a second name for
the same file, so nothing is copied, and the set stays when its nightly name is
pruned after 14 days. If the link fails, the nightly set stays and the Job fails,
so the alert for a failed backup rings. The copies off site are maintained outside
this repository.

The newest nightly Job lists the monthly sets at the end of its log:

```sh
kubectl --context vallery -n verdify-prod logs "$(kubectl --context vallery -n verdify-prod get jobs \
  --sort-by=.metadata.creationTimestamp -o name | grep /verdify-db-backup- | tail -1)" --tail=80
```

Open one like any other pair, with `--folder monthly` and the TimescaleDB version it
was written with:

| Written | `--timescale-version` |
|---|---|
| from December 2026 | `2.29.2` |

The Job's image keeps the library of every version in this table, and a test checks
it. When production moves to a new version, add a row. Remove a library from
`db/Dockerfile.timescaledb`, and its row here, only when the last monthly set that
needs it is gone.

The Job checks a copy against the roles and functions of its own checkout. If it
refuses an old set for that reason, render the Job from a checkout of `main` of the
set's month, and give it the image that today's checkout renders.

### Read rows from a copy

If only some rows are wrong or missing, read them from a copy. Keep it open: in the
rendered file, change the Job's command to

```yaml
command: ["/bin/bash", "-c", ". /scripts/restore-backup-pair.sh; sleep 1800"]
```

After the `PASS` line the copy, now named `verdify`, can be read for half an hour. The
Job ends an hour after its start at the latest.

```sh
kubectl --context vallery -n verdify-prod exec job/verdify-backup-pair-restore-chosen-id -- \
  psql -U verdify -d verdify -c "COPY (SELECT * FROM climate WHERE ts >= '2026-12-24' AND ts < '2026-12-25')
  TO STDOUT CSV HEADER" > rows.csv
```

## Scheduled restore drill (#1549)

CronJob `verdify-prod/verdify-db-restore-drill` (component
`deploy/k8s/components/db-restore-drill`) runs the same restore every Monday at
02:47 UTC, on a pair about 17 hours old. At run time
`scripts/run-scheduled-restore-drill.sh` selects the newest stem that has its
`.sha256` commit marker, runs `restore-backup-pair.sh` (pair verification,
role replay, restore, Timescale chunk-ownership guard and fixtures, audit, the
three logins) and logs one receipt line. `TIMESCALE_VERSION` in the CronJob is the
extension version the nightly pair is dumped at. While `TIMESCALE_UPDATE_TO` is set, the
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
| 2026-12-23 | `restore-rehearsal-1` | `verdify-20261223T091712Z` | 10,042 s | 732 s | fail: one index is built in parallel and found no room in the container's 64 MB of `/dev/shm`. The script builds indexes without parallel workers since then |
| 2026-12-23 | `restore-rehearsal-2` | `verdify-20261223T091712Z` | 11,731 s | 705 s | pass; API, ingestor and MCP server log in |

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

After a crash of the storage server that holds the archive, take a base backup by
hand (step 7 [below](#put-a-recovered-copy-into-service)): the last minute of
writes that it confirmed can be missing, and no recovery gets past a gap in the
WAL.

The nightly job also lists the backup `20261223T071719` with the status FAILED. It
is a failed trial and can stay: the drill and a recovery start only from a complete
backup, and the 7-day clean-up of backups and WAL passes over it.

A copy from before 22 December 2026, 18:03 MST (2026-12-23T01:03Z) brings back,
switched on, the two daily jobs that delete climate and power readings after 365
days. The drill and the pair restore open a copy without background jobs and
remove the two. Start such a copy in no other way.

### Run the PITR drill

The drill Job reads the archive with the read-only key, restores the newest base
backup that ends before the target, replays WAL to the target
(`recovery_target_time`, then promote) in `emptyDir` on a local socket, and
checks the copy: the extension, ledger and hypertables are present, every
materialized view is populated, the newest `climate` row is within the RPO limit
of the target, the Timescale ownership guard of the paired restore passes, and the
login check that the API, the ingestor and the MCP server make on every connection
accepts all three. So each run rehearses the copy that a real recovery
[puts into service](#put-a-recovered-copy-into-service). It has no service-account
token and no production DB credential, and its NetworkPolicy allows only DNS and
the archive endpoint, so it cannot reach `verdify-db`.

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
copy; limit `PITR_MAX_RTO_SECONDS=7200`), `semantic_ok`, `logins` (the services
that were accepted) and `step_seconds` (what the base backup, the WAL and the
checks took). Delete the Job by exact name after recording the receipt below.

| Date (UTC) | Job | Base backup | Target | Achieved RPO | Measured RTO | Result |
|---|---|---|---|---|---|---|
| 2026-12-01 | `vp1548-pitr-1` | `20261201T050521` | 2026-12-01T05:30:00Z | 5 s | 175 s | pass; 24 h row counts equal to production for all 17 hypertables |
| 2026-12-22 | `image-refresh-pitr-1` | `20261222T030703` | 2026-12-22T05:40:00Z | 4 s | 263 s (base backup 196 s, WAL 60 s) | pass |
| 2026-12-23 | `recovery-rehearsal-1` | `20261223T030741` | 2026-12-23T11:48:00Z | 2 s | 282 s (base backup 112 s, WAL 166 s, checks 3 s) | pass; API, ingestor and MCP server log in |

## Put a recovered copy into service

For when the database is lost, or when so much of it is wrong that all of it has to go back to an earlier moment. If
only some rows are wrong or missing, [read them from a copy](#read-rows-from-a-copy) instead.

The copy goes on a new volume and the old one is kept, so every step can be undone (step 8). Meanwhile the controller
runs the greenhouse by itself, except the lights ([Running alone](../CONTROL-ARCHITECTURE.md#6-running-alone)). Alerts
will fire.

**Agents do not run steps 3 and 4 as they stand, by hand or in a script.** Step 4 deletes two volume claims, one of them the
database's, and so does a new try of step 3. A person with that right runs them. A way that deletes no claim is in
preparation (#2390) and will replace them.

Nobody may sync `verdify-prod-dark` before step 6: a sync starts the writers. Work in one `bash`, on a new branch from
`main`, with `kubectl`, `jq` and `perl`.

```sh
k() { kubectl --context vallery -n verdify-prod "$@"; }
WRITERS=(verdify-ingestor verdify-setpoint-server verdify-api verdify-mcp verdify-operator-api)
CRONJOBS=(verdify-band-curve-refresh verdify-db-backup verdify-db-base-backup verdify-greenhouse-brief
  verdify-lab-publisher verdify-vision)
```

**1. Choose the moment**, in UTC and in the last seven days: the last good minute, or the minute before the database
failed.

```sh
T=2026-12-22T05:40:00+00:00
```

**2. Stop the writers, then the database.** A clean stop also sends the last WAL to the archive. Repeat the third line
until it names no job of the six CronJobs. If the database is down already, leave out the checkpoint.

```sh
k scale deployment "${WRITERS[@]}" --replicas=0
for c in "${CRONJOBS[@]}"; do k patch cronjob "$c" -p '{"spec":{"suspend":true}}'; done
k get jobs -o json | jq -r '.items[] | select(.status.active) | .metadata.name'
k exec verdify-db-0 -- psql -U verdify -d verdify -c CHECKPOINT
k scale statefulset verdify-db --replicas=0
k wait --for=delete pod/verdify-db-0 --timeout=5m
```

**3. Make the copy on a new volume**, with the drill's Job.

```sh
k apply -f - <<'YAML'
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: db-data-recovered}
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: longhorn-v1-workspace-rwo
  resources: {requests: {storage: 50Gi}}
YAML
# Makes a restore Job write to that volume, on a machine where the database can run.
on_new_volume() {
  jq --argjson node "$(k get statefulset verdify-db -o json | jq .spec.template.spec.nodeSelector)" '
    if .kind != "Job" then . else .spec.template.spec |= (
      .priorityClassName = "estate-production" | .nodeSelector = $node
      | (.volumes[] | select(.name == "restore-data")) =
          {name: "restore-data", persistentVolumeClaim: {claimName: "db-data-recovered"}}) end'
}
k create job verdify-db-recovery-1 --from=cronjob/verdify-db-pitr-drill --dry-run=client -o json |
  k set env --local -f - PITR_TARGET_TIME="$T" -o json | on_new_volume | k apply -f -
until k logs -f job/verdify-db-recovery-1; do sleep 5; done
```

The last line must say `"result":"pass"` and `"logins":"api ingestor mcp"`. If the log says that recovery ended before
the target, the archive does not reach that far: take a minute before the last completed transaction it shows. If it
says that climate telemetry is stale, take a minute at most 15 minutes after the last reading; the line above says how
long before `$T` that was. To try again, first delete the Job and the claim `db-data-recovered`; the Job refuses a
volume that already holds data.

**4. Put the new volume under the database.** Write the two names down, and go on only when both volumes say `Retain`.

```sh
OLD=$(k get pvc db-data-verdify-db-0 -o jsonpath='{.spec.volumeName}')
NEW=$(k get pvc db-data-recovered -o jsonpath='{.spec.volumeName}')
echo "OLD=$OLD NEW=$NEW"
k patch pv "$OLD" "$NEW" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
k get pv "$OLD" "$NEW" -o custom-columns=NAME:.metadata.name,RECLAIM:.spec.persistentVolumeReclaimPolicy
```

A claim cannot change its volume, so it is deleted and made again. The finished base backups go first: while their pods
exist, they hold the claim.

```sh
k delete job verdify-db-recovery-1
k delete pvc db-data-recovered
# Puts volume $1 under the stopped database, and its name into Git.
use_volume() {
  k delete job -l app.kubernetes.io/component=db-base-backup
  k delete pvc db-data-verdify-db-0
  k patch pv "$1" --type=json -p '[{"op": "replace", "path": "/spec/claimRef", "value": {"apiVersion": "v1",
    "kind": "PersistentVolumeClaim", "namespace": "verdify-prod", "name": "db-data-verdify-db-0"}}]'
  perl -pi -e "s/^  volumeName: .*/  volumeName: $1/" deploy/k8s/overlays/prod/db-data-protected-pvc.yaml
  k apply -f deploy/k8s/overlays/prod/db-data-protected-pvc.yaml
  k wait --for=jsonpath='{.status.phase}'=Bound pvc/db-data-verdify-db-0 --timeout=2m
}
use_volume "$NEW"
```

Merge the changed `db-data-protected-pvc.yaml` now: while Git has the old name, a sync fails.

**5. Start the database and check it.**

```sh
k scale statefulset verdify-db --replicas=1
k rollout status statefulset/verdify-db --timeout=30m
k exec verdify-db-0 -- psql -U verdify -d verdify -At -c "SELECT max(ts) FROM climate" \
  -c "SELECT max(filename) FROM schema_migrations WHERE source = 'db/migrations'"
for s in api:fn_runtime_attest_ordinary_login ingestor:fn_runtime_attest_ordinary_login \
    mcp:fn_mcp_runtime_attest_ordinary_login; do
  k exec verdify-db-0 -- psql -U "verdify_${s%%:*}_runtime_login" -d verdify -Atc "SELECT public.${s#*:}()"
done
```

It prints a time in the minute before `$T`, the copy's newest migration and three times `t`. The login receipts need no
renewal: a copy from the archive is the same cluster. If the database does not start, or on an `f`, go back (step 8).

**6. Start the writers.** If `db/migrations` holds a newer migration than the copy, run the full sync of
[laptop-operator.md](laptop-operator.md) section 2 instead of the two `scale` lines: its hook applies what is missing,
and the sync starts the writers. The loop is needed either way.

```sh
k scale deployment verdify-api verdify-mcp --replicas=2
k scale deployment verdify-ingestor verdify-setpoint-server verdify-operator-api --replicas=1
for c in "${CRONJOBS[@]}"; do k patch cronjob "$c" -p '{"spec":{"suspend":false}}'; done
```

Then run the [operator checks](prod-promotion.md#operator-checks).

**7. Take a base backup.** The database now writes a new timeline: until this backup is complete, no recovery reaches a
time after the switch.

```sh
k create job verdify-db-base-backup-recovery-1 --from=cronjob/verdify-db-base-backup
k wait --for=condition=complete job/verdify-db-base-backup-recovery-1 --timeout=60m
```

**8. The way back**, as long as the old volume exists: step 2, then `use_volume "$OLD"`, merge, and steps 5 to 7. The
readings from `$T` to the stop are only on the old volume, those since the switch only on the new one. Keep the volume
that is not in use until the database is proven. Deleting it, and the backups of the new volume, are maintained outside
this repository.

The drill took 263 s on 22 December 2026, on a throwaway volume. The last planned restart of the database took about
40 s that day, the base backups of 22 and 23 December 16 and 25 minutes. The other steps have not been timed.

### From a nightly set instead

Only when the archive cannot give the copy. A nightly set is up to a day old, and a restore from a dump makes a new
cluster, so four things differ. The restore of step 3 was rehearsed on 23 December 2026 (705 seconds), the four together
were not. The set must hold the newest migration: a migration names the digests of the database it was written for, and
refuses another one.

**Step 3** restores the set, with the repository's `.venv` (`make setup`). The roles have new ids then, so the Job
renews the login receipts. It also gives the database its name back and logs in as the three services. Its log ends with
three `new receipt` lines (keep them for step 6), `logged in as api ingestor mcp` and `PASS`.

```sh
.venv/bin/python scripts/render-backup-pair-restore-job.py --backup-stem verdify-YYYYMMDDTHHMMSSZ --run-id recovery-1 \
  --timescale-version 2.29.2 | k create --dry-run=client -o json -f - | on_new_volume | k apply -f -
until k logs -f job/verdify-backup-pair-restore-recovery-1; do sleep 5; done
```

In step 4, delete these objects instead of `verdify-db-recovery-1`:

```sh
k delete job,configmap,networkpolicy -l app.kubernetes.io/component=backup-pair-restore-recovery-1
```

**Before step 5** the new cluster gets its own name in the archive, in the same pull request as the volume's name. Its
WAL names start again from the beginning, and under the old name the clean-up after a base backup would delete them.

```sh
perl -0pi -e 's/(ARCHIVE_SERVER_NAME\n\s+value: verdify-db)\n/$1-2\n/g; s/(barman verdify-db) %p/$1-2 %p/g' \
  deploy/k8s/base/db-statefulset.yaml deploy/k8s/components/db-backup/base-backup-cronjob.yaml \
  deploy/k8s/components/db-pitr-drill/pitr-drill-cronjob.yaml tests/test_db_pitr.py
k get statefulset verdify-db -o json | sed 's# verdify-db %p# verdify-db-2 %p#' | k replace -f -
```

**After the start in step 5** the new cluster gets what the old one had: a rule for logins over the network, the tuned
settings that matter most (read on 23 December 2026), the owner's password and planner statistics.

```sh
k exec -i verdify-db-0 -- bash -e <<'SH'
sed -i 's/reject$/scram-sha-256/' "$PGDATA/pg_hba.conf"
echo 'host all all all scram-sha-256' >> "$PGDATA/pg_hba.conf"
printf '%s\n' 'max_worker_processes = 31' 'max_locks_per_transaction = 128' 'random_page_cost = 1.1' 'jit = off' \
  >> "$PGDATA/postgresql.conf"
printf '%s\n%s\n' "$POSTGRES_PASSWORD" "$POSTGRES_PASSWORD" | psql -qX -U verdify -d verdify -c '\password verdify'
vacuumdb -U verdify -d verdify --analyze-only
SH
k delete pod verdify-db-0
k rollout status statefulset/verdify-db --timeout=30m
```

**Step 6** is a release with a full sync. Each release compares the receipts with digests in Git, so the three from the
Job's log go in as the newest: `SUCCESSOR_<n>_DIGESTS` and `SUCCESSOR_<n>_MCP_DIGEST` in
`scripts/c0-migration-delivery.py`, `SUCCESSOR_<n>` in `scripts/bootstrap-six-runtime-roles.py`, and the test of
migration `<n>`. Merge them, promote the new images and run the full sync ([prod-promotion.md](prod-promotion.md)). Its
hooks give every service login its password, and it starts the writers. Then run the loop of step 6.
