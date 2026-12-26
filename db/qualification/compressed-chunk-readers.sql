-- Compressed-chunk reader check (#1994). scripts/qualify-migration-successor.py runs it at the end of the final
-- session, after the migration and any native fixture, inside the same rolled-back transaction, as the owner. It
-- also runs on its own in a read-only transaction (BEGIN READ ONLY; \i this file; ROLLBACK).
--
-- A scan of a compressed chunk may call TimescaleDB functions (the bloom sparse-index helpers since 2.29) under the
-- reading login's own privileges, and the owner's default function privileges give PUBLIC no EXECUTE on functions an
-- extension update creates. So for each runtime login (verdify_*_login, not a superuser):
--   reads     for each hypertable with compressed chunks that the login may SELECT directly, a read of the newest
--             compressed chunk's window with bound parameters (as asyncpg sends them), and one more for each
--             single-column bloom sparse index of that hypertable's chunks, by = $n and by = ANY($n), with a value
--             taken from that window. For a login with only view access, read one accessible view, preferring
--             a projection with the time column so the read can target the same window. A view without
--             that column gets a one-row probe. A read refused with insufficient_privilege is a failure;
--   bloom     for each hypertable whose chunks carry a bloom sparse index that the login reaches directly or through
--             views it may SELECT (pg_depend through pg_rewrite), EXECUTE on every _timescaledb_functions.bloom1_*
--             function. A function it cannot execute is a failure.
-- Nothing is written. It ends with one line for the qualifier:
--   QUALIFY compressed_readers {"all_passed": bool, "reads": n, "checked": n, "failures": [{login, relation,
--   function, via}, ...]}
DO $compressed_readers$
DECLARE
    v_ht record;
    v_login record;
    v_col record;
    v_fn record;
    v_reach record;
    v_sample text;
    v_n bigint;
    reads integer := 0;
    checked integer := 0;
    failures jsonb := '[]'::jsonb;
    v_failed_function text;
BEGIN
    FOR v_ht IN
        SELECT pg_catalog.format('%I.%I', c.hypertable_schema, c.hypertable_name)::regclass AS rel,
               d.column_name::text AS time_column,
               max(c.range_start) AS window_start, max(c.range_end) AS window_end
          FROM timescaledb_information.chunks c
          JOIN timescaledb_information.dimensions d
            ON d.hypertable_schema = c.hypertable_schema AND d.hypertable_name = c.hypertable_name
           AND d.dimension_number = 1
         WHERE c.is_compressed AND c.range_end IS NOT NULL
           AND c.range_end = (SELECT max(x.range_end) FROM timescaledb_information.chunks x
                               WHERE x.hypertable_schema = c.hypertable_schema
                                 AND x.hypertable_name = c.hypertable_name AND x.is_compressed)
         GROUP BY 1, 2
         ORDER BY 1
    LOOP
        FOR v_login IN
            WITH RECURSIVE reachable(rel) AS (
                SELECT v_ht.rel::oid
                UNION
                SELECT w.ev_class
                  FROM reachable p
                  JOIN pg_catalog.pg_depend d ON d.refobjid = p.rel
                       AND d.classid = 'pg_catalog.pg_rewrite'::regclass
                       AND d.refclassid = 'pg_catalog.pg_class'::regclass
                  JOIN pg_catalog.pg_rewrite w ON w.oid = d.objid AND w.rulename = '_RETURN'
                  JOIN pg_catalog.pg_class v ON v.oid = w.ev_class AND v.relkind = 'v'
            )
            SELECT DISTINCT ON (r.oid) r.rolname::text AS name,
                   pg_catalog.format('%I.%I', n.nspname, c.relname) AS target,
                   c.oid = v_ht.rel AS direct, a.attnum IS NOT NULL AS timed
              FROM reachable p
              JOIN pg_catalog.pg_class c ON c.oid = p.rel
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
              LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = v_ht.time_column
                   AND a.atttypid = 'timestamptz'::regtype AND NOT a.attisdropped
             CROSS JOIN pg_catalog.pg_roles r
             WHERE r.rolcanlogin AND NOT r.rolsuper AND r.rolname ~ '^verdify_.*_login$'
               AND (c.oid = v_ht.rel OR pg_catalog.has_schema_privilege(r.oid, n.oid, 'USAGE'))
               AND pg_catalog.has_table_privilege(r.oid, c.oid, 'SELECT')
             ORDER BY r.oid, direct DESC, timed DESC, c.oid
        LOOP
            EXECUTE pg_catalog.format('SET LOCAL ROLE %I', v_login.name);
            BEGIN
                IF v_login.direct THEN
                    EXECUTE pg_catalog.format('SELECT count(*) FROM %s WHERE %I >= $1 AND %I < $2',
                                              v_login.target, v_ht.time_column, v_ht.time_column)
                       INTO v_n USING v_ht.window_start, v_ht.window_end;
                ELSIF v_login.timed THEN
                    EXECUTE pg_catalog.format('SELECT * FROM %s WHERE %I >= $1 AND %I < $2 LIMIT 1',
                                              v_login.target, v_ht.time_column, v_ht.time_column)
                       USING v_ht.window_start, v_ht.window_end;
                ELSE
                    EXECUTE pg_catalog.format('SELECT * FROM %s LIMIT 1', v_login.target);
                END IF;
                reads := reads + 1;
            EXCEPTION WHEN insufficient_privilege THEN
                v_failed_function := substring(SQLERRM FROM 'permission denied for function (\S+)');
                failures := failures || pg_catalog.jsonb_build_object(
                    'login', v_login.name, 'relation', v_ht.rel::text,
                    'function', coalesce(v_failed_function, SQLERRM), 'via', v_login.target);
            END;
            RESET ROLE;
            CONTINUE WHEN NOT v_login.direct;
            FOR v_col IN
                SELECT DISTINCT a.attname::text AS name, pg_catalog.format_type(a.atttypid, a.atttypmod) AS type
                  FROM _timescaledb_catalog.compression_settings s
                  JOIN pg_catalog.pg_inherits i ON i.inhrelid = s.relid AND i.inhparent = v_ht.rel
                 CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(s.index) e
                  JOIN pg_catalog.pg_attribute a ON a.attrelid = v_ht.rel AND a.attname = e ->> 'column'
                 WHERE e ->> 'type' = 'bloom' AND pg_catalog.jsonb_typeof(e -> 'column') = 'string'
                 ORDER BY 1
            LOOP
                EXECUTE pg_catalog.format('SELECT %I::text FROM %s WHERE %I >= $1 AND %I < $2 AND %I IS NOT NULL LIMIT 1',
                                          v_col.name, v_ht.rel, v_ht.time_column, v_ht.time_column, v_col.name)
                   INTO v_sample USING v_ht.window_start, v_ht.window_end;
                CONTINUE WHEN v_sample IS NULL;
                EXECUTE pg_catalog.format('SET LOCAL ROLE %I', v_login.name);
                BEGIN
                    EXECUTE pg_catalog.format('SELECT count(*) FROM %s WHERE %I >= $1 AND %I < $2 AND %I = $3::%s',
                                              v_ht.rel, v_ht.time_column, v_ht.time_column, v_col.name, v_col.type)
                       INTO v_n USING v_ht.window_start, v_ht.window_end, v_sample;
                    EXECUTE pg_catalog.format('SELECT count(*) FROM %s WHERE %I >= $1 AND %I < $2 AND %I = ANY($3::%s[])',
                                              v_ht.rel, v_ht.time_column, v_ht.time_column, v_col.name, v_col.type)
                       INTO v_n USING v_ht.window_start, v_ht.window_end, ARRAY[v_sample];
                    reads := reads + 2;
                EXCEPTION WHEN insufficient_privilege THEN
                    v_failed_function := substring(SQLERRM FROM 'permission denied for function (\S+)');
                    failures := failures || pg_catalog.jsonb_build_object(
                        'login', v_login.name, 'relation', v_ht.rel::text,
                        'function', coalesce(v_failed_function, SQLERRM), 'via', 'read by ' || v_col.name);
                END;
                RESET ROLE;
            END LOOP;
        END LOOP;
    END LOOP;

    FOR v_reach IN
        WITH RECURSIVE bloom AS (
            SELECT DISTINCT i.inhparent::regclass AS hypertable
              FROM _timescaledb_catalog.compression_settings s
              JOIN pg_catalog.pg_inherits i ON i.inhrelid = s.relid
             WHERE EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements(s.index) e WHERE e ->> 'type' = 'bloom')
        ), dependents(hypertable, dependent, depth) AS (
            SELECT b.hypertable, b.hypertable, 0 FROM bloom b
            UNION
            SELECT p.hypertable, w.ev_class::regclass, p.depth + 1
              FROM dependents p
              JOIN pg_catalog.pg_depend d ON d.refobjid = p.dependent
                                         AND d.classid = 'pg_catalog.pg_rewrite'::regclass
                                         AND d.refclassid = 'pg_catalog.pg_class'::regclass
              JOIN pg_catalog.pg_rewrite w ON w.oid = d.objid
             WHERE w.ev_class <> p.dependent AND p.depth < 16
        )
        SELECT p.hypertable::text AS hypertable, r.rolname::text AS reader, min(p.dependent::text) AS via
          FROM dependents p
         CROSS JOIN pg_catalog.pg_roles r
         WHERE r.rolcanlogin AND NOT r.rolsuper AND r.rolname ~ '^verdify_.*_login$'
           AND pg_catalog.has_table_privilege(r.oid, p.dependent, 'SELECT')
         GROUP BY 1, 2
         ORDER BY 1, 2
    LOOP
        FOR v_fn IN
            SELECT p.oid::regprocedure::text AS name, p.oid AS fn_oid
              FROM pg_catalog.pg_proc p
             WHERE p.pronamespace = '_timescaledb_functions'::regnamespace AND p.proname LIKE 'bloom1\_%'
             ORDER BY 1
        LOOP
            checked := checked + 1;
            IF NOT pg_catalog.has_function_privilege(v_reach.reader, v_fn.fn_oid, 'EXECUTE') THEN
                failures := failures || pg_catalog.jsonb_build_object(
                    'login', v_reach.reader, 'relation', v_reach.hypertable, 'function', v_fn.name,
                    'via', v_reach.via);
            END IF;
        END LOOP;
    END LOOP;

    PERFORM pg_catalog.set_config('verdify_qualify.compressed_readers', pg_catalog.jsonb_build_object(
        'all_passed', reads > 0 AND pg_catalog.jsonb_array_length(failures) = 0, 'reads', reads, 'checked', checked,
        'failures', failures)::text, true);
END
$compressed_readers$;

SELECT 'QUALIFY compressed_readers ' || pg_catalog.current_setting('verdify_qualify.compressed_readers');
