-- 337: three database logins change. No seal moves: the digests read only the roles of the api, the ingestor and MCP.
-- - verdify_db_exporter_runtime_login is new and belongs to the metrics exporter. It is a member of pg_monitor and of
--   nothing else, and every query of the exporter runs with those rights. The maintenance bootstrap sets its password
--   from its own Secret, after this file and before the release starts the exporter with it.
-- - verdify_planner_runtime_login loses LOGIN and its password. The six-role bootstrap counts it as retired from this
--   release on, so a later migration can drop it with its role.
-- - agent loses LOGIN. A later migration drops it.
-- A session of one of these two logins stops the migration.
-- Rollback: ALTER ROLE agent LOGIN; for the other one an operator sets a new password as well.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=336 AND filename='db/migrations/336-retired-parts.sql'
            AND sha256='f6f89a69dcaa7ea4975cd41c61c1f60082cb006a679005c0c7d3c5b104f3947d'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>336)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '337 refuses an unqualified predecessor'; END IF;
    IF EXISTS(SELECT 1 FROM pg_catalog.pg_stat_activity WHERE usename IN ('agent', 'verdify_planner_runtime_login'))
    THEN RAISE EXCEPTION '337 finds a session of a login that it switches off'; END IF;
END $predecessor$;

CREATE ROLE verdify_db_exporter_runtime_login LOGIN IN ROLE pg_monitor;
ALTER ROLE verdify_planner_runtime_login NOLOGIN PASSWORD NULL;
ALTER ROLE agent NOLOGIN;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '337 changed a runtime boundary'; END IF;
END $successor$;
