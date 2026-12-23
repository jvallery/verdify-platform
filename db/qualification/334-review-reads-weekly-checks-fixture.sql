-- Run only inside an explicit rollback-only transaction after exact334, as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. The ingestor's login
-- reads the newest two weekly checks of each active planting, as the daily review does, and still may not write the
-- table. Nothing is written. The last line reports the result to the qualifier.
SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;
DO $ingestor$
BEGIN
    PERFORM c.name, e.ts, e.count, e.detail
       FROM public.crops c
      CROSS JOIN LATERAL (SELECT ts, count, detail FROM public.crop_events
                           WHERE crop_id = c.id AND event_type = 'weekly_check'
                           ORDER BY ts DESC, id DESC LIMIT 2) e
      WHERE c.is_active;
    IF has_any_column_privilege(current_user, 'public.crop_events', 'INSERT,UPDATE')
        OR has_table_privilege(current_user, 'public.crop_events', 'DELETE,TRUNCATE') THEN
        RAISE EXCEPTION '334: the ingestor reads crop_events and may not write it';
    END IF;
END $ingestor$;
RESET SESSION AUTHORIZATION;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('ingestor_reads_weekly_checks', 'ingestor_writes_no_crop_event'),
    'all_passed', true)::text;
