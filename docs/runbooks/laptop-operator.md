# Operator runbook: query, deploy and check the firmware from any kubectl host

**Audience:** the operator and any kubectl-equipped operator host. The file keeps its old name because other
documents cite its sections.

Production (`verdify-prod`, Argo CD app `verdify-prod-dark`, manual sync behind the device-write gate) is the only
environment, and `main` is the only deploy branch. Production is advanced by the merge of the image pull request
(section 2) and then the gated sync. The operating model, the dev loop and the firmware delivery notes are in
[`k3s-operations.md`](./k3s-operations.md); read that first.

## 0. One-time host setup

```bash
make setup                     # repo-local .venv from pyproject.toml (Python 3.12 or later)
# plus kubectl with the cluster context, kustomize, jq and psql (libpq)
```

The Makefile prefers the repo-local `.venv`. Nothing on the host holds a credential for these steps: database and
firmware secrets stay in the cluster, and the signed firmware path needs no toolchain or secret on the host.

## 1. Database access (prod only)

```bash
scripts/verdify-db.sh prod -c "SELECT count(*) FROM climate;"   # one-shot
scripts/verdify-db.sh prod                                      # interactive psql, read only
scripts/verdify-db.sh prod --write                              # a session that may write
scripts/verdify-db.sh prod --tunnel        # localhost:5433 for asyncpg/psycopg/DBeaver
```

No password is needed: both ways end inside the database pod, on its own socket or `localhost`, where the server asks
for none. The right to `exec` or port-forward is the protection. kubectl exec and port-forward ride the
API-server channel, so the in-cluster default-deny NetworkPolicies do not apply. There is no second database: heavy
analysis uses a dump or an explicitly provisioned disposable copy, not the live writer database.

A session is read only unless `--write` follows `prod`; that holds for `-c`, a file on stdin and typed SQL. The script
cannot make a `--tunnel` read only: start its clients with the `PGOPTIONS` that it prints. Start every ad-hoc session
with `SET statement_timeout = '5s';`. Run
`EXPLAIN` on any query that is not a copy of one the API already runs, and filter the hypertables (`system_state`,
`climate`, `setpoint_changes`) by an exact indexed key with `ORDER BY ts DESC LIMIT n`, never by `ILIKE '%…%'` or
an unbounded `DISTINCT`. Killing the local `kubectl exec` does not stop the query on the server: find its pid in
`pg_stat_activity` and call `pg_cancel_backend`.

The log of `verdify-db-0` has every statement that took longer than a second, with its user, and every session that
waited longer than a second for a lock (`still waiting for`).

Reads worth knowing:

```bash
# Today's and the last week's record: compliance, relay starts and run hours, utilities, drying
scripts/verdify-db.sh prod -c "SELECT * FROM v_daily_record ORDER BY date DESC LIMIT 8;"
# The law's newest state record and the served band
scripts/verdify-db.sh prod -c "SELECT ts, value FROM system_state WHERE entity = 'climate_law_state' ORDER BY ts DESC LIMIT 1;"
scripts/verdify-db.sh prod -c "SELECT * FROM fn_band_setpoints(now());"
# The newest daily reviews
scripts/verdify-db.sh prod -c "SELECT kind, review_date, status, failure, written_at FROM planner_review ORDER BY requested_at DESC LIMIT 7;"
# The greenhouse in two periods, compared on days with about the same weather: a Markdown report (#2120)
scripts/climate-law-report.py --before 2026-10-17 2026-11-13 --after 2026-11-18 2026-12-23
# The queries that cost the database the most time, and since when it counts them. Only the owner may read this
scripts/verdify-db.sh prod -c "SELECT usename, calls, round(total_exec_time / 1000) AS seconds, round(mean_exec_time) AS mean_ms, left(query, 90) AS query FROM pg_stat_statements JOIN pg_user ON usesysid = userid ORDER BY total_exec_time DESC LIMIT 10;"
scripts/verdify-db.sh prod -c "SELECT stats_reset FROM pg_stat_statements_info;"
```

Never grant a service login anything on `pg_stat_statements`: the ingestor refuses to start when its equipment collector
can read a table or view in `public`.

## 2. CI/CD: merge builds, the image pull request releases, the gated sync deploys

- **Merge to `main`:** the GitHub Actions `build` workflow (`.github/workflows/build.yml`, ARC set
  `verdify-platform-build`) builds each path-impacted image with Kaniko into the zot origin, tagged `gha-<sha12>`
  and recorded by digest. It keeps two standing pull requests, which every build updates until somebody merges
  them: the one from branch `estate-ci/pin-host-images` moves the api, mcp, ingestor, migrate, setpoint-server and
  lab-publisher digests in the `images:` block of `overlays/prod/kustomization.yaml`, and the one from
  `estate-ci/pin-dashboard-web` moves the dashboard-web digest.
- **Release:** merge the pull request from `estate-ci/pin-host-images`, then run the gated sync below. Leave it open
  until then, because every full sync rolls out what `main` holds. Details: [`prod-promotion.md`](./prod-promotion.md).
  Check the rendered change first:
  ```bash
  kustomize build deploy/k8s/overlays/prod | grep -o 'verdify-[a-z0-9-]*@sha256:[0-9a-f]*' | sort -u
  ```
- **The gated prod sync (the ONLY step that touches the live writer):**
  Pre-check with `kustomize build deploy/k8s/overlays/prod | kubectl diff -f -` and confirm the ingestor Deployment
  (strategy Recreate, never two writers) changes only when you intend it. A sync applies every OutOfSync resource,
  not only yours. The Application compares server-side: a field or an annotation that Git no longer sets reads
  `OutOfSync` as well, and the sync removes it. For **every new full sync**, submit the exact intended revision and
  clear the previous terminal operation state atomically, even when the previous operation was full and had no
  selectors. Copy the live Application's sync options from the same snapshot, so the resourceVersion test also
  covers them; omit `syncOptions` when none are set:
  ```bash
  set -euo pipefail
  SYNC_REVISION='<exact-main-sha>'
  [[ "$SYNC_REVISION" =~ ^[0-9a-f]{40}$ ]]
  ARGO_OPERATION_SNAPSHOT="$(kubectl get application verdify-prod-dark -n argocd -o json)"
  printf '%s' "$ARGO_OPERATION_SNAPSHOT" | jq -e '
    .operation == null and
    (.status.operationState == null or
     (.status.operationState.phase | IN("Succeeded", "Failed", "Error")))'
  kubectl patch application verdify-prod-dark -n argocd --type json -p "$(
    printf '%s' "$ARGO_OPERATION_SNAPSHOT" | jq --arg revision "$SYNC_REVISION" '
      (.spec.syncPolicy.syncOptions // []) as $options |
      [{op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion},
       {op:"add",path:"/status/operationState",value:null},
       {op:"add",path:"/operation",value:{
         initiatedBy:{username:"<operator>"},
         sync:({revision:$revision,prune:false} +
           if ($options | length) > 0 then {syncOptions:$options} else {} end)}}]'
  )"
  ```
  Stop if the precondition or resourceVersion test fails; inspect the current operation before submitting another
  one. The Application CRD has no status subresource, so status clearing and submission share the atomic patch. A
  prior selective operation can leak its resource scope ([#317](https://github.com/jvallery/verdify-platform/issues/317),
  [upstream #28701](https://github.com/argoproj/argo-cd/issues/28701)). A separate failure on 2026-10-02 reused a
  stale `syncResult` after a prior full operation: it reported Succeeded at the intended new revision while the
  migrate hook and running workloads still used the old digests. Revision and resource count alone are not
  deployment evidence.

  Immediately verify that a **new** operation started and that `.status.operationState.operation.sync.resources`
  is absent or empty. Inspect the migration and bootstrap hook Pod UIDs, start times and image digests against the
  rendered digests, then the running workload image IDs. Require the ledger and readiness hooks and the smoke
  checks (`prod-promotion.md`, Operator checks); do not accept cached hook results, Succeeded or Synced/Healthy as
  a substitute. If selectors, stale hook provenance, old running digests or too few resources appear, stop and
  preserve the outcome before a documented fix-forward operation.

  Read back the new operation's options and compare them with the submitted snapshot's
  `.spec.syncPolicy.syncOptions` (including order):
  ```bash
  kubectl get application verdify-prod-dark -n argocd -o json |
    jq '.status.operationState.operation.sync.syncOptions // []'
  ```

  The app syncs with prune off. When a release removes a workload, its pull request lists the live objects by kind
  and exact name; delete those after the sync, and nothing else.

  The explicit `resources:` list (`scripts/gen-sync-resource-vector.sh`, reviewed first; see
  [`attended-convergence.md`](./attended-convergence.md)) is a fallback only: Argo CD skips every hook on a
  selective sync, including the `verdify-migrate` PreSync, and does not record it in history.

### Qualifying a migration: on a disposable copy

`scripts/qualify-migration-successor.py` runs its rolled-back probe, final and after sessions on a disposable physical
copy of `verdify-db` by default (`--target copy`). The copy comes from the backup archive: a Job made from
`verdify-db-pitr-drill` recovers it into its pod's own throwaway space and then serves it on a socket, with the archive's
read-only key and no way to anything but DNS and the archive. It takes the machine with the most free disk, and refuses
when 40 GiB there would leave less than a fifth free; `--avoid-machine NAME` leaves a machine out, for example one with
doubtful memory or one that is about to restart. Production sees one read-only session (`application_name`
`verdify-qualify-readback`) that confirms the copy's migration ledger and seal digests equal production's. The copy is
production ten minutes ago, so wait at least that long after a migration. A qualification needs no quiet window and no
Deployment scaled down; the copy takes about five minutes. The run ends its Job, and the copy goes with it: it makes no
claim, volume or snapshot. The copy runs production's image. A migration that needs the next database image names it
with `--copy-image NAME@sha256:DIGEST`, and the evidence then names it too (`copy_image`). The final session also runs
the compressed-chunk reader check (`db/qualification/compressed-chunk-readers.sql`) and refuses a migration that
reports no successful reads or leaves a runtime login unable to read a compressed hypertable. For a login
with only view access, it reads one accessible dependent view per hypertable, preferring one that exposes
the time column so the query can select the newest compressed window. Before that it runs the start-up checks of the logins and
reads each view as every login that may (`db/qualification/runtime-logins.sql`). `--target production` runs the sessions on production
itself, as before; it takes exclusive locks there, so use it only when no copy can be made, and only inside the
window below.

### Exclusive-lock windows: a migrate hook

A migration that takes ACCESS EXCLUSIVE locks (view redefinitions, drops) in the `verdify-migrate` PreSync hook, or
under the qualifier with `--target production`, stalls production while it waits. Two things collide with it:

- The login attestation of MCP (`fn_mcp_runtime_attest_ordinary_login()`) and of the API
  (`fn_runtime_attest_ordinary_login()`; the operator API attests through its own login) reads the relations the
  hook's locks hold and deadlocks with them, so the hook loses its locks or a runtime loses its session.
- The ingestor's lifecycle persistence gives up after about 15 s of blocked writes, which restarts the ingestor.

**When the pause is used.** Only when the release's migrations take ACCESS EXCLUSIVE locks on relations that the
login attestation above reads (a drop, or an `ALTER` of an existing table or view the runtimes read), or when the
hook is armed for a first-command migration (its guard requires the three Deployments at 0). A release whose
migrations only add objects, or only replace functions and views, runs without the pause: every migration runs under
`lock_timeout=30s` (`db/apply-migrations.sh`), so a collision fails the hook, and the sync, while the services keep
serving. Do not pause otherwise: a paused API also fails any scheduled job that reads it during the window (on
2026-12-04 a lab publisher run did, and its failed run stopped the sync that was meant to restore the API, #2038).

**How the counts come back.** The sync is not what restores them. `scripts/prod-sync-paused.py` reads the three
replica counts from the render, scales the three to 0, submits the full sync and restores each to its Git count as
soon as the migrate hook has succeeded or the operation ends, and two minutes after the scale in any case: the API
needs about 40 seconds more to answer again. For a migration
that is known to take longer, give `--max-wait <seconds>`: a login check that meets its locks can make the hook fail,
and then nothing has changed. The restore also runs when the script stops on an error, on Ctrl-C or on SIGTERM; it
tries all three even when one fails, tries the failed ones again for three minutes, and exits non-zero naming any it
could not restore. The operation carries an id of the run, so a sync whose reply was lost is found again and not sent
twice. A sync that fails or stops in any wave therefore leaves the three at their Git counts; the later waves only
re-apply the same counts. `tests/test_prod_sync_paused.py` runs it against the production render for a failed sync, a
stalled sync, Ctrl-C, SIGTERM and a failing Deployment.

**Planned-pause alert silence.** Pass `--silence-command '<amtool command prefix>'` using the maintainer's
private operating instructions. The script appends `silence add`, the operator as author, a comment naming the
owner and release, and exactly `alertname=NetworkWatchdogProbeDown` and `check=probe-verdify-prod-api`.
It sets the silence before scaling to zero, with an absolute end of `--max-wait` plus 40 seconds for API recovery
and 30 seconds of margin (including the silence call). It neither renews the silence nor ends it at restore:
the watchdog may still hold the alert then. A pause or recovery that exceeds that end can page again.
The prefix is split into arguments without a shell; it must accept the appended amtool arguments.
A missing command, failure or 10-second timeout is reported and the release continues. The restore never
depends on Alertmanager. The silence covers only this watchdog check, not other release alerts.

The procedure for a full sync whose hook takes such locks:

1. Check live state before you scale a Deployment to zero: no sync operation is running on `verdify-prod-dark`,
   no node is being drained (`kubectl get nodes` shows no worker cordoned), and no CronJob of the Application has a
   failed last run.
2. Pre-check `pg_stat_activity`: no transaction open longer than 20 s and no lock wait. Start at least 15 minutes
   clear of the compression jobs (about 02:29Z and 14:29Z, and 05:00Z and 17:00Z), off the :02/:32 band-curve and daily-record refresh, outside
   14:00-15:00Z (the daily review), outside 02:10-02:30Z (the nightly backup, `verdify-db-backup`, at 02:17 UTC all
   year: its whole-database dump holds every table for about 4 minutes, longer than a migration's lock retry), and not
   during another sync. Keep clear of the ingestor's task
   `daily_summary_live` too. It runs from half a minute to four minutes after the start of the ingestor's container,
   and again every 30 minutes. It asks `v_equipment_runtime_daily` for three days, and each query takes 30 to 53 s
   (2026-12-23). The guard of a first-command migration refuses after 20 s, and an exclusive lock on a table under that
   view waits longer than the limit of 30 s.
3. Run from a checkout at the release commit, with the repository's `.venv` (`make setup`):
   ```bash
   .venv/bin/python scripts/prod-sync-paused.py --revision '<exact-main-sha>' --operator '<operator>' \
     --kubectl 'kubectl --context <context>' --silence-command '<amtool command prefix>'
   ```
   It refuses before any change when the checkout is not at `--revision` or has changes under `deploy/k8s` (the
   counts must be the release's), when an operation is running on `verdify-prod-dark`, or when the render lacks one
   of the three. Every kubectl call it makes is time-bounded (`--call-timeout`, 20 s). Never run two at once, from
   any host: the script takes no lock, and a second run would scale the three while the first waits. It replaces the scale command and the section 2 submission for this case; the section 2 checks of the new
   operation (no `resources` selector, hook provenance, running digests) still follow.
4. Read the script's last lines: the reason it stopped waiting and the three Deployments at their Git counts. If the
   operation then ends Failed or Error, the three are already serving: read the failed object from
   `.status.operationState.syncResult.resources` and fix it before another sync. If the script reports `NOT
   RESTORED`, scale the named Deployments to the printed counts by hand first. A first-command migration (an
   extension update) is qualified only armed, with an explicit `--kubectl` context and a backup pair the restore
   drill has restored and whose offsite copy exists: the exact command is in the docstring of
   `scripts/qualify-migration-successor.py`.
5. Health check right after: ingestor, API and MCP pods Ready with no new restarts, and
   `scripts/k3s-smoke.sh smoke` and `device-monitor` passing.
6. Do not recreate the planner pod. Its probe latches the MCP client's disconnect or park and, once MCP's
   `/readyz` answers, either sees the client's own revival or restarts the container 120 s after the
   disconnect (#1740). Check that the planner pod is Ready within 5 minutes of MCP becoming Available, with
   its restart count up by 0 or 1:
   ```bash
   kubectl -n verdify-prod get pods -l app.kubernetes.io/component=hermes-iris -o jsonpath='{range .items[*]}{.metadata.creationTimestamp} {.status.containerStatuses[0].restartCount} {.status.conditions[?(@.type=="Ready")].status} {.status.conditions[?(@.type=="Ready")].lastTransitionTime}{"\n"}{end}'
   ```
   If it is not, recreate it (`kubectl -n verdify-prod delete pod -l app.kubernetes.io/component=hermes-iris`)
   and write the probe output into the task or pull request of the release.

#### Arming the migrate hook for a first-command migration

A migration whose first line declares `-- verdify-migrate: first-command <statement>` (an extension update such as
343, TimescaleDB 2.29.2 to 2.29.3) runs only when the hook is armed for exactly that statement. The hook is unarmed
by default and is disarmed again once the migration is stamped. The armed state of #1830 is in #1955
(the patch `migration-ledger.patch.yaml` and the file `migrate-pause-check.yaml` of the production overlay, at its merge
commit), and the disarm is in #1963.

**An image with the new version goes out first, in a sync of its own.** The hook runs before a sync changes the
StatefulSet. With both in one sync it would ask the old server for a version that the old image does not have: the hook
fails, and so does every later sync until the hook is taken back. Qualify the migration with `--copy-image` before the
image goes out. A migrate image that holds such a migration is not released without the arming either: the guard
refuses, and the sync fails. So if the release is called off, revert the pull request with the migration too. It is not
applied, so that is allowed, and the next build gives a migrate image without it.

Between that image and the migration every background job of TimescaleDB fails and is tried again: nothing is lost, but
compression and the trimming of the ledgers stand still. So the migration follows within hours, before the next
compression run (`next_start` in `timescaledb_information.jobs`), or the old image comes back. Afterwards the jobs'
`last_run_status` says `Success`. For an urgent release in between, move only the digests of the services and leave
`verdify-migrate` as it is.

**The way back, as long as the migration is not applied,** is the old image. Look at the pod and its events first: a pod
that waits for its machine or its volume starts no sooner with the old image. Go back to the last revision that has it,
which takes back the image and the arguments together. The StatefulSet never replaces a pod that is not ready, so delete
such a pod right after that:

```bash
kubectl -n verdify-prod rollout history statefulset/verdify-db --revision=N   # shows the image of revision N
kubectl -n verdify-prod rollout undo statefulset/verdify-db --to-revision=N
kubectl -n verdify-prod delete pod verdify-db-0                               # only if it is not ready
```

Then revert in Git, newest first: the arming if it is merged, then the image. On the old image an armed hook stops every
sync.

**Once the migration is applied, the old image cannot open the database.** The way back is a recovery to the minute
before the update ([how](./db-backup-pair-restore.md#put-a-recovered-copy-into-service)). While the database is stopped
for it, take back the image with the `rollout undo` above. In Git, revert the disarm if it is merged, the arming, the
image and the migration, in this order, and merge no `verdify-migrate` digest that still holds the migration.

The campaign (`ci / campaign`) runs on the version that the last such first line names. So the campaign's image must
have the new version before the pull request with the migration can pass: `images/ci-tools/README.md` in
jvallery/estate-ci says how to add it.

Re-arm by one pull request that restores, for the new target:

1. **The hook environment** (`migration-ledger.patch.yaml`):
   - `VERDIFY_MIGRATE_ARM_EXTENSION_UPDATE` (the target) and `VERDIFY_MIGRATE_EXTENSION_FROM` (the live version);
   - `VERDIFY_MIGRATE_LOCK_TIMEOUT` and `VERDIFY_MIGRATE_STATEMENT_TIMEOUT` (the qualified bounds);
   - `VERDIFY_MIGRATE_PAUSED_LOGINS` and `VERDIFY_MIGRATE_PAUSED_DEPLOYMENTS` (the three clients of step 3);
   - `VERDIFY_MIGRATE_MAX_CLIENT_SESSIONS`, a little above what the other programs hold together, against a client that
     nobody thought of. The count alone cannot tell paused from running: with every client up it was 11 to 21 on
     2026-12-23, because Grafana holds up to 10 sessions while somebody looks at it;
   - `VERDIFY_MIGRATE_BACKUP_DIR`, `VERDIFY_MIGRATE_VERIFIED_BACKUP` and `VERDIFY_MIGRATE_VERIFIED_BACKUP_SHA256`.
     The pair must be one the drill restored and whose offsite copy is confirmed, no older than 26 h at the sync.
2. **The mount:** `verdify-db-dumps` mounted read-only at that backup directory.
3. **The hook's account:** `serviceAccountName: verdify-migrate` and `automountServiceAccountToken: true`.
4. **The four PreSync objects** (sync-wave `-1`, `BeforeHookCreation`), listed under `resources` in the prod
   kustomization:
   - the ServiceAccount;
   - a namespaced Role with only `get` on `apps/deployments`, restricted by `resourceNames` to the three clients;
   - its RoleBinding;
   - an egress NetworkPolicy for `app.kubernetes.io/component: migrate` to the API server only: the range of the hosts
     with port 6443, because this repository names no host (`tests/test_egress_boundary.py`).

   Cluster-scoped RBAC is never used for this.
5. **The image:** the `verdify-migrate` digest in the `images:` block of the prod kustomization, moved by hand to an
   image that has the migration. The sync then releases nothing else, and `estate-ci/pin-host-images` stays open.
6. **The tests:** `tests/test_migrate_hook_arming.py` checks that the arming names the newest statement, the version
   before it, the pair, and the database image on which the migration was qualified. The guard itself
   (`scripts/first-command-guard.py`) refuses unless every precondition holds and the three Deployments are at 0 in
   spec, pods, ready and terminating replicas.

Qualify the migration armed and rolled back first (step 4). Then release it with steps 1 to 6 of the exclusive-lock
window, and give the script `--max-wait 120`: the API then answers again before the alert about its address rings, at
three minutes. The line `wait limit of 120 s reached` means that no attempt had succeeded by then. Later attempts
refuse, because the clients are up. An attempt that passed its checks just before can still commit. So ask the database
what is applied (`SELECT max(seq) FROM schema_migrations`). If nothing is, nothing has changed: take the next good time.

A session that loaded the old library ends at its next statement, so once the update is committed, restart the
programs that keep sessions: the setpoint server, the DB exporter and the ingestor. The three paused clients come back
with new sessions, Grafana opens new ones by itself, and the planner has none. No session from before the end of the
update may remain (`applied_at` is its start):

```bash
scripts/verdify-db.sh prod -c "SELECT usename, count(*), max(state_change) FROM pg_stat_activity
  WHERE backend_type = 'client backend'
    AND backend_start < (SELECT max(applied_at + duration_ms * interval '1 ms') FROM schema_migrations) GROUP BY 1;"
```

The server has two more databases with the extension, `postgres` and `template1`. The first start of the image put it
there, they hold nothing of ours, and no migration reaches them: on 2026-12-23 both were still at 2.25.2. Update them
too, each in a session of its own. Otherwise the two TimescaleDB jobs of `postgres` can fail for good, and the
server's log does not say in which database a job failed:

```bash
for db in postgres template1; do
  scripts/verdify-db.sh prod --write -X -d "$db" -c "ALTER EXTENSION timescaledb UPDATE TO 'X.Y.Z'"
done
```

Then disarm in one pull request, and delete the four hook objects by exact name. They are hooks, so removing them from
Git does not remove them.

## 3. Firmware: what runs and how to check it

The controller runs the band-edge law. It is flashed through the signed path
([`firmware-signed-artifacts.md`](./firmware-signed-artifacts.md)); the `make firmware-deploy` alternative and the
preflight gates are in [`k3s-operations.md`](./k3s-operations.md) section 4. **Verify the running version from
`diagnostics.firmware_version`, not `firmware/artifacts/last-good.version`** (last-good is the rollback floor; it
lags until a release is promoted). The authoritative read from any kubectl host:

```bash
scripts/verdify-db.sh prod -c "SELECT firmware_version, max(ts) FROM diagnostics
  WHERE firmware_version IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 1;"
```

Then confirm the law is deciding and runs the released constants:

```bash
scripts/verdify-db.sh prod -c "SELECT entity, max(ts) FROM system_state
  WHERE entity IN ('climate_law_state', 'climate_law_constants', 'outdoor_source') GROUP BY 1;"
scripts/verdify-db.sh prod -c "SELECT alert_type, severity, ts FROM alert_log
  WHERE resolved_at IS NULL AND alert_type IN ('law_constants_mismatch', 'firmware_version_mismatch', 'clock_unconfirmed');"
```

The gates are real: no flash while `alert_log` has an unresolved critical or legacy-high row other than
`reservoir_out_of_range`, climate telemetry under 300 s old, the law's state record fresh, and a last-good or
verified provisional rollback binary. There is no bake, minimum-age or weekly gate (2026-11-05): ship new builds as
often as needed. Overrides need the documented reason-bearing environment values (see
`scripts/firmware-deploy-preflight.sh`). There is one controller and no test device.

## 4. Environment

| Surface | Current value |
|---|---|
| Namespace | `verdify-prod` (plus `verdify-dashboard` for the dashboard web) |
| Argo CD apps | `verdify-prod-dark` and `verdify-descheduler` (manual sync; the second renders nothing); `verdify-dashboard` and the one for the lab page texts (automated) |
| Public URLs | lab, labs, graphs, api, mcp and dashboard (.verdify.ai) |
| Database | `verdify-db` (TimescaleDB; single writer of device data: the ingestor) |
| Device | the ingestor is the only controller connection (replicas 1, Recreate); the setpoint server is the second device-affecting writer (Home Assistant grow lights) |
| Planner | Iris (`verdify-hermes-iris`), the daily reviewer; no climate writes |
| Grafana | graphs.verdify.ai |

Edge path: the Cloudflare tunnel (jvallery/network-infra) to the shared apps Traefik, then the tier-2
`verdify-traefik` in `verdify-prod`.

## 5. Where things are

- Argo CD Application declarations: kept outside this repository. Four Applications sync its paths:
  `verdify-prod-dark` (`deploy/k8s/overlays/prod`), `verdify-dashboard` (`deploy/k8s/dashboard`),
  `verdify-descheduler` (`deploy/k8s/descheduler`, which renders nothing until that Application is removed) and the one for `deploy/k8s/lab-content`; `AGENTS.md` says how each is delivered.
- Database dumps: the static PV `verdify-db-dumps-prod` (RWX), which the maintainer declares and copies off site; this repository declares only the PVC
  `verdify-prod/verdify-db-dumps`.
