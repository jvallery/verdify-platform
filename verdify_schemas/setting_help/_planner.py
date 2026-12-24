"""Operator text for the planner rows of the settings catalog (see ``verdify_schemas.setting_help``)."""

from __future__ import annotations

from verdify_schemas.setting_help._entry import HelpEntry

ENTRIES: dict[str, HelpEntry] = {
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
    "outdoor_staleness_max_s": HelpEntry(
        summary="Oldest roof light reading the lamps can use, in seconds.",
        effect="When the house meter is unavailable the lamps use the roof reading up to this age, at most 600 seconds.",
        raise_="The roof reading remains available longer before the lamps follow the clock.",
        lower="The lamps switch to the clock sooner when neither meter answers.",
        refs=("firmware/greenhouse/controls.yaml::.roof_max_age_s = (uint32_t)id(outdoor_staleness_max_s)",),
    ),
}
