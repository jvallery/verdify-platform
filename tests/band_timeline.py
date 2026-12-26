"""Expected band edges shared by the campaign and read-only smoke tests."""

import pytest

from verdify_schemas import climate_law_constants as law


def assert_thresholds(row):
    low, high = row["firmware_temp_low"], row["firmware_temp_high"]
    wet, dry = row["firmware_vpd_low"], row["firmware_vpd_high"]
    expected = {
        "temp_width_f": high - low,
        "vpd_width_kpa": dry - wet,
        "temp_heat_target_f": low + law.HEAT1_OFF_ABOVE_LOW_F,
        "temp_heat_on_below_f": low + law.HEAT1_ON_ABOVE_LOW_F,
        "temp_heat2_on_below_f": low + law.HEAT2_ON_ABOVE_LOW_F,
        "temp_heat2_clear_f": low + law.HEAT2_OFF_ABOVE_LOW_F,
        "temp_cool_on_above_f": high + law.COOL_ON_ABOVE_HIGH_F,
        "temp_cool_hold_until_f": high - law.COOL_OFF_BELOW_HIGH_F,
        "temp_cooling_entry_margin_f": law.COOL_ON_ABOVE_HIGH_F,
        "temp_cooling_exit_hysteresis_f": law.COOL_OFF_BELOW_HIGH_F,
        "temp_cool_stage2_delta_f": law.FAN2_ON_ABOVE_HIGH_F,
        "temp_cool_stage2_on_above_f": high + law.FAN2_ON_ABOVE_HIGH_F,
        "vpd_hysteresis_effective_kpa": law.FOG_OFF_BELOW_VPD_HIGH_KPA,
        "vpd_humidify_on_above_kpa": dry + law.FOG_ON_ABOVE_VPD_HIGH_KPA,
        "vpd_humidify_resolved_below_kpa": dry - law.FOG_OFF_BELOW_VPD_HIGH_KPA,
        "vpd_dehum_on_below_kpa": wet + law.DRY_ON_ABOVE_VPD_LOW_KPA,
        "vpd_dehum_resolved_above_kpa": wet + law.DRY_OFF_ABOVE_VPD_LOW_KPA,
        "vpd_low_eff_kpa": wet,
        "vpd_high_eff_kpa": dry,
        "vpd_vent_fog_on_above_kpa": dry + law.FOG_ON_ABOVE_VPD_HIGH_KPA,
        "vpd_sealed_fog_on_above_kpa": dry + law.FOG_ON_ABOVE_VPD_HIGH_KPA,
    }
    for name, value in expected.items():
        assert row[name] == pytest.approx(value), (row["ts"], name, row[name], value)
