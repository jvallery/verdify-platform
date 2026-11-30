-- verdify-migrate: first-command ALTER EXTENSION timescaledb UPDATE TO '2.29.2';
-- 323 (#1830): TimescaleDB 2.25.2 -> 2.29.2, the version the database image already ships.
-- TimescaleDB refuses ALTER EXTENSION ... UPDATE in a session that has loaded the old library, so
-- db/apply-migrations.sh sends the first line's statement and BEGIN as the first request of this
-- file's session; everything below runs in that same transaction and commits with the ledger stamp.
-- The update cannot be reverted once committed (rollback: restore the pre-step backup pair at 2.25.2).
-- 2.29.0 drops the five _timescaledb_internal._compressed_hypertable_* relations, whose grants to the
-- api, ingestor and MCP runtimes the three boundary digests hash, and removes chunk.dropped,
-- schema_name and table_name, which fn_mcp_runtime_boundary_digest() read. The function now names
-- chunks through to_jsonb and compression_settings.compress_relid, valid on both versions (its 2.25.2
-- entries are unchanged apart from its own source), and the three receipts are resealed at the
-- values the rolled-back native qualification measured.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR (SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'timescaledb') IS DISTINCT FROM '2.29.2'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=322 AND filename='db/migrations/322-sen0604-wall-soil-telemetry.sql'
            AND sha256='01763312b7a46a538698adcccd3667970a4d581e0fa7ade54023290589c94a97'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>322)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts
            WHERE login_name='verdify_api_runtime_login'
              AND boundary_sha256=decode('100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e','hex'))
        OR NOT EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts
            WHERE login_name='verdify_ingestor_runtime_login'
              AND boundary_sha256=decode('5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79','hex'))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
              AND boundary_sha256=decode('aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718','hex'))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class c
            WHERE c.relnamespace = '_timescaledb_internal'::regnamespace
              AND c.relname LIKE '\_compressed\_hypertable\_%')
    THEN RAISE EXCEPTION '323 requires exact322 receipts and TimescaleDB 2.29.2 updated first in this transaction'; END IF;
END $predecessor$;

CREATE OR REPLACE FUNCTION public.fn_mcp_runtime_boundary_digest()
RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $body$
WITH managed(oid) AS (
    SELECT oid FROM pg_catalog.pg_roles
     WHERE rolname IN ('verdify_mcp_runtime', 'verdify_mcp_runtime_login')
), logical_parents AS MATERIALIZED (
    -- Each public hypertable and its relation.
    SELECT h.id AS hypertable_id, parent.oid AS parent_oid
      FROM _timescaledb_catalog.hypertable h
      JOIN pg_catalog.pg_class parent
        ON parent.relnamespace = 'public'::regnamespace
       AND parent.relname = h.table_name
     WHERE h.schema_name = 'public'
), native_chunks AS MATERIALIZED (
    -- The catalog names a chunk by schema_name/table_name (and keeps dropped
    -- rows) before 2.29 and by relid from 2.29; to_jsonb reads either shape.
    SELECT lp.parent_oid,
           pg_catalog.to_regclass(CASE WHEN j ? 'relid' THEN j ->> 'relid'
                ELSE pg_catalog.format('%I.%I', j ->> 'schema_name', j ->> 'table_name') END)::oid AS chunk_oid
      FROM logical_parents lp
      JOIN _timescaledb_catalog.chunk ch ON ch.hypertable_id = lp.hypertable_id
      CROSS JOIN LATERAL pg_catalog.to_jsonb(ch) j
     WHERE NOT coalesce((j ->> 'dropped')::boolean, false)
), chunk_members AS MATERIALIZED (
    -- A compressed chunk is the compress_relid of its native chunk's
    -- compression_settings row, which every version keeps; its boundary parent
    -- is the public hypertable (2.29 has no compressed hypertable). 2.29 names
    -- a chunk it compresses <chunk>_compressed; earlier ones keep compress_hyper_*.
    SELECT nc.chunk_oid, nc.parent_oid, '^_hyper_[0-9]+_[0-9]+_chunk$' AS name_pattern
      FROM native_chunks nc
     WHERE nc.chunk_oid IS NOT NULL
    UNION ALL
    SELECT s.compress_relid::oid, nc.parent_oid,
           '^(compress_hyper_[0-9]+_[0-9]+_chunk|_hyper_[0-9]+_[0-9]+_chunk_compressed)$'
      FROM native_chunks nc
      JOIN _timescaledb_catalog.compression_settings s ON s.relid::oid = nc.chunk_oid
     WHERE s.compress_relid IS NOT NULL
), generated_chunks AS MATERIALIZED (
    SELECT c.oid AS chunk_oid, physical_parent.oid AS parent_oid,
           c.relacl IS NOT DISTINCT FROM physical_parent.relacl
           AND c.relowner = physical_parent.relowner
           AND c.relrowsecurity = physical_parent.relrowsecurity
           AND c.relforcerowsecurity = physical_parent.relforcerowsecurity
           AND NOT EXISTS (
               SELECT 1 FROM pg_catalog.pg_attribute child_column
               LEFT JOIN pg_catalog.pg_attribute parent_column
                 ON parent_column.attrelid = physical_parent.oid
                AND parent_column.attname = child_column.attname
                AND parent_column.attnum > 0
                AND NOT parent_column.attisdropped
              WHERE child_column.attrelid = c.oid
                AND child_column.attnum > 0
                AND NOT child_column.attisdropped
                AND child_column.attacl IS DISTINCT FROM parent_column.attacl
           ) AS boundary_matches_parent
      FROM chunk_members m
      JOIN pg_catalog.pg_class c ON c.oid = m.chunk_oid
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
      JOIN pg_catalog.pg_class physical_parent ON physical_parent.oid = m.parent_oid
     WHERE n.nspname = '_timescaledb_internal'
       AND c.relkind = 'r'
       AND c.relname ~ m.name_pattern
), entries(entry) AS (
    SELECT pg_catalog.format(
        'role|%s|%s|%s|%s|%s|%s|%s|%s|%s',
        r.rolname, r.rolcanlogin, r.rolinherit, r.rolsuper,
        r.rolcreatedb, r.rolcreaterole, r.rolreplication,
        r.rolbypassrls, coalesce(r.rolconfig::text, ''))
      FROM pg_catalog.pg_roles r WHERE r.oid IN (SELECT oid FROM managed)
    UNION ALL
    SELECT pg_catalog.format('member|%s|%s|%s|%s|%s|%s',
        m.roleid, m.member, m.grantor,
        m.admin_option, m.inherit_option, m.set_option)
      FROM pg_catalog.pg_auth_members m
     WHERE m.roleid IN (SELECT oid FROM managed)
        OR m.member IN (SELECT oid FROM managed)
    UNION ALL
    SELECT pg_catalog.format('database|%s|%s', d.datdba, d.datacl::text)
      FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database()
    UNION ALL
    SELECT pg_catalog.format('schema|%s|%s', n.nspowner, n.nspacl::text)
      FROM pg_catalog.pg_namespace n WHERE n.nspname = 'public'
    UNION ALL
    SELECT pg_catalog.format('relation|%s|%s|%s|%s|%s|%s|%s|%s',
        n.nspname, c.relname,
        c.relkind, c.relowner,
        c.relrowsecurity, c.relforcerowsecurity, c.reloptions::text,
        CASE WHEN c.relkind IN ('v','m')
             THEN pg_catalog.pg_get_viewdef(c.oid, true) ELSE '' END)
      FROM pg_catalog.pg_class c
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
      LEFT JOIN generated_chunks generated ON generated.chunk_oid = c.oid
     WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
       AND (generated.parent_oid IS NULL OR NOT generated.boundary_matches_parent)
       AND (generated.parent_oid IS NOT NULL
            OR c.relowner IN (SELECT oid FROM managed)
            OR EXISTS (SELECT 1 FROM pg_catalog.aclexplode(c.relacl) a
                        WHERE a.grantee = 0
                           OR a.grantee IN (SELECT oid FROM managed)))
    UNION ALL
    SELECT pg_catalog.format('relation-acl|%s|%s|%s|%s|%s',
        c.oid::regclass::text,
        a.grantee, a.grantor, a.privilege_type, a.is_grantable)
      FROM pg_catalog.pg_class c
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
      LEFT JOIN generated_chunks generated ON generated.chunk_oid = c.oid
      CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) a
     WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
       AND (generated.parent_oid IS NULL OR NOT generated.boundary_matches_parent)
       AND (a.grantee = 0 OR a.grantee IN (SELECT oid FROM managed))
    UNION ALL
    SELECT pg_catalog.format('column-acl|%s|%s|%s|%s|%s|%s',
        a.attrelid::regclass::text,
        a.attname, x.grantee, x.grantor,
        x.privilege_type, x.is_grantable)
      FROM pg_catalog.pg_attribute a
      JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
      LEFT JOIN generated_chunks generated ON generated.chunk_oid = c.oid
      CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) x
     WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
       AND (generated.parent_oid IS NULL OR NOT generated.boundary_matches_parent)
       AND a.attnum > 0 AND NOT a.attisdropped
       AND (x.grantee = 0 OR x.grantee IN (SELECT oid FROM managed))
    UNION ALL
    SELECT pg_catalog.format('function|%s|%s|%s',
        p.oid::regprocedure, p.proowner, pg_catalog.pg_get_functiondef(p.oid))
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
     WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
       AND (p.proowner IN (SELECT oid FROM managed)
            OR p.oid = 'public.fn_mcp_runtime_boundary_digest()'::regprocedure
            OR EXISTS (SELECT 1 FROM pg_catalog.aclexplode(p.proacl) a
                        WHERE a.grantee = 0
                           OR a.grantee IN (SELECT oid FROM managed)))
    UNION ALL
    SELECT pg_catalog.format('function-acl|%s|%s|%s|%s|%s',
        p.oid::regprocedure, a.grantee, a.grantor, a.privilege_type, a.is_grantable)
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
      CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
     WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
       AND (a.grantee = 0 OR a.grantee IN (SELECT oid FROM managed))
    UNION ALL
    SELECT pg_catalog.format('default-acl|%s|%s|%s|%s|%s|%s',
        d.defaclrole, d.defaclnamespace, d.defaclobjtype,
        a.grantee, a.privilege_type, a.is_grantable)
      FROM pg_catalog.pg_default_acl d
      CROSS JOIN LATERAL pg_catalog.aclexplode(d.defaclacl) a
     WHERE a.grantee = 0 OR a.grantee IN (SELECT oid FROM managed)
)
SELECT public.digest(
    pg_catalog.convert_to(coalesce(pg_catalog.string_agg(entry, E'\n' ORDER BY entry), ''), 'UTF8'),
    'sha256')
  FROM (SELECT DISTINCT entry FROM entries) distinct_entries
$body$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8'
    THEN RAISE EXCEPTION '323 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '323 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '323 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '323 missing mcp receipt'; END IF;
END $successor$;
