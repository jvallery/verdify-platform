"""Live schema and confirmation checks."""

from conftest import db_query


class TestSchema:
    def test_override_events_table_exists(self):
        val = db_query("SELECT to_regclass('public.override_events')::text")
        assert val == "override_events", f"override_events table missing: {val!r}"

    def test_override_events_is_hypertable(self):
        val = db_query(
            "SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_name = 'override_events'"
        )
        assert int(val) == 1, "override_events is not a hypertable"

    def test_setpoint_clamps_table_exists(self):
        val = db_query("SELECT to_regclass('public.setpoint_clamps')::text")
        assert val == "setpoint_clamps", f"setpoint_clamps table missing: {val!r}"

    def test_setpoint_clamps_is_hypertable(self):
        val = db_query(
            "SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_name = 'setpoint_clamps'"
        )
        assert int(val) == 1, "setpoint_clamps is not a hypertable"

    def test_setpoint_clamps_carries_plan_transition_metadata(self):
        val = db_query(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name='setpoint_clamps' "
            "AND column_name IN ('status','plan_id','plan_ts','trigger_id','planner_instance')"
        )
        assert int(val) == 5


class TestBandFirstControlDiagnostics:
    def test_migration_094_applied(self):
        cols = db_query(
            "SELECT string_agg(column_name, ',' ORDER BY column_name) "
            "FROM information_schema.columns "
            "WHERE table_name='diagnostics' AND column_name IN ("
            "'sealed_timer_s','vpd_watch_timer_s','mist_backoff_timer_s','vent_mist_assist_active')"
        )
        assert cols == "mist_backoff_timer_s,sealed_timer_s,vent_mist_assist_active,vpd_watch_timer_s"

    def test_effective_control_diagnostics_are_persisted(self):
        cols = db_query(
            "SELECT string_agg(column_name, ',' ORDER BY column_name) "
            "FROM information_schema.columns "
            "WHERE table_name='diagnostics' AND column_name IN ("
            "'effective_heat_target_f','effective_cool_stage2_delta_f',"
            "'effective_vpd_hysteresis_kpa','effective_dehum_aggressive_kpa')"
        )
        assert (
            cols == "effective_cool_stage2_delta_f,effective_dehum_aggressive_kpa,"
            "effective_heat_target_f,effective_vpd_hysteresis_kpa"
        )


class TestSprint18Wiring:
    def test_obs3_migration_082_applied(self):
        cols = db_query(
            "SELECT string_agg(column_name, ',' ORDER BY column_name) "
            "FROM information_schema.columns "
            "WHERE table_name='diagnostics' AND column_name IN ('relief_cycle_count', 'vent_latch_timer_s')"
        )
        assert cols == "relief_cycle_count,vent_latch_timer_s", (
            f"OBS-3 migration 082 did not apply cleanly (got: {cols!r})"
        )


class TestProbeStalenessWiring:
    def test_migration_081_applied(self):
        val = db_query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='diagnostics' AND column_name='active_probe_count'"
        )
        assert val == "active_probe_count", "migration 081 did not apply — active_probe_count column missing"


class TestSetpointConfirmation:
    def test_migration_084_applied(self):
        val = db_query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='setpoint_changes' AND column_name='confirmed_at'"
        )
        assert val == "confirmed_at", "migration 084 did not apply — setpoint_changes.confirmed_at missing"

    def test_plan_journal_structured_column(self):
        val = db_query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='plan_journal' AND column_name='hypothesis_structured'"
        )
        assert val == "hypothesis_structured", (
            "migration 084 did not apply — plan_journal.hypothesis_structured missing"
        )

    def test_confirmations_happening_in_real_time(self):
        """After ingestor restart + a full cfg_snapshot cycle (~60s), recent
        setpoint_changes rows for readbackable params should be confirmed.

        During heap-pressure holds, there may be no fresh non-ESP32 pushes to
        confirm. In that case the cfg snapshot stream still needs to be live
        and there must be no recent unresolved push rows.
        """
        confirmed = int(
            db_query(
                "SELECT count(*) FROM setpoint_changes "
                "WHERE confirmed_at IS NOT NULL AND ts > now() - interval '30 minutes'"
            )
            or "0"
        )
        snapshot_recent = int(
            db_query(
                "SELECT count(*) FROM system_state WHERE entity='setpoint_snapshot_pass' AND ts > now() - interval '5 minutes'"
            )
            or "0"
        )
        unresolved_recent = int(
            db_query(
                "SELECT count(*) FROM setpoint_changes "
                "WHERE source != 'esp32' "
                "AND confirmed_at IS NULL "
                "AND COALESCE(delivery_status, '') NOT IN ('deferred_heap_pressure', 'superseded') "
                "AND ts > now() - interval '30 minutes'"
            )
            or "0"
        )
        assert confirmed > 0 or (snapshot_recent > 0 and unresolved_recent == 0), (
            "No recent confirmations and cfg snapshot evidence is not clean. "
            f"confirmed={confirmed} snapshot_recent={snapshot_recent} unresolved_recent={unresolved_recent}"
        )
