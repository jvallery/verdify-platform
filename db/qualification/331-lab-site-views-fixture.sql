-- Run only inside an explicit rollback-only transaction after exact331 (the eight views of the lab site), as the
-- superuser owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session.
-- As verdify_lab_publisher_runtime_login with its own search_path, it reads every column and row of the eight views,
-- as scripts/lab_publisher_db.py does, and requires rows in each and at most 5 s for a warm read. The band view gives
-- the 16 values of the house and nothing else. The login still cannot read the tables behind the views, and no other
-- runtime login may read the views. Nothing is written. The last line reports the result to the qualifier.
DO $views$
DECLARE
    v_views constant text[] := ARRAY['lab_day', 'lab_wall_day', 'lab_band', 'lab_watering', 'lab_watering_run',
                                     'lab_water_day', 'lab_tank', 'lab_review_day'];
    v_view text;
    v_table text;
    v_started timestamptz;
    v_seconds double precision;
    v_n bigint;
BEGIN
    SET LOCAL ROLE verdify_lab_publisher_runtime_login;
    SET LOCAL search_path = verdify_lab_publisher_runtime, pg_catalog;
    FOREACH v_view IN ARRAY v_views LOOP
        -- The copy starts with a cold cache; production serves these reads warm. Read once, then time the second read.
        EXECUTE format('SELECT json_agg(v) FROM %I v', v_view);
        v_started := pg_catalog.clock_timestamp();
        EXECUTE format('SELECT count(*) + 0 * length(json_agg(v)::text) FROM %I v', v_view) INTO v_n;
        v_seconds := EXTRACT(epoch FROM pg_catalog.clock_timestamp() - v_started);
        RAISE NOTICE '331 %: % rows in % s', v_view, v_n, round(v_seconds::numeric, 3);
        IF v_n IS NULL OR v_n = 0 OR (v_view = 'lab_band' AND v_n <> 16) THEN
            RAISE EXCEPTION '331 % gave % rows to the publisher', v_view, v_n;
        END IF;
        IF v_seconds > 5 THEN
            RAISE EXCEPTION '331 % took % s as the publisher', v_view, v_seconds;
        END IF;
    END LOOP;
    FOREACH v_table IN ARRAY ARRAY['public.crop_band_anchors', 'public.irrigation_ledger', 'public.irrigation_line',
                                   'public.irrigation_slot', 'public.planner_review'] LOOP
        IF pg_catalog.has_any_column_privilege(v_table, 'SELECT') THEN
            RAISE EXCEPTION '331 the publisher may read %', v_table;
        END IF;
    END LOOP;
    RESET ROLE;

    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles r, unnest(v_views) v
                WHERE r.rolcanlogin AND r.rolname ~ '^verdify_.*_login$'
                  AND r.rolname <> 'verdify_lab_publisher_runtime_login' AND NOT r.rolsuper
                  AND pg_catalog.has_table_privilege(r.oid, 'verdify_lab_publisher_runtime.' || v, 'SELECT')) THEN
        RAISE EXCEPTION '331 a runtime login other than the publisher may read the lab views';
    END IF;
END $views$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('lab_views_read_by_publisher_under_5s', 'lab_band_house_rows_only',
                               'publisher_cannot_read_the_tables', 'lab_views_publisher_only'),
    'all_passed', true)::text;
