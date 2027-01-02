# Prod Promotion Runbook

The delivery paths are in `AGENTS.md` (Build, test, deploy, verify). The sync mechanics are in
`docs/runbooks/laptop-operator.md` section 2. This page has the image set, the promotion steps, the checks and rollback.

## How images are built

A merge to `main` runs the GitHub Actions `build` workflow (`.github/workflows/build.yml`) on the ARC set
`verdify-platform-build`. It uses Kaniko and pushes each path-impacted image to the zot origin as
`verdifyconsultancy/<image>`, tagged `gha-<sha12>` and recorded by digest. Its pin jobs (estate-ci pin-bump) keep
two standing pull requests, one from each of these branches, which every build updates until somebody merges them:

- `estate-ci/pin-host-images` moves the api, mcp, ingestor, migrate, setpoint-server and lab-publisher digests in the
  `images:` block of `deploy/k8s/overlays/prod/kustomization.yaml`, which decides what production runs.
- `estate-ci/pin-dashboard-web` moves the dashboard-web digest, which deploys on merge.

The CI job `pin-origin` proves that each digest was built from `main`
([provenance checks](../ci/ci-contexts.md#where-a-pinned-digest-comes-from)).
No image copies `docs/`, `tests/` or `verdify_schemas/tests/`, so a merge that changes only these builds
nothing and moves no pin pull request.

The migrate image takes two applied migrations from an earlier migrate image, named by digest in `db/Dockerfile.migrate`,
and its build checks every migration against its SHA-256. That digest stays when the image moves on. If the registry no
longer has it, no migrate image can be built: any migrate image that production has run since then has the same two files,
so put the digest of one there.

Each lists every image that differs from `main`, with its digest, the commit that it was built from and the build run.
A build in which one of its images failed leaves it as it was. Every other build of its images makes the branch new on
top of `main`: a conflict ends, and a commit of your own is lost.

Merge the standing pull request before any other one that sets a digest of the same image, such as the weekly rebuilds
(`renovate-images/images`). Otherwise the next build proposes the digest that it held again, even if that one is older.

A digest is in no pull request when the push build missed the image, when somebody closed the pull request, or after a
rollback. Then run `build.yml` by `workflow_dispatch` from `main`. Set the `base` input to the commit that the image's
digest on `main` was built from, the oldest one for several images; the Git history of the file names it. Do not build
these images any other way.

The production images are these six (verdify-api, verdify-mcp, verdify-ingestor, verdify-migrate,
verdify-setpoint-server, verdify-lab-publisher-k3s) and the dashboard web (verdify-dashboard-web, pinned in
`deploy/k8s/dashboard/kustomization.yaml`). The operator API runs the verdify-api digest. `build.yml` also builds
verdify-grafana-image-renderer and verdify-timescaledb, whose digests are edited by hand in their own manifests, and
the CI image verdify-esphome-ci, whose `ci-esphome` job-image digest lives in jvallery/estate-ci `runners.yaml`. An
image outside `build.yml` has no build path; add a `build.yml` profile before you release it.

## Promotion

1. Merge the pull request from `estate-ci/pin-host-images` (the image pull request), and only when you want to
   release: the merge changes Git only, but from then on every full sync rolls out its digests, also a sync for
   another change. It moves the changed images together, because the migrate hook carries the schema that the others
   expect. To release one image alone, copy its digest from there into the `images:` block by hand, in a pull request
   of your own, and leave the standing one open.
2. Run the full `verdify-prod-dark` sync (prune off, no `resources`) and stay with it through the checks below.
   This sync is the only step that reaches the device writer; nothing in GitHub Actions syncs the cluster or restarts the controller's writer. The
   `verdify-migrate` PreSync hook applies the release's migrations in ledger order. The app reads an in-cluster Git
   mirror, which carries a merge within about 2 minutes; if Argo still compares against the old revision after
   that, a hard refresh makes it read the mirror again. When a migration in the release takes exclusive locks,
   pause MCP, the API and the operator API for the hook and check that the planner recovers on its own, as
   `laptop-operator.md` section 2 (Exclusive-lock windows) describes.
3. Delete, by kind and exact name, the live objects that the pull requests in the release list as removed: the app
   syncs with prune off, so a removed manifest leaves its object behind.
4. Restart what reads a changed ConfigMap whose name has no hash: the sync does not
   roll it. A changed image digest, pod spec or `verdify-config` (`scripts/gen-config-revision.sh`) rolls its workloads
   by itself.

`main` is the canonical source branch and production the only environment.

## Operator checks

Before you sync, check that the `ci` checks of the image pull request passed (`gh pr checks <n>`) and diff the render
against live (`AGENTS.md`, Build, test, deploy, verify).

After the prod Argo CD app is green, run the read-only smoke checks from a host with a scoped kubeconfig:

```sh
KUBECONFIG=/path/to/verdify-agent.config scripts/k3s-smoke.sh smoke \
  --expected-api-sha "$API_BUILD_SHA" --expected-api-digest "$API_DIGEST"
KUBECONFIG=/path/to/verdify-agent.config scripts/k3s-smoke.sh device-monitor
KUBECONFIG=/path/to/verdify-agent.config scripts/dashboard-smoke.sh --sweep
```

`API_BUILD_SHA` and `API_DIGEST` are in the table of the image pull request. A release that does not move the API
keeps the values of the last one that did.
Smoke checks the exact API source and running digest; every GET route of the public API once (200 within six seconds, a
chart picture within a minute, one line per route); the controller-decision proof (the law's
`climate_law_state` record under 120 s old, or the action log on a build without the law); fresh readbacks, judged
by the `setpoint_snapshot_pass` marker because readbacks are stored on change; that every MCP replica authenticates
and returns the exact Iris tool inventory; database health; and the operator API (Ready, the same digest, and
`/readyz` at that source). `device-monitor` checks that exactly one pod holds the controller's native API
connection. The sweep gets every read of the dashboard once, as a viewer. So a read that a migration or a missing grant
broke shows here and not on a screen.

Then watch `kubectl -n verdify-prod logs deploy/verdify-ingestor` for five minutes for `ValidationError` or
`row failed schema validation`, and confirm the migration ledger reached the release's newest migration:

```sh
scripts/verdify-db.sh prod -c "SELECT max(seq) FROM schema_migrations WHERE source = 'db/migrations';"
```

## Rollback

Revert the merge of the image pull request, with a new pull request whose title begins with rollback (without it
the check `pin-origin` refuses the older digests), but keep a `verdify-migrate` digest that contains every applied migration
(migrations run forward only), then run the full sync and `scripts/k3s-smoke.sh smoke` against the rolled-back API
digest. The digests that you went back from are now in no pull request: see "How images are built" before the next
release.
