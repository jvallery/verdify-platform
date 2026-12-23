-- 338 (#2210): the public API's login keeps the rights that its remaining routes use and loses every other one.
-- The write routes, /setpoints and the reads that nothing of ours calls are gone. /health reads five tables and the
-- score view; the contact form stores a message, marks it as mailed and looks up where to mail it. So one table is left
-- to write.
-- DROP OWNED BY takes every grant away from the role, those on single columns and on chunks too, and from no other
-- role. The role owns nothing (the predecessor check says so), so nothing is dropped. The grants after it are its whole
-- list.
-- The api and ingestor seals hash every grant on a relation either login can reach, so both move and their receipts are
-- renewed. The MCP seal hashes the grants of its own role and the schema's access list as text. The list keeps its
-- order, so that seal does not move.
-- Rollback: with these rights an older image still serves its health routes, the pictures and the contact form, and its
-- other routes answer with an error. A later migration can grant more.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=334 AND filename='db/migrations/334-review-reads-weekly-checks.sql'
            AND sha256='6ba2be8c9c1ad37364ca0bd31359497ec2ee1a75f2a6378f8ae7f2685f99af6f'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>334)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_shdepend WHERE refclassid='pg_catalog.pg_authid'::regclass
            AND refobjid='verdify_api_runtime'::regrole AND deptype<>'a')
    THEN RAISE EXCEPTION '338 refuses an unqualified predecessor'; END IF;
END $predecessor$;

DROP OWNED BY verdify_api_runtime;
-- A grant goes to the end of the schema's list, so its last three entries are written again in their old order.
REVOKE USAGE ON SCHEMA public FROM verdify_ingestor_runtime, verdify_mcp_runtime;
GRANT USAGE ON SCHEMA public TO verdify_api_runtime, verdify_ingestor_runtime, verdify_mcp_runtime;
-- The start-up check and /health.
GRANT EXECUTE ON FUNCTION public.fn_runtime_attest_ordinary_login() TO verdify_api_runtime;
GRANT SELECT ON public.alert_log, public.climate, public.climate_action_log, public.setpoint_changes,
    public.system_state, public.v_planner_performance TO verdify_api_runtime;
-- The contact form.
GRANT SELECT,
    INSERT (name, email, topic, affiliation, message, ip_hash, user_agent, referrer, turnstile_verified, metadata),
    UPDATE (notification_status, notification_attempted_at, notification_error)
    ON public.public_contact_submissions TO verdify_api_runtime;
GRANT USAGE ON SEQUENCE public.public_contact_submissions_id_seq TO verdify_api_runtime;
GRANT SELECT (id, owner_email) ON public.greenhouses TO verdify_api_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'a338a338a338a338a338a338a338a338a338a338a338a338a338a338a338a338'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'b338b338b338b338b338b338b338b338b338b338b338b338b338b338b338b338'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '338 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('a338a338a338a338a338a338a338a338a338a338a338a338a338a338a338a338','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '338 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('b338b338b338b338b338b338b338b338b338b338b338b338b338b338b338b338','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '338 missing ingestor receipt'; END IF;
END $successor$;
