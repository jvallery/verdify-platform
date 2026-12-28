-- A day that was graded before it ended is graded again, and a day without readings has no planner score.
-- 1. The refresh job stores today and the last day or two on every run, and older days only when they had no row. A
--    day stored in part and then missed, because the job stopped or because a failing day of the daily record only
--    warns (314), kept its partial row for good. Both refreshes now also take a day whose row was stored earlier than
--    one hour after the day ended. The hour leaves room for readings replayed just after midnight. A stored day moves
--    its computed_at, so it is taken once; a day that fails keeps the old one and is tried again on the next run.
--    In the band refresh such a day older than yesterday now only warns: it must not stop today's grade every time.
--    The daily record looks back 32 days, as far as fn_daily_record_store accepts (342).
-- 2. v_daily_kpi and v_planner_performance gave a day without a grade the score 0. The score is now NULL, like
--    compliance_pct, and the averages in fn_planner_scorecard leave the day out. mv_daily_kpi follows on its next refresh.
-- The view texts are those of the live schema with that one expression changed. No stored row is changed here.
-- Rollback: a later migration with 326's and 314's refresh functions and the two views with COALESCE(compliance_pct, 0).
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=357 AND filename='db/migrations/357-mcp-band-read-only.sql'
            AND sha256='9f8d92827496209183782757ef4f88a10be5e6e5dad69fb3b52a90e97d1343b2'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>357)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '358 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE OR REPLACE FUNCTION verdify_matview_refresh_runtime.fn_refresh_band_compliance() RETURNS integer
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $refresh$
 DECLARE
  v_today date := (now() AT TIME ZONE 'America/Denver')::date;
  v_day date;
  v_refreshed integer := 0;
  v_first_audit timestamptz;
  v_probe_floor date;
 BEGIN
  IF session_user <> 'verdify_matview_refresh_runtime_login' THEN
   RAISE EXCEPTION 'refresh caller outside duty' USING ERRCODE='42501';
  END IF;
  -- Today and yesterday every run, so yesterday closes complete after midnight; then the newest 31 days since
  -- 2026-09-01 that have no row or one from before the day was over, the bounded backfill.
  FOR v_day IN
   SELECT recent.d FROM (VALUES (v_today), (v_today - 1)) AS recent(d)
   UNION ALL
   (SELECT missing.d::date FROM generate_series(DATE '2026-09-01', v_today - 2, interval '1 day') AS missing(d)
     WHERE NOT EXISTS (SELECT 1 FROM public.daily_band_compliance b WHERE b.date = missing.d::date
                          AND b.computed_at >= (missing.d::date + 1)::timestamp AT TIME ZONE 'America/Denver'
                                               + interval '1 hour')
     ORDER BY missing.d DESC LIMIT 31)
  LOOP
   BEGIN
    PERFORM public.fn_band_compliance_store(v_day);
    PERFORM public.fn_band_compliance_probe_store(v_day);
    v_refreshed := v_refreshed + 1;
   EXCEPTION WHEN OTHERS THEN
    -- Today and yesterday fail the job, so somebody sees it. An older day is tried again on every run, and must
    -- not stop the days of today with it.
    IF v_day >= v_today - 1 THEN RAISE; END IF;
    RAISE WARNING 'band compliance % not stored: %', v_day, SQLERRM;
   END;
  END LOOP;
  -- The probe backfill: days that have a house row but no probe rows, oldest first, at most 7 a run, from the
  -- first local day the band audit rows still cover fully. The house row of those days is not touched.
  v_first_audit := (SELECT min(s.ts) FROM public.setpoint_snapshot s
                     WHERE s.parameter = 'band_house_temp_low' AND s.zone = 'house'
                       AND s.ts >= (v_today - 120)::timestamp AT TIME ZONE 'America/Denver');
  IF v_first_audit IS NOT NULL THEN
   v_probe_floor := GREATEST(DATE '2026-09-01',
                             ((v_first_audit + interval '600 seconds') AT TIME ZONE 'America/Denver')::date + 1);
   FOR v_day IN
    SELECT b.date FROM public.daily_band_compliance b
     WHERE b.date >= v_probe_floor AND b.date < v_today - 1
       AND NOT EXISTS (SELECT 1 FROM public.daily_band_compliance_probe p WHERE p.date = b.date)
     ORDER BY b.date LIMIT 7
   LOOP
    PERFORM public.fn_band_compliance_probe_store(v_day);
    v_refreshed := v_refreshed + 1;
   END LOOP;
  END IF;
  RETURN v_refreshed;
 END $refresh$;

CREATE OR REPLACE FUNCTION verdify_matview_refresh_runtime.fn_refresh_daily_record() RETURNS integer
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $refresh$
 DECLARE
  v_today date := (now() AT TIME ZONE 'America/Denver')::date;
  v_day date;
  v_refreshed integer := 0;
 BEGIN
  IF session_user <> 'verdify_matview_refresh_runtime_login' THEN
   RAISE EXCEPTION 'refresh caller outside duty' USING ERRCODE='42501';
  END IF;
  -- Today, yesterday and the day before every run (RULINGS AF10): a gap replay that lands just after local
  -- midnight is stored again; then the newest 3 days back to 2026-10-17, and at most 32 days, that have no row or
  -- one from before the day was over. A day that fails is skipped with a warning, so one bad day never stops the
  -- rest; it keeps its row and is tried again on the next run.
  FOR v_day IN
   SELECT recent.d FROM (VALUES (v_today), (v_today - 1), (v_today - 2)) AS recent(d)
   UNION ALL
   (SELECT missing.d::date
      FROM generate_series(GREATEST(DATE '2026-10-17', v_today - 32), v_today - 3, interval '1 day') AS missing(d)
     WHERE NOT EXISTS (SELECT 1 FROM public.daily_record r WHERE r.date = missing.d::date
                          AND r.computed_at >= (missing.d::date + 1)::timestamp AT TIME ZONE 'America/Denver'
                                               + interval '1 hour')
     ORDER BY missing.d DESC LIMIT 3)
  LOOP
   BEGIN
    PERFORM public.fn_daily_record_store(v_day);
    v_refreshed := v_refreshed + 1;
   EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'daily record % not stored: %', v_day, SQLERRM;
   END;
  END LOOP;
  RETURN v_refreshed;
 END $refresh$;

CREATE OR REPLACE VIEW public.v_daily_kpi AS
 WITH evidence AS (
         SELECT d.date,
            d.cycles_fan1,
            d.cycles_fan2,
            d.cycles_heat1,
            d.cycles_heat2,
            d.cycles_fog,
            d.cycles_vent,
            d.runtime_fan1_min,
            d.runtime_fan2_min,
            d.runtime_heat1_min,
            d.runtime_heat2_min,
            d.runtime_fog_min,
            d.runtime_vent_min,
            d.runtime_mister_south_h,
            d.runtime_mister_west_h,
            d.runtime_mister_center_h,
            d.water_used_gal,
            d.mister_water_gal,
            d.captured_at,
            d.kwh_total,
            d.peak_kw,
            d.runtime_grow_light_min,
            d.cycles_grow_light,
            d.runtime_drip_wall_h,
            d.runtime_drip_center_h,
            d.kwh_estimated,
            d.therms_estimated,
            d.cost_electric,
            d.cost_gas,
            d.cost_water,
            d.cost_total,
            d.temp_min,
            d.temp_max,
            d.temp_avg,
            d.rh_min,
            d.rh_max,
            d.rh_avg,
            d.vpd_min,
            d.vpd_max,
            d.vpd_avg,
            d.co2_avg,
            d.outdoor_temp_min,
            d.outdoor_temp_max,
            d.stress_hours_heat,
            d.stress_hours_cold,
            d.stress_hours_vpd_high,
            d.stress_hours_vpd_low,
            d.greenhouse_id,
            d.min_dp_margin_f,
            d.dp_risk_hours,
            d.compliance_pct,
            d.temp_compliance_pct,
            d.vpd_compliance_pct,
            d.mister_fairness_overrides_today,
            d.cycles_mister_south,
            d.cycles_mister_west,
            d.cycles_mister_center,
            d.cycles_drip_wall,
            d.cycles_drip_center,
            d.runtime_drip_wall_fert_h,
            d.runtime_drip_center_fert_h,
            d.runtime_mister_south_fert_h,
            d.runtime_mister_west_fert_h,
            d.runtime_fert_master_h,
            d.runtime_irrigation_clean_h,
            d.runtime_irrigation_fert_h,
            d.runtime_irrigation_total_h,
            d.cycles_drip_wall_fert,
            d.cycles_drip_center_fert,
            d.cycles_mister_south_fert,
            d.cycles_mister_west_fert,
            d.cycles_fert_master,
            d.irrigation_water_gal,
            d.fertigation_water_gal,
            d.runtime_grow_light_main_min,
            d.runtime_grow_light_grow_min,
            w.quality_filtered_meter_gal,
            w.climate_wetting_gal,
            w.planning_water_gal,
            COALESCE(w.available_for_scoring, false) AS water_ok,
            e.modeled_kwh,
            COALESCE(e.available_for_scoring, false) AS energy_ok,
            dl.crop_dli_mol_m2_day,
            dl.availability AS dli_availability,
            dl.unavailable_reason AS dli_unavailable_reason,
            dl.provenance AS dli_provenance,
            dl.validity_revision AS dli_validity_revision,
            dl.valid_from AS dli_valid_from,
            dl.valid_to AS dli_valid_to
           FROM (((public.daily_summary d
             LEFT JOIN public.v_water_attribution_daily w ON (((w.date = d.date) AND (w.greenhouse_id = d.greenhouse_id))))
             LEFT JOIN public.v_runtime_energy_daily e ON (((e.date = d.date) AND (e.greenhouse_id = d.greenhouse_id))))
             LEFT JOIN public.v_dli_daily dl ON (((dl.date = d.date) AND (dl.greenhouse_id = COALESCE(d.greenhouse_id, 'vallery'::text)))))
          WHERE (d.date IS NOT NULL)
        ), normalized AS (
         SELECT e.date,
            e.cycles_fan1,
            e.cycles_fan2,
            e.cycles_heat1,
            e.cycles_heat2,
            e.cycles_fog,
            e.cycles_vent,
            e.runtime_fan1_min,
            e.runtime_fan2_min,
            e.runtime_heat1_min,
            e.runtime_heat2_min,
            e.runtime_fog_min,
            e.runtime_vent_min,
            e.runtime_mister_south_h,
            e.runtime_mister_west_h,
            e.runtime_mister_center_h,
            e.water_used_gal,
            e.mister_water_gal,
            e.captured_at,
            e.kwh_total,
            e.peak_kw,
            e.runtime_grow_light_min,
            e.cycles_grow_light,
            e.runtime_drip_wall_h,
            e.runtime_drip_center_h,
            e.kwh_estimated,
            e.therms_estimated,
            e.cost_electric,
            e.cost_gas,
            e.cost_water,
            e.cost_total,
            e.temp_min,
            e.temp_max,
            e.temp_avg,
            e.rh_min,
            e.rh_max,
            e.rh_avg,
            e.vpd_min,
            e.vpd_max,
            e.vpd_avg,
            e.co2_avg,
            e.outdoor_temp_min,
            e.outdoor_temp_max,
            e.stress_hours_heat,
            e.stress_hours_cold,
            e.stress_hours_vpd_high,
            e.stress_hours_vpd_low,
            e.greenhouse_id,
            e.min_dp_margin_f,
            e.dp_risk_hours,
            e.compliance_pct,
            e.temp_compliance_pct,
            e.vpd_compliance_pct,
            e.mister_fairness_overrides_today,
            e.cycles_mister_south,
            e.cycles_mister_west,
            e.cycles_mister_center,
            e.cycles_drip_wall,
            e.cycles_drip_center,
            e.runtime_drip_wall_fert_h,
            e.runtime_drip_center_fert_h,
            e.runtime_mister_south_fert_h,
            e.runtime_mister_west_fert_h,
            e.runtime_fert_master_h,
            e.runtime_irrigation_clean_h,
            e.runtime_irrigation_fert_h,
            e.runtime_irrigation_total_h,
            e.cycles_drip_wall_fert,
            e.cycles_drip_center_fert,
            e.cycles_mister_south_fert,
            e.cycles_mister_west_fert,
            e.cycles_fert_master,
            e.irrigation_water_gal,
            e.fertigation_water_gal,
            e.runtime_grow_light_main_min,
            e.runtime_grow_light_grow_min,
            e.quality_filtered_meter_gal,
            e.climate_wetting_gal,
            e.planning_water_gal,
            e.water_ok,
            e.modeled_kwh,
            e.energy_ok,
            e.crop_dli_mol_m2_day,
            e.dli_availability,
            e.dli_unavailable_reason,
            e.dli_provenance,
            e.dli_validity_revision,
            e.dli_valid_from,
            e.dli_valid_to,
            e.compliance_pct AS score_compliance,
            (e.water_ok AND e.energy_ok AND (e.cost_total IS NOT NULL)) AS resource_ok,
            e.planning_water_gal AS water_gal_source
           FROM evidence e
        )
 SELECT date,
    round((compliance_pct)::numeric, 1) AS compliance_pct,
    round((temp_compliance_pct)::numeric, 1) AS temp_compliance_pct,
    round((vpd_compliance_pct)::numeric, 1) AS vpd_compliance_pct,
    round((stress_hours_heat)::numeric, 2) AS heat_stress_h,
    round((stress_hours_cold)::numeric, 2) AS cold_stress_h,
    round((stress_hours_vpd_high)::numeric, 2) AS vpd_high_stress_h,
    round((stress_hours_vpd_low)::numeric, 2) AS vpd_low_stress_h,
    round(((((stress_hours_heat + stress_hours_cold) + stress_hours_vpd_high) + stress_hours_vpd_low))::numeric, 2) AS total_stress_h,
        CASE
            WHEN energy_ok THEN round((modeled_kwh)::numeric, 2)
            ELSE NULL::numeric
        END AS kwh,
        CASE
            WHEN energy_ok THEN round((therms_estimated)::numeric, 3)
            ELSE NULL::numeric
        END AS therms,
        CASE
            WHEN water_ok THEN round((planning_water_gal)::numeric, 0)
            ELSE NULL::numeric
        END AS water_gal,
        CASE
            WHEN water_ok THEN round((climate_wetting_gal)::numeric, 0)
            ELSE NULL::numeric
        END AS mister_water_gal,
        CASE
            WHEN energy_ok THEN round((cost_electric)::numeric, 2)
            ELSE NULL::numeric
        END AS cost_electric,
        CASE
            WHEN energy_ok THEN round((cost_gas)::numeric, 2)
            ELSE NULL::numeric
        END AS cost_gas,
        CASE
            WHEN water_ok THEN round((cost_water)::numeric, 2)
            ELSE NULL::numeric
        END AS cost_water,
        CASE
            WHEN resource_ok THEN round((cost_total)::numeric, 2)
            ELSE NULL::numeric
        END AS cost_total,
    round((temp_min)::numeric, 1) AS temp_min,
    round((temp_max)::numeric, 1) AS temp_max,
    round((temp_avg)::numeric, 1) AS temp_avg,
    round((vpd_min)::numeric, 2) AS vpd_min,
    round((vpd_max)::numeric, 2) AS vpd_max,
    round((vpd_avg)::numeric, 2) AS vpd_avg,
    round((crop_dli_mol_m2_day)::numeric, 1) AS dli,
    round((min_dp_margin_f)::numeric, 1) AS dp_margin_min_f,
    round((COALESCE(dp_risk_hours, (0)::double precision))::numeric, 1) AS dp_risk_hours,
    round((score_compliance)::numeric, 1) AS planner_score,
    (0)::numeric AS planner_score_resource_weight_pct,
    false AS resource_terms_available,
    dli_availability,
    dli_unavailable_reason,
    dli_provenance,
    dli_validity_revision,
    dli_valid_from,
    dli_valid_to,
    round((modeled_kwh)::numeric, 2) AS kwh_modeled,
    round((therms_estimated)::numeric, 3) AS therms_modeled,
    round((water_gal_source)::numeric, 0) AS water_gal_est,
    COALESCE(round(((modeled_kwh * (0.111)::double precision))::numeric, 2), round((cost_electric)::numeric, 2)) AS cost_electric_est,
    COALESCE(round(((therms_estimated * (0.83)::double precision))::numeric, 2), round((cost_gas)::numeric, 2)) AS cost_gas_est,
    COALESCE(round(((water_gal_source * (0.00484)::double precision))::numeric, 2), round((cost_water)::numeric, 2)) AS cost_water_est,
        CASE
            WHEN (COALESCE((modeled_kwh * (0.111)::double precision), cost_electric) IS NOT NULL) THEN round((((COALESCE((modeled_kwh * (0.111)::double precision), cost_electric) + COALESCE((therms_estimated * (0.83)::double precision), cost_gas, (0)::double precision)) + COALESCE((water_gal_source * (0.00484)::double precision), cost_water, (0)::double precision)))::numeric, 2)
            ELSE NULL::numeric
        END AS cost_total_est
   FROM normalized
  ORDER BY date;

CREATE OR REPLACE VIEW public.v_planner_performance AS
 WITH daily AS (
         SELECT d.date,
            d.cycles_fan1,
            d.cycles_fan2,
            d.cycles_heat1,
            d.cycles_heat2,
            d.cycles_fog,
            d.cycles_vent,
            d.runtime_fan1_min,
            d.runtime_fan2_min,
            d.runtime_heat1_min,
            d.runtime_heat2_min,
            d.runtime_fog_min,
            d.runtime_vent_min,
            d.runtime_mister_south_h,
            d.runtime_mister_west_h,
            d.runtime_mister_center_h,
            d.water_used_gal,
            d.mister_water_gal,
            d.captured_at,
            d.kwh_total,
            d.peak_kw,
            d.runtime_grow_light_min,
            d.cycles_grow_light,
            d.runtime_drip_wall_h,
            d.runtime_drip_center_h,
            d.kwh_estimated,
            d.therms_estimated,
            d.cost_electric,
            d.cost_gas,
            d.cost_water,
            d.cost_total,
            d.temp_min,
            d.temp_max,
            d.temp_avg,
            d.rh_min,
            d.rh_max,
            d.rh_avg,
            d.vpd_min,
            d.vpd_max,
            d.vpd_avg,
            d.co2_avg,
            d.outdoor_temp_min,
            d.outdoor_temp_max,
            d.stress_hours_heat,
            d.stress_hours_cold,
            d.stress_hours_vpd_high,
            d.stress_hours_vpd_low,
            d.greenhouse_id,
            d.min_dp_margin_f,
            d.dp_risk_hours,
            d.compliance_pct,
            d.temp_compliance_pct,
            d.vpd_compliance_pct,
            d.mister_fairness_overrides_today,
            d.cycles_mister_south,
            d.cycles_mister_west,
            d.cycles_mister_center,
            d.cycles_drip_wall,
            d.cycles_drip_center,
            d.runtime_drip_wall_fert_h,
            d.runtime_drip_center_fert_h,
            d.runtime_mister_south_fert_h,
            d.runtime_mister_west_fert_h,
            d.runtime_fert_master_h,
            d.runtime_irrigation_clean_h,
            d.runtime_irrigation_fert_h,
            d.runtime_irrigation_total_h,
            d.cycles_drip_wall_fert,
            d.cycles_drip_center_fert,
            d.cycles_mister_south_fert,
            d.cycles_mister_west_fert,
            d.cycles_fert_master,
            d.irrigation_water_gal,
            d.fertigation_water_gal,
            d.runtime_grow_light_main_min,
            d.runtime_grow_light_grow_min,
            COALESCE(w.available_for_scoring, false) AS water_ok,
            COALESCE(e.available_for_scoring, false) AS energy_ok
           FROM ((public.daily_summary d
             LEFT JOIN public.v_water_attribution_daily w ON (((w.date = d.date) AND (w.greenhouse_id = d.greenhouse_id))))
             LEFT JOIN public.v_runtime_energy_daily e ON (((e.date = d.date) AND (e.greenhouse_id = d.greenhouse_id))))
          WHERE (d.date IS NOT NULL)
        ), scored AS (
         SELECT d.date,
            d.stress_hours_heat AS heat_stress_h,
            d.stress_hours_cold AS cold_stress_h,
            d.stress_hours_vpd_high AS vpd_high_stress_h,
            d.stress_hours_vpd_low AS vpd_low_stress_h,
            d.compliance_pct AS score_compliance,
            d.compliance_pct,
            d.temp_compliance_pct,
            d.vpd_compliance_pct,
                CASE
                    WHEN (d.water_ok AND d.energy_ok) THEN d.cost_total
                    ELSE NULL::double precision
                END AS cost_total,
                CASE
                    WHEN d.energy_ok THEN d.cost_electric
                    ELSE NULL::double precision
                END AS cost_electric,
                CASE
                    WHEN (d.water_ok AND d.energy_ok AND (d.cost_total IS NOT NULL)) THEN d.cost_gas
                    ELSE NULL::double precision
                END AS cost_gas,
                CASE
                    WHEN d.water_ok THEN d.cost_water
                    ELSE NULL::double precision
                END AS cost_water,
            d.compliance_pct AS compliance_binary_pct,
            (d.water_ok AND d.energy_ok AND (d.cost_total IS NOT NULL)) AS resource_ok
           FROM daily d
        )
 SELECT date,
    heat_stress_h,
    cold_stress_h,
    vpd_high_stress_h,
    vpd_low_stress_h,
    (((heat_stress_h + cold_stress_h) + vpd_high_stress_h) + vpd_low_stress_h) AS total_stress_h,
    round((compliance_pct)::numeric, 1) AS compliance_pct,
    round((temp_compliance_pct)::numeric, 1) AS temp_compliance_pct,
    round((vpd_compliance_pct)::numeric, 1) AS vpd_compliance_pct,
    cost_total,
    cost_electric,
    cost_gas,
    cost_water,
        CASE
            WHEN (((((heat_stress_h + cold_stress_h) + vpd_high_stress_h) + vpd_low_stress_h) > (0)::double precision) AND (cost_total IS NOT NULL)) THEN round(((cost_total / (((heat_stress_h + cold_stress_h) + vpd_high_stress_h) + vpd_low_stress_h)))::numeric, 2)
            ELSE NULL::numeric
        END AS cost_per_stress_hour,
    round((score_compliance)::numeric, 1) AS planner_score,
    round((compliance_binary_pct)::numeric, 1) AS compliance_binary_pct,
    (0)::numeric AS planner_score_resource_weight_pct,
    false AS resource_terms_available
   FROM scored;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
    THEN RAISE EXCEPTION '358 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '358 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '358 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '358 missing mcp receipt'; END IF;
END $successor$;
