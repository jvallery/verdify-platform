-- Run only inside an explicit rollback-only transaction after exact329 (Grafana's water attribution facade), as the
-- superuser owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session.
-- As verdify_grafana_runtime_login with its own search_path, it runs the SQL of the five shared water panels
-- (site-climate 107; site-climate-water 4, 7, 8 and 107, with Grafana's $__timeFilter expanded over the last 24 hours
-- and 30 days) and requires each warm read to finish within 5 s; before 329 each exceeded the login's 15 s statement
-- timeout.
-- The facade still answers every one of its 17 columns for one day, and no runtime login other than Grafana may read
-- it. Nothing is written. The last line reports the result to the qualifier.
DO $panels$
DECLARE
    v_panel record;
    v_started timestamptz;
    v_seconds double precision;
    v_n bigint;
BEGIN
    SET LOCAL ROLE verdify_grafana_runtime_login;
    SET LOCAL search_path = verdify_grafana_runtime, pg_catalog, public, pg_temp;
    FOR v_panel IN
        SELECT * FROM (VALUES
            ('site-climate 107',
             'SELECT ROUND(AVG(quality_filtered_meter_gal)::numeric, 0) FROM v_water_attribution_daily'
             || ' WHERE date >= current_date - interval ''30 days'' AND date < current_date AND available_for_scoring'),
            ('site-climate-water 4',
             'SELECT ROUND(SUM(quality_filtered_meter_gal * 0.00484)::numeric, 2) FROM v_water_attribution_daily'
             || ' WHERE (date + time ''12:00'')::timestamptz BETWEEN now() - interval ''24 hours'' AND now()'
             || ' AND available_for_scoring'),
            ('site-climate-water 7',
             'SELECT SUM(quality_filtered_meter_gal) FROM v_water_attribution_daily'
             || ' WHERE (date + time ''12:00'')::timestamptz BETWEEN now() - interval ''30 days'' AND now()'
             || ' AND available_for_scoring'),
            ('site-climate-water 8',
             'SELECT ROUND(AVG(quality_filtered_meter_gal * 0.00484)::numeric, 2) FROM v_water_attribution_daily'
             || ' WHERE date >= current_date - interval ''30 days'' AND date < current_date AND available_for_scoring'),
            ('site-climate-water 107',
             'SELECT count(*) FROM (SELECT (date + time ''12:00'')::timestamptz AS "time", attributed_gal,'
             || ' ambiguous_gal, manual_or_unattributed_gal, quality_filtered_meter_gal FROM v_water_attribution_daily'
             || ' WHERE (date + time ''12:00'')::timestamptz BETWEEN now() - interval ''30 days'' AND now()'
             || ' AND available_for_scoring ORDER BY date) p')
        ) AS p(panel, sql)
    LOOP
        -- The copy starts with a cold cache; production serves these reads warm. Read once, then time the second read.
        EXECUTE v_panel.sql;
        v_started := pg_catalog.clock_timestamp();
        EXECUTE v_panel.sql;
        v_seconds := EXTRACT(epoch FROM pg_catalog.clock_timestamp() - v_started);
        RAISE NOTICE '329 % read in % s', v_panel.panel, round(v_seconds::numeric, 3);
        IF v_seconds > 5 THEN
            RAISE EXCEPTION '329 % took % s as the Grafana login', v_panel.panel, v_seconds;
        END IF;
    END LOOP;
    -- Every column, one day: the facade keeps its 268 shape.
    EXECUTE 'SELECT count(*) FROM v_water_attribution_daily WHERE date = $1'
         || ' AND (command_only_runs + ambiguous_runs + meter_attributed_runs) IS NOT NULL'
         || ' AND (climate_wetting_gal + wall_irrigation_gal + wall_fertigation_gal + unsupported_path_gal'
         || ' + conservation_error_gal) IS NOT NULL AND ledger_quality IS NOT NULL AND resource_quality IS NOT NULL'
       INTO v_n USING (now() AT TIME ZONE 'America/Denver')::date - 2;
    IF v_n <> 1 THEN
        RAISE EXCEPTION '329 the facade did not answer every column for one day';
    END IF;
    RESET ROLE;

    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles r
                WHERE r.rolcanlogin AND r.rolname ~ '^verdify_.*_login$'
                  AND r.rolname <> 'verdify_grafana_runtime_login' AND NOT r.rolsuper
                  AND pg_catalog.has_table_privilege(r.oid, 'verdify_grafana_runtime.v_water_attribution_daily',
                                                     'SELECT')) THEN
        RAISE EXCEPTION '329 a runtime login other than Grafana may read the water facade';
    END IF;
END $panels$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('grafana_water_panels_under_5s', 'water_facade_all_columns',
                               'water_facade_grafana_only'),
    'all_passed', true)::text;
