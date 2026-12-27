-- 351: give the solar calculation helpers explicit runtime grants.
-- Existing invoker services retain EXECUTE; other roles receive none by default.
-- No function definition or stored row changes. Qualification exercises the existing callers.
-- Rollback: a forward migration restores the four PUBLIC grants and reseals the runtime receipts.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=350 AND filename='db/migrations/350-chart-data-projections.sql'
            AND sha256='82e34fce326298c8e77c0035800f417b2adcb7673e2567ca6e49c389f96b115e'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>350)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '12f3e666382beb976844849f07a504915479ac7c5ab5bfb9d3a08ab69ea522c2'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'a9fdf8ad79406705a8caec23d6f8e2a2eae49f2cb3aa4aaab58fb58938e0d20b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'bda175c2ddd2c533b004566c4cec4686458090a341701ba1431997779d45b080'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '351 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- These duties read climate and call the invoker band/lighting functions. The experiment owner also has a
-- direct fn_crop_band_value grant. Definer facade callers need no grant to an underlying helper.
-- Exporter and backup logins receive none: their duties do not call these helpers and their hooks forbid
-- unrelated direct ACL dependencies. The equipment collector likewise keeps its fixed function inventory.
DO $grants$
DECLARE
    helper regprocedure;
BEGIN
    FOREACH helper IN ARRAY ARRAY[
        'public.fn_solar_altitude(timestamptz)'::regprocedure,
        'public.fn_solar_phase(timestamptz)'::regprocedure,
        'public.fn_solar_sunrise_hour(timestamptz)'::regprocedure,
        'public.fn_solar_sunset_hour(timestamptz)'::regprocedure
    ] LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO verdify_api_runtime, verdify_ingestor_runtime,
            verdify_mcp_runtime, verdify_dashboard_runtime, verdify_experiment_v2_owner', helper);
        EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC, verdify_grafana_runtime, verdify_grafana_runtime_login', helper);
        IF has_function_privilege('verdify_grafana_runtime_login', helper, 'EXECUTE') THEN
            RAISE EXCEPTION '351 found an additional chart grant on %', helper;
        END IF;
    END LOOP;
END $grants$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '88bcdc7576d983eac531029deea2cddfedfc84795ceb3f583c798b20eba6bb4b'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '90d5b484a9f2ff8e9eb852ecaf9ec0693db225773ae38676216b8db0240e1796'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
    THEN RAISE EXCEPTION '351 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('88bcdc7576d983eac531029deea2cddfedfc84795ceb3f583c798b20eba6bb4b','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '351 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('90d5b484a9f2ff8e9eb852ecaf9ec0693db225773ae38676216b8db0240e1796','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '351 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '351 missing mcp receipt'; END IF;
END $successor$;
