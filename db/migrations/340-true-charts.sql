-- 340 (#2197, #2118 items E and G, #2235): what the public charts and the dashboard's Soil page need to leave wrong
-- values out, and an end for old rows of the register. No seal moves: neither the api, the ingestor nor MCP may read the
-- registry or Grafana's views.
-- - sensor_registry.trusted is false for a sensor that reports, but reports wrong values. Two rows get the mark.
-- - Grafana reads the watering programs that the controller runs through the view that the lab site has (331).
-- - Seven channels go inactive: three switches of the old climate law; three of the tank probe, two of which never gave
--   a real value and one of which nothing has stored since the start of November 2026; and the sensor for carbon
--   dioxide, stuck near 3,100 ppm since June 2026, which the ingestor stops storing (#2118 G).
-- - The light meter and the new south soil probe are no longer listed as missing.
-- - Seven tasks that a chat command generated in May are canceled. Two maintenance items lose their due date in May: the
--   south probe is replaced, and the center's probes stay in instrumentation_requirements.
-- - The two test harvests are deleted. Both had 0 units, no weight and the zone east: 3 (planting 19, 2026-11-06
--   14:32:22 UTC, "W6 lane F test harvest (no produce): partial-harvest write-path check") and 4 (planting 21, 2026-11-06
--   14:36:26 UTC, "W6 lane F test harvest (no produce)").
-- Rollback: every older image works with this schema. A later migration can set a row back.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=339 AND filename='db/migrations/339-fast-reads.sql'
            AND sha256='4e30cfff3fa9d19940ff9237f2575ed55332a4db77d7693a5154a8cb35f8a56f'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>339)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '340 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- A reader takes the view before its table.
LOCK TABLE verdify_grafana_runtime.sensor_registry IN ACCESS EXCLUSIVE MODE;
ALTER TABLE public.sensor_registry ADD COLUMN trusted boolean NOT NULL DEFAULT true;
COMMENT ON COLUMN public.sensor_registry.trusted IS
    'false: the sensor reports, but its values are known to be wrong. Charts and the dashboard leave it out.';
UPDATE public.sensor_registry AS r SET trusted = false, notes = d.notes
  FROM (VALUES ('climate.soil_moisture_west', 'Exactly 100 % since 2026-11-25'),
               ('climate.soil_ph_south_1', 'Close to 3.0, the bottom of its scale, since 2026-11-25')) AS d(sensor_id, notes)
 WHERE r.sensor_id = d.sensor_id;
GRANT SELECT (sensor_id, trusted) ON public.sensor_registry TO verdify_dashboard_runtime;

CREATE OR REPLACE VIEW verdify_grafana_runtime.sensor_registry WITH (security_barrier=true) AS
SELECT sensor_id, entity_id, type, zone, "position", source_table, source_column, unit, expected_interval_s, active,
       notes, created_at, description, installed_date, updated_at, trusted
  FROM public.sensor_registry;

CREATE VIEW verdify_grafana_runtime.watering_schedule WITH (security_barrier=true) AS
SELECT zone, kind, days, start_kind, start_min, on_s, count, gap_s FROM verdify_lab_publisher_runtime.lab_watering;
COMMENT ON VIEW verdify_grafana_runtime.watering_schedule IS
    'The watering programs that the controller runs, for the public chart (340). The columns are those of lab_watering.';
REVOKE ALL ON verdify_grafana_runtime.watering_schedule FROM PUBLIC;
GRANT SELECT ON verdify_grafana_runtime.watering_schedule TO verdify_grafana_runtime;

UPDATE public.sensor_registry SET active = false WHERE sensor_id IN (
    'equipment.economiser_enabled', 'equipment.economiser_blocked', 'equipment.fog_closes_vent',
    'climate.hydro_battery_pct', 'climate.hydro_orp_mv', 'climate.hydro_tds_ppm', 'climate.co2_ppm');
UPDATE public.greenhouse_sensor_config SET is_required = false
 WHERE target_table = 'climate' AND target_column = 'co2_ppm';

UPDATE public.instrumentation_requirements AS r
   SET current_status = 'complete', target_column = d.target_column, blocks_story = d.blocks_story,
       recommended_source = d.recommended_source, updated_at = now()
  FROM (VALUES
    ('par_ppfd', 'ppfd_umol_m2_s', 'Nothing: the light meter has reported since November 24, 2026.',
     'Installed: SEN0641 light meter.'),
    ('south_soil_probe_1_repair', 'soil_moisture_south_1', 'Nothing: the new probe has reported since November 25, 2026.',
     'Replaced: SEN0604 soil probe.')
    ) AS d(requirement_id, target_column, blocks_story, recommended_source)
 WHERE r.requirement_id = d.requirement_id;

UPDATE public.crop_tasks SET status = 'canceled' WHERE id BETWEEN 14 AND 20 AND status = 'open';
UPDATE public.maintenance_log SET next_due = NULL WHERE id IN (10, 11);
DELETE FROM public.harvests WHERE id IN (3, 4) AND unit_count = 0 AND weight_kg IS NULL;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '340 changed a runtime boundary'; END IF;
END $successor$;
