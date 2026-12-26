"""Read-only checks of active plans."""

from conftest import db_query_rows

from verdify_schemas.tunable_registry import CROP_BAND_REG


def test_live_active_plan_has_no_band_owned_rows():
    """Crop-band params are dispatcher-owned context, not planner waypoints."""
    band_sql = ",".join(
        "'" + param.replace("'", "''") + "'"
        for param in sorted(p for p in CROP_BAND_REG if p.startswith("temp_") or p in {"vpd_low", "vpd_high"})
    )
    offenders = db_query_rows(f"SELECT parameter FROM setpoint_plan WHERE is_active AND parameter IN ({band_sql})")
    assert offenders == []
