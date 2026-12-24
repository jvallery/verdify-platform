"""Operator text for the planner rows of the settings catalog (see ``verdify_schemas.setting_help``)."""

from __future__ import annotations

from verdify_schemas.setting_help._entry import HelpEntry

ENTRIES: dict[str, HelpEntry] = {
    # controls.yaml: S1 engages after humid_s1_duration_ms >= MISTER_ENGAGE_DELAY_MS.
    "mister_engage_delay_s": HelpEntry(
        summary="Seconds of continuous humidifying demand before the first mister pulse.",
        effect="Not used since the band-edge climate law. Misting starts on the first pass the house VPD is high enough; there is no engage delay.",
        raise_="No effect: the controller does not read this setting.",
        lower="No effect: the controller does not read this setting.",
        refs=(
            "firmware/greenhouse/controls.yaml::const climate_law::MisterCommand mister_cmd = climate_law::mister_step(mister_law, mister_in);",
        ),
    ),
    # controls.yaml: climate_water_budget_block; irrigation engine soft_budget_centigal.
    "mister_water_budget_gal": HelpEntry(
        summary="Daily soft cap on mister water, in gallons.",
        effect=(
            "Once today's mister water reaches this cap, the controller stops climate misting. The irrigation "
            "program uses the same cap. A separate hard daily ceiling stops all wetting even in an emergency."
        ),
        raise_="More misting is allowed each day before the cap stops it.",
        lower="The cap stops misting and fog earlier on dry days, saving water but risking dry stress.",
        refs=(
            "firmware/greenhouse/controls.yaml::id(mister_water_today) >= id(mister_water_budget_gal)",
            "firmware/greenhouse/controls.yaml::irr_in.soft_budget_centigal",
        ),
    ),
    # controls.yaml mister_zone_can_on; irrigation engine mister_min_off_s fence.
    "mister_min_off_s": HelpEntry(
        summary="Shortest time a mister zone must stay off before it may pulse again.",
        effect="Not used since the band-edge climate law. Each mister line rests a fixed 45 seconds after it closes.",
        raise_="No effect: the controller does not read this setting.",
        lower="No effect: the controller does not read this setting.",
        refs=(
            "firmware/lib/climate_law_constants_generated.h::MISTER_MIN_OFF_S",
            "firmware/greenhouse/controls.yaml::const uint32_t mister_min_off_ms = uint32_t(climate_law::MISTER_MIN_OFF_S",
        ),
    ),
    # Only the lamps read it; the climate law has its own fixed limit (OUTDOOR_MAX_AGE_S).
    "outdoor_staleness_max_s": HelpEntry(
        summary="Oldest reading of the weather station on the roof, in seconds, that may still switch the grow lights.",
        effect=(
            "The grow lights go by the light meter in the house. While that meter is silent they go by the weather "
            "station on the roof, as long as its last reading is not older than this; after that they stay on through "
            "their light window. The climate law has its own fixed limit for outdoor air."
        ),
        raise_=(
            "Up to 600 seconds, older readings still count: with the meter in the house silent, the lights keep "
            "following the roof through longer gaps in the weather data. Above 600 nothing changes, because the "
            "controller forgets an outdoor reading after 600 seconds."
        ),
        lower="Readings expire sooner: with the meter in the house silent, the lights stop following the roof as soon as the weather data lags.",
        refs=(
            "firmware/greenhouse/controls.yaml::.roof_max_age_s = (uint32_t)id(outdoor_staleness_max_s)",
            "firmware/lib/greenhouse_logic.h::in.roof_age_s <= in.roof_max_age_s",
            "firmware/greenhouse/controls.yaml::expire_sample_stamp(id(tempest_last_obs_ms), now_ms, running_alone_k::OUTDOOR_MAX_AGE_S * 1000UL)",
        ),
    ),
    # Only feeds the moisture block-reason label in controls.yaml.
    "sw_direct_wet_gate_enabled": HelpEntry(
        summary="Older master switch for the daytime direct-wetting windows.",
        effect="Not used since the band-edge climate law. Each mister zone is allowed by the irrigation program's per-zone rule alone.",
        raise_="Turning it on changes nothing: the controller does not read this setting.",
        lower="Turning it off changes nothing: the controller does not read this setting.",
        refs=("firmware/greenhouse/controls.yaml::const bool center_wet_allowed = irr_climate_zone_allowed(",),
    ),
}
