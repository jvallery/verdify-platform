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
            AND sha256='0122b3e6a6bdcc379c33f00033bb7e9a42c368b3f077e8fd22f1039f65d67bcc'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>343)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '2d81af29e3dd5d78f60b000b1243ff872f0427ca627882459b6e78236f881fea'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8dc7d607bd40b233aa13a3a3082c79c9fbdda87eebbe359829dbd06889db2832'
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
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '0000000000000000000000000000000000000000000000000000000000000000'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '1111111111111111111111111111111111111111111111111111111111111111'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '344 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('0000000000000000000000000000000000000000000000000000000000000000','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '344 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('1111111111111111111111111111111111111111111111111111111111111111','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '344 missing ingestor receipt'; END IF;
END $successor$;
