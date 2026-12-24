-- 344 (#2410, #2193): the ingestor's login gets three rights to read, and no right to write.
-- - mv_equipment_runtime_daily holds the run time and starts of each relay and day. The ingestor computed the same
--   figures from the view behind it, for two minutes in every half hour.
-- - sensor_registry (which sensor is trusted) and v_water_event_attribution (each watering with its water) let the
--   daily review say how many wall runs a week the pots need.
-- The ordinary seals hash every grant on a relation that either login can reach. So their receipts are renewed. The MCP
-- seal does not move.
-- Rollback: an older ingestor works with these rights. A later migration can take them away.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=343 AND filename='db/migrations/343-timescaledb-2-29-3.sql'
            AND sha256='9dd9225297da83ec7faf86b9c8233e8b99075958c6f0f9c0a73fff9201922610'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>343)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'c6ad369043e9ee987699bb310fff6ecad8bcb001d57d4a638b6c15e3a7233559'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '2bbf769b8f88ae1f2f301f9935eff5c1274195334b9d6c3b04e128893f9ec7af'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '344 refuses an unqualified predecessor'; END IF;
END $predecessor$;

GRANT SELECT ON public.mv_equipment_runtime_daily, public.v_water_event_attribution TO verdify_ingestor_runtime;
GRANT SELECT (sensor_id, trusted) ON public.sensor_registry TO verdify_ingestor_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '50a157c7f0155b13f58ddf7ed01db89905f964ea432c330b74db8c491ceede28'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '1bf791ca5b88a3040943f6c4391492d592bad2d3075c2e5ed259bfd136b7e326'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '344 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('50a157c7f0155b13f58ddf7ed01db89905f964ea432c330b74db8c491ceede28','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '344 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('1bf791ca5b88a3040943f6c4391492d592bad2d3075c2e5ed259bfd136b7e326','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '344 missing ingestor receipt'; END IF;
END $successor$;
