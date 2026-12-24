-- 342 (#2204): the four ledgers of the ingestor keep 35 days, and the database keeps a record of its slow queries.
-- The ingestor sends a reading again when it does not know whether the database stored it. A ledger remembers every
-- reading by its UUID, so a repeat is not stored a second time. A repeat waits at the head of the ingestor's queue: it
-- comes seconds later, or after the outage that caused it, or at most two weeks later when the volume of the queue was
-- put back from its oldest copy. 35 days are more than enough. They count from the moment the database accepted a row.
-- - The older rows are in an archive, which docs/runbooks/drop-archives.md records. This file refuses to run when the
--   numbers of the archive do not fit the ledgers.
-- - A DELETE does not make a file smaller. So the rows that stay are set aside, the tables are emptied and the rows are
--   put back. They remain the same tables: owners, grants, checks and the writing functions do not change.
-- - Six indexes go. Two only guard a hash that contains the UUID of its own row. One serves no reader, one has the same
--   columns as a unique key, and one new index on the time replaces the two that the daily record uses.
-- - A daily job deletes what has become older than 35 days. The two equipment ledgers allow a DELETE for it. They still
--   refuse an UPDATE, and no login has a right on them.
-- - fn_daily_record_store refuses a day whose relay samples are no longer all there, which is more than 32 days back.
--   It would replace a good record with a worse one.
-- - pg_stat_statements comes with nothing for PUBLIC, because the start-up check of the equipment collector refuses a
--   login that can read any relation in public.
-- The ledgers are locked from their LOCK until the commit, for one to three minutes. The ingestor waits, and its
-- readings stay in its queue. Only climate_action_log has no queue: its minute rows for that time are missing. A daily
-- record that waits for the lock stores its days right. No login check reads a ledger, so this file needs no pause of
-- the API and MCP.
-- Do not run it
-- - while a dump runs. A dump that began first keeps the ledgers locked, and this file gives up after 30 seconds. A
--   dump that waits for this file ends with an error, because the indexes on its list are gone.
-- - when a watering begins or ends within the next five minutes. The events of its valve wait at a ledger, so a
--   watering that begins and ends inside the lock is recorded with 0 seconds.
-- No seal moves: no login may read a ledger, run the new job or read pg_stat_statements.
-- Rollback: every older image works with this schema. The older rows come back only from the archive.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=341 AND filename='db/migrations/341-objects-without-a-reader.sql'
            AND sha256='22b5283a6ad5c44642bd40c0fd1f09ac258cc80ae45191652bdfc0b214090cf0'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>341)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '2d81af29e3dd5d78f60b000b1243ff872f0427ca627882459b6e78236f881fea'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8dc7d607bd40b233aa13a3a3082c79c9fbdda87eebbe359829dbd06889db2832'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '342 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- The older rows go only when the archive holds them. v_complete_to is the moment of its snapshot. Every row that goes
-- must be older than it, and up to it a ledger must hold as many rows as the archive. This reads the four tables before
-- the lock, so nobody waits for it.
DO $archive$
DECLARE
    v_complete_to constant timestamptz := '2026-12-23 22:07:31.487596+00';
    v_ledger text;
    v_clock text;
    v_archived bigint;
    v_rows bigint;
BEGIN
    IF v_complete_to < now() - interval '35 days' THEN
        RAISE EXCEPTION '342 refuses: its archive ends at %, and younger rows would go', v_complete_to;
    END IF;
    FOR v_ledger, v_clock, v_archived IN SELECT t, c, n FROM (VALUES
        ('equipment_counter_samples', 'recorded_at', 2129379),
        ('equipment_state_source_receipts', 'recorded_at', 243140),
        ('climate_source_events', 'accepted_at', 115073),
        ('observational_source_events', 'accepted_at', 3192226)) AS archive(t, c, n)
    LOOP
        EXECUTE format('SELECT count(*) FROM public.%I WHERE %I <= $1', v_ledger, v_clock)
           INTO v_rows USING v_complete_to;
        IF v_rows <> v_archived THEN
            RAISE EXCEPTION '342 refuses: % holds % rows up to %, its archive %',
                v_ledger, v_rows, v_complete_to, v_archived;
        END IF;
    END LOOP;
END $archive$;

LOCK TABLE public.equipment_counter_samples, public.equipment_state_source_receipts, public.climate_source_events,
    public.observational_source_events IN ACCESS EXCLUSIVE MODE;

ALTER TABLE public.equipment_counter_samples DROP CONSTRAINT equipment_counter_samples_sample_sha256_key;
ALTER TABLE public.equipment_state_source_receipts DROP CONSTRAINT equipment_state_source_receipts_receipt_sha256_key;
DROP INDEX public.idx_equipment_counter_samples_window, public.idx_equipment_counter_samples_epoch,
    public.idx_equipment_state_source_receipts_window, public.idx_equipment_state_source_receipts_chain;

CREATE TEMP TABLE keep_equipment_counter_samples ON COMMIT DROP AS
    SELECT * FROM public.equipment_counter_samples WHERE recorded_at >= now() - interval '35 days';
CREATE TEMP TABLE keep_equipment_state_source_receipts ON COMMIT DROP AS
    SELECT * FROM public.equipment_state_source_receipts WHERE recorded_at >= now() - interval '35 days';
CREATE TEMP TABLE keep_climate_source_events ON COMMIT DROP AS
    SELECT * FROM public.climate_source_events WHERE accepted_at >= now() - interval '35 days';
CREATE TEMP TABLE keep_observational_source_events ON COMMIT DROP AS
    SELECT * FROM public.observational_source_events WHERE accepted_at >= now() - interval '35 days';
TRUNCATE public.equipment_counter_samples, public.equipment_state_source_receipts, public.climate_source_events,
    public.observational_source_events;
INSERT INTO public.equipment_counter_samples SELECT * FROM pg_temp.keep_equipment_counter_samples;
INSERT INTO public.equipment_state_source_receipts SELECT * FROM pg_temp.keep_equipment_state_source_receipts;
INSERT INTO public.climate_source_events SELECT * FROM pg_temp.keep_climate_source_events;
INSERT INTO public.observational_source_events SELECT * FROM pg_temp.keep_observational_source_events;

-- The daily record reads the counters of a few days by the time of the reading.
CREATE INDEX idx_equipment_counter_samples_observed ON public.equipment_counter_samples (source_observed_at);

CREATE OR REPLACE TRIGGER trg_equipment_counter_samples_immutable
    BEFORE UPDATE ON public.equipment_counter_samples
    FOR EACH ROW EXECUTE FUNCTION public.fn_equipment_counter_samples_immutable();
CREATE OR REPLACE TRIGGER trg_equipment_state_source_receipts_immutable
    BEFORE UPDATE ON public.equipment_state_source_receipts
    FOR EACH ROW EXECUTE FUNCTION public.fn_equipment_state_source_receipts_immutable();

-- The daily job leaves 1,400 to 35,000 dead rows in a table. By default the space is freed only when a fifth of a table
-- is dead, which takes a week, and the files would grow until then.
ALTER TABLE public.equipment_counter_samples
    SET (autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_threshold = 1000);
ALTER TABLE public.equipment_state_source_receipts
    SET (autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_threshold = 1000);
ALTER TABLE public.climate_source_events
    SET (autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_threshold = 1000);
ALTER TABLE public.observational_source_events
    SET (autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_threshold = 1000);
ANALYZE public.equipment_counter_samples, public.equipment_state_source_receipts, public.climate_source_events,
    public.observational_source_events;

COMMENT ON TABLE public.equipment_counter_samples IS
    'Every reading of the relay counters under its UUID, so that a repeat is stored once. Keeps 35 days (342).';
COMMENT ON TABLE public.equipment_state_source_receipts IS
    'Every batch of relay events under its UUID, so that a repeat is stored once. Keeps 35 days (342).';
COMMENT ON TABLE public.climate_source_events IS
    'Every climate reading under its UUID, so that a repeat is stored once in climate. Keeps 35 days (342).';
COMMENT ON TABLE public.observational_source_events IS
    'Every state, override, setting, log line and diagnostics reading under its UUID, so that a repeat is stored once '
    'in its table. Keeps 35 days (342).';

CREATE PROCEDURE public.trim_source_ledgers_job(job_id integer, config jsonb)
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $job$
BEGIN
    DELETE FROM public.equipment_counter_samples WHERE recorded_at < now() - interval '35 days';
    DELETE FROM public.equipment_state_source_receipts WHERE recorded_at < now() - interval '35 days';
    DELETE FROM public.climate_source_events WHERE accepted_at < now() - interval '35 days';
    DELETE FROM public.observational_source_events WHERE accepted_at < now() - interval '35 days';
END $job$;
REVOKE ALL ON PROCEDURE public.trim_source_ledgers_job(integer, jsonb) FROM PUBLIC;
COMMENT ON PROCEDURE public.trim_source_ledgers_job(integer, jsonb) IS
    'Deletes the rows of the four source ledgers that the database accepted more than 35 days ago (342). It runs daily '
    'at 10:45 UTC, clear of the nightly dump and of the compression jobs.';
SELECT public.add_job('public.trim_source_ledgers_job', interval '1 day',
    initial_start => date_bin('1 day', now(), timestamptz '2026-01-01 10:45+00') + interval '1 day');

-- fn_daily_record_store keeps the text of 317 and gets one more refusal.
DO $edit$
DECLARE
    v_line constant text := '    v_end := (p_day + 1)::timestamp AT TIME ZONE ''America/Denver'';';
    v_refusal constant text := $new$
    -- The runs of a day are read from two days before it on, and the counter samples are kept for 35 days (342).
    IF v_start - interval '2 days' < now() - interval '35 days' THEN
        RAISE EXCEPTION 'daily record day % is too old to store again: its relay samples are kept for 35 days; '
            'the stored record stays as it is', p_day USING ERRCODE = '22023';
    END IF;$new$;
    v_text constant text := pg_get_functiondef('public.fn_daily_record_store(date)'::regprocedure);
BEGIN
    IF length(replace(v_text, v_line, '')) <> length(v_text) - length(v_line) THEN
        RAISE EXCEPTION '342 does not find its place in fn_daily_record_store exactly once';
    END IF;
    EXECUTE replace(v_text, v_line, v_line || v_refusal);
END $edit$;
COMMENT ON FUNCTION public.fn_daily_record_store(date) IS
    'Recompute one America/Denver day of the daily record (310): daily_relay_record for every relay of '
    'fn_daily_record_relays and the daily_record row, about 15 s. It refuses a day more than 32 days back, because the '
    'relay samples are kept for 35 days (342). Operator backfill, as verdify, not while the band-curve-refresh CronJob '
    'runs (it stores newest first): SELECT public.fn_daily_record_store((now() AT TIME ZONE ''America/Denver'')::date '
    '- k) FROM generate_series(0, 31) k.';

-- The server loads the library already and keeps its counts over a restart, so there is something to read at once.
CREATE EXTENSION pg_stat_statements SCHEMA public;
REVOKE ALL ON public.pg_stat_statements, public.pg_stat_statements_info FROM PUBLIC;
REVOKE ALL ON FUNCTION public.pg_stat_statements(boolean), public.pg_stat_statements_info(),
    public.pg_stat_statements_reset(oid, oid, bigint) FROM PUBLIC;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '2d81af29e3dd5d78f60b000b1243ff872f0427ca627882459b6e78236f881fea'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8dc7d607bd40b233aa13a3a3082c79c9fbdda87eebbe359829dbd06889db2832'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '342 changed a runtime boundary'; END IF;
END $successor$;
