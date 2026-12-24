-- 341 (#2230): what nothing reads any more leaves the database: 172 views, 122 functions, 38 tables, the schema of the
-- former planner. Its two roles and those of the login agent stay, without a login and, for the planner, without a
-- right: they go when the owner has agreed (#2230). What goes served the former lab pages, the forecast
-- rules, the reviewer's lesson memory, the retired experiment engine, the chat commands and charts that are gone.
-- - No DROP says CASCADE, so an object that stays and depends on one that goes stops the migration. PostgreSQL does not
--   see a name in the text of a function or in a job; the block after the drops looks there.
-- - v_irrigation_fertigation_runs no longer asks the old schedule, which gave 6 and 2 minutes for every run. Its
--   columns, grants and rows stay.
-- - The figures and notes about the machines and sensors that were wrong say what the power meter shows and the owner
--   confirmed on 23 December 2026 (#2205).
-- - Six tables of the experiment engine stay for now: the start-up checks of the logins name them, every recorded
--   write reads two of them (fn_mcp_armed_assignment_context), and a dead branch of the ingestor reads three.
-- docs/runbooks/drop-archives.md records the archive of everything dropped here. All three login seals move: the lists
-- in fn_runtime_ordinary_boundary_digest() lose what is gone, and the ingestor and MCP lose their grants on it.
-- Fifteen tables that stay are locked from the second LOCK until the commit: pause the API, MCP and the operator API
-- for this file (docs/runbooks/laptop-operator.md, "Exclusive-lock windows").
-- Rollback: a later migration creates the objects again from that archive.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=340 AND filename='db/migrations/340-true-charts.sql'
            AND sha256='600e1ced1eab7c49ad4c3d963eca81f2aa43f27f189e385581e6b29549c5863d'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>340)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '341 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- A table goes only with the rows that its archive holds.
DO $rows$
DECLARE
    v_table text;
    v_archived bigint;
    v_rows bigint;
BEGIN
    FOR v_table, v_archived IN SELECT t, n FROM (VALUES
        ('consumables_log', 0), ('control_arm_resolutions', 0), ('control_experiment_arms', 0),
        ('control_transition_ledger', 0), ('crop_tasks', 7), ('daily_checklist_log', 712),
        ('daily_checklist_template', 10), ('daily_plan_archive_audit', 267), ('effective_policy_vector_components', 0),
        ('equipment_aliases', 3), ('experiment_context_snapshots', 0), ('experiment_events', 213),
        ('forecast_action_log', 143193), ('forecast_action_rules', 9), ('forecast_deviation_log', 12277),
        ('knowledge_embeddings', 8731), ('lab_results', 0), ('model_predictions', 0), ('plan_delivery_log', 3731),
        ('planner_inference_runs', 165), ('planner_lessons', 325), ('policy_delivery_attempts', 0),
        ('policy_proposal_components', 0), ('policy_proposals', 0), ('policy_template_components', 0),
        ('policy_template_edges', 0), ('policy_templates', 0), ('policy_wire_schema', 2),
        ('qualification_transition_slots', 0), ('setpoint_schedule', 144), ('slack_ai_work_items', 50),
        ('slack_alert_actions', 0), ('slack_command_audit', 2974), ('slack_confirmation_requests', 0),
        ('slack_notification_events', 89), ('slack_user_roles', 0), ('succession_plan', 0),
        ('verdify_embeddings', 5307)) AS archive(t, n)
    LOOP
        EXECUTE format('SELECT count(*) FROM public.%I', v_table) INTO v_rows;
        IF v_rows <> v_archived THEN
            RAISE EXCEPTION '341 refuses: % holds % rows, its archive %', v_table, v_rows, v_archived;
        END IF;
    END LOOP;
END $rows$;

CREATE TEMP TABLE names_before ON COMMIT DROP AS SELECT relname AS name FROM pg_class UNION SELECT proname FROM pg_proc;

DO $view$
BEGIN
    EXECUTE $ddl$CREATE OR REPLACE VIEW public.v_irrigation_fertigation_runs AS $ddl$ || replace(replace(replace(
        pg_get_viewdef('public.v_irrigation_fertigation_runs'::regclass),
        'COALESCE(s.fert_duration_min, f.expected_fert_min) AS expected_fert_min', 'f.expected_fert_min'),
        'COALESCE(s.flush_min, f.expected_flush_min) AS expected_flush_min', 'f.expected_flush_min'),
        'LEFT JOIN v_irrigation_schedule_current s ON ((s.schedule_id = f.schedule_id))', '');
    EXECUTE replace(pg_get_functiondef('public.prevent_retired_irrigation_compat_write()'::regprocedure),
        'use v_irrigation_schedule_current and ', 'use ');
END $view$;

-- The seal function loses only the text that names what goes; owner, grants and every other byte stay.
DO $edit$
DECLARE
    edit record;
    definition text := pg_get_functiondef('public.fn_runtime_ordinary_boundary_digest(text)'::regprocedure);
BEGIN
    FOR edit IN SELECT * FROM (VALUES
        ($old$        'control_experiments', 'experiment_events',
        'control_assignments', 'qualification_transition_slots',
        'control_transition_ledger', 'policy_proposals',
        'policy_proposal_components', 'effective_policy_vectors',
        'effective_policy_vector_components',
        'policy_delivery_outbox', 'policy_delivery_attempts',
        'policy_device_snapshots', 'policy_exposures',
        'policy_templates', 'experiment_context_snapshots',
$old$, $new$        'control_experiments', 'control_assignments',
        'effective_policy_vectors', 'policy_delivery_outbox',
        'policy_device_snapshots', 'policy_exposures',
$new$),
        ($old$        'v_runtime_forecast_deviation_log_write',
$old$, ''),
        ($old$        'forecast_action_rules', 'forecast_action_log',
$old$, ''),
        ($old$        'v_slack_crop_tasks_due',
$old$, ''),
        ($old$        'control_transition_ledger_ledger_id_seq',
        'experiment_events_event_id_seq',
        'forecast_action_log_id_seq',
        'policy_delivery_attempts_attempt_id_seq',
        'policy_device_snapshots_snapshot_id_seq',
        'water_meter_events_id_seq'
    ];
    v_protected_sequences text[] := ARRAY[
        'control_transition_ledger_ledger_id_seq',
        'experiment_events_event_id_seq',
        'forecast_action_log_id_seq',
        'policy_delivery_attempts_attempt_id_seq',
$old$, $new$        'policy_device_snapshots_snapshot_id_seq',
        'water_meter_events_id_seq'
    ];
    v_protected_sequences text[] := ARRAY[
$new$),
        ($old$        'public.fn_runtime_assert_protocol_v1(uuid)'::regprocedure,
        'public.fn_runtime_v1_append_event(uuid,uuid,text,text,text,jsonb)'::regprocedure,
        'public.fn_runtime_v1_close_assignment(uuid,uuid,timestamptz,integer,text)'::regprocedure,
        'public.fn_runtime_v1_delivery_fence(uuid,text,integer,text[])'::regprocedure,
        'public.fn_runtime_v1_finalize_delivery_impl(uuid,text,integer,bigint,text,boolean)'::regprocedure,
        'public.fn_experiment_transition(uuid,text,text,text)'::regprocedure,
        'public.fn_create_assignment(uuid,text,text,text,tstzrange,uuid,integer,integer,text,text,text,text,jsonb,text)'::regprocedure,
        'public.fn_claim_qualification_slot(uuid,jsonb,tstzrange,text,jsonb,text)'::regprocedure,
        'public.fn_resolve_qualification_slot(uuid,text,jsonb,text)'::regprocedure,
        'public.fn_record_qualification_event(uuid,text,jsonb,uuid,uuid,text)'::regprocedure,
        'public.fn_submit_policy_proposal(text,text,uuid,jsonb,text,jsonb,text,text,uuid,uuid,tstzrange,text,text)'::regprocedure,
        'public.fn_admit_policy_vector(uuid,text,tstzrange,text,bytea,text,text,bigint)'::regprocedure,
        'public.fn_record_device_snapshot(text,text,text,bigint,uuid,text,text,text,text,tstzrange,timestamptz)'::regprocedure,
        'public.fn_open_exposure(uuid,text,bigint,text)'::regprocedure,
        'public.fn_close_exposure(uuid,text,bigint,timestamptz,text)'::regprocedure,
        'public.fn_freeze_experiment_context(uuid,text,uuid,text,text,text,text,text,text,jsonb,uuid)'::regprocedure,
        'public.fn_bind_experiment_result(uuid,text,text,text)'::regprocedure,
        'public.fn_policy_template_is_complete(uuid)'::regprocedure,
        'public.fn_policy_wire_field_count()'::regprocedure,
$old$, ''),
        ($old$        'public.fn_band_trace(timestamptz,timestamptz,text)'::regprocedure,
        'public.fn_band_setpoint_provenance(timestamptz,text)'::regprocedure,
        'public.fn_center_band_setpoints(timestamptz)'::regprocedure,
$old$, ''),
        ($old$        'public.fn_diurnal_interp(timestamptz,double precision,double precision)'::regprocedure,
$old$, ''),
        ($old$        'public.fn_dli_proxy_lesson_invalid(text,text)'::regprocedure,
$old$, ''),
        ($old$        'public.fn_plan_transition_audit(text,interval,interval)'::regprocedure,
$old$, ''),
        ($old$        'public.fn_setpoint_at(text,timestamptz)'::regprocedure,
        'public.fn_setpoint_at(text,text,timestamptz)'::regprocedure,
$old$, ''),
        ($old$cardinality(v_internal_callees) <> 20
       OR pg_catalog.cardinality(v_invoker_helper_closure) <> 30
       OR pg_catalog.cardinality(v_protected_relations) <> 45
       OR pg_catalog.cardinality(v_protected_sequences) <> 6$old$, $new$cardinality(v_internal_callees) <> 1
       OR pg_catalog.cardinality(v_invoker_helper_closure) <> 22
       OR pg_catalog.cardinality(v_protected_relations) <> 28
       OR pg_catalog.cardinality(v_protected_sequences) <> 2$new$)
        ) AS e(old_text, new_text)
    LOOP
        IF length(definition) - length(replace(definition, edit.old_text, '')) <> length(edit.old_text) THEN
            RAISE EXCEPTION '341 does not find once: %', edit.old_text;
        END IF;
        definition := replace(definition, edit.old_text, edit.new_text);
    END LOOP;
    EXECUTE definition;
END $edit$;

-- The logins' own views and functions, then the public ones.
DROP VIEW verdify_grafana_runtime.blinded_activation_identity, verdify_grafana_runtime.blinded_activation_lineage,
    verdify_grafana_runtime.blinded_experiment_events, verdify_grafana_runtime.blinded_experiment_lifecycle,
    verdify_grafana_runtime.blinded_exposure_coverage, verdify_grafana_runtime.plan_delivery_log,
    verdify_grafana_runtime.setpoint_plan, verdify_grafana_runtime.v_forecast_plan_outcome_mart,
    verdify_grafana_runtime.v_irrigation_program_daily, verdify_grafana_runtime.v_irrigation_schedule_current,
    verdify_grafana_runtime.v_plan_compliance, verdify_grafana_runtime.v_reboot_log;
DROP VIEW verdify_lab_publisher_runtime.alert_log, verdify_lab_publisher_runtime.crop_catalog,
    verdify_lab_publisher_runtime.crop_events, verdify_lab_publisher_runtime.equipment,
    verdify_lab_publisher_runtime.forecast_deviation_log, verdify_lab_publisher_runtime.image_observations,
    verdify_lab_publisher_runtime.observations, verdify_lab_publisher_runtime.override_events,
    verdify_lab_publisher_runtime.plan_delivery_log, verdify_lab_publisher_runtime.plan_journal,
    verdify_lab_publisher_runtime.planner_lessons, verdify_lab_publisher_runtime.planner_trigger_ledger,
    verdify_lab_publisher_runtime.positions, verdify_lab_publisher_runtime.setpoint_changes,
    verdify_lab_publisher_runtime.setpoint_clamps, verdify_lab_publisher_runtime.setpoint_plan,
    verdify_lab_publisher_runtime.setpoint_snapshot, verdify_lab_publisher_runtime.shelves,
    verdify_lab_publisher_runtime.system_state, verdify_lab_publisher_runtime.v_active_plan,
    verdify_lab_publisher_runtime.v_crop_catalog_with_profiles, verdify_lab_publisher_runtime.v_crop_history,
    verdify_lab_publisher_runtime.v_equipment_relay_map, verdify_lab_publisher_runtime.v_equipment_resource_catalog,
    verdify_lab_publisher_runtime.v_forecast_plan_outcome_mart,
    verdify_lab_publisher_runtime.v_forecast_verification_contract,
    verdify_lab_publisher_runtime.v_mister_effectiveness, verdify_lab_publisher_runtime.v_position_current,
    verdify_lab_publisher_runtime.v_zone_full, verdify_lab_publisher_runtime.verdify_embeddings,
    verdify_lab_publisher_runtime.weather_forecast, verdify_lab_publisher_runtime.zones;
DROP VIEW verdify_planner_runtime.alert_log, verdify_planner_runtime.climate, verdify_planner_runtime.crops,
    verdify_planner_runtime.equipment_state, verdify_planner_runtime.plan_delivery_log,
    verdify_planner_runtime.plan_journal, verdify_planner_runtime.setpoint_clamps,
    verdify_planner_runtime.setpoint_plan, verdify_planner_runtime.setpoint_snapshot,
    verdify_planner_runtime.weather_forecast;
DROP VIEW verdify_setpoint_server_runtime.climate, verdify_setpoint_server_runtime.equipment_state,
    verdify_setpoint_server_runtime.setpoint_changes, verdify_setpoint_server_runtime.system_state,
    verdify_setpoint_server_runtime.v_active_plan;
DROP VIEW verdify_vision_runtime.climate, verdify_vision_runtime.crops, verdify_vision_runtime.observations;
DROP VIEW public.v_active_plan, public.v_alert_lifecycle_quality, public.v_band_trace_latest,
    public.v_band_trace_recent, public.v_clamp_activity_24h, public.v_climate_action_daily_scorecard,
    public.v_climate_action_effectiveness_15m, public.v_climate_action_effectiveness_5m, public.v_climate_latest,
    public.v_crop_catalog_with_profiles, public.v_crop_health_trend, public.v_crop_lifecycle_completeness,
    public.v_crop_planting_current, public.v_cycle_count_audit, public.v_daily_checklist, public.v_daily_oscillation,
    public.v_daily_oscillation_summary, public.v_daily_plan_archive_self_check, public.v_data_pipeline_health,
    public.v_data_trust_ledger, public.v_dli_forensic_history, public.v_energy_meter_health,
    public.v_equipment_alias_resolution, public.v_equipment_assets_compat, public.v_equipment_now,
    public.v_equipment_relay_map, public.v_equipment_runtime_today, public.v_estimated_dli,
    public.v_estimated_indoor_light, public.v_estimated_plant_dli, public.v_exterior_vpd, public.v_fan_balance_7d,
    public.v_forecast_accuracy_daily, public.v_forecast_accuracy_lead_buckets, public.v_forecast_action_outcomes,
    public.v_forecast_actions_recent, public.v_forecast_latest, public.v_forecast_plan_outcome_mart,
    public.v_forecast_planning_priors, public.v_forecast_verification_contract, public.v_forecast_vs_actual,
    public.v_gdd, public.v_greenhouse_id_default_audit, public.v_greenhouse_state, public.v_grower_economics_story,
    public.v_growth_observation_quality, public.v_harvest_story, public.v_heat_in_band_7d, public.v_heating_staging,
    public.v_heating_staging_summary, public.v_indoor_outdoor_correlation, public.v_instrumentation_readiness,
    public.v_irrigation_accountability, public.v_irrigation_log, public.v_irrigation_minutes_daily,
    public.v_irrigation_program_daily, public.v_irrigation_schedule_current, public.v_latest_observations,
    public.v_light_transmission, public.v_lighting_circuit_status_now, public.v_lighting_daily,
    public.v_lighting_qualified_minutes_daily, public.v_lighting_status_now, public.v_mister_fairness_7d,
    public.v_mister_zone_effectiveness, public.v_monthly_summary, public.v_nutrient_lab_status, public.v_open_alerts,
    public.v_override_activity_24h, public.v_plan_accuracy, public.v_plan_accuracy_72h, public.v_plan_accuracy_by_day,
    public.v_plan_compliance, public.v_plan_execution_intervals, public.v_plan_guardrail_scorecard,
    public.v_plan_tactical_outcome_daily, public.v_plan_transition_audit_36h, public.v_plan_window_scorecard,
    public.v_planner_inference_runs, public.v_planner_trigger_health, public.v_pressure_group_status,
    public.v_realized_solar_night_dryout, public.v_reboot_log, public.v_replay_outdoor_freshness,
    public.v_required_sensor_coverage, public.v_resource_accounting_health,
    public.v_runtime_forecast_deviation_log_write, public.v_setpoint_change_delivery,
    public.v_setpoint_delivery_latency, public.v_setpoint_effective_drift_7d, public.v_slack_crop_tasks_due,
    public.v_slack_forecast_triage, public.v_slack_guardrail_summary, public.v_slack_open_alert_threads,
    public.v_slack_public_ops_log, public.v_soil_status, public.v_state_durations, public.v_stress_hours_today,
    public.v_succession_gaps, public.v_succession_plan_readiness, public.v_succession_timeline,
    public.v_vent_mist_assist_7d, public.v_water_accountability, public.v_water_budget, public.v_water_efficiency,
    public.v_water_ledger_health, public.v_weekly_summary, public.v_zone_disease_risk, public.v_zone_full,
    public.v_zone_temp_delta;
DROP FUNCTION verdify_grafana_runtime.fn_read_v_forecast_plan_outcome_mart(),
    verdify_grafana_runtime.fn_read_v_irrigation_program_daily(),
    verdify_grafana_runtime.fn_read_v_irrigation_schedule_current(),
    verdify_grafana_runtime.fn_read_v_plan_compliance(), verdify_grafana_runtime.fn_read_v_reboot_log(),
    verdify_grafana_runtime.fn_read_v_water_attribution_daily();
DROP FUNCTION verdify_lab_publisher_runtime.fn_forecast_correction(text, numeric),
    verdify_lab_publisher_runtime.fn_read_v_active_plan(),
    verdify_lab_publisher_runtime.fn_read_v_crop_catalog_with_profiles(),
    verdify_lab_publisher_runtime.fn_read_v_crop_history(),
    verdify_lab_publisher_runtime.fn_read_v_equipment_relay_map(),
    verdify_lab_publisher_runtime.fn_read_v_equipment_resource_catalog(),
    verdify_lab_publisher_runtime.fn_read_v_forecast_plan_outcome_mart(),
    verdify_lab_publisher_runtime.fn_read_v_forecast_verification_contract(),
    verdify_lab_publisher_runtime.fn_read_v_mister_effectiveness(),
    verdify_lab_publisher_runtime.fn_read_v_position_current(), verdify_lab_publisher_runtime.fn_read_v_zone_full(),
    verdify_lab_publisher_runtime.fn_setpoint_at(text, text, timestamptz),
    verdify_lab_publisher_runtime.fn_setpoint_at(text, timestamptz);
DROP FUNCTION verdify_planner_runtime.band_series(timestamptz, timestamptz),
    verdify_planner_runtime.fn_planner_scorecard(date), verdify_planner_runtime.raise_planner_failed(uuid, text, jsonb),
    verdify_planner_runtime.resolve_planner_failed(text);
DROP FUNCTION verdify_setpoint_server_runtime.fn_band_setpoints(timestamptz),
    verdify_setpoint_server_runtime.fn_house_vpd_control_band(timestamptz),
    verdify_setpoint_server_runtime.fn_lighting_minutes_policy(timestamptz, text),
    verdify_setpoint_server_runtime.fn_read_v_active_plan(),
    verdify_setpoint_server_runtime.fn_zone_vpd_targets(timestamptz);
DROP FUNCTION verdify_vision_runtime.fn_insert_observations();
DROP FUNCTION public.compute_enthalpy(double precision, double precision, double precision),
    public.fn_admit_policy_vector(uuid, text, tstzrange, text, bytea, text, text, bigint),
    public.fn_band_deviation(timestamptz, timestamptz, text), public.fn_band_setpoint_provenance(timestamptz, text),
    public.fn_band_trace(timestamptz, timestamptz, text), public.fn_bind_experiment_result(uuid, text, text, text),
    public.fn_center_band_setpoints(timestamptz),
    public.fn_claim_qualification_slot(uuid, jsonb, tstzrange, text, jsonb, text),
    public.fn_climate_action_effectiveness(interval), public.fn_close_exposure(uuid, text, bigint, timestamptz, text),
    public.fn_create_assignment(uuid, text, text, text, tstzrange, uuid, integer, integer, text, text, text, text, jsonb, text),
    public.fn_deactivate_future_plans(), public.fn_diurnal_interp(timestamptz, double precision, double precision),
    public.fn_experiment_transition(uuid, text, text, text),
    public.fn_fixed_panel_native_day_projection(date, bigint, bigint[]), public.fn_forecast_dli(date),
    public.fn_freeze_experiment_context(uuid, text, uuid, text, text, text, text, text, text, jsonb, uuid),
    public.fn_freeze_fixed_panel_native_day(date, bigint, bigint[]), public.fn_freeze_fixed_panel_native_previous_day(),
    public.fn_get_experiment_context_snapshot(uuid, bigint), public.fn_glazing_transmission(double precision),
    public.fn_open_exposure(uuid, text, bigint, text), public.fn_period_summary(date, date),
    public.fn_plan_anchor_score(text), public.fn_plan_transition_audit(text, interval, interval),
    public.fn_policy_template_is_complete(uuid), public.fn_policy_wire_field_count(),
    public.fn_public_band_trace_v2(timestamptz, timestamptz, text),
    public.fn_record_device_snapshot(text, text, text, bigint, uuid, text, text, text, text, tstzrange, timestamptz),
    public.fn_record_experiment_result(uuid, text, text),
    public.fn_record_qualification_event(uuid, text, jsonb, uuid, uuid, text),
    public.fn_resolve_qualification_slot(uuid, text, jsonb, text), public.fn_runtime_assert_protocol_v1(uuid),
    public.fn_runtime_refresh_materialized_views(), public.fn_runtime_v1_abandon_delivery(uuid, text, integer, text),
    public.fn_runtime_v1_abandon_recovered_mismatch(uuid, text, integer, text, text, bigint, uuid, text, text, text, text),
    public.fn_runtime_v1_admit_policy_vector(uuid, text, tstzrange, text, bytea, text, text, bigint),
    public.fn_runtime_v1_append_event(uuid, uuid, text, text, text, jsonb), public.fn_runtime_v1_arm_resolutions(uuid),
    public.fn_runtime_v1_claim_qualification_slot(uuid, jsonb, tstzrange, text, jsonb, text),
    public.fn_runtime_v1_close_assignment(uuid, uuid, timestamptz, integer, text),
    public.fn_runtime_v1_close_assignment_exposure(uuid, uuid, uuid, timestamptz, text),
    public.fn_runtime_v1_close_delivery_exposure(uuid, text, integer, uuid, text, bigint, text),
    public.fn_runtime_v1_create_assignment(uuid, text, text, text, tstzrange, uuid, integer, integer, text, text, text, text, jsonb, text),
    public.fn_runtime_v1_create_experiment(uuid, text, text, text, text, text, text, text, text, text, text, text[], text[]),
    public.fn_runtime_v1_delivery_fence(uuid, text, integer, text[]),
    public.fn_runtime_v1_experiment_transition(uuid, text, text, text, text),
    public.fn_runtime_v1_fail_delivery(uuid, text, integer, text),
    public.fn_runtime_v1_finalize_assignment_boundary(uuid, uuid, text),
    public.fn_runtime_v1_finalize_delivery(uuid, text, integer, bigint, text),
    public.fn_runtime_v1_finalize_delivery_impl(uuid, text, integer, bigint, text, boolean),
    public.fn_runtime_v1_finalize_recovered_delivery(uuid, text, integer, bigint, text),
    public.fn_runtime_v1_freeze_experiment_context(uuid, text, uuid, text, text, text, text, text, text, jsonb, uuid),
    public.fn_runtime_v1_lease_delivery(uuid, text),
    public.fn_runtime_v1_put_proposal_component(uuid, text, integer, numeric, bytea, text, boolean, text),
    public.fn_runtime_v1_record_assignment_event(uuid, uuid, text, jsonb),
    public.fn_runtime_v1_record_delivery_attempt(uuid, text, integer, text, boolean, text),
    public.fn_runtime_v1_record_device_snapshot(uuid, text, integer, text, bigint, uuid, text, text, text, text),
    public.fn_runtime_v1_record_qualification_event(uuid, text, jsonb, uuid, uuid, text),
    public.fn_runtime_v1_record_unblind(uuid, text, text, text),
    public.fn_runtime_v1_renew_delivery_lease(uuid, text, integer),
    public.fn_runtime_v1_resolve_qualification_slot(uuid, text, jsonb, text),
    public.fn_runtime_v1_set_outbox_state(uuid, text, integer, text, text, text),
    public.fn_runtime_v1_set_proposal_state(uuid, text, text),
    public.fn_runtime_v1_set_vector_state(uuid, text, integer, uuid, text, text),
    public.fn_runtime_v1_submit_policy_proposal(text, text, uuid, jsonb, text, jsonb, text, text, uuid, uuid, tstzrange, text, text),
    public.fn_search_embeddings(vector, integer, text[]),
    public.fn_search_knowledge_embeddings(halfvec, integer, text[]), public.fn_setpoint_at(text, text, timestamptz),
    public.fn_setpoint_at(text, timestamptz), public.fn_similar_observations(integer, integer),
    public.fn_stress_summary(date),
    public.fn_submit_policy_proposal(text, text, uuid, jsonb, text, jsonb, text, text, uuid, uuid, tstzrange, text, text),
    public.fn_succession_gaps_by_zone(text),
    public.fn_timeline_setpoint_value(text, text, timestamptz, double precision),
    public.fn_vpd_envelope_achievable_band(double precision, double precision, double precision, double precision),
    public.fn_vpd_envelope_dewpoint_f(double precision), public.fn_vpd_envelope_es_kpa(double precision),
    public.fn_vpd_envelope_expected(double precision, double precision, double precision, double precision, double precision, double precision, double precision, double precision),
    public.fn_vpd_envelope_fit(double precision[], double precision[], double precision[], double precision[]),
    public.fn_vpd_envelope_grade(double precision, double precision, double precision),
    public.fn_vpd_envelope_is_night(double precision),
    public.fn_vpd_envelope_outdoor_dewpoint_f(double precision, double precision),
    public.fn_vpd_envelope_round(double precision, integer), public.refresh_greenhouse_state(integer, jsonb);

DROP OWNED BY verdify_planner_runtime;
DROP SCHEMA verdify_planner_runtime;
REVOKE SELECT ON public.v_planner_performance FROM verdify_api_runtime;

COMMENT ON TABLE public.irrigation_schedule IS
    'Retired compatibility table. The view lab_watering shows the programs that the controller runs.';
COMMENT ON FUNCTION public.fn_irrigation_minutes_daily(date, date) IS
    'Watering minutes by cause and slot for the local days p_from to p_to (API-IRR-10).';
COMMENT ON FUNCTION public.fn_climate_action_daily_scorecard(date) IS
    'Climate-action scorecard of one local day, with time bounds that let the scan skip chunks (#498).';
COMMENT ON COLUMN public.setpoint_plan.trigger_id IS 'The trigger of the planner run that wrote the row.';
COMMENT ON COLUMN public.setpoint_plan.planner_instance IS
    'The planner or the operator that wrote the row, such as local or opus.';
COMMENT ON COLUMN public.setpoint_plan.expires_at IS 'The row no longer counted after this time.';
COMMENT ON COLUMN public.setpoint_clamps.plan_id IS 'The plan that asked for the value.';
COMMENT ON COLUMN public.setpoint_clamps.plan_ts IS 'The time of the plan row that asked for the value.';
COMMENT ON COLUMN public.plan_journal.trigger_id IS 'The trigger that produced the plan.';
COMMENT ON COLUMN public.plan_journal.anchor_score IS 'Grade of the plan by a fixed rule, 1 to 10.';
COMMENT ON COLUMN public.plan_journal.guardrail_penalty IS
    'Penalty for broken guardrails, null where none was recorded.';
COMMENT ON TABLE public.playbook_content IS
    'Pieces of the documents in docs/planner, written by scripts/populate-site-content.py.';
COMMENT ON TABLE public.control_experiments IS
    'Experiments of the retired experiment engine. Every recorded write looks here for one that is armed.';
COMMENT ON COLUMN public.control_experiments.result_sha256 IS 'SHA-256 of the result file of this experiment.';
COMMENT ON COLUMN public.control_experiments.qualification_result_sha256 IS
    'result_sha256 of the qualification that this experiment builds on.';
COMMENT ON COLUMN public.control_experiments.aa_result_sha256 IS
    'result_sha256 of the A/A experiment that this experiment builds on.';
COMMENT ON TABLE public.control_assignments IS
    'Treatment of each interval of an experiment. Every recorded write looks here for the active one.';
COMMENT ON TABLE public.effective_policy_vectors IS 'Policies of the retired experiment engine.';
COMMENT ON TABLE public.policy_delivery_outbox IS 'Deliveries of the retired experiment engine.';
COMMENT ON TABLE public.policy_device_snapshots IS
    'Policies that the controller reported to the retired experiment engine.';
COMMENT ON TABLE public.policy_exposures IS 'Times in which a policy of the retired experiment engine was active.';

-- A dropped foreign key locks the table that it refers to. This locks a table before its parents, as an insert does.
LOCK TABLE public.treatments, public.observations, public.harvests, public.nutrient_recipes, public.crops,
    public.positions, public.alert_log, public.equipment, public.zones, public.planner_trigger_ledger,
    public.policy_delivery_outbox, public.effective_policy_vectors, public.control_assignments,
    public.control_experiments, public.greenhouses IN ACCESS EXCLUSIVE MODE;
ALTER TABLE public.planner_trigger_ledger DROP CONSTRAINT planner_trigger_ledger_plan_delivery_log_id_fkey;
ALTER TABLE public.control_assignments DROP CONSTRAINT control_assignments_slot_id_fkey;
ALTER TABLE public.effective_policy_vectors DROP CONSTRAINT effective_policy_vectors_source_proposal_id_fkey,
    DROP CONSTRAINT effective_policy_vectors_template_id_fkey;
UPDATE public.equipment e SET notes = replace(e.notes, 'resolve through equipment_aliases', 'the machine is ' || c.slug)
  FROM public.equipment_aliases a JOIN public.equipment c ON c.id = a.equipment_id
 WHERE e.greenhouse_id = a.greenhouse_id AND e.slug = a.alias_slug;
DROP TRIGGER reject_equipment_slug_alias_collision ON public.equipment;
DROP TABLE public.consumables_log, public.control_arm_resolutions, public.control_experiment_arms,
    public.control_transition_ledger, public.crop_tasks, public.daily_checklist_log, public.daily_checklist_template,
    public.daily_plan_archive_audit, public.effective_policy_vector_components, public.equipment_aliases,
    public.experiment_context_snapshots, public.experiment_events, public.forecast_action_log,
    public.forecast_action_rules, public.knowledge_embeddings, public.lab_results, public.plan_delivery_log,
    public.planner_inference_runs, public.planner_lessons, public.policy_delivery_attempts,
    public.policy_proposal_components, public.policy_proposals, public.policy_template_components,
    public.policy_template_edges, public.policy_templates, public.policy_wire_schema,
    public.qualification_transition_slots, public.setpoint_schedule, public.slack_ai_work_items,
    public.slack_alert_actions, public.slack_command_audit, public.slack_confirmation_requests,
    public.slack_notification_events, public.slack_user_roles, public.succession_plan, public.verdify_embeddings;
-- TimescaleDB drops a hypertable only in a statement of its own.
DROP TABLE public.forecast_deviation_log;
DROP TABLE public.model_predictions;
DROP FUNCTION public.fn_dli_proxy_lesson_invalid(text, text), public.fn_policy_proposal_guard(),
    public.fn_policy_template_child_immutable(), public.fn_policy_template_edge_guard(),
    public.fn_policy_template_immutable(), public.normalize_plan_delivery_terminal_state(),
    public.reject_active_equipment_alias_collision(), public.reject_equipment_slug_alias_collision();

-- #2205: the watts that the power meter shows, from 17,715 readings between October 21 and December 23, 2026, each taken
-- while no machine had switched for eight seconds. The old rows end with the day before, so past days keep their price.
WITH measured(slug, watts, low, high) AS (
    VALUES ('heat1', 1434, 1385, 1470), ('fan1', 94, 90, 98), ('fan2', 94, 90, 98), ('vent', 24, 20, 28),
        ('fog', 771, 740, 810)
), machine AS (
    UPDATE public.equipment e SET watts = m.watts, cost_per_hour_usd = round(m.watts * 0.000111, 3)
      FROM measured m WHERE e.greenhouse_id = 'vallery' AND e.slug = m.slug
    RETURNING e.id, m.watts, m.low, m.high, date_trunc('day', now(), 'America/Denver') AS today
), ended AS (
    UPDATE public.resource_coefficients c SET valid_to = machine.today, is_model_default = false
      FROM machine WHERE c.equipment_id = machine.id AND c.resource_kind = 'electric_watts' AND c.valid_to IS NULL
    RETURNING c.equipment_id
)
INSERT INTO public.resource_coefficients (equipment_id, resource_kind, unit, nominal_value, lower_bound, upper_bound,
    coefficient_source, revision, evidence_ref, valid_from, is_model_default, notes)
SELECT id, 'electric_watts', 'W', watts, low, high, 'measured', 'power_meter_2026_12_23',
    'issue:#2205, power meter 2026-10-21 to 2026-12-23', today, true,
    'Median of the readings in which every machine had been steady for 8 seconds.'
  FROM machine JOIN ended ON ended.equipment_id = machine.id;
UPDATE public.resource_coefficients c SET evidence_ref = 'issue:#2205, the owner''s list of lamps, confirmed 2026-12-23'
  FROM public.equipment e
 WHERE e.id = c.equipment_id AND e.greenhouse_id = 'vallery' AND e.slug IN ('grow_light_main', 'grow_light_grow')
   AND c.valid_to IS NULL;

-- The register of sensors says what is there.
UPDATE public.sensor_registry
   SET notes = nullif(regexp_replace(notes, '(; )?migration_102 required coverage repair', '', 'g'), '')
 WHERE notes LIKE '%migration_102 required coverage repair%';
UPDATE public.sensor_registry r SET notes = t.notes
  FROM (VALUES
    ('equipment.heat1', 'Electric heater, 1,434 W measured'),
    ('equipment.heat2', 'Lennox LF24-75A-5 gas unit heater, 75,000 BTU an hour on its label'),
    ('equipment.fan1', 'Wall fan, 94 W measured'),
    ('equipment.fan2', 'Wall fan, 94 W measured'),
    ('equipment.fog', 'AquaFog Turbo XE 2000 fogger, 771 W measured'),
    ('climate.temp_intake', NULL),
    ('climate.co2_ppm', 'Analog probe on ADC GPIO36. No value can be used: see the comment of climate.co2_ppm.'),
    ('climate.lux', 'Older analog meter on ADC GPIO35. 0 means 2,820 lx or less: see the comment of climate.lux.')
  ) AS t(sensor_id, notes)
 WHERE r.sensor_id = t.sensor_id;
UPDATE public.sensor_registry SET installed_date = '2026-11-24' WHERE sensor_id = 'climate.ppfd_umol_m2_s';
COMMENT ON COLUMN public.climate.lux IS
    'Indoor light in lx from the older analog meter. 0 means 2,820 lx or less, because its input cannot show less. Values above 0 are 2,820 lx too low from 2026-03-16 00:30 UTC until the first firmware built after 2026-12-24. Before 2026-03-16 the lowest value is 2,820.';
COMMENT ON COLUMN public.climate.co2_ppm IS
    'Carbon dioxide in ppm from an analog probe. No value can be used (#2365): until 2026-05-30 it rose and fell with the warmth of the house, and from then on a wrong formula gave about 3,100 all day. Nothing is stored since 2026-12-23.';
COMMENT ON COLUMN public.daily_summary.co2_avg IS
    'Average of climate.co2_ppm on this day. No value can be used: see there.';

DO $names$
DECLARE
    v_gone text;
    v_left text;
BEGIN
    SELECT string_agg(name, '|') INTO v_gone
      FROM (TABLE names_before EXCEPT (SELECT relname FROM pg_class UNION SELECT proname FROM pg_proc)) AS gone;
    SELECT string_agg(reader, ', ') INTO v_left
      FROM (SELECT oid::regprocedure::text, prosrc FROM pg_proc
            UNION ALL
            SELECT 'job ' || job_id, proc_name FROM timescaledb_information.jobs) AS t(reader, body)
     WHERE body ~ ('\m(' || v_gone || ')\M');
    IF v_left IS NOT NULL THEN
        RAISE EXCEPTION '341 refuses: % still names what it drops', v_left;
    END IF;
END $names$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '2d81af29e3dd5d78f60b000b1243ff872f0427ca627882459b6e78236f881fea'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8dc7d607bd40b233aa13a3a3082c79c9fbdda87eebbe359829dbd06889db2832'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6'
    THEN RAISE EXCEPTION '341 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('2d81af29e3dd5d78f60b000b1243ff872f0427ca627882459b6e78236f881fea','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '341 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('8dc7d607bd40b233aa13a3a3082c79c9fbdda87eebbe359829dbd06889db2832','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '341 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '341 missing MCP receipt'; END IF;
END $successor$;
