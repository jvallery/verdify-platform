-- Run only inside an explicit rollback-only transaction after exact339, as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. It checks what only
-- a copy of production can show: the replaced functions kept their owner, options and rights, both runtime logins pass
-- their start-up check, the ingestor's login reads the lighting policy and its view in time, the dashboard may read how
-- far the water ledger is booked and not write it, and the target south_1 still takes its own probe. It writes nothing.
-- The last line reports the result to the qualifier.
DO $shape$
DECLARE
    wrong text;
BEGIN
    SELECT string_agg(name, '; ') INTO wrong FROM (VALUES
        ('the functions'' owner, options or rights', (
            SELECT count(*) = 3 AND bool_and(p.proowner = 'verdify'::regrole AND p.provolatile = 's' AND NOT p.prosecdef
                       AND p.prorows = CASE p.proname WHEN 'fn_lighting_minutes_policy' THEN 2 ELSE 1000 END
                       AND p.proconfig IS NOT DISTINCT FROM
                           CASE p.proname WHEN 'fn_lighting_circuit_policy' THEN NULL ELSE ARRAY['jit=off'] END
                       AND has_function_privilege('verdify_ingestor_runtime', p.oid, 'EXECUTE')
                       AND NOT EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = 0))
              FROM pg_catalog.pg_proc p
             WHERE p.pronamespace = 'public'::regnamespace
               AND p.proname IN ('fn_lighting_minutes_policy', 'fn_lighting_circuit_policy',
                                 'fn_lighting_lux_threshold_recommendation'))),
        ('the dashboard''s right', (
            SELECT has_table_privilege('verdify_dashboard_runtime', c.oid, 'SELECT')
                   AND NOT has_table_privilege('verdify_dashboard_runtime', c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
              FROM pg_catalog.pg_class c WHERE c.oid = 'public.water_meter_materializer_state'::regclass)),
        ('the controller''s line', (
            SELECT count(score_pct) = 1 FROM public.v_system_health_score WHERE component = 'controller')),
        ('the probe of south_1', (
            SELECT probe_column = 'soil_moisture_south_1' FROM public.soil_moisture_targets WHERE zone = 'south_1'))
    ) checks(name, holds) WHERE holds IS NOT TRUE;
    IF wrong IS NOT NULL THEN RAISE EXCEPTION '339 does not hold: %', wrong; END IF;
END $shape$;

SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;
SET LOCAL search_path = pg_catalog, public, pg_temp;
DO $ingestor$
DECLARE
    started timestamptz;
BEGIN
    IF fn_runtime_attest_ordinary_login() IS NOT TRUE THEN
        RAISE EXCEPTION '339: the ingestor login fails its start-up check';
    END IF;
    IF (SELECT array_agg(light_key ORDER BY light_key) FROM v_lighting_traceability_now)
        IS DISTINCT FROM ARRAY['grow', 'main'] THEN
        RAISE EXCEPTION '339: the lighting view has no line for each circuit';
    END IF;
    started := clock_timestamp();
    PERFORM * FROM fn_lighting_minutes_policy(now(), 'vallery');
    IF clock_timestamp() - started > interval '2 seconds' THEN
        RAISE EXCEPTION '339: the lighting policy took %, and 7 to 9 s before', clock_timestamp() - started;
    END IF;
END $ingestor$;
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION verdify_api_runtime_login;
SET LOCAL search_path = pg_catalog, public, pg_temp;
DO $api$
BEGIN
    IF fn_runtime_attest_ordinary_login() IS NOT TRUE THEN
        RAISE EXCEPTION '339: the API login fails its start-up check';
    END IF;
END $api$;
RESET SESSION AUTHORIZATION;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('functions_keep_owner_options_and_rights', 'dashboard_reads_the_ledger_state',
                               'controller_has_a_score', 'south_1_keeps_its_probe', 'both_logins_start',
                               'lighting_policy_under_2_s'),
    'all_passed', true)::text;
