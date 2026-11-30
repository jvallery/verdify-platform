-- 323 native checks, run after the migration inside the rolled-back qualification session: the extension is
-- 2.29.2, the compressed hypertables are gone while every compressed chunk stays readable with its hypertable's
-- grants, the background jobs still name live hypertables, and the ingestor's write path stores a reading.
DO $extension$
BEGIN
    IF (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '2.29.2'
    THEN RAISE EXCEPTION '323 left TimescaleDB at another version'; END IF;
    IF EXISTS (SELECT FROM pg_catalog.pg_class c
                WHERE c.relnamespace = '_timescaledb_internal'::regnamespace
                  AND c.relname LIKE '\_compressed\_hypertable\_%')
       OR EXISTS (SELECT FROM _timescaledb_catalog.hypertable WHERE schema_name = '_timescaledb_internal')
    THEN RAISE EXCEPTION '323 left a compressed hypertable behind'; END IF;
END $extension$;

DO $chunks$
DECLARE
    compressed bigint;
    mismatched bigint;
    oldest record;
BEGIN
    -- Every compressed chunk exists, in the internal schema, with its public hypertable's owner and grants.
    SELECT count(*),
           count(*) FILTER (WHERE c.oid IS NULL
                               OR c.relnamespace <> '_timescaledb_internal'::regnamespace
                               OR c.relacl IS DISTINCT FROM parent.relacl
                               OR c.relowner <> parent.relowner)
      INTO compressed, mismatched
      FROM _timescaledb_catalog.compression_settings s
      JOIN _timescaledb_catalog.chunk ch ON ch.relid = s.relid
      JOIN _timescaledb_catalog.hypertable h ON h.id = ch.hypertable_id
      JOIN pg_catalog.pg_class parent ON parent.oid = pg_catalog.format('%I.%I', h.schema_name, h.table_name)::regclass
      LEFT JOIN pg_catalog.pg_class c ON c.oid = s.compress_relid
     WHERE s.compress_relid IS NOT NULL;
    IF compressed = 0 OR mismatched <> 0
    THEN RAISE EXCEPTION '323 compressed chunks: % of % do not match their hypertable', mismatched, compressed; END IF;
    -- The oldest compressed climate chunk still reads.
    SELECT range_start, range_end INTO oldest
      FROM timescaledb_information.chunks
     WHERE hypertable_schema = 'public' AND hypertable_name = 'climate' AND is_compressed
     ORDER BY range_start LIMIT 1;
    IF oldest IS NULL OR NOT EXISTS (SELECT FROM public.climate WHERE ts >= oldest.range_start AND ts < oldest.range_end)
    THEN RAISE EXCEPTION '323 cannot read the oldest compressed climate chunk'; END IF;
    IF NOT EXISTS (SELECT FROM timescaledb_information.jobs WHERE proc_name = 'policy_compression')
       OR EXISTS (SELECT FROM timescaledb_information.jobs
                   WHERE hypertable_name IS NOT NULL
                     AND to_regclass(pg_catalog.format('%I.%I', hypertable_schema, hypertable_name)) IS NULL)
    THEN RAISE EXCEPTION '323 background jobs lost their hypertables'; END IF;
END $chunks$;

-- The real ingestor role writes a reading through the production source-event entry point.
SELECT set_config('verdify.q323_ts', (date_trunc('second', clock_timestamp()) + interval '0.323323 second')::text, false);
SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;
DO $ingestor$
DECLARE
    t timestamptz := current_setting('verdify.q323_ts')::timestamptz;
    readings jsonb := '{"soil_moisture_west":19.3,"soil_temp_west":73.04}'::jsonb;
BEGIN
    IF public.fn_record_climate_source_event(gen_random_uuid(), t, 'vallery', gen_random_uuid(), 0,
            readings, jsonb_build_object('qualification', '323')) IS NOT TRUE
    THEN RAISE EXCEPTION '323 ingestor could not record a climate event'; END IF;
    IF NOT EXISTS (SELECT FROM public.climate AS c
                    WHERE ts = t AND greenhouse_id = 'vallery' AND to_jsonb(c) @> readings)
    THEN RAISE EXCEPTION '323 did not store the reading'; END IF;
END $ingestor$;
RESET SESSION AUTHORIZATION;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('extension_is_2_29_2_without_compressed_hypertables',
                               'compressed_chunks_keep_hypertable_grants_and_read', 'jobs_name_live_hypertables',
                               'ingestor_source_event_stores_a_reading'),
    'all_passed', true)::text;
