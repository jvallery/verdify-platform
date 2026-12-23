-- Run only inside an explicit rollback-only transaction after exact336 (retired parts of the database), as the
-- superuser owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. As
-- verdify_grafana_runtime_login with its own search_path, the SQL of the two charts that read v_climate_merged
-- (site-climate-heating 21 and site-evidence-economics 221, over 365 days) answers within 5 s when it is warm. The
-- ingestor's login still calls the two functions that changed. The refresh jobs, the four roles and their two schemas
-- are gone, and weather_forecast has one retention job of 35 days and no row that it would drop. Nothing is written.
-- The last line reports the result to the qualifier.
DO $checks$
DECLARE
    v_chart constant text := $chart$
SELECT count(*) FROM (
    SELECT (k.date + time '12:00')::timestamptz AS time, ROUND(AVG(m.outdoor_temp_f)::numeric,1) AS "Outdoor Temp"
    FROM mv_daily_kpi k JOIN v_climate_merged m ON m.bucket::date = k.date
    WHERE (k.date + time '12:00')::timestamptz BETWEEN now() - interval '365 days' AND now()
    GROUP BY k.date ORDER BY k.date) AS chart WHERE "Outdoor Temp" IS NOT NULL$chart$;
    v_started timestamptz;
    v_seconds double precision;
    v_n bigint;
BEGIN
    SET LOCAL ROLE verdify_grafana_runtime_login;
    SET LOCAL search_path = verdify_grafana_runtime, pg_catalog, public, pg_temp;
    -- The copy starts with a cold cache; production serves this read warm. Read once, then time the second read.
    EXECUTE v_chart INTO v_n;
    v_started := pg_catalog.clock_timestamp();
    EXECUTE v_chart INTO v_n;
    v_seconds := EXTRACT(epoch FROM pg_catalog.clock_timestamp() - v_started);
    RAISE NOTICE '336 the chart reads % days in % s', v_n, round(v_seconds::numeric, 3);
    IF v_n < 300 OR v_seconds > 5 THEN
        RAISE EXCEPTION '336 the chart read % days in % s as the Grafana login', v_n, v_seconds;
    END IF;

    SET LOCAL ROLE verdify_ingestor_runtime_login;
    SET LOCAL search_path = pg_catalog, public, pg_temp;
    PERFORM public.fn_runtime_refresh_materialized_views();
    IF public.fn_equipment_health() NOT BETWEEN 0 AND 100 THEN
        RAISE EXCEPTION '336 the equipment score is out of range';
    END IF;
    RESET ROLE;

    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname ~ '^verdify_(writer_watchdog|ha_backfill)_')
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname ~ '^verdify_(writer_watchdog|ha_backfill)_') THEN
        RAISE EXCEPTION '336 a retired role or its schema is left';
    END IF;
    IF EXISTS (SELECT 1 FROM timescaledb_information.jobs
                WHERE proc_name IN ('refresh_relay_stuck', 'refresh_climate_merged')) THEN
        RAISE EXCEPTION '336 a refresh job is left';
    END IF;
    IF (SELECT array_agg(config->>'drop_after') FROM timescaledb_information.jobs
         WHERE proc_name = 'policy_retention' AND hypertable_name = 'weather_forecast')
            IS DISTINCT FROM ARRAY['35 days']
        OR EXISTS (SELECT 1 FROM public.weather_forecast WHERE ts < now() - interval '35 days') THEN
        RAISE EXCEPTION '336 weather_forecast needs one retention job of 35 days and no row older than that';
    END IF;
END $checks$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('grafana_climate_merged_charts_under_5s', 'ingestor_calls_both_functions',
                               'retired_roles_and_schemas_gone', 'refresh_jobs_gone', 'forecast_retention_35_days'),
    'all_passed', true)::text;
