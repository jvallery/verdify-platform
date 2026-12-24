-- 346 (#2370, #2365): what no program writes or reads any more since #2415 leaves the database: 19 tables, a
-- daily job, eleven functions, two views, five columns, the carbon dioxide in two views and the extension vector.
-- - No DROP says CASCADE, so an object that stays and depends on one that goes stops the migration. PostgreSQL does not
--   see a name in the text of a function or in a job; the block after the drops looks there.
-- - weather_forecast_archive and daily_climate_metric_revisions grew until this file ran. Their rows younger than the
--   archive go with them: the forecasts of the last 30 days are in weather_forecast, and daily_summary has the last
--   value of each day. daily_summary has no guard against TRUNCATE any more.
-- - Three runtime logins lose rights that no program uses.
-- docs/runbooks/drop-archives.md records the archive of everything dropped here. All three login seals move.
-- Nine tables that stay are locked from the LOCK until the commit, among them climate_action_log, whose rows have no
-- queue: pause the API, MCP and the operator API for this file (docs/runbooks/laptop-operator.md, "Exclusive-lock
-- windows"). It needs the images of #2415 or later: an older ingestor, MCP server or dashboard asks
-- fn_mcp_armed_assignment_context() at every recorded change.
-- Rollback: a later migration creates the objects again from that archive.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=345 AND filename='db/migrations/345-controller-address-leaves-the-table.sql'
            AND sha256='a1c5db9c46f476c5e327b1ab3b9543d52adef0204d78875bdea56a5c0aeae9cc'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>345)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '6dcd6e15bf55213b0ef235a35d0e5befda4a3dea655755b6e7b94bdf06fbd94e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'ea815a289022cd1afeb35734d034b5d676ade53822989f6cc2cc844c2323de6b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '346 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- A table goes only with the rows that its archive holds. The two that still grew are compared up to its moment.
DO $rows$
DECLARE
    v_complete_to constant timestamptz := '2026-12-24 22:49:05.357046+00';
    v_table text;
    v_clock text;
    v_archived bigint;
    v_rows bigint;
BEGIN
    IF v_complete_to < now() - interval '4 days' THEN
        RAISE EXCEPTION '346 refuses: its archive ends at %', v_complete_to;
    END IF;
    FOR v_table, v_clock, v_archived IN SELECT t, c, n FROM (VALUES
        ('weather_forecast_archive', 'archived_at <= $1', 319194),
        ('daily_climate_metric_revisions', 'recorded_at <= $1', 19029),
        ('site_content', 'true', 422), ('playbook_content', 'true', 124), ('utility_cost', 'true', 49),
        ('irrigation_log', 'true', 131), ('irrigation_schedule', 'true', 2), ('equipment_assets', 'true', 17),
        ('sensors', 'true', 19), ('switches', 'true', 16), ('greenhouse_sensor_config', 'true', 176),
        ('pressure_groups', 'true', 2), ('water_systems', 'true', 10), ('control_experiments', 'true', 1),
        ('control_assignments', 'true', 0), ('effective_policy_vectors', 'true', 0), ('policy_exposures', 'true', 0),
        ('policy_delivery_outbox', 'true', 0), ('policy_device_snapshots', 'true', 0),
        ('image_observations', 'embedding IS NOT NULL', 21), ('activity_log', 'experiment_id IS NOT NULL', 0),
        ('climate_action_log', 'num_nonnulls(policy_vector_id, policy_generation, policy_activation_sha256) > 0', 0)
        ) AS archive(t, c, n)
    LOOP
        EXECUTE format('SELECT count(*) FROM public.%I WHERE %s', v_table, v_clock)
            INTO v_rows USING v_complete_to;
        IF v_rows IS DISTINCT FROM v_archived THEN
            RAISE EXCEPTION '346 refuses: % holds % rows, its archive %', v_table, v_rows, v_archived;
        END IF;
    END LOOP;
END $rows$;

CREATE TEMP TABLE names_before ON COMMIT DROP AS SELECT relname AS name FROM pg_class UNION SELECT proname FROM pg_proc;

-- The login checks lose only the text that names what goes; owner, grants and every other byte stay.
DO $edit$
DECLARE
    edit record;
    definition text;
BEGIN
    FOR edit IN SELECT * FROM (VALUES
        ('public.fn_runtime_ordinary_boundary_digest(text)',
$old$        'control_experiments', 'control_assignments',
        'effective_policy_vectors', 'policy_delivery_outbox',
        'policy_device_snapshots', 'policy_exposures',
$old$, ''),
        ('public.fn_runtime_ordinary_boundary_digest(text)',
$old$        'policy_device_snapshots_snapshot_id_seq',
        'water_meter_events_id_seq'
    ];
    v_protected_sequences text[] := ARRAY[
        'policy_device_snapshots_snapshot_id_seq',
$old$, $new$        'water_meter_events_id_seq'
    ];
    v_protected_sequences text[] := ARRAY[
$new$),
        ('public.fn_runtime_ordinary_boundary_digest(text)',
$old$cardinality(v_protected_relations) <> 28
       OR pg_catalog.cardinality(v_protected_sequences) <> 2$old$, $new$cardinality(v_protected_relations) <> 21
       OR pg_catalog.cardinality(v_protected_sequences) <> 1$new$),
        ('public.fn_mcp_runtime_attest_ordinary_login()',
$old$       OR pg_catalog.has_table_privilege(
              'verdify_mcp_runtime_login', 'public.control_experiments',
              'SELECT,INSERT,UPDATE,DELETE')
       OR pg_catalog.has_table_privilege(
              'verdify_mcp_runtime_login', 'public.control_assignments',
              'SELECT,INSERT,UPDATE,DELETE')
$old$, '')
        ) AS e(name, old_text, new_text)
        UNION ALL
        SELECT check_name, format($old$ AND NOT has_table_privilege(current_user,'public.%1$s','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT has_any_column_privilege(current_user,'public.%1$s','SELECT,INSERT,UPDATE,REFERENCES')
$old$, gone), ''
          FROM (VALUES ('verdify_dashboard_runtime.fn_attest_login()'),
                       ('verdify_matview_refresh_runtime.fn_attest_login()')) AS c(check_name),
               unnest(ARRAY['control_experiments', 'control_assignments', 'effective_policy_vectors',
                            'policy_delivery_outbox', 'policy_exposures']) AS gone
         WHERE NOT (check_name ~ 'matview' AND gone = 'control_experiments')
    LOOP
        definition := pg_get_functiondef(edit.name::regprocedure);
        IF length(definition) - length(replace(definition, edit.old_text, '')) <> length(edit.old_text) THEN
            RAISE EXCEPTION '346 does not find once in %: %', edit.name, edit.old_text;
        END IF;
        EXECUTE replace(definition, edit.old_text, edit.new_text);
    END LOOP;
END $edit$;

-- A view loses a column only when it is created again. The two Grafana views of these two take every column.
CREATE TEMP TABLE views_again ON COMMIT DROP AS
SELECT name, replace(body, gone, '') AS body
  FROM (VALUES
    ('public.v_climate_merged', E'    avg(co2_ppm) FILTER (WHERE (co2_ppm IS NOT NULL)) AS co2_ppm,\n'),
    ('public.v_greenhouse_now', E'    round((c.co2_ppm)::numeric, 0) AS co2_ppm,\n'),
    ('public.v_runtime_climate_action_log_write',
        E'    policy_activation_sha256,\n    policy_generation,\n    policy_vector_id,\n'),
    ('verdify_grafana_runtime.climate_action_log',
        E',\n    policy_vector_id,\n    policy_generation,\n    policy_activation_sha256')) AS v(name, gone),
    LATERAL pg_get_viewdef(name::regclass) AS body
 WHERE length(body) - length(replace(body, gone, '')) = length(gone);
CREATE TEMP TABLE reader_again ON COMMIT DROP AS
SELECT replace(replace(body, 'co2_ppm numeric, ', ''), '"co2_ppm", ', '') AS body
  FROM pg_get_functiondef('verdify_grafana_runtime.fn_read_v_greenhouse_now()'::regprocedure) AS body;
DROP VIEW verdify_grafana_runtime.v_equipment_resource_catalog, verdify_grafana_runtime.v_greenhouse_now,
    verdify_grafana_runtime.v_climate_merged, verdify_grafana_runtime.climate_action_log;
DROP FUNCTION verdify_grafana_runtime.fn_read_v_equipment_resource_catalog(),
    verdify_grafana_runtime.fn_read_v_greenhouse_now();
DROP VIEW public.v_equipment_resource_catalog, public.v_greenhouse_now, public.v_climate_merged,
    public.v_runtime_climate_action_log_write;

-- A dropped foreign key locks the table that it refers to. This locks a table before its parents, as an insert does.
LOCK TABLE public.maintenance_log, public.image_observations, public.climate_action_log, public.daily_summary,
    public.activity_log, public.positions, public.equipment, public.zones, public.greenhouses
    IN ACCESS EXCLUSIVE MODE;

SELECT public.delete_job(job_id) FROM timescaledb_information.jobs
 WHERE proc_schema = 'public' AND proc_name = 'archive_weather_forecast_job';
DROP PROCEDURE public.archive_weather_forecast_job(integer, jsonb);
DROP FUNCTION public.fn_archive_weather_forecast();
DROP TRIGGER daily_summary_capture_climate_revision ON public.daily_summary;
DROP TRIGGER daily_summary_no_unaudited_truncate ON public.daily_summary;
ALTER TABLE public.maintenance_log DROP CONSTRAINT maintenance_log_equipment_fkey;
-- TimescaleDB drops a hypertable only in a statement of its own.
DROP TABLE public.irrigation_log;
DROP TABLE public.weather_forecast_archive, public.daily_climate_metric_revisions, public.site_content,
    public.playbook_content, public.utility_cost, public.irrigation_schedule, public.equipment_assets,
    public.water_systems, public.pressure_groups, public.sensors, public.switches, public.greenhouse_sensor_config,
    public.control_experiments, public.control_assignments, public.effective_policy_vectors, public.policy_exposures,
    public.policy_delivery_outbox, public.policy_device_snapshots;
DROP FUNCTION public.fn_capture_daily_climate_metric_revision(), public.fn_reject_daily_climate_revision_mutation(),
    public.prevent_retired_irrigation_compat_write(), public.fn_control_assignment_immutable(),
    public.fn_experiment_v2_control_guard(), public.fn_experiment_v2_require_end_recovery_completion(),
    public.fn_experiment_append_only(), public.fn_mcp_armed_assignment_context();
ALTER TABLE public.image_observations DROP COLUMN embedding;
DROP EXTENSION vector;
ALTER TABLE public.activity_log DROP COLUMN experiment_id;
ALTER TABLE public.climate_action_log DROP COLUMN policy_vector_id, DROP COLUMN policy_generation,
    DROP COLUMN policy_activation_sha256;

DO $views$
DECLARE
    v_name text;
    v_body text;
BEGIN
    IF (SELECT count(*) FROM pg_temp.views_again) <> 4 THEN
        RAISE EXCEPTION '346 does not find the columns that go in the four views';
    END IF;
    FOR v_name, v_body IN SELECT name, body FROM pg_temp.views_again LOOP
        EXECUTE format('CREATE VIEW %s AS %s', v_name, v_body);
    END LOOP;
    EXECUTE (SELECT body FROM pg_temp.reader_again);
END $views$;
CREATE VIEW verdify_grafana_runtime.v_climate_merged AS SELECT * FROM public.v_climate_merged;
CREATE VIEW verdify_grafana_runtime.v_greenhouse_now AS
    SELECT * FROM verdify_grafana_runtime.fn_read_v_greenhouse_now();
ALTER VIEW public.v_runtime_climate_action_log_write SET (security_barrier = true, security_invoker = false);
ALTER VIEW verdify_grafana_runtime.climate_action_log SET (security_barrier = true);
ALTER VIEW verdify_grafana_runtime.v_climate_merged SET (security_barrier = true);
ALTER VIEW verdify_grafana_runtime.v_greenhouse_now SET (security_barrier = true);
REVOKE ALL ON FUNCTION verdify_grafana_runtime.fn_read_v_greenhouse_now() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION verdify_grafana_runtime.fn_read_v_greenhouse_now() TO verdify_grafana_runtime;
GRANT SELECT ON verdify_grafana_runtime.climate_action_log, verdify_grafana_runtime.v_climate_merged,
    verdify_grafana_runtime.v_greenhouse_now TO verdify_grafana_runtime;
GRANT SELECT ON public.v_runtime_climate_action_log_write TO verdify_ingestor_runtime;
DO $columns$
BEGIN
    EXECUTE (SELECT format('GRANT INSERT (%s) ON public.v_runtime_climate_action_log_write TO verdify_ingestor_runtime',
                           string_agg(quote_ident(attname), ', ' ORDER BY attnum))
               FROM pg_attribute
              WHERE attrelid = 'public.v_runtime_climate_action_log_write'::regclass AND attnum > 0);
END $columns$;
COMMENT ON VIEW public.v_climate_merged IS
    'Raw merged climate transport history. dli_today is the explicitly invalid legacy proxy described by the source-column comment; product consumers must use v_dli_daily.';
COMMENT ON VIEW public.v_greenhouse_now IS
    'Current greenhouse product view. dli_today is nullable and unavailable metadata is explicit while the interior sensor is invalid.';
COMMENT ON VIEW public.v_runtime_climate_action_log_write IS
    'Owner-sealed ordinary-runtime write projection for public.climate_action_log; runtime receives no base-table DML.';

-- Rights that no program uses. The ingestor and MCP no longer get v_greenhouse_now back above.
REVOKE SELECT ON public.v_daily_kpi, public.v_dif, public.v_disease_risk, public.v_dli_current,
    public.v_forecast_outdoor_pairs, public.v_irrigation_fertigation_runs, public.v_lighting_traceability_now,
    public.v_water_daily FROM verdify_ingestor_runtime;
REVOKE EXECUTE ON FUNCTION public.fn_dli_validity(timestamptz, text), public.fn_equipment_health(),
    public.fn_system_health() FROM verdify_ingestor_runtime;
REVOKE SELECT ON public.v_sensor_staleness FROM verdify_mcp_runtime;
REVOKE SELECT ON public.v_dli_current FROM verdify_dashboard_runtime;
-- fn_dli_validity stays with the dashboard: v_dli_daily calls it with the rights of the login that reads the view.
REVOKE UPDATE ON public.dashboard_session FROM verdify_dashboard_runtime;
REVOKE INSERT ON public.alert_log FROM verdify_mcp_runtime;
REVOKE UPDATE ON public.treatments FROM verdify_mcp_runtime;
REVOKE INSERT, UPDATE ON public.plan_journal FROM verdify_mcp_runtime;
REVOKE INSERT, UPDATE ON public.planner_trigger_ledger FROM verdify_mcp_runtime, verdify_ingestor_runtime;
REVOKE USAGE, SELECT ON SEQUENCE public.alert_log_id_seq FROM verdify_mcp_runtime;
REVOKE USAGE, SELECT ON SEQUENCE public.planner_trigger_ledger_id_seq
    FROM verdify_mcp_runtime, verdify_ingestor_runtime;

COMMENT ON TABLE public.equipment IS
    'The machines of the greenhouse. slug is the name of the machine in the telemetry (mister_south, fan1, heat2).';
COMMENT ON TABLE public.activity_log IS
    'Append-only record of who changed what (VD-30). (source, request_id) makes a retried write apply once.';
UPDATE public.resource_coefficients c
   SET notes = 'Split of the sums measured with one and with two fans beside the open vent; neither was measured alone.'
  FROM public.equipment e
 WHERE e.id = c.equipment_id AND e.greenhouse_id = 'vallery' AND e.slug IN ('fan1', 'fan2', 'vent')
   AND c.revision = 'power_meter_2026_12_23';
DO $lux$
DECLARE
    v_old constant text := 'Before 2026-03-16 the lowest value is 2,820.';
    v_text constant text := col_description('public.climate'::regclass, (SELECT attnum FROM pg_attribute
        WHERE attrelid = 'public.climate'::regclass AND attname = 'lux'));
BEGIN
    IF right(v_text, length(v_old)) IS DISTINCT FROM v_old THEN
        RAISE EXCEPTION '346 does not find the last sentence about climate.lux';
    END IF;
    EXECUTE format('COMMENT ON COLUMN public.climate.lux IS %L', left(v_text, -length(v_old)) ||
        'Before 2026-03-16 the lowest value is 2,820; two zeros on 2026-03-10 (17:58 and 18:12 UTC) are failed readings.');
END $lux$;

-- Three functions that stay have such a word in a text: "Lutron switches" twice, and "row-revision vector".
DO $names$
DECLARE
    v_gone text;
    v_left text;
BEGIN
    SELECT string_agg(name, '|') INTO v_gone
      FROM (TABLE names_before EXCEPT (SELECT relname FROM pg_class UNION SELECT proname FROM pg_proc)) AS gone;
    SELECT string_agg(reader, ', ') INTO v_left
      FROM (SELECT oid::regprocedure::text, prosrc FROM pg_proc
             WHERE proname NOT IN ('fn_lighting_circuit_policy', 'fn_lighting_minutes_policy',
                                   'fn_guard_fixed_panel_source_history')
            UNION ALL
            SELECT 'job ' || job_id, proc_name FROM timescaledb_information.jobs) AS t(reader, body)
     WHERE body ~ ('\m(' || v_gone || ')\M');
    IF v_left IS NOT NULL THEN
        RAISE EXCEPTION '346 refuses: % still names what it drops', v_left;
    END IF;
END $names$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '4682d3c28f6e3125da991d65587c18f84b307cb01697840232d92ac1355ee3d9'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'f8e958246de3524f072c2dcc0983af15d37f60aa356aa04bdf1a9670bbfbd7e2'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '215c095495670ae7cdd17e95ad49c8ecc8a0e821f416073f92aa9882fe57a70f'
    THEN RAISE EXCEPTION '346 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('4682d3c28f6e3125da991d65587c18f84b307cb01697840232d92ac1355ee3d9','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '346 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('f8e958246de3524f072c2dcc0983af15d37f60aa356aa04bdf1a9670bbfbd7e2','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '346 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('215c095495670ae7cdd17e95ad49c8ecc8a0e821f416073f92aa9882fe57a70f','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '346 missing mcp receipt'; END IF;
END $successor$;
