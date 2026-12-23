-- 339 (#2118 items D and F, #2235): the lighting reads take only the rows that decide, and the controller's score
-- needs no complete row.
-- (1) fn_lighting_minutes_policy, fn_lighting_circuit_policy and v_lighting_traceability_now looked through the whole
--     history of setpoint_changes and setpoint_snapshot for the newest value of each setting. They now read that one
--     row, and the two functions never one after p_ts. The condition on greenhouse_id is an OR, because with COALESCE
--     the planner reads every row of a setting. fn_lighting_lux_threshold_recommendation estimates a threshold from
--     30 days of light: it runs only when none was ever set.
-- (2) v_system_health_score takes each figure of the controller from the newest diagnostics row that has it: most rows
--     carry none of the three. A controller that has sent nothing for ten minutes gets a line with 0 instead of none.
-- (3) The dashboard may read how far the water meter's ledger is booked: it now decides itself which days are complete.
-- Names, arguments, columns, owner and rights stay. The api and ingestor seals hash the three functions, both views and
-- the rights to the ledger's state, so both receipts are renewed. The MCP role can read none of them: its seal stays.
-- Rollback: a later migration restores the texts and takes the right back.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=338 AND filename='db/migrations/338-api-login-loses-unused-rights.sql'
            AND sha256='3065cea12d713fdc1fa96a94a75357a8216ba80d04480f7ef7156270b65c993b'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>338)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'a4cf2c7721c544a6d1287e5e91e759c86aa229a1850db0475302c0c657368477'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8938ac1accf4d2d85f58621383f009c8fa63524f9daa406a0f3b1e2e91686950'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '339 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE OR REPLACE FUNCTION public.fn_lighting_minutes_policy(p_ts timestamptz DEFAULT now(), p_greenhouse_id text DEFAULT 'vallery')
RETURNS TABLE(greenhouse_id text, ts timestamptz, light_key text, equipment text, target_light_minutes integer,
    start_hour integer, cutoff_hour integer, lux_on_threshold double precision, lux_hysteresis double precision,
    lux_off_threshold double precision, min_on_s integer, min_off_s integer, auto_enabled boolean,
    legacy_dli_target double precision, source_chain text, controller_contract text)
LANGUAGE sql STABLE ROWS 2 SET jit = off
AS $function$
WITH base AS (
    SELECT * FROM fn_lighting_policy(p_ts, p_greenhouse_id)
),
circuits AS (
    SELECT *
    FROM (VALUES
        ('main'::text, 'grow_light_main'::text),
        ('grow'::text, 'grow_light_grow'::text)
    ) AS v(light_key, equipment)
),
latest_values AS (
    SELECT setting.parameter, COALESCE(
        (SELECT CASE WHEN e.state THEN 1.0 ELSE 0.0 END
           FROM equipment_state e
          WHERE setting.parameter = 'sw_gl_auto_mode' AND e.equipment = 'gl_auto_mode' AND e.ts <= p_ts
            AND (e.greenhouse_id = p_greenhouse_id OR e.greenhouse_id IS NULL)
          ORDER BY e.ts DESC LIMIT 1),
        (SELECT sc.value
           FROM setpoint_changes sc
          WHERE sc.parameter = setting.parameter AND sc.ts <= p_ts
            AND (sc.greenhouse_id = p_greenhouse_id OR sc.greenhouse_id IS NULL)
            AND COALESCE(sc.source, '') NOT IN ('esp32', 'manual')
            AND (sc.confirmed_at <= p_ts OR (sc.confirmed_at IS NULL AND sc.delivery_status = 'confirmed'))
            AND COALESCE(sc.delivery_status, '') NOT IN ('pending', 'superseded', 'expired', 'deferred_heap_pressure')
          ORDER BY sc.ts DESC LIMIT 1),
        (SELECT ss.value
           FROM setpoint_snapshot ss
          WHERE ss.parameter = setting.parameter AND ss.ts <= p_ts
            AND (ss.greenhouse_id = p_greenhouse_id OR ss.greenhouse_id IS NULL)
          ORDER BY ss.ts DESC LIMIT 1)) AS value
    FROM unnest(ARRAY[
        'gl_dli_target', 'gl_sunrise_hour', 'gl_sunset_hour', 'sw_gl_auto_mode',
        'gl_main_target_light_minutes', 'gl_main_dli_target', 'gl_main_sunrise_hour', 'gl_main_sunset_hour',
        'gl_main_min_on_s', 'gl_main_min_off_s', 'sw_gl_main_auto_mode',
        'gl_grow_target_light_minutes', 'gl_grow_dli_target', 'gl_grow_sunrise_hour', 'gl_grow_sunset_hour',
        'gl_grow_min_on_s', 'gl_grow_min_off_s', 'sw_gl_grow_auto_mode'
    ]) AS setting(parameter)
),
resolved AS (
    SELECT
        c.light_key,
        c.equipment,
        COALESCE(target_min.value, b.target_light_hours * 60.0)::double precision AS target_light_minutes,
        COALESCE(start_h.value, legacy_start.value, b.sunrise_hour)::integer AS start_hour,
        COALESCE(cutoff_h.value, legacy_cutoff.value, b.cutoff_hour)::integer AS cutoff_hour,
        COALESCE(min_on.value, 120.0)::integer AS min_on_s,
        COALESCE(min_off.value, 60.0)::integer AS min_off_s,
        COALESCE(auto_mode.value, legacy_auto.value, 1.0) >= 0.5 AS auto_enabled,
        COALESCE(dli.value, legacy_dli.value, b.target_dli)::double precision AS legacy_dli_target
    FROM circuits c
    CROSS JOIN base b
    LEFT JOIN latest_values legacy_dli ON legacy_dli.parameter = 'gl_dli_target'
    LEFT JOIN latest_values legacy_start ON legacy_start.parameter = 'gl_sunrise_hour'
    LEFT JOIN latest_values legacy_cutoff ON legacy_cutoff.parameter = 'gl_sunset_hour'
    LEFT JOIN latest_values legacy_auto ON legacy_auto.parameter = 'sw_gl_auto_mode'
    LEFT JOIN latest_values target_min ON target_min.parameter = 'gl_' || c.light_key || '_target_light_minutes'
    LEFT JOIN latest_values dli ON dli.parameter = 'gl_' || c.light_key || '_dli_target'
    LEFT JOIN latest_values start_h ON start_h.parameter = 'gl_' || c.light_key || '_sunrise_hour'
    LEFT JOIN latest_values cutoff_h ON cutoff_h.parameter = 'gl_' || c.light_key || '_sunset_hour'
    LEFT JOIN latest_values min_on ON min_on.parameter = 'gl_' || c.light_key || '_min_on_s'
    LEFT JOIN latest_values min_off ON min_off.parameter = 'gl_' || c.light_key || '_min_off_s'
    LEFT JOIN latest_values auto_mode ON auto_mode.parameter = 'sw_gl_' || c.light_key || '_auto_mode'
)
SELECT
    p_greenhouse_id AS greenhouse_id,
    p_ts AS ts,
    r.light_key,
    r.equipment,
    greatest(0, least(1080, round(r.target_light_minutes)::integer)) AS target_light_minutes,
    greatest(0, least(23, r.start_hour)) AS start_hour,
    greatest(0, least(23, r.cutoff_hour)) AS cutoff_hour,
    -- The lux thresholds have one source, fn_lighting_circuit_policy (176): it does not read the controller's report,
    -- so a controller that restarts with old values cannot feed them back.
    cp.lux_on_threshold,
    cp.lux_hysteresis,
    cp.lux_off_threshold,
    greatest(0, least(3600, r.min_on_s)) AS min_on_s,
    greatest(0, least(3600, r.min_off_s)) AS min_off_s,
    r.auto_enabled,
    greatest(1.0, least(50.0, r.legacy_dli_target)) AS legacy_dli_target,
    'AI-tunable lux source (fn_lighting_circuit_policy: planner/recommendation/default, device-readback excluded) -> dispatcher/API -> ESP32 per-circuit qualified-minutes state machines -> Lutron switches -> equipment_state'::text
        AS source_chain,
    'Each circuit starts counting at sunrise. A minute qualifies once when natural lux is at or above the ON threshold OR the actual switch is ON. The circuit turns ON below threshold until target_light_minutes is met, with ON+hysteresis as the OFF threshold. Lux thresholds are the single AI-tunable source (fn_lighting_circuit_policy), not the device snapshot.'::text
        AS controller_contract
FROM resolved r
JOIN fn_lighting_circuit_policy(p_ts, p_greenhouse_id) cp USING (light_key);
$function$;

DO $edit$
DECLARE
    edit record;
    definition text;
BEGIN
    FOR edit IN SELECT * FROM (VALUES
        ('public.fn_lighting_circuit_policy(timestamptz,text)'::regprocedure, $old$    SELECT DISTINCT ON (parameter)
        parameter,
        value::double precision AS value
    FROM setpoint_changes
    WHERE COALESCE(greenhouse_id, p_greenhouse_id) = p_greenhouse_id
      AND COALESCE(source, '') NOT IN ('esp32', 'manual')
    ORDER BY parameter, ts DESC
$old$, $new$    SELECT setting.parameter, newest.value
    FROM unnest(ARRAY[
        'gl_dli_target', 'gl_sunrise_hour', 'gl_sunset_hour', 'gl_lux_threshold', 'gl_lux_hysteresis',
        'sw_gl_auto_mode',
        'gl_main_dli_target', 'gl_main_sunrise_hour', 'gl_main_sunset_hour', 'gl_main_lux_threshold',
        'gl_main_lux_hysteresis', 'gl_main_min_on_s', 'gl_main_min_off_s', 'sw_gl_main_auto_mode',
        'gl_grow_dli_target', 'gl_grow_sunrise_hour', 'gl_grow_sunset_hour', 'gl_grow_lux_threshold',
        'gl_grow_lux_hysteresis', 'gl_grow_min_on_s', 'gl_grow_min_off_s', 'sw_gl_grow_auto_mode'
    ]) AS setting(parameter)
    CROSS JOIN LATERAL (
        SELECT sc.value
        FROM setpoint_changes sc
        WHERE sc.parameter = setting.parameter AND sc.ts <= p_ts
          AND (sc.greenhouse_id = p_greenhouse_id OR sc.greenhouse_id IS NULL)
          AND COALESCE(sc.source, '') NOT IN ('esp32', 'manual')
        ORDER BY sc.ts DESC
        LIMIT 1
    ) newest
$new$),
        ('public.fn_lighting_circuit_policy(timestamptz,text)', $old$            r.current_gl_lux_threshold,
            r.recommended_gl_lux_threshold,
$old$, $new$            (SELECT current_gl_lux_threshold FROM recommendation),
$new$),
        ('public.fn_lighting_circuit_policy(timestamptz,text)', $old$            r.current_gl_lux_hysteresis,
            r.recommended_gl_lux_hysteresis,
$old$, $new$            (SELECT current_gl_lux_hysteresis FROM recommendation),
$new$),
        ('public.fn_lighting_circuit_policy(timestamptz,text)', $old$    CROSS JOIN recommendation r
$old$, ''),
        ('public.fn_lighting_lux_threshold_recommendation(timestamptz,text,interval)', $old$
      AND parameter IN ('gl_main_lux_threshold',$old$, $new$
      AND ts <= p_ts
      AND parameter IN ('gl_main_lux_threshold',$new$),
        ('public.fn_lighting_lux_threshold_recommendation(timestamptz,text,interval)', $old$
      AND parameter IN ('gl_main_lux_hysteresis',$old$, $new$
      AND ts <= p_ts
      AND parameter IN ('gl_main_lux_hysteresis',$new$)
        ) AS e(function, old_text, new_text)
    LOOP
        definition := pg_get_functiondef(edit.function);
        IF length(definition) - length(replace(definition, edit.old_text, '')) <> length(edit.old_text) THEN
            RAISE EXCEPTION '339 does not find its text once in %', edit.function;
        END IF;
        EXECUTE replace(definition, edit.old_text, edit.new_text);
    END LOOP;
END $edit$;
-- A function with an option of its own is not merged into its caller, so nothing plans the 30 days of light unasked.
ALTER FUNCTION public.fn_lighting_lux_threshold_recommendation(timestamptz, text, interval) SET jit = off;

CREATE OR REPLACE VIEW public.v_lighting_traceability_now AS
WITH status AS (
    SELECT * FROM public.v_lighting_minutes_status_now
),
settings AS (
    SELECT unnest(ARRAY[
        'gl_main_target_light_minutes', 'gl_main_lux_threshold', 'gl_main_lux_hysteresis', 'sw_gl_main_auto_mode',
        'gl_grow_target_light_minutes', 'gl_grow_lux_threshold', 'gl_grow_lux_hysteresis', 'sw_gl_grow_auto_mode'
    ]) AS parameter
),
latest_desired AS (
    SELECT s.parameter, newest.*
    FROM settings s
    CROSS JOIN LATERAL (
        SELECT sc.value, sc.delivery_status, sc.ts
        FROM public.setpoint_changes sc
        WHERE sc.parameter = s.parameter
          AND (sc.greenhouse_id = 'vallery' OR sc.greenhouse_id IS NULL)
          AND COALESCE(sc.source, '') <> 'esp32'
        ORDER BY sc.ts DESC
        LIMIT 1
    ) newest
),
latest_cfg AS (
    SELECT s.parameter, newest.*
    FROM settings s
    CROSS JOIN LATERAL (
        SELECT ss.value, ss.ts
        FROM public.setpoint_snapshot ss
        WHERE ss.parameter = s.parameter AND (ss.greenhouse_id = 'vallery' OR ss.greenhouse_id IS NULL)
        ORDER BY ss.ts DESC
        LIMIT 1
    ) newest
),
latest_decision AS (
    SELECT DISTINCT ON (entity) entity, value, ts
    FROM public.system_state
    WHERE entity IN ('gl_main_decision_epoch', 'gl_grow_decision_epoch')
    ORDER BY entity, ts DESC
)
SELECT
    s.greenhouse_id, s.ts, s.light_key, s.equipment, s.target_light_minutes, s.start_hour, s.cutoff_hour,
    s.lux_on_threshold, s.lux_hysteresis, s.lux_off_threshold, s.min_on_s, s.min_off_s, s.auto_enabled,
    s.legacy_dli_target, s.source_chain, s.controller_contract, s.qualified_light_minutes,
    s.natural_qualified_minutes, s.switch_on_minutes, s.overlap_minutes, s.remaining_light_minutes, s.climate_ts,
    s.dli_today, s.indoor_lux, s.outdoor_lux, s.exterior_lux, s.natural_lux, s.natural_qualified_now, s.local_hour,
    s.in_light_window, s.minutes_below_target, s.lux_below_on_threshold, s.lux_below_off_threshold,
    s.exterior_lux_fresh, s.exterior_lux_below_on_threshold, s.exterior_lux_below_off_threshold, s.occupancy_active,
    s.actual_on, s.firmware_state, s.firmware_reason, s.firmware_telemetry_fresh, s.equipment_ts,
    s.plant_supplement_demand, s.occupancy_lux_demand, s.expected_on,
    cfg_target.value AS cfg_target_light_minutes,
    cfg_lux.value AS cfg_lux_on_threshold,
    cfg_hyst.value AS cfg_lux_hysteresis,
    cfg_auto.value >= 0.5 AS cfg_auto_enabled,
    cfg_auto.ts AS cfg_auto_ts,
    desired_target.value AS desired_target_light_minutes,
    desired_lux.value AS desired_lux_on_threshold,
    desired_hyst.value AS desired_lux_hysteresis,
    desired_auto.value >= 0.5 AS desired_auto_enabled,
    desired_auto.delivery_status AS desired_auto_delivery_status,
    desired_auto.ts AS desired_auto_ts,
    CASE
        WHEN decision.value ~ '^[0-9]+([.]0+)?$' THEN round(decision.value::numeric)::bigint
        ELSE NULL
    END AS firmware_decision_epoch,
    decision.ts AS firmware_decision_ts,
    decision.ts > now() - interval '15 minutes' AS firmware_decision_fresh,
    (
        s.auto_enabled IS NOT DISTINCT FROM (cfg_auto.value >= 0.5)
        AND s.target_light_minutes IS NOT DISTINCT FROM round(cfg_target.value)::integer
        AND COALESCE(abs(s.lux_on_threshold - cfg_lux.value) < 0.5, false)
        AND COALESCE(abs(s.lux_hysteresis - cfg_hyst.value) < 0.5, false)
    ) AS policy_matches_cfg,
    s.dli_availability, s.dli_unavailable_reason, s.dli_provenance, s.dli_validity_revision, s.dli_valid_from,
    s.dli_valid_to
FROM status s
LEFT JOIN latest_cfg cfg_target ON cfg_target.parameter = 'gl_' || s.light_key || '_target_light_minutes'
LEFT JOIN latest_cfg cfg_lux ON cfg_lux.parameter = 'gl_' || s.light_key || '_lux_threshold'
LEFT JOIN latest_cfg cfg_hyst ON cfg_hyst.parameter = 'gl_' || s.light_key || '_lux_hysteresis'
LEFT JOIN latest_cfg cfg_auto ON cfg_auto.parameter = 'sw_gl_' || s.light_key || '_auto_mode'
LEFT JOIN latest_desired desired_target ON desired_target.parameter = 'gl_' || s.light_key || '_target_light_minutes'
LEFT JOIN latest_desired desired_lux ON desired_lux.parameter = 'gl_' || s.light_key || '_lux_threshold'
LEFT JOIN latest_desired desired_hyst ON desired_hyst.parameter = 'gl_' || s.light_key || '_lux_hysteresis'
LEFT JOIN latest_desired desired_auto ON desired_auto.parameter = 'sw_gl_' || s.light_key || '_auto_mode'
LEFT JOIN latest_decision decision ON decision.entity = 'gl_' || s.light_key || '_decision_epoch';

CREATE OR REPLACE VIEW public.v_system_health_score AS
SELECT 'sensor_health'::text AS component,
       round(100.0 * count(*) FILTER (WHERE NOT is_stale) / NULLIF(count(*), 0), 1) AS score_pct,
       jsonb_build_object('total_sensors', count(*), 'healthy', count(*) FILTER (WHERE NOT is_stale),
                          'stale', count(*) FILTER (WHERE is_stale)) AS details,
       now() AS checked_at
  FROM public.v_sensor_staleness
UNION ALL
SELECT 'alert_load',
       greatest(0, round(100.0 - COALESCE(sum(CASE severity WHEN 'critical' THEN 10 WHEN 'warning' THEN 3
                                                            WHEN 'info' THEN 1 ELSE 0 END), 0), 1)),
       jsonb_build_object('open_total', count(*), 'critical', count(*) FILTER (WHERE severity = 'critical'),
                          'warning', count(*) FILTER (WHERE severity = 'warning')),
       now()
  FROM public.alert_log
 WHERE disposition = 'open'
UNION ALL
SELECT 'equipment_health', public.fn_equipment_health(), jsonb_build_object('score', public.fn_equipment_health()),
       now()
UNION ALL
SELECT 'controller',
       round((CASE WHEN d.ts IS NULL THEN 0
                   ELSE least(100, greatest(0, 40 - extract(epoch FROM now() - d.ts) / 15.0)
                                   + least(30, greatest(0, d.wifi_rssi + 80))
                                   + least(30, d.uptime_s / 120.0)) END)::numeric, 1),
       jsonb_build_object('wifi_rssi_dbm', d.wifi_rssi, 'uptime_s', d.uptime_s, 'heap_bytes', d.heap_bytes),
       now()
  FROM (SELECT max(ts) AS ts,
               (array_agg(wifi_rssi ORDER BY ts DESC) FILTER (WHERE wifi_rssi IS NOT NULL))[1] AS wifi_rssi,
               (array_agg(uptime_s ORDER BY ts DESC) FILTER (WHERE uptime_s IS NOT NULL))[1] AS uptime_s,
               (array_agg(heap_bytes ORDER BY ts DESC) FILTER (WHERE heap_bytes IS NOT NULL))[1] AS heap_bytes
          FROM public.diagnostics
         WHERE ts > now() - interval '10 minutes') d;

GRANT SELECT ON public.water_meter_materializer_state TO verdify_dashboard_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '339 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '339 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '339 missing ingestor receipt'; END IF;
END $successor$;
