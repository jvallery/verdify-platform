-- Run only inside an explicit rollback-only transaction after exact338, as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. The login of the
-- public API passes its start-up check and runs the statements of /health and of the contact form; the message that it
-- stores goes with the rollback. Its role's grants name nothing else (a chunk, and the compressed table behind it,
-- counts as its table), and the login may write no other relation, also not through PUBLIC. The last line reports the
-- result to the qualifier.
SET SESSION AUTHORIZATION verdify_api_runtime_login;
SET LOCAL search_path = pg_catalog, public, pg_temp;
DO $api$
DECLARE
    v_id bigint;
BEGIN
    IF fn_runtime_attest_ordinary_login() IS NOT TRUE THEN
        RAISE EXCEPTION '338: the API login fails its start-up check';
    END IF;

    PERFORM max(ts) FROM climate;
    PERFORM c FROM climate_action_log c ORDER BY ts DESC LIMIT 1;
    PERFORM max(ts) FROM system_state WHERE entity = 'climate_law_state' AND ts > now() - interval '1 hour';
    PERFORM value FROM system_state WHERE entity = 'greenhouse_state' ORDER BY ts DESC LIMIT 1;
    PERFORM count(*) FROM alert_log WHERE ts > now() - interval '1 hour';
    PERFORM max(ts) FROM setpoint_changes;
    PERFORM compliance_pct, planner_score FROM v_planner_performance
      WHERE date = (now() AT TIME ZONE 'America/Denver')::date;

    PERFORM count(*) FROM public_contact_submissions
      WHERE lower(email) = 'visitor@example.org' AND created_at > now() - interval '1 day' AND status <> 'spam';
    INSERT INTO public_contact_submissions
        (name, email, topic, affiliation, message, ip_hash, user_agent, referrer, turnstile_verified, metadata)
    VALUES ('A visitor', 'visitor@example.org', 'other', NULL, 'A message long enough for the form.', 'hash', NULL,
            NULL, true, '{}')
    RETURNING id INTO v_id;
    PERFORM owner_email FROM greenhouses WHERE id = 'vallery';
    UPDATE public_contact_submissions SET notification_attempted_at = now()
     WHERE id = (SELECT id FROM public_contact_submissions
                  WHERE id = v_id AND notification_status IN ('pending', 'failed') FOR UPDATE SKIP LOCKED);
    UPDATE public_contact_submissions
       SET notification_status = 'sent', notification_attempted_at = now(), notification_error = NULL
     WHERE id = v_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION '338: the contact form does not store and mark a message';
    END IF;
END $api$;
RESET SESSION AUTHORIZATION;

DO $grants$
DECLARE
    v_found text[];
BEGIN
    SELECT array_agg(DISTINCT CASE d.classid
               WHEN 'pg_class'::regclass THEN coalesce(i.inhparent, d.objid)::regclass::text
               WHEN 'pg_proc'::regclass THEN d.objid::regprocedure::text
               ELSE d.classid::regclass || ' ' || d.objid END COLLATE "C")
      INTO v_found
      FROM pg_shdepend d
      LEFT JOIN _timescaledb_catalog.compression_settings s
        ON d.classid = 'pg_class'::regclass AND s.compress_relid = d.objid
      LEFT JOIN pg_inherits i ON d.classid = 'pg_class'::regclass AND i.inhrelid = coalesce(s.relid, d.objid)
     WHERE d.refclassid = 'pg_authid'::regclass
       AND d.refobjid IN ('verdify_api_runtime'::regrole, 'verdify_api_runtime_login'::regrole);
    IF v_found IS DISTINCT FROM ARRAY[
        'alert_log', 'climate', 'climate_action_log', 'fn_runtime_attest_ordinary_login()', 'greenhouses',
        'pg_namespace ' || 'public'::regnamespace::oid, 'public_contact_submissions',
        'public_contact_submissions_id_seq', 'setpoint_changes', 'system_state', 'v_planner_performance'] THEN
        RAISE EXCEPTION '338: the API role holds rights on %', v_found;
    END IF;
    SELECT array_agg(c.oid::regclass::text) INTO v_found
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND n.nspname !~ '^pg_|^information_schema$'
       AND (has_table_privilege('verdify_api_runtime_login', c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')
            OR has_any_column_privilege('verdify_api_runtime_login', c.oid, 'INSERT,UPDATE'));
    IF v_found IS DISTINCT FROM ARRAY['public_contact_submissions'] THEN
        RAISE EXCEPTION '338: the API login may write %', v_found;
    END IF;
END $grants$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('start_up_check', 'health_reads', 'contact_form_stores_and_marks', 'no_other_grant',
                               'writes_one_table'),
    'all_passed', true)::text;
