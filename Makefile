# Verdify — Development Commands
# Usage: make <target>
SHELL := /bin/bash
# Tooling belongs to this checkout; override explicitly with VENV=/path/to/venv.
VENV ?= .venv
PYTHON := $(VENV)/bin/python
PYTEST := $(PYTHON) -m pytest
RUFF := $(VENV)/bin/ruff
ESPHOME := $(VENV)/bin/esphome
BOOTSTRAP_PYTHON ?=
# The controller's address: export ESP32_HOST, which scripts/firmware-rollback.sh reads too.
ESP32_DEVICE ?= $(ESP32_HOST)
QUIET_MINUTES ?= 30
FIRMWARE_ESPHOME := scripts/firmware-esphome-worktree.sh
# How the firmware targets reach the production database (scripts/lib/psql-verdify.sh). `kube` is named here because
# the preflight records an accepted override in alert_log; without it the library opens a read-only session.
# `dsn` is for a run in the cluster with PG* or POSTGRES_PASSWORD set.
FIRMWARE_DB_BACKEND ?= kube
FIRMWARE_ROLLBACK_BIN ?= firmware/artifacts/last-good.ota.bin
FIRMWARE_ROLLBACK_SHA256 ?=
FIRMWARE_STATE_DIR ?= $(HOME)/.verdify/state
REPLAY_CORPUS_GZ := firmware/test/data/replay_overrides.csv.gz

.PHONY: help setup venv-check tool-check test test-zone-vpd test-irrigation-program test-greenhouse-logic test-running-alone test-climate-law climate-law-sim climate-law-replay lint format check lighting-audit-static climate-intent-replay-report firmware-check firmware-check-worktree firmware-check-all firmware-deploy firmware-archive-artifacts firmware-promote-last-good smoke hermes-restart hermes-smoke clean migration-rollback-safety

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

ci: ## Run the FULL pre-merge validation gate (lint+format+schema+logic tests, migrations, overlay render); CI_BASE_REF=<ref> adds diff gates
	bash scripts/ci-local.sh

setup: ## Create/update the repo-local Python tooling venv
	BOOTSTRAP_PYTHON="$(BOOTSTRAP_PYTHON)" VENV="$(VENV)" bash scripts/bootstrap-venv.sh

venv-check:
	@if [ ! -x "$(PYTHON)" ]; then \
		echo "Missing Python venv at $(VENV). Run: make setup"; \
		echo "Override with: make VENV=/path/to/venv <target>"; \
		exit 127; \
	fi

tool-check: venv-check
	@if [ ! -x "$(RUFF)" ]; then \
		echo "Missing ruff at $(RUFF). Run: make setup"; \
		exit 127; \
	fi

# ── Quality ─────────────────────────────────────────────────────────

lint: tool-check ## Run ruff linter on all Python files
	$(RUFF) check ingestor/ api/ mcp/ scripts/*.py tests/ verdify_schemas/

format: tool-check ## Auto-format Python files with ruff
	$(RUFF) format ingestor/ api/ mcp/ scripts/*.py tests/ verdify_schemas/
	$(RUFF) check --fix ingestor/ api/ mcp/ scripts/*.py tests/ verdify_schemas/

check: lint test lighting-audit-static test-firmware firmware-check ## Run all checks (lint + test + lighting audit + native firmware tests + firmware compile)
	@echo ""
	@echo "✓ All checks passed"

lighting-audit-static: ## Static lighting automation prompt-to-artifact audit
	$(PYTHON) scripts/audit-lighting-automation.py

# ── Testing ─────────────────────────────────────────────────────────

test: venv-check ## Run full smoke test suite against live stack
	$(PYTEST) tests/

test-fast: venv-check ## Run tests excluding slow planner tests
	$(PYTEST) tests/ -k "not Planner and not Context"

climate-intent-replay-report: ## Replay ClimateIntent actions over the firmware corpus
	$(PYTHON) scripts/climate_intent_replay_evaluator.py --csv $(REPLAY_CORPUS_GZ)

test-zone-vpd: ## F8 peer-probe VPD fallback for mister zone choice: own probe, fresh peers, house average (D-IRP-13)
	cd firmware && g++ -std=c++17 -I lib -o test/test_zone_vpd test/test_zone_vpd.cpp && ./test/test_zone_vpd

test-irrigation-program: ## F1 irrigation engine core (irrigation_program.h): decoder on the golden vectors, claims, RTC block, manifolds, caps, fertilizer, outcomes (VD-44)
	cd firmware && g++ -std=c++17 -I lib -o test/test_irrigation_program test/test_irrigation_program.cpp && ./test/test_irrigation_program

test-greenhouse-logic: ## Native C++ climate logic unit tests (same code as ESP32)
	cd firmware && g++ -std=c++17 -I lib -o test/test_greenhouse test/test_greenhouse_logic.cpp && ./test/test_greenhouse

test-running-alone: ## Phase 2 "running alone" host tests (lib/running_alone.h: clock trust, corridor, sensors, outdoor data, boot, counters)
	cd firmware && g++ -std=c++17 -I lib -o test/test_running_alone test/test_running_alone.cpp && ./test/test_running_alone

test-gap-log: ## Package 2.3 gap log (gap_log.h, gap_log_esphome.h against an in-memory NVS): format, ring, clockless stamping, arming and stopping, replay and its drained mark; both record formats
	cd firmware && for f in 2 1; do g++ -std=c++17 -DGAP_LOG_FORMAT=$$f -I lib -o test/test_gap_log test/test_gap_log.cpp && ./test/test_gap_log && g++ -std=c++17 -DGAP_LOG_FORMAT=$$f -DESP_PLATFORM -I test/fake_idf -I lib -o test/test_gap_log_device test/test_gap_log_device.cpp && ./test/test_gap_log_device > /dev/null && echo "device side format $$f: ok" || exit 1; done

test-climate-law: ## The band-edge climate law (climate_law.h): equals the reference law, rules, relay layer, invariants (#1671)
	cd firmware && g++ -std=c++17 -I lib -I ../docs/reviews/control-review-2026-11-15/sim -o test/test_climate_law test/test_climate_law.cpp && ./test/test_climate_law

climate-law-sim: ## Closed-loop simulation: the firmware's law and relay layer reproduce the reference over the weather year (CI only; heavy)
	python3 firmware/test/climate_law_sim.py --full

climate-law-replay: ## The band-edge law over the recorded corpus: interlocks, G1 protection, NaN trace, noise (#1671; replaces the determine_mode replay for the control path)
	cd firmware && g++ -std=c++17 -O2 -I lib -o test/test_climate_law_replay test/test_climate_law_replay.cpp
	gzip -cd $(REPLAY_CORPUS_GZ) | ./firmware/test/test_climate_law_replay

test-firmware: test-zone-vpd test-irrigation-program test-greenhouse-logic test-running-alone test-gap-log test-climate-law climate-law-replay ## Native tests and the climate law over the recorded corpus

replay-corpus-refresh: ## Refresh the replay corpus .csv.gz from live DB + validate no regression
	@bash -c '\
		set -euo pipefail; \
		CORPUS=firmware/test/data/replay_overrides.csv.gz; \
		PREV=firmware/test/data/replay_overrides.prev.csv.gz; \
		if [ -f "$$CORPUS" ]; then cp "$$CORPUS" "$$PREV"; echo "✓ snapshot existing → $$PREV"; fi; \
		OUTDIR=firmware/test/data bash scripts/export-replay-overrides.sh 0; \
		NEW=$$(wc -l < firmware/test/data/replay_overrides.csv); \
		OLD=0; [ -f "$$PREV" ] && OLD=$$(gunzip -c "$$PREV" | wc -l); \
		echo "  previous: $$OLD rows   new: $$NEW rows"; \
		if [ "$$OLD" -gt 0 ] && [ "$$NEW" -lt $$((OLD * 95 / 100)) ]; then \
			echo "✗ new corpus < 95%% of prior — aborting, restoring previous"; \
			cp "$$PREV" "$$CORPUS"; \
			rm -f firmware/test/data/replay_overrides.csv; \
			exit 1; \
		fi'
	@echo "─── Re-running replay gate against refreshed corpus ───"
	cd firmware && g++ -std=c++17 -O2 -I lib -o test/test_climate_law_replay test/test_climate_law_replay.cpp
	./firmware/test/test_climate_law_replay < firmware/test/data/replay_overrides.csv
	@gzip -f firmware/test/data/replay_overrides.csv
	@echo "✓ refreshed corpus archived at firmware/test/data/replay_overrides.csv.gz"

test-v: ## Run tests with verbose output
	$(PYTEST) tests/ -v --tb=long

# ── Firmware ────────────────────────────────────────────────────────

firmware-check: ## Compile ESP32 firmware from this git worktree (validate only, no deploy)
	$(FIRMWARE_ESPHOME) compile

firmware-check-worktree: firmware-check ## Back-compat alias; firmware-check already uses this worktree

firmware-check-all: firmware-check ## Compile firmware from the only supported deploy source
	@echo "✓ Worktree firmware config compiles"

firmware-archive-artifacts: ## Archive ESPHome build outputs for FW_VERSION=<version>; set PROMOTE_LAST_GOOD=1 to update rollback target
	@if [ -z "$(FW_VERSION)" ]; then \
	    echo "Usage: make firmware-archive-artifacts FW_VERSION=<version> [PROMOTE_LAST_GOOD=1]"; \
	    exit 2; \
	fi
	@EXTRA=""; \
	if [ "$(PROMOTE_LAST_GOOD)" = "1" ]; then EXTRA="--promote-last-good"; fi; \
	bash scripts/archive-firmware-artifacts.sh "$(FW_VERSION)" $$EXTRA

firmware-promote-last-good: ## Promote an accepted archived firmware FW_VERSION=<version> to rollback target (no minimum wait)
	@if [ -z "$(FW_VERSION)" ]; then \
	    echo "Usage: make firmware-promote-last-good FW_VERSION=<archived-version>"; \
	    exit 2; \
	fi
	@SRC="firmware/artifacts/$(FW_VERSION)"; \
	if [ ! -f "$$SRC/firmware.ota.bin" ] || [ ! -f "$$SRC/metadata.env" ] || [ ! -f "$$SRC/SHA256SUMS" ]; then \
	    echo "Missing archived firmware artifacts under $$SRC"; \
	    exit 1; \
	fi; \
	(cd "$$SRC" && grep ' firmware.ota.bin$$' SHA256SUMS | sha256sum -c -) || { echo "Archived binary differs from its SHA256SUMS"; exit 1; }; \
	cp "$$SRC/firmware.ota.bin" firmware/artifacts/last-good.ota.bin; \
	awk '$$2 == "firmware.ota.bin" {print $$1}' "$$SRC/SHA256SUMS" > firmware/artifacts/last-good.sha256; \
	printf '%s\n' "$(FW_VERSION)" > firmware/artifacts/last-good.version; \
	cp "$$SRC/metadata.env" firmware/artifacts/last-good.metadata.env; \
	echo "✓ Promoted rollback target: $(FW_VERSION)"

grafana-cm-check: ## Verify generated dashboard ConfigMaps match grafana/dashboards JSON sources (#392)
	$(PYTHON) scripts/gen-grafana-dashboard-cms.py --check

solar-constants-check: ## Verify solar site constants (lat/lon/zenith) agree across ingestor/firmware/DB surfaces (#393)
	$(PYTHON) scripts/check-solar-constants.py

migration-rollback-safety: ## Classify db/migrations as self-committing vs safe-to-wrap (#23 guard)
	@$(PYTHON) scripts/check_migration_rollback_safety.py --list

firmware-deploy: ## Compile + OTA deploy to ESP32 + post-deploy sensor-health sweep + auto-rollback on failure
	@test -n "$(ESP32_DEVICE)" && test -n "$$ESP32_HOST" || { echo "✗ Export ESP32_HOST (the controller's address) first: the upload and the rollback both need it."; exit 1; }
	VERDIFY_DB_BACKEND=$(FIRMWARE_DB_BACKEND) FIRMWARE_ROLLBACK_BIN="$(FIRMWARE_ROLLBACK_BIN)" FIRMWARE_ROLLBACK_SHA256="$(FIRMWARE_ROLLBACK_SHA256)" bash scripts/firmware-deploy-preflight.sh
	@mkdir -p firmware/artifacts
	@DIRTY="$$(git diff --quiet -- . && git diff --cached --quiet -- . || echo .dirty)"; \
	if [ -n "$$DIRTY" ] && [ "$(ALLOW_DIRTY_FIRMWARE_DEPLOY)" != "1" ]; then \
		echo "✗ Dirty firmware OTA refused. Commit/stash changes or rerun with ALLOW_DIRTY_FIRMWARE_DEPLOY=1 and a specific emergency reason."; \
		git status --short; \
		exit 1; \
	elif [ -n "$$DIRTY" ] && [ -z "$(FIRMWARE_DEPLOY_OVERRIDE_REASON)" ]; then \
		echo "✗ Dirty firmware OTA override requires FIRMWARE_DEPLOY_OVERRIDE_REASON."; \
		exit 1; \
	fi; \
	FW_VERSION="$$(date +%Y.%-m.%-d.%H%M).$$(git rev-parse --short HEAD)$$DIRTY"; \
	echo "$$FW_VERSION" > firmware/artifacts/pending-fw-version.txt; \
	echo "─── Deploying fw_version=$$FW_VERSION ───"; \
	: "#301 — auto-source the OTA password from k3s when unset, and export it so the"; \
	: "auto-rollback path (scripts/firmware-rollback.sh) inherits it. Runs only here,"; \
	: "no parse-time kubectl. The ESPHome upload still reads ota_password from the"; \
	: "reconstructed secrets.yaml (SECRETS_SRC); see docs/runbooks/laptop-operator.md."; \
	: "$${OTA_PW:=$$(kubectl -n verdify-prod get secret verdify-firmware-ota -o jsonpath='{.data.ota_password}' 2>/dev/null | base64 -d)}"; \
	export OTA_PW; \
	$(FIRMWARE_ESPHOME) -s fw_version "$$FW_VERSION" compile && \
	$(FIRMWARE_ESPHOME) -s fw_version "$$FW_VERSION" upload --device "$(ESP32_DEVICE)"
	@echo ""
	@echo "Waiting 60s for ESP32 reboot + ingestor reconnect + first diagnostics cycle..."
	@sleep 60
	# FW-15 (Sprint 17): sensor-health decides whether this deploy is accepted.
	# Pass → archive the new binary and update the expected-firmware pin.
	# Rollback target stays on the prior last-good until an explicit
	# firmware-promote-last-good, which has no minimum wait.
	# Fail → flash the preflight-verified rollback binary via firmware-rollback.sh.
	# The copy below is a record on this host. alert_monitor reads the pod's
	# /srv/verdify/state/expected-firmware-version, which only
	# scripts/firmware-release-job.py pin writes.
	@if VERDIFY_DB_BACKEND=$(FIRMWARE_DB_BACKEND) bash scripts/wait-for-firmware-version.sh "$$(cat firmware/artifacts/pending-fw-version.txt)" --timeout 180 && \
		VERDIFY_DB_BACKEND=$(FIRMWARE_DB_BACKEND) EXPECTED_FW_VERSION="$$(cat firmware/artifacts/pending-fw-version.txt)" $(MAKE) sensor-health SINCE='5 minutes'; then \
		FIRMWARE_DEPLOYED_AT="$$(date '+%Y-%m-%dT%H:%M:%S%z')" bash scripts/archive-firmware-artifacts.sh "$$(cat firmware/artifacts/pending-fw-version.txt)" || exit 1 ; \
		mkdir -p "$(FIRMWARE_STATE_DIR)" || exit 1 ; \
		cp firmware/artifacts/pending-fw-version.txt "$(FIRMWARE_STATE_DIR)/expected-firmware-version" || exit 1 ; \
		echo "✓ Deploy accepted. Archived build outputs + promoted expected firmware pin. Rollback target unchanged until make firmware-promote-last-good." ; \
	else \
		echo "" ; \
		echo "▓▓▓  SENSOR-HEALTH FAILED POST-OTA  —  initiating auto-rollback  ▓▓▓" ; \
		FIRMWARE_ROLLBACK_SHA256="$(FIRMWARE_ROLLBACK_SHA256)" bash scripts/firmware-rollback.sh "$(FIRMWARE_ROLLBACK_BIN)" || exit 1 ; \
		echo "" ; \
		echo "Waiting 60s for ESP32 to reboot onto rolled-back firmware..." ; \
		sleep 60 ; \
		echo "Re-running sensor-health against rolled-back firmware:" ; \
		VERDIFY_DB_BACKEND=$(FIRMWARE_DB_BACKEND) $(MAKE) sensor-health SINCE='5 minutes' ; \
		exit 1 ; \
	fi

firmware-rollback: ## Flash this host's last-good.ota.bin back onto the ESP32 (the signed path uses the flasher Job instead)
	bash scripts/firmware-rollback.sh firmware/artifacts/last-good.ota.bin

sensor-health: ## Run sensor health sweep (layer 3 of Firmware Change Protocol)
	SINCE='$(or $(SINCE),5 minutes)' EXPECTED_FW_VERSION='$(EXPECTED_FW_VERSION)' bash scripts/sensor-health-sweep.sh

greenhouse-quiet-on: ## Record a timed quiet mode for a recording; it changes no setpoint (QUIET_MINUTES=30)
	$(PYTHON) scripts/greenhouse-quiet-mode.py enable --minutes $(QUIET_MINUTES)

greenhouse-quiet-off: ## End the recorded quiet mode now; there is nothing to restore
	$(PYTHON) scripts/greenhouse-quiet-mode.py disable

greenhouse-quiet-status: ## Show recording quiet-mode status
	$(PYTHON) scripts/greenhouse-quiet-mode.py status

# ── Planner (event-driven via Iris agent) ────────────────────────────

planner-dry: ## Render the daily review's prompt from a fixture (no DB, no API call) and check its invariants
	@$(PYTHON) scripts/planner-dry.py

# ── Hermes ─────────────────────────────────────────────────────────

hermes-restart: ## Recreate Hermes after config changes
	kubectl -n verdify-prod rollout restart deployment/verdify-hermes-iris

hermes-smoke: ## Check the local Hermes gateway health endpoint
	curl -fsS http://127.0.0.1:8642/health

# ── Stack ───────────────────────────────────────────────────────────
# The VM-era `docker compose` lifecycle targets (up/down/ps/logs) were removed
# with the docker-compose.yml stack on the k3s single-env migration. Use
# `kubectl -n verdify-prod ...` / ArgoCD for the live stack.

# ── Database ────────────────────────────────────────────────────────

db-shell: ## Open a read-only psql shell (k3s prod verdify-db); scripts/verdify-db.sh prod --write may write
	scripts/verdify-db.sh prod

db-dump: ## Validate and copy the renewed campaign schema into the migrate image inputs
	@PYTHONPATH=tests $(PYTHON) -c 'import campaign_schema as c; c.schema_script()'
	cp tests/fixtures/campaign-schema.sql db/schema.sql

db-scorecard: ## Show today's planner scorecard
	@. scripts/lib/psql-verdify.sh; verdify_psql -c "SELECT * FROM fn_planner_scorecard(CURRENT_DATE);"

# ── Cleanup ─────────────────────────────────────────────────────────

clean: ## Remove Python bytecode and pytest cache
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete 2>/dev/null || true
