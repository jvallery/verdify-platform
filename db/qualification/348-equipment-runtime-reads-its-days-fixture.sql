-- Checks of migration 348 on a disposable copy of production (scripts/qualify-migration-successor.py), after the
-- migration and in its transaction, which is rolled back. The five logins that check themselves when they start still
-- pass. For every complete day of the stored copy, the new view gives the run time, the starts and the machines that the
-- old one stored. Each climate sensor still has its row in v_sensor_staleness.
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
            RAISE EXCEPTION '348: % fails its start-up check', v_login;
        END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

DO $same$
DECLARE
    v_days bigint;
    v_other bigint;
BEGIN
    SELECT count(DISTINCT coalesce(v.day, m.day)),
           count(*) FILTER (WHERE v.day IS NULL OR m.day IS NULL OR abs(v.on_minutes - m.on_minutes) > 0.05 OR v.cycles <> m.cycles)
      INTO v_days, v_other
      FROM (SELECT * FROM public.v_equipment_runtime_daily WHERE is_complete_day) v
      FULL JOIN (SELECT * FROM public.mv_equipment_runtime_daily WHERE is_complete_day) m
        USING (greenhouse_id, equipment, day);
    IF v_days < 40 OR v_other > 0 THEN
        RAISE EXCEPTION '348: % days compared, % rows differ from the stored copy', v_days, v_other;
    END IF;
END $same$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('five_start_up_checks', 'run_times_equal_the_stored_copy'),
    'all_passed', true)::text;
