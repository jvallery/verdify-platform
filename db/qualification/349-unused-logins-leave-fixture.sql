-- Checks of migration 349 on a disposable copy of production (scripts/qualify-migration-successor.py), after the
-- migration and in its transaction, which is rolled back. The five logins that check themselves when they start still
-- pass. The four roles are gone, and the api has lost its right on v_planner_performance.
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
            RAISE EXCEPTION '349: % fails its start-up check', v_login;
        END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

DO $roles$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles
                WHERE rolname IN ('agent', 'agent_ro', 'verdify_planner_runtime', 'verdify_planner_runtime_login')) THEN
        RAISE EXCEPTION '349: one of the four roles is left';
    END IF;
    IF has_table_privilege('verdify_api_runtime_login', 'public.v_planner_performance', 'SELECT') THEN
        RAISE EXCEPTION '349: the api still reads v_planner_performance';
    END IF;
END $roles$;

DO $views$
DECLARE
    v_login text;
    v_view record;
BEGIN
    -- A view checks the right to call a function against the login that reads it, so only a read shows a missing one.
    -- The dump's login stays out: pg_dump writes the text of a view and never reads one.
    FOR v_login IN SELECT rolname FROM pg_roles WHERE rolcanlogin AND rolname LIKE 'verdify%login'
                      AND rolname <> 'verdify_db_dump_runtime_login' LOOP
        FOR v_view IN SELECT c.oid, c.oid::regclass::text AS name FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE c.relkind IN ('v', 'm') AND n.nspname NOT LIKE 'pg\_%' AND n.nspname NOT LIKE '%timescaledb%'
                         AND n.nspname <> 'information_schema' AND has_schema_privilege(v_login, n.oid, 'USAGE')
                         AND has_table_privilege(v_login, c.oid, 'SELECT')
        LOOP
            EXECUTE format('SET LOCAL SESSION AUTHORIZATION %I', v_login);
            BEGIN
                EXECUTE 'SELECT * FROM ' || v_view.name || ' LIMIT 0';
            EXCEPTION WHEN insufficient_privilege THEN
                RAISE EXCEPTION '349: % cannot read %: %', v_login, v_view.name, SQLERRM;
            END;
            EXECUTE 'RESET SESSION AUTHORIZATION';
        END LOOP;
    END LOOP;
END $views$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('five_start_up_checks', 'four_roles_gone', 'api_right_gone', 'every_login_reads_its_views'),
    'all_passed', true)::text;
