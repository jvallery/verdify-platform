-- Exercise the inverse DDL in a subtransaction. These facades previously selected
-- their named columns in order, with the two functions reading the same names.
DO $repair$
DECLARE
    item record;
    fields text;
    saved text;
BEGIN
    SELECT pg_get_viewdef('verdify_grafana_runtime.system_state'::regclass) INTO saved;
    BEGIN
        FOR item IN
            SELECT c.relname, c.oid
            FROM pg_class c
            WHERE c.relnamespace = 'verdify_grafana_runtime'::regnamespace
              AND c.relname IN ('system_state','equipment_state','mv_equipment_runtime_daily',
                  'setpoint_changes','setpoint_snapshot','sensor_registry','maintenance_log',
                  'alert_log','plan_journal','climate_action_log',
                  'v_setpoint_velocity','v_lighting_traceability_now')
        LOOP
            SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) INTO fields
            FROM pg_attribute WHERE attrelid = item.oid AND attnum > 0 AND NOT attisdropped;
            IF item.relname IN ('v_setpoint_velocity','v_lighting_traceability_now') THEN
                EXECUTE format('CREATE OR REPLACE FUNCTION verdify_grafana_runtime.fn_read_%I()
                    RETURNS %s LANGUAGE sql STABLE SECURITY DEFINER
                    SET search_path TO pg_catalog, public, pg_temp AS %L',
                    item.relname, pg_get_function_result(
                        ('verdify_grafana_runtime.fn_read_' || item.relname || '()')::regprocedure),
                    format('SELECT %s FROM public.%I', fields, item.relname));
            ELSE
                EXECUTE format('CREATE OR REPLACE VIEW verdify_grafana_runtime.%I
                    WITH (security_barrier=true) AS SELECT %s FROM public.%I', item.relname, fields, item.relname);
            END IF;
        END LOOP;
        IF pg_get_viewdef('verdify_grafana_runtime.system_state'::regclass) = saved THEN
            RAISE EXCEPTION 'chart repair did not change the projection';
        END IF;
        RAISE EXCEPTION USING ERRCODE = 'Z0352';
    EXCEPTION WHEN SQLSTATE 'Z0352' THEN NULL;
    END;
    IF pg_get_viewdef('verdify_grafana_runtime.system_state'::regclass) IS DISTINCT FROM saved THEN
        RAISE EXCEPTION 'chart repair did not roll back';
    END IF;
END $repair$;
SELECT 'QUALIFY native_fixture ' || json_build_object('all_passed', true, 'repair_rolled_back', true)::text;
