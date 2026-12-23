-- Run only inside an explicit rollback-only transaction after exact337 (three database logins), as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. The exporter's new
-- login reads the four things for which its queries need pg_monitor, and it can read no table or view of the product.
-- The two other logins are off. Nothing is written. The last line reports the result to the qualifier.
DO $checks$
DECLARE
    v_n bigint;
BEGIN
    SET LOCAL ROLE verdify_db_exporter_runtime_login;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_ls_waldir())
        OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_settings WHERE name = 'data_directory')
        OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity WHERE backend_type = 'checkpointer')
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE pg_catalog.pg_database_size(oid) IS NULL) THEN
        RAISE EXCEPTION '337 the exporter''s login cannot read what the exporter reports';
    END IF;
    SELECT count(*) INTO v_n FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND (n.nspname = 'public' OR n.nspname LIKE 'verdify\_%')
       AND pg_catalog.has_any_column_privilege(c.oid, 'SELECT');
    IF v_n > 0 THEN
        RAISE EXCEPTION '337 the exporter''s login can read % tables and views of the product', v_n;
    END IF;
    RESET ROLE;

    IF (SELECT count(*) FROM pg_catalog.pg_authid
         WHERE rolname IN ('agent', 'verdify_planner_runtime_login') AND NOT rolcanlogin) <> 2
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_authid
                    WHERE rolname = 'verdify_planner_runtime_login' AND rolpassword IS NOT NULL) THEN
        RAISE EXCEPTION '337 left a login on';
    END IF;
END $checks$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('exporter_login_reads_its_metrics', 'exporter_login_reads_no_product_relation',
                               'two_logins_off'),
    'all_passed', true)::text;
