-- Run only inside an explicit rollback-only transaction after exact341, as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. The five logins that
-- check themselves when they start still pass. The schemas of the lab publisher, the setpoint server and the vision job
-- hold exactly what their jobs use, and the publisher reads each of its views. Grafana's schema holds nothing that
-- goes, and Grafana reads the fertigation runs of the irrigation page, every run with its 6 and 2 planned minutes. The
-- API no longer reads v_planner_performance. No machine's note names the alias table. Every machine on the power meter
-- has its measured watts from the start of this day on and keeps the old ones for the days before. MCP reads the parts
-- of its scorecard. The planner's schema is gone, and none of the four roles that stay can log in or owns anything. Nothing is written. The last line reports the
-- result to the qualifier.
DO $logins$
DECLARE
    v_login text;
    v_check text;
    v_passed boolean;
BEGIN
    FOR v_login, v_check IN SELECT l, c FROM (VALUES
        ('verdify_api_runtime_login', 'public.fn_runtime_attest_ordinary_login()'),
        ('verdify_ingestor_runtime_login', 'public.fn_runtime_attest_ordinary_login()'),
        ('verdify_mcp_runtime_login', 'public.fn_mcp_runtime_attest_ordinary_login()'),
        ('verdify_dashboard_runtime_login', 'verdify_dashboard_runtime.fn_attest_login()'),
        ('verdify_matview_refresh_runtime_login', 'verdify_matview_refresh_runtime.fn_attest_login()')) AS checks(l, c)
    LOOP
        EXECUTE format('SET LOCAL SESSION AUTHORIZATION %I', v_login);
        EXECUTE 'SELECT ' || v_check INTO v_passed;
        IF v_passed IS NOT TRUE THEN
            RAISE EXCEPTION '341: % fails its start-up check', v_login;
        END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

DO $left$
DECLARE
    v_found text[];
BEGIN
    SELECT array_agg(name ORDER BY name COLLATE "C") INTO v_found
      FROM (SELECT oid::regclass::text FROM pg_class WHERE relkind IN ('r', 'v', 'm') AND relnamespace::regnamespace::text
                IN ('verdify_lab_publisher_runtime', 'verdify_setpoint_server_runtime', 'verdify_vision_runtime')
            UNION ALL
            SELECT oid::regprocedure::text FROM pg_proc WHERE pronamespace::regnamespace::text
                IN ('verdify_lab_publisher_runtime', 'verdify_setpoint_server_runtime', 'verdify_vision_runtime')
           ) AS objects(name);
    IF v_found IS DISTINCT FROM ARRAY[
        'verdify_lab_publisher_runtime.climate', 'verdify_lab_publisher_runtime.crops',
        'verdify_lab_publisher_runtime.daily_summary', 'verdify_lab_publisher_runtime.equipment_state',
        'verdify_lab_publisher_runtime.fn_read_v_dli_daily()', 'verdify_lab_publisher_runtime.lab_band',
        'verdify_lab_publisher_runtime.lab_day', 'verdify_lab_publisher_runtime.lab_review_day',
        'verdify_lab_publisher_runtime.lab_tank', 'verdify_lab_publisher_runtime.lab_wall_day',
        'verdify_lab_publisher_runtime.lab_water_day', 'verdify_lab_publisher_runtime.lab_watering',
        'verdify_lab_publisher_runtime.lab_watering_run', 'verdify_lab_publisher_runtime.v_dli_daily',
        'verdify_setpoint_server_runtime.fn_insert_v_runtime_equipment_state_write()',
        'verdify_setpoint_server_runtime.v_runtime_equipment_state_write', 'verdify_vision_runtime.camera_zone_map',
        'verdify_vision_runtime.fn_insert_image_observations()', 'verdify_vision_runtime.image_observations'] THEN
        RAISE EXCEPTION '341: the three schemas hold %', v_found;
    END IF;
    SELECT array_agg(name) INTO v_found
      FROM unnest(ARRAY[
        'blinded_activation_identity', 'blinded_activation_lineage', 'blinded_experiment_events',
        'blinded_experiment_lifecycle', 'blinded_exposure_coverage', 'plan_delivery_log', 'setpoint_plan',
        'v_forecast_plan_outcome_mart', 'v_irrigation_program_daily', 'v_irrigation_schedule_current',
        'v_plan_compliance', 'v_reboot_log', 'fn_read_v_forecast_plan_outcome_mart',
        'fn_read_v_irrigation_program_daily', 'fn_read_v_irrigation_schedule_current', 'fn_read_v_plan_compliance',
        'fn_read_v_reboot_log', 'fn_read_v_water_attribution_daily']) AS gone(name)
     WHERE to_regclass('verdify_grafana_runtime.' || name) IS NOT NULL
        OR to_regproc('verdify_grafana_runtime.' || name) IS NOT NULL;
    IF v_found IS NOT NULL THEN
        RAISE EXCEPTION '341: the schema of Grafana still holds %', v_found;
    END IF;
    IF has_table_privilege('verdify_api_runtime_login', 'public.v_planner_performance', 'SELECT') THEN
        RAISE EXCEPTION '341: the API login still reads v_planner_performance';
    END IF;
    IF EXISTS (SELECT 1 FROM public.equipment WHERE notes LIKE '%equipment_aliases%') THEN
        RAISE EXCEPTION '341: the note of a machine still names equipment_aliases';
    END IF;
    IF (SELECT count(*) FROM pg_roles WHERE rolname ~ '^(agent|verdify_planner_)' AND NOT rolcanlogin) <> 4
        OR EXISTS (SELECT 1 FROM pg_shdepend d JOIN pg_roles r ON r.oid = d.refobjid
                    WHERE d.refclassid = 'pg_authid'::regclass AND r.rolname ~ '^(agent|verdify_planner_)')
        OR EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'verdify_planner_runtime') THEN
        RAISE EXCEPTION '341: the schema of the planner is left, or one of the four roles can log in, has a right or is gone';
    END IF;
END $left$;

DO $watts$
DECLARE
    v_today timestamptz := date_trunc('day', now(), 'America/Denver');
    v_found text;
BEGIN
    SELECT string_agg(e.slug || ' ' || before.nominal_value || ' to ' || after.nominal_value || ' ' || e.watts, ', '
                      ORDER BY e.slug COLLATE "C")
      INTO v_found
      FROM public.equipment e
      JOIN public.resource_coefficients after ON after.equipment_id = e.id AND after.resource_kind = 'electric_watts'
       AND after.valid_from = v_today AND after.valid_to IS NULL AND after.is_model_default
      JOIN public.resource_coefficients before ON before.equipment_id = e.id AND before.resource_kind = 'electric_watts'
       AND before.valid_from < v_today AND before.valid_to = v_today AND NOT before.is_model_default;
    IF v_found IS DISTINCT FROM 'fan1 113 to 94 94, fan2 113 to 94 94, fog 468 to 771 771, heat1 1436 to 1434 1434, vent 10 to 24 24' THEN
        RAISE EXCEPTION '341: the watts go %', v_found;
    END IF;
    IF EXISTS (SELECT 1 FROM public.resource_coefficients WHERE valid_to IS NULL
                GROUP BY equipment_id, resource_kind HAVING count(*) > 1) THEN
        RAISE EXCEPTION '341: a machine has two figures at the same time';
    END IF;
    IF EXISTS (SELECT 1 FROM public.sensor_registry
                WHERE notes LIKE '%migration_102%' OR notes LIKE '%OFFLINE%' OR notes LIKE '%200W%') THEN
        RAISE EXCEPTION '341: a wrong note is left in the register of sensors';
    END IF;
END $watts$;

DO $publisher$
DECLARE
    v_view text;
    v_n bigint;
BEGIN
    SET LOCAL ROLE verdify_lab_publisher_runtime_login;
    SET LOCAL search_path = verdify_lab_publisher_runtime, pg_catalog;
    FOR v_view IN SELECT relname FROM pg_class
                   WHERE relkind = 'v' AND relnamespace = 'verdify_lab_publisher_runtime'::regnamespace ORDER BY relname
    LOOP
        EXECUTE format('SELECT count(*) FROM (SELECT * FROM %I LIMIT 1) AS one', v_view) INTO v_n;
        IF v_n <> 1 THEN
            RAISE EXCEPTION '341: the publisher reads no row of %', v_view;
        END IF;
    END LOOP;
    RESET ROLE;
END $publisher$;

DO $readers$
DECLARE
    v_runs bigint;
    v_planned bigint;
BEGIN
    SET LOCAL ROLE verdify_grafana_runtime_login;
    SET LOCAL search_path = verdify_grafana_runtime, pg_catalog, public, pg_temp;
    SELECT count(*), count(*) FILTER (WHERE expected_fert_min = 6 AND expected_flush_min = 2) INTO v_runs, v_planned
      FROM v_irrigation_fertigation_runs;
    IF v_runs < 49 OR v_planned <> v_runs THEN
        RAISE EXCEPTION '341: Grafana reads % fertigation runs, % with the planned minutes', v_runs, v_planned;
    END IF;

    SET LOCAL ROLE verdify_mcp_runtime_login;
    SET LOCAL search_path = pg_catalog, public, pg_temp;
    IF NOT EXISTS (SELECT 1 FROM fn_planner_scorecard(current_date - 2) WHERE metric = 'planner_score' AND value IS NOT NULL)
    THEN
        RAISE EXCEPTION '341: MCP reads no scorecard';
    END IF;
    PERFORM fn_physical_crop_band_evidence(current_date - 2, 'vallery');
    PERFORM fn_route_only_crop_band_diagnostic(current_date - 2, 'vallery');
    PERFORM fn_fixed_panel_native_route_day_receipt(current_date - 2, 'vallery');
    RESET ROLE;
END $readers$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('start_up_checks_of_five_logins', 'three_schemas_hold_what_is_used',
                               'grafana_schema_holds_nothing_that_goes', 'api_lost_v_planner_performance',
                               'machine_notes_name_no_alias_table', 'measured_watts_from_today_on',
                               'planner_schema_gone_and_four_roles_without_login',
                               'publisher_reads_its_views', 'grafana_reads_the_fertigation_runs',
                               'mcp_reads_its_scorecard'),
    'all_passed', true)::text;
