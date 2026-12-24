-- 349: four roles that nobody uses go, and the api loses one right that it no longer needs (follows 337 and 341).
-- - agent and its group agent_ro: agent could read every table. Nothing in this repository signed in with it, and it
--   may not sign in since 337.
-- - verdify_planner_runtime_login and its group verdify_planner_runtime: the retired planner. No password and no sign-in
--   since 337, and its schema went with 341. What is left of its rights on tables of public goes by DROP OWNED, which
--   drops an object only if the role owns it; the block below refuses then.
-- - verdify_api_runtime: SELECT on v_planner_performance. Grafana keeps its own right on that view.
-- No data, table or view changes. Drop the Secret of the planner's login only after this file is live.
-- Rollback: create the roles again as in 184 (agent_ro, and agent as its member) and 268 and 327 (the planner), with new
-- passwords, and GRANT SELECT ON public.v_planner_performance TO verdify_api_runtime. Then restore the receipts of api
-- and ingestor.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '10s';
-- PENDING until 345 and 347 are live: the predecessor block with the last file's checksum, the successor block, and the
-- receipts of the api and the ingestor, whose seals move with these roles (the seal of MCP does not). Measure both
-- blocks with scripts/qualify-migration-successor.py.

DO $unused$
DECLARE
    v_roles CONSTANT name[] := ARRAY['agent', 'agent_ro', 'verdify_planner_runtime', 'verdify_planner_runtime_login'];
    v_found text;
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname = ANY (v_roles) AND NOT rolcanlogin) <> 4 THEN
        RAISE EXCEPTION '349 refuses: one of the four roles is gone or can sign in again';
    END IF;
    SELECT string_agg(DISTINCT usename::text, ', ') INTO v_found FROM pg_stat_activity WHERE usename = ANY (v_roles);
    IF v_found IS NOT NULL THEN RAISE EXCEPTION '349 refuses: % has a session', v_found; END IF;
    SELECT string_agg(m.rolname, ', ') INTO v_found
      FROM pg_auth_members AS a JOIN pg_roles AS r ON r.oid = a.roleid JOIN pg_roles AS m ON m.oid = a.member
     WHERE r.rolname = ANY (v_roles) AND m.rolname <> ALL (v_roles);
    IF v_found IS NOT NULL THEN RAISE EXCEPTION '349 refuses: % still gets rights from one of the four', v_found; END IF;
    SELECT string_agg(DISTINCT r.rolname, ', ') INTO v_found
      FROM pg_shdepend AS d JOIN pg_roles AS r ON r.oid = d.refobjid AND d.refclassid = 'pg_authid'::regclass
     WHERE r.rolname = ANY (v_roles) AND d.deptype = 'o';
    IF v_found IS NOT NULL THEN RAISE EXCEPTION '349 refuses: % owns something', v_found; END IF;
END $unused$;

DROP OWNED BY verdify_planner_runtime;
DROP ROLE verdify_planner_runtime_login, verdify_planner_runtime, agent, agent_ro;
REVOKE SELECT ON public.v_planner_performance FROM verdify_api_runtime;
