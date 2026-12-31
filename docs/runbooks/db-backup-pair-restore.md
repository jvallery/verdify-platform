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
setting other than `search_path` and the time limits of the Grafana and dashboard logins exists, or if a password
clause appears. It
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
version fails. The Job runs the drill's image, which ships the 2.25.2, 2.29.2 and
2.29.3 libraries. Production moved to 2.29.2 at 2026-12-01 00:03Z (#1830) and
to 2.29.3 on 2026-12-24, when migration 343 was applied (#2390). Pairs dumped
before the first move restore with `--timescale-version 2.25.2`, those between
the two with `2.29.2`, later ones with `2.29.3`.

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
| from January 2027 | `2.29.3` |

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
02:47 UTC, on the pair of 02:17 UTC, about 30 minutes old. At run time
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
| Drill interval | 7 days; `VerdifyDbRestoreDrillStale` (monitoring-stack) fires after 8 days without a successful run | CronJob schedule |

Read the receipt from the Job log or the Pod termination message:

```sh
JOB=verdify-db-restore-drill-29933447      # the run you want: get jobs -l app.kubernetes.io/component=db-restore-drill
kubectl --context vallery -n verdify-prod logs "job/$JOB" | grep verdify_restore_drill_receipt
kubectl --context vallery -n verdify-prod get pod -l app.kubernetes.io/component=db-restore-drill \
  -o jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'
```

Fields: `result`, `source_tier`, `backup` (stem), `backup_epoch`,
`start_epoch`, `end_epoch`, `rpo_seconds`, `rto_seconds`, the two thresholds
with `rpo_ok`/`rto_ok`, `restore_exit` and `semantic_ok`. Drill age reaches
Prometheus through kube-state-metrics CronJob status, the same channel as
`VerdifyDBBackupStale`. To run it now, `kubectl --context vallery -n verdify-prod create job --from=cronjob/verdify-db-restore-drill <name>` and delete that Job by exact name after reading its receipt.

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
tier; the storage owner copies that bucket off site. Nothing is stored on a Longhorn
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
NAME=vp-pitr-1                    # a name of your own
# Target: 10 minutes before the start, to the minute.
kubectl --context vallery -n verdify-prod create job --from=cronjob/verdify-db-pitr-drill "$NAME"
# Or a named timestamp: render, set PITR_TARGET_TIME (ISO 8601 with an offset), apply.
kubectl --context vallery -n verdify-prod create job --from=cronjob/verdify-db-pitr-drill "$NAME" \
  --dry-run=client -o yaml > /tmp/vp-pitr.yaml   # edit PITR_TARGET_TIME, e.g. 2026-12-01T03:15:00+00:00
kubectl --context vallery -n verdify-prod apply -f /tmp/vp-pitr.yaml
kubectl --context vallery -n verdify-prod wait --for=condition=complete "job/$NAME" --timeout=8m  # repeat until done
kubectl --context vallery -n verdify-prod logs "job/$NAME" | grep -E 'verdify_pitr_drill_(receipt|counts)'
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

**What is proven.** The copy, its checks and the three logins were rehearsed (the drill tables above), and on 28 December
2026 the way from a nightly set and the binding of a volume, on throwaway objects
([times](#rehearsal-of-28-december-2026)). The full return to service, steps 3 to 7 with production's services on a
recovered copy, was **never rehearsed**. Read the output of every step before the next one.

The copy goes on a new volume and the old one is kept, so every step can be undone (step 8). Meanwhile the controller
runs the greenhouse by itself ([Running alone](../CONTROL-ARCHITECTURE.md#6-running-alone)). It switches the lights too, by
its own clock and through Home Assistant, and needs no database for it. Alerts will fire.

The copy goes straight onto a **new claim**. The StatefulSet then begins at another number: with `spec.ordinals.start: 1`
its pod is `verdify-db-1` on the claim `db-data-verdify-db-1`. Its labels stay, so the Service and the network policies
find it as before. `scripts/db-recover.py` does the steps. It cannot delete anything, and it cannot change a claim or a
volume; at the end of each step it compares the old claim and its volume with the beginning. Its head describes what else
it checks. Every step that stops says whether it changed something.

**Nobody syncs `verdify-prod-dark` from step 3 until the pull request of step 6 is merged.** A sync in between would start
the writers, or set the number back. Argo CD does not sync this Application by itself. Work from a checkout of `main` with
its `.venv` (`make setup`), `kubectl` and `kustomize`.

```sh
recover() { .venv/bin/python scripts/db-recover.py "$@"; }
recover check                                     # reads only
IMAGE=$(kubectl --context vallery -n verdify-prod get statefulset verdify-db -o jsonpath='{.spec.template.spec.containers[0].image}')
```

**1. Choose the moment**, in UTC and in the last seven days: the last good minute, or the minute before the database
failed. While the database still runs, take one at least 10 minutes ago: its WAL is in the archive then.

```sh
T=2026-12-22T05:40:00+00:00
```

**Is `$T` before 2026-12-24T23:53:00+00:00?** Then read [A copy from before migration 346](#a-copy-from-before-migration-346)
now, while production still runs. Such a copy cannot simply go into service: the services of today need migration 346,
and it refuses an older copy. The same holds for a `$T` before any later migration that
[has such a limit](#which-other-migrations-have-such-a-limit).

What becomes of the readings:

| Written | Where they are afterwards |
|---|---|
| up to `$T` | in the copy |
| from `$T` until the writers stop in step 3 | only on the old volume. The controller does not send them again, because it saw the ingestor connected. They can be read from the old volume and added later; that step has not been rehearsed. So nobody changes plans, settings or commands on the dashboard after `$T` |
| while the ingestor is stopped, up to 24 hours | the controller sends them when it is back: once a minute the indoor temperature and dew point, the outdoor temperature and the water meter, and every relay change |
| the same time, everything else | a gap. Nobody keeps it: the single wall probes, soil, light and CO2 readings, the weather station's other values, the power meters, the hydroponic meter, the controller's log and diagnostics |
| from the start of the services on | in the new database |

**If `recover check` stops because the claim in use is missing or `Lost`,** or if the database runs and is empty, look for
the volume first. The name of the volume is in Git, for the claim of number 0 in
`deploy/k8s/overlays/prod/db-data-protected-pvc.yaml`. `CLAIM` is the name that the check printed.

```sh
CLAIM=db-data-verdify-db-0
FILE=deploy/k8s/overlays/prod/db-data-protected-pvc.yaml
VOLUME=$(awk '$1 == "volumeName:" {print $2}' "$FILE")
kubectl --context vallery -n verdify-prod scale statefulset/verdify-db --replicas=0
kubectl --context vallery -n verdify-prod get pods -l app.kubernetes.io/component=db      # until there is none
kubectl --context vallery get pv "$VOLUME" -o custom-columns=PHASE:.status.phase,KEEPS:.spec.persistentVolumeReclaimPolicy,CLAIM:.spec.claimRef.name
kubectl --context vallery -n longhorn-system get volumes.longhorn.io "$VOLUME"
kubectl --context vallery -n verdify-prod get pvc "$CLAIM" -o custom-columns=PHASE:.status.phase,VOLUME:.spec.volumeName
```

The database is at 0 first, because the StatefulSet makes a missing claim again by itself, with an empty volume. The
readings are in the Longhorn volume. The `pv` is only the object by which Kubernetes finds it, and it can be made again.

- **Both are there, and the claim is `Bound` to `$VOLUME`.** The volume was never away. Set the database to 1 again, and go
  on with step 2 if its readings are wrong or missing.
- **Both are there, and the claim is anything else.** Nothing is lost: bind the volume to its claim
  again. If there is a claim, it is `Lost` or `Pending`, or it names another volume than `$VOLUME`, so it holds no readings
  from before the loss: delete it. Kubernetes keeps a claim in `Terminating` as long as any pod names it, a finished one
  too. The finished pods of the base backup do, for two days. So look first, and delete the Jobs of the pods that are
  listed, by exact name; keep a log that you still need. Never remove the claim's finalizer by hand.

  ```sh
  kubectl --context vallery -n verdify-prod describe pvc "$CLAIM" | grep -A9 'Used By'      # pods that name the claim
  kubectl --context vallery -n verdify-prod delete job verdify-db-base-backup-NUMBER        # each Job of these pods
  ```

  If there is a claim, delete it by name and UID with `gitops/tools/uid_delete.py`. The tool is in jvallery/estate-platform:
  `ESTATE` is the path of a checkout of its `main`, and everything else here still runs from this repository. The first call
  is the check and changes nothing. Give the second one, with `--apply`, only after the check has ended with `PASSED`.

  The tool accepts a claim that is `Lost` or `Pending`. For one that is still `Bound` to another volume, add
  `--for-volume "$VOLUME"` to both calls, right after `"$CLAIM_UID"`: that is the volume that is to take its place. The tool
  refuses while a pod names the claim, a finished one too, and says what is missing. It never deletes a volume.

  ```sh
  ESTATE=../estate-platform                                                                 # the path of that checkout
  CLAIM_UID=$(kubectl --context vallery -n verdify-prod get pvc "$CLAIM" -o jsonpath='{.metadata.uid}')
  kubectl --context vallery proxy --address=127.0.0.1 --port=8011 & PROXY=$!; sleep 2
  python3 "$ESTATE/gitops/tools/uid_delete.py" 8011 --claim "verdify-prod/$CLAIM" "$CLAIM_UID"            # the check
  python3 "$ESTATE/gitops/tools/uid_delete.py" 8011 --claim "verdify-prod/$CLAIM" "$CLAIM_UID" --apply    # after PASSED
  kill "$PROXY"
  ```

  Go on when it has printed `DELETED`, or when there was no claim:

  ```sh
  kubectl --context vallery patch pv "$VOLUME" --type=json \
    -p '[{"op":"remove","path":"/spec/claimRef/uid"},{"op":"remove","path":"/spec/claimRef/resourceVersion"}]'
  kubectl --context vallery create -f "$FILE"
  kubectl --context vallery -n verdify-prod get pvc "$CLAIM"                                # Bound, on $VOLUME
  kubectl --context vallery -n verdify-prod scale statefulset/verdify-db --replicas=1
  ```

  If the database then answers with its readings, no recovery is needed. If not, go on with step 2: `recover check`
  passes now.
- **Only the `pv` is `NotFound`.** Nothing is lost here either. First delete the claim if there is one, as above, with the
  Jobs whose pods name it: a `Pending` one would take the new `pv`. Then make the `pv` again for the Longhorn volume, with the size that `$FILE` names, and go on
  above with `create -f "$FILE"`, without the `patch`:

  ```sh
  kubectl --context vallery create -f - <<EOF
  apiVersion: v1
  kind: PersistentVolume
  metadata: {name: $VOLUME}
  spec:
    accessModes: [ReadWriteOnce]
    capacity: {storage: 50Gi}
    claimRef: {namespace: verdify-prod, name: $CLAIM}
    csi: {driver: driver.longhorn.io, fsType: ext4, volumeHandle: $VOLUME}
    persistentVolumeReclaimPolicy: Retain
    storageClassName: longhorn-v1-workspace-rwo
    volumeMode: Filesystem
  EOF
  ```

- **The server says `NotFound` for both.** The volume is lost, and all readings after `$T` with it. There is no way back to
  it (step 8). Look at the claim:
  - `NotFound`: leave the database at 0. Give every step up to `render` in step 6 the option `--lost-claim "$CLAIM"`.
  - `Lost`, or `Pending`: the same, but delete a `Pending` claim first, as above. It has no volume.
  - `Bound` to another volume: the StatefulSet has made the claim again, and that volume holds nothing from before the
    loss. Go on **without** the option, and leave the database at 0.

  The script refuses the option while a volume of the claim is there, in Kubernetes or in Longhorn. The new claim gets its
  size and class from the StatefulSet.
- **There is no answer, or another error.** That is not a lost volume. Repair the access first.

Binding a volume again, with its `pv` and with a new one, was rehearsed on a throwaway volume on 28 December 2026
([times](#rehearsal-of-28-december-2026)). The way without the claim is only covered by `tests/test_db_recover.py`.

**2. Make the copy on the new claim**, with the archive drill's Job. The old database may still run meanwhile, or be lost.

```sh
recover copy --target "$T"
```

It ends with the receipt of the copy, the names in the archive, and the backup schedules of the two volumes side by side.
Compare `latest_migration` in the receipt with the newest file in `db/migrations` **before step 3**. If they differ, read
step 5 to its end first: nothing has been stopped yet, and another `$T` still costs nothing.
If the log says that recovery ended before the target, the archive does not reach that far: take a minute before the last
completed transaction it shows. If it says that climate telemetry is stale, take a minute at most 15 minutes after the last
reading. A second try takes the next number, `--ordinal 2`, here and in `stop` and `start`: a claim that was used once is
never used again, and the first one stays.

After an earlier recovery the archive has more than one name. The CronJob `verdify-db-pitr-drill` holds the one in use, and
that is what is read. For a moment before that recovery, name the older one: `--from-archive verdify-db`.

**3. Stop the writers, then the database.** The step first checks that the copy is good, that it is the one of `$T` made for
this very claim, and that the new claim and its
volume are kept; if not, it changes nothing and production goes on. The writers are still stopped before the database;
copying earlier does not replace that. A clean stop also sends the last WAL to the archive. The step waits until no Job of
the six CronJobs runs, which can take five minutes. Then it reads the claims, the volumes and the syncs once more. If it
stops there, the database still runs, and `recover writers` starts the services again. It needs only the running database
and no sync, and names the fault that is to be repaired before the next try.

```sh
recover stop --target "$T"
```

**4. Start the database on the new claim.** `$IMAGE` must be the image the StatefulSet has. If the copy needs another one,
because the recovery goes back to before an update, change it now, while no pod runs: `kubectl --context vallery -n
verdify-prod set image statefulset/verdify-db postgres="$IMAGE"`.

```sh
recover start --target "$T" --image "$IMAGE"
```

It gives the server the next free name in the archive, `verdify-db-2` after `verdify-db`, sets the number, starts the pod
and asks the database for its newest reading, its newest migration, its timeline and the three logins. The login receipts
need no renewal: a copy from the archive is the same cluster. If the database does not start, or one check fails, go back
(step 8).

Why a new name: a recovered server begins a new timeline and takes the lowest number for it that it finds free. It recovers
with archiving off, so the file that marks this timeline never reaches the archive, and a second recovery from the same
backup would take the same number. Under one name the two would write files of the same name. Under a new name the old
archive stays whole, also for going back to the old volume.

**5. Start the services.** Compare the newest migration of the copy, which step 4 printed as `newest_migration`, with the
newest file in `db/migrations`. If they are the same, start the services here. If the copy is older than 346, go to
[A copy from before migration 346](#a-copy-from-before-migration-346) instead. If `db/migrations` holds another newer
migration than the copy, the services need it: run step 6
first, and its sync applies the migration and starts them. The exception is a recovery that is meant to undo that migration:
then start the services here, put the reverts of the migration and of its images into the pull request of step 6, and sync
nothing before all of them are merged. A sync before that applies the migration again.

```sh
recover writers
```

`verdify-db-base-backup` **stays suspended**. It mounts the claim by its name, so until Git and the cluster name the new
claim it would copy the old volume's files. Then run the [operator checks](prod-promotion.md#operator-checks).

**6. Git, then one full sync.** On a new branch from `main`:

```sh
recover git --checkout .        # with --lost-claim "$CLAIM" if step 1 said so, here and for `render`
git add --all deploy/k8s        # a new claim is a new file, which `git diff` and `git commit -a` leave out
git diff --cached
```

It writes the number, every new claim with its volume and its protection (also that of a copy that failed), the new archive name and the base backup's claim.
The old claim stays in Git. A claim named with `--lost-claim` leaves it: no volume can ever bind it, and the sync would
wait for it without end. If its object is still there as `Lost`, delete it now, before the sync, with
`uid_delete.py --claim` as in step 1: first the check, then, after `PASSED`, the same call with `--apply`. Merge the pull
request, then compare the render at the merge commit with what runs, and sync only when this passes:

```sh
recover render --checkout .
```

Then the full sync of [laptop-operator.md](laptop-operator.md) section 2.

**7. Take a base backup**, without `--lost-claim`: that claim is gone from Git and from the cluster. Until it is complete, no recovery reaches a time after the switch. The step refuses while the
base backup names another claim or archive than the database has.

```sh
recover after
```

If step 2 said that the backup schedules are not the same, they are brought into line in the storage repository now.

**8. The way back** to the old volume. If step 4 stopped before it changed the number, the database is at 0 where it was:
then only the second command. `kubectl --context vallery -n verdify-prod get statefulset verdify-db -o
jsonpath='{.spec.ordinals.start}'` prints nothing or `0` in that case.

```sh
recover stop --return --ordinal 0
recover start --return --ordinal 0 --archive verdify-db --image "$IMAGE"
```

with the number and the archive name that belong to that volume, and the image it last ran with, set as in step 4: a
volume that an update has changed does not work with the image from before the update. Then steps 5 to 7. The readings from
`$T` to the stop are only on the old volume, those since the switch only on the new one. Keep the volume that is not in use
until the database is proven. Its removal, and that of its backups, is a decision and a step of its own, outside this
repository.

**Rehearsal.** `recover check --rehearsal`, `recover copy --rehearsal --target "$T"`, `recover start --rehearsal
--target "$T" --image "$IMAGE"` and `recover end --rehearsal` go the same way beside production, on the StatefulSet `verdify-db-rehearsal` and a
claim of its own. That server has no archive, no Secret and no network. Its StatefulSet, claim and volume stay afterwards;
`end` prints their names.

The drill took 263 s on 22 December 2026, on a throwaway volume. The last planned restart of the database took about
40 s that day, the base backups of 22 and 23 December 16 and 25 minutes. This way as a whole has not been timed yet.

### A copy from before migration 346

Migration 346 was applied on 24 December 2026 at 23:51:56 UTC. It drops tables, and it refuses to run in two cases:

- more than four days after the moment of its archive, so always **after 28 December 2026, 22:49 UTC**;
- when its tables do not hold exactly the rows of the archive. So it can refuse a copy from before 24 December 2026,
  22:49 UTC on any day.

Then the hook `verdify-migrate` fails, and with it the sync of step 6. The services of today need 346 and the migrations
after it, so `recover writers` is no way out either. This matters for a `$T` before that migration: until about
31 December 2026 the archive still reaches back so far. In this order:

1. **Take a later moment** if you can: a `$T` from 2026-12-24T23:53:00+00:00 on has all the migrations up to 349, and
   nothing of this section applies.
2. **If only some rows are needed,** leave production as it is and [read them from a copy](#read-rows-from-a-copy).
3. **If all of it has to go back,** the copy goes into service with the release that ran at `$T`. The migrations are not
   forced onto it, and no applied migration is edited. Do steps 1 to 4, and leave out `recover writers`: the services stay
   stopped until the sync. Find the release before step 3, because step 4 needs its database image:

   ```sh
   kubectl --context vallery -n argocd get application verdify-prod-dark \
     -o jsonpath='{range .status.history[*]}{.deployedAt} {.revision}{"\n"}{end}'
   R=0123456789abcdef                    # put in the revision of the last line before $T
   git ls-tree --name-only "$R" db/migrations/ | grep -E '/[0-9]{3}-' | tail -1            # its newest migration
   git show "$R:deploy/k8s/base/db-statefulset.yaml" | grep 'image:'                       # its database image: set $IMAGE to it
   ```

   Argo CD keeps only the last ten syncs. If the list begins after `$T`, take the newest commit of `main` before `$T`
   (`git log --first-parent --format='%H %cI' --before="$T" -5 origin/main`), and go further back until its newest migration
   is the one of the copy. A commit that was merged and never synced is possible there: compare its digests with the image
   pull requests of that day.

   The newest migration there must be the `newest_migration` of step 4. The one exception is a release that brought only
   the new database image, before its migration (343). On the new branch, take everything from that release but the
   documents, the checks, this tool and the StatefulSet, which keeps the arguments that the server runs with now. Then
   write the database image and the new claim into it:

   ```sh
   git restore --source="$R" --staged --worktree -- . ':!docs' ':!.github' ':!ci' \
     ':!scripts/db-recover.py' ':!scripts/longhorn_room.py' ':!tests/test_db_recover.py' \
     ':!scripts/check-private-names.py' ':!deploy/external-hosts.yaml' ':!deploy/k8s/base/db-statefulset.yaml'
   sed -i "s|^\( *image: \).*verdify-timescaledb@.*|\1$IMAGE|" deploy/k8s/base/db-statefulset.yaml
   git diff --cached --diff-filter=A --name-only origin/main -- deploy   # files that have left Git since that release
   recover git --checkout .
   git add --all deploy/k8s
   git diff --cached "$R" -- deploy/k8s              # the StatefulSet, the number, the claims and the archive name
   recover render --checkout .
   python3 scripts/check-private-names.py
   ```

   - A file that the third command lists belongs to something that was given up or is kept elsewhere now, a route of the
     shared ingress or an old claim for example. If its object does not run today, take the file and its line in the
     kustomization out again: Argo CD's project can refuse the whole sync for it. A ConfigMap that a workload of that
     release reads stays.
   - The last command is the first part of `ci / secret-scan`. Older files hold names that it refuses. Take today's version
     of each file it lists (`git restore --source=origin/main --staged --worktree -- FILE`) and do what else it says.
     `version-register.json` then needs the digest of `$IMAGE` in the row `verdify-timescaledb`.
   - The other checks were not tried on such a pull request. Count on repairs, and on some hours without the services.

   The title of the pull request begins with `Rollback`, otherwise `pin-origin` refuses the older digests. It takes back
   the dashboard as well, which goes live with the merge. It flashes nothing. Then the full sync, which starts the
   services, `recover writers` for the CronJob that the sync leaves suspended (`verdify-greenhouse-brief`, whose `suspend`
   is not in Git), and step 7. Until the step "Forward again" below is done, merge no image pull request: its `verdify-migrate` holds 346.

**Forward again,** when the database is proven: the dropped objects need a new archive, written from the database that
runs now ([how](drop-archives.md#writing-an-archive)). 346 is not applied there, so it may change: it gets the moment and
the row counts of that archive, and the files after it get the digests that follow from that. This is a release of its
own, with its own qualification.

This order is worked out from the migrations and the render, and was never rehearsed.

#### Which other migrations have such a limit?

Each one that deletes rows on the word of an archive. Read it before you
choose `$T`:

```sh
grep -n -A1 "v_complete_to < now()" db/migrations/*.sql
```

On 26 December 2026 there are two: 342, with 35 days (until 27 January 2027, 22:07 UTC), and 346, with four. Both also
compare row counts. After each new drop of this kind a copy from before it has the same limit, for the seven days that
the archive reaches back.

### From a nightly set instead

Only when the archive cannot give the copy. A nightly set is up to a day old, and a restore from a dump makes a new
cluster, so four things differ. They were rehearsed together on 28 December 2026
([times, and what is still open](#rehearsal-of-28-december-2026)).

**Does the set hold the newest migration?** The Job's log names the set's `latest_migration`; compare it with the newest
file in `db/migrations`. If a newer one is there, today's release cannot start on the set: a migration names the digests
of the database it was written for, and refuses another one. The rehearsal showed it, with a set one day old and
four migrations behind. Then the set goes into service with the release that ran when it was written. Find that release and
bring it back as in item 3 of [A copy from before migration 346](#a-copy-from-before-migration-346), with the time of the
set as `$T`, and put the receipts
of step 6 below into its files, under the set's newest migration. Leave out the newer migrations and their images until
their digests have been measured again on the new database. A set from before 25 December 2026, the monthly one of
December included, is only for [reading rows](#read-rows-from-a-copy).

**Step 2** restores the set onto the new claim. The roles have new ids then, so the Job renews the login receipts. It also
gives the database its name back and logs in as the three services. Its log ends with three `new receipt` lines (keep them
for step 6), `logged in as api ingestor mcp` and `PASS`. Two restores of one set gave the same three receipts. So if the
weekly drill has already restored this set, its log has them, and the pull request of step 6 can begin during the copy.

The run id ends with the number of the new pod: `recovery-1` for `verdify-db-1`. After an earlier recovery, or on a second
try, it is `recovery-2` here and in the names below, and `copy`, `stop` and `start` get `--ordinal 2`.

```sh
.venv/bin/python scripts/render-backup-pair-restore-job.py --backup-stem verdify-YYYYMMDDTHHMMSSZ --run-id recovery-1 \
  --timescale-version 2.29.3 > set.yaml
recover copy --nightly set.yaml
kubectl --context vallery -n verdify-prod logs job/verdify-backup-pair-restore-recovery-1 | tail -8
```

**In steps 3 and 4** name the Job: `recover stop --copy-job verdify-backup-pair-restore-recovery-1`, then
`recover start --image "$IMAGE" --copy-job verdify-backup-pair-restore-recovery-1`. The new cluster's WAL names start again from the beginning; the new name in
the archive, which every start gets, keeps them apart.

**After step 4** the new cluster gets what the old one had: a rule for logins over the network, the tuned
settings that matter most (read on 23 December 2026), the owner's password and planner statistics.

```sh
kubectl --context vallery -n verdify-prod exec -i statefulset/verdify-db -c postgres -- bash -e <<'SH'
sed -i 's/reject$/scram-sha-256/' "$PGDATA/pg_hba.conf"
echo 'host all all all scram-sha-256' >> "$PGDATA/pg_hba.conf"
printf '%s\n' 'max_worker_processes = 31' 'max_locks_per_transaction = 128' 'random_page_cost = 1.1' 'jit = off' \
  >> "$PGDATA/postgresql.conf"
printf '%s\n%s\n' "$POSTGRES_PASSWORD" "$POSTGRES_PASSWORD" | psql -qX -U verdify -d verdify -c '\password verdify'
vacuumdb -U verdify -d verdify -j 8 --analyze-only
SH
kubectl --context vallery -n verdify-prod rollout restart statefulset/verdify-db
kubectl --context vallery -n verdify-prod rollout status statefulset/verdify-db --timeout=30m
```

**Leave out step 5: no `recover writers`.** The roles of a nightly set have no passwords, so no service could log in. The
services stay stopped until the full sync of step 6, whose hooks set the passwords. That includes a pull request with its
checks and a build of the migrate image: count on more than an hour, beside the 20 minutes or so of the steps before it.

**Step 6** is a release with a full sync. Each release compares the receipts with digests in Git, so the three from the
Job's log go in as the newest: the `seals` of the last entry of
`scripts/migration-register.json`, and the migration's name in
`RESEALED_AFTER_RESTORE` of `tests/test_migration_inventory.py`. Merge them, promote the new images and run the full
sync ([prod-promotion.md](prod-promotion.md)). Its hooks give every service login its password, and it starts the
writers. Run `recover git --checkout .` for the same pull request, `recover render` before the sync, the operator checks
after it, `recover writers` for the CronJob `verdify-greenhouse-brief`, which the sync leaves suspended, and then step 7.

#### Rehearsal of 28 December 2026

On a StatefulSet, a claim and a volume of its own, beside production, with the set `verdify-20261227T091712Z` (663 MB, 6.9 GB
restored) and the code of `copy --nightly` and `start --copy-job` under other names. The set was first copied from the
backup volume at 20 MB/s, and the Job restored from that copy.

| Step | Time | Result |
|---|---|---|
| Copy of the set from the backup volume, slowed down on purpose | 33 s | |
| 2, the restore Job on the new claim | 696 s | `PASS`, 588,968 `climate` rows |
| 4, `start`, until the pod is ready | 25 s | newest migration 352, three logins on the local socket |
| After step 4: login rule, settings, password, statistics | 289 s | nearly all of it is the statistics, one table at a time. A second run with `-j 8`, on a warm cache, took 102 s, so the command has `-j 8` now |
| After step 4: the restart | 15 s | the four settings are in force |
| 6, the receipts written into the three files of the set's release | | the four test files that read them pass |
| 6, the migrate hook without the new receipts | 12 s | refuses: `reviewed post-249 boundary is not exact` |
| 6, the migrate hook and the five role hooks with them, one after the other | 94 s | all pass, and set 13 passwords |
| 6, today's migrate hook, with the receipts entered at 352 | 27 s | refuses: `353 refuses an unqualified predecessor`; nothing was changed |
| Logins of the API, the ingestor and the MCP server over the network | | accepted with the password; refused with a wrong one and with none |
| 1, claim deleted, volume bound again by the `patch` | 1 s, and 24 s until the database is ready | the claim hung in `Terminating` until the two finished Jobs that named it were deleted |
| 1, claim and `pv` deleted, `pv` made again | 2 s, and 23 s until ready | |

After each of the two bindings all 80 tables had the same number of rows as before, and after the second one the
logins worked as before. Production ran on: its database was not restarted, and `climate` has no gap.

**Still not rehearsed,** because only a real switch or a real sync shows it: `stop` and `writers`; the database's new name
in the archive, and archiving from the new cluster; the pull request of step 6 with `recover git` and `recover render`,
its checks and the build of its images; the full sync by Argo CD (the hooks ran as plain Jobs, with the two changed scripts
mounted over an existing image); the services on the new database; the base backup of step 7. The passwords were made
for the rehearsal, so the real ones were not tried. The return of an older release for a set that lacks the newest
migration was tried with its hooks only.
