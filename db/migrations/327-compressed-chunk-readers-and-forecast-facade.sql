-- 327 (#1994, #2002): every runtime login that reads a bloom-indexed hypertable may scan its compressed chunks, and
-- Grafana reads the outdoor forecast accuracy through its own facade.
-- (a) TimescaleDB 2.29 (323) compresses setpoint_snapshot and diagnostics chunks with default bloom sparse indexes. A
--     scan of such a chunk calls _timescaledb_functions.bloom1_hash (and bloom1_contains_any_hashes for = ANY) under
--     the reading login's own privileges, also when the login reads through a view. 325 granted the two functions to
--     the four roles that read setpoint_snapshot directly. Four more roles reach a bloom-indexed hypertable through
--     their own schema's facade views (db/qualification/compressed-chunk-readers.sql found them): Grafana
--     (setpoint_snapshot, diagnostics), HA backfill (setpoint_snapshot, diagnostics), the lab publisher
--     (setpoint_snapshot) and the planner (setpoint_snapshot). 327 grants them EXECUTE on the same two functions,
--     per role, never to PUBLIC; their logins inherit them. No relation, compression or sparse-index setting changes.
-- (b) verdify_grafana_runtime.v_forecast_accuracy: a security-barrier facade over public.v_forecast_accuracy with the
--     three columns the shared weather panels read (forecast_hour, temp_error_f, vpd_error_kpa), SELECT to
--     verdify_grafana_runtime alone, as 317 did for planner_review. Grafana's search_path resolves the panels' name
--     to it, so the panels' SQL is unchanged.
-- No runtime seal moves: _timescaledb_functions is an extension schema, which fn_runtime_ordinary_boundary_digest()
-- leaves out, the MCP role's grants do not change, and the facade is in the Grafana schema. Both blocks pin 326's
-- seals.
-- Rollback: a later migration revokes the eight grants and drops the facade.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '2.29.2'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=326 AND filename='db/migrations/326-per-probe-band-compliance.sql'
            AND sha256='8221f5ffbbbfc444e49f37a16c293e93648b2cd775a3141c48ea10436cf631ce'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>326)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- The two functions carry exactly 325's grants: their owner and the four direct readers.
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.grantee <> p.proowner)<>8
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_roles r
             WHERE r.rolname IN ('verdify_grafana_runtime', 'verdify_ha_backfill_runtime',
                                 'verdify_lab_publisher_runtime', 'verdify_planner_runtime')
               AND (r.rolcanlogin OR pg_catalog.has_function_privilege(r.oid,
                   '_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure, 'EXECUTE')))
        OR (SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname IN ('verdify_grafana_runtime',
                'verdify_ha_backfill_runtime', 'verdify_lab_publisher_runtime', 'verdify_planner_runtime'))<>4
        OR to_regclass('public.v_forecast_accuracy') IS NULL
        OR to_regclass('verdify_grafana_runtime.v_forecast_accuracy') IS NOT NULL
    THEN RAISE EXCEPTION '327 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- (a) The facade readers of bloom-indexed hypertables.
GRANT EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),
    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])
    TO verdify_grafana_runtime, verdify_ha_backfill_runtime, verdify_lab_publisher_runtime, verdify_planner_runtime;

-- (b) Grafana's forecast accuracy facade.
CREATE VIEW verdify_grafana_runtime.v_forecast_accuracy WITH (security_barrier=true) AS
    SELECT "forecast_hour", "temp_error_f", "vpd_error_kpa" FROM public.v_forecast_accuracy;
REVOKE ALL ON verdify_grafana_runtime.v_forecast_accuracy FROM PUBLIC;
GRANT SELECT ON verdify_grafana_runtime.v_forecast_accuracy TO verdify_grafana_runtime;
COMMENT ON VIEW verdify_grafana_runtime.v_forecast_accuracy IS
    'Outdoor forecast accuracy for Grafana (327, #2002): forecast_hour, temp_error_f and vpd_error_kpa of '
    'public.v_forecast_accuracy, read by the shared weather panels; the forecast and actual values stay out.';

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Each function's grants are exactly its owner and the eight runtime roles, EXECUTE only, not grantable.
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.grantee <> p.proowner
               AND a.grantee::regrole::text IN ('verdify_api_runtime', 'verdify_dashboard_runtime',
                                                'verdify_ingestor_runtime', 'verdify_mcp_runtime',
                                                'verdify_grafana_runtime', 'verdify_ha_backfill_runtime',
                                                'verdify_lab_publisher_runtime', 'verdify_planner_runtime')
               AND a.privilege_type='EXECUTE' AND NOT a.is_grantable)<>16
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.grantee <> p.proowner)<>16
        -- The facade is verdify's, a security barrier, and only Grafana's runtime role may read it.
        OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
             WHERE c.oid='verdify_grafana_runtime.v_forecast_accuracy'::regclass AND c.relkind='v'
               AND pg_catalog.pg_get_userbyid(c.relowner)='verdify'
               AND 'security_barrier=true'=ANY(c.reloptions))
        OR EXISTS(SELECT 1 FROM pg_catalog.aclexplode((SELECT c.relacl FROM pg_catalog.pg_class c
                    WHERE c.oid='verdify_grafana_runtime.v_forecast_accuracy'::regclass)) a
             WHERE a.grantee NOT IN ((SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify'),
                                     (SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime'))
                OR (a.grantee=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime')
                    AND a.privilege_type<>'SELECT'))
    THEN RAISE EXCEPTION '327 changed a runtime boundary'; END IF;
END $successor$;
