-- 329 (#2065): Grafana reads the daily water attribution through a security-barrier view, not a wrapper function.
-- 268 gave Grafana verdify_grafana_runtime.v_water_attribution_daily as a view over the security-definer function
-- verdify_grafana_runtime.fn_read_v_water_attribution_daily(), which returns every column of every day. Its run
-- counts (command_only_runs, ambiguous_runs, meter_attributed_runs) come from v_water_run_accounting, which matches
-- each relay run against every meter event, and alone take longer than a minute. No shared panel reads them, but a
-- function cannot drop unread columns or take the panel's date filter, so site-climate 107 and site-climate-water
-- 4, 7, 8 and 107 hit the Grafana login's 15 s statement timeout. 329 replaces the facade's body with the same 17
-- columns read straight from public.v_water_attribution_daily, as 317 and 327 did for their facades: the planner then
-- reads only the columns a panel uses (about 2.5 s for any window on 2026-12-06). Same name, columns, owner,
-- security barrier and grants, so the panels' SQL is unchanged.
-- The wrapper function stays (nothing reads it after this); no other object, grant or seal changes. Both blocks pin
-- 328's seals (the same as 327's).
-- Rollback: a later migration puts the facade back over verdify_grafana_runtime.fn_read_v_water_attribution_daily().
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=328 AND filename='db/migrations/328-retired-runtime-logins-lose-their-credentials.sql'
            AND sha256='393ac4cf92a9c566c5b4624ad3a427e2d8e9f046b5ccc0839724e7735a962e01'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>328)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- The facade is 268's: verdify's security-barrier view over the wrapper, readable by Grafana's role alone.
        OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
             WHERE c.oid='verdify_grafana_runtime.v_water_attribution_daily'::regclass AND c.relkind='v'
               AND pg_catalog.pg_get_userbyid(c.relowner)='verdify'
               AND 'security_barrier=true'=ANY(c.reloptions))
        OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_depend d
             WHERE d.refobjid='verdify_grafana_runtime.fn_read_v_water_attribution_daily()'::regprocedure
               AND d.classid='pg_catalog.pg_rewrite'::regclass)
        OR EXISTS(SELECT 1 FROM pg_catalog.aclexplode((SELECT c.relacl FROM pg_catalog.pg_class c
                    WHERE c.oid='verdify_grafana_runtime.v_water_attribution_daily'::regclass)) a
             WHERE a.grantee NOT IN ((SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify'),
                                     (SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime'))
                OR (a.grantee=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime')
                    AND a.privilege_type<>'SELECT'))
    THEN RAISE EXCEPTION '329 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE OR REPLACE VIEW verdify_grafana_runtime.v_water_attribution_daily WITH (security_barrier=true) AS
    SELECT "date", "greenhouse_id", "quality_filtered_meter_gal", "attributed_gal", "climate_wetting_gal",
        "wall_irrigation_gal", "wall_fertigation_gal", "unsupported_path_gal", "ambiguous_gal",
        "manual_or_unattributed_gal", "command_only_runs", "ambiguous_runs", "meter_attributed_runs",
        "conservation_error_gal", "ledger_quality", "resource_quality", "available_for_scoring"
    FROM public.v_water_attribution_daily;
COMMENT ON VIEW verdify_grafana_runtime.v_water_attribution_daily IS
    'Daily water attribution for Grafana (329, #2065): the 17 columns of public.v_water_attribution_daily, read '
    'directly so a panel computes only the columns it selects.';

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Still verdify's security-barrier view, readable by Grafana's role alone, now over the public view only.
        OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
             WHERE c.oid='verdify_grafana_runtime.v_water_attribution_daily'::regclass AND c.relkind='v'
               AND pg_catalog.pg_get_userbyid(c.relowner)='verdify'
               AND 'security_barrier=true'=ANY(c.reloptions))
        OR EXISTS(SELECT 1 FROM pg_catalog.aclexplode((SELECT c.relacl FROM pg_catalog.pg_class c
                    WHERE c.oid='verdify_grafana_runtime.v_water_attribution_daily'::regclass)) a
             WHERE a.grantee NOT IN ((SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify'),
                                     (SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime'))
                OR (a.grantee=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime')
                    AND a.privilege_type<>'SELECT'))
        OR NOT EXISTS(SELECT 1 FROM pg_catalog.aclexplode((SELECT c.relacl FROM pg_catalog.pg_class c
                    WHERE c.oid='verdify_grafana_runtime.v_water_attribution_daily'::regclass)) a
             WHERE a.grantee=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname='verdify_grafana_runtime')
               AND a.privilege_type='SELECT')
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_depend d
             WHERE d.refobjid='verdify_grafana_runtime.fn_read_v_water_attribution_daily()'::regprocedure
               AND d.classid='pg_catalog.pg_rewrite'::regclass)
        OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_depend d
             JOIN pg_catalog.pg_rewrite w ON w.oid=d.objid
             WHERE d.classid='pg_catalog.pg_rewrite'::regclass
               AND w.ev_class='verdify_grafana_runtime.v_water_attribution_daily'::regclass
               AND d.refobjid='public.v_water_attribution_daily'::regclass)
    THEN RAISE EXCEPTION '329 changed a runtime boundary'; END IF;
END $successor$;
