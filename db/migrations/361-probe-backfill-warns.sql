-- An old day whose probe grade fails no longer takes today's band grade with it.
-- fn_refresh_band_compliance stores today and yesterday, then the older days, then the probe rows of at most 7 old days.
-- 358 gave the older days a block of their own, but not the probe backfill, so one failing old day there rolled back
-- everything the run had stored. That loop now warns too, and tries the day again on the next run.
-- The function is that of 358 with this one block added. No stored row is changed here.
-- Rollback: a later migration with 358's refresh function.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=360 AND filename='db/migrations/360-name-hydroponic-planting.sql'
            AND sha256='2b47946204f23dc8ff102a8ee75cacbc00b23e272f430be0f6ca6ec130f6cec5'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>360)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '361 refuses an unqualified predecessor'; END IF;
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
    BEGIN
     PERFORM public.fn_band_compliance_probe_store(v_day);
     v_refreshed := v_refreshed + 1;
    EXCEPTION WHEN OTHERS THEN
     -- An old day again: it warns and is tried again on the next run, and today's grade stays.
     RAISE WARNING 'probe compliance % not stored: %', v_day, SQLERRM;
    END;
   END LOOP;
  END IF;
  RETURN v_refreshed;
 END $refresh$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
    THEN RAISE EXCEPTION '361 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '361 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '361 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '361 missing mcp receipt'; END IF;
END $successor$;
