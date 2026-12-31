# Converging verdify-prod-dark after drift (full sync and its fallback)

Use this when `verdify-prod-dark` (source `deploy/k8s/overlays/prod`, production) has many
resources OutOfSync and a full sync does not converge them. Nothing here runs automatically.

## Why this exists

In August 2026 a submitted full-sync operation was rewritten to a stale two-resource selective
scope left by an earlier selective sync (#317): the PreSync migrate hook ran, the two
stale-scope resources synced and everything else stayed OutOfSync. The fix is not a bigger
timeout; it is clearing the stale selector and running one full sync.

## Preconditions (in order)

The commands use the current `kubectl` context: `kubectl config current-context` must say `vallery`.

1. No in-flight operation on the Application
   (`kubectl -n argocd get app verdify-prod-dark -o jsonpath='{.status.operationState.phase}'`
   must be terminal/absent).
2. Target revision = current `main` HEAD (record the exact 40-char SHA). To change nothing but a password
   ([rotation](database-credential-rotation.md)), it is the commit that production has.
3. Fresh DB backup exists (< 24 h; `verdify-db-backup` CronJob output).
4. Ingestor is Ready with a stable restart count; note the count.
5. The migration ledger is current: `scripts/verdify-db.sh prod -c "SELECT max(seq) FROM schema_migrations WHERE source = 'db/migrations';"`
   equals the newest migration in `db/migrations/` that the live release carries.

## The operation

Submit **every** full sync with the atomic patch in
[`laptop-operator.md`](laptop-operator.md) section 2, whatever the operation before it was. The patch clears the old
operation state and submits the exact revision, without prune and without `resources`. Never submit a plain second sync:

- after a selective sync, Argo CD keeps its resource list
  ([upstream #28701](https://github.com/argoproj/argo-cd/issues/28701));
- after a full sync, it can use the old result again. On 2 October 2026 such a sync reported Succeeded at the new
  revision while the hooks and the workloads still ran the old images.

Immediately verify the recorded operation:

- `kubectl -n argocd get app verdify-prod-dark -o jsonpath='{.status.operationState.operation.sync.resources}'`
  must be **absent or empty**.
- **If stale selectors appear or the result is narrow: STOP. Do not retry.**

Fallback only for a change proven independent of migrations and hooks:
the #317 explicit-resource-vector workaround. Generate the vector from source with
`scripts/gen-sync-resource-vector.sh` (renders the overlay; no cluster
access), review it, and submit it with the same atomic patch: add `--argjson vector "$(scripts/gen-sync-resource-vector.sh json)"`
to its `jq` command and `resources:$vector.resources` beside `prune:false`. The recorded operation must then name exactly these
resources. No hook runs, so no migration and no password change does either, and the next sync needs the atomic patch again.

## Success criteria (ALL required)

- Application at the **exact** recorded revision, **Synced + Healthy**.
- No in-flight operation remains.
- The hook Pods are new (look within ten minutes, the Jobs are deleted after that), and the hooks and the running workloads have the digests of the render (section 2 of
  `laptop-operator.md`). Succeeded, Synced and Healthy alone do not prove it.
- Broad result coverage: the operation result lists ~the full OutOfSync set,
  not a narrow subset.
- Single-writer invariant: exactly one ingestor pod (Recreate), writer lease
  held, ESP32 connection re-established.
- All workloads Ready; restart counts stable. A workload whose Pod template
  changed, for example by a new config revision, rolls once.
- PVC/Longhorn health: all PVCs Bound, no degraded Longhorn volumes.
- Public behavior: lab site + API endpoints respond normally.
- The next scheduled run of each periodic job (`verdify-db-backup`, `verdify-db-base-backup`,
  `verdify-backup-observe-dump`, `verdify-backup-observe-base`,
  `verdify-db-restore-drill` on Mondays, `verdify-band-curve-refresh`, `verdify-lab-publisher`, `verdify-greenhouse-brief`, `verdify-vision`) succeeds.

Note the revision, the operation result and the smoke output on the release's pull request.
