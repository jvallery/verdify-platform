-- 345: the row of the greenhouse no longer holds settings of the controller connection. The ingestor takes them from its
-- configuration only (#2363), and nothing else reads the two columns.
-- There is no archive of the two old values: the configuration has the current ones, and older dumps still hold these.
-- CLUSTER then writes the table, which has one row, anew with the columns it still has. No view, function, index or
-- constraint uses either column, so there is no CASCADE.
-- The table is locked for milliseconds. Many tables refer to it, so an insert that waits for the lock waits as long.
-- Rollback: every older image works with this schema. An older ingestor that asks for the columns logs a warning and
-- takes its configuration.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '10s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=344 AND filename='db/migrations/344-stored-run-times.sql'
            AND sha256='3650dde1e6a94d350774e2fc03c33d3339a684e6c52bd513f187eb2f9ed8c238'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>344)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '0000000000000000000000000000000000000000000000000000000000000000'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '1111111111111111111111111111111111111111111111111111111111111111'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '345 refuses an unqualified predecessor'; END IF;
END $predecessor$;

ALTER TABLE public.greenhouses DROP COLUMN esp32_host, DROP COLUMN esp32_api_key;
CLUSTER public.greenhouses USING greenhouses_pkey;
ALTER TABLE public.greenhouses SET WITHOUT CLUSTER;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '345a345a345a345a345a345a345a345a345a345a345a345a345a345a345a345a'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '345b345b345b345b345b345b345b345b345b345b345b345b345b345b345b345b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '345c345c345c345c345c345c345c345c345c345c345c345c345c345c345c345c'
    THEN RAISE EXCEPTION '345 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('345a345a345a345a345a345a345a345a345a345a345a345a345a345a345a345a','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '345 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('345b345b345b345b345b345b345b345b345b345b345b345b345b345b345b345b','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '345 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('345c345c345c345c345c345c345c345c345c345c345c345c345c345c345c345c','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '345 missing mcp receipt'; END IF;
END $successor$;
