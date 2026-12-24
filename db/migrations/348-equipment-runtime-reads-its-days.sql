-- 348 (#2410): v_equipment_runtime_daily reads the 45 days that it shows, not the whole history of the machines.
-- For those days it needs from the time before them only the last state of each machine: whether it was on at the first
-- midnight, and what its first event changed. The view read all 369,000 events since November 2024 for that, 50,000 of
-- them from these days. On 24 December 2026, in one snapshot of production, both forms gave the same 828 rows in every
-- column, the old one in 49 s and this one in 6 s. The job verdify-band-curve-refresh stores the view twice an hour.
-- v_sensor_staleness gets a limit of 14 days for the climate readings. Its own limit differs for each sensor, so the
-- planner could leave out none of the 74 chunks: 1.3 s of planning, now 0.2 s, for 0.1 s of work every five
-- minutes. The longest limit of a climate sensor is two days, so no answer changes (112 rows compared in one snapshot).
-- Columns, owner, grants and readers stay. All three login seals move, because they contain the text of the views.
-- The views are locked for milliseconds; this file needs no pause of the API and MCP.
-- Rollback: a later migration with the old text. Every older image works with both.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '10s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=347 AND filename='db/migrations/347-backup-logins.sql'
            AND sha256='4705b130a03e9e07d529da6696db30d814bbdf4300c7c875f8a21e312b3436d8'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>347)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '346a346a346a346a346a346a346a346a346a346a346a346a346a346a346a346a'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '346b346b346b346b346b346b346b346b346b346b346b346b346b346b346b346b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '346c346c346c346c346c346c346c346c346c346c346c346c346c346c346c346c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '348 refuses an unqualified predecessor'; END IF;
END $predecessor$;

DO $view$
DECLARE
    v_text constant text := pg_get_viewdef('public.v_equipment_runtime_daily'::regclass);
    v_machines constant text := (regexp_match(v_text,
        'equipment_state\.equipment = ANY \((ARRAY\[[^]]*\])\)'))[1];
    v_old constant text := format($old$           FROM equipment_state
          WHERE (equipment_state.equipment = ANY (%s))
$old$, v_machines);
    v_start constant text :=
        '((now() AT TIME ZONE ''America/Denver'')::date - 45)::timestamp AT TIME ZONE ''America/Denver''';
    v_new constant text := format($new$           FROM (SELECT recent.greenhouse_id, recent.equipment, recent.ts, recent.state
                   FROM equipment_state recent
                  WHERE recent.equipment = ANY (%1$s) AND recent.ts >= %2$s
                 UNION ALL
                 SELECT carried.greenhouse_id, carried.equipment, carried.ts, carried.state
                   FROM greenhouses
                  CROSS JOIN unnest(%1$s) AS machine(name)
                  CROSS JOIN LATERAL (SELECT earlier.ts FROM equipment_state earlier
                          WHERE earlier.equipment = machine.name AND earlier.ts < %2$s
                            AND COALESCE(earlier.greenhouse_id, 'vallery') = greenhouses.id
                          ORDER BY earlier.ts DESC LIMIT 1) AS newest
                   JOIN equipment_state carried ON carried.equipment = machine.name AND carried.ts = newest.ts
                    AND COALESCE(carried.greenhouse_id, 'vallery') = greenhouses.id) AS equipment_state
$new$, v_machines, v_start);
BEGIN
    IF v_machines IS NULL OR length(v_text) - length(replace(v_text, v_old, '')) IS DISTINCT FROM length(v_old) THEN
        RAISE EXCEPTION '348 does not find once where the view reads the events';
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW public.v_equipment_runtime_daily AS ' || replace(v_text, v_old, v_new);
END $view$;

DO $stale$
DECLARE
    v_text constant text := pg_get_viewdef('public.v_sensor_staleness'::regclass);
    v_old constant text := 'WHERE ((c.ts > (now() - GREATEST(';
    v_new constant text := 'WHERE ((c.ts > (now() - ''14 days''::interval)) AND (c.ts > (now() - GREATEST(';
BEGIN
    IF length(v_text) - length(replace(v_text, v_old, '')) IS DISTINCT FROM length(v_old) THEN
        RAISE EXCEPTION '348 does not find once where the view limits the climate readings';
    END IF;
    IF EXISTS (SELECT 1 FROM public.sensor_registry WHERE source_table = 'climate' AND expected_interval_s > 7 * 86400) THEN
        RAISE EXCEPTION '348 refuses: a climate sensor may be silent for more than 14 days';
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW public.v_sensor_staleness AS ' || replace(v_text, v_old, v_new);
END $stale$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '348a348a348a348a348a348a348a348a348a348a348a348a348a348a348a348a'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '348b348b348b348b348b348b348b348b348b348b348b348b348b348b348b348b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '348c348c348c348c348c348c348c348c348c348c348c348c348c348c348c348c'
    THEN RAISE EXCEPTION '348 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('348a348a348a348a348a348a348a348a348a348a348a348a348a348a348a348a','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '348 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('348b348b348b348b348b348b348b348b348b348b348b348b348b348b348b348b','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '348 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('348c348c348c348c348c348c348c348c348c348c348c348c348c348c348c348c','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '348 missing mcp receipt'; END IF;
END $successor$;
