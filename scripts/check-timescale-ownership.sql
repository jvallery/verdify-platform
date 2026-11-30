-- Read-only guard for a paired logical restore. Timescale manages chunk and
-- compressed-chunk ownership through the logical hypertable. A direct ALTER
-- TABLE ... OWNER on an internal chunk is unsupported.
--
-- Run with the expected TimescaleDB version as a psql variable:
--   psql -v timescale_version=2.29.2 -f check-timescale-ownership.sql
-- The same text is valid on 2.25.2 and 2.29.2. Regular chunks come from
-- _timescaledb_catalog.chunk, read through to_jsonb because 2.25.2 names a
-- chunk by schema_name/table_name (and keeps dropped rows) while 2.29.2 names
-- it by relid; compressed chunks come from compression_settings.compress_relid,
-- which both versions keep for every compressed chunk.
SELECT set_config('verdify.timescale_version', :'timescale_version', false) IS NOT NULL AS timescale_version_set \gset
DO $ownership$
DECLARE
    expected text := current_setting('verdify.timescale_version');
    mismatch record;
    logical_count integer;
    chunk_count integer;
    compressed_count integer;
BEGIN
    IF expected !~ '^[0-9]+\.[0-9]+\.[0-9]+$' THEN
        RAISE EXCEPTION 'Timescale ownership contract needs an explicit version, got %', expected;
    END IF;
    IF (SELECT extversion FROM pg_extension WHERE extname = 'timescaledb')
       IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'Timescale ownership contract expected version %, restored %',
            expected, (SELECT extversion FROM pg_extension WHERE extname = 'timescaledb')
            USING HINT = 'Pass the TimescaleDB version the pair was dumped at; qualify a new version before accepting a restore rehearsal.';
    END IF;

    CREATE TEMP TABLE timescale_owner_objects ON COMMIT DROP AS
    WITH logical AS (
        SELECT h.id, h.schema_name, h.table_name,
               to_regclass(format('%I.%I', h.schema_name, h.table_name)) AS relid
          FROM _timescaledb_catalog.hypertable h
         WHERE h.schema_name <> '_timescaledb_internal'
    ), regular AS (
        SELECT l.id AS logical_id,
               CASE WHEN j ? 'relid' THEN j ->> 'relid'
                    ELSE format('%I.%I', j ->> 'schema_name', j ->> 'table_name') END AS name
          FROM logical l
          JOIN _timescaledb_catalog.chunk chunk ON chunk.hypertable_id = l.id
          CROSS JOIN LATERAL to_jsonb(chunk) j
         WHERE NOT coalesce((j ->> 'dropped')::boolean, false)
    ), member AS (
        SELECT r.logical_id, r.name, to_regclass(r.name) AS relid, false AS compressed
          FROM regular r
        UNION ALL
        SELECT r.logical_id, s.compress_relid::text, s.compress_relid, true
          FROM regular r
          JOIN _timescaledb_catalog.compression_settings s
            ON s.relid = to_regclass(r.name) AND s.compress_relid IS NOT NULL
    )
    SELECT l.id AS logical_id, l.schema_name AS logical_schema,
           l.table_name AS logical_table, logical_relation.oid AS logical_oid,
           logical_relation.relowner AS logical_owner,
           m.name AS chunk_name, chunk_relation.oid AS chunk_oid,
           chunk_relation.relowner AS chunk_owner, m.compressed
      FROM logical l
      LEFT JOIN pg_class logical_relation ON logical_relation.oid = l.relid
      LEFT JOIN member m ON m.logical_id = l.id
      LEFT JOIN pg_class chunk_relation ON chunk_relation.oid = m.relid;

    SELECT * INTO mismatch
      FROM timescale_owner_objects
     WHERE logical_oid IS NULL
        OR (chunk_name IS NOT NULL
            AND (chunk_oid IS NULL OR chunk_owner IS DISTINCT FROM logical_owner))
     ORDER BY logical_schema, logical_table, chunk_name
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION
            'Unsupported Timescale owner state: %.% chunk % owner differs from its logical hypertable or a relation is missing',
            mismatch.logical_schema, mismatch.logical_table, mismatch.chunk_name
            USING HINT = 'Restore with the recorded owner. For a logical hypertable owner correction, use ALTER TABLE on the parent in the disposable restore; never alter an internal chunk directly.';
    END IF;

    SELECT count(DISTINCT logical_id),
           count(chunk_name),
           count(chunk_name) FILTER (WHERE compressed)
      INTO logical_count, chunk_count, compressed_count
      FROM timescale_owner_objects;
    RAISE NOTICE 'Timescale owner contract: version=% logical_rows=% chunk_rows=% compressed_rows=%',
        expected, logical_count, chunk_count, compressed_count;
    DROP TABLE timescale_owner_objects;
END;
$ownership$;
