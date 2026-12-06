# Turn on data checksums in verdify-db

Issue: #1949. Without page checksums PostgreSQL cannot tell a page that changed on disk from a good one, so a silent
bit flip is backed up and restored as data. PostgreSQL turns checksums on only in a stopped data directory
(`pg_checksums --enable` reads and rewrites every page). `verdify-db` is one instance on one volume, so the database
is down for the whole conversion: this is an attended release step, run once, at a time the owner has agreed.

The StatefulSet passes `POSTGRES_INITDB_ARGS=--data-checksums` (`deploy/k8s/base/db-statefulset.yaml`), so a fresh
volume initialised by the image starts with checksums. That changes the pod template, so the first sync that delivers
it restarts the database: merge the pull request that adds it only for this window, and deliver it in step 6 below.
Check the live setting with `scripts/verdify-db.sh prod -XAtc 'show data_checksums'`.

## The Job

`job.yaml` is a template with three placeholders: `__CLAIM__` (the claim), `__ACTION__` and `__IMAGE__` (the
StatefulSet's image, by digest):

- `enable`: a directory marked off is switched on, then checked (`pg_checksums --check`); one already marked on is
  only checked.
- `check`: a directory marked on is checked; nothing changes.
- `disable`: a directory marked on is marked off (only the control file is rewritten). It is the rollback in
  "Stopping early".

Render and create one with:

```bash
IMAGE=$(kubectl -n verdify-prod get sts verdify-db -o jsonpath='{.spec.template.spec.containers[0].image}')
sed -e "s|__CLAIM__|db-data-verdify-db-0|g" -e "s|__ACTION__|enable|g" -e "s|__IMAGE__|$IMAGE|g" \
  docs/runbooks/db-data-checksums/job.yaml | kubectl -n verdify-prod create -f -
```

The Job is `verdify-db-checksums-<action>` (delete a finished one before running it again). Its log ends with
`Data page checksum version: 1` and a line `checksums_job action=<action> seconds=<n>`. `pg_checksums` refuses a
directory that was not shut down cleanly and changes nothing then.

**Two writers rule.** The Job and PostgreSQL must never run on one data directory together. Start the database again
only when the Job is `Complete` or `Failed` and `kubectl -n verdify-prod get pods -l job-name=<job>` lists no pod still
running. If a wait times out, keep waiting, or `kubectl -n verdify-prod delete job <job> --cascade=foreground` and
confirm its pod is gone, before the database starts.

## The rehearsal

Run the same Job on a disposable physical copy first: the snapshot, claim and PostgreSQL Job that
`scripts/qualify-migration-successor.py` makes (`DisposableCopy`), with its server stopped cleanly
(`pg_ctl stop -m fast` in its pod) and the Job's `__CLAIM__` set to the copy's claim. The rehearsal measures the
conversion time on production's data and proves the image's `pg_checksums` on it; delete the copy's Job, claim and
snapshot afterwards by exact name. Measured on 2026-12-06 on a copy of production (a 9.5 GB database, 1,224,140 blocks): `enable` rewrote 1,223,162 blocks in 483 s, then `--check` found `Bad checksums: 0` and the control file read `Data page checksum version: 1`; the Job ran 509 s from creation.

## Impact

- The database is down from step 4 to step 6, about 10 to 12 minutes at this size: the shutdown (seconds), the Job
  (about 8 minutes in the rehearsal, more as the data grows), and the restart (the last planned restart was Ready
  about 70 s after its pod was created).
- The greenhouse controller keeps running on its own climate law and last settings; nothing here restarts the
  ingestor or changes what it commands. While the database is down the ingestor cannot store telemetry or read the
  settings it converges the controller to: it queues source observations in its durable spool and drains them when
  the database returns. The API, MCP, the dashboard, the operator API, Grafana panels and the lab site's live panels
  answer errors or stale data until then. Scheduled jobs that run in the window fail once; run any that matter again
  by hand afterwards.
- A database pod that does not come back is the same recovery as a planned restart that fails: the StatefulSet's
  volume is unchanged except for the page checksums.

## Steps

`k` is `kubectl -n verdify-prod`.

1. **Preconditions.** No sync operation is running on `verdify-prod-dark`; no node maintenance window is open on the
   node that holds `verdify-db-0` (the planned-maintenance Lease and `kubectl get nodes`); no CronJob in the namespace
   is running (`k get jobs` shows none active), and none is due during the window (the nightly backup at 02:17 and the
   base backup at 03:07 local time, the restore drill on Mondays at 02:47).
2. **The restorable copy, and the gate.** All three must hold before you go on:
   - a fresh logical backup: `k create job verdify-db-backup-pre-checksums --from=cronjob/verdify-db-backup` is
     `Complete`, and its pair verifies (`docs/runbooks/db-backup-pair-restore.md`);
   - a restore drill passed within the last day: `k create job verdify-db-restore-drill-pre-checksums
     --from=cronjob/verdify-db-restore-drill` is `Complete` and its receipt reads a pass for that pair;
   - the rehearsal above passed on a copy made within the last day.
   Then take a VolumeSnapshot of `db-data-verdify-db-0` (class `longhorn-v1-snapshot`, named
   `verdify-db-pre-checksums`) and wait for `readyToUse`: it is the physical copy of the directory before the change.
   Keep it until step 7 has passed.
3. **Merge** the pull request that adds `POSTGRES_INITDB_ARGS`. Merging changes Git only.
4. **Stop the database cleanly.** `k scale sts verdify-db --replicas=0` and wait until `verdify-db-0` is gone
   (`k wait --for=delete pod/verdify-db-0 --timeout=5m`). The image stops PostgreSQL with a fast shutdown, which
   leaves the directory clean.
5. **Convert.** Create the Job with `enable` on `db-data-verdify-db-0` (above) and wait, repeating
   `k wait --for=condition=complete job/verdify-db-checksums-enable --timeout=8m` until it is `Complete` or `Failed`.
   The log shows `Database cluster state: shut down` before, `Checksums enabled in cluster`, `Bad checksums: 0` and
   `Data page checksum version: 1`.
6. **Start it again** under the two writers rule: sync `StatefulSet/verdify-db` by name at the merge commit (the
   guide's "Sync named objects"). It carries `replicas: 1` and the new environment. Wait until `verdify-db-0` is
   Ready.
7. **Prove.** `show data_checksums` is `on`; the ingestor's log shows its spool draining and no
   `ValidationError`; `scripts/k3s-smoke.sh smoke` and `device-monitor` pass (one controller connection);
   `k create job verdify-db-backup-post-checksums --from=cronjob/verdify-db-backup` is `Complete`; and
   `k create job verdify-db-base-backup-post-checksums --from=cronjob/verdify-db-base-backup` is `Complete`, because
   base backups taken before the change have checksums off. Then delete the Jobs you created and the
   `verdify-db-pre-checksums` snapshot, by exact name.

## If a step fails

- **The Job fails before `Checksums enabled`.** The directory is unchanged (`pg_checksums` writes the control file
  last). Read the log, delete the Job, and either fix the cause and run it again while the database is still stopped,
  or go to step 6 with checksums still off and stop there.
- **`pg_checksums` refuses: the directory was not shut down cleanly.** Go to step 6 so PostgreSQL recovers, wait
  until it is Ready, then repeat steps 4 and 5.
- **The check fails after `enable`.** The directory is marked on and a page is not: run `disable`, start the
  database (step 6), and restore nothing until the cause is understood; the pre-change snapshot and the step 2 pair
  are the copies.
- **The database does not come back after step 6.** Read its log. If checksums are the cause (checksum failures on
  read), stop it, run `disable` and start it again. If the directory itself is damaged, restore: the pre-change
  snapshot to a new claim, or the step 2 pair by `docs/runbooks/db-backup-pair-restore.md`. Never delete the
  production claim or its volume.
- **Stopping early.** Never leave the StatefulSet at 0: whatever happened, end the window with step 6 and the
  database Ready.
