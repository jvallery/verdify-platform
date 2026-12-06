-- Run only inside an explicit rollback-only transaction after exact327 (compressed-chunk readers and the forecast
-- facade), as the superuser owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its
-- final session, before the compressed-chunk reader check. Each of the four facade readers reads its own schema's
-- setpoint_snapshot facade with bound parameters over the newest compressed window, by greenhouse_id = $n and = ANY
-- (the reads panel site-climate-controller 415 and site-home 36 make as Grafana): before 327 each fails with
-- "permission denied for function bloom1_hash" (or bloom1_contains_any_hashes). Grafana and HA backfill read their
-- diagnostics facade the same way. Grafana reads verdify_grafana_runtime.v_forecast_accuracy as the weather panels
-- do; no other runtime login may read it. PUBLIC still has no EXECUTE on either bloom function. Nothing is written.
-- The last line reports the result to the qualifier.
DO $readers$
DECLARE
    v_reader record;
    v_window record;
    v_n bigint;
BEGIN
    SELECT max(c.range_start) AS range_start, max(c.range_end) AS range_end INTO v_window
      FROM timescaledb_information.chunks c
     WHERE c.hypertable_schema = 'public' AND c.hypertable_name = 'setpoint_snapshot' AND c.is_compressed;
    IF v_window.range_end IS NULL THEN
        RAISE EXCEPTION '327 setpoint_snapshot has no compressed chunk to read';
    END IF;
    FOR v_reader IN
        SELECT * FROM (VALUES
            ('verdify_grafana_runtime_login', 'verdify_grafana_runtime', 'setpoint_snapshot'),
            ('verdify_grafana_runtime_login', 'verdify_grafana_runtime', 'diagnostics'),
            ('verdify_ha_backfill_runtime_login', 'verdify_ha_backfill_runtime', 'setpoint_snapshot'),
            ('verdify_ha_backfill_runtime_login', 'verdify_ha_backfill_runtime', 'diagnostics'),
            ('verdify_lab_publisher_runtime_login', 'verdify_lab_publisher_runtime', 'setpoint_snapshot'),
            ('verdify_planner_runtime_login', 'verdify_planner_runtime', 'setpoint_snapshot')
        ) AS r(login, schema_name, relation)
    LOOP
        EXECUTE pg_catalog.format('SET LOCAL ROLE %I', v_reader.login);
        BEGIN
            EXECUTE pg_catalog.format('SELECT count(*) FROM %I.%I WHERE greenhouse_id = $1 AND ts >= $2 AND ts < $3',
                                      v_reader.schema_name, v_reader.relation)
               INTO v_n USING 'vallery'::text, v_window.range_start - interval '7 days', v_window.range_end;
            EXECUTE pg_catalog.format('SELECT count(*) FROM %I.%I WHERE greenhouse_id = ANY($1) AND ts >= $2 AND ts < $3',
                                      v_reader.schema_name, v_reader.relation)
               INTO v_n USING ARRAY['vallery', 'none']::text[], v_window.range_start - interval '7 days',
                              v_window.range_end;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE EXCEPTION '327 % still cannot read %.%: %', v_reader.login, v_reader.schema_name, v_reader.relation,
                SQLERRM;
        END;
        RESET ROLE;
    END LOOP;

    SET LOCAL ROLE verdify_grafana_runtime_login;
    EXECUTE 'SELECT count(*) FROM verdify_grafana_runtime.v_forecast_accuracy'
         || ' WHERE forecast_hour > now() - $1::interval AND temp_error_f IS NOT NULL'
       INTO v_n USING interval '7 days';
    RESET ROLE;

    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles r
                WHERE r.rolcanlogin AND r.rolname ~ '^verdify_.*_login$'
                  AND r.rolname <> 'verdify_grafana_runtime_login' AND NOT r.rolsuper
                  AND pg_catalog.has_table_privilege(r.oid, 'verdify_grafana_runtime.v_forecast_accuracy', 'SELECT')) THEN
        RAISE EXCEPTION '327 a runtime login other than Grafana may read the forecast facade';
    END IF;
    IF pg_catalog.has_function_privilege('public', '_timescaledb_functions.bloom1_hash(anyelement)', 'EXECUTE')
        OR pg_catalog.has_function_privilege('public',
            '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])', 'EXECUTE') THEN
        RAISE EXCEPTION '327 PUBLIC may execute a bloom function';
    END IF;
END $readers$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('setpoint_snapshot_compressed', 'grafana_reads', 'ha_backfill_reads',
                               'lab_publisher_reads', 'planner_reads', 'grafana_forecast_facade',
                               'forecast_facade_grafana_only', 'public_not_granted'),
    'all_passed', true)::text;
