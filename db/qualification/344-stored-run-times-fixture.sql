-- Checks of migration 344 on a disposable copy of production (scripts/qualify-migration-successor.py). They run after the
-- migration and in its transaction, which is rolled back. The ingestor's login passes its start-up check, and reads the
-- three relations as its programs do. For the last 14 complete days the stored run times are those of daily_summary.
SET SESSION AUTHORIZATION verdify_ingestor_runtime_login;
SET LOCAL search_path = pg_catalog, public, pg_temp;
DO $ingestor$
DECLARE
    v_today constant date := (now() AT TIME ZONE 'America/Denver')::date;
    v_days bigint;
    v_other bigint;
BEGIN
    IF fn_runtime_attest_ordinary_login() IS NOT TRUE THEN
        RAISE EXCEPTION '344: the ingestor login fails its start-up check';
    END IF;
    SELECT count(DISTINCT s.date), count(*) FILTER (WHERE abs(x.minutes - m.on_minutes) > 0.05 OR x.starts <> m.cycles)
      INTO v_days, v_other
      FROM daily_summary s
     CROSS JOIN LATERAL (VALUES ('fan1', s.runtime_fan1_min, s.cycles_fan1), ('fan2', s.runtime_fan2_min, s.cycles_fan2),
           ('heat1', s.runtime_heat1_min, s.cycles_heat1), ('heat2', s.runtime_heat2_min, s.cycles_heat2),
           ('fog', s.runtime_fog_min, s.cycles_fog), ('vent', s.runtime_vent_min, s.cycles_vent),
           ('mister_south', s.runtime_mister_south_h * 60, s.cycles_mister_south),
           ('mister_west', s.runtime_mister_west_h * 60, s.cycles_mister_west),
           ('drip_wall', s.runtime_drip_wall_h * 60, s.cycles_drip_wall)) x(equipment, minutes, starts)
      JOIN mv_equipment_runtime_daily m ON m.day = s.date AND m.equipment = x.equipment AND m.greenhouse_id = 'vallery'
     WHERE s.date BETWEEN v_today - 14 AND v_today - 1 AND m.is_complete_day;
    IF v_days < 13 OR v_other > 0 THEN
        RAISE EXCEPTION '344: % days compared, % figures differ', v_days, v_other;
    END IF;
    PERFORM sensor_id FROM sensor_registry WHERE trusted;
    PERFORM * FROM v_water_event_attribution LIMIT 1;
    IF has_table_privilege('public.mv_equipment_runtime_daily', 'INSERT,UPDATE,DELETE,TRUNCATE')
        OR has_table_privilege('public.v_water_event_attribution', 'INSERT,UPDATE,DELETE,TRUNCATE')
        OR has_any_column_privilege('public.sensor_registry', 'INSERT,UPDATE')
        OR has_column_privilege('public.sensor_registry', 'notes', 'SELECT') THEN
        RAISE EXCEPTION '344: the ingestor login has more than the three rights to read';
    END IF;
END $ingestor$;
RESET SESSION AUTHORIZATION;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('start_up_check', 'stored_run_times_match_14_days', 'three_reads', 'no_other_right'),
    'all_passed', true)::text;
