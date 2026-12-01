-- Run only inside an explicit rollback-only transaction after exact325 (bloom sparse-index readers), as the superuser
-- owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. Each of the
-- four runtime logins runs the settings readback read (verdify_services.settings _SNAPSHOT_SQL) and an = ANY read of
-- setpoint_snapshot with bound parameters, over a window that reaches its compressed chunks, as asyncpg sends them:
-- before 325 both fail with "permission denied for function bloom1_hash" (or bloom1_contains_any_hashes). PUBLIC still
-- has no EXECUTE on either function. Nothing is written. The last line reports the result to the qualifier.
DO $readers$
DECLARE
    login text;
    n bigint;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid
                   WHERE i.inhparent = 'public.setpoint_snapshot'::regclass
                     AND EXISTS (SELECT 1 FROM _timescaledb_catalog.compression_settings s
                                  WHERE s.relid = c.oid AND s.index::text LIKE '%"bloom"%')) THEN
        RAISE EXCEPTION '325 no setpoint_snapshot chunk has a bloom sparse index to read';
    END IF;
    FOREACH login IN ARRAY ARRAY['verdify_api_runtime_login', 'verdify_dashboard_runtime_login',
                                 'verdify_ingestor_runtime_login', 'verdify_mcp_runtime_login'] LOOP
        EXECUTE pg_catalog.format('SET LOCAL ROLE %I', login);
        BEGIN
            EXECUTE 'SELECT count(*) FROM unnest($2::text[]) AS p(param)'
                 || ' JOIN LATERAL (SELECT value, ts FROM public.setpoint_snapshot'
                 || ' WHERE greenhouse_id = $1 AND parameter = p.param AND band_role IS NULL'
                 || ' AND ts > now() - $3::interval ORDER BY ts DESC LIMIT 1) AS s ON true'
               INTO n USING 'vallery'::text, ARRAY['band_temp_low_sr', 'dry_cost_limit_kwh_per_kg']::text[],
                            interval '60 days';
            EXECUTE 'SELECT count(*) FROM public.setpoint_snapshot'
                 || ' WHERE greenhouse_id = ANY($1::text[]) AND ts > now() - $2::interval'
               INTO n USING ARRAY['vallery', 'none']::text[], interval '60 days';
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE EXCEPTION '325 % still cannot read setpoint_snapshot: %', login, SQLERRM;
        END;
        RESET ROLE;
    END LOOP;
    IF pg_catalog.has_function_privilege('public', '_timescaledb_functions.bloom1_hash(anyelement)', 'EXECUTE')
        OR pg_catalog.has_function_privilege('public',
            '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])', 'EXECUTE') THEN
        RAISE EXCEPTION '325 PUBLIC may execute a bloom function';
    END IF;
END $readers$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('bloom_chunks_present', 'api_reads', 'dashboard_reads', 'ingestor_reads', 'mcp_reads',
                               'public_not_granted'),
    'all_passed', true)::text;
