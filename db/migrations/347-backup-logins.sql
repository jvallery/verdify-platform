-- 347: the nightly dump and the daily base backup get logins of their own. Until now both signed in as the owner of the
-- database, a superuser, although neither has to change anything.
-- - verdify_db_dump_runtime_login is a member of pg_read_all_data. pg_dump and pg_dumpall --no-role-passwords give the
--   same files with it as with the owner. A table that a later migration adds is covered without a grant.
--   That role also reads pg_authid with the SCRAM hashes of the passwords. PostgreSQL has no smaller right that covers
--   everything a dump needs, and the passwords are 64 random characters.
-- - verdify_db_base_backup_runtime_login reads the server's settings and statistics and may start and stop a backup, set a
--   restore point and switch the log file: what barman-cloud-backup checks for. It can read no table.
-- The maintenance bootstrap sets both passwords from their own Secrets after this file and before the release changes
-- the two CronJobs, and it checks at every release that neither login has gained a right.
-- No seal moves: the digests read only the roles of the api, the ingestor and MCP.
-- Rollback: the CronJobs of an older release sign in as the owner again; the two logins may stay.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=346 AND filename='db/migrations/346-tables-without-a-writer.sql'
            AND sha256='d0d8fb2800cbdbeab3c10d256edd1ad8441dbe335ce56913ec5ceccdafecbfc2'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>346)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '4682d3c28f6e3125da991d65587c18f84b307cb01697840232d92ac1355ee3d9'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'f8e958246de3524f072c2dcc0983af15d37f60aa356aa04bdf1a9670bbfbd7e2'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '215c095495670ae7cdd17e95ad49c8ecc8a0e821f416073f92aa9882fe57a70f'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '347 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- pg_read_all_data covers no large objects: a single one would make every nightly dump fail. There is none today.
DO $large_objects$
BEGIN
    IF EXISTS(SELECT 1 FROM pg_largeobject_metadata) THEN
        RAISE EXCEPTION '347 refuses a database with large objects: the dump login could not read them';
    END IF;
END $large_objects$;

CREATE ROLE verdify_db_dump_runtime_login LOGIN IN ROLE pg_read_all_data;
-- A read of compressed rows by value calls these two; pg_read_all_data gives no function (325).
GRANT EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),
    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])
    TO verdify_db_dump_runtime_login;
CREATE ROLE verdify_db_base_backup_runtime_login LOGIN IN ROLE pg_read_all_settings, pg_read_all_stats;
GRANT EXECUTE ON FUNCTION pg_catalog.pg_backup_start(text, boolean), pg_catalog.pg_backup_stop(boolean),
    pg_catalog.pg_switch_wal(), pg_catalog.pg_create_restore_point(text) TO verdify_db_base_backup_runtime_login;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '4682d3c28f6e3125da991d65587c18f84b307cb01697840232d92ac1355ee3d9'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'f8e958246de3524f072c2dcc0983af15d37f60aa356aa04bdf1a9670bbfbd7e2'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '215c095495670ae7cdd17e95ad49c8ecc8a0e821f416073f92aa9882fe57a70f'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
    THEN RAISE EXCEPTION '347 refuses an unqualified successor'; END IF;
END $successor$;
