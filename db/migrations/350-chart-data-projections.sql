-- 350: chart projections return typed NULL for solar angles, phase and event times.
-- Column order, types, owners and grants stay. The source tables and internal readers stay.
-- CREATE OR REPLACE locks the two facade views, not the climate writer's table exclusively.
-- Rollback: a forward migration restores the previous facade definitions; no row needs repair.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=349 AND filename='db/migrations/349-unused-logins-leave.sql'
            AND sha256='3a1c3b948fa2b116b9aae39a03a92a5000fbe0e6361c8b0df60c161c08757d25'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>349)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '12f3e666382beb976844849f07a504915479ac7c5ab5bfb9d3a08ab69ea522c2'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'a9fdf8ad79406705a8caec23d6f8e2a2eae49f2cb3aa4aaab58fb58938e0d20b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'bda175c2ddd2c533b004566c4cec4686458090a341701ba1431997779d45b080'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '350 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- Use the existing facade's columns, not SELECT * from its source: the facade is a fixed contract.
DO $views$
DECLARE
    projection record;
    columns_sql text;
    found integer;
BEGIN
    FOR projection IN SELECT * FROM (VALUES
        ('climate', ARRAY['solar_altitude_deg', 'solar_azimuth_deg', 'solar_phase',
                          'solar_sunrise_min', 'solar_noon_min', 'solar_sunset_min']),
        ('v_climate_merged', ARRAY['solar_alt', 'solar_az'])
    ) AS v(name, masked)
    LOOP
        SELECT string_agg(CASE WHEN a.attname = ANY(projection.masked)
                   THEN format('NULL::%s AS %I', format_type(a.atttypid, a.atttypmod), a.attname)
                   ELSE quote_ident(a.attname) END, ', ' ORDER BY a.attnum),
               count(*) FILTER (WHERE a.attname = ANY(projection.masked))
          INTO columns_sql, found
          FROM pg_attribute a
         WHERE a.attrelid = format('verdify_grafana_runtime.%I', projection.name)::regclass
           AND a.attnum > 0 AND NOT a.attisdropped;
        IF found <> cardinality(projection.masked) THEN
            RAISE EXCEPTION '350 does not find the expected columns in %', projection.name;
        END IF;
        EXECUTE format('CREATE OR REPLACE VIEW verdify_grafana_runtime.%I WITH (security_barrier=true) AS SELECT %s FROM public.%I',
                       projection.name, columns_sql, projection.name);
    END LOOP;
END $views$;

-- The reader is callable directly as well as through v_band_curve.
CREATE OR REPLACE FUNCTION verdify_grafana_runtime.fn_read_v_band_curve()
RETURNS TABLE(ts timestamptz, greenhouse_id text, temp_low double precision, temp_target double precision,
    temp_high double precision, vpd_low double precision, vpd_target double precision, vpd_high double precision,
    vpd_target_center double precision, vpd_target_south double precision, vpd_target_west double precision,
    vpd_target_east double precision, solar_phase double precision)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT ts, greenhouse_id, temp_low, temp_target, temp_high, vpd_low, vpd_target, vpd_high,
           vpd_target_center, vpd_target_south, vpd_target_west, vpd_target_east, NULL::double precision
      FROM public.v_band_curve
$$;

CREATE OR REPLACE FUNCTION verdify_grafana_runtime.fn_lighting_policy(
    p_ts timestamptz DEFAULT now(), p_greenhouse_id text DEFAULT 'vallery')
RETURNS TABLE(greenhouse_id text, ts timestamptz, local_date date, target_dli double precision,
    target_ppfd_umol_m2_s double precision, target_light_hours integer, sunrise_hour integer,
    natural_sunset_hour integer, cutoff_hour integer, max_crop_name text, max_crop_stage text,
    source_chain text, controller_contract text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT greenhouse_id, ts, local_date, target_dli, target_ppfd_umol_m2_s, target_light_hours,
           NULL::integer, NULL::integer, NULL::integer, max_crop_name, max_crop_stage,
           source_chain, controller_contract
      FROM public.fn_lighting_policy(p_ts, p_greenhouse_id)
$$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '12f3e666382beb976844849f07a504915479ac7c5ab5bfb9d3a08ab69ea522c2'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'a9fdf8ad79406705a8caec23d6f8e2a2eae49f2cb3aa4aaab58fb58938e0d20b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'bda175c2ddd2c533b004566c4cec4686458090a341701ba1431997779d45b080'
    THEN RAISE EXCEPTION '350 refuses an unqualified successor'; END IF;
END $successor$;
