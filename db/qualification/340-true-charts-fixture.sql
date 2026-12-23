-- Run only inside an explicit rollback-only transaction after exact340, as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. With its own
-- search_path, Grafana's login reads every watering program that runs and the two sensors that are not trusted, and no
-- other runtime login may read the programs there. The dashboard's login reads the same two sensors and no third column
-- of the registry. The old rows of the register are closed. Nothing is written. The last line reports the result to the
-- qualifier.
DO $checks$
DECLARE
    v_programs constant bigint := (SELECT count(*) FROM verdify_lab_publisher_runtime.lab_watering);
    v_marked constant text[] := ARRAY['climate.soil_moisture_west', 'climate.soil_ph_south_1'];
BEGIN
    SET LOCAL ROLE verdify_grafana_runtime_login;
    SET LOCAL search_path = verdify_grafana_runtime, pg_catalog, public, pg_temp;
    IF v_programs = 0 OR (SELECT count(*) FROM watering_schedule
                           WHERE num_nulls(zone, kind, days, start_kind, start_min, on_s, count, gap_s) = 0) <> v_programs
    THEN
        RAISE EXCEPTION '340 Grafana does not read each of the % watering programs', v_programs;
    END IF;
    IF (SELECT array_agg(sensor_id ORDER BY sensor_id) FROM sensor_registry WHERE NOT trusted) IS DISTINCT FROM v_marked THEN
        RAISE EXCEPTION '340 Grafana does not read the two marks';
    END IF;

    SET LOCAL ROLE verdify_dashboard_runtime_login;
    SET LOCAL search_path = verdify_dashboard_runtime, pg_catalog, public, pg_temp;
    IF (SELECT array_agg(sensor_id ORDER BY sensor_id) FROM public.sensor_registry WHERE NOT trusted)
        IS DISTINCT FROM v_marked THEN
        RAISE EXCEPTION '340 the dashboard does not read the two marks';
    END IF;
    RESET ROLE;
    SET LOCAL search_path = pg_catalog, public, pg_temp;

    IF (SELECT array_agg(attname::text ORDER BY attname) FROM pg_attribute
         WHERE attrelid = 'public.sensor_registry'::regclass AND attnum > 0 AND NOT attisdropped
           AND has_column_privilege('verdify_dashboard_runtime_login', attrelid, attnum, 'SELECT'))
        IS DISTINCT FROM ARRAY['sensor_id', 'trusted'] THEN
        RAISE EXCEPTION '340 the dashboard reads another column of the registry';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles
                WHERE rolcanlogin AND rolname ~ '^verdify_.*_login$' AND rolname <> 'verdify_grafana_runtime_login'
                  AND NOT rolsuper AND has_table_privilege(oid, 'verdify_grafana_runtime.watering_schedule', 'SELECT')) THEN
        RAISE EXCEPTION '340 a runtime login other than Grafana may read watering_schedule';
    END IF;

    IF (SELECT count(*) FROM sensor_registry WHERE active IS FALSE AND sensor_id IN (
            'equipment.economiser_enabled', 'equipment.economiser_blocked', 'equipment.fog_closes_vent',
            'climate.hydro_battery_pct', 'climate.hydro_orp_mv', 'climate.hydro_tds_ppm', 'climate.co2_ppm')) <> 7
        OR EXISTS (SELECT 1 FROM greenhouse_sensor_config
                    WHERE is_required AND target_table = 'climate' AND target_column = 'co2_ppm')
        OR (SELECT count(*) FROM instrumentation_requirements WHERE current_status = 'complete'
               AND requirement_id IN ('par_ppfd', 'south_soil_probe_1_repair')) <> 2
        OR (SELECT count(*) FROM crop_tasks WHERE id BETWEEN 14 AND 20 AND status = 'canceled') <> 7
        OR EXISTS (SELECT 1 FROM maintenance_log WHERE next_due < DATE '2026-12-01')
        OR EXISTS (SELECT 1 FROM harvests WHERE notes LIKE '%test harvest%') THEN
        RAISE EXCEPTION '340 left an old row of the register open';
    END IF;
END $checks$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('grafana_reads_the_watering_programs', 'programs_grafana_only',
                               'grafana_and_dashboard_read_the_marks', 'dashboard_reads_two_columns',
                               'old_rows_closed'),
    'all_passed', true)::text;
