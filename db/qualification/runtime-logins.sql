-- The checks of the runtime logins. scripts/qualify-migration-successor.py runs them in every final session, after the
-- migration and inside its rolled-back transaction, as the owner. They write nothing. A failure raises, which ends the
-- session and refuses the migration.
--
-- The five logins that check themselves when they start still pass. Three of these checks compare a seal over the
-- catalog of production, so they can pass only there and on a physical copy of it.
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
            RAISE EXCEPTION '% fails its start-up check', v_login;
        END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

-- Every login reads each view that it may read. A view checks the right to call a function against the login that reads
-- it, so only a read shows a missing one. The dump's login stays out: pg_dump writes the text of a view and never reads
-- one. tests/test_dashboard_db_role_hooks.py runs this block on production's schema.
DO $views$
DECLARE
    v_login text;
    v_view record;
BEGIN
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
                RAISE EXCEPTION '% cannot read %: %', v_login, v_view.name, SQLERRM;
            END;
            EXECUTE 'RESET SESSION AUTHORIZATION';
        END LOOP;
    END LOOP;
END $views$;
