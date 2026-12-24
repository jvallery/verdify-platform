"""Migration 207 (controlled policy experiment, #583) source-contract tests.

File-based like tests/test_db_solar_sql_contract.py: CI proves the migration's
structural invariants without a live database. The live-DB idempotency and
behavior fixture is db/migrations/tests/test-207-controlled-policy-experiment.sql.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION = REPO_ROOT / "db" / "migrations" / "207-controlled-policy-experiment.sql"
LEDGER_SQL = REPO_ROOT / "db" / "ledger" / "schema_migrations.sql"
BACKFILL_SQL = REPO_ROOT / "db" / "ledger" / "backfill_ledger.sql"
DOCKERFILE = REPO_ROOT / "db" / "Dockerfile.migrate"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
MIGRATE_SH = REPO_ROOT / "db" / "migrate.sh"

REQUIRED_TABLES = [
    "control_experiments",
    "control_assignments",
    "effective_policy_vectors",
    "policy_delivery_outbox",
    "policy_device_snapshots",
    "policy_exposures",
]


def _load_classifier():
    name = "check_migration_rollback_safety"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / "check_migration_rollback_safety.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _stripped_sql() -> str:
    """Migration SQL with comments/literals/dollar-bodies blanked, so
    structural assertions never match prose in header comments."""
    return _load_classifier().strip_sql_noise(MIGRATION.read_text())


def test_migration_207_exists_and_is_safe_to_wrap():
    assert MIGRATION.is_file()
    classifier = _load_classifier()
    c = classifier.classify(MIGRATION)
    assert not c.self_committing, f"207 must stay non-self-transactional (safe-to-wrap); reasons: {c.reasons}"


def test_migration_207_creates_all_required_tables_idempotently():
    sql = MIGRATION.read_text()
    for table in REQUIRED_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS public.{table} (" in sql, table
    # No non-idempotent table creation anywhere (comments stripped first).
    stripped = _stripped_sql()
    assert len(re.findall(r"CREATE TABLE\b", stripped)) == len(re.findall(r"CREATE TABLE IF NOT EXISTS\b", stripped))


def test_every_security_definer_function_pins_search_path():
    stripped = _stripped_sql()
    definer_count = len(re.findall(r"\bSECURITY DEFINER\b", stripped))
    pinned_count = len(re.findall(r"SET search_path = public, pg_temp", stripped))
    assert definer_count >= 7
    # Every SECURITY DEFINER function pins search_path (helpers may pin too).
    assert pinned_count >= definer_count


def test_outbox_idempotency_key_and_bounded_error_classes():
    sql = MIGRATION.read_text()
    assert "UNIQUE (device_id, vector_id)" in sql
    for cls in ("hash_mismatch", "schema_mismatch", "generation_conflict"):
        assert cls in sql


def test_a_device_generation_is_unique_in_a_greenhouse():
    assert "UNIQUE (greenhouse_id, device_generation)" in MIGRATION.read_text()


def test_ledger_ddl_has_runner_audit_columns_and_seven_arg_stamp():
    sql = LEDGER_SQL.read_text()
    assert "duration_ms" in sql
    assert "applied_by" in sql
    assert "DROP FUNCTION IF EXISTS stamp_migration(TEXT, TEXT, INTEGER, TEXT, TEXT);" in sql
    assert "p_duration_ms INTEGER DEFAULT NULL" in sql


def test_backfill_covers_repo_migrations_except_unapplied_with_correct_shas():
    """The audited baseline stamps every checked-in migration EXCEPT the new
    not-yet-applied ones (pre-stamping would mark them applied and the runner
    would skip them). 207 shipped with the baseline; 208 (Lane C, #584)
    follows the same convention. Shas in the generated file must match the
    actual file contents."""
    import hashlib

    unapplied = {
        "207-controlled-policy-experiment.sql",
        "208-policy-arbiter-lane-c.sql",
        "209-wire-schema-v2-field-count.sql",
        "210-iris-experiment-context.sql",  # Lane D tranche 2 (#585)
        "211-twin-asof-input.sql",  # Lane F twin live adapter (#587)
        "212-qualification-scheduler.sql",  # qualification machinery (#584/#588)
        "213-experiment-result-binding.sql",  # result-hash binding gates (#583/#588)
        "214-confirmed-component-experiment-v2.sql",  # additive v2 data contract (#583/#640)
        "215-experiment-v2-ops-observability.sql",  # blinded-safe v2 ops status (#587)
        "216-equipment-counter-source-ledger.sql",  # raw reset-epoch counter evidence (#640)
        "217-runtime-role-boundary.sql",  # exact ordinary API/ingestor credentials (#640)
        "218-planner-required-failure-history.sql",  # retry-stable required-cycle health latch
        "219-selector-context-bounded-sampling.sql",  # bounded selector source/request contract (#588)
        "220-experiment-v2-direct-randomized-launch.sql",  # Jason-authorized one-study direct path (#642)
        "221-experiment-v2-state-replay.sql",  # retry-safe exact feature-off bootstrap (#642)
        "222-experiment-v2-direct-physical-proof.sql",  # sealed attended baseline/aggressive/baseline proof
        "223-experiment-v2-direct-proof-work-binding.sql",  # exact active-proof trigger exception (#641)
        "224-experiment-v2-direct-launch-runtime.sql",  # exact-study selector/boundary runtime (#642)
        "225-experiment-v2-direct-proof-retry.sql",  # append-only exact-attempt emergency recovery/retry
        "226-experiment-v2-direct-proof-attempt-status.sql",  # function-only restart-safe proof status
        "227-experiment-v2-emergency-recovery-retry.sql",  # restart-stable append-only emergency recovery retry
        "228-experiment-v2-recovery-generation-guard.sql",  # require a post-failure stable writer generation
        "229-experiment-v2-recovery-failure-boundary.sql",  # bind writer generation after terminal recovery failure
        "230-experiment-v2-observation-window-bundle-join.sql",  # disambiguate executor observation read
        "231-experiment-v2-emergency-recovery-zero-exposure.sql",  # seal baseline-only recovery without exposure
        "232-experiment-v2-observation-pair-recovery-retry.sql",  # choose valid fresh pair and retry failed recovery
        "233-experiment-v2-direct-proof-zero-exposure-seal.sql",  # seal baseline-after recovery without exposure
        "234-experiment-v2-direct-proof-startup-rollover.sql",  # append-only stable-writer proof successor
        "235-experiment-v2-direct-proof-raw-reset-rollover.sql",  # seal pre-claim raw-reset recovery
        "236-experiment-v2-direct-proof-preclaim-raw-reset-rollover.sql",  # order pre-claim reset from work creation
        "237-experiment-v2-direct-proof-recovery-range-rollover.sql",  # bind rollover to current recovery range
        "238-experiment-v2-separate-day1-authorization.sql",  # separate finalization from audited day-1 approval
        "239-experiment-v2-orphaned-preclaim-recovery.sql",  # seal retained noncausal recovery without proof credit
        "240-experiment-v2-readiness-reader-grants.sql",  # bounded read surface for attended readiness
        # C0 must apply atomically with its qualified startup receipts; none of
        # these may be silently pre-stamped by the historical baseline artifact.
        "241-scorecard-binary-semantics.sql",
        "242-outdoor-forecast-verification.sql",
        "243-public-band-lineage.sql",
        "244-daily-climate-metric-revisions.sql",
        "245-observed-minute-diagnostics.sql",
        "246-observed-minute-reader.sql",
        "247-inline-climate-capture-payload.sql",
        # Resource repair is a separate, unqualified boundary transition. The
        # historical baseline must not mark it applied to bypass that delivery.
        "248-shelly-source-interval-accounting.sql",
        # A live runtime grant repair must run through the ledgered migration.
        "249-observed-minute-runtime-write-grant.sql",
        # The band provenance correction must run through the live ledger.
        "250-band-divergence-provenance.sql",
        # Source-only recovery repairs must reach the ledgered runner in order.
        "251-experiment-v2-legacy-expired-recovery-terminalization.sql",
        # Fixed-panel source history must be installed before future qualification.
        "252-fixed-panel-source-history.sql",
        "253-gate-p-sealed-recovery-target.sql",
        # The exact post-253 ordinary-login receipt advance is a live migration.
        "254-post-253-ordinary-login-attestation.sql",
        # Prospective crop-assignment lineage must run through the live ledger;
        # the historical baseline cannot pre-stamp migration 255.
        "255-fixed-panel-crop-assignment-lineage.sql",
        # End-study recovery and route-only publication are forward migrations;
        # the historical baseline must not pre-stamp their receipt advances.
        "256-experiment-v2-end-study-recovery-completion.sql",
        "257-route-only-crop-band-publication.sql",
        # Inert MCP OIDs must be created by a ledgered forward migration, not
        # by a historical baseline whose state precedes their reservation.
        "258-mcp-runtime-inert-roles.sql",
        "259-mcp-ordinary-runtime-boundary.sql",
        "260-restore-climate-action-daily-scorecard.sql",
        "261-outcome-kpi-ordinary-acl.sql",
        "262-fixed-panel-native-callback-ledger.sql",
        # Generated Timescale chunk boundary repair is a forward migration.
        "263-mcp-timescale-chunk-boundary-digest.sql",
        # Facility closure handoff remains a ledgered function replacement.
        "264-facility-safe-closure-startup-handoff.sql",
        # UUID climate ingestion must be installed by its forward ledgered hook.
        "265-idempotent-climate-source-events.sql",
        # Typed insertion-copy repair must run through its forward ledgered hook.
        "266-climate-integral-json-insertion.sql",
        # Observational UUID ingestion remains a forward ledgered installation.
        "267-idempotent-observational-source-events.sql",
        # Six least-privilege runtime duties must execute through the forward hook.
        "268-six-runtime-workload-role-boundaries.sql",
        # Lab topology projections must also execute through the forward hook.
        "269-lab-crop-zone-topology-projections.sql",
        # Facility closure projection must execute and qualify its exact successor seals.
        "270-facility-safe-ops-projection.sql",
        # Compatibility deprecation is a new forward migration, never baseline history.
        "271-legacy-band-trace-deprecation.sql",
        "272-current-climate-scorecard-snapshot.sql",
        "273-native-route-measurement-reader.sql",
        "274-qualified-physical-crop-band-publication.sql",
        # JIT configuration and successor receipts must execute through the forward hook.
        "275-lighting-minutes-policy-bounded-jit.sql",
        # Maintenance roles must execute through the forward hook, never baseline history.
        "276-ordinary-maintenance-runtime-boundaries.sql",
        # Getter replacement and its MCP receipt advance remain a forward-only successor.
        "277-realized-solar-night-readback-timeline.sql",
        # Public Grafana defaults must run forward, never be pre-stamped in baseline history.
        "278-grafana-public-saved-query-bounds.sql",
        # Authentic source-clock consumers and successor seals must run forward.
        "279-authentic-meter-source-clock-consumers.sql",
        # Desired state, the activity log and their successor seals run forward (VD-30).
        "280-desired-state-activity-log.sql",
        # Minutes-by-zone views (M4) and their receipt re-seals run forward only.
        "281-irrigation-minutes-by-zone.sql",
        # The dashboard roles' OIDs must come from the forward hook, never baseline history (VD-66).
        "282-dashboard-runtime-login.sql",
        # Irrigation tables, seeds and grants (M3) and their receipt re-seals run forward (VD-38).
        "283-irrigation-tables.sql",
        # The dashboard login's grants on existing objects (M2b) and their receipt re-seals run forward (VD-74).
        "284-dashboard-runtime-grants.sql",
        # The daily scorecard view and its dashboard grant run forward only (VD-56).
        "285-daily-scorecard-view.sql",
        # The lighting policy functions ignore manual rows; their seals run forward (VD-33).
        "286-lighting-policy-ignores-manual.sql",
        # The high_wind forecast rule stays disabled on a rebuild; the row is data, so it runs forward.
        "287-retire-high-wind-rule.sql",
        # The retired equipment.irrigation_* registry rows stay inactive on a rebuild; the rows are data.
        "288-retire-irrigation-registry-rows.sql",
        # Alert silences, their seeds and the ingestor grant's receipt re-seals run forward only.
        "289-alert-silences.sql",
        # daily_band_compliance and its refresh run forward only; the rollup is derived data.
        "290-band-compliance.sql",
        # The energy view replacement, its daily_summary backfill and the receipt re-seals run forward only.
        "291-energy-daily-load-magnitude.sql",
        # Plantings: the layout seed, the occupancy backfill and the grants' receipt re-seals run forward only.
        "293-crop-plantings.sql",
        # The Cortex planner's shadow storage, the forecast archive and its job run forward only.
        "294-cortex-planner-shadow-storage.sql",
        # The knowledge-embeddings table, its search function and the MCP receipt re-seal run forward only.
        "296-knowledge-embeddings-cortex.sql",
        # The greenhouse snapshot table, its grants and the MCP receipt re-seal run forward only.
        "301-greenhouse-brief.sql",
        # The Planner section's read views and their dashboard grant run forward only.
        "302-planner-section-reads.sql",
        # Configurable soil targets, the slot relabel and the three receipt re-seals run forward only.
        "303-soil-targets-configurable.sql",
        # The water-day view's local day end runs forward only.
        "304-water-day-local-end.sql",
        # The nightly dry-out columns, their function and the rollup's refill run forward only.
        "305-band-nightly-dryout.sql",
        # The achievable-envelope SQL mirror (pure functions) runs forward only.
        "306-vpd-envelope-sql-mirror.sql",
        # The canopy PAR column, its facade column and the ingestor INSERT grant run forward only.
        "307-climate-ppfd-column.sql",
        # The PAR DLI views, the ledger's PAR interval and the dashboard grants run forward only.
        "308-dli-canopy-ppfd.sql",
        # The one-band retirement (served-band score, planning water, retired objects and columns) runs forward only.
        "309-one-band-retirement.sql",
        # The daily record (relay starts and run time with lost OFF events repaired, utilities) runs forward only.
        "310-daily-record.sql",
        # One compliance definition: the August backfill and the capacity minutes run forward only.
        "311-one-compliance-definition.sql",
        # The operator API's metric reads (two grants and the energy projection) run forward only.
        "312-operator-metrics-reads.sql",
        # The daily review table and its grants run forward only.
        "313-planner-review.sql",
        # The controller health columns and the gap-replay ledger run forward only.
        "314-controller-health-and-gap-ledger.sql",
        # The replay-aware gap readers, the relay counter check and three health columns run forward only.
        "315-replayed-gaps-counter-check-and-health.sql",
        # The first drops (experiment v2, policy twin, planner pack) run forward only; the tables are archived first.
        "316-experiment-v2-and-shadow-drops.sql",
        # The served-band readers, the relay record definitions and the counter check run forward only.
        "317-served-band-readers-and-relay-record.sql",
        # The plan-cycle lessons' retirement runs forward only (each row is recoverable by its id).
        "318-retire-plan-cycle-lessons.sql",
        # The divergence view's mode read and the receipt re-seals run forward only.
        "319-band-divergence-mode-ignores-partial-rows.sql",
        # The three dashboard projections and their dashboard grant run forward only.
        "320-dashboard-projections.sql",
        # The ingestor grants, the replayed-gap mark and the water ledger fixes run forward only.
        "321-ingestor-gap-and-compliance-reads-water-reset-delta.sql",
        "322-sen0604-wall-soil-telemetry.sql",
        # The TimescaleDB update runs forward only (its rollback is the pre-step backup pair).
        "323-timescaledb-2-29-2.sql",
        # The frozen-row grade and its regrade run forward only.
        "324-frozen-climate-rows-not-graded.sql",
        # The bloom sparse-index grants and the MCP reseal run forward only.
        "325-bloom-sparse-index-readers.sql",
        # The per-probe time in band runs forward only.
        "326-per-probe-band-compliance.sql",
        # The compressed-chunk reader grants and the Grafana forecast facade run forward only.
        "327-compressed-chunk-readers-and-forecast-facade.sql",
        # The retired runtime logins lose their credentials forward only.
        "328-retired-runtime-logins-lose-their-credentials.sql",
        # Grafana's water attribution facade reads the public view directly, forward only.
        "329-grafana-water-attribution-facade.sql",
        # The climate and energy retention policies go, forward only.
        "330-keep-climate-and-energy-readings.sql",
        # Eight views for the lab site in the publisher's schema, forward only.
        "331-lab-site-views.sql",
        # The ingestor may read crop_events for the daily review, forward only.
        "334-review-reads-weekly-checks.sql",
        # Water and power rules and the stored days that follow them, forward only.
        "335-water-and-power-counted-right.sql",
        # The retired roles, views and table go, forward only.
        "336-retired-parts.sql",
        # The metrics exporter gets its own login and two logins are switched off, forward only.
        "337-database-logins.sql",
        # The public API's login keeps the rights of the routes that are left, forward only.
        "338-api-login-loses-unused-rights.sql",
        # The lighting reads and the health score take only the rows that decide, forward only.
        "339-fast-reads.sql",
        # A mark for sensors that are not trusted, the watering programs for Grafana and closed old rows, forward only.
        "340-true-charts.sql",
        # Views, functions and tables that nothing reads leave, forward only from their archive.
        "341-objects-without-a-reader.sql",
        # The ingestor's ledgers keep 35 days, forward only from their archive, and slow queries are recorded.
        "342-short-ledgers.sql",
        # TimescaleDB 2.29.3 and pgvector 0.8.7 on the image with PostgreSQL 16.16, forward only.
        "343-timescaledb-2-29-3.sql",
        # Three more rights to read for the ingestor.
        "344-stored-run-times.sql",
        # The greenhouse row without the columns of the controller connection.
        "345-controller-address-leaves-the-table.sql",
        # Tables that no program writes, forward only from their archive.
        "346-tables-without-a-writer.sql",
        # Logins of their own for the two backups.
        "347-backup-logins.sql",
        # Two views read only the days that they need.
        "348-equipment-runtime-reads-its-days.sql",
        # Four unused roles go.
        "349-unused-logins-leave.sql",
    }
    sql = BACKFILL_SQL.read_text()
    stamped = dict(
        re.findall(
            r"stamp_migration\('db/migrations/([^']+)', 'db/migrations', \d+, '([0-9a-f]{64})'",
            sql,
        )
    )
    repo_files = sorted(p.name for p in (REPO_ROOT / "db" / "migrations").glob("*.sql"))
    for name in unapplied:
        assert name in repo_files
        assert name not in stamped
    for name in repo_files:
        if name in unapplied:
            continue
        assert name in stamped, f"{name} missing from baseline backfill"
        actual = hashlib.sha256((REPO_ROOT / "db" / "migrations" / name).read_bytes()).hexdigest()
        assert stamped[name] == actual, f"stale baseline sha for {name}"
    # Duplicate-number history must be representable (031 twice, etc.).
    assert "031-setpoint-plan.sql" in stamped
    assert "031-setpoint-schedule.sql" in stamped


def test_migrate_image_carries_migrations_and_runner():
    docker = DOCKERFILE.read_text()
    assert "COPY db/migrations/ /db/migrations/" in docker
    assert "COPY db/ledger/ /db/ledger/" in docker
    assert "COPY db/apply-migrations.sh /usr/local/bin/apply-migrations.sh" in docker
    assert "check_migration_rollback_safety.py" in docker

    ignore_lines = DOCKERIGNORE.read_text().splitlines()
    ordered_reincludes = [
        "!db",
        "db/*",
        "!db/schema.sql",
        "!db/migrate.sh",
        "!db/apply-migrations.sh",
        "!db/migrations",
        "db/migrations/*",
        "!db/migrations/*.sql",
        "!db/migrations/tests",
        "db/migrations/tests/*",
        "!db/migrations/tests/test-214-confirmed-component-experiment-v2.sql",
        "!db/migrations/tests/test-216-equipment-counter-source-ledger.sql",
        "!db/migrations/tests/test-217-runtime-role-boundary.sql",
        "!db/migrations/tests/test-218-planner-required-failure-history.sql",
        "!db/migrations/tests/test-225-experiment-v2-direct-proof-retry.sql",
        "!db/migrations/tests/test-226-experiment-v2-direct-proof-attempt-status.sql",
        "!db/migrations/tests/test-227-experiment-v2-emergency-recovery-retry.sql",
        "!db/migrations/tests/test-228-experiment-v2-recovery-generation-guard.sql",
        "!db/migrations/tests/test-229-experiment-v2-recovery-failure-boundary.sql",
        "!db/migrations/tests/test-230-experiment-v2-observation-window-bundle-join.sql",
        "!db/migrations/tests/test-231-experiment-v2-emergency-recovery-zero-exposure.sql",
        "!db/migrations/tests/test-232-experiment-v2-observation-pair-recovery-retry.sql",
        "!db/migrations/tests/test-233-experiment-v2-direct-proof-zero-exposure-seal.sql",
        "!db/migrations/tests/test-234-experiment-v2-direct-proof-startup-rollover.sql",
        "!db/migrations/tests/test-235-experiment-v2-direct-proof-raw-reset-rollover.sql",
        "!db/migrations/tests/test-236-experiment-v2-direct-proof-preclaim-raw-reset-rollover.sql",
        "!db/migrations/tests/test-237-experiment-v2-direct-proof-recovery-range-rollover.sql",
        "!db/migrations/tests/test-239-experiment-v2-orphaned-preclaim-recovery.sql",
        "!db/ledger",
        "db/ledger/*",
        "!db/ledger/*.sql",
    ]
    indexes = [ignore_lines.index(line) for line in ordered_reincludes]
    assert indexes == sorted(indexes), "Kaniko re-include rules must stay ordered"

    # The production migrate image remains free of the broad SQL fixture tree.
    # Only the eighteen bounded vertical/predecessor fixtures retained by the
    # one-release restore rehearsal are admitted into /db/migrations/tests.
    test_fixture_reincludes = [line for line in ignore_lines if line.startswith("!db/migrations/tests/")]
    assert test_fixture_reincludes == [
        "!db/migrations/tests/test-214-confirmed-component-experiment-v2.sql",
        "!db/migrations/tests/test-216-equipment-counter-source-ledger.sql",
        "!db/migrations/tests/test-217-runtime-role-boundary.sql",
        "!db/migrations/tests/test-218-planner-required-failure-history.sql",
        "!db/migrations/tests/test-225-experiment-v2-direct-proof-retry.sql",
        "!db/migrations/tests/test-226-experiment-v2-direct-proof-attempt-status.sql",
        "!db/migrations/tests/test-227-experiment-v2-emergency-recovery-retry.sql",
        "!db/migrations/tests/test-228-experiment-v2-recovery-generation-guard.sql",
        "!db/migrations/tests/test-229-experiment-v2-recovery-failure-boundary.sql",
        "!db/migrations/tests/test-230-experiment-v2-observation-window-bundle-join.sql",
        "!db/migrations/tests/test-231-experiment-v2-emergency-recovery-zero-exposure.sql",
        "!db/migrations/tests/test-232-experiment-v2-observation-pair-recovery-retry.sql",
        "!db/migrations/tests/test-233-experiment-v2-direct-proof-zero-exposure-seal.sql",
        "!db/migrations/tests/test-234-experiment-v2-direct-proof-startup-rollover.sql",
        "!db/migrations/tests/test-235-experiment-v2-direct-proof-raw-reset-rollover.sql",
        "!db/migrations/tests/test-236-experiment-v2-direct-proof-preclaim-raw-reset-rollover.sql",
        "!db/migrations/tests/test-237-experiment-v2-direct-proof-recovery-range-rollover.sql",
        "!db/migrations/tests/test-239-experiment-v2-orphaned-preclaim-recovery.sql",
    ]


def test_migrate_sh_ledger_branch_is_opt_in_and_comment_fixed():
    sh = MIGRATE_SH.read_text()
    assert "VERDIFY_MIGRATE_LEDGER:-0" in sh, "ledger branch must default OFF"
    assert "apply-migrations.sh" in sh
    # The stale coverage claim is corrected (audit §8.7 / review 1.5).
    assert "snapshot through migration 156" not in sh
    assert "196" in sh
