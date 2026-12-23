-- 330: climate and energy readings are kept for good (the owner's decision of 2026-12-22, beside Round 2b D in
-- docs/design/dashboard/decisions.md).
-- 050 and 158 gave both hypertables a retention policy that drops every chunk older than 365 days. 330 removes these two
-- policies, whether their jobs are scheduled, paused or already gone. Compression stays, and so does the retention of
-- diagnostics (180 days), esp32_logs (30), setpoint_snapshot (90) and fixed_panel_native_events (180).
-- A policy is a row of TimescaleDB's job catalog, which neither the ordinary nor the MCP boundary digest reads, so no
-- grant, receipt or seal changes. Both blocks pin 329's seals (the same as 328's).
-- Rollback: a later migration adds both policies again (add_retention_policy). Its first run then drops every chunk
-- older than the interval, the readings kept since included.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=329 AND filename='db/migrations/329-grafana-water-attribution-facade.sql'
            AND sha256='11982ccd5d1a096f321d151fbcd4273aee1c2a842be45328b70c6da9324e52d1'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>329)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '330 refuses an unqualified predecessor'; END IF;
END $predecessor$;

SELECT public.remove_retention_policy('public.climate', if_exists => true);
SELECT public.remove_retention_policy('public.energy', if_exists => true);

DO $successor$
BEGIN
    IF EXISTS(SELECT 1 FROM timescaledb_information.jobs WHERE proc_name='policy_retention'
            AND hypertable_schema='public' AND hypertable_name IN ('climate','energy'))
    THEN RAISE EXCEPTION '330 left a retention policy on climate or energy'; END IF;
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '330 changed a runtime boundary'; END IF;
END $successor$;
