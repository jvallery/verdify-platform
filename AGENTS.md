# verdify-platform

Verdify is an AI-assisted control system for a real greenhouse. This repository holds the firmware of the ESP32 controller, the ingestor (the only host process that writes to the controller), the TimescaleDB database and its migrations, the API and MCP server, the daily reviewer agent (Iris), the lab site, the product Grafana and the operator dashboard. Production runs on Kubernetes in namespace `verdify-prod`, delivered from `main` by Argo CD. A change here can switch real fans, heaters, lights and irrigation valves.

This repository is public. Everything in it, and in its issues and pull requests, is readable by anyone. This file is the guide for every contributor and coding agent; building, testing and contributing need no access beyond this repository.

## This repository

- Its manifests render three namespaces: `verdify-prod` (the only environment; `verdify-db` is the only database), `verdify-dashboard` (the dashboard web tier) and `verdify-descheduler`.
- It holds its own Traefik (`verdify-traefik`, in `verdify-prod`) with the routes `verdify-t2-*` for `lab`, `labs`, `api`, `mcp` and `graphs.verdify.ai`. The maintainer keeps the first hop outside this repository: the shared ingress leads these names, and `ingress.verdify.ai` and `gateway.verdify.ai` (both answered with a 404), to `verdify-traefik`, and `dashboard.verdify.ai` to `verdify-dashboard-web`.
- It holds the images that `.github/workflows/build.yml` builds, the scheduled jobs in `verdify-prod` and the Secret name and key contract in `deploy/k8s/SECRETS.md`. Secret values are not here, and the Argo CD Application definitions, DNS, the tunnel, storage and alert rules are kept by the maintainer outside this repository.
- It uses the greenhouse controller, its probes and two Shelly power meters.

**Current crop and feeding context.** Read the owner-confirmed inventory and fertilizer equipment in
[docs/planner/greenhouse-reference.md](docs/planner/greenhouse-reference.md#owner-confirmed-crops-and-feeding).
As of December 22, 2026, the shared south/west wall drip serves potted canna lilies overwintering in the greenhouse; the center
orchids receive weekly manual Orchid Love feeding. The reference records the FoxFarm Grow Big 6-4-4 liquid
fertilizer and EZ-FLO 2020-HB injector, including what is still unmeasured. This newer owner report supersedes
the older orchids-only inventory and camera guesses about the wall crops.

Where things are:

- `firmware/` is the controller (`firmware/lib/climate_law.h` is the climate law). `ingestor/`, `api/`, `mcp/`, `dashboard/`, `grafana/` and `site/` are the services. Iris's profile is in `deploy/k8s/components/hermes-iris/`, its prompt in `ingestor/review_prompt.py`. `db/migrations/` and `verdify_schemas/` are the data contract.
- `deploy/k8s/base`, `components/*` and `overlays/prod` render production; `deploy/k8s/dashboard/` and `deploy/k8s/descheduler/` render the other two namespaces. `deploy/k8s/lab-content/` renders the page texts of the lab site into `verdify-prod`, through a small Application of its own.
- [docs/agents/contracts.md](docs/agents/contracts.md) has the control model, the cross-layer contracts, the generated files and the focused commands: read it before changing firmware, schemas, migrations or settings. A code comment or check message that cites "AGENTS.md rule 6" or "rule 7" means the readback rule and the restart rule in that file. `docs/CONTROL-ARCHITECTURE.md` and `docs/firmware-control-contract.md` explain the design. The current runbooks are indexed in [docs/runbooks/README.md](docs/runbooks/README.md). The dated reviews, designs and research files that remain are cited by code, a migration or a current document: they are history, not instructions. The other finished records are at [0c957370](https://github.com/jvallery/verdify-platform/tree/0c957370a687cc6ef35c4f1bcf89b0e0f7729870/docs).

## Build, test, deploy, verify

**Set up and check.** `make setup` creates the repository `.venv` (Python 3.12 or later; CI uses 3.13). `make ci` is the full offline gate; it is heavy, so let the pull request run it and use `make lint`, one focused test target from `docs/agents/contracts.md`, or `kustomize build deploy/k8s/overlays/prod` locally. `make test` and `make check` are not offline checks: they run against the live stack (see Hazards).

**Contributing.** Work items are this repository's GitHub issues. Make the smallest complete change on a branch, open a pull request, and let the required checks run; a pull request merges when they are green. A change to `verdify_schemas/**`, `ingestor/entity_map.py` or `mcp/server.py` names its restart in the pull request body ("rule 7"). Pull requests from forks are refused by `ci/gha/trusted-precheck.sh`: a maintainer reviews a fork's change and pushes it as a branch of this repository to check it.

**Required checks.** The thirteen `ci / …` contexts of `.github/workflows/ci.yml`, listed with their light paths in [docs/ci/ci-contexts.md](docs/ci/ci-contexts.md). They run on self-hosted runners through the estate-ci reusable workflows vendored in `.github/workflows/estate-*.yml` (jvallery/estate-ci is private, so this public repository calls its own copies). The branch does not have to be up to date, and every push restarts the run, so rebase a green pull request only when GitHub reports a conflict. `ci/gha/trusted-precheck.sh` refuses a pull request whose base is not `main`, so stacked pull requests fail: base each on `main`. A `ci / secret-scan` (gitleaks) hit on a test or document string is fixed by rewording the line; `.gitleaks.toml` allowlists exact reviewed values only, never a pattern. The dashboard e2e settings fixture is rendered at test time from `verdify_schemas/tunable_registry.py` (`scripts/gen-dashboard-settings-fixture.py`), so a registry change can change what the e2e specs see, and only the in-cluster browser job runs them.

**Images.** A merge to `main` runs `build.yml` for the images whose paths changed. It keeps two standing pull requests, which every build updates until somebody merges them: the one from branch `estate-ci/pin-dashboard-web` moves the dashboard-web digest, and the one from `estate-ci/pin-host-images` moves the api, mcp, ingestor, migrate, setpoint-server and lab-publisher digests in the `images:` block of `deploy/k8s/overlays/prod/kustomization.yaml`, which decides what production runs. Each lists its digests with the commit and the build run that they come from, stays as it was when one of its images fails to build, and loses its digests when somebody closes it. No image copies `docs/`, `tests/` or `verdify_schemas/tests/`, so a merge that changes only these builds nothing and moves no pin pull request.

Each part of the system is delivered differently.

**Dashboard web: merging deploys.** The Argo CD Application `verdify-dashboard` syncs `deploy/k8s/dashboard/` from `main` automatically. The web is live when its pin pull request merges. Check it with `scripts/dashboard-smoke.sh --expected-web-sha <build commit>`. To switch off dashboard writes without a release, merge a one-line change of `DASHBOARD_WRITES_ENABLED` to `false` in that kustomization. Runbook: [docs/runbooks/dashboard.md](docs/runbooks/dashboard.md).

**Production (`verdify-prod`): merge the image pull request, then sync.** The Application `verdify-prod-dark` (the name is historical; it is production) reads `main` and has no automatic sync, so a merge changes Git only.

1. Merge the pull request from `estate-ci/pin-host-images`, and only when you want to release: from then on every full sync rolls out its digests, also a sync for another change. It moves the changed images together, because the migrate image carries the schema the others expect ([docs/runbooks/prod-promotion.md](docs/runbooks/prod-promotion.md)).
2. Diff the render (`kustomize build deploy/k8s/overlays/prod`) against the live objects. A sync applies every out-of-sync object, not only yours.
3. Sync the whole Application at the exact commit, with prune off and no resource list, using the procedure in [docs/runbooks/laptop-operator.md](docs/runbooks/laptop-operator.md) section 2. Argo CD skips every hook on a selective sync, so a named-object sync would not run the `verdify-migrate` hook and the new images would start against an old schema. Right after submitting, read `.status.operationState.operation.sync.resources`; it must be absent or empty. If it is not, stop and do not retry.
4. Delete by exact name any live object that the release removed from Git, and nothing else. Restart what the pull request's `Post-merge restart:` line names if the sync did not already roll it.

Then check it: the Application is Synced and Healthy at the release commit, `scripts/k3s-smoke.sh smoke --expected-api-sha "$API_BUILD_SHA" --expected-api-digest "$API_DIGEST"` (both values are in the image pull request; it also reads every GET route of the public API once, with both camera pictures and one chart picture) and `scripts/dashboard-smoke.sh --sweep` (every read of the dashboard) pass, and `scripts/k3s-smoke.sh device-monitor` shows exactly one connection to the controller. After an ingestor rollout, watch the ingestor's logs for five minutes for `ValidationError` or `row failed schema validation`. The Application's health also reflects the last run of each CronJob, so a failed scheduled job shows it Degraded; find what failed before you blame a sync.

To roll back, revert the merge of the image pull request, but keep a `verdify-migrate` digest that contains every applied migration, then sync and run the smoke checks again.

**Descheduler.** The Application `verdify-descheduler` reads `main` and has no automatic sync: after the merge, the objects you changed are synced at the merge commit. Read [deploy/k8s/descheduler/descheduler-arm.md](deploy/k8s/descheduler/descheduler-arm.md) first; the policy decides which production pods are evicted.

**Priority classes and disruption budgets.** Every pod runs at one of the cluster's three ladder classes. `estate-production`: `verdify-api`, `-mcp`, `-lab`, `-lab-cache-origin`, `-traefik`, `-grafana`, `-mqtt`, `-ingestor`, `-setpoint-server`, `-operator-api`, the StatefulSet `verdify-db` and the CronJob `verdify-db-base-backup`. `estate-app`: `verdify-db-exporter`, `-grafana-render-cache`, `-hermes-iris`, `-outbound`, the CronJobs `verdify-db-backup` and `verdify-firmware-flasher`, and `verdify-dashboard-web`. `estate-batch`: the descheduler and the other CronJobs. The unclassed workloads get theirs from `deploy/k8s/overlays/prod/ladder-priority.patch.yaml`. Every PodDisruptionBudget is `maxUnavailable: 1` with `unhealthyPodEvictionPolicy: AlwaysAllow`. The descheduler's `priorityThreshold` stays 100001, so it evicts `estate-app` and below only and never reaches the device writers or the database. This repository declares no PriorityClass; the old `verdify-*` classes were deleted by exact name after no pod named them (vp#1546).

These workloads run a single replica by design; do not scale them up:

- `verdify-db` (StatefulSet) runs a single replica: it is the single-writer database (host-loss figures: #1545).
- `verdify-ingestor` runs a single replica: it is the only writer to the controller, fenced by its writer Lease; two would double-write device state.
- `verdify-setpoint-server` runs a single replica: it is a device-affecting writer (grow lights through Home Assistant) and needs one actuator owner.
- `verdify-mqtt` runs a single replica: the in-namespace broker keeps the controller clients' session state in memory, and a second broker would split subscriptions.
- `verdify-hermes-iris` runs a single replica: it is the sole planner gateway, with its run state on a ReadWriteOnce claim.
- `verdify-grafana` runs a single replica: its SQLite state is on a ReadWriteOnce claim; the replicated render cache serves public panels while it restarts.
- `verdify-operator-api` runs a single replica: it is the operator-only path behind the dashboard backend, and a restart is acceptable.
- `verdify-db-exporter` runs a single replica: it exports metrics only, one scraper per database.
- `verdify-dashboard-web` (in `verdify-dashboard`) runs a single replica: it is the operator's web control surface, it rolls with a surge pod so a rollout keeps it serving, and its restart is short and acceptable.

**Firmware.** Firmware reaches the controller only through the signed release Jobs (`scripts/firmware-release-job.py`, runbook [docs/runbooks/firmware-signed-artifacts.md](docs/runbooks/firmware-signed-artifacts.md)) or `make firmware-deploy`. Both run `scripts/firmware-deploy-preflight.sh`, which refuses to flash on an unresolved critical alert other than `reservoir_out_of_range`, stale telemetry or a missing rollback artifact. Verify the running version with the `diagnostics.firmware_version` query in `docs/runbooks/laptop-operator.md` section 3.

**Lab content.** The pages of `lab.verdify.ai` are in `deploy/k8s/lab-content/pages/`: a merge puts a changed sentence on the site within 70 minutes, without a production sync. Read [docs/design/lab-site.md](docs/design/lab-site.md) before you change one. The CronJob `verdify-lab-publisher` builds and publishes the site once an hour at minute 10, and a publication is valid for three hours. Start it by hand only from :10 to :31 or from :40 to :01, otherwise it ends quietly and publishes nothing. See [docs/runbooks/lab-content-pipeline.md](docs/runbooks/lab-content-pipeline.md).

**Secrets.** Secret values are delivered from outside this repository; `deploy/k8s/SECRETS.md` is the name and key contract the manifests rely on. Add no SOPS file here.

## Hazards

- **One writer to the controller.** Device writes happen only where `VERDIFY_DEVICE_WRITE_ENABLED=1`, which only `overlays/prod` sets. Keep the ingestor at one replica with the `Recreate` strategy: two writers would send the controller conflicting commands. A production sync recreates the ingestor when its pod spec changes, so check the diff and the controller connection every time. `verdify-setpoint-server` is a second writer (grow lights through Home Assistant).
- **The controller must keep a safe fallback.** Flash only through the preflight. Roll back only to a build of the band-edge law; older firmware would run on its boot values because the host no longer sends the settings it expects. Never relabel a recovery candidate as `last-good`.
- **The band and the drying cost limit are the owner's.** They are written only from the dashboard band editor under the owner's sign-in. No agent, script or MCP tool writes a climate value; Iris only reviews.
- **Some make targets and scripts act on the live greenhouse.** `make test` and `make check` run against the live stack. `greenhouse-quiet-on` and `-off` change setpoints. `hermes-restart` restarts Iris. `db-dump` overwrites `db/schema.sql`. `firmware-deploy` and `firmware-rollback` flash the controller. `scripts/dashboard-smoke.sh` with `--agent-write`, `--role operator` or `--lights` changes a real setting or switches the real main light and then restores it. Read a target before you run it.
- **Never prune or delete the database.** The StatefulSet `verdify-db`, its volume and the dump volume `verdify-db-dumps` hold years of telemetry. Pruning is off; removing a manifest leaves the live object, which is then deleted by exact name.
- **Migrations go forward only.** Never edit an applied migration, and never wrap a self-committing one in `BEGIN … ROLLBACK`: the inner commit lands on the live database. A dropped table comes back only from its archive.
- **A stricter schema silently drops data.** The ingestor logs and discards any row that fails its `verdify_schemas` model. Check live data before tightening a write model.
- **The production render must contain no Secret.** `kustomize build deploy/k8s/overlays/prod` must emit zero `kind: Secret`. Each placeholder Secret carries `config.kubernetes.io/local-config: "true"` as an annotation; as a label it would render, and the Argo CD project would reject the whole sync.
- **A new Kubernetes kind needs its Argo CD project first.** The project of each Application lists the kinds it may sync and refuses the whole sync for any other. The `rest` part of `scripts/ci-local.sh` runs `project-fit.py` from the estate-ci runner and fails a pull request that renders such a kind; the maintainer admits the kind in the project before that pull request merges.
- **A new hostname starts outside this repository.** The maintainer adds the name with its first hop, DNS, a probe and an alert: say so in its issue. What belongs here is a `verdify-t2-*` route from `verdify-traefik` to the Service. A route for the shared ingress does not belong here, and a test refuses it.
- **Exclusive-lock migrations need a quiet database.** For a migration that drops or alters relations the runtimes read, pause the API, MCP and the operator API for the hook and avoid the scheduled compression and refresh jobs, as "Exclusive-lock windows" in `docs/runbooks/laptop-operator.md` describes; otherwise the migration deadlocks with them and the ingestor restarts. A migration that only adds objects or replaces functions and views runs without the pause. Pause only through `scripts/prod-sync-paused.py`, which restores the three to their Git counts once the PreSync hooks are done, whatever the sync's outcome, and on an error or interrupt; a later wave of the sync is never what brings them back.
- **Keep private details out.** Credentials, internal addresses, host and node names, device serial numbers and household details stay out of Git, issues and logs. `make firmware-deploy` reads the OTA password from the cluster; never print it.

## Neighbours

- jvallery/estate-ci (private): the `verdify-platform-*` runner sets and the originals of the reusable workflows vendored in `.github/workflows/estate-*.yml`.
- Home Assistant: the entities, the MQTT broker and the greenhouse device records that the ingestor and the setpoint server use.
- Everything else production depends on (the Argo CD Applications and projects, the Secret values, DNS and the tunnel for `*.verdify.ai`, the shared Traefik and certificates, NAS shares and backups, alert rules and probes, the `verdify.ai` website and the CRM) is maintained outside this repository. An issue here that needs a change there says so; the maintainer carries it. Product Grafana dashboards stay here.
