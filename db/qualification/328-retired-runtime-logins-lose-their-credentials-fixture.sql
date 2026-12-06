-- Run only inside an explicit rollback-only transaction after exact328 (the retired runtime logins lose their
-- credentials), as the superuser owner: scripts/qualify-migration-successor.py --native-fixture runs it at the end of its
-- final session. It checks that the two retired logins hold no verifier and are expired, and that they still carry
-- every attribute the six-role and maintenance bootstrap contracts read of a duty login (LOGIN, INHERIT, no elevated
-- attribute, one membership in their own NOLOGIN duty role with INHERIT and SET and without ADMIN, their search_path).
-- It also checks that no other runtime login changed and that the two NOLOGIN duty roles keep their grants. Nothing is
-- written. The last line reports the result to the qualifier.
DO $retired$
DECLARE
    v_login text;
    v_duty text;
BEGIN
    FOREACH v_login IN ARRAY ARRAY['verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login'] LOOP
        v_duty := pg_catalog.left(v_login, -6);
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_authid a
                        WHERE a.rolname = v_login AND a.rolpassword IS NULL
                          AND a.rolvaliduntil < pg_catalog.now()) THEN
            RAISE EXCEPTION '328 % still holds a usable credential', v_login;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles r
                        WHERE r.rolname = v_login AND r.rolcanlogin AND r.rolinherit AND NOT r.rolsuper
                          AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT r.rolreplication AND NOT r.rolbypassrls
                          AND ('search_path=' || v_duty || ', pg_catalog, public, pg_temp') = ANY(r.rolconfig))
            OR (SELECT count(*) FROM pg_catalog.pg_auth_members m
                  JOIN pg_catalog.pg_roles r ON r.oid = m.member WHERE r.rolname = v_login) <> 1
            OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m
                             JOIN pg_catalog.pg_roles r ON r.oid = m.member
                             JOIN pg_catalog.pg_roles d ON d.oid = m.roleid
                            WHERE r.rolname = v_login AND d.rolname = v_duty AND NOT m.admin_option
                              AND m.inherit_option AND m.set_option AND NOT d.rolcanlogin AND NOT d.rolinherit) THEN
            RAISE EXCEPTION '328 % no longer meets the bootstrap duty-login contract', v_login;
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_authid a
                WHERE a.rolname LIKE 'verdify\_%\_runtime\_login'
                  AND a.rolname NOT IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login')
                  AND (a.rolpassword IS NULL OR a.rolvaliduntil IS NOT NULL OR NOT a.rolcanlogin)) THEN
        RAISE EXCEPTION '328 changed another runtime login';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend s JOIN pg_catalog.pg_roles r ON r.oid = s.refobjid
                    WHERE r.rolname = 'verdify_ha_backfill_runtime' AND s.deptype = 'a')
        OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend s JOIN pg_catalog.pg_roles r ON r.oid = s.refobjid
                        WHERE r.rolname = 'verdify_writer_watchdog_runtime' AND s.deptype = 'a') THEN
        RAISE EXCEPTION '328 changed a retired duty role''s grants';
    END IF;
END $retired$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('retired_logins_no_verifier_expired', 'retired_logins_meet_bootstrap_contract',
                               'other_runtime_logins_unchanged', 'retired_duty_grants_unchanged'),
    'all_passed', true)::text;
