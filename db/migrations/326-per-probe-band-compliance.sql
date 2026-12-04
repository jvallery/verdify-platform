-- 326 (#1979): time in band for each zone probe (north, south, east, west), beside the house average.
-- The house average hides large zone differences (from 2026-06-19 the north probe was in the VPD band 36.5 % of the
-- time against 51.7 % for the average). 326 grades each probe with the same band and bucket rules as the house:
--   fn_band_compliance_probe_5m(start, end)  each 5-minute bucket of each probe's temp_* and vpd_* columns, graded
--                                            against the band fn_band_compliance_5m used for that bucket (the same
--                                            band, band_source and day flag; frozen rows left out, 324). A probe
--                                            bucket is graded only where the house bucket is (invoker, no grant);
--   fn_band_compliance_probe_day(date)       its America/Denver-day rollup in minutes, one row per probe;
--   daily_band_compliance_probe              the persisted rollup per day and probe, shares generated;
--   fn_band_compliance_probe_store(date)     upserts one day's four probe rows;
--   verdify_matview_refresh_runtime.fn_refresh_band_compliance()
--                                            replaced in place. The house part is 290's, unchanged: today,
--                                            yesterday and up to 31 days with no house row are stored, and each
--                                            of those days is also stored per probe. A day that already has a
--                                            house row is never stored again by the house store. Then a separate
--                                            probe backfill stores the probes alone for at most 7 days a run,
--                                            oldest first, that have a house row but no probe rows. It starts at
--                                            the first day the band audit rows still cover fully (and not before
--                                            2026-09-01), so a probe is never graded on a reconstructed band where
--                                            its house day was graded on the audit band.
-- v_daily_scorecard appends temp_in_band_<probe>_pct and vpd_in_band_<probe>_pct (verdify_services/series.py daily
-- keys). Existing columns keep their names, order and types. Nothing is backfilled here: the band-curve CronJob
-- fills the probe rows on its next runs.
-- No runtime seal moves: the new table keeps no ACL entry, the new functions are verdify's with PUBLIC's EXECUTE
-- revoked, the refresh keeps its one grant to the matview-refresh duty, and v_daily_scorecard keeps its grant to
-- the dashboard duty alone. Both blocks pin exact325's seals.
-- Rollback: a later migration restores 311's v_daily_scorecard and 290's refresh, then drops the probe objects.
SET LOCAL search_path=pg_catalog,public,pg_temp;
LOCK TABLE public.schema_migrations,public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=325 AND filename='db/migrations/325-bloom-sparse-index-readers.sql'
            AND sha256='9123bca8353738e9f17516cded4dab19cea4550484a5e4f2806dee6cd2b2d7dd'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>325)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        OR to_regclass('public.daily_band_compliance_probe') IS NOT NULL
        OR to_regprocedure('public.fn_band_compliance_probe_5m(timestamptz,timestamptz)') IS NOT NULL
        OR to_regprocedure('public.fn_climate_frozen_rows(timestamptz,timestamptz)') IS NULL
        OR to_regprocedure('verdify_matview_refresh_runtime.fn_refresh_band_compliance()') IS NULL
    THEN RAISE EXCEPTION '326 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE FUNCTION public.fn_band_compliance_probe_5m(p_start timestamptz, p_end timestamptz)
RETURNS TABLE (bucket timestamptz, probe text, is_day boolean, band_source text,
               temp_f double precision, vpd_kpa double precision,
               temp_low double precision, temp_high double precision,
               vpd_low double precision, vpd_high double precision,
               temp_grade smallint, vpd_grade smallint)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $probe$
WITH house AS MATERIALIZED (
    SELECT h.bucket, h.is_day, h.band_source, h.temp_low, h.temp_high, h.vpd_low, h.vpd_high
      FROM public.fn_band_compliance_5m(p_start, p_end) h
), frozen AS MATERIALIZED (
    SELECT f.ts FROM public.fn_climate_frozen_rows(p_start, p_end) f
), reading AS (
    SELECT date_bin('5 minutes', c.ts, p_start) AS bucket, z.probe,
           avg(z.temp_f) FILTER (WHERE z.temp_f NOT IN ('NaN', 'Infinity', '-Infinity')) AS temp_f,
           avg(z.vpd_kpa) FILTER (WHERE z.vpd_kpa NOT IN ('NaN', 'Infinity', '-Infinity')) AS vpd_kpa
      FROM public.climate c
     CROSS JOIN LATERAL (VALUES ('north', c.temp_north, c.vpd_north),
                                ('south', c.temp_south, c.vpd_south),
                                ('east', c.temp_east, c.vpd_east),
                                ('west', c.temp_west, c.vpd_west)) z(probe, temp_f, vpd_kpa)
     WHERE c.greenhouse_id = 'vallery' AND c.ts >= p_start AND c.ts < p_end
       AND NOT EXISTS (SELECT 1 FROM frozen f WHERE f.ts = c.ts)
     GROUP BY 1, 2
)
SELECT r.bucket, r.probe, h.is_day, h.band_source, r.temp_f, r.vpd_kpa,
       h.temp_low, h.temp_high, h.vpd_low, h.vpd_high,
       (CASE WHEN r.temp_f IS NULL OR h.temp_low IS NULL OR h.temp_high IS NULL OR h.temp_low > h.temp_high
                  THEN NULL
             WHEN r.temp_f < h.temp_low THEN -1
             WHEN r.temp_f > h.temp_high THEN 1
             ELSE 0 END)::smallint,
       (CASE WHEN r.vpd_kpa IS NULL OR h.vpd_low IS NULL OR h.vpd_high IS NULL OR h.vpd_low > h.vpd_high
                  THEN NULL
             WHEN r.vpd_kpa < h.vpd_low THEN -1
             WHEN r.vpd_kpa > h.vpd_high THEN 1
             ELSE 0 END)::smallint
  FROM reading r
  JOIN house h ON h.bucket = r.bucket
 WHERE r.temp_f IS NOT NULL OR r.vpd_kpa IS NOT NULL
 ORDER BY r.bucket, r.probe
$probe$;
COMMENT ON FUNCTION public.fn_band_compliance_probe_5m(timestamptz, timestamptz) IS
    'Time in band per zone probe (326, #1979): each 5-minute bucket of the north, south, east and west probes '
    '(climate temp_<probe>, vpd_<probe>) in [p_start, p_end), graded against the band fn_band_compliance_5m used '
    'for the same bucket (same band, band_source and is_day; frozen rows left out). A probe bucket is graded only '
    'where the house bucket is. grade -1 below, 0 in band (edges inclusive), 1 above, null when ungraded.';

CREATE FUNCTION public.fn_band_compliance_probe_day(p_day date)
RETURNS TABLE (probe text,
               temp_graded_min integer, temp_in_min integer, temp_below_min integer, temp_above_min integer,
               vpd_graded_min integer, vpd_in_min integer, vpd_below_min integer, vpd_above_min integer,
               both_graded_min integer, both_in_min integer)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $day$
SELECT p.probe,
       (5 * count(g.temp_grade))::integer,
       (5 * count(*) FILTER (WHERE g.temp_grade = 0))::integer,
       (5 * count(*) FILTER (WHERE g.temp_grade < 0))::integer,
       (5 * count(*) FILTER (WHERE g.temp_grade > 0))::integer,
       (5 * count(g.vpd_grade))::integer,
       (5 * count(*) FILTER (WHERE g.vpd_grade = 0))::integer,
       (5 * count(*) FILTER (WHERE g.vpd_grade < 0))::integer,
       (5 * count(*) FILTER (WHERE g.vpd_grade > 0))::integer,
       (5 * count(*) FILTER (WHERE g.temp_grade IS NOT NULL AND g.vpd_grade IS NOT NULL))::integer,
       (5 * count(*) FILTER (WHERE g.temp_grade = 0 AND g.vpd_grade = 0))::integer
  FROM (VALUES ('north'), ('south'), ('east'), ('west')) p(probe)
  LEFT JOIN public.fn_band_compliance_probe_5m(p_day::timestamp AT TIME ZONE 'America/Denver',
                                               (p_day + 1)::timestamp AT TIME ZONE 'America/Denver') g
         ON g.probe = p.probe
 GROUP BY p.probe
$day$;
COMMENT ON FUNCTION public.fn_band_compliance_probe_day(date) IS
    'fn_band_compliance_probe_5m rolled up over one America/Denver day, in graded minutes, one row per probe '
    '(326, #1979).';

CREATE TABLE public.daily_band_compliance_probe (
    date            date NOT NULL,
    probe           text NOT NULL,
    greenhouse_id   text NOT NULL DEFAULT 'vallery' REFERENCES public.greenhouses(id),
    definition      text NOT NULL,
    temp_graded_min integer NOT NULL,
    temp_in_min     integer NOT NULL,
    temp_below_min  integer NOT NULL,
    temp_above_min  integer NOT NULL,
    vpd_graded_min  integer NOT NULL,
    vpd_in_min      integer NOT NULL,
    vpd_below_min   integer NOT NULL,
    vpd_above_min   integer NOT NULL,
    both_graded_min integer NOT NULL,
    both_in_min     integer NOT NULL,
    computed_at     timestamptz NOT NULL DEFAULT now(),
    temp_in_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * temp_in_min / NULLIF(temp_graded_min, 0), 1)::double precision) STORED,
    temp_below_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * temp_below_min / NULLIF(temp_graded_min, 0), 1)::double precision) STORED,
    temp_above_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * temp_above_min / NULLIF(temp_graded_min, 0), 1)::double precision) STORED,
    vpd_in_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * vpd_in_min / NULLIF(vpd_graded_min, 0), 1)::double precision) STORED,
    vpd_below_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * vpd_below_min / NULLIF(vpd_graded_min, 0), 1)::double precision) STORED,
    vpd_above_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * vpd_above_min / NULLIF(vpd_graded_min, 0), 1)::double precision) STORED,
    both_in_band_pct double precision GENERATED ALWAYS AS
        (round(100.0 * both_in_min / NULLIF(both_graded_min, 0), 1)::double precision) STORED,
    PRIMARY KEY (date, probe),
    CONSTRAINT daily_band_compliance_probe_known CHECK (probe IN ('north', 'south', 'east', 'west')),
    CONSTRAINT daily_band_compliance_probe_minutes_add_up CHECK (
        temp_graded_min BETWEEN 0 AND 1500 AND vpd_graded_min BETWEEN 0 AND 1500
        AND temp_in_min + temp_below_min + temp_above_min = temp_graded_min
        AND vpd_in_min + vpd_below_min + vpd_above_min = vpd_graded_min
        AND both_graded_min <= LEAST(temp_graded_min, vpd_graded_min)
        AND both_in_min <= both_graded_min)
);
COMMENT ON TABLE public.daily_band_compliance_probe IS
    'Time in band per America/Denver day and zone probe (326, #1979): fn_band_compliance_probe_day persisted by '
    'fn_band_compliance_probe_store, beside daily_band_compliance (the house average). Minutes are graded 5-minute '
    'buckets on the house bucket''s band; the shares are generated from them, null when nothing was graded.';

CREATE FUNCTION public.fn_band_compliance_probe_store(p_day date)
RETURNS integer
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $store$
DECLARE
    stored integer;
BEGIN
    IF p_day IS NULL OR p_day > (now() AT TIME ZONE 'America/Denver')::date THEN
        RAISE EXCEPTION 'band compliance day % is not a past or current local day', p_day USING ERRCODE = '22023';
    END IF;
    INSERT INTO public.daily_band_compliance_probe AS t (
        date, probe, definition,
        temp_graded_min, temp_in_min, temp_below_min, temp_above_min,
        vpd_graded_min, vpd_in_min, vpd_below_min, vpd_above_min,
        both_graded_min, both_in_min, computed_at)
    SELECT p_day, d.probe, 'served-band-5m-probe-v1',
           d.temp_graded_min, d.temp_in_min, d.temp_below_min, d.temp_above_min,
           d.vpd_graded_min, d.vpd_in_min, d.vpd_below_min, d.vpd_above_min,
           d.both_graded_min, d.both_in_min, now()
      FROM public.fn_band_compliance_probe_day(p_day) d
    ON CONFLICT (date, probe) DO UPDATE SET
        definition = EXCLUDED.definition,
        temp_graded_min = EXCLUDED.temp_graded_min, temp_in_min = EXCLUDED.temp_in_min,
        temp_below_min = EXCLUDED.temp_below_min, temp_above_min = EXCLUDED.temp_above_min,
        vpd_graded_min = EXCLUDED.vpd_graded_min, vpd_in_min = EXCLUDED.vpd_in_min,
        vpd_below_min = EXCLUDED.vpd_below_min, vpd_above_min = EXCLUDED.vpd_above_min,
        both_graded_min = EXCLUDED.both_graded_min, both_in_min = EXCLUDED.both_in_min,
        computed_at = EXCLUDED.computed_at;
    GET DIAGNOSTICS stored = ROW_COUNT;
    RETURN stored;
END
$store$;
COMMENT ON FUNCTION public.fn_band_compliance_probe_store(date) IS
    'Grade one America/Denver day per zone probe with fn_band_compliance_probe_day and upsert its four rows of '
    'daily_band_compliance_probe (326, #1979). Operator backfill, as verdify: '
    'SELECT public.fn_band_compliance_probe_store(d::date) FROM generate_series(...) d.';

-- 290's refresh, replaced in place (its owner, SECURITY DEFINER and its one grant stay). The house loop is 290's and
-- stores each of its days per probe too; the probe backfill then stores the probes alone, without the house store,
-- so no finished house day is graded again.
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
  -- Today and yesterday every run, so yesterday closes complete after midnight; then the newest 31
  -- days since 2026-09-01 that have no row, the bounded backfill.
  FOR v_day IN
   SELECT recent.d FROM (VALUES (v_today), (v_today - 1)) AS recent(d)
   UNION ALL
   (SELECT missing.d::date FROM generate_series(DATE '2026-09-01', v_today - 2, interval '1 day') AS missing(d)
     WHERE NOT EXISTS (SELECT 1 FROM public.daily_band_compliance b WHERE b.date = missing.d::date)
     ORDER BY missing.d DESC LIMIT 31)
  LOOP
   PERFORM public.fn_band_compliance_store(v_day);
   PERFORM public.fn_band_compliance_probe_store(v_day);
   v_refreshed := v_refreshed + 1;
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
REVOKE ALL ON FUNCTION public.fn_band_compliance_probe_5m(timestamptz, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_band_compliance_probe_day(date) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_band_compliance_probe_store(date) FROM PUBLIC;

-- The scorecard appends each probe's whole-day temperature and VPD time in band. Existing columns keep their names,
-- order and types.
CREATE OR REPLACE VIEW public.v_daily_scorecard AS
WITH alert_origin AS MATERIALIZED (
    SELECT min(a.created_at) AS first_at FROM public.alert_log a
)
SELECT
    d.date,
    b.temp_in_band_pct,
    b.vpd_in_band_pct,
    b.both_in_band_day_pct AS time_in_band_day_pct,
    b.both_in_band_night_pct AS time_in_band_night_pct,
    CASE WHEN b.date IS NULL THEN 'not graded against the served band'
         WHEN b.both_in_band_day_pct IS NULL OR b.both_in_band_night_pct IS NULL THEN 'no graded readings'
    END AS band_reason,
    d.water_used_gal AS water_gal,
    -- daily_summary_live fills water_used_gal only when v_water_attribution_daily can score the
    -- day. v_water_meter_daily has no time bound (it windows every metered climate row and
    -- meter event: 2.5 s for a 30-day read on 2026-11-02), so the reason comes from bounded
    -- checks in its vocabulary: today is partial_day, a day with no meter reading is
    -- unavailable, and any other null day is incomplete.
    CASE WHEN d.water_used_gal IS NOT NULL THEN NULL
         WHEN d.date >= (now() AT TIME ZONE 'America/Denver')::date THEN 'partial_day'
         WHEN NOT EXISTS (SELECT 1 FROM public.climate m
                           WHERE m.ts >= d.day_start AND m.ts < d.day_end
                             AND m.water_total_gal IS NOT NULL) THEN 'unavailable'
         ELSE 'incomplete'
    END AS water_reason,
    (SELECT CASE WHEN count(*) > 0 THEN count(*) FILTER (WHERE l.status = 'plan_written') END
       FROM public.planner_trigger_ledger l
      WHERE l.event_type IN ('MIDNIGHT', 'SUNRISE', 'SUNSET')
        AND l.due_at >= d.day_start AND l.due_at < d.day_end)::integer AS iris_required_written,
    (SELECT CASE WHEN count(*) > 0 THEN count(*) FILTER (WHERE l.status IN (
                'acked', 'action_completed', 'neutral_fallback', 'wrong_action',
                'delivery_failed', 'timed_out', 'missed')) END
       FROM public.planner_trigger_ledger l
      WHERE l.event_type IN ('MIDNIGHT', 'SUNRISE', 'SUNSET')
        AND l.due_at >= d.day_start AND l.due_at < d.day_end)::integer AS iris_required_missed,
    CASE WHEN d.day_end > (SELECT o.first_at FROM alert_origin o) THEN
        (SELECT count(*) FROM public.alert_log a
          WHERE a.severity = 'critical' AND a.ts >= d.day_start AND a.ts < d.day_end)::integer
    END AS alerts_critical,
    CASE WHEN d.day_end > (SELECT o.first_at FROM alert_origin o) THEN
        (SELECT count(*) FROM public.alert_log a
          WHERE a.severity = 'warning' AND a.ts >= d.day_start AND a.ts < d.day_end)::integer
    END AS alerts_warning,
    CASE WHEN d.day_end > (SELECT o.first_at FROM alert_origin o) THEN
        (SELECT count(*) FROM public.alert_log a
          WHERE a.severity = 'info' AND a.ts >= d.day_start AND a.ts < d.day_end)::integer
    END AS alerts_info,
    d.captured_at,
    b.temp_below_band_pct,
    b.temp_above_band_pct,
    b.vpd_below_band_pct,
    b.vpd_above_band_pct,
    b.temp_in_band_day_pct,
    b.temp_in_band_night_pct,
    b.vpd_in_band_day_pct,
    b.vpd_in_band_night_pct,
    b.reconstructed_pct AS band_reconstructed_pct,
    -- 311 (#1667): the night and the capacity, beside the grade.
    b.night_dryout_min,
    b.temp_above_full_cooling_min,
    -- 326 (#1979): each zone probe's whole-day time in band, beside the house average.
    pr.temp_in_band_north_pct,
    pr.temp_in_band_south_pct,
    pr.temp_in_band_east_pct,
    pr.temp_in_band_west_pct,
    pr.vpd_in_band_north_pct,
    pr.vpd_in_band_south_pct,
    pr.vpd_in_band_east_pct,
    pr.vpd_in_band_west_pct
  FROM (SELECT s.date, s.water_used_gal, s.captured_at,
               s.date::timestamp AT TIME ZONE 'America/Denver' AS day_start,
               (s.date + 1)::timestamp AT TIME ZONE 'America/Denver' AS day_end
          FROM public.daily_summary s) d
  LEFT JOIN public.daily_band_compliance b ON b.date = d.date
  LEFT JOIN LATERAL (
    SELECT max(p.temp_in_band_pct) FILTER (WHERE p.probe = 'north') AS temp_in_band_north_pct,
           max(p.temp_in_band_pct) FILTER (WHERE p.probe = 'south') AS temp_in_band_south_pct,
           max(p.temp_in_band_pct) FILTER (WHERE p.probe = 'east') AS temp_in_band_east_pct,
           max(p.temp_in_band_pct) FILTER (WHERE p.probe = 'west') AS temp_in_band_west_pct,
           max(p.vpd_in_band_pct) FILTER (WHERE p.probe = 'north') AS vpd_in_band_north_pct,
           max(p.vpd_in_band_pct) FILTER (WHERE p.probe = 'south') AS vpd_in_band_south_pct,
           max(p.vpd_in_band_pct) FILTER (WHERE p.probe = 'east') AS vpd_in_band_east_pct,
           max(p.vpd_in_band_pct) FILTER (WHERE p.probe = 'west') AS vpd_in_band_west_pct
      FROM public.daily_band_compliance_probe p
     WHERE p.date = d.date
  ) pr ON true;
COMMENT ON VIEW public.v_daily_scorecard IS
    'Graphs scorecard (VD-56, API-04 daily.* keys): one row per daily_summary.date (America/Denver). '
    'Time in band from daily_band_compliance (290, #1358: graded against the band the controller served): '
    'temperature and VPD for the whole day with below and above, day and night per axis, and both axes by day '
    'and night (time_in_band_day_pct, time_in_band_night_pct), null with band_reason when the day is not graded; '
    'the night dry-out minutes (305) and the minutes above the band with full cooling on (311, #1667); '
    'each zone probe''s whole-day temperature and VPD time in band (326, #1979: temp_in_band_<probe>_pct, '
    'vpd_in_band_<probe>_pct for north, south, east and west, from daily_band_compliance_probe); '
    'gallons with water_reason (partial_day, unavailable or incomplete); Iris required plans written and missed; '
    'alerts raised by severity. Null means no data, never 0.';

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        OR NOT EXISTS(SELECT 1 FROM pg_class c WHERE c.oid='public.daily_band_compliance_probe'::regclass
            AND c.relkind='r' AND pg_get_userbyid(c.relowner)='verdify' AND c.relacl IS NULL)
        OR EXISTS(SELECT 1 FROM aclexplode((SELECT c.relacl FROM pg_class c
                                            WHERE c.oid='public.v_daily_scorecard'::regclass)) a
            WHERE a.grantee NOT IN ((SELECT oid FROM pg_roles WHERE rolname='verdify'),
                                    (SELECT oid FROM pg_roles WHERE rolname='verdify_dashboard_runtime')))
        OR EXISTS(SELECT 1 FROM pg_proc p
            WHERE p.oid IN ('public.fn_band_compliance_probe_5m(timestamptz,timestamptz)'::regprocedure,
                            'public.fn_band_compliance_probe_day(date)'::regprocedure,
                            'public.fn_band_compliance_probe_store(date)'::regprocedure,
                            'verdify_matview_refresh_runtime.fn_refresh_band_compliance()'::regprocedure)
              AND (pg_get_userbyid(p.proowner) <> 'verdify'
                   OR EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
                       WHERE a.grantee NOT IN (p.proowner,
                           (SELECT oid FROM pg_roles WHERE rolname='verdify_matview_refresh_runtime')))))
        OR NOT EXISTS(SELECT 1 FROM pg_proc p
            WHERE p.oid='verdify_matview_refresh_runtime.fn_refresh_band_compliance()'::regprocedure
              AND p.prosecdef)
    THEN RAISE EXCEPTION '326 changed a runtime boundary'; END IF;
END $successor$;
