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
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=348 AND filename='db/migrations/348-equipment-runtime-reads-its-days.sql'
            AND sha256='ef1659a8cae3d658243eea86056f11370ed61b8bdd8856bf20c8a2bd2d72f10b'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>348)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'e835063ad389cfc341b425551b750edd73cdc316721362029164421f49030536'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8b59df4bf583085c7e957ed8ba7f7b9cee9a6c2f200455454ba2b5acd8725db3'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'bda175c2ddd2c533b004566c4cec4686458090a341701ba1431997779d45b080'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '349 refuses an unqualified predecessor'; END IF;
END $predecessor$;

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

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '12f3e666382beb976844849f07a504915479ac7c5ab5bfb9d3a08ab69ea522c2'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM 'a9fdf8ad79406705a8caec23d6f8e2a2eae49f2cb3aa4aaab58fb58938e0d20b'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'bda175c2ddd2c533b004566c4cec4686458090a341701ba1431997779d45b080'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '349 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('12f3e666382beb976844849f07a504915479ac7c5ab5bfb9d3a08ab69ea522c2','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '349 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('a9fdf8ad79406705a8caec23d6f8e2a2eae49f2cb3aa4aaab58fb58938e0d20b','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '349 missing ingestor receipt'; END IF;
END $successor$;
