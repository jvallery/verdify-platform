-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.3';
-- 343 (#2390): TimescaleDB 2.29.2 -> 2.29.3 and pgvector 0.8.1 -> 0.8.7, the versions of the image with PostgreSQL
-- 16.16. On 16.16 every background job of a TimescaleDB before 2.29.3 fails, so this file follows the restart on that
-- image within minutes. On the image before it, the first line fails: that image has no 2.29.3.
-- TimescaleDB refuses the update in a session that has loaded the old library. So db/apply-migrations.sh sends the
-- statement of the first line and BEGIN as the first request of this file's session. Everything below runs in the same
-- transaction and commits with the ledger stamp.
-- PostgreSQL 16.16 repairs faults that could leave wrong entries in a GIN index, or lose some. The database has two GIN
-- indexes. Both are small, so both are built again.
-- The MCP seal moves, and no right changes: the seal hashes the definition of every function that the MCP role may
-- call, and two of them (325) are TimescaleDB's own, whose definitions name the library with its version. The api and
-- ingestor seals leave the functions of extensions out and stay.
-- Rollback: restore the database as it was before this file. The image before has no library for 2.29.3.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    -- The update has moved the live MCP digest already, so this block reads the receipts of 342.
    IF current_user <> 'verdify'
        OR (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '2.29.3'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=342 AND filename='db/migrations/342-short-ledgers.sql'
            AND sha256='9bcaa06e24fca7a6117fda9c91ee637a79e913ef56b1ceaf05356aa269f7b5e3'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>342)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts
            WHERE login_name='verdify_api_runtime_login'
              AND boundary_sha256=decode('c6ad369043e9ee987699bb310fff6ecad8bcb001d57d4a638b6c15e3a7233559','hex'))
        OR NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts
            WHERE login_name='verdify_ingestor_runtime_login'
              AND boundary_sha256=decode('2bbf769b8f88ae1f2f301f9935eff5c1274195334b9d6c3b04e128893f9ec7af','hex'))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
              AND boundary_sha256=decode('4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6','hex'))
    THEN RAISE EXCEPTION '343 requires exact342 receipts and TimescaleDB 2.29.3 updated first in this transaction'; END IF;
END $predecessor$;

ALTER EXTENSION vector UPDATE TO '0.8.7';
REINDEX INDEX public.idx_plan_journal_climate_intents;
REINDEX INDEX public.idx_plan_journal_structured;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'c6ad369043e9ee987699bb310fff6ecad8bcb001d57d4a638b6c15e3a7233559'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '2bbf769b8f88ae1f2f301f9935eff5c1274195334b9d6c3b04e128893f9ec7af'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
    THEN RAISE EXCEPTION '343 refuses an unqualified successor'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '343 missing mcp receipt'; END IF;
END $successor$;
