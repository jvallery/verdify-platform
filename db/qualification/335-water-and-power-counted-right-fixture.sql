-- Run only inside an explicit rollback-only transaction after exact335, as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. It checks the figures
-- that #2118, #2200, #2201 and #2202 ask for, that every stored day equals its view, that the materializer keeps its
-- owner, its settings and its closed ACL, and that both runtime logins still work through what 335 replaced. The rows it
-- writes are undone with the transaction. The last line reports the result to the qualifier.
DO $stored$
DECLARE
    wrong text;
BEGIN
    SELECT string_agg(name, '; ') INTO wrong FROM (VALUES
        ('the gallons of the twelve days', (
            SELECT array_agg(water_used_gal ORDER BY date)
                   = ARRAY[177, 575, 141, 263, 81, 38, 988, 185, 242, 219, 203, 706]::float8[]
              FROM public.daily_summary WHERE date IN (DATE '2025-08-07', '2025-08-19', '2025-09-09', '2025-09-10',
                                                       '2025-09-13', '2025-11-17', '2026-02-17', '2026-03-18',
                                                       '2026-03-19', '2026-03-20', '2026-03-21', '2026-08-10'))),
        ('a gap that was filled in later still spoils its day', (
            SELECT count(*) = 2 FROM public.v_water_attribution_daily
             WHERE date IN (DATE '2026-07-24', '2026-07-26') AND NOT available_for_scoring)),
        ('no blank price before 17 October', NOT EXISTS (
            SELECT 1 FROM public.daily_summary WHERE date < DATE '2026-10-17' AND kwh_estimated > 0 AND cost_electric IS NULL)),
        ('14 November is whole', (
            SELECT r.water_complete AND r.water_gal = 165 AND s.cost_water IS NOT NULL
              FROM public.daily_record r JOIN public.daily_summary s USING (date) WHERE r.date = DATE '2026-11-14')),
        ('house water is under 5 percent', (
            SELECT 100 * sum(house_water_gal) / sum(water_gal) < 5
              FROM public.daily_record WHERE date BETWEEN DATE '2026-11-18' AND DATE '2026-12-21')),
        ('the power of November', (
            SELECT sum(kwh_total) BETWEEN 845 AND 855
              FROM public.daily_summary WHERE date BETWEEN DATE '2026-11-01' AND DATE '2026-11-30')),
        ('the meter covers its first full day', (
            SELECT meter_coverage_pct >= 97 FROM public.daily_record WHERE date = DATE '2026-10-21')),
        ('every daily record equals the water view', NOT EXISTS (
            SELECT 1 FROM public.daily_record r JOIN public.v_water_attribution_daily w USING (date, greenhouse_id)
             WHERE (r.water_gal, r.wetting_gal, r.planning_water_gal, r.house_water_gal, r.water_complete)
                   IS DISTINCT FROM (w.quality_filtered_meter_gal, w.climate_wetting_gal, w.planning_water_gal,
                                     w.house_water_gal, w.available_for_scoring))),
        ('every daily record equals the energy view', NOT EXISTS (
            SELECT 1 FROM public.daily_record r JOIN public.v_energy_daily e USING (date, greenhouse_id)
             WHERE (r.kwh_metered, r.meter_coverage_pct) IS DISTINCT FROM (e.measured_kwh::float8, e.meter_coverage_pct))),
        ('no step after a gap is held within its limit', NOT EXISTS (
            SELECT 1 FROM public.water_meter_events
             WHERE event_type = 'delta' AND quality_flag <> 'ok' AND ts - prior_ts > interval '5 minutes'
               AND total_gal - prior_total_gal <= 25 * extract(epoch FROM ts - prior_ts) / 300)),
        ('no propane', NOT EXISTS (SELECT 1 FROM public.utility_cost WHERE category = 'propane'))
    ) checks(name, holds) WHERE holds IS NOT TRUE;
    IF wrong IS NOT NULL THEN RAISE EXCEPTION '335 does not hold: %', wrong; END IF;
END $stored$;

DO $shape$
DECLARE
    fn constant regprocedure := 'public.materialize_water_meter_events(text,timestamptz)'::regprocedure;
BEGIN
    IF (SELECT p.prosecdef OR p.proconfig IS NOT NULL OR pg_get_userbyid(p.proowner) <> 'verdify'
          FROM pg_catalog.pg_proc p WHERE p.oid = fn)
        OR has_function_privilege('verdify_ingestor_runtime', fn, 'EXECUTE')
        OR has_function_privilege('verdify_api_runtime', fn, 'EXECUTE') THEN
        RAISE EXCEPTION '335 changed the owner, the security, the settings or the ACL of the water materializer';
    END IF;
END $shape$;

SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;
DO $ingestor$
DECLARE
    started timestamptz;
BEGIN
    PERFORM * FROM public.fn_runtime_materialize_water_meter_events('vallery', now());
    INSERT INTO public.utility_cost (month, category, amount_usd)
    VALUES (DATE '1900-01-01', 'gas', 1), (DATE '1900-01-01', 'propane', 1);
    BEGIN
        INSERT INTO public.utility_cost (month, category, amount_usd) VALUES (DATE '1900-01-01', 'coal', 1);
        RAISE EXCEPTION '335: utility_cost takes any name';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    PERFORM * FROM public.v_energy_daily WHERE date = DATE '2026-12-20';
    started := clock_timestamp();
    PERFORM * FROM public.v_energy_daily WHERE date = DATE '2026-12-20';
    IF clock_timestamp() - started > interval '2 seconds' THEN
        RAISE EXCEPTION '335: one day of v_energy_daily took %, and 2.2 to 2.3 s before', clock_timestamp() - started;
    END IF;
END $ingestor$;
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION verdify_api_runtime_login;
DO $api$
BEGIN
    IF (SELECT count(*) FROM public.v_resource_accounting_health WHERE resource = 'energy_partial_meter') <> 1 THEN
        RAISE EXCEPTION '335: the api login reads no meter health';
    END IF;
END $api$;
RESET SESSION AUTHORIZATION;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('figures_of_the_issues', 'stored_days_equal_their_views', 'materializer_shape_and_acl_unchanged',
                               'ingestor_books_water_and_files_both_gas_names', 'one_energy_day_under_2_s', 'api_reads_meter_health'),
    'all_passed', true)::text;
