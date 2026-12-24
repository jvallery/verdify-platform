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
-- PENDING until 341 to 347 are live: the predecessor block, and the successor block with the three seals.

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
