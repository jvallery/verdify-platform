-- The planting in the hydroponic channels gets the name of its crops: the owner confirmed mostly lettuce and peppers.
-- Only the row with id 23 changes, and only while it has its first name, so a database without that row passes and a
-- second run changes nothing. Its stage, count, dates and place stay, and so do its events. The trigger
-- crops_capture_assignment_revision appends one revision with the new row.
-- Rollback: a later migration that writes the old name and note back; crop_assignment_revisions keeps both.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=359 AND filename='db/migrations/359-compress-state-and-action-log.sql'
            AND sha256='2e7e92c71ec8552f3b6db334b88d97a19a3df51a20e9707569b8ea4bd4a80ba4'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>359)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '360 refuses an unqualified predecessor'; END IF;
END $predecessor$;

UPDATE public.crops
   SET name = 'Lettuce and peppers (hydroponic channels)',
       notes = 'Mostly lettuce and peppers, confirmed by the owner on December 29, 2026. About 15 small plants and one '
               'larger one were seen on the camera picture of December 22, 2026. Not known: the exact count, the spots, '
               'the varieties and the planting date; the recorded date is the day of entry and the stage is a placeholder.',
       updated_at = now()
 WHERE id = 23 AND name = 'Hydroponic plants, type not confirmed';

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
    THEN RAISE EXCEPTION '360 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '360 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '360 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '360 missing mcp receipt'; END IF;
END $successor$;
