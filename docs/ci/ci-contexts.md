# CI contexts: required checks and light paths

The `main` branch rule requires the thirteen `ci / …` contexts of `.github/workflows/ci.yml`
(`strict` false: a branch need not be up to date). Change this file in the same pull request
that changes `ci.yml` or the branch rule. Required contexts are written as the whole
`required_status_checks.checks` list, each bound to the GitHub Actions app (STD-CI-01), never
through `POST .../contexts`; rolling back is writing the previous list back.

The checks run on self-hosted runners through the estate-ci reusable workflows vendored in
`.github/workflows/estate-*.yml` (jvallery/estate-ci is private, so this public repository calls its own copies).
The dashboard e2e settings fixture is rendered at test time from `verdify_schemas/tunable_registry.py`
(`scripts/gen-dashboard-settings-fixture.py`), so a registry change can change what the e2e specs see,
and only the in-cluster browser job runs them.

| Context | What it covers |
|---|---|
| `ci / trusted-precheck` | refuses fork pull requests and untrusted events |
| `ci / path-impact` | classifies the change (light paths below) |
| `ci / validate` | aggregate of the validate parts: `containment-firmware`, and `tests`, which runs the pure-logic test list and the other steps of `scripts/ci-local.sh` side by side; for a pin-only change, of `validate-pins` instead; with either, of `pin-origin` ([below](#where-a-pinned-digest-comes-from)) |
| `ci / dashboard` | aggregate of the five `dashboard-<part>` jobs (`checks`, `browser-1of4` to `browser-4of4`), each running its share of the dashboard checks when its path impact selects them |
| `ci / campaign` | aggregate of the two `campaign-qualification-<i>of2` jobs |
| `ci / lint` | lint |
| `ci / platform-static` | aggregate of the validate parts (its ruff passes are a subset of those in `validate-tests`) |
| `ci / platform-tests` | aggregate of the validate parts, which run every platform test |
| `ci / firmware-logic` | aggregate of the validate parts; `containment-firmware` runs the firmware logic, gap-log, override-replay, running-alone, climate-law and invariant suites |
| `ci / firmware-secretless-compile` | reports the result of `firmware-secretless-compile-greenhouse`, which compiles the firmware |
| `ci / campaign-qualification` | aggregate of the two `campaign-qualification-<i>of2` jobs; each runs three of the six shards at the same time, balanced by measured file time (`ci/gha/campaign-shard-weights.json`) |
| `ci / buildcheck` | builds, without pushing, the images whose recipe the pull request changes ([below](#image-builds-of-a-pull-request)); outside a pull request it reports the skipped impact as a pass |
| `ci / secret-scan` | the check for private names (`scripts/check-private-names.py`) over the whole tree, then gitleaks (`ci/gha/gitleaks.sh`, `.gitleaks.toml`): on a pull request over every file that it adds or changes, in the nightly run, in a run by hand and when the rules or the script change over the whole tree; runs on every event, no path filter |

The campaign runs on the TimescaleDB version of production: the one to which the last migration with
a first-command line moves it (343: 2.29.3), so a pull request that moves production runs its own
campaign on the new version. When the campaign's image does not have that version, the job fails and
says so; the image comes first ([how](../runbooks/laptop-operator.md#arming-the-migrate-hook-for-a-first-command-migration)).

The campaign runs every `tests/test_dashboard_db_*.py` file, including the tests that start their own
PostgreSQL server on a private socket. Any skipped test fails campaign qualification. The validate job
prints each skipped test and its reason and fails on unexpected skips. Its only exception is the Node
portion of `tests/test_k3s_smoke_g10.py`, which runs on the campaign runner. The four live smoke files
listed in `tests/test_ci_test_lists.py` stay outside CI. Comments do not count as test selections.

Shard contexts are not required themselves; their aggregate is. Every job and shard should finish
within 15 minutes (STD-CI-03). The campaign shards and the dashboard parts were split for that
budget (#1984); refresh `ci/gha/campaign-shard-weights.json` from the shard logs when the two campaign
jobs take clearly different times (each line of a campaign log starts with its shard, for example `[4/6]`,
and a line `CI result` ends each file). `validate-tests` runs
several processes at the same time: the `rest` part of `scripts/ci-local.sh` and the shards of its
pure-logic list. Its log ends with the time of each; when one shard is much longer than the others,
correct the few figures in `ci/gha/side_by_side.py`. The processes slow each other down, so a test
must not depend on its speed: a limit that only ends a hang is 60 seconds or more, and a bound that
tells a right limit from a wrong one is measured on `own_time` (`tests/conftest.py`), a clock that
stands still while the machine stops the process.

## Light paths

The `ci / path-impact` job (a direct job, so its outputs reach the other jobs; it
runs `trusted-precheck.sh` itself and starts beside `ci / trusted-precheck`)
classifies the change with `ci/gha/verdify_path_impact.py`. Every required context
still reports; a check that the class does not need passes as "not impacted":

| Class | When | What runs |
|---|---|---|
| `pins` | every changed path is `deploy/k8s/overlays/prod/kustomization.yaml` or `deploy/k8s/dashboard/kustomization.yaml`, and only `sha256:` digest values or comment lines differ | `validate-pins` in place of the validate parts (`ci/gha/pins-check.sh`: both renders, zero `kind: Secret` in the prod render, the pin-shape tests), `pin-origin`, secret-scan, lint, buildcheck |
| `docs` | every changed path is Markdown whose file name no file under `tests/`, `verdify_schemas/tests/`, `scripts/`, `ci/`, `.github/` or the `Makefile` mentions, and no `verdify-db.sh prod` command in `docs/runbooks/` changes (`tests/test_verdify_db_sh.py` checks these commands) | secret-scan, lint, buildcheck, dashboard when its own flag selects it |
| full | anything else, every classifier fallback, the nightly `schedule` run (09:17 UTC) and a run started by hand (`gh workflow run ci.yml`), both without a base | everything, as before |

A pull request run tests its merge with `main`, so no run follows the merge. `main` itself
runs once a night, always in full.

Independently, `climate-law-year` picks the form of the climate law's closed-loop simulation in
the validate `containment-firmware` part. The full weather year runs every night, in a run started
by hand, and on a pull request unless every changed path is listed in `OUTSIDE_SIMULATION`
(`ci/gha/verdify_path_impact.py`); then two weeks of each season run. So a change of the firmware,
`verdify_schemas/`, the reference simulator, the CI plumbing or a path nobody listed runs the year.
A line of `scripts/ci-local.sh` that names one test file does not. `tests/test_climate_law_year.py`
records what the simulation reads and fails when the list holds one of those files. The part fails
unless the simulation's receipt names the form that was due, and its log ends with that receipt
(`mode=full` or `mode=quick`).

Independently, `firmware-check` (the firmware tree, `ci/esphome-ci.Dockerfile`,
`ci/gha/**` or `.github/workflows/**` changed) selects the compile job
`firmware-secretless-compile-greenhouse`. The firmware native tests,
climate law replay and the rule 6 gate stay in the validate
`containment-firmware` part of every full run. Jobs and shards that can be skipped are
never required contexts: their aggregates fail unless `path-impact` succeeded and either
every one of them succeeded or the class skipped them (`ci/gha/require-success.sh`,
`tests/test_gha_ci_light_paths.py`).

Independently, `pin-origin` (anything below `deploy/` or the check itself changed) selects the job
`pin-origin`, on the light and on the full path.

Placement (#1716, estate-ci#229 C3): `ci / trusted-precheck`, `ci / path-impact`,
`ci / secret-scan`, `ci / lint`, `validate-pins`, `pin-origin`, `buildcheck-impact` and every aggregate
run on `verdify-platform-ci-gate` (runner container only, warm, slot-free), so a docs-only
or pin-only run no longer queues behind validate or campaign shards on
`verdify-platform-ci` or `-ci-tools`.

## Where a pinned digest comes from

The job `pin-origin` (`ci/gha/pin_origin.py`) reads every image digest below `deploy/` that a pull request
changes, also when the pin is only a part of a larger change. For an image that this repository builds:

- **Origin.** A successful image job of `build.yml` or `weekly-rebuild.yml`, on branch `main` and at a commit on
  `main`, has exactly this digest for exactly this image as its result in its log. A line `Estate-CI-Pin: <file>
  <image> <digest> <commit> <run id>` in the pull request, as the pin bot writes it, only says which run to read
  first. Without one, the check searches the newest 200 runs of each workflow.
- **Age.** Its commit is not older than that of the digest that it replaces.

**The title of a rollback begins with rollback,** also after a prefix (`deploy: rollback of the web`). Then the age is not compared, and a digest whose
log is gone (GitHub keeps logs for 90 days) counts when a commit on `main` pinned it for the same image in the same
file. The text of the pull request does not count, and a title `Revert "…"` alone does not either. After you change
the title or the text, run the failed job again: it reads both as they are then.

Copies of upstream images (`jvallery/mirror-*`) are not built here: the check lists them and does not judge them. It
fails for any other image, for a digest that belongs to no image name, for an image built here that newly stands
without a digest, and when GitHub does not answer. It trusts the build log and does not verify the signature of the
image. It reads the files as text and does not render them: it finds mistakes, not a pin hidden on purpose. It is the only job of `ci.yml` with `actions: read`.

## Image builds of a pull request

`ci / buildcheck` builds an image when the pull request changes its recipe, which is what decides
whether the build works (`buildcheck()` in `ci/gha/verdify_path_impact.py`):

- its Dockerfile or an ignore file;
- a copied file that a `RUN` line depends on: the package and lock files, and for the lab publisher
  all of `site/`, whose type check (`tsc --noEmit`) and tests the build runs. `RUN_READS` lists the commands that do not depend on
  every copied file; a command that is not in the list does. So a new migration builds the migrate image, whose build
  checks every migration;
- a copied file that is deleted, renamed or no longer a plain file.

Every image is built when the base is missing, when the change or a Dockerfile cannot be read, and
when the check itself changes. Of `ci.yml`, its own jobs and all that stands outside the jobs count
for that. Of `ci/gha/verdify_path_impact.py`, the code that `buildcheck()` uses, `main()` and the
imports count, not the tables of the other checks. A pull request that only changes files that an
image copies builds nothing. What such a build would still find is checked elsewhere:
`tests/test_image_imports.py` (in `pure-logic`) places the copied files as each Dockerfile says and
runs its `python -c "import …"` lines there, with only the packages that the image installs, and the
browser parts of `ci / dashboard` build the dashboard. On `main`, `build.yml` builds every image that
copies a changed file. No image copies `docs/`, `tests/` or `verdify_schemas/tests/`.

## STD-CI-03 exceptions

None. Add a row here, with its reason and exit, if a job or shard goes over 15 minutes.
