-- Use the same site constants for new climate readings and solar calculations.
-- Preserve historical angles. Restore earlier definitions only through a later migration.
SET LOCAL search_path = pg_catalog, public, pg_temp;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.schema_migrations, public.runtime_ordinary_login_attestation_receipts,
    public.mcp_runtime_boundary_receipt IN SHARE ROW EXCLUSIVE MODE;
DO $predecessor$
BEGIN
    IF current_user <> 'verdify'
        OR NOT EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations'
            AND seq=355 AND filename='db/migrations/355-equipment-health-freshness.sql'
            AND sha256='1cf40501125278290099e22401606a9ae17dad6a74cf5491a8b0e124ae21afab'
            AND stamp_method='runner')
        OR EXISTS(SELECT 1 FROM public.schema_migrations WHERE source='db/migrations' AND seq>355)
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts)<>2
        OR (SELECT count(*) FROM public.mcp_runtime_boundary_receipt)<>1
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '59bc31c6383ac1ab5c2010aca3c9fda3ff77c800065ace299777aa7d44a44daf'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '6eeabfc13f934473e93a0a6eb7c1dbd92f8323f05feceebf0b1ce64fdb9a19aa'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b'
        OR EXISTS(SELECT 1 FROM public.runtime_ordinary_login_attestation_receipts r
            WHERE r.boundary_sha256 IS DISTINCT FROM public.fn_runtime_ordinary_boundary_digest(r.login_name))
        OR NOT EXISTS(SELECT 1 FROM public.mcp_runtime_boundary_receipt WHERE singleton
            AND boundary_sha256=public.fn_mcp_runtime_boundary_digest())
    THEN RAISE EXCEPTION '356 refuses an unqualified predecessor'; END IF;
END $predecessor$;

CREATE OR REPLACE FUNCTION public.compute_solar_position() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    lat CONSTANT DOUBLE PRECISION := 40.22;
    lon CONSTANT DOUBLE PRECISION := -105.08;
    ts_utc TIMESTAMP WITH TIME ZONE;
    y INT; m INT; d INT; h DOUBLE PRECISION;
    A INT; B INT; JD DOUBLE PRECISION; JC DOUBLE PRECISION;
    L0 DOUBLE PRECISION; M_deg DOUBLE PRECISION; M_rad DOUBLE PRECISION;
    C DOUBLE PRECISION; sun_true_lon DOUBLE PRECISION;
    omega DOUBLE PRECISION; sun_app_lon DOUBLE PRECISION;
    obliquity DOUBLE PRECISION; obliquity_corr DOUBLE PRECISION;
    sin_decl DOUBLE PRECISION; decl DOUBLE PRECISION; cos_decl DOUBLE PRECISION;
    y_eq DOUBLE PRECISION; L0_rad DOUBLE PRECISION; eqtime DOUBLE PRECISION;
    time_offset DOUBLE PRECISION; utc_minutes DOUBLE PRECISION;
    true_solar_time DOUBLE PRECISION; hour_angle DOUBLE PRECISION;
    ha_rad DOUBLE PRECISION; lat_rad DOUBLE PRECISION;
    cos_zenith DOUBLE PRECISION; zenith DOUBLE PRECISION;
    altitude DOUBLE PRECISION; sin_zenith DOUBLE PRECISION;
    cos_az DOUBLE PRECISION; azimuth DOUBLE PRECISION;
BEGIN
    ts_utc := NEW.ts AT TIME ZONE 'UTC';
    y := EXTRACT(YEAR FROM ts_utc);
    m := EXTRACT(MONTH FROM ts_utc);
    d := EXTRACT(DAY FROM ts_utc);
    h := EXTRACT(HOUR FROM ts_utc) + EXTRACT(MINUTE FROM ts_utc) / 60.0 + EXTRACT(SECOND FROM ts_utc) / 3600.0;

    IF m <= 2 THEN y := y - 1; m := m + 12; END IF;
    A := y / 100;
    B := 2 - A + A / 4;
    JD := FLOOR(365.25 * (y + 4716)) + FLOOR(30.6001 * (m + 1)) + d + h / 24.0 + B - 1524.5;
    JC := (JD - 2451545.0) / 36525.0;

    L0 := (280.46646 + JC * (36000.76983 + 0.0003032 * JC));
    L0 := L0 - FLOOR(L0 / 360) * 360;
    M_deg := (357.52911 + JC * (35999.05029 - 0.0001537 * JC));
    M_deg := M_deg - FLOOR(M_deg / 360) * 360;
    M_rad := RADIANS(M_deg);

    C := SIN(M_rad) * (1.914602 - JC * (0.004817 + 0.000014 * JC))
         + SIN(2 * M_rad) * (0.019993 - 0.000101 * JC)
         + SIN(3 * M_rad) * 0.000289;

    sun_true_lon := L0 + C;
    omega := 125.04 - 1934.136 * JC;
    sun_app_lon := sun_true_lon - 0.00569 - 0.00478 * SIN(RADIANS(omega));

    obliquity := 23.0 + (26.0 + (21.448 - JC * (46.815 + JC * (0.00059 - JC * 0.001813))) / 60.0) / 60.0;
    obliquity_corr := obliquity + 0.00256 * COS(RADIANS(omega));

    sin_decl := SIN(RADIANS(obliquity_corr)) * SIN(RADIANS(sun_app_lon));
    decl := ASIN(sin_decl);
    cos_decl := COS(decl);

    y_eq := TAN(RADIANS(obliquity_corr) / 2) * TAN(RADIANS(obliquity_corr) / 2);
    L0_rad := RADIANS(L0);
    eqtime := 4.0 * DEGREES(
        y_eq * SIN(2 * L0_rad)
        - 2.0 * 0.016708634 * SIN(M_rad)
        + 4.0 * 0.016708634 * y_eq * SIN(M_rad) * COS(2 * L0_rad)
        - 0.5 * y_eq * y_eq * SIN(4 * L0_rad)
        - 1.25 * 0.016708634 * 0.016708634 * SIN(2 * M_rad)
    );

    utc_minutes := h * 60.0;
    time_offset := eqtime + 4.0 * lon;
    true_solar_time := utc_minutes + time_offset;
    true_solar_time := true_solar_time - FLOOR(true_solar_time / 1440) * 1440;

    IF true_solar_time / 4.0 < 0 THEN
        hour_angle := true_solar_time / 4.0 + 180.0;
    ELSE
        hour_angle := true_solar_time / 4.0 - 180.0;
    END IF;
    ha_rad := RADIANS(hour_angle);

    lat_rad := RADIANS(lat);
    cos_zenith := SIN(lat_rad) * SIN(decl) + COS(lat_rad) * COS(decl) * COS(ha_rad);
    cos_zenith := GREATEST(-1.0, LEAST(1.0, cos_zenith));
    zenith := ACOS(cos_zenith);
    altitude := 90.0 - DEGREES(zenith);

    sin_zenith := SIN(zenith);
    IF ABS(sin_zenith) < 0.0000001 THEN
        azimuth := 180.0;
    ELSE
        cos_az := (SIN(decl) - SIN(lat_rad) * cos_zenith) / (COS(lat_rad) * sin_zenith);
        cos_az := GREATEST(-1.0, LEAST(1.0, cos_az));
        azimuth := DEGREES(ACOS(cos_az));
        IF hour_angle > 0 THEN azimuth := 360.0 - azimuth; END IF;
    END IF;

    NEW.solar_altitude_deg := ROUND(altitude::numeric, 2);
    NEW.solar_azimuth_deg := ROUND(azimuth::numeric, 2);
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_solar_altitude(target_ts timestamp with time zone) RETURNS double precision
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
    lat_rad double precision := RADIANS(40.22);
    lon_deg double precision := -105.08;
    local_ts timestamp without time zone;
    utc_ts timestamp without time zone;
    local_date date;
    local_hour double precision;
    utc_minutes double precision;
    year_int integer;
    doy double precision;
    days_in_year double precision;
    gamma double precision;
    eqtime double precision;
    decl double precision;
    true_solar_time double precision;
    hour_angle double precision;
BEGIN
    local_ts := target_ts AT TIME ZONE 'America/Denver';
    utc_ts := target_ts AT TIME ZONE 'UTC';
    local_date := local_ts::date;
    year_int := EXTRACT(year FROM local_date)::integer;
    doy := EXTRACT(doy FROM local_date)::double precision;
    local_hour := EXTRACT(hour FROM local_ts)
                + EXTRACT(minute FROM local_ts) / 60.0
                + EXTRACT(second FROM local_ts) / 3600.0;
    utc_minutes := EXTRACT(hour FROM utc_ts) * 60.0
                 + EXTRACT(minute FROM utc_ts)
                 + EXTRACT(second FROM utc_ts) / 60.0;
    days_in_year := CASE
        WHEN year_int % 4 = 0 AND (year_int % 100 <> 0 OR year_int % 400 = 0) THEN 366.0
        ELSE 365.0
    END;

    -- NOAA fractional year for solar position at the requested local time.
    gamma := 2.0 * pi() / days_in_year * (doy - 1.0 + (local_hour - 12.0) / 24.0);
    eqtime := 229.18 * (
          0.000075
        + 0.001868 * COS(gamma)
        - 0.032077 * SIN(gamma)
        - 0.014615 * COS(2.0 * gamma)
        - 0.040849 * SIN(2.0 * gamma)
    );
    decl := 0.006918
          - 0.399912 * COS(gamma)
          + 0.070257 * SIN(gamma)
          - 0.006758 * COS(2.0 * gamma)
          + 0.000907 * SIN(2.0 * gamma)
          - 0.002697 * COS(3.0 * gamma)
          + 0.001480 * SIN(3.0 * gamma);

    -- Using UTC minutes avoids a separate DST term:
    -- local_minutes + eqtime + 4*lon - 60*timezone == utc_minutes + eqtime + 4*lon.
    true_solar_time := utc_minutes + eqtime + 4.0 * lon_deg;
    true_solar_time := true_solar_time - FLOOR(true_solar_time / 1440.0) * 1440.0;
    hour_angle := true_solar_time / 4.0 - 180.0;

    RETURN DEGREES(ASIN(
        SIN(lat_rad) * SIN(decl) +
        COS(lat_rad) * COS(decl) * COS(RADIANS(hour_angle))
    ));
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_solar_sunrise_hour(target_ts timestamp with time zone) RETURNS double precision
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
    lat_rad double precision := RADIANS(40.22);
    lon_deg double precision := -105.08;
    zenith_rad double precision := RADIANS(90.833);
    local_ts timestamp without time zone;
    utc_ts timestamp without time zone;
    local_date date;
    year_int integer;
    doy double precision;
    days_in_year double precision;
    utc_offset_min double precision;
    gamma double precision;
    eqtime double precision;
    decl double precision;
    cos_ha double precision;
    ha_deg double precision;
    sunrise_min double precision;
BEGIN
    local_ts := target_ts AT TIME ZONE 'America/Denver';
    utc_ts := target_ts AT TIME ZONE 'UTC';
    local_date := local_ts::date;
    year_int := EXTRACT(year FROM local_date)::integer;
    doy := EXTRACT(doy FROM local_date)::double precision;
    days_in_year := CASE
        WHEN year_int % 4 = 0 AND (year_int % 100 <> 0 OR year_int % 400 = 0) THEN 366.0
        ELSE 365.0
    END;
    utc_offset_min := EXTRACT(epoch FROM (local_ts - utc_ts)) / 60.0;

    -- Match ingestor/solar.py: event calculation evaluated at local midday.
    gamma := 2.0 * pi() / days_in_year * (doy - 1.0 + 0.5);
    eqtime := 229.18 * (
          0.000075
        + 0.001868 * COS(gamma)
        - 0.032077 * SIN(gamma)
        - 0.014615 * COS(2.0 * gamma)
        - 0.040849 * SIN(2.0 * gamma)
    );
    decl := 0.006918
          - 0.399912 * COS(gamma)
          + 0.070257 * SIN(gamma)
          - 0.006758 * COS(2.0 * gamma)
          + 0.000907 * SIN(2.0 * gamma)
          - 0.002697 * COS(3.0 * gamma)
          + 0.001480 * SIN(3.0 * gamma);

    cos_ha := COS(zenith_rad) / (COS(lat_rad) * COS(decl)) - TAN(lat_rad) * TAN(decl);
    cos_ha := GREATEST(-1.0, LEAST(1.0, cos_ha));
    ha_deg := DEGREES(ACOS(cos_ha));
    sunrise_min := 720.0 - 4.0 * (lon_deg + ha_deg) - eqtime + utc_offset_min;
    RETURN sunrise_min / 60.0;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_solar_sunset_hour(target_ts timestamp with time zone) RETURNS double precision
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
    lat_rad double precision := RADIANS(40.22);
    lon_deg double precision := -105.08;
    zenith_rad double precision := RADIANS(90.833);
    local_ts timestamp without time zone;
    utc_ts timestamp without time zone;
    local_date date;
    year_int integer;
    doy double precision;
    days_in_year double precision;
    utc_offset_min double precision;
    gamma double precision;
    eqtime double precision;
    decl double precision;
    cos_ha double precision;
    ha_deg double precision;
    sunset_min double precision;
BEGIN
    local_ts := target_ts AT TIME ZONE 'America/Denver';
    utc_ts := target_ts AT TIME ZONE 'UTC';
    local_date := local_ts::date;
    year_int := EXTRACT(year FROM local_date)::integer;
    doy := EXTRACT(doy FROM local_date)::double precision;
    days_in_year := CASE
        WHEN year_int % 4 = 0 AND (year_int % 100 <> 0 OR year_int % 400 = 0) THEN 366.0
        ELSE 365.0
    END;
    utc_offset_min := EXTRACT(epoch FROM (local_ts - utc_ts)) / 60.0;

    -- Match ingestor/solar.py: event calculation evaluated at local midday.
    gamma := 2.0 * pi() / days_in_year * (doy - 1.0 + 0.5);
    eqtime := 229.18 * (
          0.000075
        + 0.001868 * COS(gamma)
        - 0.032077 * SIN(gamma)
        - 0.014615 * COS(2.0 * gamma)
        - 0.040849 * SIN(2.0 * gamma)
    );
    decl := 0.006918
          - 0.399912 * COS(gamma)
          + 0.070257 * SIN(gamma)
          - 0.006758 * COS(2.0 * gamma)
          + 0.000907 * SIN(2.0 * gamma)
          - 0.002697 * COS(3.0 * gamma)
          + 0.001480 * SIN(3.0 * gamma);

    cos_ha := COS(zenith_rad) / (COS(lat_rad) * COS(decl)) - TAN(lat_rad) * TAN(decl);
    cos_ha := GREATEST(-1.0, LEAST(1.0, cos_ha));
    ha_deg := DEGREES(ACOS(cos_ha));
    sunset_min := 720.0 - 4.0 * (lon_deg - ha_deg) - eqtime + utc_offset_min;
    RETURN sunset_min / 60.0;
END;
$$;

-- Avoid replacing the existing hypertable trigger and its chunk triggers.
DO $solar$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger
                   WHERE tgrelid = 'public.climate'::regclass AND tgname = 'trg_climate_solar_position') THEN
        CREATE TRIGGER trg_climate_solar_position BEFORE INSERT ON public.climate
            FOR EACH ROW WHEN (NEW.solar_altitude_deg IS NULL)
            EXECUTE FUNCTION public.compute_solar_position();
    ELSIF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger
                      WHERE tgrelid = 'public.climate'::regclass AND tgname = 'trg_climate_solar_position'
                        AND tgfoid = 'public.compute_solar_position()'::regprocedure
                        AND tgtype = 7 AND tgenabled IN ('O', 'A')) THEN
        RAISE EXCEPTION 'Unexpected climate solar trigger';
    END IF;
END $solar$;

UPDATE public.greenhouses SET latitude = 40.22, longitude = -105.08, updated_at = now()
WHERE id = 'vallery';

DO $successor$
BEGIN
    IF encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'),'hex') IS DISTINCT FROM '8a2f3f4ab83c324d4be35cf6e60befa42dada07b9f6777f43a6f6ba26cc6e875'
        OR encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'),'hex') IS DISTINCT FROM '879dc120fffdc4824752b234f1a3405c18cbc31bd57ddb3827a835010778a7b7'
        OR encode(public.fn_mcp_runtime_boundary_digest(),'hex') IS DISTINCT FROM '8598f66bb307097177d220d603015078e798cbe28e43fa6a93f95c5a83383d72'
    THEN RAISE EXCEPTION '356 refuses an unqualified successor'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('8a2f3f4ab83c324d4be35cf6e60befa42dada07b9f6777f43a6f6ba26cc6e875','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_api_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '356 missing api receipt'; END IF;
    UPDATE public.runtime_ordinary_login_attestation_receipts SET boundary_sha256=decode('879dc120fffdc4824752b234f1a3405c18cbc31bd57ddb3827a835010778a7b7','hex'), captured_at=clock_timestamp() WHERE login_name='verdify_ingestor_runtime_login';
    IF NOT FOUND THEN RAISE EXCEPTION '356 missing ingestor receipt'; END IF;
    UPDATE public.mcp_runtime_boundary_receipt SET boundary_sha256=decode('8598f66bb307097177d220d603015078e798cbe28e43fa6a93f95c5a83383d72','hex') WHERE singleton;
    IF NOT FOUND THEN RAISE EXCEPTION '356 missing MCP receipt'; END IF;
END $successor$;
