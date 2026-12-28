-- The climate band is written only through the owner's dashboard.
-- Restore these column grants only through a later migration, never by editing this file.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=356 AND filename='db/migrations/356-coarser-site-constants.sql'
            AND sha256='ae373847e1db5770d02928f9810ec496d45f373df2be6c623a56a891a8c832d4'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>356)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '8a2f3f4ab83c324d4be35cf6e60befa42dada07b9f6777f43a6f6ba26cc6e875'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '879dc120fffdc4824752b234f1a3405c18cbc31bd57ddb3827a835010778a7b7'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '8598f66bb307097177d220d603015078e798cbe28e43fa6a93f95c5a83383d72'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '357 refuses an unqualified predecessor'; END IF;
END $predecessor$;

REVOKE UPDATE (value, width_below, width_above) ON public.crop_band_anchors FROM verdify_mcp_runtime;

DO $band_privileges$
BEGIN
    IF has_any_column_privilege('verdify_mcp_runtime_login', 'public.crop_band_anchors', 'UPDATE')
        OR NOT has_table_privilege('verdify_mcp_runtime_login', 'public.crop_band_anchors', 'SELECT')
        OR has_table_privilege('verdify_mcp_runtime_login', 'public.crop_band_anchors', 'INSERT,DELETE,TRUNCATE')
        OR NOT has_column_privilege('verdify_dashboard_runtime_login', 'public.crop_band_anchors', 'value', 'UPDATE')
        OR NOT has_column_privilege('verdify_dashboard_runtime_login', 'public.crop_band_anchors', 'width_below', 'UPDATE')
        OR NOT has_column_privilege('verdify_dashboard_runtime_login', 'public.crop_band_anchors', 'width_above', 'UPDATE')
    THEN RAISE EXCEPTION '357 refuses incorrect band privileges'; END IF;
END $band_privileges$;

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM 'cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM 'be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877'
    THEN RAISE EXCEPTION '357 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '357 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '357 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '357 missing mcp receipt'; END IF;
END $successor$;
