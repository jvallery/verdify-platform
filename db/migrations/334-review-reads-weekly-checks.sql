-- 334 (#2195): the daily review may read the weekly plant checks.
-- A weekly check is a crop_events row: the plants alive in count, new growth and trend in detail. The ingestor gathers
-- the review's input (ingestor/tasks/heartbeat.py, gather_review_context), and its login cannot read that table. 334
-- grants its role SELECT on crop_events and nothing else.
-- The api and ingestor seals hash every grant on a relation either login can reach, so both move and their receipts are
-- renewed. The MCP seal hashes the grants of its own role only and stays 331's.
-- Rollback: a later migration revokes the grant and puts back 331's two receipts.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=331 AND filename='db/migrations/331-lab-site-views.sql'
            AND sha256='5edb3a86d1b62ffe60f9c5f8691256f8303dfb89866cc225100d10f4d5d34033'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>331)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '334 refuses an unqualified predecessor'; END IF;
END $predecessor$;

GRANT SELECT ON public.crop_events TO verdify_ingestor_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '334 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '334 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '334 missing ingestor receipt'; END IF;
END $successor$;
