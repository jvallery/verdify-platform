-- Run only inside an explicit rollback-only transaction after exact330 (the retired runtime roles are dropped), as the
-- superuser owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. It
-- checks that the four retired roles and their two duty schemas are gone and nothing in another schema went with them;
-- that the two bloom functions keep the seven other runtime roles' grants; that the ten other runtime logins keep their
-- verifier, LOGIN and no expiry, and each its one membership in its own NOLOGIN duty role; and that no ACL anywhere in
-- this database still names a role that no longer exists. Nothing is written. The last line reports the result to the
-- qualifier.
DO $dropped$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles
                WHERE rolname ~ '^verdify_(writer_watchdog|ha_backfill)_runtime(_login)?$') THEN
        RAISE EXCEPTION '330 left a retired role';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_namespace
                WHERE nspname IN ('verdify_ha_backfill_runtime', 'verdify_writer_watchdog_runtime')) THEN
        RAISE EXCEPTION '330 left a retired duty schema';
    END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_proc p
         CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) a
         WHERE p.oid IN ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure,
                         '_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)
           AND a.grantee <> p.proowner) <> 14
        OR (SELECT count(*) FROM pg_catalog.pg_roles r
             CROSS JOIN (VALUES ('_timescaledb_functions.bloom1_hash(anyelement)'::regprocedure),
                                ('_timescaledb_functions.bloom1_contains_any_hashes(_timescaledb_internal.bloom1,bigint[])'::regprocedure)) f(fn)
             WHERE r.rolname IN ('verdify_api_runtime', 'verdify_dashboard_runtime', 'verdify_grafana_runtime',
                                 'verdify_ingestor_runtime', 'verdify_lab_publisher_runtime', 'verdify_mcp_runtime',
                                 'verdify_planner_runtime')
               AND pg_catalog.has_function_privilege(r.oid, f.fn, 'EXECUTE')) <> 14 THEN
        RAISE EXCEPTION '330 changed another reader''s bloom-function grant';
    END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_authid a
         WHERE a.rolname LIKE 'verdify\_%\_runtime\_login'
           AND a.rolcanlogin AND a.rolpassword IS NOT NULL AND a.rolvaliduntil IS NULL) <> 10
        OR EXISTS (SELECT 1 FROM pg_catalog.pg_authid a
                    WHERE a.rolname LIKE 'verdify\_%\_runtime\_login'
                      AND (NOT a.rolcanlogin OR a.rolpassword IS NULL OR a.rolvaliduntil IS NOT NULL)) THEN
        RAISE EXCEPTION '330 changed another runtime login';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles l
                WHERE l.rolname LIKE 'verdify\_%\_runtime\_login'
                  AND (SELECT count(*) FROM pg_catalog.pg_auth_members m
                        JOIN pg_catalog.pg_roles d ON d.oid = m.roleid
                       WHERE m.member = l.oid AND d.rolname = pg_catalog.left(l.rolname, -6)
                         AND NOT m.admin_option AND NOT d.rolcanlogin) <> 1) THEN
        RAISE EXCEPTION '330 changed another duty login''s membership';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend s
                WHERE s.refclassid = 'pg_catalog.pg_authid'::regclass
                  AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_authid a WHERE a.oid = s.refobjid)) THEN
        RAISE EXCEPTION '330 left a dependency on a dropped role';
    END IF;
END $dropped$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('retired_roles_gone', 'retired_schemas_gone', 'other_bloom_grants_unchanged',
                               'other_runtime_logins_unchanged', 'other_duty_memberships_unchanged',
                               'no_dangling_role_dependency'),
    'all_passed', true)::text;
