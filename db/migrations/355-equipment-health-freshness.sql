-- 355: Score the newest non-NULL value of each diagnostic within 15 minutes.
-- Missing required evidence makes the equipment component unavailable (NULL).
-- The existing weighted system score gives an unavailable component zero credit.
-- Roll back by restoring the previous function body in a later migration.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=354 AND filename='db/migrations/354-disease-risk-hours.sql'
            AND sha256='f4c4396ece2d64d3791ff75d7cb71e22a1fe585cdbf138b10c01388b888f0d7f'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>354)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '355 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE OR REPLACE FUNCTION public.fn_equipment_health()
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE
    score INT := 100;
    rssi FLOAT;
    heap FLOAT;
    probe TEXT;
BEGIN
    -- Diagnostics arrive sparsely. Each field has its own newest observation.
    SELECT wifi_rssi INTO rssi FROM public.diagnostics
    WHERE ts BETWEEN now() - interval '15 minutes' AND now() AND wifi_rssi IS NOT NULL
    ORDER BY ts DESC LIMIT 1;
    SELECT heap_bytes INTO heap FROM public.diagnostics
    WHERE ts BETWEEN now() - interval '15 minutes' AND now() AND heap_bytes IS NOT NULL
    ORDER BY ts DESC LIMIT 1;
    SELECT probe_health INTO probe FROM public.diagnostics
    WHERE ts BETWEEN now() - interval '15 minutes' AND now() AND probe_health IS NOT NULL
    ORDER BY ts DESC LIMIT 1;

    IF rssi IS NULL OR heap IS NULL OR probe IS NULL THEN
        RETURN NULL;
    END IF;

    IF rssi < -85 THEN score := score - 25;
    ELSIF rssi < -75 THEN score := score - 10;
    END IF;

    -- Despite its name, heap_bytes is stored in KB.
    IF heap < 15 THEN score := score - 25;
    ELSIF heap < 30 THEN score := score - 10;
    END IF;

    IF probe != 'OK' THEN score := score - 15;
    END IF;

    RETURN GREATEST(0, score);
END;
$$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '59bc31c6383ac1ab5c2010aca3c9fda3ff77c800065ace299777aa7d44a44daf'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '6eeabfc13f934473e93a0a6eb7c1dbd92f8323f05feceebf0b1ce64fdb9a19aa'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
    THEN RAISE EXCEPTION '355 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('59bc31c6383ac1ab5c2010aca3c9fda3ff77c800065ace299777aa7d44a44daf','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '355 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('6eeabfc13f934473e93a0a6eb7c1dbd92f8323f05feceebf0b1ce64fdb9a19aa','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '355 missing ingestor receipt'; END IF;
END $successor$;
