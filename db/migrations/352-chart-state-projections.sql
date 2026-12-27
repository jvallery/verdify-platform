-- 352: chart data projection. Keep the existing types, column order and grants.
-- Restore the previous chart definitions in a forward migration if necessary.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=351 AND filename='db/migrations/351-chart-function-grants.sql'
            AND sha256='819314be5da218f5851affb9663358af9e417dce65c479fc5e434f02e0a9a000'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>351)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '88bcdc7576d983eac531029deea2cddfedfc84795ceb3f583c798b20eba6bb4b'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '90d5b484a9f2ff8e9eb852ecaf9ec0693db225773ae38676216b8db0240e1796'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '352 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- Use a fixed signal list for both current and historical state. A new signal
-- needs an explicit chart contract before it can appear here.
CREATE OR REPLACE VIEW verdify_grafana_runtime.system_state WITH (security_barrier=true) AS
SELECT ts, entity, value, greenhouse_id
FROM public.system_state
WHERE entity IN ('greenhouse_state', 'lead_fan', 'last_transition', 'mister_zone',
                 'mister_state', 'mode_reason', 'gl_light_source')
  AND value !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.equipment_state WITH (security_barrier=true) AS
SELECT ts, equipment, state, greenhouse_id
FROM public.equipment_state AS s
WHERE equipment !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.mv_equipment_runtime_daily WITH (security_barrier=true) AS
SELECT day, equipment, on_minutes, cycles, greenhouse_id, day_started_at, observed_through,
       is_complete_day, start_state_known, start_state, end_state, open_at_end,
       is_deploy_gate_eligible, quality, quality_flags, starts, cycles_under_1m, cycles_1m_to_5m,
       short_cycles_under_5m, cycles_5m_to_15m, cycles_15m_plus, open_pulses_at_cutoff,
       peak_transitions_per_hour, raw_event_rows, normalized_transition_count,
       same_timestamp_duplicate_rows, redundant_state_rows, conflicting_timestamp_count,
       starts_with_unknown_prior_state
FROM public.mv_equipment_runtime_daily AS s
WHERE equipment !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.setpoint_changes WITH (security_barrier=true) AS
SELECT ts, parameter, value, source, greenhouse_id, confirmed_at, planner_instance, trigger_id,
       delivery_status, expired_at, superseded_by_ts, zone
FROM public.setpoint_changes AS s
WHERE parameter !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.setpoint_snapshot WITH (security_barrier=true) AS
SELECT ts, parameter, value, greenhouse_id, zone, band_role, target_value
FROM public.setpoint_snapshot AS s
WHERE parameter !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.sensor_registry WITH (security_barrier=true) AS
SELECT sensor_id, entity_id, type, zone, "position", source_table, source_column, unit,
       expected_interval_s, active, notes, created_at, description, installed_date, updated_at,
       trusted
FROM public.sensor_registry AS s
WHERE s::text !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.maintenance_log WITH (security_barrier=true) AS
SELECT id, ts, equipment, service_type, description, cost, technician, next_due, notes,
       greenhouse_id
FROM public.maintenance_log AS s
WHERE s::text !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.alert_log WITH (security_barrier=true) AS
SELECT id, ts, alert_type, severity, sensor_id, zone, message, NULL::jsonb AS details, source, disposition,
       acknowledged_at, acknowledged_by, resolved_at, resolved_by, NULL::text AS resolution, slack_ts, created_at,
       updated_at, category, metric_value, threshold_value, notes, greenhouse_id, zone_id,
       slack_channel_id, slack_message_ts, slack_thread_ts, slack_last_posted_at,
       slack_snoozed_until, slack_snoozed_by, slack_assigned_to
FROM public.alert_log AS s
WHERE concat_ws(' ', alert_type, sensor_id, message, notes) !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.plan_journal WITH (security_barrier=true) AS
SELECT plan_id, created_at, conditions_summary, hypothesis, experiment, expected_outcome,
       params_changed, actual_outcome, outcome_score, lesson_extracted, validated_at, greenhouse_id,
       hypothesis_structured, planner_instance, trigger_id, anchor_score, climate_intents,
       climate_intent_version, guardrail_penalty, valid_from, expires_at, lifecycle_status
FROM public.plan_journal AS s
WHERE s::text !~* 'occup|\mocc\M';

CREATE OR REPLACE VIEW verdify_grafana_runtime.climate_action_log WITH (security_barrier=true) AS
SELECT ts,
       greenhouse_id,
       climate_action,
       priority_axis,
       temp_low_f,
       temp_target_f,
       temp_high_f,
       vpd_low_kpa,
       vpd_target_kpa,
       vpd_high_kpa,
       temp_target_delta_f,
       vpd_target_delta_kpa,
       temp_band_error_f,
       vpd_band_error_kpa,
       CASE WHEN moisture_assist_state = 'blocked' THEN 'inactive' ELSE moisture_assist_state END AS moisture_assist_state,
       moisture_zone,
       wet_assist_allowed,
       NULL::text AS wet_assist_block_reason,
       fog_allowed,
       NULL::text AS fog_block_reason,
       CASE WHEN relay_truth IS NOT NULL THEN jsonb_build_object(
           'fan1', relay_truth->'fan1',
           'fan2', relay_truth->'fan2',
           'fog', relay_truth->'fog',
           'heat1', relay_truth->'heat1',
           'heat2', relay_truth->'heat2',
           'vent', relay_truth->'vent',
           'mister_south', relay_truth->'mister_south',
           'mister_west', relay_truth->'mister_west',
           'mister_center', relay_truth->'mister_center'
       ) END AS relay_truth,
       NULL::jsonb AS resource_cost_estimate,
       climate_intent_version,
       plan_id,
       trigger_id,
       planner_instance,
       NULL::jsonb AS sensor_status,
       NULL::text AS candidate_summary,
       NULL::jsonb AS source_system_state
FROM public.climate_action_log;

-- Both readers are callable directly as well as through their wrapper views.
CREATE OR REPLACE FUNCTION verdify_grafana_runtime.fn_read_v_setpoint_velocity()
RETURNS TABLE(hour timestamptz, parameter text, source text, writes bigint, oscillations bigint)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT hour, parameter, source, writes, oscillations
    FROM public.v_setpoint_velocity
    WHERE parameter !~* 'occup|\mocc\M'
$$;

CREATE OR REPLACE FUNCTION verdify_grafana_runtime.fn_read_v_lighting_traceability_now()
RETURNS TABLE(
    greenhouse_id text,
    ts timestamptz,
    light_key text,
    equipment text,
    target_light_minutes integer,
    start_hour integer,
    cutoff_hour integer,
    lux_on_threshold double precision,
    lux_hysteresis double precision,
    lux_off_threshold double precision,
    min_on_s integer,
    min_off_s integer,
    auto_enabled boolean,
    legacy_dli_target double precision,
    source_chain text,
    controller_contract text,
    qualified_light_minutes integer,
    natural_qualified_minutes integer,
    switch_on_minutes integer,
    overlap_minutes integer,
    remaining_light_minutes integer,
    climate_ts timestamptz,
    dli_today double precision,
    indoor_lux double precision,
    outdoor_lux double precision,
    exterior_lux double precision,
    natural_lux double precision,
    natural_qualified_now boolean,
    local_hour integer,
    in_light_window boolean,
    minutes_below_target boolean,
    lux_below_on_threshold boolean,
    lux_below_off_threshold boolean,
    exterior_lux_fresh boolean,
    exterior_lux_below_on_threshold boolean,
    exterior_lux_below_off_threshold boolean,
    occupancy_active boolean,
    actual_on boolean,
    firmware_state text,
    firmware_reason text,
    firmware_telemetry_fresh boolean,
    equipment_ts timestamptz,
    plant_supplement_demand boolean,
    occupancy_lux_demand boolean,
    expected_on boolean,
    cfg_target_light_minutes double precision,
    cfg_lux_on_threshold double precision,
    cfg_lux_hysteresis double precision,
    cfg_auto_enabled boolean,
    cfg_auto_ts timestamptz,
    desired_target_light_minutes double precision,
    desired_lux_on_threshold double precision,
    desired_lux_hysteresis double precision,
    desired_auto_enabled boolean,
    desired_auto_delivery_status text,
    desired_auto_ts timestamptz,
    firmware_decision_epoch bigint,
    firmware_decision_ts timestamptz,
    firmware_decision_fresh boolean,
    policy_matches_cfg boolean,
    dli_availability text,
    dli_unavailable_reason text,
    dli_provenance text,
    dli_validity_revision text,
    dli_valid_from timestamptz,
    dli_valid_to timestamptz
)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT greenhouse_id,
           ts,
           light_key,
           equipment,
           target_light_minutes,
           start_hour,
           cutoff_hour,
           lux_on_threshold,
           lux_hysteresis,
           lux_off_threshold,
           min_on_s,
           min_off_s,
           auto_enabled,
           legacy_dli_target,
           source_chain,
           controller_contract,
           qualified_light_minutes,
           natural_qualified_minutes,
           switch_on_minutes,
           overlap_minutes,
           remaining_light_minutes,
           climate_ts,
           dli_today,
           indoor_lux,
           outdoor_lux,
           exterior_lux,
           natural_lux,
           natural_qualified_now,
           local_hour,
           in_light_window,
           minutes_below_target,
           lux_below_on_threshold,
           lux_below_off_threshold,
           exterior_lux_fresh,
           exterior_lux_below_on_threshold,
           exterior_lux_below_off_threshold,
           NULL::boolean,
           actual_on,
           firmware_state,
           NULL::text,
           firmware_telemetry_fresh,
           equipment_ts,
           plant_supplement_demand,
           NULL::boolean,
           NULL::boolean,
           cfg_target_light_minutes,
           cfg_lux_on_threshold,
           cfg_lux_hysteresis,
           cfg_auto_enabled,
           cfg_auto_ts,
           desired_target_light_minutes,
           desired_lux_on_threshold,
           desired_lux_hysteresis,
           desired_auto_enabled,
           desired_auto_delivery_status,
           desired_auto_ts,
           firmware_decision_epoch,
           firmware_decision_ts,
           firmware_decision_fresh,
           policy_matches_cfg,
           dli_availability,
           dli_unavailable_reason,
           dli_provenance,
           dli_validity_revision,
           dli_valid_from,
           dli_valid_to
    FROM public.v_lighting_traceability_now
$$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '88bcdc7576d983eac531029deea2cddfedfc84795ceb3f583c798b20eba6bb4b'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '90d5b484a9f2ff8e9eb852ecaf9ec0693db225773ae38676216b8db0240e1796'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
    THEN RAISE EXCEPTION '352 refuses an unqualified successor'; END IF;
END $successor$;
