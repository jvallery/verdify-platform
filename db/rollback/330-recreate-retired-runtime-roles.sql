-- Rollback of 330 (#1543): recreate the four retired runtime roles and the code of their two duty schemas.
-- Not a migration and never applied by the runner. To undo 330, copy this text into the next forward migration (with
-- its own predecessor and successor blocks and the seals it measures) and qualify it like any other. It holds no
-- credential: both logins come back as 328 left them, without a password verifier and expired.
-- Every statement below is copied byte for byte from the migration that first created the object:
--   268-six-runtime-workload-role-boundaries.sql (the HA backfill roles, schema, six insert views, their trigger
--   functions, triggers and grants), 276-ordinary-maintenance-runtime-boundaries.sql (the writer watchdog roles,
--   schema, two functions and grants), 327-compressed-chunk-readers-and-forecast-facade.sql (the HA backfill role's
--   EXECUTE on the two bloom functions, narrowed to that role) and 328 (no credential, expired).
-- tests/test_330_retired_runtime_roles_dropped_delivery.py proves each statement is in its source migration. The
-- views read public relations that may have changed since 268: a qualification of the rollback migration is what
-- proves the text still applies. Nothing 330 dropped held rows, so nothing else needs restoring.
-- The objects as they were before 330 are also archived in archive/phase4-drops-330-20261207 on the dump volume
-- (docs/runbooks/drop-archives.md, manifest 86d079c69406d6661b56d2ae5b0205ad0047c701b8ad1bd44216da21b8e8c0ad).

-- From 268.
CREATE ROLE verdify_ha_backfill_runtime NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

CREATE ROLE verdify_ha_backfill_runtime_login LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

GRANT verdify_ha_backfill_runtime TO verdify_ha_backfill_runtime_login WITH ADMIN FALSE, INHERIT TRUE, SET TRUE;

CREATE SCHEMA verdify_ha_backfill_runtime AUTHORIZATION verdify;

REVOKE ALL ON SCHEMA verdify_ha_backfill_runtime FROM PUBLIC;

GRANT USAGE ON SCHEMA verdify_ha_backfill_runtime TO verdify_ha_backfill_runtime;

ALTER ROLE verdify_ha_backfill_runtime_login SET search_path=verdify_ha_backfill_runtime,pg_catalog,public,pg_temp;

CREATE VIEW verdify_ha_backfill_runtime.climate WITH(security_barrier=true) AS SELECT "ts", "greenhouse_id", "abs_humidity", "co2_ppm", "dew_point", "dli_today", "ec_runoff_center", "enthalpy_delta", "flow_gpm", "house_temp_delta_f", "house_temp_target_f", "house_vpd_delta", "house_vpd_target", "intake_rh", "intake_vpd", "lightning_avg_dist_mi", "lightning_count", "lux", "mister_water_today", "moisture_center", "outdoor_illuminance", "outdoor_lux", "outdoor_rh_pct", "outdoor_temp_f", "ph_runoff_center", "precip_in", "pressure_hpa", "rh_avg", "rh_case", "rh_east", "rh_north", "rh_south", "rh_west", "soil_ec_south_1", "soil_moisture_south_1", "soil_moisture_south_2", "soil_moisture_west", "soil_temp_south_1", "soil_temp_south_2", "soil_temp_west", "solar_irradiance_w_m2", "solar_noon_min", "solar_phase", "solar_sunrise_min", "solar_sunset_min", "temp_avg", "temp_case", "temp_control", "temp_east", "temp_intake", "temp_north", "temp_south", "temp_west", "uv_index", "vpd_avg", "vpd_control", "vpd_delta_center", "vpd_delta_east", "vpd_delta_south", "vpd_delta_west", "vpd_east", "vpd_north", "vpd_south", "vpd_target_center", "vpd_target_east", "vpd_target_south", "vpd_target_west", "vpd_west", "water_total_gal", "wind_direction_deg", "wind_gust_mph", "wind_lull_mph", "wind_speed_mph", "air_density_kg_m3", "feels_like_f", "hydro_battery_pct", "hydro_ec_us_cm", "hydro_orp_mv", "hydro_ph", "hydro_tds_ppm", "hydro_water_temp_f", "precip_intensity_in_h", "vapor_pressure_inhg", "wet_bulb_temp_f", "wind_direction_avg_deg", "wind_speed_avg_mph" FROM public.v_runtime_climate_write;

REVOKE ALL ON verdify_ha_backfill_runtime.climate FROM PUBLIC;

CREATE FUNCTION verdify_ha_backfill_runtime.fn_insert_climate() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $insert$ BEGIN  INSERT INTO public.v_runtime_climate_write("ts", "greenhouse_id", "abs_humidity", "co2_ppm", "dew_point", "dli_today", "ec_runoff_center", "enthalpy_delta", "flow_gpm", "house_temp_delta_f", "house_temp_target_f", "house_vpd_delta", "house_vpd_target", "intake_rh", "intake_vpd", "lightning_avg_dist_mi", "lightning_count", "lux", "mister_water_today", "moisture_center", "outdoor_illuminance", "outdoor_lux", "outdoor_rh_pct", "outdoor_temp_f", "ph_runoff_center", "precip_in", "pressure_hpa", "rh_avg", "rh_case", "rh_east", "rh_north", "rh_south", "rh_west", "soil_ec_south_1", "soil_moisture_south_1", "soil_moisture_south_2", "soil_moisture_west", "soil_temp_south_1", "soil_temp_south_2", "soil_temp_west", "solar_irradiance_w_m2", "solar_noon_min", "solar_phase", "solar_sunrise_min", "solar_sunset_min", "temp_avg", "temp_case", "temp_control", "temp_east", "temp_intake", "temp_north", "temp_south", "temp_west", "uv_index", "vpd_avg", "vpd_control", "vpd_delta_center", "vpd_delta_east", "vpd_delta_south", "vpd_delta_west", "vpd_east", "vpd_north", "vpd_south", "vpd_target_center", "vpd_target_east", "vpd_target_south", "vpd_target_west", "vpd_west", "water_total_gal", "wind_direction_deg", "wind_gust_mph", "wind_lull_mph", "wind_speed_mph", "air_density_kg_m3", "feels_like_f", "hydro_battery_pct", "hydro_ec_us_cm", "hydro_orp_mv", "hydro_ph", "hydro_tds_ppm", "hydro_water_temp_f", "precip_intensity_in_h", "vapor_pressure_inhg", "wet_bulb_temp_f", "wind_direction_avg_deg", "wind_speed_avg_mph") VALUES(NEW."ts", coalesce(NEW.greenhouse_id,'vallery'), NEW."abs_humidity", NEW."co2_ppm", NEW."dew_point", NEW."dli_today", NEW."ec_runoff_center", NEW."enthalpy_delta", NEW."flow_gpm", NEW."house_temp_delta_f", NEW."house_temp_target_f", NEW."house_vpd_delta", NEW."house_vpd_target", NEW."intake_rh", NEW."intake_vpd", NEW."lightning_avg_dist_mi", NEW."lightning_count", NEW."lux", NEW."mister_water_today", NEW."moisture_center", NEW."outdoor_illuminance", NEW."outdoor_lux", NEW."outdoor_rh_pct", NEW."outdoor_temp_f", NEW."ph_runoff_center", NEW."precip_in", NEW."pressure_hpa", NEW."rh_avg", NEW."rh_case", NEW."rh_east", NEW."rh_north", NEW."rh_south", NEW."rh_west", NEW."soil_ec_south_1", NEW."soil_moisture_south_1", NEW."soil_moisture_south_2", NEW."soil_moisture_west", NEW."soil_temp_south_1", NEW."soil_temp_south_2", NEW."soil_temp_west", NEW."solar_irradiance_w_m2", NEW."solar_noon_min", NEW."solar_phase", NEW."solar_sunrise_min", NEW."solar_sunset_min", NEW."temp_avg", NEW."temp_case", NEW."temp_control", NEW."temp_east", NEW."temp_intake", NEW."temp_north", NEW."temp_south", NEW."temp_west", NEW."uv_index", NEW."vpd_avg", NEW."vpd_control", NEW."vpd_delta_center", NEW."vpd_delta_east", NEW."vpd_delta_south", NEW."vpd_delta_west", NEW."vpd_east", NEW."vpd_north", NEW."vpd_south", NEW."vpd_target_center", NEW."vpd_target_east", NEW."vpd_target_south", NEW."vpd_target_west", NEW."vpd_west", NEW."water_total_gal", NEW."wind_direction_deg", NEW."wind_gust_mph", NEW."wind_lull_mph", NEW."wind_speed_mph", NEW."air_density_kg_m3", NEW."feels_like_f", NEW."hydro_battery_pct", NEW."hydro_ec_us_cm", NEW."hydro_orp_mv", NEW."hydro_ph", NEW."hydro_tds_ppm", NEW."hydro_water_temp_f", NEW."precip_intensity_in_h", NEW."vapor_pressure_inhg", NEW."wet_bulb_temp_f", NEW."wind_direction_avg_deg", NEW."wind_speed_avg_mph"); RETURN NEW; END $insert$;

REVOKE ALL ON FUNCTION verdify_ha_backfill_runtime.fn_insert_climate() FROM PUBLIC;

CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.climate FOR EACH ROW EXECUTE FUNCTION verdify_ha_backfill_runtime.fn_insert_climate();

GRANT INSERT("ts", "greenhouse_id", "abs_humidity", "co2_ppm", "dew_point", "dli_today", "ec_runoff_center", "enthalpy_delta", "flow_gpm", "house_temp_delta_f", "house_temp_target_f", "house_vpd_delta", "house_vpd_target", "intake_rh", "intake_vpd", "lightning_avg_dist_mi", "lightning_count", "lux", "mister_water_today", "moisture_center", "outdoor_illuminance", "outdoor_lux", "outdoor_rh_pct", "outdoor_temp_f", "ph_runoff_center", "precip_in", "pressure_hpa", "rh_avg", "rh_case", "rh_east", "rh_north", "rh_south", "rh_west", "soil_ec_south_1", "soil_moisture_south_1", "soil_moisture_south_2", "soil_moisture_west", "soil_temp_south_1", "soil_temp_south_2", "soil_temp_west", "solar_irradiance_w_m2", "solar_noon_min", "solar_phase", "solar_sunrise_min", "solar_sunset_min", "temp_avg", "temp_case", "temp_control", "temp_east", "temp_intake", "temp_north", "temp_south", "temp_west", "uv_index", "vpd_avg", "vpd_control", "vpd_delta_center", "vpd_delta_east", "vpd_delta_south", "vpd_delta_west", "vpd_east", "vpd_north", "vpd_south", "vpd_target_center", "vpd_target_east", "vpd_target_south", "vpd_target_west", "vpd_west", "water_total_gal", "wind_direction_deg", "wind_gust_mph", "wind_lull_mph", "wind_speed_mph", "air_density_kg_m3", "feels_like_f", "hydro_battery_pct", "hydro_ec_us_cm", "hydro_orp_mv", "hydro_ph", "hydro_tds_ppm", "hydro_water_temp_f", "precip_intensity_in_h", "vapor_pressure_inhg", "wet_bulb_temp_f", "wind_direction_avg_deg", "wind_speed_avg_mph") ON verdify_ha_backfill_runtime.climate TO verdify_ha_backfill_runtime;

GRANT SELECT ON verdify_ha_backfill_runtime.climate TO verdify_ha_backfill_runtime;

CREATE VIEW verdify_ha_backfill_runtime.diagnostics WITH(security_barrier=true) AS SELECT "ts", "wifi_rssi", "heap_bytes", "heap_min_free_kb", "heap_largest_free_block_kb", "uptime_s", "probe_health", "reset_reason", "firmware_version", "active_probe_count", "relief_cycle_count", "vent_latch_timer_s", "sealed_timer_s", "vpd_watch_timer_s", "mist_backoff_timer_s", "vent_mist_assist_active", "effective_heat_target_f", "effective_cool_stage2_delta_f", "effective_vpd_hysteresis_kpa", "effective_dehum_aggressive_kpa", "controller_time_epoch", "controller_local_hour", "sntp_valid", "sntp_miss_count", "last_sntp_sync_age_s", "band_source", "zone_wet_granted", "greenhouse_id" FROM public.v_runtime_diagnostics_write;

REVOKE ALL ON verdify_ha_backfill_runtime.diagnostics FROM PUBLIC;

CREATE FUNCTION verdify_ha_backfill_runtime.fn_insert_diagnostics() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $insert$ BEGIN  INSERT INTO public.v_runtime_diagnostics_write("ts", "wifi_rssi", "heap_bytes", "heap_min_free_kb", "heap_largest_free_block_kb", "uptime_s", "probe_health", "reset_reason", "firmware_version", "active_probe_count", "relief_cycle_count", "vent_latch_timer_s", "sealed_timer_s", "vpd_watch_timer_s", "mist_backoff_timer_s", "vent_mist_assist_active", "effective_heat_target_f", "effective_cool_stage2_delta_f", "effective_vpd_hysteresis_kpa", "effective_dehum_aggressive_kpa", "controller_time_epoch", "controller_local_hour", "sntp_valid", "sntp_miss_count", "last_sntp_sync_age_s", "band_source", "zone_wet_granted", "greenhouse_id") VALUES(NEW."ts", NEW."wifi_rssi", NEW."heap_bytes", NEW."heap_min_free_kb", NEW."heap_largest_free_block_kb", NEW."uptime_s", NEW."probe_health", NEW."reset_reason", NEW."firmware_version", NEW."active_probe_count", NEW."relief_cycle_count", NEW."vent_latch_timer_s", NEW."sealed_timer_s", NEW."vpd_watch_timer_s", NEW."mist_backoff_timer_s", NEW."vent_mist_assist_active", NEW."effective_heat_target_f", NEW."effective_cool_stage2_delta_f", NEW."effective_vpd_hysteresis_kpa", NEW."effective_dehum_aggressive_kpa", NEW."controller_time_epoch", NEW."controller_local_hour", NEW."sntp_valid", NEW."sntp_miss_count", NEW."last_sntp_sync_age_s", NEW."band_source", NEW."zone_wet_granted", coalesce(NEW.greenhouse_id,'vallery')); RETURN NEW; END $insert$;

REVOKE ALL ON FUNCTION verdify_ha_backfill_runtime.fn_insert_diagnostics() FROM PUBLIC;

CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.diagnostics FOR EACH ROW EXECUTE FUNCTION verdify_ha_backfill_runtime.fn_insert_diagnostics();

GRANT INSERT("ts", "wifi_rssi", "heap_bytes", "heap_min_free_kb", "heap_largest_free_block_kb", "uptime_s", "probe_health", "reset_reason", "firmware_version", "active_probe_count", "relief_cycle_count", "vent_latch_timer_s", "sealed_timer_s", "vpd_watch_timer_s", "mist_backoff_timer_s", "vent_mist_assist_active", "effective_heat_target_f", "effective_cool_stage2_delta_f", "effective_vpd_hysteresis_kpa", "effective_dehum_aggressive_kpa", "controller_time_epoch", "controller_local_hour", "sntp_valid", "sntp_miss_count", "last_sntp_sync_age_s", "band_source", "zone_wet_granted", "greenhouse_id") ON verdify_ha_backfill_runtime.diagnostics TO verdify_ha_backfill_runtime;

GRANT SELECT ON verdify_ha_backfill_runtime.diagnostics TO verdify_ha_backfill_runtime;

CREATE VIEW verdify_ha_backfill_runtime.energy WITH(security_barrier=true) AS SELECT "ts", "watts_total", "watts_heat", "watts_fans", "watts_other", "kwh_today", "measurement_revision", "ch0_power_w", "ch1_power_w", "ch0_source_ts", "ch1_source_ts", "ch0_entity_id", "ch1_entity_id", "ch0_quality", "ch1_quality" FROM public.v_runtime_energy_write;

REVOKE ALL ON verdify_ha_backfill_runtime.energy FROM PUBLIC;

CREATE FUNCTION verdify_ha_backfill_runtime.fn_insert_energy() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $insert$ BEGIN  INSERT INTO public.v_runtime_energy_write("ts", "watts_total", "watts_heat", "watts_fans", "watts_other", "kwh_today", "measurement_revision", "ch0_power_w", "ch1_power_w", "ch0_source_ts", "ch1_source_ts", "ch0_entity_id", "ch1_entity_id", "ch0_quality", "ch1_quality") VALUES(NEW."ts", NEW."watts_total", NEW."watts_heat", NEW."watts_fans", NEW."watts_other", NEW."kwh_today", NEW."measurement_revision", NEW."ch0_power_w", NEW."ch1_power_w", NEW."ch0_source_ts", NEW."ch1_source_ts", NEW."ch0_entity_id", NEW."ch1_entity_id", NEW."ch0_quality", NEW."ch1_quality"); RETURN NEW; END $insert$;

REVOKE ALL ON FUNCTION verdify_ha_backfill_runtime.fn_insert_energy() FROM PUBLIC;

CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.energy FOR EACH ROW EXECUTE FUNCTION verdify_ha_backfill_runtime.fn_insert_energy();

GRANT INSERT("ts", "watts_total", "watts_heat", "watts_fans", "watts_other", "kwh_today", "measurement_revision", "ch0_power_w", "ch1_power_w", "ch0_source_ts", "ch1_source_ts", "ch0_entity_id", "ch1_entity_id", "ch0_quality", "ch1_quality") ON verdify_ha_backfill_runtime.energy TO verdify_ha_backfill_runtime;

GRANT SELECT ON verdify_ha_backfill_runtime.energy TO verdify_ha_backfill_runtime;

CREATE VIEW verdify_ha_backfill_runtime.equipment_state WITH(security_barrier=true) AS SELECT "equipment", "greenhouse_id", "state", "ts" FROM public.v_runtime_equipment_state_write;

REVOKE ALL ON verdify_ha_backfill_runtime.equipment_state FROM PUBLIC;

CREATE FUNCTION verdify_ha_backfill_runtime.fn_insert_equipment_state() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $insert$ BEGIN  INSERT INTO public.v_runtime_equipment_state_write("equipment", "greenhouse_id", "state", "ts") VALUES(NEW."equipment", coalesce(NEW.greenhouse_id,'vallery'), NEW."state", NEW."ts"); RETURN NEW; END $insert$;

REVOKE ALL ON FUNCTION verdify_ha_backfill_runtime.fn_insert_equipment_state() FROM PUBLIC;

CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.equipment_state FOR EACH ROW EXECUTE FUNCTION verdify_ha_backfill_runtime.fn_insert_equipment_state();

GRANT INSERT("equipment", "greenhouse_id", "state", "ts") ON verdify_ha_backfill_runtime.equipment_state TO verdify_ha_backfill_runtime;

GRANT SELECT ON verdify_ha_backfill_runtime.equipment_state TO verdify_ha_backfill_runtime;

CREATE VIEW verdify_ha_backfill_runtime.system_state WITH(security_barrier=true) AS SELECT "ts", "entity", "value", "greenhouse_id" FROM public.v_runtime_system_state_write;

REVOKE ALL ON verdify_ha_backfill_runtime.system_state FROM PUBLIC;

CREATE FUNCTION verdify_ha_backfill_runtime.fn_insert_system_state() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $insert$ BEGIN  INSERT INTO public.v_runtime_system_state_write("ts", "entity", "value", "greenhouse_id") VALUES(NEW."ts", NEW."entity", NEW."value", coalesce(NEW.greenhouse_id,'vallery')); RETURN NEW; END $insert$;

REVOKE ALL ON FUNCTION verdify_ha_backfill_runtime.fn_insert_system_state() FROM PUBLIC;

CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.system_state FOR EACH ROW EXECUTE FUNCTION verdify_ha_backfill_runtime.fn_insert_system_state();

GRANT INSERT("ts", "entity", "value", "greenhouse_id") ON verdify_ha_backfill_runtime.system_state TO verdify_ha_backfill_runtime;

GRANT SELECT ON verdify_ha_backfill_runtime.system_state TO verdify_ha_backfill_runtime;

CREATE VIEW verdify_ha_backfill_runtime.setpoint_snapshot WITH(security_barrier=true) AS SELECT "ts", "parameter", "value", "zone", "band_role", "target_value", "greenhouse_id" FROM public.v_runtime_setpoint_snapshot_write;

REVOKE ALL ON verdify_ha_backfill_runtime.setpoint_snapshot FROM PUBLIC;

CREATE FUNCTION verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $insert$ BEGIN  INSERT INTO public.v_runtime_setpoint_snapshot_write("ts", "parameter", "value", "zone", "band_role", "target_value", "greenhouse_id") VALUES(NEW."ts", NEW."parameter", NEW."value", NEW."zone", NEW."band_role", NEW."target_value", coalesce(NEW.greenhouse_id,'vallery')); RETURN NEW; END $insert$;

REVOKE ALL ON FUNCTION verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot() FROM PUBLIC;

CREATE TRIGGER insert_duty INSTEAD OF INSERT ON verdify_ha_backfill_runtime.setpoint_snapshot FOR EACH ROW EXECUTE FUNCTION verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot();

GRANT INSERT("ts", "parameter", "value", "zone", "band_role", "target_value", "greenhouse_id") ON verdify_ha_backfill_runtime.setpoint_snapshot TO verdify_ha_backfill_runtime;

GRANT SELECT ON verdify_ha_backfill_runtime.setpoint_snapshot TO verdify_ha_backfill_runtime;

-- From 276.
CREATE ROLE verdify_writer_watchdog_runtime NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE verdify_writer_watchdog_runtime_login LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT verdify_writer_watchdog_runtime TO verdify_writer_watchdog_runtime_login WITH ADMIN FALSE, INHERIT TRUE, SET TRUE;
CREATE SCHEMA verdify_writer_watchdog_runtime AUTHORIZATION verdify;
REVOKE ALL ON SCHEMA verdify_writer_watchdog_runtime FROM PUBLIC;
GRANT USAGE ON SCHEMA verdify_writer_watchdog_runtime TO verdify_writer_watchdog_runtime;
ALTER ROLE verdify_writer_watchdog_runtime_login SET search_path=verdify_writer_watchdog_runtime,pg_catalog,public,pg_temp;

CREATE FUNCTION verdify_writer_watchdog_runtime.fn_attest_login() RETURNS boolean
 LANGUAGE sql STABLE SECURITY INVOKER SET search_path=pg_catalog,public,pg_temp AS $attest$
 SELECT current_user=session_user AND current_user='verdify_writer_watchdog_runtime_login'
 AND r.rolcanlogin AND r.rolinherit AND NOT r.rolsuper AND NOT r.rolcreatedb
 AND NOT r.rolcreaterole AND NOT r.rolreplication AND NOT r.rolbypassrls
 AND NOT has_database_privilege(current_user,current_database(),'CREATE')
 AND NOT has_schema_privilege(current_user,'public','CREATE')
 AND NOT has_schema_privilege(current_user,'verdify_writer_watchdog_runtime','CREATE')
 AND (SELECT count(*) FROM pg_auth_members m WHERE m.member=r.oid)=1
 AND EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles d ON d.oid=m.roleid
   WHERE m.member=r.oid AND d.rolname='verdify_writer_watchdog_runtime' AND NOT m.admin_option
   AND m.inherit_option AND m.set_option AND NOT d.rolcanlogin AND NOT d.rolinherit
   AND NOT d.rolsuper AND NOT d.rolcreatedb AND NOT d.rolcreaterole
   AND NOT d.rolreplication AND NOT d.rolbypassrls)
 AND (SELECT count(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname='verdify_writer_watchdog_runtime'))=0
 AND (SELECT count(*) FROM pg_auth_members WHERE roleid=(SELECT oid FROM pg_roles WHERE rolname='verdify_writer_watchdog_runtime'))=1
 AND NOT has_table_privilege(current_user,'public.alert_log','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.alert_log','SELECT,INSERT,UPDATE,REFERENCES')
 AND NOT has_table_privilege(current_user,'public.climate','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.climate','SELECT,INSERT,UPDATE,REFERENCES')
 AND NOT has_table_privilege(current_user,'public.control_assignments','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.control_assignments','SELECT,INSERT,UPDATE,REFERENCES')
 AND NOT has_table_privilege(current_user,'public.effective_policy_vectors','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.effective_policy_vectors','SELECT,INSERT,UPDATE,REFERENCES')
 AND NOT has_table_privilege(current_user,'public.policy_delivery_outbox','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.policy_delivery_outbox','SELECT,INSERT,UPDATE,REFERENCES')
 AND NOT has_table_privilege(current_user,'public.policy_exposures','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.policy_exposures','SELECT,INSERT,UPDATE,REFERENCES')
 FROM pg_roles r WHERE r.rolname=current_user
 $attest$;
 REVOKE ALL ON FUNCTION verdify_writer_watchdog_runtime.fn_attest_login() FROM PUBLIC;
 GRANT EXECUTE ON FUNCTION verdify_writer_watchdog_runtime.fn_attest_login() TO verdify_writer_watchdog_runtime;

CREATE FUNCTION verdify_writer_watchdog_runtime.fn_sweep(p_lease_state text,p_lease_age_s bigint)
 RETURNS TABLE(climate_age_s bigint,writer_decision text,telemetry_decision text)
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $sweep$
BEGIN
 IF session_user <> 'verdify_writer_watchdog_runtime_login' THEN
  RAISE EXCEPTION 'watchdog caller outside duty' USING ERRCODE='42501';
 END IF;
 IF p_lease_state IS NULL OR p_lease_state NOT IN ('found','absent','read_failed')
 OR (p_lease_state='found' AND (p_lease_age_s IS NULL OR p_lease_age_s<0))
 OR (p_lease_state<>'found' AND p_lease_age_s IS NOT NULL) THEN
  RAISE EXCEPTION 'invalid watchdog lease metadata' USING ERRCODE='22023';
 END IF;
 writer_decision:='skipped';
 IF p_lease_state='absent' OR (p_lease_state='found' AND p_lease_age_s>180) THEN
  INSERT INTO public.alert_log(alert_type,severity,category,message,details,source)
   SELECT 'writer_absent','critical','system',
    'WRITER ABSENT: verdify-ingestor-writer lease stale/missing (age_s='||coalesce(p_lease_age_s::text,'absent')||'). Telemetry, setpoint dispatch, and the in-ingestor alert engine are all down; the ESP32 holds its on-chip band.',
    json_build_object('lease_found',p_lease_state='found','lease_age_s',p_lease_age_s,'threshold_s',180)::jsonb,'writer_watchdog'
   WHERE NOT EXISTS(SELECT 1 FROM public.alert_log WHERE alert_type='writer_absent' AND resolved_at IS NULL);
  writer_decision:='critical';
 ELSIF p_lease_state='found' THEN
  UPDATE public.alert_log SET resolved_at=now(),disposition='resolved',resolved_by='writer_watchdog',resolution='writer lease fresh again'
   WHERE alert_type='writer_absent' AND source='writer_watchdog' AND resolved_at IS NULL;
  writer_decision:='resolved';
 END IF;
 SELECT round(extract(epoch FROM now()-max(ts)))::bigint INTO climate_age_s FROM public.climate;
 IF climate_age_s IS NOT NULL AND climate_age_s>600 THEN
  INSERT INTO public.alert_log(alert_type,severity,category,message,details,source)
   SELECT 'telemetry_stall','critical','system',
    'TELEMETRY STALL: newest climate row is '||climate_age_s::text||'s old (threshold 600s). Writer may be connected but not persisting.',
    json_build_object('climate_age_s',climate_age_s,'threshold_s',600)::jsonb,'writer_watchdog'
   WHERE NOT EXISTS(SELECT 1 FROM public.alert_log WHERE alert_type='telemetry_stall' AND resolved_at IS NULL);
  telemetry_decision:='critical';
 ELSE
  UPDATE public.alert_log SET resolved_at=now(),disposition='resolved',resolved_by='writer_watchdog',resolution='climate rows landing again'
   WHERE alert_type='telemetry_stall' AND source='writer_watchdog' AND resolved_at IS NULL;
  telemetry_decision:='resolved';
 END IF;
 RETURN NEXT;
END $sweep$;
REVOKE ALL ON FUNCTION verdify_writer_watchdog_runtime.fn_sweep(text,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION verdify_writer_watchdog_runtime.fn_sweep(text,bigint) TO verdify_writer_watchdog_runtime;

-- From 327, for the HA backfill role only.
GRANT EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),
    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])
    TO verdify_ha_backfill_runtime;

-- As 328 left both logins.
ALTER ROLE verdify_writer_watchdog_runtime_login PASSWORD NULL VALID UNTIL '1970-01-01 00:00:00+00';
ALTER ROLE verdify_ha_backfill_runtime_login PASSWORD NULL VALID UNTIL '1970-01-01 00:00:00+00';
