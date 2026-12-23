# Greenhouse Operational Reference

## Physical

- 367 sq ft, elongated hexagon, about 28 ft long and 14 ft wide, 3,614 cu ft volume, peak 143" ceiling
- Elevation: 5,090 ft (Longmont, CO, 40.17N). 17% less air density than sea level.
- Glazing: 6mm opal polycarbonate, SHGC 0.66, diffuses all direct light. This shell has been in place since December 2023
- Glazed surface area: ~785-810 sq ft (walls + roof, surface-to-floor ratio ~2.1)
- Solar gain: ~87,000 BTU/hr peak (validated - conservative, roof alone ~81K)
- Fan cooling (actual): ~34,000-39,000 BTU/hr (altitude-derated + intake-restricted)
- Fan cooling (nameplate): 52,900 BTU/hr - overstated ~40% due to altitude + vent restriction
- Cooling deficit: ~49,000-53,000 BTU/hr on peak days, giving 107-112 F indoor on 90 F outdoor
- Intake vent: single 24"x24" (4 sq ft) - critically undersized for 4,900 CFM (2x industry max velocity)

## Zones

| Zone | Character | Crops | Mister | Notes |
|------|-----------|-------|--------|-------|
| South | Hottest, exhaust fans, hex taper | Potted canna lilies overwintering | 6 heads, 30 nozzles, strongest response | Shared wall drip; south mister L07 remains off |
| West | Longest wall (22'5"), afternoon sun | Potted canna lilies overwintering | 3 heads, 15 nozzles, moderate response | Shared wall drip; west mister L09 remains off |
| East | Coolest, tree shade until 10:18 AM | Hydro NFT (lettuce, pepper, strawberry) | NONE | No mister; its probe is a peer in the zone VPD fallback |
| Center | Mixing zone, fog machine location | Vanda orchids (hanging) | 5 heads, 25 nozzles, weakest mister response | Climate mister line L04, rank 1; ranked on the house VPD |
| North | Equipment buffer, thermally stable | None | None | Manifold, sink, controller, heater |

## Owner-confirmed crops and feeding

Owner report, **December 22, 2026**, recorded for the irrigation work in
[#2162](https://github.com/jvallery/verdify-platform/issues/2162):

- **South and west walls:** potted **canna lilies**, seasonal outdoor container plants brought into the greenhouse
  for winter. One wall-drip valve serves both walls, so they receive the same scheduled minutes. This report
  supersedes the November 5 orchids-only crop inventory and December camera guesses that the wall-drip crops
  were greens or unidentified plants. It does not establish the inventory of other shelves or the hydro system.
- **Wall fertilizer:** **FoxFarm Grow Big Liquid Plant Food, 6-4-4**, the general-purpose liquid concentrate,
  purchased in a **2.5-US-gallon package**. This is the product/package identification, not a measured tank dose.
- **Injector:** **EZ-FLO 2020-HB**, **2-gallon / 7.5-liter Low Pressure Hose Bib and Drip Connection Fertilizer
  Injector System**. The fertilizer tank was reported **relatively full** on that date; no exact volume was given.
  The concentrate package size and injector tank capacity are different quantities.
- **Center orchids:** fed **manually once a week using a hand sprayer with Orchid Love**. The wall fertilizer line
  does not reach them. Treat this as their existing feeding regimen, rather than proposing an additional weekly
  feed on top of it. Preserve their daily scheduled clean-water mist minutes.

The center orchids came in the spring of 2026 from Fantasy Orchids in Louisville, Colorado. That stands on the lab
site and is not part of the report above; the crop register has them since April 2, 2026.

Still unconfirmed: canna count, pot sizes, media, emitter distribution, current growth versus dormancy, the amount
of concentrate versus water in the injector tank, its actual dilution/setting at operating flow, source/outlet
EC and pH, and the Orchid Love formulation and mixing rate. Do not infer that a relatively full tank contains
undiluted concentrate, that the injector has a fixed 1:100 ratio, or that a liquid fertilizer can use the earlier
illustrative 20%-N soluble-product recipe. Winter canna feeding depends on actual active growth; dormant plants
do not need a vegetative feed. Automatic wall fertilizer stays disabled until attended commissioning verifies
the mixing, delivery and clean flush. Read current schedule settings and the crop register from the live system;
this dated owner report is context, not proof that their database records have been reconciled.

## Equipment

The controller runs every climate relay with the band-edge law (`docs/CONTROL-ARCHITECTURE.md`); the thresholds below
are fixed offsets from the served band (`low`, `high`, `vpd_low`, `vpd_high`). "Measured" means read from the
greenhouse's own power and water meters, December 2 to 23, 2026.

| Device | Capacity | Control |
|--------|----------|---------|
| Fan 1 (SW) | 2,450 CFM, 107 W measured | Cooling above `high` with the vent; the lead fan alternates per episode |
| Fan 2 (SE) | 2,450 CFM, 107 W measured | Joins above `high + 1.5`; both fans at 100 F |
| Heater 1 (electric) - PRIMARY | 1,500W | On below `low + 3.5`, off above `low + 4.5`: it holds a line inside the band. The primary heater (Jason, 2026-11-05): solar/Powerwall-backed and independent of gas supply; long electric run time is intended |
| Heater 2 (gas/Lennox) - BACKUP | 75,000 BTU/hr nameplate, ~48,000-54,000 actual (altitude derated 20%) | On below `low + 0.5`, off at `low + 3.0`; never with the vent open. The backup heater (Jason, 2026-11-05). Overshoot: ~1-2 F typical |
| AquaFog XE 2000 | 775 W measured on its two circuits together (386 W and 389 W, October 21 to December 23, 2026) and 0.9 gallons a minute measured, centrifugal atomizer (4-25 um droplets, ~90% evap efficiency) | On above `vpd_high`, off below `vpd_high - 0.15`; runs with the vent open or closed |
| Intake vent (north) | 24"x24" (4 sq ft) - critically undersized, needs 2-3x more area | Opens with the lead fan for cooling, and for drying with outdoor air when it is drier and the heat cost per kg of water is within the drying cost limit |
| Grow lights (main) | 630W, 15x4FT LED | DLI-based automation |
| Grow lights (shelf) | 816W, 15x2FT LED | DLI-based automation |

## Activity, Lighting, And Wetting

- Lamp hours in the controller on December 23, 2026: 07:00-20:00 for the main lights, 07:00-22:00 for the shelf lights.
- Climate fog and mister pulses have no clock, activity-window or zone branch: they follow the VPD band, are held
  while the house is below `low`, and wait while the house is less than 8 F above its dew point.
- Scheduled watering (drips, fertigation, scheduled mist) is the irrigation program's; there is no Vanda-specific
  firmware branch.
- Fertigation timing is stored in the irrigation program's schedule slots (`irrigation_slot`); read the current
  enabled state and controller-confirmed program rather than relying on retired day-mask settings.

## Protection Limits

- At or above 100 F: vent open, both fans, both heaters off.
- At or below 40 F: vent closed, fans off, both heaters on, fog and misters off.

## Light Meters

- **PAR meter** (DFRobot SEN0641, first reading November 24, 2026, `climate.ppfd_umol_m2_s`): it counts the light that
  plants use, and it alone makes the daily light sum. The comparison with the light on the roof (roof lux x 0.0185) gives
  no reason for a correction factor, but it cannot exclude an error of about 15%. On the clear days from December 7 to
  16, 2026, between 9:45 and 14:15 MST, its best 15 minutes show 0.41 to 0.47 of the light on the roof, and by the
  maker's sheets the glazing lets 0.50 to 0.57 through. Before and after these hours shadows fall on the roof station
  itself, so the share can be much higher and says nothing about the meter. Over the whole of these days the meter got
  0.28 to 0.30, because shadows cross it. From November 25 to December 1 it got only about 0.21. Why the share rose is
  not known, so do not compare the days before December 7 with the days after. After dark all lamps together add only
  about 1 umol/m2/s there.
- **Older light meter** (analog, `climate.lux`): lux = volts at the pin x 5/3.3 x 65,535/5. A reading of 0 means 2,820 lx
  or less, because its input cannot show less. It can be off by about 1,200 lx plus 20%. Stored values above 0 are
  2,820 lx too low from 2026-03-16 00:30 UTC until the first firmware built after December 24, 2026. Before that time the
  lowest value is 2,820 instead of 0; with the new firmware no value lies between 0 and 2,820.

## Utility Rates

- Electric: $0.111/kWh
- Gas: $0.83/therm (100,000 BTU)
- Water: $0.00484/gal
- Gas heat is 3.9x more cost-effective per BTU than electric; cost does not set the heater order: electric is the primary heater and gas the backup (Jason, 2026-11-05)

## Water System

- The center misters use about 1.6 gallons a minute while a pulse runs; the south and west misters are not measured.
  This is not the wall-drip flow or a fertilizer-injector calibration.
  The irrigation engine runs one scheduled line at a time, including its pulse gaps, prewet and flush.
- Warm water (86 F from Rinnai tankless) aids evaporation

**Climate humidification order:** the fogger comes first, at `vpd_high` (AquaFog: 0.9 gallons a minute, about
half of what a mister pulse uses, and 775 W); the opted-in zone misters pulse only above `vpd_high + 0.30`, one zone at a
time through the irrigation engine, and the fog keeps running while they pulse.
- At 15% outdoor RH, evaporation is near-instant (gap can be very short)

## Key Physics

- VPD rises with solar load and ventilation (dry outside air at 5,090 ft)
- Fogging with the vent closed retains humidity but traps heat
- Fog + fans = evaporative cooling (phase change absorbs heat)
- At 85 F/15% RH outdoor: open-vent misting achieves only 52-61% RH (VPD 1.6-2.0 kPa) - still above target
- Sealed-vent misting can reach 70-85% RH in 2-5 min, but heat builds without ventilation
- Above ~85 F, heat stress is engineering-limited (addressable with shade cloth + fan-and-pad), not physics-limited
- Wet-bulb depression at 5,090ft/15% RH reaches ~31 F - evaporative cooling is exceptionally powerful here
- The forecast of the sun is much less reliable than the forecast of the temperature. From December 9 to 21, 2026
  the day's measured sun was 63 to 87% of the forecast made the evening before. The day's mean temperature was within
  5 F of that forecast on twelve of the thirteen days and 7.8 F above it on December 20. The reviewer's notes of July
  to September 2026 record days with far more sun than forecast.
- Slab thermal mass: ~7,300 BTU/F effective (slab + sub-slab soil), time constant ~11.5h, provides 7-10 F overnight retention
- Air exchange at 4,900 CFM: full volume replaced every 44 seconds
