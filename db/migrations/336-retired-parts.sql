-- 336 (#2118 items A, C, E and H, #2203, #2187, #2279): parts of the database that nothing uses any more are dropped,
-- and weather_forecast loses its empty chunks.
-- - v_relay_stuck compared no relay with anything: it called every long run stuck. Its job goes with it, and
--   fn_equipment_health() no longer takes 20 points for each such run. Nothing calls fn_operational_health().
-- - v_climate_merged becomes a plain view with the same name, columns, owner and readers (two public charts), so
--   nothing has to refresh it.
-- - fn_runtime_refresh_materialized_views() has nothing left to refresh: the CronJob verdify-band-curve-refresh does
--   mv_band_curve. It stays, empty, for the ingestor that runs until this release replaces it, and goes with a later
--   migration.
-- - The four roles of the writer watchdog and of the Home Assistant backfill go with their schemas. 328 took the
--   passwords of their logins.
-- - The ingestor deletes a forecast after 30 days, but the chunks stay. The retention job drops them, and its first run
--   follows this commit at once.
-- docs/runbooks/drop-archives.md records the archive of everything dropped here. All three login seals move: the list
-- in fn_runtime_ordinary_boundary_digest() loses three names, and the MCP role could read slack_alert_runbooks.
-- Rollback: a later migration creates the objects again from that archive.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=335 AND filename='db/migrations/335-water-and-power-counted-right.sql'
            AND sha256='22f5fde1a21ffea1765afcad19c1f3fd67826f6d2a2bc26d0905fabdeea10d6d'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>335)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '7b7964bb180472a11a5bd5a053d416ead89993ac63d6483739a35ae87df82c9d'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '333d0d3d36c6df132b57f0aa87f660a6d70ef552f42de4eaa48eab77691faf74'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '336 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- The two refresh jobs, then the views in the order in which the running ingestor refreshes them.
SELECT public.delete_job(job_id) FROM timescaledb_information.jobs
 WHERE proc_schema = 'public' AND proc_name IN ('refresh_relay_stuck', 'refresh_climate_merged');
DROP FUNCTION public.refresh_relay_stuck(integer, jsonb), public.refresh_climate_merged(integer, jsonb);

CREATE OR REPLACE FUNCTION public.fn_runtime_refresh_materialized_views()
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
END;
$$;

DROP MATERIALIZED VIEW public.v_relay_stuck;

DROP VIEW verdify_grafana_runtime.v_climate_merged;
DROP MATERIALIZED VIEW public.v_climate_merged;
CREATE VIEW public.v_climate_merged AS
SELECT time_bucket('00:30:00'::interval, ts) AS bucket,
    avg(temp_avg) FILTER (WHERE temp_avg IS NOT NULL) AS temp_avg,
    avg(temp_north) FILTER (WHERE temp_north IS NOT NULL) AS temp_north,
    avg(temp_south) FILTER (WHERE temp_south IS NOT NULL) AS temp_south,
    avg(rh_avg) FILTER (WHERE rh_avg IS NOT NULL) AS rh_avg,
    avg(vpd_avg) FILTER (WHERE vpd_avg IS NOT NULL) AS vpd_avg,
    avg(co2_ppm) FILTER (WHERE co2_ppm IS NOT NULL) AS co2_ppm,
    avg(lux) FILTER (WHERE lux IS NOT NULL) AS lux,
    max(dli_today) FILTER (WHERE dli_today IS NOT NULL) AS dli_today,
    avg(outdoor_temp_f) FILTER (WHERE outdoor_temp_f IS NOT NULL) AS outdoor_temp_f,
    avg(outdoor_rh_pct) FILTER (WHERE outdoor_rh_pct IS NOT NULL) AS outdoor_rh_pct,
    avg(solar_irradiance_w_m2) FILTER (WHERE solar_irradiance_w_m2 IS NOT NULL) AS solar_w_m2,
    avg(solar_altitude_deg) FILTER (WHERE solar_altitude_deg IS NOT NULL) AS solar_alt,
    avg(solar_azimuth_deg) FILTER (WHERE solar_azimuth_deg IS NOT NULL) AS solar_az,
    avg(wind_speed_mph) FILTER (WHERE wind_speed_mph IS NOT NULL) AS wind_mph,
    avg(pressure_hpa) FILTER (WHERE pressure_hpa IS NOT NULL) AS pressure_hpa,
    avg(outdoor_lux) FILTER (WHERE outdoor_lux IS NOT NULL) AS outdoor_lux,
    avg(flow_gpm) FILTER (WHERE flow_gpm IS NOT NULL) AS flow_gpm,
    avg(enthalpy_delta) FILTER (WHERE enthalpy_delta IS NOT NULL) AS enthalpy_delta
  FROM climate
 GROUP BY time_bucket('00:30:00'::interval, ts);
COMMENT ON VIEW public.v_climate_merged IS
    'Raw merged climate transport history. dli_today is the explicitly invalid legacy proxy described by the source-column comment; product consumers must use v_dli_daily.';
CREATE VIEW verdify_grafana_runtime.v_climate_merged WITH (security_barrier=true) AS
SELECT bucket, temp_avg, temp_north, temp_south, rh_avg, vpd_avg, co2_ppm, lux, dli_today, outdoor_temp_f, outdoor_rh_pct,
       solar_w_m2, solar_alt, solar_az, wind_mph, pressure_hpa, outdoor_lux, flow_gpm, enthalpy_delta
  FROM public.v_climate_merged;
GRANT SELECT ON verdify_grafana_runtime.v_climate_merged TO verdify_grafana_runtime;

DROP VIEW public.v_iris_planning_context, public.v_plan_comparison, public.v_runtime_setpoint_plan_write;
DROP FUNCTION public.fn_operational_health();
DROP TABLE public.slack_alert_runbooks;

DROP VIEW verdify_ha_backfill_runtime.climate, verdify_ha_backfill_runtime.diagnostics,
    verdify_ha_backfill_runtime.energy, verdify_ha_backfill_runtime.equipment_state,
    verdify_ha_backfill_runtime.setpoint_snapshot, verdify_ha_backfill_runtime.system_state;
DROP FUNCTION verdify_ha_backfill_runtime.fn_insert_climate(), verdify_ha_backfill_runtime.fn_insert_diagnostics(),
    verdify_ha_backfill_runtime.fn_insert_energy(), verdify_ha_backfill_runtime.fn_insert_equipment_state(),
    verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot(), verdify_ha_backfill_runtime.fn_insert_system_state(),
    verdify_writer_watchdog_runtime.fn_attest_login(), verdify_writer_watchdog_runtime.fn_sweep(text, bigint);
DROP SCHEMA verdify_ha_backfill_runtime, verdify_writer_watchdog_runtime;
REVOKE EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),
    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])
    FROM verdify_ha_backfill_runtime;
DROP ROLE verdify_writer_watchdog_runtime_login, verdify_ha_backfill_runtime_login,
    verdify_writer_watchdog_runtime, verdify_ha_backfill_runtime;

SELECT public.add_retention_policy('public.weather_forecast', INTERVAL '35 days');

-- Two functions lose only the text that names what is gone; owner, grants and every other byte stay.
DO $edit$
DECLARE
    edit record;
    definition text;
BEGIN
    FOR edit IN SELECT * FROM (VALUES
        ('public.fn_equipment_health()'::regprocedure, $old$    -- Stuck relay deductions
    BEGIN
        SELECT COUNT(*) INTO stuck_count
        FROM v_relay_stuck
        WHERE is_stuck = TRUE;
        score := score - (stuck_count * 20);
    EXCEPTION WHEN undefined_table THEN
        NULL;
    END;

$old$, ''),
        ('public.fn_equipment_health()', $old$    stuck_count INT;
$old$, ''),
        ('public.fn_runtime_ordinary_boundary_digest(text)', $old$        'v_relay_stuck', 'mv_band_curve',$old$,
            $new$        'mv_band_curve',$new$),
        ('public.fn_runtime_ordinary_boundary_digest(text)', $old$        'v_runtime_setpoint_plan_write',
$old$, ''),
        ('public.fn_runtime_ordinary_boundary_digest(text)', $old$        'slack_alert_runbooks',
$old$, ''),
        ('public.fn_runtime_ordinary_boundary_digest(text)', 'cardinality(v_protected_relations) <> 48',
            'cardinality(v_protected_relations) <> 45')
        ) AS e(function, old_text, new_text)
    LOOP
        definition := pg_get_functiondef(edit.function);
        IF length(definition) - length(replace(definition, edit.old_text, '')) <> length(edit.old_text) THEN
            RAISE EXCEPTION '336 does not find its text once in %', edit.function;
        END IF;
        EXECUTE replace(definition, edit.old_text, edit.new_text);
    END LOOP;
END $edit$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336'
    THEN RAISE EXCEPTION '336 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336a336','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '336 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336b336','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '336 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336c336','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '336 missing MCP receipt'; END IF;
END $successor$;
