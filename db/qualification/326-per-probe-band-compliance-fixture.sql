-- Run only inside an explicit rollback-only transaction after exact326 (time in band per zone probe), as the superuser
-- owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session.
-- First, the matview-refresh login runs the CronJob's call on production data, timed. The call must finish well
-- inside the CronJob's 300 s deadline (under 120 s here). Every house day that was finished and stored before the
-- call must be byte-identical after it, in daily_band_compliance and in daily_summary's copies. The probe backfill
-- must store at most 7 days, oldest first.
-- Then, on the stored data of 2026-12-02 (America/Denver), each probe's VPD minutes graded and in band from
-- fn_band_compliance_probe_day must equal an independent read of that probe's own vpd_<probe> column: 5-minute
-- buckets from the local midnight that the house average grades, each bucket's mean against the newest
-- band_house_vpd_* audit rows at or before the bucket end and at most 600 s older than its start, edges inclusive.
-- The day must hold no frozen row and every graded bucket an audit band, so the independent read needs neither rule.
-- The rollback discards all of it. The last line reports the result to the qualifier.
CREATE TEMP TABLE house_before ON COMMIT DROP AS
SELECT b.date, b::text AS house, (SELECT s::text FROM public.daily_summary s WHERE s.date = b.date) AS summary
  FROM public.daily_band_compliance b
 WHERE b.date < (now() AT TIME ZONE 'America/Denver')::date - 1;

-- SET SESSION AUTHORIZATION needs the superuser owner; the rollback undoes it. The login keeps its result in
-- transaction-local settings, so it needs no table of its own.
SET SESSION AUTHORIZATION verdify_matview_refresh_runtime_login;
DO $refresh$
DECLARE started timestamptz := clock_timestamp();
BEGIN
    IF verdify_matview_refresh_runtime.fn_attest_login() IS NOT TRUE THEN
        RAISE EXCEPTION '326 matview-refresh login does not attest';
    END IF;
    PERFORM set_config('probe326.days', verdify_matview_refresh_runtime.fn_refresh_band_compliance()::text, true);
    PERFORM set_config('probe326.ms', round(extract(epoch FROM clock_timestamp() - started) * 1000)::text, true);
END $refresh$;
RESET SESSION AUTHORIZATION;

DO $refreshed$
DECLARE
    today date := (now() AT TIME ZONE 'America/Denver')::date;
    changed integer;
    backfilled integer;
BEGIN
    IF current_setting('probe326.ms')::numeric >= 120000 THEN
        RAISE EXCEPTION '326 the refresh took % ms', current_setting('probe326.ms');
    END IF;
    SELECT count(*) INTO changed
      FROM house_before h
      LEFT JOIN public.daily_band_compliance b ON b.date = h.date
     WHERE b::text IS DISTINCT FROM h.house
        OR (SELECT s::text FROM public.daily_summary s WHERE s.date = h.date) IS DISTINCT FROM h.summary;
    IF changed <> 0 THEN
        RAISE EXCEPTION '326 the refresh changed % finished house days', changed;
    END IF;
    SELECT count(DISTINCT p.date) INTO backfilled
      FROM public.daily_band_compliance_probe p
     WHERE p.date < today - 1 AND p.computed_at = now()
       AND EXISTS (SELECT 1 FROM house_before h WHERE h.date = p.date);
    IF backfilled > 7 OR backfilled = 0 THEN
        RAISE EXCEPTION '326 the probe backfill stored % finished days', backfilled;
    END IF;
    IF (SELECT count(*) FROM public.daily_band_compliance_probe p WHERE p.date IN (today, today - 1)) <> 8 THEN
        RAISE EXCEPTION '326 today and yesterday do not have four probe rows each';
    END IF;
END $refreshed$;

DO $probe$
DECLARE
    v_day date := DATE '2026-12-02';
    v_start timestamptz := DATE '2026-12-02'::timestamp AT TIME ZONE 'America/Denver';
    v_end timestamptz := DATE '2026-12-03'::timestamp AT TIME ZONE 'America/Denver';
    probes integer;
    differing integer;
    unaudited integer;
    graded boolean;
BEGIN
    IF EXISTS (SELECT 1 FROM public.fn_climate_frozen_rows(v_start, v_end)) THEN
        RAISE EXCEPTION '326 the check day holds frozen rows';
    END IF;
    WITH readings AS (
        SELECT date_bin('5 minutes', c.ts, v_start) AS bucket, c.temp_avg, c.vpd_avg,
               c.vpd_north, c.vpd_south, c.vpd_east, c.vpd_west
          FROM public.climate c
         WHERE c.greenhouse_id = 'vallery' AND c.ts >= v_start AND c.ts < v_end
    ), house AS (
        SELECT r.bucket
          FROM readings r
         GROUP BY r.bucket
        HAVING count(*) FILTER (WHERE r.temp_avg NOT IN ('NaN', 'Infinity', '-Infinity')) > 0
            OR count(*) FILTER (WHERE r.vpd_avg NOT IN ('NaN', 'Infinity', '-Infinity')) > 0
    ), band AS (
        SELECT h.bucket,
               (SELECT count(DISTINCT s.parameter) FROM public.setpoint_snapshot s
                 WHERE s.zone = 'house' AND s.parameter IN ('band_house_temp_low', 'band_house_temp_high',
                                                            'band_house_vpd_low', 'band_house_vpd_high')
                   AND s.ts >= h.bucket - interval '600 seconds' AND s.ts < h.bucket + interval '5 minutes') AS roles,
               (SELECT s.value FROM public.setpoint_snapshot s
                 WHERE s.zone = 'house' AND s.parameter = 'band_house_vpd_low'
                   AND s.ts >= h.bucket - interval '600 seconds' AND s.ts < h.bucket + interval '5 minutes'
                 ORDER BY s.ts DESC LIMIT 1) AS vpd_low,
               (SELECT s.value FROM public.setpoint_snapshot s
                 WHERE s.zone = 'house' AND s.parameter = 'band_house_vpd_high'
                   AND s.ts >= h.bucket - interval '600 seconds' AND s.ts < h.bucket + interval '5 minutes'
                 ORDER BY s.ts DESC LIMIT 1) AS vpd_high
          FROM house h
    ), means AS (
        SELECT r.bucket, z.probe, avg(z.vpd) FILTER (WHERE z.vpd NOT IN ('NaN', 'Infinity', '-Infinity')) AS vpd
          FROM readings r
         CROSS JOIN LATERAL (VALUES ('north', r.vpd_north), ('south', r.vpd_south),
                                    ('east', r.vpd_east), ('west', r.vpd_west)) z(probe, vpd)
         GROUP BY r.bucket, z.probe
    ), independent AS (
        SELECT p.probe,
               5 * count(*) FILTER (WHERE m.vpd IS NOT NULL AND b.vpd_low <= b.vpd_high) AS graded_min,
               5 * count(*) FILTER (WHERE m.vpd BETWEEN b.vpd_low AND b.vpd_high) AS in_min,
               count(*) FILTER (WHERE m.vpd IS NOT NULL AND b.roles < 4) AS unaudited
          FROM (VALUES ('north'), ('south'), ('east'), ('west')) p(probe)
          LEFT JOIN (means m JOIN band b ON b.bucket = m.bucket) ON m.probe = p.probe
         GROUP BY p.probe
    )
    SELECT count(*),
           count(*) FILTER (WHERE (i.graded_min, i.in_min) IS DISTINCT FROM (d.vpd_graded_min, d.vpd_in_min)),
           sum(i.unaudited), bool_or(i.graded_min > 0)
      INTO probes, differing, unaudited, graded
      FROM independent i
      JOIN public.fn_band_compliance_probe_day(v_day) d ON d.probe = i.probe;
    IF unaudited <> 0 THEN
        RAISE EXCEPTION '326 the check day has % probe buckets without an audit band', unaudited;
    END IF;
    IF probes <> 4 OR differing <> 0 THEN
        RAISE EXCEPTION '326 % of % probes differ from the independent read', differing, probes;
    END IF;
    IF NOT graded THEN
        RAISE EXCEPTION '326 no probe was graded on the check day';
    END IF;
END $probe$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('refresh_login_attests', 'refresh_under_120_s', 'finished_house_days_unchanged',
                               'probe_backfill_at_most_7_days', 'today_and_yesterday_have_probes',
                               'check_day_has_no_frozen_rows', 'check_day_bands_audited',
                               'probe_vpd_minutes_match_independent_read', 'probes_graded'),
    'refreshed_days', current_setting('probe326.days')::integer,
    'refresh_ms', current_setting('probe326.ms')::numeric,
    'all_passed', true)::text;
