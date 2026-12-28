-- system_state and climate_action_log are compressed after 7 days, like climate and setpoint_snapshot. No row is
-- deleted, and a late row can still be inserted into a compressed chunk: neither table has a unique key.
-- 1. system_state: one segment per entity, newest first. Its readers ask for the newest value or a time range of named
--    entities.
-- 2. climate_action_log: one segment per greenhouse, newest first. Its readers ask for a time range or the newest row.
--    By default TimescaleDB would add bloom filters for its indexed columns, and the API's role may not execute their
--    functions (338). The one range index named here replaces them. Never write timescaledb.sparse_index = '' instead:
--    with it TimescaleDB 2.29.3 crashes the server when it plans a read with two equality conditions.
-- 3. The jobs run at 05:00 and 17:00 UTC, clear of the nightly dump, restore drill and base backup: a dump holds every
--    chunk, and a job that waits for one would hold up the readers. The first run is the next day, or by hand (run_job)
--    once the release is checked.
-- The campaign schema has ordinary tables, so the statements act on hypertables only; the first block refuses a
-- production database in which the two are none.
-- Rollback: a later migration with remove_compression_policy, decompress_chunk for each compressed chunk and
-- ALTER TABLE ... SET (timescaledb.compress = false).
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=358 AND filename='db/migrations/358-partial-days-and-empty-scores.sql'
            AND sha256='2e8b968e939e3cba50db4d7306023daf1267273c98019c45f51ecea42c91bcb9'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>358)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Both are hypertables that nothing has compressed yet.
        OR (SELECT count(*) FROM timescaledb_information.hypertables WHERE hypertable_schema='public'
            AND hypertable_name IN ('system_state','climate_action_log') AND NOT compression_enabled)<>2
    THEN RAISE EXCEPTION '359 refuses an unqualified predecessor'; END IF;
END $predecessor$;

DO $compress$
BEGIN
    IF EXISTS (SELECT 1 FROM timescaledb_information.hypertables
                WHERE hypertable_schema = 'public' AND hypertable_name = 'system_state') THEN
        ALTER TABLE public.system_state SET (timescaledb.compress = true,
            timescaledb.compress_segmentby = 'entity', timescaledb.compress_orderby = 'ts DESC');
    END IF;
    IF EXISTS (SELECT 1 FROM timescaledb_information.hypertables
                WHERE hypertable_schema = 'public' AND hypertable_name = 'climate_action_log') THEN
        ALTER TABLE public.climate_action_log SET (timescaledb.compress = true,
            timescaledb.compress_segmentby = 'greenhouse_id', timescaledb.compress_orderby = 'ts DESC',
            timescaledb.sparse_index = 'minmax(climate_action)');
    END IF;
END $compress$;

SELECT add_compression_policy('system_state', INTERVAL '7 days',
    initial_start => date_trunc('day', now(), 'UTC') + INTERVAL '29 hours')
 WHERE EXISTS (SELECT 1 FROM timescaledb_information.hypertables
                WHERE hypertable_schema = 'public' AND hypertable_name = 'system_state');
SELECT add_compression_policy('climate_action_log', INTERVAL '7 days',
    initial_start => date_trunc('day', now(), 'UTC') + INTERVAL '29 hours')
 WHERE EXISTS (SELECT 1 FROM timescaledb_information.hypertables
                WHERE hypertable_schema = 'public' AND hypertable_name = 'climate_action_log');

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
        OR (SELECT count(*) FROM timescaledb_information.jobs WHERE proc_name='policy_compression'
            AND hypertable_schema='public' AND hypertable_name IN ('system_state','climate_action_log')
            AND config->>'compress_after'='7 days')<>2
    THEN RAISE EXCEPTION '359 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '359 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '359 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '359 missing mcp receipt'; END IF;
END $successor$;
