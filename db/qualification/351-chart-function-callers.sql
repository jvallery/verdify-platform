-- Run on the disposable qualification copy, inside the qualifier's rolled-back transaction.
-- Discover the invoker services from their climate grants (not a fixed login list), and the refresh facade's callers.
-- A dump's broad SELECT is a backup duty, not an invoker service; its schema dump is checked separately.
-- No sample value is printed. The nested exception rehearses the grant repair and rolls it back.
DO $callers$
DECLARE
    pass integer;
    call record;
    outcome text;
    results jsonb := '{}'::jsonb;
    baseline jsonb;
    successes integer := 0;
    attempts integer := 0;
BEGIN
    FOR pass IN 1..2 LOOP
        BEGIN
            IF pass = 1 THEN
                GRANT EXECUTE ON FUNCTION public.fn_solar_altitude(timestamptz),
                    public.fn_solar_phase(timestamptz), public.fn_solar_sunrise_hour(timestamptz),
                    public.fn_solar_sunset_hour(timestamptz) TO PUBLIC;
            END IF;
            FOR call IN
                SELECT r.rolname, f.signature, f.query
                  FROM pg_roles r CROSS JOIN (VALUES
                    ('public.fn_crop_band_value(text,text,timestamptz,text,text,text)',
                     $$SELECT public.fn_crop_band_value('house','temp_low','2099-01-15 12:00Z')$$),
                    ('public.fn_band_compliance_5m(timestamptz,timestamptz)',
                     $$SELECT * FROM public.fn_band_compliance_5m('2099-01-15 12:00Z','2099-01-15 12:05Z')$$),
                    ('public.fn_lighting_policy(timestamptz,text)',
                     $$SELECT * FROM public.fn_lighting_policy('2099-01-15 12:00Z','vallery')$$),
                    ('public.fn_lighting_lux_threshold_recommendation(timestamptz,text,interval)',
                     $$SELECT * FROM public.fn_lighting_lux_threshold_recommendation('2099-01-15 12:00Z','vallery','5 minutes')$$),
                    ('public.fn_realized_solar_night_dryout(date,date,text)',
                     $$SELECT * FROM public.fn_realized_solar_night_dryout('2099-01-15','2099-01-15','vallery')$$),
                    ('verdify_matview_refresh_runtime.fn_refresh_mv_band_curve()',
                     $$SELECT verdify_matview_refresh_runtime.fn_refresh_mv_band_curve()$$),
                    ('public.fn_solar_altitude(timestamptz)',
                     $$SELECT public.fn_solar_altitude('2099-01-15 12:00Z'), public.fn_solar_phase('2099-01-15 12:00Z'), public.fn_solar_sunrise_hour('2099-01-15 12:00Z'), public.fn_solar_sunset_hour('2099-01-15 12:00Z')$$)
                  ) AS f(signature, query)
                 WHERE r.rolcanlogin AND r.rolname !~ '^pg_' AND r.rolname <> 'verdify_grafana_runtime_login'
                   AND (r.rolsuper OR
                        (has_table_privilege(r.oid, 'public.climate', 'SELECT')
                         AND NOT pg_has_role(r.oid, 'pg_read_all_data', 'USAGE')) OR
                        f.signature = 'verdify_matview_refresh_runtime.fn_refresh_mv_band_curve()')
                   AND has_function_privilege(r.oid, f.signature, 'EXECUTE')
                 ORDER BY r.rolname, f.signature
            LOOP
                BEGIN
                    EXECUTE format('SET LOCAL SESSION AUTHORIZATION %I', call.rolname);
                    EXECUTE 'SELECT md5(COALESCE(jsonb_agg(to_jsonb(q))::text, ''[]'')) FROM (' || call.query || ') q'
                        INTO outcome;
                    successes := successes + 1;
                EXCEPTION WHEN insufficient_privilege THEN
                    -- Some PUBLIC invoker functions were already unusable by this login.
                    outcome := '42501:' || SQLERRM;
                END;
                RESET SESSION AUTHORIZATION;
                results := results || jsonb_build_object(call.rolname || ':' || call.signature, outcome);
                attempts := attempts + 1;
            END LOOP;
            IF pass = 1 THEN
                baseline := results;
                RAISE SQLSTATE 'Z0351' USING MESSAGE = 'roll back the grant rehearsal';
            END IF;
        EXCEPTION WHEN SQLSTATE 'Z0351' THEN NULL;
        END;
        IF pass = 1 THEN results := '{}'::jsonb; END IF;
    END LOOP;
    IF results IS DISTINCT FROM baseline OR successes = 0 THEN
        RAISE EXCEPTION '351 caller results changed';
    END IF;
    IF has_function_privilege('verdify_grafana_runtime_login','public.fn_solar_phase(timestamptz)','EXECUTE') THEN
        RAISE EXCEPTION '351 grant rehearsal did not roll back';
    END IF;
    RAISE NOTICE 'chart caller comparison: % calls, % successes, all unchanged', attempts, successes;
END $callers$;
SELECT 'QUALIFY native_fixture ' || json_build_object('all_passed', true,
    'caller_results_unchanged', true, 'grant_repair_rolled_back', true)::text;
