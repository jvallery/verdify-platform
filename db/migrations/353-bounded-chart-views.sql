-- 353: Bound chart reads before aggregation and window functions.
-- Replacing in place preserves dependent views, column types and ACLs.
-- Restore the previous definitions in a forward migration if needed.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=352 AND filename='db/migrations/352-chart-state-projections.sql'
            AND sha256='c9a15f9a841f9bfdd19b7c786c38e29360364453436ff5392f0610efdc93484c'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>352)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '88bcdc7576d983eac531029deea2cddfedfc84795ceb3f583c798b20eba6bb4b'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '90d5b484a9f2ff8e9eb852ecaf9ec0693db225773ae38676216b8db0240e1796'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '353 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- Include the previous 30 whole local days and today. Truncating at local
-- midnight keeps both sides of a daylight saving change in the right day.
CREATE OR REPLACE VIEW public.v_dif AS
SELECT
    date_trunc('day', ts AT TIME ZONE 'America/Denver') AS date,
    ROUND(AVG(CASE
        WHEN EXTRACT(HOUR FROM ts AT TIME ZONE 'America/Denver') BETWEEN 7 AND 18
        THEN temp_avg END)::numeric, 2) AS day_avg_temp,
    ROUND(AVG(CASE
        WHEN EXTRACT(HOUR FROM ts AT TIME ZONE 'America/Denver') NOT BETWEEN 7 AND 18
        THEN temp_avg END)::numeric, 2) AS night_avg_temp,
    ROUND((AVG(CASE
        WHEN EXTRACT(HOUR FROM ts AT TIME ZONE 'America/Denver') BETWEEN 7 AND 18
        THEN temp_avg END) -
      AVG(CASE
        WHEN EXTRACT(HOUR FROM ts AT TIME ZONE 'America/Denver') NOT BETWEEN 7 AND 18
        THEN temp_avg END))::numeric, 2) AS dif
FROM public.climate
WHERE ts >= (((now() AT TIME ZONE 'America/Denver')::date - 30)::timestamp AT TIME ZONE 'America/Denver')
      AND ts <= now()
      AND temp_avg IS NOT NULL
GROUP BY 1
ORDER BY 1;

CREATE OR REPLACE VIEW public.v_dew_point_risk AS
WITH raw AS (
    SELECT
        ts,
        (ts AT TIME ZONE 'America/Denver')::date AS local_date,
        (temp_avg - dew_point) AS margin_f
    FROM public.climate
    WHERE ts >= (((now() AT TIME ZONE 'America/Denver')::date - 30)::timestamp AT TIME ZONE 'America/Denver')
      AND ts <= now()
      AND temp_avg IS NOT NULL
      AND dew_point IS NOT NULL
),
samples AS (
    SELECT
        ts,
        local_date,
        margin_f,
        lead(ts) OVER (PARTITION BY local_date ORDER BY ts) AS next_ts
    FROM raw
),
durations AS (
    SELECT
        local_date AS date,
        margin_f,
        LEAST(
            GREATEST(
                EXTRACT(EPOCH FROM (
                    COALESCE(
                        next_ts,
                        LEAST(now(), ((local_date + 1)::timestamp AT TIME ZONE 'America/Denver'))
                    ) - ts
                )),
                0
            ),
            300
        ) / 3600.0 AS hours_observed
    FROM samples
)
SELECT
    date,
    round(min(margin_f)::numeric, 1) AS min_margin_f,
    round(avg(margin_f)::numeric, 1) AS avg_margin_f,
    round(COALESCE(sum(hours_observed) FILTER (WHERE margin_f < 5), 0)::numeric, 1) AS risk_hours,
    round(COALESCE(sum(hours_observed) FILTER (WHERE margin_f < 3), 0)::numeric, 1) AS critical_hours
FROM durations
GROUP BY date
ORDER BY date;

-- Give lag and overlap calculations an extra day of transition history,
-- then discard older starts before pairing and metering each run.
CREATE OR REPLACE VIEW public.v_irrigation_fertigation_runs AS
WITH raw AS (
    SELECT e.equipment,
           e.ts,
           e.state,
           lag(e.state) OVER (PARTITION BY e.equipment ORDER BY e.ts) AS prev_state
      FROM public.equipment_state e
     WHERE e.ts BETWEEN now() - interval '31 days' AND now()
       AND e.equipment IN (
           'drip_wall_fert',
           'drip_wall',
           'mister_south_fert',
           'mister_south',
           'mister_west_fert',
           'mister_west',
           'drip_center_fert',
           'drip_center',
           'fert_master_valve',
           'water_flowing'
     )
),
changes AS (
    SELECT equipment, ts, state
      FROM raw
     WHERE prev_state IS NULL OR prev_state IS DISTINCT FROM state
),
intervals AS (
    SELECT equipment,
           ts AS start_ts,
           lead(ts) OVER (PARTITION BY equipment ORDER BY ts) AS end_ts,
           state
      FROM changes
),
on_intervals AS (
    SELECT equipment, start_ts, end_ts
      FROM intervals
     WHERE state IS TRUE
       AND end_ts IS NOT NULL
       AND end_ts > start_ts
),
fert_map(fert_relay, flush_relay, zone_path, serves_zones, schedule_id, expected_fert_min, expected_flush_min) AS (
    VALUES
        ('drip_wall_fert', 'drip_wall', 'wall_shared', ARRAY['south','west']::text[], 'wall_shared', 6, 2),
        ('mister_south_fert', 'mister_south', 'south_wall_mister', ARRAY['south']::text[], 'wall_shared', 6, 2),
        ('mister_west_fert', 'mister_west', 'west_wall_mister', ARRAY['west']::text[], 'wall_shared', 6, 2),
        ('drip_center_fert', 'drip_center', 'center', ARRAY['center']::text[], 'center', 6, 2)
),
fert_jobs AS (
    SELECT
        f.fert_relay,
        f.flush_relay,
        f.zone_path,
        f.serves_zones,
        f.schedule_id,
        f.expected_fert_min,
        f.expected_flush_min,
        oi.start_ts AS fert_start,
        oi.end_ts AS fert_end
      FROM on_intervals oi
      JOIN fert_map f ON f.fert_relay = oi.equipment
     WHERE oi.start_ts >= now() - interval '30 days'
),
paired AS (
    SELECT fj.*,
           fl.start_ts AS flush_start,
           fl.end_ts AS flush_end
      FROM fert_jobs fj
      LEFT JOIN LATERAL (
          SELECT oi.start_ts, oi.end_ts
            FROM on_intervals oi
           WHERE oi.equipment = fj.flush_relay
             AND oi.start_ts >= fj.fert_end - interval '30 seconds'
             AND oi.start_ts <= fj.fert_end + interval '10 minutes'
           ORDER BY oi.start_ts
           LIMIT 1
      ) fl ON true
),
measured AS (
    SELECT
        p.*,
        COALESCE(p.flush_end, p.fert_end) AS run_end,
        master.overlap_min AS fert_master_overlap_min,
        water.overlap_min AS water_flowing_overlap_min,
        meter.samples AS meter_samples,
        meter.min_total_gal,
        meter.max_total_gal,
        CASE
          WHEN meter.samples >= 2
          THEN greatest(0.0, meter.max_total_gal - meter.min_total_gal)
        END AS meter_delta_gal,
        meter.avg_flow_gpm,
        meter.max_flow_gpm
      FROM paired p
      LEFT JOIN LATERAL (
          SELECT round((sum(extract(epoch FROM least(m.end_ts, p.fert_end) - greatest(m.start_ts, p.fert_start))) / 60.0)::numeric, 2)::double precision AS overlap_min
            FROM on_intervals m
           WHERE m.equipment = 'fert_master_valve'
             AND m.start_ts < p.fert_end
             AND m.end_ts > p.fert_start
      ) master ON true
      LEFT JOIN LATERAL (
          SELECT round((sum(extract(epoch FROM least(w.end_ts, COALESCE(p.flush_end, p.fert_end)) - greatest(w.start_ts, p.fert_start))) / 60.0)::numeric, 2)::double precision AS overlap_min
            FROM on_intervals w
           WHERE w.equipment = 'water_flowing'
             AND w.start_ts < COALESCE(p.flush_end, p.fert_end)
             AND w.end_ts > p.fert_start
      ) water ON true
      LEFT JOIN LATERAL (
          SELECT stats.samples,
                 first_sample.water_total_gal AS min_total_gal,
                 last_sample.water_total_gal AS max_total_gal,
                 stats.avg_flow_gpm,
                 stats.max_flow_gpm
            FROM (
                SELECT count(*)::int AS samples,
                       avg(c.flow_gpm) AS avg_flow_gpm,
                       max(c.flow_gpm) AS max_flow_gpm
                  FROM public.climate c
                 WHERE c.ts >= p.fert_start - interval '30 seconds'
                   AND c.ts <= COALESCE(p.flush_end, p.fert_end) + interval '90 seconds'
                   AND c.water_total_gal IS NOT NULL
                   AND c.water_total_gal > 0
            ) stats
            LEFT JOIN LATERAL (
                SELECT c.water_total_gal
                  FROM public.climate c
                 WHERE c.ts >= p.fert_start - interval '30 seconds'
                   AND c.ts <= COALESCE(p.flush_end, p.fert_end) + interval '90 seconds'
                   AND c.water_total_gal IS NOT NULL
                   AND c.water_total_gal > 0
                 ORDER BY c.ts ASC
                 LIMIT 1
            ) first_sample ON true
            LEFT JOIN LATERAL (
                SELECT c.water_total_gal
                  FROM public.climate c
                 WHERE c.ts >= p.fert_start - interval '30 seconds'
                   AND c.ts <= COALESCE(p.flush_end, p.fert_end) + interval '90 seconds'
                   AND c.water_total_gal IS NOT NULL
                   AND c.water_total_gal > 0
                 ORDER BY c.ts DESC
                 LIMIT 1
            ) last_sample ON true
      ) meter ON true
),
flagged AS (
    SELECT
        md5(fert_relay || '|' || fert_start::text) AS run_id,
        (fert_start AT TIME ZONE 'America/Denver')::date AS day,
        zone_path,
        serves_zones,
        schedule_id,
        fert_relay,
        flush_relay,
        fert_start,
        fert_end,
        round((extract(epoch FROM (fert_end - fert_start)) / 60.0)::numeric, 2)::double precision AS fert_duration_min,
        flush_start,
        flush_end,
        CASE WHEN flush_start IS NOT NULL AND flush_end IS NOT NULL
             THEN round((extract(epoch FROM (flush_end - flush_start)) / 60.0)::numeric, 2)::double precision
        END AS flush_duration_min,
        fert_start AS run_start,
        run_end,
        round((extract(epoch FROM (run_end - fert_start)) / 60.0)::numeric, 2)::double precision AS total_duration_min,
        expected_fert_min,
        expected_flush_min,
        COALESCE(fert_master_overlap_min, 0.0) AS fert_master_overlap_min,
        COALESCE(water_flowing_overlap_min, 0.0) AS water_flowing_overlap_min,
        meter_samples,
        min_total_gal,
        max_total_gal,
        meter_delta_gal,
        avg_flow_gpm,
        max_flow_gpm,
        array_remove(ARRAY[
            CASE WHEN flush_start IS NULL THEN 'missing_flush' END,
            CASE WHEN COALESCE(fert_master_overlap_min, 0.0) < greatest(0.5, (extract(epoch FROM (fert_end - fert_start)) / 60.0) * 0.95)
                 THEN 'low_master_overlap' END,
            CASE WHEN meter_samples IS NULL OR meter_samples < 2 THEN 'meter_sparse' END,
            CASE WHEN meter_samples >= 2 AND COALESCE(meter_delta_gal, 0.0) <= 0.0 THEN 'zero_meter_delta' END
        ], NULL) AS quality_flags
      FROM measured
)
SELECT *,
       CASE WHEN array_length(quality_flags, 1) IS NULL
            THEN 'ok'
            ELSE array_to_string(quality_flags, ',')
       END AS quality_flag
  FROM flagged
 ORDER BY fert_start DESC, fert_relay;

-- Last-valid timestamps expire after 30 days. This exceeds the longest
-- stale threshold (seven days), while keeping all 24-hour statistics intact.
-- Keep a missing signal visible even when the latest sample has expired.
CREATE OR REPLACE VIEW public.v_irrigation_sensor_feedback_status AS
WITH latest AS (
    SELECT ts,
           soil_moisture_south_1,
           soil_temp_south_1,
           soil_ec_south_1,
           soil_moisture_south_2,
           soil_temp_south_2,
           moisture_center,
           ph_runoff_center,
           ec_runoff_center
      FROM public.climate
     WHERE ts BETWEEN now() - interval '30 days' AND now()
     ORDER BY ts DESC
     LIMIT 1
),
windowed AS (
    SELECT
        count(*) FILTER (WHERE ts >= now() - interval '24 hours') AS samples_24h,
        count(*) FILTER (WHERE ts >= now() - interval '24 hours' AND soil_moisture_south_1 IS NOT NULL) AS south_1_samples_24h,
        count(*) FILTER (WHERE ts >= now() - interval '24 hours' AND soil_moisture_south_1 > 0 AND soil_moisture_south_1 <= 100) AS south_1_positive_24h,
        min(soil_moisture_south_1) FILTER (WHERE ts >= now() - interval '24 hours') AS south_1_min_24h,
        max(soil_moisture_south_1) FILTER (WHERE ts >= now() - interval '24 hours') AS south_1_max_24h,
        max(ts) FILTER (WHERE soil_moisture_south_1 > 0 AND soil_moisture_south_1 <= 100) AS south_1_moisture_last_positive_ts,
        max(ts) FILTER (WHERE soil_ec_south_1 > 0) AS south_1_ec_last_positive_ts,
        count(*) FILTER (WHERE ts >= now() - interval '24 hours' AND soil_moisture_south_2 IS NOT NULL) AS south_2_samples_24h,
        count(*) FILTER (WHERE ts >= now() - interval '24 hours' AND soil_moisture_south_2 > 0 AND soil_moisture_south_2 <= 100) AS south_2_positive_24h,
        min(soil_moisture_south_2) FILTER (WHERE ts >= now() - interval '24 hours') AS south_2_min_24h,
        max(soil_moisture_south_2) FILTER (WHERE ts >= now() - interval '24 hours') AS south_2_max_24h,
        max(ts) FILTER (WHERE soil_moisture_south_2 > 0 AND soil_moisture_south_2 <= 100) AS south_2_last_positive_ts,
        max(ts) FILTER (WHERE moisture_center >= 0 AND moisture_center <= 100) AS center_moisture_last_valid_ts,
        max(ts) FILTER (WHERE ph_runoff_center >= 0 AND ph_runoff_center <= 14) AS center_ph_last_valid_ts,
        max(ts) FILTER (WHERE ec_runoff_center >= 0) AS center_ec_last_valid_ts
      FROM public.climate
     WHERE ts BETWEEN now() - interval '30 days' AND now()
)
SELECT
    'south_soil_probe_1'::text AS feedback_key,
    'south'::text AS zone,
    'soil_moisture_south_1'::text AS signal,
    latest.ts AS last_sample_ts,
    latest.soil_moisture_south_1 AS latest_value,
    CASE
      WHEN windowed.south_1_samples_24h = 0 THEN 'missing'
      WHEN windowed.south_1_positive_24h = 0 THEN 'stuck_zero'
      ELSE 'ok'
    END AS status,
    jsonb_build_object(
      'samples_24h', windowed.south_1_samples_24h,
      'positive_samples_24h', windowed.south_1_positive_24h,
      'min_24h', windowed.south_1_min_24h,
      'max_24h', windowed.south_1_max_24h,
      'last_positive_ts', windowed.south_1_moisture_last_positive_ts,
      'soil_temp_south_1', latest.soil_temp_south_1,
      'soil_ec_south_1', latest.soil_ec_south_1,
      'soil_ec_south_1_last_positive_ts', windowed.south_1_ec_last_positive_ts,
      'south_2_reference_samples_24h', windowed.south_2_samples_24h,
      'south_2_reference_positive_samples_24h', windowed.south_2_positive_24h,
      'south_2_reference_min_24h', windowed.south_2_min_24h,
      'south_2_reference_max_24h', windowed.south_2_max_24h,
      'south_2_reference_last_positive_ts', windowed.south_2_last_positive_ts,
      'soil_moisture_south_2_reference', latest.soil_moisture_south_2,
      'soil_temp_south_2_reference', latest.soil_temp_south_2
    ) AS details,
    CASE
      WHEN windowed.south_1_positive_24h = 0
       AND windowed.south_2_positive_24h > 0
       AND latest.soil_temp_south_1 IS NOT NULL
        THEN 'Repair or replace south SEN0601/address-7 probe; south_1 temperature and nearby south_2 moisture are updating, so prioritize probe/media contact or channel failure over shared ingestion. Last positive timestamps are in details.'
      ELSE 'Repair or replace south SEN0601/address-7 probe; verify nonzero response after irrigation. Last positive timestamps are in details.'
    END::text AS required_action
  FROM windowed LEFT JOIN latest ON true
UNION ALL
SELECT
    'center_root_zone_moisture'::text,
    'center'::text,
    'moisture_center'::text,
    windowed.center_moisture_last_valid_ts,
    latest.moisture_center,
    CASE
      WHEN latest.moisture_center IS NOT NULL AND NOT (latest.moisture_center >= 0 AND latest.moisture_center <= 100) THEN 'invalid'
      WHEN windowed.center_moisture_last_valid_ts IS NULL THEN 'missing'
      WHEN windowed.center_moisture_last_valid_ts < now() - interval '24 hours' THEN 'stale'
      ELSE 'ok'
    END,
    jsonb_build_object('last_valid_sample_ts', windowed.center_moisture_last_valid_ts, 'latest_raw_value', latest.moisture_center),
    'Install/map center root-zone moisture sensor.'::text
  FROM windowed LEFT JOIN latest ON true
UNION ALL
SELECT
    'center_runoff_ph'::text,
    'center'::text,
    'ph_runoff_center'::text,
    windowed.center_ph_last_valid_ts,
    latest.ph_runoff_center,
    CASE
      WHEN latest.ph_runoff_center IS NOT NULL AND NOT (latest.ph_runoff_center >= 0 AND latest.ph_runoff_center <= 14) THEN 'invalid'
      WHEN windowed.center_ph_last_valid_ts IS NULL THEN 'missing'
      WHEN windowed.center_ph_last_valid_ts < now() - interval '7 days' THEN 'stale'
      ELSE 'ok'
    END,
    jsonb_build_object('last_valid_sample_ts', windowed.center_ph_last_valid_ts, 'latest_raw_value', latest.ph_runoff_center),
    'Install/map center runoff pH feedback.'::text
  FROM windowed LEFT JOIN latest ON true
UNION ALL
SELECT
    'center_runoff_ec'::text,
    'center'::text,
    'ec_runoff_center'::text,
    windowed.center_ec_last_valid_ts,
    latest.ec_runoff_center,
    CASE
      WHEN latest.ec_runoff_center IS NOT NULL AND latest.ec_runoff_center < 0 THEN 'invalid'
      WHEN windowed.center_ec_last_valid_ts IS NULL THEN 'missing'
      WHEN windowed.center_ec_last_valid_ts < now() - interval '7 days' THEN 'stale'
      ELSE 'ok'
    END,
    jsonb_build_object('last_valid_sample_ts', windowed.center_ec_last_valid_ts, 'latest_raw_value', latest.ec_runoff_center),
    'Install/map center runoff EC feedback.'::text
  FROM windowed LEFT JOIN latest ON true
ORDER BY zone, signal;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
    THEN RAISE EXCEPTION '353 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '353 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '353 missing ingestor receipt'; END IF;
END $successor$;
