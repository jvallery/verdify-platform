-- Checks of migration 346 on a disposable copy of production (scripts/qualify-migration-successor.py), after the
-- migration and in its transaction, which is rolled back. The five logins that check themselves when they start still
-- pass. The 19 tables, their functions, their daily job and the extension vector are gone. Grafana reads the three
-- views that were made again. The ingestor writes every column of its view of the action log, and no other login does.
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
            RAISE EXCEPTION '346: % fails its start-up check', v_login;
        END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

DO $gone$
DECLARE
    v_left text;
BEGIN
    SELECT string_agg(name, ', ') INTO v_left FROM unnest(ARRAY[
        'weather_forecast_archive', 'daily_climate_metric_revisions', 'site_content', 'playbook_content', 'utility_cost',
        'irrigation_log', 'irrigation_schedule', 'equipment_assets', 'sensors', 'switches', 'greenhouse_sensor_config',
        'pressure_groups', 'water_systems', 'control_experiments', 'control_assignments', 'effective_policy_vectors',
        'policy_exposures', 'policy_delivery_outbox', 'policy_device_snapshots', 'v_equipment_resource_catalog']) AS name
     WHERE to_regclass('public.' || name) IS NOT NULL;
    IF v_left IS NOT NULL THEN RAISE EXCEPTION '346: % is still there', v_left; END IF;
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')
        OR EXISTS (SELECT 1 FROM timescaledb_information.jobs WHERE proc_name = 'archive_weather_forecast_job')
        OR EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'public.daily_summary'::regclass
                      AND tgname IN ('daily_summary_capture_climate_revision', 'daily_summary_no_unaudited_truncate')) THEN
        RAISE EXCEPTION '346: the extension, the daily job or a trigger of daily_summary is still there';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_attribute WHERE NOT attisdropped AND (attrelid, attname) IN (
                  ('public.image_observations'::regclass, 'embedding'), ('public.activity_log'::regclass, 'experiment_id'),
                  ('public.climate_action_log'::regclass, 'policy_vector_id'),
                  ('public.v_climate_merged'::regclass, 'co2_ppm'), ('public.v_greenhouse_now'::regclass, 'co2_ppm'))) THEN
        RAISE EXCEPTION '346: a column that goes is still there';
    END IF;
END $gone$;

DO $rights$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'public.v_runtime_climate_action_log_write'::regclass AND attnum > 0
                  AND NOT has_column_privilege('verdify_ingestor_runtime_login', attrelid, attnum, 'INSERT'))
        OR has_any_column_privilege('verdify_api_runtime_login', 'public.v_runtime_climate_action_log_write', 'INSERT')
        OR has_any_column_privilege('verdify_mcp_runtime_login', 'public.v_runtime_climate_action_log_write', 'INSERT')
        OR has_table_privilege('verdify_ingestor_runtime_login', 'public.climate_action_log', 'INSERT,UPDATE,DELETE') THEN
        RAISE EXCEPTION '346: the ingestor cannot write its action log, or somebody else can';
    END IF;
END $rights$;

SET SESSION AUTHORIZATION verdify_grafana_runtime_login;
DO $grafana$
BEGIN
    PERFORM * FROM verdify_grafana_runtime.v_climate_merged ORDER BY bucket DESC LIMIT 1;
    PERFORM * FROM verdify_grafana_runtime.v_greenhouse_now;
    IF NOT FOUND THEN RAISE EXCEPTION '346: Grafana reads no row of v_greenhouse_now'; END IF;
    PERFORM * FROM verdify_grafana_runtime.climate_action_log ORDER BY ts DESC LIMIT 1;
    IF NOT FOUND THEN RAISE EXCEPTION '346: Grafana reads no row of the action log'; END IF;
END $grafana$;
RESET SESSION AUTHORIZATION;

DO $views$
DECLARE
    v_login text;
    v_view record;
BEGIN
    -- A view checks the right to call a function against the login that reads it, so only a read shows a missing one.
    FOR v_login IN SELECT rolname FROM pg_roles WHERE rolcanlogin AND rolname LIKE 'verdify%login' LOOP
        FOR v_view IN SELECT c.oid, c.oid::regclass::text AS name FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE c.relkind IN ('v', 'm') AND n.nspname NOT LIKE 'pg\_%' AND n.nspname NOT LIKE '%timescaledb%'
                         AND n.nspname <> 'information_schema' AND has_schema_privilege(v_login, n.oid, 'USAGE')
                         AND has_table_privilege(v_login, c.oid, 'SELECT')
        LOOP
            EXECUTE format('SET LOCAL SESSION AUTHORIZATION %I', v_login);
            BEGIN
                EXECUTE 'SELECT * FROM ' || v_view.name || ' LIMIT 0';
            EXCEPTION WHEN insufficient_privilege THEN
                RAISE EXCEPTION '346: % cannot read %: %', v_login, v_view.name, SQLERRM;
            END;
            EXECUTE 'RESET SESSION AUTHORIZATION';
        END LOOP;
    END LOOP;
END $views$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('five_start_up_checks', 'everything_listed_is_gone', 'action_log_rights',
                               'grafana_reads_three_views', 'every_login_reads_its_views'),
    'all_passed', true)::text;
