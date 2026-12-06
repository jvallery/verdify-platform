-- 328 (#1543): the two retired runtime logins keep no credential.
-- verdify_writer_watchdog_runtime_login (276, retired with the writer watchdog) and verdify_ha_backfill_runtime_login
-- (268, retired with the HA backfill) have no consumer and no delivered credential, but each still holds a SCRAM
-- verifier, so a client that kept an old password could still sign in over the network. 328 removes both verifiers
-- (PASSWORD NULL) and expires both logins (VALID UNTIL in the past): password authentication then refuses them.
-- They keep LOGIN, their single membership and their search_path, because the six-role and maintenance bootstrap
-- contracts require exactly those attributes of every duty login, retired or not; dropping the roles needs those
-- contracts restructured first (tracked on #1543). No grant, object, membership or seal changes.
-- The predecessor block refuses while either login (or its NOLOGIN role) has a session, owns any object, or is
-- referenced from another database.
-- No runtime seal moves: fn_runtime_ordinary_boundary_digest reads only the api and ingestor roles, and the MCP digest
-- only the MCP role. Both blocks pin 327's seals (the same as 326's).
-- Rollback: a password verifier is set again only by an operator with a new value (no credential is restored).
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=327 AND filename='db/migrations/327-compressed-chunk-readers-and-forecast-facade.sql'
            AND sha256='a9b88c0f3cf2c2fef1eada713d54abf6304ca3c43c83b26d6d487c1edf3796f7'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>327)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Exactly the two retired logins, each a LOGIN member of its own NOLOGIN duty role and of nothing else.
        OR (SELECT count(*) FROM pg_catalog.pg_roles l
             JOIN pg_catalog.pg_auth_members m ON m.member = l.oid
             JOIN pg_catalog.pg_roles d ON d.oid = m.roleid
             WHERE l.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login')
               AND d.rolname = pg_catalog.left(l.rolname, -6)
               AND l.rolcanlogin AND NOT d.rolcanlogin AND NOT l.rolsuper AND NOT d.rolsuper)<>2
        OR (SELECT count(*) FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles l ON l.oid = m.member
             WHERE l.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login'))<>2
        -- No session of any of the four roles.
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_stat_activity a
             WHERE a.usename IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login',
                                 'verdify_writer_watchdog_runtime', 'verdify_ha_backfill_runtime'))
        -- None of the four owns anything, anywhere, and nothing outside this database refers to them.
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_shdepend s JOIN pg_catalog.pg_roles r ON r.oid = s.refobjid
             WHERE r.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login',
                                 'verdify_writer_watchdog_runtime', 'verdify_ha_backfill_runtime')
               AND (s.deptype <> 'a'
                    OR s.dbid NOT IN (0, (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database()))))
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_database d JOIN pg_catalog.pg_roles r ON r.oid = d.datdba
             WHERE r.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login',
                                 'verdify_writer_watchdog_runtime', 'verdify_ha_backfill_runtime'))
    THEN RAISE EXCEPTION '328 refuses an unqualified predecessor'; END IF;
END $predecessor$;

ALTER ROLE verdify_writer_watchdog_runtime_login PASSWORD NULL VALID UNTIL '1970-01-01 00:00:00+00';
ALTER ROLE verdify_ha_backfill_runtime_login PASSWORD NULL VALID UNTIL '1970-01-01 00:00:00+00';

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
        -- Both retired logins hold no verifier and are expired; they keep LOGIN for the bootstrap contracts.
        OR (SELECT count(*) FROM pg_catalog.pg_authid a
             WHERE a.rolname IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login')
               AND a.rolpassword IS NULL AND a.rolvaliduntil < pg_catalog.now() AND a.rolcanlogin)<>2
        -- Every other runtime login keeps its verifier and has no expiry.
        OR EXISTS(SELECT 1 FROM pg_catalog.pg_authid a
             WHERE a.rolname LIKE 'verdify\_%\_runtime\_login'
               AND a.rolname NOT IN ('verdify_writer_watchdog_runtime_login', 'verdify_ha_backfill_runtime_login')
               AND a.rolvaliduntil IS NOT NULL)
    THEN RAISE EXCEPTION '328 changed a runtime boundary'; END IF;
END $successor$;
