# Verdify

**A real greenhouse, run in the open.**

367 sq ft in Longmont, Colorado, at 5,090 feet: dry air, strong sun and cold nights. One deterministic controller runs it, and what it measures and does is recorded.

Verdify is the whole control system of that greenhouse: the firmware of its ESP32 controller, the service that talks to the controller, the database, the APIs, the operator dashboard, the public lab site and a daily AI review. **A change here can switch real fans, heaters, lights and irrigation valves.**

- [verdify.ai](https://verdify.ai): the project
- [lab.verdify.ai](https://lab.verdify.ai): the lab notebook, with live charts
- [graphs.verdify.ai](https://graphs.verdify.ai): the public charts

## Contents

[How it works](#how-it-works) · [What is in this repository](#what-is-in-this-repository) · [Entry points](#entry-points) · [Dependencies and consumers](#dependencies-and-consumers) · [Setup](#setup) · [Configuration](#configuration) · [Tests and checks](#tests-and-checks) · [Contributing](#contributing) · [Delivery](#delivery) · [Monitoring and troubleshooting](#monitoring-and-troubleshooting) · [Rollback and recovery](#rollback-and-recovery) · [Documents](#documents) · [Ownership and license](#ownership-and-license)

## How it works

The control system has three parts.

1. **The band** is the policy: the owner's temperature and VPD edges across the solar day (sunrise, solar noon, sunset, solar midnight). Only the owner changes it, in the dashboard. The controller stores it.
2. **The controller** decides climate alone, every second, with one band-edge law ([`firmware/lib/climate_law.h`](firmware/lib/climate_law.h)). Its thresholds are fixed offsets from the band edges, and its constants are compiled from one file, [`verdify_schemas/climate_law.yaml`](verdify_schemas/climate_law.yaml). Inside the band only the electric heater works steadily; every other action starts at an edge. The protection limits (100°F and 40°F) do not depend on the band or the host.
3. **The reviewer** (Iris) reads the daily record once a day and writes a short review. It may propose band edits with their simulated price. It writes no climate value.

```
crop_band_anchors (DB) + drying cost limit (DB) + operator switches, irrigation, lighting
  └── Ingestor (the only writer to the controller): pushes on change or readback mismatch,
      confirms pushed values by their readback, stores telemetry, grades, alerts
        └── ESP32 controller: band curve from stored anchors and its clock,
            the band-edge law every second, relay layer, irrigation engine,
            lighting, gap log in flash

TimescaleDB (telemetry, relay events, band, settings, compliance, daily record, alerts)
  ├── Operator API and dashboard (dashboard.verdify.ai: band editor, settings, water, review)
  ├── Public API (api.verdify.ai: health, pictures, charts, contact form)
  ├── MCP server (typed read tools, irrigation tools, operator switches)
  ├── Grafana (public and private dashboards)
  └── Lab publisher (Quartz: the static lab site with embedded panels)

Reviewer (Iris: Hermes hermes-iris → OpenAI GPT-6 Luna / xhigh → MCP): once a day
reads the daily record and writes one review row
```

**When something is away.** The controller keeps running without the host or the network. Without a trusted clock it holds a wider corridor band in place of the owner's band. It keeps the last 24 hours in flash and replays them after a disconnect. Lighting is the one part that cannot run alone: the controller decides when, but the lamps are switched through Home Assistant. The full table is in [docs/CONTROL-ARCHITECTURE.md](docs/CONTROL-ARCHITECTURE.md), which is the control document.

**What is measured.** Band compliance, graded in five-minute buckets against the band the controller served; relay cycles and run time; energy and water use; and the drying meter. All of it is in the daily record.

What grows in the greenhouse, and how it is fed, is in [docs/planner/greenhouse-reference.md](docs/planner/greenhouse-reference.md).

## What is in this repository

| Directory | What |
|---|---|
| [`firmware/`](firmware) | The controller: ESPHome YAML and C++ headers for the climate law, the irrigation engine, lighting and the gap log, with native tests |
| [`ingestor/`](ingestor) | Async Python service: captures the controller's data, pushes settings and runs 15 periodic tasks |
| [`api/`](api) | FastAPI: the public API, the operator API behind the dashboard and the product metrics |
| [`mcp/`](mcp) | FastMCP server: typed read tools, irrigation tools and operator switches for agents |
| [`dashboard/`](dashboard) | The operator web app: React Router, with a small server that signs people in and forwards to the operator API |
| [`verdify_schemas/`](verdify_schemas) | The data contract: Pydantic models, the settings registry, the law's constants |
| [`verdify_services/`](verdify_services) | Reads and writes that the API and the MCP server share |
| [`verdify_public/`](verdify_public) | The rules for what may appear on public pages |
| [`db/`](db) | Migrations, the migration runner, views and functions |
| [`grafana/`](grafana) | Dashboard sources and provisioning |
| [`site/`](site) | The Quartz generator of the lab site; its pages are in [`deploy/k8s/lab-content/`](deploy/k8s/lab-content) |
| [`deploy/k8s/`](deploy/k8s) | Kustomize sources for production, the dashboard, the lab pages and the descheduler |
| [`scripts/`](scripts) | Generators, smoke checks, recovery, firmware release and the lab publisher |
| [`ci/`](ci), [`.github/`](.github) | The CI steps and workflows |
| [`tests/`](tests) | Python tests: logic, drift guards, manifests, database, and smoke tests of the live system |
| [`docs/`](docs) | Architecture, contracts, runbooks, decisions and dated history |
| [`config/`](config), [`templates/`](templates) | The AI model configuration, and the prompt for the daily picture's caption |

Some files are generated: edit the source and run the generator. [docs/agents/contracts.md](docs/agents/contracts.md#generated-files) lists the main ones.

## Entry points

| Program | Starts from | Image recipe |
|---|---|---|
| Controller firmware | [`firmware/greenhouse.yaml`](firmware/greenhouse.yaml) | built and signed by a release Job |
| Ingestor | [`ingestor/ingestor.py`](ingestor/ingestor.py) | [`ingestor/Dockerfile`](ingestor/Dockerfile) |
| Public API | [`api/main.py`](api/main.py) | [`api/Dockerfile`](api/Dockerfile) |
| Operator API | [`api/operator_api.py`](api/operator_api.py) | the same image as the public API |
| MCP server | [`mcp/server.py`](mcp/server.py) | [`mcp/Dockerfile`](mcp/Dockerfile) |
| Dashboard | [`dashboard/server.mjs`](dashboard/server.mjs) | [`dashboard/Dockerfile`](dashboard/Dockerfile) |
| Setpoint server (grow lights by hand) | [`scripts/setpoint-server.py`](scripts/setpoint-server.py) | [`scripts/Dockerfile.setpoint-server`](scripts/Dockerfile.setpoint-server) |
| Migrations | [`db/migrate.sh`](db/migrate.sh) | [`db/Dockerfile.migrate`](db/Dockerfile.migrate) |
| Lab publisher | [`scripts/lab-publish-k3s.sh`](scripts/lab-publish-k3s.sh) | [`scripts/Dockerfile.lab-publisher`](scripts/Dockerfile.lab-publisher) |
| Reviewer | [`deploy/k8s/components/hermes-iris/`](deploy/k8s/components/hermes-iris), prompt in [`ingestor/review_prompt.py`](ingestor/review_prompt.py) | an upstream image |

## Dependencies and consumers

**It needs** the greenhouse controller and its probes, two Shelly power meters, Home Assistant (lamps and other entities), a weather station, a Kubernetes cluster with Argo CD, and a model provider for the daily review and the picture caption. The database is PostgreSQL 16 with TimescaleDB.

**It is used by** the operator through the dashboard, visitors of the lab site and the public charts, and agents through the MCP server, which needs a token.

**Kept outside this repository** by the maintainer: DNS, the public entry and certificates, secret values, the Argo CD Application definitions, storage and backups' off-site copies, alert rules, and the website at `verdify.ai`.

## Setup

You need Python 3.12 or newer (CI uses 3.13), `make` and a Unix shell. Building the firmware, the manifests or the dashboard also needs the tools named below.

```bash
make setup     # creates .venv from uv.lock
make lint      # Ruff
make help      # lists the targets that have a description
```

- **Python packages:** `pyproject.toml` is the source for dependencies, lint rules and test settings, and `uv.lock` holds the exact versions and hashes. After you change a dependency, run `uv lock` (uv 0.12 or newer) and commit both files. The images of the setpoint server and the lab publisher keep their own lists.
- **Dashboard:** `dashboard/package.json` names the exact Node and pnpm versions. In `dashboard/`, run `pnpm install --frozen-lockfile`, then `pnpm lint`, `pnpm typecheck`, `pnpm test` or `pnpm build`.
- **Manifests:** `kustomize build deploy/k8s/overlays/prod` renders production. The render must contain no Secret.

To build the schema locally, start a private PostgreSQL 16 server with TimescaleDB as in the [database tests](docs/agents/contracts.md#the-schema-of-the-database-tests). Load `tests/fixtures/campaign-roles.sql` once as the server administrator. For an empty database owned by `verdify`, set `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER=verdify` and `DB_PASS`, leave `VERDIFY_MIGRATE_LEDGER` unset and run `sh db/migrate.sh` with Python 3 and psql available. This loads `db/schema.sql` and stamps the migration ledger. Like the tests, it builds ordinary tables without production data or TimescaleDB chunks.

## Configuration

- **Environment:** [`.env.example`](.env.example) lists the variables with example values. Never commit a filled-in copy.
- **Production:** settings are in the manifests under `deploy/k8s/`. [`deploy/k8s/SECRETS.md`](deploy/k8s/SECRETS.md) is the contract for the names and keys of secrets; the values are never here.
- **Greenhouse settings:** [`verdify_schemas/tunable_registry.py`](verdify_schemas/tunable_registry.py) is the contract between host and firmware: range, step, owner and readback of each setting.
- **Device writes** happen only where `VERDIFY_DEVICE_WRITE_ENABLED=1`, which only the production overlay sets. Never set it in a development environment.

## Tests and checks

Run one focused check while you work, and let the pull request run the full gate.

```bash
make lint
.venv/bin/python -m pytest -q tests/test_public_api.py   # one test file
make test-irrigation-program                             # one native firmware suite
make test-climate-law                                    # the climate law
make planner-dry                                         # the review prompt, from a fixture
make migration-rollback-safety                           # classifies the migrations
```

| Command | Note |
|---|---|
| `make ci` | The full offline gate ([`scripts/ci-local.sh`](scripts/ci-local.sh)). Heavy: CI runs it for you |
| `make test-firmware` | All native firmware tests and the replay over the recorded data |
| `make firmware-check` | Compiles the firmware and flashes nothing. Heavy |
| `make climate-law-sim` | Closed-loop simulation over a weather year. Meant for CI |

> [!WARNING]
> `make test`, `make test-fast`, `make test-v` and `make check` are **not** offline checks: they run against the live system. `greenhouse-quiet-on` and `-off`, `hermes-restart`, `firmware-deploy` and `firmware-rollback` act on the real greenhouse or its services. Read a target before you run it.

The focused commands for each area are in [docs/agents/contracts.md](docs/agents/contracts.md#focused-commands) and [docs/agents/web.md](docs/agents/web.md).

## Contributing

1. Read [AGENTS.md](AGENTS.md). It is the guide for people and coding agents, and it lists the hazards.
2. Make the smallest complete change on a branch from `main`, and say in the pull request what it changes and why.
3. Thirteen required checks run on the maintainer's own runners ([docs/ci/ci-contexts.md](docs/ci/ci-contexts.md)). A pull request merges when they are green.
4. A change to `verdify_schemas/`, `ingestor/entity_map.py` or `mcp/server.py` names the restart that it needs in the pull request.

**From a fork:** the checks refuse pull requests from forks, because the runners are private. A maintainer reads the change and pushes it as a branch of this repository.

**Rules that break things when ignored**

- Never edit an applied migration. Migrations go forward only.
- Land a schema and its migration before or with the code that uses them. The ingestor drops a row that fails its model.
- A new controller setting needs a readback.
- Keep private details out: credentials, addresses, serial numbers and anything about the household.

To report something, open an [issue](https://github.com/jvallery/verdify-platform/issues) with what you saw, where, and when (UTC). For a security problem, open an issue that asks the maintainer to get in touch, and leave out the details.

## Delivery

Production runs on Kubernetes, delivered by Argo CD from `main`. A merge builds the images whose paths changed and proposes their digests in two standing pull requests. What happens next depends on the part.

| Part | How it goes live | How to check it |
|---|---|---|
| Dashboard | Merging its image pull request deploys it | `scripts/dashboard-smoke.sh --expected-web-sha <commit>` |
| Production services | The maintainer merges the image pull request, then syncs the whole Application by hand. Migrations run first | `scripts/k3s-smoke.sh smoke`, and `device-monitor`, which must show exactly one connection to the controller |
| Lab pages (text) | Merging puts the text on the site within 70 minutes | The page itself |
| Descheduler | Merge, then a sync by hand | Its next scheduled run |
| Firmware | Built, signed, verified and flashed by attended release Jobs. Only commits on `main`, and the flash step runs the preflight itself | The running version, then the checks after the flash in the runbook |

These steps need access to the cluster. The exact procedures are in [AGENTS.md](AGENTS.md), [docs/runbooks/prod-promotion.md](docs/runbooks/prod-promotion.md), [docs/runbooks/dashboard.md](docs/runbooks/dashboard.md), [docs/runbooks/lab-content-pipeline.md](docs/runbooks/lab-content-pipeline.md) and [docs/runbooks/firmware-signed-artifacts.md](docs/runbooks/firmware-signed-artifacts.md).

The ingestor, the setpoint server and the database run as single replicas on purpose. Two ingestors would send the controller conflicting commands.

## Monitoring and troubleshooting

- **Alerts:** the ingestor checks the readings every five minutes and keeps one row for each open problem. A critical row reaches the owner; warnings show on the dashboard. [docs/observability/alerts.md](docs/observability/alerts.md) says what rings and what does not.
- **Metrics:** the operator API exposes the product metrics at `/metrics`. [docs/runbooks/health-coverage-keys.md](docs/runbooks/health-coverage-keys.md) says which metric shows that a part is up.

| Symptom | Start with |
|---|---|
| The house is cold | [house-is-cold.md](docs/runbooks/house-is-cold.md) |
| The controller does not answer | [controller-is-dead.md](docs/runbooks/controller-is-dead.md) |
| The database is lost or wrong | [db-backup-pair-restore.md](docs/runbooks/db-backup-pair-restore.md) |
| Readings arrive late or are missing | [ingestor-source-spool.md](docs/runbooks/ingestor-source-spool.md); then look for `row failed schema validation` in the ingestor's log |
| A setting does not reach the controller | [writer-staged-reconcile.md](docs/runbooks/writer-staged-reconcile.md) |
| The lab site is out of date | [lab-content-pipeline.md](docs/runbooks/lab-content-pipeline.md) |
| A sync finished, but old images still run | [laptop-operator.md](docs/runbooks/laptop-operator.md), section 2 |

The complete list is in [docs/runbooks/README.md](docs/runbooks/README.md).

## Rollback and recovery

- **Production:** revert the merge of the image pull request, but keep a migration image that contains every applied migration. Then sync and run the smoke checks again.
- **Dashboard:** revert its image pull request. To switch off dashboard writes without a release, set `DASHBOARD_WRITES_ENABLED` to `false` in [`deploy/k8s/dashboard/`](deploy/k8s/dashboard).
- **Firmware:** flash the previous build of the band-edge law, as [the runbook](docs/runbooks/firmware-signed-artifacts.md) describes. Older firmware is not a way back, because the host no longer sends the settings that it expects.
- **Database:** there is a nightly dump, a daily base backup and a continuous WAL archive, and a restore of the nightly dump is rehearsed every week. [db-backup-pair-restore.md](docs/runbooks/db-backup-pair-restore.md) has the procedures. A dropped table comes back only from its archive ([drop-archives.md](docs/runbooks/drop-archives.md)).

Never prune or delete the database or its volumes to make a deployment easier.

## Documents

| Document | Read it for |
|---|---|
| [AGENTS.md](AGENTS.md) | Delivery paths, hazards and rules |
| [docs/CONTROL-ARCHITECTURE.md](docs/CONTROL-ARCHITECTURE.md) | How control works, and what happens when a part is away |
| [docs/firmware-control-contract.md](docs/firmware-control-contract.md) | The contract between host and firmware |
| [docs/climate-law-constants.md](docs/climate-law-constants.md) | The constants of the climate law |
| [docs/agents/contracts.md](docs/agents/contracts.md) | Contracts between the layers, generated files, focused commands |
| [docs/planner/greenhouse-reference.md](docs/planner/greenhouse-reference.md) | The greenhouse: crops, feeding and equipment |
| [docs/design/lab-site.md](docs/design/lab-site.md) | What the lab site is, and how to change a sentence |
| [docs/runbooks/README.md](docs/runbooks/README.md) | All current runbooks |
| [docs/adr/](docs/adr) | Decisions and their reasons |

The dated reviews, designs and research files under `docs/` are history, not instructions.

## Ownership and license

The repository is maintained by its owner, [@jvallery](https://github.com/jvallery); [OWNERSHIP.md](OWNERSHIP.md) says how to report a problem. The code is under the MIT license ([LICENSE](LICENSE)); the vendored parts of the dashboard name their own. [SECURITY.md](SECURITY.md) says how to report a weakness.
