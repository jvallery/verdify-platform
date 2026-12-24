-- Checks of migration 345 on a disposable copy of production (scripts/qualify-migration-successor.py), after the
-- migration and in its transaction, which is rolled back. The five logins that check themselves when they start still
-- pass. The greenhouse row has every other column, and its table keeps its key and is no longer marked for CLUSTER.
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
            RAISE EXCEPTION '345: % fails its start-up check', v_login;
        END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

DO $row$
DECLARE
    v_columns text[];
BEGIN
    SELECT array_agg(attname::text) INTO v_columns FROM pg_attribute
     WHERE attrelid = 'public.greenhouses'::regclass AND attnum > 0 AND NOT attisdropped;
    IF v_columns && ARRAY['esp32_host', 'esp32_api_key'] OR NOT v_columns @> ARRAY['id', 'name', 'timezone'] THEN
        RAISE EXCEPTION '345: the columns of greenhouses are %', v_columns;
    END IF;
    IF (SELECT count(*) FROM public.greenhouses WHERE id = 'vallery') <> 1
        OR EXISTS (SELECT 1 FROM pg_index WHERE indrelid = 'public.greenhouses'::regclass AND (indisclustered OR NOT indisvalid))
        OR EXISTS (SELECT 1 FROM pg_constraint WHERE confrelid = 'public.greenhouses'::regclass AND NOT convalidated) THEN
        RAISE EXCEPTION '345: the row, an index or a foreign key of greenhouses is not as before';
    END IF;
END $row$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('five_start_up_checks', 'two_columns_gone', 'row_index_and_foreign_keys_whole'),
    'all_passed', true)::text;
