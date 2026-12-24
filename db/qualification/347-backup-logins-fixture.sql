-- Run only inside an explicit rollback-only transaction after exact347 (two backup logins), as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. The dump's login can
-- read every table, view and sequence that pg_dump writes and can change none. The base backup's login can read no
-- relation of the product. Nothing is written. The last line reports the result to the qualifier.
DO $checks$
DECLARE
    v_n bigint;
BEGIN
    SELECT count(*) INTO v_n FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND n.nspname NOT LIKE 'pg\_%'
       AND (NOT pg_catalog.has_schema_privilege('verdify_db_dump_runtime_login', n.oid, 'USAGE')
            OR NOT CASE c.relkind
                WHEN 'S' THEN pg_catalog.has_sequence_privilege('verdify_db_dump_runtime_login', c.oid, 'SELECT')
                ELSE pg_catalog.has_table_privilege('verdify_db_dump_runtime_login', c.oid, 'SELECT') END);
    IF v_n > 0 THEN
        RAISE EXCEPTION '347 the dump''s login cannot read % relations', v_n;
    END IF;
    SELECT count(*) INTO v_n FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname NOT LIKE 'pg\_%'
       AND pg_catalog.has_table_privilege('verdify_db_dump_runtime_login', c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE');
    IF v_n > 0 OR EXISTS (SELECT 1 FROM pg_catalog.pg_class WHERE relrowsecurity) THEN
        RAISE EXCEPTION '347 the dump''s login can write % relations, or a row policy hides rows from it', v_n;
    END IF;
    SELECT count(*) INTO v_n FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND (n.nspname = 'public' OR n.nspname LIKE 'verdify\_%')
       AND pg_catalog.has_any_column_privilege('verdify_db_base_backup_runtime_login', c.oid, 'SELECT');
    IF v_n > 0 THEN
        RAISE EXCEPTION '347 the base backup''s login can read % relations of the product', v_n;
    END IF;
END $checks$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('dump_login_reads_everything', 'dump_login_writes_nothing',
                               'base_backup_login_reads_no_product_relation'),
    'all_passed', true)::text;
