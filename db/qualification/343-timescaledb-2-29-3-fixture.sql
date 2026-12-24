-- Checks of migration 343 on a disposable copy of production that runs the new database image
-- (scripts/qualify-migration-successor.py --copy-image). They run after the migration and in its transaction, which is
-- rolled back. The scheduler of TimescaleDB does not run on a copy: tests/test_dashboard_db_scheduled_jobs.py runs jobs
-- on the same two versions.
DO $extensions$
BEGIN
    IF (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '2.29.3'
        OR (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'vector') IS DISTINCT FROM '0.8.7'
    THEN RAISE EXCEPTION '343 left an extension at another version'; END IF;
    -- A function that still names the old library fails as soon as an image comes without that library.
    IF EXISTS (SELECT FROM pg_catalog.pg_proc
                WHERE probin LIKE '$libdir/timescaledb-%'
                  AND probin NOT IN ('$libdir/timescaledb-2.29.3', '$libdir/timescaledb-tsl-2.29.3'))
    THEN RAISE EXCEPTION '343 left a function that names another library of TimescaleDB'; END IF;
END $extensions$;

-- The database has no other GIN index than the two that 343 builds again, and each gives every row that its table has.
-- Every array contains the empty array, and every object the empty object, so each search reads the whole index.
DO $indexes$
DECLARE
    v_stored bigint;
    v_found bigint;
BEGIN
    IF (SELECT array_agg(c.relname::text ORDER BY c.relname)
          FROM pg_catalog.pg_index i
          JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
          JOIN pg_catalog.pg_am a ON a.oid = c.relam
         WHERE a.amname = 'gin' AND i.indisvalid AND i.indisready)
       IS DISTINCT FROM ARRAY['idx_plan_journal_climate_intents', 'idx_plan_journal_structured']
    THEN RAISE EXCEPTION '343: the valid GIN indexes are not the two that it builds again'; END IF;
    SELECT count(*) FILTER (WHERE jsonb_typeof(climate_intents) = 'array')
         + count(*) FILTER (WHERE jsonb_typeof(hypothesis_structured) = 'object') INTO v_stored FROM public.plan_journal;
    PERFORM set_config('enable_seqscan', 'off', true), set_config('enable_indexscan', 'off', true);
    SELECT (SELECT count(*) FROM public.plan_journal WHERE climate_intents @> '[]')
         + (SELECT count(*) FROM public.plan_journal WHERE hypothesis_structured @> '{}') INTO v_found;
    PERFORM set_config('enable_seqscan', 'on', true), set_config('enable_indexscan', 'on', true);
    IF v_stored = 0 OR v_found <> v_stored
    THEN RAISE EXCEPTION '343: the GIN indexes give % rows, the table holds %', v_found, v_stored; END IF;
END $indexes$;

-- Every job of a hypertable still names one that exists, and the oldest compressed chunk of climate still reads.
DO $jobs$
DECLARE
    oldest record;
BEGIN
    IF NOT EXISTS (SELECT FROM timescaledb_information.jobs WHERE proc_name = 'policy_compression')
        OR NOT EXISTS (SELECT FROM timescaledb_information.jobs WHERE proc_name = 'policy_retention')
        OR EXISTS (SELECT FROM timescaledb_information.jobs
                    WHERE hypertable_name IS NOT NULL
                      AND to_regclass(pg_catalog.format('%I.%I', hypertable_schema, hypertable_name)) IS NULL)
    THEN RAISE EXCEPTION '343: the background jobs lost their hypertables'; END IF;
    SELECT range_start, range_end INTO oldest
      FROM timescaledb_information.chunks
     WHERE hypertable_schema = 'public' AND hypertable_name = 'climate' AND is_compressed
     ORDER BY range_start LIMIT 1;
    IF oldest IS NULL OR NOT EXISTS (SELECT FROM public.climate WHERE ts >= oldest.range_start AND ts < oldest.range_end)
    THEN RAISE EXCEPTION '343 cannot read the oldest compressed climate chunk'; END IF;
END $jobs$;

-- The login of the ingestor stores a reading the way the ingestor does.
SELECT set_config('verdify.q343_ts', (date_trunc('second', clock_timestamp()) + interval '0.343343 second')::text, false);
SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;
DO $ingestor$
DECLARE
    t timestamptz := current_setting('verdify.q343_ts')::timestamptz;
    readings jsonb := '{"soil_moisture_west":19.3,"soil_temp_west":73.04}'::jsonb;
BEGIN
    IF public.fn_record_climate_source_event(gen_random_uuid(), t, 'vallery', gen_random_uuid(), 0,
            readings, jsonb_build_object('qualification', '343')) IS NOT TRUE
    THEN RAISE EXCEPTION '343: the ingestor could not record a climate event'; END IF;
    IF NOT EXISTS (SELECT FROM public.climate AS c
                    WHERE ts = t AND greenhouse_id = 'vallery' AND to_jsonb(c) @> readings)
    THEN RAISE EXCEPTION '343 did not store the reading'; END IF;
END $ingestor$;
RESET SESSION AUTHORIZATION;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('extensions_and_their_functions_are_at_the_new_versions',
                               'gin_indexes_give_every_row', 'jobs_name_live_hypertables_and_old_chunks_read',
                               'ingestor_source_event_stores_a_reading'),
    'all_passed', true)::text;
