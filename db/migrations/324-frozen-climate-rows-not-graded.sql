-- 324 (#1666): frozen climate rows are flagged and not graded.
-- A climate row is frozen when its graded values and every zone probe (temp_avg, vpd_avg, temp_* and rh_* of the
-- north, south, east and west probes) repeat the row before it, inside a run of more than 15 such identical rows.
-- The run's first row is the last real reading and stays; every repeat after it is flagged once the run is longer
-- than 15 rows. A row with neither temp_avg nor vpd_avg grades nothing and never joins a run, so the replayed
-- gap-log rows (probe columns null, the averages moving) are not frozen. Normal runs are shorter: the only runs above
-- 15 rows since 2025-11 are the stored freezes (2026-06-25, 07-24 to 07-26, 08-09/10, 08-29, 09-15).
-- The flag is computed from the stored rows, not written by the ingestor:
--   fn_climate_frozen_rows(start, end)  every frozen row in [start, end) with its run's first row and length; it
--                                       reads up to 15 rows either side of the window so a run that crosses an edge
--                                       is sized correctly (invoker, no runtime grant);
--   fn_band_compliance_5m(start, end)   290's definition, unchanged except that frozen rows are left out of each
--                                       bucket's mean, so a bucket of frozen rows only is not graded.
-- Every stored day of daily_band_compliance that holds a frozen row is regraded (fn_band_compliance_store), which
-- also rewrites its daily_summary copies. Nothing else is written, no relation is altered and no grant moves, so
-- every seal keeps 323's value. Rollback: a later migration restores 290's fn_band_compliance_5m text and regrades.
SET LOCAL search_path=pg_catalog,public,pg_temp;
LOCK TABLE public.schema_migrations,public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=323 AND filename='db/migrations/323-timescaledb-2-29-2.sql'
            AND sha256='37b54b7544b9527c677b226cd29ccd79fc1cd90be4afbb4099577cd9de6b227f'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>323)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        OR to_regprocedure('public.fn_climate_frozen_rows(timestamptz,timestamptz)') IS NOT NULL
        -- The grading function is still 290's text, verdify's, with no grant beyond its owner.
        OR NOT EXISTS(SELECT 1 FROM pg_proc p
            WHERE p.oid='public.fn_band_compliance_5m(timestamptz,timestamptz)'::regprocedure
              AND md5(p.prosrc)='9bf8e16c14e1e3cd30a708069b8c2f03'
              AND pg_get_userbyid(p.proowner)='verdify'
              AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
                  WHERE a.grantee <> p.proowner))
    THEN RAISE EXCEPTION '324 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE FUNCTION public.fn_climate_frozen_rows(p_start timestamptz, p_end timestamptz)
RETURNS TABLE (ts timestamptz, run_start timestamptz, run_rows integer)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $frozen$
WITH scope AS (
    (SELECT c.ts, c.temp_avg, c.vpd_avg, c.temp_north, c.temp_south, c.temp_east, c.temp_west,
            c.rh_north, c.rh_south, c.rh_east, c.rh_west
       FROM public.climate c
      WHERE c.greenhouse_id = 'vallery' AND c.ts < p_start
      ORDER BY c.ts DESC LIMIT 15)
    UNION ALL
    SELECT c.ts, c.temp_avg, c.vpd_avg, c.temp_north, c.temp_south, c.temp_east, c.temp_west,
           c.rh_north, c.rh_south, c.rh_east, c.rh_west
      FROM public.climate c
     WHERE c.greenhouse_id = 'vallery' AND c.ts >= p_start AND c.ts < p_end
    UNION ALL
    (SELECT c.ts, c.temp_avg, c.vpd_avg, c.temp_north, c.temp_south, c.temp_east, c.temp_west,
            c.rh_north, c.rh_south, c.rh_east, c.rh_west
       FROM public.climate c
      WHERE c.greenhouse_id = 'vallery' AND c.ts >= p_end
      ORDER BY c.ts LIMIT 15)
), marked AS (
    SELECT s.ts,
           CASE WHEN s.temp_avg IS NULL AND s.vpd_avg IS NULL THEN 1
                WHEN (s.temp_avg, s.vpd_avg, s.temp_north, s.temp_south, s.temp_east, s.temp_west,
                      s.rh_north, s.rh_south, s.rh_east, s.rh_west)
                     IS NOT DISTINCT FROM
                     lag((s.temp_avg, s.vpd_avg, s.temp_north, s.temp_south, s.temp_east, s.temp_west,
                          s.rh_north, s.rh_south, s.rh_east, s.rh_west)) OVER (ORDER BY s.ts)
                THEN 0
                ELSE 1 END AS starts
      FROM scope s
), runs AS (
    SELECT m.ts, m.starts, sum(m.starts) OVER (ORDER BY m.ts ROWS UNBOUNDED PRECEDING) AS run
      FROM marked m
), sized AS (
    SELECT r.ts, r.starts,
           min(r.ts) OVER (PARTITION BY r.run) AS run_start,
           count(*) OVER (PARTITION BY r.run) AS run_rows
      FROM runs r
)
SELECT z.ts, z.run_start, z.run_rows::integer
  FROM sized z
 WHERE z.starts = 0 AND z.run_rows > 15 AND z.ts >= p_start AND z.ts < p_end
 ORDER BY z.ts
$frozen$;
COMMENT ON FUNCTION public.fn_climate_frozen_rows(timestamptz, timestamptz) IS
    'Frozen climate rows (324, #1666) in [p_start, p_end): a row whose temp_avg, vpd_avg and north, south, east and '
    'west temp_* and rh_* repeat the row before it, in a run of more than 15 identical rows (run_rows counts the '
    'run''s first row, run_start). The first row of a run is not frozen; a row with neither temp_avg nor vpd_avg never '
    'joins a run. Up to 15 rows either side of the window size a run that crosses its edge. '
    'fn_band_compliance_5m leaves these rows out.';
REVOKE ALL ON FUNCTION public.fn_climate_frozen_rows(timestamptz, timestamptz) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.fn_band_compliance_5m(p_start timestamptz, p_end timestamptz)
RETURNS TABLE (bucket timestamptz, is_day boolean, band_source text,
               temp_f double precision, vpd_kpa double precision,
               temp_low double precision, temp_high double precision,
               vpd_low double precision, vpd_high double precision,
               temp_grade smallint, vpd_grade smallint)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $grade$
WITH frozen AS MATERIALIZED (
    SELECT f.ts FROM public.fn_climate_frozen_rows(p_start, p_end) f
), reading AS (
    SELECT date_bin('5 minutes', c.ts, p_start) AS bucket,
           avg(c.temp_avg) FILTER (WHERE c.temp_avg NOT IN ('NaN', 'Infinity', '-Infinity')) AS temp_f,
           avg(c.vpd_avg) FILTER (WHERE c.vpd_avg NOT IN ('NaN', 'Infinity', '-Infinity')) AS vpd_kpa
      FROM public.climate c
     WHERE c.greenhouse_id = 'vallery' AND c.ts >= p_start AND c.ts < p_end
       AND NOT EXISTS (SELECT 1 FROM frozen z WHERE z.ts = c.ts)
     GROUP BY 1
), audited AS (
    SELECT r.bucket, r.temp_f, r.vpd_kpa, a.temp_low, a.temp_high, a.vpd_low, a.vpd_high, a.roles
      FROM reading r
     CROSS JOIN LATERAL (
        SELECT max(x.value) FILTER (WHERE x.parameter = 'band_house_temp_low') AS temp_low,
               max(x.value) FILTER (WHERE x.parameter = 'band_house_temp_high') AS temp_high,
               max(x.value) FILTER (WHERE x.parameter = 'band_house_vpd_low') AS vpd_low,
               max(x.value) FILTER (WHERE x.parameter = 'band_house_vpd_high') AS vpd_high,
               count(*) AS roles
          FROM (SELECT DISTINCT ON (s.parameter) s.parameter, s.value
                  FROM public.setpoint_snapshot s
                 WHERE s.parameter IN ('band_house_temp_low', 'band_house_temp_high',
                                       'band_house_vpd_low', 'band_house_vpd_high')
                   AND s.zone = 'house'
                   AND s.ts >= r.bucket - interval '600 seconds'
                   AND s.ts < r.bucket + interval '5 minutes'
                 ORDER BY s.parameter, s.ts DESC) x
     ) a
     WHERE r.temp_f IS NOT NULL OR r.vpd_kpa IS NOT NULL
), banded AS (
    SELECT a.bucket, 'audit'::text AS band_source, a.temp_f, a.vpd_kpa,
           a.temp_low, a.temp_high, a.vpd_low, a.vpd_high
      FROM audited a
     WHERE a.roles = 4
    UNION ALL
    SELECT a.bucket, 'reconstructed'::text, a.temp_f, a.vpd_kpa,
           f.temp_low, f.temp_high, f.vpd_low, f.vpd_high
      FROM audited a
      LEFT JOIN LATERAL public.fn_band_setpoints(a.bucket) f ON true
     WHERE a.roles < 4
)
SELECT b.bucket,
       public.fn_solar_phase(b.bucket + interval '150 seconds') < 2,
       b.band_source, b.temp_f, b.vpd_kpa, b.temp_low, b.temp_high, b.vpd_low, b.vpd_high,
       (CASE WHEN b.temp_f IS NULL OR b.temp_low IS NULL OR b.temp_high IS NULL OR b.temp_low > b.temp_high
                  THEN NULL
             WHEN b.temp_f < b.temp_low THEN -1
             WHEN b.temp_f > b.temp_high THEN 1
             ELSE 0 END)::smallint,
       (CASE WHEN b.vpd_kpa IS NULL OR b.vpd_low IS NULL OR b.vpd_high IS NULL OR b.vpd_low > b.vpd_high
                  THEN NULL
             WHEN b.vpd_kpa < b.vpd_low THEN -1
             WHEN b.vpd_kpa > b.vpd_high THEN 1
             ELSE 0 END)::smallint
  FROM banded b
 ORDER BY b.bucket
$grade$;
COMMENT ON FUNCTION public.fn_band_compliance_5m(timestamptz, timestamptz) IS
    'Time in band, the one definition (290, #1358): each 5-minute bucket of the house average in [p_start, p_end), '
    'graded against the band the controller served (band_house_* audit rows, newest at or before the bucket end '
    'and at most 600 s older than its start; fn_band_setpoints where a row is missing, band_source reconstructed). '
    'grade -1 below, 0 in band (edges inclusive), 1 above, null when ungraded. is_day: fn_solar_phase < 2. '
    'Frozen rows (fn_climate_frozen_rows, 324, #1666) are left out, so a bucket of frozen rows only is not graded.';

-- Regrade every stored day that holds a frozen row (2026-08-29 and 2026-09-15 when this was written); one read of
-- the frozen rows over the stored range, then one store per day.
DO $regrade$
DECLARE
    first_day date := (SELECT min(b.date) FROM public.daily_band_compliance b);
    last_day date := (SELECT max(b.date) FROM public.daily_band_compliance b);
    v_day date;
BEGIN
    IF first_day IS NULL THEN
        RETURN;
    END IF;
    FOR v_day IN
        SELECT DISTINCT (f.ts AT TIME ZONE 'America/Denver')::date
          FROM public.fn_climate_frozen_rows(first_day::timestamp AT TIME ZONE 'America/Denver',
                                             (last_day + 1)::timestamp AT TIME ZONE 'America/Denver') f
         WHERE EXISTS (SELECT 1 FROM public.daily_band_compliance b
                        WHERE b.date = (f.ts AT TIME ZONE 'America/Denver')::date)
         ORDER BY 1
    LOOP
        PERFORM public.fn_band_compliance_store(v_day);
    END LOOP;
END $regrade$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Both functions are verdify's, invoker, with no grant beyond their owner.
        OR (SELECT count(*) FROM pg_proc p
             WHERE p.oid IN ('public.fn_climate_frozen_rows(timestamptz,timestamptz)'::regprocedure,
                             'public.fn_band_compliance_5m(timestamptz,timestamptz)'::regprocedure)
               AND pg_get_userbyid(p.proowner)='verdify' AND NOT p.prosecdef
               AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
                   WHERE a.grantee <> p.proowner))<>2
    THEN RAISE EXCEPTION '324 changed a runtime boundary'; END IF;
END $successor$;
