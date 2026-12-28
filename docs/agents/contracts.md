# Control model, cross-layer contracts and focused commands

Reference detail for working in this repository. [AGENTS.md](../../AGENTS.md) has the delivery paths and the hazards; this file has the rules that keep firmware, host and database in step.

## Control model

- The controller decides climate alone, every second, with the band-edge law (`firmware/lib/climate_law.h`) and its compiled constants. It reads the house band (the edge anchors the host pushes from `crop_band_anchors`, the one live band store) and the drying cost limit. With no host, no clock or no sensors it keeps running on the rules of section 4.9 of `docs/design/climate-refactor-plan-2026-11-15.md`. Irrigation and lighting keep their own engines in the same loop.
- The host pushes the band, the drying cost limit, the operator switches, the lighting values and the irrigation programs, and confirms each value by its readback. The band and the drying cost limit are the owner's values: they are written only from the dashboard band editor under his sign-in. The remaining settings are the operator's.
- Iris (the Hermes agent `verdify-hermes-iris`) is a once-a-day reviewer. The ingestor wakes it after 07:00 local time, and an admin MCP request (`review_run`) wakes it on demand. It reads the daily record and writes one row to `planner_review`. It writes no climate value: MCP has no plan or tunable write tool, and an agent's `set_setting` reaches only the operator switches. A named agent's `irrigation_line_set` also decides which misters may serve humidity control and for how long (AGENTS.md, Hazards). Iris's tools are the reads and `review_write` in the one list in `deploy/k8s/components/hermes-iris/hermes-config.yaml`.
- The host records the law's state (`system_state` entities `climate_law_state`, `climate_drying_meter` and `climate_law_constants`), the daily record (`daily_record`, `daily_relay_record`: cycles, run time, utilities, drying, compliance), the relay counters (`system_state` entity `relay_counters`, checked against the stored relay events by `v_relay_counter_reconciliation_daily`), the gap log the controller replays after a disconnect (`gap_replay_quarters`) and the controller's health columns on `diagnostics`.
- Temperature and VPD are graded against one band only, the served house band (`fn_band_compliance_5m`; the `band_house_*` audit rows), and `planner_score` is served-band compliance (migration 309). Grading against `crop_target_profiles` is retired and must not come back. Planning water excludes household and hose use, and resource cost is not part of the planner reward.
- Alert rules live in jvallery/monitoring-stack. The product metrics are exposed at one point, the operator API's `/metrics` (`api/product_metrics.py`, refreshed on a timer, scraped by the monitoring-stack job `verdify-operator-api`). The ingestor keeps its `alert_log` monitor, which feeds the dashboard's alerts. A `PrometheusRule` under `deploy/k8s/**` is never loaded, and `scripts/check-prometheus-rule-source.py` rejects one.

## Generated files

Edit the source, then regenerate.

- The dashboard ConfigMaps in `deploy/k8s/components/grafana/generated/` come from `grafana/dashboards/`: `python scripts/gen-grafana-dashboard-cms.py`, checked by `make grafana-cm-check`.
- The law's constants come from `verdify_schemas/climate_law.yaml`: `python3 scripts/gen-climate-law-constants.py` generates the firmware header, the Python module and `docs/climate-law-constants.md`, and `make ci` runs it with `--check`. The same check fails when a law source file holds a numeric literal other than 0, 1 or 2. Changing a constant is a firmware release: the controller reports the hash of its compiled constants and the host alerts when it differs from the released file. A release that changes the law (a constant, a rule or the reading it steers by) also moves the daily review's reference period (`REFERENCE_PERIOD` in `ingestor/review_prompt.py`) to the two weeks after its flash. Dates that still lie ahead are safe: the review leaves the reference row out until the first of those days is recorded.

## Cross-layer contracts

- **Schemas first.** Land a `verdify_schemas` model and its migration before or with their consumers; `tests/test_dashboard_db_drift_guards.py` guards the layer boundaries. Every ingestor database write validates through a `verdify_schemas` model, and a new external API input gets a boundary schema in `verdify_schemas/external.py`. Before tightening a write model, check live data for rows that would now fail, because the single ingestor logs and drops any row that fails validation.
- **Migrations.** One numbered file per change, applied in order. Never edit an applied migration: the ledger runner fails closed on a changed hash. Never wrap a self-committing migration (a top-level `COMMIT`, or `CONCURRENTLY`, `VACUUM`, `ALTER SYSTEM` and similar) in an outer `BEGIN … ROLLBACK`: the inner commit lands on the live database. `make migration-rollback-safety` classifies each file. Migrations run forward only; a dropped table comes back only from its archive.
- **Compressed tables.** Never set `timescaledb.sparse_index = ''`: TimescaleDB 2.29.3 then crashes the whole server when it plans a read of a compressed chunk with two equality conditions, `EXPLAIN` included. By default each indexed column gets a bloom filter, whose functions every reading role must be allowed to execute; a named `minmax(column)` index needs no such right (migration 359). Test a new setting on a copy with reads of that form.
- **Settings.** `verdify_schemas/tunable_registry.py` (with `ALL_TUNABLES` in `verdify_schemas/tunables.py`) is the host and firmware settings contract, and no row is writable by the reviewer. The host side of a firmware output ships and syncs before the flash that publishes it, and the host skips a setting the connected controller does not list. A firmware change that deletes a setting deletes its `ingestor/entity_map.py` rows and turns its registry row off in the same commit, because the drift guards compare both in one tree.
- **Policy wire layout.** The 48-slot layout in `verdify_schemas/policy_vector.py` belongs to the retired experiment. The controller has no decoder for it (#2188), and nothing sends it. It stays frozen, with its golden file, while host code of the experiment reads it: five slots are live settings and 43 are reserved (`RESERVED_WIRE_SLOTS`), never written or read.
- **Readback for every setting** ("rule 6" in code comments). Each new `num_*` or `sw_*` setting in `firmware/greenhouse/tunables.yaml` needs a `cfg_*` readback in `firmware/greenhouse/sensors.yaml`, because a setting pushed without a readback can be corrupted silently.
- **Name the restart** ("rule 7", `scripts/check-service-restart-drift.sh`). A change to `verdify_schemas/**`, `ingestor/entity_map.py` or `mcp/server.py` names its restart in the commit message or pull request body, as `Post-merge restart: verdify-mcp, verdify-ingestor` or `Restart: none — <reason>`, because MCP once served a stale schema for more than 40 hours.
- **Flags and entities.** New override flags go in `firmware/lib/greenhouse_types.h` and every consumer. Renaming or removing an entity in `firmware/greenhouse/controls.yaml` updates `ingestor/entity_map.py`.

## A new migration

A migration of the production database is registered in the pull request that adds it. `tests/test_migration_inventory.py` checks all of them alike, so a migration needs no test file about its own text. Test what it does in a `tests/test_dashboard_db_*.py` file, on the renewed schema (below).

1. Register the file at the end of `scripts/migration-register.json`: its name, its SHA-256 and, under `seals`, only the seals (`api`, `ingestor`, `mcp`) that it moves. The delivery runner and both role hooks read this one file.
2. Measure the seals with `scripts/qualify-migration-successor.py` on a disposable copy ([laptop-operator.md](../runbooks/laptop-operator.md)). It writes the record `tests/fixtures/<file>-native-qualification.json`; without a record that matches the file the pull request fails. The records up to migration 349 were deleted; Git keeps them. Once production has applied a migration, its record can go too: raise `LAST_WITHOUT_RECORD` in the inventory test.
3. Renew the schema of the database tests.

## The schema of the database tests

Every database test (`tests/test_dashboard_db_*.py` and the others of the campaign step) starts from the schema that production has: `tests/fixtures/campaign-schema.sql` (a schema-only dump, no row) and `tests/fixtures/campaign-roles.sql` (the roles, without passwords). `tests/campaign_schema.py` loads them; a test takes the fixture `campaign_dsn` and adds only made-up rows. It never runs an old migration, so it always tests the definition that is live. The file differs from production in one point: it has coarser site constants, which `prepare` writes and `validate` checks.

The first line of the schema file names the newest migration and its digest. A pull request with a new migration fails `tests/test_campaign_schema.py` and every database test until it renews the files. That needs no production access, only an empty private server with PostgreSQL 16 and TimescaleDB in production's version, for example the database image of this repository:

```sh
SCORECARD_TEST_PG_BIN=/usr/lib/postgresql/16/bin python tests/campaign_schema.py renew postgresql://postgres@127.0.0.1:5432/verdify_test_renew
```

`renew` loads the files, runs what the new migrations do (the text between their `$predecessor$` and `$successor$` blocks, which compare digests of production) and dumps the result. Read the difference before you commit it: it shows exactly what the migration changes, and this repository is public. A migration whose effect depends on rows needs a dump of a qualified copy instead: `prepare` in the same file makes it from `pg_dump` with the options in `DUMP`.

## Database objects being retired

Database objects of retired parts are dropped one migration per release, each after an archive is written to the NAS dump volume (PVC `verdify-db-dumps`, subdirectory `archive/`) and checked ([drop-archives.md](../runbooks/drop-archives.md)). Next are the tables of issue #2370. No program reads or writes them. A daily job and a trigger inside the database still fill two of them, and the start-up checks of the logins name six, so all of that goes in one migration.

## Focused commands

- Setup and gates: `make setup` creates the repository `.venv`. `make ci` (`scripts/ci-local.sh`) is the full offline gate, and `CI_BASE_REF=origin/main make ci` adds the diff gates (rules 6 and 7, and the firmware replay diff at `THRESHOLD_PCT=0`). `make lint` and `make format`. `kustomize build deploy/k8s/overlays/prod` renders production.
- Firmware logic (`firmware/lib/**`, `firmware/greenhouse/**`): `make test-firmware` (includes `make test-climate-law`, the law against the reference implementation's vectors), `make climate-law-replay` (the law over the recorded corpus), the closed-loop `make climate-law-sim` (CI only); then `make firmware-check`.
- Reviewer prompt or model: `make planner-dry` renders the daily review's prompt from a fixture, with no database and no API call, and checks its invariants. After shipping, compare the token use recorded in `planner_review` and investigate a rise above 20%.
- Lab and site: the checks in [web.md](web.md).

## Firmware delivery detail

- Firmware reaches the controller through the signed path in `docs/runbooks/firmware-signed-artifacts.md` (build, verify and flash Jobs from `scripts/firmware-release-job.py`, then its `pin` step, which needs no host toolchain), or through `make firmware-deploy`, whose steps `docs/runbooks/k3s-operations.md` section 4 lists. Both run `scripts/firmware-deploy-preflight.sh` themselves and stop when it refuses. The signed path builds and flashes only commits on `main`; the one exception, for sending back a signed release, is the reviewed list `deploy/k8s/components/firmware-builder/way-back-releases.json`.
- `make firmware-deploy` runs the preflight, refuses a dirty tree, compiles, flashes over OTA, runs a sensor-health sweep and defaults to `last-good` for automatic rollback. It passes `FIRMWARE_DB_BACKEND` (default `kube`) through preflight and post-flash verification.
- The preflight blocks on an unresolved critical alert other than `reservoir_out_of_range`, stale telemetry, or a last-good artifact that is missing or differs from its recorded SHA-256. Its override variables require a written reason. When the accepted last-good artifact is missing, a verified, separately labelled recovery candidate can be supplied as an explicit rollback binary with its SHA-256 and a reason; never relabel that candidate as last-good.
- Every flash reads and logs memory: the heap low-water mark and the largest free block after the flash and after each host reconnect, and any restart after the OTA restart. Thresholds are in the Rollback table of `docs/runbooks/firmware-signed-artifacts.md`.
- There is no bake time, minimum artifact age or release limit for firmware; ship a new build as often as needed.
- Verify with the `diagnostics.firmware_version` query in `docs/runbooks/laptop-operator.md` section 3, not `firmware/artifacts/last-good.version`, which is the rollback floor and lags until a release is promoted.
- To roll back, submit the flasher Job for the rollback release's exact revision and manifest (`python3 scripts/firmware-release-job.py flash --revision ROLLBACK_SHA --expected ROLLBACK_MANIFEST --name NEW_JOB_NAME --submit`, then its `pin`). `make firmware-rollback` needs a host with `firmware/artifacts`, esphome and the OTA secret, and flashes `last-good`. The rollback target is the previous build of the band-edge law. Firmware from before the law is not a rollback target: the host no longer pushes the retired climate settings, so that firmware would run on its boot values. After a rollback to an earlier law build, check the owner-held values by hand, because the host neither pushes nor reads back a retired setting.
