# Verdify Service Map

The parts that run in production, with the file that declares each. `tests/test_service_map.py` compares the two workload
tables with the render: a workload that is missing here, a row for one that is gone and a file that does not exist fail
the check. How each part is delivered is in [`AGENTS.md`](../AGENTS.md), and the operator commands are in
[`docs/runbooks/laptop-operator.md`](runbooks/laptop-operator.md).

## Environments

| Namespace | Argo CD Application | Source | Sync |
|---|---|---|---|
| `verdify-prod` | `verdify-prod-dark` (an old name; it means production) | `deploy/k8s/overlays/prod` | by hand, the whole Application |
| `verdify-prod` | `verdify-lab-content` | `deploy/k8s/lab-content` (the page texts of the lab site) | automatic |
| `verdify-dashboard` | `verdify-dashboard` | `deploy/k8s/dashboard` | automatic |
| `verdify-descheduler` | `verdify-descheduler` | `deploy/k8s/descheduler` | by hand |

Production is the only environment. The Application manifests are kept outside this repository.

## Traffic

Prod public HTTP enters Cloudflare/tier-1 apps Traefik, then the prod tier-2
`verdify-traefik` in `deploy/k8s/overlays/prod/traefik/`. `dashboard.verdify.ai`
goes from tier-1 straight to `verdify-dashboard-web:3000`. The tier-1 routes are
kept outside this repository.

| Host | Route manifest | Target service |
|---|---|---|
| `lab.verdify.ai`, `labs.verdify.ai` | `deploy/k8s/overlays/prod/traefik/verdify-traefik-routes.yaml` | `verdify-lab:8080` |
| `api.verdify.ai` | `deploy/k8s/overlays/prod/traefik/verdify-traefik-routes.yaml` | `verdify-api:8080` |
| `mcp.verdify.ai` | `deploy/k8s/overlays/prod/traefik/verdify-traefik-routes.yaml` | `verdify-mcp:8000` |
| `graphs.verdify.ai` | `deploy/k8s/components/grafana/graphs-ingressroute.yaml` | `verdify-grafana:3000`; `/render/` goes to `verdify-grafana-render-cache:8080`, and the read of a public dashboard to `verdify-api:8080` |

A new hostname starts as `AGENTS.md` (Hazards) says.

## Services

Images: ours are built by `.github/workflows/build.yml` and pulled from the private registry that the manifests name, under `verdifyconsultancy/<name>`.
The digests of the API, MCP, ingestor, migrate, setpoint server and lab publisher are in the `images:` block of
`deploy/k8s/overlays/prod/kustomization.yaml`; every other image has its digest in its own manifest. Upstream images are
copies in the same registry. The versions are in the manifests, not here.

| Workload | Manifest | Image | What it does | Port, data and neighbours |
|---|---|---|---|---|
| `verdify-db` | `deploy/k8s/base/db-statefulset.yaml` | `verdify-timescaledb` (`db/Dockerfile.timescaledb`) | StatefulSet: the only database, PostgreSQL 16 with TimescaleDB. | `5432`, headless Service. Claim `db-data-verdify-db-0`. Sends its WAL to the archive bucket. Schema: `db/migrations/`. |
| `verdify-ingestor` | `deploy/k8s/base/ingestor-deployment.yaml` | `verdify-ingestor` | `ingestor/ingestor.py`: the only writer to the controller. One replica, `Recreate`, fenced by its writer Lease. | No inbound service. Controller `6053` (it also carries the outdoor weather station's values), Home Assistant `8123` (REST reads only: lamp readback, occupancy, hydroponic probe), YINMIK hydroponic meter `6668` (reads), power meter over Modbus, the Home Assistant MQTT broker `1883` (reads occupancy), `verdify-mqtt`, `verdify-hermes-iris`, `verdify-outbound`, database. |
| `verdify-api` | `deploy/k8s/base/api-deployment.yaml` | `verdify-api` | `api/main.py`: the public API with health, pictures and the contact form. | `8080`, `api.verdify.ai`. Database, the camera proxy, the Grafana renderer, a mail host on `587`. |
| `verdify-operator-api` | `deploy/k8s/components/operator-api/deployment.yaml` | `verdify-api` | `api/operator_api.py`: everything that the dashboard reads and writes, and the product metrics at `/metrics`. | `8090`, reached by the dashboard web and the metrics scrape. Database, `verdify-setpoint-server`. |
| `verdify-mcp` | `deploy/k8s/base/mcp-deployment.yaml` | `verdify-mcp` | `mcp/server.py`: the tools of Iris and of named agents. | `8000`, `mcp.verdify.ai`. Database. |
| `verdify-hermes-iris` | `deploy/k8s/components/hermes-iris/hermes-iris.yaml` | upstream `nousresearch/hermes-agent` | Iris, the daily reviewer: `gateway run`. | `8642`. Secret `verdify-hermes`, claim `verdify-hermes-iris-data-portable-20260801`, `verdify-mcp`, the OpenAI API. |
| `verdify-setpoint-server` | `deploy/k8s/components/setpoint-server/setpoint-server.yaml` | `verdify-setpoint-server` | `scripts/setpoint-server.py`: `/lights/{main,grow}/{on,off}` switches the two lamp circuits through Home Assistant and confirms the state. | `8200`, from the operator API. Home Assistant `8123`, database. One `Recreate` pod. |
| `verdify-mqtt` | `deploy/k8s/components/mqtt-broker/mqtt-broker.yaml` | upstream `eclipse-mosquitto` | Broker for the telemetry copy inside the cluster. It is not the Home Assistant broker and not a control path. | `1883`. Keeps nothing. |
| `verdify-outbound` | `deploy/k8s/overlays/prod/verdify-outbound.yaml` | upstream `nginx` | Relay with one fixed public destination, the Open-Meteo forecast. | `8083`, from the ingestor. |
| `verdify-traefik` | `deploy/k8s/overlays/prod/traefik/verdify-traefik-deployment.yaml` | upstream `traefik` | The inner proxy of the public names. | Service ports `80` and `81`. |
| `verdify-lab` | `deploy/k8s/components/lab-site/lab-site.yaml` | upstream `nginx`, with `verdify-lab-publisher-k3s` beside it | The public site. Each pod serves its own checked copy of the last publication. | `8080`, the lab names. Reads from `verdify-lab-cache-origin`. |
| `verdify-lab-cache-origin` | `deploy/k8s/components/lab-site/lab-cache-origin.yaml` | upstream `nginx`, with `verdify-lab-publisher-k3s` beside it | Fetches the published bundle from the public bucket for the `verdify-lab` pods. | `8080`. S3, read only. |
| `verdify-grafana` | `deploy/k8s/components/grafana/grafana.yaml` | upstream `grafana` and `grafana-image-renderer` | The product Grafana. Dashboards and settings come from Git. | `3000` and `8081` (renderer), `graphs.verdify.ai`. Claim `verdify-grafana-data`, database. |
| `verdify-grafana-render-cache` | `deploy/k8s/components/grafana/grafana-render-cache.yaml` | upstream `nginx` | Keeps the chart pictures, also while Grafana restarts. | `8080`. |
| `verdify-db-exporter` | `deploy/k8s/base/db-exporter.yaml` | upstream `postgres-exporter` | Metrics of the database. | `9187`. |
| `verdify-dashboard-web` | `deploy/k8s/dashboard/deployment.yaml` | `verdify-dashboard-web` | The operator's dashboard, `dashboard.verdify.ai`, in the namespace `verdify-dashboard`. | `3000`. `verdify-operator-api`, the sign-in service. |

## Jobs

| Job | Manifest | Image | When and what |
|---|---|---|---|
| `verdify-migrate` | `deploy/k8s/base/migration-job.yaml` | `verdify-migrate` (`db/Dockerfile.migrate`) | PreSync hook of every full sync: applies the migrations that the database does not have. |
| `verdify-runtime-role-bootstrap` | `deploy/k8s/components/runtime-role-boundary/bootstrap-job.yaml` | `verdify-migrate` | PreSync hook: the passwords of the API and the ingestor. |
| `verdify-mcp-runtime-role-bootstrap` | `deploy/k8s/components/runtime-role-boundary/mcp-bootstrap-job.yaml` | `verdify-migrate` | PreSync hook: the password of MCP. |
| `verdify-experiment-v2-credential-bootstrap` | `deploy/k8s/components/experiment-v2-credential-bootstrap/bootstrap-job.yaml` | `verdify-migrate` | PreSync hook: the password of the ingestor's equipment collector. The name is historical. |
| `verdify-six-runtime-role-bootstrap` | `deploy/k8s/components/runtime-role-boundary/six-workload-bootstrap-job.yaml` | `verdify-migrate` | PreSync hook: Grafana, setpoint server, lab publisher and vision. |
| `verdify-maintenance-runtime-role-bootstrap` | `deploy/k8s/components/runtime-role-boundary/maintenance-bootstrap-job.yaml` | `verdify-migrate` | PreSync hook: dashboard, view refresh, exporter and the two backups. |
| `verdify-db-backup` | `deploy/k8s/components/db-backup/backup-cronjob.yaml` | `verdify-timescaledb` | Nightly dump, roles and checksum onto the claim `verdify-db-dumps`. |
| `verdify-db-base-backup` | `deploy/k8s/components/db-backup/base-backup-cronjob.yaml` | `verdify-timescaledb` | Daily base backup into the archive bucket, for point-in-time recovery. |
| `verdify-backup-observe-dump` | `deploy/k8s/components/db-backup/artifact-observer.yaml` | `verdify-timescaledb` | Every 15 minutes: read-only metadata observation of the newest published dump; patches its metric receipt. |
| `verdify-backup-observe-base` | `deploy/k8s/components/db-backup/artifact-observer.yaml` | `verdify-timescaledb` | Every 15 minutes: read-only metadata observation of the newest completed base backup; patches its metric receipt. |
| `verdify-db-restore-drill` | `deploy/k8s/components/db-restore-drill/restore-drill-cronjob.yaml` | `verdify-timescaledb` | Weekly: restores the newest dump in isolation. |
| `verdify-db-pitr-drill` | `deploy/k8s/components/db-pitr-drill/pitr-drill-cronjob.yaml` | `verdify-timescaledb` | Suspended; started by hand. Recovers a copy from the archive. `scripts/db-recover.py` makes its Jobs from it. |
| `verdify-band-curve-refresh` | `deploy/k8s/components/grafana/band-curve-refresh-cronjob.yaml` | `verdify-timescaledb` | At :02 and :32: refreshes `mv_band_curve`, `mv_equipment_runtime_daily` and `mv_daily_kpi`. |
| `verdify-lab-publisher` | `deploy/k8s/components/lab-site/lab-publisher.yaml` | `verdify-lab-publisher-k3s` | Every hour at :10: builds and publishes the lab site ([runbook](runbooks/lab-content-pipeline.md)). |
| `verdify-greenhouse-brief` | `deploy/k8s/components/greenhouse-brief/cronjob.yaml` | `verdify-api` | Every five minutes: the short text about the greenhouse on the dashboard. |
| `verdify-vision` | `deploy/k8s/vision/verdify-vision-cronjob.yaml` | `verdify-ingestor` | Daily: looks at the two greenhouse pictures. |
| `verdify-firmware-builder` | `deploy/k8s/components/firmware-builder/firmware-builder.yaml` | `verdify-esphome-ci`, upstream `cosign` | Suspended template: `scripts/firmware-release-job.py` makes a signed build from it. |
| `verdify-firmware-flasher` | `deploy/k8s/components/firmware-builder/firmware-flasher.yaml` | `verdify-esphome-ci`, upstream `cosign` | Suspended template: the same script flashes the controller with it. |
| `descheduler` | `deploy/k8s/descheduler/cronjob.yaml` | upstream `descheduler` | Every hour at :15, in the namespace `verdify-descheduler`: moves pods to a better place ([policy](../deploy/k8s/descheduler/descheduler-arm.md)). |

There is no database watchdog. Backup artifact age and size come from bounded readers through the operator API
([metric contract](observability/backup-artifacts.md)). The alerts also read the state of the CronJobs and
the metrics of the operator API ([what rings](observability/alerts.md)).

App Secret contracts are documented by name and key in `deploy/k8s/SECRETS.md`.
Do not print or commit raw secret values.

### Device command ownership

The ingestor is the **only ESP32 native-API climate/setpoint command writer**.
Its writer lease, device-write flag, one replica, and `Recreate` strategy guard
that route. Grow lights use HA and have several declared command origins; do
not count HA light service calls as extra ingestor sockets or claim one
exclusive upstream light sender:

| Origin | Route and target | Authority |
|---|---|---|
| ESP32 firmware lighting policy | `firmware/greenhouse/controls.yaml` calls the template switches in `firmware/greenhouse/hardware.yaml`; their `homeassistant.service` actions call HA `switch.turn_on/off` for `switch.greenhouse_main` and `switch.greenhouse_grow` (Lutron Caseta). | Autonomous light policy on the controller. It does not send native-API climate setpoints. |
| `verdify-setpoint-server` | HTTP `/lights/{main,grow}/{on,off}` → HA REST `/api/services/switch/turn_{on,off}` → the same Lutron switches. | Explicit manual/recovery light request. The handler allowlists both switches and confirms state before reporting success. |
| HA exterior lights override | In `jvallery/homeassistant`, `packages/controls_global/lighting_master_override.yaml` includes `switch.greenhouse_grow_light_{main,grow}` ESPHome proxy switches in `switch.all_exterior_light_switches`; engage/enforce sends `homeassistant.turn_off` while `input_boolean.exterior_lights_override` is on. | House-wide user override, conditional and off after its 30-minute timer. It can request light off through the firmware's HA service route; it is not an ESP32 climate writer. |

HA UI/manual calls to the Lutron switches remain possible through the existing
owning routes. See [the read-only ownership check](runbooks/ha-grow-light-writer-ownership.md)
and `tests/test_ha_light_writer_boundary.py` before changing any route.

In `equipment_state`, `grow_light_main` and `grow_light_grow` are only the Lutron
readback that the ingestor's `ha_sensor_sync` records from HA on every poll. The
controller's own grow-light switches record `grow_light_main_intent` and
`grow_light_grow_intent` (decisions Q-09, VD-48); those two streams are written
through the ordinary telemetry view, outside the durable equipment receipts.

## Storage Touchpoints

This section is a service-level inventory, not a complete SQL lineage parser.
For authoritative schema details, use `db/schema.sql`, `db/migrations/`, and
the drift guards in `verdify_schemas/tests/`.

| Service | Primary tables, views, and functions |
|---|---|
| API | Health: `climate`, `climate_action_log`, `system_state`, `setpoint_changes`, `alert_log`. Contact form: `public_contact_submissions` (its only writes) and `greenhouses.owner_email`. |
| MCP | Reads `climate`, `system_state`, `equipment_state`, `weather_forecast`, `setpoint_changes`, `setpoint_snapshot`, `diagnostics`, `daily_summary`, `climate_action_log`, `fn_band_setpoints`; writes `planner_review`; the irrigation, planting and settings tools go through `verdify_services/`. |
| Ingestor | Live telemetry/control write path: `climate`, `equipment_state`, `system_state`, `diagnostics`, `daily_summary`, `setpoint_changes`, `setpoint_snapshot`, `weather_forecast`, `alert_log`, the HA hydro columns and Lutron readback, Shelly energy and the ESP32 Tempest outdoor columns. Entity routing starts in `ingestor/entity_map.py`. |
| Setpoint server | Writes `v_runtime_equipment_state_write` after a HA service call for a grow-light circuit; reads no table. |
| Grafana | Read-only dashboard datasource over TimescaleDB; dashboards depend on public views/functions including `fn_band_timeline`, `fn_lighting_timeline`, `mv_band_curve`, and site dashboard JSON under `grafana/` plus generated ConfigMaps. |

## External Dependencies

| Dependency | Used by | Contract |
|---|---|---|
| ESP32 greenhouse controller, port `6053` | Ingestor, firmware validation | ESPHome native API with Noise PSK; live device writes are gated. |
| Home Assistant, port `8123` | Ingestor REST reads (`ha_sensor_sync`: Lutron readback, Frigate occupancy, YINMIK hydro probe until #1183), setpoint server (Lutron switch service calls) | Token from `verdify-ha-token`; service calls can be device-affecting. |
| YINMIK hydroponic meter, port `6668` | Ingestor `hydro_probe_sync` (VD-70) | Tuya local protocol, read-only `status()` every 300 s onto the newest `climate` row's `hydro_*` columns; keys from the optional `verdify-hydro-probe` Secret, idle while it is absent. Home Assistant's YINMIK read (`_HYDRO_MAP`) stays until the direct rows pass the live check. |
| MQTT | Ingestor (fan-out publish), fan-out broker | In-cluster `verdify-mqtt` only; telemetry fan-out is not a device control path. The ingestor also subscribes, read-only, to Frigate's greenhouse person count on the HAOS broker with its `MQTT_USER`/`MQTT_PASS` login (#1370); that feeds the occupancy latch, not a device. |
| OpenAI API | Iris (`verdify-hermes-iris`) | The model of the daily review. Without it there is no review, and the greenhouse runs on. |
| Open-Meteo | Ingestor forecast sync | Hourly weather forecast source. |
| S3-compatible object storage | Lab publisher | The photos of the site in the prefix `lab/photos` (read) and the published bundle in the public bucket (write); credentials come from `verdify-lab-publisher-s3`. |
| Mail host, port `587` | API (contact form of the lab site) | `VERDIFY_CONTACT_SMTP_HOST` and `VERDIFY_CONTACT_NOTIFY_FROM` in `deploy/k8s/base/api-deployment.yaml`; the recipient is `greenhouses.owner_email`. A message stays in `public_contact_submissions` in any case. One that could not be mailed is tried again every ten minutes and writes the log line `contact notification not delivered`; a row with `status = 'spam'` is left alone. |
| Private image registry | All images | Pull Secret `zot-origin-cluster-pull`. Every image is pinned by digest. |
| NAS / storage platform | DB dumps, PVs/PVCs, backups | StorageClasses and volumes are provided outside this repository. |
| Cloudflare / shared Traefik / DNS | Public hosts | Edge and DNS ownership is outside this lane; this repo owns app route manifests. |

## Verification Pointers

Use `AGENTS.md` for the full command order.

| Change type | Commands |
|---|---|
| Docs-only | `git diff --check` |
| Python/runtime | `make lint`, then one focused test target of [`docs/agents/contracts.md`](agents/contracts.md). `make test` runs against production |
| Schema or migration | `make migration-rollback-safety`, plus the targeted rollback proof |
| Firmware | `make test-firmware`, `make climate-law-sim`, `make firmware-check` |
| Site/UI | Relevant `Makefile` or `site/package.json` command plus local render check |
| Kustomize shape | CI validates rendered manifests; local candidate check is `kustomize build deploy/k8s/overlays/prod`. |
