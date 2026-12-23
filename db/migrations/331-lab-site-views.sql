-- 331 (#2227): the numbers of lab.verdify.ai come from eight small views in the lab publisher's own schema.
-- The publisher's login reads only verdify_lab_publisher_runtime (268). It already reads climate, crops,
-- daily_summary, equipment_state and v_dli_daily there. The eight views below add the rest that
-- scripts/lab-numbers.py and scripts/lab-export-csv.py publish, column by column. What is not named here cannot reach
-- the site: no text of a review, no reason or actor of a watering run, no run that a person started, no watering
-- schedule that waits for a sensor fault, and of crop_band_anchors only the four edges of the house band.
-- Each view belongs to verdify, is a security barrier and is readable by verdify_lab_publisher_runtime alone, which
-- the login inherits. They call no function of ours, so the login needs no further EXECUTE.
-- No runtime seal moves: the digests read the API, ingestor and MCP roles, and this schema is the publisher's. Both
-- blocks pin 330's seals (the same as 329's).
-- Rollback: a later migration drops the eight views.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=330 AND filename='db/migrations/330-keep-climate-and-energy-readings.sql'
            AND sha256='9b9c83954b493a9d6cdb6837c8ae99ca957dce8ab141315085723157d9e299db'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>330)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class c
             WHERE c.relnamespace='verdify_lab_publisher_runtime'::regnamespace AND c.relname LIKE 'lab\_%')
    THEN RAISE EXCEPTION '331 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE VIEW verdify_lab_publisher_runtime.lab_day WITH (security_barrier=true) AS
    SELECT date, complete, graded_min, both_in_band_pct, temp_in_band_pct, vpd_in_band_pct, starts_climate,
           kwh_metered_24h
      FROM public.v_daily_record;
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_day IS
    'The daily record for the lab site (331): minutes and share of the house in the band, starts of the six climate '
    'machines, metered electricity.';

CREATE VIEW verdify_lab_publisher_runtime.lab_wall_day WITH (security_barrier=true) AS
    SELECT date, probe AS wall, both_graded_min, both_in_min, temp_graded_min, temp_in_min, temp_below_min,
           temp_above_min, vpd_graded_min, vpd_in_min, vpd_below_min, vpd_above_min
      FROM public.daily_band_compliance_probe;
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_wall_day IS
    'Minutes of each wall probe in, below and above the band, one row a day and wall, for the lab site (331).';

CREATE VIEW verdify_lab_publisher_runtime.lab_band WITH (security_barrier=true) AS
    SELECT series, anchor, value, (updated_at AT TIME ZONE 'America/Denver')::date AS changed_on
      FROM public.crop_band_anchors
     WHERE crop_type = 'house' AND series IN ('temp_low', 'temp_high', 'vpd_low', 'vpd_high');
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_band IS
    'The 16 values of the band the owner has set for the house, for the lab site (331). No other row of the table.';

CREATE VIEW verdify_lab_publisher_runtime.lab_watering WITH (security_barrier=true) AS
    SELECT l.zone, l.kind, s.days, s.start_kind, s.start_min, s.on_s, s.count, s.gap_s
      FROM public.irrigation_slot s
      JOIN public.irrigation_line l ON l.greenhouse_id = s.greenhouse_id AND l.line_id = s.line_id
     WHERE s.enabled AND NOT s.degraded_only AND l.enabled AND NOT l.reserved AND l.schedule_member IS NOT FALSE
       AND (l.paused_until IS NULL OR l.paused_until <= now());
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_watering IS
    'The watering programs that are switched on, for the lab site (331). days is a mask of weekdays, bit 0 = Monday; '
    'start_min counts from midnight for start_kind clock, else from sunrise, solar noon or sunset.';

CREATE VIEW verdify_lab_publisher_runtime.lab_watering_run WITH (security_barrier=true) AS
    SELECT r.local_day AS date, l.zone, l.kind,
           CASE WHEN r.outcome = 'ok' THEN 'done'
                WHEN r.outcome IN ('short', 'stopped', 'preempted') THEN 'short'
                WHEN r.outcome IN ('missed', 'skipped', 'cap') THEN 'missed' END AS result
      FROM public.irrigation_ledger r
      JOIN public.irrigation_line l ON l.greenhouse_id = r.greenhouse_id AND l.line_id = r.line_id
     WHERE r.cause IN ('schedule', 'feed');
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_watering_run IS
    'Every planned watering run and how it ended, for the lab site (331): done, short (the valve closed early), missed '
    '(it did not open), or null while there is no result.';

CREATE VIEW verdify_lab_publisher_runtime.lab_water_day WITH (security_barrier=true) AS
    SELECT (day AT TIME ZONE 'America/Denver')::date AS date, used_gal AS gallons
      FROM public.v_water_daily;
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_water_day IS
    'Gallons through the water meter, one row a day, for the lab site (331).';

CREATE VIEW verdify_lab_publisher_runtime.lab_tank WITH (security_barrier=true) AS
    SELECT ts, ph, ph_in_range, ec_us_cm AS salt, ec_in_range AS salt_in_range, water_temp_f AS temp, temp_in_range
      FROM public.v_hydro_status;
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_tank IS
    'The last reading of the hydroponic tank and whether it is in the ranges of v_hydro_status, for the lab site (331).';

CREATE VIEW verdify_lab_publisher_runtime.lab_review_day WITH (security_barrier=true) AS
    SELECT review_date AS date
      FROM public.planner_review
     WHERE kind = 'daily' AND status = 'written';
COMMENT ON VIEW verdify_lab_publisher_runtime.lab_review_day IS
    'The days with a daily review, for the lab site (331). Its text stays out.';

REVOKE ALL ON verdify_lab_publisher_runtime.lab_day, verdify_lab_publisher_runtime.lab_wall_day,
    verdify_lab_publisher_runtime.lab_band, verdify_lab_publisher_runtime.lab_watering,
    verdify_lab_publisher_runtime.lab_watering_run, verdify_lab_publisher_runtime.lab_water_day,
    verdify_lab_publisher_runtime.lab_tank, verdify_lab_publisher_runtime.lab_review_day FROM PUBLIC;
GRANT SELECT ON verdify_lab_publisher_runtime.lab_day, verdify_lab_publisher_runtime.lab_wall_day,
    verdify_lab_publisher_runtime.lab_band, verdify_lab_publisher_runtime.lab_watering,
    verdify_lab_publisher_runtime.lab_watering_run, verdify_lab_publisher_runtime.lab_water_day,
    verdify_lab_publisher_runtime.lab_tank, verdify_lab_publisher_runtime.lab_review_day
    TO verdify_lab_publisher_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Eight views, each verdify's, a security barrier, and readable by the publisher's role alone.
        OR (SELECT count(*) FROM pg_catalog.pg_class c
             WHERE c.relnamespace='verdify_lab_publisher_runtime'::regnamespace AND c.relname LIKE 'lab\_%'
               AND c.relkind='v' AND pg_catalog.pg_get_userbyid(c.relowner)='verdify'
               AND 'security_barrier=true'=ANY(c.reloptions)
               AND (SELECT array_agg(a.grantee::regrole::text || ':' || a.privilege_type)
                      FROM pg_catalog.aclexplode(c.relacl) a WHERE a.grantee<>c.relowner)
                   = ARRAY['verdify_lab_publisher_runtime:SELECT'])<>8
    THEN RAISE EXCEPTION '331 changed a runtime boundary'; END IF;
END $successor$;
