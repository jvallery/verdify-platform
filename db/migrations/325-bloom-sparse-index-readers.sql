-- 325 (#1993): the runtime readers of setpoint_snapshot may scan its bloom sparse indexes again.
-- TimescaleDB 2.29 (323) compresses setpoint_snapshot chunks with a default bloom sparse index on greenhouse_id, and a
-- scan of such a chunk calls _timescaledb_functions.bloom1_hash (and bloom1_contains_any_hashes for = ANY). Both
-- functions arrived with 2.29 and took verdify's default function privileges, which revoke EXECUTE from PUBLIC, so
-- every parameterized read of setpoint_snapshot by a runtime login fails with "permission denied for function
-- bloom1_hash" (MCP set_setting's readback read, and the same read from the API and the dashboard).
-- 325 grants EXECUTE on exactly those two functions to the four runtime roles that hold SELECT on setpoint_snapshot
-- (api, dashboard, ingestor, MCP), whose logins inherit them. Nothing else changes: no relation, no compression or
-- sparse-index setting. _timescaledb_functions is an extension schema, which fn_runtime_ordinary_boundary_digest()
-- leaves out, so the api and ingestor seals keep 323's values; fn_mcp_runtime_boundary_digest() hashes the MCP
-- grants, so the MCP seal moves to the value the rolled-back production qualification measured.
-- Rollback: a later migration revokes the two grants and reseals the MCP receipt at 324's value.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '2.29.2'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=324 AND filename='db/migrations/324-frozen-climate-rows-not-graded.sql'
            AND sha256='3349f9fe67b74e06581ba8b1f7625f9bd64ba264cdfb7daac1974a749b4da690'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>324)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- The two functions are the extension's, verdify's, with no grant beyond their owner yet.
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND pg_catalog.pg_get_userbyid(p.proowner)='verdify' AND NOT p.prosecdef
               AND EXISTS(SELECT 1 FROM pg_catalog.pg_depend d WHERE d.classid='pg_catalog.pg_proc'::regclass
                   AND d.objid=p.oid AND d.refclassid='pg_catalog.pg_extension'::regclass AND d.deptype='e')
               AND NOT EXISTS(SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) a
                   WHERE a.grantee <> p.proowner))<>2
    THEN RAISE EXCEPTION '325 refuses an unqualified predecessor'; END IF;
END $predecessor$;

GRANT EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),
    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])
    TO verdify_api_runtime, verdify_dashboard_runtime, verdify_ingestor_runtime, verdify_mcp_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        -- Each function's grants are exactly its owner and the four readers, EXECUTE only, not grantable.
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.grantee <> p.proowner
               AND a.grantee::regrole::text IN ('verdify_api_runtime', 'verdify_dashboard_runtime',
                                                'verdify_ingestor_runtime', 'verdify_mcp_runtime')
               AND a.privilege_type='EXECUTE' AND NOT a.is_grantable)<>8
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.grantee <> p.proowner)<>8
    THEN RAISE EXCEPTION '325 refuses an unqualified successor'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '325 missing mcp receipt'; END IF;
END $successor$;
