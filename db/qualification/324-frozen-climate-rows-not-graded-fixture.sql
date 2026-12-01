-- Run only inside an explicit rollback-only transaction after exact324 (frozen climate rows), as the superuser owner:
-- scripts/qualify-migration-successor.py --native-fixture runs it at the end of its final session. On the stored
-- data: the 2026-09-15 freeze (30 identical rows, 08:11 to 08:40 UTC) yields its 29 repeats as frozen rows; the
-- regrade inside the migration stored that day again with the five buckets of frozen rows only (08:15 to 08:35 UTC)
-- left out, so 1415 graded minutes instead of 1440; 2026-08-29 was stored again too; and the gap-log replay rows of
-- 2026-11-17 and 2026-11-28 (probe columns null, averages moving) are not frozen. Nothing is written. The last line
-- reports the result to the qualifier.
DO $frozen$
DECLARE
    n integer;
    first_ts timestamptz;
    last_ts timestamptz;
BEGIN
    SELECT count(*), min(f.ts), max(f.ts) INTO n, first_ts, last_ts
      FROM public.fn_climate_frozen_rows(TIMESTAMPTZ '2026-09-15 06:00+00', TIMESTAMPTZ '2026-09-16 06:00+00') f
     WHERE f.run_start = TIMESTAMPTZ '2026-09-15 08:11+00' AND f.run_rows = 30;
    IF n <> 29 OR first_ts <> TIMESTAMPTZ '2026-09-15 08:12+00' OR last_ts <> TIMESTAMPTZ '2026-09-15 08:40+00'
        OR (SELECT count(*) FROM public.fn_climate_frozen_rows(TIMESTAMPTZ '2026-09-15 06:00+00',
                                                               TIMESTAMPTZ '2026-09-16 06:00+00')) <> 29 THEN
        RAISE EXCEPTION '324 the 2026-09-15 freeze is not exactly its 29 repeats';
    END IF;
    IF EXISTS (SELECT 1 FROM public.fn_climate_frozen_rows(TIMESTAMPTZ '2026-11-17 07:00+00',
                                                           TIMESTAMPTZ '2026-11-18 07:00+00'))
        OR EXISTS (SELECT 1 FROM public.fn_climate_frozen_rows(TIMESTAMPTZ '2026-11-28 07:00+00',
                                                               TIMESTAMPTZ '2026-11-30 07:00+00')) THEN
        RAISE EXCEPTION '324 replayed gap-log rows were flagged frozen';
    END IF;
    IF EXISTS (SELECT 1 FROM public.fn_band_compliance_5m(TIMESTAMPTZ '2026-09-15 06:00+00',
                                                          TIMESTAMPTZ '2026-09-16 06:00+00') g
                WHERE g.bucket >= TIMESTAMPTZ '2026-09-15 08:15+00' AND g.bucket < TIMESTAMPTZ '2026-09-15 08:40+00') THEN
        RAISE EXCEPTION '324 a bucket of frozen rows only is still graded';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.daily_band_compliance b
                    WHERE b.date = DATE '2026-09-15' AND b.graded_min = 1415 AND b.computed_at = now()) THEN
        RAISE EXCEPTION '324 2026-09-15 was not regraded to 1415 graded minutes';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.daily_band_compliance b
                    WHERE b.date = DATE '2026-08-29' AND b.computed_at = now()) THEN
        RAISE EXCEPTION '324 2026-08-29 was not regraded';
    END IF;
    IF (SELECT count(*) FROM public.daily_band_compliance b WHERE b.computed_at = now()) <> 2 THEN
        RAISE EXCEPTION '324 regraded a day without a frozen row';
    END IF;
END $frozen$;

SELECT 'QUALIFY native_fixture ' || json_build_object(
    'checks', json_build_array('freeze_20260915_is_29_repeats', 'replayed_gap_rows_not_frozen',
                               'frozen_buckets_not_graded', 'regraded_20260915_1415_min',
                               'regraded_20260829', 'only_frozen_days_regraded'),
    'all_passed', true)::text;
