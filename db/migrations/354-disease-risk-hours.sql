-- 354: Sum flagged minutes within each hour. Keep the legacy column
-- names and grants for readers. Restore the old definition by a later migration.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=353 AND filename='db/migrations/353-bounded-chart-views.sql'
            AND sha256='3a58b4ef6e69545c4c354d0bc39b39aa6e43b5af0e494516131733b9c3f23699'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>353)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '354 refuses an unqualified predecessor'; END IF;
END $predecessor$;

-- Count each observed minute at most once, even on a retry. Missing
-- minutes add no time. Percentages retain their sample denominator.
CREATE OR REPLACE VIEW public.v_disease_risk AS
WITH flags AS (
    SELECT ts,
           CASE WHEN rh_avg > 85 AND temp_avg BETWEEN 60 AND 80 THEN 1 ELSE 0 END AS botrytis,
           CASE WHEN vpd_avg < 0.4 THEN 1 ELSE 0 END AS condensation
    FROM public.climate
    WHERE ts BETWEEN now() - interval '24 hours' AND now()
      AND rh_avg IS NOT NULL AND temp_avg IS NOT NULL
)
SELECT date_trunc('hour', ts) AS hour,
       round(avg(botrytis) * 100, 1) AS botrytis_risk_pct,
       round(avg(condensation) * 100, 1) AS condensation_risk_pct,
       round(count(DISTINCT date_trunc('minute', ts)) FILTER (WHERE botrytis = 1) / 60.0, 2)
           AS botrytis_consecutive_hours,
       round(count(DISTINCT date_trunc('minute', ts)) FILTER (WHERE condensation = 1) / 60.0, 2)
           AS condensation_consecutive_hours
FROM flags
GROUP BY 1
ORDER BY 1;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
    THEN RAISE EXCEPTION '354 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '354 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '354 missing ingestor receipt'; END IF;
END $successor$;
