-- 335 (#2118 item B, #2200, #2201, #2202, #2235): water and power are counted right, and the stored days with them.
-- (1) materialize_water_meter_events is 321's text with the relays named once and two rules changed. A step after a
--     gap in the readings counts when it is at most 25 gallons for every five minutes of the gap; until now no such
--     step counted. A step during which no relay was on goes to the relay that closed last, if that was at most 75
--     seconds before the step's interval began: the meter counts whole gallons, and the last one often completes after
--     its valve has closed. Such a step's prior_ts is the moment before that close, so the readers that match steps
--     with runs find the run.
-- (2) v_water_meter_daily is 304's text: a gap spoils a day only when the counter moved across it. A step of more than
--     25 gallons counts as a gap too, because missing minutes were sometimes filled in later with the last value, as on
--     24 and 26 July 2026.
-- (3) v_energy_daily is 291's text, and v_resource_accounting_health is 248's with 279's second revision name. In both
--     a source clock may lead by up to two seconds, also on the stored rows that are labelled future. Both add the two
--     channels themselves, because the stored sum of those rows is empty. Both skip a row without a
--     measurement_revision, so a day that has no other reading has no row.
-- (4) utility_cost files the furnace's natural gas as gas. propane stays allowed, because the ingestor that runs until
--     the release is complete still writes it.
-- (5) Stored rows. The function books the steps after a gap again, those of 2025 too, and the steps without a relay
--     since the daily record begins. Five days on which two counters took turns get the gallons that were missing.
--     daily_record and daily_summary then follow from the views. Before 17 October daily_summary gets the metered
--     water, all of it priced as on the days around, and the price of the stored electricity that had none.
-- The two login receipts are renewed: both seals hash the function, the api's the health view, the ingestor's the
-- energy view. The MCP seal stays 334's.
-- Rollback: a later migration restores the three texts. The stored rows come back from the export taken before.
SET LOCAL search_path = pg_catalog, public, pg_temp;
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=334 AND filename='db/migrations/334-review-reads-weekly-checks.sql'
            AND sha256='6ba2be8c9c1ad37364ca0bd31359497ec2ee1a75f2a6378f8ae7f2685f99af6f'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>334)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '335 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE OR REPLACE FUNCTION public.materialize_water_meter_events(
    p_greenhouse_id text DEFAULT 'vallery',
    p_through timestamptz DEFAULT now()
)
RETURNS TABLE (
    processed_sample_count bigint,
    event_rows_upserted bigint,
    materialized_through timestamptz,
    ledger_status text
)
LANGUAGE plpgsql
AS $$
DECLARE
    r record;
    v_last_source_ts timestamptz;
    v_last_total_ts timestamptz;
    v_last_total double precision;
    v_last_quality text;
    v_processed bigint := 0;
    v_events bigint := 0;
    v_row_count bigint := 0;
    v_delta double precision;
    v_quality text;
    v_raw_latest timestamptz;
    v_candidate_relays text[];
    v_candidate_count integer;
    v_fert_master_overlap boolean;
    v_fert_commissioned boolean;
    v_attribution_class text;
    v_attributed_scope text;
    v_attribution_quality text;
    v_after_reset boolean;
    v_zero_ts timestamptz;
    v_from timestamptz;
    v_closed record;
    v_relays constant text[] := ARRAY[
        'fog', 'mister_center', 'mister_south', 'mister_west', 'drip_wall', 'drip_center', 'drip_wall_fert',
        'drip_center_fert', 'mister_south_fert', 'mister_west_fert'
    ];
BEGIN
    INSERT INTO public.water_meter_materializer_state (
        greenhouse_id, source, meter_id
    ) VALUES (
        p_greenhouse_id, 'climate.water_total_gal', 'main_pulse'
    )
    ON CONFLICT (greenhouse_id, source, meter_id) DO NOTHING;

    SELECT s.last_source_ts, s.last_total_ts, s.last_total_gal,
           s.last_event_quality
      INTO v_last_source_ts, v_last_total_ts, v_last_total, v_last_quality
      FROM public.water_meter_materializer_state s
     WHERE s.greenhouse_id = p_greenhouse_id
       AND s.source = 'climate.water_total_gal'
       AND s.meter_id = 'main_pulse'
     FOR UPDATE;

    FOR r IN
        SELECT c.ts,
               max(c.water_total_gal)::double precision AS total_gal,
               count(DISTINCT c.water_total_gal)::integer AS total_variants
          FROM public.climate c
         WHERE COALESCE(c.greenhouse_id, 'vallery') = p_greenhouse_id
           AND c.water_total_gal IS NOT NULL
           AND (v_last_source_ts IS NULL OR c.ts > v_last_source_ts)
           AND c.ts <= p_through
         GROUP BY c.ts
         ORDER BY c.ts
    LOOP
        v_processed := v_processed + 1;

        IF r.total_variants > 1 THEN
            INSERT INTO public.water_meter_events (
                ts, greenhouse_id, source, meter_id, event_type, prior_ts,
                prior_total_gal, total_gal, delta_gal, quality_flag, raw,
                materializer_revision
            ) VALUES (
                r.ts, p_greenhouse_id, 'climate.water_total_gal', 'main_pulse',
                'source_conflict', v_last_total_ts, v_last_total, r.total_gal, 0,
                'conflicting_source_samples',
                jsonb_build_object(
                    'variant_count', r.total_variants,
                    'materializer', 'migration_335'
                ),
                'migration_335'
            )
            ON CONFLICT (ts, source, meter_id, event_type) DO UPDATE
            SET greenhouse_id = EXCLUDED.greenhouse_id,
                prior_ts = EXCLUDED.prior_ts,
                prior_total_gal = EXCLUDED.prior_total_gal,
                total_gal = EXCLUDED.total_gal,
                quality_flag = EXCLUDED.quality_flag,
                raw = public.water_meter_events.raw || EXCLUDED.raw,
                materializer_revision = EXCLUDED.materializer_revision;
            GET DIAGNOSTICS v_row_count = ROW_COUNT;
            v_events := v_events + v_row_count;
            -- Establish a new baseline without accepting an unknowable delta.
            v_last_quality := 'conflicting_source_samples';
            v_last_total := r.total_gal;
            v_last_total_ts := r.ts;
            v_last_source_ts := r.ts;
            CONTINUE;
        END IF;

        IF v_last_source_ts IS NOT NULL
           AND r.ts - v_last_source_ts > interval '5 minutes' THEN
            INSERT INTO public.water_meter_events (
                ts, greenhouse_id, source, meter_id, event_type, prior_ts,
                prior_total_gal, total_gal, delta_gal, quality_flag, raw,
                materializer_revision
            ) VALUES (
                r.ts, p_greenhouse_id, 'climate.water_total_gal', 'main_pulse',
                'gap', v_last_source_ts, v_last_total, r.total_gal, 0,
                'source_gap',
                jsonb_build_object(
                    'gap_seconds', extract(epoch FROM (r.ts - v_last_source_ts)),
                    'materializer', 'migration_335'
                ),
                'migration_335'
            )
            ON CONFLICT (ts, source, meter_id, event_type) DO UPDATE
            SET greenhouse_id = EXCLUDED.greenhouse_id,
                prior_ts = EXCLUDED.prior_ts,
                prior_total_gal = EXCLUDED.prior_total_gal,
                total_gal = EXCLUDED.total_gal,
                quality_flag = EXCLUDED.quality_flag,
                raw = public.water_meter_events.raw || EXCLUDED.raw,
                materializer_revision = EXCLUDED.materializer_revision;
            GET DIAGNOSTICS v_row_count = ROW_COUNT;
            v_events := v_events + v_row_count;
            v_last_quality := 'source_gap';
        END IF;

        IF r.total_gal <= 0 THEN
            INSERT INTO public.water_meter_events (
                ts, greenhouse_id, source, meter_id, event_type, prior_ts,
                prior_total_gal, total_gal, delta_gal, quality_flag, raw,
                materializer_revision
            ) VALUES (
                r.ts, p_greenhouse_id, 'climate.water_total_gal', 'main_pulse',
                'phantom_zero', v_last_total_ts, v_last_total, r.total_gal, 0,
                'phantom_zero', jsonb_build_object('materializer', 'migration_335'),
                'migration_335'
            )
            ON CONFLICT (ts, source, meter_id, event_type) DO UPDATE
            SET greenhouse_id = EXCLUDED.greenhouse_id,
                prior_ts = EXCLUDED.prior_ts,
                prior_total_gal = EXCLUDED.prior_total_gal,
                total_gal = EXCLUDED.total_gal,
                quality_flag = EXCLUDED.quality_flag,
                raw = public.water_meter_events.raw || EXCLUDED.raw,
                materializer_revision = EXCLUDED.materializer_revision;
            GET DIAGNOSTICS v_row_count = ROW_COUNT;
            v_events := v_events + v_row_count;
            v_last_quality := 'phantom_zero';
        ELSIF v_last_total IS NULL THEN
            INSERT INTO public.water_meter_events (
                ts, greenhouse_id, source, meter_id, event_type, prior_ts,
                prior_total_gal, total_gal, delta_gal, quality_flag, raw,
                materializer_revision
            ) VALUES (
                r.ts, p_greenhouse_id, 'climate.water_total_gal', 'main_pulse',
                'initial', NULL, NULL, r.total_gal, 0, 'ok',
                jsonb_build_object('materializer', 'migration_335'), 'migration_335'
            )
            ON CONFLICT (ts, source, meter_id, event_type) DO UPDATE
            SET greenhouse_id = EXCLUDED.greenhouse_id,
                total_gal = EXCLUDED.total_gal,
                quality_flag = EXCLUDED.quality_flag,
                raw = public.water_meter_events.raw || EXCLUDED.raw,
                materializer_revision = EXCLUDED.materializer_revision;
            GET DIAGNOSTICS v_row_count = ROW_COUNT;
            v_events := v_events + v_row_count;
            v_last_quality := 'ok';
            v_last_total := r.total_gal;
            v_last_total_ts := r.ts;
        ELSE
            v_after_reset := false;
            IF r.total_gal < v_last_total THEN
                INSERT INTO public.water_meter_events (
                    ts, greenhouse_id, source, meter_id, event_type, prior_ts,
                    prior_total_gal, total_gal, delta_gal, quality_flag, raw,
                    materializer_revision
                ) VALUES (
                    r.ts, p_greenhouse_id, 'climate.water_total_gal', 'main_pulse',
                    'reset', v_last_total_ts, v_last_total, r.total_gal, 0,
                    'counter_reset', jsonb_build_object('materializer', 'migration_335'),
                    'migration_335'
                )
                ON CONFLICT (ts, source, meter_id, event_type) DO UPDATE
                SET greenhouse_id = EXCLUDED.greenhouse_id,
                    prior_ts = EXCLUDED.prior_ts,
                    prior_total_gal = EXCLUDED.prior_total_gal,
                    total_gal = EXCLUDED.total_gal,
                    quality_flag = EXCLUDED.quality_flag,
                    raw = public.water_meter_events.raw || EXCLUDED.raw,
                    materializer_revision = EXCLUDED.materializer_revision;
                GET DIAGNOSTICS v_row_count = ROW_COUNT;
                v_events := v_events + v_row_count;
                v_last_quality := 'counter_reset';
                -- 321: the pulse counter restarts from zero at boot, so the gallons it shows now were used since it
                -- last read zero (its newest phantom_zero after the last positive sample), else since that sample.
                -- Book them as a delta from zero over that interval instead of dropping them.
                SELECT max(e.ts) INTO v_zero_ts
                  FROM public.water_meter_events e
                 WHERE e.greenhouse_id = p_greenhouse_id
                   AND e.source = 'climate.water_total_gal'
                   AND e.meter_id = 'main_pulse'
                   AND e.event_type = 'phantom_zero'
                   AND e.ts > v_last_total_ts
                   AND e.ts < r.ts;
                v_last_total := 0;
                v_last_total_ts := COALESCE(v_zero_ts, v_last_total_ts);
                v_after_reset := true;
            END IF;
            IF r.total_gal > v_last_total THEN
                v_delta := r.total_gal - v_last_total;
                v_quality := CASE
                    WHEN v_delta > 25 * GREATEST(1, extract(epoch FROM r.ts - v_last_total_ts) / 300) THEN 'high_delta'
                    ELSE 'ok'
                END;

                WITH relay_list(relay_slug) AS (
                    SELECT unnest(v_relays)
                ), seed AS (
                    SELECT
                        l.relay_slug,
                        v_last_total_ts AS ts,
                        COALESCE((
                            SELECT bool_and(es.state)
                            FROM public.equipment_state es
                            WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                              AND es.equipment = l.relay_slug
                              AND es.ts = (
                                  SELECT max(latest.ts)
                                  FROM public.equipment_state latest
                                  WHERE COALESCE(latest.greenhouse_id, 'vallery') = p_greenhouse_id
                                    AND latest.equipment = l.relay_slug
                                    AND latest.ts <= v_last_total_ts
                              )
                            HAVING count(DISTINCT es.state) = 1
                        ), false) AS state
                    FROM relay_list l
                ), interval_events AS (
                    SELECT relay_slug, ts, state FROM seed
                    UNION ALL
                    SELECT l.relay_slug, es.ts, bool_or(es.state) AS state
                    FROM relay_list l
                    JOIN public.equipment_state es ON es.equipment = l.relay_slug
                    WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                      AND es.ts > v_last_total_ts
                      AND es.ts <= r.ts
                    GROUP BY l.relay_slug, es.ts
                ), ordered AS (
                    SELECT relay_slug, ts, state,
                           lag(state) OVER (PARTITION BY relay_slug ORDER BY ts) AS prior_state
                    FROM interval_events
                ), relay_runs AS (
                    SELECT relay_slug,
                           count(*) FILTER (
                               WHERE state IS TRUE
                                 AND prior_state IS DISTINCT FROM true
                           )::integer AS run_count
                    FROM ordered
                    GROUP BY relay_slug
                )
                SELECT
                    COALESCE(
                        array_agg(relay_slug ORDER BY relay_slug)
                            FILTER (WHERE run_count > 0),
                        ARRAY[]::text[]
                    ),
                    COALESCE(sum(run_count), 0)::integer
                  INTO v_candidate_relays, v_candidate_count
                  FROM relay_runs;

                -- The last gallon of a run often completes just after its valve has closed.
                v_from := v_last_total_ts;
                IF v_candidate_count = 0 AND r.ts - v_last_total_ts <= interval '5 minutes' THEN
                    SELECT array_agg(DISTINCT es.equipment) AS relays, es.ts
                      INTO v_closed
                      FROM public.equipment_state es
                     WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                       AND es.equipment = ANY(v_relays)
                       AND es.ts BETWEEN v_last_total_ts - interval '75 seconds' AND v_last_total_ts
                       AND NOT es.state
                       AND (SELECT before.state
                              FROM public.equipment_state before
                             WHERE COALESCE(before.greenhouse_id, 'vallery') = p_greenhouse_id
                               AND before.equipment = es.equipment
                               AND before.ts < es.ts
                             ORDER BY before.ts DESC
                             LIMIT 1)
                     GROUP BY es.ts
                     ORDER BY es.ts DESC
                     LIMIT 1;
                    IF FOUND THEN
                        v_candidate_relays := v_closed.relays;
                        v_candidate_count := cardinality(v_closed.relays);
                        v_from := v_closed.ts - interval '1 microsecond';
                    END IF;
                END IF;

                v_fert_master_overlap := false;
                v_fert_commissioned := false;
                IF 'drip_wall_fert' = ANY(v_candidate_relays) THEN
                    WITH boundaries AS (
                        SELECT v_from AS ts
                        UNION
                        SELECT es.ts
                        FROM public.equipment_state es
                        WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                          AND es.equipment IN ('drip_wall_fert', 'fert_master_valve')
                          AND es.ts > v_from
                          AND es.ts < r.ts
                        UNION
                        SELECT r.ts
                    ), segments AS (
                        SELECT
                            b.ts,
                            lead(b.ts) OVER (ORDER BY b.ts) AS next_ts,
                            COALESCE((
                                SELECT bool_and(es.state)
                                FROM public.equipment_state es
                                WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                                  AND es.equipment = 'drip_wall_fert'
                                  AND es.ts = (
                                      SELECT max(latest.ts)
                                      FROM public.equipment_state latest
                                      WHERE COALESCE(latest.greenhouse_id, 'vallery') = p_greenhouse_id
                                        AND latest.equipment = 'drip_wall_fert'
                                        AND latest.ts <= b.ts
                                  )
                                HAVING count(DISTINCT es.state) = 1
                            ), false) AS wall_fert_on,
                            COALESCE((
                                SELECT bool_and(es.state)
                                FROM public.equipment_state es
                                WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                                  AND es.equipment = 'fert_master_valve'
                                  AND es.ts = (
                                      SELECT max(latest.ts)
                                      FROM public.equipment_state latest
                                      WHERE COALESCE(latest.greenhouse_id, 'vallery') = p_greenhouse_id
                                        AND latest.equipment = 'fert_master_valve'
                                        AND latest.ts <= b.ts
                                  )
                                HAVING count(DISTINCT es.state) = 1
                            ), false) AS fert_master_on
                        FROM boundaries b
                    )
                    SELECT EXISTS (
                        SELECT 1
                        FROM segments s
                        WHERE s.wall_fert_on
                          AND s.fert_master_on
                          AND s.next_ts > s.ts
                    )
                      INTO v_fert_master_overlap;

                    SELECT COALESCE((
                        SELECT lower(s.value) IN ('true', 'on', '1', 'eligible')
                        FROM public.system_state s
                        WHERE COALESCE(s.greenhouse_id, 'vallery') = p_greenhouse_id
                          AND s.entity = 'fertigation_commissioning_eligible'
                          AND s.ts <= r.ts
                        ORDER BY s.ts DESC
                        LIMIT 1
                    ), false)
                      INTO v_fert_commissioned;
                END IF;

                v_attribution_class := CASE
                    WHEN v_candidate_count = 0 THEN 'manual_or_unattributed'
                    WHEN v_candidate_count = 1 THEN 'meter_attributed'
                    ELSE 'ambiguous_overlap'
                END;
                v_attributed_scope := CASE
                    WHEN v_candidate_count > 1
                      AND v_candidate_relays <@ ARRAY[
                          'fog', 'mister_center', 'mister_south', 'mister_west'
                      ]::text[] THEN 'climate_wetting'
                    WHEN v_candidate_count <> 1 THEN NULL
                    WHEN v_candidate_relays[1] IN (
                        'fog', 'mister_center', 'mister_south', 'mister_west'
                    ) THEN 'climate_wetting'
                    WHEN v_candidate_relays[1] = 'drip_wall' THEN 'wall_irrigation'
                    WHEN v_candidate_relays[1] = 'drip_wall_fert'
                      AND v_fert_master_overlap
                      AND v_fert_commissioned THEN 'wall_fertigation'
                    ELSE 'unsupported_path'
                END;
                v_attribution_quality := CASE
                    WHEN v_last_total_ts IS NULL THEN 'missing_interval'
                    WHEN EXISTS (
                        SELECT 1
                        FROM public.equipment_state es
                        WHERE COALESCE(es.greenhouse_id, 'vallery') = p_greenhouse_id
                          AND es.equipment = ANY(v_relays)
                          AND es.ts >= v_from
                          AND es.ts <= r.ts
                        GROUP BY es.equipment, es.ts
                        HAVING count(DISTINCT es.state) > 1
                    ) THEN 'conflicting_relay_events'
                    WHEN v_candidate_count = 1
                      AND v_candidate_relays[1] = 'drip_wall_fert'
                      AND NOT v_fert_master_overlap THEN 'fert_master_not_observed'
                    WHEN v_candidate_count = 1
                      AND v_candidate_relays[1] = 'drip_wall_fert'
                      AND NOT v_fert_commissioned THEN 'fertigation_not_commissioned'
                    ELSE 'ok'
                END;
                INSERT INTO public.water_meter_events (
                    ts, greenhouse_id, source, meter_id, event_type, prior_ts,
                    prior_total_gal, total_gal, delta_gal, quality_flag, raw,
                    materializer_revision, attribution_class, attributed_scope,
                    candidate_relays, candidate_run_count, attribution_quality
                ) VALUES (
                    r.ts, p_greenhouse_id, 'climate.water_total_gal', 'main_pulse',
                    'delta', v_from, v_last_total, r.total_gal,
                    CASE WHEN v_quality = 'high_delta' THEN 0 ELSE v_delta END,
                    v_quality, jsonb_build_object('materializer', 'migration_335')
                        || CASE WHEN v_after_reset THEN jsonb_build_object('after_counter_reset', true)
                                ELSE '{}'::jsonb END
                        || CASE WHEN v_quality = 'high_delta' THEN jsonb_build_object('held_delta_gal', v_delta)
                                ELSE '{}'::jsonb END,
                    'migration_335', v_attribution_class, v_attributed_scope,
                    v_candidate_relays, v_candidate_count, v_attribution_quality
                )
                ON CONFLICT (ts, source, meter_id, event_type) DO UPDATE
                SET greenhouse_id = EXCLUDED.greenhouse_id,
                    prior_ts = EXCLUDED.prior_ts,
                    prior_total_gal = EXCLUDED.prior_total_gal,
                    total_gal = EXCLUDED.total_gal,
                    delta_gal = EXCLUDED.delta_gal,
                    quality_flag = EXCLUDED.quality_flag,
                    raw = (public.water_meter_events.raw - 'held_delta_gal') || EXCLUDED.raw,
                    materializer_revision = EXCLUDED.materializer_revision,
                    attribution_class = EXCLUDED.attribution_class,
                    attributed_scope = EXCLUDED.attributed_scope,
                    candidate_relays = EXCLUDED.candidate_relays,
                    candidate_run_count = EXCLUDED.candidate_run_count,
                    attribution_quality = EXCLUDED.attribution_quality;
                GET DIAGNOSTICS v_row_count = ROW_COUNT;
                v_events := v_events + v_row_count;
                v_last_quality := v_quality;
                v_last_total := r.total_gal;
                v_last_total_ts := r.ts;
            ELSE
                -- An unchanged positive sample is still a successful checkpoint.
                v_last_total_ts := r.ts;
            END IF;
        END IF;

        v_last_source_ts := r.ts;
    END LOOP;

    UPDATE public.water_meter_materializer_state
       SET last_source_ts = v_last_source_ts,
           last_total_ts = v_last_total_ts,
           last_total_gal = v_last_total,
           last_event_quality = v_last_quality,
           last_success_at = CASE WHEN v_processed > 0 THEN now() ELSE last_success_at END,
           processed_samples = processed_samples + v_processed,
           updated_at = now()
     WHERE greenhouse_id = p_greenhouse_id
       AND source = 'climate.water_total_gal'
       AND meter_id = 'main_pulse';

    SELECT max(c.ts)
      INTO v_raw_latest
      FROM public.climate c
     WHERE COALESCE(c.greenhouse_id, 'vallery') = p_greenhouse_id
       AND c.water_total_gal IS NOT NULL;

    RETURN QUERY SELECT
        v_processed,
        v_events,
        v_last_source_ts,
        CASE
            WHEN v_raw_latest IS NULL OR v_last_source_ts IS NULL THEN 'unavailable'
            WHEN v_last_source_ts < v_raw_latest - interval '5 minutes' THEN 'stale'
            WHEN v_raw_latest < now() - interval '10 minutes' THEN 'stale'
            WHEN v_last_quality IN (
                'source_gap', 'high_delta', 'conflicting_source_samples',
                'counter_reset', 'phantom_zero'
            ) THEN 'discontinuous'
            ELSE 'fresh'
        END;
END;
$$;
COMMENT ON FUNCTION public.materialize_water_meter_events(text, timestamptz) IS
'Incrementally checkpoints cumulative water telemetry into an idempotent event ledger. A step counts up to 25 gallons, or 25 gallons for every five minutes when its interval is longer (335); a larger step is held as high_delta. Resets, phantom zeros and source gaps stay explicit rows of their own. After a counter reset the counter''s value is booked as a delta from zero over the interval since the last sample (321), under the same rule. A step during which no relay was on goes to the relay that closed last, if that was at most 75 seconds before its interval began; its prior_ts is then the moment before that close (335).';

-- Once: the function books again, one by one, the steps after a gap and the steps without a relay since 17 October, the
-- first day of the daily record. Its checkpoint is put back afterwards.
DO $again$
DECLARE
    kept public.water_meter_materializer_state;
    step record;
BEGIN
    SELECT * INTO kept FROM public.water_meter_materializer_state WHERE greenhouse_id = 'vallery' FOR UPDATE;
    -- The refused steps of 2025 do not say when their interval began: at the reading before them. Those of January to
    -- March 2026 stay refused, because a change from one counter to the other would pass as water of the gap before it.
    UPDATE public.water_meter_events e
       SET prior_ts = (SELECT max(c.ts) FROM public.climate c WHERE c.water_total_gal IS NOT NULL AND c.ts < e.ts)
     WHERE e.event_type = 'delta' AND e.quality_flag <> 'ok' AND e.prior_ts IS NULL
       AND e.ts < timestamptz '2026-01-01 07:00+00';
    FOR step IN
        SELECT e.ts, e.prior_ts, e.prior_total_gal
          FROM public.water_meter_events e
         WHERE e.event_type = 'delta'
           AND (e.quality_flag <> 'ok' AND e.ts - e.prior_ts > interval '5 minutes'
                OR e.attribution_class = 'manual_or_unattributed' AND e.ts >= timestamptz '2026-10-17 06:00+00')
         ORDER BY e.ts
    LOOP
        UPDATE public.water_meter_materializer_state
           SET last_source_ts = step.ts - interval '1 microsecond', last_total_ts = step.prior_ts,
               last_total_gal = step.prior_total_gal
         WHERE greenhouse_id = 'vallery';
        PERFORM public.materialize_water_meter_events('vallery', step.ts);
    END LOOP;
    UPDATE public.water_meter_materializer_state
       SET last_source_ts = kept.last_source_ts, last_total_ts = kept.last_total_ts,
           last_total_gal = kept.last_total_gal, last_event_quality = kept.last_event_quality,
           processed_samples = kept.processed_samples
     WHERE greenhouse_id = 'vallery';
END $again$;

-- Once: on these days two counters took turns, and every change from one to the other reads as a reset or as a step too
-- large to count. One row a day adds what is missing to the gallons that the meter counted that day. It names no
-- interval and no relay, because neither is known.
INSERT INTO public.water_meter_events (
    ts, greenhouse_id, event_type, delta_gal, raw, materializer_revision, attribution_class, candidate_relays,
    candidate_run_count, attribution_quality
)
SELECT (d.day + time '23:59:59') AT TIME ZONE 'America/Denver', 'vallery', 'delta', d.gallons - sum(e.delta_gal),
       jsonb_build_object('materializer', 'migration_335', 'counter_rise_gal', d.gallons), 'migration_335',
       'manual_or_unattributed', ARRAY[]::text[], 0, 'two_counters_335'
  FROM (VALUES (DATE '2026-02-17', 988), (DATE '2026-03-18', 185), (DATE '2026-03-19', 242),
               (DATE '2026-03-20', 219), (DATE '2026-03-21', 203)) d(day, gallons)
  JOIN public.water_meter_events e
    ON e.event_type = 'delta' AND e.quality_flag = 'ok' AND (e.ts AT TIME ZONE 'America/Denver')::date = d.day
 GROUP BY d.day, d.gallons;

CREATE OR REPLACE VIEW public.v_water_meter_daily AS
WITH raw_ordered AS (
    SELECT
        COALESCE(c.greenhouse_id, 'vallery') AS greenhouse_id,
        c.ts,
        c.water_total_gal,
        lag(c.ts) OVER earlier AS prior_ts,
        lag(c.water_total_gal) OVER earlier AS prior_total_gal
    FROM public.climate c
    WHERE c.water_total_gal IS NOT NULL
    WINDOW earlier AS (PARTITION BY COALESCE(c.greenhouse_id, 'vallery') ORDER BY c.ts)
), raw_daily AS (
    SELECT
        ((ts AT TIME ZONE 'America/Denver')::date::timestamp
            AT TIME ZONE 'America/Denver') AS day,
        greenhouse_id,
        count(*)::bigint AS raw_sample_count,
        min(ts) AS first_raw_ts,
        max(ts) AS last_raw_ts,
        (max(GREATEST(extract(epoch FROM (ts - prior_ts)), (water_total_gal - prior_total_gal) * 12))
            FILTER (WHERE water_total_gal <> prior_total_gal))::double precision AS max_raw_gap_seconds
    FROM raw_ordered
    GROUP BY 1, greenhouse_id
), event_daily AS (
    SELECT
        ((e.ts AT TIME ZONE 'America/Denver')::date::timestamp
            AT TIME ZONE 'America/Denver') AS day,
        e.greenhouse_id,
        e.meter_id,
        round(COALESCE(sum(e.delta_gal) FILTER (
            WHERE e.event_type = 'delta' AND e.quality_flag = 'ok'
        ), 0)::numeric, 3)::double precision AS used_gal,
        count(*) FILTER (WHERE e.event_type = 'delta' AND e.quality_flag = 'ok') AS delta_events,
        count(*) FILTER (WHERE e.event_type = 'reset') AS reset_events,
        count(*) FILTER (WHERE e.event_type = 'phantom_zero') AS phantom_zero_events,
        count(*) FILTER (WHERE e.quality_flag <> 'ok' AND e.event_type <> 'gap') AS quality_events,
        count(*) FILTER (WHERE e.event_type = 'gap') AS gap_events,
        count(*) FILTER (WHERE e.event_type = 'delta' AND e.prior_ts IS NULL) AS missing_interval_events
    FROM public.water_meter_events e
    GROUP BY 1, e.greenhouse_id, e.meter_id
), combined AS (
    SELECT
        COALESCE(e.day, r.day) AS day,
        COALESCE(e.greenhouse_id, r.greenhouse_id) AS greenhouse_id,
        COALESCE(e.meter_id, 'main_pulse') AS meter_id,
        COALESCE(e.used_gal, 0)::double precision AS used_gal,
        COALESCE(e.delta_events, 0)::bigint AS delta_events,
        COALESCE(e.reset_events, 0)::bigint AS reset_events,
        COALESCE(e.phantom_zero_events, 0)::bigint AS phantom_zero_events,
        COALESCE(e.quality_events, 0)::bigint AS quality_events,
        COALESCE(e.gap_events, 0)::bigint AS gap_events,
        COALESCE(e.missing_interval_events, 0)::bigint AS missing_interval_events,
        COALESCE(r.raw_sample_count, 0)::bigint AS raw_sample_count,
        r.first_raw_ts,
        r.last_raw_ts,
        r.max_raw_gap_seconds
    FROM event_daily e
    FULL JOIN raw_daily r USING (day, greenhouse_id)
), bounded AS (
    -- The local day and its end: the next America/Denver midnight (23, 24 or 25 hours later).
    SELECT
        c.*,
        (c.day AT TIME ZONE 'America/Denver')::date AS local_day,
        ((c.day AT TIME ZONE 'America/Denver')::date + 1)::timestamp AT TIME ZONE 'America/Denver' AS day_end
    FROM combined c
)
SELECT
    c.day,
    c.greenhouse_id,
    c.meter_id,
    c.used_gal,
    c.delta_events,
    c.reset_events,
    c.phantom_zero_events,
    c.quality_events,
    c.gap_events,
    c.raw_sample_count,
    c.first_raw_ts,
    c.last_raw_ts,
    c.max_raw_gap_seconds,
    c.missing_interval_events,
    c.local_day < (now() AT TIME ZONE 'America/Denver')::date
      AND c.first_raw_ts <= c.day + interval '10 minutes'
      AND c.last_raw_ts >= c.day_end - interval '10 minutes'
      AND COALESCE(c.max_raw_gap_seconds, 0) <= 300
      AND s.last_source_ts >= c.last_raw_ts AS is_complete_day,
    CASE
        WHEN c.local_day = (now() AT TIME ZONE 'America/Denver')::date THEN 'partial_day'
        WHEN c.raw_sample_count = 0 THEN 'unavailable'
        WHEN s.last_source_ts IS NULL OR s.last_source_ts < c.last_raw_ts
          THEN 'ledger_incomplete'
        WHEN COALESCE(c.max_raw_gap_seconds, 0) > 300
          OR c.quality_events > 0 OR c.missing_interval_events > 0 THEN 'discontinuous'
        WHEN c.first_raw_ts > c.day + interval '10 minutes'
          OR c.last_raw_ts < c.day_end - interval '10 minutes' THEN 'incomplete'
        ELSE 'ok'
    END AS quality,
    c.local_day < (now() AT TIME ZONE 'America/Denver')::date
      AND c.first_raw_ts <= c.day + interval '10 minutes'
      AND c.last_raw_ts >= c.day_end - interval '10 minutes'
      AND COALESCE(c.max_raw_gap_seconds, 0) <= 300
      AND s.last_source_ts >= c.last_raw_ts
      AND c.quality_events = 0
      AND c.missing_interval_events = 0 AS available_for_scoring,
    s.last_source_ts AS materialized_through_ts,
    s.last_source_ts IS NOT NULL
      AND s.last_source_ts >= c.last_raw_ts AS ledger_covers_day
FROM bounded c
LEFT JOIN public.water_meter_materializer_state s
  ON s.greenhouse_id = c.greenhouse_id
 AND s.source = 'climate.water_total_gal'
 AND s.meter_id = c.meter_id
ORDER BY c.day DESC;
COMMENT ON VIEW public.v_water_meter_daily IS
'Quality-filtered ledger gallons with raw-source coverage, reset/gap counts, interval completeness, and an explicit materializer watermark. A complete raw day is scoring-ineligible until the ledger watermark covers its final raw sample; no raw max-minus-min fallback is permitted. '
'A day runs from its America/Denver midnight to the next one (23, 24 or 25 hours; 304, #1283), whatever the session time zone. '
'max_raw_gap_seconds is the longest gap across which the counter moved, on the day the gap ends. A step counts as at least 12 seconds a gallon, so more than 25 gallons in one step spoil the day: a gap may have been filled in later with the last value. A gap without movement leaves the day complete, unless it covers the first or last ten minutes of the day (335).';

-- The health view goes first: a reader locks it before v_energy_daily, so the other order could deadlock with one.
CREATE OR REPLACE VIEW public.v_resource_accounting_health AS
WITH energy_meter_health AS (
WITH checked AS (
    SELECT e.ts, COALESCE(e.greenhouse_id, 'vallery') AS greenhouse_id,
        LEAST(e.ch0_source_ts, e.ch1_source_ts, e.ts) AS source_through_ts,
        COALESCE(e.measurement_revision = ANY (ARRAY['ha_shelly_power_v1'::text, 'shelly_modbus_source_v2'::text])
            AND e.ch0_quality = ANY (ARRAY['ok'::text, 'future'::text]) AND e.ch1_quality = ANY (ARRAY['ok'::text, 'future'::text])
            AND e.ch0_entity_id LIKE 'sensor.shellyproem50_%_energy_meter_0_power'
            AND e.ch1_entity_id LIKE 'sensor.shellyproem50_%_energy_meter_1_power'
            AND e.ch0_source_ts <= e.ts + '00:00:02'::interval AND e.ch1_source_ts <= e.ts + '00:00:02'::interval
            AND e.ch0_source_ts > e.ts - '00:05:00'::interval AND e.ch1_source_ts > e.ts - '00:05:00'::interval
            AND e.ch0_power_w > '-Infinity'::double precision AND e.ch0_power_w < 'Infinity'::double precision
            AND e.ch1_power_w > '-Infinity'::double precision AND e.ch1_power_w < 'Infinity'::double precision,
            false) AS qualified
    FROM public.energy e
    WHERE isfinite(e.ts) AND e.measurement_revision IS NOT NULL
), samples AS (
    -- Duplicate timestamps are ambiguous, not an arbitrary winner's interval.
    SELECT greenhouse_id, min(source_through_ts) AS source_through_ts
    FROM checked GROUP BY greenhouse_id, ts
    HAVING count(*)=1 AND bool_and(qualified)
), latest AS (
    SELECT greenhouse_id, max(source_through_ts) AS latest_ts,
        count(*) FILTER (WHERE source_through_ts >= now()-interval '10 minutes'
                         AND source_through_ts <= now())::bigint AS recent_sample_count
    FROM samples
    GROUP BY greenhouse_id
)
SELECT h.id AS greenhouse_id, l.latest_ts,
    round(extract(epoch FROM (now()-l.latest_ts))::numeric,1) AS sample_age_seconds,
    COALESCE(l.recent_sample_count,0)::bigint AS recent_sample_count,
    CASE WHEN l.latest_ts IS NULL THEN 'unavailable'
         WHEN l.latest_ts < now()-interval '10 minutes' THEN 'stale'
         WHEN l.latest_ts > now() THEN 'unavailable' ELSE 'fresh' END AS meter_status,
    COALESCE(l.latest_ts BETWEEN now()-interval '10 minutes' AND now(),false) AS fresh_for_observation,
    'partial_shelly_two_channels'::text AS measured_scope
FROM public.greenhouses h LEFT JOIN latest l ON l.greenhouse_id=h.id
)
SELECT
    'water_ledger'::text AS resource,
    h.greenhouse_id,
    h.ledger_status AS quality,
    h.available_for_scoring,
    h.materialized_through_ts AS observed_through,
    jsonb_build_object(
        'raw_latest_ts', h.raw_latest_ts,
        'raw_age_seconds', h.raw_age_seconds,
        'materializer_lag_seconds', h.materializer_lag_seconds,
        'latest_gap_ts', h.latest_gap_ts,
        'latest_discontinuity_ts', h.latest_discontinuity_ts
    ) AS detail
FROM public.v_water_ledger_health h
UNION ALL
SELECT
    'energy_runtime_model',
    e.greenhouse_id,
    e.model_quality,
    e.available_for_scoring,
    (e.date + 1)::timestamp AT TIME ZONE 'America/Denver',
    jsonb_build_object(
        'modeled_kwh', e.modeled_kwh,
        'modeled_kwh_low', e.modeled_kwh_low,
        'modeled_kwh_high', e.modeled_kwh_high,
        'runtime_coverage_pct', e.runtime_coverage_pct,
        'scope', e.modeled_scope,
        'coefficient_revisions', e.coefficient_revisions,
        'runtime_evidence', e.runtime_evidence
    )
FROM public.v_runtime_energy_daily e
WHERE e.date = (now() AT TIME ZONE 'America/Denver')::date - 1
UNION ALL
SELECT
    'energy_partial_meter',
    h.greenhouse_id,
    CASE
        WHEN h.meter_status <> 'fresh' THEN h.meter_status
        ELSE COALESCE(e.measured_quality, 'unavailable')
    END,
    h.meter_status = 'fresh'
      AND COALESCE(e.available_for_scoring, false),
    h.latest_ts,
    jsonb_build_object(
        'measured_kwh', e.measured_kwh,
        'meter_coverage_pct', e.meter_coverage_pct,
        'scope', h.measured_scope,
        'sample_count', e.sample_count,
        'current_meter_status', h.meter_status,
        'sample_age_seconds', h.sample_age_seconds,
        'recent_sample_count', h.recent_sample_count,
        'completed_day_quality', e.measured_quality
    )
FROM energy_meter_health h
LEFT JOIN public.v_energy_daily e
  ON e.greenhouse_id = h.greenhouse_id
 AND e.date = (now() AT TIME ZONE 'America/Denver')::date - 1;

CREATE OR REPLACE VIEW public.v_energy_daily AS
 WITH intervals AS (
         WITH checked AS (
                 SELECT e.ts,
                    e.greenhouse_id,
                    e.ch0_power_w,
                    e.ch1_power_w,
                    e.ch0_source_ts,
                    e.ch1_source_ts,
                    COALESCE(e.measurement_revision = ANY (ARRAY['ha_shelly_power_v1'::text, 'shelly_modbus_source_v2'::text])
                        AND e.ch0_quality = ANY (ARRAY['ok'::text, 'future'::text]) AND e.ch1_quality = ANY (ARRAY['ok'::text, 'future'::text])
                        AND e.ch0_entity_id LIKE 'sensor.shellyproem50_%_energy_meter_0_power'
                        AND e.ch1_entity_id LIKE 'sensor.shellyproem50_%_energy_meter_1_power'
                        AND e.ch0_source_ts <= e.ts + '00:00:02'::interval AND e.ch1_source_ts <= e.ts + '00:00:02'::interval
                        AND e.ch0_source_ts > e.ts - '00:05:00'::interval AND e.ch1_source_ts > e.ts - '00:05:00'::interval
                        AND e.ch0_power_w > '-Infinity'::double precision AND e.ch0_power_w < 'Infinity'::double precision
                        AND e.ch1_power_w > '-Infinity'::double precision AND e.ch1_power_w < 'Infinity'::double precision,
                        false) AS qualified
                   FROM energy e
                  WHERE isfinite(e.ts) AND e.measurement_revision IS NOT NULL
                ), grouped AS (
                 SELECT COALESCE(checked.greenhouse_id, 'vallery'::text) AS greenhouse_id,
                    checked.ts,
                    count(*) = 1 AND bool_and(checked.qualified) AS qualified,
                    min(checked.ch0_power_w::numeric + checked.ch1_power_w::numeric) AS signed_watts,
                    min(abs(checked.ch0_power_w::numeric) + abs(checked.ch1_power_w::numeric)) AS load_watts,
                    bool_or(checked.ch0_power_w < 0::double precision OR checked.ch1_power_w < 0::double precision) AS sign_corrected,
                    min(LEAST(checked.ch0_source_ts, checked.ch1_source_ts)) AS source_through_ts
                   FROM checked
                  GROUP BY (COALESCE(checked.greenhouse_id, 'vallery'::text)), checked.ts
                ), sequenced AS (
                 SELECT grouped.greenhouse_id,
                    grouped.ts,
                    grouped.qualified,
                    grouped.signed_watts,
                    grouped.load_watts,
                    grouped.sign_corrected,
                    grouped.source_through_ts,
                    lead(grouped.ts) OVER (PARTITION BY grouped.greenhouse_id ORDER BY grouped.ts) AS next_ts
                   FROM grouped
                )
         SELECT sequenced.greenhouse_id,
            sequenced.ts,
            sequenced.qualified,
            sequenced.signed_watts,
            sequenced.load_watts,
            sequenced.sign_corrected,
            sequenced.source_through_ts,
                CASE
                    WHEN sequenced.qualified THEN GREATEST(sequenced.ts, LEAST(COALESCE(sequenced.next_ts, sequenced.ts), sequenced.ts + '00:05:00'::interval, sequenced.source_through_ts + '00:05:00'::interval))
                    ELSE sequenced.ts
                END AS end_ts
           FROM sequenced
        ), split AS (
         SELECT i.greenhouse_id,
            i.ts,
            i.qualified,
            i.signed_watts,
            i.load_watts,
            i.sign_corrected,
            i.source_through_ts,
            i.end_ts,
            d.local_day::date AS local_date,
            (d.local_day AT TIME ZONE 'America/Denver'::text) AS day_start,
            ((d.local_day + '1 day'::interval) AT TIME ZONE 'America/Denver'::text) AS day_end
           FROM intervals i
             CROSS JOIN LATERAL generate_series((i.ts AT TIME ZONE 'America/Denver'::text)::date::timestamp without time zone, (i.end_ts AT TIME ZONE 'America/Denver'::text)::date::timestamp without time zone, '1 day'::interval) d(local_day)
        ), durations AS (
         SELECT split.greenhouse_id,
            split.ts,
            split.qualified,
            split.signed_watts,
            split.load_watts,
            split.sign_corrected,
            split.source_through_ts,
            split.end_ts,
            split.local_date,
            split.day_start,
            split.day_end,
            GREATEST(EXTRACT(epoch FROM LEAST(split.end_ts, split.day_end) - GREATEST(split.ts, split.day_start)), 0::numeric) AS observed_seconds
           FROM split
          WHERE split.ts < split.day_end AND (split.end_ts > split.day_start OR split.ts = split.end_ts)
        )
 SELECT local_date AS date,
    round(sum(load_watts * observed_seconds / 3600000::numeric) FILTER (WHERE observed_seconds > 0::numeric), 3) AS measured_kwh,
    round(sum(load_watts * observed_seconds) FILTER (WHERE observed_seconds > 0::numeric) / NULLIF(sum(observed_seconds), 0::numeric), 1) AS avg_watts,
    round(max(load_watts) FILTER (WHERE observed_seconds > 0::numeric), 1) AS peak_watts,
    count(*) FILTER (WHERE observed_seconds > 0::numeric) AS sample_count,
    round(sum(observed_seconds) / 3600::numeric, 3)::double precision AS observed_hours,
    round(100::numeric * sum(observed_seconds) / EXTRACT(epoch FROM day_end - day_start), 1)::double precision AS meter_coverage_pct,
    'partial_shelly_two_channels'::text AS measured_scope,
        CASE
            WHEN sum(observed_seconds) = 0::numeric THEN 'unverified_source'::text
            WHEN local_date >= (now() AT TIME ZONE 'America/Denver'::text)::date THEN 'partial_day'::text
            WHEN (sum(observed_seconds) / EXTRACT(epoch FROM day_end - day_start)) < 0.9 THEN 'low_coverage'::text
            ELSE 'uncommissioned'::text
        END AS measured_quality,
    false AS available_for_scoring,
    greenhouse_id,
    round(sum(signed_watts * observed_seconds / 3600000::numeric) FILTER (WHERE observed_seconds > 0::numeric), 3) AS signed_kwh,
    count(*) FILTER (WHERE observed_seconds > 0::numeric AND sign_corrected) AS sign_corrected_samples
   FROM durations
  GROUP BY local_date, day_start, day_end, greenhouse_id
  ORDER BY local_date;
COMMENT ON VIEW public.v_energy_daily IS
'Source-qualified two-channel diagnostic integration, not commissioned measurement. Denver local-day splits and actual 23/24/25-hour denominator; max 300-second source hold, no null bridging or trailing extrapolation. A source clock may lead by up to two seconds, and a row without a measurement_revision is skipped, so a day that has no other reading has no row (335). 90% is an operational coverage label only; scoring remains false until a separately reviewed endpoint is commissioned. '
'measured_kwh, avg_watts and peak_watts integrate |ch0| + |ch1| per sample (291, #1362): the circuit has no generation, and the 1500 W heater reads negative on ch1, so this is a lower bound on draw. signed_kwh is the signed integral; sign_corrected_samples counts samples with a negative channel.';

ALTER TABLE public.utility_cost DROP CONSTRAINT utility_cost_category_check,
    ADD CONSTRAINT utility_cost_category_check
        CHECK (category IN ('electric', 'water', 'gas', 'propane', 'other'));
UPDATE public.utility_cost SET category = 'gas' WHERE category = 'propane';

-- Once: the water of the stored days. Since 17 October both tables follow the rules of their writers
-- (fn_daily_record_store; ingestor/tasks/daily.py). An earlier day changes where its water differs or a price is blank.
WITH water AS MATERIALIZED (
    SELECT w.date, w.greenhouse_id, w.quality_filtered_meter_gal AS gal, w.climate_wetting_gal AS wetting,
           w.wall_irrigation_gal AS irrigation, w.wall_fertigation_gal AS fertigation, w.planning_water_gal AS planning,
           w.house_water_gal AS house, w.available_for_scoring AS complete
      FROM public.v_water_attribution_daily w
), record AS (
    UPDATE public.daily_record r
       SET water_gal = w.gal, wetting_gal = w.wetting, planning_water_gal = w.planning, house_water_gal = w.house,
           water_complete = w.complete, computed_at = now()
      FROM water w
     WHERE w.date = r.date AND w.greenhouse_id = r.greenhouse_id
       AND (r.water_gal, r.wetting_gal, r.planning_water_gal, r.house_water_gal, r.water_complete)
           IS DISTINCT FROM (w.gal, w.wetting, w.planning, w.house, w.complete)
), priced AS (
    SELECT s.date, s.greenhouse_id, w.gal,
           CASE WHEN w.complete THEN w.wetting END AS mister, w.irrigation,
           CASE WHEN w.complete THEN w.fertigation END AS fertigation, s.cost_electric AS electric,
           CASE WHEN w.complete THEN round((w.planning * 0.00484)::numeric, 2)::double precision END AS price
      FROM public.daily_summary s JOIN water w USING (date, greenhouse_id)
     WHERE s.date >= DATE '2026-10-17'
     UNION ALL
    SELECT s.date, s.greenhouse_id, w.gal, s.mister_water_gal, s.irrigation_water_gal, s.fertigation_water_gal,
           COALESCE(s.cost_electric, round((s.kwh_estimated * 0.111)::numeric, 2)::double precision),
           round((w.gal * 0.00484)::numeric, 2)::double precision
      FROM public.daily_summary s JOIN water w USING (date, greenhouse_id)
     WHERE s.date < DATE '2026-10-17'
       AND (s.water_used_gal IS DISTINCT FROM w.gal OR s.cost_water IS NULL OR s.cost_electric IS NULL)
)
UPDATE public.daily_summary s
   SET water_used_gal = p.gal, mister_water_gal = p.mister, irrigation_water_gal = p.irrigation,
       fertigation_water_gal = p.fertigation, cost_electric = p.electric, cost_water = p.price,
       cost_total = round((p.electric + s.cost_gas + p.price)::numeric, 2)::double precision, captured_at = now()
  FROM priced p
 WHERE p.date = s.date AND p.greenhouse_id = s.greenhouse_id
   AND (s.water_used_gal, s.mister_water_gal, s.irrigation_water_gal, s.fertigation_water_gal, s.cost_electric,
        s.cost_water)
       IS DISTINCT FROM (p.gal, p.mister, p.irrigation, p.fertigation, p.electric, p.price);

-- Once: the metered electricity of the stored days, by the rules of fn_daily_record_store and
-- ingestor/partial_energy.py.
WITH energy AS MATERIALIZED (
    SELECT e.date, e.greenhouse_id, e.measured_kwh::double precision AS kwh,
           (CASE WHEN e.meter_coverage_pct >= 70
                 THEN e.avg_watts * extract(epoch FROM (e.date + 1)::timestamp AT TIME ZONE 'America/Denver'
                                                     - e.date::timestamp AT TIME ZONE 'America/Denver') / 3600.0 / 1000.0
            END)::double precision AS kwh_24h,
           e.meter_coverage_pct AS coverage, (e.peak_watts / 1000.0)::double precision AS peak_kw
      FROM public.v_energy_daily e
), record AS (
    UPDATE public.daily_record r
       SET kwh_metered = e.kwh, kwh_metered_24h = e.kwh_24h, meter_coverage_pct = e.coverage, computed_at = now()
      FROM energy e
     WHERE e.date = r.date AND e.greenhouse_id = r.greenhouse_id
       AND (r.kwh_metered, r.kwh_metered_24h, r.meter_coverage_pct) IS DISTINCT FROM (e.kwh, e.kwh_24h, e.coverage)
)
UPDATE public.daily_summary s
   SET kwh_total = e.kwh, peak_kw = e.peak_kw, captured_at = now()
  FROM energy e
 WHERE e.date = s.date AND e.greenhouse_id = s.greenhouse_id
   AND (s.kwh_total, s.peak_kw) IS DISTINCT FROM (e.kwh, e.peak_kw);

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c'
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '335 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '335 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '335 missing ingestor receipt'; END IF;
END $successor$;
