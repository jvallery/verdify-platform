-- Checks of migration 342 on a disposable copy of production (scripts/qualify-migration-successor.py). They run after
-- the migration and in its transaction, which is rolled back. The writers get only what the ledgers already hold, and
-- one day of the daily record is stored again to see that it stays the same.
SELECT set_config('verdify_qualify.checks_began', clock_timestamp()::text, true);

-- The oldest and the newest event that stayed come once more. Two writers answer false. The two for the equipment
-- answer with the time at which the row was stored first.
DO $repeats$
DECLARE
    c public.climate_source_events;
    o public.observational_source_events;
    s public.equipment_counter_samples;
    r public.equipment_state_source_receipts;
    v_stored timestamptz;
BEGIN
    FOR c IN (SELECT * FROM pg_temp.keep_climate_source_events ORDER BY accepted_at LIMIT 1)
             UNION ALL (SELECT * FROM pg_temp.keep_climate_source_events ORDER BY accepted_at DESC LIMIT 1)
    LOOP
        IF public.fn_record_climate_source_event(c.event_id, c.source_ts, c.greenhouse_id,
            c.source_runtime_instance_id, c.source_connection_generation, c.climate_payload, c.sample_provenance)
        THEN RAISE EXCEPTION 'the climate event of % was stored twice', c.accepted_at; END IF;
    END LOOP;
    FOR o IN (SELECT * FROM pg_temp.keep_observational_source_events ORDER BY accepted_at LIMIT 1)
             UNION ALL (SELECT * FROM pg_temp.keep_observational_source_events ORDER BY accepted_at DESC LIMIT 1)
    LOOP
        IF public.fn_record_observational_source_event(o.event_id, o.kind, o.source_ts, o.greenhouse_id,
            o.source_runtime_instance_id, o.source_connection_generation, o.event_payload)
        THEN RAISE EXCEPTION 'the observational event of % was stored twice', o.accepted_at; END IF;
    END LOOP;
    FOR s IN (SELECT * FROM pg_temp.keep_equipment_counter_samples ORDER BY recorded_at LIMIT 1)
             UNION ALL (SELECT * FROM pg_temp.keep_equipment_counter_samples ORDER BY recorded_at DESC LIMIT 1)
    LOOP
        SELECT f.recorded_at INTO v_stored FROM public.fn_record_equipment_counter_sample(s.sample_id,
            s.source_observed_at, s.greenhouse_id, s.device_id, s.stream, s.native_value, s.native_unit,
            s.counter_reset_epoch_id, s.device_uptime_seconds, s.source_runtime_instance_id,
            s.source_connection_generation, s.firmware_revision) AS f;
        IF v_stored IS DISTINCT FROM s.recorded_at THEN
            RAISE EXCEPTION 'the counter sample of % was stored twice', s.recorded_at;
        END IF;
    END LOOP;
    FOR r IN (SELECT * FROM pg_temp.keep_equipment_state_source_receipts ORDER BY recorded_at LIMIT 1)
             UNION ALL (SELECT * FROM pg_temp.keep_equipment_state_source_receipts ORDER BY recorded_at DESC LIMIT 1)
    LOOP
        SELECT f.recorded_at INTO v_stored FROM public.fn_record_equipment_state_source_receipt(r.receipt_id,
            r.source_observed_through, r.greenhouse_id, r.device_id, convert_from(r.events_canonical, 'UTF8')::jsonb,
            r.gap_requested, r.source_runtime_instance_id, r.source_connection_generation, r.firmware_revision) AS f;
        IF v_stored IS DISTINCT FROM r.recorded_at THEN
            RAISE EXCEPTION 'the receipt of % was stored twice', r.recorded_at;
        END IF;
    END LOOP;
END $repeats$;

-- The daily job finds nothing more to delete, and every row that was set aside is back.
CALL public.trim_source_ledgers_job(0, NULL);
DO $rows$
DECLARE
    v_ledger text;
    v_clock text;
    v_kept bigint;
    v_rows bigint;
    v_older bigint;
BEGIN
    FOR v_ledger, v_clock IN SELECT t, c FROM (VALUES
        ('equipment_counter_samples', 'recorded_at'), ('equipment_state_source_receipts', 'recorded_at'),
        ('climate_source_events', 'accepted_at'), ('observational_source_events', 'accepted_at')) AS ledgers(t, c)
    LOOP
        EXECUTE format('SELECT count(*) FROM pg_temp.%I', 'keep_' || v_ledger) INTO v_kept;
        EXECUTE format('SELECT count(*), count(*) FILTER (WHERE %I < now() - interval ''35 days'') FROM public.%I',
            v_clock, v_ledger) INTO v_rows, v_older;
        IF v_rows <> v_kept OR v_older <> 0 THEN
            RAISE EXCEPTION '% holds % rows of the % that stay, % of them too old', v_ledger, v_rows, v_kept, v_older;
        END IF;
    END LOOP;
    IF (SELECT array_agg(schedule_interval) FROM timescaledb_information.jobs
         WHERE proc_schema = 'public' AND proc_name = 'trim_source_ledgers_job' AND scheduled
           AND (initial_start AT TIME ZONE 'UTC')::time = '10:45') IS DISTINCT FROM ARRAY[interval '1 day'] THEN
        RAISE EXCEPTION 'the daily job is not scheduled once a day at 10:45 UTC';
    END IF;
END $rows$;

-- The day 31 days back keeps its relay figures and its share of counter samples, and the day 34 days back is refused.
-- For the two days in between it depends on the hour and on a change of the clock.
DO $record$
DECLARE
    v_day constant date := (now() AT TIME ZONE 'America/Denver')::date - 31;
    v_before jsonb;
    v_after jsonb;
BEGIN
    SELECT jsonb_agg(to_jsonb(d) - 'computed_at' ORDER BY d.equipment)
           || to_jsonb((SELECT r.counter_sample_pct FROM public.daily_record r WHERE r.date = v_day)) INTO v_before
      FROM public.daily_relay_record d WHERE d.date = v_day;
    PERFORM public.fn_daily_record_store(v_day);
    SELECT jsonb_agg(to_jsonb(d) - 'computed_at' ORDER BY d.equipment)
           || to_jsonb((SELECT r.counter_sample_pct FROM public.daily_record r WHERE r.date = v_day)) INTO v_after
      FROM public.daily_relay_record d WHERE d.date = v_day;
    IF v_before IS NULL OR v_before IS DISTINCT FROM v_after THEN
        RAISE EXCEPTION 'storing % again changed its figures from % to %', v_day, v_before, v_after;
    END IF;
    BEGIN
        PERFORM public.fn_daily_record_store(v_day - 3);
        RAISE EXCEPTION '% was stored again without all of its samples', v_day - 3;
    EXCEPTION WHEN invalid_parameter_value THEN
        NULL;
    END;
END $record$;

-- Only the owner reads the statistics and the ledgers, and the equipment collector reads nothing in public. The unused
-- roles agent and agent_ro stay in this version. They read everything through pg_read_all_data, as before, nobody can
-- log in with them, and they may write nothing here.
DO $rights$
DECLARE
    v_found text;
BEGIN
    PERFORM count(*) FROM public.pg_stat_statements;
    SELECT string_agg(r.rolname || ' ' || c.relname, ', ') INTO v_found
      FROM pg_roles r CROSS JOIN pg_class c
     WHERE NOT r.rolsuper AND r.oid <> c.relowner AND r.rolname !~ '^pg_'
       AND c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v', 'm', 'p', 'f')
       AND (c.relname IN ('pg_stat_statements', 'pg_stat_statements_info', 'equipment_counter_samples',
                          'equipment_state_source_receipts', 'climate_source_events', 'observational_source_events')
            OR r.rolname = 'verdify_experiment_v2_equipment_source_collector_login')
       AND has_table_privilege(r.oid, c.oid,
                               CASE WHEN r.rolname IN ('agent', 'agent_ro') AND NOT r.rolcanlogin
                                    THEN 'INSERT, UPDATE, DELETE, TRUNCATE'
                                    ELSE 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE' END);
    IF v_found IS NOT NULL THEN RAISE EXCEPTION 'unexpected rights: %', v_found; END IF;
END $rights$;

-- The start-up check of each login passes.
DO $logins$
DECLARE
    v_login text;
    v_check text;
    v_passed boolean;
BEGIN
    FOR v_login, v_check IN SELECT l, c FROM (VALUES
        ('verdify_api_runtime_login', 'public.fn_runtime_attest_ordinary_login()'),
        ('verdify_ingestor_runtime_login', 'public.fn_runtime_attest_ordinary_login()'),
        ('verdify_mcp_runtime_login', 'public.fn_mcp_runtime_attest_ordinary_login()'),
        ('verdify_dashboard_runtime_login', 'verdify_dashboard_runtime.fn_attest_login()'),
        ('verdify_matview_refresh_runtime_login', 'verdify_matview_refresh_runtime.fn_attest_login()')) AS checks(l, c)
    LOOP
        EXECUTE format('SET LOCAL SESSION AUTHORIZATION %I', v_login);
        EXECUTE 'SELECT ' || v_check INTO v_passed;
        IF v_passed IS NOT TRUE THEN RAISE EXCEPTION '% fails its start-up check', v_login; END IF;
    END LOOP;
    EXECUTE 'RESET SESSION AUTHORIZATION';
END $logins$;

-- Beside the checks: the rows and the size of each ledger, how often the daily record used the new index, and the
-- seconds from the first lock to these checks. They include the seconds of 341 when it ran in the same transaction.
SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array(
        'the_oldest_and_newest_event_of_each_ledger_are_refused_as_repeats',
        'every_row_of_35_days_is_back_and_nothing_older',
        'the_daily_job_runs_once_a_day_and_deletes_nothing_more',
        'a_day_31_back_keeps_its_figures_and_a_day_34_back_is_refused',
        'only_the_owner_reads_the_statistics_and_the_ledgers',
        'every_login_passes_its_check'),
    'ledgers', (SELECT json_object_agg(c.relname, json_build_object(
                    'rows', c.reltuples::bigint, 'mb', round(pg_total_relation_size(c.oid) / 1048576.0)))
                  FROM pg_class c WHERE c.oid IN (
                    'public.equipment_counter_samples'::regclass, 'public.equipment_state_source_receipts'::regclass,
                    'public.climate_source_events'::regclass, 'public.observational_source_events'::regclass)),
    'scans_of_the_new_index', pg_stat_get_xact_numscans('public.idx_equipment_counter_samples_observed'::regclass),
    'seconds_before_these_checks', round(extract(epoch FROM
        current_setting('verdify_qualify.checks_began')::timestamptz - now())),
    'seconds_of_341', (SELECT round(duration_ms / 1000.0) FROM public.schema_migrations
                        WHERE source = 'db/migrations' AND seq = 341),
    'all_passed', true)::text;
