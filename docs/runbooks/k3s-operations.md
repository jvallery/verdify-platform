# Verdify Platform: k3s operations

This runbook records the k3s operating model, the development loop runnable from any kubectl-equipped host, the
repository sources of truth, firmware delivery, infrastructure dependencies and durable operational gotchas.

Use it with `README.md`, `AGENTS.md` and the focused runbooks linked below. The control design is the
[climate refactor plan](../design/climate-refactor-plan-2026-11-15.md): the controller decides climate alone with
the band-edge law and compiled constants, and the planner is a daily reviewer with no climate writes.

---

## 1. Operating model

- Work from the repository with kubectl, the in-cluster database and scoped runtime credentials. Keep code,
  schemas, migrations, CI, k8s manifests, Grafana dashboards and docs aligned on **`main`**.
- Live firmware, Argo CD, database, credential and public-edge changes wait for no approval. Only a possible
  loss of data, access for a new outside party and spending money are the owner's to decide. Every change needs scoped
  credentials, a passing preflight, observable verification and a retained rollback position.
- **The GitHub repository is the source of truth.** What is deployed is what is in Git (manifests, image digests,
  dashboards, migrations, firmware source). Never hand-edit live cluster resources as the durable fix: change Git,
  then sync.
- **Who decides what.** The controller decides every climate relay (`firmware/lib/climate_law.h`, constants in
  `verdify_schemas/climate_law.yaml`, generated table [`docs/climate-law-constants.md`](../climate-law-constants.md)).
  The host pushes only the house band's edges, the drying cost limit, the soft water budget, the operator switches,
  the lighting values and the irrigation program. The owner sets the band and the drying cost limit in the
  dashboard's band editor; no agent writes them. Iris reviews the day once and writes `planner_review` ([I/O](../planner/planner-io-schema.md)).

---

## Priority class mapping

Every pod runs at one of the cluster's three ladder classes:

- `estate-production`: `verdify-api`, `-mcp`, `-lab`, `-lab-cache-origin`, `-traefik`, `-grafana`,
  `-ingestor`, `-setpoint-server`, `-operator-api`, the StatefulSet `verdify-db` and the CronJob `verdify-db-base-backup`.
- `estate-app`: `verdify-db-exporter`, `-grafana-render-cache`, `-hermes-iris`, `-outbound`, the CronJobs
  `verdify-db-backup` and `verdify-firmware-flasher`, `verdify-dashboard-web`, and the six hook Jobs of a sync:
  `verdify-migrate`, `verdify-runtime-role-bootstrap`, `verdify-mcp-runtime-role-bootstrap`,
  `verdify-experiment-v2-credential-bootstrap`, `verdify-six-runtime-role-bootstrap` and
  `verdify-maintenance-runtime-role-bootstrap`.
- `estate-batch`: the other CronJobs.

The unclassed workloads get theirs from `deploy/k8s/overlays/prod/ladder-priority.patch.yaml`.
The old `verdify-*` classes were deleted by exact name after no pod named them (vp#1546).
The disruption-budget and single-replica rules remain in [AGENTS.md](../../AGENTS.md).

---

## 2. The dev loop, runnable from any kubectl host

- **Build, test, lint:**
  - `make setup` creates or updates the repo-local `.venv` from `pyproject.toml` (Python 3.12 or later).
  - `make ci` (`scripts/ci-local.sh`) is the full offline pre-merge gate; `make lint` (ruff) runs one piece of it.
    Wide runs belong on the CI runners, not on a workstation.
  - `make test` runs `tests/`, including smoke tests against the live stack; use it only when live access is
    intended.
  - The shell database helpers (`scripts/lib/psql-verdify.sh`) reach the in-cluster
    database by default, in a read-only session. `VERDIFY_DB_BACKEND=kube` opens one that may write: the firmware
    targets of the Makefile set it, because the preflight records an accepted override in `alert_log`.
- **Database access** (reads are safe; mutations use the explicit live path):
  ```bash
  scripts/verdify-db.sh prod -c "SELECT count(*) FROM climate;"   # one-shot
  scripts/verdify-db.sh prod                                      # interactive psql, read only
  scripts/verdify-db.sh prod --write -v ON_ERROR_STOP=1 < file.sql  # a session that may write
  scripts/verdify-db.sh prod --tunnel                             # local socket for psycopg/DBeaver
  ```
  It runs `psql` in the pod of the StatefulSet `verdify-db` through `kubectl exec` (authentication in the pod; it never prints
  credentials). Production is the only environment and `verdify-db` the only database.
  - A file on stdin runs. Without `--write` its session is read only, like every other, so PostgreSQL refuses what
    the file would change. `ON_ERROR_STOP` makes psql stop at the first error.
- **Deploy (one greenhouse environment):**
  ```text
  pull request with ci green -> merge to main
    -> GitHub Actions build (.github/workflows/build.yml, ARC set verdify-platform-build,
       Kaniko into the zot origin, tag gha-<sha12>, recorded by digest)
    -> two standing pin PRs: estate-ci/pin-host-images (overlays/prod kustomization images:) and
       estate-ci/pin-dashboard-web
    -> release: merge estate-ci/pin-host-images
    -> prod: explicit full sync of verdify-prod-dark after render/diff validation
  ```
  The build, pin and promotion flow is in [`prod-promotion.md`](prod-promotion.md); the sync mechanics are in
  [`laptop-operator.md`](laptop-operator.md) section 2. The prod sync is the only step that can touch the live writer.
  Pre-check with `kustomize build deploy/k8s/overlays/prod | kubectl diff -f -` and confirm the **ingestor
  Deployment** (the single device writer) changes only when intended. Argo CD app `verdify-prod-dark` is
  **manual sync, prune off**, so a manifest removed from Git leaves its live object until it is deleted by exact
  name after the sync. The Hermes, Grafana image renderer and timescaledb digests are edited by hand in their own
  manifests. The dashboard web ships through its own automated app (`dashboard.md`).
- **Grafana dashboards** (not on the control path): [`docs/grafana-graph-authoring.md`](../grafana-graph-authoring.md)
  says how to change a chart. The sync of production delivers the ConfigMaps. Estate alert rules and
  dashboards live in jvallery/monitoring-stack; the product's single exposure point for them is the operator API's
  `/metrics`.

---

## 3. Repo == source of truth for what is deployed (and the drift watch)

| Surface | Source of truth in Git | Drift watch |
|---|---|---|
| k8s manifests | `deploy/k8s/overlays/prod` and its components | `kustomize build ... \| kubectl diff -f -` |
| Image digests | `images:` in `overlays/prod/kustomization.yaml`; `deploy/k8s/dashboard/kustomization.yaml` for the dashboard web | live pod `@sha256` equals the rendered digests |
| Grafana dashboards | `grafana/dashboards/*.json`, rendered into generated ConfigMaps | **UI edits do not sync back: always edit the JSON** |
| DB migrations | `db/migrations/` (sequential, ledgered) | applied by the `verdify-migrate` PreSync hook; CI `migration-rollback-safety` check |
| Firmware (source) | `firmware/**`; law constants in `verdify_schemas/climate_law.yaml` | `diagnostics.firmware_version` equals the intended build (section 4); `climate_law_constants` equals the released hash |
| Secrets | names and keys only, in `deploy/k8s/SECRETS.md`; values are SOPS-encrypted outside this repository | the repo holds no SOPS files |

**Verify "live == main" end to end:** the working tree is clean and pushed; live pod digests equal the rendered
`overlays/prod`; `verdify-prod-dark` is Synced and Healthy; no open critical `alert_log` row;
`diagnostics.firmware_version` is the intended build and no `law_constants_mismatch` row is open.

---

## 4. Firmware delivery (safety-checked)

The controller is flashed through the **signed path**: an in-cluster build Job compiles, archives and signs one
exact revision, and an independent flasher Job verifies and uploads it (`scripts/firmware-release-job.py`). The
procedure, its post-flash checks, the close-out pin and the rollback triggers are in
[`firmware-signed-artifacts.md`](firmware-signed-artifacts.md); follow it. No toolchain or secret is needed on the
operator host. `make firmware-deploy` is the alternative from a host that has the toolchain, the device network
and a `secrets.yaml` reconstructed outside the repo (mode 0600; its `controller_*` keys from ConfigMap
`verdify-controller-network`, the rest from the `verdify-firmware-ota` and
`verdify-app-secrets` Secrets and the IoT WLAN passphrase); never print any of them.

- **VERIFY the running firmware from telemetry, `diagnostics.firmware_version`, never from
  `firmware/artifacts/last-good.version`** (the rollback floor, which lags until a release is promoted):
  `scripts/verdify-db.sh prod -c "SELECT firmware_version, max(ts) FROM diagnostics WHERE firmware_version IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 1;"`
- **The preflight is mandatory** (`scripts/firmware-deploy-preflight.sh`; `make firmware-deploy` and
  `scripts/firmware-release-job.py flash --submit` run it by themselves and stop when it refuses). No flash while
  `alert_log` has an unresolved critical or legacy-high row other than `reservoir_out_of_range`; climate telemetry
  under 300 s old; controller-decision proof, which is the law's `climate_law_state` record under 120 s old and not
  reporting `no_temperature` or `humidity_invalid` (a build without the law falls back to the action-log proof); the
  irrigation topology confirmed; no relay cycling faster than its dwell allows; an outdoor source (`station` or
  `intake`) reported in the last 10 minutes; and a last-good or verified provisional rollback binary. There is no
  bake, minimum-age or weekly gate (2026-11-05): ship new builds as often as needed. Overrides need the documented
  reason-bearing environment values; the **critical-alert check protects the plants: investigate the alert rather
  than override it.**
- **Wet relays during an upload (#1276):** the upload blocks the main loop, so once the password check passes
  `ota.on_begin` closes every wet relay (L01 to L10 and fog). Fans, vent and heat keep their state until the
  reboot.
- **What a flash resets.** The controller's relays drop at the reboot. Under the law no climate relay is switched
  until the boot grace ends (from the fourth flash, #1738: a valid indoor temperature and every wall reading
  computed over all four wall probes, or 60 s after boot, whichever comes first; before it, the first valid indoor
  temperature or 60 s); then every relay is available except the furnace, which waits one minimum off time (300 s; not at or below 40 F). The band
  edges, the drying cost limit and the soft water budget are kept in the controller's flash, and the law's
  constants are compiled, so a flash loses no climate setting. The ingestor writes an OFF edge at the boot
  time for every relay it held on, and one ON edge at max(first report, boot) for every relay first reported ON
  after the boot, so the daily record stays whole across the restart.
- **The post-flash reads** (beyond the signed runbook's table): `climate_law_state` rows resume within a minute;
  `climate_law_constants` equals the release's constants hash (else `law_constants_mismatch`); `diagnostics`
  carries the controller health columns (minute heap minimum, largest block, worst loop, restart count, NVS use,
  gap-log state); `diagnostics.band_source` reads `onchip_curve` (`corridor` means the band's clock is not yet
  trusted; it clears once a time server answers).
- **What `make firmware-deploy` does, step by step.** Use the target, not the steps: it also refuses a dirty tree and
  rolls back when the sweep fails. The `pin` in step 5 is the one part that you run yourself afterwards. (It passes `FIRMWARE_DB_BACKEND`, default `kube`, through
  preflight, the version wait and both sensor-health sweeps.)
  1. `VERDIFY_DB_BACKEND=kube bash scripts/firmware-deploy-preflight.sh`
  2. `FW_VERSION="$(date +%Y.%-m.%-d.%H%M).$(git rev-parse --short HEAD)"; echo "$FW_VERSION" > firmware/artifacts/pending-fw-version.txt`
  3. `ESPHOME_BIN=<esphome> SECRETS_SRC=<secrets.yaml> scripts/firmware-esphome-worktree.sh -s fw_version "$FW_VERSION" compile`, then the same with `upload --device <controller address>`
  4. `VERDIFY_DB_BACKEND=kube bash scripts/wait-for-firmware-version.sh "$FW_VERSION" --timeout 180`, then `VERDIFY_DB_BACKEND=kube EXPECTED_FW_VERSION="$FW_VERSION" make sensor-health SINCE='5 minutes'`
  5. `bash scripts/archive-firmware-artifacts.sh "$FW_VERSION"`, then pin the accepted version in the ingestor pod: `python3 scripts/firmware-release-job.py pin --firmware-version "$FW_VERSION" --submit`. `alert_monitor` reads only that pin (`/srv/verdify/state/expected-firmware-version` in the ingestor pod), so until it moves a healthy flash opens `firmware_version_mismatch`, which the sweep reports as a warning while live equals `EXPECTED_FW_VERSION`. Promoting the release to last-good (`--promote-last-good`, or `make firmware-promote-last-good` later) is a separate decision with no minimum wait.
- The post-flash sensor sweep checks each climate field. The historically absent south temperature, RH and VPD
  triplet is a warning only when a populated prior 24-hour baseline also has zero values for that field. A newly
  lost south reading, any other missing field, a Modbus timeout, a recent watchdog reset or a new critical sensor
  or control alert still fails the sweep.
- **When the accepted last-good binary is genuinely missing:** a separately verified recompile may be used only as
  a *provisional* automatic rollback target. Keep its own version, SHA-256 and provenance; do not copy it to
  `last-good.ota.bin` or call it accepted. Run `make firmware-deploy` from a clean checkout with
  `FIRMWARE_ROLLBACK_BIN=/absolute/path/to/candidate.ota.bin`, `FIRMWARE_ROLLBACK_SHA256=<verified 64-hex digest>`
  and a specific `FIRMWARE_OTA_FREEZE_OVERRIDE_REASON` (at least 12 characters). Preflight verifies and audits the
  candidate without bypassing the critical-alert or stale-telemetry checks.
- **A last-good file promoted before December 28, 2026 has no recorded hash,** so `make firmware-deploy` and
  `make firmware-rollback` refuse it. Promote that version again, or set `FIRMWARE_ROLLBACK_SHA256` to
  the 64-character hash on the `firmware.ota.bin` line of its archive's `SHA256SUMS`.
- **Rollback targets.** Roll back on evidence only, through the flasher Job with the rollback release's exact
  revision and manifest. Every rollback target runs the law: a build from before the law would run on its boot
  values, because the host no longer pushes the old climate settings (plan decision 21). A fix to the law is a new
  law build.
- Firmware logic changes run the offline gates in `docs/agents/contracts.md` (Focused commands: `make
  test-firmware`, `make climate-law-replay`, `make firmware-check`); delivery is in
  `AGENTS.md` (Build, test, deploy, verify).

---

## 5. Infrastructure dependencies

1. **Firmware build and verified flash in the cluster:** separate suspended Job templates compile, archive and sign,
   and verify and flash. The builder needs an exact full source revision, cannot contact the controller and cannot
   promote last-good. The independent flasher needs the reviewed manifest hash and the pinned signature key;
   verification is its default action. No firmware is rebuilt during flashing.
2. **Secrets:** this repository keeps Secret names and keys only (`deploy/k8s/SECRETS.md`). Values are delivered from
   the Secret bundles in jvallery/estate-platform. Add no SOPS file here.
3. **Lab static publishing:** the pages are in Git (`deploy/k8s/lab-content/`). Once an hour `verdify-lab-publisher`
   fills in the numbers, builds the site with Quartz, the sole generator, and publishes it as one checked bundle. See
   [`lab-content-pipeline.md`](lab-content-pipeline.md).
4. **Durable context:** operational knowledge belongs in this runbook and the focused `docs/` set, and the open work
   in the task list on [tasks.vallery.net](https://tasks.vallery.net/projects/128), rather than in workstation-local notes.

---

## 6. Durable gotchas

- **Every new full Argo sync must atomically clear the prior terminal `status.operationState` and submit the exact
  revision with prune off and no resource selector**, guarded by the observed resourceVersion and no active
  operation. See `laptop-operator.md` section 2. On 2026-10-02 a prior full operation with no selectors produced a false
  Succeeded result at the new revision while hooks and workloads kept old digests. Verify new hook Pod UIDs, start
  times and images, and the running digests; revision, resource count and Synced/Healthy alone do not prove
  delivery.
- **Verify device firmware from `diagnostics.firmware_version`,** not `firmware/artifacts/last-good.version`.
- **The band has one source for host readers: `fn_band_setpoints`.** `setpoint_changes` is the settings ledger, never
  the band. The band store is `crop_band_anchors`; edit the band in the dashboard's band editor.
- **Stored on change.** `setpoint_snapshot` stores a readback when its value moved, when a write awaits
  confirmation, after a reconnect or restart, or at its hourly keyframe; take freshness from the
  `system_state` `setpoint_snapshot_pass` marker, not from the newest row. `relay_counters` is written only when a
  counter moved: no row for an interval means no switching. `climate_law_state` is a heartbeat of about 60 s plus
  every change.
- **The daily record** (`daily_record`, `daily_relay_record`, read through `v_daily_record`) takes starts and run
  seconds from the stored relay events, repaired for lost OFF edges; the relay counters are an independent check of
  them, not a second source. `fn_refresh_daily_record` stores today, yesterday and the day before on every run, and up
  to three days that have no record yet. By hand, `fn_daily_record_store(date)` stores a day again as long as all of its
  counter samples are there, which is up to 32 days back. It refuses an older day, and the stored record stays as it is.
- **The ingestor's ledgers keep 35 days** (342). `climate_source_events`, `observational_source_events`,
  `equipment_counter_samples` and `equipment_state_source_receipts` remember the UUID of every record, so that one which
  the ingestor sends twice is stored once ([`ingestor-source-spool.md`](ingestor-source-spool.md)). The job
  `trim_source_ledgers_job` in the database deletes older rows every day at 10:45 UTC. Its last run is in
  `timescaledb_information.job_stats`. To stop it: `SELECT alter_job(job_id, scheduled => false) FROM
  timescaledb_information.jobs WHERE proc_name = 'trim_source_ledgers_job';`. The rows from before the migration are in
  an archive ([`drop-archives.md`](drop-archives.md)).
- **Two equal indexes on time: leave both.** `system_state`, `climate_action_log` and other hypertables list the same
  index on `ts` twice. The second one costs nothing: the parent table is empty, and each chunk has the index once.
  TimescaleDB finds the index of a chunk by its definition, not by its name, so dropping either of the two on the parent
  also drops the only index on time of every chunk.
- **Outages are replayed.** The controller's gap log stores climate records and relay transitions in flash across a
  network outage and replays them on reconnect; the ingestor places them and writes one `gap_replay_quarters` row
  per replayed quarter. `v_data_gaps_unreplayed` is `data_gaps` with the replayed minutes cut out. A failed pass
  stays queued and is retried; the ingestor logs `gap replay pass of boot ... failed` (at most once a minute),
  `verdify_ingestor_gap_replay_failures_total` counts the failures, and the pass leaves no ledger row until it
  writes. Check after an outage with
  `scripts/verdify-db.sh prod -c "SELECT boot, qseq, first_ts, last_ts, climate_rows, transition_rows FROM gap_replay_quarters ORDER BY received_at DESC LIMIT 20;"`.
- **Exclusive locks stall the runtimes.** A migration qualification or a migrate hook that takes ACCESS EXCLUSIVE
  locks deadlocks with the MCP and API login attestation, and a lock held past about 15 s stops the ingestor. Pause
  MCP, the API and the operator API first (`laptop-operator.md` section 2, Exclusive-lock windows). A lock on one of the
  four ledgers does neither: no login check reads them, and the ingestor's records wait in its queue.
- **Never wrap a self-committing migration in an outer `BEGIN..ROLLBACK`** (the 2026-05-30 live-commit incident).
  Use `make migration-rollback-safety` and `scripts/check_migration_rollback_safety.py`.
- **Schema changes land first, consumers next; one migration at a time;** the drift guards
  (`tests/test_dashboard_db_drift_guards.py`) are the wire protocol.
- **Grafana:** the provisioner reloads every 300 s; verify from the public `/render`, not the localhost
  port-forward API; server-side apply the large dashboards ConfigMap (client-side apply exceeds the annotation
  limit).

---

## 7. Authoritative doc map

- `AGENTS.md`, `README.md` and this runbook: start here.
- Control design: [the climate refactor plan](../design/climate-refactor-plan-2026-11-15.md) (the law, section 4;
  the reviewer, section 7; the daily record, section 10) and the generated constants table
  [`docs/climate-law-constants.md`](../climate-law-constants.md).
- The reviewer: [`docs/planner/planner-io-schema.md`](../planner/planner-io-schema.md).
- Graphs: `docs/grafana-graph-authoring.md`.
- Ops runbooks in `docs/runbooks/`: `laptop-operator.md` (the database, sync and firmware-version command
  reference, runnable from any kubectl host), `prod-promotion.md`, `firmware-signed-artifacts.md`, `dashboard.md`.
- Tracker: the task list on [tasks.vallery.net](https://tasks.vallery.net/projects/128) (sign-in needed).
