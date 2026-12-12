-- 330 (#1543): the four retired runtime roles, and the code-only schemas of their duties, are dropped.
-- verdify_writer_watchdog_runtime(_login) (276, retired with the writer watchdog) and verdify_ha_backfill_runtime(_login)
-- (268, retired with the HA backfill) have had no consumer since their duties retired, and since 328 neither login holds
-- a credential. The bootstrap contracts accept a missing retired duty since #2073. Each duty's schema holds code only:
-- verdify_ha_backfill_runtime six insert views (no storage) with their INSTEAD OF triggers and six SECURITY DEFINER
-- trigger functions, verdify_writer_watchdog_runtime two functions. No table, sequence, materialized view, hypertable,
-- continuous aggregate or foreign table is in either, and nothing outside them depends on them.
-- No CASCADE anywhere: every object dropped is named, and each DROP is RESTRICT, so an unlisted dependent fails the
-- statement and the transaction. No DROP OWNED and no REASSIGN OWNED: the roles own nothing (the predecessor block
-- refuses otherwise). The two timescaledb bloom-function grants (327) are revoked by name. The roles' memberships go
-- with them.
-- The predecessor block refuses, before anything is dropped, if either schema holds any other object or any object
-- with storage, if any of the four roles owns an object, has a session, is a member or grantor of anything but the
-- two login memberships, holds any privilege but the listed ones, or is referenced from another database, and if any
-- other role (PUBLIC included) holds a privilege on the two schemas or their objects.
-- No runtime seal moves: both blocks pin 329's seals (the same as 328's).
-- Rollback: db/rollback/330-recreate-retired-runtime-roles.sql, as a forward migration (no credential is restored).
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
DECLARE
    v_roles text[] := ARRAY['verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login',
                            'verdify_writer_watchdog_runtime', 'verdify_ha_backfill_runtime'];
    v_schemas text[] := ARRAY['verdify_ha_backfill_runtime', 'verdify_writer_watchdog_runtime'];
    v_objects text[];
    v_expected text[] := ARRAY[
        'function verdify_ha_backfill_runtime.fn_insert_climate()',
        'function verdify_ha_backfill_runtime.fn_insert_diagnostics()',
        'function verdify_ha_backfill_runtime.fn_insert_energy()',
        'function verdify_ha_backfill_runtime.fn_insert_equipment_state()',
        'function verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot()',
        'function verdify_ha_backfill_runtime.fn_insert_system_state()',
        'function verdify_writer_watchdog_runtime.fn_attest_login()',
        'function verdify_writer_watchdog_runtime.fn_sweep(pg_catalog.text,bigint)',
        'view verdify_ha_backfill_runtime.climate',
        'view verdify_ha_backfill_runtime.diagnostics',
        'view verdify_ha_backfill_runtime.energy',
        'view verdify_ha_backfill_runtime.equipment_state',
        'view verdify_ha_backfill_runtime.setpoint_snapshot',
        'view verdify_ha_backfill_runtime.system_state'];
    v_grants text[];
    v_expected_grants text[] := ARRAY[
        'function _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[]) verdify_ha_backfill_runtime',
        'function _timescaledb_functions.bloom1_hash(pg_catalog.anyelement) verdify_ha_backfill_runtime',
        'function verdify_writer_watchdog_runtime.fn_attest_login() verdify_writer_watchdog_runtime',
        'function verdify_writer_watchdog_runtime.fn_sweep(pg_catalog.text,bigint) verdify_writer_watchdog_runtime',
        'schema verdify_ha_backfill_runtime verdify_ha_backfill_runtime',
        'schema verdify_writer_watchdog_runtime verdify_writer_watchdog_runtime',
        'view verdify_ha_backfill_runtime.climate verdify_ha_backfill_runtime',
        'view verdify_ha_backfill_runtime.diagnostics verdify_ha_backfill_runtime',
        'view verdify_ha_backfill_runtime.energy verdify_ha_backfill_runtime',
        'view verdify_ha_backfill_runtime.equipment_state verdify_ha_backfill_runtime',
        'view verdify_ha_backfill_runtime.setpoint_snapshot verdify_ha_backfill_runtime',
        'view verdify_ha_backfill_runtime.system_state verdify_ha_backfill_runtime'];
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=329 AND filename='db/migrations/329-grafana-water-attribution-facade.sql'
            AND sha256='11982ccd5d1a096f321d151fbcd4273aee1c2a842be45328b70c6da9324e52d1'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>329)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '330 refuses an unqualified predecessor'; END IF;

    -- The four roles exist as 328 left them: both logins without a verifier and expired, each a member of its own
    -- NOLOGIN duty role only, granted by nobody else; no other membership names any of the four.
    IF (SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = ANY(v_roles))<>4
        OR (SELECT count(*) FROM pg_catalog.pg_authid a
             WHERE a.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login')
               AND a.rolcanlogin AND a.rolpassword IS NULL AND a.rolvaliduntil < pg_catalog.now())<>2
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_authid a
             WHERE a.rolname IN ('verdify_writer_watchdog_runtime', 'verdify_ha_backfill_runtime')
               AND (a.rolcanlogin OR a.rolpassword IS NOT NULL))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_authid a
             WHERE a.rolname = ANY(v_roles)
               AND (a.rolsuper OR a.rolcreatedb OR a.rolcreaterole OR a.rolreplication OR a.rolbypassrls))
        OR (SELECT count(*) FROM pg_catalog.pg_auth_members m
             JOIN pg_catalog.pg_roles l ON l.oid = m.member
             JOIN pg_catalog.pg_roles d ON d.oid = m.roleid
             WHERE l.rolname = ANY(v_roles) OR d.rolname = ANY(v_roles)
                OR m.grantor IN (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = ANY(v_roles)))<>2
        OR (SELECT count(*) FROM pg_catalog.pg_auth_members m
             JOIN pg_catalog.pg_roles l ON l.oid = m.member
             JOIN pg_catalog.pg_roles d ON d.oid = m.roleid
             WHERE l.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login')
               AND d.rolname = pg_catalog.left(l.rolname, -6) AND NOT m.admin_option)<>2
    THEN RAISE EXCEPTION '330 refuses: the retired roles are not as 328 left them'; END IF;

    -- No session of any of the four.
    IF EXISTS(SELECT 1 FROM pg_catalog.pg_stat_activity a WHERE a.usename = ANY(v_roles))
    THEN RAISE EXCEPTION '330 refuses: a retired role has a session'; END IF;

    -- They own nothing, anywhere: no object, database, default privilege or policy; every dependency on them is a
    -- privilege in this database.
    IF EXISTS(SELECT 1 FROM pg_catalog.pg_shdepend s JOIN pg_catalog.pg_roles r ON r.oid = s.refobjid
             WHERE r.rolname = ANY(v_roles)
               AND (s.deptype <> 'a'
                    OR s.dbid <> (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_database d JOIN pg_catalog.pg_roles r ON r.oid = d.datdba
             WHERE r.rolname = ANY(v_roles))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_default_acl a
             WHERE a.defaclrole IN (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = ANY(v_roles)))
    THEN RAISE EXCEPTION '330 refuses: a retired role owns or is referenced by something'; END IF;

    -- The privileges they hold are exactly the listed ones (a view's column privileges count as the view), and they
    -- grant nothing: a grantor's ACL entry would add an object to this list.
    SELECT array_agg(x ORDER BY x COLLATE "C") INTO v_grants FROM (
        SELECT DISTINCT pg_catalog.concat_ws(' ',
                   (pg_catalog.pg_identify_object(s.classid, s.objid, 0)).type,
                   (pg_catalog.pg_identify_object(s.classid, s.objid, 0)).identity,
                   r.rolname) AS x
          FROM pg_catalog.pg_shdepend s JOIN pg_catalog.pg_roles r ON r.oid = s.refobjid
         WHERE r.rolname = ANY(v_roles)) g;
    IF v_grants IS DISTINCT FROM v_expected_grants
    THEN RAISE EXCEPTION '330 refuses: the retired roles hold privileges other than the listed ones'; END IF;

    -- No role but the owner and the four holds a privilege on the two schemas or on anything in them: not PUBLIC, not a
    -- role a hand grant reached (Git grants none). Schemas, relations, columns and functions name only verdify and the
    -- four; a type carries no grant of its own (its default, USAGE for PUBLIC, is every type's).
    IF EXISTS(SELECT 1 FROM (
                SELECT a.grantee FROM pg_catalog.pg_namespace n
                  CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(n.nspacl, pg_catalog.acldefault('n', n.nspowner))) a
                 WHERE n.nspname = ANY(v_schemas)
                UNION ALL
                SELECT a.grantee FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                  CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(c.relacl, pg_catalog.acldefault('r', c.relowner))) a
                 WHERE n.nspname = ANY(v_schemas)
                UNION ALL
                SELECT a.grantee FROM pg_catalog.pg_attribute t JOIN pg_catalog.pg_class c ON c.oid = t.attrelid
                  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                  CROSS JOIN LATERAL pg_catalog.aclexplode(t.attacl) a
                 WHERE n.nspname = ANY(v_schemas) AND t.attacl IS NOT NULL
                UNION ALL
                SELECT a.grantee FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                  CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) a
                 WHERE n.nspname = ANY(v_schemas)) g
             WHERE g.grantee NOT IN (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = 'verdify' OR rolname = ANY(v_roles)))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
             WHERE n.nspname = ANY(v_schemas) AND t.typacl IS NOT NULL)
    THEN RAISE EXCEPTION '330 refuses: another role holds a privilege on a retired duty schema or its objects'; END IF;

    -- Both schemas are verdify's and hold exactly the listed code: no table, sequence, materialized view, foreign
    -- table, hypertable or continuous aggregate, no other object of any kind, and nothing outside depends on them.
    IF (SELECT count(*) FROM pg_catalog.pg_namespace n
         WHERE n.nspname = ANY(v_schemas) AND pg_catalog.pg_get_userbyid(n.nspowner) = 'verdify')<>2
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = ANY(v_schemas) AND (c.relkind <> 'v' OR pg_catalog.pg_get_userbyid(c.relowner) <> 'verdify'))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = ANY(v_schemas) AND pg_catalog.pg_get_userbyid(p.proowner) <> 'verdify')
        OR EXISTS(SELECT 1 FROM _timescaledb_catalog.hypertable h WHERE h.schema_name = ANY(v_schemas))
        OR EXISTS(SELECT 1 FROM _timescaledb_catalog.continuous_agg a
             WHERE a.user_view_schema = ANY(v_schemas) OR a.partial_view_schema = ANY(v_schemas)
                OR a.direct_view_schema = ANY(v_schemas))
    THEN RAISE EXCEPTION '330 refuses: a retired duty schema holds a relation with storage or another owner'; END IF;
    SELECT array_agg(x ORDER BY x COLLATE "C") INTO v_objects FROM (
        SELECT pg_catalog.concat_ws(' ',
                   (pg_catalog.pg_identify_object(d.classid, d.objid, d.objsubid)).type,
                   (pg_catalog.pg_identify_object(d.classid, d.objid, d.objsubid)).identity) AS x
          FROM pg_catalog.pg_depend d JOIN pg_catalog.pg_namespace n ON n.oid = d.refobjid
         WHERE d.refclassid = 'pg_catalog.pg_namespace'::regclass AND n.nspname = ANY(v_schemas)) o;
    IF v_objects IS DISTINCT FROM v_expected
    THEN RAISE EXCEPTION '330 refuses: a retired duty schema holds an object other than the listed ones'; END IF;
    -- A dependent outside the two schemas: anything but the views' own rules, types and triggers, and the trigger
    -- functions' triggers, that refers to an object in them.
    IF EXISTS(SELECT 1 FROM pg_catalog.pg_depend d
             WHERE d.deptype NOT IN ('i', 'a')
               AND ((d.refclassid = 'pg_catalog.pg_class'::regclass AND d.refobjid IN (
                        SELECT c.oid FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                         WHERE n.nspname = ANY(v_schemas)))
                    OR (d.refclassid = 'pg_catalog.pg_proc'::regclass AND d.refobjid IN (
                        SELECT p.oid FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                         WHERE n.nspname = ANY(v_schemas))))
               AND NOT (d.classid = 'pg_catalog.pg_trigger'::regclass AND EXISTS(
                        SELECT 1 FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
                          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                         WHERE t.oid = d.objid AND n.nspname = ANY(v_schemas))))
    THEN RAISE EXCEPTION '330 refuses: an object outside the retired duty schemas depends on them'; END IF;
END $predecessor$;

-- Every object named, every DROP RESTRICT. A view's rules, row types and INSTEAD OF triggers are part of the view.
DROP VIEW verdify_ha_backfill_runtime.climate, verdify_ha_backfill_runtime.diagnostics,
    verdify_ha_backfill_runtime.energy, verdify_ha_backfill_runtime.equipment_state,
    verdify_ha_backfill_runtime.setpoint_snapshot, verdify_ha_backfill_runtime.system_state RESTRICT;
DROP FUNCTION verdify_ha_backfill_runtime.fn_insert_climate(), verdify_ha_backfill_runtime.fn_insert_diagnostics(),
    verdify_ha_backfill_runtime.fn_insert_energy(), verdify_ha_backfill_runtime.fn_insert_equipment_state(),
    verdify_ha_backfill_runtime.fn_insert_setpoint_snapshot(), verdify_ha_backfill_runtime.fn_insert_system_state(),
    verdify_writer_watchdog_runtime.fn_attest_login(), verdify_writer_watchdog_runtime.fn_sweep(text, bigint) RESTRICT;
DROP SCHEMA verdify_ha_backfill_runtime, verdify_writer_watchdog_runtime RESTRICT;
REVOKE EXECUTE ON FUNCTION _timescaledb_functions.bloom1_hash(anyelement),
    _timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1, bigint[])
    FROM verdify_ha_backfill_runtime;
DROP ROLE verdify_writer_watchdog_runtime_login, verdify_ha_backfill_runtime_login,
    verdify_writer_watchdog_runtime, verdify_ha_backfill_runtime;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- The four roles and the two schemas are gone.
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_roles
             WHERE rolname ~ '^verdify_(writer_watchdog|ha_backfill)_runtime(_login)?$')
        OR to_regnamespace('verdify_ha_backfill_runtime') IS NOT NULL
        OR to_regnamespace('verdify_writer_watchdog_runtime') IS NOT NULL
        -- The bloom functions keep exactly the seven other runtime roles' EXECUTE grants (325, 327) besides their
        -- owner's: fourteen, two per role.
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.grantee <> p.proowner)<>14
        OR (SELECT count(*) FROM pg_catalog.pg_proc p
             CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
             JOIN pg_catalog.pg_roles r ON r.oid = a.grantee
             WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                             '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
               AND a.privilege_type = 'EXECUTE'
               AND r.rolname IN ('verdify_api_runtime', 'verdify_dashboard_runtime', 'verdify_grafana_runtime',
                                 'verdify_ingestor_runtime', 'verdify_lab_publisher_runtime', 'verdify_mcp_runtime',
                                 'verdify_planner_runtime'))<>14
        -- Every other runtime login is as it was: a verifier, no expiry, LOGIN; ten of them.
        OR (SELECT count(*) FROM pg_catalog.pg_authid a
             WHERE a.rolname LIKE 'verdify\_%\_runtime\_login'
               AND a.rolcanlogin AND a.rolpassword IS NOT NULL AND a.rolvaliduntil IS NULL)<>10
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_authid a
             WHERE a.rolname LIKE 'verdify\_%\_runtime\_login'
               AND (NOT a.rolcanlogin OR a.rolpassword IS NULL OR a.rolvaliduntil IS NOT NULL))
    THEN RAISE EXCEPTION '330 changed a runtime boundary'; END IF;
END $successor$;
